# Adapt an OpenFOAM case

## Read and plan

Read the matching tutorial card, Allrun and active dictionaries together. Search the library if solver, geometry, phases or patch roles differ. Trace generated files to their inputs. Compare scaled bounds, base resolution and patch types separately. A base grid and nominal deltaT can coexist with refinement and Courant control. Follow explicit requirements for fixed stepping, mesh or spanwise resolution.

## Edit and audit before the solve

- Map each boundary quantity to its patch type and active coefficient. A zeroGradient patch ignores refValue. For inletOutlet, inletValue governs reverse flow. Distinguish initial cells, prescribed inflow and backflow. Keep independent fields and phases separate. Check viscosity dimensions before converting units.
- Use `find_dictionary_entries` for unfamiliar entries and `set_dictionary_value` with expect_old and concise=true for known literals. Use `set_initial_fields` in background mode to retain region overrides or uniform mode to update every region initializing the named field. Check generated cells and persistent boundary templates separately.
- Before editing a staged or supplied case, save the checks in `../.rsi-input-checks.json`. Put requested literal values in `task_values` (file, entry, value). Use `preserve_files` for dictionaries whose other entries should carry over, or `retain` (file, entry) for individual leaves. Use `pressure_anchor` for a mesh-derived datum after meshing.
- Before solving, call `audit_case_changes` with `declared=true` and `reference` set to the source of the working copy. Submission repeats this check. For a missing entry, use the reported paths to locate the actual input. Check generated geometry and macro-expanded fields with native OpenFOAM utilities. Keep expected values tied to the request during repairs.
- Determine expected writes from start time, interval, units and end time. Inspect residualControl and purgeWrite when scheduled outputs are required. A steady convergence target may allow early termination.

## Run, verify and submit

Check the selected mesh dictionary path and the mesher exit status. Confirm mesh points and patch types, then complete the remaining Allrun stages in order. Reuse a valid mesh on solver-only repairs. runApplication may skip a stage with an existing log. For adjustPhi failures, check the pressure datum, adjustable outlet flux and initial velocity.

Use `check_solver_status` for the solver log, endpoint and required_times. Inspect reconstructed fields where required. Use `validate_simulation` with a separate expectation file for outstanding geometry, cell or write checks. With reader errors on initial directives, inspect the active dictionary using OpenFOAM and read the solver-written fields separately. Resolve failed checks and review_items. Keep completed logs and fields. If an input needs changing after a completed run, use `clean_time_directories` in trial_copy mode, omit the outputs and logs to regenerate and verify the replacement before moving it into place.

Batch independent checks. Once the requested inputs, solver endpoint and outputs are verified, submit in one bash call.

    echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT
