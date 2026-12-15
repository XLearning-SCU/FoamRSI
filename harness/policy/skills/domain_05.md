# Cavities, channels and rheology

## Staged tutorial inputs

### Cavity
In 0/U set movingWall/value from the lid speed and retain noSlip on fixedWalls. Check the exponent and dimensions of constant/physicalProperties nu against the prompt. Keep the staged PISO and RAS configuration during a constant-viscosity sweep. Multiply vertex extent by the mesh scale once. For writes specified in steps use writeControl timeStep with the stated step count.

### Cylinder
Read the named inlet and outlet from the working mesh. Apply the requested inlet velocity and outlet pressure law and check the wall and cylinder conditions. Read base nu in constant/physicalProperties and laminar/{viscosityModel,nuInf,m,n} in constant/momentumTransport. When removing the last fixed pressure, honor any prescribed gauge. Otherwise derive pRefCell from a face owner on the former fixed-pressure outlet and carry its datum to the active algorithm. For a free initial U and one planar zeroGradient U outlet, derive the normal startup speed from total inlet flux divided by measured outlet area. Check the outlet p type and any mesh-derived anchor before solving. Keep the requested outlet law on retries.

## Applicability

Use this skill for transient incompressible single-phase flow in a closed cavity or an open/periodic channel: lid- or wall-driven recirculation, inlet-to-outlet duct flow, flow past a body, and shear-dependent or viscoelastic rheology. All references are quasi-2D (one cell thick with `empty` front/back) and use the `pimpleFoam`/`icoFoam`/`pisoFoam` family with `constant/physicalProperties` (and, where a non-constant model is active, `constant/momentumTransport`). Follow `/policy/skills/general.md` for the shared workflow; this skill only covers domain-specific choices.

Not covered here, and not to be forced onto these references: compressible or heat-transfer flow (`rhoPimpleFoam`, `rhoCentralFoam`), solid mechanics (`solidDisplacementFoam`, `solidEquilibriumDisplacementFoam`), molecular dynamics (`mdFoam`, `mdEquilibrationFoam`), and boundary-layer solvers (`boundaryFoam`). The cluster contains all of these but no incompressible reference for them; select a reference from another family instead.

## Recommended cases

- `/cases/033_cavityGrade` — Laminar lid-driven cavity, `icoFoam`, constant `nu`; use for graded-mesh restart/`mapFields` workflows. Select 031 for a fresh laminar cavity starting at zero. Incompatible with non-Newtonian, viscoelastic, or open inlet/outlet tasks.
- `/cases/040_offsetCylinder` — `pimpleFoam` with `CrossPowerLaw` generalised-Newtonian viscosity and an immersed cylinder in an inlet/outlet channel. Use for shear-dependent flow past a body.
- `/cases/042_planarPoiseuille` — Maxwell viscoelastic channel with `sigma`, cyclic streamwise patches and a body-force drive. Use for periodic viscoelastic flow.
- `/cases/029_cavityCoupledU` — Turbulent (`kEpsilon`) cavity with a coupled `U` solver; use only when the task requires turbulence or a coupled velocity solve.
- `/cases/041_planarCouette` — Maxwell viscoelastic channel driven by a moving wall; use when the viscoelastic flow is wall-driven rather than body-force driven.
- `/cases/028_cavity` — Conventional pisoFoam/PISO cavity with RAS kEpsilon and a single-block mesh; use when the existing/requested setup is neither laminar icoFoam nor coupled-U.

### Core configurations

- **`/cases/033_cavityGrade`** — laminar lid-driven cavity, `icoFoam`, `nu` in `constant/physicalProperties`. Use for laminar closed-domain, wall-driven problems with this mesh and restart setup. It uses four graded blocks and `startTime 0.5`, `endTime 0.7` (a restart window), and the supplied case contains only `0/`. For a tutorial restart, run the compatible `031_cavity` to 0.5, map its `U` and `p` onto the graded mesh and verify the 0.5 fields before starting 033. For a laminar cavity starting from rest at zero, use 031 directly.
- **`/cases/040_offsetCylinder`** — `pimpleFoam`, laminar `generalisedNewtonian` with `CrossPowerLaw`, inlet/outlet channel with an immersed cylinder. Use for a non-Newtonian (shear-dependent) viscosity, a body inside the flow, or a PIMPLE inlet/outlet configuration instead of a closed cavity.
- **`/cases/042_planarPoiseuille`** — `pimpleFoam`, laminar `Maxwell` viscoelastic model, `sigma` stress field, cyclic streamwise patches, `symmetryPlane` centreline, and a body-force drive via `constant/fvModels`. Use for viscoelastic rheology, a periodic channel slice, or a momentum source instead of a moving wall.

### Variants

- **`/cases/029_cavityCoupledU`** — same 20x20 cavity as `033` but `pisoFoam` with RAS `kEpsilon` and a coupled-velocity linear solver (`U { type coupled; solver PBiCCCG; }` in `system/fvSolution`). Use only when the task explicitly asks for turbulent cavity flow or a coupled `U` solve. Its `0/` set is `U`, `p`, `k`, `epsilon`, `nut` (plus an unused `nuTilda`); there is no `0/omega`.
- **`/cases/041_planarCouette`** — Maxwell viscoelastic channel driven by a moving wall with cyclic side patches. Use when the viscoelastic flow is wall-driven rather than body-force driven; otherwise `042` is preferred because it carries the analytical validation.

For a conventional PISO/RAS cavity starting at zero, use `/cases/028_cavity` with its ordinary velocity solver, turbulence fields and pressure reference. See the Cavity card for input changes.

## Case setup

Start from the closest core reference and change only what the task requires. Preserve the mesh, solver, schemes and unrequested settings unless a defect forces a change.

**Geometry and scale.** `convertToMeters` in `system/blockMeshDict` scales all vertices; the cavity references use `0.1`, `042` uses `0.1`, `040` uses `1`. The task's physical size is the product of the vertex extent and `convertToMeters`, so compute that product before editing either factor. `028_cavity` already has unit-normalized vertices and a `0.1` vertex depth with `convertToMeters 0.1`, giving `0.1 x 0.1 x 0.01` m — exactly a "1 x 1 x 0.1 scaled down by 0.1" cavity, so neither factor changes; editing both would shrink the domain by another 10x.

Edit one factor only when the product differs from the requested size, re-run `blockMesh`, and confirm the realized size and cell count from the reported `boundingBox` and the mesh cell count (`checkMesh`). Do not rebuild the mesh topology by default.

**Viscosity and rheology.** In `040`, `constant/physicalProperties` supplies the base kinematic viscosity (`viscosityModel constant; nu 0.01;`). The laminar `generalisedNewtonian` model in `constant/momentumTransport` uses `CrossPowerLaw` to compute the effective viscosity from the strain rate, that base viscosity and the coefficients `nuInf`, `m` and `n`. Check both dictionaries. The selector in `laminar/viscosityModel` is `CrossPowerLaw`.

**Boundary conditions.** Patch names come from `system/blockMeshDict`; the field files must use the same names. A moving lid is `fixedValue` on the lid patch in `0/U` (e.g. `movingWall { type fixedValue; value uniform (1 0 0); }`) with `zeroGradient` pressure on all walls; a stationary wall is `noSlip`. In `040`, the inlet patch is named `left` (fixed velocity, zero pressure gradient) and the outlet is `right` (fixed pressure, zero velocity gradient). The no-slip patches are `up`, `down` and `cylinder`. Use the actual patch names when applying a task-specific change. Changing a wall velocity is a compatible edit; turning a closed cavity into an open channel is a topology change and needs a different reference.

**Viscoelastic fields.** `042`/`041` solve an extra `sigma` field (`volSymmTensorField`, written with object name `R` in `042`) alongside `U` and `p`. If you switch a task to Maxwell rheology, copy all three initial fields and keep the `div(phi,sigma)`/`div(sigma)` entries in `system/fvSchemes`; dropping `sigma` breaks the solver.

**Drive mechanism.** `042` drives the flow with `constant/fvModels` (`semiImplicitSource`, `volumeMode specific`, `U { explicit (5 0 0); }`). Do not zero this source if the task only says "pressure-gradient-driven" — it *is* the pressure-gradient term. If a task instead prescribes a moving wall, use `041`.

**Run target.** `033` is a finite transient window (`startTime 0.5`, `endTime 0.7`, `deltaT 0.0025`); `040` runs to a physical `endTime 2`; `042` runs to `endTime 25` for the analytical comparison. Treat these as physical end times, not steady-state convergence requirements, unless the task asks for a steady result. When changing `deltaT` or `endTime`, keep the Courant number reasonable for the reference's mesh. Note that `042`'s `Allrun` also builds and runs the `validation/WatersKing` sub-case; that is the reference's own verification, not part of the requested solver run.

## Checks

- Confirm the solver named in `system/controlDict` matches the physics: `icoFoam`/`pisoFoam` for laminar or RAS incompressible, `pimpleFoam` for the generalised-Newtonian and viscoelastic references. `python -m rsi.case_cli inspect` reports the application and the headers of the initial fields present. Determine the required fields from the active solver and model.
- Verify every patch in the field files exists in the mesh: run `blockMesh` (or `checkMesh`) and compare the patch list against `0/U`, `0/p` (and `0/sigma` for viscoelastic cases). A patch-name mismatch is the most common failure after editing `blockMeshDict`.
- Check units and scaling: `convertToMeters` multiplies the vertex coordinates, so a task value in metres must be reflected either in the vertices or in that factor; confirm the resulting domain size before trusting any velocity or viscosity value.
- Check initial and boundary conditions explicitly: `internalField` is the initial state (usually `uniform (0 0 0)` for `U`), while `boundaryField` entries are the driving conditions. Do not confuse a wall value with the internal field.
- For turbulent references (`028`/`029`), confirm `0/k`, `0/epsilon`, `0/nut` exist with wall functions and that `constant/momentumTransport` selects `kEpsilon`. For viscoelastic references, confirm `0/sigma` exists and `fvSchemes` has the `sigma` divergence terms.
- For an all-Neumann PIMPLE case follow the Cylinder card. If `adjustPhi` still fails, inspect the adjustable outlet flux, pressure and velocity patch types, and any prescribed initial velocity before another solve.
- If the run diverges or stalls, diagnose the earliest concrete log error before choosing a repair. Adjust time stepping or linear-solver settings only when the evidence supports that cause; neither is a universal fix for incompatible boundaries.
- Finish after the requested result and these checks; do not add mesh refinement, parameter scans or statistical averaging unless the task asks for them or a specific problem requires them.
