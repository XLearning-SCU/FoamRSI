# Buoyancy, conjugate heat transfer and sprays

## Staged tutorial inputs

### BernardCells
Compare the requested box dimensions with the scaled vertex bounds. A wall-temperature change can preserve a compatible spanwise-uniform mesh and initial perturbation. Report that reduction. Explicit spanwise dynamics, resolution or end walls require matching mesh and field patches. Identify each thermal wall from gravity and the specified stratification. Record its active temperature in task_values. Use preserve_files for the thermal field, initial velocity and any unchanged mesh dictionary. Check generated mesh bounds and patch types after meshing.

## Applicability

Use this skill for buoyancy-driven or forced compressible flow with heat transfer, closed-room natural convection, conjugate heat transfer (CHT) between a fluid and a solid, and evaporating Lagrangian sprays coupled to a multi-component gas. Shared structure: a compressible `heRhoThermo` fluid, gravity in `constant/g`, a laminar or RAS momentum model, and `p_rgh` (buoyant solvers) or absolute `p` (reactingFoam) as the pressure field. Read `ddtSchemes/default` to identify the time formulation, including steady buoyant cases.

Not covered: incompressible single-phase solvers, combustion chemistry, VOF multiphase, and solid-only conduction. Two cluster subfamilies are real but unsupported here and must be routed elsewhere if the task needs them: `224_flange` (laplacianFoam, pure solid conduction) and `067_blockedChannel` (rhoPimpleFoam with `volumeFractionSource`/`solidEquilibriumEnergySource` fvModels). Also unsupported: multi-region CHT with two *fluid* regions (`218_shellAndTubeHeatExchanger`, `222_heatExchanger`) and three-region CHT (`221_heatedDuct`).

Workflow: `/policy/skills/general.md`.

## Recommended cases

- `/cases/210_hotRoomBoussinesq` — Closed-room transient natural convection with Boussinesq air; single-fluid buoyant enclosures with a `setFields` hot region.
- `/cases/207_circuitBoardCooling` — Buoyant flow with 1D/3D thermal baffles and a solid region; heat sources as baffles or an embedded solid with volumetric generation.
- `/cases/110_verticalChannelLTS` — reactingFoam with a coupled evaporating Lagrangian spray; droplet evaporation and spray-in-channel tasks. For physical transients, use `112_verticalChannel`.
- `/cases/215_hotRadiationRoom` — Use when thermal radiation (P1) must be included; otherwise prefer `210`.
- `/cases/220_coolingCylinder2D` — True two-region `chtMultiRegionFoam` CHT with a resolved solid temperature field.
- `/cases/208_hotRoomBoussinesqSteady` — Converged steady enclosure solution instead of a transient.
- `/cases/114_verticalChannelSteady` — Steady spray solution; uses a different cloud type from the local-time-stepping `110`.
- `/cases/214_BernardCells` — Laminar Boussinesq convection driven by opposite wall temperatures; use instead of the localized-heating or RAS room recipes when that is the requested configuration.

### Variants

- **`215_hotRadiationRoom`** — when thermal radiation must be modelled. Adds `constant/radiationProperties` (`radiationModel P1`, `absorptionEmissionModel constant` with `absorptivity`/`emissivity`), a `constant/fvModels` `radiation` entry (libs `libradiationModels`), and `0/G` with `MarshakRadiation` on every wall. Set wall emissivity on the named patch in `0/G`; `radiationProperties/constantCoeffs/emissivity` belongs to the participating medium. The reference solves steady equations with residual control. Uses `perfectGas` with `hConst`/`sensibleEnthalpy`, not Boussinesq, so it is not a drop-in for `210`; prefer `210` when radiation is not requested.
- **`220_coolingCylinder2D`** — when the solid is a genuine separate region solved by `chtMultiRegionFoam`. Uses `constant/regionProperties` (`fluid (fluid)`, `solid (solid)`), per-region `0/fluid/*`, `0/solid/*`, `constant/<region>/`, `system/<region>/`, and `compressible::turbulentTemperatureCoupledBaffleMixed` on both sides of the coupling wall. `Allrun`: `blockMesh` → `topoSet` → `splitMeshRegions -cellZones -defaultRegionName fluid -overwrite` → solver. Solid heat source is `constant/solid/fvModels` `heatSource` (`q 5e7`). Use this, not `207`, when the task needs a resolved solid temperature field.
- **`208_hotRoomBoussinesqSteady`** — same physics as `210` but with `steadyState` ddt, `residualControl` (`p_rgh 1e-2`, `U/h 1e-3`) and under-relaxation for a steady target. Use when the task asks for a converged steady solution; the `endTime` is then an iteration cap, not the target.
- **`114_verticalChannelSteady`** — steady spray variant: `reactingMultiphaseCloud` with `compositionModel singleMixtureFraction` (not `singlePhaseMixture`), `steadyState` ddt, `totalPressure` outlet with `pressureInletOutletVelocity`, and `rhoInlet 1.2` in `flowRateInletVelocity`. Use when a steady spray solution is requested; `110` uses local time stepping and a different cloud type.

For a laminar Boussinesq layer driven by opposing wall temperatures, use `/cases/214_BernardCells` (`buoyantFoam`). Its active `simulationType` is `laminar` despite the retained RAS block. Set the requested thermal boundaries in `0/T` (`floor`/`ceiling`); preserve the gravity orientation, side-wall treatment and Boussinesq properties unless changed by the task.

Read gravity from `constant/g`. Unstable Rayleigh–Bénard convection uses a warm wall below a cold wall. If the request gives two temperatures without assigning walls or requiring stable stratification, keep the tutorial's orientation and apply the requested temperatures.

In `0/T`, the reference uses `zeroGradient` on `sideWalls`. Preserve the prescribed initial perturbation in `0/U` when changing only wall temperatures. Check time-zero patch temperatures with foamDictionary and T/U in the solver-written fields. A laminar calculation can retain k and epsilon input templates without writing either at positive times. If VTK rejects the setConstraintTypes include in an initial file, use native OpenFOAM to inspect it and keep the completed case available. Verify the active momentum model.

For spanwise-uniform heating, symmetry allows tangential circulation with zero normal flow. Use the supplied mesh resolution for temperature-only edits. Compare the mesh blocks and initial velocity perturbation with the staged source before solving. A spanwise-resolved calculation needs a depth resolution and convergence checks for the requested observable. A new wall may inherit noSlip from the wall group and change the circulation. For symmetry, check the generated patch and active initial fields, including p_rgh.

## Case setup

### `210_hotRoomBoussinesq` (buoyantFoam, Boussinesq)

`constant/physicalProperties` uses `equationOfState Boussinesq` with `rho0`, `T0`, `beta`; `constant/g` is `(0 -9.81 0)`. `0/p_rgh` uses `fixedFluxPressure` on every wall and `0/p` is `calculated`. The hot region is created **after** `blockMesh` by `setFields` from `system/setFieldsDict`, using a `boxToFace` region on the floor boundary, not an internal hot-volume region. `Allrun`: `blockMesh` → `setFields` → solver.

Adapting:

- Task geometry/patch names → `system/blockMeshDict` and every `0/*` `boundaryField`. Patch names must match exactly; a mismatch aborts startup.
- Task hot-region location/size/temperature → `system/setFieldsDict` `box` and `volScalarFieldValue T`. The `box` is in mesh coordinates, so verify it against `blockMeshDict` vertices before trusting it.
- Task ambient/wall temperatures → `0/T.orig` `fixedValue` on `floor`/`ceiling`; `fixedWalls` stays `zeroGradient` unless the task says otherwise. After meshing, the `setFieldsDict` `defaultFieldValues` (here `T 300`) overwrites the whole internal field, so edit the default only for a change to the initial interior temperature. The box value controls the heated boundary faces.
- Different fluid or density model → `constant/physicalProperties` (`beta`, `rho0`, `T0`, `mu`, `Pr`).
- Run target: `endTime`/`deltaT` in `system/controlDict` (here 2000 s at `deltaT 2`, `adjustTimeStep no`). This is a finite transient, not a convergence requirement.

### `207_circuitBoardCooling` (buoyantFoam + thermal baffles)

`buoyantFoam` with `perfectGas` `heRhoThermo`. Two heat-source styles coexist:

- **1D baffle**: `system/createBafflesDict` defines a `thermalBaffle1D` patch with `thickness` and a surface flux `qs` (here `qs uniform 100`, `thickness 0.005`).
- **3D baffle**: a separate solid region `baffle3DRegion` (own `constant/baffle3DRegion/physicalProperties`, `system/baffle3DRegion/fvSchemes`, `fvSolution`) with volumetric generation in `0/baffle3DRegion/Q` (`dimensions [1 -1 -3 0 0 0 0]`, W/m^3) and `compressible::thermalBaffle` coupling.

`Allrun`: `blockMesh` → `createBaffles -overwrite` → solver. `controlDict` loads `libs ("libthermalBaffleModels.so")`. `fvSchemes` uses `steadyState` ddt with `bounded Gauss limitedLinear 0.2`; `fvSolution` uses `residualControl`.

Adapting:

- Task surface heat flux → `createBafflesDict` `qs` on the 1D baffle owner patch. Task volumetric source → `0/baffle3DRegion/Q` `internalField` (W/m^3).
- Task baffle thickness/material → `createBafflesDict` `thickness` and the `specie`/`transport`/`thermodynamics` block; solid conductivity in `constant/baffle3DRegion/physicalProperties` (`kappa`).
- Task inlet/outlet → `0/U.orig`, `0/T.orig`, `0/p_rgh.orig`; `include/wallBafflePatches` supplies the wall-field defaults for the created baffle patches.
- **Do not** skip `createBaffles`: the baffle patches do not exist until it runs, and `0/*.orig` supply the field templates. `0/baffle3DRegion/T` already carries `compressible::thermalBaffle`; the fluid-side `T.orig` does not, because the patch is created later. Verify the live `0/` fields after setup, not just the `.orig` files.
- Run target: steady solution using `residualControl`. The reference `endTime 2500` caps the iterations.

### `110_verticalChannelLTS` (reactingFoam + reactingCloud)

`reactingFoam`; gas is `multiComponentMixture` with `perfectGas`/`janaf`/`sutherland` (`constant/physicalProperties`, `#include "speciesThermo"`, `defaultSpecie air`, `liquids { H2O }`). `constant/fvModels` declares `buoyancyForce` and `clouds` (libs `liblagrangianParcel`, `liblagrangianParcelTurbulence`). The spray is in `constant/cloudProperties`: `reactingCloud`, `patchInjection` on `inletCentral`, `liquidEvaporation`, `RanzMarshall`, `stochasticDispersionRAS`, `sphereDrag`+`gravity`, `standardWallInteraction` rebound. Inlets use `flowRateInletVelocity` with `massFlowRate` and `profile turbulentBL`. `Allrun`: `blockMesh` → `potentialFoam` → `rm -f 0/phi` → solver → `steadyParticleTracks`.

Adapting:

- Task inlet mass flows → `0/U.orig` `massFlowRate` per inlet patch. Task inlet temperatures → `0/T` `fixedValue` (here 573 K central, 473 K sides).
- Task droplet size/mass flow/injection patch → `cloudProperties` `injectionModels` (`patchName`, `massFlowRate`, `sizeDistribution`).
- Task species set → `constant/physicalProperties` (`#include "speciesThermo"`, `defaultSpecie`, `liquids`) and add the matching `0/<species>` field; `0/air` and `0/H2O` must sum consistently at every patch.
- **Do not** remove `buoyancyForce` from `fvModels` when gravity is meant to act; it is separate from `constant/g`.
- Run target: `localEuler` advances the carrier toward a steady solution. The numerical limit `endTime 300` does not measure the physical duration. For a time-resolved spray, 112 uses `Euler` and `cloudProperties/solution/transient yes`. `potentialFoam` only initialises the flow field, and `rm -f 0/phi` removes the incompatible volumetric flux it writes; keep that step.

## Checks

- Confirm `application` in `system/controlDict` matches the reference and the installed solver, and that `libs` (e.g. `libthermalBaffleModels.so`) resolve.
- Confirm patch names in `0/*` match `blockMeshDict`/`createBaffles`/`splitRegions` output; run the setup steps in `Allrun` order before the solver.
- Confirm `constant/g` direction and magnitude match the task's gravity, and that `p_rgh` (buoyant) vs absolute `p` (reactingFoam) is the pressure field in use. `reactingFoam` here uses absolute `p` in Pa with `pRef`/`fixedValue 100000`, not `p_rgh`.
- After `setFields`/`createBaffles`/`splitMeshRegions`, inspect the live `0/` fields to verify the hot region, baffle patches and coupled-wall conditions actually exist. `python -m rsi.case_cli` (`inspect`, `fields`, `validate`) is the intended tool; `foamDictionary` or `postProcess -func writeObjects` also work.
- CHT: in 220 verify the coupled `T` condition on both sides, the neighbour temperature `Tnbr` and local conductivity entry `kappa`. In 207 inspect the baffle conditions created by `createBafflesDict` and the solid’s `thermalBaffle` field.
- Spray: verify the injection patch exists in `constant/polyMesh/boundary`, that `massFlowRate`/`sizeDistribution` units are consistent with the gas-phase `massFlowRate`, and that every species in `0/` is initialised on every patch.
- Confirm the requested outputs (fields, function objects, write times, end time) are produced; reuse existing logs and OpenFOAM utilities rather than new validation programs.
- Extra diagnosis is warranted when: a steady run's residuals stall; the solid temperature diverges in CHT; droplet parcels vanish immediately (injection patch or size distribution); or the buoyant plume is absent (gravity sign, or `buoyancyForce` missing from `fvModels`).
