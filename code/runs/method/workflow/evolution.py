"""Case initialization, training-only reflection, integration and version selection."""

import json
from pathlib import Path
import re
import shutil
import numpy as np
from rsi.common import ROOT, dataset, digest, read, safe_path, slug, write
from rsi.cc_evolver import CCClient, collect_result
from rsi.generation_model import generation_model, generation_config
from rsi.prompt_templates import prompt_text
from rsi.policy import apply_candidate, policy_files, policy_hash, validate_policy
from rsi.runner import evaluate


def client(cfg, path):
    return CCClient(cfg, path)


def case_fingerprint(path):
    import hashlib

    rows = []
    for file in sorted(path.rglob("*")):
        if file.is_symlink():
            if not file.resolve().is_relative_to(path.resolve()):
                raise ValueError("Case symlink points outside allowed case directory: " + str(file))
        if file.is_file():
            h = hashlib.sha256()
            with file.open("rb") as source:
                for block in iter(lambda: source.read(1024 * 1024), b""):
                    h.update(block)
            rows.append((file.relative_to(path).as_posix(), h.hexdigest()))
    return digest(rows)


def experiment_root(cfg, create=False):
    from datetime import datetime, timezone
    from rsi.result_layout import experiment_work

    name = cfg.get("experiment")
    if not name and create:
        name = "foamrsi_" + datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    path = experiment_work(ROOT, name)
    name = path.name
    if create:
        from rsi.runtime_identity import fingerprint

        path.mkdir(parents=True, exist_ok=True)
        identity = {
            "method": "foamrsi",
            "history_mode": cfg["history_mode"],
            "history_trigger_tokens": cfg.get("history_trigger_tokens", 24000),
            "experiment": name,
            "model": cfg["model"],
            "evolution_scaffold": "cc",
            "effort": cfg["evolution_effort"],
            "evolution_model": generation_model(cfg),
            "embedding_model": cfg["embedding_model"],
            "base_agent_hash": digest(
                {
                    p.relative_to(ROOT).as_posix(): p.read_text()
                    for p in [
                        *sorted((ROOT / "src/minisweagent").rglob("*.py")),
                        ROOT / "src/rsi/agent/native_agent.py",
                        ROOT / "src/rsi/agent/native_tools.py",
                    ]
                }
            ),
            "max_iterations": cfg.get("max_iterations", 10),
            "cases": cfg["cases"],
            "fixed_runtime": fingerprint(cfg),
        }
        if (path / "experiment.json").exists() and read(path / "experiment.json") != identity:
            raise ValueError("Experiment identity or frozen miniSWE base changed")
        write(path / "experiment.json", identity)
    return path


def publish_policy(policy, folder):
    """Human-readable complete snapshot; .policy is the runtime-compatible copy."""
    validate_policy(policy)
    skills = folder / "Skills"
    (skills / "General_Skill").mkdir(parents=True, exist_ok=True)
    (skills / "Domain_Skills").mkdir(exist_ok=True)
    (folder / "Agent").mkdir(exist_ok=True)
    for file in (policy / "skills").glob("*.md"):
        target = (
            skills / "General_Skill" / file.name
            if file.name == "general.md"
            else (
                skills / file.name
                if file.name == "index.md"
                else skills / "Domain_Skills" / file.name
            )
        )
        shutil.copy2(file, target)
    if (policy / "tools").exists():
        shutil.copytree(policy / "tools", folder / "Agent/tools", dirs_exist_ok=True)
    write(
        folder / "policy_manifest.json",
        {
            "hash": policy_hash(policy),
            "runtime_policy": str(policy),
            "base_agent": "fixed src/minisweagent; RSI adapter src/rsi/agent/native_agent.py",
        },
    )


def normalize_caption(value):
    fields = {"physics", "solver", "geometry_and_boundaries"}
    if not isinstance(value, dict) or set(value) != fields:
        raise ValueError("Caption must contain exactly physics, solver, geometry_and_boundaries")
    if not all(isinstance(v, str) and v.strip() for v in value.values()):
        raise ValueError("Caption fields must be nonempty strings")
    return value


def captions(cfg, limit=None):
    cfg = cfg | {"evolution_max_turns": cfg.get("cc_max_turns", 80)}
    out = experiment_root(cfg, True) / "Initial/Captions"
    out.mkdir(parents=True, exist_ok=True)
    cfg = generation_config(cfg)
    cases = sorted(p for p in Path(cfg["cases"]).iterdir() if p.is_dir())
    if len(cases) != 248:
        raise ValueError("Expected 248 original cases")
    if cfg.get("caption_cases"):
        wanted = set(cfg["caption_cases"])
        if not wanted.issubset({p.name for p in cases}):
            raise ValueError("Unknown requested case")
        cases = [p for p in cases if p.name in wanted]
    if limit:
        cases = cases[:limit]
    accepted_prompt_hashes = {digest(prompt_text("case_captioning"))}
    migration = out.parent.parent / "output_path_migration.json"
    if migration.exists():
        row = read(migration)
        if row.get("new_prompt_hash") in accepted_prompt_hashes:
            accepted_prompt_hashes.update(row.get("compatible_prior_prompt_hashes", []))

    def one(case):
        fingerprint = case_fingerprint(case)
        dest = out / (case.name + ".json")
        if dest.exists():
            previous = read(dest)
            if (
                previous["source_hash"] != fingerprint
                or previous["model"] != cfg["model"]
                or previous.get("scaffold") != "cc"
                or previous.get("effort") != cfg["evolution_effort"]
                or previous.get("prompt_hash") not in accepted_prompt_hashes
            ):
                raise ValueError("Caption source/model changed; use a new initialization version")
            return
        prompt = prompt_text("case_captioning").replace("{case_path}", str(case.resolve()))
        caption = None
        for saved in sorted((out / "calls" / case.name).glob("*/result.json"), reverse=True):
            meta = read(saved.parent / "manifest.json")
            if (
                meta.get("prompt_hash") == digest(prompt)
                and meta.get("model") == cfg["model"]
                and meta.get("effort") == cfg["evolution_effort"]
            ):
                caption = read(saved)
                break
        if caption is None:
            c = client(cfg, out / "calls" / case.name)
            try:
                caption = c.json(prompt, read_dirs=[case], validator=normalize_caption)
            finally:
                c.client.close()
        caption = normalize_caption(caption)
        fingerprint = case_fingerprint(case)
        write(
            dest,
            {
                "case": case.name,
                "source_hash": fingerprint,
                "model": cfg["model"],
                "scaffold": "cc",
                "effort": cfg["evolution_effort"],
                "prompt_hash": digest(prompt_text("case_captioning")),
                "schema": "caption3-v1",
                "input_mode": "case_directory",
                "case_path": str(case.resolve()),
                "caption": caption,
            },
        )

    from concurrent.futures import ThreadPoolExecutor, as_completed

    errors = []
    workers = cfg.get("caption_workers", 12)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        # Stop scheduling additional batches on the first failed batch.
        for start in range(0, len(cases), workers):
            futures = {pool.submit(one, case): case.name for case in cases[start : start + workers]}
            for future in as_completed(futures):
                name = futures[future]
                try:
                    future.result()
                except Exception as exc:
                    errors.append({"case": name, "error": str(exc)})
                progress = {
                    "completed": len(list(out.glob("*.json"))),
                    "expected": 248,
                    "errors": errors,
                }
                write(out.parent / "caption_progress.json", progress)
                print(json.dumps({"case": name, **progress}, ensure_ascii=False), flush=True)
            if errors:
                break
    if errors:
        raise RuntimeError(
            f"{len(errors)} caption failures; completed captions retained; see caption_progress.json"
        )
    return {"completed": len(list(out.glob("*.json"))), "expected": 248, "output": str(out)}


from rsi.clustering import cluster_captions


def initialize(cfg):
    from rsi.initial_skills import generate

    return generate(cfg)


def evidence(run_id, cfg=None):
    from rsi.result_layout import rollout_path

    path = rollout_path(ROOT, run_id, policy=True)
    meta = read(path / "manifest.json")
    from rsi.training_contract import validate_training_manifest

    questions = validate_training_manifest(meta)
    from rsi.common import config as current_config
    from rsi.history import settings as history_settings

    expected = history_settings(cfg or current_config())
    if history_settings(meta.get("config", {})) != expected:
        raise ValueError(
            "Training evidence uses a different history strategy; generate a new rollout"
        )
    if meta.get("agent") != "foamrsi-miniswe-native-tools-v1":
        raise ValueError(
            "Training evidence must use the native miniSWE runtime; generate a new rollout"
        )
    from rsi.runtime_transition import validate_rollout

    validate_rollout(meta, cfg or current_config(), path.parents[2])
    rows = []
    excluded = []
    from rsi.evidence_quality import infrastructure_failure

    for key in meta["tasks"]:
        d = path / slug(key)
        status = read(d / "status.json")
        if status.get("state") != "finished":
            raise ValueError("Unfinished training task: " + key)
        reason = infrastructure_failure(status)
        if reason:
            excluded.append({"task_id": key, "reason": reason})
            continue
        trajectory = d / "agent/trajectory.json"
        agent_result = d / "agent/agent_result.json"
        from collections import Counter

        transport_errors = Counter()
        unreadable = 0
        for file in (d / "api_calls").glob("*/status.json"):
            try:
                record = read(file)
            except (ValueError, OSError):
                unreadable += 1
                continue
            if not record.get("ok"):
                transport_errors[
                    str(
                        record.get("reason")
                        or record.get("error_type")
                        or record.get("error", "unknown")
                    )[:500]
                ] += 1
        recovery = []
        if not trajectory.is_file():
            raise ValueError(
                "Full chronological trajectory is required for trajectory reflection: " + str(d)
            )
        agent_status = None
        if agent_result.exists():
            try:
                agent_status = read(agent_result).get("status")
            except (ValueError, OSError):
                pass
        reason = infrastructure_failure(status, agent_status)
        if reason:
            excluded.append({"task_id": key, "reason": reason})
            continue
        rows.append(
            {
                "task_id": key,
                "model": status.get("model", meta["config"]["model"]),
                "question": questions[key]["usr_requirement"],
                "outcome": "success" if status["score"].get("passed") else "failure",
                "score": status["score"],
                "turns": status["turns"],
                "tokens": status.get("final_attempt_tokens", status["tokens"]),
                "agent_exit_code": status.get("agent_exit_code"),
                "agent_status": agent_status,
                "execution_limits": {
                    k: meta["config"].get(k)
                    for k in [
                        "max_turns",
                        "task_timeout",
                        "context_tokens",
                        "max_output_tokens",
                        "history_mode",
                        "history_trigger_tokens",
                    ]
                },
                "task_elapsed_seconds": status.get("final_attempt_seconds", status.get("seconds")),
                "transport_errors": dict(transport_errors),
                "unreadable_api_records": unreadable,
                "trajectory_path": str(trajectory) if trajectory.exists() else None,
                "recovery_files": recovery,
                "agent_directory": str(d / "agent"),
                "candidate_case_directory": str(d / "workspace/case"),
            }
        )
    write(
        path / "evolution_exclusions.json",
        {
            "excluded": excluded,
            "eligible_tasks": len(rows),
            "rule": "Exclude infrastructure outcomes before Resolution-aware Trajectory Reflection sampling and Collaborative Harness Evolution evidence",
        },
    )
    return rows


def resolve_iteration(version="latest", cfg=None):
    """Load the published current harness, including the explicit manual best."""
    from rsi.result_layout import current

    root = current(ROOT)
    if version == "best":
        folder = root / "best"
    else:
        if version == "latest":
            values = [int(p.name.split("_")[1]) for p in root.glob("iteration_*") if p.is_dir()]
            if not values:
                raise ValueError("No published current RSI harness")
            number = max(values)
        else:
            number = 0 if version == "initial" else int(version)
        folder = root / f"iteration_{number}"
    from rsi.harness_entry import load_harness

    return load_harness(folder)[2]
