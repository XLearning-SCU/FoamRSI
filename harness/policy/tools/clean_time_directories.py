#!/usr/bin/env python3
"""Remove only numbered time directories from an OpenFOAM case, safely.

Usage (JSON argument):
  {"case": ".", "times": ["0.5", "1", "1e-3"], "logs": ["log.icoFoam"], "dry_run": true}

The selection is limited to top-level positive decimal times, including scientific notation.  ``0``, ``constant``, ``system``, ``postProcessing``,
``constant/polyMesh`` and any path containing a separator are refused with a
reason and nothing is deleted.  Logs are deleted only when named explicitly and
only for top-level ``log*`` regular files.  ``dry_run`` defaults to true, so the
listing can be confirmed before deletion.  This replaces ``rm -rf [0-9]*``,
which also removes ``0/`` and destroys the initial-condition templates.
"""

import json
import math
import os
import re
import shutil
import sys
import tempfile

NAME = "clean_time_directories"
TIME_RE = re.compile(r"[0-9]+(?:\.[0-9]*)?(?:[eE][+-]?[0-9]+)?")
PROTECTED = ("0", "constant", "system", "postProcessing")
LOG_RE = re.compile(r"^log")


def _error(message):
    return {"tool": NAME, "error": message, "status": "failed"}


def _top_entries(case):
    try:
        return sorted(os.listdir(case))
    except OSError as exc:
        raise ValueError("cannot list case directory: %s" % exc)


def _string_list(value, key):
    if value is None:
        return None
    if not isinstance(value, list) or any(not isinstance(v, str) for v in value):
        raise ValueError("%s must be a list of strings" % key)
    return value


def _positive_time(name):
    if not TIME_RE.fullmatch(name):
        return False
    value = float(name)
    return math.isfinite(value) and value > 0


def _check_time_name(name):
    if name in PROTECTED or "/" in name or "\\" in name:
        raise ValueError("refusing to delete protected path: %s" % name)
    if name in ("", ".", "..") or name.startswith("."):
        raise ValueError("refusing to delete non-time path: %s" % name)
    if not _positive_time(name):
        raise ValueError("not a time directory name: %s" % name)


def _ended_solver_logs(case, entries):
    ended = []
    for name in entries:
        if not re.fullmatch(r"log\.(?:[A-Za-z0-9_]*Foam|foamRun|foamMultiRun)", name):
            continue
        path = os.path.join(case, name)
        if not os.path.isfile(path):
            continue
        with open(path, "rb") as handle:
            handle.seek(max(0, os.fstat(handle.fileno()).st_size - 4096))
            if re.search(rb"(?:^|\n)End\s*(?:Finalising parallel run\s*)?$", handle.read()):
                ended.append(name)
    return ended


def run(arguments):
    if not isinstance(arguments, dict):
        return _error("arguments must be a JSON object")
    raw_case = arguments.get("case", ".")
    dry_run = arguments.get("dry_run", True)
    if not isinstance(raw_case, str):
        return _error("case must be a path string")
    if not isinstance(dry_run, bool):
        return _error("dry_run must be a boolean")
    case = os.path.abspath(raw_case)
    if not os.path.isdir(case):
        return _error("case directory not found: " + raw_case)
    try:
        times = _string_list(arguments.get("times"), "times")
        logs = _string_list(arguments.get("logs"), "logs")
    except ValueError as exc:
        return _error(str(exc))

    try:
        entries = _top_entries(case)
    except ValueError as exc:
        return _error(str(exc))
    time_dirs = [
        name
        for name in entries
        if _positive_time(name)
        and os.path.isdir(os.path.join(case, name))
        and not os.path.islink(os.path.join(case, name))
    ]

    if times is None:
        selection = list(time_dirs)
    else:
        selection = []
        for name in times:
            try:
                _check_time_name(name)
            except ValueError as exc:
                return _error(str(exc))
            path = os.path.join(case, name)
            if os.path.islink(path) or not os.path.isdir(path):
                return _error("not an existing time directory: " + name)
            if name not in selection:
                selection.append(name)
        selection.sort()

    if logs is not None:
        for name in logs:
            if not isinstance(name, str) or name in ("", ".", "..") or "/" in name:
                return _error("refusing to delete non-log path: %r" % (name,))
            if not LOG_RE.match(name):
                return _error("not a log file name: " + name)
            path = os.path.join(case, name)
            if not os.path.isfile(path):
                return _error("not an existing top-level log file: " + name)
        logs = sorted(set(logs))
    else:
        logs = []

    trial_copy = arguments.get("trial_copy", False)
    if not isinstance(trial_copy, bool):
        return _error("trial_copy must be a boolean")
    if not dry_run and "trial_copy" not in arguments and time_dirs and (selection or logs):
        ended = _ended_solver_logs(case, entries)
        if ended and (selection or set(logs).intersection(ended)):
            return _error(
                "Completed solver output is present. Use trial_copy=true to "
                "prepare a separate rerun, or explicitly set trial_copy=false "
                "for intentional in-place deletion."
            )
    if trial_copy:
        # Keep the original run usable throughout copying, solving and validation.
        # A sibling directory also keeps trial outputs out of the deliverable.
        case = os.path.realpath(case)
        omitted = set(selection + logs)
        result = {
            "tool": NAME,
            "source_case": case,
            "dry_run": dry_run,
            "selected_times": selection,
            "selected_logs": logs,
            "removed": [],
        }
        if dry_run:
            return result
        trial = tempfile.mkdtemp(prefix="foam-trial-", dir=os.path.dirname(case))
        try:
            shutil.copytree(
                case,
                trial,
                dirs_exist_ok=True,
                ignore=lambda folder, names: omitted if folder == case else (),
            )
        except (OSError, shutil.Error):
            shutil.rmtree(trial)
            raise
        result["trial_case"] = trial
        return result

    removed = []
    failures = []
    if not dry_run:
        for name in selection:
            path = os.path.join(case, name)
            try:
                shutil.rmtree(path)
            except OSError as exc:
                failures.append({"path": name, "error": str(exc)})
                continue
            removed.append(name)
        for name in logs:
            path = os.path.join(case, name)
            try:
                os.remove(path)
            except OSError as exc:
                failures.append({"path": name, "error": str(exc)})
                continue
            removed.append(name)

    remaining = _top_entries(case)
    verified = [name for name in removed if not os.path.exists(os.path.join(case, name))]
    retained = [name for name in remaining if name not in removed]
    limited = retained[:100]
    result = {
        "tool": NAME,
        "case": case,
        "dry_run": dry_run,
        "selected_times": selection,
        "selected_logs": logs,
        "removed": removed,
        "verified_removed": verified,
        "retained": limited,
        "retained_omitted": len(retained) - len(limited),
        "failures": failures,
        "notes": [
            "Only top-level numbered time directories and explicitly named log* files "
            "are eligible; 0/, constant/, system/ and postProcessing/ are never selected.",
            "dry_run defaults to true: confirm the listing, then call again to delete.",
            "Deleting time directories does not rebuild the mesh, re-run setFields or "
            "restore overwritten 0/ templates; check those separately before a rerun.",
        ],
    }
    if failures:
        result["status"] = "failed"
        result["error"] = "some deletions failed: %d" % len(failures)
        return result
    return result


TOOL_SPEC = {
    "name": "clean_time_directories",
    "description": "Preview or clean selected saved times and named logs. For a completed run set trial_copy=true to create a clean sibling and retain the source. Returns trial_case on commit.",
    "parameters": {
        "type": "object",
        "properties": {
            "case": {
                "type": "string",
                "description": "Case directory; defaults to the current directory.",
            },
            "times": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Optional explicit time-directory names to remove; "
                "defaults to positive time directories, including scientific notation.",
            },
            "logs": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Optional explicit top-level log* file names to remove.",
            },
            "trial_copy": {
                "type": "boolean",
                "description": "Copy the case into a fresh sibling, omitting the selected times and logs. Run the trial there.",
            },
            "dry_run": {
                "type": "boolean",
                "description": "List the selection without deleting (default true).",
            },
        },
        "additionalProperties": False,
    },
}


TOOL_TESTS = [
    {
        "mode": "call",
        "arguments": {"case": "case", "times": [], "logs": ["log.buoyantFoam"], "dry_run": False},
        "fixtures": {
            "case/0/T": "initial",
            "case/1000/T": "saved",
            "case/log.buoyantFoam": "Time = 1000s\nEnd\n",
        },
        "expected_returncode": 1,
        "expected_json_subset": {"status": "failed", "tool": "clean_time_directories"},
    },
    {
        "mode": "call",
        "arguments": {
            "case": "case",
            "logs": ["log.buoyantFoam"],
            "trial_copy": True,
            "dry_run": False,
        },
        "fixtures": {"case/0/T": "initial", "case/1000/T": "saved", "case/log.buoyantFoam": "End"},
        "expected_returncode": 0,
        "expected_json_subset": {
            "removed": [],
            "selected_times": ["1000"],
            "selected_logs": ["log.buoyantFoam"],
        },
    },
    {
        "mode": "call",
        "arguments": {"case": "case", "logs": ["log.run"], "dry_run": False},
        "fixtures": {
            "case/0/U": "internalField uniform (0 0 0);\n",
            "case/0.0/U": "initial alias",
            "case/0e-3/U": "initial alias",
            "case/1e-3/U": "saved time",
            "case/0.5/U": "internalField uniform (0 0 0);\n",
            "case/1/U": "internalField uniform (0 0 0);\n",
            "case/constant/polyMesh/points": "0\n(\n)\n",
            "case/system/controlDict": "application icoFoam;\n",
            "case/log.run": "End\n",
        },
        "expected_returncode": 0,
        "expected_json_subset": {
            "dry_run": False,
            "selected_times": ["0.5", "1", "1e-3"],
            "selected_logs": ["log.run"],
            "removed": ["0.5", "1", "1e-3", "log.run"],
            "verified_removed": ["0.5", "1", "1e-3", "log.run"],
            "retained": ["0", "0.0", "0e-3", "constant", "system"],
            "failures": [],
        },
    },
    {
        "mode": "call",
        "arguments": {"case": "case", "times": ["0"], "dry_run": False},
        "fixtures": {
            "case/0/U": "internalField uniform (0 0 0);\n",
            "case/1/U": "internalField uniform (0 0 0);\n",
        },
        "expected_returncode": 1,
        "expected_json_subset": {
            "status": "failed",
            "error": "refusing to delete protected path: 0",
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
