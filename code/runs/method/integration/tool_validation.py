"""Pre-publication tool execution gate and atomic rollback of failed changes."""

import ast
import copy
import json
import re
from pathlib import Path
import subprocess
import tempfile
import uuid

from rsi.common import ROOT, safe_path
from rsi.native_tools import registry, validate_arguments


class ValidationEnvironmentError(RuntimeError):
    """No reliable tool verdict: stop publication without rejecting changes."""


def draft_validator(cfg, workspace, executor=None):
    """Check a saved independent tool early, with isolated fixtures and content caching."""
    from rsi.common import digest
    from rsi.integration_workspace import TOOL_CHANGE_IDS

    root = Path(workspace).resolve()
    cache = {}

    def validate(value):
        file = Path(value.get("path", "")).resolve()
        if not file.is_relative_to(root):
            raise ValueError("Draft check is restricted to this editor workspace")
        parts = file.relative_to(root).parts
        if (
            len(parts) != 3
            or parts[0] not in TOOL_CHANGE_IDS
            or parts[1] != "tools"
            or file.suffix != ".py"
        ):
            raise ValueError("Draft check requires an assigned tools/*.py file")
        path = "/".join(parts[1:])
        source = file.read_text()
        key = (path, digest(source))
        if key not in cache:
            try:
                files = {path: source}
                tests = tests_for(path, source, registry(files))
                results = [(executor or run_test)(cfg, files, test) for test in tests]
                failed = [(i, r) for i, r in enumerate(results) if not r.get("passed")]
                if failed:
                    i, result = failed[0]
                    detail = {
                        k: result[k] for k in ("returncode", "reason", "mismatch") if k in result
                    }
                    detail["arguments"] = tests[i].get("arguments", {})
                    detail["fixture_files"] = sorted(tests[i].get("fixtures", {}))
                    detail["expected"] = {
                        k: v
                        for k, v in tests[i].items()
                        if k.startswith("expected_") or k == "stdout_contains"
                    }
                    detail["output"] = str(result.get("output", ""))[:700]
                    raise ValueError(
                        "Fixture %d failed: %s"
                        % (i + 1, json.dumps(detail, ensure_ascii=False)[:2600])
                    )
                cache[key] = None
            except ValidationEnvironmentError:
                raise
            except (ValueError, SyntaxError) as error:
                cache[key] = str(error)
        if cache[key]:
            raise ValueError(cache[key])

    return validate


def editor_submission_validator(workspace, check, max_repairs=2, current=None):
    """Require current drafts to pass before the live editor can finish.

    Count distinct failed submitted versions, not incremental saves or repeated
    validation of the same manifest. Never drop an independent tool implicitly.
    """
    from rsi.common import digest, write

    root = Path(workspace).resolve()
    failures = {}

    def validate(manifest):
        # Check registration in the final combined policy while the editor can
        # still fix conflicts. Individually valid tools may share an API name.
        if current is not None:
            files = dict(current)
            for change in manifest.get("changes", []):
                for name in change.get("delete_files", []):
                    files.pop(name, None)
                for name in change.get("workspace_files", []):
                    if not name.startswith("tools/"):
                        continue
                    file = root / change["id"] / name
                    if not file.resolve().is_relative_to(root):
                        raise ValueError("Tool path escapes the editor workspace")
                    files[name] = file.read_text()
            try:
                registry(files)
            except (ValueError, SyntaxError) as error:
                raise ValueError(
                    "Combined tool registration failed: "
                    + str(error)
                    + ". Repair the new or modified TOOL_SPEC in this session; "
                    "keep existing tool APIs and independent passing tools intact."
                ) from error
        errors = []
        for change in manifest.get("changes", []):
            for name in change.get("workspace_files", []):
                if not name.startswith("tools/"):
                    continue
                file = root / change["id"] / name
                if not file.resolve().is_relative_to(root):
                    raise ValueError("Tool path escapes the editor workspace")
                key = str(file.relative_to(root))
                versions = failures.setdefault(key, {})
                version = digest(file.read_text())
                if version in versions:
                    error = versions[version]
                elif len(versions) >= 1 + max_repairs:
                    error = "Repair budget exhausted for this tool."
                else:
                    try:
                        check({"path": str(file)})
                    except ValidationEnvironmentError:
                        raise
                    except ValueError as exc:
                        error = str(exc)
                        versions[version] = error
                    else:
                        continue
                remaining = max(0, max_repairs + 1 - len(versions))
                action = (
                    f"Repair only this tool in the current session; {remaining} repaired submissions remain."
                    if remaining
                    else "Defer this change explicitly: mark its recommendations implementation incomplete, "
                    "omit it from changes, and add its ID to discard_changes. Keep the draft and all passing tools."
                )
                errors.append(f"{key}: {error[:1500]}\n{action}")
        write(
            root.parent / "tool_submission_checks.json",
            {"failed_versions": failures, "max_repairs": max_repairs, "accepted": not errors},
        )
        if errors:
            raise ValueError(
                "Tool submission is not accepted. Fix the first failure, then resubmit. "
                "Do not weaken assertions or restart research.\n" + "\n".join(errors)[:2700]
            )

    return validate


def validate_result_assertion(test):
    """Require a concrete result beyond status flags and echoed call arguments.

    This is a structural floor, not a proof that a tool is useful. Domain-specific
    correctness still depends on the fixture and the asserted expected values.
    """
    if test.get("expected_returncode") != 0:
        return

    def leaves(value):
        if isinstance(value, dict):
            for item in value.values():
                yield from leaves(item)
        elif isinstance(value, list):
            for item in value:
                yield from leaves(item)
        else:
            yield value

    expected = test.get("expected_json_subset", test.get("expected_json"))
    if expected is None:
        # Retain compatibility with a complete JSON member fragment, but never
        # accept a field name, punctuation, or an arbitrary status substring.
        fragment = test.get("stdout_contains", "").strip()
        try:
            expected = json.loads(fragment)
        except ValueError:
            try:
                expected = json.loads("{" + fragment + "}")
            except ValueError:
                expected = None
    arguments = list(leaves(test.get("arguments", {})))
    meaningful = isinstance(expected, dict) and any(
        value is not None
        and not isinstance(value, bool)
        and (not isinstance(value, str) or bool(value.strip()))
        and not any(type(value) is type(arg) and value == arg for arg in arguments)
        for value in leaves(expected)
    )
    if not meaningful:
        raise ValueError(
            "Success test must assert a concrete result value produced by the core operation, "
            "not just a field name, status boolean, empty result, or echoed arguments. "
            "Use expected_json_subset for actual computed/read values (for example mesh bounds "
            "and cell count, or the specific mismatching requirement). Repair the implementation "
            "or fixture as needed; do not weaken the expected result to make a broken tool pass."
        )


def tests_for(path, source, entries):
    declarations = [
        n.value
        for n in ast.parse(source).body
        if isinstance(n, ast.Assign)
        and any(isinstance(t, ast.Name) and t.id == "TOOL_TESTS" for t in n.targets)
    ]
    if len(declarations) != 1:
        raise ValueError(f"{path}: exactly one literal TOOL_TESTS list is required")
    try:
        tests = ast.literal_eval(declarations[0])
    except (ValueError, TypeError) as error:
        names = sorted(
            {node.id for node in ast.walk(declarations[0]) if isinstance(node, ast.Name)}
        )
        raise ValueError(
            f"{path}: TOOL_TESTS must contain literal values only. "
            f"Inline fixture strings instead of variable references {names}; "
            "keep the same inputs and expected assertions. Calls and expressions are not allowed."
        ) from error
    if not isinstance(tests, list) or not 2 <= len(tests) <= 4:
        raise ValueError("TOOL_TESTS requires 2–4 cases (success and failure)")
    entry = next((e for e in entries.values() if e["path"] == path), None)
    modes = set()
    checked = []
    for test in tests:
        if not isinstance(test, dict) or set(test) - {
            "mode",
            "arguments",
            "fixtures",
            "expected_returncode",
            "expected_json",
            "expected_json_subset",
            "stdout_contains",
        }:
            raise ValueError("Unsupported TOOL_TESTS fields")
        mode = test.get("mode")
        rc = test.get("expected_returncode")
        if mode != "call" or type(rc) is not int or not 0 <= rc <= 125:
            raise ValueError("Test needs mode call and expected_returncode 0–125")
        if mode == "call":
            if entry is None:
                raise ValueError("Call test requires a registered native tool")
            validate_arguments(entry, test.get("arguments"))
        if (
            "expected_json" not in test
            and "expected_json_subset" not in test
            and not isinstance(test.get("stdout_contains"), str)
        ):
            raise ValueError("Test must assert expected_json or stdout_contains")
        if "stdout_contains" in test and not test["stdout_contains"]:
            raise ValueError("stdout_contains must not be empty")
        if "expected_json_subset" in test and (
            not isinstance(test["expected_json_subset"], dict) or not test["expected_json_subset"]
        ):
            raise ValueError("expected_json_subset must contain concrete result fields")
        validate_result_assertion(test)
        fixtures = test.get("fixtures", {})
        if not isinstance(fixtures, dict) or len(fixtures) > 20:
            raise ValueError("At most 20 fixture files per test")
        for name, text in fixtures.items():
            if not isinstance(name, str) or Path(name).is_absolute() or not isinstance(text, str):
                raise ValueError("Fixtures must map relative paths to text")
            safe_path("/fixture-root", name)
        if sum(len(t.encode()) for t in fixtures.values()) > 65536:
            raise ValueError("Fixture size exceeds 64 KiB")
        modes.add((mode, rc == 0))
        checked.append(
            test
            | {
                "path": path,
                "fixtures": fixtures,
                "native_json": entry is not None and mode == "call",
            }
        )
    if entry and ("call", True) not in modes:
        raise ValueError("Native tool requires a successful call test")
    if entry and ("call", False) not in modes:
        raise ValueError("Native tool requires a failure-path call test with nonzero exit code")
    return checked


def run_test(cfg, files, test):
    """Fresh container/fixtures per test; no network, references or parent writes."""
    from rsi.runner import docker_run_command, openfoam_setup_script, docker_env, remove_container

    with tempfile.TemporaryDirectory(prefix="rsi-tool-check-") as temp:
        root = Path(temp)
        policy = root / "policy"
        case = root / "case"
        case.mkdir()
        for name, text in files.items():
            p = safe_path(policy, name)
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text)
        for name, text in test["fixtures"].items():
            p = safe_path(case, name)
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text)
        (root / "test.json").write_text(json.dumps(test))
        container = "rsi-tool-check-" + uuid.uuid4().hex[:16]
        cmd = docker_run_command(cfg, container) + [
            "--network",
            "none",
            "--read-only",
            "--tmpfs",
            "/tmp",
            "--tmpfs",
            "/root",
            "-v",
            f"{policy}:/policy:ro",
            "-v",
            f"{case}:/workspace/task/case:rw",
            "-v",
            f"{root / 'test.json'}:/probe/test.json:ro",
            "-v",
            f"{Path(__file__).with_name('evolution_tool_probe.py')}:/probe/tool_probe.py:ro",
            "-v",
            f"{ROOT / 'src'}:/rsi/src:ro",
            "-e",
            "PYTHONPATH=/rsi/src",
            "-e",
            "PYTHONDONTWRITEBYTECODE=1",
            "-w",
            "/workspace/task/case",
            cfg["image"],
            "-lc",
            openfoam_setup_script() + "exec python /probe/tool_probe.py",
        ]
        try:
            with tempfile.TemporaryFile() as log:
                try:
                    process = subprocess.run(
                        cmd, stdout=log, stderr=subprocess.STDOUT, env=docker_env(cfg), timeout=35
                    )
                except subprocess.TimeoutExpired:
                    raise ValidationEnvironmentError(
                        "Validation container timed out before returning a verdict"
                    )
                log.seek(0)
                text = log.read(131072).decode(errors="replace")
                if process.returncode:
                    raise ValidationEnvironmentError("Validation container failed: " + text[-2000:])
                try:
                    result = json.loads(text.strip().splitlines()[-1])
                    if type(result.get("passed")) is not bool:
                        raise ValueError("Missing test verdict")
                    return result
                except (ValueError, IndexError, AttributeError):
                    raise ValidationEnvironmentError("No valid test verdict: " + text[-2000:])
        finally:
            remove_container(cfg, container)


def targets(proposal, change):
    return (
        set(change["new_files"])
        | set(change.get("delete_files", []))
        | {proposal["edits"][i]["path"] for i in change["edit_indices"]}
    )


def reject_closure(proposal, rejected):
    """Only shared tool implementations and declared dependencies are coupled."""
    rejected = set(rejected)
    while True:
        affected = set().union(
            *(
                {p for p in targets(proposal, c) if p.startswith("tools/")}
                for c in proposal["changes"]
                if c["id"] in rejected
            )
        )
        more = {
            c["id"]
            for c in proposal["changes"]
            if targets(proposal, c) & affected or set(c.get("depends_on", [])) & rejected
        }
        if more.issubset(rejected):
            return rejected
        rejected |= more


def subset(proposal, rejected):
    result = copy.deepcopy(proposal)
    kept = [c for c in result["changes"] if c["id"] not in rejected]
    indices = sorted(i for c in kept for i in c["edit_indices"])
    remap = {old: new for new, old in enumerate(indices)}
    result["edits"] = [result["edits"][i] for i in indices]
    names = {name for c in kept for name in c["new_files"]}
    result["files"] = {name: text for name, text in result["files"].items() if name in names}
    result["delete"] = [name for c in kept for name in c.get("delete_files", [])]
    dropped = {r for c in result["changes"] if c["id"] in rejected for r in c["recommendation_ids"]}
    for decision in result["decisions"]:
        if decision["recommendation_id"] in dropped:
            decision.update(
                decision="reject",
                reason="Change rejected by tool validation or dependency rollback",
                necessity="",
                target_files=[],
            )
    for change in kept:
        change["edit_indices"] = [remap[i] for i in change["edit_indices"]]
    result["changes"] = kept
    return result


def gate(cfg, current, proposal, groups, executor=None):
    from rsi.evolution_pipeline import materialize_edits, validate_integration

    executor = executor or run_test
    rejected = set()
    audit = []
    # Each failed pass removes at least one change. No model repair loop or unbounded retries.
    for attempt in range(len(proposal["changes"]) + 1):
        selected = subset(proposal, rejected)
        validate_integration(selected, groups)
        try:
            materialized = materialize_edits(selected, current)
        except Exception as error:
            # Find the smallest removal that makes the remaining proposal valid.
            # With at most six changes, exhaustive subsets are cheap and avoid
            # discarding independent changes on a combined budget/conflict error.
            from itertools import combinations

            ids = [c["id"] for c in selected["changes"]]
            bad = None
            for count in range(1, len(ids) + 1):
                for removed in combinations(reversed(ids), count):
                    closure = reject_closure(selected, removed)
                    try:
                        materialize_edits(subset(selected, closure), current)
                    except Exception:
                        continue
                    if bad is None or len(closure) < len(bad):
                        bad = closure
                if bad is not None and len(bad) == count:
                    break
            if bad is None:
                raise
            audit.append({"stage": "static", "error": str(error), "rejected": sorted(bad)})
            rejected |= reject_closure(proposal, bad)
            continue
        from rsi.policy import merge_update

        merged = merge_update(current, materialized["files"], materialized.get("delete", []))
        entries = registry(merged)
        required = {p for p in materialized["files"] if p.startswith("tools/")}
        failed = set()
        for path in sorted(required):
            try:
                tests = tests_for(path, merged[path], entries)
            except Exception as error:
                results = [{"passed": False, "reason": str(error)}]
                passed = False
            else:
                # Infrastructure exceptions must escape: never turn them into tool rejection.
                results = [executor(cfg, merged, test) for test in tests]
                passed = all(r.get("passed") is True for r in results)
            audit.append(
                {
                    "stage": "execution",
                    "attempt": attempt,
                    "tool": path,
                    "passed": passed,
                    "results": results,
                }
            )
            if not passed:
                owners = {c["id"] for c in selected["changes"] if path in targets(selected, c)}
                if not owners:
                    raise ValueError(f"Failed tool has no owning change: {path}")
                failed |= owners
        if not failed:
            return materialized, {
                "status": "passed",
                "rejected_changes": sorted(rejected),
                "checks": audit,
            }
        rejected |= reject_closure(proposal, failed)
    raise RuntimeError("Tool gate failed to converge")
