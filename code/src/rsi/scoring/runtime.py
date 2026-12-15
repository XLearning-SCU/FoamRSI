from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass
from pathlib import Path


FATAL_PATTERNS = (
    "FOAM FATAL",
    "Segmentation fault",
    "Floating point exception",
    "command not found",
)


def fatal_pattern(text: str) -> str | None:
    """Ignore OpenFOAM's normal signal-handler banner, not actual crashes."""
    filtered = "\n".join(
        line
        for line in text.splitlines()
        if not re.match(r"^\s*sigFpe\s*:\s*Enabling floating point exception trapping", line, re.I)
    )
    return next(
        (pattern for pattern in FATAL_PATTERNS if pattern.casefold() in filtered.casefold()), None
    )


@dataclass
class ValidationReport:
    case_dir: str
    application: str | None
    end_time: float | None
    latest_time: float | None
    required_files_ok: bool
    mesh_ok: bool
    solver_ended: bool
    target_time_reached: bool
    fatal_error: str | None
    runtime_pass: bool
    log_evidence: str | None = None
    evidence_issue: str | None = None
    steady_converged: bool = False
    static_completed: bool = False
    nmse: float | None = None
    final_success: bool | None = None

    def to_json(self) -> str:
        return json.dumps(asdict(self), indent=2, ensure_ascii=False)


def _dictionary_value(path: Path, key: str) -> str | None:
    if not path.exists():
        return None
    text = re.sub(
        r"//.*?$|/\*.*?\*/", "", path.read_text(errors="replace"), flags=re.MULTILINE | re.DOTALL
    )
    match = re.search(rf"\b{re.escape(key)}\s+([^;]+);", text)
    return match.group(1).strip() if match else None


def _latest_time(case_dir: Path) -> float | None:
    times = []
    for child in case_dir.iterdir() if case_dir.exists() else []:
        if child.is_dir():
            try:
                value = float(child.name)
            except ValueError:
                continue
            if value > 0:
                times.append(value)
    return max(times, default=None)


def _run_evidence(case_dir: Path, application: str | None, latest_time: float | None):
    """Identify actual solver runs by content; filenames do not determine acceptance."""
    candidates = []
    if not application:
        return "", None, "Cannot identify solver from controlDict"
    for path in case_dir.rglob("*"):
        if not path.is_file() or path.is_symlink():
            continue
        parts = path.relative_to(case_dir).parts
        if any(part in {"constant", "system", "processor0", "__pycache__"} for part in parts[:-1]):
            continue
        if any(re.fullmatch(r"[-+]?\d+(?:\.\d*)?(?:[eE][-+]?\d+)?", part) for part in parts[:-1]):
            continue
        with path.open("rb") as handle:
            head = handle.read(4096)
        if b"\x00" in head:
            continue
        text = path.read_text(errors="replace")
        starts = list(re.finditer(r"(?m)^Exec\s*:\s*(.+)$", text))
        matching = []
        for i, match in enumerate(starts):
            executable = match.group(1).split()[0].strip("\"'")
            if Path(executable).name != application:
                continue
            block = text[
                match.start() : starts[i + 1].start() if i + 1 < len(starts) else len(text)
            ]
            matching.append(block)
        if not matching:
            continue
        # A failed later solver attempt in a combined file must not inherit an earlier End.
        block = matching[-1]
        times = re.findall(r"(?m)^[ \t]*Time\s*=\s*([-+\d.eE]+)\s*s?\s*$", block)
        log_time = float(times[-1]) if times else None
        matches_fields = latest_time is None or (
            log_time is not None and log_time + 1e-8 >= latest_time
        )
        ended = bool(re.search(r"(?m)^End\s*$", block))
        ok = (
            ended
            and fatal_pattern(block) is None
            and (matches_fields or application == "potentialFoam")
        )
        candidates.append((ok, path.stat().st_mtime_ns, block, str(path.relative_to(case_dir))))
    if not candidates:
        return "", None, "Execution evidence insufficient: no identifiable solver log"
    good = [c for c in candidates if c[0]]
    chosen = max(good or candidates, key=lambda c: c[1])
    issue = (
        None
        if good
        else "Execution evidence insufficient: solver did not end cleanly at the output time"
    )
    return chosen[2], chosen[3], issue


def validate_case(case_dir: Path, nmse: float | None = None) -> ValidationReport:
    required = [
        case_dir / path
        for path in ("0", "constant", "system/controlDict", "system/fvSchemes", "system/fvSolution")
    ]
    application = _dictionary_value(case_dir / "system/controlDict", "application")
    raw_end_time = _dictionary_value(case_dir / "system/controlDict", "endTime")
    try:
        end_time = float(raw_end_time) if raw_end_time is not None else None
    except ValueError:
        end_time = None
    latest_time = _latest_time(case_dir)
    mesh_files = [
        case_dir / "constant/polyMesh" / name for name in ("points", "faces", "owner", "boundary")
    ]
    combined, log_evidence, evidence_issue = _run_evidence(case_dir, application, latest_time)
    fatal_error = fatal_pattern(combined)
    solver_ended = evidence_issue is None and bool(re.search(r"(?m)^End\s*$", combined))
    target_time_reached = (
        end_time is not None and latest_time is not None and latest_time + 1e-9 >= end_time
    )
    required_files_ok = all(path.exists() for path in required) and application is not None
    mesh_ok = all(path.is_file() and path.stat().st_size > 0 for path in mesh_files)
    # OpenFOAM prints the time value here, which can be fractional when deltaT != 1.
    iteration_value = r"(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?"
    steady_converged = bool(
        re.search(rf"(?m)^SIMPLE solution converged in {iteration_value} iterations\s*$", combined)
    )
    schemes_path = case_dir / "system/fvSchemes"
    schemes = schemes_path.read_text(errors="replace") if schemes_path.is_file() else ""
    schemes = re.sub(r"//.*?$|/\*.*?\*/", "", schemes, flags=re.M | re.S)
    # Foundation solvers also use PIMPLE in steady-state mode. A transient
    # PIMPLE inner-loop convergence message must not satisfy the end time.
    steady_pimple = bool(
        re.search(r"\bddtSchemes\s*\{\s*default\s+steadyState\s*;", schemes)
    ) and bool(
        re.search(rf"(?m)^PIMPLE solution converged in {iteration_value} iterations\s*$", combined)
    )
    steady_converged = steady_converged or steady_pimple
    static_completed = (
        application == "potentialFoam"
        and "Calculating potential flow" in combined
        and "Calculating approximate pressure field" in combined
        and bool(re.search(r"(?m)^Continuity error = [-+\d.eE]+\s*$", combined))
        and bool(re.search(r"(?m)^Interpolated velocity error = [-+\d.eE]+\s*$", combined))
        and all(
            (case_dir / "0" / f).is_file() and (case_dir / "0" / f).stat().st_size > 0
            for f in ("U", "p", "Phi")
        )
        and solver_ended
        and fatal_error is None
    )
    if static_completed:
        latest_time = 0.0
    runtime_pass = (
        required_files_ok
        and mesh_ok
        and solver_ended
        and (target_time_reached or steady_converged or static_completed)
        and fatal_error is None
    )
    return ValidationReport(
        case_dir=str(case_dir.resolve()),
        application=application,
        end_time=end_time,
        latest_time=latest_time,
        required_files_ok=required_files_ok,
        mesh_ok=mesh_ok,
        solver_ended=solver_ended,
        target_time_reached=target_time_reached,
        fatal_error=fatal_error,
        runtime_pass=runtime_pass,
        log_evidence=log_evidence,
        evidence_issue=evidence_issue,
        steady_converged=steady_converged,
        static_completed=static_completed,
        nmse=nmse,
        final_success=(runtime_pass and nmse < 0.1) if nmse is not None else None,
    )


def first_error(log_path: Path, context_lines: int = 35) -> str:
    lines = log_path.read_text(errors="replace").splitlines()
    patterns = (
        "FOAM FATAL",
        "ERROR",
        "Segmentation fault",
        "Floating point exception",
        "command not found",
    )
    for index, line in enumerate(lines):
        if fatal_pattern(line) or re.search(r"\bERROR\b", line):
            return "\n".join(lines[max(0, index - 3) : index + context_lines])
    return "\n".join(lines[-context_lines:])
