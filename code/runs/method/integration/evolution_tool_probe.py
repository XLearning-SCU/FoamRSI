"""Fixed in-container smoke-test runner. Uses no model or benchmark answers."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile


def matches_subset(actual, expected):
    if isinstance(expected, dict):
        return isinstance(actual, dict) and all(
            key in actual and matches_subset(actual[key], value) for key, value in expected.items()
        )
    if isinstance(expected, list):
        return (
            isinstance(actual, list)
            and len(actual) == len(expected)
            and all(matches_subset(a, e) for a, e in zip(actual, expected))
        )
    return (
        type(actual) is type(expected) and actual == expected
        if isinstance(expected, bool)
        else actual == expected
    )


def subset_difference(actual, expected, path="$"):
    """Locate the first failed assertion even when preceding output is long."""
    if matches_subset(actual, expected):
        return None
    if isinstance(expected, dict) and isinstance(actual, dict):
        for key, value in expected.items():
            child = path + "[" + json.dumps(key) + "]"
            if key not in actual:
                return {"path": child, "expected": repr(value)[:500], "actual": "<missing>"}
            difference = subset_difference(actual[key], value, child)
            if difference:
                return difference
    if isinstance(expected, list) and isinstance(actual, list) and len(actual) == len(expected):
        for index, (value, wanted) in enumerate(zip(actual, expected)):
            difference = subset_difference(value, wanted, f"{path}[{index}]")
            if difference:
                return difference
    return {"path": path, "expected": repr(expected)[:500], "actual": repr(actual)[:500]}


def main():
    test = json.loads(Path("/probe/test.json").read_text())
    command = [sys.executable, "/policy/" + test["path"]]
    command.append(json.dumps(test["arguments"]))
    with tempfile.TemporaryFile() as output:
        try:
            process = subprocess.run(
                command,
                cwd="/workspace/task/case",
                stdout=output,
                stderr=subprocess.STDOUT,
                timeout=10,
            )
        except subprocess.TimeoutExpired:
            print(json.dumps({"passed": False, "reason": "Tool exceeded 10 seconds"}))
            return
        size = output.tell()
        output.seek(0)
        text = output.read(65536).decode("utf-8", errors="replace")
    passed = (
        process.returncode == test["expected_returncode"]
        and size <= 65536
        and "Traceback (most recent call last)" not in text
    )
    if test.get("native_json"):
        try:
            json.loads(text)
        except ValueError:
            passed = False
    if "expected_json" in test:
        try:
            passed = passed and json.loads(text) == test["expected_json"]
        except ValueError:
            passed = False
    mismatch = None
    if "expected_json_subset" in test:
        try:
            mismatch = subset_difference(json.loads(text), test["expected_json_subset"])
            passed = passed and mismatch is None
        except ValueError:
            passed = False
    if "stdout_contains" in test:
        passed = passed and test["stdout_contains"] in text
    print(
        json.dumps(
            {
                "passed": passed,
                "returncode": process.returncode,
                "output": text[:2000],
                "output_bytes": size,
                "mismatch": mismatch,
            }
        )
    )


if __name__ == "__main__":
    main()
