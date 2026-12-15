"""External grader. Never mounted with ground truth into solver containers."""

import json
from pathlib import Path
from rsi.common import read, digest
from rsi.scoring.runtime import validate_case


def score(name, key, task, candidate, references):
    runtime = json.loads(validate_case(candidate).to_json())
    result = {
        "task_id": key,
        "runtime_pass": runtime["runtime_pass"],
        "validation": runtime,
        "passed": False,
        "scorer": "foambench-official-nmse-v1",
    }
    try:
        from rsi.scoring.official_nmse import calculate_nmse

        ref = references / name / digest(task)
        meta = read(ref / "reference.json")
        if not meta["valid"] or meta["task_hash"] != digest(task):
            raise ValueError("Reference not validated for OpenFOAM v10")
        result["reference_valid"] = True
        if runtime["runtime_pass"]:
            nmse = calculate_nmse(ref / "case", candidate)
            result.update(nmse=nmse, passed=nmse < 0.1)
    except Exception as exc:
        result.update(passed=False, error=str(exc))
        if not result.get("reference_valid"):
            result["reference_valid"] = False
    return result


def main():
    import argparse

    p = argparse.ArgumentParser()
    p.add_argument("dataset")
    p.add_argument("key")
    args = p.parse_args()
    task = read("/grading/task.json")
    result = score(args.dataset, args.key, task, Path("/workspace/task/case"), Path("/references"))
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
