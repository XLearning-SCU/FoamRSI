import hashlib
import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def storage_root(root):
    """Locate workspace relative to code, including frozen runtimes."""
    root = Path(root).resolve()
    for candidate in (root, *root.parents):
        if (candidate / "data/test.jsonl").is_file():
            return (candidate / "data").resolve().parent
    return root


DEFAULT_KEY_FILE = storage_root(ROOT) / "key"
DATASETS = ("test",)


def read(path):
    return json.loads(Path(path).read_text())


def write(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n")
    temp.replace(path)


def digest(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()


def config(path=None):
    config_file = Path(path or ROOT / "config/default.json").resolve()
    result = read(config_file)
    for key in ("cases", "cc_binary"):
        value = result.get(key)
        if value and not Path(value).is_absolute():
            result[key] = str((config_file.parent / value).resolve())
    for key, env in [
        ("cases", "RSI_CASES"),
        ("cc_binary", "RSI_CC_BINARY"),
        ("model", "RSI_MODEL"),
        ("docker_bin", "DOCKER_BIN"),
        ("docker_host", "DOCKER_HOST"),
    ]:
        result[key] = os.getenv(env, result[key])
    method = os.getenv("RSI_METHOD", "foamrsi")
    # New RSI runs use one hour per task; explicit configs retain their budgets.
    if path is None and method == "foamrsi":
        result["task_timeout"] = 3600
    if method == "foamrsi":
        result["history_mode"] = os.getenv("RSI_HISTORY_MODE", result.get("history_mode", "recent"))
        if result["history_mode"] not in {"recent", "full"}:
            raise ValueError("FoamRSI history mode must be recent or full")
        result.setdefault("history_trigger_tokens", 24000)
        result.pop("history_summary_tokens", None)
    if os.getenv("RSI_TRAJECTORY_GENERATION_MULTIMODEL") == "1":
        from rsi.multimodel import SPEC

        result["trajectory_generation_sampling"] = dict(SPEC)
    elif os.getenv("RSI_TRAJECTORY_GENERATION_MULTIMODEL") == "0":
        result.pop("trajectory_generation_sampling", None)
    return result


def _key_section(section):
    path = DEFAULT_KEY_FILE
    try:
        item = read(path)[section]
        base, key = item["base_url"], item["api_key"]
        if (
            not isinstance(base, str)
            or not base.startswith("https://")
            or not isinstance(key, str)
            or not key.strip()
        ):
            raise ValueError()
    except (OSError, ValueError, KeyError, TypeError):
        raise ValueError(f"Missing or invalid {section} credential in {path}") from None
    return base.rstrip("/").removesuffix("/v1"), key.strip()


def credentials(model=None):
    """Generation credentials from the shared workspace key file."""
    from rsi.model_credentials import DEFAULT_MODEL, resolve_generation_credentials

    return resolve_generation_credentials(model or os.getenv("RSI_MODEL", DEFAULT_MODEL), root=ROOT)


def embedding_credentials():
    """Embedding uses theta independently of generation credentials."""
    key = os.getenv("RSI_EMBEDDING_API_KEY") or os.getenv("THETA_API_KEY")
    if key:
        base = (
            os.getenv("RSI_EMBEDDING_BASE_URL")
            or os.getenv("THETA_BASE_URL")
            or _key_section("theta")[0]
        )
    else:
        base, key = _key_section("theta")
        base = os.getenv("RSI_EMBEDDING_BASE_URL") or os.getenv("THETA_BASE_URL") or base
    return base.rstrip("/").removesuffix("/v1"), key


def safe_path(root, relative):
    root = Path(root).resolve()
    dest = (root / relative).resolve()
    if not dest.is_relative_to(root) or dest == root:
        raise ValueError(f"Unsafe path: {relative}")
    return dest


def dataset(name, selection="full"):
    if name not in DATASETS or selection not in ("full", "subset"):
        raise ValueError(f"Unsupported dataset or selection: {name}/{selection}")
    tasks = {}
    data_dir = storage_root(ROOT) / "data"
    with (data_dir / "test.jsonl").open(encoding="utf-8") as records:
        for line in records:
            task = json.loads(line)
            key = task.pop("task_id")
            if key in tasks:
                raise ValueError(f"Duplicate task: {key}")
            tasks[key] = task
    if len(tasks) != 110:
        raise ValueError("Expected all 110 FoamBench tasks")
    keys = tasks.keys()
    if selection == "subset":
        # Keep one copy of each task and share its reference cache across both splits.
        ids = read(data_dir / "evolution_ids.json")
        if not isinstance(ids, list) or len(ids) != 33 or not all(isinstance(k, str) for k in ids):
            raise ValueError("Expected a list of 33 evolution task IDs")
        subset = set(ids)
        if len(subset) != 33 or not subset.issubset(tasks):
            raise ValueError("Evolution IDs must be unique and present in FoamBench")
        keys = subset
    return {key: tasks[key] for key in sorted(keys)}


def slug(key):
    import re

    return re.sub(r"[^A-Za-z0-9_.-]", "_", key)


def cc_limits(cfg):
    return {
        "max_output_tokens": cfg.get("cc_max_output_tokens", 16384),
        "context_tokens": cfg.get("cc_context_tokens", 128000),
        "compact_tokens": cfg.get("cc_compact_tokens", 96000),
        "max_turns": cfg.get("cc_max_turns", 80),
    }


def cc_environment(cfg, *, auto_compact=True):
    limits = cc_limits(cfg)
    environment = {
        "CLAUDE_CODE_ATTRIBUTION_HEADER": "0",
        "CLAUDE_CODE_MAX_OUTPUT_TOKENS": str(limits["max_output_tokens"]),
        "CLAUDE_CODE_MAX_CONTEXT_TOKENS": str(limits["context_tokens"]),
    }
    if not auto_compact:
        return environment | {"DISABLE_AUTO_COMPACT": "1", "DISABLE_COMPACT": "1"}
    # Installed CC computes its percentage against window minus min(output, 20k).
    effective = limits["context_tokens"] - min(limits["max_output_tokens"], 20000)
    if not 0 < limits["compact_tokens"] <= effective - 13000:
        raise ValueError("CC compact threshold leaves insufficient output/summary reserve")
    return environment | {
        "CLAUDE_CODE_AUTO_COMPACT_WINDOW": str(limits["context_tokens"]),
        "CLAUDE_AUTOCOMPACT_PCT_OVERRIDE": str(100 * limits["compact_tokens"] / effective),
    }
