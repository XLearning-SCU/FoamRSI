# Wall films and cavitating throttles

## Applicability

Two families in this cluster:

1. **A gas or two-phase region coupled to a thin wall-film region on a separate mesh** — `constant/fvModels` declares `surfaceFilm` or `VoFSurfaceFilm`, with `constant/surfaceFilmProperties` and a separately extruded film mesh. Splits: compressible multicomponent gas + Eulerian film (`buoyantReactingFoam`, with Lagrangian droplets in 098/099/100 or a film inlet in 101), and VOF liquid/air + film (`compressibleInterFoam`: 135/139).
2. **Pressure-driven cavitating liquid/vapour flow through a constriction** (`cavitatingFoam`, barotropic mixture: 133/132).

Use this when the task changes geometry, injected or film liquid, gas composition, temperatures, pressures or run time. Adapt the reference; do not rebuild it.

Not covered here: cavitation with a resolved rotating body and non-conformal interfaces (`142_ballValve`, `198_propeller`) and free-surface cavitation past a body (`176_cavitatingBullet`). They need `SchnerrSauer` phase change with `dynamicMeshDict` or `snappyHexMesh`, which no core reference below provides; do not adapt 133 for them.

## Recommended cases

- `/cases/098_splashPanel` — Droplet injection onto a planar wall film in a compressible multicomponent gas with `buoyantReactingFoam`; start here for flat-wall splash/impingement tasks.
- `/cases/135_plateFilm` — VOF + surface film with `compressibleInterFoam` and `VoFPatchTransfer`; use for mass exchange between a resolved liquid interface and wall film.
- `/cases/133_throttle3D` — Cavitating throttle flow with `cavitatingFoam`, barotropic EOS and LES; use for 3D pressure-driven liquid/vapour constrictions.
- `/cases/099_cylinder` — Curved (arc-edge) film wall and `absorb` droplet interaction; use when the impact surface is curved or droplets must be absorbed.
- `/cases/100_hotBoxes` — Film phase change (`standardPhaseChange`), ejection and mapped convective film heat transfer over a heated wall; use only when evaporation/boiling or film ejection is requested.
- `/cases/101_rivuletPanel` — Gravity-driven film with `distributionContactAngle` rivulet break-up; use when contact-angle-driven break-up is requested.
- `/cases/132_throttle` — The same cavitating solver in 2D with `empty` front/back patches; use for a 2D constriction instead of reducing the 3D reference.
- `/cases/139_cylinder` — VOF film plus Lagrangian `thermoCloud` parcels; use only when droplets are injected over a resolved free surface.

### Core configurations

- **`/cases/098_splashPanel`** — Core. Droplet injection onto a planar wall film in a compressible multicomponent gas (`buoyantReactingFoam`, laminar, combustion off). Smallest complete chain: `blockMesh` -> `topoSet` (faceZone) -> `extrudeToRegionMesh` -> solve. Use for flat-wall splash/impingement, gas composition and thermo changes, film heat-transfer settings.
- **`/cases/135_plateFilm`** — Core. VOF + surface film (`compressibleInterFoam`, `VoFSurfaceFilm` + `VoFPatchTransfer`). Use when a resolved liquid interface must exchange mass with the film. Its solver and phase model are incompatible with the `buoyantReactingFoam` references.
- **`/cases/133_throttle3D`** — Core. Cavitating throttle (`cavitatingFoam`, barotropic `linear` model, LES `kEqn`, parallel run). Use for any 3D pressure-driven liquid/vapour constriction.

### Variants

- **`/cases/099_cylinder`** — same chain as 098 but the film wall is a curved surface built from `arc` edges (`filmWalls` -> faceZone `wallFilmFaces`) and droplets are `interactionType absorb` instead of `splashBai`. Use when the impact surface is curved or droplets must be absorbed.
- **`/cases/100_hotBoxes`** — adds `phaseChange { model standardPhaseChange; }`, `ejection`, `mappedConvectiveHeatTransfer` on the film upper surface, `coneInjection` droplets and a heated film underside; RAS `kEpsilon`. Use only when evaporation/boiling, film ejection or a heated wall is requested.
- **`/cases/101_rivuletPanel`** — gravity-driven film on a near-vertical panel with `distributionContactAngle` producing rivulet break-up. Use when contact-angle-driven break-up is requested. The inlet entries in `0/wallFilmRegion/delta` and `U` prescribe the film feed.
- **`/cases/132_throttle`** — the same cavitating solver in 2D (`empty` front/back patches, LES `kEqn`). Use for a 2D constriction task: 133 cannot be reduced to one cell thick without rebuilding its patch set.
- **`/cases/139_cylinder`** — 135's VOF film plus a Lagrangian `thermoCloud` of parcels. Use only if droplets must be injected over a resolved free surface.

## Case setup

### A film-coupled case (098 / 099 / 100 / 101)

`Allrun` fixes the order: `blockMesh` -> `topoSet` -> `extrudeToRegionMesh -overwrite` -> (`setFields` where used) -> solver. 098–101 supply `0/<region>/{U,T,delta}` before extrusion. Extrusion creates the mesh whose patches these fields must cover. For 100, follow `Allmesh` through its `subsetMesh` and second `topoSet` before extrusion. In 101 it runs `topoSet -dict wallFilmRegion.topoSet`. Edits, what can overwrite them, and the live check:

- **Region name and coupling patches.** `constant/surfaceFilmProperties: regionName` must equal `system/extrudeToRegionMeshDict: region`, and the extruded faceZone must match the `topoSetDict` faceZone built from the wall patch (098: `regionName wallFilm`, faceZone `walls`, so `0/wallFilm/delta` carries the patch `region0_to_wallFilm_walls`). Renaming the region means editing both dictionaries, every `0/` patch for the renamed primary face, and all `0/<region>/` files; `extrudeToRegionMesh -overwrite` rewrites `constant/<region>/polyMesh`. Check the names in `constant/polyMesh/boundary` and `constant/<region>/polyMesh/boundary` after meshing.
- **Film initial thickness.** `0/<region>/delta` `internalField` (098: 0.00013, metres) is the physical starting depth; `linearNormalCoeffs thickness` (098: 0.01) is only the artificial mesh depth. Set the requested thickness in `delta` and leave the extrusion thickness as mesh-only.
- **Film boundary fields.** `0/<region>/U`, `T`, `delta` must cover the generated film patches. The top is `walls_top` in 098 and `wallFilmFaces_top` in 099 and 101. A missing entry is a hard dictionary error at start-up, not a silent default.
- **Droplet injection (098–100).** `constant/cloudProperties: injectionModels` selects the model: `reactingLookupTableInjection` reads `constant/parcelInjectionProperties` (098), while `coneInjection` sets position/direction spread inline (100). Change rate, position and size there, not in `0/`. `surfaceFilmModel thermoSurfaceFilm` with `interactionType splashBai` (098) vs `absorb` (099) decides whether droplets splash onto or are absorbed into the film; `standardWallInteractionCoeffs` governs non-film walls (098: `rebound`).
- **Gas side.** `constant/physicalProperties` fixes `multiComponentMixture` + `janaf` + `sutherland` + `perfectGas`; species come from `constant/speciesThermo` and the initial mass fractions from `0/<specie>` (098: `0/H2O`, `0/N2`, `0/O2`). For a composition change among existing species, edit the mass fractions and check that they sum to one. For a new species, also supply its thermo data. `combustionProperties: combustionModel none` is what makes `buoyantReactingFoam` non-reacting — keep it unless reaction is requested.
- **Film thermo.** `constant/<region>/physicalProperties` is a `heRhoThermo`/`pureMixture`/`liquid` block separate from the gas thermo; edit it for a different film liquid.
- **Turbulence.** 098/099/101 are `laminar`; 100 is RAS `kEpsilon` and then needs `0/k`, `0/epsilon`, `0/nut`. Add those fields only when the task asks for turbulence.

### A VOF + film case (135 / 139)

- `constant/fvModels: VoFSurfaceFilm { phase liquid; }` plus `constant/surfaceFilmProperties: transfer { VoFPatchTransfer { ... } }` is the coupling; `alphaToVoF`, `alphaToFilm`, `deltaFactor*` and `transferRateCoeff` govern how liquid moves between the resolved VOF column and the film. Keep them unless that exchange is the task.
- 135 supplies film templates in `0/plateRegion/{U,T,delta}.orig` and the liquid-fraction template `0/alpha.liquid.orig`. Edit the template used by setup, then verify the live fields. In 139, edit the supplied `0/wallFilmRegion/{U,T,delta}` and `0/alpha.liquid`. Its `Allrun` calls `Allmesh` and then the solver.
- In 135, `system/setFieldsDict` (`boxToCell` on `alpha.liquid`) places the initial liquid column after extrusion; move the box for a different initial location. `system/<region>/fvSchemes` and `fvSolution` are the film-region numerics, separate from the primary ones.
- 135 boundary topology: `plate` (wall, film), `vessel` (symmetryPlane), `atmosphere` (patch), `bottom` (`flowRateOutletVelocity`, `prghTotalPressure`), `front`/`back` `empty` — a 2D case. Adding a dimension or a wall patch requires new `0/` and `0/<region>/` entries, not only a mesh edit.

### A cavitating throttle case (133 / 132)

- `constant/thermodynamicProperties` holds the barotropic model and its constants (`psiv`, `psil`, `rholSat`, `pSat` 4500, `rhoMin`). Set saturation pressure and barotropic constants here. Read the phase material densities in the corresponding `physicalProperties.<phase>`.
- `constant/phaseProperties` (`phases (vapour water)`, `mul`, `muv`) and `constant/physicalProperties.water`/`.vapour` give the phase properties. `0/rho` supplies the initial mixture density (845 kg/m³) and fixed inlet/outlet densities (845/835 kg/m³). `0/alpha.vapour` has zero initial vapour fraction and calculated inlet/outlet values.
- `0/p` carries `totalPressure` at `inlet` and `fixedValue` at `outlet`; set the requested inlet/outlet pressures there. `0/U` is `zeroGradient` at both and `noSlip` on walls.
- `system/controlDict`: `adjustTimeStep on`, `maxCo 0.5`, `maxAcousticCo 50`. The acoustic Courant limit is what keeps the barotropic run stable; do not raise it to speed a run up.
- Refinement is scripted: `Allrun`'s `refineMeshByCellSet` copies `system/topoSetDict.<n>` over `system/topoSetDict` and runs `topoSet` + `refineMesh -overwrite` per zone, **skipping any zone whose `log.refineMesh.<n>` already exists**. After editing the `boxToCell` boxes in `topoSetDict.1..3`, rebuild from a fresh base mesh and rerun the dependent passes in order. The block vertices use millimetres (`convertToMeters 1.0e-3`), while the selection boxes use metres on the generated mesh.
- 133 runs `blockMesh` -> refinement -> `decomposePar` -> `runParallel` -> `reconstructPar`; re-run meshing before `decomposePar` if the mesh changed.

### Run targets and time control

Every reference is a finite transient: finish at the requested physical end time, not at a residual threshold. `endTime`, `adjustTimeStep`, `maxCo`, `maxAcousticCo` and `maxDeltaT` are reference numerics — change `endTime` when the task requests a different duration and leave the rest unless a run is unstable. 135 uses `adjustTimeStep no` with a fixed `deltaT`; switching to adaptive stepping is a numerics change, not a physics fix. 133's `fieldAverage(U, p, alpha.vapour)` function object is a tutorial convenience, not a requirement.

## Checks

- Confirm the film region exists before a long run: `constant/<region>/polyMesh/boundary` and the `region0_to_<region>_<faceZone>` patch in `constant/polyMesh/boundary`. A missing patch means `topoSet`/`extrudeToRegionMesh` did not run or the faceZone name changed.
- Confirm `0/<region>/delta` holds the requested initial thickness, not the extrusion thickness, and that `0/<region>/U`, `T` and `delta` cover both the `_top` and `region0_to_...` patches.
- Confirm the requested gas composition is in `0/<specie>`, sums to 1, and that `constant/speciesThermo` contains every initial and injected species; a missing species is a hard error.
- For cases with a parcel cloud, confirm the requested injection (position, direction, flow rate, size) is in `constant/cloudProperties`, or in `constant/parcelInjectionProperties` for the lookup-table model, not only in `0/`.
- Confirm `0/p_rgh`'s internal field and pressure boundary types match the requested operating pressure; `0/p` is derived for `buoyantReactingFoam`, so edit `p_rgh` for those cases. For 133/132 `0/p` is the input and this check does not apply.
- For 133/132, confirm the barotropic constants in `thermodynamicProperties`, phase properties in `physicalProperties.*` and any prescribed inlet/outlet values in `0/p` or `0/rho`. If the run stalls, read the solver log for the achieved time step against `maxCo`/`maxAcousticCo` before changing any physics.
- Diagnose only on a concrete symptom: the film stays empty or `delta` stays 0 — check the extrusion patch mapping and `deltaWet`; droplets vanish — check `patchInteractionModel`/`interactionType`; VOF-film liquid moves the wrong way — check the `VoFPatchTransfer` thresholds; a cavitating run diverges — check `maxAcousticCo`, `pSat` and the initial `0/p`.
- Prefer existing logs and OpenFOAM utilities (`checkMesh`, `postProcess`, `foamLog`) over new validation programs. Use `python -m rsi.case_cli` (`inspect`, `fields`, `validate`) when the staged two-region case needs its live initial state and patch inventory confirmed after extrusion.

Workflow: `/policy/skills/general.md`.
