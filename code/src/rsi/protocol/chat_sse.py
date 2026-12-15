"""Chat SSE aggregator copied from ALE."""
from __future__ import annotations
import json
import logging
from typing import Any
LOGGER = logging.getLogger(__name__)

class _ChoiceState:
    def __init__(self, index: int) -> None:
        self.index = index
        self.role = "assistant"
        self.content: list[Any] = []
        self.reasoning: list[str] = []
        self._reasoning_alias_warned = False
        self.refusal: list[str] = []
        self.tool_calls: dict[int, dict[str, Any]] = {}
        self.function_call: dict[str, list[str]] | None = None
        self.finish_reason: Any = None
        self.full_message: dict[str, Any] | None = None

    def add_delta(self, delta: dict[str, Any]) -> None:
        if isinstance(delta.get("role"), str):
            self.role = delta["role"]
        content = delta.get("content")
        if isinstance(content, str):
            self.content.append(content)
        elif isinstance(content, list):
            self.content.extend(content)
        primary = delta.get("reasoning_content")
        alias = delta.get("reasoning")
        # Providers may send both compatibility fields for the same chunk.
        # Never append both, or deduplicate text across separate chunks.
        if isinstance(primary, str) and primary:
            if (isinstance(alias, str) and alias and alias != primary
                    and not self._reasoning_alias_warned):
                LOGGER.warning("Conflicting reasoning aliases in choice %s; using reasoning_content", self.index)
                self._reasoning_alias_warned = True
            self.reasoning.append(primary)
        elif isinstance(alias, str):
            self.reasoning.append(alias)
        refusal = delta.get("refusal")
        if isinstance(refusal, str):
            self.refusal.append(refusal)

        tool_calls = delta.get("tool_calls")
        if isinstance(tool_calls, list):
            for ordinal, fragment in enumerate(tool_calls):
                if not isinstance(fragment, dict):
                    continue
                raw_index = fragment.get("index", ordinal)
                index = raw_index if isinstance(raw_index, int) else ordinal
                state = self.tool_calls.setdefault(
                    index,
                    {
                        "id": "",
                        "type": "function",
                        "function": {"name": "", "arguments": ""},
                    },
                )
                if isinstance(fragment.get("id"), str):
                    state["id"] += fragment["id"]
                if isinstance(fragment.get("type"), str):
                    state["type"] = fragment["type"]
                function = fragment.get("function")
                if isinstance(function, dict):
                    if isinstance(function.get("name"), str):
                        state["function"]["name"] += function["name"]
                    arguments = function.get("arguments")
                    if isinstance(arguments, str):
                        state["function"]["arguments"] += arguments
                    elif arguments is not None:
                        state["function"]["arguments"] += json.dumps(
                            arguments, ensure_ascii=False, separators=(",", ":")
                        )

        legacy = delta.get("function_call")
        if isinstance(legacy, dict):
            if self.function_call is None:
                self.function_call = {"name": [], "arguments": []}
            for key in ("name", "arguments"):
                value = legacy.get(key)
                if isinstance(value, str):
                    self.function_call[key].append(value)

    @staticmethod
    def _joined_content(parts: list[Any]) -> Any:
        if not parts:
            return None
        if all(isinstance(part, str) for part in parts):
            return "".join(parts)
        merged: list[Any] = []
        for part in parts:
            if isinstance(part, str) and merged and isinstance(merged[-1], str):
                merged[-1] += part
            else:
                merged.append(part)
        return merged

    def message(self) -> dict[str, Any]:
        if self.full_message is not None:
            return self.full_message
        result: dict[str, Any] = {
            "role": self.role or "assistant",
            "content": self._joined_content(self.content),
        }
        if self.reasoning:
            result["reasoning_content"] = "".join(self.reasoning)
        if self.refusal:
            result["refusal"] = "".join(self.refusal)
        if self.tool_calls:
            result["tool_calls"] = [
                self.tool_calls[index] for index in sorted(self.tool_calls)
            ]
        if self.function_call is not None:
            result["function_call"] = {
                key: "".join(parts) for key, parts in self.function_call.items()
            }
        return result


class ChatCompletionSSEAggregator:
    """Aggregate OpenAI Chat Completions SSE deltas into assistant messages."""

    def __init__(self) -> None:
        self._buffer = bytearray()
        self._data_lines: list[bytes] = []
        self._choices: dict[int, _ChoiceState] = {}
        self._metadata: dict[str, Any] = {}
        self._usage: Any = None
        self._saw_done = False
        self.errors: list[str] = []

    def feed(self, payload: bytes) -> None:
        self._buffer.extend(payload)
        while True:
            newline = self._buffer.find(b"\n")
            if newline < 0:
                return
            line = bytes(self._buffer[:newline])
            del self._buffer[: newline + 1]
            self._line(line.rstrip(b"\r"))

    def _line(self, line: bytes) -> None:
        if not line:
            self._dispatch()
            return
        if line.startswith(b"data:"):
            value = line[5:]
            if value.startswith(b" "):
                value = value[1:]
            self._data_lines.append(value)

    def _dispatch(self) -> None:
        if not self._data_lines:
            return
        payload = b"\n".join(self._data_lines)
        self._data_lines.clear()
        if payload.strip() == b"[DONE]":
            self._saw_done = True
            return
        try:
            value = json.loads(payload.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            self.errors.append(f"invalid SSE data: {exc}")
            return
        if not isinstance(value, dict):
            self.errors.append("SSE data is not an object")
            return
        for key in ("id", "model", "created", "system_fingerprint", "service_tier"):
            if key in value:
                self._metadata[key] = value[key]
        if value.get("usage") is not None:
            self._usage = value["usage"]
        choices = value.get("choices")
        if not isinstance(choices, list):
            return
        for ordinal, choice in enumerate(choices):
            if not isinstance(choice, dict):
                continue
            raw_index = choice.get("index", ordinal)
            index = raw_index if isinstance(raw_index, int) else ordinal
            state = self._choices.setdefault(index, _ChoiceState(index))
            message = choice.get("message")
            if isinstance(message, dict):
                state.full_message = message
            delta = choice.get("delta")
            if isinstance(delta, dict):
                state.add_delta(delta)
            if "finish_reason" in choice and choice["finish_reason"] is not None:
                state.finish_reason = choice["finish_reason"]

    @property
    def saw_terminal_marker(self) -> bool:
        return self._saw_done or any(
            state.finish_reason is not None for state in self._choices.values()
        )

    def finish(self) -> dict[str, Any]:
        if self._buffer:
            self._line(bytes(self._buffer).rstrip(b"\r"))
            self._buffer.clear()
        self._dispatch()
        body: dict[str, Any] = {
            **self._metadata,
            "object": "chat.completion",
            "choices": [
                {
                    "index": index,
                    "message": state.message(),
                    "finish_reason": state.finish_reason,
                }
                for index, state in sorted(self._choices.items())
            ],
        }
        if self._usage is not None:
            body["usage"] = self._usage
        return body

