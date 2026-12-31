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


def read_private(path):
    if os.name != "nt":
        return path.read_text(encoding="utf-8")
    import win32crypt
    return win32crypt.CryptUnprotectData(path.read_bytes(), None, None, None, 1)[1].decode("utf-8")


def save_windows_private(path, value):
    import tempfile
    import win32crypt
    data = win32crypt.CryptProtectData(value.encode("utf-8"), "PDM", None, None, None, 1)
    path.parent.mkdir(exist_ok=True, parents=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        f.write(data)
    try:
        Path(f.name).replace(path)
    finally:
        Path(f.name).unlink(missing_ok=True)


def run_tool(*args, **kwargs):
    import subprocess
    if os.name == "nt":
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS
        if kwargs.get("text"):
            kwargs.update(encoding="utf-8", errors="replace")
    return subprocess.run(*args, **kwargs)
