#!/usr/bin/env python3
"""Read-only diff of an adapted OpenFOAM case against its staged reference.

Usage (JSON argument):
  {"case": ".", "reference": "/path/to/staged_or_library_case",
   "task_values": "values.json", "max_items": 200}

Compares 0/ fields, constant/ dictionaries (except polyMesh) and
system/controlDict, fvSolution, fvSchemes, setFieldsDict, blockMeshDict,
topoSetDict and createBafflesDict entry by entry and reports changed, added and
removed entries with a role tag, so an unrequested edit is visible
before submission.  task_values is an optional JSON list (or {"values": [...]})
of {"file", "entry", "value"} entries that the task authorises; changes outside
that list are reported as unclaimed and listed values that do not match the
live case are reported as unmatched.  expect is an optional validate_simulation-style
expectation file; its dictionary entries are checked for coverage of every
deviation and missing/extra file, so a green self-consistent expectation cannot
hide an omission.  Coverage is syntactic and value-free: it names the entries
the expectation does not address and never generates or copies values. A retain
list checks specific literal entries and can compare a live file with a
template named by reference_file. Combine retain with task_values to check
both preserved and explicitly requested inputs in one compact response.
The tool never writes or repairs the case.
"""

import gzip
import json
import os
import re
import sys
import zlib
from functools import cache
from pathlib import Path

from foam_dictionary import (
    NUMBER_PATTERN,
    is_binary,
    iter_leaves,
    parse_entries,
    tokenize,
)

NAME = "audit_case_changes"
SYSTEM_FILES = ("system/controlDict", "system/fvSolution", "system/fvSchemes")
EXTRA_SYSTEM_FILES = (
    "system/setFieldsDict",
    "system/blockMeshDict",
    "system/topoSetDict",
    "system/createBafflesDict",
)


def _error(message):
    return {"tool": NAME, "error": message, "status": "failed"}


def _flat(text, rel=None, literals=None):
    """Return ({path: value}, [include texts], [macro literals]) for one file.

    List-valued entries of the audited initialization/mesh/topology
    dictionaries are expanded into stable per-item entries so a reordered list
    does not hide a value change and a single regional edit is visible.
    Macro-inheritance entries such as `$p_rgh;` are kept as opaque text.
    """
    tokens = tokenize(text)
    entries, _ = parse_entries(tokens, text, 0, ())
    values = {}
    includes = []
    macros = []
    for path, entry in iter_leaves(entries):
        if path and path[0] == "FoamFile":
            continue
        value = re.sub(r"\s+", " ", text[entry.value_start : entry.value_end].strip())
        key = "/".join(path)
        if key in values and not _same(values[key], value):
            raise ValueError("conflicting duplicate dictionary entry: " + key)
        values[key] = value
        if any(part.startswith("#") for part in path):
            includes.append(value)
        if value.startswith("$"):
            macros.append("/".join(path))
    if literals is not None:
        literals.update(values)
    system_file = "system/" + os.path.basename(rel) if rel and rel.startswith("system/") else None
    if system_file in ("system/setFieldsDict", "system/blockMeshDict", "system/topoSetDict"):
        values = _expand_list_entries(system_file, values)
    return values, includes, macros


_VAL_TOKEN = re.compile(r"[{}()]|[^\s{}()]+")
_FIELD_CLASSES = (
    "volScalarFieldValue",
    "volVectorFieldValue",
    "volTensorFieldValue",
    "volSymmTensorFieldValue",
    "volSphericalTensorFieldValue",
)
_BLOCK_STARTERS = ("hex", "wedge", "quad", "line")


def _tokens_of(value):
    return _VAL_TOKEN.findall(value)


def _join(tokens):
    """Join tokens keeping parentheses tight: 'hex (0 1 2 3) (20 20 1)'."""
    out = ""
    for token in tokens:
        if not out:
            out = token
        elif token in (")", "}") or out[-1] in ("(", "{"):
            out += token
        else:
            out += " " + token
    return out


def _match_group(tokens, i):
    """Return the index just after the balanced group starting at tokens[i]."""
    opener = tokens[i]
    closer = ")" if opener == "(" else "}"
    depth = 0
    while i < len(tokens):
        if tokens[i] == opener:
            depth += 1
        elif tokens[i] == closer:
            depth -= 1
            if depth == 0:
                return i + 1
        i += 1
    return i


def _field_items(tokens):
    """Parse 'class name value' triples; None when the text is not that form."""
    items = []
    i = 0
    while i < len(tokens):
        token = tokens[i]
        if token in ("(", ")"):
            i += 1
            continue
        if token not in _FIELD_CLASSES:
            return None
        cls = token
        i += 1
        if i >= len(tokens) or tokens[i] in ("(", ")", "{", "}"):
            return None
        name = tokens[i]
        i += 1
        start = i
        if i < len(tokens) and tokens[i] == "(":
            i = _match_group(tokens, i)
        else:
            i += 1
        if start == i:
            return None
        items.append((name, _join([cls, name] + tokens[start:i])))
    return items


def _paren_items(tokens):
    items = []
    i = 0
    while i < len(tokens):
        if tokens[i] != "(":
            return None
        j = _match_group(tokens, i)
        items.append(_join(tokens[i:j]))
        i = j
    return items


def _keyword_items(tokens, starters):
    items = []
    current = None
    for token in tokens:
        if token in starters:
            if current is not None:
                items.append(_join(current))
            current = [token]
        elif current is None:
            return None
        else:
            current.append(token)
    if current is not None:
        items.append(_join(current))
    return items


def _brace_items(tokens):
    items = []
    i = 0
    while i < len(tokens):
        if tokens[i] == "{":
            j = _match_group(tokens, i)
            items.append(_join(tokens[i:j]))
            i = j
        elif tokens[i] in ("(", ")"):
            i += 1
        else:
            return None
    return items


def _strip_parens(tokens):
    if tokens and tokens[0] == "(" and tokens[-1] == ")":
        return tokens[1:-1]
    return tokens


def _region_entries(tokens):
    """Expand setFieldsDict regions into region/field items; None if unclear."""
    inner = _strip_parens(tokens)
    out = {}
    i = 0
    region = 0
    while i < len(inner):
        if inner[i] in ("(", ")"):
            i += 1
            continue
        if i + 1 >= len(inner) or inner[i + 1] != "{":
            return None
        end = _match_group(inner, i + 1)
        if end <= i + 2 or inner[end - 1] != "}":
            return None
        block = inner[i + 2 : end - 1]
        selection = [inner[i]]
        j = 0
        while j < len(block):
            if block[j] == "fieldValues" and j + 1 < len(block) and block[j + 1] == "(":
                stop = _match_group(block, j + 1)
                items = _field_items(_strip_parens(block[j + 2 : stop - 1]))
                if items is None:
                    return None
                for index, (name, text) in enumerate(items):
                    out["regions/%d/fieldValues/%d/%s" % (region, index, name)] = text
                j = stop
            else:
                selection.append(block[j])
                j += 1
        out["regions/%d/selection" % region] = _join(selection)
        region += 1
        i = end
    return out or None


def _expand_list_entries(rel, values):
    out = dict(values)
    for path, value in values.items():
        tokens = _tokens_of(value)
        if rel == "system/setFieldsDict":
            if path == "defaultFieldValues":
                items = _field_items(_strip_parens(tokens))
                if items:
                    del out[path]
                    for index, (name, text) in enumerate(items):
                        out["defaultFieldValues/%d/%s" % (index, name)] = text
            elif path == "regions":
                regions = _region_entries(tokens)
                if regions:
                    del out[path]
                    out.update(regions)
        elif rel == "system/blockMeshDict":
            if path == "vertices":
                items = _paren_items(_strip_parens(tokens))
                if items:
                    del out[path]
                    for index, text in enumerate(items):
                        out["vertices/%d" % index] = text
            elif path == "blocks":
                items = _keyword_items(_strip_parens(tokens), _BLOCK_STARTERS)
                if items:
                    del out[path]
                    for index, text in enumerate(items):
                        out["blocks/%d" % index] = text
        elif rel == "system/topoSetDict" and path == "actions":
            items = _brace_items(_strip_parens(tokens))
            if items:
                del out[path]
                for index, text in enumerate(items):
                    out["actions/%d" % index] = text
    return out


_SPLIT = re.compile(r"[()\[\]]|[^\s()\[\]]+")


def _canon(text):
    out = []
    for part in _SPLIT.findall(str(text).strip()):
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


def _same_opaque_contents(a, b):
    opener = gzip.open if a.endswith(".gz") else open
    with opener(a, "rb") as left, opener(b, "rb") as right:
        while True:
            chunk = left.read(65536)
            if chunk != right.read(65536):
                return False
            if not chunk:
                return True


def _collect(root, named_files):
    """Map case-relative file names to absolute paths for the audited scope."""
    files = {}
    skipped = []
    system_names = {os.path.basename(rel) for rel in SYSTEM_FILES + EXTRA_SYSTEM_FILES}
    for sub in ("0", "constant", "system"):
        for dirpath, dirnames, filenames in os.walk(os.path.join(root, sub)):
            dirnames[:] = sorted(d for d in dirnames if d != "polyMesh")
            for name in sorted(filenames):
                path = os.path.join(dirpath, name)
                rel = os.path.relpath(path, root).replace(os.sep, "/")
                if sub == "system" and name not in system_names and rel not in named_files:
                    continue
                if name.endswith(".gz") or is_binary(path):
                    skipped.append(rel)
                    continue
                files[rel] = path
    return files, skipped


def _role(rel, entry):
    if rel.startswith("system/"):
        rel = "system/" + os.path.basename(rel)
    if rel == "system/setFieldsDict":
        if entry.startswith("defaultFieldValues"):
            return "initialization/default"
        if entry.startswith("regions"):
            return "initialization/region"
        return "initialization/other"
    if rel == "system/blockMeshDict":
        return "mesh/resolution"
    if rel in ("system/topoSetDict", "system/createBafflesDict"):
        return "topology/set"
    if entry == "internalField" or entry.startswith("internalField/"):
        return "internalField"
    if entry.startswith("boundaryField/"):
        parts = entry.split("/")
        if len(parts) >= 3:
            return "boundary/%s/%s" % (parts[1], "/".join(parts[2:]))
        return "boundary"
    if rel.startswith("constant/"):
        return "model/property"
    if rel == "system/controlDict":
        return "time-control"
    if rel in ("system/fvSolution", "system/fvSchemes"):
        return "numerics"
    return "field/other"


_TIME_FIELDS = (
    "deltaT",
    "writeControl",
    "writeInterval",
    "adjustTimeStep",
    "maxCo",
    "maxAlphaCo",
    "maxDeltaT",
)


def _number(text):
    if text is None:
        return None
    try:
        number = float(str(text).strip())
    except (TypeError, ValueError):
        return None
    return number if number == number and abs(number) != float("inf") else None


def _time_control(control):
    """Compare the parsed time-control entries; warnings ignore task_values.

    The block is advisory: a task may explicitly require fixed stepping, but
    derived values (a step-count writeInterval, a changed writeControl or
    adjustTimeStep) are not task-stated literals and must not be claimed as
    such.  It is emitted only when system/controlDict parses on both sides.
    """
    reference = control.get("reference")
    actual = control.get("actual")
    if reference is None or actual is None:
        return None
    ref_block = {key: reference.get(key) for key in _TIME_FIELDS}
    act_block = {key: actual.get(key) for key in _TIME_FIELDS}
    warnings = []

    def differs(key):
        left, right = ref_block.get(key), act_block.get(key)
        if left is None and right is None:
            return False
        if left is None or right is None:
            return True
        return not _same(left, right)

    def word(value):
        return str(value).strip().lower() if value is not None else None

    act_control = word(act_block.get("writeControl"))
    ref_control = word(ref_block.get("writeControl"))
    ref_interval = _number(ref_block.get("writeInterval"))
    act_interval = _number(act_block.get("writeInterval"))
    act_delta = _number(act_block.get("deltaT"))
    if (
        act_control == "timestep"
        and ref_control != "timestep"
        and None not in (ref_interval, act_interval, act_delta)
    ):
        converted = act_interval * act_delta
        if abs(converted - ref_interval) <= 1e-9 * max(1.0, abs(ref_interval)):
            warnings.append(
                {
                    "warning": "step_count_conversion",
                    "entry": "writeInterval",
                    "reference": ref_block.get("writeInterval"),
                    "actual": act_block.get("writeInterval"),
                    "deltaT": act_block.get("deltaT"),
                    "converted_interval": converted,
                }
            )
    if (
        differs("adjustTimeStep")
        and word(ref_block.get("adjustTimeStep")) == "yes"
        and word(act_block.get("adjustTimeStep")) == "no"
    ):
        warnings.append(
            {
                "warning": "adaptive_step_disabled",
                "entry": "adjustTimeStep",
                "reference": ref_block.get("adjustTimeStep"),
                "actual": act_block.get("adjustTimeStep"),
            }
        )
    if differs("writeControl") and act_control != ref_control:
        warnings.append(
            {
                "warning": "write_control_changed",
                "entry": "writeControl",
                "reference": ref_block.get("writeControl"),
                "actual": act_block.get("writeControl"),
            }
        )
    return {"reference": ref_block, "actual": act_block, "warnings": warnings}


def _load_task_values(spec):
    if spec is None:
        return None
    if isinstance(spec, str):
        if os.path.isfile(spec):
            with open(spec, "r", encoding="utf-8") as handle:
                data = json.load(handle)
        elif spec.lstrip().startswith(("[", "{")):
            data = json.loads(spec)
        else:
            raise ValueError("task_values file not found: " + spec)
    elif isinstance(spec, (list, dict)):
        data = spec
    else:
        raise ValueError("task_values must be a JSON file path or list")
    if isinstance(data, dict):
        data = data.get("values")
    if not isinstance(data, list):
        raise ValueError("task_values needs a list of {file, entry, value}")
    values = []
    for index, item in enumerate(data):
        if not isinstance(item, dict):
            raise ValueError("task value %d is not an object" % index)
        missing = [key for key in ("file", "entry", "value") if key not in item]
        if missing:
            raise ValueError("task value %d missing %s" % (index, ", ".join(missing)))
        values.append(
            {"file": str(item["file"]), "entry": str(item["entry"]), "value": item["value"]}
        )
    return values


def _load_expectation(spec):
    """Return the (file, entry) keys named by a validate_simulation-style spec."""
    if spec is None:
        return None
    if isinstance(spec, str):
        if not os.path.isfile(spec):
            raise ValueError("expectation file not found: " + spec)
        with open(spec, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    elif isinstance(spec, dict):
        data = spec
    else:
        raise ValueError("expect must be a JSON file path")
    if not isinstance(data, dict):
        raise ValueError("expectation must be a JSON object")
    items = data.get("dictionary", [])
    if not isinstance(items, list):
        raise ValueError("expectation dictionary must be a list")
    keys = set()
    for index, item in enumerate(items):
        if not isinstance(item, dict):
            raise ValueError("expectation dictionary[%d] must be an object" % index)
        for key in ("file", "entry"):
            value = item.get(key)
            if not isinstance(value, str) or not value.strip():
                raise ValueError("expectation dictionary[%d] needs a %s string" % (index, key))
        keys.add((item["file"].strip(), item["entry"].strip()))
    return keys


def _task_value_matches(rel, entry, actual, expected):
    if actual is None:
        return False
    if _same(actual, expected):
        return True
    # Expanded setFields items store the class and field name with the literal.
    if (
        rel.startswith("system/")
        and os.path.basename(rel) == "setFieldsDict"
        and re.fullmatch(r"(?:defaultFieldValues|regions/\d+/fieldValues)/\d+/[^/]+", entry)
    ):
        parts = actual.split(maxsplit=2)
        return (
            len(parts) == 3
            and parts[0] in _FIELD_CLASSES
            and parts[1] == entry.rsplit("/", 1)[-1]
            and _same(parts[2], expected)
        )
    return False


def _list_parent(rel, entry):
    if not rel.startswith("system/"):
        return None
    parents = {
        "setFieldsDict": ("defaultFieldValues", "regions"),
        "blockMeshDict": ("vertices", "blocks"),
        "topoSetDict": ("actions",),
    }
    parent, slash, _ = entry.partition("/")
    return parent if slash and parent in parents.get(os.path.basename(rel), ()) else None


def _expectation_coverage(changed, missing_files, extra_files, unverified_files, keys, max_items):
    """Report which deviations and file differences the expectation addresses.

    The comparison is by file and entry name only; entry values are neither
    read from the expectation nor echoed, and this block never changes the
    audit verdict.
    """
    if keys is None:
        return None
    covered = 0
    uncovered = []
    for item in changed:
        rel, entry = item["file"], item["entry"]
        if (rel, entry) in keys or (rel, _list_parent(rel, entry)) in keys:
            covered += 1
        else:
            uncovered.append(
                {
                    "file": item["file"],
                    "entry": item["entry"],
                    "role": item["role"],
                    "change": item["change"],
                }
            )
    files_named = {file for file, _entry in keys}
    missing_unaddressed = [rel for rel in missing_files if rel not in files_named]
    extra_unaddressed = [rel for rel in extra_files if rel not in files_named]
    shown = uncovered[:max_items]
    return {
        "dictionary_entries": len(keys),
        "deviations_total": len(changed),
        "deviations_covered": covered,
        "uncovered_deviations": shown,
        "uncovered_omitted": len(uncovered) - len(shown),
        "missing_files_unaddressed": missing_unaddressed,
        "extra_files_unaddressed": extra_unaddressed,
        "unverified_files": unverified_files,
        "coverage_complete": (
            not uncovered
            and not missing_unaddressed
            and not extra_unaddressed
            and not unverified_files
        ),
    }


def _compact_field_value(value):
    if not isinstance(value, str) or len(value) <= 512 or not value.startswith("nonuniform "):
        return value
    scalar = re.fullmatch(r"nonuniform\s+List<scalar>\s+(\d+)\s*\(([^()]*)\)", value)
    if scalar:
        parts = scalar[2].split()
        if (
            parts
            and len(parts) == int(scalar[1])
            and all(NUMBER_PATTERN.fullmatch(v) for v in parts)
        ):
            low = min(parts, key=float)
            high = max(parts, key=float)
            return f"nonuniform List<scalar> {len(parts)} [min={low}, max={high}; full_values=true for list]"
    return f"{value[:100]} ... [{len(value)} characters; full_values=true for list]"


def _mixed_coefficient_type_entry(entry):
    parts = entry.split("/")
    if (
        len(parts) == 3
        and parts[0] == "boundaryField"
        and parts[2] in ("refValue", "refGradient", "valueFraction")
    ):
        return f"boundaryField/{parts[1]}/type"
    return None


# A hex block may name a cell zone between its vertex list and cell counts.
_HEX_COUNTS = re.compile(r"^(hex\s*\([^()]*\)\s*(?:[\w.-]+\s*)?)(\(\s*\d+\s+\d+\s+\d+\s*\))(.*)$")


def _focused_values(
    case,
    reference,
    checks,
    task_values,
    pressure_anchor=None,
    preserve_files=(),
    suggest_paths=False,
):
    """Compare named input values and file scopes against the staged case."""
    if not isinstance(checks, list) or not (
        checks or preserve_files or task_values or pressure_anchor
    ):
        return _error("provide retain, preserve_files or task_values for a focused comparison")

    @cache
    def read_entries(root, file):
        path = (root / file).resolve()
        if os.path.isabs(file) or not path.is_relative_to(root):
            raise ValueError("file must be relative to its case: " + file)
        if not path.is_file() or is_binary(path):
            raise ValueError("missing or binary dictionary: " + file)
        literals = {}
        entries, _, _ = _flat(path.read_text(encoding="utf-8"), file, literals)
        readable = {**literals, **entries}
        if file.startswith("system/") and path.name == "blockMeshDict":
            for key, value in entries.items():
                if re.fullmatch(r"blocks/\d+", key):
                    counts = _HEX_COUNTS.fullmatch(value)
                    if counts:
                        readable[key + "/cells"] = counts[2]
        return readable, entries

    def read_entry(root, file, entry):
        entries = read_entries(root, file)[0]
        value = entries.get(entry)
        if value is None and suggest_paths:
            prefix = entry
            while prefix:
                nearby = [key for key in entries if key == prefix or key.startswith(prefix + "/")]
                if nearby:
                    break
                prefix = prefix.rpartition("/")[0]
            else:
                nearby = list(entries)
            hint = ", ".join(nearby[:5])
            raise ValueError(
                f"literal entry unavailable: {file} {entry}. Available entries: {hint}"
            )
        if value is None or "$" in value or value.startswith("#"):
            raise ValueError(f"literal entry unavailable: {file} {entry}")
        return value

    issues = []
    for check in checks:
        if not isinstance(check, dict) or any(
            not isinstance(check.get(key), str) or not check[key] for key in ("file", "entry")
        ):
            return _error("each retain check requires file and entry strings")
        file, entry = check["file"], check["entry"]
        source = check.get("reference_file", file)
        if not isinstance(source, str) or not source:
            return _error("reference_file must be a nonempty string")
        row = {"file": file, "entry": entry}
        try:
            expected = read_entry(reference, source, entry)
            actual = read_entry(case, file, entry)
        except (OSError, ValueError) as exc:
            issues.append({**row, "unverified": str(exc)})
            continue
        if not _same(expected, actual):
            issues.append(
                {
                    **row,
                    "reference": _compact_field_value(expected),
                    "actual": _compact_field_value(actual),
                }
            )
    for check in task_values:
        file, entry, expected = check["file"], check["entry"], check["value"]
        row = {"file": file, "entry": entry}
        try:
            actual = read_entry(case, file, entry)
            type_entry = _mixed_coefficient_type_entry(entry)
            if type_entry and read_entry(case, file, type_entry) == "zeroGradient":
                issues.append(
                    {
                        **row,
                        "patch_type": "zeroGradient",
                        "inactive": "zeroGradient ignores this mixed-boundary coefficient",
                    }
                )
                continue
        except (OSError, ValueError) as exc:
            issues.append({**row, "unverified": str(exc)})
            continue
        if not _task_value_matches(file, entry, actual, expected):
            issues.append(
                {
                    **row,
                    "expected": _compact_field_value(expected),
                    "actual": _compact_field_value(actual),
                }
            )
    if pressure_anchor is not None:
        from find_dictionary_entries import _patch_owner

        patch = pressure_anchor["patch"]
        algorithm = pressure_anchor["algorithm"]
        file, entry = "system/fvSolution", f"{algorithm}/pRefCell"
        row = {"file": file, "entry": entry, "mesh_patch": patch}
        try:
            owner = _patch_owner(case, patch)
            if owner["status"] != "ok":
                raise ValueError(owner["error"])
            actual = read_entry(case, file, entry)
            expected = owner["pRefCell"]
            if not re.fullmatch(r"[+-]?\d+", actual) or int(actual) != expected:
                issues.append({**row, "expected": expected, "actual": actual})
        except (OSError, ValueError) as exc:
            issues.append({**row, "unverified": str(exc)})
    for file in preserve_files:
        try:
            expected = read_entries(reference, file)[1]
            actual = read_entries(case, file)[1]
        except (OSError, ValueError) as exc:
            issues.append({"file": file, "unverified": str(exc)})
            continue
        authorized = {item["entry"] for item in task_values if item["file"] == file}
        for entry in sorted(expected.keys() | actual.keys()):
            if entry in authorized or _list_parent(file, entry) in authorized:
                continue
            before, after = expected.get(entry), actual.get(entry)
            if (
                entry + "/cells" in authorized
                and re.fullmatch(r"blocks/\d+", entry)
                and file.startswith("system/")
                and Path(file).name == "blockMeshDict"
            ):
                old = _HEX_COUNTS.fullmatch(before or "")
                new = _HEX_COUNTS.fullmatch(after or "")
                if old and new and _same(old[1] + old[3], new[1] + new[3]):
                    continue
            if before is None or after is None or not _same(before, after):
                issues.append(
                    {
                        "file": file,
                        "entry": entry,
                        "unexpected_change": True,
                        "reference": _compact_field_value(before),
                        "actual": _compact_field_value(after),
                    }
                )
    checked = (
        len(checks) + len(task_values) + len(preserve_files) + int(pressure_anchor is not None)
    )
    return {"checks_passed": not issues, "checked": checked, "issues": issues}


def run(arguments):
    if not isinstance(arguments, dict):
        return _error("arguments must be a JSON object")
    raw_case = arguments.get("case", ".")
    raw_reference = arguments.get("reference")
    max_items = arguments.get("max_items", 200)
    if not isinstance(raw_reference, str) or not raw_reference:
        return _error("reference is required")
    if not isinstance(raw_case, str):
        return _error("case must be a path string")
    if not isinstance(max_items, int) or max_items < 1:
        return _error("max_items must be a positive integer")
    case = os.path.abspath(raw_case)
    reference = os.path.abspath(raw_reference)
    if not os.path.isdir(case):
        return _error("case directory not found: " + raw_case)
    if not os.path.isdir(reference):
        return _error("reference directory not found: " + raw_reference)
    if os.path.samefile(case, reference):
        return _error("case and reference are the same directory")
    declared = arguments.get("declared") is True
    if declared:
        if arguments.keys() - {"case", "reference", "declared"}:
            return _error(
                "declared reads all checks from ../.rsi-input-checks.json; pass only case and reference"
            )
        try:
            spec = json.loads((Path(case).resolve().parent / ".rsi-input-checks.json").read_text())
        except (OSError, ValueError) as exc:
            return _error(f"cannot read input declaration: {exc}")
        allowed = {"task_values", "retain", "preserve_files", "pressure_anchor", "reference"}
        if not isinstance(spec, dict) or spec.keys() - allowed:
            return _error("input declaration accepts only " + ", ".join(sorted(allowed)))
        if "reference" in spec and (
            not isinstance(spec["reference"], str)
            or (Path(case) / spec["reference"]).resolve() != Path(reference).resolve()
        ):
            return _error("declared reference differs from the supplied source")
        if "task_values" in spec and not isinstance(spec["task_values"], list):
            return _error("declared task_values must be an inline list")
        arguments = {**spec, "retain": spec.get("retain", [])}
    try:
        task_values = _load_task_values(arguments.get("task_values"))
    except ValueError as exc:
        return _error(str(exc))
    anchor = arguments.get("pressure_anchor")
    if "pressure_anchor" in arguments and (
        not isinstance(anchor, dict)
        or set(anchor) != {"patch", "algorithm"}
        or any(not isinstance(anchor[key], str) or not anchor[key].strip() for key in anchor)
        or anchor["algorithm"] not in {"SIMPLE", "PIMPLE", "PISO"}
    ):
        return _error("pressure_anchor needs a patch and an algorithm (SIMPLE, PIMPLE or PISO)")
    preserve = arguments.get("preserve_files", [])
    if "preserve_files" in arguments and (
        not isinstance(preserve, list)
        or not preserve
        or any(not isinstance(file, str) or not file.strip() for file in preserve)
        or len(preserve) != len(set(preserve))
    ):
        return _error("preserve_files needs a nonempty list of distinct relative filenames")
    if anchor is not None and "retain" not in arguments and not preserve:
        return _error("pressure_anchor requires retain or preserve_files")
    if "retain" in arguments or preserve:
        if "expect" in arguments:
            return _error("retain and preserve_files select a focused comparison; omit expect")
        return _focused_values(
            Path(case).resolve(),
            Path(reference).resolve(),
            arguments.get("retain", []),
            task_values or [],
            anchor,
            preserve,
            suggest_paths=declared,
        )
    try:
        expectation_keys = _load_expectation(arguments.get("expect"))
    except ValueError as exc:
        return _error(str(exc))

    claimed = {(item["file"], item["entry"]): item["value"] for item in task_values or []}
    claimed_files = {rel for rel, _ in claimed}
    named_files = claimed_files | {rel for rel, _ in expectation_keys or ()}
    case_files, case_skipped = _collect(case, named_files)
    ref_files, ref_skipped = _collect(reference, named_files)
    if not ref_files and not ref_skipped:
        return _error("no auditable files found in reference: " + reference)
    if not case_files and not case_skipped:
        return _error("no auditable files found in case: " + case)

    case_inventory = set(case_files) | set(case_skipped)
    ref_inventory = set(ref_files) | set(ref_skipped)
    missing_files = sorted(ref_inventory - case_inventory)
    extra_files = sorted(case_inventory - ref_inventory)
    coverage = {
        "files_compared": 0,
        "unparsed": [],
        "skipped_binary": sorted(set(case_skipped) | set(ref_skipped)),
        "includes_not_expanded": [],
        "macros_not_expanded": [],
    }
    different_opaque = []
    for rel in coverage["skipped_binary"]:
        if rel not in case_inventory or rel not in ref_inventory:
            continue
        try:
            if not _same_opaque_contents(os.path.join(case, rel), os.path.join(reference, rel)):
                different_opaque.append(rel)
        except (OSError, EOFError, zlib.error) as exc:
            coverage["unparsed"].append({"file": rel, "side": "read", "error": str(exc)})
    coverage["differing_binary"] = different_opaque
    changed = []
    actual_values = {}
    control = {"reference": None, "actual": None}
    for rel in sorted(set(case_files) & set(ref_files)):
        try:
            with open(ref_files[rel], "r", encoding="utf-8", errors="replace") as handle:
                ref_text = handle.read()
            with open(case_files[rel], "r", encoding="utf-8", errors="replace") as handle:
                case_text = handle.read()
        except OSError as exc:
            coverage["unparsed"].append({"file": rel, "side": "read", "error": str(exc)})
            continue
        try:
            ref_values, ref_includes, ref_macros = _flat(ref_text, rel)
            literals = {} if rel in claimed_files else None
            case_values, case_includes, case_macros = _flat(case_text, rel, literals)
            if literals:
                for entry in literals.keys() - case_values.keys():
                    actual_values[(rel, entry)] = literals[entry]
        except ValueError as exc:
            coverage["unparsed"].append({"file": rel, "side": "parse", "error": str(exc)})
            continue
        coverage["files_compared"] += 1
        if ref_includes or case_includes:
            coverage["includes_not_expanded"].append(
                {"file": rel, "reference": ref_includes, "case": case_includes}
            )
        if ref_macros or case_macros:
            coverage["macros_not_expanded"].append(
                {"file": rel, "reference": ref_macros, "case": case_macros}
            )
        if rel == "system/controlDict":
            control["reference"] = ref_values
            control["actual"] = case_values
        for entry in sorted(set(ref_values) | set(case_values)):
            actual = case_values.get(entry)
            if entry in case_values:
                actual_values[(rel, entry)] = actual
            expected = ref_values.get(entry)
            if entry not in ref_values:
                changed.append(
                    {
                        "file": rel,
                        "entry": entry,
                        "role": _role(rel, entry),
                        "reference": None,
                        "actual": actual,
                        "change": "added",
                    }
                )
            elif entry not in case_values:
                changed.append(
                    {
                        "file": rel,
                        "entry": entry,
                        "role": _role(rel, entry),
                        "reference": expected,
                        "actual": None,
                        "change": "removed",
                    }
                )
            elif not _same(expected, actual):
                changed.append(
                    {
                        "file": rel,
                        "entry": entry,
                        "role": _role(rel, entry),
                        "reference": expected,
                        "actual": actual,
                        "change": "modified",
                    }
                )

    shown = changed[:max_items]
    time_control = _time_control(control)
    tc_warnings = time_control["warnings"] if time_control else []
    unverified_files = sorted(
        set(different_opaque) | {item["file"] for item in coverage["unparsed"]}
    )
    expectation_coverage = _expectation_coverage(
        changed, missing_files, extra_files, unverified_files, expectation_keys, max_items
    )
    result = {
        "tool": NAME,
        "case": case,
        "reference": reference,
        "changed": shown,
        "changed_omitted": len(changed) - len(shown),
        "missing_files": missing_files,
        "extra_files": extra_files,
        "coverage": coverage,
        "expectation_coverage": expectation_coverage,
        "time_control": time_control,
        "summary": {
            "changed_count": len(changed),
            "missing_count": len(missing_files),
            "extra_count": len(extra_files),
            "unparsed_count": len(coverage["unparsed"]),
            "macro_count": len(coverage["macros_not_expanded"]),
            "time_control_warnings": len(tc_warnings),
            "clean": (
                not changed
                and not missing_files
                and not extra_files
                and not different_opaque
                and not coverage["unparsed"]
            ),
        },
        "notes": [
            "Read-only: no writes, cleanup or repair.",
            "A clean diff only shows the edit scope is as intended; it does not prove physics or results.",
            "Includes are compared as text and not expanded; macro entries such as "
            "$p_rgh; are compared as opaque text and listed in macros_not_expanded.",
            "time_control warnings are derived from the parsed controlDict on both "
            "sides and are not suppressed by task_values; a task may explicitly "
            "require fixed stepping, but derived time-control values are not "
            "task-stated literals.",
            "expectation_coverage compares only file and entry names: a covered "
            "deviation can still hold a wrong value, so a complete result is not a "
            "correctness verdict and uncovered deviations are named without values.",
            "checkMesh, the solver run, requested fields/times and validate remain separate checks.",
        ],
    }

    # A newly generated live field may be absent from the reference.
    for rel in set(extra_files) & named_files & case_files.keys():
        try:
            with open(case_files[rel], encoding="utf-8") as handle:
                literals = {}
                entries, _, _ = _flat(handle.read(), rel, literals)
            actual_values.update({(rel, k): v for k, v in {**literals, **entries}.items()})
        except (OSError, ValueError):
            continue
    inactive = []
    for rel, entry in sorted(set(claimed) | (expectation_keys or set())):
        type_entry = _mixed_coefficient_type_entry(entry)
        if (
            type_entry
            and (rel, entry) in actual_values
            and actual_values.get((rel, type_entry)) == "zeroGradient"
        ):
            inactive.append({"file": rel, "entry": entry, "patch_type": "zeroGradient"})
    if inactive:
        result["inactive_boundary_entries"] = inactive
        result["notes"].append(
            "The listed mixed-condition coefficients are stored literals. "
            "zeroGradient uses the adjacent cell value and does not apply those coefficients."
        )

    if task_values is not None:
        matched = {
            key
            for key, expected in claimed.items()
            if _task_value_matches(*key, actual_values.get(key), expected)
        }
        unclaimed = [
            item
            for item in changed
            if (item["file"], item["entry"]) not in claimed
            and (item["file"], _list_parent(item["file"], item["entry"])) not in matched
        ]
        unmatched = [
            {
                "file": rel,
                "entry": entry,
                "value": expected,
                "actual": actual_values.get((rel, entry)),
            }
            for (rel, entry), expected in claimed.items()
            if (rel, entry) not in matched
        ]
        result["unclaimed_changes"] = unclaimed[:max_items]
        result["unclaimed_omitted"] = max(0, len(unclaimed) - len(unclaimed[:max_items]))
        result["unmatched_task_values"] = unmatched
        result["task_value_summary"] = {
            "claimed": len(claimed),
            "matched": len(matched),
            "unmatched": len(unmatched),
            "unclaimed_count": len(unclaimed),
        }
    else:
        result["unclaimed_changes"] = None
        result["unmatched_task_values"] = None
        result["task_value_summary"] = None

    if not arguments.get("full_values", False):
        # Compare and match the complete values above. Shorten only the tool observation.
        for name in ("changed", "unclaimed_changes", "unmatched_task_values"):
            result[name] = (
                [
                    {
                        k: _compact_field_value(v) if k in ("value", "reference", "actual") else v
                        for k, v in row.items()
                    }
                    for row in result[name]
                ]
                if result[name] is not None
                else None
            )
    return result


TOOL_SPEC = {
    "name": "audit_case_changes",
    "description": (
        "Compare case inputs with a reference by file, entry and physical role. "
        "Covers initial fields, properties, time controls, solver and mesh dictionaries, "
        "individual setFields regions and explicitly named local system files. Reports "
        "changes, missing or extra files, opaque inputs and time-control warnings. "
        "Pass task_values to check intended values and flag unclaimed changes. "
        "Use retain with task_values to check requested and preserved values. "
        "Use preserve_files to flag any dictionary edits outside the requested entries. "
        "Pass expect to see which differences the expectation addresses by name."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "case": {
                "type": "string",
                "description": "Case directory; defaults to the current directory.",
            },
            "reference": {
                "type": "string",
                "description": "Staged case or library reference directory to compare against.",
            },
            "declared": {
                "type": "boolean",
                "description": "Read all focused checks from ../.rsi-input-checks.json beside the case. Pass only case and reference with this mode.",
            },
            "retain": {
                "type": "array",
                "items": {
                    "type": "object",
                    "required": ["file", "entry"],
                    "additionalProperties": False,
                    "properties": {
                        "file": {"type": "string"},
                        "entry": {"type": "string"},
                        "reference_file": {"type": "string"},
                    },
                },
                "description": "Check these preserved literals and any task_values. An empty list selects a focused task_values check. reference_file defaults to file.",
            },
            "preserve_files": {
                "type": "array",
                "minItems": 1,
                "uniqueItems": True,
                "items": {"type": "string", "minLength": 1},
                "description": "Compare supported literal dictionaries with their staged copies. Explicit entries in task_values are the allowed edits.",
            },
            "pressure_anchor": {
                "type": "object",
                "required": ["patch", "algorithm"],
                "additionalProperties": False,
                "properties": {
                    "patch": {"type": "string", "minLength": 1},
                    "algorithm": {"enum": ["SIMPLE", "PIMPLE", "PISO"]},
                },
                "description": "With retain, verify pRefCell against the same generated patch owner chosen by find_dictionary_entries. Use when carrying a former fixed-pressure datum to the mesh.",
            },
            "task_values": {
                "anyOf": [
                    {"type": "string"},
                    {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "required": ["file", "entry", "value"],
                            "properties": {
                                "file": {"type": "string"},
                                "entry": {"type": "string"},
                                "value": {},
                            },
                        },
                    },
                ],
                "description": "Task-authorised entries as a JSON file path, list, or JSON text.",
            },
            "expect": {
                "type": "string",
                "description": "Optional validate_simulation-style expectation JSON "
                "used only to check coverage of deviations and "
                "missing/extra files by file and entry name.",
            },
            "max_items": {
                "type": "integer",
                "description": "Maximum changed entries returned per list (default 200).",
            },
            "full_values": {
                "type": "boolean",
                "description": "Return long nonuniform field lists in full. Comparisons always use every value.",
            },
        },
        "required": ["reference"],
        "additionalProperties": False,
    },
}


TOOL_TESTS = [
    {
        "mode": "call",
        "arguments": {"case": "case", "reference": "ref", "declared": True},
        "fixtures": {
            ".rsi-input-checks.json": '{"preserve_files":["system/blockMeshDict"],"task_values":[{"file":"system/blockMeshDict","entry":"blocks/0/cells","value":"(5 7 3)"}]}',
            "ref/system/blockMeshDict": "blocks (hex (0 1 2 3 4 5 6 7) core (2 7 3) simpleGrading (1 1 1));",
            "case/system/blockMeshDict": "blocks (hex (0 1 2 3 4 5 6 7) core (5 7 3) simpleGrading (1 1 1));",
        },
        "expected_returncode": 0,
        "expected_json_subset": {"checks_passed": True, "checked": 2, "issues": []},
    },
    {
        "mode": "call",
        "arguments": {"case": "case", "reference": "ref", "declared": True},
        "fixtures": {
            ".rsi-input-checks.json": '{"preserve_files":["system/blockMeshDict"],"task_values":[{"file":"system/blockMeshDict","entry":"blocks/0/cells","value":"(5 7 3)"}]}',
            "ref/system/blockMeshDict": "blocks (hex (0 1 2 3 4 5 6 7) (2 7 3) simpleGrading (1 1 1));",
            "case/system/blockMeshDict": "blocks (hex (0 1 2 3 4 5 6 7) (5 7 3) simpleGrading (1 2 1));",
        },
        "expected_returncode": 0,
        "expected_json_subset": {
            "checks_passed": False,
            "issues": [
                {"file": "system/blockMeshDict", "entry": "blocks/0", "unexpected_change": True}
            ],
        },
    },
    {
        "mode": "call",
        "arguments": {
            "case": "case",
            "reference": "ref",
            "retain": [],
            "task_values": [{"file": "0/T", "entry": "internalField", "value": "uniform 310"}],
        },
        "fixtures": {
            "ref/0/T": "internalField uniform 290;",
            "case/0/T": "internalField uniform 308;",
        },
        "expected_returncode": 0,
        "expected_json_subset": {
            "checks_passed": False,
            "checked": 1,
            "issues": [
                {
                    "file": "0/T",
                    "entry": "internalField",
                    "actual": "uniform 308",
                    "expected": "uniform 310",
                }
            ],
        },
    },
    {
        "mode": "call",
        "arguments": {
            "case": "case",
            "reference": "ref",
            "preserve_files": ["0/T"],
            "task_values": [
                {"file": "0/T", "entry": "boundaryField/heater/value", "value": "uniform 360"}
            ],
        },
        "fixtures": {
            "ref/0/T": "internalField uniform 298; boundaryField { heater { type fixedValue; value uniform 301; } }",
            "case/0/T": "internalField uniform 320; boundaryField { heater { type fixedValue; value uniform 360; } }",
        },
        "expected_returncode": 0,
        "expected_json_subset": {
            "checked": 2,
            "checks_passed": False,
            "issues": [
                {
                    "file": "0/T",
                    "entry": "internalField",
                    "unexpected_change": True,
                    "reference": "uniform 298",
                    "actual": "uniform 320",
                },
            ],
        },
    },
    {
        "mode": "call",
        "arguments": {
            "case": "case",
            "reference": "ref",
            "retain": [{"file": "system/blockMeshDict", "entry": "blocks"}],
            "task_values": [
                {"file": "system/setFieldsDict", "entry": "defaultFieldValues/0/T", "value": 315},
            ],
        },
        "fixtures": {
            "ref/system/blockMeshDict": "blocks (hex (0 1 2 3 4 5 6 7) (8 5 1) simpleGrading (1 1 1));",
            "case/system/blockMeshDict": "blocks (hex (0 1 2 3 4 5 6 7) (8 5 1) simpleGrading (1 1 1));",
            "case/system/setFieldsDict": "defaultFieldValues (volScalarFieldValue T 315);",
        },
        "expected_returncode": 0,
        "expected_json_subset": {"checked": 2, "checks_passed": True, "issues": []},
    },
    {
        "mode": "call",
        "arguments": {
            "case": "case",
            "reference": "ref",
            "retain": [{"file": "system/controlDict", "entry": "application"}],
            "pressure_anchor": {"patch": "portEast", "algorithm": "PIMPLE"},
        },
        "fixtures": {
            "ref/system/controlDict": "application pimpleFoam;",
            "case/system/controlDict": "application pimpleFoam;",
            "case/system/fvSolution": "PIMPLE { pRefCell 0; pRefValue 0; }",
            "case/constant/polyMesh/boundary": "FoamFile { format ascii; }\n1 ( portEast { startFace 1; nFaces 2; } )",
            "case/constant/polyMesh/owner": "FoamFile { format ascii; }\n3 ( 8 47 83 )",
        },
        "expected_returncode": 0,
        "expected_json_subset": {
            "checked": 2,
            "checks_passed": False,
            "issues": [
                {
                    "file": "system/fvSolution",
                    "entry": "PIMPLE/pRefCell",
                    "mesh_patch": "portEast",
                    "expected": 83,
                    "actual": "0",
                },
            ],
        },
    },
    {
        "mode": "call",
        "arguments": {
            "case": "case",
            "reference": "ref",
            "retain": [{"file": "0/T", "entry": "boundaryField/panel/type"}],
            "task_values": [
                {"file": "0/T", "entry": "boundaryField/panel/refValue", "value": "uniform 342"},
                {"file": "0/T", "entry": "boundaryField/feed/refValue", "value": "uniform 333"},
            ],
        },
        "fixtures": {
            "ref/0/T": "boundaryField { panel { type zeroGradient; } }",
            "case/0/T": "boundaryField { panel { type zeroGradient; refValue uniform 342; } feed { type mixed; refValue uniform 333; } }",
        },
        "expected_returncode": 0,
        "expected_json_subset": {
            "checked": 3,
            "checks_passed": False,
            "issues": [
                {
                    "file": "0/T",
                    "entry": "boundaryField/panel/refValue",
                    "patch_type": "zeroGradient",
                },
            ],
        },
    },
    {
        "mode": "call",
        "arguments": {
            "case": "case",
            "reference": "ref",
            "task_values": [
                {"file": "0/h", "entry": "internalField", "value": "uniform 0.04"},
            ],
            "retain": [
                {
                    "file": "0/h",
                    "reference_file": "0/h.orig",
                    "entry": "boundaryField/outlet/value",
                },
            ],
        },
        "fixtures": {
            "ref/0/h.orig": "boundaryField { outlet { type fixedValue; value uniform 0.01; } }",
            "case/0/h": "internalField uniform .04; boundaryField { outlet { type fixedValue; value uniform 1e-2; } }",
        },
        "expected_returncode": 0,
        "expected_json_subset": {"checks_passed": True, "checked": 2, "issues": []},
    },
    {
        "mode": "call",
        "arguments": {
            "case": "case",
            "reference": "ref",
            "task_values": [
                {"file": "0/h", "entry": "internalField", "value": "uniform 0.04"},
                {
                    "file": "0/h",
                    "entry": "boundaryField/outlet/inletValue",
                    "value": "uniform 0.02",
                },
            ],
            "retain": [
                {
                    "file": "0/h",
                    "reference_file": "0/h.orig",
                    "entry": "boundaryField/outlet/value",
                },
                {"file": "0/h", "reference_file": "0/h.orig", "entry": "boundaryField/outlet/type"},
            ],
        },
        "fixtures": {
            "ref/0/h.orig": "boundaryField { outlet { type fixedValue; value uniform 0.01; } }",
            "case/0/h": "internalField uniform .05; boundaryField { outlet { value uniform .04; } }",
        },
        "expected_returncode": 0,
        "expected_json_subset": {
            "checks_passed": False,
            "checked": 4,
            "issues": [
                {
                    "file": "0/h",
                    "entry": "boundaryField/outlet/value",
                    "reference": "uniform 0.01",
                    "actual": "uniform .04",
                },
                {
                    "file": "0/h",
                    "entry": "boundaryField/outlet/type",
                    "unverified": "literal entry unavailable: 0/h boundaryField/outlet/type",
                },
                {
                    "file": "0/h",
                    "entry": "internalField",
                    "expected": "uniform 0.04",
                    "actual": "uniform .05",
                },
                {
                    "file": "0/h",
                    "entry": "boundaryField/outlet/inletValue",
                    "unverified": "literal entry unavailable: 0/h boundaryField/outlet/inletValue",
                },
            ],
        },
    },
    {
        "mode": "call",
        "arguments": {"case": "case", "reference": "ref", "expect": "expect.json"},
        "fixtures": {
            "ref/0/p": "boundaryField { a { type zeroGradient; refValue uniform 4; } b { type mixed; refValue uniform 4; } }",
            "case/0/p": "boundaryField { a { type zeroGradient; refValue uniform 4; } b { type mixed; refValue uniform 4; } }",
            "expect.json": '{"dictionary":[{"file":"0/p","entry":"boundaryField/a/refValue","value":"uniform 4"},'
            '{"file":"0/p","entry":"boundaryField/b/refValue","value":"uniform 4"}]}',
        },
        "expected_returncode": 0,
        "expected_json_subset": {
            "changed": [],
            "inactive_boundary_entries": [
                {"file": "0/p", "entry": "boundaryField/a/refValue", "patch_type": "zeroGradient"}
            ],
        },
    },
    {
        "mode": "call",
        "arguments": {"case": "case", "reference": "ref", "expect": "expect.json"},
        "fixtures": {
            "expect.json": json.dumps(
                {
                    "dictionary": [
                        {
                            "file": "0/U",
                            "entry": "boundaryField/top/value",
                            "value": "uniform (3 0 0)",
                        },
                        {"file": "system/forceCoeffs", "entry": "forceCoeffs1/Aref", "value": 0.8},
                    ]
                }
            ),
            "case/system/forceCoeffs": "forceCoeffs1 { Aref 0.80; }",
            "ref/system/forceCoeffs": "forceCoeffs1 { Aref 0.75; }",
            "case/0/U": (
                "internalField uniform (2.9 0 0);\n\n"
                "dimensions [0 1 -1 0 0 0 0];\n\nboundaryField\n{\n"
                "    inlet\n    {\n        type fixedValue;\n"
                "        value uniform (2.9 0 0);\n    }\n\n"
                "    top\n    {\n        type fixedValue;\n"
                "        value uniform (3 0 0);\n    }\n\n"
                "    outlet\n    {\n        type zeroGradient;\n    }\n}\n"
            ),
            "ref/0/U": (
                "internalField uniform (2.9 0 0);\n\n"
                "dimensions [0 1 -1 0 0 0 0];\n\nboundaryField\n{\n"
                "    inlet\n    {\n        type fixedValue;\n"
                "        value uniform (2.9 0 0);\n    }\n\n"
                "    top\n    {\n        type fixedValue;\n"
                "        value uniform (2.9 0 0);\n    }\n\n"
                "    outlet\n    {\n        type zeroGradient;\n    }\n}\n"
            ),
            "case/system/controlDict": "application rhoCentralFoam;\nendTime 10;\n",
            "ref/system/controlDict": "application rhoCentralFoam;\nendTime 10;\n",
            "case/system/fvSolution": ("solvers\n{\n    p_rgh\n    {\n        $p_rgh;\n    }\n}\n"),
            "ref/system/fvSolution": ("solvers\n{\n    p_rgh\n    {\n        $p_rgh;\n    }\n}\n"),
        },
        "expected_returncode": 0,
        "expected_json_subset": {
            "changed": [
                {
                    "file": "0/U",
                    "entry": "boundaryField/top/value",
                    "role": "boundary/top/value",
                    "reference": "uniform (2.9 0 0)",
                    "actual": "uniform (3 0 0)",
                    "change": "modified",
                },
                {
                    "file": "system/forceCoeffs",
                    "entry": "forceCoeffs1/Aref",
                    "reference": "0.75",
                    "actual": "0.80",
                    "change": "modified",
                },
            ],
            "missing_files": [],
            "extra_files": [],
            "coverage": {
                "macros_not_expanded": [
                    {
                        "file": "system/fvSolution",
                        "reference": ["solvers/p_rgh/$p_rgh"],
                        "case": ["solvers/p_rgh/$p_rgh"],
                    }
                ]
            },
            "time_control": {"warnings": []},
            "expectation_coverage": {
                "dictionary_entries": 2,
                "deviations_total": 2,
                "deviations_covered": 2,
                "uncovered_deviations": [],
                "uncovered_omitted": 0,
                "missing_files_unaddressed": [],
                "extra_files_unaddressed": [],
                "coverage_complete": True,
            },
            "summary": {"changed_count": 2, "clean": False},
        },
    },
    {
        "mode": "call",
        "arguments": {
            "case": "case",
            "reference": "ref",
            "task_values": "task.json",
            "expect": "expect.json",
        },
        "fixtures": {
            "expect.json": (
                '{"dictionary": [{"file": "0/U", '
                '"entry": "boundaryField/top/value", '
                '"value": "uniform (3 0 0)"}]}'
            ),
            "ref/constant/transportProperties": "nu 1e-5;\n",
            "case/0/U": (
                "internalField uniform (2.9 0 0);\n\nboundaryField\n{\n"
                "    inlet\n    {\n        type fixedValue;\n"
                "        value uniform (2.9 0 0);\n    }\n\n"
                "    top\n    {\n        type fixedValue;\n"
                "        value uniform (3 0 0);\n    }\n}\n"
            ),
            "ref/0/U": (
                "internalField uniform (2.9 0 0);\n\nboundaryField\n{\n"
                "    inlet\n    {\n        type fixedValue;\n"
                "        value uniform (2.9 0 0);\n    }\n\n"
                "    top\n    {\n        type fixedValue;\n"
                "        value uniform (2.9 0 0);\n    }\n}\n"
            ),
            "case/system/controlDict": (
                "deltaT 0.001;\nwriteControl timeStep;\nwriteInterval 20;\nadjustTimeStep no;\n"
            ),
            "ref/system/controlDict": (
                "deltaT 0.001;\nwriteControl adjustableRunTime;\n"
                "writeInterval 0.02;\nadjustTimeStep yes;\n"
            ),
            "task.json": (
                '{"values": [{"file": "0/U", '
                '"entry": "boundaryField/inlet/value", '
                '"value": "uniform (2.9 0 0)"}, '
                '{"file": "system/controlDict", "entry": "writeControl", '
                '"value": "timeStep"}, '
                '{"file": "system/controlDict", "entry": "writeInterval", '
                '"value": "20"}, '
                '{"file": "system/controlDict", "entry": "adjustTimeStep", '
                '"value": "no"}]}'
            ),
        },
        "expected_returncode": 0,
        "expected_json_subset": {
            "unclaimed_changes": [
                {
                    "file": "0/U",
                    "entry": "boundaryField/top/value",
                    "role": "boundary/top/value",
                    "reference": "uniform (2.9 0 0)",
                    "actual": "uniform (3 0 0)",
                    "change": "modified",
                }
            ],
            "unmatched_task_values": [],
            "task_value_summary": {
                "claimed": 4,
                "matched": 4,
                "unmatched": 0,
                "unclaimed_count": 1,
            },
            "time_control": {
                "warnings": [
                    {
                        "warning": "step_count_conversion",
                        "entry": "writeInterval",
                        "reference": "0.02",
                        "actual": "20",
                        "deltaT": "0.001",
                        "converted_interval": 0.02,
                    },
                    {
                        "warning": "adaptive_step_disabled",
                        "entry": "adjustTimeStep",
                        "reference": "yes",
                        "actual": "no",
                    },
                    {
                        "warning": "write_control_changed",
                        "entry": "writeControl",
                        "reference": "adjustableRunTime",
                        "actual": "timeStep",
                    },
                ]
            },
            "summary": {"clean": False, "time_control_warnings": 3},
            "expectation_coverage": {
                "dictionary_entries": 1,
                "deviations_total": 4,
                "deviations_covered": 1,
                "uncovered_deviations": [
                    {
                        "file": "system/controlDict",
                        "entry": "adjustTimeStep",
                        "role": "time-control",
                        "change": "modified",
                    },
                    {
                        "file": "system/controlDict",
                        "entry": "writeControl",
                        "role": "time-control",
                        "change": "modified",
                    },
                    {
                        "file": "system/controlDict",
                        "entry": "writeInterval",
                        "role": "time-control",
                        "change": "modified",
                    },
                ],
                "uncovered_omitted": 0,
                "missing_files_unaddressed": ["constant/transportProperties"],
                "extra_files_unaddressed": [],
                "coverage_complete": False,
            },
        },
    },
    {
        "mode": "call",
        "arguments": {
            "case": "case",
            "reference": "ref",
            "task_values": (
                '[{"file":"system/setFieldsDict","entry":"defaultFieldValues/0/h","value":0.0098},'
                '{"file":"system/setFieldsDict","entry":"defaultFieldValues",'
                '"value":"(volScalarFieldValue h 0.0098)"}]'
            ),
        },
        "fixtures": {
            "case/system/setFieldsDict": (
                "defaultFieldValues\n(\n    volScalarFieldValue h 0.0098\n);\n\n"
                "regions\n(\n    boxToCell\n    {\n"
                "        box (0.40 0.45 0) (0.55 0.55 0.1);\n"
                "        fieldValues\n        (\n"
                "            volScalarFieldValue h 0.009\n        );\n    }\n);\n"
            ),
            "ref/system/setFieldsDict": (
                "defaultFieldValues\n(\n    volScalarFieldValue h 0.01\n);\n\n"
                "regions\n(\n    boxToCell\n    {\n"
                "        box (0.45 0.45 0) (0.55 0.55 0.1);\n"
                "        fieldValues\n        (\n"
                "            volScalarFieldValue h 0.009\n        );\n    }\n);\n"
            ),
            "case/system/fvSchemes": "divSchemes { div(phi,Y) Gauss multivariateSelection { Y linear; }; div(phi,U) Gauss linear; div(phi,k) Gauss upwind; }",
            "ref/system/fvSchemes": "divSchemes { div(phi,Y) Gauss multivariateSelection { Y linear; }; div(phi,U) Gauss upwind; div(phi,k) Gauss upwind; }",
            "case/system/blockMeshDict": (
                "vertices ( (0 0 0) (1 0 0) (1 1 0) (0 1 0) );\n"
                "blocks ( hex (0 1 2 3) (20 20 1) simpleGrading (1 1 1) );\n"
            ),
            "ref/system/blockMeshDict": (
                "vertices ( (0 0 0) (1 0 0) (1 1 0) (0 1 0) );\n"
                "blocks ( hex (0 1 2 3) (10 10 1) simpleGrading (1 1 1) );\n"
            ),
        },
        "expected_returncode": 0,
        "expected_json_subset": {
            "changed": [
                {
                    "file": "system/blockMeshDict",
                    "entry": "blocks/0",
                    "role": "mesh/resolution",
                    "reference": "hex (0 1 2 3) (10 10 1) simpleGrading (1 1 1)",
                    "actual": "hex (0 1 2 3) (20 20 1) simpleGrading (1 1 1)",
                    "change": "modified",
                },
                {
                    "file": "system/fvSchemes",
                    "entry": "divSchemes/div(phi,U)",
                    "reference": "Gauss upwind",
                    "actual": "Gauss linear",
                },
                {
                    "file": "system/setFieldsDict",
                    "entry": "defaultFieldValues/0/h",
                    "role": "initialization/default",
                    "reference": "volScalarFieldValue h 0.01",
                    "actual": "volScalarFieldValue h 0.0098",
                    "change": "modified",
                },
                {
                    "file": "system/setFieldsDict",
                    "entry": "regions/0/selection",
                    "role": "initialization/region",
                    "change": "modified",
                },
            ],
            "task_value_summary": {"claimed": 2, "matched": 2, "unmatched": 0},
            "summary": {"changed_count": 4, "clean": False},
        },
    },
    {
        "mode": "call",
        "arguments": {"case": "case", "reference": "missing"},
        "fixtures": {"case/0/U": "internalField uniform 0;\n"},
        "expected_returncode": 1,
        "expected_json_subset": {
            "status": "failed",
            "error": "reference directory not found: missing",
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
