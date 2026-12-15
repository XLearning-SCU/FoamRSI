"""Validate the assigned edit scope for compatible staged drafts."""


def validate_edit(value, selected):
    """The editor returns changed paths, never revisits selection or writes decisions."""
    changes = value.get("changes", [])
    if len(changes) != 1 or changes[0].get("id") != selected["id"]:
        raise ValueError("Edit only the assigned change")
    c = changes[0]
    if sorted(c.get("delete_files", [])) != sorted(selected.get("delete_files", [])) or sorted(
        c.get("workspace_files", [])
    ) != sorted(selected["workspace_files"]):
        raise ValueError("Edited paths must match the selected scope")
    return value
