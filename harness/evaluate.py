"""Verify and evaluate the harness on FoamBench."""

import argparse
import hashlib
import json
import os
import re
import sys
from pathlib import Path


def digest(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()


def load_harness(folder):
    folder = Path(folder).resolve()
    meta = json.loads((folder / "harness.json").read_text())
    if meta.get("schema") != "foamrsi-evaluation-harness-v1" or meta.get("method") not in {
        "foamrsi"
    }:
        raise ValueError("Unsupported evaluation harness")
    policy = (folder / meta["policy"]).resolve()
    files = {
        p.relative_to(policy).as_posix(): p.read_text()
        for p in sorted(policy.rglob("*"))
        if p.is_file() and "__pycache__" not in p.parts and p.name != "manifest.json"
    }
    if digest(files) != meta["policy_hash"]:
        raise ValueError("Exported policy changed after publication")
    manifest = json.loads((policy / "manifest.json").read_text())
    if (
        manifest.get("hash") != meta["policy_hash"]
        or manifest.get("parent") != meta["parent_policy_hash"]
    ):
        raise ValueError("Exported policy manifest does not match the harness")
    runtime = (folder / meta["runtime"]).resolve()
    if digest(runtime_files(runtime)) != meta["runtime_hash"]:
        raise ValueError("Exported runtime changed after publication")
    cfg = json.loads((folder / "evaluation_config.json").read_text())
    if digest(cfg) != meta["config_hash"]:
        raise ValueError("Exported evaluation configuration changed after publication")
    if hashlib.sha256((folder / "evaluate.py").read_bytes()).hexdigest() != meta["entry_sha256"]:
        raise ValueError("Exported evaluation entry changed after publication")
    if hashlib.sha256((folder / "agent.py").read_bytes()).hexdigest() != meta["agent_sha256"]:
        raise ValueError("Solver agent changed after publication")
    if hashlib.sha256((folder / "solve.py").read_bytes()).hexdigest() != meta["solve_sha256"]:
        raise ValueError("Standalone solver changed after publication")
    return folder, meta, policy, runtime


def runtime_files(root):
    paths = list((root / "src").rglob("*.py"))
    paths += list((root / "runs/method").rglob("*.py"))
    paths += list((root / "runs/prompts").rglob("*.md"))
    paths += [root / "config/baseline_prompt.txt", root / "config/openfoam_env.sh"]
    return {
        p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(paths)
    }


def tutorial_cards(policy):
    """Read the short family sections from the exported guides once per run."""
    cards = {}
    for path in sorted((policy / "skills").glob("domain_*.md")):
        _, found, remainder = path.read_text().partition("## Staged tutorial inputs\n")
        if found:
            section = remainder.split("\n## ", 1)[0]
            for block in re.split(r"^### ", section, flags=re.MULTILINE)[1:]:
                family, _, body = block.partition("\n")
                cards[family.strip().casefold()] = body.strip()
    return cards


def with_tutorial_card(prompt, family, cards):
    text = cards.get((family or "").casefold())
    if text:
        return (
            prompt
            + f"\n\nInput checks for {family} (confirm the staged setup matches the task)\n{text}\n"
        )
    return prompt


def main():
    parser = argparse.ArgumentParser(description="Evaluate a FoamRSI harness")
    parser.add_argument("--dataset", default="test", choices=("test",), type=lambda s: s.removesuffix(".jsonl"))
    parser.add_argument("--run-id")
    parser.add_argument("--config", type=Path, help="Explicit configuration override")
    parser.add_argument("--workers", type=int)
    parser.add_argument("--task-timeout", type=int, default=3600)
    parser.add_argument("--history-mode", choices=["recent", "full"])
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument(
        "--verify-only",
        action="store_true",
        help="Check public artifact integrity without model or Docker access",
    )
    args = parser.parse_args()
    folder, meta, policy, runtime = load_harness(Path(__file__).parent)
    if args.verify_only:
        print(
            json.dumps(
                {
                    "verified": True,
                    "iteration": meta["iteration"],
                    "policy_hash": meta["policy_hash"],
                    "runtime_hash": meta["runtime_hash"],
                }
            )
        )
        return
    if not args.run_id:
        parser.error("--run-id is required for evaluation")
    os.environ["RSI_METHOD"] = meta["method"]
    os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(runtime / "src"))
    # Imports happen only after selecting the bundled runtime and method.
    from rsi.common import config
    from rsi.policy import validate_policy
    from rsi.runner import evaluate

    cfg = config(args.config or folder / "evaluation_config.json")
    for arg, key in [("workers", "workers"), ("task_timeout", "task_timeout")]:
        value = getattr(args, arg)
        if value is not None:
            if value < 1:
                parser.error(arg + " must be positive")
            cfg[key] = value
    if args.history_mode:
        cfg["history_mode"] = args.history_mode
    validate_policy(policy)
    cfg["evaluation_harness"] = {
        "path": str(folder),
        "iteration": meta["iteration"],
        "policy_hash": meta["policy_hash"],
        "runtime_hash": meta["runtime_hash"],
        "export_config_hash": meta["config_hash"],
        "entry_sha256": meta["entry_sha256"],
        "agent_sha256": meta["agent_sha256"],
    }
    # Old frozen evaluators also write new evaluations inside the public RSI tree.
    run_id = args.run_id
    if not Path(run_id).parts[:3] == ("rsi", "current", "evaluations"):
        run_id = "rsi/current/evaluations/" + run_id
    from rsi.staging import guidance as original_guidance

    cards = tutorial_cards(policy)

    def policy_guidance(route):
        guidance = original_guidance(route)
        if route.get("tutorial_staged"):
            guidance += (
                f"\nUse {route['tutorial_path']} as the staged source for audit_case_changes."
            )
        return with_tutorial_card(guidance, route.get("family"), cards)

    result = evaluate(
        cfg,
        args.dataset,
        "full",
        "miniswe",
        run_id,
        policy,
        args.dry_run,
        solver_script=folder / "agent.py",
        prompt_guidance=policy_guidance,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
