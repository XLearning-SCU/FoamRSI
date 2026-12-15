# Reacting flows and chemistry

## Staged tutorial inputs

### counterFlowFlame2D
Put the signed fuel and air speeds in 0/U boundaryField/fuel/value and boundaryField/air/value. Check both literals in a single audit. For a feed-speed sweep preserve the staged CH4/O2/N2 boundary composition, mechanism and thermo files. Set the initial deltaT and physical write interval while retaining the compatible Courant controller.

## Applicability

Use for homogeneous ignition, opposed-jet diffusion flames or turbulent combustors with a dispersed phase. The compressible species stack uses `heRhoThermo` or `hePsiThermo` with multicomponent mixture, `sutherland` transport, `janaf` thermo, `sensibleEnthalpy` and `perfectGas`. Select the reactor, resolved flame or parcel-coupled reference below. See `/policy/skills/general.md` for the workflow.

### Unsupported subfamilies

- **Premixed flame-wrinkling** — 089_kivaTest, 090_moriyoshiHomogeneous, 117_flamePropagationWithObstacles use `XiFoam`/`PDRFoam` with the `b`/`Xi`/`Su` regress-variable formulation and Gulders/SCOPE flame-speed correlations, including a moving piston mesh (089) and PDR porosity (117). A different governing formulation; not covered by the finite-rate references above.
- **Conjugate heat transfer** — 219_reverseBurner uses `chtMultiRegionFoam` with coupled fluid/solid regions and a multi-region mesh.
- **Buoyant pool fires** — 096/097 use `buoyantReactingFoam` with LES and fvDOM radiation.
- **Membrane species transfer** — 109_membrane uses `libspecieTransfer` and `semiPermeableBaffle` conditions.
- **Turbulent jet flames** — 107_SandiaD_LTS, 108_DLR_A_LTS use `reactingFoam` with the EDC combustion model, RAS `kEpsilon` and P1/G-equation radiation; a different turbulence-chemistry closure from the PaSR reference.

## Recommended cases

- `/cases/105_counterFlowFlame2D_GRI_TDAC` — Laminar finite-rate counterflow diffusion flame with detailed GRI chemistry and TDAC; the base for opposed-jet transient reacting flow.
- `/cases/095_nc7h16` — Zero-dimensional `chemFoam` autoignition reactor; the base for ignition-delay and mechanism studies with no spatial domain.
- `/cases/115_simplifiedSiwek` — Turbulent `reactingFoam` with PaSR, RAS k-epsilon, P1 radiation and coal/limestone Lagrangian clouds in a closed chamber; the base for dispersed-phase turbulent combustion.
- `/cases/106_counterFlowFlame2DLTS_GRI_TDAC` — Variant of 105 using `localEuler` local time stepping toward steady state; read it only when a steady counterflow solution is requested.
- `/cases/113_aachenBomb` — Variant for liquid-fuel spray combustion in a closed 3D chamber; read it when the task requires spray injection rather than gaseous inlets.
- `/cases/116_filter` — Variant for porous-media flow with evaporating parcels and no combustion; read it for filter/porosity plus phase-change tasks.
- `/cases/103_counterFlowFlame2D` — Non-TDAC opposed-jet reactingFoam flame with EulerImplicit chemistry; use when preserving this mechanism and mixture formulation rather than GRI/TDAC.

### Variants

- **106_counterFlowFlame2DLTS_GRI_TDAC** — Variant of 105. Same physics, mechanism and TDAC, but `system/fvSchemes` uses `ddtSchemes { default localEuler; }` and `system/controlDict` uses `deltaT 1`, `endTime 1500`, `writeControl runTime` (local time stepping toward steady state). Use only when the task asks for a steady counterflow solution; do not apply this scheme to a genuinely transient task.
- **113_aachenBomb** — Variant for liquid-fuel spray combustion: `reactingFoam`, PaSR, RAS `kEpsilon`, closed 3D chamber, and a `sprayCloud` (`constant/cloudProperties`: `coneInjection`, `RosinRammler`, `ReitzDiwakar`, `liquidEvaporationBoil`, `RanzMarshall`, `standardWallInteraction` rebound). `Allrun` runs `chemkinToFoam` then `blockMesh` then the solver; the single `walls` patch is `noSlip`/`zeroGradient` for `U`, `p`, `T`. Use when the task requires spray injection instead of gaseous inlets; not a boundary-only edit of 115.
- **116_filter** — Variant for porous media with evaporating parcels: `reactingFoam`, `combustionModel none`, `explicitPorositySource` (DarcyForchheimer `d`/`f`) on cellZone `filter`, and a `reactingCloud` with `reactingLookupTableInjection`. `Allrun` order is `blockMesh` → `topoSet` → `createBaffles -overwrite` → solver: the `cycLeft_half0/1` and `cycRight_half0/1` cyclic patches exist only after `createBaffles`, and the `filter` cellZone only after `topoSet`. Use for filter/porosity + phase-change tasks.

For the non-TDAC opposed jet, `/cases/103_counterFlowFlame2D` uses EulerImplicit chemistry, `reactions`, `thermo.compressibleGas` and `coefficientWilkeMultiComponentMixture`. Fuel enters at the lower x face and air at the upper x face. Keep the reaction products and thermo data when a request names the feed species.

## Case setup

### 105_counterFlowFlame2D_GRI_TDAC — Core (laminar finite-rate)

`reactingFoam`, `simulationType laminar`, `combustionModel laminar`, GRI mechanism, TDAC chemistry. 2D (100x40x1, `frontAndBack` empty). The opposed `fuel` and `air` inlets lie on the x-normal faces, and the y-normal faces form the outlet.

Key linked settings (verified in source):

- `constant/physicalProperties` `thermoType` block plus `#include "thermo.compressibleGasGRI"`; `constant/chemistryProperties` `#includeEtc "caseDicts/solvers/chemistry/TDAC/chemistryProperties.cfg"` plus `#include "reactionsGRI"`. The mechanism include, the thermo include and the species fields in `0/` must be mutually consistent; changing one alone breaks species lookup.
- `0/` fields: `CH4 CO2 H2O N2 O2 T U p alphat Ydefault`. `Ydefault` is the fallback for species without their own field; keep its reference value and supply an explicit field for species that need different initial or boundary values.
- Inlet composition is set per species on the `fuel`/`air` patches (`0/O2` air `0.23`, fuel `0.0`; `0/CH4` fuel `1.0`). Mass fractions must sum to 1 on each inlet.
- `0/T` `internalField` is `2000` while both inlets are `293`: the flame is ignited by the hot interior, not by a kernel. This is the initialization dependency of this reference.
- `0/p` is absolute pressure in Pa (`[1 -1 -2 0 0 0 0]`), `internalField 1e5`, `outlet` `totalPressure` with `p0 $internalField`.
- `system/controlDict`: `adjustTimeStep yes`, `maxCo 0.4`, `endTime 0.5`, `#includeFunc Qdot`. `Qdot` is written as a field into each written time directory (e.g. `0.5/Qdot`), not to `postProcessing/Qdot/Qdot.dat`.

Adaptation examples (reference-specific, not a universal map):

- Inlet velocity: `0/U` `fuel` `fixedValue (0.1 0 0)` / `air` `(-0.1 0 0)` → task strain-rate velocities → check both patches are non-zero and opposed.
- Inlet temperature: `0/T` `fuel`/`air` `fixedValue 293` → task value → preserve the independently prescribed outlet backflow `inletValue` unless the task changes it.
- Mechanism: when replacing `reactionsGRI`/`thermo.compressibleGasGRI`, supply matching reaction and thermo dictionaries and check field coverage; a species-count change is not a boundary-only edit. When the task names fewer species than the mechanism — e.g. "CH4, O2 and N2" against `103`'s `CH4 + 2O2 = CO2 + 2H2O` in `constant/reactions` — read the named species as the fuel/oxidizer/diluent stream composition and keep the mechanism's full species set, its `0/<specie>` fields and `constant/thermo.*` entries.

  Deleting `CO2`/`H2O` to match the literal count removes the products and leaves no reaction; verify the stoichiometry in `constant/reactions` and that product mass fractions become non-zero. If the task supplies its own mechanism or species set, use matching OpenFOAM dictionaries or convert CHEMKIN inputs with `chemkinToFoam`. Set any distinct species fields separately.

Run target: physical end time (`endTime 0.5` here).

### 095_nc7h16 — Core (zero-dimensional chemistry)

`chemFoam`, no mesh, no boundary patches. The state is set entirely in `constant/initialConditions`.

Key linked settings (verified):

- `constant/initialConditions`: `constantProperty pressure`, `fractionBasis mole`, `fractions { NC7H16 ...; N2 ...; O2 ...; }`, `p`, `T`. There are no `0/` fields; this file is the only state definition.
- `constant/chemistryProperties`: `odeCoeffs { solver seulex; absTol 1e-12; relTol 1e-1; }`, `#include "reactions"`.
- `constant/physicalProperties`: `heRhoThermo` + `#include "speciesThermo"` + `defaultSpecie N2`.
- `Allrun` runs `chemkinToFoam chemkin/chem.inp chemkin/therm.dat chemkin/transportProperties constant/reactions constant/speciesThermo` before the solver; `constant/reactions` and `constant/speciesThermo` are generated, not hand-written.
- `system/fvSchemes` (only `ddtSchemes Euler`) and `system/fvSolution` (only `"Yi.*"`, `PBiCGStab`/`DILU`) are intentionally minimal for a 0-D reactor — not a broken case.

Adaptation examples:

- Fuel/oxidiser: `fractions` in `constant/initialConditions` → task mole fractions → check consistency with `fractionBasis` and that each fuel name exists in `constant/speciesThermo`.
- Initial state: `p 5.06625e+06`, `T 800` → task values → confirm `constantProperty pressure` still matches the intended reactor mode.
- Mechanism: swap `chemkin/chem.inp` etc. and re-run `chemkinToFoam`; every species in `fractions` must exist in the generated mechanism.

Run target: physical end time (`endTime 0.001` here); the deliverable is the ignition transient, not steady state.

### 115_simplifiedSiwek — Core (turbulent reacting + particles + radiation)

`reactingFoam`, RAS `kEpsilon`, `combustionModel PaSR`, P1 radiation, two Lagrangian clouds (coal, limestone). 2D closed stepped chamber (`symmetry` left, `walls` top/bottom/right, `frontAndBack` empty).

Key linked settings (verified):

- `constant/combustionProperties`: `combustionModel PaSR`, `PaSRCoeffs { Cmix 1.0; }`.
- `constant/chemistryProperties`: `odeCoeffs { solver seulex; }`, `EulerImplicitCoeffs { cTauChem 0.05; }`, `#include "reactions"`.
- `constant/fvModels`: `buoyancyForce`, `clouds` (`liblagrangianParcel.so`), `radiation` (`libradiationModels.so`). Removing a cloud or radiation means removing its `fvModels` entry and its `radiationProperties` references together.
- `constant/radiationProperties`: `radiationModel P1`, `absorptionEmissionModel binary` with a `cloud` component, `scatterModel cloud`; the `cloudNames` (`coalCloud`, `limestoneCloud`) must match the entries in `constant/clouds`.
- `constant/physicalProperties` adds `liquids { H2O; }` and `solids { C ...; ash; CaCO3; }`; the parcel submodels require them.
- The `0/` species fields are closed-domain: `internalField` carries the initial charge (`N2 0.77`, `O2 0.23`, others 0) and every wall patch is `zeroGradient`. `0/G` carries `MarshakRadiation` on the walls.
- Ignition is a `system/fvConstraints` entry `fixedTemperatureConstraint` selecting cellSet `ignitionCells` (a `sphereToCell` in `system/topoSetDict`), `timeStart 0.1`, `duration 0.4`, `temperature 2000`. `Allrun` order is `blockMesh` → `topoSet` → solver; the cell set does not exist until `topoSet` runs.
- `system/controlDict`: `adjustTimeStep yes`, `maxCo 1.0`, `maxDeltaT 1`, `endTime 0.5`.
- `0/p.orig` is a template; the live `0/p` is the active field. Do not treat `p.orig` as the boundary definition.

Adaptation examples:

- Ignition region: `system/topoSetDict` `centre`/`radius` → task ignition region → re-run `topoSet` and confirm `ignitionCells` is non-empty before solving.
- Wall temperature: `0/T` `walls` `fixedValue 400` → task value → check `top`/`bottom` stay `zeroGradient` unless the task changes them.
- Charge composition: `0/<specie>` `internalField` values → task mixture → verify mass fractions sum to 1 in the interior and that the wall BCs stay `zeroGradient`.

Run target: physical end time (`endTime 0.5` here).

## Checks

- **Field/mechanism consistency**: for a spatial flame, after changing any mechanism include (`reactions*`, `thermo.*`), confirm every species in the mechanism has a `0/<specie>` field (or is covered by `Ydefault`) and that `constant/physicalProperties` includes the matching thermo file. Missing species fields are the commonest failure after a mechanism swap. Do not reduce the species set to the count named in the task: keep the products (CO2/H2O in `103`) in the reaction and thermodynamic species list and preserve their initial and boundary conditions. If `#includeFunc Qdot` is configured, expect a `Qdot` field inside each written time directory rather than a `postProcessing/Qdot` data file.
- **Inlet mass fractions sum to 1**: check each spatial inlet using the explicit fields and any species covered by `Ydefault`. For 095 use `initialConditions` and its `fractionBasis`. A sum other than 1 gives non-physical density and temperature.
- **Initialization dependency**: for 105 confirm the hot `0/T` `internalField` is present; for 115 confirm `topoSet` created `ignitionCells` and that the `fixedTemperatureConstraint` is active during its intended interval; for 095 confirm `constant/initialConditions` is the sole state definition.
- **Boundary vs internal field**: distinguish `0/<field>` `internalField` (initial condition) from `boundaryField` patch values. Do not overwrite one when the task specifies the other.
- **Mesh-definition vs generated faces**: `blockMeshDict` patches are the definition; `topoSet` cellZones and `createBaffles`/`createPatch` patches (115 ignition cells, 116 baffles) exist only after those utilities run. Verify the utility ran before checking them.
- **Units and scaling**: `p` is absolute Pa `[1 -1 -2 0 0 0 0]`, `T` is K `[0 0 0 1 0 0 0]`, `G` is `[1 0 -3 0 0 0 0]`. Confirm task values match these dimensions before editing.
- **fvModels/radiation/cloud coupling**: if a cloud or radiation model is removed, remove its `fvModels` entry and its `radiationProperties` references together; a dangling cloud name fails at start-up.
- **Run target**: confirm whether the task wants a physical end time (105, 095, 115) or steady convergence (106 local time stepping). Do not impose steady-state residuals on a finite transient.
- Extra diagnosis is warranted when species sums are wrong, ignition fails to trigger (check the constraint time window and cell set), or the solver reports missing species/thermo entries after a mechanism change.
