"""增量采集多源只读数据并支持断点去重与原始证据回溯的标准库实现。"""

from __future__ import annotations

from contextlib import closing, contextmanager
from functools import lru_cache
import stat as statmod
import source_plugins
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import hashlib
import json
import os
import sqlite3
from bundled_tools import sqlite_connect as _sqlite_connect
import tempfile
from pathlib import Path
from typing import Any

from project_timeline import (
    canonical_project_key,
    extract_project_info,
    normalize_timestamp,
    project_keys_match,
)
from source_plugins import (
    ParsedRecord,
    compute_sha256,
    detect_jsonl_source_owner,
    extract_text_from_verified_raw,
    get_plugin,
    list_plugins,
    normalize_source_key,
)

HEAD_HASH_BYTES = 4096


def sqlite_file_id(value: int) -> int | str:
    """Keep existing cursor IDs compatible and wide Windows IDs lossless.

    A nonnumeric prefix prevents INTEGER affinity from coercing large
    decimal strings to floating point and losing low bits.
    """
    return value if -(1 << 63) <= value < (1 << 63) else f"id:{value}"


EVIDENCE_COLUMNS: tuple[tuple[str, str], ...] = (
    ("source_file", "TEXT"),
    ("byte_start", "INTEGER"),
    ("byte_end", "INTEGER"),
    ("raw_sha256", "TEXT"),
)

M2_EVENT_COLUMNS: tuple[tuple[str, str], ...] = (
    ("line_start", "INTEGER"),
    ("line_end", "INTEGER"),
    ("record_fingerprint", "TEXT"),
    ("project", "TEXT"),
    ("timestamp", "TEXT"),
    ("session_id", "TEXT"),
    ("role", "TEXT"),
    ("plugin", "TEXT"),
    ("title", "TEXT"),
    ("cwd", "TEXT"),
)

_FUTURE_SOURCE_SPECS: dict[str, dict[str, Any]] = {
    "codex": {"label": "Codex", "supported": True},
    "antigravity": {"label": "Antigravity（反重力）", "supported": True},
    "dsh": {"label": "DSH（DeepSeek Harness）", "supported": True},
    "claude_code": {"label": "Claude Code", "supported": True},
    "wechat": {"label": "微信导出记录（只读）", "supported": True},
    "documents": {"label": "普通文档（只读）", "supported": True},
    "kimi": {"label": "Kimi", "supported": True},
    "qwen": {"label": "通义千问 (Qwen)", "supported": True},
    "chatgpt": {"label": "ChatGPT 导出", "supported": True},
    "deepseek_export": {"label": "DeepSeek 导出", "supported": True},
    "doubao": {"label": "豆包", "supported": True},
    "cursor": {"label": "Cursor / Windsurf", "supported": True},
    "other_ai": {"label": "通用 AI 对话导出", "supported": True},
}

M2_CURSOR_COLUMNS: tuple[tuple[str, str], ...] = (
    ("source", "TEXT"),
    ("mtime_ns", "INTEGER"),
    ("file_size", "INTEGER"),
    ("line_number", "INTEGER"),
    ("updated_at", "TEXT"),
)

CONFIG_KEY_SOURCES = "sources_config"
CONFIG_KEY_MCP = "mcp_config"


@dataclass(frozen=True)
class EvidenceTrace:
    """单条事件的来源与原始片段回溯结果。

    当 valid 为 False 时，raw_line 恒为 None，确保绝不引用变化或错位后的错误文本。
    """

    source: str
    event_id: str
    valid: bool
    status: str
    source_file: str | None = None
    byte_start: int | None = None
    byte_end: int | None = None
    expected_sha256: str | None = None
    actual_sha256: str | None = None
    raw_line: str | None = None
    event_text: str | None = None
    line_start: int | None = None
    line_end: int | None = None
    record_fingerprint: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _get_table_columns(conn: sqlite3.Connection, table_name: str) -> set[str]:
    """查询指定表的现有列名集合。"""
    rows = conn.execute(f"PRAGMA table_info({table_name})").fetchall()
    return {row[1] for row in rows}


def _init_db(conn: sqlite3.Connection) -> None:
    """初始化事件表、文件水位表和导入配置表，并无损兼容迁移旧版表结构。"""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS events (
            source TEXT NOT NULL,
            id TEXT NOT NULL,
            text TEXT NOT NULL,
            source_file TEXT,
            byte_start INTEGER,
            byte_end INTEGER,
            raw_sha256 TEXT,
            line_start INTEGER,
            line_end INTEGER,
            record_fingerprint TEXT,
            project TEXT,
            timestamp TEXT,
            session_id TEXT,
            role TEXT,
            plugin TEXT,
            title TEXT,
            cwd TEXT,
            PRIMARY KEY (source, id)
        )
        """
    )

    existing_event_cols = _get_table_columns(conn, "events")
    for col_name, col_type in (*EVIDENCE_COLUMNS, *M2_EVENT_COLUMNS):
        if col_name not in existing_event_cols:
            conn.execute(f"ALTER TABLE events ADD COLUMN {col_name} {col_type}")

    conn.execute(
        """
        CREATE UNIQUE INDEX IF NOT EXISTS idx_events_fingerprint
        ON events(record_fingerprint)
        WHERE record_fingerprint IS NOT NULL
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_events_project_ts
        ON events(project, timestamp)
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_events_source
        ON events(source)
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_events_id
        ON events(id)
        """
    )

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS file_cursors (
            file_path TEXT PRIMARY KEY,
            offset INTEGER NOT NULL,
            inode INTEGER NOT NULL,
            dev INTEGER NOT NULL,
            head_len INTEGER NOT NULL,
            head_hash TEXT NOT NULL,
            source TEXT,
            mtime_ns INTEGER,
            file_size INTEGER,
            line_number INTEGER,
            updated_at TEXT
        )
        """
    )

    existing_cursor_cols = _get_table_columns(conn, "file_cursors")
    for col_name, col_type in M2_CURSOR_COLUMNS:
        if col_name not in existing_cursor_cols:
            conn.execute(f"ALTER TABLE file_cursors ADD COLUMN {col_name} {col_type}")

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS import_config (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """
    )


def _compute_sha256(data: bytes) -> str:
    """计算字节序列的 SHA-256 十六进制摘要。"""
    return hashlib.sha256(data).hexdigest()


def compute_record_fingerprint(
    source: str,
    source_file: str,
    line_start: int | None,
    line_end: int | None,
    byte_start: int,
    byte_end: int,
    raw_sha256: str,
) -> str:
    """计算记录指纹：内容 SHA-256 + source + 原始位置（文件路径、行号、字节范围）。"""
    payload = (
        f"{source.strip().lower()}\0"
        f"{os.path.abspath(source_file)}\0"
        f"{line_start or 0}:{line_end or 0}\0"
        f"{byte_start}:{byte_end}\0"
        f"{raw_sha256}"
    )
    return _compute_sha256(payload.encode("utf-8"))


def _compute_head_hash(file_obj: Any, length: int) -> str:
    """计算文件前 length 字节的 SHA-256 哈希。"""
    if length <= 0:
        return ""
    file_obj.seek(0)
    data = file_obj.read(length)
    return _compute_sha256(data)


def _parse_event_line(
    raw_line: bytes,
) -> tuple[str, str, str, str | None, str | None, str | None, str | None] | None:
    """解析单行 JSONL，返回 (source, id, text, title, cwd, timestamp, project)；无效行返回 None。"""
    try:
        line_text = raw_line.decode("utf-8").strip()
    except UnicodeDecodeError:
        return None
    if not line_text:
        return None
    try:
        payload = json.loads(line_text)
    except json.JSONDecodeError:
        return None
    if not isinstance(payload, dict):
        return None

    event_id = payload.get("id")
    source = payload.get("source")
    text = payload.get("text")
    if (
        not isinstance(event_id, str)
        or not event_id
        or not isinstance(source, str)
        or not source
        or not isinstance(text, str)
    ):
        return None
    title = payload.get("title") if isinstance(payload.get("title"), str) and payload["title"].strip() else None
    cwd = payload.get("cwd") if isinstance(payload.get("cwd"), str) and payload["cwd"].strip() else None
    ts_raw = payload.get("timestamp") or payload.get("created_at") or payload.get("event_time")
    timestamp = str(ts_raw).strip() if ts_raw is not None and str(ts_raw).strip() else None
    project = payload.get("project") if isinstance(payload.get("project"), str) and payload["project"].strip() else None
    return source, event_id, text, title, cwd, timestamp, project


def import_events(path: str | os.PathLike[str], db_path: str | os.PathLike[str]) -> dict[str, Any]:
    """将 JSONL 文件中的完整行增量写入 SQLite，并记录证据回溯元数据（M1 兼容入口）。"""
    file_path = os.path.abspath(os.fspath(path))
    db_file = os.fspath(db_path)

    inserted = 0
    duplicates = 0
    invalid_lines = 0
    partial_line = False
    reset = False

    with closing(_sqlite_connect(db_file)) as conn, conn:
        _init_db(conn)
        # Acquire the write slot before reading cursors so concurrent imports
        # never need to upgrade a stale deferred read transaction.
        conn.execute("BEGIN IMMEDIATE")
        cursor_row = conn.execute(
            """
            SELECT offset, inode, dev, head_len, head_hash, line_number
            FROM file_cursors
            WHERE file_path = ?
            """,
            (file_path,),
        ).fetchone()

        with open(file_path, "rb") as f:
            stat = os.fstat(f.fileno())
            file_size = stat.st_size
            mtime_ns = stat.st_mtime_ns
            inode = sqlite_file_id(stat.st_ino)
            dev = sqlite_file_id(stat.st_dev)

            if cursor_row is not None:
                prev_offset, prev_inode, prev_dev, prev_head_len, prev_head_hash, prev_line = cursor_row
                offset = prev_offset
                line_no = int(prev_line) if isinstance(prev_line, int) else 0
                if file_size < prev_offset or inode != prev_inode or dev != prev_dev:
                    offset = 0
                    line_no = 0
                    reset = True
                elif prev_head_len > 0:
                    current_head_hash = _compute_head_hash(f, prev_head_len)
                    if current_head_hash != prev_head_hash:
                        offset = 0
                        line_no = 0
                        reset = True
            else:
                offset = 0
                line_no = 0

            f.seek(offset)
            last_source: str | None = None
            while True:
                line_start = f.tell()
                raw_line = f.readline()
                if not raw_line:
                    break
                if not raw_line.endswith(b"\n"):
                    partial_line = True
                    break

                line_end = f.tell()
                offset = line_end
                line_no += 1
                if not raw_line.strip():
                    continue

                parsed = _parse_event_line(raw_line)
                if parsed is None:
                    invalid_lines += 1
                    continue

                source, event_id, text, title, cwd, timestamp, project = parsed
                last_source = source
                raw_sha256 = _compute_sha256(raw_line)
                fingerprint = compute_record_fingerprint(
                    source=source,
                    source_file=file_path,
                    line_start=line_no,
                    line_end=line_no,
                    byte_start=line_start,
                    byte_end=line_end,
                    raw_sha256=raw_sha256,
                )
                cur = conn.execute(
                    """
                    INSERT OR IGNORE INTO events (
                        source, id, text, source_file, byte_start, byte_end, raw_sha256,
                        line_start, line_end, record_fingerprint, project, timestamp, title, cwd, plugin
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        source,
                        event_id,
                        source_plugins.redact_sensitive_text(text),
                        file_path,
                        line_start,
                        line_end,
                        raw_sha256,
                        line_no,
                        line_no,
                        fingerprint,
                        project,
                        timestamp,
                        title,
                        cwd,
                        "jsonl",
                    ),
                )
                if cur.rowcount == 1:
                    inserted += 1
                else:
                    duplicates += 1

            head_len = min(offset, HEAD_HASH_BYTES)
            head_hash = _compute_head_hash(f, head_len)

        conn.execute(
            """
            INSERT INTO file_cursors (
                file_path, offset, inode, dev, head_len, head_hash,
                source, mtime_ns, file_size, line_number, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(file_path) DO UPDATE SET
                offset = excluded.offset,
                inode = excluded.inode,
                dev = excluded.dev,
                head_len = excluded.head_len,
                head_hash = excluded.head_hash,
                source = COALESCE(excluded.source, file_cursors.source),
                mtime_ns = excluded.mtime_ns,
                file_size = excluded.file_size,
                line_number = excluded.line_number,
                updated_at = excluded.updated_at
            """,
            (
                file_path,
                offset,
                inode,
                dev,
                head_len,
                head_hash,
                last_source,
                mtime_ns,
                file_size,
                line_no,
                _now_iso(),
            ),
        )
        conn.commit()

    return {
        "inserted": inserted,
        "duplicates": duplicates,
        "invalid_lines": invalid_lines,
        "partial_line": partial_line,
        "reset": reset,
        "offset": offset,
    }


def default_sources_config() -> dict[str, Any]:
    """返回默认空白多源授权配置（绝不预填任何用户真实私人目录）。"""
    registered = {p["name"]: p for p in list_plugins()}
    sources: dict[str, dict[str, Any]] = {}
    for key, spec in _FUTURE_SOURCE_SPECS.items():
        is_supported = key in registered
        sources[key] = {
            "enabled": False,
            "supported": is_supported,
            "label": spec["label"],
            "directories": [],
        }
    for name, plugin in registered.items():
        if name not in sources:
            sources[name] = {
                "enabled": False,
                "supported": True,
                "label": plugin.get("display_name") or name,
                "directories": [],
            }
    return {
        "timezone_name": "",
        "sources": sources,
        "authorized_dirs": [],
        "excluded_dirs": [],
    }


def _clean_path_list(items: Any) -> list[str]:
    if not isinstance(items, list):
        return []
    result: list[str] = []
    seen: set[str] = set()
    for item in items:
        if not isinstance(item, str):
            continue
        cleaned = item.strip()
        if not cleaned or cleaned in seen:
            continue
        seen.add(cleaned)
        result.append(cleaned)
    return result


def normalize_sources_config(raw_config: dict[str, Any] | None) -> dict[str, Any]:
    """将输入的多源配置规范化为标准结构，同时兼容每来源 directories 与共享 authorized_dirs。"""
    base = default_sources_config()
    if not isinstance(raw_config, dict):
        return base

    registered_names = {p["name"] for p in list_plugins()}
    sources_out: dict[str, dict[str, Any]] = {
        k: {
            "enabled": bool(v.get("enabled", False)),
            "supported": bool(v.get("supported", k in registered_names)),
            "label": str(v.get("label", k)),
            "directories": list(v.get("directories", [])),
        }
        for k, v in base["sources"].items()
    }
    excluded_all: list[str] = []

    raw_sources = raw_config.get("sources")
    if isinstance(raw_sources, dict):
        for name, cfg in raw_sources.items():
            if not isinstance(name, str) or not name.strip():
                continue
            key = name.strip().lower()
            existing = sources_out.get(key)
            supported = key in registered_names
            label = (
                str(existing["label"])
                if existing is not None
                else (_FUTURE_SOURCE_SPECS.get(key, {}).get("label") or name.strip())
            )
            if isinstance(cfg, dict):
                dirs = _clean_path_list(
                    cfg.get("directories")
                    if "directories" in cfg
                    else (cfg.get("dirs") if "dirs" in cfg else cfg.get("paths"))
                )
                enabled = bool(cfg.get("enabled", bool(dirs))) if supported else False
                if isinstance(cfg.get("label"), str) and cfg["label"].strip():
                    label = cfg["label"].strip()
                sources_out[key] = {
                    "enabled": enabled,
                    "supported": supported,
                    "label": label,
                    "directories": dirs,
                }
                excluded_all.extend(_clean_path_list(cfg.get("excluded_dirs")))
            elif isinstance(cfg, bool):
                sources_out[key] = {
                    "enabled": bool(cfg) if supported else False,
                    "supported": supported,
                    "label": label,
                    "directories": list(existing["directories"]) if existing else [],
                }
    elif isinstance(raw_sources, list):
        for item in raw_sources:
            if not isinstance(item, dict):
                continue
            name = item.get("name") or item.get("source")
            if not isinstance(name, str) or not name.strip():
                continue
            key = name.strip().lower()
            supported = key in registered_names
            dirs = _clean_path_list(
                item.get("directories")
                if "directories" in item
                else (item.get("dirs") if "dirs" in item else item.get("paths"))
            )
            enabled = bool(item.get("enabled", bool(dirs))) if supported else False
            label = _FUTURE_SOURCE_SPECS.get(key, {}).get("label") or name.strip()
            sources_out[key] = {
                "enabled": enabled,
                "supported": supported,
                "label": label,
                "directories": dirs,
            }
            excluded_all.extend(_clean_path_list(item.get("excluded_dirs")))

    authorized_dirs = _clean_path_list(raw_config.get("authorized_dirs"))
    excluded_all.extend(_clean_path_list(raw_config.get("excluded_dirs")))
    dedup_excluded = _clean_path_list(excluded_all)

    return {
        "timezone_name": str(raw_config.get("timezone_name") or ""),
        "sources": sources_out,
        "authorized_dirs": authorized_dirs,
        "excluded_dirs": dedup_excluded,
    }


def save_sources_config(
    db_path: str | os.PathLike[str],
    sources_config: dict[str, Any],
) -> dict[str, Any]:
    """将规范化的多源配置保存到 SQLite import_config 表。"""
    db_file = Path(os.path.expanduser(os.fspath(db_path)))
    db_file.parent.mkdir(parents=True, exist_ok=True)
    normalized = normalize_sources_config(sources_config)

    with closing(_sqlite_connect(db_file)) as conn, conn:
        _init_db(conn)
        conn.execute(
            """
            INSERT INTO import_config (key, value, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET
                value = excluded.value,
                updated_at = excluded.updated_at
            """,
            (
                CONFIG_KEY_SOURCES,
                json.dumps(normalized, ensure_ascii=False),
                _now_iso(),
            ),
        )
        conn.commit()
    return normalized


def load_sources_config(db_path: str | os.PathLike[str]) -> dict[str, Any]:
    """从 SQLite 读取已保存的多源配置；若尚未配置则返回默认空白配置。"""
    db_file = Path(os.path.expanduser(os.fspath(db_path)))
    if not db_file.is_file() or db_file.stat().st_size == 0:
        return default_sources_config()
    try:
        with closing(_sqlite_connect(db_file)) as conn:
            row = conn.execute(
                "SELECT value FROM import_config WHERE key = ?",
                (CONFIG_KEY_SOURCES,),
            ).fetchone()
    except sqlite3.OperationalError:
        return default_sources_config()

    if row is None or not isinstance(row[0], str):
        return default_sources_config()
    try:
        parsed = json.loads(row[0])
    except json.JSONDecodeError:
        return default_sources_config()
    return normalize_sources_config(parsed)


def default_mcp_config() -> dict[str, Any]:
    """返回默认只读 MCP 授权配置（默认关闭且授权项目为空，杜绝未授权暴露）。"""
    return {
        "enabled": False,
        "allowed_projects": [],
    }


def normalize_mcp_config(raw_config: dict[str, Any] | None) -> dict[str, Any]:
    """规范化 MCP 授权配置（enabled 布尔值 + read_only 恒为 True + 去重保序的 allowed_projects 列表）。"""
    if not isinstance(raw_config, dict):
        return default_mcp_config()

    payload = raw_config
    if "mcp_config" in raw_config and isinstance(raw_config["mcp_config"], dict):
        payload = raw_config["mcp_config"]

    enabled = bool(payload.get("enabled", False))
    raw_projects = payload.get("allowed_projects")
    allowed: list[str] = []
    seen_lower: set[str] = set()
    if isinstance(raw_projects, list):
        for item in raw_projects:
            if not isinstance(item, str):
                continue
            cleaned = item.strip()
            if not cleaned:
                continue
            lowered = cleaned.lower()
            if lowered in seen_lower:
                continue
            seen_lower.add(lowered)
            allowed.append(cleaned)

    return {
        "enabled": enabled,
        "allowed_projects": allowed,
    }


def save_mcp_config(
    db_path: str | os.PathLike[str],
    mcp_config: dict[str, Any],
) -> dict[str, Any]:
    """将规范化的 MCP 授权配置持久化到 SQLite import_config 表。"""
    db_file = Path(os.path.expanduser(os.fspath(db_path)))
    db_file.parent.mkdir(parents=True, exist_ok=True)
    normalized = normalize_mcp_config(mcp_config)

    with closing(_sqlite_connect(db_file)) as conn, conn:
        _init_db(conn)
        conn.execute(
            """
            INSERT INTO import_config (key, value, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET
                value = excluded.value,
                updated_at = excluded.updated_at
            """,
            (
                CONFIG_KEY_MCP,
                json.dumps(normalized, ensure_ascii=False),
                _now_iso(),
            ),
        )
        conn.commit()
    return normalized


def load_mcp_config(db_path: str | os.PathLike[str]) -> dict[str, Any]:
    """从 SQLite 读取已保存的 MCP 授权配置；若尚未配置则返回默认关闭配置。"""
    db_file = Path(os.path.expanduser(os.fspath(db_path)))
    if not db_file.is_file() or db_file.stat().st_size == 0:
        return default_mcp_config()
    try:
        with closing(_sqlite_connect(db_file)) as conn:
            row = conn.execute(
                "SELECT value FROM import_config WHERE key = ?",
                (CONFIG_KEY_MCP,),
            ).fetchone()
    except sqlite3.OperationalError:
        return default_mcp_config()

    if row is None or not isinstance(row[0], str):
        return default_mcp_config()
    try:
        parsed = json.loads(row[0])
    except json.JSONDecodeError:
        return default_mcp_config()
    return normalize_mcp_config(parsed)


def _path_is_within_root(target_path: str | None, root_dir: str) -> bool:
    """严格判断 target_path 是否位于 root_dir 及其子目录下（realpath 校验，防前缀误判）。"""
    if not target_path or not isinstance(target_path, str) or not target_path.strip():
        return False
    try:
        target_real = Path(os.path.realpath(os.path.expanduser(target_path.strip())))
        root_real = Path(os.path.realpath(os.path.expanduser(root_dir.strip())))
        return target_real == root_real or root_real in target_real.parents
    except OSError:
        return False


def is_project_authorized(
    project_label: str | None,
    allowed_projects: list[str] | tuple[str, ...],
    *,
    project_key: str | None = None,
    row_path: str | None = None,
) -> bool:
    """严格校验某项目是否在已授权白名单中（空列表恒返回 False，绝不回退全库）。

    安全红线（P0-4 & P1 同名目录隔离）：
    1. 严禁使用去连字符/去空格的 canonical_project_key 模糊归并扩大授权范围（RedFox 绝不放行 Red-Fox）。
    2. 支持按根目录精准绑定授权：
       - `"项目名@/绝对/根目录"`：同时要求项目名匹配且记录真实路径落在指定根目录下；
       - `"/绝对/根目录"`：要求记录真实路径落在指定根目录下（用于隔离同名不同目录的项目，如两个 Aurora 目录）。
    """
    _ = project_key  # 保留参数签名兼容旧调用，但授权判定绝不使用模糊归并 key
    if not allowed_projects:
        return False

    cleaned_label = project_label.strip() if isinstance(project_label, str) and project_label.strip() else None
    cleaned_lower = cleaned_label.lower() if cleaned_label is not None else None

    # 仅允许精确同名（忽略大小写）或显式预设同义词组（如 土豆兄弟 <-> brotato）内的项目名放行
    from project_timeline import DEFAULT_PROJECT_ALIAS_GROUPS

    def _same_explicit_alias_group(a: str, b: str) -> bool:
        for group in DEFAULT_PROJECT_ALIAS_GROUPS:
            lowered_grp = {item.strip().lower() for item in group if isinstance(item, str) and item.strip()}
            if a in lowered_grp and b in lowered_grp:
                return True
        return False

    for ap in allowed_projects:
        if not isinstance(ap, str) or not ap.strip():
            continue
        ap_clean = ap.strip()

        # 形式 A：根目录精确授权 "<project>@<abs_root>"
        if "@" in ap_clean:
            entry_proj, entry_root = ap_clean.split("@", 1)
            entry_proj = entry_proj.strip()
            entry_root = entry_root.strip()
            if entry_root.startswith(("/", "~")):
                if not _path_is_within_root(row_path, entry_root):
                    continue
                if not entry_proj:
                    return True
                if cleaned_lower is not None and (
                    cleaned_lower == entry_proj.lower()
                    or _same_explicit_alias_group(cleaned_lower, entry_proj.lower())
                ):
                    return True
                continue

        # 形式 B：纯根目录路径授权 "/abs/root" 或 "~/..."
        if ap_clean.startswith(("/", "~")):
            if _path_is_within_root(row_path, ap_clean):
                return True
            continue

        # 形式 C：纯项目名精确匹配（未归属/未分类必须完全相等）
        if cleaned_label is None or cleaned_lower is None:
            continue
        if cleaned_label in ("未分类", "未归属项目"):
            if ap_clean == cleaned_label:
                return True
            continue
        ap_lower = ap_clean.lower()
        if cleaned_lower == ap_lower or _same_explicit_alias_group(cleaned_lower, ap_lower):
            return True

    return False


def is_path_excluded(
    target_path: str | os.PathLike[str],
    excluded_dirs: list[str] | tuple[str, ...],
    root_dir: str | os.PathLike[str] | None = None,
) -> bool:
    """判断文件或目录路径是否命中排除目录规则。

    支持：
    - 绝对路径或带路径分隔符的相对路径（按真实路径祖先关系严格匹配，避免前缀误判）。
    - 纯目录名（不含路径分隔符，如 'private'、'node_modules'），匹配相对授权根目录内的任意路径段。
    """
    if not excluded_dirs:
        return False

    target_real = Path(os.path.realpath(os.path.expanduser(os.fspath(target_path))))
    root_real = (
        Path(os.path.realpath(os.path.expanduser(os.fspath(root_dir))))
        if root_dir is not None
        else None
    )

    try:
        rel_parts = target_real.relative_to(root_real).parts if root_real is not None else target_real.parts
    except ValueError:
        rel_parts = target_real.parts

    for rule in excluded_dirs:
        if not isinstance(rule, str) or not rule.strip():
            continue
        cleaned = rule.strip()
        is_name_only = (
            not os.path.isabs(cleaned)
            and "/" not in cleaned
            and "\\" not in cleaned
            and not cleaned.startswith("~")
        )
        if is_name_only:
            if cleaned in rel_parts:
                return True
            continue

        expanded = os.path.expanduser(cleaned)
        if not os.path.isabs(expanded) and root_real is not None:
            excl_real = Path(os.path.realpath(root_real / expanded))
        else:
            excl_real = Path(os.path.realpath(expanded))

        if target_real == excl_real or target_real.is_relative_to(excl_real):
            return True

    return False


EXPORTS = {"wechat", "documents"}


def _lexical_path(path):
    # macOS 系统提供的 /tmp、/var 映射允许使用，用户路径中的链接不跟随。
    path = Path(os.path.abspath(os.path.expanduser(path)))
    if os.name == "nt":
        from platform_support import expand_windows_alias
        return expand_windows_alias(path)
    if len(path.parts) > 1 and path.parts[1] in ("var", "tmp"):
        path = Path("/", path.parts[1]).resolve().joinpath(*path.parts[2:])
    return path


def _allowed(config, source, path):
    spec = config.get("sources", {}).get(source, {})
    roots = spec.get("directories") or config.get("authorized_dirs") or []
    try:
        target = _lexical_path(path)
        if target != target.resolve():
            return False
        for raw in roots:
            root = _lexical_path(raw)
            if root == root.resolve() and target.is_relative_to(root):
                if not is_path_excluded(target, config.get("excluded_dirs", []), root_dir=root):
                    return True
    except (OSError, ValueError, RuntimeError):
        pass
    return False


@contextmanager
def _open_checked(path):
    path = _lexical_path(path)
    if os.name == "nt":
        from platform_support import windows_source_fd
        fd = windows_source_fd(path)
    else:
        base = os.open("/", os.O_RDONLY | os.O_DIRECTORY)
        try:
            for part in path.parts[1:-1]:
                child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=base)
                os.close(base)
                base = child
            fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=base)
        finally:
            os.close(base)
    with os.fdopen(fd, "rb") as f:
        before = os.fstat(fd)
        if not statmod.S_ISREG(before.st_mode) or path.resolve() != path or not os.path.samestat(before,path.stat()):
            raise PermissionError("来源不是授权的普通文件")
        yield f
        after = path.stat()
        if not os.path.samestat(before,after) or before.st_mtime_ns != after.st_mtime_ns or before.st_size != after.st_size:
            raise OSError("文件在读取中发生变化")


def filter_visible_events(conn):
    """仅影响当前只读连接，保留主表 rowid 供 FTS 与元数据精确关联。"""
    cols = _get_table_columns(conn, "events")
    if "source_file" not in cols or not _get_table_columns(conn,"import_config"):
        return
    saved = conn.execute("SELECT value FROM main.import_config WHERE key=?", (CONFIG_KEY_SOURCES,)).fetchone()
    cfg = json.loads(saved[0]) if saved else None
    @lru_cache(maxsize=4096)
    def visible(source, plugin, path, fingerprint):
        if source in EXPORTS and not str(fingerprint).startswith("v81:"):
            return 0  # 旧导出须先从授权原件重建，禁止从整份旧记录取证。
        if not cfg or not path or (not plugin and source not in EXPORTS):
            return 1
        return int(_allowed(cfg,plugin if plugin in cfg["sources"] else normalize_source_key(source),path))
    conn.create_function("pdm_visible",4,visible)
    plugin = "plugin" if "plugin" in cols else "NULL"
    fingerprint = "record_fingerprint" if "record_fingerprint" in cols else "NULL"
    conn.execute(f"""CREATE TEMP VIEW IF NOT EXISTS events AS SELECT rowid AS rowid,* FROM main.events
                     WHERE pdm_visible(source,{plugin},source_file,{fingerprint})""")


def _insert_parsed_record(conn: sqlite3.Connection, rec: ParsedRecord) -> bool:
    """将 ParsedRecord 按指纹与 (source, id) 双重去重写入 events 表，返回是否新增成功。"""
    fingerprint = compute_record_fingerprint(
        source=rec.source,
        source_file=rec.source_file,
        line_start=rec.line_start,
        line_end=rec.line_end,
        byte_start=rec.byte_start,
        byte_end=rec.byte_end,
        raw_sha256=rec.raw_sha256,
    )
    if rec.source in EXPORTS:
        fingerprint = "v81:" + _compute_sha256((fingerprint+rec.event_id).encode())
    cur = conn.execute(
        """
        INSERT OR IGNORE INTO events (
            source, id, text, source_file, byte_start, byte_end, raw_sha256,
            line_start, line_end, record_fingerprint, project, timestamp, session_id, role, plugin,
            title, cwd
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            rec.source,
            rec.event_id,
            source_plugins.redact_sensitive_text(rec.text),
            rec.source_file,
            rec.byte_start,
            rec.byte_end,
            rec.raw_sha256,
            rec.line_start,
            rec.line_end,
            fingerprint,
            source_plugins.redact_sensitive_text(rec.project) if rec.project else None,
            rec.timestamp,
            source_plugins.redact_sensitive_text(rec.session_id) if rec.session_id else None,
            rec.role,
            rec.plugin or rec.source,
            source_plugins.redact_sensitive_text(rec.title) if rec.title else None,
            rec.cwd,
        ),
    )
    return cur.rowcount == 1


def _is_builtin_demo(path: Path) -> bool:
    """Only the shipped, byte-identical sample intentionally mixes source owners."""
    if path.name != "demo_events.jsonl":
        return False
    from build_demo import DEMO_RECORDS
    expected = "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in DEMO_RECORDS).encode()
    try:
        with _open_checked(path) as src:
            return src.read(len(expected) + 1) == expected
    except OSError:
        return False


def import_from_sources(
    db_path: str | os.PathLike[str],
    sources_config: dict[str, Any] | None = None,
    save_config: bool = False, *, preview: bool = False,
) -> dict[str, Any]:
    """按授权多源配置执行只读增量导入与断点去重。

    特性：
    - 仅扫描用户显式授权的启用来源目录；
    - 命中 excluded_dirs 的目录与文件在遍历阶段直接剪枝跳过，绝不入库；
    - SQLite 维护文件水位（file_path, mtime_ns, file_size, offset, line_number, inode/dev, head_hash）
      与记录指纹（record_fingerprint）；
    - 重启进程或重复导入同一目录时，已入库记录绝不重复，新增内容可增量入库。
    """
    db_file = Path(os.path.expanduser(os.fspath(db_path)))
    db_file.parent.mkdir(parents=True, exist_ok=True)

    plan = []
    if sources_config is None:
        config = load_sources_config(db_file)
    else:
        config = normalize_sources_config(sources_config)
        if save_config and not preview:
            save_sources_config(db_file, config)

    excluded_dirs: list[str] = list(config.get("excluded_dirs", []))
    shared_authorized_dirs: list[str] = list(config.get("authorized_dirs", []))
    sources_map: dict[str, dict[str, Any]] = config.get("sources", {})

    enabled_sources = [
        (name, cfg)
        for name, cfg in sources_map.items()
        if isinstance(cfg, dict) and cfg.get("enabled", False) and get_plugin(name) is not None
    ]
    enabled_source_names = {name for name, _ in enabled_sources}

    has_any_dir = bool(shared_authorized_dirs) or any(
        bool(cfg.get("directories")) for _, cfg in enabled_sources
    )
    if not enabled_sources:
        with closing(_sqlite_connect(db_file)) as conn, conn:
            _init_db(conn)
            conn.commit()
        return {
            "ok": True,
            "imported_files": 0,
            "skipped_files": 0,
            "excluded_files": 0,
            "scanned_files": 0,
            "inserted": 0,
            "duplicates": 0,
            "skipped": 0,
            "excluded": 0,
            "invalid_lines": 0,
            "by_source": {},
            "errors": [],
            "message": "当前未开启任何可用来源开关，未执行导入。",
        }
    if not has_any_dir:
        with closing(_sqlite_connect(db_file)) as conn, conn:
            _init_db(conn)
            conn.commit()
        return {
            "ok": True,
            "imported_files": 0,
            "skipped_files": 0,
            "excluded_files": 0,
            "scanned_files": 0,
            "inserted": 0,
            "duplicates": 0,
            "skipped": 0,
            "excluded": 0,
            "invalid_lines": 0,
            "by_source": {},
            "errors": [],
            "message": "尚未选择任何授权导入目录，未执行扫描。请先通过「添加授权目录」手动授权。",
        }

    total_imported_files = 0
    total_skipped_files = 0
    total_excluded_files = 0
    total_inserted = 0
    total_duplicates = 0
    total_invalid_lines = 0
    skipped_other_source = 0
    errors: list[str] = []
    by_source: dict[str, dict[str, int]] = {}
    seen_excluded_paths: set[str] = set()
    seen_disabled_source_files: set[str] = set()

    with closing(_sqlite_connect(db_file)) as conn, conn:
        _init_db(conn)
        # Serialize the high-frequency import transaction after schema setup.
        conn.execute("BEGIN IMMEDIATE")

        for source_name, src_cfg in sources_map.items():
            if not isinstance(src_cfg, dict) or not src_cfg.get("enabled", False):
                continue

            plugin = get_plugin(source_name)
            if plugin is None:
                errors.append(f"未注册的来源插件: {source_name}")
                continue

            src_stats = {
                "imported_files": 0,
                "skipped_files": 0,
                "excluded_files": 0,
                "inserted": 0,
                "duplicates": 0,
                "invalid_lines": 0,
            }
            by_source[source_name] = src_stats

            per_source_dirs = src_cfg.get("directories", [])
            is_shared_mode = not bool(per_source_dirs) and bool(shared_authorized_dirs)
            directories = per_source_dirs if per_source_dirs else shared_authorized_dirs

            visited_files: set[str] = set()
            for raw_dir in directories:
                root_dir = Path(os.path.abspath(os.path.expanduser(raw_dir)))
                if root_dir.is_symlink() or not root_dir.exists():
                    errors.append(f"授权目录不存在: {raw_dir}")
                    continue

                if is_path_excluded(root_dir, excluded_dirs, root_dir=root_dir.parent):
                    real_ex = os.path.realpath(root_dir)
                    if not is_shared_mode or real_ex not in seen_excluded_paths:
                        seen_excluded_paths.add(real_ex)
                        src_stats["excluded_files"] += 1
                        total_excluded_files += 1
                    continue

                if root_dir.is_file():
                    candidate_files = [root_dir]
                else:
                    candidate_files = []
                    for dirpath, dirnames, filenames in os.walk(root_dir, followlinks=False):
                        cur_dir = Path(dirpath)
                        # 原地剪枝排除目录，绝不进入读取
                        kept_dirs: list[str] = []
                        for dname in sorted(dirnames):
                            sub_path = cur_dir / dname
                            if sub_path.is_symlink() or is_path_excluded(sub_path, excluded_dirs, root_dir=root_dir):
                                real_ex = os.path.realpath(sub_path)
                                if not is_shared_mode or real_ex not in seen_excluded_paths:
                                    seen_excluded_paths.add(real_ex)
                                    src_stats["excluded_files"] += 1
                                    total_excluded_files += 1
                            else:
                                kept_dirs.append(dname)
                        dirnames[:] = kept_dirs

                        for fname in sorted(filenames):
                            fpath = cur_dir / fname
                            if fpath.is_symlink() or is_path_excluded(fpath, excluded_dirs, root_dir=root_dir):
                                real_ex = os.path.realpath(fpath)
                                if not is_shared_mode or real_ex not in seen_excluded_paths:
                                    seen_excluded_paths.add(real_ex)
                                    src_stats["excluded_files"] += 1
                                    total_excluded_files += 1
                                continue
                            if plugin.can_handle(fpath):
                                candidate_files.append(fpath)

                for file_path in candidate_files:
                    abs_file = os.path.abspath(os.fspath(file_path))
                    if not _allowed(config,source_name,abs_file) or is_path_excluded(abs_file, excluded_dirs, root_dir=root_dir):
                        real_ex = os.path.realpath(abs_file)
                        if not is_shared_mode or real_ex not in seen_excluded_paths:
                            seen_excluded_paths.add(real_ex)
                            src_stats["excluded_files"] += 1
                            total_excluded_files += 1
                        continue
                    if not plugin.can_handle(file_path) or not file_path.is_file():
                        continue

                    # Nested authorized roots can discover the same file twice.
                    canonical = os.path.realpath(abs_file)
                    if canonical in visited_files:
                        continue
                    visited_files.add(canonical)

                    # 共享授权目录模式下对 .jsonl 做轻量来源嗅探，避免两个插件互相误吞对方文件
                    demo = source_name in ("codex", "antigravity") and _is_builtin_demo(file_path)
                    if is_shared_mode and not demo and file_path.suffix.lower() == ".jsonl":
                        owner = detect_jsonl_source_owner(file_path)
                        if owner is not None and owner != source_name:
                            if owner not in enabled_source_names:
                                real_f = os.path.realpath(abs_file)
                                if real_f not in seen_disabled_source_files:
                                    seen_disabled_source_files.add(real_f)
                                    skipped_other_source += 1
                            continue

                    try:
                        stat = os.stat(abs_file)
                    except OSError as exc:
                        errors.append(f"无法读取文件 {abs_file}: {exc}")
                        continue

                    file_size = stat.st_size
                    mtime_ns = stat.st_mtime_ns
                    inode = sqlite_file_id(stat.st_ino)
                    dev = sqlite_file_id(stat.st_dev)

                    cursor_row = conn.execute(
                        """
                        SELECT offset, inode, dev, head_len, head_hash, mtime_ns, file_size, line_number
                        FROM file_cursors
                        WHERE file_path = ?
                        """,
                        (abs_file,),
                    ).fetchone()

                    start_offset = 0
                    start_line = 0
                    is_jsonl = file_path.suffix.lower() == ".jsonl"

                    # The demo is three lines. Each authorized plugin filters its own lines;
                    # never share a resume offset across its two sources.
                    if cursor_row is not None and not demo:
                        (
                            prev_offset,
                            prev_inode,
                            prev_dev,
                            prev_head_len,
                            prev_head_hash,
                            prev_mtime_ns,
                            prev_size,
                            prev_line,
                        ) = cursor_row

                        # 文件未发生任何变更且已完整消费 -> 直接跳过（重启幂等快速路径）
                        if (
                            source_name not in EXPORTS
                            and prev_inode == inode
                            and prev_dev == dev
                            and prev_mtime_ns == mtime_ns
                            and prev_size == file_size
                            and prev_offset == file_size
                        ):
                            src_stats["skipped_files"] += 1
                            total_skipped_files += 1
                            continue

                        if is_jsonl:
                            if file_size >= prev_offset and inode == prev_inode and dev == prev_dev:
                                head_ok = True
                                if prev_head_len > 0:
                                    with _open_checked(abs_file) as f_chk:
                                        head_ok = _compute_head_hash(f_chk, prev_head_len) == prev_head_hash
                                if head_ok:
                                    start_offset = int(prev_offset)
                                    start_line = int(prev_line) if isinstance(prev_line, int) else 0

                    try:
                        if source_name in EXPORTS:
                            with _open_checked(file_path) as f:
                                data = f.read()
                            classification = source_plugins.classify_export_source(file_path, data)
                            suggested = classification["suggested_source"]
                            if is_shared_mode and (
                                    (suggested in enabled_source_names and suggested != source_name)
                                    or (source_name=="wechat" and file_path.suffix.lower() in (".txt",".md",".markdown") and suggested=="documents")
                                    or (source_name=="documents" and suggested=="wechat")):
                                if suggested not in enabled_source_names:
                                    total_skipped_files += 1
                                    src_stats["skipped_files"] += 1
                                    if preview:
                                        plan.append(dict(file=file_path.name,source="跳过，建议 "+suggested,records=0))
                                continue
                            parse_res = source_plugins.parse_export(
                                Path(abs_file), data, source_name, timezone_name=config["timezone_name"])
                            if parse_res.error_code or (not parse_res.records and data):
                                raise ValueError("未识别到可导入记录，请检查格式或来源")
                            head_len = min(len(data), HEAD_HASH_BYTES)
                            head_hash = _compute_sha256(data[:head_len])
                        else:
                            parse_res = plugin.extract_records(file_path, start_offset=start_offset,start_line=start_line)
                            if demo and not _is_builtin_demo(file_path):
                                raise ValueError("演示文件读取期间已变更")
                            if parse_res.error_code:
                                reason = ("Zstandard 解压失败，请检查压缩文件及内置解压工具"
                                          if parse_res.error_code == "zstd_error" else "解析失败，请检查格式与读取权限")
                                errors.append(f"{file_path.name}：{reason}。修复后点击「立即增量导入」重试。")
                                # Keep the old cursor. Legacy decompression failures have offset 0,
                                # so non-empty files already bypass the fully consumed fast path.
                                continue
                            with _open_checked(abs_file) as f_head:
                                head_len = min(parse_res.offset, HEAD_HASH_BYTES)
                                head_hash = _compute_head_hash(f_head, head_len)
                        if preview:
                            label = source_name
                            if source_name in EXPORTS and (classification["uncertain"] or source_name != suggested):
                                label += "（请确认，建议 "+suggested+"）"
                            plan.append(dict(file=file_path.name,source=label,records=len(parse_res.records)))
                            continue
                    except Exception as exc:
                        errors.append(f"{file_path.name}：解析失败（{type(exc).__name__}），请检查格式、权限或文件是否完整后重试")
                        continue

                    file_inserted = file_duplicates = 0
                    if source_name in EXPORTS:
                        old = {r[0]: r[1] for r in conn.execute(
                            "SELECT id,text FROM events WHERE source=? AND source_file=? AND record_fingerprint LIKE 'v81:%'",
                            (source_name,abs_file))}
                        if old and len(old)==len(parse_res.records) and conn.execute(
                            "SELECT COUNT(*) FROM events WHERE source=? AND source_file=? AND raw_sha256=? AND record_fingerprint LIKE 'v81:%'",
                            (source_name, abs_file, _compute_sha256(data))).fetchone()[0] == len(old) and not config["timezone_name"]:
                            if all(old.get(rec.event_id)==rec.text and conn.execute("SELECT timestamp FROM events WHERE source=? AND id=?",(source_name,rec.event_id)).fetchone()[0]==rec.timestamp for rec in parse_res.records):
                                total_skipped_files += 1
                                src_stats["skipped_files"] += 1
                                continue
                        conn.execute("SAVEPOINT reimport")
                        conn.execute("DELETE FROM events WHERE source=? AND source_file=?", (source_name,abs_file))
                        try:
                            for rec in parse_res.records:
                                if rec.source != source_name or rec.source_file != abs_file or not _insert_parsed_record(conn, rec):
                                    raise ValueError("消息标识冲突")
                                if old.get(rec.event_id) == rec.text:
                                    file_duplicates += 1
                                else:
                                    file_inserted += 1
                        except (ValueError, sqlite3.Error):
                            conn.execute("ROLLBACK TO reimport")
                            conn.execute("RELEASE reimport")
                            errors.append(f"{file_path.name}：记录冲突，已保留原索引")
                            continue
                        conn.execute("RELEASE reimport")
                    else:
                        for rec in parse_res.records:
                            if _insert_parsed_record(conn, rec):
                                file_inserted += 1
                            else:
                                file_duplicates += 1

                    if not demo:
                        conn.execute(
                            """
                            INSERT INTO file_cursors (
                                file_path, offset, inode, dev, head_len, head_hash,
                                source, mtime_ns, file_size, line_number, updated_at
                            )
                            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                            ON CONFLICT(file_path) DO UPDATE SET
                                offset = excluded.offset,
                                inode = excluded.inode,
                                dev = excluded.dev,
                                head_len = excluded.head_len,
                                head_hash = excluded.head_hash,
                                source = excluded.source,
                                mtime_ns = excluded.mtime_ns,
                                file_size = excluded.file_size,
                                line_number = excluded.line_number,
                                updated_at = excluded.updated_at
                            """,
                            (
                                abs_file,
                                parse_res.offset,
                                inode,
                                dev,
                                head_len,
                                head_hash,
                                source_name,
                                mtime_ns,
                                file_size,
                                parse_res.line_number,
                                _now_iso(),
                            ),
                        )

                    src_stats["imported_files"] += 1
                    src_stats["inserted"] += file_inserted
                    src_stats["duplicates"] += file_duplicates
                    src_stats["invalid_lines"] += parse_res.invalid_lines

                    total_imported_files += 1
                    total_inserted += file_inserted
                    total_duplicates += file_duplicates
                    total_invalid_lines += parse_res.invalid_lines

        conn.commit()

    if preview:
        lines = [f"{item['source']} · {item['file']} · {item['records']} 条" for item in plan]
        return dict(ok=True,files=plan,errors=errors,message="预览（未写入）\n"+"\n".join(lines+errors or ["没有匹配的文件"]))
    scanned_files = total_imported_files + total_skipped_files + len(errors)
    skipped_total = total_duplicates + total_skipped_files + skipped_other_source
    if scanned_files == 0:
        enabled_labels: list[str] = []
        if "codex" in enabled_source_names:
            enabled_labels.append("Codex (.jsonl)")
        if "antigravity" in enabled_source_names:
            enabled_labels.append("Antigravity (.jsonl/.md)")
        for extra_name in sorted(enabled_source_names - {"codex", "antigravity"}):
            enabled_labels.append(extra_name)
        enabled_desc = " / ".join(enabled_labels) if enabled_labels else "已启用来源"
        if total_excluded_files > 0:
            msg = (
                f"扫描 0 个文件：所选目录中命中排除规则 {total_excluded_files} 项，"
                f"且未在非排除目录中发现匹配 {enabled_desc} 的文件；普通 Word/PDF/Excel 请启用普通资料来源。"
            )
        else:
            msg = (
                f"扫描 0 个文件：当前仅启用 {enabled_desc}，所选目录中未发现匹配格式文件；"
                "普通 Word/PDF/Excel 请启用普通资料来源。"
            )
    else:
        msg = (
            f"增量导入完成：扫描 {scanned_files} 个文件，"
            f"新增 {total_inserted} 条，跳过/重复 {skipped_total} 条，排除 {total_excluded_files} 项。"
        )
    msg = (f"扫描 {scanned_files} 个文件，成功 {total_imported_files}，跳过 {total_skipped_files}，失败 {len(errors)}。"
           f"新增或更新 {total_inserted} 条，重复 {total_duplicates} 条。") if scanned_files else msg
    if errors:
        msg += "\n" + "\n".join(errors[:10])
    return {
        "ok": True,
        "failed_files": len(errors),
        "imported_files": total_imported_files,
        "skipped_files": total_skipped_files,
        "excluded_files": total_excluded_files,
        "scanned_files": scanned_files,
        "inserted": total_inserted,
        "duplicates": total_duplicates,
        "skipped": skipped_total,
        "excluded": total_excluded_files,
        "invalid_lines": total_invalid_lines,
        "by_source": by_source,
        "errors": errors,
        "message": msg,
    }


def clear_records(
    db_path: str | os.PathLike[str],
    source: str | None = None,
) -> dict[str, Any]:
    """按来源或全部清除已导入记录与文件水位，清除后可重新导入。"""
    db_file = Path(os.path.expanduser(os.fspath(db_path)))
    db_file.parent.mkdir(parents=True, exist_ok=True)
    scope = source.strip().lower() if isinstance(source, str) and source.strip() else "all"

    with closing(_sqlite_connect(db_file)) as conn, conn:
        _init_db(conn)
        if scope in ("all", "*", "全部"):
            del_events = conn.execute("DELETE FROM events").rowcount
            del_cursors = conn.execute("DELETE FROM file_cursors").rowcount
            conn.commit()
            return {
                "ok": True,
                "scope": "all",
                "deleted_events": int(del_events),
                "deleted_cursors": int(del_cursors),
                "deleted_count": int(del_events),
                "remaining_count": 0,
                "message": f"已清除「全部来源」的 {int(del_events)} 条索引记录（剩余 0 条，原始文件未改动）。",
            }

        source_files = [
            row[0]
            for row in conn.execute(
                """
                SELECT DISTINCT source_file FROM events
                WHERE (LOWER(source) = ? OR LOWER(COALESCE(plugin, '')) = ?)
                  AND source_file IS NOT NULL
                """,
                (scope, scope),
            ).fetchall()
        ]
        del_events = conn.execute(
            """
            DELETE FROM events
            WHERE LOWER(source) = ? OR LOWER(COALESCE(plugin, '')) = ?
            """,
            (scope, scope),
        ).rowcount

        del_cursors = conn.execute(
            "DELETE FROM file_cursors WHERE LOWER(COALESCE(source, '')) = ?",
            (scope,),
        ).rowcount
        if source_files:
            placeholders = ",".join("?" for _ in source_files)
            del_cursors += conn.execute(
                f"DELETE FROM file_cursors WHERE file_path IN ({placeholders})",
                source_files,
            ).rowcount

        remaining_row = conn.execute("SELECT COUNT(*) FROM events").fetchone()
        remaining_count = int(remaining_row[0]) if remaining_row else 0
        conn.commit()
        return {
            "ok": True,
            "scope": scope,
            "deleted_events": int(del_events),
            "deleted_cursors": int(del_cursors),
            "deleted_count": int(del_events),
            "remaining_count": remaining_count,
            "message": f"已清除「{scope}」的 {int(del_events)} 条索引记录（剩余 {remaining_count} 条，原始文件未改动）。",
        }


def list_projects(
    db_path: str | os.PathLike[str],
    source: str | None = None,
) -> list[dict[str, Any]]:
    """按项目聚合统计已导入记录，供前端与检索引擎展示项目视图。"""
    db_file = Path(os.path.expanduser(os.fspath(db_path)))
    if not db_file.is_file() or db_file.stat().st_size == 0:
        return []

    with closing(_sqlite_connect(db_file)) as conn:
        filter_visible_events(conn)
        existing_cols = _get_table_columns(conn, "events")
        if not existing_cols:
            return []

        proj_expr = "COALESCE(NULLIF(TRIM(project), ''), '未分类')" if "project" in existing_cols else "'未分类'"
        ts_expr = "timestamp" if "timestamp" in existing_cols else "NULL"
        file_expr = "source_file" if "source_file" in existing_cols else "NULL"

        params: list[Any] = []
        where_clause = ""
        if isinstance(source, str) and source.strip():
            where_clause = "WHERE LOWER(source) = ?"
            params.append(source.strip().lower())

        rows = conn.execute(
            f"""
            SELECT
                {proj_expr} AS proj,
                COUNT(*) AS cnt,
                COUNT(DISTINCT {file_expr}) AS file_cnt,
                GROUP_CONCAT(DISTINCT source) AS sources_csv,
                MIN({ts_expr}) AS first_ts,
                MAX({ts_expr}) AS last_ts
            FROM events
            {where_clause}
            GROUP BY proj
            ORDER BY last_ts DESC, proj ASC
            """,
            params,
        ).fetchall()

    result: list[dict[str, Any]] = []
    for proj, cnt, file_cnt, sources_csv, first_ts, last_ts in rows:
        sources_list = sorted({s for s in (sources_csv or "").split(",") if s})
        result.append(
            {
                "project": proj,
                "record_count": int(cnt),
                "file_count": int(file_cnt or 0),
                "sources": sources_list,
                "first_timestamp": first_ts,
                "last_timestamp": last_ts,
            }
        )
    return result


def get_timeline(
    db_path: str | os.PathLike[str],
    project: str | None = None,
    source: str | None = None,
    order: str = "desc",
    limit: int = 50,
    offset: int = 0,
    verify_evidence: bool = True,
) -> dict[str, Any]:
    """按时间倒序/正序返回时间线记录，结合项目归一与实时原文证据核验（失效时绝不返回正文）。"""
    db_file = Path(os.path.expanduser(os.fspath(db_path)))
    if not db_file.is_file() or db_file.stat().st_size == 0:
        return {"total": 0, "items": [], "projects": []}

    limit = max(1, min(int(limit), 500))
    offset = max(0, int(offset))
    normalized_order = "asc" if str(order).strip().lower() == "asc" else "desc"

    with closing(_sqlite_connect(db_file)) as conn:
        filter_visible_events(conn)
        existing_cols = _get_table_columns(conn, "events")
        if not existing_cols:
            return {"total": 0, "items": [], "projects": []}

        def _col(name: str) -> str:
            return name if name in existing_cols else f"NULL AS {name}"

        rows = conn.execute(
            f"""
            SELECT
                source,
                id,
                text,
                {_col('source_file')},
                {_col('byte_start')},
                {_col('byte_end')},
                {_col('raw_sha256')},
                {_col('line_start')},
                {_col('line_end')},
                {_col('record_fingerprint')},
                {_col('project')},
                {_col('timestamp')},
                {_col('session_id')},
                {_col('role')},
                {_col('plugin')},
                {_col('title')},
                {_col('cwd')}
            FROM events
            ORDER BY source ASC, id ASC
            """
        ).fetchall()

    proj_filter = (project or "").strip()
    if proj_filter in ("", "all", "全部项目"):
        proj_filter = ""
    target_proj_key = canonical_project_key(proj_filter) if proj_filter else None

    src_filter = (source or "").strip()
    if src_filter in ("", "all", "全部来源"):
        src_filter = ""
    target_src_key = normalize_source_key(src_filter) if src_filter else None

    all_projects_set: set[str] = set()
    enriched: list[tuple[int | None, str, str, tuple[Any, ...], str, str | None, str | None]] = []

    for row in rows:
        (
            rec_source,
            rec_id,
            rec_text,
            source_file,
            byte_start,
            byte_end,
            raw_sha256,
            line_start,
            line_end,
            fingerprint,
            rec_project,
            rec_ts,
            session_id,
            role,
            plugin,
            rec_title,
            rec_cwd,
        ) = row

        row_dict: dict[str, Any] = {
            "id": f"{rec_source}:{rec_id}",
            "source": rec_source,
            "name": rec_text or "",
            "project": rec_project,
            "cwd": rec_cwd,
            "title": rec_title,
            "timestamp": rec_ts,
        }
        pinfo = extract_project_info(row_dict)
        display_proj = pinfo.project or (
            rec_project.strip() if isinstance(rec_project, str) and rec_project.strip() else "未分类"
        )
        proj_key = pinfo.project_key
        all_projects_set.add(display_proj)

        if target_src_key is not None:
            row_src_key = normalize_source_key(rec_source)
            if row_src_key != target_src_key and str(rec_source).strip().lower() != src_filter.lower():
                continue

        if proj_filter:
            matched_proj = (
                display_proj == proj_filter
                or (isinstance(rec_project, str) and rec_project.strip() == proj_filter)
                or (target_proj_key is not None and project_keys_match(proj_key, target_proj_key))
            )
            if not matched_proj:
                continue

        norm_ts = normalize_timestamp(rec_ts)
        epoch_ms = norm_ts.epoch_ms if norm_ts is not None else None
        display_ts = (
            norm_ts.iso_local
            if norm_ts is not None
            else (rec_ts.strip() if isinstance(rec_ts, str) and rec_ts.strip() else None)
        )
        enriched.append((epoch_ms, str(rec_source), str(rec_id), row, display_proj, proj_key, display_ts))

    if normalized_order == "asc":
        enriched.sort(
            key=lambda item: (
                0 if item[0] is not None else 1,
                item[0] if item[0] is not None else 0,
                item[1],
                item[2],
            )
        )
    else:
        enriched.sort(
            key=lambda item: (
                0 if item[0] is not None else 1,
                -(item[0] if item[0] is not None else 0),
                item[1],
                item[2],
            )
        )

    total = len(enriched)
    sliced = enriched[offset : offset + limit]

    items: list[dict[str, Any]] = []
    cache = {}
    for epoch_ms, _, _, row, display_proj, proj_key, display_ts in sliced:
        (
            rec_source,
            rec_id,
            rec_text,
            source_file,
            byte_start,
            byte_end,
            raw_sha256,
            line_start,
            line_end,
            fingerprint,
            _rec_project,
            _rec_ts,
            session_id,
            role,
            plugin,
            rec_title,
            _rec_cwd,
        ) = row

        if verify_evidence:
            trace = trace_event(db_file, rec_source, rec_id, export_cache=cache)
            evidence_valid = trace.valid
            evidence_status = trace.status
            if evidence_valid:
                verified_text = (
                    extract_text_from_verified_raw(trace.raw_line, plugin_hint=plugin)
                    if isinstance(trace.raw_line, str)
                    else None
                )
                quote = verified_text if verified_text is not None else rec_text
            else:
                quote = None
        else:
            evidence_valid = False
            evidence_status = "unverified"
            quote = None

        items.append(
            {
                "id": f"{rec_source}:{rec_id}",
                "raw_id": rec_id,
                "source": rec_source,
                "project": display_proj,
                "project_key": proj_key,
                "timestamp": display_ts or "-",
                "epoch_ms": epoch_ms,
                "title": rec_title or f"记录 #{rec_id}",
                "session_id": session_id,
                "role": role,
                "source_file": source_file,
                "line_start": line_start,
                "line_end": line_end,
                "evidence_valid": evidence_valid,
                "evidence_status": evidence_status,
                "quote": quote,
            }
        )

    return {"total": total, "items": items, "projects": sorted(all_projects_set)}


def _verify_evidence_record(
    source: str,
    event_id: str,
    event_text: str,
    source_file: str | None,
    byte_start: int | None,
    byte_end: int | None,
    expected_sha256: str | None,
    line_start: int | None = None,
    line_end: int | None = None,
    record_fingerprint: str | None = None,
) -> EvidenceTrace:
    """根据数据库中的证据元数据回溯并校验原始文件字节范围与摘要。"""
    if (
        not isinstance(source_file, str)
        or not source_file
        or not isinstance(byte_start, int)
        or not isinstance(byte_end, int)
        or byte_start < 0
        or byte_end <= byte_start
        or not isinstance(expected_sha256, str)
        or not expected_sha256
    ):
        return EvidenceTrace(
            source=source,
            event_id=event_id,
            valid=False,
            status="missing_evidence",
            source_file=source_file,
            byte_start=byte_start,
            byte_end=byte_end,
            expected_sha256=expected_sha256,
            actual_sha256=None,
            raw_line=None,
            event_text=event_text,
            line_start=line_start,
            line_end=line_end,
            record_fingerprint=record_fingerprint,
        )

    try:
        with _open_checked(source_file) as f:
            file_size = os.fstat(f.fileno()).st_size
            if byte_end > file_size:
                return EvidenceTrace(
                    source=source,
                    event_id=event_id,
                    valid=False,
                    status="range_invalid",
                    source_file=source_file,
                    byte_start=byte_start,
                    byte_end=byte_end,
                    expected_sha256=expected_sha256,
                    actual_sha256=None,
                    raw_line=None,
                    event_text=event_text,
                    line_start=line_start,
                    line_end=line_end,
                    record_fingerprint=record_fingerprint,
                )

            expected_len = byte_end - byte_start
            f.seek(byte_start)
            raw_bytes = f.read(expected_len)
    except OSError:
        return EvidenceTrace(
            source=source,
            event_id=event_id,
            valid=False,
            status="file_missing",
            source_file=source_file,
            byte_start=byte_start,
            byte_end=byte_end,
            expected_sha256=expected_sha256,
            actual_sha256=None,
            raw_line=None,
            event_text=event_text,
            line_start=line_start,
            line_end=line_end,
            record_fingerprint=record_fingerprint,
        )

    if len(raw_bytes) != expected_len:
        return EvidenceTrace(
            source=source,
            event_id=event_id,
            valid=False,
            status="range_invalid",
            source_file=source_file,
            byte_start=byte_start,
            byte_end=byte_end,
            expected_sha256=expected_sha256,
            actual_sha256=None,
            raw_line=None,
            event_text=event_text,
            line_start=line_start,
            line_end=line_end,
            record_fingerprint=record_fingerprint,
        )

    actual_sha256 = _compute_sha256(raw_bytes)
    if actual_sha256 != expected_sha256:
        return EvidenceTrace(
            source=source,
            event_id=event_id,
            valid=False,
            status="content_changed",
            source_file=source_file,
            byte_start=byte_start,
            byte_end=byte_end,
            expected_sha256=expected_sha256,
            actual_sha256=actual_sha256,
            raw_line=None,
            event_text=event_text,
            line_start=line_start,
            line_end=line_end,
            record_fingerprint=record_fingerprint,
        )

    try:
        raw_line_text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError:
        return EvidenceTrace(
            source=source,
            event_id=event_id,
            valid=False,
            status="content_changed",
            source_file=source_file,
            byte_start=byte_start,
            byte_end=byte_end,
            expected_sha256=expected_sha256,
            actual_sha256=actual_sha256,
            raw_line=None,
            event_text=event_text,
            line_start=line_start,
            line_end=line_end,
            record_fingerprint=record_fingerprint,
        )

    return EvidenceTrace(
        source=source,
        event_id=event_id,
        valid=True,
        status="valid",
        source_file=source_file,
        byte_start=byte_start,
        byte_end=byte_end,
        expected_sha256=expected_sha256,
        actual_sha256=actual_sha256,
        raw_line=raw_line_text,
        event_text=event_text,
        line_start=line_start,
        line_end=line_end,
        record_fingerprint=record_fingerprint,
    )


def _select_event_columns(existing_cols: set[str]) -> str:
    """构造兼容旧表的 SELECT 列表，缺失的回溯列返回 NULL。"""
    select_parts = ["source", "id", "text"]
    extra_cols = (*EVIDENCE_COLUMNS, ("line_start", "INTEGER"), ("line_end", "INTEGER"), ("record_fingerprint", "TEXT"))
    for col_name, _ in extra_cols:
        if col_name in existing_cols:
            select_parts.append(col_name)
        else:
            select_parts.append(f"NULL AS {col_name}")
    return ", ".join(select_parts)


def _export_records(path, digest, source, zone, data, cache):
    key = (path,digest,source,zone)
    if cache is not None and key in cache:
        return cache[key]
    parsed = source_plugins.parse_export(Path(path),data,source,timezone_name=zone)
    result = {rec.event_id:rec for rec in parsed.records}
    if len(result)!=len(parsed.records):
        raise ValueError("消息定位不唯一")
    if cache is not None:
        if len(cache)>=4:
            cache.clear()
        cache[key] = result
    return result


def trace_event(
    db_path: str | os.PathLike[str],
    source: str,
    event_id: str, *, local_original: bool = False, export_cache=None,
) -> EvidenceTrace:
    """回溯单条事件的来源文件与原始片段，并在原文变化时标识失效且不引用错误文本。

    兼容未迁移的旧版 events 表（不会因缺少回溯列而报错）。
    """
    db_file = os.fspath(db_path)
    with closing(_sqlite_connect(db_file)) as conn, conn:
        filter_visible_events(conn)
        existing_cols = _get_table_columns(conn, "events")
        if not existing_cols:
            return EvidenceTrace(
                source=source,
                event_id=event_id,
                valid=False,
                status="not_found",
            )

        select_sql = _select_event_columns(existing_cols)
        row = conn.execute(
            f"SELECT {select_sql} FROM events WHERE source = ? AND id = ?",
            (source, event_id),
        ).fetchone()

    if row is None:
        return EvidenceTrace(
            source=source,
            event_id=event_id,
            valid=False,
            status="not_found",
        )

    (
        rec_source,
        rec_id,
        event_text,
        source_file,
        byte_start,
        byte_end,
        expected_sha256,
        line_start,
        line_end,
        record_fingerprint,
    ) = row
    if rec_source in EXPORTS:
        invalid = lambda status: EvidenceTrace(rec_source, rec_id, False, status)
        try:
            cfg = load_sources_config(db_file)
            with _open_checked(source_file) as handle:
                data = handle.read()
            if _compute_sha256(data) != expected_sha256:
                return invalid("hash_mismatch")
            zone = cfg.get("timezone_name","")
            if local_original:
                parsed = source_plugins.parse_export(Path(source_file),data,rec_source,local_original=True,timezone_name=zone)
                matches = [item for item in parsed.records if item.event_id == rec_id]
                if len(matches) != 1:
                    return invalid("record_mismatch")
                quote = matches[0].text
            else:
                records = _export_records(source_file,expected_sha256,rec_source,zone,data,export_cache)
                if rec_id not in records or records[rec_id].text != event_text:
                    return invalid("record_mismatch")
                quote = event_text
            with closing(_sqlite_connect(db_file)) as check:
                filter_visible_events(check)
                if not check.execute("SELECT 1 FROM events WHERE source=? AND id=? AND record_fingerprint=?",
                                     (source,event_id,record_fingerprint)).fetchone():
                    return invalid("authorization_changed")
            return EvidenceTrace(source,event_id,True,"verified",source_file,byte_start,byte_end,
                expected_sha256,expected_sha256,None,quote,line_start,line_end,record_fingerprint)
        except Exception:
            return invalid("source_unavailable")
    # M8.2 压缩/整文件解析插件（如 DSH .jsonl.zstd 或其他 AI JSON/MD 导出）：按整文件 SHA-256 + 单条重解析核验
    if source_file and (
        str(source_file).lower().endswith((".zstd", ".zst"))
        or (
            rec_source in {"dsh", "kimi", "qwen", "chatgpt", "deepseek_export", "doubao", "cursor", "other_ai"}
            and byte_start == 0
            and not str(source_file).lower().endswith(".jsonl")
        )
    ):
        invalid = lambda status: EvidenceTrace(rec_source, rec_id, False, status)
        try:
            with _open_checked(source_file) as handle:
                data = handle.read()
            actual_sha = _compute_sha256(data)
            if actual_sha != expected_sha256:
                return invalid("hash_mismatch")
            plugin = get_plugin(rec_source)
            if plugin is None:
                return invalid("source_unavailable")
            cache_key = ("plugin", source_file, actual_sha, rec_source)
            if export_cache is not None and cache_key in export_cache:
                rec_map = export_cache[cache_key]
            else:
                parsed = plugin.extract_records(Path(source_file))
                rec_map = {r.event_id: r.text for r in parsed.records}
                if export_cache is not None:
                    if len(export_cache) >= 8:
                        export_cache.clear()
                    export_cache[cache_key] = rec_map
            if rec_id not in rec_map or rec_map[rec_id] != event_text:
                return invalid("record_mismatch")
            return EvidenceTrace(
                source, event_id, True, "verified", source_file, byte_start, byte_end,
                expected_sha256, actual_sha, None, event_text, line_start, line_end, record_fingerprint,
            )
        except Exception:
            return invalid("source_unavailable")
    return _verify_evidence_record(
        source=rec_source,
        event_id=rec_id,
        event_text=event_text,
        source_file=source_file,
        byte_start=byte_start,
        byte_end=byte_end,
        expected_sha256=expected_sha256,
        line_start=line_start,
        line_end=line_end,
        record_fingerprint=record_fingerprint,
    )


def verify_all_events(db_path: str | os.PathLike[str]) -> list[EvidenceTrace]:
    """批量回溯并校验数据库中的所有事件，按 (source, id) 顺序返回。"""
    db_file = os.fspath(db_path)
    with closing(_sqlite_connect(db_file)) as conn, conn:
        filter_visible_events(conn)
        existing_cols = _get_table_columns(conn, "events")
        if not existing_cols:
            return []

        select_sql = _select_event_columns(existing_cols)
        rows = conn.execute(
            f"SELECT {select_sql} FROM events ORDER BY source ASC, id ASC"
        ).fetchall()

    return [trace_event(db_file,row[0],row[1]) for row in rows]


def create_mock_jsonl_files(directory: str | os.PathLike[str]) -> tuple[Path, Path]:
    """在指定目录生成模拟 Codex 与反重力两个来源的虚构 JSONL 文件。"""
    base = Path(directory)
    base.mkdir(parents=True, exist_ok=True)

    codex_path = base / "codex_events.jsonl"
    antigravity_path = base / "antigravity_events.jsonl"

    codex_records = [
        {"id": "evt-001", "source": "codex", "text": "虚构事件：初始化采集任务"},
        {"id": "evt-002", "source": "codex", "text": "虚构事件：完成增量扫描"},
    ]
    antigravity_records = [
        {"id": "evt-001", "source": "antigravity", "text": "虚构事件：反重力来源首条记录"},
        {"id": "evt-002", "source": "antigravity", "text": "虚构事件：反重力来源第二条记录"},
    ]

    with codex_path.open("w", encoding="utf-8") as f:
        for rec in codex_records:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")

    with antigravity_path.open("w", encoding="utf-8") as f:
        for rec in antigravity_records:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")

    return codex_path, antigravity_path


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp_dir:
        db_file = Path(tmp_dir) / "events.db"
        codex_file, ag_file = create_mock_jsonl_files(tmp_dir)
        res_codex = import_events(codex_file, db_file)
        res_ag = import_events(ag_file, db_file)
        print("Codex 导入结果:", res_codex)
        print("反重力导入结果:", res_ag)
        for trace in verify_all_events(db_file):
            print("证据回溯:", trace.to_dict())
