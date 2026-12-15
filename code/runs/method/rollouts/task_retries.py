"""Retry infrastructure failures per task; persist the three-attempt budget."""

from pathlib import Path
import shutil
import time
from rsi.common import read, write
from rsi.rollout_health import task_issue

MAX_ATTEMPTS = 3


def _finish(out, state, journal):
    row = dict(state["attempts"][-1]["row"], state="finished")
    attempts = state["attempts"]
    row["final_attempt_tokens"] = row.get("tokens", 0)
    row["final_attempt_seconds"] = row.get("seconds", 0)
    row["task_attempt_count"] = len(attempts)
    row["infra_retry_exhausted"] = (
        bool(attempts[-1].get("reason")) and len(attempts) >= MAX_ATTEMPTS
    )
    row["excluded_from_metrics"] = row["infra_retry_exhausted"]
    if row["excluded_from_metrics"]:
        row["exclusion_reason"] = attempts[-1]["reason"]
    else:
        row.pop("exclusion_reason", None)
    for key in (
        "tokens",
        "seconds",
        "turns",
        "usage_missing_calls",
        "compaction_calls",
        "compaction_tokens",
    ):
        row[key] = sum(a.get("row", {}).get(key, 0) or 0 for a in attempts)
    usages = [a.get("row", {}).get("usage", {}) for a in attempts]
    usage = {}
    for key in set().union(*(u.keys() for u in usages)):
        values = [u.get(key) for u in usages]
        if key in ("usage_complete", "cost_complete"):
            usage[key] = all(v is True for v in values)
        elif key == "tokens_are_lower_bound":
            usage[key] = any(v is True for v in values)
        elif all(
            v is None or isinstance(v, (int, float)) and not isinstance(v, bool) for v in values
        ):
            usage[key] = sum(v or 0 for v in values)
    row["usage"] = usage
    row["usage_complete"] = all(a.get("row", {}).get("usage_complete", False) for a in attempts)
    row["cost_complete"] = all(
        a.get("row", {}).get("cost_complete", a.get("row", {}).get("usage_complete", False))
        for a in attempts
    )
    row["tokens_are_lower_bound"] = not row["cost_complete"]
    state["state"] = "exhausted" if row["infra_retry_exhausted"] else "finished"
    write(journal, state)
    write(out / "status.json", row)
    return row


def run_task_with_retries(run, cfg, name, key, task, scaffold, out, gateway, policy=None):
    out = Path(out)
    journal = out.parent / ".task_retries" / out.name / "state.json"
    state = (
        read(journal)
        if journal.exists()
        else {"task_id": key, "max_attempts": MAX_ATTEMPTS, "attempts": []}
    )
    # Explicitly discarded terminal infra results retain a tombstone and budget.
    # Resuming must not recreate deleted artifacts or silently start attempt four.
    if state.get("discarded_artifacts"):
        if len(state["attempts"]) < MAX_ATTEMPTS or not (out / "status.json").exists():
            raise ValueError(
                "Discarded infrastructure result lacks its exhausted budget or tombstone"
            )
        return read(out / "status.json")
    while True:
        status = out / "status.json"
        if status.exists():
            row = read(status)
            reason = task_issue(out, row)
            if not reason:
                if state["attempts"] and state["attempts"][-1].get("state") == "running":
                    state["attempts"][-1].update(state="finished", row=row, reason=None)
                elif state["attempts"] and row.get("task_attempt_count") == len(state["attempts"]):
                    state["attempts"][-1]["reason"] = None
                return _finish(out, state, journal) if state["attempts"] else row
            if state["attempts"] and row.get("task_attempt_count") == len(state["attempts"]):
                # Reclassify saved outcomes under the current retry policy without
                # resetting the budget or counting aggregated usage twice.
                state["attempts"][-1]["reason"] = reason
                write(journal, state)
                if len(state["attempts"]) >= MAX_ATTEMPTS:
                    return _finish(out, state, journal)
            elif not state["attempts"] or state["attempts"][-1].get("state") == "running":
                record = {"attempt": len(state["attempts"]) + 1, "state": "finished"}
                if state["attempts"] and state["attempts"][-1].get("state") == "running":
                    record = state["attempts"][-1]
                else:
                    state["attempts"].append(record)
                # An interrupted attempt has no final status: preserve its known usage.
                if row.get("state") != "finished":
                    from rsi.usage import collect_usage

                    u = collect_usage((out / "api_calls").glob("*"))
                    row = dict(
                        row,
                        tokens=u["total_tokens"],
                        usage=u,
                        usage_complete=u["usage_complete"],
                        usage_missing_calls=u["usage_missing_requests"],
                        seconds=0,
                        turns=u["requests"],
                        score={"passed": False, "reference_valid": True},
                        strict_context_eligible=True,
                    )
                record.update(state="finished", row=row, reason=reason)
                write(journal, state)
            if len(state["attempts"]) >= MAX_ATTEMPTS:
                return _finish(out, state, journal)
            archive = journal.parent / ("attempt_" + str(len(state["attempts"])))
            if archive.exists():
                raise ValueError("Retry archive already exists: " + str(archive))
            shutil.move(str(out), str(archive))
            state["attempts"][-1]["archive"] = str(archive)
            write(journal, state)
            time.sleep(2)
        elif out.exists():
            # A crash during staging still occupies one attempt; retain its files.
            if not state["attempts"] or state["attempts"][-1].get("state") != "running":
                state["attempts"].append(
                    {"attempt": len(state["attempts"]) + 1, "state": "running"}
                )
            write(out / "status.json", {"state": "interrupted", "task_id": key})
            continue
        elif state["attempts"] and state["attempts"][-1].get("state") == "running":
            # Crash after reserving a slot but before creating output: do not reset the budget.
            write(out / "status.json", {"state": "interrupted", "task_id": key})
            continue
        if len(state["attempts"]) >= MAX_ATTEMPTS:
            raise RuntimeError("Task attempt budget exhausted: " + key)
        state["attempts"].append({"attempt": len(state["attempts"]) + 1, "state": "running"})
        write(journal, state)
        row = run(cfg, name, key, task, scaffold, out, gateway, policy)
        reason = task_issue(out, row)
        state["attempts"][-1].update(state="finished", row=row, reason=reason)
        write(journal, state)
        if not reason:
            return _finish(out, state, journal)
