"""Classify the terminal outcome, never the presence of historical API errors."""

import re

BUDGET_STOPS = {
    "turn_limit",
    "time_limit",
    "limitsexceeded",
    "timeexceeded",
    "timeout",
    "max_steps",
    "max_turns",
}
TRANSPORT_ERRORS = {
    "apierror",
    "apiconnectionerror",
    "apitimeouterror",
    "ratelimiterror",
    "internalservererror",
    "transporterror",
    "infrastructureerror",
    "connecttimeout",
    "readtimeout",
    "connectionerror",
    "connectionreseterror",
    "remoteprotocolerror",
}


def terminal_log_failure(folder, row):
    """Return evidence only for a nonzero exit's final exception/startup error."""
    if row.get("agent_exit_code") in (None, 0, 124):
        return None
    log = folder / "agent/console.log"
    if not log.exists():
        return None
    with log.open("rb") as stream:
        stream.seek(0, 2)
        stream.seek(max(0, stream.tell() - 65536))
        tail = stream.read().decode("utf-8", errors="replace")
    # Use the last exception, so a recovered 502 followed by a ValueError is
    # not mistaken for a transport failure. Match class names, not quoted text.
    errors = re.findall(
        r"(?m)^(?:[\w]+\.)*([A-Z][A-Za-z]*(?:Error|Timeout|Exception)):\s*([^\n]*)", tail
    )
    if errors:
        name, detail = errors[-1]
        if name.lower() in TRANSPORT_ERRORS:
            return f"Terminal {name}: {detail[:400]}"
        if any(
            x in detail.lower()
            for x in (
                "no space left on device",
                "disk quota exceeded",
                "temporary failure in name resolution",
            )
        ):
            return f"Terminal {name}: {detail[:400]}"
        return None
    last = "\n".join(tail.strip().splitlines()[-3:]).lower()
    if any(
        x in last
        for x in (
            "cannot connect to the docker daemon",
            "no space left on device",
            "disk quota exceeded",
            "temporary failure in name resolution",
        )
    ):
        return "Terminal runtime startup failure: " + last[:400]
    return None
