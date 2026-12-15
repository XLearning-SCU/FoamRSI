"""Recount Trajectory Generation provider usage, without changing scores or runtime identity."""

import argparse
from pathlib import Path
import sys

ROOT = next(
    p
    for p in Path(__file__).resolve().parents
    if (p / "pyproject.toml").is_file() and (p / "src/rsi").is_dir()
)
sys.path.insert(0, str(ROOT / "src"))
from rsi.common import read, write
from rsi.runner import summarize
from rsi.usage import collect_usage, missing_usage_reason
from rsi.run_usage import observed_costs


def report(run, refresh=False):
    run = Path(run)
    rows, missing, calls, updates, discrepancies, unknown_cost = [], [], [], [], [], []
    for path in sorted(run.glob("*/status.json")):
        row = read(path)
        if row.get("state") != "finished":
            continue
        task_calls = sorted((path.parent / "api_calls").glob("*"))
        usage = collect_usage(task_calls)
        if usage["total_tokens"] != row["tokens"]:
            discrepancies.append(
                {
                    "task_id": row["task_id"],
                    "recorded": row["tokens"],
                    "raw_usage": usage["total_tokens"],
                }
            )
            if refresh:
                raise ValueError(f"Token totals changed; inspect before refreshing: {path}")
        row.update(
            usage=usage,
            tokens=usage["total_tokens"],
            usage_complete=usage["usage_complete"],
            cost_complete=usage["cost_complete"],
            tokens_are_lower_bound=usage["tokens_are_lower_bound"],
            usage_missing_calls=usage["usage_missing_requests"],
        )
        rows.append(row)
        updates.append((path, row))
        calls.extend(task_calls)
        for call in task_calls:
            one = collect_usage([call])
            if one["usage_missing_requests"] or one["failed_unknown_usage_requests"]:
                status = read(call / "status.json") if (call / "status.json").exists() else {}
                target = missing if one["usage_missing_requests"] else unknown_cost
                target.append(
                    {
                        "task_id": row["task_id"],
                        "call": call.name,
                        "reason": missing_usage_reason(call, status),
                    }
                )
    usage = collect_usage(calls)
    n = len(rows)
    summary = summarize(rows)
    result = dict(
        summary,
        usage=usage,
        missing_calls=missing,
        unknown_cost_calls=unknown_cost,
        token_discrepancies=discrepancies,
        token_basis="provider-reported; failed calls without usage excluded and separately counted, never estimated",
        cache_note="cached input is included in input and total tokens; do not add twice",
    )
    for key in ("input_tokens", "output_tokens", "cached_input_tokens"):
        result["mean_" + key] = usage[key] / n if n else 0
    result["input_cache_hit_rate"] = (
        usage["cached_input_tokens"] / usage["input_tokens"] if usage["input_tokens"] else None
    )
    result["excluded_api_failures"] = {
        "total_without_usage": usage["failed_without_usage_requests"],
        "rate_limited_without_usage": usage["rate_limited_without_usage_requests"],
        "no_response_without_usage": usage["no_response_without_usage_requests"],
        "partial_generation_without_usage": usage["failed_generated_without_usage_requests"],
    }
    result.update(observed_costs(run))
    if refresh:
        manifest = read(run / "manifest.json")
        if {row["task_id"] for row in rows} != set(manifest["tasks"]):
            raise ValueError(
                "Refresh requires all tasks finished; a live runner owns its summaries"
            )

        def replace(path, value):
            backup = path.with_name(path.name + ".before_no_response_usage_fix")
            if path.exists() and not backup.exists():
                write(backup, read(path))
            write(path, value)

        for path, row in updates:
            replace(path, row)
        for name in ("summary.json", "progress.json"):
            replace(run / name, summary)
        metrics = run.parent.parent / "trajectory_generation_metrics.json"
        if metrics.exists():
            previous = read(metrics)
            replace(metrics, previous | summary)
    write(run / "usage_report.json", result)
    return result


if __name__ == "__main__":
    import json

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path, help="Trajectory Generation Rollouts/train directory")
    parser.add_argument(
        "--refresh",
        action="store_true",
        help="Refresh finished task/Trajectory Generation summaries with backups; preserve token totals and scores",
    )
    args = parser.parse_args()
    print(json.dumps(report(args.run, refresh=args.refresh), ensure_ascii=False, indent=2))
