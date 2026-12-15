#!/usr/bin/env python3
"""Read-only lookup of dictionary entries by name across an OpenFOAM case.

Usage (JSON argument):
  {"case": ".", "name": "molWeight", "file_glob": "constant/*", "max_items": 50}

Searches 0/, constant/ (except polyMesh) and system/ dictionaries with a
tokenizer/parser that understands nested blocks, lists, comments, directives
and `$macro;` inheritance.  `name` matches a whole case-insensitive path
component ('simulationType'), a trailing '/'-path ('profile/type'), or an exact
path.  Leaves return their literal value text; blocks return block: true with a
null value.  Read-only: no writes, no repair.  It reports where an entry lives,
not whether its value is correct for the task.
"""

import fnmatch
import json
import os
import re
import sys
from pathlib import Path

from foam_dictionary import is_binary, iter_leaves, parse_entries, tokenize, unquote

NAME = "find_dictionary_entries"


def _error(message):
    return {"tool": NAME, "error": message, "status": "failed"}


def _candidate_files(case_abs, file_glob):
    rels = []
    for sub in ("0", "constant", "system"):
        root = os.path.join(case_abs, sub)
        if not os.path.isdir(root):
            continue
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = sorted(d for d in dirnames if d != "polyMesh")
            for name in sorted(filenames):
                rel = os.path.relpath(os.path.join(dirpath, name), case_abs)
                rels.append(rel.replace(os.sep, "/"))
    rels = sorted(set(rels))
    if file_glob:
        rels = [rel for rel in rels if fnmatch.fnmatch(rel, file_glob)]
    return rels


def _wanted(name):
    return [part.lower() for part in name.split("/") if part.strip()]


def _path_matches(path, wanted):
    parts = [part.lower() for part in path]
    if len(wanted) == 1:
        return wanted[0] in parts
    return len(parts) >= len(wanted) and parts[-len(wanted) :] == wanted


def _mesh_list(path):
    text = re.sub(r"/\*.*?\*/|//[^\n]*", "", path.read_text(), flags=re.S)
    header = re.match(r"\s*FoamFile\s*\{([^}]*)\}", text)
    if header is None or not re.search(r"\bformat\s+ascii\s*;", header[1]):
        raise ValueError(f"{path.name} requires an ASCII FoamFile list")
    data = re.fullmatch(r"\s*(\d+)\s*\((.*)\)\s*", text[header.end() :], re.S)
    if data is None:
        raise ValueError(f"invalid OpenFOAM list in {path.name}")
    return int(data[1]), data[2]


def _patch_owner(case_abs, patch):
    mesh = Path(case_abs) / "constant/polyMesh"
    try:
        _, boundaries = _mesh_list(mesh / "boundary")
        for entry in re.finditer(r"([^\s{}()]+)\s*\{([^{}]*)\}", boundaries):
            if unquote(entry[1]) == patch:
                break
        else:
            return _error(f"patch not found: {patch}")
        start = re.search(r"\bstartFace\s+(\d+)\s*;", entry[2])
        count = re.search(r"\bnFaces\s+(\d+)\s*;", entry[2])
        if start is None or count is None or not int(count[1]):
            return _error(f"patch has no usable face range: {patch}")
        first, size = int(start[1]), int(count[1])
        total, owners = _mesh_list(mesh / "owner")
        labels = owners.split()
        if len(labels) != total or first + size > total:
            return _error(f"owner list does not cover the face range for {patch}")
        face = first + size // 2
        owner = int(labels[face])
        if owner < 0:
            return _error(f"invalid owner label for face {face}")
        return {
            "tool": NAME,
            "status": "ok",
            "mesh_patch": patch,
            "face_index": face,
            "pRefCell": owner,
        }
    except (OSError, ValueError) as exc:
        return _error(str(exc))


def run(arguments):
    if not isinstance(arguments, dict):
        return _error("arguments must be a JSON object")
    raw_case = arguments.get("case", ".")
    name = arguments.get("name")
    mesh_patch = arguments.get("mesh_patch")
    file_glob = arguments.get("file_glob")
    max_items = arguments.get("max_items", 50)
    if not isinstance(raw_case, str):
        return _error("case must be a path string")
    if file_glob is not None and not isinstance(file_glob, str):
        return _error("file_glob must be a glob string")
    if not isinstance(max_items, int) or max_items < 1:
        return _error("max_items must be a positive integer")
    case_abs = os.path.abspath(raw_case)
    if not os.path.isdir(case_abs):
        return _error("case directory not found: " + raw_case)

    if mesh_patch is not None:
        if name is not None or not isinstance(mesh_patch, str) or not mesh_patch.strip():
            return _error("use a nonempty mesh_patch without name")
        return _patch_owner(case_abs, mesh_patch)
    if not isinstance(name, str) or not name.strip():
        return _error("name is required (e.g. molWeight or profile/type)")

    wanted = _wanted(name)
    matches = []
    searched = []
    unparsed = []
    skipped_binary = []
    for rel in _candidate_files(case_abs, file_glob):
        path = os.path.join(case_abs, *rel.split("/"))
        if is_binary(path):
            skipped_binary.append(rel)
            continue
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as handle:
                text = handle.read()
        except OSError as exc:
            unparsed.append({"file": rel, "error": str(exc)})
            continue
        try:
            entries, _ = parse_entries(tokenize(text), text, 0, ())
        except ValueError as exc:
            unparsed.append({"file": rel, "error": str(exc)})
            continue
        searched.append(rel)
        for leaf_path, entry in iter_leaves(entries):
            if not leaf_path or leaf_path[0] == "FoamFile":
                continue
            if not _path_matches(leaf_path, wanted):
                continue
            if entry.value_start is None:
                value = None
            else:
                value = re.sub(r"\s+", " ", text[entry.value_start : entry.value_end].strip())
            matches.append(
                {"file": rel, "path": "/".join(leaf_path), "value_literal": value, "block": False}
            )
        for block_path, entry in _blocks(entries):
            if not block_path or block_path[0] == "FoamFile":
                continue
            if not _path_matches(block_path, wanted):
                continue
            matches.append(
                {"file": rel, "path": "/".join(block_path), "value_literal": None, "block": True}
            )

    matches.sort(key=lambda item: (item["file"], item["path"]))
    shown = matches[:max_items]
    return {
        "tool": NAME,
        "case": case_abs,
        "name": name,
        "matches": shown,
        "match_count": len(matches),
        "omitted": len(matches) - len(shown),
        "truncated": len(matches) > len(shown),
        "searched_files": searched,
        "unparsed": unparsed,
        "skipped_binary": skipped_binary,
        "notes": [
            "Read-only: no writes, cleanup or repair.",
            "Matches are locations, not proof that a value satisfies the task.",
            "Macro entries such as `$p;` are returned as their literal text; "
            "their inherited values are not expanded.",
            "Unparsed files are reported, not treated as having no match.",
        ],
    }


def _blocks(entries, prefix=()):
    for entry in entries:
        if entry.block:
            path = prefix + (entry.key,)
            yield path, entry
            yield from _blocks(entry.children, path)


TOOL_SPEC = {
    "name": "find_dictionary_entries",
    "description": (
        "With mesh_patch, look up a boundary face owner label (pRefCell) in the "
        "generated serial ASCII constant/polyMesh. Otherwise, "
        "read-only search of 0/, constant/ (excluding polyMesh) and system/ for "
        "dictionary entries whose parsed '/'-path matches a name. `name` may be a "
        "whole path component (molWeight, simulationType) or a trailing path "
        "(profile/type). Returns each match as {file, path, value_literal, block}, "
        "plus searched_files, unparsed and skipped_binary, so an unknown OpenFOAM "
        "path is found without repeated failing entry probes. It reports locations "
        "and literal text only; checking a value against the task remains separate."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "case": {
                "type": "string",
                "description": "Case directory; defaults to the current directory.",
            },
            "name": {
                "type": "string",
                "description": "Entry name or trailing '/'-path, e.g. "
                "molWeight, simulationType, profile/type.",
            },
            "mesh_patch": {
                "type": "string",
                "description": "Exact patch name in generated mesh. Use instead of name.",
            },
            "file_glob": {
                "type": "string",
                "description": "Optional case-relative glob filter, e.g. constant/* or system/*.",
            },
            "max_items": {
                "type": "integer",
                "description": "Maximum matches returned (default 50); "
                "the omitted count is reported.",
            },
        },
        "additionalProperties": False,
    },
}


TOOL_TESTS = [
    {
        "mode": "call",
        "arguments": {"case": "case", "name": "molweight"},
        "fixtures": {
            "case/0/U": (
                "internalField uniform (0 0 0);\n\nboundaryField\n{\n"
                "    inlet\n    {\n        type fixedValue;\n"
                "        value uniform (1 0 0);\n    }\n}\n"
            ),
            "case/constant/physicalProperties": (
                "mixture\n{\n    specie\n    {\n        molWeight 11640.3;\n"
                "    }\n    thermodynamics\n    {\n        Cp 2.5;\n    }\n}\n"
            ),
            "case/system/fvSolution": ("solvers\n{\n    p\n    {\n        $p;\n    }\n}\n"),
        },
        "expected_returncode": 0,
        "expected_json_subset": {
            "matches": [
                {
                    "file": "constant/physicalProperties",
                    "path": "mixture/specie/molWeight",
                    "value_literal": "11640.3",
                    "block": False,
                }
            ],
            "match_count": 1,
            "truncated": False,
            "omitted": 0,
            "unparsed": [],
        },
    },
    {
        "mode": "call",
        "arguments": {"case": "case", "name": "profile/type"},
        "fixtures": {
            "case/0/U": (
                "boundaryField\n{\n    inlet\n    {\n        profile\n        {\n"
                "            type turbulentBL;\n        }\n    }\n}\n"
            ),
        },
        "expected_returncode": 0,
        "expected_json_subset": {
            "matches": [
                {
                    "file": "0/U",
                    "path": "boundaryField/inlet/profile/type",
                    "value_literal": "turbulentBL",
                    "block": False,
                }
            ],
            "match_count": 1,
        },
    },
    {
        "mode": "call",
        "arguments": {"case": "case", "name": "divSchemes/div(phi,U)"},
        "fixtures": {
            "case/system/fvSchemes": "divSchemes { div(phi,U) Gauss upwind; div(phi,k) Gauss linear; }"
        },
        "expected_returncode": 0,
        "expected_json_subset": {
            "match_count": 1,
            "matches": [{"path": "divSchemes/div(phi,U)", "value_literal": "Gauss upwind"}],
        },
    },
    {
        "mode": "call",
        "arguments": {"case": "missing", "name": "type"},
        "fixtures": {},
        "expected_returncode": 1,
        "expected_json_subset": {
            "status": "failed",
            "error": "case directory not found: missing",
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
