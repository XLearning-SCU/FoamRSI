"""Versioned, bounded evolution surface; external grader and budgets stay fixed."""

import ast
import json
import re
from pathlib import Path
from rsi.common import digest, read, safe_path, write

MAX_SKILL_WORDS = 2000
REQUIRED_FILES = {"skills/general.md", "skills/index.md"}


def allowed(name):
    if not isinstance(name, str):
        return False
    parts = Path(name).parts
    return (len(parts) == 2 and parts[0] == "skills" and name.endswith(".md")) or (
        len(parts) == 2 and parts[0] == "tools" and name.endswith(".py")
    )


def deletable(name):
    return allowed(name) and name not in REQUIRED_FILES


def merge_update(current, changes, delete=()):
    if not isinstance(delete, (list, tuple)) or any(not isinstance(n, str) for n in delete):
        raise ValueError("Deleted files must be a list of paths")
    if len(delete) != len(set(delete)) or any(not deletable(n) or n not in current for n in delete):
        raise ValueError("Delete only distinct existing domain skills or evolved tools")
    if set(delete) & changes.keys():
        raise ValueError("Cannot edit and delete the same file")
    return {n: t for n, t in current.items() if n not in delete} | changes


def policy_files(path):
    path = Path(path)
    return {
        p.relative_to(path).as_posix(): p.read_text()
        for p in sorted(path.rglob("*"))
        if p.is_file() and "__pycache__" not in p.parts and p.name != "manifest.json"
    }


def policy_hash(path):
    return digest(policy_files(path))


def validate_contents(files):
    """Check an in-memory policy before accepting a generated patch."""
    from rsi.native_tools import registry

    if not REQUIRED_FILES.issubset(files):
        raise ValueError("General skill and domain index must remain")
    for name, content in files.items():
        if not isinstance(name, str) or not allowed(name) or not isinstance(content, str):
            raise ValueError("Unsupported policy file: " + str(name))
        if name.endswith(".py"):
            try:
                ast.parse(content, filename=name)
            except (SyntaxError, ValueError) as error:
                raise ValueError(f"Invalid Python tool {name}: {error}") from error
    domains = {
        name
        for name in files
        if name.startswith("skills/") and name not in {"skills/general.md", "skills/index.md"}
    }
    indexed = set(
        re.findall(r"/policy/(skills/[A-Za-z0-9_.-]+\.md)", files.get("skills/index.md", ""))
    )
    missing_files = indexed - files.keys()
    unindexed = domains - indexed
    if missing_files or unindexed:
        raise ValueError(
            f"Domain index mismatch: missing files={sorted(missing_files)}, "
            f"unindexed skills={sorted(unindexed)}"
        )
    registry(files)


def validate_case_references(files, cases):
    """Verify concrete case IDs in skills, including index entries, before publication."""
    root = Path(cases).resolve()
    if not root.is_dir():
        raise ValueError(f"Missing case library: {root}")
    prefixes = {"/cases/", str(root) + "/"}
    checked = set()
    for name, content in files.items():
        if not name.startswith("skills/"):
            continue
        for prefix in prefixes:
            for match in re.finditer(re.escape(prefix) + r"([A-Za-z0-9_.-]+)", content):
                case = match.group(1).rstrip(".")
                target = (root / case).resolve()
                if (
                    not case
                    or target == root
                    or not target.is_relative_to(root)
                    or not target.is_dir()
                ):
                    raise ValueError(
                        f"{name}: case reference does not name an existing library case: {prefix}{match.group(1)}"
                    )
                checked.add(case)

    # Check explicit per-skill case links in the generated one-entry-per-line
    # index. This checks stale pointers only, not physical compatibility.
    def case_ids(text):
        return {
            m.group(1).rstrip(".")
            for prefix in prefixes
            for m in re.finditer(re.escape(prefix) + r"([A-Za-z0-9_.-]+)", text)
        }

    for line in files.get("skills/index.md", "").splitlines():
        domains = re.findall(r"/policy/(skills/[A-Za-z0-9_.-]+\.md)", line)
        if len(domains) != 1 or domains[0] not in files:
            continue
        text = files[domains[0]]
        section = re.split(r"(?im)^#+\s+Recommended cases[ \t]*$", text, maxsplit=1)
        if len(section) != 2:
            continue
        recommendations = re.split(r"(?m)^#+[ \t]+", section[1], maxsplit=1)[0]
        stale = case_ids(line) - case_ids(recommendations)
        if stale:
            raise ValueError(
                f"Index case links disagree with {domains[0]} recommendations: {sorted(stale)}"
            )
    return sorted(checked)


def validate_update(current_policy, changes, delete=()):
    """Skills and API tools can evolve, while base execution limits stay fixed."""
    if not isinstance(changes, dict):
        raise ValueError("Proposal requires a files map")
    merged = merge_update(current_policy, changes, delete)
    validate_contents(merged)
    from rsi.native_tools import registry

    entries = registry(merged)
    registered_paths = {entry["path"] for entry in entries.values()}
    for name in changes:
        if name.startswith("tools/") and name not in current_policy:
            if name not in registered_paths:
                raise ValueError("New callable tools require literal TOOL_SPEC metadata: " + name)
    removed_names = registry(current_policy).keys() - entries.keys()
    removed_modules = {Path(n).stem for n in delete if n.startswith("tools/")}
    for path, text in merged.items():
        for removed in delete:
            if re.search(
                r"(?<![A-Za-z0-9_./-])(?:/policy/)?" + re.escape(removed) + r"(?![A-Za-z0-9_./-])",
                text,
            ):
                raise ValueError(f"{path}: stale reference to deleted file {removed}")
        if path.startswith("skills/"):
            for name in removed_names:
                # Detect explicit native tool names, including invocation prose.
                if re.search(r"(?<![\w-])" + re.escape(name) + r"(?![\w-])", text):
                    raise ValueError(f"{path}: stale invocation of removed tool {name}")
        elif path.startswith("tools/") and removed_modules:
            for node in ast.walk(ast.parse(text)):
                imports = []
                if isinstance(node, ast.Import):
                    imports = [alias.name for alias in node.names]
                elif isinstance(node, ast.ImportFrom):
                    imports = [node.module or ""]
                    if node.module in (None, "tools"):
                        imports += [alias.name for alias in node.names]
                if any(
                    name in removed_modules or name in {"tools." + n for n in removed_modules}
                    for name in imports
                ):
                    raise ValueError(f"{path}: import depends on a deleted tool module")
    return merged


def validate_policy(path):
    path = Path(path)
    files = policy_files(path)
    required = {"skills/general.md", "skills/index.md"}
    if not required.issubset(files):
        raise ValueError("Missing policy files: " + str(required - files.keys()))
    for name in files:
        safe_path(path, name)
        if (path / name).is_symlink():
            raise ValueError("Unsupported policy symlink: " + name)
    validate_contents(files)
    if (path / "manifest.json").exists():
        recorded = read(path / "manifest.json").get("hash")
        if recorded and recorded != digest(files):
            raise ValueError("Policy content changed after version was recorded")
    return files


def apply_candidate(parent, destination, proposal):
    import shutil

    destination = Path(destination)
    if destination.exists():
        raise FileExistsError(destination)
    changes = proposal.get("files", {})
    merged = validate_update(policy_files(parent), changes, proposal.get("delete", []))
    try:
        for name, content in merged.items():
            p = safe_path(destination, name)
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(content)
        validate_policy(destination)
        write(
            destination / "manifest.json",
            {
                "parent": policy_hash(parent),
                "hash": policy_hash(destination),
                "rationale": proposal.get("rationale", ""),
            },
        )
    except Exception:
        shutil.rmtree(destination, ignore_errors=True)
        raise
    return destination
