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
        assert not call("progress")["paused"]
        assert call("pause",paused=True)["paused"]
        assert call("upload")["paused"]
        assert not call("pause",paused=False)["paused"]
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
        target=root / "恢复"
        target.mkdir()
        copy=call("restore_file_version",version_id=older,destination=str(target))
        assert Path(copy["restored_path"]).read_text()=="first"
        try:
            call("restore_file_version",version_id=older,destination=str(target))
        except ValueError:
            pass
        else:
            raise AssertionError("Duplicate must not overwrite")
        assert call("search_tiered_versions",query="蓝图",current=True)["items"]
        assert not call("search_tiered_versions",query="蓝图",current=True,cloud=True)["items"]
        assert call("list_cloud_archives")["queued_count"]==0
        if os.name == "nt":
            import threading
            import time
            stop = threading.Event()
            thread = threading.Thread(target=storage_win.run, args=(db, stop), daemon=True)
            thread.start()
            try:
                time.sleep(7)
                file.write_text("background notify test", encoding="utf-8")
                for attempt in range(25):
                    time.sleep(1)
                    if len(call("list_file_versions",file_path=str(file))["versions"]) == 3:
                        break
                else:
                    raise AssertionError("No automatic snapshot within 25 seconds")
                call("watch",enabled=False)
                file.write_text("disabled", encoding="utf-8")
                time.sleep(5)
                assert len(call("list_file_versions",file_path=str(file))["versions"]) == 3
                print("PASS Windows notification, subsequent write and disable")
            finally:
                stop.set()
                thread.join(timeout=10)
                assert not thread.is_alive()
        print("PASS desktop local versioning")

if __name__ == "__main__":
    test_local()


def test_preview():
    import io
    from unittest.mock import patch
    from pypdf import PdfWriter
    output = io.BytesIO()
    pdf = PdfWriter()
    pdf.add_blank_page(width=100, height=100)
    pdf.add_blank_page(width=300, height=200)
    pdf.write(output)
    with patch.object(storage_win.bridge, "_resolve_version_bytes_from_db",
                      return_value=(output.getvalue(), "page.pdf", None)):
        rendered = storage_win._preview(Path("unused"), "sample", 1)
        assert rendered.get("pages") == 2 and rendered["page"] == 1, rendered.get("warning")
        assert rendered["image"].startswith("data:image/png;base64,iVBOR")
    print("PASS paginated PDF preview")


if __name__ == "__main__":
    test_preview()
