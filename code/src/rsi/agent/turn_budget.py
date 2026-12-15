"""Per-task generation budget, independent of harness-native turn counters."""

import threading

from rsi.common import write


class TurnBudget:
    def __init__(self, output, limit, max_retries):
        self.path = output / "turn_budget.json"
        self.limit = limit
        self.max_retries = max_retries
        self.lock = threading.Lock()
        self.turns = self.attempts = self.failures = self.partial_turns = 0
        self.consecutive_failures = 0

    def begin(self):
        # Serialize requests for this task, including the final accounting write.
        self.lock.acquire()
        if self.turns >= self.limit:
            self.lock.release()
            return "Generation turn budget exhausted"
        if self.consecutive_failures >= self.max_retries + 1:
            self.lock.release()
            return "Consecutive generation failure budget exhausted"
        self.attempts += 1
        return None

    def finish(self, *, success, has_output):
        try:
            counted = success or has_output
            self.turns += int(counted)
            self.failures += int(not success)
            self.partial_turns += int(has_output and not success)
            self.consecutive_failures = 0 if success else self.consecutive_failures + 1
            write(
                self.path,
                {
                    "limit": self.limit,
                    "turns": self.turns,
                    "attempts": self.attempts,
                    "failed_attempts": self.failures,
                    "partial_turns": self.partial_turns,
                    "consecutive_failures": self.consecutive_failures,
                    "max_retries": self.max_retries,
                },
            )
            return counted
        finally:
            self.lock.release()


def has_generated_output(result):
    """Role-only deltas / usage metadata are not generated output."""
    if (result.get("usage") or {}).get("completion_tokens", 0) > 0:
        return True
    for choice in result.get("choices") or []:
        message = choice.get("delta") or choice.get("message") or {}
        if any(
            message.get(key)
            for key in (
                "content",
                "reasoning_content",
                "reasoning",
                "tool_calls",
                "function_call",
                "refusal",
            )
        ):
            return True
    return False
