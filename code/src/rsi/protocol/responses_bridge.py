"""Codex-only, stateless Responses facade over the durable Chat gateway.

The loopback hop retains the existing authentication, limits, real upstream WAL
and SFT exporter. Never enabled for Claude Code or native GPT Responses models.
"""
from __future__ import annotations
import hashlib
import json
import re
import sys
import time
import uuid
from pathlib import Path
from urllib.request import Request, urlopen
from urllib.error import HTTPError

from rsi.protocol.responses_conversion import _responses_request_to_chat


def wire_name(name):
    return name if re.fullmatch(r"[A-Za-z0-9_-]{1,64}", name) else "ale_" + hashlib.sha256(name.encode()).hexdigest()[:40]


def tool_map(tools):
    result = {}
    def visit(tool, namespace=""):
        kind = tool.get("type", "function")
        if kind == "namespace":
            for child in tool["tools"]:
                visit(child, (namespace + "." if namespace else "") + tool["name"])
        elif kind in {"function", "custom"}:
            name = tool.get("name") or tool.get("function", {}).get("name")
            if not name:
                raise ValueError("Tool has no name")
            full = (namespace + "." if namespace else "") + name
            alias = wire_name(full)
            if alias in result:
                raise ValueError("Duplicate tool name")
            result[alias] = (kind, name, namespace)
        else:
            raise ValueError(f"Matrix bridge does not support hosted tool: {kind}")
    for tool in tools or []:
        visit(tool)
    return result


def translate(request, model, cache):
    if request.get("model") != model:
        raise ValueError("Model differs from materialized unit")
    if request.get("background") or request.get("conversation"):
        raise ValueError("Bridge requires self-contained synchronous input")
    mapping = tool_map(request.get("tools"))
    for item in request.get("input", []) if isinstance(request.get("input"), list) else []:
        if item.get("type", "").endswith("_call") and item["type"] not in {"function_call", "custom_tool_call"}:
            raise ValueError("Unsupported hosted call in history")
    body = _responses_request_to_chat(request, label="Codex bridge")
    for tool in body["tools"]:
        tool["function"]["name"] = wire_name(tool["function"]["name"])
    for message in body["messages"]:
        for call in message.get("tool_calls", []):
            call["function"]["name"] = wire_name(call["function"]["name"])
            path = cache / (hashlib.sha256(call["id"].encode()).hexdigest() + ".json")
            if path.exists():
                saved = json.loads(path.read_text())
                if not message.get("reasoning_content") and saved.get("reasoning_content"):
                    message["reasoning_content"] = saved["reasoning_content"]
    body.update(stream=True, stream_options={"include_usage": True}, enable_thinking=True)
    effort = (request.get("reasoning") or {}).get("effort")
    if effort:
        body["reasoning_effort"] = effort
    for name in ("temperature", "top_p", "parallel_tool_calls"):
        if name in request:
            body[name] = request[name]
    if "max_output_tokens" in request:
        body["max_tokens"] = request["max_output_tokens"]
    choice = request.get("tool_choice")
    if isinstance(choice, str):
        body["tool_choice"] = choice
    elif choice:
        if choice.get("type") not in {"function", "custom"}:
            raise ValueError("Unsupported tool_choice")
        name = choice.get("name", "")
        if choice.get("namespace"):
            name = choice["namespace"] + "." + name
        body["tool_choice"] = {"type": "function", "function": {"name": wire_name(name)}}
    text_format = (request.get("text") or {}).get("format") or {}
    if text_format.get("type") not in (None, "text"):
        fmt = dict(text_format)
        kind = fmt.pop("type")
        body["response_format"] = {"type": kind}
        if kind == "json_schema":
            body["response_format"]["json_schema"] = fmt
        elif kind != "json_object":
            raise ValueError("Unsupported response format")
    return body, mapping


def response_items(chat, mapping, cache):
    choices = chat.get("choices", [])
    if len(choices) != 1 or choices[0].get("finish_reason") not in {"stop", "tool_calls", "length"}:
        raise ValueError("Upstream did not finish a supported Chat choice")
    message = choices[0]["message"]
    result = []
    reasoning = message.get("reasoning_content")
    if reasoning:
        result.append({"id": "rs_" + uuid.uuid4().hex, "type": "reasoning",
                       "summary": [{"type": "summary_text", "text": reasoning}]})
    if message.get("content"):
        result.append({"id": "msg_" + uuid.uuid4().hex, "type": "message", "role": "assistant",
                       "status": "completed", "content": [{"type": "output_text", "text": message["content"], "annotations": []}]})
    for call in message.get("tool_calls", []):
        function = call["function"]
        if function["name"] not in mapping:
            raise ValueError("Upstream called an undeclared tool")
        kind, name, namespace = mapping[function["name"]]
        item = {"id": "fc_" + uuid.uuid4().hex, "call_id": call["id"], "name": name, "status": "completed"}
        if namespace:
            item["namespace"] = namespace
        if kind == "custom":
            arguments = json.loads(function["arguments"])
            if not isinstance(arguments.get("input"), str):
                raise ValueError("Custom tool requires a string input")
            item.update(type="custom_tool_call", input=arguments["input"])
        else:
            item.update(type="function_call", arguments=function["arguments"])
        result.append(item)
        cache.mkdir(parents=True, exist_ok=True)
        path = cache / (hashlib.sha256(call["id"].encode()).hexdigest() + ".json")
        temporary = path.with_suffix("." + uuid.uuid4().hex + ".tmp")
        temporary.write_text(json.dumps({"reasoning_content": reasoning}))
        temporary.chmod(0o600)
        temporary.replace(path)
    return result, choices[0]["finish_reason"]


def events(response, skip_indices=()):
    for index, item in enumerate(response["output"]):
        if index in skip_indices:
            continue
        base = {"output_index": index, "item_id": item["id"]}
        initial = dict(item)
        kind = item["type"]
        if kind == "function_call":
            initial["arguments"] = ""
        elif kind == "custom_tool_call":
            initial["input"] = ""
        elif kind == "message":
            initial["content"] = []
        elif kind == "reasoning":
            initial["summary"] = []
        yield "response.output_item.added", {"output_index": index, "item": initial}
        if kind in {"function_call", "custom_tool_call"}:
            field = "arguments" if kind == "function_call" else "input"
            prefix = "function_call_arguments" if kind == "function_call" else "custom_tool_call_input"
            yield f"response.{prefix}.delta", {**base, "delta": item[field]}
            yield f"response.{prefix}.done", {**base, field: item[field]}
        elif kind == "message":
            part = item["content"][0]
            yield "response.content_part.added", {**base, "content_index": 0, "part": {**part, "text": ""}}
            yield "response.output_text.delta", {**base, "content_index": 0, "delta": part["text"]}
            yield "response.output_text.done", {**base, "content_index": 0, "text": part["text"]}
            yield "response.content_part.done", {**base, "content_index": 0, "part": part}
        elif kind == "reasoning":
            part = item["summary"][0]
            yield "response.reasoning_summary_part.added", {**base, "summary_index": 0, "part": {**part, "text": ""}}
            yield "response.reasoning_summary_text.delta", {**base, "summary_index": 0, "delta": part["text"]}
            yield "response.reasoning_summary_text.done", {**base, "summary_index": 0, "text": part["text"]}
            yield "response.reasoning_summary_part.done", {**base, "summary_index": 0, "part": part}
        yield "response.output_item.done", {"output_index": index, "item": item}
    yield "response." + response["status"], {"response": response}


def proxy(handler, unit_id, model, aggregator_type):
    started = False
    seq = 0
    def emit(kind, value):
        nonlocal seq
        value = {"type": kind, "sequence_number": seq, **value}
        seq += 1
        handler.wfile.write(("event: " + kind + "\ndata: " + json.dumps(value, ensure_ascii=False) + "\n\n").encode())
        handler.wfile.flush()
    try:
        if handler.command != "POST":
            handler._send_json(405, {"error": "Responses bridge requires POST"})
            return
        request = json.loads(handler._read_body())
        session = handler.headers.get("Session_Id", "")
        cache = (handler.gateway.plan.wal_root / "_bridge" / unit_id
                 / hashlib.sha256(session.encode()).hexdigest())
        body, mapping = translate(request, model, cache)
        cache.mkdir(parents=True, exist_ok=True)
        audit = cache / ("request_" + uuid.uuid4().hex + ".json")
        audit.write_text(json.dumps(request, ensure_ascii=False))
        audit.chmod(0o600)
        route = handler.path.split("/v1/responses", 1)[0]
        url = f"http://127.0.0.1:{handler.server.server_address[1]}{route}/v1/chat/completions"
        headers = {key: value for key, value in handler.headers.items()
                   if key.lower() not in {"host", "content-length", "connection", "transfer-encoding", "accept-encoding"}}
        headers["Content-Type"] = "application/json"
        headers["Accept"] = "text/event-stream"
        upstream = urlopen(Request(url, data=json.dumps(body).encode(), headers=headers),
                           timeout=handler.gateway.plan.response_header_timeout_s)
        with upstream:
            stream = request.get("stream", False)
            response = {"id": "resp_" + uuid.uuid4().hex, "object": "response", "created_at": int(time.time()),
                        "model": model, "status": "in_progress", "output": [], "error": None}
            if stream:
                handler.send_response(200)
                handler.send_header("Content-Type", "text/event-stream")
                handler.send_header("Cache-Control", "no-cache")
                handler.send_header("Connection", "close")
                handler.end_headers()
                handler.close_connection = True
                started = True
                emit("response.created", {"response": response})
            aggregator = aggregator_type()
            # Forward genuine thinking deltas while buffering complete tool calls.
            # SSE comments alone do not reset every Codex version's event timeout.
            reasoning_id = None
            reasoning_text = ""
            pending = b""
            while True:
                chunk = upstream.read1(65536)
                if not chunk:
                    break
                aggregator.feed(chunk)
                if stream:
                    pending += chunk
                    while b"\n" in pending:
                        line, pending = pending.split(b"\n", 1)
                        if not line.startswith(b"data:"):
                            continue
                        try:
                            packet = json.loads(line[5:].strip())
                        except (ValueError, UnicodeDecodeError):
                            continue
                        for choice in packet.get("choices", []):
                            delta = choice.get("delta", {}).get("reasoning_content")
                            if choice.get("index", 0) != 0 or not isinstance(delta, str) or not delta:
                                continue
                            if reasoning_id is None:
                                reasoning_id = "rs_" + uuid.uuid4().hex
                                emit("response.output_item.added", {"output_index": 0,
                                     "item": {"id": reasoning_id, "type": "reasoning", "summary": []}})
                                emit("response.reasoning_summary_part.added", {"item_id": reasoning_id,
                                     "output_index": 0, "summary_index": 0,
                                     "part": {"type": "summary_text", "text": ""}})
                            reasoning_text += delta
                            emit("response.reasoning_summary_text.delta", {"item_id": reasoning_id,
                                 "output_index": 0, "summary_index": 0, "delta": delta})
                    handler.wfile.write(b": upstream progress\n\n")
                    handler.wfile.flush()
            chat = aggregator.finish()
            if aggregator.errors or not aggregator.saw_terminal_marker:
                raise ValueError("Incomplete or invalid upstream Chat stream")
            output, finish = response_items(chat, mapping, cache)
            usage = chat.get("usage") or {}
            response.update(output=output, status="incomplete" if finish == "length" else "completed",
                            usage={"input_tokens": usage.get("prompt_tokens", 0), "output_tokens": usage.get("completion_tokens", 0),
                                   "total_tokens": usage.get("total_tokens", 0),
                                   "input_tokens_details": {"cached_tokens": 0, **(usage.get("prompt_tokens_details") or {})},
                                   "output_tokens_details": {"reasoning_tokens": 0, **(usage.get("completion_tokens_details") or {})}})
            if finish == "length":
                response["incomplete_details"] = {"reason": "max_output_tokens"}
            if stream:
                skip = ()
                if reasoning_id is not None:
                    if not output or output[0].get("type") != "reasoning" or output[0]["summary"][0]["text"] != reasoning_text:
                        raise ValueError("Streamed reasoning differs from completed Chat response")
                    output[0]["id"] = reasoning_id
                    details = {"item_id": reasoning_id, "output_index": 0, "summary_index": 0}
                    emit("response.reasoning_summary_text.done", {**details, "text": reasoning_text})
                    emit("response.reasoning_summary_part.done", {**details, "part": output[0]["summary"][0]})
                    emit("response.output_item.done", {"output_index": 0, "item": output[0]})
                    skip = (0,)
                for kind, value in events(response, skip_indices=skip):
                    emit(kind, value)
            else:
                handler._send_json(200, response)
    except (BrokenPipeError, ConnectionResetError):
        handler.close_connection = True
    except Exception as exc:
        import logging
        logging.exception("Codex Chat bridge failed")
        # Do not include URLs, request headers, or credentials in error output.
        status = exc.code if isinstance(exc, HTTPError) else (400 if isinstance(exc, (ValueError, KeyError, TypeError)) and not started else 502)
        error = {"type": "bridge_error", "message": str(exc) if isinstance(exc, (ValueError, KeyError, TypeError)) else type(exc).__name__}
        if started:
            response.update(status="failed", error=error)
            emit("response.failed", {"response": response})
        else:
            handler._send_json(status, {"error": error})
