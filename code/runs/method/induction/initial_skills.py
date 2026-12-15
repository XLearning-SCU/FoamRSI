"""Directory-grounded domain drafts, general synthesis, and domain alignment."""

from concurrent.futures import ThreadPoolExecutor
import re
import json
import fcntl
import shutil
from pathlib import Path
from rsi.common import read, write, digest, cc_limits
from rsi.cc_evolver import CCClient, CCContextLimitError, CCSessionFailedError, collect_result
from rsi.policy import validate_policy, policy_hash, MAX_SKILL_WORDS, validate_case_references


def save_skill(path, text):
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(text.strip() + "\n")
    temp.replace(path)


def reuse_skill(path, stage, validate):
    if not path.exists():
        return False
    try:
        result = validate({"skill": path.read_text()}, stage)
    except (ValueError, OSError, UnicodeError):
        path.replace(path.with_suffix(path.suffix + ".invalid"))
        return False
    save_skill(path, result["skill"])
    return True


def cluster_context(group, initial, cases):
    """Give the writer the whole cluster's descriptions, with real source paths."""
    root = Path(cases).resolve()
    candidates = []
    for case in group["cases"]:
        source = (root / case).resolve()
        if not source.is_relative_to(root) or not source.is_dir():
            raise ValueError("Unknown or unsafe cluster case: " + case)
        row = read(Path(initial) / "Captions" / (case + ".json"))
        if row["case"] != case:
            raise ValueError("Caption case identity differs: " + case)
        candidates.append(
            {"case": case, "source_directory": str(source), "caption": row["caption"]}
        )
    if not set(group["representatives"]).issubset(group["cases"]):
        raise ValueError("Representative outside its cluster")
    return {
        "cluster": group["id"],
        "starting_representatives": group["representatives"],
        "candidate_cases": candidates,
    }


def generate(cfg):
    from rsi.evolution import experiment_root, publish_policy, prompt_text

    cfg = cfg | {
        "evolution_max_turns": 80,
        "evolution_review_mode": True,
        "repair_generated_skill": True,
        "cc_max_retries": 2,
    }
    out = experiment_root(cfg, True) / "Initial"
    from rsi.generation_model import generation_config

    cfg = generation_config(cfg)
    lock = (out / ".skill_induction.lock").open("w")
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    cluster = read(out / "Clustering_Results/clusters.json")
    work = out / ".skill_induction_work"
    drafts = work / "Drafts"
    final = work / "Final"
    contexts = {g["id"]: cluster_context(g, out, cfg["cases"]) for g in cluster["clusters"]}
    templates = {
        stage: prompt_text(
            {
                "domain": "domain_skill_induction",
                "general": "general_skill_induction",
                "align": "skill_alignment",
            }[stage]
        )
        for stage in ("domain", "general", "align")
    }
    identity = {
        "cluster": cluster["identity"],
        "model": cfg["model"],
        "temperature": cfg.get("temperature", 0.6),
        "effort": cfg["evolution_effort"],
        "cc_limits": cc_limits(cfg),
        "compact": bool(cfg.get("evolution_auto_compact", True)),
        "prompts": templates,
        "case_access": "cluster_coverage_core_variants_v3",
        "cluster_context_hash": digest(contexts),
    }
    if (out / "skill_induction_generation.json").exists():
        saved = read(out / "skill_induction_generation.json")
        if any(saved.get(key) != value for key, value in identity.items()):
            raise ValueError(
                "Published initial skills use different inputs; choose a new experiment"
            )
        validate_policy(out / ".policy")
        return {
            "output": str(out),
            "policy": str(out / ".policy"),
            "domains": len(cluster["clusters"]),
            "reused": True,
        }
    work.mkdir(exist_ok=True)
    for p in (work / "ClusterContext", drafts, final):
        p.mkdir(exist_ok=True)
    if (work / "identity.json").exists() and read(work / "identity.json") != identity:
        raise ValueError(
            "Hierarchical Skill Induction inputs changed; inspect existing work before restarting"
        )
    write(work / "identity.json", identity)

    def validate(response, stage):
        if (
            set(response) != {"skill"}
            or not isinstance(response["skill"], str)
            or len(response["skill"].strip()) < 200
        ):
            raise ValueError("Expected a substantive Markdown skill in JSON")
        limit = MAX_SKILL_WORDS
        if len(response["skill"].split()) > limit:
            raise ValueError(f"Skill exceeds {limit} words")
        if stage == "general":
            required = ("## When to finish", "echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT")
        else:
            required = ("## Checks", "/policy/skills/general.md")
        if any(text not in response["skill"] for text in required):
            raise ValueError(
                "Missing required output strings: "
                + repr([text for text in required if text not in response["skill"]])
            )
        text = re.sub(r"(?<![\w/])cases/", "/cases/", response["skill"])
        if stage != "general":
            section = re.split(r"(?im)^#+\s+Recommended cases\s*$", text)
            if len(section) != 2:
                raise ValueError("Missing Recommended cases section")
            chosen = set(re.findall(r"/cases/([A-Za-z0-9_.-]+)", section[1]))
            if not chosen:
                raise ValueError("Expected at least one recommendation")
            text = re.sub(
                r"/cases/([A-Za-z0-9_.-]+)",
                lambda m: m.group(0) if m.group(1) in chosen else m.group(1),
                text,
            )
            response = {"skill": text}
        refs = set(re.findall(r"/cases/([A-Za-z0-9_.-]+)", response["skill"]))
        if stage != "general" and not refs:
            raise ValueError("Expected at least one reference case")
        if any(not (Path(cfg["cases"]) / case).is_dir() for case in refs):
            raise ValueError("Unknown reference case")
        if str(work) in response["skill"]:
            raise ValueError("Skill contains temporary paths")
        return response

    def call(stage, name, inputs, dest, case_dirs=(), allowed_cases=None):
        def scoped_validate(response, scope):
            value = validate(response, scope)
            if allowed_cases is not None:
                refs = set(re.findall(r"/cases/([A-Za-z0-9_.-]+)", value["skill"]))
                if not refs.issubset(allowed_cases):
                    raise ValueError(
                        "Recommend only verified candidates from this cluster; narrow unsupported scope"
                    )
            return value

        if reuse_skill(dest, stage, scoped_validate):
            return
        write(
            work / f"status_{stage}_{name}.json",
            {"state": "running", "stage": stage, "domain": name},
        )
        print(f"{stage}: {name}", flush=True)
        cached = sorted((work / "Calls" / stage / name).glob("*/work/result.json"))
        for candidate in reversed(cached):
            try:
                response = collect_result(
                    candidate.parents[1], lambda value: scoped_validate(value, stage)
                )
            except (ValueError, OSError, CCContextLimitError, CCSessionFailedError):
                continue
            save_skill(dest, response["skill"])
            return
        c = CCClient(cfg, work / "Calls" / stage / name)
        response = c.json(
            templates[stage] + "\n\n" + inputs,
            read_dirs=(*case_dirs, drafts, final, work / "ClusterContext"),
            validator=lambda response: scoped_validate(response, stage),
        )
        save_skill(dest, response["skill"])

    for group in cluster["clusters"]:
        write(work / "ClusterContext" / f"{group['id']}.json", contexts[group["id"]])

    def candidate_dirs(group):
        return tuple(
            Path(row["source_directory"]) for row in contexts[group["id"]]["candidate_cases"]
        )

    def domain(group):
        directories = candidate_dirs(group)
        inputs = "Cluster captions and candidate source directories:\n" + json.dumps(
            contexts[group["id"]], ensure_ascii=False
        )
        call(
            "domain",
            group["id"],
            inputs,
            drafts / f"{group['id']}.md",
            directories,
            set(group["cases"]),
        )

    groups = cluster["clusters"]
    workers = min(cfg.get("skill_induction_workers", 20), len(groups))
    if workers < 1:
        raise ValueError("Hierarchical Skill Induction workers must be positive")
    with ThreadPoolExecutor(max_workers=workers) as pool:
        list(pool.map(domain, groups))
    call("general", "general", f"All domain drafts: {drafts}", final / "general.md")

    def align(group):
        directories = candidate_dirs(group)
        inputs = (
            f"Cluster: {group['id']}\nDomain draft: {drafts / (group['id'] + '.md')}\n"
            f"General skill: {final / 'general.md'}\n"
            f"Cluster caption catalog for coverage review: "
            f"{work / 'ClusterContext' / (group['id'] + '.json')}\n"
            "Cluster captions and starting representatives:\n"
            + json.dumps(contexts[group["id"]], ensure_ascii=False)
        )
        call(
            "align",
            group["id"],
            inputs,
            final / f"{group['id']}.md",
            directories,
            set(group["cases"]),
        )

    with ThreadPoolExecutor(max_workers=workers) as pool:
        list(pool.map(align, groups))
    policy = work / "policy"
    (policy / "skills").mkdir(parents=True, exist_ok=True)
    for p in final.glob("*.md"):
        shutil.copy2(p, policy / "skills" / p.name)
    index = []
    for group in cluster["clusters"]:
        text = (final / f"{group['id']}.md").read_text()
        title = next(
            (line.lstrip("# ").strip() for line in text.splitlines() if line.strip()), group["id"]
        )
        index.append(
            f"- {group['id']}: {title}. File: /policy/skills/{group['id']}.md; representative cases: "
            + ", ".join(
                "/cases/" + c for c in sorted(set(re.findall(r"/cases/([A-Za-z0-9_.-]+)", text)))
            )
        )
    (policy / "skills/index.md").write_text("\n".join(index) + "\n")
    validate_policy(policy)
    from rsi.policy import policy_files

    validate_case_references(policy_files(policy), cfg["cases"])
    write(
        policy / "manifest.json",
        {
            "hash": policy_hash(policy),
            "stage": "initialization",
            "generation_hash": digest(identity),
        },
    )
    dest = out / ".policy"
    if dest.exists():
        raise FileExistsError("Existing published policy; review before replacing")
    shutil.copytree(policy, dest)
    publish_policy(dest, out)
    write(
        out / "skill_induction_generation.json",
        identity | {"policy_hash": policy_hash(dest), "domains": len(cluster["clusters"])},
    )
    write(
        out / "skill_induction_status.json",
        {"state": "generated_pending_review", "domains": len(cluster["clusters"])},
    )
    return {
        "output": str(out),
        "policy": str(dest),
        "domains": len(cluster["clusters"]),
        "review_work": str(work),
    }
