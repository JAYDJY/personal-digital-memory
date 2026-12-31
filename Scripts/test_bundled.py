"""Runs against packaged modules; no host Python or tool paths allowed."""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

app = Path(sys.argv[1]).resolve()
resources = app / "Contents/Resources"
backend = resources / "backend"
sys.path.insert(0, str(backend))
import cloud_archive
import version_store
from bundled_tools import resolve_tool

assert Path(sys.executable).resolve().is_relative_to(resources)
assert os.environ["PATH"] == "/usr/bin:/bin"
assert os.environ["PDM_FORCE_BUNDLED"] == "1"
# With no injected bin directory, relative backend/../bin must work.
tools = cloud_archive.detect_cloud_tools()
assert tools["ready"], tools
for name in ("restic", "rclone"):
    assert Path(tools[name + "_bin"]).resolve() == (resources / "bin" / name).resolve()
assert version_store.detect_restic_backend()["restic_bin"] == tools["restic_bin"]
assert resolve_tool("rclone", "/nonexistent/host/rclone") == tools["rclone_bin"]
# A hostile inherited override cannot bypass forced mode.
os.environ["PDM_RESTIC_BIN"] = "/nonexistent/host/restic"
assert cloud_archive.detect_cloud_tools()["restic_bin"] == tools["restic_bin"]
del os.environ["PDM_RESTIC_BIN"]
with tempfile.TemporaryDirectory() as temp:
    db = Path(temp) / "demo.db"
    result = subprocess.run([sys.executable, "-B", str(backend / "bridge.py"),
        "--db", str(db), "--query", "土豆兄弟"], capture_output=True, text=True, check=True)
    data = json.loads(result.stdout)
    assert data["status"] == "ASK" and len(data["ids"]) == 2, data
    result = subprocess.run([sys.executable, "-B", str(backend / "mcp_server.py"), "--help"],
                            capture_output=True, text=True, check=True)
import bridge
mcp = bridge._build_mcp_client_config("/fictional/demo.db")["mcpServers"]["personal-digital-memory"]
expected_py = str(resources / "runtime/python/bin/python3")
assert mcp["command"] == expected_py and os.access(mcp["command"], os.X_OK), mcp["command"]
assert mcp["args"][0] == "-B"
# Reuse the existing real lifecycle assertions with packaged implementation.
test_file = Path(__file__).resolve().parent.parent / "Backend/test_m5_cloud_archive.py"
spec = importlib.util.spec_from_file_location("bundled_lifecycle", test_file)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
module.BRIDGE_SCRIPT = backend / "bridge.py"
suite = unittest.TestSuite([module.TestM5CloudArchive("test_real_restic_rclone_full_cold_tier_lifecycle")])
assert unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful()
for component in ("test", "idlelib", "tkinter", "turtledemo", "ensurepip"):
    assert not (resources / "runtime/python/lib/python3.12" / component).exists()
assert not list(resources.rglob("__pycache__"))
print("PASS: bundled runtime, relative tools, forced resolution, search, MCP, snapshot/archive/restore")

# Load the synthetic fixture while keeping application imports bound to the extracted package.
sys.path.append(str(Path(__file__).resolve().parents[1] / "Backend"))
import test_m831
assert Path(test_m831.source_plugins._find_zstd_binary()).resolve() == resources / "bin/zstd"
assert Path(test_m831.collector.__file__).resolve().parent == backend
checks = unittest.defaultTestLoader.loadTestsFromModule(test_m831)
result = unittest.TextTestRunner(verbosity=2).run(checks)
assert result.wasSuccessful() and not result.skipped
