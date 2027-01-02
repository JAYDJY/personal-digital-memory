"""使用标准库构建离线 JSONL 与 SQLite 演示库。"""

from __future__ import annotations

from contextlib import closing
import json
import os
import sqlite3
from bundled_tools import sqlite_connect as _sqlite_connect
import tempfile
from pathlib import Path

from collector import import_events, verify_all_events

DEMO_JSONL_FILENAME = "demo_events.jsonl"
DEMO_DB_FILENAME = "demo.db"

DEMO_RECORDS: tuple[dict[str, str], ...] = (
    {"source": "Codex", "id": "1", "text": "Brotato"},
    {"source": "Antigravity", "id": "1", "text": "Brotato"},
    {"source": "Codex", "id": "2", "text": "Slay the Spire"},
)


def _db_has_events_table(db_path: Path) -> bool:
    """检查目标 SQLite 文件是否已存在且包含 events 表。"""
    if not db_path.is_file() or db_path.stat().st_size == 0:
        return False
    try:
        with closing(_sqlite_connect(db_path)) as conn:
            row = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'events'"
            ).fetchone()
            return row is not None
    except sqlite3.DatabaseError:
        return False


def build_demo(
    directory: str | os.PathLike[str],
    db_path: str | os.PathLike[str] | None = None,
) -> Path:
    """在指定目录构建离线演示 JSONL 与 SQLite 数据库并返回 db 路径。

    幂等与保护规则：
    - 仅当演示 JSONL 文件不存在时写入固定三行虚构数据，避免覆盖已有手工修改。
    - 通过 collector.import_events 增量导入，重复执行不会重复导入，也不会覆盖数据库中已有的手工修改。
    - 可选传入自定义 db_path，支持任意文件名以及含空格、中文的可写数据目录。
    """
    base = Path(os.path.expanduser(os.fspath(directory)))
    base.mkdir(parents=True, exist_ok=True)

    jsonl_path = base / DEMO_JSONL_FILENAME
    target_db = (
        Path(os.path.expanduser(os.fspath(db_path)))
        if db_path is not None
        else (base / DEMO_DB_FILENAME)
    )
    target_db.parent.mkdir(parents=True, exist_ok=True)

    if not jsonl_path.exists():
        with jsonl_path.open("w", encoding="utf-8", newline="\n") as f:
            for record in DEMO_RECORDS:
                f.write(json.dumps(record, ensure_ascii=False) + "\n")

    import_events(jsonl_path, target_db)
    return target_db


def ensure_demo_db(db_path: str | os.PathLike[str]) -> Path:
    """确保本地库路径可用：仅在首次未初始化时于其所在可写目录初始化虚构演示库。

    - 若传入路径是已存在目录，则默认使用该目录下的 demo.db。
    - 若目标 SQLite 已包含 events 表，直接返回，不写入或覆盖 demo_events.jsonl。
    - 若目标库尚未初始化，则在其父目录生成（若不存在）demo_events.jsonl 并导入目标库。
    """
    raw_path = Path(os.path.expanduser(os.fspath(db_path)))
    if raw_path.is_dir():
        target_db = raw_path / DEMO_DB_FILENAME
    else:
        target_db = raw_path

    target_db.parent.mkdir(parents=True, exist_ok=True)

    if _db_has_events_table(target_db):
        return target_db

    return build_demo(target_db.parent, db_path=target_db)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp_dir:
        db_file = build_demo(tmp_dir)
        print("演示库路径:", db_file)
        for trace in verify_all_events(db_file):
            print("证据回溯:", trace.to_dict())
