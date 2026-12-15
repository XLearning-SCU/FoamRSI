"""Evolution runs CC in a dedicated host directory; the miniSWE base is unchanged."""

import os
import json
from pathlib import Path
import shlex
import signal
import subprocess
import time
import sys
from rsi.common import digest, read, write, cc_limits, cc_environment
from rsi.gateway import Gateway
from rsi.prompt_templates import prompt_text


def integration_tool_contract():
    return prompt_text("tool_evolution_contract")


def direct_tool_edit(cfg):
    # Semantic review and implementation need reasoning by default. Direct mode is an explicit opt-in.
    return (
        cfg.get("integration_reasoning", True) is False
        and (
            cfg.get("integration_edit_kind") in {"skill", "tool"}
            or cfg.get("integration_selected_change", {}).get("kind") in {"skill", "tool"}
        )
        and cfg.get("model", "").lower().startswith("qwen")
    )


class CCContextLimitError(RuntimeError):
    """A context budget failure needs inspection rather than an automatic retry."""

    retryable = False

    def __init__(self, job, reason, budget):
        self.reason = reason
        self.budget = budget
        super().__init__(
            f"CC context budget exhausted ({reason}); automatic retry disabled; inspect {job}"
        )


class CCSessionFailedError(RuntimeError):
    """A permanent failure or an exhausted session retry budget."""

    retryable = False


class CCNoProgressError(CCSessionFailedError):
    """A local editor stalled; independent tool changes may still proceed."""


class IntegrationProgressGuard:
    """Stop consecutive output-limit continuations that never issue a tool call."""

    def __init__(self, max_stalled=2):
        self.seen = set()
        self.stalled = []
        self.max_stalled = max_stalled
        self.grace_call = None

    def check(self, job):
        pending = None
        for call in sorted((Path(job) / "api_calls").glob("*")):
            if call.name in self.seen:
                continue
            if not (call / "status.json").exists():
                pending = call.name
                break
            try:
                status = read(call / "status.json")
                choices = []
                if (call / "response.sse").exists():
                    for line in (call / "response.sse").read_text().splitlines():
                        if line.startswith("data:") and line[5:].strip() != "[DONE]":
                            choices.extend(json.loads(line[5:]).get("choices", []))
                elif (call / "response.json").exists():
                    choices = read(call / "response.json").get("choices", [])
            except (ValueError, OSError):
                break
            self.seen.add(call.name)
            truncated = any(c.get("finish_reason") == "length" for c in choices)
            used_tool = any(
                (c.get("delta") or c.get("message") or {}).get("tool_calls") for c in choices
            )
            if status.get("ok") and truncated and not used_tool:
                self.stalled.append(call.name)
            else:
                self.stalled = []
                self.grace_call = None
        # Examine all completed responses before deciding: a newer tool call
        # may already have broken the historical sequence of truncations.
        if len(self.stalled) >= self.max_stalled:
            # Allow ONE already-started response to finish. Never kill a live
            # tool call on the strength of older truncations; the existing
            # session deadline still bounds a hung upstream response.
            if pending and self.grace_call is None:
                self.grace_call = pending
            if pending and pending == self.grace_call:
                return
            write(
                Path(job) / "integration_stalled.json",
                {
                    "calls": self.stalled,
                    "reason": f"{self.max_stalled} consecutive output-limit responses without tool calls",
                    "automatic_retry": False,
                    "workspace_preserved": True,
                },
            )
            raise CCNoProgressError(
                f"Collaborative Harness Evolution made no tool progress across {self.max_stalled} output-limit responses; inspect {job}; automatic retry disabled"
            )


def check_context_budget(job):
    for name in ("context_limit", "context_usage_violation"):
        path = Path(job) / (name + ".json")
        if path.is_file():
            raise CCContextLimitError(job, name, read(path))
    if (Path(job) / "fatal_gateway_error.json").is_file():
        raise CCSessionFailedError(f"CC provider quota exhausted; inspect {job}")


def policy_length_tool_enabled(cfg):
    return bool(
        cfg.get("integration_workspace_parent")
        and (
            cfg.get("integration_coordinator")
            or not (cfg.get("integration_selected_change") or cfg.get("integration_edit_kind"))
        )
    )


def cc_arguments(cfg, work=None, settings=None, contract=None, read_dirs=()):
    work = Path(work or "/workspace/task")
    settings = Path(settings or "/workspace/task/agent/claude-config/settings.json")
    contract = Path(contract or "/contract.md")
    args = [
        cfg["cc_binary"],
        "-p",
        "--verbose",
        "--output-format",
        "stream-json",
        "--permission-mode",
        "dontAsk",
        "--setting-sources",
        "",
        "--model",
        cfg["model"],
        "--effort",
        cfg["evolution_effort"],
        "--max-turns",
        str(cc_limits(cfg)["max_turns"]),
        "--tools",
        "default",
        "--allowedTools",
        "Bash,Read,Write,Edit,Glob,Grep,NotebookEdit,ToolSearch,CronCreate,CronDelete,CronList,EnterWorktree,ExitWorktree,ListAgents,ReportFindings,ScheduleWakeup,SendMessage,TaskStop,Workflow",
        "--disallowedTools",
        "WebSearch,WebFetch,Agent,Task",
        "--strict-mcp-config",
        "--mcp-config",
        '{"mcpServers":{}}',
        "--disable-slash-commands",
        "--settings",
        str(settings),
        "--append-system-prompt-file",
        str(contract),
    ]
    if cfg.get("evolution_review_mode"):
        review_tools = (
            "Read,Glob,Grep,Write,Edit"
            if cfg.get("integration_workspace_parent")
            else "Read,Glob,Grep,Write"
        )
        args[args.index("--tools") + 1] = review_tools
        args[args.index("--allowedTools") + 1] = review_tools
        if policy_length_tool_enabled(cfg):
            args[args.index("--mcp-config") + 1] = str(work / "harness_evolution-mcp.json")
            args[args.index("--allowedTools") + 1] += (
                ",mcp__harness_evolution__check_policy_lengths"
            )
    for directory in read_dirs:
        args += ["--add-dir", str(Path(directory).resolve())]
    return shlex.join(args)


def collect_result(job, validator=None):
    """Recover only a successful, unambiguous Write recorded in this session."""
    job = Path(job).resolve()
    target = job / "work/result.json"
    check_context_budget(job)

    def validate(value):
        if not isinstance(value, dict):
            raise ValueError("CC result must be a JSON object")
        return validator(value) if validator else value

    canonical = validate(read(target)) if target.is_file() and not target.is_symlink() else None
    log = job / "agent/console.log"
    if not log.is_file():
        raise ValueError(f"No session trajectory for recovery: {job}")
    writes = {}
    successful = set()
    finished = False
    for line in log.read_text().splitlines():
        try:
            row = json.loads(line)
        except (ValueError, TypeError):
            continue
        if (
            row.get("type") == "result"
            and not row.get("is_error")
            and row.get("subtype") == "success"
        ):
            finished = True
        content = row.get("message", {}).get("content", [])
        if not isinstance(content, list):
            continue
        for block in content:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "tool_use" and block.get("name") == "Write":
                args = block.get("input", {})
                if isinstance(args.get("file_path"), str) and isinstance(args.get("content"), str):
                    writes[block.get("id")] = args
            if block.get("type") == "tool_result" and not block.get("is_error"):
                successful.add(block.get("tool_use_id"))
    if not finished:
        raise ValueError(f"Session did not complete successfully; cannot recover: {job}")
    meta = read(job / "manifest.json")
    roots = [job] + [Path(p).resolve() for p in meta.get("read_directories", [])]
    candidates = {}
    for call_id, args in writes.items():
        path = Path(args["file_path"])
        if call_id not in successful or not path.is_absolute() or path.name != "result.json":
            continue
        if not path.is_file() or path.is_symlink():
            continue
        resolved = path.resolve()
        if not any(resolved.is_relative_to(root) for root in roots):
            continue
        try:
            written = json.loads(args["content"])
            actual = read(path)
            if written != actual:
                continue
            value = validate(actual)
        except (ValueError, TypeError):
            continue
        candidates[resolved] = value
    if canonical is None and len(candidates) != 1:
        raise ValueError(
            f"Expected one valid result from successful session Write calls, found {len(candidates)}: {job}"
        )
    source, value = (target, canonical) if canonical is not None else next(iter(candidates.items()))
    write(target, value)
    write(job / "result.json", value)
    audit = {
        "source": str(source),
        "target": str(target),
        "method": "successful trajectory Write + file content equality + schema validation",
        "hash": digest(value),
        "removed_misplaced_copy": False,
    }
    # Remove only validated, session-specific generated copies, including duplicates.
    cleaned = []
    for generated in candidates:
        if generated == target:
            continue
        for root in roots[1:]:
            if generated.is_relative_to(root) and job.name in generated.relative_to(root).parts:
                archive = job / "misplaced_outputs" / str(len(cleaned)) / "result.json"
                write(archive, candidates[generated])
                generated.unlink()
                cleaned.append(str(generated))
                parent = generated.parent
                while parent != root and job.name in parent.relative_to(root).parts:
                    if any(parent.iterdir()):
                        break
                    parent.rmdir()
                    parent = parent.parent
                break
    audit["removed_misplaced_copy"] = bool(cleaned)
    audit["cleaned_paths"] = cleaned
    write(job / "output_recovery.json", audit)
    return value


def completed_review_write(job, validator=None):
    """A successful Write is the review's terminal action; no extra model turn needed."""
    target = job / "work/result.json"
    log = job / "agent/console.log"
    if not target.is_file() or target.is_symlink():
        return None
    try:
        value = read(target)
    except (ValueError, OSError):
        return None
    if not isinstance(value, dict):
        return None
    writes = {}
    success = set()
    for line in log.read_text().splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        content = row.get("message", {}).get("content", [])
        for block in content if isinstance(content, list) else []:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "tool_use" and block.get("name") == "Write":
                args = block.get("input", {})
                if args.get("file_path") == str(target):
                    writes[block.get("id")] = args.get("content", "")
            if block.get("type") == "tool_result" and not block.get("is_error"):
                success.add(block.get("tool_use_id"))
    for call, content in writes.items():
        if call not in success:
            continue
        try:
            if json.loads(content) != value:
                continue
        except ValueError:
            continue
        return validator(value) if validator else value
    return None


def failed_attempt_details(job):
    """Retain generated output and failure metadata before disposable calls are removed."""
    if job is None:
        return {}
    job = Path(job)
    details = {}
    target = job / "work/result.json"
    try:
        if target.is_file() and not target.is_symlink() and target.stat().st_size <= 500000:
            details["generated_result"] = read(target)
    except (OSError, ValueError):
        pass
    failures = []
    for path in sorted((job / "api_calls").glob("*/status.json")):
        try:
            row = read(path)
        except (OSError, ValueError):
            continue
        if row and not row.get("ok"):
            failures.append(
                {
                    k: v
                    for k, v in row.items()
                    if k
                    in {"reason", "error", "error_type", "http_status", "upstream_called", "ok"}
                }
            )
    if failures:
        details["transport_failures"] = failures
    console = job / "agent/console.log"
    try:
        # Read the tail only; never copy private reasoning into the retry journal.
        with console.open("rb") as source:
            source.seek(max(0, console.stat().st_size - 262144))
            tail = source.read().decode(errors="replace")
        for line in tail.splitlines():
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if row.get("type") == "result" and row.get("is_error"):
                details["cc_terminal_error"] = {
                    k: v for k, v in row.items() if k in {"subtype", "is_error", "errors", "result"}
                }
    except OSError:
        pass
    return details


class CCClient:
    def __init__(self, cfg, path, cancel_event=None):
        if cfg.get("evolution_scaffold") != "cc":
            raise ValueError("Evolution must use CC")
        if cfg.get("evolution_effort") not in {"low", "medium", "high"}:
            raise ValueError("Unsupported evolution effort")
        from rsi.generation_model import generation_config

        self.cfg = generation_config(cfg)
        self.path = Path(path).resolve()
        self.client = self
        self.cancel_event = cancel_event

    def close(self):
        pass

    def json(self, prompt, read_dirs=(), validator=None):
        """Retry only this CC task, with a durable budget across process restarts."""
        read_dirs = tuple(read_dirs)
        max_retries = int(self.cfg.get("cc_max_retries", 2))
        if not 0 <= max_retries <= 2:
            raise CCSessionFailedError(
                "CC allows zero to two retries after the initial attempt (three attempts total)"
            )
        identity = {
            "prompt": digest(prompt),
            "model": self.cfg["model"],
            "effort": self.cfg["evolution_effort"],
            "limits": cc_limits(self.cfg),
            "auto_compact": bool(self.cfg.get("evolution_auto_compact", True)),
            "read_dirs": [str(Path(path).resolve()) for path in read_dirs],
            "max_retries": max_retries,
        }
        if self.cfg.get("integration_workspace_parent"):
            from rsi.policy import policy_hash

            identity["integration_workspace"] = {
                "protocol": "staged-files-v1",
                "parent": policy_hash(self.cfg["integration_workspace_parent"]),
            }
            identity["tool_contract_hash"] = digest(integration_tool_contract())
        if self.cfg.get("integration_selected_change"):
            identity["selected_change"] = self.cfg["integration_selected_change"]
            identity["tool_thinking"] = "disabled" if direct_tool_edit(self.cfg) else "default"
        if self.cfg.get("integration_edit_kind"):
            identity["edit_kind"] = self.cfg["integration_edit_kind"]
            identity["tool_thinking"] = "disabled" if direct_tool_edit(self.cfg) else "default"
        if self.cfg.get("integration_initial_workspace"):
            from rsi.policy import policy_hash

            identity["initial_draft_hash"] = policy_hash(self.cfg["integration_initial_workspace"])
        if self.cfg.get("integration_coordinator"):
            identity["coordinator"] = True
        if self.cfg.get("integration_edit_kind") == "tool" or self.cfg.get(
            "integration_coordinator"
        ):
            from rsi.evolution_continuation import RECOVERY_VERSION

            identity["harness_evolution_recovery"] = RECOVERY_VERSION
        if self.cfg.get("repair_generated_skill"):
            identity["repair_generated_skill"] = True
        journal = Path(self.cfg.get("cc_retry_state_path", self.path / "attempts.json"))
        state = (
            read(journal)
            if journal.exists()
            else {"identity": identity, "attempts": [], "state": "pending"}
        )
        if state.get("identity") != identity:
            raise CCSessionFailedError(
                "CC retry inputs changed; use a new compatible work directory"
            )
        if state.get("state") == "running" and state["attempts"]:
            state["attempts"][-1].update(state="interrupted", finished_at=time.time())
            state["state"] = "retry_pending"
            write(journal, state)
        if state.get("state") == "succeeded":
            value = state["result"]
            return validator(value) if validator else value
        if state.get("state") == "permanent_failure":
            last = state["attempts"][-1]
            error_type = (
                CCNoProgressError
                if last.get("error_type") == "CCNoProgressError"
                else CCSessionFailedError
            )
            raise error_type(last["error"])
        while len(state["attempts"]) < max_retries + 1:
            if self.cancel_event is not None and self.cancel_event.is_set():
                raise CCSessionFailedError("CC task cancelled after another task failed")
            feedback = [
                {
                    "attempt": a["attempt"],
                    "error_type": a.get("error_type", "Interrupted"),
                    "error": a.get("error", "Previous session was interrupted")[:2500],
                    "terminal_error": a.get("cc_terminal_error", {}),
                }
                for a in state["attempts"][-2:]
            ]
            attempt_prompt = prompt
            if feedback:
                attempt_prompt += "\n\n## Previous attempt feedback\n" + json.dumps(
                    feedback, ensure_ascii=False
                )
                attempt_prompt += (
                    "\nCorrect the reported failure while following every original requirement. "
                )
                attempt_prompt += (
                    "Use the requested output path; do not repeat an invalid output unchanged.\n"
                )
            previous = state["attempts"][-1] if state["attempts"] else {}
            draft = previous.get("generated_result")
            repair = (
                self.cfg.get("repair_generated_skill")
                and previous.get("error_type") == "ValueError"
                and isinstance(draft, dict)
                and set(draft) == {"skill"}
                and isinstance(draft["skill"], str)
            )
            integration_repair = (
                self.cfg.get("integration_workspace_parent")
                and previous.get("error_type") == "ValueError"
                and isinstance(draft, dict)
                and isinstance(draft.get("changes"), list)
                and previous.get("job")
                and (Path(previous["job"]) / "work/changes").is_dir()
            )
            integration_resume = (
                self.cfg.get("integration_workspace_parent")
                and previous.get("error_type") == "TimeoutExpired"
                and previous.get("job")
                and (Path(previous["job"]) / "work/changes").is_dir()
            )
            if repair:
                attempt_prompt += (
                    "\n\n## Local repair only\n"
                    "Repair the existing draft below for the reported validation errors. "
                    "Do not reopen case files, inspect the environment or redo research. "
                    "Preserve unrelated content and source-supported claims. "
                    "Write the corrected JSON to {output_path}, then finish.\n"
                    + json.dumps(draft, ensure_ascii=False)
                )
            if integration_repair:
                attempt_prompt += (
                    "\n\n## Local integration repair only\n"
                    "The program restores the previous staged edits and plan in {edit_workspace}. "
                    "Preserve recommendation decisions and selected mechanisms. Do not redo selection or research. "
                    "Correct only the reported validation issue and necessary dependent metadata. "
                    "For a rule-description word limit, shorten that description only, without changing skill/tool files. "
                    "For policy capacity errors, locally repair the affected files while retaining their useful content. "
                    "Read the staged files if needed and Write the repaired manifest to {output_path}.\n"
                    + json.dumps(draft, ensure_ascii=False)
                )
            elif integration_resume:
                attempt_prompt += (
                    "\n\n## Resume timed-out staged edits\n"
                    "The program restores the previous attempt's files in {edit_workspace}. "
                    "They are unfinished drafts, not accepted changes. Inspect and preserve useful existing work; "
                    "do not restart research or recreate completed files. Repair and revalidate the current "
                    "implementation, explicitly defer incomplete work, and submit the required compact manifest. "
                    "All original validation and selection requirements still apply.\n"
                )
            attempt = {
                "attempt": len(state["attempts"]) + 1,
                "state": "running",
                "started_at": time.time(),
                "attempt_prompt_hash": digest(attempt_prompt),
            }
            attempt["mode"] = (
                "local_repair"
                if repair or integration_repair
                else "draft_resume"
                if integration_resume
                else "generation"
            )
            if feedback:
                attempt["retry_feedback"] = feedback
            state["attempts"].append(attempt)
            state["state"] = "running"
            write(journal, state)
            self.last_job = None
            try:
                original_cfg = self.cfg
                if repair:
                    self.cfg = self.cfg | {"evolution_review_mode": True, "cc_max_turns": 12}
                elif integration_repair:
                    self.cfg = self.cfg | {
                        "integration_repair_source": str(Path(previous["job"]) / "work/changes"),
                        "integration_repair_manifest": draft,
                    }
                elif integration_resume:
                    self.cfg = self.cfg | {
                        "integration_repair_source": str(Path(previous["job"]) / "work/changes")
                    }
                try:
                    value = self._json_once(attempt_prompt, () if repair else read_dirs, validator)
                finally:
                    self.cfg = original_cfg
            except (RuntimeError, ValueError, OSError, subprocess.TimeoutExpired) as error:
                cancelled = self.cancel_event is not None and self.cancel_event.is_set()
                permanent = (
                    not getattr(error, "retryable", True)
                    or cancelled
                    or isinstance(error, (FileNotFoundError, PermissionError))
                    or (
                        self.last_job is not None
                        and (self.last_job / "fatal_gateway_error.json").exists()
                    )
                )
                if self.last_job is not None:
                    for path in (self.last_job / "api_calls").glob("*/status.json"):
                        try:
                            status = read(path)
                        except (ValueError, OSError):
                            continue
                        if status.get("http_status") in (401, 403):
                            permanent = True
                attempt.update(
                    state="failed",
                    error_type=type(error).__name__,
                    error=str(error),
                    retryable=not permanent,
                    finished_at=time.time(),
                    job=str(self.last_job) if self.last_job else None,
                )
                attempt.update(failed_attempt_details(self.last_job))
                if isinstance(error, CCContextLimitError):
                    attempt.update(reason=error.reason, context_budget=error.budget)
                state["state"] = "permanent_failure" if permanent else "retry_pending"
                write(journal, state)
                if permanent:
                    if isinstance(error, CCContextLimitError):
                        raise
                    if isinstance(error, CCNoProgressError):
                        raise CCNoProgressError(f"CC task cannot be retried: {error}") from error
                    raise CCSessionFailedError(f"CC task cannot be retried: {error}") from error
                if len(state["attempts"]) >= max_retries + 1:
                    break
                delay = float(self.cfg.get("cc_retry_delay_seconds", 5)) * min(
                    attempt["attempt"], 3
                )
                if self.cancel_event is not None:
                    self.cancel_event.wait(delay)
                else:
                    time.sleep(delay)
                continue
            attempt.update(
                state="succeeded",
                finished_at=time.time(),
                job=str(self.last_job) if self.last_job else None,
            )
            state.update(state="succeeded", result=value)
            write(journal, state)
            return value
        state["state"] = "exhausted"
        write(journal, state)
        raise CCSessionFailedError(
            f"CC task failed after {len(state['attempts'])} attempts; "
            f"retry budget exhausted; see {journal}"
        )

    def _json_once(self, prompt, read_dirs=(), validator=None):
        if self.cancel_event is not None and self.cancel_event.is_set():
            raise RuntimeError("Evolution cancelled")
        cfg = self.cfg
        job = self.path / str(time.time_ns())
        work = job / "work"
        work.mkdir(parents=True)
        self.last_job = job
        output_path = str(work / "result.json")
        workspace = None
        tool_submission_check = None
        tool_contract_path = None
        tool_contract_hash = None
        if cfg.get("integration_workspace_parent"):
            from rsi.integration_workspace import prepare, compile_result

            workspace = work / "changes"
            current = prepare(
                cfg["integration_workspace_parent"],
                workspace,
                provisional=bool(cfg.get("integration_coordinator")),
            )
            draft_source = cfg.get("integration_repair_source") or cfg.get(
                "integration_initial_workspace"
            )
            if draft_source:
                from rsi.integration_workspace import restore_workspace

                restore_workspace(draft_source, workspace)
            from rsi.integration_workspace import seed_tool

            seed_tool(workspace, current, cfg.get("integration_selected_change"))
            tool_contract_path = work / "tool_contract.md"
            tool_contract_text = integration_tool_contract()
            tool_contract_path.write_text(tool_contract_text)
            tool_contract_hash = digest(tool_contract_text)
            if policy_length_tool_enabled(cfg):
                write(
                    work / "harness_evolution-mcp.json",
                    {
                        "mcpServers": {
                            "harness_evolution": {
                                "command": sys.executable,
                                "args": [
                                    str(Path(__file__).with_name("integration_checks.py")),
                                    str(Path(cfg["integration_workspace_parent"]).resolve()),
                                    str(workspace),
                                    str(
                                        Path(
                                            cfg.get("integration_budget_parent")
                                            or cfg["integration_workspace_parent"]
                                        ).resolve()
                                    ),
                                ],
                            }
                        }
                    },
                )
            original_validator = validator

            def staged_validator(value):
                if cfg.get("integration_selected_change"):
                    from rsi.edit_scope import validate_edit

                    validate_edit(value, cfg["integration_selected_change"])
                if cfg.get("integration_repair_manifest"):
                    from rsi.integration_workspace import preserve_selection

                    preserve_selection(cfg["integration_repair_manifest"], value)
                compiled = compile_result(value, current, workspace)
                # Validate the final manifest while drafts and the editor session
                # are still available. Tool acceptance below returns concrete
                # execution/registration failures to this editor for repair.
                if not (cfg.get("integration_selected_change") or cfg.get("integration_edit_kind")):
                    from rsi.integration_checks import length_report

                    report = length_report(
                        cfg["integration_workspace_parent"],
                        workspace,
                        planned_changes=value["changes"],
                        budget_parent=cfg.get("integration_budget_parent"),
                    )
                    if not report["ok"]:
                        raise ValueError(
                            "Staged policy exceeds capacity; repair affected files only: "
                            + json.dumps(report, ensure_ascii=False)
                        )
                result = original_validator(compiled) if original_validator else compiled
                if tool_submission_check is not None:
                    tool_submission_check(value)
                return result

            validator = staged_validator
            if cfg.get("integration_selected_change"):
                write(work / "edit_scope.json", cfg["integration_selected_change"])
            if cfg.get("integration_coordinator"):
                write(
                    work / "coordinate_scope.json",
                    {"id": "C1", "workspace_files": cfg["integration_coordination_paths"]},
                )
        rendered_prompt = prompt.replace("{output_path}", output_path).replace(
            "{edit_workspace}", str(workspace) if workspace else ""
        )
        if cfg.get("integration_selected_change"):
            rendered_prompt = rendered_prompt.replace(
                "{change_id}", cfg["integration_selected_change"]["id"]
            )
        if workspace:
            rendered_prompt = rendered_prompt.replace(
                "{tool_contract_path}", str(tool_contract_path)
            ).replace("{tool_contract_hash}", tool_contract_hash)
        (work / "prompt.txt").write_text(rendered_prompt)
        output = job / "agent"
        settings = output / "claude-config"
        settings.mkdir(parents=True)
        auto_compact = bool(cfg.get("evolution_auto_compact", True))
        setting_values = {
            "autoCompactEnabled": auto_compact,
            "effortLevel": cfg["evolution_effort"],
        }
        if cfg.get("evolution_review_mode"):
            hook = shlex.join(
                [sys.executable, str(Path(__file__).with_name("review_hook.py")), output_path]
                + ([str(workspace)] if workspace else [])
                + (["--skills-only"] if cfg.get("final_cleanup") else [])
                + (
                    ["--edit-scope=" + str(work / "edit_scope.json")]
                    if cfg.get("integration_selected_change")
                    else []
                )
                + (
                    ["--edit-kind=" + cfg["integration_edit_kind"]]
                    if cfg.get("integration_edit_kind")
                    else []
                )
                + (
                    ["--edit-scope=" + str(work / "coordinate_scope.json")]
                    if cfg.get("integration_coordinator")
                    else []
                )
            )
            setting_values["hooks"] = {
                event: [
                    {
                        "matcher": (
                            "Read|Glob|Grep|Write|Edit" if event == "PostToolUse" else "Write|Edit"
                        )
                        if workspace
                        else "Write",
                        "hooks": [{"type": "command", "command": hook, "timeout": 10}],
                    }
                ]
                for event in ("PreToolUse", "PostToolUse")
            }
        write(settings / "settings.json", setting_values)
        contract = job / "contract.md"
        contract_text = prompt_text("cc_contract").replace("{output_path}", output_path)
        if workspace and cfg.get("final_cleanup"):
            contract_text += f"\nCollaborative Harness Evolution.2: preserve meaning and all capabilities; only edit existing skill prose under {workspace}/C1. Tools and the measured source policy are immutable. Do not perform Resolution-aware Trajectory Reflection recommendation selection. Check lengths and write the cleanup manifest to {output_path} last.\n"
        elif workspace and cfg.get("integration_coordinator"):
            contract_text += (
                f"\nCoordinate existing skills and this round retained tools under {workspace}/C1/. "
                "Make local corrections or simplifications only; changed tools must pass fresh execution checks. "
                "Align skill invocation guidance with actual tools and consolidate duplicated prose, "
                "preserving useful capabilities. All size thresholds are advisory, never submission blockers. Use mcp__harness_evolution__check_policy_lengths only for a useful size summary; "
                "do not manually count words or estimate the savings of alternative phrases. "
                f"Write the compact manifest to {output_path} last.\n"
            )
        elif workspace and cfg.get("integration_edit_kind"):
            kind = cfg["integration_edit_kind"]
            contract_text += (
                f"\nEdit {kind} files directly in {workspace}, using the assigned change IDs. "
                "Choose only necessary changes while editing; no separate selection or plan file. "
                "Keep changes focused and preserve useful capabilities; a later coordinator aligns both outputs. "
                f"Write the compact decision and changed-path manifest to {output_path} last; never embed source.\n"
            )
        elif workspace and cfg.get("integration_selected_change"):
            selected = cfg["integration_selected_change"]
            contract_text += (
                f"\nImplement only {selected['id']} in {workspace}. Selection is fixed. "
                "Use Edit for existing files and Write only for new files. "
                "Finish with changed paths only; do not reproduce decisions, source or a final essay.\n"
            )
        elif workspace:
            contract_text += f"\nReview Resolution-aware Trajectory Reflection suggestions, save a brief selection to {workspace}/plan.json, then implement one selected change at a time under C1 through C10, with at most three skill-only changes and three tool changes. A tool and its necessary skill guidance count together as one tool change. Each starts from the parent. Use mcp__harness_evolution__check_policy_lengths for word counts; never count manually. After an output truncation, read plan.json and staged files and take the next concrete tool action instead of restarting the review. Finish by writing only the compact decision manifest to {output_path}; do not embed file contents or patches.\n"
        contract.write_text(contract_text)
        write(
            job / "manifest.json",
            {
                "scaffold": "cc",
                "execution": "host_directory",
                "model": cfg["model"],
                "tool_thinking": "disabled" if direct_tool_edit(cfg) else "default",
                "effort": cfg["evolution_effort"],
                "limits": cc_limits(cfg),
                "auto_compact": auto_compact,
                "max_turns": cc_limits(cfg)["max_turns"],
                "prompt_hash": digest(prompt),
                "rendered_prompt_hash": digest(rendered_prompt),
                "output_path": output_path,
                "read_directories": [str(Path(p).resolve()) for p in read_dirs],
                "tool_contract_path": str(tool_contract_path) if tool_contract_path else None,
                "tool_contract_hash": tool_contract_hash,
                "tools": (
                    (
                        "Read,Glob,Grep,Write,Edit"
                        + (
                            ",mcp__harness_evolution__check_policy_lengths"
                            if policy_length_tool_enabled(cfg)
                            else ""
                        )
                    )
                    if workspace
                    else "Read,Glob,Grep,Write"
                )
                if cfg.get("evolution_review_mode")
                else "default",
                "edit_workspace": str(workspace) if workspace else None,
                "disabled_tools": ["WebSearch", "WebFetch", "Agent", "Task"],
                "network_tools": False,
                "bash": not cfg.get("evolution_review_mode", False),
                "subagents": False,
            },
        )
        if not Path(cfg["cc_binary"]).is_file():
            raise FileNotFoundError("Configured CC binary is missing")
        gateway_options = {}
        if cfg.get("cc_report_input_usage"):
            from rsi.cc_usage import CountedTransformer

            gateway_options["transformer_factory"] = CountedTransformer
        local_recovery = cfg.get("integration_edit_kind") == "tool" or cfg.get(
            "integration_coordinator"
        )
        if local_recovery:
            from rsi.evolution_continuation import transformer_factory

            gateway_options["transformer_factory"] = transformer_factory(
                "coordinate" if cfg.get("integration_coordinator") else "tool",
                counted=bool(cfg.get("cc_report_input_usage")),
            )
        if direct_tool_edit(cfg):
            gateway_options["chat_template_kwargs"] = {"enable_thinking": False}
        gateway = Gateway(
            model=cfg["model"],
            reasoning_effort=None if direct_tool_edit(cfg) else cfg["evolution_effort"],
            temperature=cfg.get("temperature", 0.6),
            max_output_tokens=cc_limits(cfg)["max_output_tokens"],
            context_tokens=cc_limits(cfg)["context_tokens"],
            **gateway_options,
        )
        route = gateway.register(job)
        # Do not pass host API keys, proxy settings or plugin configuration to CC.
        env = {
            k: v
            for k, v in os.environ.items()
            if k in {"PATH", "HOME", "USER", "LANG", "LC_ALL", "TMPDIR"}
        }
        env.update(
            {
                "ANTHROPIC_API_KEY": "local-route-only",
                "ANTHROPIC_BASE_URL": route,
                "ANTHROPIC_MODEL": cfg["model"],
                "ANTHROPIC_DEFAULT_SONNET_MODEL": cfg["model"],
                "ANTHROPIC_DEFAULT_OPUS_MODEL": cfg["model"],
                "ANTHROPIC_DEFAULT_HAIKU_MODEL": cfg["model"],
                "CLAUDE_CONFIG_DIR": str(settings),
                "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
                **cc_environment(cfg, auto_compact=auto_compact),
            }
        )
        command = shlex.split(
            cc_arguments(cfg, work, settings / "settings.json", contract, read_dirs)
        )
        review_result = None
        submission_validator = None
        progress_guard = (
            IntegrationProgressGuard(max_stalled=3 if local_recovery else 2) if workspace else None
        )
        try:
            if cfg.get("evolution_review_mode") and validator is not None:
                from rsi.review_validation import ReviewValidator

                draft_check = None
                if workspace and cfg.get("integration_edit_kind") == "tool":
                    from rsi.tool_validation import draft_validator

                    draft_check = draft_validator(cfg, workspace)
                    from rsi.tool_validation import editor_submission_validator

                    tool_submission_check = editor_submission_validator(
                        workspace, draft_check, current=current
                    )
                submission_validator = ReviewValidator(validator, draft_validator=draft_check)
                for entry in setting_values["hooks"]["PreToolUse"]:
                    for hook in entry["hooks"]:
                        hook["command"] += " --validation-url=" + submission_validator.url
                        hook["timeout"] = 120
                if submission_validator.draft_url:
                    for entry in setting_values["hooks"]["PostToolUse"]:
                        for hook in entry["hooks"]:
                            hook["command"] += (
                                " --draft-validation-url=" + submission_validator.draft_url
                            )
                            hook["timeout"] = 120
                write(settings / "settings.json", setting_values)
            with (work / "prompt.txt").open() as inp, (output / "console.log").open("w") as log:
                process = subprocess.Popen(
                    command,
                    cwd=work,
                    env=env,
                    stdin=inp,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    start_new_session=True,
                )
                try:
                    session_timeout = cfg.get("evolution_task_timeout", 7200)
                    deadline = time.monotonic() + session_timeout
                    while process.poll() is None:
                        if (
                            submission_validator is not None
                            and submission_validator.fatal_error is not None
                        ):
                            raise submission_validator.fatal_error
                        check_context_budget(job)
                        if cfg.get("evolution_review_mode"):
                            review_result = completed_review_write(job, validator)
                            if review_result is not None:
                                os.killpg(process.pid, signal.SIGTERM)
                                try:
                                    process.wait(timeout=5)
                                except subprocess.TimeoutExpired:
                                    os.killpg(process.pid, signal.SIGKILL)
                                    process.wait()
                                break
                        if progress_guard:
                            progress_guard.check(job)
                        if self.cancel_event is not None and self.cancel_event.is_set():
                            raise RuntimeError("Evolution cancelled after another session failed")
                        if time.monotonic() > deadline:
                            raise subprocess.TimeoutExpired(command, session_timeout)
                        try:
                            process.wait(timeout=0.5)
                        except subprocess.TimeoutExpired:
                            pass
                    rc = process.returncode
                    if cfg.get("evolution_review_mode") and review_result is None:
                        review_result = completed_review_write(job, validator)
                    if progress_guard and review_result is None:
                        progress_guard.check(job)
                except BaseException:
                    try:
                        os.killpg(process.pid, signal.SIGTERM)
                    except ProcessLookupError:
                        pass
                    try:
                        process.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        os.killpg(process.pid, signal.SIGKILL)
                        process.wait()
                    raise
        finally:
            if submission_validator is not None:
                submission_validator.close()
            gateway.shutdown()
            gateway.server_close()
        check_context_budget(job)
        if review_result is not None:
            write(job / "result.json", review_result)
            return review_result
        if rc:
            raise RuntimeError(f"CC evolution session failed (exit {rc}); inspect {job}")
        return collect_result(job, validator)
