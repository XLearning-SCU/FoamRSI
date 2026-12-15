"""Compare complete Trajectory Generation rollouts; stop after two adjacent score declines."""

import math
from rsi.usage import cost_complete

FORMULA = "success_rate / sqrt(1 + mean_tokens / 1000000)"


def rollout_score(metrics):
    result = {"formula": FORMULA, "score": None, "eligible": False}
    try:
        total, passed = metrics["total"], metrics["passed"]
        tokens = float(metrics["mean_tokens"])
        if (
            type(total) is not int
            or type(passed) is not int
            or total <= 0
            or not 0 <= passed <= total
            or not math.isfinite(tokens)
            or tokens < 0
        ):
            raise ValueError("Invalid rollout metrics")
    except (KeyError, TypeError, ValueError, OverflowError):
        return result | {"reason": "Missing or invalid rollout metrics"}
    result.update(success_rate=passed / total, mean_tokens=tokens)
    if metrics.get("comparison_excluded_reason"):
        return result | {"reason": metrics["comparison_excluded_reason"]}
    if not cost_complete(metrics):
        return result | {"reason": "Token usage is incomplete; do not compare this round"}
    return result | {
        "eligible": True,
        "score": (passed / total) / math.sqrt(1 + tokens / 1_000_000),
    }


def stopping_state(baseline, records):
    previous = rollout_score(baseline)
    history = [dict(previous, iteration=0, consecutive_decreases=0, decreased=None)]
    streak = 0
    for record in records:
        score = rollout_score(record["metrics"])
        if record["metrics"].get("total") != baseline.get("total"):
            score = dict(score, eligible=False, score=None, reason="Task count changed")
        comparable = (
            previous["eligible"]
            and score["eligible"]
            and record["metrics"].get("total") == baseline.get("total")
        )
        decreased = score["score"] < previous["score"] if comparable else None
        streak = streak + 1 if decreased else 0
        history.append(
            dict(
                score,
                iteration=record["iteration"],
                consecutive_decreases=streak,
                decreased=decreased,
            )
        )
        previous = score
    eligible = [row for row in history if row["eligible"]]
    # Ties retain the earlier version. Incomplete usage never wins selection.
    best = max(eligible, key=lambda row: row["score"]) if eligible else None
    return {
        "formula": FORMULA,
        "patience": 2,
        "history": history,
        "best_iteration": best["iteration"] if best else None,
        "best_score": best["score"] if best else None,
        "consecutive_decreases": streak,
        "stop": streak >= 2,
        "reason": "two_consecutive_score_decreases" if streak >= 2 else None,
    }
