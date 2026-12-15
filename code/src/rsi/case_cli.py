"""Local case operations. Never reads datasets, grading profiles or reference solutions."""

import argparse
from dataclasses import asdict
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess

from rsi.scoring.runtime import _dictionary_value, first_error, validate_case

EXPECT_HELP = """Optional --expect JSON, authored from the user's task, not a benchmark profile:
{"times":[0.5], "fields":["U","p"], "bounds":[-1,1,-1,1,0,0.1],
 "dictionary":[{"file":"system/controlDict","entry":"endTime","value":0.5}],
 "initial":{"U":{"uniform":[0,0,0]},
            "alpha.water":{"default":0,"regions":[{"box":[0,0,0,1,1,1],"value":1}]}},
 "atol":1e-7}
Initial checks inspect live time 0 fields after initialization. Boxes use cell centres.
--mesh-only checks the mesh without requiring a simulation. Validation does not prove
all requested physics are correct and never reports an external benchmark score."""


def inside(case, relative):
    path = (Path(case) / relative).resolve()
    if not path.is_relative_to(Path(case).resolve()):
        raise ValueError("Path must stay inside the case")
    return path


def value(path, entry):
    if shutil.which("foamDictionary"):
        result = subprocess.run(
            ["foamDictionary", str(path), "-entry", entry, "-value"],
            capture_output=True,
            text=True,
            timeout=15,
        )
        if result.returncode == 0:
            return result.stdout.strip()
    return _dictionary_value(path, entry)


def inspect(case):
    case = Path(case)
    control = case / "system/controlDict"
    application = value(control, "application")
    fields = {}
    for folder in ("0", "0.orig"):
        for path in sorted((case / folder).glob("*")):
            if path.is_file():
                with path.open("rb") as stream:
                    header = stream.read(4096).decode("utf-8", errors="ignore")
                fields[str(path.relative_to(case))] = {
                    key: (m[1] if (m := re.search(r"\b" + key + r"\s+([^;]+);", header)) else None)
                    for key in ("class", "format", "object", "dimensions")
                }
    return {
        "case": str(case.resolve()),
        "OpenFOAM_version": os.getenv("WM_PROJECT_VERSION"),
        "control": {
            k: value(control, k)
            for k in ("application", "startFrom", "startTime", "endTime", "deltaT", "writeInterval")
        },
        "solver_available": bool(application and shutil.which(application)),
        "initial_field_headers": fields,
        "constant_files": sorted(p.name for p in (case / "constant").glob("*") if p.is_file()),
        "mesh_present": (case / "constant/polyMesh/points").is_file(),
        "Allrun": (case / "Allrun").is_file(),
        "notes": [
            "Inspect Allrun before execution; initialization can replace live fields.",
            "Header format and installed solver are compatibility evidence, not automatic proof of compatibility.",
        ],
    }


def numeric_times(case):
    times = []
    for path in Path(case).iterdir():
        if path.is_dir():
            try:
                number = float(path.name)
                if math.isfinite(number):
                    times.append((number, path.name))
            except ValueError:
                pass
    return sorted(times)


def solution(case, time):
    from rsi.scoring.canonical_fields import read_solution

    if time == "latest":
        times = numeric_times(case)
        if not times:
            raise ValueError("No numeric time directories")
        time = times[-1][0]
    return read_solution(Path(case), float(time))


def fields(case, time, requested):
    import numpy as np

    mesh = solution(case, time)
    names = requested or list(mesh.cell_data.keys())[:12]
    if not names:
        raise ValueError("No readable cell fields")
    result = {}
    for name in names:
        if name not in mesh.cell_data:
            raise ValueError("Missing field: " + name)
        data = np.asarray(mesh.cell_data[name], dtype=float)
        if not data.size:
            raise ValueError("Empty field: " + name)
        finite = bool(np.isfinite(data).all())
        result[name] = {"shape": list(data.shape), "finite": finite}
        if finite:
            result[name].update(
                min=np.min(data, axis=0).tolist(),
                max=np.max(data, axis=0).tolist(),
                mean=np.mean(data, axis=0).tolist(),
            )
    return {"time": time, "cells": mesh.n_cells, "bounds": list(mesh.bounds), "fields": result}


def check_requirements(case, spec):
    import numpy as np

    if not isinstance(spec, dict):
        raise ValueError("Requirements must be a JSON object")
    unknown = set(spec) - {"times", "fields", "bounds", "dictionary", "initial", "atol"}
    if unknown:
        raise ValueError("Unknown requirement keys: " + repr(sorted(unknown)))
    tolerance = float(spec.get("atol", 1e-7))
    if not math.isfinite(tolerance) or not 0 <= tolerance <= 1e-3:
        raise ValueError("atol must be finite and between 0 and 1e-3")
    checks = []
    for item in spec.get("dictionary", []):
        actual = value(inside(case, item["file"]), item["entry"])
        expected = item["value"]
        if isinstance(expected, (int, float)):
            passed = actual is not None and math.isclose(
                float(actual), expected, rel_tol=0, abs_tol=tolerance
            )
        else:
            passed = actual is not None and actual.strip() == str(expected).strip()
        checks.append(
            {
                "check": item["file"] + ":" + item["entry"],
                "passed": passed,
                "actual": actual,
                "expected": expected,
            }
        )
    times = spec.get("times", [])
    if spec.get("fields") and not times:
        times = ["latest"]
    for time in times:
        info = fields(case, time, spec.get("fields", []))
        checks.append(
            {
                "check": "fields_at_" + str(time),
                "passed": all(v["finite"] for v in info["fields"].values()),
                "evidence": info,
            }
        )
    if "bounds" in spec:
        mesh = solution(case, "latest")
        expected = np.asarray(spec["bounds"], dtype=float)
        if expected.shape != (6,):
            raise ValueError("bounds needs six numbers")
        checks.append(
            {
                "check": "bounds",
                "passed": bool(np.allclose(mesh.bounds, expected, rtol=0, atol=tolerance)),
                "actual": list(mesh.bounds),
            }
        )
    if spec.get("initial"):
        mesh = solution(case, 0)
        centres = mesh.cell_centers().points
        for name, rule in spec["initial"].items():
            if name not in mesh.cell_data:
                raise ValueError("Missing initial field: " + name)
            actual = np.asarray(mesh.cell_data[name], dtype=float)
            if "uniform" in rule:
                expected = np.broadcast_to(
                    np.asarray(rule["uniform"], dtype=float), actual.shape
                ).copy()
            else:
                expected = np.broadcast_to(
                    np.asarray(rule["default"], dtype=float), actual.shape
                ).copy()
                for region in rule.get("regions", []):
                    box = np.asarray(region["box"], dtype=float)
                    if box.shape != (6,) or not np.isfinite(box).all() or np.any(box[:3] > box[3:]):
                        raise ValueError("Invalid initial-field box")
                    mask = np.all((centres >= box[:3]) & (centres <= box[3:]), axis=1)
                    expected[mask] = region["value"]
            passed = bool(
                np.isfinite(actual).all()
                and np.isfinite(expected).all()
                and np.allclose(actual, expected, rtol=0, atol=tolerance)
            )
            checks.append({"check": "initial/" + name, "passed": passed})
    return checks


def validate(case, expect=None, mesh_only=False):
    case = Path(case)
    checks = []
    if not shutil.which("checkMesh"):
        checks.append(
            {"check": "mesh_quality", "passed": False, "error": "checkMesh is unavailable"}
        )
    else:
        # A single bounded local utility call, with full evidence on disk.
        with (case / "log.rsi_checkMesh").open("w") as log:
            process = subprocess.run(
                ["checkMesh", "-case", str(case.resolve())],
                stdout=log,
                stderr=subprocess.STDOUT,
                timeout=120,
            )
        text = (case / "log.rsi_checkMesh").read_text(errors="replace")
        checks.append(
            {
                "check": "mesh_quality",
                "passed": process.returncode == 0 and "Mesh OK." in text,
                "log": "log.rsi_checkMesh",
            }
        )
    runtime = None if mesh_only else asdict(validate_case(case))
    if runtime is not None:
        checks.append({"check": "runtime", "passed": runtime["runtime_pass"]})
    if expect is not None:
        checks.extend(check_requirements(case, expect))
    return {
        "checks_passed": all(c["passed"] for c in checks),
        "checks": checks,
        "runtime": runtime,
        "task_requirements_supplied": expect is not None,
        "scope": "Local evidence only. No NMSE or external grade; unlisted task requirements still need verification.",
    }


def search(query, cases="/cases", assets="/runtime_assets", limit=5):
    tokens = set(re.findall(r"[a-z0-9]+", query.lower()))
    found = []
    for root in [Path(assets) / "primary", Path(cases)]:
        if not root.is_dir():
            continue
        for case in root.iterdir():
            if not case.is_dir():
                continue
            control = case / "system/controlDict"
            application = _dictionary_value(control, "application") or ""
            text = (case.name + " " + application).lower()
            score = sum(len(token) for token in tokens if token in text)
            if score:
                found.append({"path": str(case), "application": application, "score": score})
    return {
        "candidates": sorted(found, key=lambda x: (-x["score"], x["path"]))[:limit],
        "selection": "Deterministic name/solver search; inspect physics before copying.",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    for command in ("inspect", "diagnose", "fields", "validate"):
        p = sub.add_parser(
            command,
            description=EXPECT_HELP if command == "validate" else None,
            formatter_class=argparse.RawDescriptionHelpFormatter,
        )
        p.add_argument("case", type=Path, nargs="?", default=Path("."))
        if command == "fields":
            p.add_argument("--time", default="latest")
            p.add_argument("--fields", nargs="+")
        if command == "validate":
            p.add_argument("--expect", type=Path)
            p.add_argument("--mesh-only", action="store_true")
    p = sub.add_parser("search")
    p.add_argument("query")
    p.add_argument("--cases", default="/cases")
    p.add_argument("--assets", default="/runtime_assets")
    args = parser.parse_args()
    try:
        if args.command == "inspect":
            result = inspect(args.case)
        elif args.command == "fields":
            result = fields(args.case, args.time, args.fields)
        elif args.command == "validate":
            result = validate(
                args.case,
                json.loads(args.expect.read_text()) if args.expect else None,
                args.mesh_only,
            )
        elif args.command == "diagnose":
            result = {
                "logs": [
                    {"path": str(p), "diagnosis": first_error(p)}
                    for p in sorted(
                        args.case.glob("log*"), key=lambda p: p.stat().st_mtime, reverse=True
                    )
                    if p.is_file()
                ][:5]
            }
        else:
            result = search(args.query, args.cases, args.assets)
        print(json.dumps(result, ensure_ascii=False, allow_nan=False))
        return 1 if result.get("checks_passed") is False else 0
    except Exception as error:
        print(
            json.dumps(
                {"error": type(error).__name__, "message": str(error), "checks_passed": False}
            )
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
