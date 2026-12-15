"""FoamRSI: per-task Resolution-aware Trajectory Reflection with success/failure synthesis, then Collaborative Harness Evolution integration."""

import argparse
from pathlib import Path
from rsi.common import config, read, ROOT
from rsi.evolution import evidence, prompt_text
from rsi.evolution_pipeline import generate
from rsi.policy import policy_hash


def run(cfg, parent, run_id, output, stage):
    parent = Path(parent).resolve()
    output = Path(output).resolve()
    from rsi.result_layout import rollout_path

    meta = read(rollout_path(ROOT, run_id, policy=True) / "manifest.json")
    if meta["policy_hash"] != policy_hash(parent):
        raise ValueError("Rollout parent and supplied policy differ")
    if stage == "harness_evolution" and not (output / "trajectory_reflection_result.json").exists():
        raise ValueError(
            "Complete Resolution-aware Trajectory Reflection before Collaborative Harness Evolution"
        )
    return generate(
        cfg,
        parent,
        evidence(run_id, cfg),
        output,
        prompt_text,
        stop_after_trajectory_reflection=stage == "trajectory_reflection",
    )


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("stage", choices=["trajectory_reflection", "harness_evolution"])
    p.add_argument("--parent", type=Path, required=True)
    p.add_argument("--run-id", required=True)
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--reflection-workers", type=int, default=config().get("reflection_workers", 15))
    p.add_argument(
        "--reuse-task-reviews",
        type=Path,
        help="Reuse saved task reviews, regenerate both outcome summaries",
    )
    p.add_argument("--history-mode", choices=["recent", "full"])
    args = p.parse_args()
    if args.history_mode:
        import os

        os.environ["RSI_HISTORY_MODE"] = args.history_mode
    cfg = config() | {"reflection_workers": args.reflection_workers}
    if args.reuse_task_reviews:
        if args.stage != "trajectory_reflection":
            p.error("--reuse-task-reviews is only for trajectory_reflection")
        cfg["reuse_task_reviews"] = str(args.reuse_task_reviews.resolve())
    if args.reflection_workers < 1:
        p.error("workers must be positive")
    print(run(cfg, args.parent, args.run_id, args.output, args.stage), flush=True)


if __name__ == "__main__":
    main()
