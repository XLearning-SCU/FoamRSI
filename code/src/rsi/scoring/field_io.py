"""Strict physical-field checks for curated training tasks (legacy NMSE unchanged)."""

from pathlib import Path
import numpy as np

FAIL_SCORE = 9999.0


def perturb_for_negative_control(values):
    """Make a detectable error even when a field is below the norm floor."""
    values = np.asarray(values, dtype=float)
    amplitude = max(float(np.sqrt(np.mean(values * values))), 1e-12)
    return values + amplitude


def field_errors(reference, candidate, fields):
    errors = {}
    for field in fields:
        if field not in reference or field not in candidate:
            raise ValueError(f"Missing required field: {field}")
        a = np.asarray(reference[field], dtype=float)
        b = np.asarray(candidate[field], dtype=float)
        if a.shape != b.shape or not np.isfinite(a).all() or not np.isfinite(b).all():
            raise ValueError(f"Invalid shape or nonfinite values: {field}")
        denominator = max(float(np.sum(a * a)), a.size * 1e-24)
        error = float(np.sum((a - b) ** 2) / denominator)
        if not np.isfinite(denominator) or not np.isfinite(error):
            raise ValueError(f"Nonfinite error norm: {field}")
        errors[field] = error
    if not errors:
        raise ValueError("Empty scoring field profile")
    return errors


def read_solution(case, target_time, boundaries=False):
    import pyvista as pv

    marker = Path(case) / ".training_score.foam"
    marker.touch()
    reader = pv.OpenFOAMReader(marker)
    times = np.asarray(reader.time_values, dtype=float)
    if not len(times):
        raise ValueError("No solution times")
    nearest = times[np.argmin(abs(times - target_time))]
    if abs(nearest - target_time) > max(1e-9, abs(target_time) * 1e-8):
        raise ValueError("Required final time is missing")
    reader.set_active_time_value(float(nearest))
    reader.enable_all_cell_arrays()
    if boundaries:
        reader.enable_all_patch_arrays()
    blocks = reader.read()
    mesh = blocks[0]
    if mesh is None or mesh.n_cells == 0:
        raise ValueError("No internal mesh")
    if boundaries:
        if "boundary" not in blocks.keys():
            raise ValueError("Missing boundary mesh")
        return blocks["boundary"]
    return mesh


def solution_time(case, profile, candidate=False):
    folders = []
    for p in Path(case).iterdir():
        if not p.is_dir():
            continue
        try:
            folders.append((float(p.name), p))
        except ValueError:
            pass
    if not folders:
        raise ValueError("Missing result directories")
    value, path = (
        max(folders)
        if candidate and profile.get("steady")
        else min(folders, key=lambda t: abs(t[0] - profile["time"]))
    )
    if not (candidate and profile.get("steady")) and abs(value - profile["time"]) > max(
        1e-9, abs(profile["time"]) * 1e-8
    ):
        raise ValueError("Required final-time directory missing")
    for field in set(profile["fields"]) | set(profile.get("boundary_fields", {})):
        if not (path / field).is_file():
            raise ValueError("Missing final physical field file: " + field)
    return value


def compare_solutions(reference_case, candidate_case, profile):
    from scipy.spatial import cKDTree

    ref_time = solution_time(reference_case, profile)
    cand_time = solution_time(candidate_case, profile, candidate=True)
    ref = read_solution(reference_case, ref_time)
    cand = read_solution(candidate_case, cand_time)
    if ref.n_cells != cand.n_cells:
        raise ValueError("Prescribed mesh cell count differs")
    scale = max(float(np.linalg.norm(np.ptp(ref.points, axis=0))), 1.0)
    if not np.allclose(ref.bounds, cand.bounds, rtol=0, atol=scale * 1e-8):
        raise ValueError("Geometry bounds differ; automatic rescaling is disabled")
    distances, index = cKDTree(cand.cell_centers().points).query(ref.cell_centers().points)
    if np.max(distances) > scale * 1e-8 or len(set(index.tolist())) != ref.n_cells:
        raise ValueError("Prescribed cell locations differ")
    a = {f: ref.cell_data[f] for f in profile["fields"] if f in ref.cell_data}
    b = {f: cand.cell_data[f][index] for f in profile["fields"] if f in cand.cell_data}
    errors = field_errors(a, b, profile["fields"])
    if profile.get("boundary_fields"):
        if any(not patches for patches in profile["boundary_fields"].values()):
            raise ValueError("Empty required boundary patch list")
        ref_boundary = read_solution(reference_case, ref_time, boundaries=True)
        cand_boundary = read_solution(candidate_case, cand_time, boundaries=True)
        required_patches = sorted(
            {patch for patches in profile["boundary_fields"].values() for patch in patches}
        )
        if not required_patches:
            raise ValueError("Empty boundary scoring profile")
        for patch in required_patches:
            if patch not in ref_boundary.keys() or patch not in cand_boundary.keys():
                raise ValueError("Missing required boundary patch: " + patch)
            a_patch = ref_boundary[patch]
            b_patch = cand_boundary[patch]
            if a_patch is None or b_patch is None:
                raise ValueError("Missing boundary data: " + patch)
            if a_patch.n_cells == 0 or a_patch.n_cells != b_patch.n_cells:
                raise ValueError("Boundary face count differs: " + patch)
            distance, order = cKDTree(b_patch.cell_centers().points).query(
                a_patch.cell_centers().points
            )
            if np.max(distance) > scale * 1e-8 or len(set(order.tolist())) != a_patch.n_cells:
                raise ValueError("Boundary face locations differ: " + patch)
            fields = [f for f, patches in profile["boundary_fields"].items() if patch in patches]
            a = {f: a_patch.cell_data[f] for f in fields if f in a_patch.cell_data}
            b = {f: b_patch.cell_data[f][order] for f in fields if f in b_patch.cell_data}
            for field, error in field_errors(a, b, fields).items():
                errors["boundary/" + patch + "/" + field] = error
    # Every required physical field must pass; averaging must not hide a bad field.
    return {
        "score": max(errors.values()),
        "field_errors": errors,
        "fields": profile["fields"],
        "time": profile["time"],
    }


def calculate_training_nmse(reference_case, candidate_case, profile):
    try:
        return compare_solutions(reference_case, candidate_case, profile)["score"]
    except (ValueError, KeyError, IndexError) as exc:
        print("TRAINING_SCORE_REJECTED", str(exc))
        return FAIL_SCORE
