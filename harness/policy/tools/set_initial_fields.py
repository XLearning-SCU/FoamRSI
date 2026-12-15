#!/usr/bin/env python3
"""Edit literal cell initialization in an OpenFOAM setFieldsDict."""

import fcntl
import json
import math
import os
import stat
import sys
import tempfile
from pathlib import Path

from foam_dictionary import NUMBER_PATTERN, find_entry, parse_for_edit, tokenize

TOOL_SPEC = {
    "name": "set_initial_fields",
    "description": "Set existing scalar or vector cell initializers in system/setFieldsDict. "
    "Use background for defaults alone or uniform for defaults and matching cell-region overrides. "
    "Changes only the dictionary. Run setFields and check the live initial field afterwards.",
    "parameters": {
        "type": "object",
        "properties": {
            "case": {"type": "string", "description": "Working case directory (default .)."},
            "values": {
                "type": "object",
                "minProperties": 1,
                "additionalProperties": {
                    "oneOf": [
                        {"type": "number"},
                        {
                            "type": "array",
                            "items": {"type": "number"},
                            "minItems": 3,
                            "maxItems": 3,
                        },
                    ]
                },
            },
            "distribution": {"type": "string", "enum": ["background", "uniform"]},
            "dry_run": {"type": "boolean"},
        },
        "required": ["values", "distribution"],
        "additionalProperties": False,
    },
}


def group_end(tokens, start, left, right):
    if start >= len(tokens) or tokens[start][1] != left:
        raise ValueError("expected " + left)
    depth = 0
    for pos in range(start, len(tokens)):
        word = tokens[pos][1]
        depth += (word == left) - (word == right)
        if depth == 0:
            return pos
    raise ValueError("missing " + right)


def list_contents(source, tokens, key):
    entries, consumed = parse_for_edit(tokens, source)
    if consumed != len(tokens):
        raise ValueError("unexpected closing brace")
    entry = find_entry(entries, (key,))
    if entry is None or entry.block or entry.value_start is None:
        raise ValueError("missing list: " + key)
    items = [t for t in tokens if entry.value_start <= t[2] < entry.value_end]
    if group_end(items, 0, "(", ")") != len(items) - 1:
        raise ValueError("expected one list for " + key)
    return items[1:-1]


def field_edits(tokens, scope, values, apply_values):
    pos, found, edits, changes = 0, set(), [], []
    while pos < len(tokens):
        if pos + 2 >= len(tokens):
            raise ValueError("incomplete field entry in " + scope)
        kind, field = tokens[pos][1], tokens[pos + 1][1]
        pos += 2
        if kind == "volVectorFieldValue":
            end = group_end(tokens, pos, "(", ")")
            numbers = tokens[pos + 1 : end]
            pos = end + 1
            width = 3
        elif kind == "volScalarFieldValue":
            numbers = tokens[pos : pos + 1]
            pos += 1
            width = 1
        else:
            raise ValueError("unsupported field entry: " + kind)
        if len(numbers) != width or any(
            not NUMBER_PATTERN.fullmatch(t[1]) or not math.isfinite(float(t[1])) for t in numbers
        ):
            raise ValueError("expected literal numeric components for " + field)
        if field in found:
            raise ValueError("duplicate field in " + scope + ": " + field)
        found.add(field)
        if field not in values:
            continue
        value = values[field]
        if (width == 3) != isinstance(value, list):
            raise ValueError("field type mismatch: " + field)
        components = value if width == 3 else [value]
        if len(components) != width or any(
            type(v) not in (int, float) or not math.isfinite(v) for v in components
        ):
            raise ValueError("invalid numeric value for " + field)
        if apply_values:
            old = [float(t[1]) for t in numbers]
            if old != components:
                changes.append(
                    {
                        "scope": scope,
                        "field": field,
                        "old": old if width == 3 else old[0],
                        "new": value,
                    }
                )
                edits.extend(
                    (t[2], t[3], str(v)) for t, v in zip(numbers, components) if float(t[1]) != v
                )
    return found, edits, changes


def plan(source, values, distribution):
    tokens = tokenize(source)
    if any(t[1].startswith(("#", "$")) for t in tokens):
        raise ValueError(
            "includes, directives and substitutions require inspection of the expanded dictionary"
        )
    entries, _ = parse_for_edit(tokens, source)
    unknown = {entry.key for entry in entries} - {"FoamFile", "defaultFieldValues", "regions"}
    if unknown:
        raise ValueError("unsupported setFieldsDict entries: " + ", ".join(sorted(unknown)))
    defaults = list_contents(source, tokens, "defaultFieldValues")
    defined, edits, changes = field_edits(defaults, "defaultFieldValues", values, True)
    missing = sorted(values.keys() - defined)
    if missing:
        raise ValueError("no default initializer for " + ", ".join(missing))
    regions = list_contents(source, tokens, "regions")
    pos, index = 0, 0
    while pos < len(regions):
        selector = regions[pos][1]
        if not selector.endswith("ToCell"):
            raise ValueError("unsupported region selector: " + selector)
        end = group_end(regions, pos + 1, "{", "}")
        items = list_contents(source, regions[pos + 2 : end], "fieldValues")
        _, regional_edits, regional_changes = field_edits(
            items, f"regions/{index}/{selector}", values, distribution == "uniform"
        )
        edits.extend(regional_edits)
        changes.extend(regional_changes)
        pos, index = end + 1, index + 1
    for start, end, replacement in sorted(edits, reverse=True):
        source = source[:start] + replacement + source[end:]
    return source, changes


def run(args):
    values, distribution = args["values"], args["distribution"]
    if not isinstance(values, dict) or not values or distribution not in ("background", "uniform"):
        raise ValueError("supply field values and a background or uniform distribution")
    dry_run = args.get("dry_run", False)
    if type(dry_run) is not bool:
        raise ValueError("dry_run must be boolean")
    case = Path(args.get("case", ".")).resolve(strict=True)
    path = case / "system/setFieldsDict"
    if path.is_symlink() or case not in path.resolve(strict=True).parents or not path.is_file():
        raise ValueError("expected a regular system/setFieldsDict inside the working case")
    directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(directory, fcntl.LOCK_SH if dry_run else fcntl.LOCK_EX)
        original = path.read_bytes()
        updated, changes = plan(original.decode("utf-8"), values, distribution)
        if changes and not dry_run:
            with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
                try:
                    tmp.write(updated.encode("utf-8"))
                    tmp.flush()
                    os.fchmod(tmp.fileno(), stat.S_IMODE(path.stat().st_mode))
                    if path.read_bytes() != original:
                        raise ValueError("setFieldsDict changed during edit")
                    os.replace(tmp.name, path)
                finally:
                    Path(tmp.name).unlink(missing_ok=True)
    finally:
        os.close(directory)
    return {
        "file": "system/setFieldsDict",
        "distribution": distribution,
        "changes": changes,
        "written": bool(changes) and not dry_run,
    }


TOOL_TESTS = [
    {
        "mode": "call",
        "arguments": {"values": {"T": 5}, "distribution": "uniform"},
        "fixtures": {
            "system/setFieldsDict": "defaultFieldValues (volScalarFieldValue T 1); regions (boxToCell { fieldValues (volScalarFieldValue T 2); });"
        },
        "expected_returncode": 0,
        "expected_json_subset": {
            "written": True,
            "changes": [
                {"scope": "defaultFieldValues", "field": "T", "old": 1, "new": 5},
                {"scope": "regions/0/boxToCell", "field": "T", "old": 2, "new": 5},
            ],
        },
    },
    {
        "mode": "call",
        "arguments": {"values": {"U": [2, 0, 0]}, "distribution": "background", "dry_run": True},
        "fixtures": {
            "system/setFieldsDict": "defaultFieldValues (volVectorFieldValue U (1 0 0)); regions (boxToCell { fieldValues (volVectorFieldValue U (3 0 0)); });"
        },
        "expected_returncode": 0,
        "expected_json_subset": {
            "written": False,
            "changes": [
                {"scope": "defaultFieldValues", "field": "U", "old": [1, 0, 0], "new": [2, 0, 0]}
            ],
        },
    },
    {
        "mode": "call",
        "arguments": {"values": {"T": 5}, "distribution": "uniform"},
        "fixtures": {
            "system/setFieldsDict": "defaultFieldValues (volScalarFieldValue T 1); regions (boxToFace { fieldValues (volScalarFieldValue T 4); });"
        },
        "expected_returncode": 1,
        "expected_json_subset": {
            "status": "failed",
            "error": "unsupported region selector: boxToFace",
        },
    },
]


if __name__ == "__main__":
    sys.dont_write_bytecode = True
    try:
        result = run(json.loads(sys.argv[1]))
    except (ValueError, TypeError, OverflowError, OSError, KeyError, IndexError) as exc:
        print(json.dumps({"status": "failed", "error": str(exc)}, separators=(",", ":")))
        sys.exit(1)
    print(json.dumps(result, allow_nan=False, separators=(",", ":")))
