#!/usr/bin/env python3
"""Replace one dictionary entry in an OpenFOAM case file, with read-back.

Usage (JSON argument):
  {"case": ".", "file": "0/U", "target": "boundaryField/inlet/value",
   "value": "uniform (3 0 0)", "expect_old": "uniform (2.9 0 0)",
   "dry_run": false}

Only the resolved leaf is replaced. Preview and commit report its parsed role,
the old value and matching literals in the same and sibling files. Patch values
and interior cell values have independent physical roles. A commit checks
expect_old when supplied and reads back the written value.
"""

import json
import os
import re
import stat
import sys
import tempfile

from foam_dictionary import (
    NUMBER_PATTERN,
    Entry,
    find_entry,
    is_binary,
    iter_leaves,
    parse_for_edit,
    tokenize,
)

NAME = "set_dictionary_value"


def _error(message):
    return {"tool": NAME, "error": message, "status": "failed"}


def _parse_file(text):
    tokens = tokenize(text)
    entries, _ = parse_for_edit(tokens, text)
    return entries


def _edit_target(text, entries, path, relative):
    if relative != "system/blockMeshDict" or len(path) != 3:
        return find_entry(entries, path)
    section, name, key = path
    if (section, key) not in (("blocks", "cells"), ("boundary", "type")):
        return find_entry(entries, path)
    parent = find_entry(entries, (section,))
    if parent is None or parent.block or parent.value_start is None:
        return None
    offset = parent.value_start
    tokens = [
        (kind, word, start + offset, end + offset)
        for kind, word, start, end in tokenize(text[offset : parent.value_end])
    ]
    if not tokens or tokens[0][1] != "(" or tokens[-1][1] != ")":
        raise ValueError("expected a literal " + section + " list")
    if any("#" in word or "$" in word for _, word, _, _ in tokens):
        raise ValueError("inspect the expanded mesh list before editing " + section)
    if section == "boundary":
        patches, consumed = parse_for_edit(tokens[1:-1], text)
        if consumed != len(tokens) - 2:
            raise ValueError("invalid boundary list")
        return find_entry(patches, (name, key))
    if not name.isascii() or not name.isdigit():
        raise ValueError("blocks index must be a nonnegative integer")
    words = [tok[1] for tok in tokens]
    index, pos, result = 0, 1, None
    while pos < len(words) - 1:
        vertices = words[pos + 1 : pos + 11]
        if (
            words[pos] != "hex"
            or len(vertices) != 10
            or vertices[0] != "("
            or vertices[-1] != ")"
            or not all(re.fullmatch(r"[0-9]+", v) for v in vertices[1:-1])
        ):
            raise ValueError("expected a literal hex block with eight vertex labels")
        pos += 11
        if pos < len(words) and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", words[pos]):
            pos += 1  # optional cell zone
        counts = words[pos : pos + 5]
        if (
            len(counts) != 5
            or counts[0] != "("
            or counts[-1] != ")"
            or not all(re.fullmatch(r"[1-9][0-9]*", v) for v in counts[1:-1])
        ):
            raise ValueError("expected three positive cell counts")
        if index == int(name):
            result = Entry("cells")
            result.value_start, result.value_end = tokens[pos][2], tokens[pos + 4][3]
        pos += 5
        if words[pos : pos + 2] not in (["simpleGrading", "("], ["edgeGrading", "("]):
            raise ValueError("unsupported block grading")
        pos += 2
        depth = 1
        while pos < len(words) - 1 and depth:
            depth += (words[pos] == "(") - (words[pos] == ")")
            pos += 1
        if depth:
            raise ValueError("unterminated block grading")
        index += 1
    return result


def _drift(case, relative):
    case_abs = os.path.realpath(case)
    path = os.path.realpath(os.path.join(case_abs, relative))
    if not (path == case_abs or path.startswith(case_abs + os.sep)):
        raise ValueError("file must stay inside the case: " + relative)
    return path


_SPLIT = re.compile(r"[()\[\]]|[^\s()\[\]]+")


def _canon(text):
    """Canonical comparison form: whitespace-insensitive, numeric-aware."""
    out = []
    for part in _SPLIT.findall(text.strip()):
        if NUMBER_PATTERN.match(part):
            try:
                out.append(repr(float(part)))
                continue
            except ValueError:
                pass
        out.append(part)
    return out


def _same(a, b):
    return _canon(a) == _canon(b)


def _child(entry, key):
    if entry is None or not entry.block:
        return None
    for item in entry.children:
        if item.key == key:
            return item
    return None


def _leaf_text(text, entry):
    if entry is None or entry.block or entry.value_start is None:
        return None
    return re.sub(r"\s+", " ", text[entry.value_start : entry.value_end].strip())


def _scope(entries, text, parts, old_text, target):
    """Describe where this edit acts and which entries repeat its old value."""
    scope = {
        "family": "not_boundary_edit",
        "basis": [],
        "linked_entries": [],
        "unexpected_scope_edit": False,
    }
    is_internal = parts == ("internalField",)
    if is_internal:
        scope["family"] = "internal_field"
        scope["basis"].append("Changes interior cell values at this field time.")
    elif len(parts) >= 3 and parts[0] == "boundaryField":
        patch_type = _leaf_text(text, find_entry(entries, parts[:2] + ("type",)))
        scope["family"] = "patch_scoped"
        scope["patch_type"] = patch_type
        if patch_type == "zeroGradient" and parts[2:] in (
            ("refValue",),
            ("refGradient",),
            ("valueFraction",),
        ):
            scope["active_coefficient"] = False
            scope["basis"].append(
                "zeroGradient obtains the patch value from the adjacent cells. "
                "This stored mixed-condition coefficient has no effect on that boundary law."
            )
            return scope
        if patch_type == "fixedValue" and parts[2:] == ("value",):
            scope["basis"].append(
                "A run started from this field imposes this value "
                "on the patch throughout the run. For an interior-only "
                "request, retain the reference patch value."
            )
    else:
        return scope
    boundary = find_entry(entries, ("boundaryField",))
    if boundary is None or not boundary.block:
        return scope
    old_canon = _canon(old_text)
    if any(
        token.lower().startswith("nonuniform") or "list<" in token.lower() for token in old_canon
    ):
        return scope

    internal = _leaf_text(text, find_entry(entries, ("internalField",)))
    internal_same = internal is not None and _same(internal, old_text)
    if internal is None:
        scope["basis"].append("no internalField entry to compare")
    else:
        scope["basis"].append(
            "internalField %s the edited literal" % ("equals" if internal_same else "differs from")
        )
    backflow_paths = []
    for patch in boundary.children:
        if not patch.block or _leaf_text(text, _child(patch, "type")) != "inletOutlet":
            continue
        inlet = _leaf_text(text, _child(patch, "inletValue"))
        if inlet is None or not _same(inlet, old_text):
            continue
        prefix = "boundaryField/%s/" % patch.key
        backflow_paths.append(prefix + "inletValue")
        stored = _leaf_text(text, _child(patch, "value"))
        if stored is not None and _same(stored, old_text):
            backflow_paths.append(prefix + "value")

    fixed_value = scope.get("patch_type") == "fixedValue" and parts[2:] == ("value",)
    if (
        internal_same
        and backflow_paths
        and (is_internal or fixed_value or target in backflow_paths)
    ):
        if not is_internal:
            scope["family"] = "uniform_freestream"
            backflow_paths.append("internalField")
        scope["linked_entries"] = sorted(set(backflow_paths) - {target})
        scope["basis"].append(
            "The interior and a prescribed inletOutlet backflow value "
            "share a literal. Check the task before propagating it."
        )
    scope["basis"] = scope["basis"][:16]
    return scope


def _contains(value_tokens, old_tokens):
    """True when old_tokens occur contiguously within value_tokens."""
    n = len(old_tokens)
    if n == 0 or n > len(value_tokens):
        return False
    for start in range(len(value_tokens) - n + 1):
        if value_tokens[start : start + n] == old_tokens:
            return True
    return False


def _scan_targets(case_abs):
    """Sibling files that may repeat the edited literal (read-only scan)."""
    files = []
    for sub in ("0", "constant"):
        root = os.path.join(case_abs, sub)
        if not os.path.isdir(root):
            continue
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = sorted(d for d in dirnames if d != "polyMesh")
            for name in sorted(filenames):
                files.append(os.path.join(dirpath, name))
    set_fields = os.path.join(case_abs, "system", "setFieldsDict")
    if os.path.isfile(set_fields):
        files.append(set_fields)
    return sorted(files)


def _scan_role(rel, entry_path):
    if rel.endswith(".orig"):
        return "template"
    if rel.startswith("system/"):
        if entry_path and entry_path[0] == "defaultFieldValues":
            return "setFields/default"
        return "setFields/region"
    if entry_path and entry_path[0] == "internalField":
        return "internalField"
    if entry_path and entry_path[0] == "boundaryField":
        if len(entry_path) >= 3:
            return "boundary/%s/%s" % (entry_path[1], "/".join(entry_path[2:]))
        return "boundary"
    if rel.startswith("constant/"):
        return "model/property"
    return "field/other"


def _scan_other_files(case_abs, edited_path, old_text, limit):
    """Find the old literal in sibling files; read-only, bounded output."""
    old_tokens = _canon(old_text)
    found = []
    unreadable = []
    scanned = 0
    if not old_tokens:
        return found, unreadable, scanned
    candidates = [old_tokens]
    if len(old_tokens) > 1 and old_tokens[0] == "uniform":
        # setFields and template entries usually store the bare value
        candidates.append(old_tokens[1:])
    for path in _scan_targets(case_abs):
        if os.path.abspath(path) == edited_path:
            continue
        if is_binary(path):
            continue
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as handle:
                text = handle.read()
        except OSError as exc:
            unreadable.append({"file": os.path.relpath(path, case_abs), "error": str(exc)})
            continue
        try:
            entries = _parse_file(text)
        except ValueError as exc:
            unreadable.append({"file": os.path.relpath(path, case_abs), "error": str(exc)})
            continue
        scanned += 1
        rel = os.path.relpath(path, case_abs).replace(os.sep, "/")
        for leaf_path, leaf in iter_leaves(entries):
            if leaf.value_start is None or not leaf_path:
                continue
            if leaf_path[0] == "FoamFile":
                continue
            value_text = re.sub(r"\s+", " ", text[leaf.value_start : leaf.value_end].strip())
            value_tokens = _canon(value_text)
            if not any(_contains(value_tokens, cand) for cand in candidates):
                continue
            found.append(
                {
                    "file": rel,
                    "entry": "/".join(leaf_path),
                    "role": _scan_role(rel, leaf_path),
                    "value": value_text[:200],
                }
            )
    found.sort(key=lambda item: (item["role"], item["file"], item["entry"]))
    return found, unreadable, scanned


def _occurrence_inventory(entries, text, parts, old_text, scope, case, path, max_other_files):
    others = []
    if old_text.strip():
        for leaf_path, leaf in iter_leaves(entries):
            if leaf_path == parts:
                continue
            if leaf.value_start is None:
                continue
            other_text = text[leaf.value_start : leaf.value_end]
            if _same(other_text, old_text):
                others.append(
                    {"path": "/".join(leaf_path), "value": re.sub(r"\s+", " ", other_text.strip())}
                )

    other_files_all, scan_unreadable, scanned = _scan_other_files(
        os.path.abspath(case), path, old_text, max_other_files
    )
    other_files = other_files_all[:max_other_files]
    linked = set(scope["linked_entries"])
    pending = [
        {"entry": item["path"], "value": item["value"], "required": item["path"] in linked}
        for item in others
    ]
    for item in other_files_all:
        pending.append(
            {
                "file": item["file"],
                "entry": item["entry"],
                "value": item["value"],
                "required": False,
                "reason": "sibling file; decide explicitly",
            }
        )
    pending_omitted = max(0, len(pending) - 50)
    pending = pending[:50]

    return {
        "other_occurrences": others,
        "other_files_occurrences": other_files,
        "other_files_omitted": len(other_files_all) - len(other_files),
        "other_files_scanned": scanned,
        "other_files_unreadable": scan_unreadable,
        "pending_linked_entries": pending,
        "pending_linked_entries_omitted": pending_omitted,
    }


def run(arguments):
    if not isinstance(arguments, dict):
        return _error("arguments must be a JSON object")
    case = arguments.get("case", ".")
    relative = arguments.get("file")
    target = arguments.get("target")
    value = arguments.get("value")
    expect_old = arguments.get("expect_old")
    concise = arguments.get("concise", False)
    if not isinstance(concise, bool):
        return _error("concise must be a boolean")
    dry_run = arguments.get("dry_run", False)
    if not isinstance(dry_run, bool):
        return _error("dry_run must be a boolean")
    max_other_files = arguments.get("max_other_files", 20)
    if not isinstance(max_other_files, int) or max_other_files < 1:
        return _error("max_other_files must be a positive integer")
    if not isinstance(relative, str) or not relative:
        return _error("file is required")
    if not isinstance(target, str) or not target:
        return _error("target is required (e.g. boundaryField/inlet/value)")
    if not isinstance(value, str) or not value.strip():
        return _error("value is required")
    if ";" in value or "{" in value or "}" in value:
        return _error("value must not contain ';' or dictionary braces")
    if any(marker in value for marker in ("//", "/*", "*/", "#", "\x00")):
        return _error("replacement must be a literal or macro reference")
    try:
        tokens = tokenize(value)
    except ValueError as exc:
        return _error("invalid replacement: " + str(exc))
    depth = 0
    for _, token, _, _ in tokens:
        depth += (token == "(") - (token == ")")
        if depth < 0:
            return _error("value has unbalanced parentheses")
    if depth:
        return _error("value has unbalanced parentheses")
    if not isinstance(case, str):
        return _error("case must be a path string")
    try:
        path = _drift(case, relative)
    except ValueError as exc:
        return _error(str(exc))
    if not os.path.isfile(path):
        return _error("file not found: " + relative)
    try:
        with open(path, "r", encoding="utf-8", newline="") as handle:
            text = handle.read()
        if "\x00" in text or re.search(r"\bformat\s+binary\s*;", text[:4096]):
            return _error("binary input requires an OpenFOAM reader")
        entries = _parse_file(text)
    except ValueError as exc:
        return _error("cannot parse %s: %s" % (relative, exc))

    file_key = os.path.relpath(path, os.path.realpath(case))
    parts = tuple(part for part in target.split("/") if part)
    if not parts:
        return _error("target is empty")
    try:
        entry = _edit_target(text, entries, parts, file_key)
    except ValueError as exc:
        return _error(str(exc))
    display = "/".join(parts)
    if entry is None:
        if (
            file_key == "system/blockMeshDict"
            and len(parts) == 2
            and parts[0] == "blocks"
            and parts[1].isdigit()
        ):
            return {
                **_error("target not found: " + display),
                "hint": "For block resolution use "
                + display
                + "/cells with a positive integer triplet.",
            }
        if (
            file_key == "system/fvSolution"
            and len(parts) == 2
            and parts[1] in ("pRefCell", "pRefValue")
        ):
            return {
                **_error("target not found: " + display),
                "hint": "Check the active pressure-correction dictionary. Use foamDictionary -entry <path> -add <value> to add a missing pressure datum, then read it back.",
            }
        if file_key == "system/setFieldsDict" and parts[0] in ("defaultFieldValues", "regions"):
            return {
                **_error("target not found: " + display),
                "hint": "For cell initialization lists use set_initial_fields with field values and a distribution.",
            }
        return _error("target not found: " + display)
    if entry.key.startswith("#"):
        return _error("target is an OpenFOAM directive: " + display)
    if entry.block:
        return _error("target is a dictionary block, not a leaf entry: " + display)
    if entry.value_start is None:
        return _error("target has no scalar value: " + display)

    old_text = text[entry.value_start : entry.value_end]
    mesh_cells = (
        file_key == "system/blockMeshDict"
        and len(parts) == 3
        and parts[0] == "blocks"
        and parts[2] == "cells"
    )
    replacement = value.strip()
    if mesh_cells:
        proposed = [t[1] for t in tokens]
        if (
            len(proposed) != 5
            or proposed[0] != "("
            or proposed[-1] != ")"
            or not all(re.fullmatch(r"[1-9][0-9]*", v) for v in proposed[1:-1])
        ):
            return _error("cell counts must be three positive integers in parentheses")
        counts = tokenize(old_text)
        replacement = old_text
        for (_, _, start, end), v in reversed(list(zip(counts[1:-1], proposed[1:-1]))):
            replacement = replacement[:start] + v + replacement[end:]
        old_text = " ".join(t[1] for t in counts)
    if (
        file_key == "system/blockMeshDict"
        and len(parts) == 3
        and parts[0] == "boundary"
        and parts[2] == "type"
    ):
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", replacement):
            return _error("mesh patch type must be one literal type name")
    old_norm = re.sub(r"\s+", " ", old_text.strip())
    new_norm = re.sub(r"\s+", " ", value.strip())
    if expect_old is not None:
        if not isinstance(expect_old, str):
            return _error("expect_old must be a string")
        if not _same(old_text, expect_old):
            return _error("expect_old mismatch: actual is '%s'" % old_norm)
    try:
        scope = _scope(entries, text, parts, old_text, display)
    except ValueError as exc:
        return _error(str(exc))
    if mesh_cells:
        scope["family"] = "mesh_resolution"
        scope["audit_entry"] = "/".join(parts[:2])
    if (
        file_key == "system/blockMeshDict"
        and len(parts) == 3
        and parts[0] == "boundary"
        and parts[-1] == "type"
    ):
        scope["family"] = "mesh_patch_type"
        scope["audit_entry"] = "boundary"
        scope["basis"].append(
            "Rebuild the mesh and check the field conditions selected by patch name, group and constraint type."
        )
    inventory = {}
    if not concise:
        inventory = _occurrence_inventory(
            entries, text, parts, old_text, scope, case, path, max_other_files
        )

    changed = not _same(old_text, value)
    written = False
    actual_after = old_norm
    if changed:
        updated = text[: entry.value_start] + replacement + text[entry.value_end :]
        try:
            after = _edit_target(updated, _parse_file(updated), parts, file_key)
        except ValueError as exc:
            return _error("invalid replacement: " + str(exc))
        if (
            after is None
            or after.block
            or not _same(updated[after.value_start : after.value_end], replacement)
        ):
            return _error("replacement does not parse as the requested leaf")
        if not dry_run:
            with tempfile.NamedTemporaryFile(dir=os.path.dirname(path), delete=False) as tmp:
                try:
                    tmp.write(updated.encode("utf-8"))
                    tmp.flush()
                    os.fchmod(tmp.fileno(), stat.S_IMODE(os.stat(path).st_mode))
                    os.replace(tmp.name, path)
                finally:
                    if os.path.exists(tmp.name):
                        os.unlink(tmp.name)
            written = True
            with open(path, encoding="utf-8", newline="") as handle:
                reread = handle.read()
            after = _edit_target(reread, _parse_file(reread), parts, file_key)
            actual_after = _leaf_text(reread, after)
            if mesh_cells and after is not None:
                actual_after = " ".join(
                    t[1] for t in tokenize(reread[after.value_start : after.value_end])
                )
            if actual_after is None or not _same(actual_after, value):
                return _error("read-back mismatch after writing " + relative)

    return {
        "tool": NAME,
        "file": relative,
        "file_abs": path,
        "target": display,
        "old": old_norm,
        "new": new_norm,
        "changed": changed,
        "written": written,
        "dry_run": dry_run,
        "actual_after": actual_after,
        "scope": scope,
        **inventory,
        "notes": ["Sibling occurrences were not scanned."]
        if concise
        else [
            "Only the target is edited. The legacy required flag marks a literal match. "
            "Change another entry only when its physical role is within the request.",
            "Sibling scan covers 0/, constant/ except polyMesh, and system/setFieldsDict. "
            "Includes are not expanded.",
        ],
    }


TOOL_SPEC = {
    "name": "set_dictionary_value",
    "description": (
        "Preview or replace one case dictionary leaf at a slash-separated path. "
        "Reports the old value, actual_after, scope and matching literals in this "
        "file, 0/, constant/ and system/setFieldsDict. scope identifies internal_field, "
        "patch_scoped, uniform_freestream or not_boundary_edit. For a patch it "
        "includes the literal patch_type. Repeated values do not establish edit intent. "
        "For literal blockMeshDict lists use blocks/<index>/cells or boundary/<patch>/type. "
        "Use dry_run to preview and expect_old to guard a write."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "case": {
                "type": "string",
                "description": "Case directory; defaults to the current directory.",
            },
            "file": {
                "type": "string",
                "description": "Case-relative file, e.g. 0/U or system/controlDict.",
            },
            "target": {
                "type": "string",
                "description": "'/'-separated dictionary path to one leaf entry, "
                "e.g. boundaryField/inlet/value.",
            },
            "value": {
                "type": "string",
                "description": "Replacement entry value text, e.g. 'uniform (3 0 0)'.",
            },
            "expect_old": {
                "type": "string",
                "description": "Optional guard: refuse unless the current value matches.",
            },
            "dry_run": {
                "type": "boolean",
                "description": "Report the planned change and every linked "
                "occurrence without writing.",
            },
            "concise": {
                "type": "boolean",
                "description": "For a known target, skip the cross-file occurrence inventory. Retains scope, linked field entries, guard and read-back.",
            },
            "max_other_files": {
                "type": "integer",
                "description": "Maximum sibling-file occurrences listed "
                "(default 20); the omitted count is reported.",
            },
        },
        "required": ["file", "target", "value"],
        "additionalProperties": False,
    },
}


TOOL_TESTS = [
    {
        "mode": "call",
        "arguments": {
            "file": "0/p",
            "target": "boundaryField/inlet/refValue",
            "value": "uniform 3",
            "expect_old": "uniform 1",
            "concise": True,
        },
        "fixtures": {"0/p": "boundaryField { inlet { type zeroGradient; refValue uniform 1; } }"},
        "expected_returncode": 0,
        "expected_json_subset": {
            "written": True,
            "actual_after": "uniform 3",
            "scope": {"active_coefficient": False, "patch_type": "zeroGradient"},
        },
    },
    {
        "mode": "call",
        "arguments": {
            "file": "system/blockMeshDict",
            "target": "blocks/1/cells",
            "value": "(3 4 5)",
            "expect_old": "(3 4 1)",
        },
        "fixtures": {
            "system/blockMeshDict": "blocks (hex (0 1 2 3 4 5 6 7) (1 1 1) simpleGrading (1 1 1) "
            "hex (1 2 3 4 5 6 7 8) core (3 /* y */ 4 1) simpleGrading (1 1 1));"
        },
        "expected_returncode": 0,
        "expected_json_subset": {"written": True, "actual_after": "( 3 4 5 )"},
    },
    {
        "mode": "call",
        "arguments": {
            "file": "system/blockMeshDict",
            "target": "boundary/end/type",
            "value": "symmetry",
            "expect_old": "wall",
        },
        "fixtures": {
            "system/blockMeshDict": "boundary (side { type wall; faces ((0 1 2 3)); } "
            "end { type wall; faces ((1 2 3 4)); });"
        },
        "expected_returncode": 0,
        "expected_json_subset": {
            "written": True,
            "actual_after": "symmetry",
            "scope": {"family": "mesh_patch_type"},
        },
    },
    {
        "mode": "call",
        "arguments": {
            "file": "system/blockMeshDict",
            "target": "blocks/0/cells",
            "value": "(2 0 1)",
        },
        "fixtures": {
            "system/blockMeshDict": "blocks (hex (0 1 2 3 4 5 6 7) (2 2 1) simpleGrading (1 1 1));"
        },
        "expected_returncode": 1,
        "expected_json_subset": {
            "error": "cell counts must be three positive integers in parentheses"
        },
    },
    {
        "mode": "call",
        "arguments": {
            "case": "case",
            "file": "0/U",
            "target": "boundaryField/inlet/value",
            "value": "uniform (3 0 0)",
            "expect_old": "uniform (2.9 0 0)",
        },
        "fixtures": {
            "case/0/U": (
                "FoamFile\n{\n    format ascii;\n    class volVectorField;\n"
                "    object U;\n}\n\ndimensions [0 1 -1 0 0 0 0];\n\n"
                "internalField uniform (2.9 0 0);\n\nbase { gain 1; } supplement { $base; }\nboundaryField\n{\n"
                "    top\n    {\n        type fixedValue;\n"
                "        value uniform (3.05 -0.50632 0);\n    }\n\n"
                "    inlet\n    {\n        type fixedValue;\n"
                "        value uniform (2.9 0 0);\n    }\n\n"
                "    outlet\n    {\n        type inletOutlet;\n"
                "        inletValue uniform (2.9 0 0);\n"
                "        value uniform (2.9 0 0);\n    }\n}\n"
            ),
            "case/0/U.orig": "internalField uniform (2.9 0 0);\n",
        },
        "expected_returncode": 0,
        "expected_json_subset": {
            "old": "uniform (2.9 0 0)",
            "new": "uniform (3 0 0)",
            "changed": True,
            "written": True,
            "actual_after": "uniform (3 0 0)",
            "scope": {
                "family": "uniform_freestream",
                "patch_type": "fixedValue",
                "linked_entries": [
                    "boundaryField/outlet/inletValue",
                    "boundaryField/outlet/value",
                    "internalField",
                ],
                "unexpected_scope_edit": False,
            },
            "other_occurrences": [
                {"path": "internalField", "value": "uniform (2.9 0 0)"},
                {"path": "boundaryField/outlet/inletValue", "value": "uniform (2.9 0 0)"},
                {"path": "boundaryField/outlet/value", "value": "uniform (2.9 0 0)"},
            ],
            "pending_linked_entries": [
                {"entry": "internalField", "value": "uniform (2.9 0 0)", "required": True},
                {
                    "entry": "boundaryField/outlet/inletValue",
                    "value": "uniform (2.9 0 0)",
                    "required": True,
                },
                {
                    "entry": "boundaryField/outlet/value",
                    "value": "uniform (2.9 0 0)",
                    "required": True,
                },
                {
                    "file": "0/U.orig",
                    "entry": "internalField",
                    "value": "uniform (2.9 0 0)",
                    "required": False,
                    "reason": "sibling file; decide explicitly",
                },
            ],
            "pending_linked_entries_omitted": 0,
            "other_files_occurrences": [
                {
                    "file": "0/U.orig",
                    "entry": "internalField",
                    "role": "template",
                    "value": "uniform (2.9 0 0)",
                }
            ],
            "other_files_omitted": 0,
            "other_files_scanned": 1,
        },
    },
    {
        "mode": "call",
        "arguments": {
            "case": "case",
            "file": "0/h",
            "target": "internalField",
            "value": "uniform 0.0098",
            "expect_old": "uniform 0.01",
        },
        "fixtures": {
            "case/0/h": (
                "internalField uniform 0.01;\n\nboundaryField\n{\n"
                "    outlet\n    {\n        type inletOutlet; inletValue uniform 0.02; value uniform 0.01;\n    }\n}\n"
            ),
            "case/system/setFieldsDict": (
                "defaultFieldValues\n(\n    volScalarFieldValue h 0.01\n"
                "    volVectorFieldValue hU (0.001 0 0)\n);\n\n"
                "regions\n(\n    boxToCell\n    {\n        box (0.45 0.45 0) (0.55 0.55 0.1);\n"
                "        fieldValues\n        (\n            volScalarFieldValue h 0.009\n"
                "        );\n    }\n);\n"
            ),
        },
        "expected_returncode": 0,
        "expected_json_subset": {
            "changed": True,
            "written": True,
            "actual_after": "uniform 0.0098",
            "scope": {
                "family": "internal_field",
                "linked_entries": [],
                "unexpected_scope_edit": False,
            },
            "other_files_occurrences": [
                {
                    "file": "system/setFieldsDict",
                    "entry": "defaultFieldValues",
                    "role": "setFields/default",
                    "value": "( volScalarFieldValue h 0.01 volVectorFieldValue hU (0.001 0 0) )",
                }
            ],
            "other_files_omitted": 0,
        },
    },
    {
        "mode": "call",
        "arguments": {
            "case": "case",
            "file": "0/T",
            "target": "boundaryField/inlet/value",
            "value": "uniform 1475",
            "expect_old": "uniform 1200",
        },
        "fixtures": {
            "case/0/T": (
                "internalField uniform 1000;\n\nboundaryField\n{\n"
                "    inlet\n    {\n        type fixedValue;\n"
                "        value uniform 1000;\n    }\n}\n"
            )
        },
        "expected_returncode": 1,
        "expected_json_subset": {
            "status": "failed",
            "error": "expect_old mismatch: actual is 'uniform 1000'",
        },
    },
    {
        "mode": "call",
        "arguments": {
            "case": "case",
            "file": "0/T",
            "target": "boundaryField/outlet/values",
            "value": "uniform 1475",
        },
        "fixtures": {
            "case/0/T": (
                "internalField uniform 1000;\n\nboundaryField\n{\n"
                "    outlet\n    {\n        type inletOutlet;\n"
                "        value uniform 1000;\n        inletValue uniform 1000;\n    }\n}\n"
            )
        },
        "expected_returncode": 1,
        "expected_json_subset": {
            "status": "failed",
            "error": "target not found: boundaryField/outlet/values",
        },
    },
]


def main():
    try:
        arguments = json.loads(sys.argv[1]) if len(sys.argv) > 1 else {}
        result = run(arguments)
    except Exception as exc:  # pragma: no cover - defensive
        result = _error("%s: %s" % (type(exc).__name__, exc))
    sys.stdout.write(json.dumps(result, sort_keys=True, separators=(",", ":")) + "\n")
    if result.get("status") == "failed":
        sys.exit(1)


if __name__ == "__main__":
    main()
