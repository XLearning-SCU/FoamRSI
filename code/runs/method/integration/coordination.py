"""Align parallel skill/tool changes, preserving validated tool behavior and patch ownership."""

import copy
import re
from pathlib import Path
from rsi.common import write, read
from rsi.policy import merge_update, policy_files, validate_case_references
from rsi.integration_workspace import local_edits
from rsi.native_tools import registry


def raw_merge(current, proposal):
    """Apply file edits before cross-file validation, so the coordinator can fix references."""
    updates = dict(proposal["files"])
    for edit in proposal.get("edits", []):
        name = edit["path"]
        text = updates.get(name, current.get(name))
        if text is None or not edit["old"] or text.count(edit["old"]) != 1:
            raise ValueError("Coordination edit anchor must match exactly once: " + name)
        updates[name] = text.replace(edit["old"], edit["new"], 1)
    return merge_update(current, updates, proposal.get("delete", []))


def precheck_tools(cfg, current, proposal, executor=None):
    """Reject invalid tools individually before asking the coordinator how to use them."""
    from rsi.tool_validation import run_test, tests_for, targets, subset, reject_closure
    from rsi.validation_scope import fixture_scope

    executor = executor or run_test
    rejected = set()
    checks = []
    accepted_files = dict(current)
    for change in proposal["changes"]:
        paths = [p for p in targets(proposal, change) if p.startswith("tools/")]
        if not paths or change["id"] in rejected:
            continue
        path = paths[0]
        if path in change.get("delete_files", []):
            accepted_files.pop(path, None)
            continue  # Stale skill instructions are removed during coordination.
        tests = []
        single = subset(proposal, {c["id"] for c in proposal["changes"] if c["id"] != change["id"]})
        try:
            merged = raw_merge(current, single)
            tests = tests_for(path, merged[path], registry(merged))
            # Individually valid tools must also have distinct API names together.
            registry(accepted_files | {path: merged[path]})
        except Exception as error:
            results = [{"passed": False, "reason": str(error)}]
        else:
            # Environment failures must escape, not masquerade as invalid tools.
            results = [executor(cfg, merged, test) for test in tests]
        passed = all(result.get("passed") is True for result in results)
        checks.append(
            {
                "tool": path,
                "passed": passed,
                "results": results,
                "fixture_scope": fixture_scope(tests),
            }
        )
        if not passed:
            rejected |= reject_closure(proposal, {change["id"]})
        else:
            accepted_files[path] = merged[path]
    return subset(proposal, rejected), {"checks": checks, "rejected_changes": sorted(rejected)}


def combine(value, current, provisional, proposal, groups, cases):
    """Compile coordinated prose back into the original independently owned changes."""
    from rsi.tool_validation import targets
    from rsi.evolution_pipeline import validate_integration, materialize_edits

    if (
        value.get("delete")
        or value.get("files")
        or any(c.get("id") != "C1" for c in value.get("changes", []))
    ):
        raise ValueError(
            "Coordination only edits existing retained files under C1; no new files or deletions"
        )
    final = raw_merge(provisional, value)
    changed = {name for name in final if final[name] != provisional[name]}
    retained_tools = {
        p
        for c in proposal["changes"]
        for p in targets(proposal, c)
        if p.startswith("tools/") and p in provisional
    }
    if any(not name.startswith("skills/") and name not in retained_tools for name in changed):
        raise ValueError("Coordination may only change skills and this round retained tools")
    removed_names = registry(provisional).keys() - registry(final).keys()
    for name in removed_names:
        pattern = r"(?<![\w-])" + re.escape(name) + r"(?![\w-])"
        if any(
            re.search(pattern, text) for path, text in final.items() if path.startswith("skills/")
        ):
            raise ValueError("Update stale skill invocation after tool rename: " + name)
    review = value.get("final_review")
    if not isinstance(review, str) or not review.strip():
        raise ValueError("Briefly state the coordination and preservation result")
    owners = {name: c["id"] for c in proposal["changes"] for name in targets(proposal, c)}
    declared = value.get("file_owners", {})
    if not isinstance(declared, dict) or any(n not in changed for n in declared):
        raise ValueError("file_owners may name only actually coordinated files")
    ids = {c["id"] for c in proposal["changes"]}
    for name in changed:
        owner = declared.get(name, owners.get(name))
        if owner not in ids or (name in owners and owner != owners[name]):
            raise ValueError(
                "Attribute each coordinated file to its original change or a retained tool change: "
                + name
            )
        if name not in owners:
            owner_paths = next(
                targets(proposal, c) for c in proposal["changes"] if c["id"] == owner
            )
            tool_coordination = any(p.startswith("tools/") for p in owner_paths)
            domain_index_sync = name == "skills/index.md" and any(
                p.startswith("skills/") and p not in {"skills/general.md", "skills/index.md"}
                for p in owner_paths
            )
            if not (tool_coordination or domain_index_sync):
                raise ValueError(
                    "Additional skill edits must coordinate a retained tool change or its domain index"
                )
        owners[name] = owner
    result = copy.deepcopy(proposal)
    result.update(files={}, edits=[], delete=[])
    for change in result["changes"]:
        change.update(edit_indices=[], new_files=[], delete_files=[])
    by_id = {c["id"]: c for c in result["changes"]}
    for name in sorted(current.keys() | final.keys()):
        if current.get(name) == final.get(name):
            continue
        if name not in owners:
            raise ValueError("Unowned coordinated file: " + name)
        owner = by_id[owners[name]]
        if name not in final:
            result["delete"].append(name)
            owner["delete_files"].append(name)
        elif name not in current:
            result["files"][name] = final[name]
            owner["new_files"].append(name)
        else:
            edits = local_edits(name, current[name], final[name])
            owner["edit_indices"].extend(
                range(len(result["edits"]), len(result["edits"]) + len(edits))
            )
            result["edits"].extend(edits)
    # If a skill now depends on a changed tool, rolling that tool back must also
    # roll back the dependent skill change. Existing unchanged tools need no edge.
    for tool_name, entry in registry(final).items():
        tool_owner = owners.get(entry["path"])
        if tool_owner is None:
            continue
        pattern = r"(?<![\w-])" + re.escape(tool_name) + r"(?![\w-])"
        for name, owner in owners.items():
            if (
                name.startswith("skills/")
                and name in final
                and owner != tool_owner
                and re.search(pattern, final[name])
            ):
                deps = by_id[owner].setdefault("depends_on", [])
                if tool_owner not in deps:
                    deps.append(tool_owner)
    result["final_review"] += "\nCoordination: " + review
    validate_integration(result, groups)
    materialize_edits(result, current)
    validate_case_references(final, cases)
    return result


def coordination_resume(work, provisional):
    path = Path(work) / "resume_coordinate.json"
    if not path.exists():
        return None
    resume = read(path)
    if not 0 <= int(resume["used_turns"]) < 200:
        raise ValueError("Coordinator has exhausted its 200-turn budget")
    if resume.get("restart_from_editor_outputs"):
        # Administrative clean restart: retain accounting, never restore drafts
        # or expose discarded feedback to the new model session.
        if resume.get("workspace") or resume.get("feedback"):
            raise ValueError("A clean coordinator restart cannot restore drafts or feedback")
        return resume
    source = Path(resume["workspace"])
    if not source.is_dir():
        raise ValueError("Missing coordinator repair workspace")
    for file in source.rglob("*"):
        if file.is_file() or file.is_symlink():
            parts = file.relative_to(source).parts
            if (
                file.is_symlink()
                or len(parts) != 3
                or parts[:2] != ("C1", "skills")
                or "/".join(parts[1:]) not in provisional
            ):
                raise ValueError(
                    "Coordinator resume must contain only existing skills, never tool code"
                )
    return resume


def run(session, cfg, parent, current, proposal, groups, round_dir, work, progress, progress_path):
    from rsi.tool_validation import targets

    checked, audit = precheck_tools(cfg, current, proposal)
    write(Path(round_dir) / "tool_precheck.json", audit)
    provisional = raw_merge(current, checked)
    base = Path(work) / "coordination_parent"
    # A cached coordination may only be reused against the exact same combined files.
    if base.exists() and policy_files(base) != provisional:
        raise ValueError("Combined policy changed before coordination; do not reuse its draft")
    for name, text in provisional.items():
        path = base / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    entries = registry(provisional)
    evidence_dir = Path(work) / "coordination_evidence"
    write(evidence_dir / "tool_precheck.json", audit)
    inputs = {
        "policy_root": str(base),
        "policy_paths": {n: str(base / n) for n in sorted(provisional)},
        "retained_changes": [
            {**c, "paths": sorted(targets(checked, c))} for c in checked["changes"]
        ],
        "available_tools": [
            {
                "name": name,
                "description": e["schema"]["function"]["description"],
                "parameters": e["schema"]["function"]["parameters"],
                "source_path": str(base / e["path"]),
            }
            for name, e in entries.items()
        ],
        "rejected_changes": audit["rejected_changes"],
        "parent_policy_root": str(parent),
        "editor_handoff": {
            "completed_work": proposal.get("final_review", ""),
            "execution_checks": [
                {
                    "tool": check["tool"],
                    "passed": check["passed"],
                    "fixture_scope": check.get("fixture_scope", []),
                    "test_results": [
                        {"passed": r.get("passed"), "reason": r.get("reason")}
                        for r in check["results"]
                    ],
                }
                for check in audit["checks"]
            ],
            "execution_evidence_path": str(evidence_dir / "tool_precheck.json"),
            "scope": (
                "The copied files already contain the completed editor work. "
                "Align when/how to call retained tools and resolve concrete conflicts or omissions. "
                "Reuse recorded execution evidence for unchanged code and inputs; "
                "these fixture checks do not prove semantic correctness or task success. "
                "Inspect source or case evidence to resolve an unclear claim, missing evidence "
                "or contradiction, preserving necessary correctness checks. "
                "Do not reselect capabilities, reconstruct completed edits, or polish unrelated prose. "
                "Once invocation, prerequisites, acceptance conditions and identified conflicts "
                "are resolved, submit the manifest."
            ),
        },
    }
    progress.update(stage="coordinate", active_sessions=["coordinate"])
    write(progress_path, progress)
    validated_tools = {}

    def validate(value):
        from rsi.tool_validation import tests_for, run_test
        from rsi.common import digest

        combined = combine(value, current, provisional, checked, groups, cfg["cases"])
        final = raw_merge(current, combined)
        entries = registry(final)
        for path, source in final.items():
            if not path.startswith("tools/") or source == provisional.get(path):
                continue
            key = digest({n: t for n, t in final.items() if n.startswith("tools/")}) + path
            if key not in validated_tools:
                results = [run_test(cfg, final, test) for test in tests_for(path, source, entries)]
                validated_tools[key] = [result for result in results if not result.get("passed")]
            if validated_tools[key]:
                raise ValueError(
                    "Changed tool failed final-code tests: "
                    + path
                    + " "
                    + str(validated_tools[key])[:2200]
                )
        return value

    overrides = {
        "integration_workspace_parent": str(base),
        "integration_budget_parent": str(parent),
        "integration_coordinator": True,
        "integration_edit_kind": "coordinate",
        "integration_coordination_paths": sorted(
            n
            for n in provisional
            if n.startswith("skills/") or any(n in targets(checked, c) for c in checked["changes"])
        ),
        "cc_max_retries": 0,
        "evolution_effort": "low",
    }
    resume = coordination_resume(work, provisional)
    if resume:
        remaining = 200 - int(resume["used_turns"])
        overrides.update(cc_max_turns=remaining, evolution_max_turns=remaining)
    if resume and not resume.get("restart_from_editor_outputs"):
        overrides.update(
            integration_initial_workspace=resume["workspace"],
            cc_max_turns=remaining,
            evolution_max_turns=remaining,
        )
        inputs["restored_coordination"] = {
            "used_turns": resume["used_turns"],
            "remaining_turns": remaining,
            "instruction": (
                "Prior skill coordination is restored in place. "
                "Tool code comes from the current validated batch, not the old draft. "
                "Check only outstanding conflicts and the supplied repair feedback, "
                "preserving completed guidance. Do not redo research or polish settled prose. "
                "Submit the manifest; let validation report exact capacity or ownership errors, "
                "then repair those locally instead of manually counting words."
            ),
            "feedback": resume.get("feedback", []),
        }
    patch, metric = session(
        "coordinated_consolidation",
        inputs,
        "coordinate",
        validate,
        read_directories=[base, Path(parent), evidence_dir],
        config_overrides=overrides,
    )
    if resume:
        earlier = resume["usage"]
        from rsi.usage import merge_usage

        metric = merge_usage(earlier, metric)
    result = combine(patch, current, provisional, checked, groups, cfg["cases"])
    write(
        Path(round_dir) / "harness_evolution_coordination.json",
        {"final_review": result["final_review"], "usage": metric, "tool_precheck": audit},
    )
    return result, metric
