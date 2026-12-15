"""Bounded evidence about inputs and fixture scope; no claim of semantic coverage."""

import re
from pathlib import Path


def foam_header(text):
    text = re.sub(r"/\*.*?\*/|//[^\n]*", "", text[:4096], flags=re.S)
    match = re.search(r"\bFoamFile\s*\{([^{}]*)\}", text, re.S)
    if not match:
        return {}
    result = {}
    for key in ("format", "class", "object"):
        value = re.search(r"\b" + key + r"\s+([^;]+);", match.group(1))
        if value:
            result[key] = value.group(1).strip().strip('"')
    return result


def case_field_headers(case, limit=12):
    """Read header bytes only, from time zero and the latest submitted numeric time."""
    case = Path(case).resolve()
    if not case.is_dir():
        return []
    times = []
    for folder in case.iterdir():
        if folder.is_dir() and not folder.is_symlink():
            try:
                value = float(folder.name)
            except ValueError:
                continue
            if value == value and abs(value) != float("inf"):
                times.append((value, folder))
    chosen = [min(times)[1], max(times)[1]] if times else []
    headers = []
    for folder in dict.fromkeys(chosen):
        count = 0
        for file in sorted(folder.iterdir()):
            if not file.is_file() or file.is_symlink():
                continue
            with file.open("rb") as stream:
                header = foam_header(stream.read(4096).decode("utf-8", errors="replace"))
            if header and header.get("class", "").startswith(("vol", "surface", "point")):
                headers.append({"file": str(file.relative_to(case)), **header})
                count += 1
                if count >= limit:
                    break
    return headers


def fixture_scope(tests):
    """Describe literal fixture headers and assertion keys, without inferring coverage."""
    result = []
    for index, test in enumerate(tests):
        headers = []
        for name, text in test.get("fixtures", {}).items():
            header = foam_header(text)
            if header:
                headers.append({"file": name, **header})
        expected = test.get("expected_json_subset", test.get("expected_json"))
        result.append(
            {
                "test": index + 1,
                "expected_returncode": test["expected_returncode"],
                "fixture_files": sorted(test.get("fixtures", {})),
                "foam_headers": headers,
                "asserted_top_level_keys": sorted(expected) if isinstance(expected, dict) else [],
                "assertion_kind": "expected_json_subset"
                if "expected_json_subset" in test
                else "expected_json"
                if "expected_json" in test
                else "stdout_contains",
                "note": "Declared input and assertion metadata only; not proof that each fixture file was read or that unsupported modes work.",
            }
        )
    return result
