"""Local credential boundary and ProRL Anthropic/OpenAI protocol adapter."""

import json
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import tiktoken

from rsi.model_credentials import DEFAULT_MODEL
from rsi.protocol.anthropic import AnthropicTransformer
from rsi.turn_budget import TurnBudget, has_generated_output
from rsi.upstream_errors import error_status, retry_after

CONTEXT_LIMIT = 128000
TOKENIZER = tiktoken.get_encoding("cl100k_base")


def input_token_estimate(request):
    payload = {k: request[k] for k in ("messages", "tools", "tool_choice") if k in request}
    return (
        len(TOKENIZER.encode(json.dumps(payload, ensure_ascii=False), disallowed_special=())) + 64
    )


def credentials(model=None):
    from rsi.common import credentials as resolve

    return resolve(model)


class RequestPacer:
    """Optional per-evaluation pacing and shared cooldown across all workers."""

    def __init__(self, rpm, cooldown=60, clock=time.monotonic, sleep=time.sleep):
        if rpm <= 0 or cooldown <= 0:
            raise ValueError("Request pacing requires positive RPM and cooldown")
        self.interval, self.cooldown = 60 / rpm, cooldown
        self.clock, self.sleep = clock, sleep
        self.next_request = self.cool_until = 0
        self.lock = threading.Lock()

    def wait(self):
        while True:
            with self.lock:
                now = self.clock()
                delay = max(self.next_request, self.cool_until) - now
                if delay <= 0:
                    self.next_request = now + self.interval
                    return
            self.sleep(min(delay, 1))

    def rejected(self, retry_after=None):
        try:
            delay = max(self.cooldown, float(retry_after or 0))
        except (TypeError, ValueError):
            delay = self.cooldown
        with self.lock:
            self.cool_until = max(self.cool_until, self.clock() + delay)


class Gateway(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(
        self,
        port=0,
        *,
        model=None,
        reasoning_effort=None,
        max_output_tokens=8192,
        context_tokens=128000,
        transformer_factory=None,
        temperature=0.6,
        max_calls_per_route=None,
        chat_template_kwargs=None,
        max_turns_per_route=None,
        max_generation_retries=2,
        stream_upstream_for_nonstream=False,
        embedding_model=None,
        preserve_native_parameters=False,
    ):
        super().__init__(("127.0.0.1", port), Handler)
        import os

        rpm = float(os.getenv("RSI_GATEWAY_RPM", "0"))
        # CFD SDKs own retries. Even without an RPM cap, all workers must share
        # the cooldown after a rejection so retries do not hammer the tenant.
        self.request_pacer = (
            RequestPacer(rpm)
            if rpm > 0
            else RequestPacer(float("inf"))
            if stream_upstream_for_nonstream
            else None
        )
        self.model = model or os.getenv("RSI_MODEL", DEFAULT_MODEL)
        self.upstream, self.key = credentials(self.model)
        from rsi.common import ROOT
        from rsi.model_credentials import provider_model

        self.upstream_model = provider_model(self.model, root=ROOT)
        self.preserve_native_parameters = preserve_native_parameters
        self.reasoning_effort = reasoning_effort
        self.temperature = float(temperature)
        self.stream_upstream_for_nonstream = stream_upstream_for_nonstream
        self.embedding_model = embedding_model
        if embedding_model:
            from rsi.common import embedding_credentials

            self.embedding_upstream, self.embedding_key = embedding_credentials()
        self.max_output_tokens = max_output_tokens
        self.context_tokens = context_tokens
        self.transformer_factory = transformer_factory or AnthropicTransformer
        self.chat_template_kwargs = (
            dict(chat_template_kwargs) if chat_template_kwargs is not None else None
        )
        self.routes = {}
        self.max_calls_per_route = max_calls_per_route
        self.route_calls = {}
        self.max_turns_per_route = max_turns_per_route
        self.max_generation_retries = max_generation_retries
        self.turn_budgets = {}
        self.route_lock = threading.Lock()
        self.pending = threading.Condition()
        self.active = {}
        self.thread = threading.Thread(target=self.serve_forever, daemon=True)
        self.thread.start()

    def shutdown(self):
        super().shutdown()
        with self.pending:
            self.pending.wait_for(lambda: not any(self.active.values()))

    def register(self, output):
        token = secrets.token_hex(24)
        with self.route_lock:
            self.routes[token] = Path(output)
            if self.max_turns_per_route is not None:
                self.turn_budgets[token] = TurnBudget(
                    Path(output), self.max_turns_per_route, self.max_generation_retries
                )
        return f"http://127.0.0.1:{self.server_port}/{token}"

    def wait_for_output(self, output):
        """Settle in-flight upstream reads before taking a usage snapshot."""
        with self.pending:
            self.pending.wait_for(lambda: not self.active.get(Path(output), 0))


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def send_json(self, value, status=200, headers=None):
        raw = json.dumps(value).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        if status >= 400:
            self.close_connection = True
            self.send_header("Connection", "close")
        for name, value in (headers or {}).items():
            self.send_header(name, str(value))
        self.end_headers()
        self.forward(raw)

    def do_POST(self):
        token = self.path.split("?", 1)[0].strip("/").split("/")[0]
        output = self.server.routes.get(token)
        with self.server.pending:
            self.server.active[output] = self.server.active.get(output, 0) + 1
        self.client_disconnected = False
        try:
            self.handle_post()
        finally:
            with self.server.pending:
                self.server.active[output] -= 1
                self.server.pending.notify_all()

    def forward(self, raw):
        # The provider sends usage last. Drain and log even after the agent exits.
        if self.client_disconnected:
            return
        try:
            self.wfile.write(raw)
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            self.client_disconnected = True
            self.close_connection = True

    def handle_embedding(self, output):
        """Separate credentials and accounting; never count retrieval as generation."""
        from rsi.common import write

        model = self.server.embedding_model
        if not model:
            self.send_json({"error": "Embedding route disabled"}, 404)
            return
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if body.get("model") not in {model, "Qwen/Qwen3-Embedding-0.6B"}:
            self.send_json({"error": "Unexpected embedding model"}, 400)
            return
        body["model"] = model
        call = output / "embedding_calls" / str(time.time_ns())
        write(call / "request.json", body)
        try:
            upstream = Request(
                self.server.embedding_upstream + "/v1/embeddings",
                data=json.dumps(body).encode(),
                headers={
                    "Authorization": "Bearer " + self.server.embedding_key,
                    "Content-Type": "application/json",
                },
            )
            with urlopen(upstream, timeout=120) as response:
                result = json.load(response)
            write(call / "usage.json", result.get("usage"))
            write(call / "status.json", {"ok": True, "model": model})
            self.send_json(result)
        except Exception as error:
            write(call / "status.json", {"ok": False, "error_type": type(error).__name__})
            self.send_json(
                {
                    "error": {
                        "message": "Embedding upstream request failed",
                        "type": type(error).__name__,
                    }
                },
                error.code if isinstance(error, HTTPError) else 502,
            )

    def handle_post(self):
        parts = self.path.split("?", 1)[0].strip("/").split("/")
        output = self.server.routes.get(parts[0])
        if output is None:
            self.send_json({"error": "Unknown run"}, 403)
            return
        if "/".join(parts[1:]) == "v1/embeddings":
            return self.handle_embedding(output)
        if (output / "fatal_gateway_error.json").exists():
            self.close_connection = True
            self.send_json(
                {
                    "type": "error",
                    "error": {
                        "type": "invalid_request_error",
                        "message": "Upstream quota exhausted; this run is stopped. Restore quota before starting a fresh run.",
                    },
                },
                400,
            )
            return
        if (output / "context_usage_violation.json").exists() or (
            output / "context_limit.json"
        ).exists():
            self.send_json(
                {
                    "type": "error",
                    "error": {
                        "type": "invalid_request_error",
                        "message": "Context budget exhausted; this attempt cannot make further model calls.",
                    },
                },
                400,
            )
            return
        route = "/".join(parts[1:])
        if route == "v1/responses":
            from types import SimpleNamespace

            from rsi.protocol.chat_sse import ChatCompletionSSEAggregator
            from rsi.protocol.responses_bridge import proxy

            self.gateway = SimpleNamespace(
                plan=SimpleNamespace(wal_root=output, response_header_timeout_s=600)
            )
            self._read_body = lambda: self.rfile.read(int(self.headers["Content-Length"]))
            self._send_json = lambda status, value: self.send_json(value, status)
            proxy(self, "codex", self.server.model, ChatCompletionSSEAggregator)
            return
        if route not in {"v1/messages", "v1/chat/completions", "v1/messages/count_tokens"}:
            self.send_json({"error": "Unsupported route"}, 404)
            return
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if route.endswith("count_tokens"):
            transformed = AnthropicTransformer().transform_request(body)
            self.send_json({"input_tokens": input_token_estimate(transformed)})
            return
        with self.server.route_lock:
            calls = self.server.route_calls.get(parts[0], 0)
            limited = (
                self.server.max_calls_per_route is not None
                and calls >= self.server.max_calls_per_route
            )
            if not limited:
                self.server.route_calls[parts[0]] = calls + 1
        if limited:
            self.send_json(
                {
                    "error": {
                        "type": "invalid_request_error",
                        "message": "Model request budget exhausted",
                    }
                },
                400,
            )
            return
        adapter = self.server.transformer_factory() if route == "v1/messages" else None
        request = adapter.transform_request(body) if adapter else dict(body)
        request["model"] = getattr(self.server, "upstream_model", self.server.model)
        if not getattr(self.server, "preserve_native_parameters", False):
            # Apply the experiment setting after either Chat or Anthropic conversion.
            request["temperature"] = self.server.temperature
            request.pop("chat_template_kwargs", None)
            template_options = getattr(self.server, "chat_template_kwargs", None)
            if template_options is not None:
                request["chat_template_kwargs"] = dict(template_options)
            request.pop("reasoning_effort", None)
            if self.server.reasoning_effort is not None:
                request["reasoning_effort"] = self.server.reasoning_effort
            request.pop("top_k", None)
            request["max_tokens"] = min(
                request.get("max_tokens", self.server.max_output_tokens),
                self.server.max_output_tokens,
            )
        reserved_output = request.get("max_tokens") or request.get("max_completion_tokens") or 0
        streaming = bool(body.get("stream"))
        upstream_streaming = streaming or (
            not adapter and getattr(self.server, "stream_upstream_for_nonstream", False)
        )
        request["stream"] = upstream_streaming
        if upstream_streaming:
            request["stream_options"] = {"include_usage": True}
        call = output / "api_calls" / f"{time.time_ns()}"
        call.mkdir(parents=True)
        (call / "request.json").write_text(json.dumps(request, ensure_ascii=False))
        estimated = input_token_estimate(request)
        budget = {
            "limit": self.server.context_tokens,
            "estimated_input_tokens": estimated,
            "reserved_output_tokens": reserved_output,
            "counter": "cl100k_base estimate",
        }
        (call / "context_budget.json").write_text(json.dumps(budget))
        if estimated + reserved_output > self.server.context_tokens:
            detail = f"Context budget exceeded: estimated input plus reserved output exceeds {self.server.context_tokens} tokens."
            (output / "context_limit.json").write_text(json.dumps(budget))
            (call / "status.json").write_text(
                json.dumps({"ok": False, "reason": "context_limit", "upstream_called": False})
            )
            self.send_json(
                {"type": "error", "error": {"type": "invalid_request_error", "message": detail}},
                400,
            )
            return
        turn_budget = getattr(self.server, "turn_budgets", {}).get(parts[0])
        if turn_budget:
            rejection = turn_budget.begin()
            if rejection:
                (call / "status.json").write_text(
                    json.dumps({"ok": False, "reason": rejection, "upstream_called": False})
                )
                self.send_json(
                    {"error": {"type": "invalid_request_error", "message": rejection}}, 400
                )
                return
        success = has_output = response_received = False
        started = time.monotonic()
        sent = False

        def start_stream():
            nonlocal sent
            if sent:
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "close")
            try:
                self.end_headers()
            except (BrokenPipeError, ConnectionResetError):
                self.client_disconnected = True
            sent = True
            self.close_connection = True

        try:
            pacer = getattr(self.server, "request_pacer", None)
            if pacer:
                pacer.wait()
            upstream = Request(
                self.server.upstream.rstrip("/") + "/v1/chat/completions",
                data=json.dumps(request).encode(),
                headers={
                    "Authorization": "Bearer " + self.server.key,
                    "Content-Type": "application/json",
                },
            )
            with urlopen(upstream, timeout=600) as response:
                response_received = True
                if not upstream_streaming:
                    raw = response.read()
                    (call / "response.json").write_bytes(raw)
                    result = json.loads(raw)
                    has_output = has_generated_output(result)
                    self.record_usage(call, output, result.get("usage"), reserved_output)
                    if result.get("error") or not result.get("choices"):
                        raise RuntimeError(
                            "Invalid upstream generation response: "
                            + json.dumps(result.get("error", {}), ensure_ascii=False)
                        )
                    self.send_json(adapter.transform_response(result, body) if adapter else result)
                    sent = True
                else:
                    aggregate = None
                    if not streaming:
                        from rsi.protocol.chat_sse import ChatCompletionSSEAggregator

                        aggregate = ChatCompletionSSEAggregator()
                    state = adapter.create_stream_state(body) if adapter else None
                    first = True
                    finished = False
                    seen_choices, terminal_choices = set(), set()
                    with (call / "response.sse").open("wb") as log:
                        for line in response:
                            log.write(line)
                            log.flush()
                            if aggregate is not None:
                                aggregate.feed(line)
                            if not line.startswith(b"data:"):
                                continue
                            data = line[5:].strip()
                            if data == b"[DONE]":
                                finished = True
                                if streaming and not adapter:
                                    start_stream()
                                    self.forward(b"data: [DONE]\n\n")
                                break
                            if not data:
                                continue
                            chunk = json.loads(data)
                            has_output = has_output or has_generated_output(chunk)
                            for choice in chunk.get("choices") or []:
                                index = choice.get("index", 0)
                                seen_choices.add(index)
                                if choice.get("finish_reason") is not None:
                                    terminal_choices.add(index)
                            self.record_usage(call, output, chunk.get("usage"), reserved_output)
                            if chunk.get("object") == "error" or chunk.get("error"):
                                detail = json.dumps(chunk, ensure_ascii=False).replace(
                                    self.server.key, "[REDACTED]"
                                )
                                if "insufficient_quota" in detail:
                                    (output / "fatal_gateway_error.json").write_text(
                                        json.dumps(
                                            {
                                                "reason": "insufficient_quota",
                                                "call": call.name,
                                                "detail": detail,
                                                "upstream_calls_disabled": True,
                                            },
                                            indent=2,
                                        )
                                    )
                                raise RuntimeError("Upstream stream error: " + detail)
                            if aggregate is not None:
                                continue
                            # Do not commit HTTP 200 before inspecting the first
                            # event: error-only SSE must remain an HTTP 429 that
                            # native SDK retry policies can recognize.
                            start_stream()
                            if not adapter:
                                self.forward(line + b"\n")
                                continue
                            for event in state.process_chunk(chunk, is_first=first):
                                self.event(event)
                            first = False
                        if not finished:
                            if not seen_choices or seen_choices != terminal_choices:
                                raise RuntimeError(
                                    "Upstream stream ended without a terminal finish_reason or [DONE]"
                                )
                            # Some providers close after finish_reason + usage, without [DONE].
                            # Drain to EOF first so the final usage is still recorded.
                            if streaming and not adapter:
                                self.forward(b"data: [DONE]\n\n")
                        if state:
                            for event in state.finalize():
                                self.event(event)
                    if aggregate is not None:
                        result = aggregate.finish()
                        if aggregate.errors or not result.get("choices"):
                            raise RuntimeError("Invalid aggregated upstream response")
                        (call / "response.json").write_text(json.dumps(result, ensure_ascii=False))
                        self.send_json(result)
                        sent = True
            success = True
            (call / "status.json").write_text(
                json.dumps(
                    {
                        "ok": True,
                        "seconds": time.monotonic() - started,
                        "client_disconnected": self.client_disconnected,
                        "usage_missing": not (call / "usage.json").exists(),
                        "upstream_called": True,
                        "response_received": response_received,
                        "generated_output": has_output,
                    }
                )
            )
        except Exception as error:
            detail = str(error).replace(self.server.key, "[REDACTED]")
            if isinstance(error, HTTPError):
                response_received = True
                detail = (
                    error.read().decode(errors="replace").replace(self.server.key, "[REDACTED]")
                )
            response_status = error_status(error, detail)
            cooldown = retry_after(error) if response_status == 429 else None
            pacer = getattr(self.server, "request_pacer", None)
            if pacer and response_status == 429:
                pacer.rejected(cooldown)
            if "insufficient_quota" in detail:
                (output / "fatal_gateway_error.json").write_text(
                    json.dumps(
                        {
                            "reason": "insufficient_quota",
                            "call": call.name,
                            "detail": detail,
                            "upstream_calls_disabled": True,
                        },
                        indent=2,
                    )
                )
            status = {
                "ok": False,
                "error": detail,
                "seconds": time.monotonic() - started,
                "client_disconnected": self.client_disconnected,
                "usage_missing": not (call / "usage.json").exists(),
                "upstream_called": True,
                "response_received": response_received,
                "generated_output": has_output,
            }
            if isinstance(error, HTTPError):
                status["http_status"] = error.code
            status["downstream_status"] = response_status
            if cooldown is not None:
                status["retry_after_seconds"] = cooldown
            if status["usage_missing"]:
                from rsi.usage import missing_usage_reason

                status["usage_excluded_reason"] = missing_usage_reason(call, status)
                status["usage_unreported_failed_request"] = True
                status["usage_missing"] = False
            (call / "status.json").write_text(json.dumps(status))
            if sent:
                try:
                    stream_error = {"type": "invalid_request_error", "message": detail}
                    if response_status == 429:
                        stream_error.update(
                            type="rate_limit_error", code="429", retry_after=cooldown
                        )
                    if detail == "Upstream stream ended without a terminal finish_reason or [DONE]":
                        stream_error.update(type="api_error", code="upstream_stream_incomplete")
                    self.event({"type": "error", "error": stream_error})
                except (BrokenPipeError, ConnectionResetError):
                    pass
            if not sent:
                self.send_json(
                    {
                        "type": "error",
                        "error": {
                            "type": "rate_limit_error" if response_status == 429 else "api_error",
                            "code": str(response_status),
                            "message": detail,
                        },
                    },
                    response_status,
                    {"Retry-After": str(int(cooldown))} if cooldown is not None else None,
                )
            self.close_connection = True
        finally:
            if turn_budget:
                counted = turn_budget.finish(success=success, has_output=has_output)
                path = call / "status.json"
                status = json.loads(path.read_text())
                status.update(generation_turn_counted=counted, generated_output=has_output)
                path.write_text(json.dumps(status))

    def record_usage(self, call, output, usage, reserved):
        if not usage:
            return
        temporary = call / "usage.json.tmp"
        temporary.write_text(json.dumps(usage))
        temporary.replace(call / "usage.json")
        if usage.get("prompt_tokens", 0) + reserved > self.server.context_tokens:
            (output / "context_usage_violation.json").write_text(
                json.dumps(
                    {
                        "usage": usage,
                        "reserved_output_tokens": reserved,
                        "limit": self.server.context_tokens,
                        "reason": "Provider token count exceeds local estimate; exclude from strict context comparison",
                    }
                )
            )

    def event(self, event):
        self.forward(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n".encode())
