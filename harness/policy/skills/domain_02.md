# Ducts and porous blockages

## Staged tutorial inputs

### squareBend
Use the staged bend mesh when its coordinates match. For a profiled mass-flow inlet, read the requested rate and profile into the active flowRateInletVelocity entries. Set 0/T inlet/value, and mixture/transport/{Pr,mu} only as requested. For a prescribed static inlet pressure use an active pressure condition such as fixedValue with that value. A zeroGradient patch ignores refValue. Check the requested outlet velocity law and retain a compatible staged outlet pressure condition. Read back both pressure laws and their active values, then check the first iterations for a thermodynamic startup failure. For prescribed writes through the final iteration, check SIMPLE/residualControl before solving.

## Applicability

Use for single-phase duct and channel flows whose distinguishing feature is a porous (Darcy-Forchheimer) blockage or a bend/angled section: incompressible or compressible, steady or transient, with or without heat transfer. Match compressibility, energy coupling and time formulation using the case list.

Candidate subfamilies with no adequate reference here - search another reference instead of forcing these: the periodic fully-developed duct with a Reynolds-stress model (004), room ventilation with age-of-air post-processing (012), the STL-implicit straight duct (016), `fixedCoeff` porosity (061), liquid-water heated bends (062/077), and the fan/cyclic-jump T-junction (057). 017 and 081 ship without `0/` or `constant/` and cannot be read as sources.

## Recommended cases

- `/cases/015_angledDuctImplicit` - Incompressible steady porous duct: `porousSimpleFoam`, `DarcyForchheimer` in `constant/porosityProperties`, `cellZone porosity` and its `coordinateSystem`.
- `/cases/080_angledDuctImplicit` - Compressible energy-coupled steady porous duct: `rhoPorousSimpleFoam`, `fixedTemperatureConstraint`, `limitPressure`, absolute `p`.
- `/cases/063_squareBend` - Compressible steady bend without porosity (`rhoSimpleFoam`, `sensibleEnthalpy`); also the `arc`-edge curved-mesh template.
- `/cases/074_angledDuct` - Transient compressible porous duct (`rhoPimpleFoam`, `Euler`, fixed `deltaT`) with `explicitPorositySource` in `constant/fvModels`; use for a physical time history.
- `/cases/075_angledDuctLTS` - Compressible porous duct with `localEuler` and its own resistance coefficients and energy setup; use only for a steady target, never as a physical transient.
- `/cases/024_porousBlockage` - 2D laminar transient channel with an `explicitPorositySource` zone from `topoSet`; incompatible with 3D turbulent duct tasks.
- `/cases/054_TJunction` - 3D transient T-junction with two imposed outlet pressures and a Lagrangian cloud; use for multiple-outlet or particle tasks.
- `/cases/194_angledDuct` - Two-phase VOF (`interFoam`) water/air in an angled porous duct; use only for multiphase tasks.

### Core configurations

**015_angledDuctImplicit** - incompressible, isothermal, steady. `porousSimpleFoam`; `constant/porosityProperties` holds `type DarcyForchheimer`, `cellZone porosity`, `d`, `f` and a `coordinateSystem` rotated so `e1` follows the 45-degree duct axis. RAS `kEpsilon` in `constant/momentumTransport`. Fields `0/{U,p,k,epsilon,nut}` with kinematic `p`. `0/T` exists but `porousSimpleFoam` does not solve energy, so it is inert.

**080_angledDuctImplicit** - compressible, energy-coupled, steady. `rhoPorousSimpleFoam`; the same mesh and `porosityProperties` as 015, but `constant/physicalProperties` is a full `heRhoThermo / pureMixture / const / hConst / perfectGas / sensibleInternalEnergy` block, `system/fvConstraints` adds `fixedTemperatureConstraint` on the `porosity` cellZone plus `limitPressure`, and the initial fields include `T` and `alphat`. Thermodynamics derives the solved `e` from the state; the reference supplies no `0/e`. Use when the task couples temperature to a porous region.

**063_squareBend** - compressible, no porosity, steady. `rhoSimpleFoam` with `transonic yes; consistent yes` and `residualControl`, `sensibleEnthalpy` (`h`) thermodynamics, and a curved bend mesh built from explicit vertices plus `arc` edges. Use for a compressible bend/duct without a porous zone. `rhoSimpleFoam` does not read `porosityProperties`, so do not reuse the porous dictionaries here.

### Variants

**074_angledDuct** - transient compressible porous duct. Same geometry and RAS as 080, but `rhoPimpleFoam`, `Euler` ddt, fixed `deltaT`, `PIMPLE` with `nOuterCorrectors 50` and `simpleRho yes`, and the resistance moved to `constant/fvModels` as `explicitPorositySource`. Use only for a genuinely transient task.

**075_angledDuctLTS** - shares the geometry and source model with 074. Its streamwise `d` is 5e7 (074 uses 7e5), and it solves sensible enthalpy (074 uses sensible internal energy). It uses `ddtSchemes` `localEuler` (local time stepping, `maxCo 0.2`, `maxDeltaT 1`, `endTime 500`). This is a pseudo-transient route to a steady state, not a physical transient; use it when the task wants a steady result and use 074 when it wants a physical time history. Do not report LTS iteration times as physical times.

**024_porousBlockage** - 2D, laminar, transient, incompressible: `pisoFoam`, `simulationType laminar`, `explicitPorositySource` on a cell zone created by `system/topoSetDict`, `empty` front/back and `symmetryPlane` top/bottom. For 2D laminar channel tasks only; not for 3D turbulent ducts.

**054_TJunction** and **194_angledDuct** - boundary-topology families outside the porous-duct core: 054 is a 3D transient T-junction with five cells through the 0.02 m depth, no-slip `defaultFaces`, two different imposed outlet pressures and an uncoupled Lagrangian cloud; 194 is two-phase VOF (`interFoam`) water/air in an angled porous duct. Read them only when the task has pressure-difference outlets, particles, or free surfaces.

## Case setup

1. **Pick the reference by governing physics first.** Geometry, dimensions, flow rate, wall temperature or zone temperature are parameter edits on the same reference. Compressibility, energy coupling, steady/transient, 2D/3D or an added phase are physics changes and need the matching reference. A value the task does not give stays as the reference has it.

2. **Mesh and zones.** 015/074/075/080 build one three-block angled duct from a `#codeStream` vertex list in `system/blockMeshDict` (`angle 45`, `width 50`, `lenInlet/lenPoro/lenOutlet`, `convertToMeters 0.001` - geometry is in **millimetres**), with block names `inlet`, `porosity`, `outlet`. For those angled-duct scripts, check the `-dict` argument and point meshing at the edited working copy. The staged 063 bend uses a local dictionary with millimetre coordinates (`convertToMeters 0.001`), curved edges and four named blocks feeding one fluid mesh. Block or cell-zone names alone do not call for splitting the case into solver regions.

   Example: the block entry named `porosity` -> that same name is selected by `cellZone porosity` in `porosityProperties`/`fvModels` and by 080's `fixedTemperatureConstraint` -> after meshing, confirm the zone and the `inlet/outlet/walls/porosityWall` patch names match `0/` before solving.

3. **Porous resistance.** In 015/080 the coefficients live in `constant/porosityProperties`; in 074/075 they live in `constant/fvModels` under `explicitPorositySourceCoeffs`. These are different dictionaries - editing the wrong one is a silent no-op. `d` is directional through `coordinateSystem` (`axesRotation`, `e1 (0.7071 0.7071 0)` along the 45-degree axis); put the task's resistance on the streamwise axis instead of copying the tutorial magnitude. Leave `d`, `f` and the mass-flow inlet as the reference has them unless the task specifies them; never zero or retune the porosity source or the inlet to stabilise a run.

4. **Inlet.** 015 uses `flowRateInletVelocity` with `volumetricFlowRate`; 074/075/080/063 use it with `massFlowRate` (`rhoInlet` in 074/075/063, absent in 080). `profile turbulentBL` and the `turbulentIntensityKineticEnergyInlet` turbulence inlet are tutorial conveniences: keep them when the task gives only a flow rate, use `fixedValue U` when the task prescribes a uniform velocity vector. If it prescribes a bulk speed with a profile, retain the profile and use the area to determine the corresponding volumetric flow rate. Example: `0/U` inlet -> density/thermo model in `constant/physicalProperties` -> check the implied inlet speed against the given cross-section and the task's flow.

5. **Outlet.** The velocity conditions differ across references. Cases 015/080 use `inletOutlet`, 063/074 use `pressureInletOutletVelocity`, and 075 uses `fluxCorrectedVelocity`. All five fix outlet pressure. Check its dimensions when transferring a condition. For heating confined to the inlet, preserve the staged interior temperature and the outlet backflow state independently.

6. **Turbulence fields and walls.** Keep `k`, `epsilon`, `nut` (plus `alphat` when compressible) consistent with the RAS model in `constant/momentumTransport`. Wall functions here are `kqRWallFunction`, `epsilonWallFunction`, `nutkWallFunction`. `porosityWall` is defined as a `wall` patch in the mesh, but its `U` is `slip` while its turbulence fields take wall functions - keep that split; it is not a no-slip wall. Example: a change to `constant/momentumTransport` -> the `0/` field names and each wall patch's function type -> check no wall patch has a `fixedValue` where it needs a wall function and that `porosityWall` still has `slip` for `U`.

7. **fvConstraints and the energy variable.** 063/074/075/080 use `limitPressure`; 080 adds `fixedTemperatureConstraint` (cellZone `porosity`, uniform temperature) - if the task sets a porous-zone temperature, edit that constraint value, not the walls. Confirm the solved energy variable matches `thermoType energy` in `constant/physicalProperties`: `e` for `sensibleInternalEnergy` (080), `h` for `sensibleEnthalpy` (063). These constraints are guards and zone conditions, not the physics; do not relax their factors to hide a divergence.

8. **Setup order.** Follow the case `Allrun`: `blockMesh`, then `topoSet` where a cell or face zone is generated (024, 054), then the solver. In 015/074/075/080 the `porosity` cellZone already exists from the blockMesh block names, so no `topoSet` step is needed. Re-run `blockMesh` after any mesh edit.

9. **Run target.** 015/063/080 are steady: `endTime` caps iterations and `residualControl` can stop earlier. If the task requires writes at specific iterations, inspect SIMPLE/residualControl before launch. Disable that early stop for a required fixed-length run, preserving the linear-solver tolerances. With writeControl timeStep, writeInterval counts steps. Verify each requested directory after reconstruction. 074/024/054 are physical transients and are complete at their requested end time; do not impose a residual target on them. 075 is LTS pseudo-transient and is only for a steady target.

## Checks

- Confirm the solver in `system/controlDict` matches the physics: `porousSimpleFoam`, `rhoPorousSimpleFoam`, `rhoSimpleFoam`, `rhoPimpleFoam`, `pisoFoam`, `interFoam`.
- Confirm the `porosity` cell zone named in `porosityProperties`/`fvModels` (and in 080's `fvConstraints`) exists in the mesh and that its `coordinateSystem` axis matches the duct axis. A missing zone is a silent no-op; a mis-oriented `d` blocks the wrong direction.
- Confirm the field set is complete for the solver and that the energy variable name matches `thermoType energy`; confirm `p` is kinematic in the incompressible cases and absolute in the compressible ones before reading or setting a pressure value.
- Confirm the requested inputs are the values the solver reads - inlet flow or velocity, porous coefficients, any zone temperature. Reason: `Allrun`'s blockMesh `-dict` and the two porosity dictionary locations both let an edit land in a file the run ignores.
- Confirm the inlet/outlet pairing (steps 4-5) and the wall functions required by the selected RAS model. Confirm that `porosityWall` keeps `slip` for `U` in the angled-duct RAS references. Laminar 024 requires no turbulence wall functions.
- Inlet flux check for a `flowRateInletVelocity` bend (063): use this build's `postProcess -func 'patchFlowRate(patch=inlet,phi=phi)'`; the `name=inlet` form fails with `Essential value for keyword patch not set`. The written `phi` boundary is `calculated` with a nonuniform face list, so a regex expecting `uniform`/`fixedValue` returns no faces — read it with a real parser or `postProcess`, and do not infer a boundary defect from a parser miss. In `0/U` the inlet `massFlowRate` is a string entry (`constant 0.5`).
- Confirm the mesh is valid and the patch inventory matches the task (`checkMesh`; `empty` only in the one-cell-thick direction for the 2D variants).
- Confirm the run reached its target: a steady case delivers each requested iteration and write, or satisfies the residual criterion for a convergence-only task, a physical transient reaches the requested end time, and an LTS run is reported as pseudo-transient.
- Optional diagnostics, only against a concrete problem: missing porous effect (zone/name mismatch), pressure divergence (`limitPressure` bounds or the outlet `p` type), or a compressible stall (thermo/energy variable mismatch). Prefer existing logs, `checkMesh`, `postProcess` and the case's own function objects; follow /policy/skills/general.md for the shared workflow and when to finish.
