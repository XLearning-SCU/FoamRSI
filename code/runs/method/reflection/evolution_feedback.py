"""Small, deterministic feedback about the immediately preceding measured update."""

from pathlib import Path

from rsi.common import read
from rsi.evolution_score import rollout_score
from rsi.policy import policy_hash
from rsi.runtime_identity import CONFIG_KEYS


def capability_usage(parent, rollout, tasks, changes):
    """Observed exposure/calls, not proof that a capability caused the outcome."""
    import ast
    import json
    from rsi.common import slug

    changed = {p for c in changes for p in c["files"]}
    paths = sorted(
        changed | {p.relative_to(parent).as_posix() for p in (parent / "tools").glob("*.py")}
    )
    names = {}
    for path in paths:
        source = parent / path
        if path.startswith("tools/") and source.is_file():
            try:
                for node in ast.parse(source.read_text()).body:
                    if isinstance(node, ast.Assign) and any(
                        getattr(t, "id", "") == "TOOL_SPEC" for t in node.targets
                    ):
                        names[path] = ast.literal_eval(node.value)["name"]
            except (ValueError, SyntaxError, KeyError, TypeError):
                pass
    stats = {
        p: {
            "file": p,
            "changed": p in changed,
            "tasks_observed": 0,
            "native_calls": 0,
            "returned_results": 0,
            "explicit_error_results": 0,
            "reported_checks_failed": 0,
            "reported_checks_passed": 0,
            "result_signals": {},
            "returned_bytes": 0,
            "operation_windows": [],
            "examples": [],
            "failure_examples": [],
        }
        for p in paths
    }
    available = 0
    assistant_turns = bash_calls = 0
    for task in tasks:
        trajectory = rollout / slug(task) / "agent/trajectory.json"
        if not trajectory.is_file():
            continue
        try:
            messages = read(trajectory)["messages"]
        except (OSError, ValueError, KeyError, TypeError):
            continue
        available += 1
        observed, call_paths = set(), {}
        for index, message in enumerate(messages):
            assistant_turns += message.get("role") == "assistant"
            for call in message.get("tool_calls", []) or []:
                fn = call.get("function", {})
                bash_calls += fn.get("name") == "bash"
                for path in paths:
                    if fn.get("name") == names.get(path) and path in names:
                        observed.add(path)
                        stats[path]["native_calls"] += 1
                        if call.get("id"):
                            call_paths[call["id"]] = (path, index, fn.get("arguments", ""))
                    elif "/policy/" + path in str(fn.get("arguments", "")):
                        observed.add(path)
            # Literal file references in calls are only access evidence, not proof of reading.
            matched = call_paths.get(message.get("tool_call_id"))
            if message.get("role") == "tool" and matched:
                path, call_index, arguments = matched
                stats[path]["returned_results"] += 1
                stats[path]["returned_bytes"] += len(
                    str(message.get("content", "")).encode("utf-8")
                )
                try:
                    result = json.loads(message.get("content", ""))
                except (ValueError, TypeError):
                    result = {}
                payload = result
                if isinstance(result, dict) and isinstance(result.get("output"), str):
                    try:
                        payload = json.loads(result["output"])
                    except (ValueError, TypeError):
                        payload = {}
                error = isinstance(result, dict) and (
                    result.get("error")
                    or result.get("is_error")
                    or result.get("returncode") not in (None, 0)
                )
                error = error or (isinstance(payload, dict) and bool(payload.get("error")))
                if error:
                    stats[path]["explicit_error_results"] += 1
                verdict = payload.get("checks_passed") if isinstance(payload, dict) else None
                if verdict is True:
                    stats[path]["reported_checks_passed"] += 1
                elif verdict is False:
                    stats[path]["reported_checks_failed"] += 1
                signals = []
                if isinstance(payload, dict):
                    for key in (
                        "found",
                        "ready",
                        "no_deviations",
                        "partial",
                        "coverage_complete",
                        "checks_passed",
                    ):
                        if isinstance(payload.get(key), bool):
                            signals.append(key + ":" + str(payload[key]).lower())
                    # Count reported diagnostics/coverage signals, not inferred tool defects.
                    for key in (
                        "notes",
                        "skipped",
                        "added_entries",
                        "added_files",
                        "missing_files",
                        "omitted",
                    ):
                        value = payload.get(key)
                        summary = payload.get("summary")
                        if value is None and isinstance(summary, dict):
                            value = summary.get(key)
                        present = any(value.values()) if isinstance(value, dict) else bool(value)
                        if present:
                            signals.append(key + ":present")
                for signal in signals:
                    counts = stats[path]["result_signals"]
                    counts[signal] = counts.get(signal, 0) + 1
                diagnostic = bool(
                    error
                    or any(
                        s.endswith(":present")
                        or s
                        in {
                            "found:false",
                            "ready:false",
                            "no_deviations:false",
                            "coverage_complete:false",
                            "checks_passed:false",
                            "partial:true",
                        }
                        for s in signals
                    )
                )
                windows = stats[path]["operation_windows"]
                # At most two windows per capability, retaining the first diagnostic
                # when earlier ordinary calls would otherwise fill both slots.
                if len(windows) < 2 or (diagnostic and not any(w["diagnostic"] for w in windows)):

                    def nearby_bash(start, stop):
                        return [
                            {
                                "message_index": i,
                                "arguments": str(c.get("function", {}).get("arguments", ""))[:240],
                            }
                            for i in range(start, stop)
                            for c in messages[i].get("tool_calls", []) or []
                            if c.get("function", {}).get("name") == "bash"
                        ]

                    window = {
                        "task_id": task,
                        "tool_call_id": message.get("tool_call_id"),
                        "call_message_index": call_index,
                        "result_message_index": index,
                        "diagnostic": diagnostic,
                        "signals": signals,
                        "arguments_excerpt": str(arguments)[:240],
                        "result_excerpt": json.dumps(payload, ensure_ascii=False)[:600],
                        "nearby_bash_before": nearby_bash(max(0, call_index - 6), call_index)[-2:],
                        "nearby_bash_after": nearby_bash(index + 1, min(len(messages), index + 7))[
                            :2
                        ],
                    }
                    if len(windows) == 2:
                        windows[-1] = window
                    else:
                        windows.append(window)
                if (error or verdict is False) and task not in stats[path]["failure_examples"]:
                    if len(stats[path]["failure_examples"]) < 3:
                        stats[path]["failure_examples"].append(task)
        for path in observed:
            stats[path]["tasks_observed"] += 1
            if len(stats[path]["examples"]) < 3:
                stats[path]["examples"].append(task)
    return {
        "trajectories_available": available,
        "tasks_total": len(tasks),
        "observed_assistant_turns": assistant_turns,
        "observed_bash_calls": bash_calls,
        "capabilities": list(stats.values()),
        "caution": "Native calls and explicit /policy/ path references only. Error results may be useful "
        "diagnoses, not broken tools. No observed access does not prove non-use: general/index "
        "may be pinned, paths may be relative, and prose may guide actions without a read. "
        "Signals are literal reports, not correctness verdicts. Windows use zero-based message "
        "indices and truncated excerpts, at most two per capability (first calls plus a diagnostic). "
        "Nearby bash is temporal context, not proven preparation, duplication or causality. "
        "Returned bytes are not tokens. Use sampled observations to judge effects; do not delete on counts alone.",
    }


def previous_update(parent, round_dir):
    parent, round_dir = Path(parent).resolve(), Path(round_dir).resolve()
    if parent.name != "candidate":
        return {"status": "no_previous_update"}
    previous = parent.parent
    result_path = previous / "evolution_result.json"
    before_dir = previous / "Rollouts/train"
    after_dir = round_dir / "Rollouts/train"
    needed = [
        result_path,
        before_dir / "manifest.json",
        before_dir / "summary.json",
        after_dir / "manifest.json",
        after_dir / "summary.json",
    ]
    if not all(p.is_file() for p in needed):
        return {
            "status": "unavailable",
            "reason": "Previous update or paired rollout is incomplete",
        }
    result, before_id, after_id = map(read, [result_path, needed[1], needed[3]])
    if (
        before_id["policy_hash"] != result["identity"]["parent"]
        or after_id["policy_hash"] != policy_hash(parent)
        or before_id["task_hash"] != after_id["task_hash"]
        or any(before_id["config"].get(k) != after_id["config"].get(k) for k in CONFIG_KEYS)
    ):
        raise ValueError("Previous-update feedback policy, tasks or configuration mismatch")
    before, after = read(needed[2]), read(needed[4])
    if before["total"] != after["total"] or after["total"] != len(after_id["tasks"]):
        raise ValueError("Previous-update feedback requires paired complete rollouts")
    scores = [rollout_score(m) for m in (before, after)]
    runtime_comparable = before_id.get("fixed_runtime") == after_id.get("fixed_runtime")
    same_assignment = before_id.get("model_assignment", {}).get("task_models") == after_id.get(
        "model_assignment", {}
    ).get("task_models")
    comparable = runtime_comparable and same_assignment and all(s["eligible"] for s in scores)

    def metrics(m, score):
        return {
            k: m.get(k)
            for k in (
                "total",
                "passed",
                "executable",
                "mean_tokens",
                "mean_turns",
                "usage_missing_calls",
            )
        } | {
            "success_rate": score.get("success_rate"),
            "score": score["score"],
            "token_usage_complete": score["eligible"],
        }

    proposal = result["proposal"]
    changes = []
    for change in proposal["changes"]:
        paths = [proposal["edits"][i]["path"] for i in change.get("edit_indices", [])]
        paths += change.get("new_files", []) + change.get("delete_files", [])
        changes.append(
            {
                "id": change["id"],
                "files": sorted(set(paths)),
                "rule": change["rule"],
                "expected_effect": change["expected_effect"],
            }
        )
    from rsi.evidence_quality import infrastructure_failure

    excluded = []
    from rsi.common import slug

    for task in after_id["tasks"]:
        for directory in (before_dir, after_dir):
            status_path = directory / slug(task) / "status.json"
            if status_path.exists() and infrastructure_failure(read(status_path)):
                excluded.append(task)
                break
    if excluded:
        return {
            "status": "infrastructure_contaminated",
            "update": previous.name,
            "changes": changes,
            "excluded_task_ids": excluded,
            "capability_usage": capability_usage(
                parent, after_dir, [t for t in after_id["tasks"] if t not in excluded], changes
            ),
            "caution": "Aggregate comparison suppressed because infrastructure failures contaminate it. "
            "Use only eligible sampled task reviews; do not treat infrastructure outcomes as policy failures.",
        }
    # Per-task transitions keep regressions visible beside aggregate metrics.
    paired = []
    for task in after_id["tasks"]:
        paths = [directory / slug(task) / "status.json" for directory in (before_dir, after_dir)]
        if not all(path.is_file() for path in paths):
            continue
        old_task, new_task = map(read, paths)
        if any(item.get("state") != "finished" for item in (old_task, new_task)):
            continue
        old_model = (
            before_id.get("model_assignment", {})
            .get("task_models", {})
            .get(task, before_id["config"].get("model"))
        )
        new_model = (
            after_id.get("model_assignment", {})
            .get("task_models", {})
            .get(task, after_id["config"].get("model"))
        )
        old_pass = old_task.get("score", {}).get("passed")
        new_pass = new_task.get("score", {}).get("passed")
        if not isinstance(old_pass, bool) or not isinstance(new_pass, bool):
            continue
        from rsi.usage import cost_complete

        complete_usage = all(
            item.get("usage_complete") is True
            and cost_complete(item)
            and cost_complete(item.get("usage", {}))
            for item in (old_task, new_task)
        )
        old_tokens, new_tokens = old_task.get("tokens"), new_task.get("tokens")
        paired.append(
            {
                "task_id": task,
                "before_passed": old_pass,
                "after_passed": new_pass,
                "before_model": old_model,
                "after_model": new_model,
                "transition": "model_changed"
                if old_model != new_model
                else "retained_success"
                if old_pass and new_pass
                else "regression"
                if old_pass
                else "recovery"
                if new_pass
                else "repeated_failure",
                "before_observed_tokens": old_tokens,
                "after_observed_tokens": new_tokens,
                "token_delta": new_tokens - old_tokens
                if runtime_comparable
                and old_model == new_model
                and complete_usage
                and isinstance(old_tokens, (int, float))
                and isinstance(new_tokens, (int, float))
                else None,
            }
        )
    return {
        "status": "measured",
        "update": previous.name,
        "changes": changes,
        "paired_task_outcomes": paired,
        "capability_usage": capability_usage(parent, after_dir, after_id["tasks"], changes),
        "before": metrics(before, scores[0]),
        "after": metrics(after, scores[1]),
        "delta": {
            "passed": after["passed"] - before["passed"]
            if runtime_comparable and same_assignment
            else None,
            "mean_tokens": after["mean_tokens"] - before["mean_tokens"] if comparable else None,
            "score": scores[1]["score"] - scores[0]["score"] if comparable else None,
        },
        "score_comparable": comparable,
        "model_assignment_comparable": same_assignment,
        "runtime_comparable": runtime_comparable,
        "selection": "Continued as parent; this is not evidence of improvement.",
        "caution": "One paired rollout measures the combined update, not causality of each edit. "
        "Missing usage makes token/score deltas unavailable. Expected effects are hypotheses. "
        + (
            "Solver assignments changed between rounds; aggregate changes are not paired policy gains. "
            if not same_assignment
            else ""
        )
        + (
            "Runtime code changed: all deltas are unavailable; do not attribute differences to policy evolution."
            if not runtime_comparable
            else ""
        ),
    }
