"""Separate finished-task averages from observed run and archived-attempt costs."""

import json
from pathlib import Path

from rsi.usage import collect_usage, cost_complete


def observed_costs(run):
    run = Path(run)
    generation = collect_usage(run.glob("*/api_calls/*"))
    embeddings = collect_usage(run.glob("*/embedding_calls/*"))
    prior_tokens = 0
    prior_complete = True
    warnings, seen = [], set()
    for status_path in run.glob("*/status.json"):
        status = json.loads(status_path.read_text())
        if status.get("tokens", 0) and not any(
            (status_path.parent / "api_calls").glob("*/usage.json")
        ):
            warnings.append(
                "Recorded task tokens exist but raw usage is absent: " + str(status_path.parent)
            )
            generation["cost_complete"] = False
            generation["tokens_are_lower_bound"] = True
    ledger_paths = [run / "attempt_ledger.json"] if (run / "attempt_ledger.json").exists() else []
    provenance_path = run / "resume_provenance.json"
    if provenance_path.exists():
        provenance = json.loads(provenance_path.read_text())
        if provenance.get("prior_attempt_ledger"):
            ledger = Path(provenance["prior_attempt_ledger"])
            ledger_paths.append(ledger if ledger.is_absolute() else run / ledger)
    for path in dict.fromkeys(p.resolve() for p in ledger_paths):
        if not path.exists():
            warnings.append("Missing prior-attempt ledger: " + str(path))
            prior_complete = False
            continue
        ledger = json.loads(path.read_text())
        attempts = ledger.get("attempts", [])
        if not attempts and ledger.get("known_generation_tokens", 0):
            prior_tokens += ledger["known_generation_tokens"]
            prior_complete = False
            warnings.append("Prior ledger has totals but no per-attempt coverage: " + str(path))
        for index, attempt in enumerate(attempts):
            identity = (
                attempt.get("archive")
                or attempt.get("billing_archive")
                or attempt.get("attempt_source")
            )
            identity = str(Path(identity).resolve()) if identity else f"{path}#{index}"
            if identity in seen:
                continue
            seen.add(identity)
            usage = attempt.get("usage", {})
            prior_tokens += usage.get("total_tokens", 0)
            prior_complete &= bool(usage) and cost_complete(usage)
    manifest = run / "manifest.json"
    assigned = len(json.loads(manifest.read_text()).get("tasks", [])) if manifest.exists() else 0
    complete = generation["cost_complete"] and prior_complete
    return {
        "observed_generation_usage": generation,
        "observed_embedding_usage": embeddings,
        "observed_generation_tokens": generation["total_tokens"],
        "observed_cost_complete": generation["cost_complete"],
        "prior_attempt_tokens": prior_tokens,
        "cumulative_generation_tokens": prior_tokens + generation["total_tokens"],
        "cumulative_tokens_per_assigned_task": (
            (prior_tokens + generation["total_tokens"]) / assigned if assigned else None
        ),
        "cumulative_usage_is_lower_bound": not complete,
        "campaign_scope": "current run including unfinished tasks plus explicit attempt ledgers; not undiscovered/deleted history",
        "accounting_warnings": warnings,
    }
