"""Windows filesystem IDs can exceed the signed INTEGER binding range."""
import os
import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from types import SimpleNamespace
from contextlib import closing

import engine
import collector


def test_import():
    with TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        db = root / "data" / "memory.db"
        docs = root / "docs"
        docs.mkdir()
        file = docs / "项目.txt"
        file.write_text("蓝鲸计划 本周已完成记忆检索优化。", encoding="utf-8")
        original = os.stat
        class WideStat:
            st_dev = (1 << 63) + 12345
            st_ino = (1 << 119) + 17
            def __init__(self, value):
                self.value = value
            def __getattr__(self, name):
                return getattr(self.value, name)
        def stat(path, *args, **kwargs):
            value = original(path, *args, **kwargs)
            return WideStat(value) if str(path) == str(file) else value
        with patch.object(collector, "os", SimpleNamespace(**{**vars(os), "stat":stat})):
            assert engine.dispatch(db, dict(action="add", source="documents", path=str(docs)))["inserted"] == 1
            assert engine.dispatch(db, dict(action="sync"))["inserted"] == 0
        with closing(sqlite3.connect(db)) as con:
            saved = con.execute("SELECT dev,inode FROM file_cursors").fetchone()
            assert saved == tuple(map(collector.sqlite_file_id, (WideStat.st_dev, WideStat.st_ino)))
        assert len(engine.dispatch(db, dict(action="search", query="蓝鲸计划", days=0))["items"]) == 1
        print("PASS unsigned volume ID, 128-bit file ID and incremental sync")


if __name__ == "__main__":
    test_import()
