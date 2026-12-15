"""Exclude unusable infrastructure outcomes, not solver or budget failures."""


def infrastructure_failure(status, agent_status=None):
    score = status.get("score") or {}
    if status.get("excluded_from_metrics") and status.get("infra_retry_exhausted"):
        return (
            status.get("exclusion_reason")
            or "Infrastructure retry budget exhausted; excluded evidence"
        )
    if score.get("reference_valid") is False:
        return "Invalid/unavailable grading reference: " + str(
            score.get("error", "reference_valid=false")
        )
    if status.get("infrastructure_error") or score.get("infrastructure_error"):
        return str(status.get("infrastructure_error") or score["infrastructure_error"])
    # A scoring exception is not evidence of a policy defect. Ordinary wrong-answer
    # messages (e.g. incorrect prescribed field) are retained.
    detail = str(score.get("error", "")).lower()
    for marker in (
        "disk quota exceeded",
        "no space left on device",
        "connection refused",
        "connection reset",
        "service unavailable",
        "rate limit",
        "insufficient_quota",
    ):
        if marker in detail:
            return str(score["error"])
    # A passing artifact does not make a terminal transport failure a clean attempt.
    terminal = str(agent_status or status.get("agent_status", "")).lower()
    if terminal in {
        "apierror",
        "apiconnectionerror",
        "ratelimiterror",
        "authenticationerror",
        "transporterror",
        "infrastructureerror",
        "internalservererror",
    }:
        return "Terminal model/runtime infrastructure error: " + terminal
    return None
