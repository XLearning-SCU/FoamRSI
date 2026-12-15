# Multiphase columns, beds and pipes

## Applicability

Gravity-driven multiphase flow in vertical columns, beds, pipes and ducts, where the reference is a working OpenFOAM tutorial case and the task changes geometry, phase properties, inlet/outlet conditions or the requested end time. Three solver families appear here:

- `multiphaseEulerFoam` with an Euler-Euler two/three-fluid system (`basicMultiphaseSystem`) for gas-liquid columns, fluidised beds and packed beds.
- `multiphaseEulerFoam` with a phase-change or population-balance multiphase system for evaporating/condensing columns, wall boiling and polydisperse bubbly pipe flow.
- `denseParticleFoam` (Euler-Lagrange MP-PIC) and `particleFoam` (colliding Lagrangian cloud) for dense gas-solid beds, hoppers and cyclones.

Not covered: interface-resolving VOF cases (`interFoam`, e.g. capillary rise, nozzle atomisation) and reacting aerosol reactors with gas-phase chemistry and nanoparticle population balance (e.g. titania synthesis); those need a reference from outside this cluster.

## Recommended cases

- /cases/147_bubbleColumn - Isothermal/thermal gas-liquid bubble column, Euler-Euler `basicMultiphaseSystem`, free surface, `setFields` initial liquid level.
- /cases/152_bed - Gas-liquid-solid packed bed; stationary solid phase and internal `massSource` pulse injection.
- /cases/230_Goldschmidt - Dense gas-solid bed with `denseParticleFoam` and a `collidingCloud`; incompressible carrier, kinematic `p`.
- /cases/155_fluidisedBed - Euler-Euler fluidisation with a moving granular particle phase (kinetic theory); use when the solid phase must move.
- /cases/143_bubbleColumnEvaporating - Evaporating/condensing bubble column with `interfaceCompositionPhaseChangeMultiphaseSystem`; use when interphase mass transfer is requested.
- /cases/157_wallBoilingIATE - Subcooled wall boiling in a heated wedge channel with `thermalPhaseChangeMultiphaseSystem` and IATE; use when a wall heat flux drives phase change.
- /cases/162_pipeBend - Polydisperse dispersed phase in liquid, 3D curved pipe, `populationBalanceMultiphaseSystem` with a `velocityGroup` diameter model.
- /cases/229_cyclone - Dense-particle `denseParticleFoam` case with an LES carrier phase. Its `snappyHexMesh` stage requires a separately supplied `cyclone.stl` in the distributed case.
- /cases/232_hopperInitialState - `particleFoam` colliding-cloud settling in a closed hopper with `coupled false`; use for the initial bed and DEM contact parameters.
- /cases/231_GoldschmidtMPPIC - The same Goldschmidt column solved with an `MPPICCloud` instead of a colliding cloud; use when the task needs MP-PIC packing stresses or a different drag law, and read it as a contrast to 230 rather than as a separate recipe.

### Selection criteria

Match solver family, topology and the `type` under `constant/phaseProperties`. This selects the Euler–Euler system and its closure. For Lagrangian solvers, inspect `cloudProperties`.

### `147_bubbleColumn`

Isothermal or mildly thermal gas-liquid bubble columns: air sparged into a water pool, free surface, `p_rgh` with gravity. Verified: `type basicMultiphaseSystem; phases (air water);` with `purePhaseModel` phases, `diameterModel isothermal` for air, SchillerNaumann drag plus a `segregated` stratified-drag entry, `constantCoefficient` virtual mass, `RanzMarshall` heat transfer, and a `blending` block with linear min/max alpha limits. Mesh is a 25x75x1 hex block, 0.15x1x0.1 m, `empty` front/back. `constant/physicalProperties.air` is `perfectGas`, `physicalProperties.water` is `rPolynomial`; both phases are thermophysical, so `T.*` fields exist even though the case is near-isothermal.

### `152_bed`

Gas-liquid-solid packed beds, and the reference for a stationary solid phase in a column. Verified: `phases (air water solid);` with `pureStationaryIsothermalPhaseModel` for the solid, `AttouFerschneider` drag for the solid-displaced-by-gas/liquid pair (with `gas`, `liquid`, `solid`, `E1`, `E2` entries), and a pulse injection implemented as a `massSource` fvModel in `constant/fvModels` using `selectionMode points`, a `square` `massFlowRate` profile, `phase water`, and `fieldValues { U.water (0 0 0); }`. Mesh and `p_rgh`/outlet setup match 147. Use this for a stationary solid phase or the internal water source. For a moving Eulerian granular phase, see 155.

### `230_Goldschmidt`

Dense gas-solid beds solved with Lagrangian parcels (`denseParticleFoam`). Verified: `constant/cloudProperties` `type collidingCloud; solution { coupled true; transient yes; }`, `particleForces { ErgunWenYuDrag { alphac alpha.air; } gravity; }`, `manualInjection` from `constant/cloudPositions`, `pairCollision` with `pairSpringSliderDashpot` and `wallSpringSliderDashpot`, and `localInteraction` rebound patches.

The continuous phase is incompressible: `constant/physicalProperties` holds only `rho.air`, `viscosityModel constant`, `nu`; `0/p` is kinematic pressure with dimensions `[0 2 -2 0 0 0 0]` and `fixedFluxPressure` on walls, `fixedValue` at `top`. The bottom inlet uses `interstitialInletVelocity` with `inletVelocity`, `phi.air` and `alpha.air`. This is a different solver, field set and pressure convention from the Euler-Euler cores; do not mix their dictionaries.

### Variants

- /cases/155_fluidisedBed (Variant) - Euler-Euler fluidisation with a *moving* granular particle phase; use when the task needs kinetic-theory granular flow rather than a stationary bed. Verified: `phases (particles air);`, `purePhaseModel` with `alphaMax 0.62`, `GidaspowErgunWenYu` drag, `RanzMarshall` heat transfer, and `constant/momentumTransport.particles` `RAS { model phasePressure; kineticTheoryCoeffs { ... } }`. Requires the extra fields `Theta.particles`, `U.particles`, `alphat.particles`, `k.air`, `epsilon.air`, `nut.air`; `U.particles` is `fixedValue (0 0 0)` on inlet/outlet/walls. `setFieldsDict` sets `alpha.particles 0.55` in a lower box.
- /cases/143_bubbleColumnEvaporating (Variant) - evaporating/condensing bubble column; use when interphase mass transfer is requested. Verified: `type interfaceCompositionPhaseChangeMultiphaseSystem; phases (gas liquid);`, `multiComponentPhaseModel` gas with species fields (`air.gas`, `H2O.gas`, `CO.gas`, `H2O.liquid`, `air.liquid`, `Ydefault`), `interfaceComposition` with `type saturated` and `ArdenBuck` saturation pressure, plus `diffusiveMassTransfer` (`Frossling`/`spherical`) and `heatTransfer` blocks keyed by `..._inThe_gas` / `..._inThe_liquid`. The extra per-species fields are mandatory; a plain 147 case cannot be upgraded by editing `phaseProperties` alone.
- /cases/157_wallBoilingIATE (Variant) - subcooled wall boiling in a heated channel; use when a wall heat flux drives phase change. Verified: `type thermalPhaseChangeMultiphaseSystem; phases (gas liquid);`, `diameterModel IATE` with `sources (wakeEntrainmentCoalescence randomCoalescence turbulentBreakUp phaseChange wallBoiling)`, `IshiiZuber` drag, Tomiyama `wallDamped` lift, `Antal` wall lubrication, `LopezDeBertodano` turbulent dispersion, a `saturation` block reading a tabulated p-T curve, and `fixedMultiPhaseHeatFlux` on the wall with `q` and `phase "liquid"`.

  The mesh is built by `blockMesh` then `extrudeMesh` into a 1-degree wedge (`system/extrudeMeshDict`, `extrudeModel wedge`), giving `wedge` front/back patches; the inlet is a `mappedPatch` recycling patch. Requires `kappai.gas` and tabulated `physicalProperties.liquid` (`transport tabulated`, `thermo hTabulated`, `rhoTabulated`).

- /cases/162_pipeBend (Variant) - polydisperse dispersed phase in liquid, 3D curved pipe; use when a population balance with a `velocityGroup` diameter model is requested. Verified: `type populationBalanceMultiphaseSystem; phases (particles water); populationBalances (agglomerates);`, `sizeGroups (f1 {dSph ...; value ...;} ...)`, `populationBalanceCoeffs` with `coalescenceModels (AdachiStuartFokkink{})` and `breakupModels (Kusters {...})`, `WenYu` drag, `SaffmanMei` lift, `Burns` turbulent dispersion, and `phasePressure` turbulence for the particles. Requires the `f.particles` size-fraction fields in `0/`.
- /cases/229_cyclone (Variant) - dense-particle flow in an `snappyHexMesh` geometry with an LES carrier phase; use when the domain is defined by an STL surface rather than `blockMesh`. The distributed 229 case names `cyclone.stl` in `system/snappyHexMeshDict` but does not include or copy it. Verify that the staged surface is available before meshing. `Allrun` runs `blockMesh`, `snappyHexMesh -overwrite`, `decomposePar`, `runParallel`; `constant/momentumTransport.air` is `simulationType LES; LES { model kEqn; }`; `cloudProperties` is `MPPICCloud` with `packingModel implicit`, `isotropyModel stochastic`, `ErgunWenYuDrag`, `patchInjection` with a `normal` size distribution, and `escape` at the outlet.
- /cases/232_hopperInitialState (Variant) - gravity settling of a colliding Lagrangian cloud in a closed hopper with no two-way coupling. The throat belongs to `walls`. For a discharge case, inspect the outlet in `233_hopperEmptying` and the initial parcel state. Verified: `application particleFoam;`, `cloudProperties type collidingCloud; solution { coupled false; }`, `particleForces { sphereDrag; gravity; }`, `patchInteractionModel none`, `pairCollision` with `wallLocalSpringSliderDashpot` per-patch coefficients, and a single `0/U` field with `noSlip` front/back. Because `coupled false`, there is no `alpha` field and the carrier flow is not solved.

## Case setup

### Adapting the case

1. Preserve the reference mesh, solver, multiphase system `type`, closure models and unrequested settings; change only what the task specifies. Rebuilding the case from scratch is not the default.
2. Geometry and mesh: edit `system/blockMeshDict` vertices/blocks, but keep the patch names the `0/` fields reference. If a patch name changes, update every `0/*` file and `system/setFieldsDict` consistently. For wedge/axisymmetric references (157, 166) the `wedge`/`empty` patches and `extrudeMeshDict` sector angle must stay consistent with the mesh. Note that `convertToMeters` scales the whole case: 230 uses 0.001, so its `blockMeshDict` numbers are millimetres while its `0/` field values are SI.
3. Initial state: the `alpha.*.orig` files are `setFields` templates; the live `alpha.*` is produced by `setFields` from `system/setFieldsDict` (box coordinates, `alpha` values). Change the box and values there, not in `0/`. Example: in 147, `box (0 0 -0.1) (0.15 0.701 0.1)` sets `alpha.water 1` below the free surface, so a different fill level is a change to that box's upper y limit. In 230 the analogous live input is `constant/cloudPositions` for `manualInjection`. Check the live field after `setFields` before running.
4. Inlet/outlet: `alpha.*` inlet values are `fixedValue` (147 uses `uniform 0.5`); velocity inlet is `fixedValue` or `interstitialInletVelocity` (155, 230); the outlet is `pressureInletOutletVelocity` + `prghTotalPressure`/`prghPressure` for Euler-Euler, `pressureInletOutletVelocity` + `fixedValue p` for `denseParticleFoam`. Keep the pressure convention of the chosen reference; do not copy `p_rgh` into a `p`-based case. A `fixedValue` on an `alpha.*` inlet is a boundary value, not a statement about the internal field.
5. Phase properties and closures: `constant/physicalProperties.<phase>` (density, viscosity, Cp, equation of state) and `constant/phaseProperties` (drag, virtual mass, heat transfer, surface tension, diameter model). Diameter models are linked to the phase type: `isothermal` needs `d0`/`p0`; `constant` needs `d`; `IATE`/`velocityGroup` need extra fields (`kappai.*`, `f.*`).
6. Time controls: `system/controlDict` `endTime`, `deltaT`, `adjustTimeStep`, `maxCo`, `writeInterval`. A reference's `adjustTimeStep no` is a tutorial choice, not a solver requirement; the `maxCo` value is likewise a tutorial choice. Keep physical time stepping (the requested end time) separate from the fixed or adaptive step size that resolves that interval.
7. Run order depends on the case. In 147 and 155 run `blockMesh`, then `setFields`, then the solver. The 3D bend in 162 runs `blockMesh`, `topoSet`, `decomposePar`, the parallel solver and `reconstructPar -latestTime`. It supplies its initial phase fields directly. `denseParticleFoam` cases need `constant/cloudPositions` for `manualInjection`; `patchInjection` cases do not.

### Run targets

All cases here are finite transients: stop at the task's physical end time. In 157 the full `Allrun` extrudes the wedge and solves in parallel, then changes the restart time, end time, wall heat flux and inlet velocity type for a second solve. For a changed target, check this branch and the restart fields. 157 and 162 use `adjustableRunTime` with `adjustTimeStep yes`; 147, 152, 155 and 143 use a fixed `deltaT` with `adjustTimeStep no`. Do not impose steady-state convergence criteria on these runs, and do not extend the run to make residuals small.

## Checks

- Confirm the solver matches the reference (`application` in `system/controlDict`) and check the system `type` and phase list in `constant/phaseProperties` for Eulerian cases, or the cloud `type` and carrier settings for Lagrangian cases.
- Confirm every field referenced in `constant/phaseProperties` exists in `0/`: `Theta.*`/`U.*`/`alphat.*` for granular phases, `kappai.*` for IATE, `f.*` for velocity-group population balances, species fields for `interfaceCompositionPhaseChangeMultiphaseSystem`. A missing field is a start-up failure, not a warning.
- After `setFields`, read the initialized `alpha.*` cell values to confirm the intended initial distribution and that phase fractions sum to 1 in each cell. Do not assume the `.orig` file is the live state.
- Check that inlet/outlet patch names in `0/*` match `system/blockMeshDict` (or the `snappyHexMesh` output) and that `empty`/`symmetry`/`wedge` patches are consistent with the mesh dimensionality. Distinguish faces defined in the mesh dictionary from faces generated later by a mesh utility.
- Verify units and scaling before prescribing anything: `convertToMeters` in `blockMeshDict` (230 uses 0.001), pressure dimensions (`[1 -1 -2 ...]` for `p_rgh` vs `[0 2 -2 ...]` for incompressible `p`), and whether `U` inlet values are superficial or interstitial.
- For phase-change cases, confirm the saturation source (tabulated file or `ArdenBuck`) matches the selected model. For the wall-heated 157 case, also verify the wall heat flux entry (`q`, `phase`) at the active stage. Do not alter a prescribed heat flux, saturation curve or coefficient to make a run pass.
- Optional diagnostics, each with its reason: if the case diverges immediately after `setFields`, check for a phase fraction above `alphaMax` or a box that does not overlap the mesh; if the pressure field is unbounded, check `system/fvConstraints` `limitPressure` and the outlet pressure type; if particles are lost or the bed collapses, check `cloudPositions` bounds, `packingModel` and the rebound/escape patch lists; if the run is unexpectedly slow, check `adjustTimeStep`, `maxCo` and `nOuterCorrectors`.
- Workflow: `/policy/skills/general.md`.
