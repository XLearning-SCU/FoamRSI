"""FoamRSI: hierarchical skill induction and dual-level recursive evolution."""

import argparse
import json
from pathlib import Path
from rsi.common import DATASETS, config, read


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path)
    commands = parser.add_subparsers(dest="command", required=True)
    evaluate = commands.add_parser("evaluate", help="Evaluate on all 110 FoamBench tasks")
    generate = commands.add_parser("generate-trajectories", help="Run the 33 evolution tasks")
    for command in (evaluate, generate):
        command.add_argument("--dataset", choices=DATASETS, default=DATASETS[0], type=lambda s: s.removesuffix(".jsonl"))
        command.add_argument("--scaffold", choices=["miniswe"], default="miniswe")
        command.add_argument("--method", choices=["foamrsi"], default="foamrsi")
        command.add_argument("--policy", type=Path)
        command.add_argument("--iteration", help="latest, best, initial, or an iteration number")
        command.add_argument("--run-id", required=True)
        command.add_argument("--workers", type=int)
        command.add_argument("--task-timeout", type=int)
        command.add_argument("--dry-run", action="store_true")
    evaluate.add_argument("--harness", type=Path, help="Portable evolved harness directory")
    refs = commands.add_parser("references", help="Prepare reference artifacts for scoring")
    refs.add_argument("--dataset", choices=DATASETS, default=DATASETS[0], type=lambda s: s.removesuffix(".jsonl"))
    refs.add_argument("--for-evolution", action="store_true", help="Prepare only the 33 evolution references")
    refs.add_argument("--workers", type=int, default=1)
    caption = commands.add_parser(
        "case-captioning", help="Hierarchical Skill Induction: describe reference cases"
    )
    caption.add_argument("--limit", type=int)
    caption.add_argument("--workers", type=int)
    cluster = commands.add_parser(
        "domain-clustering",
        help="Hierarchical Skill Induction: caption embeddings and Louvain clustering",
    )
    cluster.add_argument("--replace", action="store_true")
    induction = commands.add_parser(
        "skill-induction", help="Induce domain skills and the general skill"
    )
    report = commands.add_parser("report")
    report.add_argument("run", type=Path)
    for command in (evaluate, caption, cluster, induction):
        command.add_argument("--history-mode", choices=["recent", "full"])
        command.add_argument(
            "--experiment", help="Experiment name in the workspace artifacts directory"
        )
    args = parser.parse_args()
    if getattr(args, "history_mode", None):
        import os

        os.environ["RSI_HISTORY_MODE"] = args.history_mode
    if getattr(args, "harness", None):
        if args.policy or args.iteration:
            parser.error("--harness cannot be combined with --policy or --iteration")
        from rsi.harnesses import evaluate_harness

        evaluate_harness(args.harness, args, args.config)
        return
    cfg = config(args.config)
    if getattr(args, "experiment", None):
        cfg["experiment"] = args.experiment
    if getattr(args, "workers", None) is not None:
        if args.workers < 1:
            parser.error("workers must be positive")
        cfg["workers"] = args.workers
        if args.command == "case-captioning":
            cfg["caption_workers"] = args.workers
    if getattr(args, "task_timeout", None) is not None:
        if args.task_timeout < 1:
            parser.error("task timeout must be positive")
        cfg["task_timeout"] = args.task_timeout
    if args.command in ("evaluate", "generate-trajectories"):
        from rsi.training_contract import TRAINING_SELECTION

        training = args.command == "generate-trajectories"
        from rsi.runner import evaluate
        from rsi.evolution import resolve_iteration

        if args.policy and args.iteration:
            parser.error("Use either --policy or --iteration")
        policy = (
            args.policy.resolve()
            if args.policy
            else resolve_iteration(args.iteration or "latest", cfg)
        )
        if not training and (policy.parent / "harness.json").exists():
            from rsi.harnesses import evaluate_harness

            evaluate_harness(policy.parent, args, args.config)
            return
        result = evaluate(
            cfg,
            args.dataset,
            TRAINING_SELECTION if training else "full",
            "miniswe",
            args.run_id,
            policy,
            args.dry_run,
        )
    elif args.command == "references":
        from rsi.runner import prepare_references

        from rsi.training_contract import TRAINING_SELECTION

        selection = TRAINING_SELECTION if args.for_evolution else "full"
        result = prepare_references(cfg, args.dataset, selection, args.workers)
    elif args.command == "case-captioning":
        from rsi.evolution import captions

        result = captions(cfg, args.limit)
    elif args.command == "domain-clustering":
        from rsi.clustering import embed_and_cluster

        result = embed_and_cluster(cfg | {"replace_clustering": args.replace})
    elif args.command == "skill-induction":
        from rsi.evolution import initialize

        result = initialize(cfg)
    else:
        result = read(args.run / "summary.json")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
