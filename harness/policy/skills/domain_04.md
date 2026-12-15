# Waves, floating bodies and shallow water

## Staged tutorial inputs

### shallowWaterWithSquareBump
For a uniform initial depth or momentum, read the field names and regional overrides in setFieldsDict. Use set_initial_fields in uniform mode for the requested fields. In .rsi-input-checks.json, record their default and regional entries in task_values and preserve the other entries with preserve_files. Identify any imposed depth or momentum patch in the staged templates. Use retain for its type and value in both the source template and live field, with reference_file pointing to the staged template. After setFields, check the live cell distribution and run audit_case_changes. A requested boundary change belongs in task_values on its own patch.

## Applicability

Covers incompressible two-phase (water/air) free-surface flow solved with `interFoam` and the VOF method: closed-tank sloshing under prescribed rigid-body motion; a floating/oscillating body coupled to the free surface; ship-hull resistance and seakeeping in calm water or waves; and open-channel / wave-flume flows with inlets, outlets and an atmosphere boundary. It assumes gravity-driven flow, one momentum equation with `alpha.water`, and `p_rgh` as the pressure variable.

Not covered (different governing equations or phase treatment; use another solver, do not force them into this recipe): compressible two-phase (`compressibleInterFoam`, `138_sloshingTank2D`); miscible two-liquid / drift-flux settling (`twoLiquidMixingFoam`/`driftFluxFoam`, `128_dahl`, `168_lockExchange`); potential-flow free surfaces (`potentialFreeSurfaceFoam`, `130`, `131`); single-phase wave flumes (`pimpleFoam`, `056_waveSubSurface`).

See `/policy/skills/general.md` for the workflow.

### Additional sloshing references

3D sloshing with 6DoF time-table motion (`187_sloshingTank3D6DoF`) and a cylindrical container meshed with snappyHexMesh (`188_sloshingCylinder`) are the same `interFoam` family. Use 187 directly for prescribed 3-D tabulated motion (`sixDoFMotion`, `constant/6DoF.dat`). Use 188 for a snappy-meshed cylinder with `multiMotion`. Check its zero-gravity reference against the task.

## Recommended cases

- `/cases/186_sloshingTank2D` — Closed-tank SDA sloshing, laminar, no inlets/outlets. Base for closed-container forced-motion problems.
- `/cases/200_DTCHull` — Hull at fixed speed in calm water, `kOmegaSST`, snappyHexMesh half-domain. Use for steady calm-water resistance using local time stepping.
- `/cases/201_floatingObject` — Floating cuboid with `Py` translation and `Ry` rotation, `rigidBodyMotion`/`Newmark`, `kEpsilon`, adaptive interface refinement. Use when body motion is computed.
- `/cases/195_DTCHullMoving` — Same hull free in heave/pitch with dampers; use when the hull must move in calm water.
- `/cases/193_DTCHullWave` — Hull in incident Stokes2 waves with `waveProperties` and wave inlets; use when waves excite a moving hull.
- `/cases/181_wave` — 2D flume with `setWaves` and an `isotropicDamping` absorption zone, no body.
- `/cases/202_weirOverflow` — 2D open channel with a flow-rate inlet and an `atmosphere` patch.
- `/cases/019_squareBump` — Depth-integrated shallow water over a bed bump; use the separate shallow-water guidance, not the VOF field or initialization recipe.

### Core configurations

- **`/cases/186_sloshingTank2D` (Core)** — closed tank, prescribed SDA rigid-body motion, no inlets/outlets, laminar. `constant/dynamicMeshDict` `mover` uses `motionSolver solidBody` with `solidBodyMotionFunction SDA`; the whole boundary is one `walls` patch (`movingWallVelocity` / `fixedFluxPressure` / `zeroGradient alpha.water`). Use for any closed-container sloshing or forced-motion tank. `Allrun` runs `blockMesh -dict $FOAM_TUTORIALS/resources/blockMesh/sloshingTank2D` — the mesh comes from that resource file, not the local `system/blockMeshDict`.
- **`/cases/200_DTCHull` (Core)** — ship hull at fixed forward speed in calm water, `kOmegaSST` RAS, snappyHexMesh half-domain with symmetry planes. Use for calm-water resistance and as the base for the moving-hull variants. `Allrun` clones the mesh from `../DTCHullMoving`, else `../DTCHullWave`, else runs `./Allmesh`. The hull is a *fixed* wall: `movingWallVelocity` with `uniform (0 0 0)`. The inlet speed comes from `UMean` in `0/U.orig`. `constant/hRef` sets a reference elevation. This case uses `localEuler` to obtain steady resistance.
- **`/cases/201_floatingObject` (Core)** — floating cuboid with translation and rotation about the y axis (`Py`, `Ry`), `rigidBodyMotion` with `Newmark`, `kEpsilon` RAS, plus a `topoChanger` refiner that adapts cells on `alpha.water`. Use when body motion is *computed* from hydrodynamic forces rather than prescribed. `Allrun` builds the mesh with `blockMesh` -> `topoSet` -> `subsetMesh -overwrite c0 -patch floatingObject -noFields`; the `floatingObject` patch exists only after that step.

### Variants

- **`/cases/195_DTCHullMoving` (Variant)** — same DTC hull but free in heave and pitch (`rigidBodyMotion`/`Newmark`, `joint` `Pz`+`Ry`, `linearDamper`/`sphericalAngularDamper` `restraints`). Decisive vs `200`: body motion is solved, not fixed.
- **`/cases/193_DTCHullWave` (Variant)** — hull in incident waves. Adds `constant/waveProperties` (`Stokes2`, `direction (-1 0 0)`, `scale` table) and `waveVelocity`/`waveAlpha` inlets, with `libwaves.so` loaded in `controlDict`; initialized with `setWaves`. Decisive vs `195`: wave boundary conditions present.
- **`/cases/181_wave` (Variant)** — 2D flume, no body: Airy wave via `setWaves` + `waveProperties`, `isotropicDamping` fvModel as the absorbing region, `outletPhaseMeanVelocity` outlet. Use for wave generation/absorption without a structure.
- **`/cases/202_weirOverflow` (Variant)** — 2D open-channel flow driven by a flow rate: `variableHeightFlowRateInletVelocity` inlet, `inletOutlet` outlet, `atmosphere` patch. Use for weir/overflow/channel problems where inflow is a rate rather than a velocity.

## Case setup

### Fields and body motion

Examples of linked settings, not a universal mutation map — use the task's own values.

- **Water level / initial fill.** In `186` the fill is `system/setFieldsDict` (`boxToCell` below z = 0 -> `alpha.water 1`, default 0) and `0/alpha.water.orig` is `uniform 0`. In 200 the `setFieldsDict` box top initializes the water level and `constant/hRef` sets the hydrostatic pressure reference. Both are 0.244 in the tutorial. Check the two separately when the task changes draft or pressure datum. Check: after `setFields`, the initial `alpha.water` interface height matches the task's draft/fill.
- **Tank / domain motion.** In `186` the motion is SDA with coefficients (`rollAmax`, `heaveA`, `swayA`, `Tp`, ...) in `constant/dynamicMeshDict`; other prescribed motions are `oscillatingLinearMotion`/`rotatingMotion`/`multiMotion`. The `walls` BCs stay valid because the whole boundary moves with the mesh. Check mesh point positions at two times with different prescribed poses. The `solidBody` SDA mover does not require a `pointDisplacement` field.
- **Floating / moving body.** In `201` the body is a `cuboid` (`mass`, `L`, `centreOfMass`, `transform`, `joint` composite `Py`+`Ry`, `patches (floatingObject)`). With identity rotation in `transform` and gravity along −z, `Py` gives lateral translation. In `195` the hull is `type rigidBody` with explicit `mass`/`inertia`, `joint` `Pz`+`Ry` and `restraints`. To change the degrees of freedom edit the `joint` list; mass/inertia lives in the same body. The body patch uses `movingWallVelocity` (U), `fixedFluxPressure` (p_rgh), `zeroGradient` (alpha.water), `calculated` (pointDisplacement). Check: the `patches` name matches the real mesh patch.
- **Inflow / hull speed.** In `200`/`195` `UMean` in `0/U.orig` drives `internalField` and the inlet `fixedValue`, and the outlet `outletPhaseMeanVelocity` `UnMean`; change it once and all follow. Check: inlet and outlet magnitudes agree and the sign matches the intended direction.
- **Waves.** In `181`/`193` the wave is `constant/waveProperties` (`Airy`/`Stokes2`, `length`, `amplitude`, `phase`, `angle`, `direction`, `origin`, `scale` ramp); inlets are `waveVelocity`/`waveAlpha` and `controlDict` must load `libwaves.so`. Initialization is `setWaves`, not `setFields`. Check: `setWaves` ran and the initial `alpha.water`/`U` show the wave profile with the `scale` ramp matching the absorption zone.
- **Turbulence model.** `186`/`181` are `laminar`; `200`/`195`/`193` use `kOmegaSST`; `201`/`202` use `kEpsilon`. Switching means adding the matching fields (`k`,`omega`,`nut` or `k`,`epsilon`,`nut`) with wall functions on wall patches and `inletOutlet` on the atmosphere. Check: those fields exist in `0/` and the wall-function types match the wall patches.

### Setup order

- `186`: `blockMesh` (from the tutorial resource) -> `setFields` -> solver. No `topoSet`.
- `201`: `blockMesh` -> `topoSet` -> `subsetMesh -overwrite c0 -patch floatingObject -noFields` -> `setFields` -> solver.
- `200`/`195`: mesh via `Allmesh` or `cloneMesh` -> `setFields` -> `decomposePar` -> parallel run -> `reconstructPar`. Hull patch from `snappyHexMesh` on `DTC-scaled.stl`.
- `193`: as `200`/`195`, but `setWaves` instead of `setFields`.
- `181`: `blockMesh` -> `extrudeMesh` -> repeated `topoSet`/`refineMesh` -> `setWaves` -> `decomposePar` -> parallel run -> `reconstructPar`.
- `202`: `blockMesh` -> `setFields` -> solver (serial).

### Run target

For 186/193/195/201/202, check the requested physical duration and adaptive time controls. 181 has fixed `deltaT 0.05` and `adjustTimeStep no`. The fixed hull 200 uses `ddtSchemes/default localEuler`: `endTime 4000` caps pseudo-time iterations. Assess steady resistance or convergence. A physical resistance history requires a global transient scheme and compatible time controls.

### Shallow-water variant

For depth-integrated flow over bed topography, use `/cases/019_squareBump` (`shallowWaterFoam`). Read `system/setFieldsDict` for its background and bump-region values of `h`, `hU` and bed elevation `h0`. The field templates `0/h.orig` and `0/hU.orig` supply the fixed depth and momentum boundaries independently of cell initialization.

| Requested change | Input and check |
| --- | --- |
| Background depth or momentum | Use `set_initial_fields` with `distribution="background"` for the named fields. The box retains its overrides. |
| Uniform initial depth or momentum throughout the domain | Use `distribution="uniform"` for the named fields. It updates the defaults and their box overrides while preserving the bed topography. |
| Outlet depth | The `fixedValue` outlet imposes its depth for the entire calculation. For an initial-only request, read the reference `boundaryField/outlet/value` before editing and use it as an independent expectation for the generated field. Change the outlet when the task prescribes its boundary state. |

Run `blockMesh` and `setFields`, inspect the live cell and patch values, then run the solver. The supplied `.orig` files provide the patch definitions.

OpenFOAM 10 reads an existing `hTotal` at startup or initializes it from `h + h0`. It updates this derived field during the solve. Check initial water depth in `h`; a discrepancy in the saved `hTotal` alone does not justify changing a depth boundary. This branch uses `h/hU/h0`; the alpha, p_rgh, body-motion and wave-model checks below apply only to the VOF references.

## Checks

- `application` in `system/controlDict` matches the selected reference (`interFoam` for VOF; `shallowWaterFoam` for the depth-integrated variant).
- After `setFields`/`setWaves`, the initial water distribution matches the task (draft, fill fraction, the raised step in `201`). Read patches from the generated `constant/polyMesh/boundary`. For 201's box-initialized fill, check the live time-zero `alpha.water` with a spatial `initial` rule using the task’s boxes. A field-wide range cannot locate the raised region.
- For the shallow-water variant, confirm after `setFields` that the live internal `h`/`hU` match the task background, that the localized `boxToCell` region matches its prescribed or retained state, and that `outlet` `h` and other unstated patch entries still match the staged reference — one literal can play two separate roles, and a `fixedValue` outlet keeps its template value whatever the new background.
- Every boundary patch named in `0/*` exists in the mesh (names come from `blockMesh`/`snappyHexMesh`/`subsetMesh`); a missing `floatingObject` or `hull` patch means a mesh-generation step was skipped.
- Check gravity in `constant/g` for VOF and the `g` entry in `constant/gravitationalProperties` for 019.
- For calm-water 195/200 compare `constant/hRef` with the `setFieldsDict` fill plane; for 193 compare with the wave origin in the active `constant/waveProperties`; a mismatch is a common source of a spurious initial pressure field.
- The `momentumTransport` model has all its fields present in `0/`, with wall functions on the wall patches.
- Check `pointDisplacement` where the motion solver uses it, for example the moving hull or floating body. For prescribed `solidBody` motion verify the configured trajectory and actual mesh positions.
- Wave cases: the `scale` ramp and `waveProperties` are consistent with the intended generation/absorption zones.
- Diagnose further only for a concrete symptom: the mesh does not move (`dynamicMeshDict` `report`, `pointDisplacement`); the interface is smeared or the run diverges (`maxCo`/`maxAlphaCo`, `nAlphaSubCycles`); the body drifts or oscillates unphysically (`mass`/`inertia`, `joint` DOF); the initial pressure is noisy (`hRef`/`setFields` consistency).
- Prefer existing logs and utilities (`checkMesh`, and the `forces`, `probes`, `interfaceHeight` function objects) over custom validation programs.
