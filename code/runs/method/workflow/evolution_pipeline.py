"""Experience-first evolution: separate skill/tool budgets, and 30% growth."""

import concurrent.futures
from pathlib import Path
from rsi.common import digest, read, write, slug, cc_limits
from rsi.policy import (
    policy_hash,
    policy_files,
    validate_policy,
    apply_candidate,
    validate_update,
    allowed,
    deletable,
    merge_update,
)
from rsi.cc_evolver import CCClient, CCContextLimitError

PROMPT_NAMES = (
    "trajectory_reflection",
    "successful_trajectory_reflection",
    "unresolved_trajectory_reflection",
    "collaborative_harness_evolution",
    "coordinated_consolidation",
)
PIPELINE_ID = "foamrsi-native-skills-tools-v1"
EVOLUTION_SURFACE = ["skills/*.md", "tools/*.py"]
EVOLUTION_LIMITS = {
    "lessons_per_task": 3,
    "candidates_per_group": 10,
    "candidates_per_type": 5,
    "integrated_changes": 6,
    "changes_per_type": 3,
    "policy_growth_percent": 30,
    "change_rule_words": 90,
}


def review_cc_config(cfg, stage):
    if stage == "trajectory_reflection":
        return dict(cfg, cc_context_tokens=128000, cc_compact_tokens=80000, cc_max_retries=2)
    if stage in (
        "successful_trajectory_reflection",
        "unresolved_trajectory_reflection",
        "collaborative_harness_evolution",
        "coordinated_consolidation",
    ):
        return dict(
            cfg,
            cc_context_tokens=200000,
            cc_compact_tokens=120000,
            cc_max_turns=200,
            evolution_max_turns=200,
        )
    raise ValueError("Unknown evolution stage: " + stage)


def synthesize_outcomes(analyses, rows, policy_context, feedback, session, completed, workers=15):
    """Independent outcome groups share a frozen policy and retain deterministic output order."""

    def one(group):
        members = [r for r in analyses if r["outcome"] == group]
        ids = [r["task_id"] for r in members]
        inputs = {
            "task_ids": ids,
            "analyses": members,
            "original_task_requirements": {
                r["task_id"]: r["question"] for r in rows if r["task_id"] in ids and "question" in r
            },
            "requirements_check": "Check review claims against the original task requirements; do not classify required work as optional or partial execution as task completion.",
            "current_policy": policy_context,
            "previous_update_feedback": feedback,
        }
        return session(
            {
                "success": "successful_trajectory_reflection",
                "failure": "unresolved_trajectory_reflection",
            }[group],
            inputs,
            group,
            lambda value: validate_group(value, group, ids),
        )

    results = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, min(2, workers))) as pool:
        futures = {pool.submit(one, group): group for group in ("success", "failure")}
        for future in concurrent.futures.as_completed(futures):
            group = futures[future]
            value, metric = future.result()
            results[group] = value
            completed(group, metric)
    return [results[group] for group in ("success", "failure")]


def policy_word_count(policy):
    return sum(
        len(text.split())
        for name, text in policy.items()
        if name.startswith("skills/") and name.endswith(".md")
    )


def policy_length_budget(current_policy):
    before = policy_word_count(current_policy)
    percent = EVOLUTION_LIMITS["policy_growth_percent"]
    return {
        "before_words": before,
        "max_after_words": before * (100 + percent) // 100,
        "max_growth_percent": percent,
        "capacity_enforcement": "advisory",
    }


def validate_task(value, row):
    if not isinstance(value, dict):
        raise ValueError("Reflection must be a JSON object")
    # Identity and outcome are trusted input metadata, not model judgments.
    value = dict(value, task_id=row["task_id"], outcome=row["outcome"])
    if "model" in row:
        value["model"] = row["model"]
    if not isinstance(value.get("diagnosis"), dict):
        raise ValueError("Missing diagnosis")
    lessons = value.get("lessons")
    if not isinstance(lessons, list):
        raise ValueError("Missing neutral lessons list")
    if len(lessons) > EVOLUTION_LIMITS["lessons_per_task"]:
        raise ValueError("At most three independent lessons per task")
    normalized = []
    for lesson in lessons:
        if isinstance(lesson, dict):
            lesson = dict(lesson)
            if isinstance(lesson.get("evidence"), str):
                lesson["evidence"] = [lesson["evidence"]]
        if (
            not isinstance(lesson, dict)
            or not isinstance(lesson.get("lesson"), str)
            or not lesson["lesson"].strip()
            or not isinstance(lesson.get("evidence"), list)
            or not lesson["evidence"]
            or any(not isinstance(item, str) or not item.strip() for item in lesson["evidence"])
        ):
            raise ValueError("Lessons require a lesson statement and evidence")
        normalized.append(lesson)
    return dict(value, lessons=normalized)


def validate_group(value, group, task_ids):
    if value.get("group") != group or sorted(value.get("task_ids", [])) != sorted(task_ids):
        raise ValueError("Group membership mismatch")
    ids = []
    for key in ("skill_recommendations", "tool_recommendations"):
        if not isinstance(value.get(key), list):
            raise ValueError("Missing " + key)
        if len(value[key]) > EVOLUTION_LIMITS["candidates_per_type"]:
            raise ValueError("At most five candidates per policy type in each outcome group")
        for item in value[key]:
            if (
                not isinstance(item, dict)
                or not item.get("id")
                or not item.get("proposal")
                or not item.get("evidence")
            ):
                raise ValueError("Recommendations require an ID, proposal and evidence")
            if not item.get("supporting_tasks") or not set(item["supporting_tasks"]).issubset(
                task_ids
            ):
                raise ValueError("Recommendation cites tasks outside its group")
            ids.append(item["id"])
    if len(ids) > EVOLUTION_LIMITS["candidates_per_group"]:
        raise ValueError("At most ten candidates per outcome group")
    if len(ids) != len(set(ids)):
        raise ValueError("Duplicate recommendation IDs")
    return value


def validate_integration(value, groups):
    expected = [
        r["id"]
        for g in groups
        for field in ("skill_recommendations", "tool_recommendations")
        for r in g[field]
    ]
    decisions = value.get("decisions")
    if not isinstance(decisions, list) or sorted(
        d.get("recommendation_id", "") for d in decisions
    ) != sorted(expected):
        raise ValueError("Integration must account for every recommendation exactly once")
    if any(
        d.get("decision") not in {"accept", "merge", "reject"} or not d.get("reason")
        for d in decisions
    ):
        raise ValueError("Invalid integration decision")

    def explained(text):
        return isinstance(text, str) and bool(text.strip())

    # A single decision reason suffices; coverage/necessity are optional legacy metadata.
    if not explained(value.get("final_review")):
        raise ValueError("Integration requires a final consolidation review")
    if (
        not isinstance(value.get("files"), dict)
        or not isinstance(value.get("delete"), list)
        or any(not isinstance(n, str) or not deletable(n) for n in value["delete"])
        or len(value["delete"]) != len(set(value["delete"]))
    ):
        raise ValueError("Invalid candidate patch")
    changes = value.get("changes")
    if not isinstance(changes, list) or len(changes) > EVOLUTION_LIMITS["integrated_changes"]:
        raise ValueError(
            "At most six independent changes are allowed (three skill and three tool changes)"
        )
    retained = {d["recommendation_id"] for d in decisions if d["decision"] != "reject"}
    assigned = []
    indices = []
    new_files = []
    ids = []
    deleted_files = []
    for change in changes:
        if not isinstance(change, dict) or any(
            not explained(change.get(k)) for k in ("id", "rule", "applicability", "expected_effect")
        ):
            raise ValueError("Each change needs one rule, applicability and expected effect")
        if (
            not isinstance(change.get("recommendation_ids"), list)
            or not change["recommendation_ids"]
        ):
            raise ValueError("Each change must be supported by retained candidates")
        if not isinstance(change.get("edit_indices"), list) or not isinstance(
            change.get("new_files"), list
        ):
            raise ValueError("Changes must own their patch operations")
        deletes = change.get("delete_files", [])
        if not isinstance(deletes, list) or any(
            not isinstance(n, str) or not deletable(n) for n in deletes
        ):
            raise ValueError("Invalid owned deletions")
        if not change["edit_indices"] and not change["new_files"] and not deletes:
            raise ValueError("Each retained change must produce a patch")
        if any(type(i) is not int for i in change["edit_indices"]):
            raise ValueError("Edit indices must be integers")
        ids.append(change["id"])
        assigned.extend(change["recommendation_ids"])
        indices.extend(change["edit_indices"])
        new_files.extend(change["new_files"])
        deleted_files.extend(deletes)
    if len(ids) != len(set(ids)):
        raise ValueError("Change IDs must be unique")
    if sorted(assigned) != sorted(retained):
        missing = sorted(retained - set(assigned))
        duplicate = sorted({r for r in assigned if assigned.count(r) > 1})
        extra = sorted(set(assigned) - retained)
        raise ValueError(
            f"Recommendation ownership mismatch: unassigned={missing}, duplicated={duplicate}, not retained={extra}. "
            "Assign each accepted or merged recommendation to exactly one existing change recommendation_ids list, or reject it."
        )
    if sorted(indices) != list(range(len(value.get("edits", [])))) or sorted(new_files) != sorted(
        value["files"]
    ):
        raise ValueError("Every patch operation must belong to exactly one change")
    if sorted(deleted_files) != sorted(value["delete"]):
        raise ValueError("Every deletion must belong to exactly one change")
    for change in changes:
        dependencies = change.get("depends_on", [])
        if not isinstance(dependencies, list) or any(
            d not in ids or d == change["id"] for d in dependencies
        ):
            raise ValueError("Invalid change dependencies")
    for edit in value.get("edits", []):
        if (
            not isinstance(edit, dict)
            or set(edit) != {"path", "old", "new"}
            or not all(isinstance(v, str) for v in edit.values())
        ):
            raise ValueError("Edits require string path, old and new")
    if not all(isinstance(k, str) and isinstance(v, str) for k, v in value["files"].items()):
        raise ValueError("Policy files must map string paths to text")
    validate_change_budgets(value)
    for change in changes:
        tool_paths = {
            p
            for p in change["new_files"]
            if p.startswith("tools/") and "TOOL_SPEC" in value["files"][p]
        }
        tool_paths |= {
            value["edits"][i]["path"]
            for i in change["edit_indices"]
            if value["edits"][i]["path"].startswith("tools/")
        }
        if len(tool_paths) > 1:
            raise ValueError(
                "Each tool must have its own change; declare dependencies for coupled tools"
            )
    return value


def validate_change_budgets(value):
    """Count actual patch paths; tool usage guidance shares the tool's budget."""
    counts = {"skill": 0, "tool": 0}
    for change in value["changes"]:
        paths = list(change.get("new_files", [])) + list(change.get("delete_files", []))
        paths += [value["edits"][i]["path"] for i in change.get("edit_indices", [])]
        kind = "tool" if any(p.startswith("tools/") for p in paths) else "skill"
        counts[kind] += 1
    if any(n > EVOLUTION_LIMITS["changes_per_type"] for n in counts.values()):
        raise ValueError("At most three skill changes and three tool changes independently")
    return counts


def materialize_edits(value, current_policy):
    """Apply unambiguous local edits without asking the model to rewrite whole files."""
    files = dict(value["files"])
    edits = value.get("edits", [])
    if not isinstance(edits, list):
        raise ValueError("edits must be a list")
    edited = {}
    for edit in edits:
        if not isinstance(edit, dict) or set(edit) != {"path", "old", "new"}:
            raise ValueError("Each edit requires path, old and new")
        name, old, new = edit["path"], edit["old"], edit["new"]
        if not all(isinstance(x, str) for x in (name, old, new)):
            raise ValueError("Edit fields must be strings")
        if name not in current_policy or name in files:
            raise ValueError("Edit must target an existing file not also rewritten")
        content = edited.get(name, current_policy[name])
        if old == "" and content == "":
            edited[name] = new
        else:
            if not old or content.count(old) != 1:
                raise ValueError("Edit anchor must match exactly once: " + name)
            edited[name] = content.replace(old, new, 1)
    combined = files | edited
    for name in combined:
        if not allowed(name):
            raise ValueError("FoamRSI changes only skills/*.md and tools/*.py")
    if any(name in current_policy and current_policy[name] for name in files):
        raise ValueError("Nonempty existing files require localized edits, not full rewrites")
    budget = policy_length_budget(current_policy)
    merged = validate_update(current_policy, combined, value.get("delete", []))
    after = policy_word_count(merged)
    return dict(
        value,
        files=combined,
        length={**budget, "after_words": after, "net_words": after - budget["before_words"]},
    )


REVIEW_SAMPLE_RULE = "recurring-failures-max-ten-success-token-weighted-fill-sixteen-v5"


def success_review_history(round_dir):
    """Read completed earlier rounds in this experiment, keyed by exact task ID."""
    import re

    round_dir = Path(round_dir)
    match = re.fullmatch(r"Iteration_(\d+)", round_dir.name)
    if not match:
        return []
    current = int(match.group(1))
    history = []
    for path in round_dir.parent.glob("Iteration_*/trajectory_reflection_result.json"):
        previous = re.fullmatch(r"Iteration_(\d+)", path.parent.name)
        if previous and int(previous.group(1)) < current:
            result = read(path)
            ids = result.get("review_sampling", {}).get("selected_success_task_ids")
            if ids is None:
                ids = [a["task_id"] for a in result["task_analyses"] if a["outcome"] == "success"]
            history.append(
                {"iteration": int(previous.group(1)), "selected_success_task_ids": sorted(set(ids))}
            )
    return sorted(history, key=lambda item: item["iteration"])


def failure_review_history(round_dir):
    """Count failures from full prior completed rollouts, not the selected reviews."""
    import re
    from rsi.evidence_quality import infrastructure_failure

    round_dir = Path(round_dir)
    match = re.fullmatch(r"Iteration_(\d+)", round_dir.name)
    if not match:
        return []
    history = []
    for summary in round_dir.parent.glob("Iteration_*/Rollouts/train/summary.json"):
        previous = re.fullmatch(r"Iteration_(\d+)", summary.parents[2].name)
        if not previous or int(previous.group(1)) >= int(match.group(1)):
            continue
        rollout = summary.parent
        meta = read(rollout / "manifest.json")
        from rsi.training_contract import is_evolution_split, validate_training_manifest

        if not is_evolution_split(meta):
            continue

        validate_training_manifest(meta)
        failures = []
        complete = True
        for task in meta["tasks"]:
            path = rollout / slug(task)
            status = read(path / "status.json")
            if status.get("state") != "finished":
                complete = False
                break
            agent_result = path / "agent/agent_result.json"
            agent_status = read(agent_result).get("status") if agent_result.exists() else None
            if (
                not infrastructure_failure(status, agent_status)
                and status.get("score", {}).get("passed") is False
            ):
                failures.append(task)
        if complete:
            history.append(
                {"iteration": int(previous.group(1)), "failed_task_ids": sorted(set(failures))}
            )
    return sorted(history, key=lambda item: item["iteration"])


def failure_counts(failure_history):
    counts = {}
    for item in failure_history:
        for task in set(item["failed_task_ids"]):
            counts[task] = counts.get(task, 0) + 1
    return counts


def sample_review_rows(rows, seed, success_history=(), failure_history=()):
    """Keep failure priority; sample successes by token weight without replacement.

    success_history remains accepted for historical callers, but never affects selection.
    Each row is one trajectory: use its input+output tokens, not tokens per model call.
    Unknown/nonpositive usage gets the mean valid weight, not an assumed zero cost.
    """
    import math
    import random

    counts = failure_counts(failure_history)
    failed_rows = sorted(
        (r for r in rows if r["outcome"] == "failure"),
        key=lambda r: (
            -counts.get(r["task_id"], 0),
            digest({"seed": seed, "task_id": r["task_id"]}),
        ),
    )
    failures = {r["task_id"] for r in failed_rows[:10]}
    successes = sorted((r for r in rows if r["outcome"] == "success"), key=lambda r: r["task_id"])

    def token_weight(row):
        from rsi.usage import cost_complete

        value = row.get("tokens")
        return (
            float(value)
            if isinstance(value, (int, float))
            and not isinstance(value, bool)
            and math.isfinite(value)
            and value > 0
            and cost_complete(row)
            and cost_complete(row.get("usage", {}))
            else None
        )

    known = [value for row in successes if (value := token_weight(row)) is not None]
    fallback = sum(known) / len(known) if known else 1.0
    weights = [token_weight(row) or fallback for row in successes]
    rng = random.Random(seed)
    selected = set(failures)
    for _ in range(min(16 - len(failures), len(successes))):
        index = rng.choices(range(len(successes)), weights=weights, k=1)[0]
        selected.add(successes.pop(index)["task_id"])
        weights.pop(index)
    return [row for row in rows if row["task_id"] in selected]


def review_sample(rows, seed, completed_sampling=None, success_history=(), failure_history=()):
    """Freeze a completed round's sample; apply priorities only to a new round."""
    if completed_sampling is not None:
        sampling = completed_sampling
        ids = sampling.get("selected_task_ids", [])
        available = {row["task_id"] for row in rows}
        if (
            sampling.get("seed") != seed
            or sampling.get("total_tasks") != len(rows)
            or len(ids) != len(set(ids))
            or not set(ids).issubset(available)
        ):
            raise ValueError(
                "Completed Resolution-aware Trajectory Reflection sampling does not match current evidence"
            )
        selected = set(ids)
        chosen = [row for row in rows if row["task_id"] in selected]
        if len(chosen) > 16 or sum(r["outcome"] == "failure" for r in chosen) > 10:
            raise ValueError(
                "Resolution-aware Trajectory Reflection sample exceeds sixteen reviews or ten failures"
            )
        if sampling.get("rule") == REVIEW_SAMPLE_RULE:
            n_failures = min(10, sum(r["outcome"] == "failure" for r in rows))
            n_successes = min(16 - n_failures, sum(r["outcome"] == "success" for r in rows))
            if (
                sum(r["outcome"] == "failure" for r in chosen) != n_failures
                or sum(r["outcome"] == "success" for r in chosen) != n_successes
            ):
                raise ValueError(
                    "Completed Resolution-aware Trajectory Reflection sampling does not match failure-first quotas"
                )
        return chosen, sampling
    selected = sample_review_rows(rows, seed, success_history, failure_history)
    counts = failure_counts(failure_history)
    sampling = {
        "rule": REVIEW_SAMPLE_RULE,
        "seed": seed,
        "total_tasks": len(rows),
        "selected_task_ids": [row["task_id"] for row in selected],
        "selected_success_task_ids": [
            row["task_id"] for row in selected if row["outcome"] == "success"
        ],
        "selected_failure_task_ids": [
            row["task_id"] for row in selected if row["outcome"] == "failure"
        ],
        "failure_counts_including_current": {
            r["task_id"]: counts.get(r["task_id"], 0) + 1 for r in rows if r["outcome"] == "failure"
        },
        "success_weight_basis": "trajectory input+output tokens; unknown/nonpositive uses mean positive weight (or 1)",
        "failure_history": list(failure_history),
    }
    return selected, sampling


def bounded_review(rows, one, workers, cancel, completed):
    """Only active slots are submitted. An error stops admission and cancels active CCs."""
    pool = concurrent.futures.ThreadPoolExecutor(max_workers=workers)
    pending = {}
    iterator = iter(rows)

    def submit_one():
        try:
            row = next(iterator)
        except StopIteration:
            return
        pending[pool.submit(one, row)] = row

    try:
        for _ in range(workers):
            submit_one()
        while pending:
            done, _ = concurrent.futures.wait(
                pending, return_when=concurrent.futures.FIRST_COMPLETED
            )
            # Check the entire completed batch before admitting new work.
            values = []
            for job in done:
                pending.pop(job)
                values.append(job.result())
            for value in values:
                completed(value)
            for _ in values:
                submit_one()
    except BaseException:
        cancel.set()
        for job in pending:
            job.cancel()
        raise
    finally:
        pool.shutdown(wait=True, cancel_futures=True)


def usage_for(path):
    from rsi.usage import collect_usage

    return collect_usage(Path(path).glob("*/api_calls/*"))


def compatible_pending_prompts(previous, current, work):
    """Completed upstream analyses remain valid when only pending stage prompts change."""
    ignored = {"prompts", "previous_update_hash", "stage_cc_limits"}
    old_limits, new_limits = previous.get("stage_cc_limits", {}), current.get("stage_cc_limits", {})
    if any(new_limits.get(k) != v for k, v in old_limits.items()) or any(
        not (
            k
            in {
                "collaborative_harness_evolution",
                "coordinated_consolidation",
                "tool_evolution_contract",
            }
            or k.startswith("harness_evolution")
        )
        for k in set(new_limits) - set(old_limits)
    ):
        return False
    if {k: v for k, v in previous.items() if k not in ignored} != {
        k: v for k, v in current.items() if k not in ignored
    }:
        return False
    if previous.get("previous_update_hash") != current.get("previous_update_hash"):
        if any(
            (Path(work) / "results" / f"{label}.json").exists()
            for label in ("success", "failure", "integration")
        ):
            return False
    old, new = previous.get("prompts", {}), current.get("prompts", {})
    if set(old) - set(new) or any(
        not (
            k
            in {
                "collaborative_harness_evolution",
                "coordinated_consolidation",
                "tool_evolution_contract",
            }
            or k.startswith("harness_evolution")
        )
        for k in set(new) - set(old)
    ):
        return False
    changed = {k for k in new if old.get(k) != new[k]}
    stages = [
        "successful_trajectory_reflection",
        "unresolved_trajectory_reflection",
        "collaborative_harness_evolution",
        "coordinated_consolidation",
    ]
    labels = ["success", "failure", "edit", "coordinate"]
    if not changed.issubset(stages):
        return False
    if changed and (Path(work) / "results/integration.json").exists():
        return False
    # A pending coordinator prompt does not invalidate completed editor outputs.
    # Editing/selection prompt changes still invalidate all downstream caches.
    if "collaborative_harness_evolution" in changed and any(
        p.stem in ("selection", "coordinate") or p.stem.startswith("edit_")
        for p in (Path(work) / "results").glob("*.json")
    ):
        return False
    for name in changed:
        for label in labels[stages.index(name) :]:
            if (Path(work) / "results" / f"{label}.json").exists():
                return False
    return True


def retry_audit(work):
    records = {}
    for path in sorted((Path(work) / "retry_state").glob("*.json")):
        state = read(path)
        if len(state.get("attempts", [])) > 1 or state.get("state") != "succeeded":
            records[path.stem] = {
                "state": state.get("state"),
                "attempts": state.get("attempts", []),
            }
    return records


def group_policy_context(parent, files):
    """Inline shared guidance; expose specialist guidance and tool implementations by path."""
    from rsi.native_tools import registry

    parent = Path(parent).resolve()
    entries = registry(files)
    registered_paths = {entry["path"] for entry in entries.values()}
    return {
        "policy_root": str(parent),
        "path_note": "Paths beginning /policy/ in skill text refer to this policy_root. "
        "Use the absolute paths below for reading in this review session.",
        "inline_files": {name: files[name] for name in ("skills/general.md", "skills/index.md")},
        "domain_skill_paths": {
            name: str(parent / name)
            for name in sorted(files)
            if name.startswith("skills/") and name not in {"skills/general.md", "skills/index.md"}
        },
        "tools": [
            dict(
                entry["schema"]["function"],
                policy_file=entry["path"],
                source_path=str(parent / entry["path"]),
            )
            for entry in entries.values()
        ],
        "other_tool_paths": {
            name: str(parent / name)
            for name in sorted(files)
            if name.startswith("tools/") and name not in registered_paths
        },
    }


def validate_completed_trajectory_reflection(saved, identity):
    """Only Collaborative Harness Evolution prompts/budgets may change when reusing completed reviews."""
    import copy

    def upstream(value):
        value = copy.deepcopy(value)
        for key in ("prompts", "stage_cc_limits"):
            value[key] = {
                k: v
                for k, v in value.get(key, {}).items()
                if not (
                    k
                    in {
                        "collaborative_harness_evolution",
                        "coordinated_consolidation",
                        "tool_evolution_contract",
                    }
                    or k.startswith("harness_evolution")
                )
            }
        return value

    if upstream(saved["identity"]) != upstream(identity):
        raise ValueError(
            "Completed Resolution-aware Trajectory Reflection inputs changed; cannot reuse its reviews"
        )


def generate(cfg, parent, rows, round_dir, prompt_text, stop_after_trajectory_reflection=False):
    from rsi.generation_model import generation_config

    cfg = generation_config(cfg)
    import json, threading, shutil
    from rsi.review_evidence import task_record

    # Completed Resolution-aware Trajectory Reflection evidence retains its actual prompts when resuming Collaborative Harness Evolution.
    captured_prompts = {name: prompt_text(name) for name in PROMPT_NAMES}
    completed_trajectory_reflection = (
        Path(round_dir).resolve() / "trajectory_reflection_result.json"
    )
    if completed_trajectory_reflection.exists():
        saved_prompts = read(completed_trajectory_reflection).get("prompts", {})
        for name in PROMPT_NAMES:
            if (
                name
                in {
                    "trajectory_reflection",
                    "successful_trajectory_reflection",
                    "unresolved_trajectory_reflection",
                }
                and name in saved_prompts
            ):
                captured_prompts[name] = saved_prompts[name]
    prompt_text = captured_prompts.__getitem__
    parent, round_dir = Path(parent).resolve(), Path(round_dir).resolve()
    round_dir.mkdir(parents=True, exist_ok=True)
    case_library = {
        "case_library_directory": str(Path(cfg["cases"]).resolve()),
        "caption_directory": str((round_dir.parent / "Initial/Captions").resolve()),
    }
    library_dirs = [Path(value) for value in case_library.values()]
    for directory in library_dirs:
        if not directory.is_dir():
            raise ValueError(f"Missing evolution case input directory: {directory}")
    from rsi.cli_reference import prepare as prepare_cli_reference

    cli_reference_dir = round_dir / "cli_reference"
    cli_reference = prepare_cli_reference(cli_reference_dir)
    all_rows = rows
    sample_seed = digest(
        {"round": str(round_dir), "parent": policy_hash(parent), "evidence": digest(all_rows)}
    )
    reused_reviews = read(cfg["reuse_task_reviews"]) if cfg.get("reuse_task_reviews") else None
    if reused_reviews is not None:
        old = reused_reviews["identity"]
        if (
            old["parent"] != policy_hash(parent)
            or old["evidence_hash"] != digest(all_rows)
            or old["model"] != cfg["model"]
        ):
            raise ValueError("Reused task reviews must match parent, rollout evidence and model")
        captured_prompts["trajectory_reflection"] = reused_reviews["prompts"][
            "trajectory_reflection"
        ]
    completed_sampling = (
        read(completed_trajectory_reflection).get("review_sampling")
        if completed_trajectory_reflection.exists()
        else None
    )
    history = success_review_history(round_dir)
    failure_history = failure_review_history(round_dir)
    if reused_reviews is not None:
        selected_rows, completed_sampling = review_sample(
            all_rows, sample_seed, success_history=history, failure_history=failure_history
        )
        selected_ids = {r["task_id"] for r in selected_rows}
        review_ids = {a["task_id"] for a in reused_reviews["task_analyses"]}
        if not selected_ids.issubset(review_ids):
            raise ValueError(
                "Reused reviews do not cover the required round sample; regenerate Resolution-aware Trajectory Reflection"
            )
        selected_reviews = [
            a for a in reused_reviews["task_analyses"] if a["task_id"] in selected_ids
        ]
        reused_reviews = dict(reused_reviews, task_analyses=selected_reviews, skipped_tasks={})
    rows, sampling = review_sample(
        all_rows, sample_seed, completed_sampling, history, failure_history
    )
    from rsi.evolution_feedback import previous_update

    feedback = previous_update(parent, round_dir)
    identity = {
        "pipeline": PIPELINE_ID,
        "evolution_surface": list(EVOLUTION_SURFACE),
        "parent": policy_hash(parent),
        "evidence_hash": digest(all_rows),
        "review_sampling": sampling,
        "limits": dict(EVOLUTION_LIMITS),
        "model": cfg["model"],
        "effort": cfg["evolution_effort"],
        "review_effort": cfg["evolution_effort"],
        "prompts": {name: digest(prompt_text(name)) for name in PROMPT_NAMES},
        "cc_limits": cc_limits(cfg),
        "stage_cc_limits": {
            stage: cc_limits(review_cc_config(cfg, stage)) for stage in PROMPT_NAMES
        },
        "auto_compact": bool(cfg.get("evolution_auto_compact", True)),
        "reflection_only": bool(cfg.get("reflection_only")),
        "group_policy_input": "inline-general-index-lazy-domain-tools-v1",
        "case_library_input": case_library,
        "cli_reference_hash": cli_reference["reference_hash"],
        "previous_update_hash": digest(feedback),
    }
    completed_data = (
        read(completed_trajectory_reflection) if completed_trajectory_reflection.exists() else None
    )
    if completed_data is not None:
        validate_completed_trajectory_reflection(completed_data, identity)
    final = round_dir / "evolution_result.json"
    if final.exists():
        saved = read(final)
        if saved["identity"] != identity:
            raise ValueError("Proposal identity changed")
        validate_policy(round_dir / "candidate")
        return (
            round_dir / "trajectory_reflection_result.json"
            if stop_after_trajectory_reflection
            else round_dir / "candidate"
        )
    work = round_dir / ".evolution_work"
    work.mkdir(exist_ok=True)
    if reused_reviews is not None:
        write(
            work / "reused_task_reviews.json",
            {
                "source": str(Path(cfg["reuse_task_reviews"]).resolve()),
                "identity": reused_reviews["identity"],
            },
        )
        for analysis in reused_reviews["task_analyses"]:
            key = slug(analysis["task_id"])
            write(work / "results" / f"{key}.json", analysis)
            write(
                work / "usage" / f"{key}.json", reused_reviews["usage"].get(analysis["task_id"], {})
            )
        for task_id, error in reused_reviews.get("skipped_tasks", {}).items():
            write(
                work / "skipped_tasks" / f"{slug(task_id)}.json",
                {
                    "task_id": task_id,
                    "error": error,
                    "usage": reused_reviews["usage"].get(task_id, {}),
                },
            )
    identity_path = work / "identity.json"
    if identity_path.exists():
        previous = read(identity_path)
        if previous != identity and not compatible_pending_prompts(previous, identity, work):
            raise ValueError("Proposal identity changed")
        if (
            previous != identity
            and not (work / "reused_trajectory_reflection_identity.json").exists()
        ):
            write(work / "reused_trajectory_reflection_identity.json", previous)
    write(identity_path, identity)
    write(round_dir / "previous_update_feedback.json", feedback)
    write(round_dir / "review_sampling.json", sampling)
    expected_hash = policy_hash(parent)
    current_policy = policy_files(parent)
    cancel = threading.Event()
    progress_path = round_dir / "evolution_progress.json"
    progress = {
        "planned_sessions": len(rows) + (0 if cfg.get("reflection_only") else 3),
        "task_total": len(rows),
        "task_completed": 0,
        "success_tasks": sum(r["outcome"] == "success" for r in rows),
        "failure_tasks": sum(r["outcome"] == "failure" for r in rows),
        "groups_completed": [],
        "stage": "task_reflection",
        "errors": {},
        "task_skipped": 0,
        "task_processed": 0,
    }
    records = {}
    metrics = {}
    skipped = {}
    write(progress_path, progress)

    def session(name, inputs, label, validator, read_directories=None, config_overrides=None):
        if cancel.is_set():
            raise RuntimeError("Evolution cancelled")
        dest = work / "results" / f"{label}.json"
        metric_file = work / "usage" / f"{label}.json"
        failure_file = work / "failures" / f"{label}.json"
        if dest.exists():
            value = validator(read(dest))
            metric = read(metric_file)
            failure_file.unlink(missing_ok=True)
            return value, metric
        inputs = dict(inputs, **case_library)
        read_directories = list(
            dict.fromkeys(
                (read_directories if read_directories is not None else [parent]) + library_dirs
            )
        )
        if name in (
            "successful_trajectory_reflection",
            "unresolved_trajectory_reflection",
            "collaborative_harness_evolution",
            "coordinated_consolidation",
        ):
            inputs["runtime_cli"] = cli_reference
            read_directories.append(cli_reference_dir)
        call_dir = work / "calls" / label
        review_cfg = dict(
            cfg,
            evolution_review_mode=True,
            evolution_max_turns=cfg["evolution_max_turns"],
            cc_retry_state_path=str(work / "retry_state" / f"{label}.json"),
            max_output_tokens=cc_limits(cfg)["max_output_tokens"],
            evolution_effort=cfg["evolution_effort"],
        )
        review_cfg = review_cc_config(review_cfg, name)
        if config_overrides:
            review_cfg.update(config_overrides)
        c = CCClient(review_cfg, call_dir, cancel_event=cancel)
        try:
            value = c.json(
                prompt_text(name)
                + "\n"
                + json.dumps(inputs, ensure_ascii=False, separators=(",", ":")),
                read_dirs=read_directories if read_directories is not None else [parent],
                validator=validator,
            )
        except Exception as error:
            failure = {
                "stage": name,
                "session": label,
                "error_type": type(error).__name__,
                "error": str(error),
                "retryable": bool(getattr(error, "retryable", True)),
                "usage": usage_for(call_dir),
            }
            if isinstance(error, CCContextLimitError):
                failure.update(reason=error.reason, context_budget=error.budget)
            write(failure_file, failure)
            raise
        finally:
            c.close()
        if policy_hash(parent) != expected_hash:
            raise ValueError("Parent policy modified during review")
        metric = usage_for(call_dir)
        write(metric_file, metric)
        write(dest, value)
        failure_file.unlink(missing_ok=True)
        if label == "edit_tool":
            # Keep the conversation, rejected drafts and test feedback even when
            # the successful session explicitly defers an unfinished tool.
            archive = round_dir / "agent_sessions" / label
            archive.mkdir(parents=True, exist_ok=True)
            for job in call_dir.iterdir():
                shutil.move(str(job), str(archive / job.name))
        shutil.rmtree(call_dir, ignore_errors=True)
        return value, metric

    def one(row):
        key = slug(row["task_id"])
        try:
            skipped_file = work / "skipped_tasks" / f"{key}.json"
            if skipped_file.exists():
                failure = read(skipped_file)
                return {"skipped_task_id": row["task_id"], "error": failure["error"]}, failure.get(
                    "usage", {}
                )
            cached = work / "results" / f"{key}.json"
            if cached.exists():
                value = validate_task(read(cached), row)
                metric = read(work / "usage" / f"{key}.json")
                (work / "failures" / f"{key}.json").unlink(missing_ok=True)
                return value, metric
            payload = task_record(row)
            task_dirs = [Path(payload["trajectory_path"]).parent]
            if row.get("candidate_case_directory"):
                submitted = Path(row["candidate_case_directory"]).resolve()
                if submitted.is_dir():
                    payload["candidate_case_directory"] = str(submitted)
                    task_dirs.append(submitted)
            value, metric = session(
                "trajectory_reflection", payload, key, lambda v: validate_task(v, row), task_dirs
            )
            return value, metric
        except Exception as error:
            # Per-task state survives errors; no fabricated reflection is substituted.
            failure_file = work / "failures" / f"{key}.json"
            failure = read(failure_file) if failure_file.exists() else {}
            failure = failure | {
                "task_id": row["task_id"],
                "error": f"{type(error).__name__}: {error}",
                "skipped": True,
            }
            failure.setdefault("usage", usage_for(work / "calls" / key))
            write(work / "skipped_tasks" / f"{key}.json", failure)
            failure_file.unlink(missing_ok=True)
            return {"skipped_task_id": row["task_id"], "error": failure["error"]}, failure["usage"]

    def completed(item):
        value, metric = item
        key = value.get("skipped_task_id", value.get("task_id"))
        metrics[key] = metric
        if "skipped_task_id" in value:
            skipped[key] = value["error"]
            progress["errors"][key] = value["error"]
        else:
            records[key] = value
        progress.update(
            task_completed=len(records),
            task_skipped=len(skipped),
            task_processed=len(records) + len(skipped),
        )
        progress["token_usage"] = sum(m.get("total_tokens", 0) for m in metrics.values())
        write(progress_path, progress)
        print(
            f"Reflection {progress['task_processed']}/{len(rows)}: {key}; skipped={key in skipped}; {metric.get('total_tokens', 0)} tokens",
            flush=True,
        )

    try:
        if completed_data is not None:
            analyses = completed_data["task_analyses"]
            groups = completed_data["group_summaries"]
            metrics.update(completed_data["usage"])
            skipped.update(completed_data.get("skipped_tasks", {}))
            progress.update(
                task_completed=len(analyses),
                task_skipped=len(skipped),
                task_processed=len(analyses) + len(skipped),
                groups_completed=["success", "failure"],
            )
            print(
                f"Reusing completed Resolution-aware Trajectory Reflection: {len(analyses)} reviews; no model requests",
                flush=True,
            )
        else:
            bounded_review(rows, one, cfg.get("reflection_workers", 15), cancel, completed)
            analyses = [records[row["task_id"]] for row in rows if row["task_id"] in records]
            if not analyses:
                raise ValueError("No usable task reflections; cannot evolve without evidence")
            if cfg.get("reflection_only"):
                target = round_dir / "task_analyses.json"
                write(target, {"identity": identity, "analyses": analyses, "usage": metrics})
                progress.update(stage="task_review_ready", completed_sessions=len(rows))
                write(progress_path, progress)
                return target
            progress["stage"] = "group_synthesis"
            write(progress_path, progress)

            def group_completed(group, metric):
                metrics[group] = metric
                progress["groups_completed"].append(group)
                write(progress_path, progress)
                print(
                    f"{group} summary: {metric['requests']} requests, {metric['total_tokens']} tokens",
                    flush=True,
                )

            groups = synthesize_outcomes(
                analyses,
                rows,
                group_policy_context(parent, current_policy),
                feedback,
                session,
                group_completed,
                cfg.get("reflection_workers", 15),
            )
            write(
                round_dir / "trajectory_reflection_result.json",
                {
                    "identity": identity,
                    "task_analyses": analyses,
                    "group_summaries": groups,
                    "usage": metrics,
                    "review_sampling": sampling,
                    "skipped_tasks": skipped,
                    "retry_audit": retry_audit(work),
                    "prompts": {
                        n: prompt_text(n)
                        for n in PROMPT_NAMES
                        if n
                        in {
                            "trajectory_reflection",
                            "successful_trajectory_reflection",
                            "unresolved_trajectory_reflection",
                        }
                    },
                },
            )
        if stop_after_trajectory_reflection:
            progress.update(
                stage="trajectory_reflection_ready",
                completed_sessions=len(rows) + 2,
                token_usage=sum(m.get("total_tokens", 0) for m in metrics.values()),
            )
            write(progress_path, progress)
            return round_dir / "trajectory_reflection_result.json"
        progress["stage"] = "edit_skill"
        write(progress_path, progress)
        from rsi.batch_integration import run as run_batch_integration

        proposal, implementation_metrics = run_batch_integration(
            session,
            parent,
            current_policy,
            groups,
            analyses,
            feedback,
            round_dir,
            work,
            progress,
            progress_path,
            cfg=cfg,
            task_requirements={r["task_id"]: r["question"] for r in rows if "question" in r},
        )
        metrics.update(
            {"harness_evolution_" + name: usage for name, usage in implementation_metrics.items()}
        )
        original_proposal = proposal
        from rsi.coordination import run as coordinate

        proposal, coordination_usage = coordinate(
            session,
            cfg,
            parent,
            current_policy,
            proposal,
            groups,
            round_dir,
            work,
            progress,
            progress_path,
        )
        metrics["coordinated_consolidation"] = coordination_usage
        progress["stage"] = "tool_validation"
        write(progress_path, progress)
        from rsi.tool_validation import gate

        proposal, tool_validation = gate(cfg, current_policy, proposal, groups)
        precheck = read(round_dir / "tool_precheck.json")
        tool_validation["rejected_changes"] = sorted(
            set(tool_validation["rejected_changes"]) | set(precheck["rejected_changes"])
        )
        tool_validation["precheck"] = precheck
        write(round_dir / "tool_validation.json", tool_validation)
        from rsi.policy import validate_case_references

        merged_policy = merge_update(current_policy, proposal["files"], proposal.get("delete", []))
        checked_cases = validate_case_references(merged_policy, cfg["cases"])
        write(
            round_dir / "case_reference_validation.json",
            {
                "passed": True,
                "cases": checked_cases,
                "checks": ["existing_case_directories", "explicit_index_case_links"],
                "physical_compatibility": "Requires source-grounded model review; not established by these structural checks.",
            },
        )
        candidate = round_dir / "candidate"
        if not candidate.exists():
            apply_candidate(parent, candidate, proposal)
        validate_policy(candidate)
        if policy_files(candidate) != merged_policy:
            raise ValueError("Existing candidate differs from the validated proposal")
        if read(candidate / "manifest.json").get("parent") != expected_hash:
            raise ValueError("Wrong candidate parent")
        write(
            final,
            {
                "identity": identity,
                "trajectory_reflection_result": "trajectory_reflection_result.json",
                "proposal": proposal,
                "original_proposal": original_proposal,
                "tool_validation": tool_validation,
                "usage": metrics,
                "total_tokens": sum(m.get("total_tokens", 0) for m in metrics.values()),
                "prompts": {name: prompt_text(name) for name in PROMPT_NAMES},
                "validation": "tool_checks_passed_rollout_pending",
                "retry_audit": retry_audit(work),
                "reused_trajectory_reflection_identity": read(
                    work / "reused_trajectory_reflection_identity.json"
                )
                if (work / "reused_trajectory_reflection_identity.json").exists()
                else None,
            },
        )
        progress.update(
            stage="candidate_ready",
            active_sessions=[],
            completed_sessions=len(rows) + 3 + len(implementation_metrics),
            candidate=str(candidate),
            changed_files=sorted(proposal["files"]),
            deleted_files=proposal.get("delete", []),
            token_usage=sum(m.get("total_tokens", 0) for m in metrics.values()),
            validation="tool_checks_passed_rollout_pending",
        )
        write(progress_path, progress)
        shutil.rmtree(work)
        print(f"Candidate ready: {candidate}; total tokens {progress['token_usage']}", flush=True)
        return candidate
    except BaseException as error:
        cancel.set()
        # Successful siblings are still resumable even if cancellation won a race.
        successes = []
        for row in rows:
            if (work / "results" / f"{slug(row['task_id'])}.json").exists():
                successes.append(row["task_id"])
        progress.update(
            stage="failed", task_completed=len(successes), error=f"{type(error).__name__}: {error}"
        )
        write(progress_path, progress)
        raise
