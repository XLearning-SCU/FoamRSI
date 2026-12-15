"""Only baseline/ and rsi/ are public results; generation state lives in artifacts."""

import re
from pathlib import Path
from rsi.common import read, safe_path, storage_root


def current(root):
    return storage_root(root) / "results/rsi/current"


def experiment_work(root, name=None):
    if not name or name == "current":
        meta = current(root) / "experiment.json"
        if not meta.exists():
            raise ValueError("No current RSI result; specify --experiment to initialize")
        name = read(meta)["experiment"]
    if not re.fullmatch(r"[A-Za-z0-9_-]+", name):
        raise ValueError("Invalid experiment name")
    return safe_path(storage_root(root) / "artifacts/rsi_work", name)


def rollout_path(root, run_id, policy=False):
    parts = Path(run_id).parts
    if (
        len(parts) == 4
        and re.fullmatch(r"Iteration_\d+", parts[1])
        and parts[2:] == ("Rollouts", "train")
    ):
        return safe_path(experiment_work(root, parts[0]), "/".join(parts[1:]))
    if parts[:3] == ("rsi", "current", "evaluations"):
        return safe_path(storage_root(root) / "results", run_id)
    if policy:
        return safe_path(current(root) / "evaluations", run_id)
    if parts and parts[0] == "baseline":
        return safe_path(storage_root(root) / "results", run_id)
    return safe_path(storage_root(root) / "results/baseline", run_id)
