"""Small inline CLI guide with exact help/source snapshots for optional reading."""

import os
from pathlib import Path
import subprocess
import sys
from rsi.common import ROOT, digest


COMMANDS = {
    "inspect": "Read case layout, control entries, field headers and solver availability; no case writes.",
    "diagnose": "Read up to five newest top-level log* files and summarize key errors; no case writes.",
    "fields": "Read field statistics, finite flags, cell count and bounds at the chosen time; no case writes.",
    "validate": "Run checkMesh (writes log.rsi_checkMesh), check runtime evidence and optional task-authored expectations; no solver run or external score.",
    "search": "Search case names and solver names under the chosen roots; no case writes.",
}


def prepare(directory):
    directory = Path(directory).resolve()
    directory.mkdir(parents=True, exist_ok=True)
    source = (ROOT / "src/rsi/case_cli.py").read_text()
    env = dict(
        os.environ, PYTHONPATH=str(ROOT / "src") + os.pathsep + os.environ.get("PYTHONPATH", "")
    )
    help_text = {}
    for name in COMMANDS:
        help_text[name] = subprocess.run(
            [sys.executable, "-m", "rsi.case_cli", name, "--help"],
            env=env,
            capture_output=True,
            text=True,
            timeout=15,
            check=True,
        ).stdout.strip()
    # Extract the usage line(s) from actual argparse output, not a second handwritten schema.
    commands = [
        {
            "command": "python -m rsi.case_cli " + name,
            "usage": text.split("\n\n", 1)[0].replace("case_cli.py", "python -m rsi.case_cli"),
            "behavior": COMMANDS[name],
        }
        for name, text in help_text.items()
    ]
    detail = "\n\n".join("## " + name + "\n\n" + text for name, text in help_text.items()) + "\n"
    (directory / "interface.md").write_text(detail)
    (directory / "case_cli.py").write_text(source)
    return {
        "scope": "Fixed RSI CLI available to the solver via bash; not miniSWE and not registered API tools. "
        "Read these reference files only; evolve tools/*.py wrappers, not this CLI or miniSWE. "
        "Allrun/solver execution is via bash; this CLI has no run subcommand.",
        "commands": commands,
        "output": "One JSON object on stdout. Exit 1 when checks_passed is false or an exception occurs; "
        "exceptions emit error/message/checks_passed:false. Otherwise exit 0. "
        "Exit 0 from inspect/diagnose/search is not evidence that the case solves the task.",
        "examples": [
            {
                "command": "python -m rsi.case_cli inspect .",
                "result_keys": [
                    "control",
                    "solver_available",
                    "initial_field_headers",
                    "mesh_present",
                    "Allrun",
                ],
            },
            {
                "command": "python -m rsi.case_cli validate . --expect requirements.json",
                "note": "Author requirements from the current task. See interface.md for the full --expect format; "
                "returns checks_passed and individual checks, not a benchmark score.",
            },
        ],
        "details_path": str(directory / "interface.md"),
        "source_path": str(directory / "case_cli.py"),
        "reference_hash": digest({"source": source, "help": detail, "commands": commands}),
    }
