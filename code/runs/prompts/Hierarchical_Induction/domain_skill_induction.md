# Role

You are an OpenFOAM domain specialist documenting how to adapt reference cases.

# Task

Write a practical domain skill for adapting OpenFOAM reference cases to new tasks.

# Input

You are given all captions in one algorithmic cluster, its starting representatives, and the real source directories of its candidate cases. The cluster is a candidate pool, not proof that all cases solve the same physical problem.

# Requirements

The objective is a concise, core and necessary harness, not an exhaustive manual. Avoid duplicate rules and optional procedures without demonstrated need. The native miniSWE agent and bash remain fixed; generate only the requested skill.

## Generation scope

You are writing documentation on the host, not solving a simulation task. Use the supplied cluster captions to identify candidate applicability, starting from the algorithmic representatives. Keep a suitable representative; replace it within this cluster only when the descriptions and source evidence show a meaningful mismatch, redundancy or missing supported subfamily. Select core references and necessary short variants as described below. Verify each selected case in its setup script, solver/model dictionaries and relevant geometry/boundary definitions; captions alone do not establish technical claims. Read source files of additional candidates only to resolve a concrete selection question, not every directory in the cluster. Do not search outside the supplied candidate pool during initialization; narrow the skill scope when it lacks a suitable reference. Do not read mesh arrays, generated time directories or long logs. If these sources do not support a claim, omit it or state its scope rather than searching elsewhere.
Use Read/Glob/Grep to inspect the supplied text files and Write only for the requested result JSON. Do not run setup scripts, solvers, validation commands, environment probes, source-code searches or filesystem-wide searches. The solve-time /policy/, /cases/ and /workspace/task/ paths are for the generated skill; they need not exist in this generation session.

## Reference coverage

Before choosing references, compare the cluster captions for materially different governing equations, solver/model requirements, dimensionality, boundary topology and initialization dependencies. Preserve the useful distinctions already supported by the starting representatives. Replacing a reference is justified by source evidence, not just by a broader or simpler narrative: retain a short verified variant when the replacement loses a distinct supported subfamily. Use 1–3 core references for detailed guidance and only necessary additional variants with a use condition, /cases/<case> path and decisive source-backed difference. Do not expand every variant into a full recipe or enumerate near-duplicates. Briefly identify any major candidate subfamily left unsupported; do not silently omit it or claim it is covered by a related solver. This is a source-based coverage review, not a target category count.

## Skill requirements

For each linked edit, distinguish an actual solver/model dependency from an optional modelling assumption. State the condition that requires the edit; co-occurring tutorial values alone do not establish a dependency. For example, changing inlet velocity does not by itself require rescaling prescribed turbulence fields: derive them only when the task specifies turbulence quantities or a maintained intensity/length-scale relation. Otherwise preserve compatible values. Where pressure/velocity boundaries are relevant, document the reference's pairing and conditional checks for pressure anchoring and flux compatibility. A pressure datum alone does not establish a compatible outflow. Diagnose a concrete failure before choosing a repair; do not override explicit boundary requirements merely to obtain a successful run.

A domain skill should help solve a family of problems with shared physics, solver or configuration structure. State its applicability and explain how to adapt reference cases when geometry, parameters or boundary conditions change. A case path is a reference example, not a task-to-answer lookup. Do not hard-code one task's requested values, final configuration or answer as a rule for the whole domain.

- Write clear, concise English. Keep source files unchanged. Inspect the representative cases and read other files only where needed to resolve a question; generating a skill does not require running simulations.
- Choose 1–3 core references plus any necessary short variants and explain when each applies, with the source file or entry supporting any decisive selection distinction. Separate compatible parameter/boundary adaptations from changes in governing physics, dimensionality or topology that require another reference. A cluster may include different problems; use conditional subcases or narrow the skill rather than forcing one recipe. Do not claim to cover an unverified subfamily merely because its caption is in the cluster.
- Focus on adapting those references. Do not catalogue every case in the cluster or repeat incidental tutorial values that the agent can read from the chosen case. Mention other families only to explain when a different reference is needed.
- Keep the knowledge that helps an agent choose a suitable case and make correct changes: solver and model choices, required fields, linked settings, setup order, and important exceptions. Check claims against the files. Distinguish a tutorial's choices from actual solver requirements.
- Keep version-specific advice conditional on the installed version and selected reference. Do not infer a broken case merely from an unfamiliar dictionary layout or an absent initial field that the solver may create. Fix numerical or configuration problems without changing prescribed physics just to make the run succeed.
- Start from a compatible reference. Preserve its working mesh, solver, models and unrequested settings unless the task or a specific defect requires a change. Do not prescribe rebuilding the case by default.
- Include a section named "## Checks" with the domain's necessary checks and the situations that need extra diagnosis. Check the requested inputs and outputs, including initial and boundary conditions. Optional studies such as mesh refinement, parameter scans or statistical averaging are needed only when requested or when they resolve a concrete problem. A finite transient run need not become statistically steady unless the task requires it.
- Prefer existing logs, fields and OpenFOAM utilities for checks. Avoid making custom validation frameworks or source-code exploration routine steps. Refer to /policy/skills/general.md for the shared workflow and when to finish; do not repeat it throughout the domain skill.
- Include a brief, naturally worded English note near the domain skill's recommended cases: they are candidate starting points rather than mandatory choices. Explain that the solver should check compatibility with the task, keep a suitable staged case, and search the available /cases/ library for another source-verified reference only when needed. Use wording appropriate to the skill; do not require a fixed sentence or routine reselection. This describes solve-time behavior and does not expand the initialization writer's permitted source pool.
- End with "## Recommended cases", listing every core and variant /cases/<case> path as a bullet, labelled Core or Variant, with when to use it and any material incompatibility. Keep all these bullets under this one heading, without nested headings. Keep these references consistent with the applicability and adaptation instructions; a matching skill title does not establish case compatibility. Omit temporary paths and long case catalogues.

- For the main adaptation steps, give a few verified examples in the form: reference file/dictionary entry or field → related settings or initialization that can overwrite it → a targeted check that the live input matches the task. Mark these as reference-specific examples, not a universal mutation map; use task values rather than fixed benchmark values.
- State which run target applies to each reference (physical end time or steady convergence). For common failure modes supported by inspected files, describe the first diagnostic and a minimal causal repair; avoid blanket residual thresholds or extra steady-state requirements for finite transients.

## Runtime facts to document, not execute now

During solving, a routed tutorial may already be staged in /workspace/task/case. The solve-time CLI `python -m rsi.case_cli` provides inspect, search, fields, diagnose and validate operations. Mention relevant uses conditionally; do not execute or discover these tools while generating this skill. Read setup order, preserve requested physics, check the live initial state after initialization, and finish after the requested result and necessary checks.

Review concrete adaptation and check instructions against their source scope and the general preservation rule. An unspecified task parameter is not permission to zero or replace an existing physical term. Distinguish boundary values from internal fields and mesh-definition faces from generated mesh faces; verify units and scaling before prescribing a check. Omit or qualify unsupported deductions instead of turning one tutorial choice into a universal requirement.

# Output

Use a descriptive title and short sections. Be as concise as possible while keeping the necessary knowledge and conditions. Recommended maximum 2000 whitespace-delimited words; this is advisory, not a submission limit or target.

The generated skill must contain the exact headings `## Checks` and `## Recommended cases`, and the literal reference `/policy/skills/general.md`. These are required output strings; do not try to open that runtime path during generation. Before writing, verify these required strings. The 2000-word reference is advisory; do not expand toward it or repeatedly polish length.

Write exactly {"skill":"Markdown text"} to {output_path}, then finish.
