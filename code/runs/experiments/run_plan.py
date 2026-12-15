"""Isolated, resumable experiment plans; existing method code stays untouched."""

import argparse
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time

REPO = next(
    p
    for p in Path(__file__).resolve().parents
    if (p / "pyproject.toml").is_file() and (p / "src/rsi").is_dir()
)
ORIGINAL = "Prioritize improving artifact executability and task success rates, then reduce token consumption without compromising these outcomes."
EFFICIENCY = "Prioritize reducing token consumption while preserving artifact executability and task success rates."
PLAN_ROUNDS = {"dual_level": 4}
MULTIMODEL_PLANS = frozenset(PLAN_ROUNDS)
EFFICIENCY_PLANS = frozenset()

PROMPTS = (
    "Dual_level_Evolution/trajectory_reflection.md",
    "Dual_level_Evolution/successful_trajectory_reflection.md",
    "Dual_level_Evolution/unresolved_trajectory_reflection.md",
    "Dual_level_Evolution/collaborative_harness_evolution.md",
    "Dual_level_Evolution/coordinated_consolidation.md",
)


def read(path):
    return json.loads(path.read_text())


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n")
    temporary.replace(path)


def objective(plan, update):
    return EFFICIENCY if plan in EFFICIENCY_PLANS and update > 3 else ORIGINAL


def is_plan_extension(saved, requested):
    before = dict(saved)
    after = dict(requested)
    old_plan = before.pop("plan")
    new_plan = after.pop("plan")
    if (old_plan in MULTIMODEL_PLANS) != (new_plan in MULTIMODEL_PLANS):
        return False
    old_count = before.pop("updates")
    new_count = after.pop("updates")
    old_objectives = before.pop("objectives")
    new_objectives = after.pop("objectives")
    return (
        new_count >= old_count
        and before == after
        and len(old_objectives) == old_count
        and len(new_objectives) == new_count
        and new_objectives[:old_count] == old_objectives
    )


def snapshot(source, target):
    """Copy solver bytes unchanged, and isolate mutable evolution prompts."""
    temporary = target.with_name(target.name + ".building")
    if temporary.exists():
        shutil.rmtree(temporary)
    temporary.mkdir()
    for item in source.iterdir():
        if item.name in ("src", "runs", "artifacts", "results", "key", ".venv"):
            continue
        (temporary / item.name).symlink_to(
            os.path.relpath(item.resolve(), temporary), target_is_directory=item.is_dir()
        )
    shutil.copytree(source / "src", temporary / "src", ignore=shutil.ignore_patterns("__pycache__"))
    runs = temporary / "runs"
    runs.mkdir()
    for name in ("method", "prompts"):
        origin = source / "runs" / name
        shutil.copytree(origin, runs / name, ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copytree(runs / "prompts", runs / "original_prompts")
    temporary.rename(target)


def set_objective(runtime, value):
    base = runtime / "runs"
    # Validate all five before changing any. Resume can repeat this safely.
    texts = {}
    for name in PROMPTS:
        text = (base / "original_prompts" / name).read_text()
        if text.count(ORIGINAL) != 1:
            raise ValueError("Expected exactly one original objective in " + name)
        texts[name] = text.replace(ORIGINAL, value)
    for name, text in texts.items():
        (base / "prompts" / name).write_text(text)


def publish_harnesses(root, runtime):
    """Also export when resuming an older runtime without the new cycles hook."""
    env = dict(
        os.environ, RSI_METHOD="foamrsi", PYTHONPATH=str(REPO / "src"), PYTHONDONTWRITEBYTECODE="1"
    )
    subprocess.run(
        [
            sys.executable,
            "-m",
            "rsi.harnesses",
            "--experiment",
            str(root),
            "--runtime",
            str(runtime),
        ],
        cwd=REPO,
        env=env,
        check=True,
    )


def trajectory_generation_environment(env, plan, fixed, execution):
    env = dict(env)
    env["RSI_TRAJECTORY_GENERATION_MULTIMODEL"] = "1" if plan in MULTIMODEL_PLANS else "0"
    env.pop("RSI_TRAJECTORY_GENERATION_ASSIGNMENT_FILE", None)
    if fixed:
        if plan not in MULTIMODEL_PLANS:
            raise ValueError("Fixed assignment requires a multimodel plan")
        env["RSI_TRAJECTORY_GENERATION_ASSIGNMENT_FILE"] = str(
            (execution / "trajectory_generation_model_assignment.json").resolve()
        )
    return env


def paired_assignment(tasks, execution, evaluation):
    """Persist one balanced draw per two evaluations (initial evaluation is 1)."""
    from rsi.multimodel import assignment, fixed_assignment

    if evaluation < 1:
        raise ValueError("Evaluation numbering starts at 1")
    group = (evaluation - 1) // 2 + 1
    path = execution / "trajectory_generation_model_assignments" / f"group_{group:03d}.json"
    history = []
    for number in (2 * group - 1, 2 * group):
        manifest = execution.parent / f"Iteration_{number}/Rollouts/train/manifest.json"
        if manifest.exists():
            route = read(manifest).get("model_assignment")
            if route is None:
                raise ValueError("Paired assignment requires multimodel history")
            history.append(route)
    if history and any(route != history[0] for route in history):
        raise ValueError("Assignments differ within an evaluation pair")
    saved = history[0] if history else None
    # Recover recorded groups before drawing anything. Never redraw on resume.
    if saved is None and not path.exists() and group > 1:
        previous = read(
            execution / "trajectory_generation_model_assignments" / f"group_{group - 1:03d}.json"
        )
        saved = assignment(tasks)
        while saved["task_models"] == previous["task_models"]:
            saved = assignment(tasks)
    fixed_assignment(tasks, path, saved)
    return path.resolve()


def use_paired_assignment(tasks, execution, evaluation, env):
    path = str(paired_assignment(tasks, execution, evaluation))
    env["RSI_TRAJECTORY_GENERATION_ASSIGNMENT_FILE"] = path
    os.environ["RSI_TRAJECTORY_GENERATION_ASSIGNMENT_FILE"] = path


def bind_initial_multimodel_runtime(root, expected):
    """Bind a completed initialization before its first rollout; retain provenance."""
    meta_path = root / "experiment.json"
    meta = read(meta_path)
    before = meta["fixed_runtime"]
    if before == expected:
        return
    if not (root / "Initial/skill_induction_generation.json").is_file() or any(
        root.glob("Iteration_*")
    ):
        raise ValueError("Cannot rebind an experiment after rollouts/evolution have started")

    def stable(value):
        value = dict(value)
        value.pop("hash", None)
        value.pop("runtime_code_hash", None)
        value["config"] = dict(value["config"])
        value["config"].pop("trajectory_generation_sampling", None)
        # Authorized default increase is allowed only before the first rollout.
        if (
            before["config"].get("task_timeout") == 1800
            and expected["config"].get("task_timeout") == 3600
        ):
            value["config"].pop("task_timeout", None)
        return value

    from rsi.multimodel import SPEC

    if (
        stable(before) != stable(expected)
        or before["config"].get("trajectory_generation_sampling") not in (None, SPEC)
        or expected["config"].get("trajectory_generation_sampling") != SPEC
    ):
        raise ValueError(
            "Initial multimodel binding cannot change tasks, models, budgets or solver assets"
        )
    write(
        root / "Execution/initial_multimodel_binding.json",
        {
            "kind": "initialization-only-multimodel-binding-v1",
            "before": before,
            "after": expected,
            "reason": "Explicit fixed multimodel plan, before any rollout; initialization retained",
            "initial_policy_hash": read(root / "Initial/skill_induction_generation.json")[
                "policy_hash"
            ],
        },
    )
    meta["fixed_runtime"] = expected
    write(meta_path, meta)


def main():
    from rsi.common import storage_root

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", choices=tuple(PLAN_ROUNDS), default="dual_level")
    parser.add_argument(
        "--fixed-model-assignment",
        action="store_true",
        default=True,
        help="Reuse one task/model assignment across this multimodel experiment",
    )
    parser.add_argument(
        "--model-assignment-period",
        type=int,
        choices=(0, 2),
        default=0,
        help="0: keep existing routing behavior; 2: redraw every two Trajectory Generation evaluations, including initialization",
    )
    parser.add_argument(
        "--experiment",
        default="current",
        help="Experiment name; defaults to the published current experiment",
    )
    parser.add_argument(
        "--runtime-root", type=Path, help="Source runtime; auto-detect existing frozen runtime"
    )
    parser.add_argument(
        "--updates",
        type=int,
        choices=range(1, 6),
        help="Explicit total updates; permits extending the same plan only",
    )
    parser.add_argument(
        "--wait-for-completion",
        action="store_true",
        help="Wait for the active launcher; continue only if it completed successfully",
    )
    parser.add_argument("--workers", type=int, default=12)
    parser.add_argument("--reflection-workers", type=int, default=20)
    args = parser.parse_args()
    if args.model_assignment_period:
        if args.plan not in MULTIMODEL_PLANS:
            parser.error("--model-assignment-period requires a multimodel plan")
        args.fixed_model_assignment = True
    if args.fixed_model_assignment and args.plan not in MULTIMODEL_PLANS:
        parser.error("--fixed-model-assignment requires a multimodel plan")
    if not re.fullmatch(r"[A-Za-z0-9_-]+", args.experiment):
        parser.error("experiment must be a single directory name")
    if not 1 <= args.workers <= 36 or not 1 <= args.reflection_workers <= 36:
        parser.error("workers must be between 1 and 36")
    if args.experiment == "current":
        args.experiment = read(storage_root(REPO) / "results/rsi/current/experiment.json")[
            "experiment"
        ]
    root = storage_root(REPO) / "artifacts/rsi_work" / args.experiment
    execution = root / "Execution"
    execution.mkdir(parents=True, exist_ok=True)
    # Same lock as the existing detached launcher. Never compete with it.
    with (execution / "launch.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | (0 if args.wait_for_completion else fcntl.LOCK_NB))
        if args.wait_for_completion:
            previous = read(execution / "plan_status.json")
            if previous.get("state") != "complete":
                raise RuntimeError(
                    "Previous launcher did not complete; inspect its failure before continuing"
                )
        run(args, root, execution, lock.fileno())


def run(args, root, execution, lock_fd):
    from rsi.common import storage_root
    from rsi.training_contract import (
        TRAINING_DATASET,
        TRAINING_SELECTION,
        evolution_tasks,
        is_evolution_split,
    )
    from rsi.model_credentials import DEFAULT_MODEL
    from rsi.multimodel import SPEC

    assignment_period = getattr(args, "model_assignment_period", 0)
    baseline_manifest = root / "Iteration_1/Rollouts/train/manifest.json"
    if baseline_manifest.exists() and not is_evolution_split(read(baseline_manifest)):
        raise ValueError("This run used another task split. Start a new 33-task experiment.")
    tasks = evolution_tasks()
    rounds = PLAN_ROUNDS[args.plan]
    if args.updates is not None:
        rounds = args.updates
    plan = {
        "schema": 1,
        "plan": args.plan,
        "updates": rounds,
        "objectives": [objective(args.plan, i) for i in range(1, rounds + 1)],
        "solver": os.environ.get("RSI_MODEL", DEFAULT_MODEL),
        "evolver": os.environ.get("RSI_EVOLUTION_MODEL", DEFAULT_MODEL),
        "training_dataset": TRAINING_DATASET,
        "training_selection": TRAINING_SELECTION,
        "training_tasks": len(tasks),
    }
    if args.plan in MULTIMODEL_PLANS:
        plan["trajectory_generation_sampling"] = dict(SPEC)
        if args.workers != 12:
            raise ValueError(
                "Multimodel Trajectory Generation uses four workers per model (12 total)"
            )
    if args.fixed_model_assignment:
        plan["trajectory_generation_assignment_scope"] = (
            "evaluation_pair" if assignment_period else "experiment"
        )
        if assignment_period:
            plan["trajectory_generation_assignment_period"] = assignment_period
    plan_path = execution / "experiment_plan.json"
    if plan_path.exists():
        saved_plan = read(plan_path)
        if saved_plan != plan:
            if not is_plan_extension(saved_plan, plan):
                raise ValueError(
                    "Saved experiment plan differs; resume requires unchanged settings and an unchanged objective prefix"
                )
            write(
                execution / f"plan_transition_{time.time_ns()}.json",
                {
                    "before": saved_plan,
                    "after": plan,
                    "reason": "Compatible resume: unchanged settings and objective prefix",
                },
            )
            write(plan_path, plan)
    else:
        # Unlabelled existing updates used the original objective. Never relabel
        # existing task-priority evidence as efficiency-priority evidence.
        if args.plan in EFFICIENCY_PLANS:
            for i in range(4, 6):
                folder = root / f"Iteration_{i}"
                if any(
                    (folder / name).exists()
                    for name in (
                        ".evolution_work",
                        "trajectory_reflection_result.json",
                        "evolution_result.json",
                        "candidate",
                    )
                ):
                    raise ValueError(
                        "Existing update >=4 has no efficiency plan; use a separate experiment"
                    )
        if (root / f"Iteration_{rounds + 1}/evolution_result.json").exists():
            raise ValueError("Experiment has already evolved beyond this plan")
        write(plan_path, plan)
    runtime = execution / "plan_runtime"
    saved_status = execution / "plan_status.json"
    public_meta = storage_root(REPO) / "results/rsi/current/experiment.json"
    if (
        saved_status.exists()
        and read(saved_status).get("state") == "complete"
        and read(saved_status).get("completed_updates") == rounds
        and public_meta.exists()
        and read(public_meta).get("experiment") == args.experiment
    ):
        # A completed, relocated experiment needs publication checks, not a restart
        # through its old absolute runtime-transition paths.
        publish_harnesses(root, runtime)
        print("Experiment already complete; published harnesses verified.", flush=True)
        return
    if not runtime.exists():
        frozen = execution / "frozen_runtime.json"
        source = args.runtime_root or (
            Path(read(frozen)["runtime_root"]) if frozen.exists() else REPO
        )
        snapshot(source.resolve(), runtime)
    if not (runtime / "src/rsi/runtime/training_contract.py").is_file():
        raise ValueError(
            "Saved runtime lacks the training contract. Start a new experiment with the current runtime."
        )
    env = dict(
        os.environ,
        RSI_METHOD="foamrsi",
        RSI_MODEL=plan["solver"],
        RSI_EVOLUTION_MODEL=plan["evolver"],
        PYTHONPATH=str(runtime / "src"),
        PYTHONUNBUFFERED="1",
    )
    env = trajectory_generation_environment(env, args.plan, args.fixed_model_assignment, execution)
    if args.fixed_model_assignment:
        if "def fixed_assignment(" not in (runtime / "src/rsi/runtime/multimodel.py").read_text():
            raise ValueError(
                "Saved runtime lacks fixed assignment support; use a fresh experiment runtime"
            )
    status = {
        "plan": args.plan,
        "pid": os.getpid(),
        "state": "running",
        "updates": rounds,
        "started_at": time.time(),
    }

    def stage(label, module, *arguments):
        status.update(stage=label, heartbeat=time.time())
        write(execution / "plan_status.json", status)
        print(label, flush=True)
        with (execution / ("plan_" + label + ".log")).open("a") as log:
            process = subprocess.Popen(
                [sys.executable, "-u", "-m", module, *arguments],
                cwd=runtime,
                env=env,
                stdout=log,
                stderr=subprocess.STDOUT,
                pass_fds=(lock_fd,),
            )
            status["child_pid"] = process.pid
            while process.poll() is None:
                status["heartbeat"] = time.time()
                write(execution / "plan_status.json", status)
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    pass
            status.pop("child_pid", None)
            if process.returncode:
                raise RuntimeError(label + " failed; see " + str(log.name))

    try:
        set_objective(runtime, ORIGINAL)
        if not (root / "Initial/skill_induction_generation.json").exists():
            stage(
                "prepare",
                "rsi.prepare",
                "--experiment",
                args.experiment,
                "--workers",
                str(args.workers),
            )
        # Use the pinned runtime for every validation, including completed work.
        os.environ.update(env)
        sys.path.insert(0, str(runtime / "src"))
        from rsi.common import config
        from rsi.runtime_transition import validate_experiment, validate_rollout
        from rsi.rollout_health import rollout_issues

        if args.fixed_model_assignment:
            from rsi.runtime_identity import fingerprint
            from rsi.multimodel import fixed_assignment

            if assignment_period:
                use_paired_assignment(tasks, execution, 1, env)
            else:
                fixed_assignment(tasks, execution / "trajectory_generation_model_assignment.json")
            # An audited retry-only migration is validated below; initialization
            # binding must not replace an experiment that already has rollouts.
            if not (root / "task_retry_transition.json").exists():
                bind_initial_multimodel_runtime(root, fingerprint(config()))
        validate_experiment(root, config())
        meta = read(root / "experiment.json")
        if meta.get("evolution_model") != plan["evolver"]:
            raise ValueError("Existing experiment uses a different evolution model")
        meta.update(requested_updates=rounds, early_stopping_enabled=False)
        write(root / "experiment.json", meta)
        baseline = root / "Iteration_1/Rollouts/train"
        if (
            not (baseline / "summary.json").exists()
            or read(baseline / "summary.json").get("total") != plan["training_tasks"]
        ):
            stage(
                "initial_trajectory_generation",
                "rsi.cli",
                "generate-trajectories",
                "--method",
                "foamrsi",
                "--dataset",
                TRAINING_DATASET,
                "--scaffold",
                "miniswe",
                "--policy",
                str(root / "Initial/.policy"),
                "--run-id",
                args.experiment + "/Iteration_1/Rollouts/train",
                "--workers",
                str(args.workers),
            )
        from rsi.training_contract import validate_training_manifest

        baseline_manifest = read(baseline / "manifest.json")
        validate_training_manifest(baseline_manifest)
        validate_rollout(baseline_manifest, config(), root)
        if rollout_issues(baseline):
            raise ValueError(
                "Initial evaluation has infrastructure failures; repair before evolution"
            )
        write(
            root / "Iteration_1/trajectory_generation_metrics.json", read(baseline / "summary.json")
        )
        publish_harnesses(root, runtime)
        from rsi.cycles import validate_cycle

        for i in range(1, rounds + 1):
            if assignment_period:
                use_paired_assignment(tasks, execution, i + 1, env)
            marker = root / f"Iteration_{i}/cycle_status.json"
            if marker.exists() and read(marker).get("stage") == "complete":
                validate_cycle(root, i)
                publish_harnesses(root, runtime)
                status["completed_updates"] = i
                write(execution / "plan_status.json", status)
                continue
            set_objective(runtime, objective(args.plan, i))
            # cycles validates all completed predecessors and resumes the current
            # supervisor. Each update includes its successor's full Trajectory Generation.
            stage(
                f"update_{i}",
                "rsi.cycles",
                "--experiment",
                args.experiment,
                "--rounds",
                str(i),
                "--workers",
                str(args.workers),
                "--reflection-workers",
                str(args.reflection_workers),
            )
            result = read(root / "cycles_result.json")
            if result.get("stage") != "complete" or result.get("completed_rounds") != i:
                raise RuntimeError("Requested measured update did not complete")
            status["completed_updates"] = i
            publish_harnesses(root, runtime)
        # Correct the legacy report's hard-coded four-update description locally.
        report = root / "RESULTS.md"
        if report.exists():
            report.write_text(
                report.read_text().replace(
                    "explicitly runs four updates", f"explicitly runs {rounds} updates"
                )
            )
        status.update(
            state="complete", stage="complete", final_trajectory_generation_iteration=rounds + 1
        )
    except BaseException as error:
        status.update(state="failed", error=str(error))
        raise
    finally:
        status["finished_at"] = time.time()
        write(execution / "plan_status.json", status)


if __name__ == "__main__":
    main()
