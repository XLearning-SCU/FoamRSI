"""Solve one user-supplied OpenFOAM task in a fresh local case directory."""

import argparse
import json
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
RUNTIME = (HERE / "../code").resolve()
sys.path.insert(0, str(RUNTIME / "src"))


def arguments():
    parser = argparse.ArgumentParser(description=__doc__)
    task = parser.add_mutually_exclusive_group(required=True)
    task.add_argument("task", nargs="?", help="Simulation request in plain language")
    task.add_argument("--task-file", type=Path, help="UTF-8 file containing the request")
    parser.add_argument("--model", required=True, help="Model ID on your chat completions endpoint")
    parser.add_argument("--case", type=Path, help="Starting case to copy into the run")
    parser.add_argument(
        "--references", type=Path, help="Reference library (default: $FOAM_TUTORIALS)"
    )
    parser.add_argument(
        "--output", type=Path, default=Path("foamrsi-run"), help="New run directory"
    )
    parser.add_argument(
        "--mesh-only", action="store_true", help="Validate a mesh deliverable with checkMesh"
    )
    parser.add_argument("--max-turns", type=int, default=80)
    args = parser.parse_args()
    if args.task_file:
        try:
            args.task = args.task_file.read_text(encoding="utf-8")
        except (OSError, UnicodeError) as error:
            parser.error(str(error))
    if not args.task.strip() or args.max_turns < 1:
        parser.error("Supply a nonempty task and a positive turn limit.")
    if not shutil.which("blockMesh"):
        parser.error("Source the OpenFOAM 10 environment so blockMesh is on PATH.")
    args.output = args.output.resolve()
    if args.output.exists():
        parser.error(f"Choose a new output directory: {args.output}")
    if args.case:
        args.case = args.case.resolve()
        if not args.case.is_dir() or args.output.is_relative_to(args.case):
            parser.error("Supply an existing case and place the output outside it.")
    if args.references is None and os.getenv("FOAM_TUTORIALS"):
        args.references = Path(os.environ["FOAM_TUTORIALS"])
    if args.references:
        args.references = args.references.resolve()
        if not args.references.is_dir():
            parser.error(f"Reference directory does not exist: {args.references}")
    if not os.environ.get("OPENAI_API_KEY"):
        parser.error("Set OPENAI_API_KEY for the configured model endpoint.")
    return args


def solve(args):
    from agent import CheckedSubmission
    from evaluate import load_harness, tutorial_cards, with_tutorial_card
    from minisweagent.models.utils.actions_toolcall import BASH_TOOL
    from openai import OpenAI
    from rsi.case_cli import validate
    from rsi.common import read, write
    from rsi.history import History
    from rsi.native_agent import PROTOCOL, SUBMIT, Agent, Environment, Model
    from rsi.native_tools import registry
    from rsi.policy import validate_policy
    from rsi.scoring.runtime import validate_case
    from rsi.transport import collect_completion

    _, meta, policy, _ = load_harness(HERE)
    entries = registry(validate_policy(policy))
    cfg = read(HERE / "evaluation_config.json")
    work = args.output
    case = work / "case"
    work.mkdir(parents=True, exist_ok=False)
    if args.case:
        shutil.copytree(args.case, case)
    else:
        case.mkdir()
    # copytree preserves timestamps. Track copied files so a previous run's
    # successful log cannot satisfy this run's completion check unchanged.
    initial_mtimes = {
        path.relative_to(case).as_posix(): path.stat().st_mtime_ns
        for path in case.rglob("*")
        if path.is_file()
    }
    (work / "task.txt").write_text(args.task, encoding="utf-8")

    class Chat:
        def complete(self, messages, tools):
            stream = client.chat.completions.create(
                model=args.model,
                messages=messages,
                tools=tools,
                stream=True,
                max_tokens=cfg["max_output_tokens"],
                temperature=cfg["temperature"],
            )
            return collect_completion(stream)

    class TaskModel(Model):
        def __init__(self):
            self.client = Chat()
            self.registered = entries
            self.tools = [BASH_TOOL, *(entry["schema"] for entry in entries.values())]
            self.history = History(cfg, work, self.tools, record_views=False)
            self.turns = 0

        def query(self, messages):
            reply = super().query(messages)
            actions = ", ".join(a["tool"] for a in reply["extra"]["actions"])
            print(f"Turn {self.turns}: {actions}", file=sys.stderr, flush=True)
            return reply

    class CaseEnvironment(CheckedSubmission, Environment):
        source_case = args.case

        def execute(self, action, cwd="", *, timeout=None):
            self.submitting = False
            if action["tool"] == "bash":
                command = action["arguments"]["command"]
                self.submitting = command.strip() == SUBMIT
                action = dict(action, arguments={"command": shlex.join(["bash", "-c", command])})
            return super().execute(action, cwd, timeout=timeout)

        def _check_finished(self, output):
            if self.submitting:
                super()._check_finished(output)

    # Use the same interpreter and runtime for tools launched by the agent.
    os.environ["PATH"] = str(Path(sys.executable).parent) + os.pathsep + os.environ["PATH"]
    os.environ["PYTHONPATH"] = str(RUNTIME / "src") + os.pathsep + os.environ.get("PYTHONPATH", "")
    os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
    skills = policy / "skills"
    index = (skills / "index.md").read_text().replace("/policy/skills/", str(skills) + "/")
    case_context = (
        f"The source case is {args.case}." if args.case else "The working case starts empty."
    )
    reference = (
        f"Reference cases: {args.references}."
        if args.references
        else "Use the supplied case or construct the case from the request."
    )
    prompt = (
        f"You are an OpenFOAM 10 assistant. Work in {case}. {case_context} {reference} "
        "This standalone run uses these local paths in place of the benchmark staging record. "
        "In the skills, interpret /workspace/task/case as your working case, /policy as the policy directory shown in the index, and /cases as the supplied reference library. Numbered references correspond to the FoamRSI library; for stock tutorials search by case name and confirm the solver. Write changes and generated results in the run directory. Leave the source case and reference library intact.\n\n"
        + (skills / "general.md").read_text()
        + "\n"
        + index
    )
    if args.case:
        prompt = with_tutorial_card(prompt, args.case.name, tutorial_cards(policy))
    # Keep the provider credential out of the environment inherited by shell tools.
    with OpenAI(api_key=os.environ.pop("OPENAI_API_KEY"), timeout=cfg["command_timeout"]) as client:
        model = TaskModel()
        env = CaseEnvironment(cfg, policy, work, entries, case)
        agent = Agent(
            model,
            env,
            system_template="{{ system_prompt }}",
            instance_template="{{ task }}",
            step_limit=args.max_turns,
            cost_limit=0,
            wall_time_limit_seconds=cfg["task_timeout"],
            output_path=work / "trajectory.json",
        )
        try:
            deliverable = (
                "\nThe requested deliverable is a mesh. Verify its geometry, patches and quality."
                if args.mesh_only
                else ""
            )
            agent.run(task=args.task + deliverable + "\n\n" + PROTOCOL, system_prompt=prompt)
        finally:
            trace = agent.serialize()
            try:
                if args.mesh_only:
                    mesh = validate(case, mesh_only=True)
                    checks = {"mesh_validation": mesh}
                    accepted = mesh["checks_passed"]
                else:
                    evidence = validate_case(case)
                    log = evidence.log_evidence
                    fresh_log = bool(
                        log and initial_mtimes.get(log) != (case / log).stat().st_mtime_ns
                    )
                    accepted = evidence.runtime_pass and fresh_log
                    checks = {
                        "runtime": json.loads(evidence.to_json()),
                        "fresh_solver_log": fresh_log,
                    }
            except (OSError, ValueError, subprocess.TimeoutExpired) as error:
                accepted = False
                checks = {"validation_error": str(error)}
            passed = trace["status"] == "submitted" and accepted
            write(
                work / "result.json",
                {
                    "model": args.model,
                    "policy_hash": meta["policy_hash"],
                    "status": trace["status"],
                    "turns": agent.n_calls,
                    "passed": passed,
                    **checks,
                },
            )
            print(f"{trace['status']} | passed={passed} | {work / 'result.json'}")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.dont_write_bytecode = True
    raise SystemExit(solve(arguments()))
