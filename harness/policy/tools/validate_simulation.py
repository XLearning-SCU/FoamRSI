#!/usr/bin/env python3
"""Run the fixed case validator once and return a compact decision summary.

Usage (JSON argument):
  {"case": ".", "expect": "requirements.json", "mesh_only": false,
   "max_failed": 20}

The expectation file is pre-checked first (top-level keys, six-number bounds in
xmin,xmax,ymin,ymax,zmin,zmax order, dictionary item shape, initial-field
shape with region boxes in [xmin,ymin,zmin,xmax,ymax,zmax] min-corner-first
order, atol range); a malformed file is reported without invoking the CLI.
Otherwise `python -m rsi.case_cli validate` runs once, its full JSON is written
to <case>/log.rsi_validate.json, and this tool returns checks_passed, the CLI
exit code, a bounded runtime block and up to max_failed failed check names with a one-line
classification/evidence.  Dictionary failures are classified as literal_format,
missing_entry or value_mismatch.  Case inputs are unchanged. The validator writes its checkMesh log and this tool saves the report.
"""

import json
import math
import os
import re
import subprocess
import sys
from decimal import Decimal

NAME = "validate_simulation"
LOG_NAME = "log.rsi_validate.json"
ALLOWED_KEYS = {"times", "fields", "bounds", "dictionary", "initial", "atol"}


def _error(message, **extra):
    result = {"tool": NAME, "error": message, "status": "failed"}
    result.update(extra)
    return result


def _finite_number(value):
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
    )


def _precheck(spec):
    """Return human-readable shape errors; never judge physical correctness."""
    errors = []
    if not isinstance(spec, dict):
        return ["expectation must be a JSON object"]
    unknown = sorted(set(spec) - ALLOWED_KEYS)
    for key in unknown:
        errors.append("unknown requirement key: " + key)
    times = spec.get("times", [])
    if not isinstance(times, list):
        errors.append("times must be a list")
    else:
        for index, item in enumerate(times):
            if item == "latest" or _finite_number(item):
                continue
            if isinstance(item, str) and _NUMBER.fullmatch(item) and math.isfinite(float(item)):
                continue
            errors.append("times[%d] must be a finite time or 'latest'" % index)
    fields = spec.get("fields", [])
    if not isinstance(fields, list) or any(not isinstance(f, str) for f in fields):
        errors.append("fields must be a list of names")
    if "bounds" in spec:
        bounds = spec["bounds"]
        if (
            not isinstance(bounds, list)
            or len(bounds) != 6
            or any(not _finite_number(v) for v in bounds)
        ):
            errors.append("bounds must be six numbers in order xmin,xmax,ymin,ymax,zmin,zmax")
        elif bounds[0] > bounds[1] or bounds[2] > bounds[3] or bounds[4] > bounds[5]:
            errors.append("bounds are inverted; order must be xmin,xmax,ymin,ymax,zmin,zmax")
    if "dictionary" in spec:
        dictionary = spec["dictionary"]
        if not isinstance(dictionary, list):
            errors.append("dictionary must be a list")
        else:
            for index, item in enumerate(dictionary):
                if not isinstance(item, dict):
                    errors.append("dictionary[%d] must be an object" % index)
                    continue
                for key in ("file", "entry", "value"):
                    if key not in item:
                        errors.append("dictionary[%d] missing %s" % (index, key))
                for key in ("file", "entry"):
                    if key in item and not isinstance(item[key], str):
                        errors.append("dictionary[%d].%s must be a string" % (index, key))
    if "initial" in spec:
        initial = spec["initial"]
        if not isinstance(initial, dict):
            errors.append("initial must be an object of field rules")
        else:
            for name, rule in initial.items():
                if not isinstance(rule, dict):
                    errors.append("initial/%s must be an object" % name)
                    continue
                if "uniform" not in rule and "default" not in rule:
                    errors.append("initial/%s needs uniform or default" % name)
                unknown = sorted(set(rule) - {"uniform", "default", "regions"})
                if unknown:
                    errors.append("initial/%s unknown keys: %s" % (name, ", ".join(unknown)))
                regions = rule.get("regions", [])
                if not isinstance(regions, list):
                    errors.append("initial/%s regions must be an array" % name)
                    continue
                if "uniform" in rule and ("default" in rule or regions):
                    errors.append("initial/%s: use uniform alone, or default with regions" % name)
                for index, region in enumerate(regions):
                    if not isinstance(region, dict):
                        errors.append("initial/%s region[%d] must be an object" % (name, index))
                        continue
                    box = region.get("box")
                    if (
                        not isinstance(box, list)
                        or len(box) != 6
                        or any(not _finite_number(v) for v in box)
                    ):
                        errors.append(
                            "initial/%s region[%d] box must be six "
                            "numbers in [xmin,ymin,zmin,xmax,ymax,zmax] "
                            "min-corner-first order" % (name, index)
                        )
                    elif any(box[i] > box[i + 3] for i in range(3)):
                        errors.append(
                            "initial/%s region[%d] box is inverted; "
                            "order must be "
                            "[xmin,ymin,zmin,xmax,ymax,zmax]" % (name, index)
                        )
                    if "value" not in region:
                        errors.append("initial/%s region[%d] missing value" % (name, index))
    if "atol" in spec:
        atol = spec["atol"]
        if not _finite_number(atol) or not 0 <= float(atol) <= 1e-3:
            errors.append("atol must be a finite number between 0 and 1e-3")
    return errors


_NUMBER = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")


def _literal_tokens(value):
    """Compare plain Foam tokens for diagnostics, preserving list structure."""
    if not isinstance(value, (int, float, str)) or isinstance(value, bool):
        return None
    text = str(value)
    if any(c in text for c in ('"', "'", "$", "#", "/", ";", "{", "}")):
        return None
    return [
        Decimal(t) if _NUMBER.fullmatch(t) else t
        for t in re.findall(r"[()\[\]]|[^()\[\]\s]+", text)
    ]


def _classify(check):
    name = str(check.get("check", ""))
    if name == "mesh_quality":
        return "mesh"
    if name == "runtime":
        return "runtime"
    if name == "bounds":
        return "bounds"
    if name.startswith("initial/"):
        return "initial_field"
    if name.startswith("fields_at_"):
        return "field"
    if ":" in name:
        return "dictionary"
    return "other"


def _evidence(check):
    kind = _classify(check)
    if kind == "dictionary":
        if "actual" not in check and "expected" not in check:
            return "no actual value returned"
        return "actual=%r expected=%r" % (check.get("actual"), check.get("expected"))
    if "error" in check:
        text = str(check["error"])
    elif "actual" in check:
        text = "actual=%r" % (check.get("actual"),)
    elif "evidence" in check:
        text = json.dumps(check["evidence"], sort_keys=True)
    elif "log" in check:
        text = "log=" + str(check["log"])
    else:
        text = ""
    text = " ".join(text.split())
    return text[:200] + ("..." if len(text) > 200 else "")


def _dictionary_class(check):
    actual = check.get("actual")
    expected = check.get("expected")
    if actual is None:
        return "missing_entry"
    tokens = _literal_tokens(actual)
    if tokens is not None and tokens == _literal_tokens(expected):
        return "literal_format"
    return "value_mismatch"


def _compact_runtime(runtime):
    if not isinstance(runtime, dict):
        return runtime
    out = {}
    for key, value in runtime.items():
        if isinstance(value, str):
            out[key] = value[:300] + ("..." if len(value) > 300 else "")
        elif isinstance(value, (dict, list)):
            text = json.dumps(value, sort_keys=True, default=str)
            if len(text) <= 200:
                out[key] = value
            else:
                out[key] = {"omitted": len(value), "preview": text[:200]}
        else:
            out[key] = value
    return out


def _reader_error(stderr):
    # canonical_fields builds a temporary view named rsi33-fields-*/<time>/<field>.
    # VTK can reject a directive in one field and expose no arrays for that time.
    for line in stderr.splitlines():
        match = re.search(
            r"Error reading line (\d+) of \S*?/rsi33-fields-[^/\s]+/([^/\s]+)/([^:\n]+): (.+)", line
        )
        if match:
            line_no, time_name, field_file, detail = match.groups()
            return {
                "time": time_name,
                "file": time_name + "/" + field_file,
                "line": int(line_no),
                "detail": detail[:300],
            }
    return None


def _review_items(payload, spec, mesh_only):
    """Flag gaps visible in this report without changing the fixed verdict."""
    if not payload.get("checks_passed"):
        return []
    review = []
    runtime = payload.get("runtime") or {}
    if runtime.get("steady_converged") and runtime.get("target_time_reached") is False:
        review.append(
            "Steady convergence at saved time %s precedes endTime %s. "
            "Check whether the request requires later writes or only convergence."
            % (runtime.get("latest_time"), runtime.get("end_time"))
        )
    spec = spec or {}
    if not any(spec.get(key) for key in ("bounds", "dictionary", "initial")):
        review.append(
            "Compare the requested geometry and patches with the generated mesh."
            if mesh_only
            else "This report checks no requested geometry, dictionary values or initial "
            "distribution. Reuse direct input and field evidence for the applicable requirements."
        )
    # A literal coefficient is meaningful only if the boundary condition reads it.
    actual = {
        c.get("check"): c.get("actual")
        for c in payload.get("checks", [])
        if c.get("passed") and "actual" in c
    }
    for key in actual:
        match = re.fullmatch(
            r"(.+:boundaryField/[^/]+)/(refValue|refGradient|valueFraction)", key or ""
        )
        if not match:
            continue
        patch = match.group(1)
        kind = actual.get(patch + "/type")
        if kind is None:
            item = (
                patch
                + ": verify the active patch type before using the mixed coefficient as evidence."
            )
        elif kind == "zeroGradient":
            item = patch + ": zeroGradient ignores the checked mixed coefficient."
        else:
            continue
        if item not in review:
            review.append(item)
    return review


def run(arguments):
    if not isinstance(arguments, dict):
        return _error("arguments must be a JSON object")
    raw_case = arguments.get("case", ".")
    expect = arguments.get("expect")
    mesh_only = bool(arguments.get("mesh_only", False))
    max_failed = arguments.get("max_failed", 20)
    if not isinstance(raw_case, str):
        return _error("case must be a path string")
    if expect is not None and not isinstance(expect, str):
        return _error("expect must be a JSON file path")
    if not isinstance(max_failed, int) or max_failed < 1:
        return _error("max_failed must be a positive integer")
    case_abs = os.path.abspath(raw_case)
    if not os.path.isdir(case_abs):
        return _error("case directory not found: " + raw_case)

    spec = None
    if expect is not None:
        expect_abs = os.path.abspath(expect)
        if not os.path.isfile(expect_abs):
            return _error("expectation file not found: " + expect)
        try:
            with open(expect_abs, "r", encoding="utf-8") as handle:
                spec = json.load(handle)
        except (OSError, ValueError) as exc:
            return _error("cannot read expectation file: %s" % exc)
        errors = _precheck(spec)
        if errors:
            return {
                "tool": NAME,
                "case": case_abs,
                "expect": expect_abs,
                "status": "failed",
                "error": "expectation precheck failed",
                "precheck_errors": errors,
                "checks_passed": False,
                "validate_invoked": False,
                "exit_code": None,
                "notes": [
                    "The malformed expectation was not passed to the validator.",
                    "No case file was read or written by the precheck.",
                ],
            }
    else:
        expect_abs = None

    command = [sys.executable, "-m", "rsi.case_cli", "validate", case_abs]
    if expect_abs is not None:
        command += ["--expect", expect_abs]
    if mesh_only:
        command.append("--mesh-only")
    try:
        process = subprocess.run(command, capture_output=True, text=True, timeout=900)
    except subprocess.TimeoutExpired:
        return _error(
            "validate timed out after 900s",
            checks_passed=False,
            validate_invoked=True,
            exit_code=None,
        )
    except OSError as exc:
        return _error(
            "cannot run validate: %s" % exc,
            checks_passed=False,
            validate_invoked=False,
            exit_code=None,
        )

    log_rel = LOG_NAME
    log_path = os.path.join(case_abs, LOG_NAME)
    payload = None
    try:
        payload = json.loads(process.stdout)
    except ValueError:
        payload = None
    reader_error = (
        _reader_error(process.stderr)
        if isinstance(payload, dict) and payload.get("error")
        else None
    )
    if reader_error:
        payload["reader_error"] = reader_error
    try:
        with open(log_path, "w", encoding="utf-8") as handle:
            if isinstance(payload, dict):
                json.dump(payload, handle, indent=2, sort_keys=True)
            else:
                json.dump(
                    {
                        "exit_code": process.returncode,
                        "stdout": process.stdout,
                        "stderr": process.stderr,
                    },
                    handle,
                    indent=2,
                    sort_keys=True,
                )
    except OSError as exc:
        return _error(
            "validate output could not be saved: %s" % exc,
            checks_passed=False,
            validate_invoked=True,
            exit_code=process.returncode,
        )

    if not isinstance(payload, dict):
        detail = (process.stderr or process.stdout or "").strip()
        return _error(
            "validate produced no JSON: " + detail[:300],
            checks_passed=False,
            validate_invoked=True,
            exit_code=process.returncode,
            log=log_rel,
        )

    checks = payload.get("checks")
    if not isinstance(checks, list):
        checks = []
    failed = []
    for check in checks:
        if not isinstance(check, dict) or check.get("passed"):
            continue
        kind = _classify(check)
        item = {
            "check": str(check.get("check", "")),
            "classification": (_dictionary_class(check) if kind == "dictionary" else kind),
        }
        evidence = _evidence(check)
        if evidence:
            item["evidence"] = evidence
        failed.append(item)
    shown = failed[:max_failed]
    checks_passed = bool(payload.get("checks_passed"))
    result = {
        "tool": NAME,
        "case": case_abs,
        "expect": expect_abs,
        "mesh_only": mesh_only,
        "checks_passed": checks_passed,
        "validate_invoked": True,
        "exit_code": process.returncode,
        "log": log_rel,
        "runtime": _compact_runtime(payload.get("runtime")),
        "check_count": len(checks),
        "passed_checks": len(checks) - len(failed),
        "failed_check_names": [item["check"] for item in shown],
        "failed_checks": shown,
        "failed_omitted": len(failed) - len(shown),
        "review_items": _review_items(payload, spec, mesh_only),
        "notes": ["Full report: " + log_rel + ". Use checks_passed for the validator verdict."],
    }
    if payload.get("error"):
        result["cli_error"] = str(payload["error"])[:300]
        result["cli_message"] = str(payload.get("message") or payload["error"])[:500]
    if reader_error:
        result["reader_error"] = reader_error
        result["review_items"].append(
            "Inspect this input using foamDictionary and check the "
            "solver-written fields at their requested times. Preserve "
            "the completed run while diagnosing the reader."
        )
    return result


TOOL_SPEC = {
    "name": "validate_simulation",
    "description": "Run the fixed mesh, runtime and task expectation checks. Returns checks_passed, failed checks and targeted review_items. Full evidence: log.rsi_validate.json.",
    "parameters": {
        "type": "object",
        "properties": {
            "case": {
                "type": "string",
                "description": "Case directory; defaults to the current directory.",
            },
            "expect": {
                "type": "string",
                "description": "Task-authored expectation JSON path (optional).",
            },
            "mesh_only": {
                "type": "boolean",
                "description": "Check the mesh without requiring runtime evidence.",
            },
            "max_failed": {
                "type": "integer",
                "description": "Maximum failed checks returned (default 20); "
                "the omitted count is reported.",
            },
        },
        "additionalProperties": False,
    },
}


TOOL_TESTS = [
    {
        "mode": "call",
        "arguments": {"case": "case", "expect": "expect.json"},
        "fixtures": {
            "case/system/controlDict": "application icoFoam;\n",
            "expect.json": '{"times":["1e-2"],"initial":{"T":{"uniform":1,"default":0}}}',
        },
        "expected_returncode": 1,
        "expected_json_subset": {
            "validate_invoked": False,
            "checks_passed": False,
            "precheck_errors": ["initial/T: use uniform alone, or default with regions"],
        },
    },
    {
        "mode": "call",
        "arguments": {"case": "case", "mesh_only": True},
        "fixtures": {
            "case/system/controlDict": "application icoFoam;\nendTime 1;\n",
            "case/0/p": "internalField uniform 0;\n",
        },
        "expected_returncode": 0,
        "expected_json_subset": {
            "checks_passed": False,
            "validate_invoked": True,
            "exit_code": 1,
            "log": "log.rsi_validate.json",
            "failed_check_names": ["mesh_quality"],
            "failed_checks": [{"check": "mesh_quality", "classification": "mesh"}],
        },
    },
    {
        "mode": "call",
        "arguments": {"case": "case", "expect": "expect.json"},
        "fixtures": {
            "case/system/controlDict": "application icoFoam;\nendTime 1;\n",
            "expect.json": (
                '{"initial": {"h": {"default": 0.0305, "regions": ['
                '{"box": [0.45, 0.45, 0.0, 0.55, 0.55, 0.1], '
                '"value": 0.009}]}}}'
            ),
        },
        "expected_returncode": 0,
        "expected_json_subset": {
            "validate_invoked": True,
            "checks_passed": False,
            "exit_code": 1,
            "log": "log.rsi_validate.json",
        },
    },
    {
        "mode": "call",
        "arguments": {"case": "case", "expect": "expect.json"},
        "fixtures": {
            "case/system/controlDict": "application icoFoam;\nendTime 1;\n",
            "expect.json": (
                '{"bounds": [0, 1, 0, 1, 0], '
                '"dictionary": [{"file": "system/controlDict", '
                '"entry": "endTime"}]}'
            ),
        },
        "expected_returncode": 1,
        "expected_json_subset": {
            "status": "failed",
            "error": "expectation precheck failed",
            "checks_passed": False,
            "validate_invoked": False,
            "exit_code": None,
            "precheck_errors": [
                "bounds must be six numbers in order xmin,xmax,ymin,ymax,zmin,zmax",
                "dictionary[0] missing value",
            ],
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
