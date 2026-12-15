"""Parallel skill/tool editing; the coordinator combines their validated outputs."""

from rsi.integration_workspace import SKILL_CHANGE_IDS, TOOL_CHANGE_IDS
import copy
import concurrent.futures
from pathlib import Path
from rsi.common import digest, slug, write, read
from rsi.policy import MAX_SKILL_WORDS


def select_evidence(analyses, groups, seed):
    failures = sum(a["outcome"] == "failure" for a in analyses)
    if len(analyses) > 16 or failures > 10:
        raise ValueError(
            "Resolution-aware Trajectory Reflection evidence allows at most sixteen reviews and ten failures"
        )
    ids = {a["task_id"] for a in analyses}
    if any(not set(g.get("task_ids", [])).issubset(ids) for g in groups):
        raise ValueError(
            "Resolution-aware Trajectory Reflection groups and Collaborative Harness Evolution must use the same sampled reviews"
        )
    return copy.deepcopy(analyses), copy.deepcopy(groups)


def groups_for_kind(groups, kind):
    other = "tool_recommendations" if kind == "skill" else "skill_recommendations"
    return [dict(g, **{other: []}) for g in groups]


def editor_groups(groups, kind):
    """Give editors both the proposed correction and the evidence to judge it."""
    return copy.deepcopy(groups_for_kind(groups, kind))


def validate_batch(value, groups, kind):
    from rsi.evolution_pipeline import validate_integration

    validate_integration(value, groups_for_kind(groups, kind))
    allowed_ids = set(SKILL_CHANGE_IDS if kind == "skill" else TOOL_CHANGE_IDS)
    if any(cid not in allowed_ids for cid in value.get("discard_changes", [])):
        raise ValueError("Only discard draft changes owned by this session")
    prefix = "skills/" if kind == "skill" else "tools/"
    owners = set()
    for change in value["changes"]:
        if change["id"] not in allowed_ids:
            raise ValueError("Use the assigned change IDs for this editing session")
        paths = set(change["new_files"] + change.get("delete_files", []))
        paths.update(value["edits"][i]["path"] for i in change["edit_indices"])
        if any(not p.startswith(prefix) for p in paths):
            raise ValueError("Skill and tool sessions must edit only their own file type")
        if kind == "tool" and len(paths) != 1:
            raise ValueError("Each tool change must own exactly one tools/*.py file")
        if paths & owners:
            raise ValueError("Keep all edits to one file in one change to avoid patch conflicts")
        owners.update(paths)
    return value


def assemble_batches(parts, groups):
    from rsi.evolution_pipeline import validate_integration

    result = {
        "rationale": "Apply supported skill and tool changes from two editing sessions.",
        "final_review": "",
        "decisions": [],
        "changes": [],
        "files": {},
        "edits": [],
        "delete": [],
    }
    for part in parts:
        offset = len(result["edits"])
        for c in part["changes"]:
            change = copy.deepcopy(c)
            change["edit_indices"] = [offset + i for i in c["edit_indices"]]
            result["changes"].append(change)
        result["decisions"].extend(copy.deepcopy(part["decisions"]))
        result["files"].update(part["files"])
        result["edits"].extend(part["edits"])
        result["delete"].extend(part["delete"])
        result["final_review"] += part["final_review"] + "\n"
    return validate_integration(result, groups)


def tool_failure_feedback(current, proposal, audit):
    """Keep an actionable failure inside the hook's 3000-character limit."""
    import json
    from rsi.coordination import raw_merge
    from rsi.native_tools import registry
    from rsi.tool_validation import tests_for

    failed = [c for c in audit["checks"] if not c["passed"]]
    if not failed:
        return "Tool dependencies failed: " + ", ".join(audit["rejected_changes"])
    check = failed[0]
    index, actual = next((i, r) for i, r in enumerate(check["results"]) if not r.get("passed"))
    info = {
        "tool": check["tool"],
        "test_index": index + 1,
        "actual": {
            k: (str(v)[:1000] if isinstance(v, str) else v)
            for k, v in actual.items()
            if k in ("returncode", "output", "reason", "mismatch")
        },
        "other_failed_tools": [c["tool"] for c in failed[1:]],
    }
    try:
        merged = raw_merge(current, proposal)
        test = tests_for(check["tool"], merged[check["tool"]], registry(merged))[index]
        expected = {
            k: v for k, v in test.items() if k.startswith("expected_") or k == "stdout_contains"
        }
        info["expected"] = json.dumps(expected, ensure_ascii=False)[:700]
    except (ValueError, KeyError, IndexError, SyntaxError):
        pass  # Structural test errors already contain the precise repair instruction.
    if len(json.dumps(info, ensure_ascii=False)) > 2600:
        info["actual"] = {
            k: v[:300] if isinstance(v, str) else v for k, v in info["actual"].items()
        }
        if "expected" in info:
            info["expected"] = info["expected"][:300]
    return (
        "Tool check failed. Repair this concrete case, then resubmit; other failures are listed "
        "and will be checked again. Preserve the promised behavior; do not weaken assertions. "
        + json.dumps(info, ensure_ascii=False)
    )


def run(
    session,
    parent,
    current,
    groups,
    analyses,
    feedback,
    round_dir,
    work,
    progress,
    progress_path,
    cfg=None,
    task_requirements=None,
):
    seed = digest(
        {"stage": "harness_evolution-evidence-v1", "round": str(round_dir), "analyses": analyses}
    )
    selected, advice = select_evidence(analyses, groups, seed)
    evidence = {
        "rule": "exact-trajectory_reflection-sample-no-resampling-v2",
        "seed": seed,
        "available_reviews": len(analyses),
        "selected_task_ids": [a["task_id"] for a in selected],
        "task_analyses": selected,
        "group_summaries": advice,
        "group_summary_origin": "Resolution-aware Trajectory Reflection summaries and Collaborative Harness Evolution use the same sampled task reviews.",
    }
    write(Path(round_dir) / "harness_evolution_input.json", evidence)
    metrics = {}
    parts = {}
    progress.update(
        planned_sessions=progress["task_total"] + 5,
        stage="edit_parallel",
        active_sessions=["edit_skill", "edit_tool"],
    )
    write(progress_path, progress)

    def edit(kind):
        evidence_dir = Path(work) / "editor_evidence" / kind
        review_index = []
        for analysis in selected:
            review_path = evidence_dir / (slug(analysis["task_id"]) + ".json")
            write(review_path, analysis)
            review_index.append(
                {
                    "task_id": analysis["task_id"],
                    "outcome": analysis["outcome"],
                    "review_path": str(review_path),
                }
            )
        examples = {}
        for analysis in selected:
            path = Path(round_dir) / "Rollouts/train" / slug(analysis["task_id"]) / "workspace/case"
            if path.is_dir():
                examples[analysis["task_id"]] = str(path)
        inputs = {
            "edit_kind": kind,
            "change_ids": list(SKILL_CHANGE_IDS if kind == "skill" else TOOL_CHANGE_IDS),
            "task_analyses": review_index,
            "group_summaries": editor_groups(advice, kind),
            "original_task_requirements": {
                a["task_id"]: task_requirements[a["task_id"]]
                for a in selected
                if task_requirements and a["task_id"] in task_requirements
            },
            "requirements_check": "Check review and recommendation claims against the original task requirements; preserve required work and completion conditions.",
            "group_summary_origin": evidence["group_summary_origin"],
            "previous_update_feedback": feedback,
            "policy_root": str(parent),
            "policy_paths": {name: str(Path(parent) / name) for name in sorted(current)},
            "evidence_case_paths": examples,
            "capacity_limits": {
                "words_per_skill": MAX_SKILL_WORDS,
                "skill_growth_percent": 30,
                "policy_characters": 300000,
                "enforcement": "advisory",
                "instruction": "Size references are not rejection limits. Remove clear duplication; preserve necessary knowledge and submit without numerical length polishing.",
            },
        }
        overrides = {
            "integration_workspace_parent": str(parent),
            "integration_edit_kind": kind,
            "cc_max_retries": 0,
        }
        repair_evidence_dirs = [evidence_dir]
        resume_path = Path(work) / "resume_edits.json"
        resume = read(resume_path).get(kind, {}) if resume_path.exists() else {}
        if resume:
            remaining = 200 - int(resume["used_turns"])
            if remaining <= 0:
                raise ValueError("The editor has already exhausted its 200-turn budget")
            overrides.update(
                integration_initial_workspace=resume["workspace"],
                cc_max_turns=remaining,
                evolution_max_turns=remaining,
            )
            inputs["restored_draft"] = {
                "manifest": resume.get("manifest"),
                "instruction": "Prior edits are restored in your workspace. Continue from those files; do not redo research or regenerate completed work.",
                "feedback": resume.get("feedback", []),
                "used_turns": resume["used_turns"],
                "remaining_turns": remaining,
            }
            if (resume.get("manifest") or {}).get("submitted_manifest"):
                # A submitted batch needs defect repair, not another selection pass.
                overrides["integration_repair_manifest"] = resume["manifest"]["submitted_manifest"]
                evidence_dir = Path(work) / "repair_evidence" / kind
                write(
                    evidence_dir / "reviews.json",
                    {"task_analyses": selected, "group_summaries": inputs["group_summaries"]},
                )
                inputs.update(
                    task_analyses=[],
                    group_summaries=[],
                    review_evidence_path=str(evidence_dir / "reviews.json"),
                    repair_scope="Preserve the submitted decisions and completed changes; repair the supplied defects. Read the original reviews only if needed to resolve a concrete uncertainty.",
                )
                repair_evidence_dirs.append(evidence_dir)
        overrides["evolution_effort"] = "low"

        def validate(value):
            # Validate ownership here. CC's staged submission validator also
            # requires the latest tool files to pass their cached fixture checks,
            # returning failures to the same live editor before it can finish.
            return validate_batch(value, advice, kind)

        part, metric = session(
            "collaborative_harness_evolution",
            inputs,
            "edit_" + kind,
            validate,
            read_directories=[Path(parent)]
            + [Path(p) for p in examples.values()]
            + repair_evidence_dirs,
            config_overrides=overrides,
        )
        if resume:
            earlier = resume["usage"]
            from rsi.usage import merge_usage

            metric = merge_usage(earlier, metric)
        return part, metric

    # Persist progress from this thread only; sessions have separate workspaces and journals.
    errors = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        futures = {pool.submit(edit, kind): kind for kind in ("skill", "tool")}
        for future in concurrent.futures.as_completed(futures):
            kind = futures[future]
            try:
                parts[kind], metrics[kind] = future.result()
            except Exception as error:
                progress["active_sessions"].remove("edit_" + kind)
                progress.update(stage="edit_failed")
                progress.setdefault("errors", {})["edit_" + kind] = str(error)
                write(progress_path, progress)
                errors.append(error)
                continue
            progress["active_sessions"].remove("edit_" + kind)
            progress["implemented_changes"] = sum(len(p["changes"]) for p in parts.values())
            write(progress_path, progress)
    if errors:
        raise errors[0]
    result = assemble_batches([parts[k] for k in ("skill", "tool")], advice)
    supplied = {d["recommendation_id"] for d in result["decisions"]}
    for group in groups:
        for field in ("skill_recommendations", "tool_recommendations"):
            for rec in group[field]:
                if rec["id"] not in supplied:
                    result["decisions"].append(
                        {
                            "recommendation_id": rec["id"],
                            "decision": "reject",
                            "reason": "No supporting task in the Collaborative Harness Evolution review sample.",
                            "coverage": "Outside this update's sampled evidence.",
                        }
                    )
    from rsi.evolution_pipeline import validate_integration

    validate_integration(result, groups)
    write(
        Path(round_dir) / "harness_evolution_implementation.json",
        {
            "mode": "parallel-edit-coordinate-v1",
            "selected_task_ids": evidence["selected_task_ids"],
            "group_summaries": advice,
            "sessions": metrics,
        },
    )
    return result, metrics
