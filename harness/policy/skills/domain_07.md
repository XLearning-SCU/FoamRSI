# Gravity-driven multiphase free surfaces

## Staged tutorial inputs

### damBreakWithObstacle
Check each phase’s density and viscosity with its own units. Compare the requested base grid, nominal deltaT and write interval with the staged controls. Use preserve_files for compatible mesh and phase dictionaries and list the requested edits in task_values. For adaptive runs retain the active mesh changer, adjustTimeStep, writeControl and Courant limits. Fixed mesh and fixed stepping are independent requirements. For literal hex blocks, blocks/<index>/cells reads the three local cell counts. Verify the generated base grid before refinement, the obstacle patch, initialized liquid and physical write times.

## Applicability

Use this skill for transient gravity-driven free-surface flows in a closed or open-topped tank: dam-break collapse of one or more liquid columns into air, tank discharge through an opening, and submerged gas-bubble expansion under a free surface. The shared structure is a blockMesh tank, a volume-of-fraction (VoF) interface field initialized by setFields, gravity in `constant/g`, no-slip walls plus an `atmosphere` patch, and Courant-limited adjustable (physical) time stepping.

### Unsupported subfamilies

- `069_decompressionTank` — single-phase compressible liquid discharge (`rhoPimpleFoam`, rPolynomial water EOS, transonic) with no VoF interface: a different governing-equation set, not covered by any reference above.
- `145_damBreak4phase` — `multiphaseEulerFoam` Eulerian `basicMultiphaseSystem`, a multi-fluid formulation distinct from the VoF references. Use only if an Eulerian (not interface-capturing) treatment is requested; unverified here.
- `170_damBreak4phase` — `compressibleMultiphaseInterFoam`, compressible four-phase VoF: a distinct solver not covered by the incompressible four-phase reference. Use only if a compressible multiphase VoF task requires it, and verify it against its own files.

## Recommended cases

Match phase count and energy coupling. For two phases, use `interFoam` with constant `nu` and `rho`, or `compressibleInterFoam` when the task requires gas compression or energy. Use `multiphaseInterFoam` for three or more incompressible immiscible phases.

- `/cases/177_damBreakWithObstacle` — 3D `interFoam` two-phase dam break with obstacle and adaptive refinement; default for incompressible water/air free-surface tasks.
- `/cases/141_damBreak` — `compressibleInterFoam` with energy, `pMin` and VoF turbulence damping; use when compressibility, temperature or a blast is involved.
- `/cases/174_damBreak4phase` — four-phase `multiphaseInterFoam` with `sigmas` list and RAS kEpsilon; use for three-or-more immiscible liquid collapse.
- `/cases/184_damBreak` — quasi-2D `interFoam` dam break with named wall patches; simpler geometry when a 2D tank suffices.
- `/cases/140_depthCharge2D` — `compressibleInterFoam` submerged pressurized bubble; underwater-explosion / bubble-expansion subfamily (3D parallel sibling `136_depthCharge3D`).
- `/cases/169_damBreak` — `interMixingFoam` three-phase with diffusion; use only when a partially-miscible third phase is required.
- `/cases/203_damBreakPorousBaffle` — `interFoam` with `createBaffles` + `porousBafflePressure`; use when a porous internal barrier is required.
- `/cases/191_containerDischarge2D` — `interFoam` container discharge through a base hole; use for opening-driven discharge rather than dam break.

### Variants

- **`203_damBreakPorousBaffle`** — `interFoam` with a porous internal baffle. Decisive difference: `Allrun` runs `blockMesh`, `setFields`, then `createBaffles -overwrite`, and `system/createBafflesDict` defines a `cyclic` baffle pair carrying `porousBafflePressure` on `p_rgh`; the baffle faces are selected by the `searchablePlate` in `createBafflesDict`. Use when flow through a porous barrier is required.
- **`191_containerDischarge2D`** — The opening uses the same `interFoam` boundary vocabulary.

## Case setup

### `interFoam` two-phase dam break

The workhorse. Verified in `177_damBreakWithObstacle` (3D, obstacle, adaptive mesh refinement) and `184_damBreak` (quasi-2D, obstacle). Both are `interFoam`, laminar, `sigma` in `constant/phaseProperties`, `alpha.water` VoF.

Key files: `system/controlDict` (`application interFoam`, `adjustTimeStep yes`, `maxCo`/`maxAlphaCo`), `constant/phaseProperties` (`phases (water air);` and `sigma`), `constant/physicalProperties.water` (`viscosityModel constant;` with `nu`/`rho`), `0/alpha.water`, `0/U`, `0/p_rgh`, `system/setFieldsDict`.

Boundary topology (verified in `177`): `atmosphere` on the y-max face uses `pressureInletOutletVelocity` for U, `prghTotalPressure` for p_rgh, `inletOutlet` for alpha.water; walls use `noSlip` (or a `uniformFixedValue` zero) for U and `fixedFluxPressure` for p_rgh; `177` has no empty patch. In `184` the front/back faces are empty. In `177` the walls are a single `walls` patch and the obstacle is cut by `topoSet` plus `subsetMesh -overwrite c0 -patch walls` in `Allrun`; `184` uses named wall patches directly.

**Resolution and time control.** Check which mesh the requested counts describe. When adapting a base grid, preserve the staged interface refiner and Courant limits if compatible. A prescribed uniform grid or fixed time step requires a separate check of resolution and stability. Read the active settings from the working mesh and control dictionaries.

Keep the existing `maxDeltaT` unless the task specifies a cap. If the wording appears to conflict, state the chosen interpretation rather than silently setting `topoChanger type none` or disabling adaptive stepping. Under `simulationType laminar`, any `0/k`, `0/omega` or `0/nut` files are inert — leave them in place rather than deleting them.

Adaptation examples (reference-specific; check the live file the run reads):

- Initial water column → `system/setFieldsDict` `boxToCell` box → after `setFields`, confirm the live `alpha.water` field is 1 inside the box and 0 outside.
- Phase properties → read the active density and viscosity dictionary for each phase. Match units to the entry. For a kinematic viscosity in m²/s use `nu` directly. For a dynamic viscosity in Pa·s and a solver that takes `nu`, divide by that phase’s density. If units are omitted, use the named quantity and the staged material model to justify the interpretation. Verify both phases independently.

- Surface tension → `constant/phaseProperties` `sigma` → confirm the value and units (N/m) match the task.
- Obstacle geometry → `system/blockMeshDict` vertices/blocks (or `system/topoSetDict` for `177`) → re-run `blockMesh` (and `subsetMesh`) and confirm the obstacle faces appear as wall patches in `constant/polyMesh/boundary`.

Run target: physical end time in `controlDict` (`endTime 2` in `177`, `1` in `184`). This is a finite transient; do not impose steady-state convergence.

### `compressibleInterFoam` two-phase with energy

Use when the gas phase is pressurized/compressed or a blast/shock is present. Verified in `141_damBreak` (surface dam break, kEpsilon RAS + VoF turbulence damping) and `140_depthCharge2D` / `136_depthCharge3D` (submerged bubble).

Decisive differences from `interFoam`:

- `constant/phaseProperties` contains `pMin` and `sigma` (a constant, or a `liquidProperties` phase reference).
- `constant/physicalProperties.<phase>` uses `thermoType { type heRhoThermo; mixture pureMixture; ... energy sensibleInternalEnergy; }` with a per-phase EOS: air `perfectGas`; water `liquid`/`H2O` in `141`, `rPolynomial` in `136`.
- Required fields include `0/T` (and `0/p`), not just `U`/`p_rgh`/`alpha.water`.
- `141` adds `constant/fvModels` with `VoFTurbulenceDamping` — needed when a RAS model is used with VoF to avoid over-production at the interface.

Initialization for a pressurized bubble (`136_depthCharge3D/system/setFieldsDict`): `sphereToCell` sets `alpha.water 0`, elevated `p_rgh`/`p` and `T`; a second `boxToCell` sets the upper region to air. This is the pattern for the depth-charge / underwater-explosion subfamily.

Run target: finite transient (`endTime 1` in `141`, `0.5` in `136`). `136` runs in parallel (`decomposePar`/`runParallel`/`reconstructPar`).

### `multiphaseInterFoam` three/four-phase

Use 174 for immiscible phases (water/oil/mercury/air, RAS kEpsilon). For a partially miscible pair, 169 uses `interMixingFoam` and the diffusion coefficient `D23`.

Key differences from `interFoam`:

- In 174, `constant/phaseProperties` lists all six phase pairs in `sigmas`. In 169 it specifies `sigma12` and `sigma13` for the interfaces with air.
- One `alpha.<phase>` field per phase, all initialized consistently in `setFieldsDict`; the sum must be 1 in every cell (`174` sets `alpha.air 1` and overwrites the liquid boxes).
- `174` uses `alphaContactAngle` on walls with a per-pair `theta0` (verified 90 degrees); `169` uses `zeroGradient` on walls and `inletOutlet` at the atmosphere.
- `174` uses RAS kEpsilon with wall functions; `169` is laminar.
- `174` solves `"alpha.*"` with `nAlphaSubCycles 4; cAlpha 1;` and a `pcorr` step.

`169_damBreak` (`interMixingFoam`) is a distinct solver: three phases `(air other water)`, `sigma12`/`sigma13`, and a `D23` diffusivity; its template `0/alpha.water.orig` is filed under `object alpha3`. Use it only when a partially-miscible third phase with diffusion is required; otherwise prefer `multiphaseInterFoam`.

Run target: finite transient (`endTime 6` in `174`, `2` in `169`).

### Setup order

Follow the reference `Allrun`: `blockMesh` → (`topoSet`/`subsetMesh` if the obstacle is cut) → `setFields` → solver; for `203`, `createBaffles -overwrite` runs after `setFields` and before the solver. Read `Allrun` first: it names the dictionary the run actually reads and any step that regenerates `0/`. Do not skip `setFields` — the `0/alpha.*` fields are uniform and the initial column comes only from `setFieldsDict`.

**Cases that ship only `*.orig` templates.** `177` has `0/U.orig` and `0/alpha.water.orig` with no plain `U`/`alpha.water`, `184` has only `0/alpha.water.orig`, and `169` has `alpha.{air,water,other}.orig`. These run unchanged: OpenFOAM's file reader falls back to `<field>.orig` when `<field>` is absent, so the solver reads `U` from the template while `setFields` writes the live `0/alpha.water` (1 inside the `boxToCell`, 0 outside). Do not hand-copy the `.orig` files, and do not conclude the case is broken. Run the `Allrun` order, then confirm the live field exists; when the task changes an initial value, edit the `.orig` file that exists and re-check the live `0/` file after initialization in case a setup step rewrote it.

## Checks

- Confirm `application` in `system/controlDict` matches the chosen reference and that the solver and utilities exist in the installed version.
- Confirm the model's field set is complete and consistent: for `compressibleInterFoam` that `0/T` and `0/p` exist and `pMin` is set; for a RAS model with VoF that any turbulence-damping entry in `constant/fvModels` matches the model in use.
- Check phase fractions against the solver and `setFieldsDict`. Two-phase references such as 177 initialize one independent fraction, with the other given by its complement. In 174 and 169 check the separate phase fields and their sum in each cell.
- After `setFields`, verify the intended region is actually occupied (live `alpha.*` fields, not just the dict).
- Verify `constant/g` direction and magnitude match the task (`177` and `191` use `(0 0 -9.81)`, while `184` uses `(0 -9.81 0)`).
- Verify the `atmosphere` patch and the pressure reference are mutually consistent: incompressible references use `p_rgh` internal field `0`, `compressibleInterFoam` uses `1e5`. A mismatch here is a common cause of immediate divergence.
- Verify wall vs atmosphere patch types after any mesh change; `empty` front/back faces are required for quasi-2D cases, and a patch-regenerating step (`subsetMesh`, `createBaffles`) must leave the patch names used in `0/` valid.
- Check `adjustTimeStep` and the reference's own `maxCo`/`maxAlphaCo` (`177`, `174` and `136` use 0.5, `141` uses 1, `203` uses 0.1); do not copy one value across references. This is physical transient stepping with an interface sub-cycle limit — do not switch to local time stepping unless the task asks. Where the reference carries a `dynamicMeshDict` interface refiner (`177`), confirm it is still active after editing and report the retained mechanism.
- For `203`, confirm the baffle patches exist in `constant/polyMesh/boundary` after `createBaffles` and that `porousBafflePressure` is applied on both halves.
- Optional diagnosis, only for the stated symptom: interface smearing → check the `div(phi,alpha)` scheme and `cAlpha`; immediate divergence → check the `p_rgh` reference and `pMin`; over-produced turbulence with a RAS + VoF model → check `constant/fvModels`.
- Workflow: `/policy/skills/general.md`.
