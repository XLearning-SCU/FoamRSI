"""Normalize transport failures without retrying quota or authentication errors."""

from urllib.error import HTTPError


def rate_limited(error, detail=None):
    text = (str(error) if detail is None else detail).lower()
    if "insufficient_quota" in text:
        return False
    code = getattr(error, "status_code", getattr(error, "code", None))
    if code in (400, 401, 403, 404, 422):
        return False
    return code == 429 or "ratelimiterror" in text or "rate limit" in text or "rate_limit" in text


def error_status(error, detail):
    if "insufficient_quota" in detail.lower():
        return 400
    if rate_limited(error, detail):
        return 429
    if isinstance(error, HTTPError) and 400 <= error.code <= 599:
        return error.code
    return 502


def retry_after(error, minimum=60):
    headers = getattr(error, "headers", None) or {}
    response = getattr(error, "response", None)
    if response is not None:
        headers = getattr(response, "headers", headers)
    try:
        return max(minimum, float(headers.get("Retry-After", minimum)))
    except (TypeError, ValueError):
        return minimum
