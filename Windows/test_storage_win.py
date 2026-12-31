"""Hermetic desktop versioning round-trip with bundled tools and no cloud accounts."""
import os
from pathlib import Path
import tempfile
import engine
import storage_win
import cloud_archive

def test_local():
    with tempfile.TemporaryDirectory(prefix="PDM 版本 ") as root:
        root = Path(root).resolve()
        docs = root / "工作文档"
        docs.mkdir()
        file = docs / "蓝图.txt"
        db = root / "data" / "memory.db"
        def call(op, **params):
            return storage_win.dispatch(db, dict(op=op, **params))
        state = call("state")
        assert not state["cloud"]["enabled"]
        assert not state["config"]["enabled"]
        assert state["backend"]=="restic", state["backend"]
        assert cloud_archive.detect_cloud_tools()["ready"]
        assert call("scan")["ok"] is False
        call("watch",enabled=True,authorized_dirs=[str(docs)])
        for text in ("first", "second revision"):
            file.write_text(text, encoding="utf-8")
            scanned = call("scan")
            assert scanned["captured_count"]==1, scanned["errors"]
        assert call("scan")["captured_count"]==0
        rows = call("list_file_versions",file_path=str(file))["versions"]
        assert len(rows)==2
        older = rows[1]["version_id"]
        assert "first" in call("preview_file_version",version_id=older)["preview"]
        diff = call("diff_file_versions", old_version_id=older, new_version_id=rows[0]["version_id"])
        assert "second revision" in diff["unified_diff"]
        output = call("restore_file_version",version_id=older,mode="copy")
        assert Path(output["restored_path"]).read_text()=="first"
        assert file.read_text()=="second revision"
        assert call("list_cloud_archives")["queued_count"]==0
        print("PASS desktop local versioning")

if __name__ == "__main__":
    test_local()
