from __future__ import annotations

from pathlib import Path

import numpy as np


def calculate_nmse(reference_case: Path, candidate_case: Path) -> float:
    """Compute the FoamBench field NMSE using the official U/p/rho/T convention."""
    import pyvista as pv

    reference_marker = reference_case / ".foam_harness_reference.foam"
    candidate_marker = candidate_case / ".foam_harness_candidate.foam"
    reference_marker.touch()
    candidate_marker.touch()
    reference_reader = pv.OpenFOAMReader(reference_marker)
    candidate_reader = pv.OpenFOAMReader(candidate_marker)
    reference_time = reference_reader.time_values[-1]
    reference_reader.set_active_time_value(reference_time)
    candidate_reader.set_active_time_value(
        min(candidate_reader.time_values, key=lambda value: abs(value - reference_time))
    )
    reference = reference_reader.read()
    candidate = candidate_reader.read()
    reference_mesh = reference[0]
    candidate_mesh = candidate[0].copy()

    reference_bounds = np.asarray(reference_mesh.bounds).reshape(3, 2)
    candidate_bounds = np.asarray(candidate_mesh.bounds).reshape(3, 2)
    if not np.allclose(reference_bounds, candidate_bounds, atol=1e-6):
        reference_size = reference_bounds[:, 1] - reference_bounds[:, 0]
        candidate_size = candidate_bounds[:, 1] - candidate_bounds[:, 0]
        scale = np.divide(
            reference_size,
            candidate_size,
            out=np.ones_like(reference_size),
            where=candidate_size != 0,
        )
        candidate_mesh.points = (
            candidate_mesh.points - candidate_bounds[:, 0]
        ) * scale + reference_bounds[:, 0]

    scores = []
    for field in ("U", "p", "rho", "T"):
        if field not in reference_mesh.cell_data or field not in candidate_mesh.cell_data:
            continue
        if reference_mesh.n_cells == candidate_mesh.n_cells:
            candidate_data = candidate_mesh.cell_data[field]
        else:
            projected = reference_mesh.copy()
            projected.cell_data.clear()
            projected.point_data.clear()
            projected = projected.interpolate(
                candidate_mesh, sharpness=0.1, n_points=50
            ).point_data_to_cell_data()
            if field not in projected.cell_data:
                scores.append(9999.0)
                continue
            candidate_data = projected.cell_data[field]
        reference_data = reference_mesh.cell_data[field]
        denominator = np.sum(reference_data**2)
        scores.append(
            float(np.sum((reference_data - candidate_data) ** 2) / denominator)
            if denominator
            else 9999.0
        )
    return float(np.mean(scores)) if scores else 9999.0
