"""Read actual OpenFOAM fields without same-object backup-file collisions."""

import gzip
import re
import tempfile
from pathlib import Path
from rsi.scoring.field_io import read_solution as legacy_read_solution


def is_canonical_field(path):
    """Dictionary and mesh files are unaffected; field objects must match filenames."""
    if path.is_dir():
        return True
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rb") as handle:
        header = handle.read(4096).decode("latin1")
    kind = re.search(r"\bclass\s+([^;\s]+)\s*;", header)
    obj = re.search(r'\bobject\s+"?([^;\s"]+)"?\s*;', header)
    if not kind or not kind[1].endswith("Field") or not obj:
        return True
    name = path.name[:-3] if path.suffix == ".gz" else path.name
    return obj[1] == name


def read_solution(case, target_time, boundaries=False):
    case = Path(case).resolve()
    times = []
    for path in case.iterdir():
        if path.is_dir():
            try:
                times.append((float(path.name), path))
            except ValueError:
                pass
    if not times:
        raise ValueError("No solution times")
    value, target = min(times, key=lambda pair: abs(pair[0] - target_time))
    if abs(value - target_time) > max(1e-9, abs(target_time) * 1e-8):
        raise ValueError("Required final time is missing")
    selected = {target, case / "constant"}
    if (case / "0").is_dir():
        selected.add(case / "0")
    with tempfile.TemporaryDirectory(prefix="rsi33-fields-") as directory:
        clean = Path(directory)
        if (case / "system").is_dir():
            (clean / "system").symlink_to(case / "system", target_is_directory=True)
        for source in selected:
            if not source.is_dir():
                continue
            dest = clean / source.name
            dest.mkdir()
            for entry in source.iterdir():
                if is_canonical_field(entry):
                    (dest / entry.name).symlink_to(entry, target_is_directory=entry.is_dir())
        return legacy_read_solution(clean, target_time, boundaries=boundaries)
