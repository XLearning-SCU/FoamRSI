"""Provider usage; distinguish requests without responses from missing generation usage."""

import json
from pathlib import Path


def _read(path):
    try:
        value = json.loads(path.read_text())
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def missing_usage_reason(call, status):
    """Classify absent provider counts without declaring failed attempts free."""
    if not status:
        return "pending"
    if status.get("ok") or status.get("generated_output"):
        return "generated"
    if status.get("ok") is False and status.get("generated_output") is False:
        stream = call / "response.sse"
        if stream.exists():
            # Providers can return HTTP 200 with an error-only SSE response.
            # Only exclude fully parsed 429 error streams; any other event or
            # malformed payload remains an unknown/partial response.
            try:
                chunks = []
                for line in stream.read_text().splitlines():
                    if not line.strip() or line.startswith(":"):
                        continue
                    if not line.startswith("data:"):
                        raise ValueError("Unexpected SSE field")
                    payload = line[5:].strip()
                    if payload == "[DONE]":
                        continue
                    chunks.append(json.loads(payload))
                if chunks and all(
                    isinstance(c, dict)
                    and c.get("object") == "error"
                    and str(c.get("code")) == "429"
                    and not c.get("choices")
                    and not c.get("usage")
                    for c in chunks
                ):
                    return "rate_limited"
            except (OSError, ValueError):
                pass
    # A rejected HTTP request is not a generation with lost usage. Require
    # explicit no-output evidence; legacy/partial responses remain unknown.
    if (
        status.get("ok") is False
        and status.get("http_status") == 429
        and status.get("generated_output") is False
        and not (call / "response.sse").exists()
        and not (call / "response.json").exists()
    ):
        return "rate_limited"
    # Legacy baseline records did not persist response_received. Only recognize
    # this specific pre-response disconnect, with no saved response evidence.
    no_response = status.get("response_received") is False or (
        status.get("response_received") is None
        and status.get("error") == "Remote end closed connection without response"
    )
    if (
        status.get("ok") is False
        and no_response
        and not (call / "response.sse").exists()
        and not (call / "response.json").exists()
    ):
        return "no_response"
    return "other"


def collect_usage(calls):
    total = dict(
        requests=0,
        request_records=0,
        upstream_requests=0,
        local_rejected_requests=0,
        failed_requests=0,
        rate_limited_without_usage_requests=0,
        no_response_without_usage_requests=0,
        failed_without_usage_requests=0,
        failed_generated_without_usage_requests=0,
        pending_requests=0,
        usage_missing_requests=0,
        usage_missing_no_response_requests=0,
        usage_missing_generated_requests=0,
        usage_missing_pending_requests=0,
        usage_missing_other_requests=0,
        input_tokens=0,
        output_tokens=0,
        cached_input_tokens=0,
        total_tokens=0,
    )
    for call in calls:
        call = Path(call)
        if not any(
            (call / name).exists() for name in ("request.json", "status.json", "usage.json")
        ):
            continue
        total["request_records"] += 1
        status = _read(call / "status.json")
        if status.get("upstream_called") is False:
            total["local_rejected_requests"] += 1
            continue
        total["upstream_requests"] += 1
        if not status:
            total["pending_requests"] += 1
        elif not status.get("ok"):
            total["failed_requests"] += 1
        usage = _read(call / "usage.json")
        if not usage or not any(
            isinstance(usage.get(k), (int, float))
            for k in (
                "total_tokens",
                "prompt_tokens",
                "completion_tokens",
                "input_tokens",
                "output_tokens",
            )
        ):
            reason = missing_usage_reason(call, status)
            if status.get("ok") is False:
                # Failed attempts without usage are excluded from measured
                # tokens, not estimates of zero provider cost. Keep partial
                # generation visible too, separate from completed-call coverage.
                total["failed_without_usage_requests"] += 1
                if reason == "rate_limited":
                    total["rate_limited_without_usage_requests"] += 1
                elif reason == "no_response":
                    total["no_response_without_usage_requests"] += 1
                elif reason == "generated":
                    total["failed_generated_without_usage_requests"] += 1
                continue
            total["usage_missing_requests"] += 1
            total[f"usage_missing_{reason}_requests"] += 1
            continue
        total["requests"] += 1
        inp = usage.get("prompt_tokens", usage.get("input_tokens")) or 0
        out = usage.get("completion_tokens", usage.get("output_tokens")) or 0
        total["input_tokens"] += inp
        total["output_tokens"] += out
        details = usage.get("prompt_tokens_details") or usage.get("input_tokens_details") or {}
        total["cached_input_tokens"] += (
            details.get("cached_tokens", usage.get("cache_read_input_tokens", 0)) or 0
        )
        total["total_tokens"] += (
            usage.get("total_tokens") if usage.get("total_tokens") is not None else inp + out
        )
    total["usage_complete"] = not (total["usage_missing_requests"] or total["pending_requests"])
    # Preserve the historical completed-call coverage flag; cost coverage must
    # also include failed/partial requests whose provider usage is unknown.
    total["failed_unknown_usage_requests"] = (
        total["failed_without_usage_requests"] - total["rate_limited_without_usage_requests"]
    )
    total["cost_complete"] = total["usage_complete"] and not total["failed_unknown_usage_requests"]
    total["tokens_are_lower_bound"] = not total["cost_complete"]
    return total


def cost_complete(value):
    """Read new or legacy usage/summary records without treating unknown cost as zero."""
    if value.get("cost_complete") is False or value.get("tokens_are_lower_bound") is True:
        return False
    unknown = max(
        0,
        value.get("failed_without_usage_requests", 0)
        - value.get("rate_limited_without_usage_requests", 0),
    )
    return not (
        value.get("usage_complete") is False
        or unknown
        or value.get("usage_missing_requests", 0)
        or value.get("usage_missing_calls", 0)
        or value.get("pending_requests", 0)
        or value.get("failed_unknown_usage_requests", 0)
        or value.get("failed_generated_without_usage_requests", 0)
        or value.get("no_response_without_usage_requests", 0)
    )


def merge_usage(*values):
    """Sum disjoint attempts; coverage flags are logical conditions, never counters."""
    flags = {"usage_complete", "cost_complete", "tokens_are_lower_bound"}
    keys = set().union(*(v.keys() for v in values)) - flags
    result = {key: sum(v.get(key, 0) for v in values) for key in keys}
    result["usage_complete"] = all(v.get("usage_complete", True) for v in values) and not (
        result.get("usage_missing_requests", 0) or result.get("pending_requests", 0)
    )
    result["cost_complete"] = all(cost_complete(v) for v in values)
    result["tokens_are_lower_bound"] = not result["cost_complete"]
    return result
