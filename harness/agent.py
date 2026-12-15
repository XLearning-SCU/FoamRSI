"""Repeat declared OpenFOAM input checks before accepting a submission."""

import json
import subprocess
import sys
from pathlib import Path


def input_check(policy, case, reference):
    """Return a repair diagnostic for an invalid declared check or a mismatch."""
    case = Path(case).resolve()
    spec = case.parent / ".rsi-input-checks.json"
    if not spec.exists():
        return None
    if not reference:
        return "Input check needs a supplied or staged source case for comparison."
    try:
        args = {"case": str(case), "reference": str(Path(reference).resolve()), "declared": True}
        result = subprocess.run(
            [
                sys.executable,
                str(Path(policy).resolve() / "tools/audit_case_changes.py"),
                json.dumps(args),
            ],
            cwd=case,
            capture_output=True,
            text=True,
            timeout=60,
        )
        report = json.loads(result.stdout)
        if result.returncode == 0 and report.get("checks_passed") is True:
            return None
        details = report.get("issues", [])[:5] or report.get("error", "audit returned no verdict")
        return "Declared inputs failed verification. Check them against the request: " + json.dumps(
            details
        )
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        return f"Cannot verify {spec.name}: {exc}"


class CheckedSubmission:
    source_case = None

    def _check_finished(self, output):
        lines = output.get("output", "").lstrip().splitlines()
        if (
            not self.in_helper
            and output["returncode"] == 0
            and lines
            and lines[0].strip() == "COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT"
        ):
            diagnostic = input_check(self.policy, self.config.cwd, self.source_case)
            if diagnostic:
                output.update(returncode=1, output=diagnostic)
                return
        super()._check_finished(output)


def main():
    from rsi import native_agent

    class Environment(CheckedSubmission, native_agent.Environment):
        def __init__(self, cfg, policy, output, registered, case):
            super().__init__(cfg, policy, output, registered, case)
            record = Path("/runtime/staging.json")
            if record.is_file():
                route = json.loads(record.read_text())
                if route.get("tutorial_staged"):
                    self.source_case = route["tutorial_path"]

    native_agent.Environment = Environment
    return native_agent.run()


if __name__ == "__main__":
    raise SystemExit(main())
