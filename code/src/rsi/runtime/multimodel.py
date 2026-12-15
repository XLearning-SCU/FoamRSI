"""Balanced, persisted Trajectory Generation routing; one solver model per task."""

import fcntl
import random
import secrets
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import ExitStack
from pathlib import Path

from rsi.common import digest, read, slug, write
from rsi.model_credentials import DEFAULT_MODEL

MODELS = (DEFAULT_MODEL, "glm-5.3", "qwen3.8-max")
SPEC = {"mode": "balanced_random_v1", "models": list(MODELS), "workers_per_model": 4}


def assignment(tasks, saved=None):
    """Reuse the saved seed/map on resume; reject changed membership or routing."""
    keys = sorted(tasks)
    if not keys:
        raise ValueError("Multimodel Trajectory Generation needs tasks")
    seed = saved["seed"] if saved is not None else secrets.randbits(63)
    rng = random.Random(seed)
    rng.shuffle(keys)
    models = list(MODELS)
    rng.shuffle(models)
    mapping = {key: models[i % len(models)] for i, key in enumerate(keys)}
    result = {
        "schema": 1,
        "seed": seed,
        "task_hash": digest(tasks),
        "spec": SPEC,
        "task_models": mapping,
    }
    if saved is not None and saved != result:
        raise ValueError("Saved multimodel task assignment differs from tasks or routing")
    return result


def fixed_assignment(tasks, path, saved=None, *, dry=False):
    """Persist one balanced route per experiment; refuse changed tasks or resumes."""
    path = Path(path)

    def resolve():
        # Reconstruct a missing experiment file from recorded rounds, never
        # silently draw a new assignment after an earlier round has run.
        history = []
        if path.parent.name == "Execution":
            for manifest in sorted(
                path.parent.parent.glob("Iteration_*/Rollouts/train/manifest.json")
            ):
                route = read(manifest).get("model_assignment")
                if route is None:
                    raise ValueError(
                        "Cannot mix single-model history with fixed multimodel assignment"
                    )
                history.append(route)
        shared = read(path) if path.exists() else (history[0] if history else saved)
        result = assignment(tasks, shared)
        if any(route != result for route in history) or (saved is not None and saved != result):
            raise ValueError("Rollout assignment differs from fixed experiment assignment")
        return result

    if dry:
        return resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        result = resolve()
        if not path.exists():
            write(path, result)
        return result


def validate_assignment(meta):
    cfg = meta.get("config", {})
    routing = meta.get("model_assignment")
    if cfg.get("trajectory_generation_sampling") is None:
        if routing is not None:
            raise ValueError("Unexpected multimodel assignment")
        return
    if cfg["trajectory_generation_sampling"] != SPEC or routing is None:
        raise ValueError("Missing or unsupported multimodel assignment")
    mapping = routing.get("task_models", {})
    counts = Counter(mapping.values())
    sizes = [counts[m] for m in MODELS]
    if (
        set(mapping) != set(meta["tasks"])
        or set(counts) - set(MODELS)
        or max(sizes) - min(sizes) > 1
        or routing.get("spec") != SPEC
        or routing.get("task_hash") != meta["task_hash"]
    ):
        raise ValueError("Invalid multimodel task assignment")


def run_tasks(
    cfg, name, tasks, scaffold, experiment, policy, routing, run_one, gateway_factory, summarize
):
    """Separate model pools guarantee at most four concurrent tasks per model."""
    rows = []
    with ExitStack() as stack:
        gateways = {}
        # Construct all gateways (and resolve credentials) before submitting work.
        for model in MODELS:
            gateway = gateway_factory(
                model=model,
                temperature=cfg.get("temperature", 0.6),
                max_output_tokens=cfg["max_output_tokens"],
                context_tokens=cfg["context_tokens"],
            )
            stack.callback(gateway.server_close)
            stack.callback(gateway.shutdown)
            gateways[model] = gateway
        pools = {model: stack.enter_context(ThreadPoolExecutor(max_workers=4)) for model in MODELS}

        def one(key, task, model):
            task_cfg = dict(cfg, model=model, workers=4)
            out = experiment / slug(key)
            # The persisted assignment and runtime config must agree, including retries.
            if (out / "runtime/limits.json").exists():
                if read(out / "runtime/limits.json").get("model") != model:
                    raise ValueError("Existing task used another solver model: " + key)
            row = run_one(task_cfg, name, key, task, scaffold, out, gateways[model], policy)
            row = dict(row, model=model)
            write(out / "status.json", row)
            return row

        futures = []
        for key, task in tasks.items():
            model = routing["task_models"][key]
            futures.append(pools[model].submit(one, key, task, model))
        for future in as_completed(futures):
            rows.append(future.result())
            write(experiment / "progress.json", summary(rows, summarize))
    result = summary(rows, summarize)
    write(experiment / "summary.json", result)
    return result


def summary(rows, summarize):
    return summarize(rows) | {
        "by_model": {
            model: summarize([row for row in rows if row["model"] == model]) for model in MODELS
        }
    }
