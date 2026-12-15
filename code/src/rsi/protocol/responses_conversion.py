"""Responses conversion helpers copied from ALE; no agent loop."""
from __future__ import annotations
import hashlib
import json
from typing import Any
def canonical_json(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()

class OpenAIExportError(ValueError):
    """A completed gateway record cannot be losslessly materialized."""


def _responses_content(value: Any, *, label: str) -> Any:
    if value is None or isinstance(value, str):
        return value
    if not isinstance(value, list):
        raise OpenAIExportError(f"{label}: Responses content is not a string/list")
    blocks: list[dict[str, Any]] = []
    for block in value:
        if not isinstance(block, dict):
            raise OpenAIExportError(
                f"{label}: Responses content block is not an object"
            )
        kind = block.get("type")
        if kind in {"input_text", "output_text", "text", "summary_text"}:
            text = block.get("text")
            if not isinstance(text, str):
                raise OpenAIExportError(f"{label}: {kind} block has no text")
            blocks.append({"type": "text", "text": text})
        elif kind in {"input_image", "image_url"}:
            raw = block.get("image_url", block.get("url"))
            if isinstance(raw, dict):
                raw = raw.get("url")
            if not isinstance(raw, str) or not raw:
                raise OpenAIExportError(f"{label}: {kind} block has no image URL")
            image_url: dict[str, Any] = {"url": raw}
            if isinstance(block.get("detail"), str):
                image_url["detail"] = block["detail"]
            blocks.append({"type": "image_url", "image_url": image_url})
        elif kind == "refusal":
            refusal = block.get("refusal", block.get("text"))
            if not isinstance(refusal, str):
                raise OpenAIExportError(f"{label}: refusal block has no text")
            blocks.append({"type": "text", "text": refusal})
        else:
            raise OpenAIExportError(
                f"{label}: unsupported Responses content block {kind!r}"
            )
    return blocks


def _responses_reasoning_text(item: dict[str, Any]) -> str | None:
    parts: list[str] = []
    for key in ("summary", "content"):
        value = item.get(key)
        if not isinstance(value, list):
            continue
        for block in value:
            if isinstance(block, dict) and isinstance(block.get("text"), str):
                parts.append(block["text"])
    return "\n".join(parts) or None


def _responses_call(item: dict[str, Any], *, label: str, position: int = 0) -> dict[str, Any]:
    kind = str(item.get("type") or "function_call")
    call_id = item.get("call_id") or item.get("id")
    if (not call_id and kind in {"web_search_call", "file_search_call", "code_interpreter_call"}):
        # Codex strips IDs from hosted-tool history. This ID is a local SFT
        # reference, never an upstream execution ID; position separates repeats.
        digest = hashlib.sha256(canonical_json(item)).hexdigest()[:24]
        call_id = f"hosted_{digest}_{position}"
    if not isinstance(call_id, str) or not call_id:
        raise OpenAIExportError(f"{label}: Responses call has no call_id")
    name = item.get("name")
    if not isinstance(name, str) or not name:
        name = kind.removesuffix("_call") or "tool"
    namespace = item.get("namespace")
    if isinstance(namespace, str) and namespace:
        name = f"{namespace}.{name}"
    arguments = item.get("arguments")
    if kind == "custom_tool_call":
        if not isinstance(item.get("input"), str):
            raise OpenAIExportError(f"{label}: custom tool call has no string input")
        arguments = {"input": item["input"]}
    if arguments is None:
        arguments = item.get("action", item.get("command", {}))
    if not isinstance(arguments, str):
        arguments = json.dumps(arguments, ensure_ascii=False, separators=(",", ":"))
    return {
        "id": call_id,
        "type": "function",
        "function": {"name": name, "arguments": arguments},
    }


def _append_responses_call(
    messages: list[dict[str, Any]],
    call: dict[str, Any],
    *,
    reasoning: str | None = None,
) -> None:
    if messages and messages[-1].get("role") == "assistant":
        target = messages[-1]
    else:
        target = {"role": "assistant", "content": None}
        messages.append(target)
    target.setdefault("tool_calls", []).append(call)
    if reasoning:
        existing = target.get("reasoning_content")
        target["reasoning_content"] = (
            f"{existing}\n{reasoning}"
            if isinstance(existing, str) and existing
            else reasoning
        )


def _responses_tools(value: Any, *, label: str) -> list[dict[str, Any]]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise OpenAIExportError(f"{label}: Responses tools is not a list")
    tools: list[dict[str, Any]] = []
    names: set[str] = set()

    def visit(tool: Any, namespace: str = "") -> None:
        if not isinstance(tool, dict):
            raise OpenAIExportError(f"{label}: invalid Responses tool")
        kind = tool.get("type", "function")
        name = tool.get("name")
        if kind == "namespace":
            if not isinstance(name, str) or not name or not isinstance(tool.get("tools"), list):
                raise OpenAIExportError(f"{label}: invalid tool namespace")
            for child in tool["tools"]:
                visit(child, f"{namespace}.{name}" if namespace else name)
            return
        if isinstance(tool.get("function"), dict):
            function = dict(tool["function"])
            name = function.get("name")
        else:
            if not isinstance(name, str) or not name:
                if kind in {"web_search", "web_search_preview", "computer", "computer_use_preview", "file_search", "code_interpreter"}:
                    name = ("web_search" if kind.startswith("web_search") else
                            "computer" if kind.startswith("computer") else kind)
                else:
                    raise OpenAIExportError(f"{label}: unsupported unnamed tool {kind!r}")
            parameters = tool.get("parameters", {"type": "object", "properties": {}})
            description = str(tool.get("description", ""))
            if kind == "custom":
                parameters = {"type": "object", "properties": {"input": {"type": "string"}},
                              "required": ["input"], "additionalProperties": False}
                description += "\nSFT encoding: input contains the original freeform tool input verbatim."
                if "format" in tool:
                    description += "\nOriginal input format: " + json.dumps(tool["format"], ensure_ascii=False)
            function = {"name": name, "description": description, "parameters": parameters}
            if "strict" in tool and kind == "function":
                function["strict"] = bool(tool["strict"])
        if not isinstance(name, str) or not name:
            raise OpenAIExportError(f"{label}: tool has no name")
        function["name"] = f"{namespace}.{name}" if namespace else name
        if function["name"] in names:
            raise OpenAIExportError(f"{label}: duplicate tool {function['name']!r}")
        names.add(function["name"])
        tools.append({"type": "function", "function": function})

    for tool in value:
        visit(tool)
    return tools


def _responses_request_to_chat(
    request: dict[str, Any], *, label: str
) -> dict[str, Any]:
    if request.get("previous_response_id") not in (None, ""):
        raise OpenAIExportError(
            f"{label}: previous_response_id is not a self-contained training snapshot"
        )
    messages: list[dict[str, Any]] = []
    instructions = request.get("instructions")
    if isinstance(instructions, str) and instructions:
        messages.append({"role": "system", "content": instructions})
    input_value = request.get("input")
    if isinstance(input_value, str):
        messages.append({"role": "user", "content": input_value})
    elif isinstance(input_value, list):
        pending_reasoning: str | None = None
        for index, item in enumerate(input_value):
            item_label = f"{label}: input[{index}]"
            if not isinstance(item, dict):
                raise OpenAIExportError(f"{item_label} is not an object")
            kind = item.get("type")
            role = item.get("role")
            if kind in (None, "message") and role in {
                "system",
                "developer",
                "user",
                "assistant",
            }:
                chat_role = "system" if role == "developer" else role
                message = {
                    "role": chat_role,
                    "content": _responses_content(
                        item.get("content"), label=item_label
                    ),
                }
                if pending_reasoning and chat_role == "assistant":
                    message["reasoning_content"] = pending_reasoning
                    pending_reasoning = None
                messages.append(message)
            elif kind == "reasoning":
                text = _responses_reasoning_text(item)
                if text:
                    pending_reasoning = (
                        f"{pending_reasoning}\n{text}" if pending_reasoning else text
                    )
            elif isinstance(kind, str) and kind.endswith("_call"):
                call = _responses_call(item, label=item_label, position=index)
                _append_responses_call(messages, call, reasoning=pending_reasoning)
                pending_reasoning = None
                if kind in {"web_search_call", "file_search_call", "code_interpreter_call"}:
                    # Hosted tools have no separate *_call_output item. Their
                    # completed service item is the only observable result;
                    # retain it verbatim rather than inventing search text.
                    messages.append({
                        "role": "tool", "tool_call_id": call["id"],
                        "content": json.dumps(item, ensure_ascii=False, separators=(",", ":")),
                    })
            elif isinstance(kind, str) and kind.endswith("_call_output"):
                call_id = item.get("call_id", item.get("id"))
                if not isinstance(call_id, str) or not call_id:
                    raise OpenAIExportError(f"{item_label}: call output has no call_id")
                output = item.get("output")
                if (
                    isinstance(output, dict)
                    and output.get("type") == "computer_screenshot"
                ):
                    output = [
                        {
                            "type": "input_image",
                            "image_url": output.get("image_url"),
                        }
                    ]
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": call_id,
                        "content": _responses_content(output, label=item_label),
                    }
                )
            elif kind == "item_reference":
                raise OpenAIExportError(
                    f"{item_label}: server-side Responses references are not a "
                    "self-contained training snapshot"
                )
            else:
                raise OpenAIExportError(
                    f"{item_label}: unsupported Responses item {kind!r}"
                )
        if pending_reasoning:
            messages.append(
                {
                    "role": "assistant",
                    "content": None,
                    "reasoning_content": pending_reasoning,
                }
            )
    else:
        raise OpenAIExportError(f"{label}: Responses request has invalid input")
    return {
        "model": request.get("model"),
        "messages": messages,
        "tools": _responses_tools(request.get("tools"), label=label),
    }

