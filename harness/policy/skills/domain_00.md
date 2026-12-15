# Duct, step and shock flows

## Staged tutorial inputs

### pitzDaily
Use the working system/blockMeshDict if Allrun’s installed -dict path is unavailable. Run blockMesh once. Set the requested inlet U, nu and outlet p type. When the last fixed-pressure outlet becomes zeroGradient, carry its datum to the active algorithm and obtain pRefCell with find_dictionary_entries mesh_patch on the generated outlet. An explicit gauge location takes precedence. For uniform normal inflow and one planar zeroGradient U outlet, a free initial through-flow can use Uin × Ain/Aout along the outward normal. Sum areas from the working inlet and outlet faces. Audit the outlet type, inlet speed and nu together. Include pressure_anchor when transferring the datum. Preserve the valid mesh and Courant controls on solver retries.

### forwardStep
Use rhoCentralFoam and read the prescribed speed and temperature into boundaryField/inlet/value in 0/U and 0/T. Preserve the staged internal and reverse-flow states for inlet-only changes. Check the two inlet literals together, slip on the obstacle and the requested physical write interval.

### obliqueShock
Check five active boundary values together: inlet and top U vectors, inlet and top T, and inlet p. Use the signed top components verbatim. Read molWeight, Cp, mu and Pr in constant/physicalProperties. For inlet and top boundary sweeps, preserve compatible interior values, top pressure law and time controls.

### wedge
Compare the scaled bounding box with the requested x/y/z limits. The supplied 2D mesh has finite thickness and empty spanwise faces. Check the three fixed inlet values in 0/U, 0/T and 0/p together, plus obstacle slip and the normalized thermodynamic inputs. An inlet-only change preserves the staged interior.

## Applicability

Use for blockMesh ducts, steps and shock geometries. Match solver and compressibility first, then distinguish a deflecting boundary from a physical step or wedge. A transonic Mach target calls for a compressible reference even when the solver is unspecified. Preserve the staged inlet, outlet and spanwise topology when adapting values. See `/policy/skills/general.md` for the workflow.

### Not covered

These candidate families require a different reference and are not described here: adjoint shape optimisation with porous penalisation (001), experimental/mapped or recycled inlets (008, 026), pulsating/coded inlet (036), passive-scalar transport on a prescribed U (223), inviscid potential flow (225), transient LES channel with cyclic patches and a body-force constraint (043), compressible LES step (070), 3D rarefied DSMC (121-124), hypersonic slip-flow rhoCentralFoam (088), underexpanded axisymmetric jet (087), MHD (125), the Black-Scholes financial solver (060), and the homogeneous-turbulence DNS box (248).

## Recommended cases

- /cases/046_pitzDaily — incompressible transient RANS backward-facing step (pimpleFoam, kEpsilon, wall functions); use for Pitz-Daily-type tasks, including the transient run target (endTime 0.3 s).
- /cases/065_forwardStep — compressible step with pressure-based PIMPLE (rhoPimpleFoam, laminar, waveTransmissive outlet); use when the task specifies a compressible/transonic pressure-based solver.
- /cases/086_obliqueShock — inviscid supersonic oblique shock imposed by a deflecting top wall (rhoCentralFoam, Kurganov); use for shock-deflection tasks where a wall BC defines the post-shock state.
- /cases/002_pitzDaily — steady incompressible RANS step (simpleFoam, SIMPLE, relaxationFactors, residualControl); use when a converged steady solution is required rather than a finite transient.
- /cases/082_forwardStep — density-based rhoCentralFoam on a solid step with a `slip` obstacle, `zeroGradient` outlet pressure and `inletOutlet` outlet velocity and temperature; use for rhoCentralFoam on the step geometry where imposed top-wall values are not appropriate.
- /cases/085_wedge15Ma5 — supersonic shock from a real wedge ramp geometry (rhoCentralFoam, slip obstacle, fixed deltaT); use when the task requires wedge geometry rather than a deflecting wall.

## Case setup

### Setup order

blockMesh (geometry and patch names) -> initial fields in `0/` -> `constant/physicalProperties` -> `constant/momentumTransport` -> `system/fvSchemes` -> `system/fvSolution` -> `system/controlDict`. Initialise every field the chosen solver requires; use the active model to distinguish required fields from unused alternatives supplied in `0/`. After initialisation, inspect the live initial state before a long run.

### The incompressible step (046_pitzDaily, core)

- `0/U` `inlet{fixedValue}` -> set the requested inlet velocity vector. Preserve compatible `0/k` and `0/epsilon` values unless the task specifies new turbulence quantities or a maintained intensity/length-scale relation; only then derive the linked values and check their units and positivity. The tutorial's fixed values do not establish a mandatory scaling with U.
- `constant/physicalProperties` `nu` -> task kinematic viscosity -> check the resulting Reynolds number against the requested one.
- When the last fixed-pressure patch changes, carry its gauge to a face owner as in the pitzDaily card. A prescribed gauge location takes precedence. Recompute the label after remeshing.

  For a startup continuity failure inspect `check_solver_status.flow_balance`. For a planar adjustable outlet with other outflows, use mean normal velocity `(Q_in − Q_other_out) / A_out`, with positive flow magnitudes. For a prescribed interior, reversing flow or multiple adjustable outlets, determine a compatible flux distribution from those conditions.
- Wall BCs form a linked set: `0/U` `noSlip`, `0/k` `kqRWallFunction`, `0/epsilon` `epsilonWallFunction`, `0/nut` `nutkWallFunction`; change them together and keep `frontAndBack{empty}` (2D).
- The Pitz-Daily mesh vertices are in millimetres (`convertToMeters 0.001`). After a geometry edit, verify that Allrun meshes the edited dictionary and check the resulting dimensions and patches.
- 046 ships `0/nuTilda`, and 002 ships `0/{omega,f,v2}`, while the model is kEpsilon; these are unused files, not a defect.
- Run target: 046 is a finite transient (endTime 0.3 s, deltaT 1e-4, `adjustTimeStep yes`, `maxCo 5`) — do not extend it to statistical steady state unless asked. 002 stops on `residualControl` (endTime 2000 is an iteration cap), so its target is steady convergence of the controlled residuals.

### The compressible pressure-based step (065_forwardStep, core)

- 065 is non-dimensional: `0/p` internalField 1, `0/T` 1, `0/U` (3 0 0); with `Cp 2.5` and `molWeight 11640.3` the sound speed is 1 and Ma = 3. Use the stated gas properties when the task specifies this normalization, including when it gives inlet values in Pa, K and m/s. For a different gas, check the Mach number from its own gas constant and inlet temperature.
- `0/p outlet{waveTransmissive}` with `psi thermo:psi`, gamma, `fieldInf` (reference pressure) and `lInf` (domain length) is the non-reflecting outlet -> set `fieldInf` from the prescribed far-field outlet pressure. An inlet-only or initial pressure change leaves this separate state unchanged.
- `constant/physicalProperties` `thermoType` (hePsiThermo/pureMixture/hConst/perfectGas/sensibleInternalEnergy) and `mu 0` (inviscid Euler limit) define the physics; do not add viscosity unless the task asks for a viscous gas.
- `constant/momentumTransport` is `laminar`, so 065/082 need no turbulence fields; if RANS is requested for compressible flow, use a compatible compressible turbulence model, fields and wall conditions.
- `system/fvSolution` PIMPLE uses `nOuterCorrectors 2` and `transonic yes`; `system/fvSchemes` uses `div(phi,U) Gauss upwind` with limitedLinear for phid,p and e. Keep these for shock stability.
- `system/blockMeshDict` builds the solid step from three blocks with `defaultPatch{empty}`, keeps top/bottom as `symmetryPlane`, and names the step patch `obstacle`.
- Run target: transient to endTime 10 in non-dimensional time (writeInterval 0.5).

### Inviscid supersonic shock cases (086_obliqueShock, core)

- 086 imposes the shock through boundary values, not geometry: `0/U top{fixedValue (2.61933 -0.50632 0)}` and `0/T top{fixedValue 1.25853}` set the deflected post-shock state consistent with `inlet (2.9 0 0)`, `p 1`, `T 1`, with `0/p top` zeroGradient. When the task quotes the inlet and post-shock top-wall `U` and `T` as literals, enter those numbers on the named patches and apply any other explicit requirements to their respective inputs.

  Use a shock relation to derive an unspecified downstream state only when the upstream thermodynamic state and Mach number are known and the shock angle or flow deflection selects a solution. For a deflection angle, check the attached-shock range and document the chosen branch. Keep independently prescribed inlet and top values, including their vector components.

- `constant/physicalProperties` in this normalized-thermo family (065/085/086, `hePsiThermo`/`pureMixture`) nests the data under `mixture`: `mixture/specie/molWeight`, `mixture/thermodynamics/{Cp,Hf}`, `mixture/transport/{mu,Pr}`. Use those `/` paths for `foamDictionary -entry`, `set_dictionary_value` and `task_values`; `mixture/molWeight`, `mixture/thermo/Cp` and `mixture/mu` fail with `FOAM FATAL IO ERROR: Cannot find entry`. A different thermo type nests differently, so print `mixture` first, or call `find_dictionary_entries` with `molWeight`/`Cp`/`mu` and `file_glob constant/*`, when the layout differs.
- `system/fvSchemes` sets `fluxScheme Kurganov` and `reconstruct(rho) vanLeer / reconstruct(U) vanLeerV / reconstruct(T) vanLeer`; `system/fvSolution` uses a diagonal solver for `(rho|rhoU|rhoE)`. Keep these with rhoCentralFoam.
- The numbered 086 case has no `Allrun`. Inspect any script already supplied with a staged copy. Otherwise run `blockMesh` from `system/blockMeshDict`, then the application named in `controlDict` (rhoCentralFoam, `adjustTimeStep yes`, maxCo 0.2).
- 082_forwardStep uses the same solver on the 065 step geometry, with `outlet` p zeroGradient, U and T `inletOutlet`, and `obstacle` `slip`. An inlet-only edit belongs to `boundaryField/inlet/value`. Preserve `internalField` and the outlet's reverse-flow `inletValue` unless the task specifies those states.
- 085_wedge15Ma5 builds the ramp into the mesh (two-block blockMeshDict, inclined face, `obstacle` slip) and runs a fixed deltaT with `adjustTimeStep no`; use it when the shock must come from a wedge geometry rather than imposed wall values.

## Checks

- Confirm which mesh dict is used (Allrun `-dict` path vs `system/blockMeshDict`) and that every patch in `0/*` exists in the mesh boundary; `frontAndBack`/`defaultFaces` stay `empty` for 2D and one cell thick.
- Verify dimensions and units: incompressible p [0 2 -2] with a fixed pressure datum; compressible p [1 -1 -2] absolute with a matching T; U [0 1 -1]. In the normalized gas examples (065, 082, 085, 086), verify the Mach number using the active gas constants, inlet temperature and speed.
- Turbulent cases: check the wall functions (U, k, epsilon, nut) agree with the `momentumTransport` model and that inlet turbulence values satisfy any explicit turbulence requirements. Unused turbulence files alone do not activate turbulence; check the selected model.
- Compressible outlet: `waveTransmissive` needs `psi thermo:psi` and a reference pressure; rhoCentralFoam references use zeroGradient/inletOutlet instead. Match the outlet type to the chosen reference before editing.
- After a solver-family change (transient -> steady SIMPLE, incompressible -> compressible) transfer the compatible model, fields, schemes and solver controls from the new reference. Recheck the task’s material properties, boundary conditions, geometry and run targets after the transfer.
- Extra diagnosis, only when the symptom appears: divergence in the first steps of a compressible run (reduce maxCo / enable adjustTimeStep, re-check p/T/U and fieldInf consistency); recirculation or reattachment mismatches (check turbulence inlet values and near-wall mesh, not only U); zero forces/probes (patch name mismatch after a geometry edit).
- Prefer existing solver logs, `checkMesh`, and the function objects already in `controlDict` over new validation frameworks. At solve time the staged case can be checked with `python -m rsi.case_cli` inspect/fields/diagnose/validate.
