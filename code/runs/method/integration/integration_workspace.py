"""Incremental Collaborative Harness Evolution editing; compile staged files into independently owned patches."""

import copy
import difflib
from pathlib import Path
from rsi.policy import allowed, deletable, policy_files, validate_policy

CHANGE_IDS = tuple(f"C{i}" for i in range(1, 11))
SKILL_CHANGE_IDS = CHANGE_IDS[:5]
TOOL_CHANGE_IDS = CHANGE_IDS[5:]


def seed_tool(workspace, current, selected):
    """Provide boring JSON I/O once; the editor fills only the selected tool."""
    if not selected or selected.get("kind") != "tool":
        return
    for name in selected["workspace_files"]:
        if not name.startswith("tools/") or name in current:
            continue
        target = Path(workspace) / selected["id"] / name
        if target.exists():
            continue  # Preserve a restored draft, including an incomplete one.
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            """import json
import sys

# Fill in the actual operation's metadata and two small test cases.
TOOL_SPEC = {
    "name": """
            + repr(Path(name).stem)
            + """,
    "description": "Describe the selected operation.",
    "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
}
TOOL_TESTS = []


def run(arguments):
    # Return a JSON object. Raise an exception for a real input/operation failure.
    raise NotImplementedError("Implement the selected operation")


if __name__ == "__main__":
    try:
        result = run(json.loads(sys.argv[1]))
        if not isinstance(result, dict):
            raise TypeError("Tool must return a JSON object")
        print(json.dumps(result, ensure_ascii=False))
    except Exception as error:
        print(json.dumps({"error": str(error)}, ensure_ascii=False))
        sys.exit(1)
"""
        )


def preserve_selection(previous, repaired):
    """Validation repair may correct prose/files, never silently reselect mechanisms."""

    def signature(value):
        decisions = sorted(
            (d.get("recommendation_id"), d.get("decision")) for d in value.get("decisions", [])
        )
        changes = [
            (
                c.get("id"),
                c.get("recommendation_ids", []),
                c.get("depends_on", []),
                c.get("delete_files", []),
            )
            for c in value.get("changes", [])
        ]
        return decisions, changes

    if signature(previous) == signature(repaired):
        return
    # Completing a previously missing ownership link is a metadata repair,
    # not a different decision or a new mechanism.
    old_decisions, old_changes = signature(previous)
    new_decisions, new_changes = signature(repaired)
    retained = {r for r, decision in old_decisions if decision != "reject"}
    assigned = {r for c in previous.get("changes", []) for r in c.get("recommendation_ids", [])}
    missing = retained - assigned
    if old_decisions == new_decisions and missing and len(old_changes) == len(new_changes):
        safe = True
        for old, new in zip(old_changes, new_changes):
            safe &= (
                old[0] == new[0]
                and old[2:] == new[2:]
                and set(old[1]).issubset(new[1])
                and set(new[1]) - set(old[1]) <= missing
            )
        if safe:
            return
    raise ValueError(
        "Local validation repair must preserve recommendation decisions and selected changes"
    )


def restore_workspace(source, destination):
    """Carry forward generated files, not a fresh selection from the parent."""
    import shutil

    source, destination = Path(source), Path(destination)
    for path in source.rglob("*"):
        if path.is_symlink():
            raise ValueError("Repair workspace symlinks are forbidden")
        if path.is_file():
            relative = path.relative_to(source)
            if relative.parts != ("plan.json",) and not (
                len(relative.parts) == 3
                and relative.parts[0] in CHANGE_IDS
                and allowed("/".join(relative.parts[1:]))
            ):
                raise ValueError("Unexpected repair workspace file")
            target = destination / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, target)


def prepare(parent, workspace, provisional=False):
    current = policy_files(parent) if provisional else validate_policy(parent)
    if any(not allowed(name) for name in current):
        raise ValueError("Unexpected policy file in editing workspace")
    workspace = Path(workspace)
    for change in CHANGE_IDS:
        for name, text in current.items():
            target = workspace / change / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text)
    return current


def local_edits(name, before, after):
    """Generate unique parent-text anchors; the model never has to print old text."""
    if before == after:
        return []
    if not before:
        return [{"path": name, "old": "", "new": after}]
    a, b = before.splitlines(keepends=True), after.splitlines(keepends=True)
    # Increase context until every anchor is unambiguous. Eventually one full-file hunk.
    context = 2
    while True:
        matcher = difflib.SequenceMatcher(a=a, b=b, autojunk=False)
        result = []
        for group in matcher.get_grouped_opcodes(context):
            start_a, end_a = group[0][1], group[-1][2]
            start_b, end_b = group[0][3], group[-1][4]
            old, new = "".join(a[start_a:end_a]), "".join(b[start_b:end_b])
            result.append({"path": name, "old": old, "new": new})
        if all(
            edit["old"] and before.find(edit["old"]) == before.rfind(edit["old"]) for edit in result
        ):
            return result
        context = max(context * 2, 1)


def compile_result(value, current, workspace):
    """Only declared changed files may enter the candidate; preserve gate ownership."""
    if not isinstance(value, dict) or not isinstance(value.get("changes"), list):
        raise ValueError("Collaborative Harness Evolution result requires changes and decisions")
    if any(key in value for key in ("edits", "files", "delete")):
        raise ValueError(
            "Collaborative Harness Evolution result must reference workspace_files, not embed patches or source"
        )
    result = copy.deepcopy(value)
    result.update(edits=[], files={}, delete=[])
    discarded = value.get("discard_changes", [])
    if (
        not isinstance(discarded, list)
        or any(cid not in CHANGE_IDS for cid in discarded)
        or len(discarded) != len(set(discarded))
    ):
        raise ValueError("discard_changes must list distinct draft change IDs")
    workspace = Path(workspace).resolve()
    declared = {}
    removed = set()
    for change in result["changes"]:
        cid = change.get("id")
        if cid not in CHANGE_IDS or cid in declared or cid in discarded:
            raise ValueError("Change IDs must be distinct C1 through C10")
        names = change.pop("workspace_files", None)
        deletions = change.get("delete_files", [])
        if (
            not isinstance(deletions, list)
            or any(
                not isinstance(n, str) or not deletable(n) or n not in current for n in deletions
            )
            or len(deletions) != len(set(deletions))
            or removed.intersection(deletions)
        ):
            raise ValueError(
                "Each deletion must own an existing domain skill or evolved tool exactly once"
            )
        if (
            not isinstance(names, list)
            or not (names or deletions)
            or any(not isinstance(n, str) or not allowed(n) for n in names)
        ):
            raise ValueError("Each change requires allowed workspace_files")
        if len(names) != len(set(names)):
            raise ValueError("Duplicate workspace file")
        declared[cid] = set(names)
        removed.update(deletions)
        result["delete"].extend(deletions)
        change["edit_indices"] = []
        change["new_files"] = []
    for cid in CHANGE_IDS:
        directory = workspace / cid
        if directory.is_symlink() or not directory.is_dir():
            raise ValueError("Missing or symlinked change workspace")
        for path in directory.rglob("*"):
            if path.is_symlink():
                raise ValueError("Workspace symlinks are forbidden")
        staged = policy_files(directory)
        if any(not allowed(name) for name in staged):
            raise ValueError("Unexpected workspace file")
        if current.keys() - staged.keys():
            raise ValueError("Keep staged copies intact; declare removals with delete_files")
        changed = {name for name, text in staged.items() if current.get(name) != text}
        if cid in discarded:
            continue  # Explicitly abandoned draft; never part of the published candidate.
        # A new draft is not part of the policy until explicitly listed. Editors
        # can abandon/rename drafts without a separate file-deletion tool.
        changed = {name for name in changed if name in current or name in declared.get(cid, set())}
        if changed != declared.get(cid, set()):
            raise ValueError(
                f"{cid}: declared workspace_files differ from actual changes: {sorted(changed)}"
            )
        if not changed:
            continue
        change = next(c for c in result["changes"] if c["id"] == cid)
        for name in sorted(changed):
            if name in current:
                patches = local_edits(name, current[name], staged[name])
                change["edit_indices"].extend(
                    range(len(result["edits"]), len(result["edits"]) + len(patches))
                )
                result["edits"].extend(patches)
            else:
                if name in result["files"]:
                    raise ValueError("New file has multiple owning changes")
                result["files"][name] = staged[name]
                change["new_files"].append(name)
    if removed.intersection(set().union(*declared.values())):
        raise ValueError("Cannot edit and delete the same file across changes")
    return result
