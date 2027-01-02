"""Offline SQLite query entry point with evidence verification."""

from __future__ import annotations

from contextlib import closing
from datetime import tzinfo
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
from bundled_tools import sqlite_connect as _sqlite_connect
import time
from typing import Any

from project_timeline import (
    aggregate_projects as _aggregate_projects_rows,
    build_timeline as _build_timeline_rows,
    build_timeline_entry,
    compact_project_key,
)
from smart_search import (
    _CJK_RUN_RE,
    _char_to_initial,
    _fuzzy_phonetic_key,
    _matches_source,
    build_search_index_fields,
    detect_capabilities,
    parse_query_plan,
    resolve,
    text_to_pinyin_syllables,
)
import version_diff

try:
    import collector  # type: ignore[import-not-found]
except ImportError:
    collector = None  # type: ignore[assignment]


def _get_collector() -> Any:
    """Return the collector module, importing lazily when injected at runtime."""
    if collector is not None:
        return collector
    import collector as runtime_collector  # type: ignore[import-not-found]

    return runtime_collector


def _apply_visible_events_filter(conn: sqlite3.Connection) -> None:
    """Apply collector.filter_visible_events(conn) TEMP VIEW mask if provided."""
    try:
        collector_mod = _get_collector()
    except ImportError:
        return
    filter_fn = getattr(collector_mod, "filter_visible_events", None)
    if callable(filter_fn):
        filter_fn(conn)


def _compute_data_version(db_path: str | os.PathLike[str]) -> str:
    """Compute a lightweight deterministic data version token for stale-response protection (Item 13)."""
    parts: list[str] = []
    try:
        p = Path(os.path.expanduser(os.fspath(db_path)))
        st = p.stat()
        parts.append(f"m{st.st_mtime_ns}:s{st.st_size}")
    except OSError:
        return "empty"
    try:
        with closing(_sqlite_connect(db_path)) as conn:
            tables = {
                r[0]
                for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            }
            if "events" in tables:
                ev = conn.execute("SELECT COUNT(*), COALESCE(MAX(rowid), 0) FROM main.events").fetchone()
                if ev:
                    parts.append(f"e{ev[0]}_{ev[1]}")
            if "file_versions" in tables:
                fv = conn.execute("SELECT COUNT(*), COALESCE(MAX(rowid), 0) FROM file_versions").fetchone()
                if fv:
                    parts.append(f"v{fv[0]}_{fv[1]}")
            if "import_config" in tables:
                cfg = conn.execute("SELECT MAX(updated_at) FROM import_config").fetchone()
                if cfg and cfg[0]:
                    parts.append(f"c{cfg[0]}")
    except sqlite3.Error:
        pass
    return hashlib.sha1("|".join(parts).encode("utf-8")).hexdigest()[:16]


try:
    from source_plugins import extract_text_from_verified_raw
except ImportError:
    extract_text_from_verified_raw = None  # type: ignore[assignment]


def _extract_text_from_raw_line(raw_line: Any, plugin_hint: str | None = None) -> str | None:
    """Extract verified text field from a SHA-256 verified JSONL/Markdown raw slice."""
    if not isinstance(raw_line, str) or not raw_line.strip():
        return None
    if extract_text_from_verified_raw is not None:
        extracted = extract_text_from_verified_raw(raw_line, plugin_hint=plugin_hint)
        if isinstance(extracted, str) and extracted:
            return extracted
    try:
        payload = json.loads(raw_line)
    except json.JSONDecodeError:
        return None
    if isinstance(payload, dict) and isinstance(payload.get("text"), str):
        return payload["text"]
    return None


def _parse_trace_result(
    trace_result: Any,
    fallback_text: Any,
    plugin_hint: str | None = None,
) -> tuple[bool, str | None]:
    """Extract (is_valid, quote_text) from collector.trace_event return value.

    - Strictly rejects invalid/unauthorized traces (never falls back to whole file or DB text).
    - Prefers sanitized single-record quote fields returned by collector.trace_event.
    """
    fallback = (
        fallback_text
        if isinstance(fallback_text, str)
        else (None if fallback_text is None else str(fallback_text))
    )

    if isinstance(trace_result, bool):
        return trace_result, (fallback if trace_result else None)

    if isinstance(trace_result, dict):
        valid = bool(trace_result.get("valid", False))
        if not valid:
            return False, None
        for key in ("sanitized_quote", "quote", "sanitized_text"):
            val = trace_result.get(key)
            if isinstance(val, str):
                return True, val
        raw_text = _extract_text_from_raw_line(trace_result.get("raw_line"), plugin_hint=plugin_hint)
        if raw_text is not None:
            return True, raw_text
        for key in ("text", "event_text"):
            val = trace_result.get(key)
            if isinstance(val, str):
                return True, val
        return True, fallback

    valid = bool(getattr(trace_result, "valid", False))
    if not valid:
        return False, None
    for attr in ("sanitized_quote", "quote", "sanitized_text"):
        val = getattr(trace_result, attr, None)
        if isinstance(val, str):
            return True, val
    raw_text = _extract_text_from_raw_line(getattr(trace_result, "raw_line", None), plugin_hint=plugin_hint)
    if raw_text is not None:
        return True, raw_text
    for attr in ("text", "event_text"):
        val = getattr(trace_result, attr, None)
        if isinstance(val, str):
            return True, val
    return True, fallback


def _unknown_result() -> dict[str, Any]:
    return {
        "status": "UNKNOWN",
        "ids": [],
        "evidence_valid": False,
        "quote": None,
        "question": None,
        "project": None,
        "timestamp": None,
        "timeline": [],
    }


def _display_source(source: Any) -> str:
    if isinstance(source, str) and source.strip():
        return source.strip()
    return "未知来源"


def _build_safe_disambiguation_question(
    candidates: list[tuple[str, Any, Any, str | None, str | None]],
) -> str:
    """Build an ASK question using only source, IDs, project, and timestamp, never leaking event text."""
    distinct_sources: list[str] = []
    seen_sources: set[str] = set()
    canonical_sources: set[str] = set()

    for _, source, _, _, _ in candidates:
        label = _display_source(source)
        canonical_sources.add(label.lower())
        if label not in seen_sources:
            seen_sources.add(label)
            distinct_sources.append(label)

    options: list[str] = []
    for idx, (uid, source, raw_id, proj_name, ts_iso) in enumerate(candidates, start=1):
        meta_parts: list[str] = []
        if proj_name:
            meta_parts.append(f"项目:{proj_name}")
        if ts_iso:
            meta_parts.append(f"时间:{ts_iso}")
        meta_suffix = f" [{' / '.join(meta_parts)}]" if meta_parts else ""
        options.append(f"{idx}. 来源「{_display_source(source)}」编号 {raw_id} (id={uid}){meta_suffix}")
    options_text = "；".join(options)

    if len(canonical_sources) > 1:
        sources_text = "、".join(distinct_sources)
        return (
            f"找到 {len(candidates)} 条匹配记录，分别来自不同来源（{sources_text}），"
            f"请确认您要找哪一个来源和编号：{options_text}"
        )

    source_desc = " / ".join(distinct_sources)
    return (
        f"在来源「{source_desc}」下找到 {len(candidates)} 条匹配记录，"
        f"请确认您要找哪一个编号：{options_text}"
    )


def _split_uid(uid: str) -> tuple[str, str] | None:
    """Parse 'source:id' identifier strictly without guessing."""
    if not isinstance(uid, str):
        return None
    cleaned = uid.strip()
    if ":" not in cleaned:
        return None
    source, raw_id = cleaned.split(":", 1)
    if not source or not raw_id:
        return None
    return source, raw_id


def _select_events_sql(conn: sqlite3.Connection, *, table_alias: str | None = None) -> str:
    cols = {row[1] for row in conn.execute("PRAGMA table_info(events)").fetchall()}
    prefix = f"{table_alias}." if table_alias else ""
    parts = [f"{prefix}source", f"{prefix}id", f"{prefix}text"]
    for opt_col in ("title", "cwd", "timestamp", "project", "plugin", "source_file"):
        parts.append(f"{prefix}{opt_col}" if opt_col in cols else f"NULL AS {opt_col}")
    return ", ".join(parts)


def _row_dict_from_db_tuple(
    db_row: tuple[Any, ...],
) -> tuple[dict[str, Any], str]:
    source, raw_id, text, title, cwd, timestamp, project = db_row[:7]
    plugin = db_row[7] if len(db_row) > 7 else None
    source_file = db_row[8] if len(db_row) > 8 else None
    uid = f"{source}:{raw_id}"
    name_text = text if isinstance(text, str) else ("" if text is None else str(text))
    row_dict: dict[str, Any] = {
        "id": uid,
        "raw_id": str(raw_id),
        "source": source,
        "name": name_text,
    }
    if isinstance(title, str) and title.strip():
        row_dict["title"] = title
    if isinstance(cwd, str) and cwd.strip():
        row_dict["cwd"] = cwd
    if timestamp is not None and str(timestamp).strip():
        row_dict["timestamp"] = timestamp
    if isinstance(project, str) and project.strip():
        row_dict["project"] = project
    if isinstance(plugin, str) and plugin.strip():
        row_dict["plugin"] = plugin
    if isinstance(source_file, str) and source_file.strip():
        row_dict["source_file"] = source_file
    return row_dict, uid


def _load_file_version_rows(
    db_path: str | os.PathLike[str],
) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    """若 SQLite 中存在 file_versions 表，加载版本摘要与版本号用于融合检索（与 M4-C 解耦）。"""
    rows: list[dict[str, Any]] = []
    fv_meta_by_uid: dict[str, dict[str, Any]] = {}
    try:
        with closing(_sqlite_connect(db_path)) as conn:
            tbl = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='file_versions'"
            ).fetchone()
            if tbl is None:
                return rows, fv_meta_by_uid
            conn.row_factory = sqlite3.Row
            db_rows = conn.execute("SELECT * FROM file_versions").fetchall()
    except sqlite3.OperationalError:
        return rows, fv_meta_by_uid

    for r in db_rows:
        rec = dict(r)
        search_row = version_diff.build_file_version_search_row(rec)
        uid = str(search_row["id"])
        rows.append(search_row)
        fv_meta_by_uid[uid] = {
            "record": rec,
            "search_row": search_row,
        }
    return rows, fv_meta_by_uid


def _verify_file_version_evidence(fv_entry: dict[str, Any]) -> tuple[bool, str | None]:
    """实时校验 file_versions 候选的原始快照或内容 SHA-256，篡改或缺失时严格拒答。"""
    rec = fv_entry["record"]
    expected_sha = str(
        rec.get("sha256") or rec.get("content_sha256") or rec.get("raw_sha256") or ""
    ).strip().lower()
    if not expected_sha:
        return False, None

    file_path = str(
        rec.get("file_path")
        or rec.get("original_path")
        or rec.get("source_file")
        or rec.get("path")
        or ""
    ).strip()
    filename = str(rec.get("filename") or (Path(file_path).name if file_path else "version")).strip()

    raw_bytes: bytes | None = None
    # 1. 优先读取显式快照文件路径（snapshot_path / blob_path / backup_path）
    for path_key in ("snapshot_path", "blob_path", "backup_path"):
        sp = rec.get(path_key)
        if isinstance(sp, str) and sp.strip():
            p = Path(os.path.expanduser(sp.strip()))
            if not p.is_file():
                return False, None
            raw_bytes = p.read_bytes()
            break

    # 2. 其次读取内联内容（content_blob / content）
    if raw_bytes is None:
        for blob_key in ("content_blob", "content"):
            blob = rec.get(blob_key)
            if isinstance(blob, (bytes, bytearray)):
                raw_bytes = bytes(blob)
                break
            if isinstance(blob, str):
                raw_bytes = blob.encode("utf-8")
                break

    # 3. 最后兜底校验原始文件路径
    if raw_bytes is None and file_path:
        p = Path(os.path.expanduser(file_path))
        if not p.is_file():
            return False, None
        raw_bytes = p.read_bytes()

    if raw_bytes is None:
        return False, None

    actual_sha = hashlib.sha256(raw_bytes).hexdigest().lower()
    if actual_sha != expected_sha:
        return False, None

    preview_info = version_diff.preview_file_version(raw_bytes, filename, max_chars=2000)
    ver_no = (
        rec.get("version_no")
        if rec.get("version_no") is not None
        else (rec.get("version_number") if rec.get("version_number") is not None else rec.get("version"))
    )
    ver_prefix = f"[{filename} 第{ver_no}版] " if ver_no is not None else f"[{filename}] "
    quote_body = preview_info.get("preview") or str(rec.get("summary") or "")
    return True, f"{ver_prefix}{quote_body}"


def _load_event_rows(
    db_path: str | os.PathLike[str],
    *,
    include_file_versions: bool = True,
) -> tuple[
    list[dict[str, Any]],
    dict[str, tuple[Any, Any, Any, dict[str, Any]]],
    dict[str, dict[str, Any]],
] | None:
    events_ok = False
    db_rows: list[tuple[Any, ...]] = []
    try:
        with closing(_sqlite_connect(db_path)) as conn:
            tbl = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='events'"
            ).fetchone()
            if tbl is not None:
                _apply_visible_events_filter(conn)
                select_cols = _select_events_sql(conn)
                db_rows = conn.execute(f"SELECT {select_cols} FROM events").fetchall()
                events_ok = True
    except sqlite3.OperationalError:
        return None

    rows: list[dict[str, Any]] = []
    meta_by_uid: dict[str, tuple[Any, Any, Any, dict[str, Any]]] = {}
    for db_row in db_rows:
        row_dict, uid = _row_dict_from_db_tuple(db_row)
        rows.append(row_dict)
        meta_by_uid[uid] = (db_row[0], db_row[1], db_row[2], row_dict)

    fv_meta_by_uid: dict[str, dict[str, Any]] = {}
    if include_file_versions:
        fv_rows, fv_meta_by_uid = _load_file_version_rows(db_path)
        rows.extend(fv_rows)

    if not events_ok and not fv_meta_by_uid:
        return None
    return rows, meta_by_uid, fv_meta_by_uid


def select_id(
    db_path: str | os.PathLike[str],
    uid: str,
    *,
    target_tz: tzinfo | None = None,
    request_seq: int | None = None,
    data_version: str | None = None,
) -> dict[str, Any]:
    """Resolve an explicit 'source:id' selection and re-verify its raw evidence.

    - Applies collector.filter_visible_events(conn) TEMP VIEW mask before reading events.
    - Re-runs collector.trace_event(db_path, source, raw_id) on every call.
    - Returns FOUND with verified quote only when evidence_valid is True.
    - Returns UNKNOWN (never leaking quote) if record is missing, unauthorized, or evidence fails.
    """
    t0 = time.perf_counter()
    dv = data_version or _compute_data_version(db_path)

    def _decorate(res: dict[str, Any], *, verify_ms: float = 0.0) -> dict[str, Any]:
        total_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        out = dict(res)
        out["data_version"] = dv
        out["selected_id"] = uid.strip() if isinstance(uid, str) else None
        out["timing_ms"] = {
            "local_ms": total_ms,
            "fts_ms": 0.0,
            "resolve_ms": 0.0,
            "verify_ms": round(verify_ms, 2),
            "hit": out.get("status") in ("FOUND", "ASK"),
        }
        if request_seq is not None:
            out["request_seq"] = request_seq
        return out

    parsed = _split_uid(uid)
    if parsed is None:
        return _decorate(_unknown_result())

    source, raw_id = parsed
    try:
        with closing(_sqlite_connect(db_path)) as conn:
            tbl = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='events'"
            ).fetchone()
            row = None
            if tbl is not None:
                _apply_visible_events_filter(conn)
                select_cols = _select_events_sql(conn)
                row = conn.execute(
                    f"SELECT {select_cols} FROM events WHERE source = ? AND id = ?",
                    (source, raw_id),
                ).fetchone()
    except sqlite3.OperationalError:
        return _decorate(_unknown_result())

    if row is None:
        # 兼容从 file_versions 表按 'source:version_id' 复核
        _, fv_meta_by_uid = _load_file_version_rows(db_path)
        fv_entry = fv_meta_by_uid.get(uid.strip())
        if fv_entry is None:
            return _decorate(_unknown_result())
        tv0 = time.perf_counter()
        is_valid, quote_text = _verify_file_version_evidence(fv_entry)
        verify_ms = (time.perf_counter() - tv0) * 1000.0
        if is_valid and quote_text is not None:
            entry = build_timeline_entry(fv_entry["search_row"], target_tz=target_tz)
            return _decorate(
                {
                    "status": "FOUND",
                    "ids": [str(fv_entry["search_row"]["id"])],
                    "evidence_valid": True,
                    "quote": quote_text,
                    "question": None,
                    "project": entry["project"],
                    "timestamp": entry["timestamp"],
                    "timeline": [entry],
                },
                verify_ms=verify_ms,
            )
        return _decorate(_unknown_result(), verify_ms=verify_ms)

    rec_source, rec_id, db_text = row[0], row[1], row[2]
    row_dict, full_uid = _row_dict_from_db_tuple(row)
    collector_mod = _get_collector()
    tv0 = time.perf_counter()
    trace_result = collector_mod.trace_event(db_path, rec_source, rec_id)
    is_valid, quote_text = _parse_trace_result(trace_result, db_text, plugin_hint=row_dict.get("plugin"))
    verify_ms = (time.perf_counter() - tv0) * 1000.0

    if is_valid and quote_text is not None:
        entry = build_timeline_entry(row_dict, target_tz=target_tz)
        return _decorate(
            {
                "status": "FOUND",
                "ids": [full_uid],
                "evidence_valid": True,
                "quote": quote_text,
                "question": None,
                "project": entry["project"],
                "timestamp": entry["timestamp"],
                "timeline": [entry],
            },
            verify_ms=verify_ms,
        )

    return _decorate(_unknown_result(), verify_ms=verify_ms)


_FTS_SCHEMA_VERSION = "m6_fts5_trigram_v1"
_TIER2_CANDIDATE_LIMIT = 150


def _fts_quote(term: str) -> str:
    """将任意文本安全包装为 FTS5 短语字面量，防止标点/运算符触发语法错误。"""
    return '"' + term.replace('"', '""') + '"'


def _ensure_search_index(conn: sqlite3.Connection) -> bool:
    """按需构建并增量同步 SQLite 常规索引与 FTS5 trigram 预筛选索引。

    兼容旧版 M1/M2/M5 数据库与只读挂载库：若数据库只读或当前 SQLite 不支持 FTS5，
    静默返回 False 并回退至全表加载路径，绝不报错中断。
    """
    try:
        tbl = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='events'"
        ).fetchone()
        if tbl is None:
            return False

        ev_cnt_row = conn.execute(
            "SELECT COUNT(*), COALESCE(MAX(rowid), 0) FROM main.events"
        ).fetchone()
        ev_cnt = int(ev_cnt_row[0]) if ev_cnt_row else 0
        ev_max = int(ev_cnt_row[1]) if ev_cnt_row else 0
        expected_state = f"{_FTS_SCHEMA_VERSION}:{ev_cnt}:{ev_max}"

        # 快速路径：索引表与元数据表均存在且同步标记完全一致（< 0.1ms）
        meta_tbl = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='events_fts_meta'"
        ).fetchone()
        fts_tbl = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='events_fts_v1'"
        ).fetchone()
        if meta_tbl is not None and fts_tbl is not None:
            state_row = conn.execute(
                "SELECT value FROM events_fts_meta WHERE key = 'sync_state'"
            ).fetchone()
            if state_row is not None and state_row[0] == expected_state:
                return True

        # 需要初始化或增量同步（始终基于 main.events，撤权后保留隐藏脱敏索引）
        conn.execute("CREATE INDEX IF NOT EXISTS main.idx_events_source ON events(source)")
        conn.execute("CREATE INDEX IF NOT EXISTS main.idx_events_id ON events(id)")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS events_fts_meta (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE VIRTUAL TABLE IF NOT EXISTS events_fts_v1 USING fts5(
                content_norm,
                pinyin_full,
                pinyin_init,
                phonetic_fuzzy,
                tokenize='trigram'
            )
            """
        )
        conn.execute(
            """
            CREATE TRIGGER IF NOT EXISTS trg_events_fts_ad
            AFTER DELETE ON events
            BEGIN
                DELETE FROM events_fts_v1 WHERE rowid = OLD.rowid;
                DELETE FROM events_fts_meta WHERE key = 'sync_state';
            END
            """
        )
        conn.execute(
            """
            CREATE TRIGGER IF NOT EXISTS trg_events_fts_au
            AFTER UPDATE ON events
            BEGIN
                DELETE FROM events_fts_v1 WHERE rowid = OLD.rowid;
                DELETE FROM events_fts_meta WHERE key = 'sync_state';
            END
            """
        )

        ver_row = conn.execute(
            "SELECT value FROM events_fts_meta WHERE key = 'schema_version'"
        ).fetchone()
        if ver_row is None or ver_row[0] != _FTS_SCHEMA_VERSION:
            conn.execute("DELETE FROM events_fts_v1")
            conn.execute(
                "INSERT OR REPLACE INTO events_fts_meta (key, value) VALUES ('schema_version', ?)",
                (_FTS_SCHEMA_VERSION,),
            )

        if ev_cnt == 0:
            conn.execute("DELETE FROM events_fts_v1")
            conn.execute(
                "INSERT OR REPLACE INTO events_fts_meta (key, value) VALUES ('sync_state', ?)",
                (expected_state,),
            )
            conn.commit()
            return True

        fts_cnt_row = conn.execute(
            "SELECT COUNT(*), COALESCE(MAX(rowid), 0) FROM events_fts_v1"
        ).fetchone()
        fts_cnt = int(fts_cnt_row[0]) if fts_cnt_row else 0
        fts_max = int(fts_cnt_row[1]) if fts_cnt_row else 0

        select_cols = _select_events_sql(conn)
        if fts_cnt == 0:
            to_index = conn.execute(f"SELECT rowid, {select_cols} FROM main.events").fetchall()
        elif fts_cnt < ev_cnt and fts_max < ev_max:
            # 优先走 O(Δ) 尾部增量写入
            to_index = conn.execute(
                f"SELECT rowid, {select_cols} FROM main.events WHERE rowid > ?",
                (fts_max,),
            ).fetchall()
            if fts_cnt + len(to_index) != ev_cnt:
                # 若中间存在被修改/删除后补齐的缺口，则按差集对齐
                conn.execute(
                    "DELETE FROM events_fts_v1 WHERE rowid NOT IN (SELECT rowid FROM main.events)"
                )
                to_index = conn.execute(
                    f"SELECT rowid, {select_cols} FROM main.events WHERE rowid NOT IN (SELECT rowid FROM events_fts_v1)"
                ).fetchall()
        else:
            conn.execute(
                "DELETE FROM events_fts_v1 WHERE rowid NOT IN (SELECT rowid FROM main.events)"
            )
            to_index = conn.execute(
                f"SELECT rowid, {select_cols} FROM main.events WHERE rowid NOT IN (SELECT rowid FROM events_fts_v1)"
            ).fetchall()

        if to_index:
            batch: list[tuple[int, str, str, str, str]] = []
            for full_row in to_index:
                rid = int(full_row[0])
                row_dict, _ = _row_dict_from_db_tuple(full_row[1:])
                c_norm, py_full, py_init, ph_fuzzy = build_search_index_fields(row_dict)
                batch.append((rid, c_norm, py_full, py_init, ph_fuzzy))
            conn.executemany(
                """
                INSERT OR REPLACE INTO events_fts_v1 (
                    rowid, content_norm, pinyin_full, pinyin_init, phonetic_fuzzy
                ) VALUES (?, ?, ?, ?, ?)
                """,
                batch,
            )

        conn.execute(
            "INSERT OR REPLACE INTO events_fts_meta (key, value) VALUES ('sync_state', ?)",
            (expected_state,),
        )
        conn.commit()
        return True
    except sqlite3.Error:
        return False


def ensure_search_index_for_db(db_path: str | os.PathLike[str]) -> bool:
    """为指定 SQLite 数据库显式构建或增量同步 FTS5 + 常规检索索引。"""
    try:
        with closing(_sqlite_connect(db_path)) as conn:
            return _ensure_search_index(conn)
    except sqlite3.Error:
        return False


def _fetch_events_by_rowids(
    conn: sqlite3.Connection,
    select_cols: str,
    rowids: list[int],
    *,
    allowed_sources: list[str] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, tuple[Any, Any, Any, dict[str, Any]]]]:
    """按候选 rowid 批量精确拉取可见 events 行（兼容 TEMP VIEW 遮蔽未授权行）。"""
    if not rowids:
        return [], {}
    rows: list[dict[str, Any]] = []
    meta_by_uid: dict[str, tuple[Any, Any, Any, dict[str, Any]]] = {}
    unique_rids = list(dict.fromkeys(rowids))
    chunk_size = 500
    for i in range(0, len(unique_rids), chunk_size):
        chunk = unique_rids[i : i + chunk_size]
        placeholders = ",".join("?" for _ in chunk)
        params: list[Any] = list(chunk)
        sql = (
            f"SELECT {select_cols} FROM events v "
            f"INNER JOIN main.events m ON v.source = m.source AND v.id = m.id "
            f"WHERE m.rowid IN ({placeholders})"
        )
        if allowed_sources:
            src_ph = ",".join("?" for _ in allowed_sources)
            sql += f" AND v.source IN ({src_ph})"
            params.extend(allowed_sources)
        sql += " ORDER BY m.rowid ASC"
        for db_row in conn.execute(sql, params).fetchall():
            row_dict, uid = _row_dict_from_db_tuple(db_row)
            rows.append(row_dict)
            meta_by_uid[uid] = (db_row[0], db_row[1], db_row[2], row_dict)
    return rows, meta_by_uid


def _fts_query_rowids(
    conn: sqlite3.Connection,
    match_expr: str,
    *,
    limit: int | None = None,
    order_by_bm25: bool = False,
) -> list[int]:
    if not match_expr.strip():
        return []
    sql = "SELECT rowid FROM events_fts_v1 WHERE events_fts_v1 MATCH ?"
    if order_by_bm25:
        sql += " ORDER BY bm25(events_fts_v1)"
    if limit is not None and limit > 0:
        sql += f" LIMIT {int(limit)}"
    try:
        return [int(r[0]) for r in conn.execute(sql, (match_expr,)).fetchall()]
    except sqlite3.OperationalError:
        return []


def _prefilter_tier1_rowids(
    conn: sqlite3.Connection,
    plan: dict[str, Any],
    allowed_sources: list[str] | None,
) -> list[int] | None:
    """Tier-1 确定性词法 / ID / 来源 / 项目 / 跨字段组合的 SQLite FTS5 + 索引预筛选。

    返回候选 rowid 列表；若遇到无法用索引安全裁剪的极端查询返回 None 以回退全表扫描。
    """
    id_filters: list[str] = plan["id_filters"]
    kw: str = plan["kw"]
    primary_kw: str = plan["primary_kw"]
    synonym_variants: list[str] = plan["synonym_variants"]
    token_units: list[tuple[str, ...]] = plan["token_units"]
    version_constraints: list[str] = plan["version_constraints"]
    vs_primary: str = plan["vs_primary"]
    vs_synonyms: list[str] = plan["vs_synonyms"]
    target_project_key: str | None = plan["target_project_key"]
    kw_project_key: str | None = plan["kw_project_key"]

    # 1. 显式 ID 过滤：直接走 idx_events_id / 主键，并受 TEMP VIEW 可见性约束
    if id_filters:
        lowered_ids = list(dict.fromkeys(fid.strip().lower() for fid in id_filters if fid.strip()))
        if not lowered_ids:
            return []
        ph = ",".join("?" for _ in lowered_ids)
        sql = (
            "SELECT m.rowid FROM events v "
            "INNER JOIN main.events m ON v.source = m.source AND v.id = m.id "
            f"WHERE (lower(v.id) IN ({ph}) OR lower(v.source || ':' || v.id) IN ({ph}))"
        )
        params: list[Any] = [*lowered_ids, *lowered_ids]
        if allowed_sources:
            src_ph = ",".join("?" for _ in allowed_sources)
            sql += f" AND v.source IN ({src_ph})"
            params.extend(allowed_sources)
        return [int(r[0]) for r in conn.execute(sql, params).fetchall()]

    # 2. 无关键词，仅有 source / project / version 过滤
    if not kw:
        if target_project_key is not None:
            proj_terms = [
                t
                for t in (
                    target_project_key.replace("_", " "),
                    compact_project_key(target_project_key),
                )
                if t
            ]
            rids: list[int] = []
            for pt in proj_terms:
                if len(pt) >= 3:
                    rids.extend(_fts_query_rowids(conn, f"content_norm : {_fts_quote(pt)}"))
                else:
                    rids.extend(
                        int(r[0])
                        for r in conn.execute(
                            "SELECT rowid FROM events_fts_v1 WHERE instr(content_norm, ?) > 0",
                            (pt,),
                        ).fetchall()
                    )
            return list(dict.fromkeys(rids))
        if allowed_sources:
            src_ph = ",".join("?" for _ in allowed_sources)
            return [
                int(r[0])
                for r in conn.execute(
                    "SELECT m.rowid FROM events v "
                    "INNER JOIN main.events m ON v.source = m.source AND v.id = m.id "
                    f"WHERE v.source IN ({src_ph})",
                    allowed_sources,
                ).fetchall()
            ]
        return None

    # 3. 有关键词：构造精确短语 / 同义词 / 多词 AND / 跨字段组合的 FTS5 预筛
    rids_acc: list[int] = []
    exact_terms: list[str] = []
    for cand in (primary_kw, *synonym_variants, vs_primary, *vs_synonyms):
        if isinstance(cand, str) and cand.strip() and cand not in exact_terms:
            exact_terms.append(cand.strip())
    if kw_project_key:
        for pk_cand in (kw_project_key.replace("_", " "), compact_project_key(kw_project_key)):
            if pk_cand and pk_cand not in exact_terms:
                exact_terms.append(pk_cand)

    long_exact = [t for t in exact_terms if len(t) >= 3]
    short_exact = [t for t in exact_terms if 0 < len(t) < 3]

    if long_exact:
        or_expr = " OR ".join(f"content_norm : {_fts_quote(t)}" for t in long_exact)
        rids_acc.extend(_fts_query_rowids(conn, or_expr))

    if short_exact:
        for st in short_exact:
            rids_acc.extend(
                int(r[0])
                for r in conn.execute(
                    "SELECT rowid FROM events_fts_v1 WHERE instr(content_norm, ?) > 0",
                    (st,),
                ).fetchall()
            )

    # 多词组合查询（例如“晨光咖啡馆 手冲”）
    if len(token_units) > 1:
        unit_clauses: list[str] = []
        for unit in token_units:
            long_aliases = [a for a in unit if len(a) >= 3]
            if long_aliases:
                if len(long_aliases) == 1:
                    unit_clauses.append(f"content_norm : {_fts_quote(long_aliases[0])}")
                else:
                    unit_clauses.append(
                        "(" + " OR ".join(f"content_norm : {_fts_quote(a)}" for a in long_aliases) + ")"
                    )
        if unit_clauses:
            rids_acc.extend(_fts_query_rowids(conn, " AND ".join(unit_clauses)))
        else:
            # 全部词元均为 1-2 字短词，取首个词元走 C 层 instr 预筛
            first_aliases = [a for a in token_units[0] if a]
            for fa in first_aliases:
                rids_acc.extend(
                    int(r[0])
                    for r in conn.execute(
                        "SELECT rowid FROM events_fts_v1 WHERE instr(content_norm, ?) > 0",
                        (fa,),
                    ).fetchall()
                )

    # 跨字段无空格连写兜底（例如“晨光咖啡馆手冲”）：当完整短语 0 命中时，用首部 3-gram 召回锚点候选
    if not rids_acc and len(primary_kw) >= 4:
        head3 = primary_kw[:3]
        tail3 = primary_kw[-3:]
        clauses = [f"content_norm : {_fts_quote(head3)}"]
        if tail3 != head3:
            clauses.append(f"content_norm : {_fts_quote(tail3)}")
        rids_acc.extend(
            _fts_query_rowids(
                conn,
                " OR ".join(clauses),
                limit=_TIER2_CANDIDATE_LIMIT,
                order_by_bm25=True,
            )
        )

    # 纯版本号查询（如“第2版”）兜底
    if not rids_acc and version_constraints and not vs_primary:
        for ver in version_constraints:
            rids_acc.extend(
                int(r[0])
                for r in conn.execute(
                    "SELECT rowid FROM events_fts_v1 WHERE instr(content_norm, ?) > 0",
                    (ver,),
                ).fetchall()
            )

    return list(dict.fromkeys(rids_acc))


def _prefilter_tier2_rowids(
    conn: sqlite3.Connection,
    plan: dict[str, Any],
) -> list[int]:
    """Tier-2 拼音全拼 / 拼音首字母 / 中文同音近音错字 / 英文拼写错字的 FTS5 候选预筛选。"""
    primary_kw: str = plan["primary_kw"]
    synonym_variants: list[str] = plan["synonym_variants"]
    if not primary_kw:
        return []

    rids_acc: list[int] = []
    kw_candidates = [primary_kw, *synonym_variants]

    for kw in kw_candidates:
        kw_clean = kw.replace(" ", "")
        if not kw_clean:
            continue

        # 路径 A：纯 ASCII 字母查询（全拼、拼音首字母、英文拼写容错）
        if re.fullmatch(r"[a-z]+", kw_clean):
            if len(kw_clean) >= 3:
                exact_py_expr = (
                    f"pinyin_full : {_fts_quote(kw_clean)} OR pinyin_init : {_fts_quote(kw_clean)}"
                )
                rids_acc.extend(_fts_query_rowids(conn, exact_py_expr, limit=_TIER2_CANDIDATE_LIMIT))

                # 英文拼写错字 / 全拼容错（len >= 4）：提取 3-gram 用 OR + bm25 召回 Top-K
                if len(kw_clean) >= 4:
                    grams = list(
                        dict.fromkeys(kw_clean[i : i + 3] for i in range(len(kw_clean) - 2))
                    )[:8]
                    if grams:
                        or_content = " OR ".join(f"content_norm : {_fts_quote(g)}" for g in grams)
                        rids_acc.extend(
                            _fts_query_rowids(
                                conn,
                                or_content,
                                limit=_TIER2_CANDIDATE_LIMIT,
                                order_by_bm25=True,
                            )
                        )
                        if len(kw_clean) >= 7:
                            or_py = " OR ".join(f"pinyin_full : {_fts_quote(g)}" for g in grams)
                            rids_acc.extend(
                                _fts_query_rowids(
                                    conn,
                                    or_py,
                                    limit=_TIER2_CANDIDATE_LIMIT,
                                    order_by_bm25=True,
                                )
                            )
            elif len(kw_clean) == 2:
                rids_acc.extend(
                    int(r[0])
                    for r in conn.execute(
                        "SELECT rowid FROM events_fts_v1 WHERE instr(pinyin_init, ?) > 0 LIMIT ?",
                        (kw_clean, _TIER2_CANDIDATE_LIMIT),
                    ).fetchall()
                )

        # 路径 B：含汉字查询（同音错字 / 近音错字 / 1 字形近或编辑距离容错）
        kw_cjk_runs = _CJK_RUN_RE.findall(kw)
        if kw_cjk_runs:
            q_han = "".join(kw_cjk_runs)
            if len(q_han) >= 2:
                q_syls = text_to_pinyin_syllables(q_han)
                ascii_syls = [s for s in q_syls if s.isascii()]
                q_py_full = "".join(ascii_syls)
                q_py_fuzzy = "".join(_fuzzy_phonetic_key(s) for s in ascii_syls)
                q_py_init = "".join(_char_to_initial(ch) for ch in q_han)

                clauses: list[str] = []
                if len(q_py_full) >= 3:
                    clauses.append(f"pinyin_full : {_fts_quote(q_py_full)}")
                if len(q_py_fuzzy) >= 3:
                    clauses.append(f"phonetic_fuzzy : {_fts_quote(q_py_fuzzy)}")
                if len(q_py_init) >= 3:
                    clauses.append(f"pinyin_init : {_fts_quote(q_py_init)}")

                if clauses:
                    rids_acc.extend(
                        _fts_query_rowids(
                            conn,
                            " OR ".join(clauses),
                            limit=_TIER2_CANDIDATE_LIMIT,
                            order_by_bm25=True,
                        )
                    )
                elif q_py_full:
                    rids_acc.extend(
                        int(r[0])
                        for r in conn.execute(
                            "SELECT rowid FROM events_fts_v1 WHERE instr(pinyin_full, ?) > 0 LIMIT ?",
                            (q_py_full, _TIER2_CANDIDATE_LIMIT),
                        ).fetchall()
                    )

                # 长度 >= 3 时补充首尾汉字 3-gram 召回（覆盖非同音单字错字，如“海风航远”->“海风航运”）
                if len(q_han) >= 4:
                    cjk_grams = list(
                        dict.fromkeys(q_han[i : i + 3] for i in range(len(q_han) - 2))
                    )[:6]
                    if cjk_grams:
                        or_cjk = " OR ".join(f"content_norm : {_fts_quote(g)}" for g in cjk_grams)
                        rids_acc.extend(
                            _fts_query_rowids(
                                conn,
                                or_cjk,
                                limit=_TIER2_CANDIDATE_LIMIT,
                                order_by_bm25=True,
                            )
                        )

    return list(dict.fromkeys(rids_acc))


def _query_via_fts_index(
    db_path: str | os.PathLike[str],
    q: str,
    *,
    project: str | None = None,
    source: str | None = None,
    order: str | None = None,
    target_tz: tzinfo | None = None,
    include_file_versions: bool = True,
) -> tuple[
    dict[str, Any],
    dict[str, tuple[Any, Any, Any, dict[str, Any]]],
    dict[str, dict[str, Any]],
    float,
    float,
] | None:
    """使用 SQLite FTS5 + 索引预筛选并裁剪候选集后执行 smart_search.resolve()。

    FTS5 索引构建使用 main.events，读取 events 前调用 collector.filter_visible_events(conn) 遮蔽未授权记录。
    若数据库不可用/只读无法建索引/查询无法安全裁剪，返回 None 以无缝回退至全表路径。
    """
    try:
        t_fts0 = time.perf_counter()
        with closing(_sqlite_connect(db_path)) as conn:
            if not _ensure_search_index(conn):
                return None

            _apply_visible_events_filter(conn)
            select_cols = _select_events_sql(conn, table_alias="v")
            distinct_sources = [
                str(r[0])
                for r in conn.execute("SELECT DISTINCT source FROM events").fetchall()
                if r[0] is not None
            ]
            plan = parse_query_plan(
                q,
                project=project,
                source=source,
                known_sources=distinct_sources,
            )
            if plan["is_empty"]:
                fts_ms = (time.perf_counter() - t_fts0) * 1000.0
                return (
                    {
                        "status": "UNKNOWN",
                        "ids": [],
                        "question": None,
                        "quote": None,
                        "evidence_valid": False,
                        "evidence": [],
                        "project": None,
                        "timestamp": None,
                        "timeline": [],
                    },
                    {},
                    {},
                    fts_ms,
                    0.0,
                )

            source_groups = plan["source_groups"]
            allowed_sources: list[str] | None = None
            if source_groups:
                allowed_sources = [
                    s for s in distinct_sources if _matches_source(s, source_groups)
                ]

            fv_rows: list[dict[str, Any]] = []
            fv_meta_by_uid: dict[str, dict[str, Any]] = {}
            if include_file_versions:
                fv_rows, fv_meta_by_uid = _load_file_version_rows(db_path)

            # 如果指定了来源约束但 events 中无任何匹配来源，仍需检查 file_versions
            if source_groups and allowed_sources == []:
                fts_ms = (time.perf_counter() - t_fts0) * 1000.0
                if not fv_rows:
                    return (
                        {
                            "status": "UNKNOWN",
                            "ids": [],
                            "question": None,
                            "quote": None,
                            "evidence_valid": False,
                            "evidence": [],
                            "project": None,
                            "timestamp": None,
                            "timeline": [],
                        },
                        {},
                        fv_meta_by_uid,
                        fts_ms,
                        0.0,
                    )
                t_res0 = time.perf_counter()
                resolved = resolve(
                    q,
                    fv_rows,
                    project=project,
                    source=source,
                    order=order,
                    target_tz=target_tz,
                )
                resolve_ms = (time.perf_counter() - t_res0) * 1000.0
                return resolved, {}, fv_meta_by_uid, fts_ms, resolve_ms

            # Tier-1 预筛选
            t1_rids = _prefilter_tier1_rowids(conn, plan, allowed_sources)
            if t1_rids is None:
                return None

            ev_rows, meta_by_uid = _fetch_events_by_rowids(
                conn,
                select_cols,
                t1_rids,
                allowed_sources=allowed_sources,
            )
            fts_ms = (time.perf_counter() - t_fts0) * 1000.0
            resolve_ms = 0.0
            combined_rows = [*ev_rows, *fv_rows] if fv_rows else ev_rows
            if combined_rows:
                t_res0 = time.perf_counter()
                resolved = resolve(
                    q,
                    combined_rows,
                    project=project,
                    source=source,
                    order=order,
                    target_tz=target_tz,
                )
                resolve_ms += (time.perf_counter() - t_res0) * 1000.0
                if resolved.get("status") != "UNKNOWN" and resolved.get("ids"):
                    return resolved, meta_by_uid, fv_meta_by_uid, fts_ms, resolve_ms

            # Tier-2 预筛选（仅当有关键词且 Tier-1 未命中时触发）
            if plan["kw"]:
                t_fts2 = time.perf_counter()
                t2_rids = _prefilter_tier2_rowids(conn, plan)
                if t2_rids:
                    ev_rows_t2, meta_t2 = _fetch_events_by_rowids(
                        conn,
                        select_cols,
                        t2_rids,
                        allowed_sources=allowed_sources,
                    )
                    fts_ms += (time.perf_counter() - t_fts2) * 1000.0
                    combined_t2 = [*ev_rows_t2, *fv_rows] if fv_rows else ev_rows_t2
                    if combined_t2:
                        t_res2 = time.perf_counter()
                        resolved_t2 = resolve(
                            q,
                            combined_t2,
                            project=project,
                            source=source,
                            order=order,
                            target_tz=target_tz,
                        )
                        resolve_ms += (time.perf_counter() - t_res2) * 1000.0
                        return resolved_t2, meta_t2, fv_meta_by_uid, fts_ms, resolve_ms
                else:
                    fts_ms += (time.perf_counter() - t_fts2) * 1000.0

            return (
                {
                    "status": "UNKNOWN",
                    "ids": [],
                    "question": None,
                    "quote": None,
                    "evidence_valid": False,
                    "evidence": [],
                    "project": None,
                    "timestamp": None,
                    "timeline": [],
                },
                {},
                fv_meta_by_uid,
                fts_ms,
                resolve_ms,
            )
    except sqlite3.OperationalError:
        return None


def query(
    db_path: str | os.PathLike[str],
    q: str,
    selected_id: str | None = None,
    *,
    project: str | None = None,
    source: str | None = None,
    order: str | None = None,
    target_tz: tzinfo | None = None,
    enable_vector: bool = False,
    embed_fn: Any = None,
    vector_threshold: float = 0.72,
    include_file_versions: bool = True,
    use_fts_index: bool = True,
    request_seq: int | None = None,
    data_version: str | None = None,
) -> dict[str, Any]:
    """Query SQLite events (and optional file_versions), resolve candidates, and verify evidence."""
    if isinstance(selected_id, str) and selected_id.strip():
        return select_id(
            db_path,
            selected_id,
            target_tz=target_tz,
            request_seq=request_seq,
            data_version=data_version,
        )

    t0 = time.perf_counter()
    dv = data_version or _compute_data_version(db_path)
    fts_ms = 0.0
    resolve_ms = 0.0
    verify_ms = 0.0

    def _finalize(res: dict[str, Any]) -> dict[str, Any]:
        total_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        out = dict(res)
        out["data_version"] = dv
        out["project_filter"] = project
        out["source_filter"] = source
        out["selected_id"] = None
        out["timing_ms"] = {
            "local_ms": total_ms,
            "fts_ms": round(fts_ms, 2),
            "resolve_ms": round(resolve_ms, 2),
            "verify_ms": round(verify_ms, 2),
            "hit": out.get("status") in ("FOUND", "ASK"),
        }
        if request_seq is not None:
            out["request_seq"] = request_seq
        return out

    resolved: dict[str, Any] | None = None
    meta_by_uid: dict[str, tuple[Any, Any, Any, dict[str, Any]]] = {}
    fv_meta_by_uid: dict[str, dict[str, Any]] = {}

    if use_fts_index:
        indexed_out = _query_via_fts_index(
            db_path,
            q,
            project=project,
            source=source,
            order=order,
            target_tz=target_tz,
            include_file_versions=include_file_versions,
        )
        if indexed_out is not None:
            resolved, meta_by_uid, fv_meta_by_uid, fts_ms, resolve_ms = indexed_out
            # 若显式开启向量召回且词法/拼音预筛选均未命中，回退全量集合交由 Tier-3 向量召回
            if (
                (enable_vector or embed_fn is not None)
                and resolved.get("status") == "UNKNOWN"
            ):
                resolved = None

    if resolved is None:
        loaded = _load_event_rows(db_path, include_file_versions=include_file_versions)
        if loaded is None:
            return _finalize(_unknown_result())
        rows, meta_by_uid, fv_meta_by_uid = loaded

        t_res0 = time.perf_counter()
        resolved = resolve(
            q,
            rows,
            project=project,
            source=source,
            order=order,
            target_tz=target_tz,
            enable_vector=enable_vector,
            embed_fn=embed_fn,
            vector_threshold=vector_threshold,
        )
        resolve_ms += (time.perf_counter() - t_res0) * 1000.0
    matched_ids: list[str] = list(resolved.get("ids", []))
    timeline: list[dict[str, Any]] = list(resolved.get("timeline", []))
    resolved_project = resolved.get("project")
    resolved_timestamp = resolved.get("timestamp")

    if not matched_ids or resolved.get("status") == "UNKNOWN":
        return _finalize(_unknown_result())

    collector_mod = _get_collector()
    verifications: list[tuple[str, bool, str | None]] = []
    tv0 = time.perf_counter()
    for uid in matched_ids:
        if uid in meta_by_uid:
            rec_source, raw_id, db_text, row_dict = meta_by_uid[uid]
            trace_result = collector_mod.trace_event(db_path, rec_source, raw_id)
            is_valid, quote_text = _parse_trace_result(trace_result, db_text, plugin_hint=row_dict.get("plugin"))
            verifications.append((uid, is_valid, quote_text))
        elif uid in fv_meta_by_uid:
            is_valid, quote_text = _verify_file_version_evidence(fv_meta_by_uid[uid])
            verifications.append((uid, is_valid, quote_text))
        else:
            verify_ms = (time.perf_counter() - tv0) * 1000.0
            return _finalize(_unknown_result())
    verify_ms = (time.perf_counter() - tv0) * 1000.0

    valid_count = sum(1 for _, is_valid, _ in verifications if is_valid)

    # Unique match from resolve
    if len(matched_ids) == 1:
        uid, is_valid, quote_text = verifications[0]
        if is_valid and quote_text is not None:
            return _finalize(
                {
                    "status": "FOUND",
                    "ids": [uid],
                    "evidence_valid": True,
                    "quote": quote_text,
                    "question": None,
                    "project": resolved_project,
                    "timestamp": resolved_timestamp,
                    "timeline": timeline,
                }
            )
        return _finalize(_unknown_result())

    # Multiple candidates from resolve: never auto-collapse into a single FOUND match,
    # and never include event text in the disambiguation question.
    if valid_count == 0:
        return _finalize(_unknown_result())

    timeline_by_uid = {str(item.get("id")): item for item in timeline}
    candidate_refs: list[tuple[str, Any, Any, str | None, str | None]] = []
    for uid in matched_ids:
        if uid in meta_by_uid:
            src, raw_id, _, _ = meta_by_uid[uid]
        else:
            srow = fv_meta_by_uid[uid]["search_row"]
            src, raw_id = srow.get("source"), srow.get("raw_id")
        tl_item = timeline_by_uid.get(uid, {})
        candidate_refs.append((uid, src, raw_id, tl_item.get("project"), tl_item.get("timestamp")))

    return _finalize(
        {
            "status": "ASK",
            "ids": matched_ids,
            "evidence_valid": valid_count == len(matched_ids),
            "quote": None,
            "question": _build_safe_disambiguation_question(candidate_refs),
            "project": resolved_project,
            "timestamp": resolved_timestamp,
            "timeline": timeline,
        }
    )


def project_timeline(
    db_path: str | os.PathLike[str],
    *,
    project: str | None = None,
    source: str | None = None,
    order: str = "desc",
    target_tz: tzinfo | None = None,
) -> list[dict[str, Any]]:
    """按项目与来源筛选并返回安全时间线列表（不含未校验正文）。"""
    loaded = _load_event_rows(db_path)
    if loaded is None:
        return []
    rows, _, _ = loaded
    return _build_timeline_rows(
        rows,
        project=project,
        source=source,
        order=order,
        target_tz=target_tz,
    )


def aggregate_projects(
    db_path: str | os.PathLike[str],
    *,
    order: str = "desc",
    include_unassigned: bool = False,
    target_tz: tzinfo | None = None,
) -> list[dict[str, Any]]:
    """返回本地库的跨来源逻辑项目聚合视图（不含未校验正文）。"""
    loaded = _load_event_rows(db_path)
    if loaded is None:
        return []
    rows, _, _ = loaded
    return _aggregate_projects_rows(
        rows,
        order=order,
        include_unassigned=include_unassigned,
        target_tz=target_tz,
    )
