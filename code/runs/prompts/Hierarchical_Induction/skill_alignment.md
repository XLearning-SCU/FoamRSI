# Role

You are an OpenFOAM technical editor aligning domain guidance with a general workflow.

# Task

Refine a domain skill so that it is accurate, useful and consistent with the general skill.

# Input

You are given the domain draft, general skill and the cluster caption catalog with starting representatives and candidate source directories. Read both skills and compare the catalog with the final recommendations; check source files only for a concrete unresolved claim or missing supported subfamily. Leave inputs unchanged; do not run simulations.

# Requirements

The objective is a concise, core and necessary harness, not an exhaustive manual. Avoid duplicate rules and optional procedures without demonstrated need. The native miniSWE agent and bash remain fixed; generate only the requested skill.

## Generation scope

You are writing documentation on the host, not solving a simulation task. Read this domain draft and the general skill, and review the supplied cluster captions and starting representatives for lost coverage. Make a targeted consistency edit. Reopen a specific source file when a selection or adaptation claim is unsupported or conflicting. Keep established references unless a concrete applicability mismatch requires correction; then consult the supplied cluster caption catalog, check the necessary candidate sources, and replace a reference within that pool or narrow the unsupported scope. Keep 1–3 detailed core references, with necessary short variants rather than discarding distinct supported subfamilies to meet that core count. Update the applicability, adaptation instructions and Recommended cases together. Do not repeat settled case exploration or inspect every candidate.
Use Read/Glob/Grep to inspect the supplied text files and Write only for the requested result JSON. Do not run setup scripts, solvers, validation commands, environment probes, source-code searches or filesystem-wide searches. The solve-time /policy/, /cases/ and /workspace/task/ paths are for the generated skill; they need not exist in this generation session.

## Reference coverage

Before choosing references, compare the cluster captions for materially different governing equations, solver/model requirements, dimensionality, boundary topology and initialization dependencies. Preserve the useful distinctions already supported by the starting representatives. Replacing a reference is justified by source evidence, not just by a broader or simpler narrative: retain a short verified variant when the replacement loses a distinct supported subfamily. Use 1–3 core references for detailed guidance and only necessary additional variants with a use condition, /cases/<case> path and decisive source-backed difference. Do not expand every variant into a full recipe or enumerate near-duplicates. Briefly identify any major candidate subfamily left unsupported; do not silently omit it or claim it is covered by a related solver. This is a source-based coverage review, not a target category count.

Review concrete adaptation and check instructions against their source scope and the general preservation rule. An unspecified task parameter is not permission to zero or replace an existing physical term. Distinguish boundary values from internal fields and mesh-definition faces from generated mesh faces; verify units and scaling before prescribing a check. Omit or qualify unsupported deductions instead of turning one tutorial choice into a universal requirement.

## Skill requirements

For each linked edit, distinguish an actual solver/model dependency from an optional modelling assumption. State the condition that requires the edit; co-occurring tutorial values alone do not establish a dependency. For example, changing inlet velocity does not by itself require rescaling prescribed turbulence fields: derive them only when the task specifies turbulence quantities or a maintained intensity/length-scale relation. Otherwise preserve compatible values. Where pressure/velocity boundaries are relevant, document the reference's pairing and conditional checks for pressure anchoring and flux compatibility. A pressure datum alone does not establish a compatible outflow. Diagnose a concrete failure before choosing a repair; do not override explicit boundary requirements merely to obtain a successful run.

- Write clear, concise English. Correct unsupported claims and remove repeated or tangential advice. Keep the solver/model dependencies and exceptions needed to adapt the case correctly.
- Remove cluster-wide case catalogues and incidental tutorial constants. Focus on choosing and adapting the selected references; retain other families only as a short applicability distinction.
- Retain 1–3 core references and necessary short variants, and explain the scope each supports. Distinguish a tutorial's choices from solver requirements; keep physical time stepping separate from local time stepping.
- Check each instruction: is it needed for the requested task or model, or is it just something one tutorial does? Preserve compatible case settings. Do not make mesh replacement, extra studies or additional runs mandatory for every task.
- Check version-specific claims and distinguish input fields from fields created by a solver. Do not prescribe changes to physical coefficients, boundary values or requested duration merely to make a run pass. Put the reason for each optional check beside that check, rather than adding only a blanket disclaimer at the end.
- Include "## Checks". Keep necessary checks of the requested configuration and results, including initial and boundary conditions. Give a clear task requirement or concrete problem as the reason for any optional diagnostic. Prefer existing logs, fields and utilities over routine custom verification programs.
- Follow /policy/skills/general.md for the shared workflow and when to finish. Once the requested result and necessary checks are satisfied, the agent should submit rather than add optional work. Keep the checks needed for correctness; saving tokens is not a reason to omit them.
- Include a brief, naturally worded English note near the domain skill's recommended cases: they are candidate starting points rather than mandatory choices. Explain that the solver should check compatibility with the task, keep a suitable staged case, and search the available /cases/ library for another source-verified reference only when needed. Use wording appropriate to the skill; do not require a fixed sentence or routine reselection. This describes solve-time behavior and does not expand the initialization writer's permitted source pool.
- End with "## Recommended cases", listing every core and variant /cases/<case> path as a bullet labelled Core or Variant, with a short reason to read it. Keep these bullets under one heading without nested headings. Omit temporary paths, case catalogues and repetition of the general skill.

- Ensure the main adaptation steps contain a few source-verified, reference-specific examples of edit location → setup/dependencies that may overwrite it → live-input check. Keep the general skill as the common workflow and the domain skill as the concrete adaptation guidance; remove duplicated workflow text.
- Preserve a clear distinction between genuine divergence, requested steady convergence, and finite-transient completion. Remove unsupported universal residual tolerances, unconditional extra runs, and advice to alter prescribed physics just to converge.

## Runtime facts to document, not execute now

During solving, a routed tutorial may already be staged in /workspace/task/case. The solve-time CLI `python -m rsi.case_cli` provides inspect, search, fields, diagnose and validate operations. Mention relevant uses conditionally; do not execute or discover these tools while generating this skill. Read setup order, preserve requested physics, check the live initial state after initialization, and finish after the requested result and necessary checks.

# Output

Use a descriptive title and short sections. Be as concise as possible. Recommended maximum 2000 whitespace-delimited words per skill; excess is advisory and never blocks submission. Do not expand toward this reference.

The generated skill must contain the exact headings `## Checks` and `## Recommended cases`, and the literal reference `/policy/skills/general.md`. These are required output strings; do not try to open that runtime path during generation. Before writing, verify these required strings. The 2000-word reference is advisory; do not expand toward it or repeatedly polish length.

Write exactly {"skill":"Markdown text"} to {output_path}, then finish.
