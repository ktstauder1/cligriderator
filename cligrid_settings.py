"""Workspace view options and group metadata."""

import os

VIEW_DEFAULTS = {"monitor": False, "minimal": False, "dividers": False}


def pane_options(entry):
    result = {}
    for key in ("group", "cwd"):
        value = entry.get(key)
        if isinstance(value, str) and value.strip():
            result[key] = value.strip() if key == "group" else value
    return result


def launch_directory(entry, fallback):
    path = entry.get("cwd")
    return path if path and os.path.isabs(path) and os.path.isdir(path) else fallback
