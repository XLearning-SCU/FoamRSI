"""CC review hooks: protect source files and finish synchronously after result Write."""

CHANGE_IDS = tuple(f"C{i}" for i in range(1, 11))
SKILL_CHANGE_IDS = CHANGE_IDS[:5]
TOOL_CHANGE_IDS = CHANGE_IDS[5:]
import json
from pathlib import Path
import sys


def reviewer_feedback(workspace):
    """Deliver host-authored review findings once; this directory is not editable by the session."""
    if workspace is None:
        return None
    directory = Path(workspace).resolve().parent / "reviewer_feedback"
    messages = []
    for path in sorted(directory.glob("*.pending.txt")):
        messages.append(path.read_text())
        path.rename(path.with_name(path.name.replace(".pending.txt", ".delivered.txt")))
    return "\n\n".join(messages) if messages else None


def handle(
    event,
    target,
    workspace=None,
    skills_only=False,
    edit_scope=None,
    edit_kind=None,
    validation_url=None,
    draft_validation_url=None,
):
    target = Path(target).resolve()
    if event.get("tool_name") in {"Read", "Glob", "Grep"}:
        if event.get("hook_event_name") == "PostToolUse":
            feedback = reviewer_feedback(workspace)
            if feedback:
                return {
                    "hookSpecificOutput": {
                        "hookEventName": "PostToolUse",
                        "additionalContext": "Independent review findings for the current drafts:\n"
                        + feedback
                        + "\nAddress the concrete findings in existing files; retain completed work and avoid repeating research.",
                    }
                }
        return {}
    if event.get("tool_name") not in {"Write", "Edit"}:
        return {}
    args = event.get("tool_input") or {}
    path = args.get("file_path")
    matches = isinstance(path, str) and Path(path).is_absolute() and Path(path).resolve() == target
    staged = False
    if workspace is not None and isinstance(path, str) and Path(path).is_absolute():
        root = Path(workspace).resolve()
        resolved = Path(path).resolve()
        if resolved.is_relative_to(root):
            parts = resolved.relative_to(root).parts
            staged = parts == ("plan.json",) or (
                len(parts) == 3
                and parts[0] in CHANGE_IDS
                and (
                    (parts[1] == "skills" and parts[2].endswith(".md"))
                    or (not skills_only and parts[1] == "tools" and parts[2].endswith(".py"))
                )
            )
    if staged and edit_kind is not None:
        if edit_kind == "coordinate":
            staged = (
                len(parts) == 3
                and parts[0] == "C1"
                and parts[1] in {"skills", "tools"}
                and Path(path).is_file()
            )
        else:
            ids = SKILL_CHANGE_IDS if edit_kind == "skill" else TOOL_CHANGE_IDS
            prefix = "skills" if edit_kind == "skill" else "tools"
            staged = len(parts) == 3 and parts[0] in ids and parts[1] == prefix
        if (
            staged
            and event.get("hook_event_name") == "PreToolUse"
            and event.get("tool_name") == "Write"
            and Path(path).exists()
        ):
            return {
                "hookSpecificOutput": {
                    "hookEventName": "PreToolUse",
                    "permissionDecision": "deny",
                    "permissionDecisionReason": "Use Edit for existing files; Write only creates new files.",
                }
            }
    if staged and edit_scope is not None and parts != ("plan.json",):
        scope = (
            json.loads(Path(edit_scope).read_text())
            if isinstance(edit_scope, (str, Path))
            else edit_scope
        )
        staged = parts[0] == scope["id"] and "/".join(parts[1:]) in scope["workspace_files"]
        if (
            staged
            and event.get("hook_event_name") == "PreToolUse"
            and event.get("tool_name") == "Write"
            and Path(path).exists()
        ):
            return {
                "hookSpecificOutput": {
                    "hookEventName": "PreToolUse",
                    "permissionDecision": "deny",
                    "permissionDecisionReason": "Use Edit to modify existing files; Write is only for creating new files.",
                }
            }
    if event.get("hook_event_name") == "PreToolUse" and not (
        staged or (matches and event.get("tool_name") == "Write")
    ):
        return {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": "Source evidence is read-only. Edit only allowed staged skill/tool files; Write the final result.json last.",
            }
        }
    if (
        event.get("hook_event_name") == "PreToolUse"
        and staged
        and edit_kind in {"tool", "coordinate"}
        and Path(path).suffix == ".py"
    ):
        import ast

        proposed = args.get("content") if event.get("tool_name") == "Write" else None
        if event.get("tool_name") == "Edit":
            try:
                current = Path(path).read_text()
                old, new = args.get("old_string"), args.get("new_string")
                if isinstance(old, str) and old and isinstance(new, str) and old in current:
                    if args.get("replace_all") or current.count(old) == 1:
                        proposed = current.replace(old, new, -1 if args.get("replace_all") else 1)
            except OSError:
                pass  # The editor reports its own missing-file error.
        if isinstance(proposed, str):
            try:
                ast.parse(proposed, filename=str(path))
            except SyntaxError as error:
                return {
                    "hookSpecificOutput": {
                        "hookEventName": "PreToolUse",
                        "permissionDecision": "deny",
                        "permissionDecisionReason": f"Edit not applied: the proposed Python still has a syntax error at line {error.lineno}: {error.msg}. "
                        f"Offending line: {(error.text or '').strip()}\n"
                        "Fix this syntax error with a targeted Edit before other changes. Existing files are unchanged; no code was executed.",
                    }
                }
    if event.get("hook_event_name") == "PreToolUse" and matches and validation_url:
        feedback = reviewer_feedback(workspace)
        if feedback:
            return {
                "hookSpecificOutput": {
                    "hookEventName": "PreToolUse",
                    "permissionDecision": "deny",
                    "permissionDecisionReason": "Independent review found issues to address before submission:\n"
                    + feedback,
                }
            }
        try:
            from urllib.request import Request, urlopen

            content = json.loads(args.get("content", ""))
            request = Request(
                validation_url,
                data=json.dumps(content).encode(),
                headers={"Content-Type": "application/json"},
            )
            with urlopen(request, timeout=110) as response:
                verdict = json.load(response)
            if not verdict.get("ok"):
                raise ValueError(verdict.get("error", "Invalid result manifest"))
        except Exception as error:
            return {
                "hookSpecificOutput": {
                    "hookEventName": "PreToolUse",
                    "permissionDecision": "deny",
                    "permissionDecisionReason": "Result not submitted: "
                    + str(error)
                    + (
                        "\nKeep current files. Repair the affected tool using its saved-file fixture feedback before submitting the batch again. "
                        "If an independent change remains unfinished, defer it explicitly and submit only completed changes; preserve tests and required dependencies."
                        if edit_kind == "tool"
                        else "\nKeep the current files and fix only this issue, then Write result.json again in this session."
                    ),
                }
            }
    if (
        event.get("hook_event_name") == "PostToolUse"
        and staged
        and edit_kind == "skill"
        and Path(path).suffix == ".md"
    ):
        try:
            count = len(Path(path).read_text().split())
        except OSError:
            return {}
        limit = (
            "index has no per-file word limit"
            if Path(path).name == "index.md"
            else f"advisory reference 2000; above reference by {max(0, count - 2000)}"
        )
        context = f"Program-counted whitespace-delimited words for {path}: {count} ({limit}). Do not estimate or manually recount. Size alone never blocks submission; preserve necessary content and avoid numerical length polishing."
        feedback = reviewer_feedback(workspace)
        if feedback:
            context += (
                "\nIndependent review findings for the current drafts:\n"
                + feedback
                + "\nAddress these issues in the existing drafts before submitting; do not restart research."
            )
        return {
            "hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": context}
        }
    if (
        event.get("hook_event_name") == "PostToolUse"
        and staged
        and edit_kind in {"tool", "coordinate"}
        and Path(path).suffix == ".py"
    ):
        import ast

        try:
            ast.parse(Path(path).read_text(), filename=str(path))
        except SyntaxError as error:
            return {
                "hookSpecificOutput": {
                    "hookEventName": "PostToolUse",
                    "additionalContext": f"Python syntax check failed in {path}, line {error.lineno}: {error.msg}. "
                    "The file was saved. Fix this syntax error with Edit before continuing; no tool code or tests were executed.",
                }
            }
        except OSError:
            pass
        if draft_validation_url:
            try:
                from urllib.request import Request, urlopen

                request = Request(
                    draft_validation_url,
                    data=json.dumps({"path": path}).encode(),
                    headers={"Content-Type": "application/json"},
                )
                with urlopen(request, timeout=110) as response:
                    verdict = json.load(response)
                message = (
                    "Saved tool passed its isolated fixtures; semantic correctness still requires review."
                    if verdict.get("ok")
                    else "Saved tool failed its isolated checks: "
                    + verdict.get("error", "Unknown failure")
                    + "\nRepair this implementation or fixture before expanding other tools; preserve the promised behavior and assertions."
                )
            except Exception as error:
                message = (
                    "Saved tool checks could not complete: "
                    + str(error)
                    + ". No passing verdict is established."
                )
            feedback = reviewer_feedback(workspace)
            if feedback:
                message += "\nIndependent review findings:\n" + feedback
            return {
                "hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": message}
            }
    if event.get("hook_event_name") == "PostToolUse" and staged:
        feedback = reviewer_feedback(workspace)
        if feedback:
            return {
                "hookSpecificOutput": {
                    "hookEventName": "PostToolUse",
                    "additionalContext": "Independent review findings for the current drafts:\n"
                    + feedback
                    + "\nAddress these concrete issues in the existing drafts and tests before submitting. Keep other work; do not restart research.",
                }
            }
    if (
        event.get("hook_event_name") != "PostToolUse"
        or not matches
        or event.get("tool_name") != "Write"
    ):
        return {}
    try:
        value = json.loads(target.read_text())
        supplied = json.loads(args.get("content", ""))
    except (OSError, ValueError, TypeError):
        return {}
    if target.is_symlink() or not isinstance(value, dict) or value != supplied:
        return {}
    return {
        "continue": False,
        "stopReason": "Review result written; the caller performs validation.",
    }


if __name__ == "__main__":
    options = sys.argv[2:]
    workspace = options.pop(0) if options and not options[0].startswith("--") else None
    print(
        json.dumps(
            handle(
                json.load(sys.stdin),
                sys.argv[1],
                workspace,
                skills_only="--skills-only" in options,
                edit_scope=next(
                    (arg.split("=", 1)[1] for arg in options if arg.startswith("--edit-scope=")),
                    None,
                ),
                edit_kind=next(
                    (arg.split("=", 1)[1] for arg in options if arg.startswith("--edit-kind=")),
                    None,
                ),
                validation_url=next(
                    (
                        arg.split("=", 1)[1]
                        for arg in options
                        if arg.startswith("--validation-url=")
                    ),
                    None,
                ),
                draft_validation_url=next(
                    (
                        arg.split("=", 1)[1]
                        for arg in options
                        if arg.startswith("--draft-validation-url=")
                    ),
                    None,
                ),
            )
        )
    )
