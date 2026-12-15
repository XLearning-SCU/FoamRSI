from rsi.common import storage_root

"""Tutorial staging infrastructure; no task answers, generated skills or grades."""
import hashlib
import json
from pathlib import Path
import re
import shutil

from rsi.common import ROOT, digest, write

DEFAULT_ASSETS = storage_root(ROOT) / "data/tutorials"


def asset_fingerprint(assets=DEFAULT_ASSETS):
    assets = Path(assets)
    return digest(
        {
            str(p.relative_to(assets)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(assets.rglob("*"))
            if p.is_file()
        }
    )


def route_task(task, assets=DEFAULT_ASSETS):
    """Fixed first-match tutorial family router; input is task text only."""
    assets = Path(assets)
    for family, row in json.loads((assets / "routes.json").read_text())["families"].items():
        if any(re.search(pattern, task, re.I) for pattern in row["patterns"]):
            return {"family": family, **row}
    return None


def stage_case(task, case, record, assets=DEFAULT_ASSETS, copy_tutorial=True):
    case, assets = Path(case), Path(assets)
    route = route_task(task, assets)
    result = {
        "source": "reference tutorial routing",
        "copy_tutorial": copy_tutorial,
        "family": None,
        "tutorial_staged": False,
        "selected_case_id": None,
    }
    if route:
        source = (assets / route["tutorial_dir"]).resolve()
        if not source.is_relative_to(assets.resolve()) or not source.is_dir():
            raise ValueError("Missing or unsafe tutorial: " + str(source))
        result.update(
            family=route["family"],
            selected_case_id=route["tutorial_case_id"],
            tutorial_path="/runtime_assets/" + route["tutorial_dir"],
        )
        if copy_tutorial:
            if any((case / name).exists() for name in ("0", "constant", "system", "Allrun")):
                raise FileExistsError("Refusing to overwrite an existing case")
            shutil.copytree(source, case, dirs_exist_ok=True)
            result["tutorial_staged"] = True
    write(record, result)
    return result


def guidance(route):
    if route["tutorial_staged"]:
        start = (
            "A matching tutorial has already been copied into /workspace/task/case. "
            "Inspect that working copy first; preserve compatible settings and edit task-required differences."
        )
    elif route["family"]:
        start = "A matching tutorial is available read-only at " + route["tutorial_path"] + "."
    else:
        start = (
            "No confident tutorial route matched. Use `python -m rsi.case_cli search 'physics solver geometry'` "
            "to obtain candidates, inspect a candidate and copy it before editing."
        )
    return (
        start
        + """
The staging record is /runtime/staging.json. Tutorial values are examples, not the requested values.
RSI domain skills still supply the learned guidance. If the staged physics is incompatible, select a suitable /cases reference.
Infrastructure CLI (available through bash):
  python -m rsi.case_cli inspect .
  python -m rsi.case_cli fields . --time 0 --fields U p
  python -m rsi.case_cli diagnose .
  python -m rsi.case_cli validate .
`fields` reads ASCII/binary data safely. `validate` checks runtime evidence, not benchmark success or all task requirements.
For task-specific checks, save requirements from the user's statement in a JSON file and use `validate . --expect requirements.json`.
Use `python -m rsi.case_cli validate --help` for the schema. No external scores or reference answers are accessible.
Use `bash ./Allrun` (the `./` is required by some tutorial scripts). Inspect scripts before running them; they may reset fields. Recheck live initial fields after initialization.
Preserve full logs in the case, read concise summaries, and use existing checks instead of writing ad hoc field parsers.
Use dictionary utilities and compatible templates before investigating OpenFOAM source code; investigate source only for a concrete unresolved incompatibility.
Once the requested result, necessary checks and any policy submission hooks are satisfied, submit. Optional physical studies are not prerequisites.
"""
    )
