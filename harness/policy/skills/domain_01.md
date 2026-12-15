# External aerodynamics

## Applicability

Incompressible-to-compressible RANS aerodynamics around a fixed or prescribed-motion body: 2D sections (airfoil, ellipse), 3D bluff/road vehicles, terrain and building wind flow, plus internal wall-bounded channel flow. Shared structure: a background domain (blockMesh or snappyHexMesh), a no-slip body patch, a freestream inlet/outlet pair, empty or symmetry spanwise patches for 2D, and a RAS model with the wall functions that model expects. For atmospheric boundary-layer inflow see 003. Potential flow, multiphase flow and combustion use other governing equations. Follow /policy/skills/general.md for the common workflow; this file only supplies the concrete adaptation detail.

Match the solver, dimensionality, body motion and wall treatment. Freestream speed, incidence, viscosity and turbulence intensity can be edited within that setup.

### Unsupported subfamilies in this cluster

- **050_wingMotion_snappyHexMesh** contains only mesh generation (`controlDict` `application snappyHexMesh`, no `0/` fields). It is the mesh-preparation source for 052/051, not a standalone flow reference.
- **020/021/023_boundary\*** use `boundaryFoam`, a 1D boundary-layer column solver with cyclic patches — a different solver and topology. Use them only for wall-function or boundary-layer profile tasks.
- **045_flowWithOpenBoundary** (`pimpleFoam` + `kOmegaSST`, open `atmosphere` patch with `totalPressure`/`pressureInletOutletVelocity`, passive scalar `T`, `0/*.orig` templates copied by `Allrun`) and **226_cylinder** (`potentialFoam`, inviscid) are not covered by the references above; select them directly if the task needs an open boundary or potential flow.
- **006_motorBike** uses kOmegaSST and **027_motorBike** uses Spalart–Allmaras. **009_windAroundBuildings** uses kEpsilon. For a transient compressible airfoil, **073_nacaAirfoil** and **079_aerofoilNACA0012** use `rhoPimpleFoam` with Euler time stepping and sensible internal energy. 073 uses `LaunderSharmaKE` and 079 uses `kOmegaSST`. The steady 064 uses `rhoSimpleFoam` and sensible enthalpy.

## Recommended cases

- /cases/052_wingMotion2D_simpleFoam — Steady 2D incompressible RANS with kOmegaSST; default for a fixed 2D lifting section.
- /cases/013_airFoil2D — Steady 2D incompressible with Spalart-Allmaras and freestream far-field patches; use when SA is requested. Pre-built mesh supplied.
- /cases/005_drivaerFastback — Steady 3D incompressible external aero with moving ground and rotating wheels; use for 3D road vehicles.
- /cases/027_motorBike — 3D vehicle with Spalart-Allmaras and mesh layers; use when SA is required on a 3D body.
- /cases/007_T3A — kOmegaSSTLM transition model; use only when boundary-layer transition is the requested physics.
- /cases/064_aerofoilNACA0012 — Compressible rhoSimpleFoam with perfect-gas thermo; use when compressibility/Mach number matters.
- /cases/003_turbineSiting — ABL inlet profiles, rough-wall terrain, actuation-disk sources; use for terrain or turbine-siting tasks.
- /cases/049_elipsekkLOmega — Transient pimpleFoam with kkLOmega transition; use for transient bluff-body flow with transition.
- /cases/051_wingMotion2D_pimpleFoam — Transient pimpleFoam with sixDoFRigidBodyMotion; use only for moving/aeroelastic 2D bodies.

### Variants

- **027_motorBike** (Variant) — 3D motorbike, `simpleFoam` + `SpalartAllmaras`, snappyHexMesh, `lowerWall` moving at the freestream speed, `inletOutlet` outlet, `symmetryPlane` front/back/upper, `nutUSpaldingWallFunction` on walls. `Allrun` also runs `renumberMesh` and `potentialFoam -initialiseUBCs` before the solver. Use when the task wants SA on a 3D vehicle; otherwise prefer 005 for 3D vehicles with wheels.
- **007_T3A** (Variant) — `simpleFoam` + `kOmegaSSTLM`, extra fields `gammaInt` and `ReThetat`; `plate` k is `fixedValue 0` with `nutkWallFunction`. Use only when laminar-to-turbulent transition is the requested physics; the model needs a fine near-wall mesh and a specified inlet turbulence intensity, so do not enable it on a coarse fully-turbulent mesh.
- **064_aerofoilNACA0012** (Variant) — compressible `rhoSimpleFoam`, `hePsiThermo`/`perfectGas`/`hConst`/`sensibleEnthalpy`, fields `p` (Pa, `[1 -1 -2 0 0 0 0]`), `T`, `alphat`, plus `system/fvConstraints` pressure/temperature limiters. `0/U` is 2D (`(x 0 z)`), with `liftDir`/`dragDir` built by `#codeStream` from `angleOfAttack`; `system/forceCoeffsCompressible` reads `speed` from `0/U` and sets `rhoInf` explicitly. Use when the task requires compressibility or a Mach number; the thermodynamic setup cannot be bolted onto an incompressible case.
- **003_turbineSiting** (Variant) — steady 3D `simpleFoam` + `kEpsilon` with `libatmosphericModels`, `atmBoundaryLayerInletVelocity` on `inlet`, `nutkAtmRoughWallFunction` with `z0` on `terrain`, terrain from STL, and `constant/fvModels` `actuationDiskSource` on `topoSet` cell sets. `0/include/initialConditions` sets `flowVelocity (0 0 0)`; the inlet profile comes from `0/include/ABLConditions` (`Uref`, `Zref`, `z0`, `zGround`), not from `flowVelocity`. Use for terrain/ABL or actuator-disk tasks.
- **049_elipsekkLOmega** (Variant) — transient `pimpleFoam` + `kkLOmega`, fields `kl`, `kt`, `omega`, `nutLowReWallFunction` on the body, adaptive time stepping (`adjustTimeStep`, `maxCo 0.2`). Mesh is built by `blockMesh` + `transformPoints` + two `mirrorMesh` passes + `topoSet` + `createPatch`; follow the `Allrun` order rather than assuming a ready mesh. Use for transient bluff-body flow where transition is resolved.
- **051_wingMotion2D_pimpleFoam** (Variant) — transient `pimpleFoam` + `kOmegaSST` with `sixDoFRigidBodyMotion` in `constant/dynamicMeshDict` (line/axis constraints, linear and axial-angular springs), a `pointDisplacement` field, and `sixDoFRigidBodyState` output. Use only for aeroelastic/moving-body tasks; it needs dynamic-mesh setup the static references do not have.

## Case setup

### 052_wingMotion2D_simpleFoam — steady 2D incompressible RANS

`simpleFoam` + `kOmegaSST`; `front`/`back` empty; `inlet` `fixedValue`; `outlet` `inletOutlet` + `fixedValue` p; `topAndBottom` `slip`; wing `movingWallVelocity` with `kqRWallFunction`/`omegaWallFunction`/`nutkWallFunction`; `nut` is `calculated` on all non-wall patches. Default for a steady 2D lifting section.

Edit location → setup that may overwrite it → live-input check:

- `0/include/initialConditions` (`flowVelocity`, `turbulentKE`, `turbulentOmega`) → included by `0/U`, `0/k`, `0/omega` `internalField` and by `0/include/fixedInlet`, which is the `inlet` patch → after the run starts, check `U` on `inlet` equals the requested speed and that `postProcessing/forces/.../forces.dat` is non-empty.
- `system/controlDict` `endTime 3000` / `deltaT 1` → these are pseudo-iterations for a steady run; the run stops at its iteration limit. The `forces` function writes every 10 iterations. Check its stability when the task requests converged loads.
- `system/fvSolution` `relaxationFactors` (p 0.3, `(U|k|omega)` 0.7) → keep unless divergence forces a change; do not relax physics to hide instability.
- Angle of attack: account for the incidence of `wing_5degrees.obj`, the freestream vector and the slip outer boundaries. Keep `CofR` at the task’s moment centre. Project the dimensional `forces` vectors onto lift/drag directions, or configure `forceCoeffs` for dimensionless coefficients.

The `wing` patch is a moving wall in name only here; the mesh is static. For a genuinely moving wing use 051.

### 013_airFoil2D — steady 2D incompressible, Spalart-Allmaras

`simpleFoam` + `SpalartAllmaras`; `nuTilda` transport field; `freestreamVelocity`/`freestreamPressure` on `inlet` and `outlet`; `nutUSpaldingWallFunction` on `walls`; `walls` p is `zeroGradient`. Use when the task specifies SA or a single-equation model with freestream far-field patches. `constant/polyMesh` is supplied pre-built and `Allrun` only runs the solver, so do not assume blockMesh is needed. `nuTilda` (0.14) and `nut` (0.14) internal values are freestream turbulence quantities, not physical viscosity — preserve them unless the task changes the freestream turbulence inputs or specifies a viscosity ratio.

### 005_drivaerFastback — steady 3D incompressible external aero with moving ground/wheels

`simpleFoam` + `kOmegaSST`; snappyHexMesh from OBJ surfaces; `inlet` `fixedValue`; `ground` aliased to `$inlet` (moving ground); `freestream` `freestreamVelocity`/`freestreamPressure`; `rotatingWallVelocity` on `frontWheels`/`rearWheels` with `omega = $Uinlet/$wheelRadius`. Use for any 3D road-vehicle task with rotating wheels or a moving ground. `Allrun` takes `-m S|M|L|XL` and `-c <cores>`; it runs `blockMesh` → `decomposePar -copyZero` → `refineMesh` → `snappyHexMesh` → solver, and leaves `reconstructPar` commented out. `system/forceCoeffsIncompressible` reads `magUInf` from `Uinlet` and `lRef` from `wheelBase` in `0/U`. `Aref` is an independent literal (2.154 m²).

### Setup order

1. Choose the reference by solver, dimensionality and boundary topology.
2. Copy the case; keep `constant/polyMesh` if supplied, otherwise run the mesh steps in the reference `Allrun` order (blockMesh → snappyHexMesh/extrudeMesh → createPatch). The numbered 052 has no `Allrun` or mesh. Build a working copy of 050 with `blockMesh` and `snappyHexMesh -overwrite`, point 052’s `extrudeMeshDict/sourceCase` at it, then run `extrudeMesh` and `createPatch -overwrite`. For 051 stage the mesh, flow fields and supplied top-level `pointDisplacement` at the selected start time.
3. Edit `constant/momentumTransport` and `constant/physicalProperties` (or the thermo dictionary) together with the matching `0/` fields.
4. Edit `0/include/*` variables, or the fields directly, for the task's freestream and turbulence values.
5. Update `system/controlDict` `application`, `endTime`, `deltaT` and the `functions` block for the requested outputs.
6. Run the solver; for parallel cases run `decomposePar` before and `reconstructPar` after, as in the reference `Allrun`.

## Checks

- **Required fields match the model.** `kOmegaSST` needs `k`, `omega`, `nut`; `SpalartAllmaras` needs `nuTilda`, `nut`; `kOmegaSSTLM` adds `gammaInt`, `ReThetat`; `kkLOmega` uses `kl`, `kt`, `omega`; `kEpsilon` needs `k`, `epsilon`, `nut`; compressible cases add `T` and `alphat`. A field the solver creates internally is not automatically an error, but a field whose boundary types contradict the model is.
- **Boundary types match patch roles.** `empty` only on the single-cell-thickness direction; `symmetry`/`symmetryPlane` only where the problem is physically symmetric; match wall velocity to the stationary or moving wall and outer boundaries to their role. Compare the generated mesh names with the field's exact entries, patterns, groups and includes. An unmatched renamed patch can fail at field startup.
- **Units and scaling.** `p` is kinematic (m^2/s^2) for incompressible solvers but absolute (Pa) for `rhoSimpleFoam`; `nu` is m^2/s in `physicalProperties`, `mu` is Pa·s in a thermo mixture. Verify before copying values between references.
- **Initial vs boundary values.** `internalField` provides a steady initial guess or the initial condition for a transient; the inlet patch value is what the run imposes. For ABL cases (003) the inlet is the ABL profile, not `flowVelocity`.
- **Run target.** Steady references (052, 013, 005, 027, 007, 064, 003) use an iteration cap and any configured convergence criteria. Inspect `fvSolution` and the stopping controls. Transient references (049, 051, 045) finish at a requested physical end time; do not force them to statistical steadiness unless asked.
- **Force coefficients.** Check the body patches, density convention and moment centre. `forceCoeffs` also needs reference dimensions, speed and coefficient axes. 052’s `forces` returns dimensional loads.
- **Common failure modes.** Divergence in a steady run: check the relaxation factors and inlet turbulence values first, then mesh quality from `checkMesh`; do not zero a physical term to make it run. Wall-function mismatch: if `y+` is far outside the wall-function range, the fix is mesh or wall treatment, not a different boundary condition. For a missing turbulence wall entry, check the field in the matching reference. In 013, `nuTilda/walls` is `fixedValue` zero and `nut/walls` uses `nutUSpaldingWallFunction`.
- Use the solve-time CLI (`python -m rsi.case_cli` with `inspect`, `search`, `fields`, `diagnose`, `validate`) to confirm the live initial state after initialization and to check the requested outputs.
