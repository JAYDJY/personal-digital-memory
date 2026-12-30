"""Fail packaging validation on non-system absolute dynamic dependencies."""
from pathlib import Path
import plistlib
import re
import subprocess
import sys

root = Path(sys.argv[1]).resolve()
with (root / "Contents/Info.plist").open("rb") as stream:
    declared = tuple(map(int, plistlib.load(stream)["LSMinimumSystemVersion"].split(".")))
count = 0
for path in root.rglob("*"):
    if path.is_symlink():
        assert path.resolve().is_relative_to(root) and path.exists(), ("external or broken symlink", path)
        continue
    if not path.is_file():
        continue
    kind = subprocess.check_output(["/usr/bin/file", "-b", str(path)], text=True)
    if "Mach-O" not in kind:
        continue
    load_commands = subprocess.check_output(["/usr/bin/otool", "-l", str(path)], text=True)
    for minimum in re.findall(r"\bminos ([0-9.]+)", load_commands):
        required = tuple(map(int, minimum.split(".")))
        assert required <= declared, ("minimum macOS exceeds app declaration", path, minimum)
    count += 1
    assert "arm64" in kind, (path, kind)
    subprocess.run(["/usr/bin/codesign", "--verify", "--strict", str(path)], check=True)
    output = subprocess.check_output(["/usr/bin/otool", "-L", str(path)], text=True)
    for line in output.splitlines()[1:]:
        dependency = line.strip().split(" (")[0]
        if dependency.startswith("/"):
            assert dependency.startswith(("/usr/lib/", "/System/Library/")), (path, dependency)
assert count > 3, count
print(f"PASS: {count} Mach-O files verified; no absolute external dylib dependencies; minimum macOS <= app declaration")
