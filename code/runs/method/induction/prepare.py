"""Resumable Case Captioning + Hierarchical Skill Induction only; never starts training iterations."""

import argparse
import fcntl
import os
from datetime import datetime, timezone
from rsi.common import config, write
from rsi.evolution import captions, experiment_root, initialize


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--experiment")
    parser.add_argument("--caption-only", action="store_true")
    parser.add_argument("--workers", type=int, default=12)
    args = parser.parse_args()
    cfg = config()
    if args.workers < 1:
        parser.error("workers must be positive")
    cfg["caption_workers"] = args.workers
    if args.experiment:
        cfg["experiment"] = args.experiment
    root = experiment_root(cfg, True)
    cfg["experiment"] = root.name
    with (root / ".prepare.lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        status = {
            "pid": os.getpid(),
            "started": datetime.now(timezone.utc).isoformat(),
            "experiment": root.name,
            "workers": args.workers,
            "caption_only": args.caption_only,
        }
        try:
            write(
                root / "preparation_status.json",
                status | {"stage": "captions", "status": "running"},
            )
            if (root / "Initial/reuse_inputs.json").is_file():
                from rsi.reuse_initial_inputs import validate_reused_inputs

                cap = validate_reused_inputs(cfg)
            else:
                cap = captions(cfg)
            if args.caption_only:
                write(
                    root / "preparation_status.json",
                    status
                    | {
                        "stage": "captions",
                        "status": "completed",
                        "captions": cap,
                        "finished": datetime.now(timezone.utc).isoformat(),
                    },
                )
                return
            write(
                root / "preparation_status.json",
                status | {"stage": "initialization", "status": "running", "captions": cap},
            )
            result = initialize(cfg)
            write(
                root / "preparation_status.json",
                status
                | {
                    "stage": "complete",
                    "status": "completed",
                    "captions": cap,
                    "initialization": result,
                    "finished": datetime.now(timezone.utc).isoformat(),
                },
            )
        except BaseException as error:
            write(
                root / "preparation_status.json", status | {"status": "failed", "error": str(error)}
            )
            raise


if __name__ == "__main__":
    main()
