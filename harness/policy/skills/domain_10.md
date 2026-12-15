# Mesh generation

## Applicability

This cluster covers **mesh-generation-only cases**: no solver, no `0/` fields, no transport or turbulence properties. `controlDict` either names a meshing utility (`application blockMesh;` in 240_sphere, 241_pipe, 242_sphere7, 243_sphere7ProjectedEdges, 247_flange) or has no `application` at all (235_jaggedBoundary, 236_square, 246_simpleShapes, 245_blob); `Allrun` runs only mesh utilities, and `fvSchemes`/`fvSolution` are empty, `default none;`, or hold only the `nn`/`D` solver entries foamyHexMesh needs internally.

Use this skill when the task asks for a **mesh**: a structured block mesh, a body-conforming mesh around/inside an STL surface, a quasi-2D or wedge extrusion, or a mesh-quality/refinement study. The deliverable is the final `polyMesh` selected by the script plus its `checkMesh` report, not a solved field. If the task asks for a flow, electrostatic or displacement solution, this cluster supplies only the mesh; solver, `0/` fields and properties must come from elsewhere — see *Unsupported subfamilies*.

Workflow and finishing criteria: `/policy/skills/general.md`.

### Unsupported subfamilies

- **237_flange** names `icoFoam` in `controlDict` but ships no `0/` fields and empty `fvSchemes`/`fvSolution`; its `Allrun` is `blockMesh` → `surfaceFeatures` → `snappyHexMesh -overwrite`. It is a snappyHexMesh mesh workflow, not a verified flow setup, and **no snappyHexMesh reference is included here** — if the task requires snappyHexMesh meshing, this family is unsupported and the case must be verified against its own files.
- **239_SnakeRiverCanyon** is a mesh-motion problem (`moveMesh`, `displacementSBRStress`, `surfaceDisplacement` on the bottom patch, `0/pointMotionU`). Different governing problem; needs its own reference.
- **126_chargedWire** is an electrostatics/charge-transport simulation (`electrostaticFoam`, `phi`, `rho`). Different physics; needs its own reference.
- **244_refineFieldDirs** refines a mesh with a compiled helper (`calcRadiusField`, built by `wmake` from `calcRadiusField/calcRadiusField.C` into `$FOAM_USER_APPBIN`) plus `topoSet`/`refineMesh` field-based refinement. The compiled utility is not available in a plain case copy, so this subfamily (field-driven refinement) is not covered here.

## Recommended cases

- `/cases/240_sphere` — Structured `blockMesh` with `arc` edges and `project` faces; single projected block.
- `/cases/246_simpleShapes` — `foamyHexMesh` conforming mesh inside closed STL surfaces, with `surfaceOrient`/`surfaceBooleanFeatures` and `collapseEdges` cleanup; for interior meshes in closed, correctly oriented STLs.
- `/cases/247_flange` — `foamyHexMesh` with named STL regions, per-region `patchInfo`, per-region refinement, and a distributed parallel path; use when the part has named regions or the mesh is too large for serial. Incompatibility: the STL is copied from `$FOAM_TUTORIALS/resources/geometry` at run time.
- `/cases/235_jaggedBoundary` — `foamyQuadMesh` + `extrude2DMesh` (`linearDirection`, `patchType empty`); use for 2D x-y outline geometries. Incompatibility: 2D only; the outline must be a closed planar STL.
- `/cases/236_square` — Same 2D chain with `extrudeModel wedge`/`patchType wedge`; use for axisymmetric wedge sectors. Incompatibility: requires a correct sector axis and angle.
- `/cases/245_blob` — `foamyHexMesh` with `featureMethod none` and uniform cell size; use for smooth/coarse surfaces where feature extraction is unnecessary. Incompatibility: its `snappyHexMeshDict` is not run and is not configured for meshing.
- `/cases/242_sphere7` — Seven-block `blockMesh` with projected outer faces and edges; use only when the task needs a multi-block structured layout. Incompatibility: still a single `walls` patch; no internal surface.
- `/cases/243_sphere7ProjectedEdges` — Seven-block filled sphere with a central block and six surrounding blocks. The inner `searchableSphere` locates shared vertices and edges. Only the outer sphere is a wall; a hollow shell requires a different block layout and an inner boundary.
- `/cases/241_pipe` — Multi-block `blockMesh` with `projectCurve`, `searchableExtrudedCircle` and named `inlet`/`outlet`/`side`/`walls` patches; use when the task needs an internal curved tube inside a block-structured domain. Incompatibility: the tube path depends on the supplied `constant/geometry/curve2.vtk`.

### `235_jaggedBoundary` — quasi-2D quad mesh from a 2D STL (Variant)

Use when the task is 2D in the x-y plane and the geometry is a closed 2D outline. Chain: `surfaceFeatures` → `foamyQuadMesh -overwrite` → `extrude2DMesh -overwrite MeshedSurface` → `checkMesh -allGeometry -allTopology -constant -noZero`. `foamyQuadMeshDict` needs `surfaceConformation.insidePoint` inside the outline and `motionControl.minCellSize`; its `geometryToConformTo` uses `featureMethod extendedFeatureEdgeMesh` pointing at the `*.extendedFeatureEdgeMesh` that `surfaceFeaturesDict` must generate from the same STL.

`extrude2DMeshDict` sets `extrudeModel linearDirection`, `patchType empty`, `nLayers 1`, `linearDirectionCoeffs { direction (0 0 1); thickness ...; }`. The `empty` front/back patches are what make the result 2D — do not replace them with `wall`.

### `236_square` — wedge extrusion (Variant)

Same chain as 235 (here `extrude2DMesh -overwrite polyMesh2D`), but `extrude2DMeshDict` uses `extrudeModel wedge`, `patchType wedge`, `sectorCoeffs { axisPt; axis; angle; }`; its `foamyQuadMeshDict` also carries a `searchableBox` `refinementBox` in `geometry` plus a `shapeControlFunctions` entry for it. Use only when the task asks for an axisymmetric/wedge sector; the axis and angle must match the intended sector, and the geometry must be positioned so the sector axis passes through the correct point.

### `245_blob` — foamyHexMesh without feature extraction on a coarse surface (Variant)

Differs from 246/247 in that `geometryToConformTo.blob` uses `featureMethod none`, `shapeControlFunctions.blob` uses `cellSizeFunction uniform` with `mode bothSides`, and `initialPoints.autoDensityCoeffs.minLevels 0`. Use when the STL is smooth/coarse and feature extraction is unnecessary or unstable. Its `snappyHexMeshDict` has `castellatedMesh false; snap false;` and an empty `refinementSurfaces` block, so it is not a working snappyHexMesh reference.

## Case setup

### `240_sphere` — structured blockMesh with projected geometry (Core)

Single `hex` block, 12 `arc` edges, six `project` faces onto a `searchableSphere`, one `wall` patch, `scale 1`. This is the minimal, most robust pattern and the right start for any block-structured domain: change `vertices`/`blocks`/`simpleGrading`, keep `arc`+`project` only if the surface is curved. `Allrun` runs `blockMesh` alone. For a **multi-block** layout, `242_sphere7` (core cube + six shell blocks) and `243_sphere7ProjectedEdges` (projects the central block’s vertices and edges onto a second `searchableSphere`) show the same pattern extended; `241_pipe` shows named vertices, `projectCurve`, `searchableExtrudedCircle` and multiple patches. Read one of them only when the task needs more than one block.

### `246_simpleShapes` — conforming unstructured mesh from STL (Core)

`Allrun` order is the recipe: `surfaceOrient` (per surface, `-inside` point) → `surfaceBooleanFeatures` (intersection features) → `foamyHexMesh` → `collapseEdges -collapseFaceSet indirectPatchFaces` → `collapseEdges -collapseFaces`. `foamyHexMeshDict` declares geometry in `geometry` (STL `triSurfaceMesh` entries plus a `searchableBox` `domain` with `mode outside`), builds the mesh **inside** the surfaces from `surfaceConformation.insidePoint`, and takes per-surface `patchInfo` (`type wall; inGroups (...)`) from `geometryToConformTo`; `additionalFeatures` picks up the `*_intersection.extendedFeatureEdgeMesh` written by `surfaceBooleanFeatures`.

`meshQualityControls` includes `meshQualityDict`. Use when the domain is the interior of one or more closed STL surfaces. `system/fvSchemes` here is a leftover stress-analysis dictionary (not read by the mesh utilities) — do not copy it as a solver setup.

### `247_flange` — conforming mesh with named STL regions and parallel path (Core)

Serial `Allrun` copies the flange STL, runs `foamyHexMesh`, then uses `collapseEdges -latestTime` on faces followed by the `indirectPatchFaces` set. It runs `checkMesh -latestTime` on the result. The named regions are configured as follows: (a) `geometry` is factored into `system/meshDict.geometry`, where each STL region is renamed (`patch1..patch4` → `wall`, `plate`, `rings`, `outlet`); (b) `surfaceConformation.geometryToConformTo.flange.regions` assigns a different `patchInfo` per region, so `outlet` becomes `type patch` while the rest are `wall` in `groupFlange`/`groupWalls`; (c) `motionControl.shapeControlFunctions.flange.regions.patch3` carries per-region refinement.

`Allrun-parallel` is the distributed path: `blockMesh -region backgroundMeshDecomposition` → `decomposePar -region ...` → `runParallel foamyHexMesh` → `runParallel collapseEdges` → `runParallel checkMesh` → `reconstructParMesh -latestTime`. `controlDict` there has `libs ("libdistributed.so")` and `decomposeParDict` uses `method hierarchical` with `n (2 2 2)`; the `backgroundMeshDecomposition` region needs its own `blockMeshDict`, `fvSchemes` and `fvSolution` (the latter solves `nn` with `PCG`/`DIC`).

The STL is copied at run time from `$FOAM_TUTORIALS/resources/geometry/flange.stl.gz` (this case ships only `constant/geometry/README`); if that resource is absent, supply the surface in `constant/geometry` instead.

### Adapting the case

Keep the mesh utility chain, `controlDict` application, and `meshQualityDict` thresholds of the chosen reference. Change geometry and sizing only.

Reference-specific examples (not a universal mutation map):

- `240_sphere` `blockMeshDict` `vertices`/`blocks`/`simpleGrading` → overwrite with the task's block layout → re-run `blockMesh` and confirm the reported cell count and bounding box match the requested domain.
- `240_sphere` `geometry.sphere` `type searchableSphere` + `faces { project ... sphere }` → replace with the task's surface type and projection faces, or drop `arc`/`project` entirely for a plain box → `checkMesh` should show no `unused`/degenerate faces and the patch list should match the intended boundary.
- `246_simpleShapes` `foamyHexMeshDict` `surfaceConformation.insidePoint` → move to a point genuinely inside the task's closed surface → if the run produces an empty or inverted mesh, this point is the first suspect.
- `246_simpleShapes` / `247_flange` `geometryToConformTo.<surface>.patchInfo` (`type`, `inGroups`) and `247_flange` `regions { patchN { patchInfo ... } }` → set the patch types the task requires (e.g. an outlet as `patch`, walls as `wall`) → after meshing, read the final mesh instance’s `polyMesh/boundary` and confirm every expected patch exists with the right type.
- `247_flange` `motionControl.defaultCellSize` and `shapeControlFunctions.*.surfaceCellSizeFunction`/`cellSizeFunction` → set the task's target cell size → compare the `checkMesh` cell count and reported average/min cell volume against the requested resolution.
- `235_jaggedBoundary` `extrude2DMeshDict` `linearDirectionCoeffs.thickness` (or `236_square` `sectorCoeffs.angle`) → set the task's extrusion → confirm the mesh is one cell thick with `empty` front/back patches (2D) or the requested wedge angle.
- `247_flange` `Allrun-parallel` `decomposeParDict.numberOfSubdomains`/`method` and `backgroundMeshDecomposition/blockMeshDict` bounds → adjust to the available cores and the task geometry → the background mesh must enclose the surface; a `foamyHexMesh` that finds no cells usually means it does not.

Non-negotiable distinctions: switching between the three families (blockMesh projection, quad+extrude, foamyHexMesh) is a **topology change**, not a parameter tweak — pick the reference that matches the task's dimensionality and surface type. A 3D STL task cannot be served by the 2D quad+extrude chain without deciding the extrusion direction and thickness. Changing `patchType empty` to `wall` (or vice versa) changes the problem's dimensionality and must be justified by the task.

### Run targets

There is no physical end time. `controlDict` `endTime`/`deltaT` are mesh-utility controls rather than physical simulation targets (e.g. `endTime 10` in 240_sphere, `100` in 235_jaggedBoundary/247_flange, `80` in 245_blob/246_simpleShapes). The run target is: the mesh utility completes without error, `checkMesh` reports `Mesh OK`, and the mesh matches the requested geometry/resolution. Read the output location from the script. The 2D extrusion cases use `-overwrite`; 245–247 clean up the latest time mesh.

## Checks

- **Utility exit and log**: the `Allrun` chain must finish; read the log of the failing utility first. `foamyHexMesh`/`foamyQuadMesh` failing early usually means `insidePoint` is outside the surface or the STL is not closed/oriented — run `surfaceCheck`/`surfaceOrient` before changing any sizing parameter.
- **Mesh validity**: `checkMesh -allGeometry -allTopology` (use `-constant -noZero` for the 2D extrusion cases, and `-latestTime` to check the final foamyHexMesh cleanup). Confirm `Mesh OK` and that `maxNonOrtho`/`maxInternalSkewness` are within the case's own `meshQualityDict` — thresholds differ between references (`maxNonOrtho 65` in 246_simpleShapes and 245_blob, `45` in 247_flange), so read the chosen case rather than assuming a cluster-wide value.
- **Patch inventory and types**: compare the checked mesh instance’s `polyMesh/boundary` against the task's required boundary topology. Missing patches mean the STL regions were not renamed or `patchInfo` was not attached to the right region (`247_flange` `meshDict.geometry` + `regions`).
- **Dimensionality**: for 2D cases, front/back must be `empty` and the mesh one cell thick in the extrusion direction; for wedge cases, `wedge` with the requested angle. Verify in `boundary`, not from the caption.
- **Geometry match**: bounding box and cell count from `checkMesh` versus the requested domain size and target cell size. Units come from `blockMeshDict` `scale`/`convertToMeters` (240_sphere uses `scale 1`) — check scaling before concluding the mesh is wrong.
- **Initial state after initialization**: these cases deliver a mesh and require no physical field initialization. Do not invent fields or a solver to make a mesh case look like a simulation. If the task does require fields, that is a different subfamily (see *Unsupported subfamilies*).
- **Extra diagnosis needed when**: the STL is missing (247_flange copies it from `$FOAM_TUTORIALS/resources/geometry`; 245_blob's `blob.stl` is not shipped), the surface is not watertight or is inconsistently oriented, `insidePoint` is ambiguous for a non-convex surface, or the requested cell size is far below/above the STL feature size.
- **Parallel runs**: after `runParallel foamyHexMesh` + `reconstructParMesh -latestTime`, re-run `checkMesh -latestTime` on the reconstructed mesh; the background decomposition region must enclose the geometry and have its own `blockMeshDict`/`fvSchemes`/`fvSolution`.

If the solve-time CLI `python -m rsi.case_cli` is available, `inspect`/`fields` can confirm what the staged case actually contains before you assume a solver or field exists; `validate` is useful after meshing. Do not run these during skill generation.
