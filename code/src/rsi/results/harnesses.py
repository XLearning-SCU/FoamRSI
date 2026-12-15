from rsi.common import storage_root

"""Publish immutable per-iteration policies with an executable, pinned runtime."""
import argparse
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys

from rsi.common import ROOT, digest, read, write
from rsi.harness_entry import load_harness, runtime_files

SCHEMA = "foamrsi-evaluation-harness-v1"


def link(path, target):
    path, target = Path(path), Path(target)
    if path.exists() and not path.is_symlink():
        raise ValueError("Refusing to replace a real directory/file: " + str(path))
    temporary = path.with_name("." + path.name + ".next")
    if temporary.is_symlink():
        temporary.unlink()
    temporary.symlink_to(os.path.relpath(target, path.parent), target_is_directory=target.is_dir())
    temporary.replace(path)


def freeze_runtime(source, destination):
    source = Path(source).resolve()
    files = runtime_files(source)
    identity = digest(files)
    target = Path(destination) / identity
    if target.exists():
        if runtime_files(target) != files:
            raise ValueError("Previously published runtime changed: " + str(target))
        return target, identity
    temporary = target.with_name("." + identity + ".building")
    if temporary.exists():
        shutil.rmtree(temporary)
    temporary.mkdir(parents=True)
    try:
        shutil.copytree(
            source / "src", temporary / "src", ignore=shutil.ignore_patterns("__pycache__", "*.pyc")
        )
        for name in ("method", "prompts"):
            shutil.copytree(
                source / "runs" / name,
                temporary / "runs" / name,
                ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
            )
        (temporary / "config").mkdir()
        for name in ("baseline_prompt.txt", "openfoam_env.sh"):
            shutil.copy2(source / "config" / name, temporary / "config" / name)
        # Environment/data/credentials remain local dependencies, never copied into exports.
        for name in ("default.json",):
            if (source / "config" / name).exists():
                (temporary / "config" / name).symlink_to(
                    os.path.relpath((source / "config" / name).resolve(), temporary / "config")
                )
        for name in ("data", "assets", "artifacts", "results"):
            if (storage_root(source) / name).exists():
                (temporary / name).symlink_to(
                    os.path.relpath((storage_root(source) / name).resolve(), temporary),
                    target_is_directory=(storage_root(source) / name).is_dir(),
                )
        if runtime_files(temporary) != files:
            raise ValueError("Runtime changed during export")
        temporary.rename(target)
    except BaseException:
        shutil.rmtree(temporary, ignore_errors=True)
        raise
    return target, identity


def publish_harness(root, iteration, policy, runtime_root=ROOT, cfg=None, output=None):
    from rsi.policy import validate_policy, policy_hash

    root, policy = Path(root).resolve(), Path(policy).resolve()
    output = Path(output) if output is not None else storage_root(ROOT) / "results/rsi/current"
    validate_policy(policy)
    policy_id = policy_hash(policy)
    rollout = root / f"Iteration_{iteration + 1}/Rollouts/train"
    evaluation = read(rollout / "manifest.json") if (rollout / "manifest.json").exists() else None
    if evaluation and evaluation["policy_hash"] != policy_id:
        raise ValueError("Harness policy does not match its evaluation")
    if evaluation:
        cfg = evaluation["config"]
    elif cfg is None:
        from rsi.common import config

        cfg = config()
    cfg = {
        k: v
        for k, v in cfg.items()
        if k not in {"evaluation_harness", "trajectory_generation_sampling"}
    }
    cfg["model"] = "evaluation"
    cfg["history_trigger_tokens"] = 24000
    target = output / f"iteration_{iteration}"
    if target.exists():
        _, previous, _, runtime = load_harness(target)
        runtime_id = previous["runtime_hash"]
    else:
        runtime, runtime_id = freeze_runtime(
            runtime_root, storage_root(ROOT) / "artifacts/rsi_runtimes"
        )
    entry = Path(__file__).with_name("harness_entry.py")
    method = (
        read(root / "experiment.json").get("method", "foamrsi")
        if (root / "experiment.json").exists()
        else "foamrsi"
    )
    identity = {
        "schema": SCHEMA,
        "method": method,
        "iteration": iteration,
        "policy": "policy",
        "policy_hash": policy_id,
        "runtime": os.path.relpath(runtime.resolve(), target),
        "runtime_hash": runtime_id,
        "config_hash": digest(cfg),
        "entry_sha256": hashlib.sha256(entry.read_bytes()).hexdigest(),
    }
    if target.exists():
        if read(target / "harness.json") != identity:
            raise ValueError(
                "Published harness identity differs; use a new experiment: " + str(target)
            )
        load_harness(target)
    else:
        temporary = target.with_name("." + target.name + ".building")
        if temporary.exists():
            shutil.rmtree(temporary)
        temporary.mkdir(parents=True)
        try:
            shutil.copytree(
                policy, temporary / "policy", ignore=shutil.ignore_patterns("__pycache__", "*.pyc")
            )
            shutil.copy2(entry, temporary / "evaluate.py")
            write(temporary / "evaluation_config.json", cfg)
            write(temporary / "harness.json", identity)
            load_harness(temporary)
            temporary.rename(target)
        except BaseException:
            shutil.rmtree(temporary, ignore_errors=True)
            raise
    metrics = read(rollout / "summary.json") if (rollout / "summary.json").exists() else None
    write(
        target / "result.json",
        {
            "iteration": iteration,
            "metrics": metrics,
            "source_policy": str(policy),
            "evaluation": str(rollout) if evaluation else None,
            "historical_fixed_runtime": evaluation.get("fixed_runtime") if evaluation else None,
            "note": "Recorded metrics belong to the original rollout. The bundled runtime is the export-time frozen runtime; historical accounting/retry transitions remain recorded in the experiment.",
        },
    )
    if evaluation:
        tasks = [read(p) for p in sorted(rollout.glob("*/status.json"))]
        write(
            target / "evaluation.json", {"manifest": evaluation, "summary": metrics, "tasks": tasks}
        )
    (target / "README.md").write_text(
        f"# RSI harness: iteration {iteration}\n\n"
        "iteration_0 is initialization; iteration_N is the policy after N evolution updates.\n\n"
        "Contents: `policy/skills`, `policy/tools`, `harness.json`, `evaluation_config.json`, "
        "`evaluate.py`; fixed Python runtime stored under `artifacts/rsi_runtimes/`.\n\n"
        "Evaluate from any working directory:\n\n"
        f"```bash\npython {target}/evaluate.py --run-id evaluation/iteration_{iteration}\n```\n\n"
        "`--dry-run` validates inputs without model calls. Model and environment overrides use the existing RSI environment variables. "
        "Docker, the case library, data/reference assets and local credentials are required. "
        "The exported policy is an exact copy; tool defects are retained. "
        "See `result.json` and `evaluation.json` for original scores and usage gaps.\n"
    )
    return target


def export_experiment(root, runtime_root=ROOT, output=None):
    root = Path(root).resolve()
    output = Path(output) if output is not None else storage_root(ROOT) / "results/rsi/current"
    from rsi.policy import validate_policy, policy_hash

    policies = [(0, root / "Initial/.policy")]
    policies += sorted(
        (int(p.parent.name.split("_")[1]), p)
        for p in root.glob("Iteration_*/candidate")
        if (p.parent / "evolution_result.json").exists()
    )
    # Check every measured policy before archiving/replacing the public current.
    policies = [
        (i, p)
        for i, p in policies
        if p.is_dir() and (root / f"Iteration_{i + 1}/Rollouts/train/summary.json").exists()
    ]
    if not policies:
        raise ValueError("No completed evaluations to publish")
    for i, policy in policies:
        validate_policy(policy)
        manifest = read(root / f"Iteration_{i + 1}/Rollouts/train/manifest.json")
        if manifest["policy_hash"] != policy_hash(policy):
            raise ValueError("Harness policy does not match its evaluation")
    meta = (
        read(root / "experiment.json")
        if (root / "experiment.json").exists()
        else {"experiment": root.name}
    )
    if (output / "experiment.json").exists() and read(output / "experiment.json")[
        "experiment"
    ] != meta["experiment"]:
        previous = read(output / "experiment.json")["experiment"]
        archive = output.parent / "pre" / previous
        if archive.exists():
            raise ValueError("Historical result already exists: " + str(archive))
        archive.parent.mkdir(parents=True, exist_ok=True)
        output.rename(archive)
    output.mkdir(parents=True, exist_ok=True)
    write(output / "experiment.json", meta)
    rows = []
    for iteration, policy in policies:
        if not policy.is_dir():
            continue
        folder = publish_harness(root, iteration, policy, runtime_root, output=output)
        result = read(folder / "result.json")
        rows.append(
            {
                "iteration": iteration,
                "path": f"iteration_{iteration}",
                "policy_hash": read(folder / "harness.json")["policy_hash"],
                "metrics": result["metrics"],
            }
        )
    write(output / "results.json", {"schema": 1, "iterations": rows})
    lines = [
        "# FoamRSI harness results",
        "",
        "Iteration 0 is the initial harness. Iteration N follows N updates.",
        "",
        "| Harness | Passed | Success | Mean recorded tokens | Missing usage calls |",
        "|---|---:|---:|---:|---:|",
    ]
    for row in rows:
        m = row["metrics"]
        cells = (
            f"{m['passed']}/{m['total']} | {m['passed'] / m['total']:.2%} | {m['mean_tokens']:,.0f} | {m.get('usage_missing_calls', 0)}"
            if m
            else "pending | — | — | —"
        )
        lines.append(f"| [iteration_{row['iteration']}](iteration_{row['iteration']}/) | {cells} |")
    lines += [
        "",
        "`best` is an explicit manual selection when present; export/resume never overwrites it. "
        "Token counts with missing usage are lower bounds; training scores do not establish generalization.",
        "",
    ]
    lines += [
        "Each iteration includes per-task scores in `evaluation.json`. "
        "Run logs are under `code/artifacts/rsi_work/` and frozen runtimes under `code/artifacts/rsi_runtimes/`.",
        "",
    ]
    (output / "README.md").write_text("\n".join(lines))
    return rows


def pin_best(root, iteration, reason):
    root = Path(root).resolve()
    folder = root / f"iteration_{iteration}"
    _, meta, _, _ = load_harness(folder)
    link(root / "best", folder)
    write(
        root / "best_selection.json",
        {
            "selection": "manual",
            "iteration": iteration,
            "policy_hash": meta["policy_hash"],
            "harness": f"iteration_{iteration}",
            "reason": reason,
            "automatic_metric_selection": False,
        },
    )


def evaluate_harness(path, args, config_path=None):
    folder, _, _, _ = load_harness(path)
    command = [
        sys.executable,
        str(folder / "evaluate.py"),
        "--dataset",
        args.dataset,
        "--run-id",
        args.run_id,
    ]
    for key, value in [
        ("config", config_path),
        ("workers", args.workers),
        ("task-timeout", 3600 if args.task_timeout is None else args.task_timeout),
        ("history-mode", args.history_mode),
    ]:
        if value is not None:
            command += ["--" + key, str(value)]
    if args.dry_run:
        command.append("--dry-run")
    subprocess.run(command, check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--experiment", type=Path, required=True)
    parser.add_argument("--runtime", type=Path, default=ROOT)
    parser.add_argument("--pin-best", type=int)
    parser.add_argument("--output", type=Path, default=storage_root(ROOT) / "results/rsi/current")
    args = parser.parse_args()
    rows = export_experiment(args.experiment, args.runtime, output=args.output)
    if args.pin_best is not None:
        pin_best(args.output, args.pin_best, "Selected explicitly with --pin-best")
    print(f"Exported {len(rows)} harnesses under {args.output}")


if __name__ == "__main__":
    main()
