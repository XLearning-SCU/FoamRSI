"""Freeze solving conditions across rollouts; policy/evolution prompts may evolve."""

import os
import subprocess
from rsi.common import ROOT, dataset, digest

TASK_PATHS = {
    "root": "/workspace/task",
    "prompt": "/workspace/task/prompt.txt",
    "case": "/workspace/task/case",
    "agent": "/workspace/task/agent",
}
CONFIG_KEYS = (
    "model",
    "temperature",
    "max_turns",
    "task_timeout",
    "command_timeout",
    "observation_chars",
    "context_tokens",
    "max_output_tokens",
    "image",
    "cases",
    "history_mode",
    "history_trigger_tokens",
    "runtime_operations",
    "precopy_tutorial",
)
AGENT_ID = "foamrsi-miniswe-native-tools-v1"


def fingerprint(cfg, name=None, selection=None):
    # Implicit fingerprints belong to evolution. Evaluators pass their own split.
    from rsi.training_contract import TRAINING_DATASET, TRAINING_SELECTION

    if name is None:
        name = TRAINING_DATASET
        if selection is None:
            selection = TRAINING_SELECTION
    elif selection is None:
        selection = "full"
    files = sorted((ROOT / "src/rsi").rglob("*.py")) + sorted(
        (ROOT / "src/minisweagent").rglob("*.py")
    )
    files += [ROOT / "config/baseline_prompt.txt", ROOT / "config/openfoam_env.sh"]
    sources = {p.relative_to(ROOT).as_posix(): p.read_text() for p in files}
    assets = None
    if cfg.get("runtime_operations") == "aligned_1020":
        from rsi.staging import asset_fingerprint

        assets = asset_fingerprint()
    image = subprocess.run(
        [cfg["docker_bin"], "image", "inspect", cfg["image"], "--format", "{{.Id}}"],
        env=dict(os.environ, DOCKER_HOST=cfg["docker_host"]),
        capture_output=True,
        text=True,
        timeout=15,
        check=True,
    ).stdout.strip()
    if not image.startswith("sha256:"):
        raise ValueError("Cannot identify the fixed execution image")
    value = {
        "schema": "rsi-fixed-runtime-v1",
        "agent": AGENT_ID,
        "config": {key: cfg.get(key) for key in CONFIG_KEYS},
        "paths": TASK_PATHS,
        "runtime_code_hash": digest(sources),
        "image_id": image,
        "dataset": name,
        "selection": selection,
        "task_hash": digest(dataset(name, selection)),
        "runtime_assets_hash": assets,
    }
    if cfg.get("trajectory_generation_sampling") is not None:
        value["config"]["trajectory_generation_sampling"] = cfg["trajectory_generation_sampling"]
    return value | {"hash": digest(value)}


def validate_rollout(meta, cfg):
    expected = fingerprint(cfg)
    if meta.get("fixed_runtime") != expected:
        raise ValueError(
            "Fixed solving configuration changed or is missing; start a new experiment/rollout"
        )
    if meta.get("agent") != AGENT_ID or meta.get("task_paths") != TASK_PATHS:
        raise ValueError("Rollout agent or task paths differ from the frozen runtime")
    actual_config = {k: meta.get("config", {}).get(k) for k in CONFIG_KEYS}
    if meta.get("config", {}).get("trajectory_generation_sampling") is not None:
        actual_config["trajectory_generation_sampling"] = meta["config"][
            "trajectory_generation_sampling"
        ]
    from rsi.multimodel import validate_assignment

    validate_assignment(meta)
    if actual_config != expected["config"]:
        raise ValueError("Rollout model or execution budgets differ from the frozen runtime")
    if meta.get("task_hash") != expected["task_hash"]:
        raise ValueError("Rollout task content differs from the frozen dataset")
    from rsi.training_contract import is_evolution_split

    if not is_evolution_split(meta):
        raise ValueError("Evolution requires the complete training dataset")
    return expected
