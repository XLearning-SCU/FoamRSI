"""Explicit, experiment-scoped accounting migration; retain historical rollout identity."""

from pathlib import Path
from rsi.common import digest, read
from rsi.runtime_identity import fingerprint, validate_rollout as strict_validate


def historical_baseline(root, metrics):
    """Reused evidence may inform reflection without becoming a runtime control."""
    if (Path(root) / "historical_baseline_reuse.json").is_file():
        return dict(
            metrics,
            comparison_excluded_reason=read(Path(root) / "historical_baseline_reuse.json").get(
                "reason", "Historical baseline reused as reflection evidence"
            ),
        )
    return metrics


def validate_historical_baseline(meta, expected, root):
    root = Path(root).resolve()
    record = read(root / "historical_baseline_reuse.json")
    copied = root / "Iteration_1/Rollouts/train/manifest.json"
    stable = lambda value: {
        k: v for k, v in value.items() if k not in {"runtime_code_hash", "hash"}
    }
    if (
        record.get("kind") != "historical-baseline-evidence-v1"
        or record.get("experiment_root") != str(root)
        or record.get("after") != expected
        or not record.get("authorization")
        or record.get("before") != meta.get("fixed_runtime")
        or stable(record["before"]) != stable(expected)
        or digest(meta) != record.get("manifest_hash")
        or not copied.is_file()
        or digest(read(copied)) != record["manifest_hash"]
        or record.get("comparable") is not False
    ):
        raise ValueError("Historical baseline does not match the explicitly registered evidence")
    return record


def transition_for(root, expected):
    root = Path(root).resolve()
    path = root / "runtime_accounting_transition.json"
    if not path.is_file():
        raise ValueError("No authorized accounting transition for this experiment")
    record = read(path)
    if record.get("kind") != "usage-accounting-only-v1" or record.get("experiment_root") != str(
        root
    ):
        raise ValueError("Accounting transition has the wrong scope")
    before, after = record.get("before", {}), record.get("after", {})
    if after != expected or not record.get("authorization"):
        raise ValueError("Current runtime is not the authorized accounting version")
    stable = lambda value: {
        k: v for k, v in value.items() if k not in {"runtime_code_hash", "hash"}
    }
    if stable(before) != stable(after):
        raise ValueError("Accounting transition cannot change solving configuration or data")
    return record


def validate_rollout(meta, cfg, root):
    expected = fingerprint(cfg)
    if meta.get("fixed_runtime") == expected:
        return strict_validate(meta, cfg)
    retry = retry_transition(root, expected)
    if retry and digest(meta) in retry["historical_manifest_hashes"]:
        return strict_validate(dict(meta, fixed_runtime=expected), cfg)
    if validate_compatible_initial(meta, cfg, root):
        return expected
    if (Path(root) / "historical_baseline_reuse.json").is_file():
        validate_historical_baseline(meta, expected, root)
        # Other model/data/budget/path requirements remain strict. Preserve disk metadata.
        return strict_validate(dict(meta, fixed_runtime=expected), cfg)
    record = transition_for(root, expected)
    if meta.get("fixed_runtime") != record["before"] or digest(meta) not in record.get(
        "historical_manifest_hashes", []
    ):
        raise ValueError("Rollout is not registered as historical accounting evidence")
    # Validate all other constraints against current config; never rewrite the on-disk manifest.
    return strict_validate(dict(meta, fixed_runtime=expected), cfg)


def validate_experiment(root, cfg):
    expected = fingerprint(cfg)
    original = read(Path(root) / "experiment.json")["fixed_runtime"]
    retry = retry_transition(root, expected)
    if retry and original == retry["experiment_fixed_runtime"]:
        return expected
    if original != expected:
        record = transition_for(root, expected)
        if original != record["before"]:
            raise ValueError("Experiment does not match the authorized accounting transition")
    return expected


def validate_compatible_initial(meta, cfg, root):
    """Accept only the explicitly audited initial manifest; never bypass runtime checks globally."""
    root = Path(root).resolve()
    path = root / "initial_runtime_compatibility.json"
    if not path.is_file():
        return False
    record = read(path)
    expected = fingerprint(cfg)
    stable = lambda value: {
        k: v for k, v in value.items() if k not in {"runtime_code_hash", "hash"}
    }
    if (
        record.get("kind") != "audited-initial-runtime-compatibility-v1"
        or record.get("experiment_root") != str(root)
        or not record.get("authorization")
        or record.get("after") != expected
        or record.get("before") != meta.get("fixed_runtime")
        or record.get("manifest_hash") != digest(meta)
        or stable(record["before"]) != stable(expected)
    ):
        raise ValueError("Initial rollout does not match the narrowly audited compatibility record")
    strict_validate(dict(meta, fixed_runtime=expected), cfg)
    return True


def retry_transition(root, expected):
    """Authorize only the recorded per-task retry orchestration migration."""
    root = Path(root).resolve()
    path = root / "task_retry_transition.json"
    if not path.exists():
        return None
    record = read(path)
    stable = lambda value: {
        k: v for k, v in value.items() if k not in {"runtime_code_hash", "hash"}
    }
    if (
        record.get("kind") != "per-task-infra-retry-v1"
        or record.get("experiment_root") != str(root)
        or record.get("after") != expected
        or not record.get("authorization")
        or stable(record.get("before", {})) != stable(expected)
    ):
        raise ValueError("Invalid or stale per-task retry runtime migration")
    return record


def validate_retry_resume(existing, desired, cfg, root):
    expected = fingerprint(cfg)
    record = retry_transition(root, expected)
    stable = lambda value: {
        k: v for k, v in value.items() if k not in {"source_hash", "fixed_runtime"}
    }
    if (
        record is None
        or digest(existing) not in record["historical_manifest_hashes"]
        or desired.get("fixed_runtime") != expected
        or stable(existing) != stable(desired)
    ):
        raise ValueError("Run id already has different configuration")
    return strict_validate(dict(existing, fixed_runtime=expected), cfg)
