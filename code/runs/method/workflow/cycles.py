from rsi.result_layout import experiment_work

"""Run up to ten measured FoamRSI updates, stopping on two consecutive score declines."""
import argparse
import os
from pathlib import Path
import subprocess
import sys
import time

from rsi.common import ROOT, config, read, write, slug
from rsi.policy import policy_hash, validate_policy
from rsi.evolution_score import rollout_score, stopping_state


def parent_for(root, iteration):
    return (
        root / "Initial/.policy"
        if iteration == 1
        else root / f"Iteration_{iteration - 1}/candidate"
    )


def select_final_policy(root, stop, records):
    """Keep the latest version normally; roll back to measured best on early stop."""
    latest = records[-1]["iteration"]
    selected = stop["best_iteration"] if stop["stop"] else latest
    if selected is None:
        raise ValueError("Cannot roll back without a comparable measured policy")
    policy = parent_for(root, selected + 1)
    validate_policy(policy)
    expected = (
        read(root / "Iteration_1/Rollouts/train/manifest.json")["policy_hash"]
        if selected == 0
        else next(r["candidate_hash"] for r in records if r["iteration"] == selected)
    )
    actual = policy_hash(policy)
    if actual != expected:
        raise ValueError("Final policy differs from its measured version")
    link = root / "final_policy"
    temporary = root / ".final_policy.next"
    if link.exists() and not link.is_symlink():
        raise ValueError("final_policy must be a managed symlink, not a directory")
    if temporary.is_symlink():
        temporary.unlink()
    temporary.symlink_to(os.path.relpath(policy, root), target_is_directory=True)
    os.replace(temporary, link)
    selection = {
        "selected_iteration": selected,
        "latest_iteration": latest,
        "rolled_back": selected != latest,
        "policy_hash": actual,
        "policy_source": str(policy),
        "final_policy": str(link),
        "reason": stop["reason"] or "round_limit",
    }
    write(root / "final_selection.json", selection)
    return selection


def validate_cycle(root, iteration):
    """A completion marker alone cannot skip an absent or mismatched rollout."""
    current = root / f"Iteration_{iteration}"
    candidate = current / "candidate"
    parent = parent_for(root, iteration)
    for policy in (parent, candidate):
        validate_policy(policy)
    from rsi.history import settings as history_settings

    before = read(current / "Rollouts/train/manifest.json")
    after_dir = root / f"Iteration_{iteration + 1}/Rollouts/train"
    after = read(after_dir / "manifest.json")
    if before["policy_hash"] != policy_hash(parent) or after["policy_hash"] != policy_hash(
        candidate
    ):
        raise ValueError("Generation policy and rollout identity differ")
    for manifest in (before, after):
        from rsi.runtime_transition import validate_rollout

        validate_rollout(manifest, config(), root)
        if manifest.get("agent") != "foamrsi-miniswe-native-tools-v1":
            raise ValueError("Cycle rollouts must use the native miniSWE runtime")
        if history_settings(manifest.get("config", {})) != history_settings(config()):
            raise ValueError("Cycle history configuration differs from the selected method")
        from rsi.training_contract import validate_training_manifest

        validate_training_manifest(manifest)
    if before["task_hash"] != after["task_hash"]:
        raise ValueError("Training dataset changed between generations")
    for task in after["tasks"]:
        if read(after_dir / slug(task) / "status.json").get("state") != "finished":
            raise ValueError("Candidate rollout has unfinished tasks: " + task)
    metrics = read(after_dir / "summary.json")
    from rsi.rollout_health import rollout_issues

    if rollout_issues(after_dir):
        raise ValueError("Candidate evaluation has unresolved infrastructure failures")
    if metrics["total"] != len(after["tasks"]):
        raise ValueError("Candidate rollout summary is incomplete")
    result = read(current / "evolution_result.json")
    return {
        "iteration": iteration,
        "parent_hash": policy_hash(parent),
        "candidate_hash": policy_hash(candidate),
        "metrics": metrics,
        "changes": len(result["proposal"]["changes"]),
        "length": result["proposal"]["length"],
        "evolution_usage": result.get("usage", {}),
    }


def cycle_stopping_state(root, baseline, records):
    state = stopping_state(baseline, records)
    if read(Path(root) / "experiment.json").get("early_stopping_enabled") is False:
        state.update(stop=False, reason=None, early_stopping_enabled=False)
    return state


def write_report(root, records):
    from rsi.harnesses import export_experiment

    export_experiment(root, runtime_root=ROOT)
    baseline = read(root / "Iteration_1/trajectory_generation_metrics.json")
    rows = [("Initial (reused)", baseline, 0)] + [
        (f"Update {r['iteration']}", r["metrics"], r["changes"]) for r in records
    ]
    lines = [
        "# FoamRSI chained updates",
        "",
        "| Policy | Passed | Executable | Mean turns | Rollout tokens (M) | Changes | Missing usage | Invalid references | Score |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for label, m, changes in rows:
        score = rollout_score(m)["score"]
        display = f"{score:.6f}" if score is not None else "unavailable"
        lines.append(
            f"| {label} | {m['passed']}/{m['total']} | {m['executable']} | "
            f"{m['mean_turns']:.2f} | {m['mean_tokens'] * m['total'] / 1e6:.3f} | "
            f"{changes} | {m['usage_missing_calls']} | {m['invalid_references']} | {display} |"
        )
    stop = cycle_stopping_state(root, baseline, records)
    lines += [
        "",
        "Score = success rate / sqrt(1 + mean tokens / 1,000,000). "
        "Stop after two consecutive strict decreases relative to the immediately preceding rollout. "
        "A tie, improvement or incomplete-usage gap resets the streak.",
        f"Consecutive decreases: {stop['consecutive_decreases']}; early stop: {stop['stop']}.",
    ]
    if (root / "runtime_accounting_transition.json").exists():
        lines += [
            "",
            "Usage-accounting code was repaired after the initial rollout. Historical missing usage cannot be recovered; token totals are incomplete wherever missing usage is flagged. This version transition is recorded in runtime_accounting_transition.json.",
        ]
    if (root / "historical_baseline_reuse.json").exists():
        lines += [
            "",
            "The initial rollout is reused historical reflection evidence from before the transport repair. "
            "It is excluded from score comparisons and final-policy rollback selection. "
            "Only subsequent rollouts share the current runtime; do not attribute the first before/after difference to policy alone.",
        ]
    if read(root / "experiment.json").get("early_stopping_enabled") is False:
        lines += [
            "",
            "This experiment explicitly runs four updates; score-based early stopping is disabled. Operational anomaly stops remain enabled.",
        ]
    lines += [
        "",
        "Every update uses the preceding policy and its complete training rollout. "
        "The initial rollout is reused and is excluded from newly incurred token totals. "
        "Each candidate is retained and measured; training scores alone do not establish generalization. "
        "Rollout token totals include cached input; missing usage remains uncounted and explicitly flagged.",
        "",
    ]
    if (root / "final_selection.json").exists():
        selected = read(root / "final_selection.json")
        lines += [
            f"Final policy: {selected['final_policy']} (update {selected['selected_iteration']}; "
            f"rolled back: {selected['rolled_back']}).",
            "",
        ]
    (root / "RESULTS.md").write_text("\n".join(lines))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--experiment", required=True)
    parser.add_argument(
        "--rounds",
        type=int,
        default=10,
        help="Maximum updates (default 10); two score declines stop earlier",
    )
    parser.add_argument("--workers", type=int, default=config().get("workers", 15))
    parser.add_argument(
        "--reflection-workers", type=int, default=config().get("reflection_workers", 15)
    )
    args = parser.parse_args()
    cfg = config()
    if not 1 <= args.rounds <= cfg.get("max_iterations", 10):
        parser.error("rounds exceeds the configured experiment limit")
    if not 1 <= args.workers <= 36 or not 1 <= args.reflection_workers <= 36:
        parser.error("workers must be between 1 and 36")
    if Path(args.experiment).name != args.experiment:
        parser.error("experiment must be a single directory name")
    root = experiment_work(ROOT, args.experiment)
    if not root.is_dir():
        raise ValueError("Prepare experiment before starting")
    status = {
        "method": "foamrsi",
        "requested_rounds": args.rounds,
        "completed_rounds": 0,
        "stage": "running",
        "started_at": time.time(),
        "records": [],
    }
    baseline_path = root / "Iteration_1/Rollouts/train/summary.json"
    baseline = read(baseline_path)
    from rsi.runtime_transition import historical_baseline

    baseline = historical_baseline(root, baseline)
    env = dict(os.environ, RSI_METHOD="foamrsi", PYTHONPATH=str(ROOT / "src"), PYTHONUNBUFFERED="1")
    try:
        for iteration in range(1, args.rounds + 1):
            status["active_iteration"] = iteration
            write(root / "cycles_status.json", status)
            marker = root / f"Iteration_{iteration}/cycle_status.json"
            if not marker.exists() or read(marker).get("stage") != "complete":
                command = [
                    sys.executable,
                    "-u",
                    "-m",
                    "rsi.supervise",
                    "--experiment",
                    args.experiment,
                    "--iteration",
                    str(iteration),
                    "--workers",
                    str(args.workers),
                    "--reflection-workers",
                    str(args.reflection_workers),
                ]
                if all(
                    (root / f"Iteration_{iteration}" / name).exists()
                    for name in (
                        "candidate",
                        "evolution_result.json",
                        "trajectory_reflection_result.json",
                    )
                ):
                    command += ["--start-at", "trajectory_generation"]
                # The supervisor owns all task/process retry budgets. Do not retry it here.
                subprocess.run(command, cwd=ROOT, env=env, check=True)
            status["records"].append(validate_cycle(root, iteration))
            status["completed_rounds"] = iteration
            stop = cycle_stopping_state(root, baseline, status["records"])
            status["early_stopping"] = stop
            write(root / "early_stopping.json", stop)
            write(root / "Iteration_1/trajectory_generation_score.json", stop["history"][0])
            write(
                root / f"Iteration_{iteration + 1}/trajectory_generation_score.json",
                stop["history"][-1],
            )
            write(root / "cycles_status.json", status)
            write_report(root, status["records"])
            print(
                f"Completed FoamRSI update {iteration}/{args.rounds}; score={stop['history'][-1]['score']}; consecutive decreases={stop['consecutive_decreases']}",
                flush=True,
            )
            if stop["stop"]:
                break
        selection = select_final_policy(root, stop, status["records"])
        status.update(
            stage="complete",
            finished_at=time.time(),
            stopped_early=stop["stop"],
            final_selection=selection,
            stop_reason=stop["reason"] or "round_limit",
        )
        write_report(root, status["records"])
        write(root / "cycles_result.json", status)
    except BaseException as error:
        status.update(
            stage="failed", error=f"{type(error).__name__}: {error}", finished_at=time.time()
        )
        raise
    finally:
        write(root / "cycles_status.json", status)


if __name__ == "__main__":
    main()
