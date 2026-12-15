#!/usr/bin/env python3
"""Summarize one OpenFOAM solver log without polling or tailing.

Usage (JSON argument):
  {"case": ".", "log": "log.solver", "app": "rhoSimpleFoam",
   "end_time": 0.5, "write_interval": 0.05}

Reports the application, solver availability, log path/size/mtime, whether the
process is still running, the last 'Time =' value, the number of time lines,
the last deltaT, the maximum Courant number, the termination marker, numeric
time directories and any requested write times that are missing.  It also flags
a log older than the case's configuration inputs (a stale log from a skipped
run).  Read-only: never kills, cleans or restarts.
"""

import json
import math
import os
import re
import shutil
import sys
import time
from decimal import Decimal

NAME = "check_solver_status"
TIME_RE = re.compile(r"^Time = ([-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)s?\s*$")
DELTAT_RE = re.compile(r"^deltaT = ([-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)\s*$")
COURANT_RE = re.compile(r"Courant Number mean:\s*([-+0-9.eE]+)\s+max:\s*([-+0-9.eE]+)")
CONVERGED_RE = re.compile(r"^(SIMPLE solution converged in .+)$")
FLOW_TOTAL_RE = re.compile(
    r"^(Specified mass inflow|Specified mass outflow|Adjustable mass outflow)\s*:\s*(\S+)$"
)
FATAL_MARKERS = (
    "FOAM FATAL ERROR",
    "FOAM FATAL IO ERROR",
    "FOAM FATAL",
    "Floating point exception",
    "Segmentation fault",
    "Segmentation violation",
)


def _error(message):
    return {"tool": NAME, "error": message, "status": "failed"}


def _float(text):
    try:
        value = float(text)
        return value if math.isfinite(value) else None
    except (TypeError, ValueError, OverflowError):
        return None


def _process_matches(app, case):
    if not app:
        return None
    if not os.path.isdir("/proc"):
        return None
    target = os.path.basename(app)
    for name in os.listdir("/proc"):
        if not name.isdigit():
            continue
        try:
            with open("/proc/%s/cmdline" % name, "rb") as handle:
                parts = handle.read().decode("utf-8", "replace").split("\x00")
        except OSError:
            continue
        if not parts or os.path.basename(parts[0]) != target:
            continue
        try:
            cwd = os.readlink("/proc/%s/cwd" % name)
            if "-case" in parts:
                cwd = os.path.join(cwd, parts[parts.index("-case") + 1])
            if os.path.samefile(cwd, case):
                return int(name)
        except (OSError, IndexError):
            continue
    return None


def _numeric_dirs(case):
    times = []
    for name in os.listdir(case):
        path = os.path.join(case, name)
        if not os.path.isdir(path):
            continue
        value = _float(name)
        if value is not None:
            times.append((value, name))
    return sorted(times)


def _newest_input(case):
    newest = None
    roots = [
        ("0", os.path.join(case, "0")),
        ("constant", os.path.join(case, "constant")),
        ("system", os.path.join(case, "system")),
    ]
    candidates = []
    for rel, path in roots:
        if not os.path.isdir(path):
            continue
        for dirpath, dirnames, filenames in os.walk(path):
            dirnames[:] = [d for d in dirnames if d != "polyMesh"]
            for name in filenames:
                full = os.path.join(dirpath, name)
                if os.path.isfile(full):
                    candidates.append((full, os.path.relpath(full, case)))
    for name in ("Allrun", "Allclean"):
        full = os.path.join(case, name)
        if os.path.isfile(full):
            candidates.append((full, name))
    for full, rel in candidates:
        try:
            mtime = os.path.getmtime(full)
        except OSError:
            continue
        if newest is None or mtime > newest[0]:
            newest = (mtime, rel.replace(os.sep, "/"))
    return newest


def _control_value(case, key):
    path = os.path.join(case, "system", "controlDict")
    if not os.path.isfile(path):
        return None
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as handle:
            text = handle.read()
    except OSError:
        return None
    text = re.sub(r"//.*?$|/\*.*?\*/", "", text, flags=re.MULTILINE | re.DOTALL)
    match = re.search(r"\b" + re.escape(key) + r"\s+([^;]+);", text)
    return match.group(1).strip() if match else None


def _select_log(case, log_argument, app):
    if log_argument:
        path = os.path.abspath(os.path.join(case, log_argument))
        if not (path == case or path.startswith(case + os.sep)):
            raise ValueError("log must stay inside the case: " + log_argument)
        if not os.path.isfile(path):
            raise ValueError("log file not found: " + log_argument)
        return path
    if app:
        path = os.path.join(case, "log." + os.path.basename(app))
        return path if os.path.isfile(path) else None
    newest = None
    for name in os.listdir(case):
        if not re.fullmatch(r"log\.(?:[A-Za-z0-9_]*Foam|foamRun|foamMultiRun)", name):
            continue
        path = os.path.join(case, name)
        if not os.path.isfile(path):
            continue
        mtime = os.path.getmtime(path)
        if newest is None or mtime > newest[0]:
            newest = (mtime, path)
    return newest[1] if newest else None


def _scan_log(path, requested=None):
    empty = {
        "application": None,
        "last_time": None,
        "time_line_count": 0,
        "last_deltaT": None,
        "max_courant": None,
        "termination": None,
        "fatal": None,
        "converged": None,
        "ended": False,
    }
    info = empty.copy()
    active = True
    saw_header = False
    requested = os.path.basename(requested) if requested else None
    last_line = ""
    with open(path, "r", encoding="utf-8", errors="replace") as handle:
        want_fatal_detail = False
        for line in handle:
            stripped = line.strip()
            if not stripped:
                continue
            if stripped.startswith("Exec"):
                header = re.match(r"^Exec\s*:\s*(\S+)", stripped)
                if header:
                    want_fatal_detail = False
                    application = os.path.basename(header.group(1).strip("\"'"))
                    active = requested is None or application == requested
                    if active or not saw_header:
                        info = empty.copy()
                        last_line = ""
                    if active:
                        info["application"] = application
                    saw_header = True
            if not active:
                continue
            if stripped != "Finalising parallel run":
                last_line = stripped
            if want_fatal_detail:
                info["fatal"] += " " + stripped[:300]
                want_fatal_detail = False
            if info["fatal"] and "cannot be removed by adjusting the outflow" in info["fatal"]:
                flow = FLOW_TOTAL_RE.match(stripped)
                if flow:
                    value = _float(flow.group(2))
                    if value is not None:
                        label = flow.group(1).lower().replace(" ", "_")
                        info.setdefault("flow_balance", {})[label] = value
            match = TIME_RE.match(stripped)
            if match:
                value = _float(match.group(1))
                if value is not None:
                    info["last_time"] = value
                    info["time_line_count"] += 1
            match = DELTAT_RE.match(stripped)
            if match:
                value = _float(match.group(1))
                if value is not None:
                    info["last_deltaT"] = value
            match = COURANT_RE.search(stripped)
            if match:
                value = _float(match.group(2))
                if value is not None and (
                    info["max_courant"] is None or value > info["max_courant"]
                ):
                    info["max_courant"] = value
            if info["fatal"] is None:
                for marker in FATAL_MARKERS:
                    if marker in stripped:
                        info["fatal"] = stripped
                        want_fatal_detail = stripped.endswith(":")
                        info["termination"] = marker
                        break
            match = CONVERGED_RE.match(stripped)
            if match and info["converged"] is None:
                info["converged"] = match.group(1)
    info["unmatched"] = saw_header and info["application"] is None
    if info["fatal"] is None and info["converged"] is None and last_line == "End":
        info["ended"] = True
        info["termination"] = "End"
    elif info["fatal"] is None and info["converged"] is not None:
        info["termination"] = info["converged"]
    return info


def _missing_write_times(through, interval, numeric, step_in_progress):
    """Check zero-based physical write multiples that are due, with bounded output."""
    ratio = max(0.0, through) / interval
    if not math.isfinite(ratio) or ratio >= 2**53:
        raise ValueError("write interval is too small to distinguish output times")
    nearest = round(ratio)
    at_multiple = math.isclose(ratio, nearest, rel_tol=0, abs_tol=min(1e-7, 4 * math.ulp(ratio)))
    slots = nearest if at_multiple else math.floor(ratio)
    if step_in_progress and at_multiple and slots:
        slots -= 1  # The solver prints Time before writing that step.

    saved = set()
    for time_value, _ in numeric:
        if time_value <= 0 or (
            time_value > through and not math.isclose(time_value, through, rel_tol=1e-9)
        ):
            continue
        slot = round(time_value / interval)
        if 1 <= slot <= slots and math.isclose(time_value, slot * interval, rel_tol=1e-9):
            saved.add(slot)
    missing = []
    for slot in range(1, slots + 1):
        if slot not in saved:
            missing.append(slot * interval)
            if len(missing) == 50:
                break
    return missing, slots - len(saved) - len(missing)


def run(arguments):
    if not isinstance(arguments, dict):
        return _error("arguments must be a JSON object")
    raw_case = arguments.get("case", ".")
    log_argument = arguments.get("log")
    app = arguments.get("app")
    end_time = arguments.get("end_time")
    write_interval = arguments.get("write_interval")
    if not isinstance(raw_case, str):
        return _error("case must be a path string")
    if log_argument is not None and not isinstance(log_argument, str):
        return _error("log must be a path string")
    if app is not None and not isinstance(app, str):
        return _error("app must be a string")
    for name, value in (("end_time", end_time), ("write_interval", write_interval)):
        if value is not None and (
            not isinstance(value, (int, float)) or isinstance(value, bool) or _float(value) is None
        ):
            return _error(name + " must be a number")
    if write_interval is not None and write_interval <= 0:
        return _error("write_interval must be positive")
    required_times = arguments.get("required_times", [])
    if not isinstance(required_times, list) or any(
        isinstance(t, bool) or not isinstance(t, (int, float)) or _float(t) is None
        for t in required_times
    ):
        return _error("required_times must be an array of finite numbers")
    case = os.path.abspath(raw_case)
    if not os.path.isdir(case):
        return _error("case directory not found: " + raw_case)
    configured_app = app or _control_value(case, "application")
    try:
        path = _select_log(case, log_argument, configured_app)
    except ValueError as exc:
        return _error(str(exc))

    numeric = _numeric_dirs(case)
    times = [value for value, _ in numeric]
    result = {
        "tool": NAME,
        "case": case,
        "log": None,
        "log_abs": None,
        "log_size": None,
        "log_mtime": None,
        "log_age_seconds": None,
        "application": None,
        "solver_available": None,
        "running": None,
        "last_time": None,
        "time_line_count": 0,
        "last_deltaT": None,
        "max_courant": None,
        "termination": None,
        "status": "no_log",
        "time_directories": {
            "count": len(times),
            "first": times[0] if times else None,
            "last": times[-1] if times else None,
            "times": times[:50],
        },
        "missing_write_times": None,
        "write_control": _control_value(case, "writeControl"),
        "stale": None,
        "newest_input": None,
        "notes": [
            "Reads logs only; it is not a correctness verdict.",
            "checkMesh, validate, field finiteness and requested outputs remain separate checks.",
            "A stale flag compares the log with case inputs; it does not prove the run was skipped.",
            "Never kills, cleans or restarts a run.",
        ],
    }
    if required_times:
        # Match time directory names numerically, including scientific notation.
        # This inventory also works after reconstruction or with a missing log.
        saved = {Decimal(name) for _, name in numeric}
        missing = [t for t in sorted(set(required_times)) if Decimal(str(t)) not in saved]
        result["missing_requested_times"] = missing[:50]
        result["missing_requested_time_count"] = len(missing)
    if path is None:
        result["notes"].append(
            "No matching log found. Pass log for a custom filename or inspect the solver launch."
        )
        return result

    try:
        stat = os.stat(path)
    except OSError as exc:
        return _error("cannot stat log: " + str(exc))
    now = time.time()
    result["log"] = os.path.relpath(path, case).replace(os.sep, "/")
    result["log_abs"] = path
    result["log_size"] = stat.st_size
    result["log_mtime"] = int(stat.st_mtime)
    result["log_age_seconds"] = max(0, int(now - stat.st_mtime))
    try:
        info = _scan_log(path, configured_app)
    except OSError as exc:
        return _error("cannot read log: " + str(exc))
    result.update(
        {
            key: info[key]
            for key in (
                "application",
                "last_time",
                "time_line_count",
                "last_deltaT",
                "max_courant",
                "termination",
            )
        }
    )
    if info["unmatched"]:
        result["status"] = "unknown"
        result["notes"].append("The log contains no run of the requested application.")
        return result
    application = app or info["application"] or configured_app
    result["application"] = application
    result["solver_available"] = bool(application and shutil.which(application))
    pid = _process_matches(application, case)
    result["running"] = pid if pid else False

    newest = _newest_input(case)
    if newest is not None:
        result["newest_input"] = {"path": newest[1], "mtime": int(newest[0])}
        result["stale"] = newest[0] > stat.st_mtime

    if info["fatal"] is not None:
        result["status"] = "fatal"
        result["error"] = info["fatal"]
        if info.get("flow_balance"):
            result["flow_balance"] = info["flow_balance"]
    elif info["converged"] is not None:
        result["status"] = "converged"
    elif info["ended"]:
        result["status"] = "completed"
    elif result["running"]:
        result["status"] = "running"
    elif info["time_line_count"]:
        result["status"] = "incomplete"
    else:
        result["status"] = "unknown"
    last = info["last_time"]
    if end_time is not None and last is not None:
        result["end_time_reached"] = last >= end_time or math.isclose(last, end_time, rel_tol=1e-9)
        if write_interval is not None:
            through = min(last, end_time)
            in_progress = result["status"] == "running" and through == last
            try:
                missing, omitted = _missing_write_times(
                    through, write_interval, numeric, in_progress
                )
            except ValueError as exc:
                return _error(str(exc))
            result["write_check_through"] = through
            result["missing_write_times"] = missing
            result["missing_write_times_omitted"] = omitted
    return result


TOOL_SPEC = {
    "name": "check_solver_status",
    "description": "Inspect a case's solver log, process, endpoint, freshness and saved times. Explicit requested times check directory presence only.",
    "parameters": {
        "type": "object",
        "properties": {
            "case": {
                "type": "string",
                "description": "Case directory; defaults to the current directory.",
            },
            "log": {
                "type": "string",
                "description": "Case-relative log override. Defaults to log.<application> when the solver is known, else the newest conventional solver log. Pass log for custom names.",
            },
            "app": {
                "type": "string",
                "description": "Solver application name, used to pick log.<app> and check availability.",
            },
            "end_time": {
                "type": "number",
                "description": "Requested end time, compared with the latest logged time.",
            },
            "required_times": {
                "type": "array",
                "items": {"type": "number"},
                "description": "Explicit required output times, including offset or irregular schedules. Returns absent directories (first 50) and total missing.",
            },
            "write_interval": {
                "type": "number",
                "description": "Physical interval from zero. Checks elapsed writes and lists up to 50 missing times.",
            },
        },
        "required": [],
        "additionalProperties": False,
    },
}


TOOL_TESTS = [
    {
        "mode": "call",
        "arguments": {"case": "case", "end_time": 500, "required_times": [100, 200, 300, 400, 500]},
        "fixtures": {
            "case/1e2/U": "saved",
            "case/151/U": "saved",
            "case/log.rhoSimpleFoam": "Exec : rhoSimpleFoam\nTime = 151\nSIMPLE solution converged in 151 iterations\nEnd\n",
        },
        "expected_returncode": 0,
        "expected_json_subset": {
            "status": "converged",
            "end_time_reached": False,
            "missing_requested_times": [200, 300, 400, 500],
            "missing_requested_time_count": 4,
        },
    },
    {
        "mode": "call",
        "arguments": {"case": "case", "end_time": 6, "write_interval": 1},
        "fixtures": {
            "case/1/U": "saved",
            "case/3/U": "saved",
            "case/system/controlDict": "application pisoFoam;\n",
            "case/log.pisoFoam": "Exec : pisoFoam\nTime = 1\nFOAM FATAL ERROR: old run\n"
            "Exec : pisoFoam\nTime = 3\nEnd\n"
            "Exec : checkMesh\nTime = 8\nEnd\n",
            "case/log.rsi_validate.json": "{}\n",
        },
        "expected_returncode": 0,
        "expected_json_subset": {
            "log": "log.pisoFoam",
            "last_time": 3.0,
            "status": "completed",
            "end_time_reached": False,
            "missing_write_times": [2],
            "write_check_through": 3,
            "missing_write_times_omitted": 0,
        },
    },
    {
        "mode": "call",
        "arguments": {"case": "case", "app": "rhoSimpleFoam"},
        "fixtures": {
            "case/log.rhoSimpleFoam": (
                "/*---------------------------------------------------------------------------*\\\n"
                "Exec   : rhoSimpleFoam\n"
                "Case   : /workspace/task/case\n"
                "\\*---------------------------------------------------------------------------*/\n"
                "Create mesh for time = 0\n"
                "Time = 0.5s\n"
                "Courant Number mean: 0.01 max: 0.12\n"
                "deltaT = 0.5\n"
                "Time = 1s\n"
                "Courant Number mean: 0.02 max: 0.08\n"
                "deltaT = 0.5\n"
                "SIMPLE solution converged in 74.5 iterations\n"
                "End\n"
            ),
            "case/0/U": "internalField uniform (0 0 0);\n",
            "case/50/U": "internalField uniform (0 0 0);\n",
        },
        "expected_returncode": 0,
        "expected_json_subset": {
            "last_time": 1.0,
            "time_line_count": 2,
            "last_deltaT": 0.5,
            "max_courant": 0.12,
            "termination": "SIMPLE solution converged in 74.5 iterations",
            "status": "converged",
            "time_directories": {"count": 2, "first": 0.0, "last": 50.0},
        },
    },
    {
        "mode": "call",
        "arguments": {"case": "case", "log": "log.interFoam"},
        "fixtures": {
            "case/log.interFoam": (
                "Exec   : interFoam\n"
                "Time = 0.004s\n"
                "Courant Number mean: 0.1 max: 0.3\n"
                "FOAM FATAL ERROR:\n"
                "Continuity error cannot be removed by adjusting the outflow.\n"
                "Specified mass inflow : 0.04\nSpecified mass outflow : 0\n"
                "Adjustable mass outflow : 1e-30\n"
            )
        },
        "expected_returncode": 1,
        "expected_json_subset": {
            "status": "fatal",
            "termination": "FOAM FATAL ERROR",
            "error": "FOAM FATAL ERROR: Continuity error cannot be removed by adjusting the outflow.",
            "flow_balance": {
                "specified_mass_inflow": 0.04,
                "specified_mass_outflow": 0,
                "adjustable_mass_outflow": 1e-30,
            },
        },
    },
    {
        "mode": "call",
        "arguments": {"case": "case"},
        "fixtures": {
            "case/0/U": "internalField uniform (0 0 0);\n",
            "case/log.checkMesh": "Exec : checkMesh\nTime = 0\nMesh OK.\nEnd\n",
        },
        "expected_returncode": 0,
        "expected_json_subset": {"status": "no_log", "log": None},
    },
]


def main():
    try:
        arguments = json.loads(sys.argv[1]) if len(sys.argv) > 1 else {}
        result = run(arguments)
    except Exception as exc:  # pragma: no cover - defensive
        result = _error("%s: %s" % (type(exc).__name__, exc))
    sys.stdout.write(json.dumps(result, sort_keys=True, separators=(",", ":")) + "\n")
    if result.get("status") in ("failed", "fatal"):
        sys.exit(1)


if __name__ == "__main__":
    main()
