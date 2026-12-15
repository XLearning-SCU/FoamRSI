"""Streaming only, one retry layer; no tool execution in this module."""

import json
import time
import httpx
import tiktoken
from openai import (
    OpenAI,
    APIError,
    APIConnectionError,
    APITimeoutError,
    InternalServerError,
    RateLimitError,
)
from openai.types.chat import ChatCompletion
from rsi.common import write


def collect_completion(stream):
    """Collect one complete streamed response; never execute partial tool calls."""
    try:
        return _collect_completion(stream)
    except httpx.TransportError as error:
        raise APIConnectionError(
            message="Upstream stream transport interrupted", request=stream.response.request
        ) from error
    except APIError as error:
        # The SDK raises plain APIError for an error event inside an HTTP-200
        # stream. Only the gateway's explicit truncated-stream error is transient;
        # quota, authentication and malformed requests must not be retried here.
        body = error.body if isinstance(error.body, dict) else {}
        detail = body.get("error", body)
        if isinstance(detail, dict) and (
            detail.get("code") == "upstream_stream_incomplete"
            or detail.get("message")
            == "Upstream stream ended without a terminal finish_reason or [DONE]"
        ):
            raise APIConnectionError(
                message="Upstream stream transport interrupted", request=stream.response.request
            ) from error
        raise


def _collect_completion(stream):
    message = {"role": "assistant", "content": None}
    calls = {}
    result = {}
    finish = None
    usage = None
    with stream:
        for chunk in stream:
            data = chunk.model_dump(exclude_none=True)
            if data.get("error") or data.get("object") == "error":
                raise ValueError("Upstream returned an error inside the stream")
            for key in ("id", "created", "model", "system_fingerprint"):
                if key in data:
                    result[key] = data[key]
            if data.get("usage"):
                usage = data["usage"]
            for choice in data.get("choices", []):
                if choice.get("index", 0) != 0:
                    continue
                delta = choice.get("delta", {})
                for key in ("content", "refusal", "reasoning_content"):
                    if delta.get(key) is not None:
                        message[key] = (message.get(key) or "") + delta[key]
                for part in delta.get("tool_calls", []):
                    call = calls.setdefault(
                        part["index"],
                        {"id": "", "type": "function", "function": {"name": "", "arguments": ""}},
                    )
                    if part.get("id"):
                        call["id"] = part["id"]
                    for key in ("name", "arguments"):
                        call["function"][key] += part.get("function", {}).get(key) or ""
                if choice.get("finish_reason") is not None:
                    finish = choice["finish_reason"]
    if finish is None:
        raise APIConnectionError(
            message="Incomplete upstream stream: missing finish_reason",
            request=stream.response.request,
        )
    if calls:
        message["tool_calls"] = [calls[i] for i in sorted(calls)]
    result.update(
        object="chat.completion",
        choices=[{"index": 0, "message": message, "finish_reason": finish}],
        usage=usage,
    )
    return ChatCompletion.model_validate(result)


class Client:
    def __init__(self, base, key, model, log_dir, max_output=8192, context=128000, temperature=0.6):
        self.client = OpenAI(
            base_url=base.rstrip("/") + "/v1", api_key=key, max_retries=0, timeout=600
        )
        self.model, self.log_dir = model, log_dir
        self.max_output, self.context = max_output, context
        self.temperature = float(temperature)
        self.total_tokens = 0

    def complete(self, messages, tools=None):
        payload = {
            "model": self.model,
            "messages": messages,
            "max_tokens": self.max_output,
            "temperature": self.temperature,
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        if tools:
            payload["tools"] = tools
        estimate = (
            len(
                tiktoken.get_encoding("cl100k_base").encode(
                    json.dumps(
                        {k: v for k, v in payload.items() if k in ("messages", "tools")},
                        ensure_ascii=False,
                    ),
                    disallowed_special=(),
                )
            )
            + 64
        )
        if estimate + self.max_output > self.context:
            raise ValueError("Context limit reached; no implicit compaction")
        for attempt in range(3):
            call = self.log_dir / str(time.time_ns())
            started = time.monotonic()
            write(call / "request.json", payload)
            try:
                response = collect_completion(self.client.chat.completions.create(**payload))
                write(call / "response.json", response.model_dump())
                usage = response.usage.model_dump() if response.usage else None
                write(call / "usage.json", usage)
                write(call / "status.json", {"ok": True, "seconds": time.monotonic() - started})
                if usage:
                    self.total_tokens += usage.get("total_tokens", 0)
                if usage and usage.get("prompt_tokens", 0) + self.max_output > self.context:
                    write(
                        self.log_dir.parent / "context_usage_violation.json",
                        {"usage": usage, "reserved_output": self.max_output},
                    )
                    raise ValueError("Provider token count exceeds context budget")
                return response
            except Exception as exc:
                write(
                    call / "status.json",
                    {
                        "ok": False,
                        "error_type": type(exc).__name__,
                        "error": str(exc)[:1500],
                        "seconds": time.monotonic() - started,
                    },
                )
                if attempt == 2 or not isinstance(
                    exc, (APIConnectionError, APITimeoutError, InternalServerError, RateLimitError)
                ):
                    raise
                time.sleep(attempt + 1)

    def json(self, prompt):
        response = self.complete([{"role": "user", "content": prompt}])
        if response.choices[0].finish_reason != "stop":
            raise ValueError("Incomplete JSON response; output limit reached")
        text = response.choices[0].message.content or ""
        if text.lstrip().startswith("```"):
            text = text.strip().split("\n", 1)[1].rsplit("```", 1)[0]
        return json.loads(text)
