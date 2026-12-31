"""Shared bundled tool resolution; forced mode never uses host tools."""
import os
from pathlib import Path
import shutil

def tool_candidates(name):
    if os.name == "nt" and not name.lower().endswith(".exe"):
        name += ".exe"
    paths = []
    if os.environ.get("PDM_BUNDLED_BIN_DIR"):
        paths.append(str(Path(os.environ["PDM_BUNDLED_BIN_DIR"]) / name))
    paths.append(str(Path(__file__).resolve().parent.parent / "bin" / name))
    if os.environ.get("PDM_FORCE_BUNDLED") != "1":
        if os.name != "nt":
            paths.append(str(Path.home() / "Desktop/毕设/备份实验/bin" / name))
        found = shutil.which(name)
        if found:
            paths.append(found)
    return paths

def resolve_tool(name, fallback=None):
    for path in tool_candidates(name):
        if Path(path).is_file() and os.access(path, os.X_OK):
            return path
    if fallback and os.environ.get("PDM_FORCE_BUNDLED") != "1":
        return fallback
    raise FileNotFoundError("Missing bundled tool: " + name)
