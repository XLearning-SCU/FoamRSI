"""Identify infrastructure outcomes without retrying solver or budget failures."""

from rsi.common import read, slug
from rsi.evidence_quality import infrastructure_failure


def task_issue(folder, row):
    if row.get("state") != "finished":
        return "Unfinished task"
    result = folder / "agent/agent_result.json"
    terminal = read(result).get("status") if result.exists() else None
    # Exclusion flags are derived from a previous classifier, not new evidence.
    # Re-evaluate the actual final outcome without perpetuating stale exclusions.
    evidence = dict(row)
    if not row.get("discarded_artifacts") and (terminal or row.get("agent_exit_code") is not None):
        evidence.pop("excluded_from_metrics", None)
        evidence.pop("infra_retry_exhausted", None)
    reason = infrastructure_failure(evidence, terminal)
    if reason:
        return reason
    from rsi.terminal_failure import BUDGET_STOPS, terminal_log_failure

    terminal = str(terminal or row.get("agent_status", "")).lower()
    if terminal in BUDGET_STOPS or row.get("agent_exit_code") == 124:
        return None
    return terminal_log_failure(folder, row)


def rollout_issues(rollout):
    issues = {}
    for task in read(rollout / "manifest.json")["tasks"]:
        folder = rollout / slug(task)
        path = folder / "status.json"
        row = read(path) if path.exists() else None
        # An exhausted, explicitly excluded result is resolved as missing evidence,
        # not a passing task. Verify its durable budget before allowing evolution.
        journal = rollout / ".task_retries" / slug(task) / "state.json"
        if (
            row
            and row.get("state") == "finished"
            and row.get("excluded_from_metrics")
            and row.get("infra_retry_exhausted")
            and row.get("task_attempt_count") == 3
            and journal.exists()
        ):
            attempts = read(journal).get("attempts", [])
            if len(attempts) == 3 and attempts[-1].get("reason"):
                continue
        reason = task_issue(folder, row) if row else "Missing task status"
        if reason:
            issues[task] = reason
    return issues
