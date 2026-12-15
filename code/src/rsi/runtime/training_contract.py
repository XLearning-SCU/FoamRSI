"""Training-evidence contract for the FoamBench evolution set."""

from rsi.common import dataset, digest

TRAINING_DATASET = "test"
TRAINING_SELECTION = "subset"


def evolution_tasks():
    return dataset(TRAINING_DATASET, TRAINING_SELECTION)


def is_evolution_split(manifest):
    return (
        manifest.get("dataset") == TRAINING_DATASET
        and manifest.get("selection") == TRAINING_SELECTION
    )


def validate_training_manifest(manifest):
    tasks = evolution_tasks()
    keys = manifest.get("tasks", [])
    if not is_evolution_split(manifest) or len(keys) != len(tasks) or set(keys) != set(tasks):
        raise ValueError("FoamRSI requires all 33 FoamBench evolution tasks; use a new rollout")
    if manifest.get("task_hash") != digest(tasks):
        raise ValueError("FoamRSI training data changed; use a new experiment/rollout")
    return tasks
