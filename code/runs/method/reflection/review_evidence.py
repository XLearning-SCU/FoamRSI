"""Deterministic evidence preparation: cover every action without replaying raw logs."""

import json
import re
import shutil
from collections import Counter
from pathlib import Path
from rsi.common import read, digest

CONFIG_FILES = (
    "constant/g",
    "constant/physicalProperties",
    "constant/momentumTransport",
    "system/controlDict",
    "system/fvSolution",
    "system/fvSchemes",
    "system/blockMeshDict",
    "system/setFieldsDict",
    "0/U",
    "0/T",
    "0/h",
    "0/p",
    "0/p_rgh",
    "Allrun",
)
ERROR = re.compile(
    r"FOAM FATAL|Traceback|No space left|Permission denied|not found|No such file|Floating point|Courant Number|^Time =|ExecutionTime|^End\b",
    re.I,
)


def clip(text, limit):
    text = str(text)
    if len(text) <= limit:
        return text
    cut = limit // 2
    return text[:cut] + "\n[excerpt; middle omitted]\n" + text[-cut:]


def source_text(path, root, limit=5000):
    path, root = Path(path), Path(root).resolve()
    if not path.is_file() or path.is_symlink() or not path.resolve().is_relative_to(root):
        return None
    # Read source/configuration only, never solver field arrays or hidden references.
    with path.open(errors="replace") as f:
        text = f.read(200000)
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    text = re.sub(r"(?m)^\s*//.*$", "", text)
    text = re.sub(r"\n\s*\n", "\n", text).strip()
    return clip(text, limit)


def load_messages(row):
    paths = [row.get("trajectory_path"), *row.get("recovery_files", [])]
    errors = []
    for name in paths:
        if not name:
            continue
        try:
            value = read(name)
            if isinstance(value.get("messages"), list):
                return value["messages"], errors, name
        except (ValueError, OSError, AttributeError) as exc:
            errors.append(type(exc).__name__)
    return [], errors, None


def task_record(row):
    """Minimal input for formal per-task reflection; trajectory stays on disk."""
    trajectory = Path(row["trajectory_path"]).resolve()
    if not trajectory.is_file():
        raise ValueError(f"Full trajectory is required for reflection: {trajectory}")
    fields = (
        "task_id",
        "model",
        "question",
        "outcome",
        "score",
        "agent_exit_code",
        "agent_status",
        "task_elapsed_seconds",
        "tokens",
    )
    limits = row.get("execution_limits", {})
    history = {
        "mode": limits.get("history_mode", "unknown"),
        "window_tokens": limits.get("history_trigger_tokens"),
    }
    history["note"] = (
        "System and original task messages remain pinned. Earlier execution messages may be omitted by recent history; do not infer that the general system skill was dropped."
        if history["mode"] == "recent"
        else "No recent-history truncation is configured."
        if history["mode"] == "full"
        else "History mode is unknown; do not assume all earlier messages were visible."
    )
    # Report request timing as an observation, not as a diagnosis of network latency.
    durations = []
    failed = missing = unreadable = 0
    for file in (trajectory.parent.parent / "api_calls").glob("*/status.json"):
        try:
            record = read(file)
            if not isinstance(record, dict):
                raise ValueError("API status must be an object")
        except (OSError, ValueError):
            unreadable += 1
            continue
        failed += record.get("ok") is False
        missing += bool(record.get("usage_missing"))
        value = record.get("seconds")
        if (
            isinstance(value, (int, float))
            and not isinstance(value, bool)
            and 0 <= value < float("inf")
        ):
            durations.append(value)
    timing = {
        "timed_requests": len(durations),
        "total_reported_request_seconds": sum(durations),
        "max_reported_request_seconds": max(durations, default=None),
        "failed_request_records": failed,
        "usage_missing_records": missing,
        "unreadable_records": unreadable,
        "note": "Includes model generation and service waiting, may overlap; not pure network time or a proof of infrastructure failure. Missing records are not zero-duration requests.",
    }
    result = {key: row.get(key) for key in fields} | {
        "trajectory_path": str(trajectory),
        "history_context": history,
        "execution_limits": limits,
        "request_timing": timing,
    }
    if row.get("candidate_case_directory"):
        from rsi.validation_scope import case_field_headers

        case = Path(row["candidate_case_directory"]).resolve()
        result.update(
            candidate_case_directory=str(case), submitted_field_headers=case_field_headers(case)
        )
    return result


def tool_result(message):
    text = message.get("content") or ""
    if not isinstance(text, str):
        text = json.dumps(text, ensure_ascii=False)
    try:
        obj = json.loads(text)
        if isinstance(obj, dict):
            return obj.get("returncode"), str(obj.get("output", "")).replace("\\n", "\n")
    except ValueError:
        pass
    return None, text.replace("\\n", "\n")


def prepare(row, parent, cases, details_dir, indexed=False):
    parent, cases, details_dir = Path(parent), Path(cases), Path(details_dir)
    from rsi.native_tools import registry

    native_tools = registry(
        {p.relative_to(parent).as_posix(): p.read_text() for p in (parent / "tools").glob("*.py")}
    )
    details_dir.mkdir(parents=True, exist_ok=True)
    messages, issues, source = load_messages(row)
    results = {
        m.get("tool_call_id"): (i, m) for i, m in enumerate(messages) if m.get("role") == "tool"
    }
    events = []
    errors = []
    case_hits = Counter()
    skills = set()
    used_tools = set()
    counts = Counter()
    for i, message in enumerate(messages):
        if message.get("role") != "assistant":
            continue
        for call in message.get("tool_calls") or []:
            try:
                command = json.loads(call["function"]["arguments"]).get("command", "")
            except (KeyError, ValueError, TypeError):
                command = "[unparseable tool arguments]"
            tool_name = call.get("function", {}).get("name", "bash")
            if tool_name != "bash":
                command = tool_name + "(" + call["function"]["arguments"] + ")"
                if tool_name in native_tools:
                    used_tools.add(native_tools[tool_name]["path"])
            for case in re.findall(r"/cases/([0-9]{3}_[A-Za-z0-9_-]+)", command):
                case_hits[case] += 1
            skills.update(re.findall(r"/policy/(skills/domain_\d+\.md)", command))
            used_tools.update(re.findall(r"/policy/(tools/[A-Za-z0-9_-]+\.py)", command))
            result_index, result = results.get(call.get("id"), (None, {}))
            rc, output = tool_result(result)
            is_error = bool(rc not in (0, None) or "FOAM FATAL" in output or "Traceback" in output)
            category = "inspect" if tool_name == "bash" else "native_tool"
            if re.search(r"cat\s*>|tee\s|write_text|sed\s+-i|cp\s|mkdir\s", command):
                category = "configure"
            if re.search(
                r"\b(?:bash ./Allrun|sh ./Allrun|./Allrun|blockMesh|checkMesh|buoyantFoam|pimpleFoam|pisoFoam|rhoSimpleFoam|rhoCentralFoam|interFoam|reactingFoam)\b",
                command,
            ):
                category = "run_or_check"
            if "COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT" in command:
                category = "submit"
            counts[category] += 1
            if "/opt/openfoam" in command:
                counts["source_or_runtime_lookup"] += 1
            selected = [line for line in output.splitlines() if ERROR.search(line)]
            output_excerpt = clip("\n".join(selected), 700) if selected else clip(output, 260)
            event = {
                "id": f"m{i}",
                "result_message": result_index,
                "kind": category,
                "command": clip(command, 260),
                "tool": tool_name,
                "returncode": rc,
                "error": is_error,
                "result": output_excerpt,
            }
            if not result:
                event["result_missing"] = True
            event["details_file"] = f"action_{len(events):03d}.txt"
            # Small excerpts, not a full trajectory dump; shared thoughts are not reproduced.
            (details_dir / event["details_file"]).write_text(
                f"Message {i}; result message {result_index}\nCOMMAND\n{command}\nRESULT\n{output}\n"
            )
            events.append(event)
            if is_error:
                errors.append(
                    {"id": event["id"], "command": clip(command, 450), "result": clip(output, 1000)}
                )
    policy = {}
    for name in ["skills/general.md", *sorted(skills), *sorted(used_tools)]:
        p = parent / name
        if p.is_file():
            policy[name] = p.read_text()
    case_root = Path(row["candidate_case_directory"])
    config = {
        name: text
        for name in CONFIG_FILES
        if (text := source_text(case_root / name, case_root, 2500)) is not None
    }
    examples = []
    for case, _ in case_hits.most_common(2):
        root = cases / case
        examples.append(
            {
                "case": case,
                "files": {
                    name: text
                    for name in [
                        "constant/physicalProperties",
                        "constant/momentumTransport",
                        "system/controlDict",
                        "Allrun",
                    ]
                    if (text := source_text(root / name, cases, 1600)) is not None
                },
            }
        )
    # Inline evidence is bounded by content selection, not truncating the first/last turns.
    payload = {
        k: row[k]
        for k in [
            "task_id",
            "question",
            "outcome",
            "score",
            "turns",
            "tokens",
            "agent_exit_code",
            "agent_status",
            "execution_limits",
            "task_elapsed_seconds",
            "transport_errors",
            "unreadable_api_records",
        ]
        if k in row
    }
    payload.update(
        runtime_paths={
            "solver_working_directory": "/workspace/task/case",
            "grader_mount_for_same_case": "/workspace/task/case",
            "note": "The solver and grader mount the same submitted case at /workspace/task/case in separate containers. Instructions and checks use this working directory.",
        },
        current_policy=policy,
        action_index=events,
        error_excerpts=errors[:4] + errors[-4:] if len(errors) > 8 else errors,
        action_counts=dict(counts),
        candidate_configuration=config,
        referenced_cases=examples,
        details_directory=str(details_dir),
        evidence_limits={
            "source_available": source is not None,
            "source_read_errors": issues,
            "message_count": len(messages),
            "actions_indexed": len(events),
            "commands_and_outputs": "All tool calls indexed; long bodies excerpted. Detail files retain larger excerpts.",
            "reasoning": "Private reasoning and repetitive raw solver logs omitted; do not infer missing intent.",
        },
    )
    if indexed:
        payload["current_policy"] = {name: str((parent / name).resolve()) for name in policy}
        payload["policy_tool_catalog"] = {
            p.relative_to(parent).as_posix(): str(p.resolve())
            for p in sorted((parent / "tools").glob("*.py"))
            if p.is_file()
        }
        payload["candidate_case_directory"] = str(case_root.resolve())
        payload["candidate_configuration"] = {
            name: str((case_root / name).resolve()) for name in config
        }
        payload["case_library_directory"] = str(cases.resolve())
        payload["referenced_cases"] = [
            {"case": case, "directory": str((cases / case).resolve())}
            for case, _ in case_hits.most_common(3)
        ]
        payload["trajectory_source"] = source
        payload["evidence_limits"]["commands_and_outputs"] = (
            "Index entries are previews; detail files retain complete commands and observations. Read decisive details before making causal claims."
        )
    return payload
