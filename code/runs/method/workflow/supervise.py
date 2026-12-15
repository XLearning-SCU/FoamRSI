from rsi.result_layout import experiment_work

"""Run bounded Resolution-aware Trajectory Reflection, Collaborative Harness Evolution, then one rollout with bounded crash recovery."""
import argparse
import json
import os
from pathlib import Path
import shutil
import signal
import stat
import subprocess
import sys
import time
from rsi.common import ROOT, config, read, write, slug
from rsi.policy import validate_policy, policy_hash
from rsi.evolution_pipeline import EVOLUTION_LIMITS, usage_for


def observable_activity(root, patterns, fixed_paths=(), previous=0.0):
    """Poll activity without failing when a running agent removes a path."""
    latest = previous

    def observe(path):
        nonlocal latest
        try:
            info = path.stat()
        except OSError:
            return
        if stat.S_ISREG(info.st_mode):
            latest = max(latest, info.st_mtime)

    for path in fixed_paths:
        observe(path)
    for pattern in patterns:
        try:
            for path in root.glob(pattern):
                observe(path)
        except OSError:
            # Glob traversal can race directory cleanup as well as file removal.
            continue
    return latest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--experiment", required=True)
    parser.add_argument("--workers", type=int, default=config().get("workers", 15))
    parser.add_argument(
        "--reflection-workers", type=int, default=config().get("reflection_workers", 15)
    )
    parser.add_argument("--iteration", type=int, default=1)
    parser.add_argument(
        "--start-at",
        choices=["trajectory_reflection", "trajectory_generation"],
        default="trajectory_reflection",
    )
    args = parser.parse_args()
    if not 1 <= args.workers <= 36 or not 1 <= args.reflection_workers <= 36:
        parser.error("workers must be between 1 and 36")
    if args.iteration < 1:
        parser.error("iteration must be positive")
    cfg = config()
    root = experiment_work(ROOT, args.experiment)
    if not root.is_dir():
        raise ValueError("Prepare experiment before starting")
    initial = (
        root / "Initial/.policy"
        if args.iteration == 1
        else root / f"Iteration_{args.iteration - 1}/candidate"
    )
    round1 = root / f"Iteration_{args.iteration}"
    round2 = root / f"Iteration_{args.iteration + 1}"
    validate_policy(initial)
    from rsi.history import settings as history_settings

    parent_manifest = read(round1 / "Rollouts/train/manifest.json")
    from rsi.training_contract import (
        TRAINING_DATASET,
        validate_training_manifest,
    )

    validate_training_manifest(parent_manifest)
    from rsi.runtime_transition import validate_rollout, validate_experiment

    validate_experiment(root, cfg)
    validate_rollout(parent_manifest, cfg, root)
    from rsi.rollout_health import rollout_issues

    parent_issues = rollout_issues(round1 / "Rollouts/train")
    if parent_issues:
        raise ValueError(
            "Parent evaluation has unresolved infrastructure failures: " + repr(parent_issues)
        )
    if history_settings(parent_manifest.get("config", {})) != history_settings(cfg):
        raise ValueError("Initial rollout must use the same FoamRSI history strategy")
    parent_metrics = read(round1 / "Rollouts/train/summary.json")
    if args.iteration == 1:
        from rsi.runtime_transition import historical_baseline

        parent_metrics = historical_baseline(root, parent_metrics)
    if parent_metrics.get("total") != len(parent_manifest["tasks"]):
        raise ValueError("Complete all initial training tasks before evolution")
    write(round1 / "trajectory_generation_metrics.json", parent_metrics)
    status = {
        "method": "foamrsi",
        "stage": "starting",
        "attempts": [],
        "workers": args.workers,
        "reflection_workers": args.reflection_workers,
        "candidate_evaluated": False,
        "iteration": args.iteration,
    }
    status_path = root / "status.json"
    if status_path.exists():
        previous = read(status_path)
        if previous.get("method") not in (None, "foamrsi"):
            raise ValueError(
                "Experiment belongs to another RSI method; use a separate FoamRSI experiment"
            )
        status["attempts"] = previous.get("attempts", [])
    work = root / ".supervision"
    work.mkdir(exist_ok=True)
    env = dict(os.environ, RSI_METHOD="foamrsi", PYTHONPATH=str(ROOT / "src"), PYTHONUNBUFFERED="1")
    run1 = f"{root.name}/{round1.name}/Rollouts/train"
    run2 = f"{root.name}/{round2.name}/Rollouts/train"
    common = [
        "--parent",
        str(initial),
        "--run-id",
        run1,
        "--output",
        str(round1),
        "--reflection-workers",
        str(args.reflection_workers),
    ]
    stages = [
        (
            "trajectory_reflection",
            [sys.executable, "-m", "rsi.evolution_cli", "trajectory_reflection"] + common,
        ),
        (
            "harness_evolution",
            [sys.executable, "-m", "rsi.evolution_cli", "harness_evolution"] + common,
        ),
        (
            "trajectory_generation",
            [
                sys.executable,
                "-m",
                "rsi.cli",
                "generate-trajectories",
                "--dataset",
                TRAINING_DATASET,
                "--scaffold",
                "miniswe",
                "--policy",
                str(round1 / "candidate"),
                "--method",
                "foamrsi",
                "--run-id",
                run2,
                "--workers",
                str(args.workers),
            ],
        ),
    ]

    def stop(process):
        try:
            os.killpg(process.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        # CC sessions use their own process groups. Stop only this experiment's sessions.
        for proc in Path("/proc").iterdir():
            if not proc.name.isdigit():
                continue
            try:
                cmd = (proc / "cmdline").read_bytes().split(b"\0")
                if (
                    cmd
                    and cmd[0].endswith(b"/claude")
                    and any(str(root).encode() in x for x in cmd)
                ):
                    os.killpg(int(proc.name), signal.SIGTERM)
            except (OSError, ProcessLookupError):
                pass
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
            process.wait()
        docker = [cfg["docker_bin"], "--host", cfg["docker_host"]]
        listing = subprocess.run(
            docker + ["ps", "-a", "--format", "{{.Names}}"], capture_output=True, text=True
        )
        names = [
            n
            for n in listing.stdout.splitlines()
            if n.startswith(f"rsi-miniswe-{process.pid}-")
            or n.startswith(f"rsi-grade-{process.pid}-")
        ]
        if names:
            subprocess.run(
                docker + ["rm", "-f"] + names, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
            )

    try:
        for stage, cmd in stages:
            if args.start_at == "trajectory_generation" and stage != "trajectory_generation":
                continue
            status["stage"] = stage
            write(status_path, status)
            if stage == "trajectory_generation":
                validate_policy(round1 / "candidate")
                proposal = read(round1 / "evolution_result.json")["proposal"]
                if len(proposal["changes"]) > EVOLUTION_LIMITS["integrated_changes"]:
                    raise ValueError("Candidate exceeds the independent-change budget")
                from rsi.evolution_pipeline import validate_change_budgets

                validate_change_budgets(proposal)
                round2.mkdir(exist_ok=True)
            max_attempts = (
                (int(cfg.get("cc_max_retries", 2)) + 1)
                if stage in ("trajectory_reflection", "harness_evolution")
                else 3
            )
            for attempt in range(1, max_attempts + 1):
                log = work / f"{stage}.log"
                started = time.time()
                last_active = started
                with log.open("w") as out:
                    process = subprocess.Popen(
                        cmd,
                        cwd=ROOT,
                        env=env,
                        stdout=out,
                        stderr=subprocess.STDOUT,
                        start_new_session=True,
                    )
                    reason = None
                    while process.poll() is None:
                        time.sleep(30)
                        if stage in ("trajectory_reflection", "harness_evolution"):
                            patterns = [
                                f"{round1.name}/.evolution_work/calls/*/*/api_calls/*/response.sse"
                            ]
                        else:
                            patterns = [
                                f"{round2.name}/Rollouts/train/*/api_calls/*/response.sse",
                                f"{round2.name}/Rollouts/train/*/score.log",
                                f"{round2.name}/Rollouts/train/*/agent/trajectory.json",
                            ]
                        last_active = observable_activity(
                            root,
                            patterns,
                            [log, round2 / "Rollouts/train/progress.json"],
                            last_active,
                        )
                        status["heartbeat"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
                        status["active_attempt"] = attempt
                        status["child_pid"] = process.pid
                        write(status_path, status)
                        if time.time() - last_active > 1800 or time.time() - started > 12 * 3600:
                            reason = (
                                "No observable progress for 30 minutes or stage exceeded 12 hours"
                            )
                            stop(process)
                            break
                record = {
                    "iteration": args.iteration,
                    "stage": stage,
                    "attempt": attempt,
                    "exit_code": process.returncode,
                    "seconds": round(time.time() - started),
                }
                if reason:
                    record["error"] = reason
                health_issues = {}
                if stage == "trajectory_generation" and process.returncode == 0:
                    health_issues = rollout_issues(round2 / "Rollouts/train")
                    if health_issues:
                        record["infrastructure_issues"] = health_issues
                        record["error"] = "Evaluation incomplete due to infrastructure failures"
                        # Each task already consumed its persistent three-attempt budget.
                        # Do not reset that budget through an outer batch retry.
                        status["attempts"].append(record)
                        write(status_path, status)
                        raise RuntimeError(
                            "Infrastructure failures remain after per-task retries; evidence retained"
                        )
                if process.returncode == 0 and not health_issues:
                    status["attempts"].append(record)
                    write(status_path, status)
                    break
                record["error"] = record.get("error") or log.read_text(errors="replace")[-2000:]
                retryable = True
                if stage in ("trajectory_reflection", "harness_evolution"):
                    failures = [
                        read(path)
                        for path in sorted((round1 / ".evolution_work/failures").glob("*.json"))
                    ]
                    record["evolution_failures"] = failures
                    retryable = not any(failure.get("retryable") is False for failure in failures)
                    record["retryable"] = retryable
                    calls = round1 / ".evolution_work/calls"
                    record["discarded_call_usage"] = (
                        {p.name: usage_for(p) for p in calls.iterdir()} if calls.exists() else {}
                    )
                    cached_metric = round1 / ".evolution_work/usage/integration.json"
                    if stage == "harness_evolution" and cached_metric.exists():
                        record["discarded_call_usage"]["integration"] = read(cached_metric)
                    # Retain failed CC calls and staged files for diagnosis; retry journals bound cost.
                    if stage == "harness_evolution":
                        for p in [
                            round1 / ".evolution_work/results/integration.json",
                            round1 / ".evolution_work/usage/integration.json",
                        ]:
                            p.unlink(missing_ok=True)
                        shutil.rmtree(round1 / "candidate", ignore_errors=True)
                else:
                    stop(process)
                    # Keep interrupted task folders and persistent .task_retries journals.
                    # The per-task wrapper archives partial evidence and charges the attempt
                    # on resumption; deleting it here would reset the retry budget.
                status["attempts"].append(record)
                write(status_path, status)
                if not retryable:
                    raise RuntimeError(
                        f"{stage} has a non-retryable failure or exhausted CC retry budget; "
                        "completed results retained for compatible resumption"
                    )
                if attempt == max_attempts:
                    raise RuntimeError(
                        f"{stage} failed after {max_attempts} attempts; completed evidence retained"
                    )
                time.sleep(30)
            if stage == "trajectory_reflection":
                groups = read(round1 / "trajectory_reflection_result.json")["group_summaries"]
                from rsi.evolution_pipeline import validate_group

                for group in groups:
                    validate_group(group, group["group"], group["task_ids"])
                counts = [
                    len(g["skill_recommendations"]) + len(g["tool_recommendations"]) for g in groups
                ]
                if (
                    len(groups) != 2
                    or {g["group"] for g in groups} != {"success", "failure"}
                    or any(n > EVOLUTION_LIMITS["candidates_per_group"] for n in counts)
                ):
                    raise ValueError(
                        "Resolution-aware Trajectory Reflection exceeds the outcome-group candidate budget"
                    )
        metrics = read(round2 / "Rollouts/train/summary.json")
        write(round2 / "trajectory_generation_metrics.json", metrics)
        old = read(round1 / "trajectory_generation_metrics.json")
        proposal = read(round1 / "evolution_result.json")["proposal"]
        comparison = {
            "initial": old,
            "candidate": metrics,
            "changes": proposal["changes"],
            "length": proposal["length"],
            "note": "Training-set comparison only. Initial infrastructure and missing-usage flags remain visible; no generalization claim.",
        }
        write(root / "comparison.json", comparison)
        write(round1 / "comparison.json", comparison)
        (root / "RESULTS.md").write_text(
            "# FoamRSI: Experience-first update\n\n"
            "Resolution-aware Trajectory Reflection extracted task-level lessons before forming skill and agent candidates. Collaborative Harness Evolution integrated the selected changes; the following Trajectory Generation evaluated the candidate on all training tasks. See the experiment records for parent-policy and rollout provenance.\n\n"
            "| Metric | Parent | candidate |\n|---|---:|---:|\n"
            + "".join(
                f"| {k} | {old[k]} | {metrics[k]} |\n"
                for k in [
                    "total",
                    "executable",
                    "passed",
                    "mean_tokens",
                    "mean_turns",
                    "invalid_references",
                    "usage_missing_calls",
                    "context_ineligible",
                ]
            )
            + "\nPolicy changes: "
            + str(len(proposal["changes"]))
            + ". Net additional words: "
            + str(proposal["length"]["net_words"])
            + ".\n\n"
            "These are training results, not held-out generalization. Infrastructure flags and incomplete usage prevent a clean causal attribution.\n"
        )
        status.update(
            stage="complete",
            candidate_evaluated=True,
            metrics=metrics,
            changes=len(proposal["changes"]),
            length=proposal["length"],
        )
    except BaseException as error:
        status.update(stage="failed", error=f"{type(error).__name__}: {error}")
        raise
    finally:
        status.pop("child_pid", None)
        write(status_path, status)
        write(round1 / "cycle_status.json", status)
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    main()
