# Rotor–stator mixing

## Applicability

Internal flow driven by a rotor cell zone spinning about a fixed axis inside a stationary stator or vessel: the `mixerVessel2D` family (2-D `blockMesh`, one cell thick) and its 3-D `snappyHexMesh` relative. Not for an external freestream around a rotating body, nor for a rotor represented only by an actuator-disk source. In-scope solvers: `simpleFoam`, `pimpleFoam`, `interFoam`, `multiphaseInterFoam`, `multiphaseEulerFoam`, `driftFluxFoam`. Choose the reference by governing equations first, then adapt geometry, rotation settings and boundaries. The shared workflow is `/policy/skills/general.md`.

### Scope limits

Out of scope, each needing its own reference: single-rotating-frame solvers `SRFSimpleFoam`/`SRFPimpleFoam` with throughflow or freestream (030, 018); compressible/thermal `rhoPimpleFoam` mixers (076, 078); Lagrangian `particleFoam` (234); the `rotorDisk` fvModel (014); viscoelastic rod climbing (`compressibleInterFoam` in 137, `interFoam` in 179); external pipe/valve flows with cyclic or oscillating boundaries (011, 055, 238).

## Recommended cases

- `/cases/010_mixerVessel2DMRF` — steady single-phase MRF (`simpleFoam`, RAS kEpsilon), and the `MRFProperties` template for the multiphase MRF variants. Use for steady single-phase rotation.
- `/cases/053_impeller` — transient single-phase `pimpleFoam` with rotational `createNonConformalCouples`; interface transforms are tied to blade pitch (30°). Use for a resolved rotor sweep.
- `/cases/178_mixerVessel2D` — transient two-phase VOF `interFoam`, moving mesh, counter-rotating rotor/stator zones, `setFields` fill. Use when a deforming water/air free surface is part of the physics.
- `/cases/183_mixerVessel2DMRF` — water/oil VOF with MRF, zero gravity and `sigma 0.05`. Its rotor uses `fixedValue 0` and its `Allrun` skips the baffle/couple steps. The moving 178 uses water/air, `g (0 -9.81 0)` and `sigma 0.07`. Use when an interface matters but a resolved rotor sweep does not; cheaper than 178.
- `/cases/172_mixerVessel2DMRF` — N-phase VOF `multiphaseInterFoam` with MRF and a `sigmas` list. Use for three or more immiscible fluids; `interFoam` handles two.
- `/cases/146_mixerVessel2DMRF` — Euler–Euler `multiphaseEulerFoam` with MRF, per-phase fields and drag/virtual-mass/heat-transfer models. Use for dispersed/continuous phases with interphase exchange; incompatible with sharp-interface VOF.
- `/cases/129_mixerVessel2DMRF` — `driftFluxFoam` drift-flux mixture with MRF (Bingham-plastic sludge + water, `buoyantKEpsilon`). Use for a dense suspension with slip velocity and the `BinghamPlastic` sludge model. Water has constant viscosity in this reference.
- `/cases/196_mixerVessel` — 3-D `interFoam` mixer with `snappyHexMesh`, its own local `blockMeshDict`, parallel mesh generation and `setFields`, RAS kEpsilon. Use when the task vessel is genuinely 3-D with STL surfaces; the 2-D recipes do not transfer directly.

### Core configurations

1. `/cases/010_mixerVessel2DMRF` — steady single-phase MRF, `simpleFoam` + RAS `kEpsilon`; also the `MRFProperties` template reused by every MRF variant (129, 146, 172, 183). Scope: steady impeller-driven mixing; no free surface, no resolved rotor sweep.
2. `/cases/053_impeller` — transient single-phase moving mesh, `pimpleFoam` + `kEpsilon`; rotor and stator patches are coupled through `system/createNonConformalCouplesDict` (`transform rotational`, `rotationAxis (-1 0 0)`, 30° steps, one per blade passage, mirrored −30° steps on the outlet side). Scope: resolved rotor sweep, one phase.
3. `/cases/178_mixerVessel2D` — transient two-phase water/air VOF, `interFoam`, laminar; moving mesh with baffles + couples and a `setFields` initial fill. Scope: deforming free surface plus resolved sweep.

### Choosing the rotation model

Solver-independent; two source-verified representations:

- **MRF (frozen rotor)** — `constant/MRFProperties` entry (`cellZone rotor; origin (0 0 0); axis (0 0 1); omega 104.72;`). Walls of the rotor cell zone are zero velocity in the rotating frame (`fixedValue uniform (0 0 0)`), the stator wall is `noSlip`. No mesh motion, so the one-cell-thick `front`/`back` mesh stays 2-D; cheap, valid for steady `simpleFoam` and as a transient approximation.
- **Moving mesh** — `constant/dynamicMeshDict`, `solidBody`/`rotatingMotion` per cell zone. `053` uses one zone (`cellZone rotating; axis (1 0 0); omega 6.2832;`); `178` uses `motionSolverList` with a `rotor` entry (axis `(0 0 1)`) and a `stator` entry (axis `(0 0 -1)`), both at 6.2832 rad/s — the tutorial counter-rotates both zones, which is a tutorial choice, not a solver requirement; for a truly stationary stator, zero or remove the `stator` entry. Rotating and stationary zones must be joined by non-conformal couple patches.

`omega` is in rad/s in both dictionaries (010's 104.72 = 1000 rpm); never paste rpm. Use MRF when a frozen-rotor steady or quasi-steady answer suffices; use the moving mesh only when the rotor must physically sweep (transient torque, blade passing).

## Case setup

### Adapting the case

Preserve the working mesh, solver, schemes, models, time control and function objects; change only what the task requires. Edit location → what may overwrite it → live check:

- **Geometry / cell zones** (010, 183, 178, 129, 146, 172): `Allrun` runs `blockMesh -dict $FOAM_TUTORIALS/resources/blockMesh/mixerVessel2D`, so the case's own `system/blockMeshDict` is **not read** — point the script at an edited working copy of the resource, or drop `-dict` so the local one is used (the supplied local copies carry the same `hub … angle` definition); a geometry edit in the file the run does not read is silently lost.

  Variables: `hub, rotorBlades, rotorRegion, statorBlades, stator, halfDepth, angle`, plus block cell counts; the rotation cell zones are the `hex` entry names (`rotor`/`stator`, `rotating` in 053). Rerunning `blockMesh` on the working case regenerates `constant/polyMesh` and discards hand edits to mesh or patch files. Check that `cellZone` in `MRFProperties`/`dynamicMeshDict` equals the blockMesh zone name, and watch `convertToMeters` when rescaling. `196` uses its own local `blockMeshDict` plus `snappyHexMesh`, so edit there instead.

- **Rotation settings**: `constant/MRFProperties` (`cellZone`, `origin`, `axis`, `omega`) or `constant/dynamicMeshDict`. For 053 and 196 read `mover/omega`; in 178 read `mover/solvers/rotor/omega` and `mover/solvers/stator/omega`. In 053, `system/createNonConformalCouplesDict` pairs `(nonCoupleIn1 nonCoupleIn2)` … `(nonCoupleOut1 nonCoupleOut2)` with per-angle `rotationAngle` entries; changing the axis or the blade-passage count without updating these transforms leaves the interface uncoupled.
- **Boundaries must match the rotation model**, not the task wording: the same rotor wall is `fixedValue uniform (0 0 0)` under MRF and `movingWallVelocity` under a moving mesh. `front`/`back` are `empty` on the one-cell-thick direction. In 053, `0/U` assigns wall conditions to named original `nonCoupleIn*` and `nonCoupleOut*` patches, includes `setConstraintTypes` for constraint patches and gives the `nonCouple` group `movingWallSlipVelocity`. Inspect the generated couples and original wall patches separately.

**Setup order** — take it from `Allrun` and keep it:

- MRF 2-D (010, 183): `blockMesh -dict <resource>` → (`setFields` in 183) → solver.
- 178: `blockMesh` → `createBaffles -overwrite` → `splitBaffles -overwrite` → `createNonConformalCouples -overwrite nonCouple1 nonCouple2` → `setFields` → solver.
- 053: `blockMesh` → `createNonConformalCouples -overwrite` → solver.
- 196: `blockMesh` → `surfaceFeatures` → `decomposePar -noFields` → `snappyHexMesh -overwrite` → `createBaffles`/`splitBaffles` → `createNonConformalCouples` → `decomposePar -fields -copyZero` → parallel `setFields` → parallel solver → `reconstructParMesh -constant` → `reconstructPar`. `Allmesh` stages the vessel STL files; check the distributed fields and the `alpha.oil` initialization before solving.

Couple and baffle patch names exist only after those utilities run, so `0/` files must reference the generated names.

**Fields follow the solver, not the rotation model:**

- `simpleFoam`: `0/{U,p,k,epsilon,nut}`, `constant/momentumTransport` (RAS kEpsilon), `constant/physicalProperties` (`nu`).
- `pimpleFoam`: the same set plus time control (`deltaT`, `adjustTimeStep`, `maxCo`).
- `interFoam` / `multiphaseInterFoam`: `0/{U,p_rgh,alpha.<phase>}`, `constant/phaseProperties` (`phases`; `sigma`, or a `sigmas` list for `multiphaseInterFoam`), `constant/physicalProperties.<phase>`, `constant/g`, the selected `momentumTransport` (178/183 laminar, 196 RAS `kEpsilon` with `k`, `epsilon`, `nut`), and `system/setFieldsDict` (`setFields` must run before the solver).
- `multiphaseEulerFoam`: per-phase `0/{U,alpha,T}.<phase>`, `constant/momentumTransport.<phase>`, drag / virtual-mass / heat-transfer models in `phaseProperties`. This is a different governing-equation set, not a VOF variant.
- `driftFluxFoam`: `0/{U,p_rgh,alpha.<phase>,k,epsilon,nut}`, `phaseProperties` (`phases`, `relativeVelocityModel simple`), `momentumTransport` (`buoyantKEpsilon`), non-Newtonian `physicalProperties.sludge` (BinghamPlastic).

`g` is zeroed by tutorial choice in the isothermal 2-D cases (129, 146, 172, 183): do not carry that into a task that prescribes gravity, and never zero a gravity or source term the task prescribes.

## Checks

Follow the shared workflow in `/policy/skills/general.md`; domain checks after staging and adapting:

- `system/controlDict` `application` matches the reference family, and every initial field that solver requires exists in `0/`.
- Rotation: `cellZone` names match the mesh zones; `omega` is in rad/s; check the centre and signed interface transforms against the paired face geometry. In 053 the rotor axis is +x and the couple transforms use −x with opposite inlet/outlet angles.
- BC/rotation pairing: MRF rotor `fixedValue (0 0 0)`; moving rotor `movingWallVelocity`; verify each generated interface's mesh and field types; `front`/`back` `empty` in 2-D.
- Geometry: if the task changes the vessel, confirm the dictionary `Allrun` actually passes to `blockMesh` was edited (the `-dict` resource trap), then `checkMesh`.
- Phases: check `phases` against the material data and fields for that solver. Two-phase `interFoam` uses a shared `U` and the complement of the specified volume fraction. Euler–Euler uses per-phase velocities; `setFieldsDict` regions lie inside the mesh; fractions sum to one.
- Run target: steady convergence for `simpleFoam`, a finite `endTime` for the transient solvers.
- Read the generated patch types in `constant/polyMesh/boundary` and the matching field entries, including groups and constraints. Use `case_cli fields` for live cell-field summaries.
- Extra diagnosis is warranted when the rotation axis or blade-passage count changes (interface transforms), when switching MRF ↔ moving mesh (BC types), when the number of phases changes (solver and whole field set), or when the geometry is rescaled (`convertToMeters`).

### Failure modes

- 010 is steady: monitor residuals and `continuity` to convergence; it has no physical end time. The transient references complete at `controlDict` `endTime`; do not impose steady convergence on them.
- Rotor not turning / static flow: `cellZone` differs from the mesh zone, or the MRF/dynamic-mesh dictionary is not the one loaded.
- `cannot find patchField entry` for couple patches: `0/` names differ from the generated `nonCouple*` names.
- Free surface collapses or alpha drifts: `setFieldsDict` region outside the mesh, fractions not summing to one, or `maxAlphaCo`/`adjustTimeStep` in `controlDict`.
- Wrong pressure field: `simpleFoam` uses `p`, VOF uses `p_rgh`.
- Never repair a failing run by editing prescribed physics (gravity, a driving source, the requested duration); fix the configuration or the numerics.
