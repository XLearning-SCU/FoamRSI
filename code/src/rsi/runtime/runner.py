import concurrent.futures
import hashlib
import json
import os
import shutil
import subprocess
import time
from pathlib import Path

from rsi.common import ROOT, dataset, digest, read, safe_path, slug, storage_root, write
from rsi.gateway import Gateway
from rsi.history import settings as history_settings
from rsi.usage import collect_usage, cost_complete


def docker(cfg):
    return [cfg["docker_bin"]]


def docker_env(cfg):
    return dict(os.environ, DOCKER_HOST=cfg["docker_host"])


def run_logged_command(command, log, cfg, timeout):
    with Path(log).open("w") as out:
        try:
            return subprocess.run(
                command, stdout=out, stderr=subprocess.STDOUT, env=docker_env(cfg), timeout=timeout
            ).returncode
        except subprocess.TimeoutExpired:
            return 124


def docker_run_command(cfg, container):
    args = docker(cfg) + ["run", "--rm", "--pull=never", "--name", container]
    args += [
        "--cpus",
        "1",
        "--memory",
        "6g",
        "--pids-limit",
        "512",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges",
    ]
    return args + ["--entrypoint", "bash"]


def remove_container(cfg, container):
    subprocess.run(docker(cfg) + ["rm", "-f", container], env=docker_env(cfg), capture_output=True)


def openfoam_setup_script():
    return "source /opt/openfoam10/etc/bashrc\nsource /opt/conda/etc/profile.d/conda.sh\nconda activate FoamAgent\n"


def write_reference_case(task, path):
    path.mkdir(parents=True, exist_ok=True)
    for key, value in task.items():
        if key == "usr_requirement" or key.startswith("_"):
            continue
        if not isinstance(value, str):
            raise ValueError("Unsupported benchmark file encoding: " + key)
        dest = safe_path(path, key)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(value)
        if dest.name.startswith("Allrun"):
            dest.chmod(493)


def prepare_references(cfg, name, selection="full", workers=1):
    tasks = dataset(name, selection)

    def one(item):
        (key, task) = item
        out = storage_root(ROOT) / "artifacts/references" / name / digest(task)
        if (out / "reference.json").exists():
            return read(out / "reference.json")
        if out.exists():
            raise ValueError(f"Incomplete reference directory: {out}; inspect before retry")
        write_reference_case(task, out / "case")
        container = "rsi-ref-" + slug(key).lower() + "-" + str(os.getpid())
        cmd = docker_run_command(cfg, container) + [
            "--network",
            "none",
            "-v",
            f"{out / 'case'}:/workspace/task/case:rw",
            "-v",
            f"{ROOT / 'src'}:/rsi/src:ro",
            "-e",
            "PYTHONPATH=/rsi/src",
            "-w",
            "/workspace/task/case",
            cfg["image"],
            "-lc",
            openfoam_setup_script()
            + "bash ./Allrun > log.reference 2>&1\npython -c \"from rsi.scoring.runtime import validate_case; from pathlib import Path; print(validate_case(Path('/workspace/task/case')).to_json())\"",
        ]
        try:
            rc = run_logged_command(cmd, out / "reference.log", cfg, cfg["task_timeout"])
        finally:
            remove_container(cfg, container)
        try:
            text = (out / "reference.log").read_text()
            report = json.loads(text[text.index("{") :])
            valid = bool(report["runtime_pass"]) and rc == 0
        except Exception:
            report = {}
            valid = False
        row = {
            "task_id": key,
            "task_hash": digest(task),
            "valid": valid,
            "runtime": report,
            "exit_code": rc,
            "image": cfg["image"],
        }
        write(out / "reference.json", row)
        return row

    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        rows = list(pool.map(one, tasks.items()))
    return {
        "dataset": name,
        "valid": sum((r["valid"] for r in rows)),
        "total": len(rows),
        "rows": rows,
    }


def score_simulation(cfg, name, key, task, case, out):
    grading = out / "grading"
    grading.mkdir(exist_ok=True)
    write(grading / "task.json", task)
    refs = storage_root(ROOT) / "artifacts/references"
    container = "rsi-grade-" + str(os.getpid()) + "-" + slug(key).lower()
    cmd = docker_run_command(cfg, container) + [
        "--network",
        "none",
        "-v",
        f"{ROOT / 'src'}:/rsi/src:ro",
        "-v",
        f"{grading}:/grading:ro",
        "-v",
        f"{refs}:/references:rw",
        "-v",
        f"{case}:/workspace/task/case:rw",
        "-e",
        "PYTHONPATH=/rsi/src",
        cfg["image"],
        "-lc",
        openfoam_setup_script() + 'exec python -m rsi.scoring.evaluate "$1" "$2"',
        "grade",
        name,
        key,
    ]
    try:
        run_logged_command(cmd, out / "score.log", cfg, 1800)
    finally:
        remove_container(cfg, container)
    try:
        lines = (out / "score.log").read_text().splitlines()
        result = json.loads(next((x for x in reversed(lines) if x.startswith("{"))))
    except Exception:
        result = {
            "passed": False,
            "runtime_pass": False,
            "reference_valid": False,
            "error": "Evaluator error; see score.log",
        }
    write(out / "score.json", result)
    shutil.rmtree(grading)
    return result


def run_solver_task(
    cfg,
    name,
    key,
    task,
    scaffold,
    out,
    gateway,
    policy=None,
    *,
    solver_script=None,
    prompt_guidance=None,
):
    if scaffold != "miniswe" or policy is None:
        raise ValueError("FoamRSI evaluation requires a mini-SWE harness policy")
    if (out / "status.json").exists():
        row = read(out / "status.json")
        if row.get("state") == "finished":
            return row
        raise ValueError(f"Incomplete task output: {out}; choose a new run id to retry")
    out.mkdir(parents=True, exist_ok=True)
    work = out / "workspace"
    case = work / "case"
    case.mkdir(parents=True)
    (work / "prompt.txt").write_text(task["usr_requirement"])
    agent = out / "agent"
    agent.mkdir()
    runtime = out / "runtime"
    runtime.mkdir()
    write(runtime / "limits.json", cfg)
    shutil.copy2(ROOT / "config/baseline_prompt.txt", runtime / "prompt.txt")
    if cfg.get("runtime_operations") == "aligned_1020":
        from rsi.staging import guidance, stage_case

        staging = stage_case(
            task["usr_requirement"],
            case,
            runtime / "staging.json",
            copy_tutorial=cfg.get("precopy_tutorial", True),
        )
        with (runtime / "prompt.txt").open("a") as prompt:
            prompt.write("\n" + (prompt_guidance or guidance)(staging))
    route = gateway.register(out)
    container = "rsi-" + scaffold + "-" + str(os.getpid()) + "-" + slug(key).lower()
    cmd = docker_run_command(cfg, container) + [
        "--network",
        "host",
        "--tmpfs",
        "/workspace",
        "--tmpfs",
        "/home/openfoam/Foam-Agent",
        "--tmpfs",
        "/root",
        "--tmpfs",
        "/opt/openfoam10/tutorials:ro",
        "-v",
        f"{ROOT / 'src'}:/rsi/src:ro",
        "-v",
        f"{runtime}:/runtime:ro",
        "-v",
        f"{cfg['cases']}:/cases:ro",
        "-v",
        f"{work}:/workspace/task:rw",
        "-v",
        f"{agent}:/workspace/task/agent:rw",
        "-v",
        f"{ROOT / 'config/openfoam_env.sh'}:/etc/profile.d/foam-rsi.sh:ro",
        "-e",
        "BASH_ENV=/etc/profile.d/foam-rsi.sh",
        "-e",
        "PYTHONPATH=/rsi/src",
        "-w",
        "/workspace/task/case",
    ]
    if cfg.get("runtime_operations") == "aligned_1020":
        from rsi.staging import DEFAULT_ASSETS

        cmd += ["-v", f"{DEFAULT_ASSETS}:/runtime_assets:ro"]
    cmd += ["-v", f"{policy}:/policy:ro"]
    env = {"OPENAI_BASE_URL": route, "OPENAI_API_KEY": "local-route-only", "PYTHONUNBUFFERED": "1"}
    shell = openfoam_setup_script()
    if solver_script is None:
        shell += "exec python -m rsi.native_agent"
    else:
        cmd += ["-v", f"{solver_script}:/solver_agent.py:ro"]
        shell += "exec python /solver_agent.py"
    for k, v in env.items():
        cmd += ["-e", f"{k}={v}"]
    cmd += [cfg["image"], "-lc", shell]
    write(out / "status.json", {"state": "running", "task_id": key, "container": container})
    started = time.monotonic()
    try:
        rc = run_logged_command(cmd, agent / "console.log", cfg, cfg["task_timeout"])
    finally:
        remove_container(cfg, container)
    result = score_simulation(cfg, name, key, task, case, out)
    gateway.wait_for_output(out)
    usage = collect_usage((out / "api_calls").glob("*"))
    trajectory = read(agent / "agent_result.json") if (agent / "agent_result.json").exists() else {}
    compact_usages = [read(p) for p in (agent / "compact_calls").glob("*/usage.json")]
    compact_tokens = sum(
        (
            u.get("total_tokens", u.get("prompt_tokens", 0) + u.get("completion_tokens", 0))
            for u in compact_usages
            if u
        )
    )
    row = {
        "state": "finished",
        "task_id": key,
        "scaffold": scaffold,
        "agent_exit_code": rc,
        "score": result,
        "turns": usage["requests"],
        "agent_turns": trajectory.get("turns"),
        "compaction_calls": trajectory.get("compaction_calls", 0),
        "compaction_tokens": compact_tokens,
        "history_events": trajectory.get("history_events", 0),
        "tokens": usage["total_tokens"],
        "usage": usage,
        "usage_complete": usage["usage_complete"],
        "cost_complete": usage["cost_complete"],
        "tokens_are_lower_bound": usage["tokens_are_lower_bound"],
        "usage_missing_calls": usage["usage_missing_requests"],
        "seconds": time.monotonic() - started,
        "strict_context_eligible": not (out / "context_usage_violation.json").exists(),
    }
    if (out / "turn_budget.json").exists():
        row["turn_budget"] = read(out / "turn_budget.json")
        row["turns"] = row["turn_budget"]["turns"]
        row["model_requests"] = row["turn_budget"]["attempts"]
    write(out / "status.json", row)
    return row


def summarize(rows):
    completed = len(rows)
    rows = [
        r
        for r in rows
        if not r.get("excluded_from_metrics") and (not r.get("infra_retry_exhausted"))
    ]
    n = len(rows)
    return {
        "total": completed,
        "evaluated": n,
        "excluded_infra": completed - n,
        "token_basis": "final_attempt_only",
        "total_tokens": sum((r.get("final_attempt_tokens", r["tokens"]) for r in rows)),
        "executable": sum((bool(r["score"].get("runtime_pass")) for r in rows)),
        "passed": sum((bool(r["score"].get("passed")) for r in rows)),
        "executable_rate": sum((bool(r["score"].get("runtime_pass")) for r in rows)) / n
        if n
        else 0,
        "success_rate": sum((bool(r["score"].get("passed")) for r in rows)) / n if n else 0,
        "invalid_references": sum((not r["score"].get("reference_valid", False) for r in rows)),
        "compaction_calls": sum((r.get("compaction_calls", 0) for r in rows)),
        "native_compactions": sum((r.get("native_compactions", 0) for r in rows)),
        "compaction_tokens": sum((r.get("compaction_tokens", 0) for r in rows)),
        "mean_agent_turns": sum((r.get("agent_turns") or 0 for r in rows)) / n if n else 0,
        "mean_turns": sum((r["turns"] for r in rows)) / n if n else 0,
        "mean_tokens": sum((r.get("final_attempt_tokens", r["tokens"]) for r in rows)) / n
        if n
        else 0,
        "usage_missing_calls": sum((r["usage_missing_calls"] for r in rows)),
        "rate_limited_without_usage_requests": sum(
            (r.get("usage", {}).get("rate_limited_without_usage_requests", 0) for r in rows)
        ),
        "no_response_without_usage_requests": sum(
            (r.get("usage", {}).get("no_response_without_usage_requests", 0) for r in rows)
        ),
        "failed_without_usage_requests": sum(
            (r.get("usage", {}).get("failed_without_usage_requests", 0) for r in rows)
        ),
        "failed_generated_without_usage_requests": sum(
            (r.get("usage", {}).get("failed_generated_without_usage_requests", 0) for r in rows)
        ),
        "usage_complete": all(
            (r.get("usage_complete", not r["usage_missing_calls"]) for r in rows)
        ),
        "cost_complete": all(
            (cost_complete(r) and cost_complete(r.get("usage", {})) for r in rows)
        ),
        "tokens_are_lower_bound": any(
            (not cost_complete(r) or not cost_complete(r.get("usage", {})) for r in rows)
        ),
        "context_ineligible": sum((not r["strict_context_eligible"] for r in rows)),
    }


def evaluate(
    cfg,
    name,
    selection,
    scaffold,
    run_id,
    policy=None,
    dry=False,
    *,
    solver_script=None,
    prompt_guidance=None,
):
    if scaffold != "miniswe" or policy is None:
        raise ValueError("FoamRSI evaluation requires a mini-SWE harness policy")
    history = history_settings(cfg)
    from rsi.policy import policy_hash, validate_policy

    validate_policy(policy)
    tasks = dataset(name, selection)
    source_hash = digest(
        {
            p.relative_to(ROOT).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(
                list((ROOT / "src").rglob("*.py"))
                + list((ROOT / "runs/method").rglob("*.py"))
                + list((ROOT / "runs/prompts").rglob("*.md"))
            )
        }
    )
    manifest = {
        "source_hash": source_hash,
        "dataset": name,
        "selection": selection,
        "tasks": list(tasks),
        "task_hash": digest(tasks),
        "scaffold": scaffold,
        "config": cfg,
        "policy_hash": policy_hash(policy),
        "policy_source": str(policy.resolve()),
        "transport": "streaming; max 3 attempts; SDK retry disabled",
        "agent": "foamrsi-miniswe-native-tools-v1",
        "context_policy": history
        if history["mode"] != "full"
        else "128k estimate plus provider audit, no compaction",
        "network": "host; web/subagent tools disabled, bash networking possible",
        "task_paths": {
            "root": "/workspace/task",
            "prompt": "/workspace/task/prompt.txt",
            "case": "/workspace/task/case",
            "agent": "/workspace/task/agent",
        },
    }
    from rsi.runtime_identity import fingerprint

    manifest["fixed_runtime"] = fingerprint(cfg, name, selection)
    if cfg.get("runtime_operations") == "aligned_1020":
        from rsi.staging import asset_fingerprint, route_task

        route_task("")
        manifest["runtime_assets_hash"] = asset_fingerprint()
    from rsi.model_credentials import provider_model

    actual_model = provider_model(cfg["model"], root=ROOT)
    if actual_model != cfg["model"]:
        from rsi.common import credentials

        (endpoint, _) = credentials(cfg["model"])
        manifest["provider"] = {"model": actual_model, "base_url": endpoint + "/v1"}
    from rsi.result_layout import rollout_path

    experiment = rollout_path(ROOT, run_id, policy=policy is not None)
    if cfg.get("trajectory_generation_sampling") is not None:
        from rsi.multimodel import SPEC, assignment, validate_assignment
        from rsi.training_contract import is_evolution_split

        if (
            cfg["trajectory_generation_sampling"] != SPEC
            or not is_evolution_split(manifest)
        ):
            raise ValueError(
                "Multimodel trajectory generation requires all 33 evolution tasks"
            )
        saved = (
            read(experiment / "manifest.json") if (experiment / "manifest.json").exists() else None
        )
        if saved is not None and saved.get("model_assignment") is None:
            raise ValueError("Cannot resume single-model rollout as multimodel")
        saved_route = saved["model_assignment"] if saved else None
        fixed_path = os.getenv("RSI_TRAJECTORY_GENERATION_ASSIGNMENT_FILE")
        if fixed_path and os.getenv("RSI_METHOD") == "foamrsi":
            from rsi.multimodel import fixed_assignment

            manifest["model_assignment"] = fixed_assignment(tasks, fixed_path, saved_route, dry=dry)
        else:
            manifest["model_assignment"] = assignment(tasks, saved_route)
        validate_assignment(manifest)
    if dry:
        return manifest
    cases = Path(cfg["cases"])
    if len([p for p in cases.iterdir() if p.is_dir()]) != 248 or (cases / "INDEX.json").exists():
        raise ValueError("Expected 248 original cases with no generated INDEX")
    missing = [
        k
        for (k, t) in tasks.items()
        if not (
            storage_root(ROOT) / "artifacts/references" / name / digest(t) / "reference.json"
        ).exists()
    ]
    if missing:
        raise ValueError(
            f"Prepare {len(missing)} references before rollout: bash code/run.sh references"
        )
    invalid = [
        k
        for (k, t) in tasks.items()
        if not read(
            storage_root(ROOT) / "artifacts/references" / name / digest(t) / "reference.json"
        ).get("valid")
    ]
    if invalid:
        raise ValueError(f"Reference failures must be resolved before paid rollout: {invalid}")
    from rsi.result_layout import rollout_path

    experiment = rollout_path(ROOT, run_id, policy=policy is not None)
    if (experiment / "manifest.json").exists():
        if read(experiment / "manifest.json") != manifest:
            from rsi.runtime_transition import validate_retry_resume

            validate_retry_resume(
                read(experiment / "manifest.json"), manifest, cfg, experiment.parents[2]
            )
    else:
        if experiment.exists():
            raise ValueError("Output directory exists without manifest")
        write(experiment / "manifest.json", manifest)
    snapshot = experiment / "policy"
    if not snapshot.exists():
        shutil.copytree(policy, snapshot)
    policy = snapshot
    from functools import partial

    from rsi.task_retries import run_task_with_retries

    solve_task = partial(
        run_solver_task, solver_script=solver_script, prompt_guidance=prompt_guidance
    )
    run_one = partial(run_task_with_retries, solve_task)
    if cfg.get("trajectory_generation_sampling") is not None:
        from rsi.multimodel import run_tasks

        return run_tasks(
            cfg,
            name,
            tasks,
            scaffold,
            experiment,
            policy,
            manifest["model_assignment"],
            run_one,
            Gateway,
            summarize,
        )

    gateway = Gateway(
        model=cfg["model"],
        temperature=cfg.get("temperature", 0.6),
        stream_upstream_for_nonstream=False,
        preserve_native_parameters=False,
        embedding_model=None,
        max_output_tokens=cfg["max_output_tokens"],
        context_tokens=cfg["context_tokens"],
        reasoning_effort=None,
        max_turns_per_route=None,
    )
    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=cfg["workers"]) as pool:
            futures = [
                pool.submit(
                    run_one, cfg, name, k, t, scaffold, experiment / slug(k), gateway, policy
                )
                for (k, t) in tasks.items()
            ]
            rows = []
            for future in concurrent.futures.as_completed(futures):
                rows.append(future.result())
                write(experiment / "progress.json", summarize(rows))
        summary = summarize(rows)
        write(experiment / "summary.json", summary)
        return summary
    finally:
        gateway.shutdown()
        gateway.server_close()
