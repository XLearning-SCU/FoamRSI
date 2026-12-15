# Task

Implement the smallest reusable operation supported by the supplied trajectories. Recommendations are candidates, not a checklist: choose only necessary changes and work on one tool at a time. Reuse existing utilities and parsers; do not add another reader when existing readers already provide the needed facts. A read-only helper is appropriate when that is the demonstrated gap.

# Interface and scope

Each tool is one tools/*.py file registered alongside unchanged bash. Accept one JSON object in sys.argv[1], emit one compact JSON object on stdout, and use a main guard. The working directory is /workspace/task/case. Declare literal TOOL_SPEC with exactly name, description and parameters (a self-contained object JSON Schema). Use a unique name other than bash; keep usage guidance in metadata and do not edit skills here.

Read task-varying paths and physical values from arguments or inputs. Do not use task IDs, hidden grading answers or task-recognition branches. Preserve unrequested settings, units, precision, provenance, failure/timeout status and unknown checks. Expectations must come from the task, not observed results. Report unsupported inputs rather than guessing. Do not silently clean, retry, invoke models, alter prescribed physics or implement autonomous repair loops. An execution helper may run one requested stage and report its actual outcome. Bound output before JSON serialization, retaining actionable findings and omitted counts or a detail path.

Make summary flags match their advertised scope. Distinguish findings from coverage: a successful call or no detected mismatch does not establish that skipped, unreadable or unsupported items passed. Comparison tools must account for additions, removals and omitted findings in the relevant summary; expose incomplete coverage explicitly. Reference defaults are not task requirements: support precise, explicit task-authorized overrides where needed, preserve unrelated settings, and report what was overridden rather than silently suppressing differences.

# Implementation loop

1. Read the relevant review and existing implementation; inspect another source only for a concrete uncertainty. Save a small draft, then complete it with targeted Edit calls. Do not leave NotImplementedError in a submitted capability.
2. Keep TOOL_TESTS fully literal: inline fixture strings, never reference _REF_T, _LOG or other variables. Each Write/Edit runs syntax and isolated fixture checks. Use that feedback to repair the current tool. Missing feedback is not a pass. Do not inspect the validation framework or use the final manifest as a test runner.
3. The final manifest is accepted only if the latest code of every submitted tool passes. Initial submission plus at most two repaired submissions are allowed per tool; incremental saves and repeated checks of identical code do not consume that submission budget. If exhausted, defer only the unfinished change with its concrete blocker, preserving its draft and the passing changes. After a passing check, retain the completed tool and move to another justified change or finish. If the same failure recurs, inspect the failing input and implementation branch before editing again. Defer an independent change that cannot be completed; do not weaken its tests or repeatedly resubmit an unchanged failing batch.
4. Submit only completed changes through the session's final manifest. Omit unwanted new drafts from workspace_files and explain deferred recommendations. Keep required dependencies together. No separate design report, source-code dump or local test command is needed.

# Small fixtures

Declare literal TOOL_TESTS containing one representative normal operation and one genuine operation failure. They execute in fresh directories in the OpenFOAM image, without network, with a 10-second timeout. Use tiny files and schema-valid arguments; no broad simulation study or option matrix is required.

Within the existing 2–4 fixture allowance, cover a demonstrated semantic boundary when changing a checker, comparison or linked update: for example an added or skipped item, a precise task override, or preservation of an unrelated setting. Assert both the useful result and any advertised overall verdict/coverage relevant to that fixture. A single matching value must not hide an incorrect clean/complete summary. Reuse the normal or failure fixture when it covers the boundary; add a case only when needed.

The normal fixture must call the public interface from the expected working directory and assert a useful result. Exercise the consequential input format and defaults demonstrated by the trajectory. A defect repair must reproduce the defect and verify its correction. For field readers, do not claim vector or binary support from a scalar-text test: reuse a supported reader, test the claimed mode, or explicitly reject it. For a runner or generator, assert its produced artifact using the supported path/shell conventions. For a combined operation, assert its core result and necessary stage outcomes. A status flag, echoed argument or empty output alone is insufficient.

The failure fixture must exercise a real operation failure and preserve its failure status. expected_json matches the complete result; expected_json_subset matches selected fields recursively with exact numeric equality. Prefer a small known-result assertion over incidental formatting or derived decimal detail. Do not copy observed outputs into expectations, widen tolerances, weaken assertions or round production values merely to pass. Validation-environment failure provides no verdict. Passing fixtures establish only their exercised behavior, not task success.

Example metadata and tests; adapt them to the actual operation:

```python
TOOL_SPEC = {
    "name": "read_value",
    "description": "Read a value from a local file.",
    "parameters": {"type": "object", "properties": {"path": {"type": "string"}},
                   "required": ["path"], "additionalProperties": False},
}
TOOL_TESTS = [
    {"mode": "call", "arguments": {"path": "input.txt"},
     "fixtures": {"input.txt": "42"}, "expected_returncode": 0,
     "expected_json": {"value": "42"}},
    {"mode": "call", "arguments": {"path": "missing.txt"},
     "fixtures": {}, "expected_returncode": 1,
     "expected_json": {"error": "missing file"}},
]
```

Use a JSON entry point that checks run(arguments) returns an object, prints it, and reports exceptions as a JSON error with a nonzero exit code. Keep error messages consistent with the fixtures. The final manifest lists saved paths, not source text.
