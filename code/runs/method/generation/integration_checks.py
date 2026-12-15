"""Read-only Collaborative Harness Evolution length feedback, exposed as a small local MCP tool."""

import json
import os
from pathlib import Path
import sys


def length_report(parent, workspace, planned_changes=None, budget_parent=None):
    from rsi.evolution_pipeline import (
        policy_length_budget,
        policy_word_count,
        validate_change_budgets,
    )
    from rsi.integration_workspace import CHANGE_IDS, compile_result
    from rsi.policy import MAX_SKILL_WORDS, policy_files, merge_update

    current = policy_files(parent)
    # Coordination stages edits on the merged candidate, but publication measures
    # growth against the original round parent, not that enlarged candidate.
    budget = policy_length_budget(
        policy_files(budget_parent) if budget_parent is not None else current
    )
    plan_path = Path(workspace) / "plan.json"
    if plan_path.is_symlink():
        raise ValueError("Workspace symlinks are forbidden")
    plan = json.loads(plan_path.read_text()) if plan_path.exists() else {}
    if not isinstance(plan, dict):
        raise ValueError("plan.json must be an object")
    if planned_changes is None:
        planned_changes = plan.get("changes", [])
    if not isinstance(planned_changes, list) or any(
        not isinstance(c, dict) or c.get("id") not in CHANGE_IDS for c in planned_changes
    ):
        raise ValueError("plan.json changes require C1 through C10 IDs")
    if len({c["id"] for c in planned_changes}) != len(planned_changes):
        raise ValueError("Duplicate planned change IDs")
    deletions = {c["id"]: c.get("delete_files", []) for c in planned_changes}
    changes = []
    for cid in CHANGE_IDS:
        directory = Path(workspace) / cid
        if directory.is_symlink() or any(p.is_symlink() for p in directory.rglob("*")):
            raise ValueError("Workspace symlinks are forbidden")
        staged = policy_files(directory)
        names = sorted(n for n, text in staged.items() if current.get(n) != text)
        if names or deletions.get(cid):
            changes.append(
                {"id": cid, "workspace_files": names, "delete_files": deletions.get(cid, [])}
            )
    compiled = compile_result({"changes": changes}, current, workspace)
    change_counts = validate_change_budgets(compiled)
    merged = merge_update(current, compiled["files"], compiled["delete"])
    # Match the publication path's ordered exact-anchor merge, without executing tools.
    for edit in compiled["edits"]:
        name, old, new = edit["path"], edit["old"], edit["new"]
        if not (old == "" and merged[name] == "") and (not old or merged[name].count(old) != 1):
            raise ValueError("Changes overlap; combine this correction in one change: " + name)
        merged[name] = merged[name].replace(old, new, 1)
    counts = {n: len(t.split()) for n, t in merged.items() if n.startswith("skills/")}
    over = {
        n: {"words": count, "over_by": count - MAX_SKILL_WORDS}
        for n, count in counts.items()
        if n != "skills/index.md" and count > MAX_SKILL_WORDS
    }
    after = policy_word_count(merged)
    chars = sum(len(t) for t in merged.values())
    return {
        **budget,
        "after_words": after,
        "net_words": after - budget["before_words"],
        "per_file_words": counts,
        "per_skill_limit": MAX_SKILL_WORDS,
        "over_limit_files": over,
        "growth_over_by": max(0, after - budget["max_after_words"]),
        "policy_characters": chars,
        "max_policy_characters": 300000,
        "change_counts": change_counts,
        "changed_files": {c["id"]: c["workspace_files"] for c in changes},
        "deleted_files": compiled["delete"],
        "ok": True,
        "capacity_enforcement": "advisory",
        "warnings": {
            "skills_above_reference": over,
            "growth_above_reference": max(0, after - budget["max_after_words"]),
            "characters_above_reference": max(0, chars - 300000),
        },
        "scope": "Length and edit compatibility only; publication separately validates tools and case paths.",
    }


def serve(parent, workspace, inp=None, out=None, budget_parent=None):
    inp, out = inp or sys.stdin, out or sys.stdout
    for line in inp:
        request = json.loads(line)
        if "id" not in request:
            continue
        method = request.get("method")
        response = {"jsonrpc": "2.0", "id": request["id"]}
        if method == "initialize":
            result = {
                "protocolVersion": request.get("params", {}).get("protocolVersion", "2024-11-05"),
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "harness_evolution", "version": "1"},
            }
        elif method == "ping":
            result = {}
        elif method == "tools/list":
            result = {
                "tools": [
                    {
                        "name": "check_policy_lengths",
                        "description": "Read-only: count staged policy words including delete_files from plan.json; report over-limit files and edit conflicts. Call instead of counting manually; never executes policy tools.",
                        "inputSchema": {
                            "type": "object",
                            "properties": {},
                            "additionalProperties": False,
                        },
                    }
                ]
            }
        elif method == "tools/call":
            try:
                params = request.get("params", {})
                if params.get("name") != "check_policy_lengths" or params.get("arguments", {}):
                    raise ValueError("Use check_policy_lengths with empty arguments")
                result = {
                    "content": [
                        {
                            "type": "text",
                            "text": json.dumps(
                                length_report(parent, workspace, budget_parent=budget_parent)
                            ),
                        }
                    ]
                }
            except (ValueError, OSError) as error:
                result = {"isError": True, "content": [{"type": "text", "text": str(error)}]}
        else:
            response["error"] = {"code": -32601, "message": "Method not found"}
            result = None
        if result is not None:
            response["result"] = result
        out.write(json.dumps(response) + "\n")
        out.flush()


if __name__ == "__main__":
    # CC deliberately receives no inherited Python configuration.
    sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "src"))
    os.environ["RSI_METHOD"] = "foamrsi"
    serve(
        Path(sys.argv[1]).resolve(),
        Path(sys.argv[2]).resolve(),
        budget_parent=Path(sys.argv[3]).resolve() if len(sys.argv) > 3 else None,
    )
