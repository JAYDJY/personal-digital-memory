#!/usr/bin/env python3
"""个人数字记忆 M3 标准只读 MCP 服务（JSON-RPC 2.0 over stdio，纯 Python 标准库）。

安全与隐私红线：
1. 严格只读：仅暴露 memory_list_projects / memory_search / memory_get_evidence / memory_timeline
   四个只读查询工具，绝不提供任何写、删、改文件或改配置的工具。
2. 严格按项目粒度授权：每次调用实时从本地 SQLite 读取 mcp_config（enabled 默认 false，
   allowed_projects 默认空列表 []）。当服务关闭或查询未授权项目时明确拒绝，绝不回退扩大到全库。
3. 原文证据强校验：所有原文引用均实时回溯原始文件字节范围并复核 SHA-256，篡改或缺失一律拒答。
"""

from __future__ import annotations

import argparse
from contextlib import closing
import json
import os
import sqlite3
from bundled_tools import sqlite_connect as _sqlite_connect
import sys
from pathlib import Path
from typing import Any, BinaryIO, Sequence

# 确保从任意工作目录启动都能导入同目录后端模块
_BACKEND_DIR = str(Path(__file__).resolve().parent)
if _BACKEND_DIR not in sys.path:
    sys.path.insert(0, _BACKEND_DIR)

import collector  # noqa: E402
import offline  # noqa: E402
from project_timeline import (  # noqa: E402
    build_timeline_entry,
    canonical_project_key,
    extract_project_info,
    project_keys_match,
)
from smart_search import resolve as smart_resolve  # noqa: E402

SERVER_NAME = "personal-digital-memory-mcp"
SERVER_VERSION = "0.3.0"
DEFAULT_PROTOCOL_VERSION = "2024-11-05"
SUPPORTED_PROTOCOL_VERSIONS = frozenset({"2024-11-05", "2025-03-26", "2025-06-18"})

# JSON-RPC 2.0 标准错误码
JSONRPC_PARSE_ERROR = -32700
JSONRPC_INVALID_REQUEST = -32600
JSONRPC_METHOD_NOT_FOUND = -32601
JSONRPC_INVALID_PARAMS = -32602
JSONRPC_INTERNAL_ERROR = -32603

_READONLY_ANNOTATIONS: dict[str, Any] = {
    "readOnlyHint": True,
    "destructiveHint": False,
    "idempotentHint": True,
    "openWorldHint": False,
}

TOOL_DEFINITIONS: tuple[dict[str, Any], ...] = (
    {
        "name": "memory_list_projects",
        "description": "仅返回用户已显式授权给 MCP 共享的项目列表（只读，不含任何未授权项目）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "order": {
                    "type": "string",
                    "enum": ["desc", "asc"],
                    "description": "可选：项目按最新活动时间排序方向，默认 desc。",
                }
            },
            "additionalProperties": False,
        },
        "annotations": _READONLY_ANNOTATIONS,
    },
    {
        "name": "memory_search",
        "description": (
            "在已授权项目范围内执行离线检索并实时校验原文证据，严格返回 "
            "status、ids、question、quote、evidence_valid、project、timestamp。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "自然中文或英文检索词（当提供 id 复核时可留空）。",
                },
                "project": {
                    "type": "string",
                    "description": "可选：限定在指定已授权项目内检索；若指定未授权项目将被明确拒绝。",
                },
                "id": {
                    "type": "string",
                    "description": "可选：在 ASK 后按 '来源:编号' 精确复核某条已授权记录的原文证据。",
                },
                "order": {
                    "type": "string",
                    "enum": ["desc", "asc"],
                    "description": "可选：时间线排序方向。",
                },
            },
            "additionalProperties": False,
        },
        "annotations": _READONLY_ANNOTATIONS,
    },
    {
        "name": "memory_get_evidence",
        "description": "按记录 id（格式 '来源:编号'）校验已授权记录的原始文件字节范围与 SHA-256 后返回原文引用。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "id": {
                    "type": "string",
                    "description": "记录唯一标识，格式为 '来源:编号'（例如 'Codex:1'）。",
                }
            },
            "required": ["id"],
            "additionalProperties": False,
        },
        "annotations": _READONLY_ANNOTATIONS,
    },
    {
        "name": "memory_timeline",
        "description": "返回指定已授权项目的正序或倒序时间线，并实时校验每条记录的原文证据。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {
                    "type": "string",
                    "description": "必填：已授权的逻辑项目名或别名；未授权或省略将被明确拒绝。",
                },
                "order": {
                    "type": "string",
                    "enum": ["desc", "asc"],
                    "description": "可选：时间线排序方向，desc 为倒序，asc 为正序，默认 desc。",
                },
                "source": {
                    "type": "string",
                    "description": "可选：按来源筛选（如 Codex / Antigravity）。",
                },
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 500,
                    "description": "可选：返回条数上限，默认 50。",
                },
                "offset": {
                    "type": "integer",
                    "minimum": 0,
                    "description": "可选：分页偏移，默认 0。",
                },
            },
            "required": ["project"],
            "additionalProperties": False,
        },
        "annotations": _READONLY_ANNOTATIONS,
    },
)

TOOL_NAMES: frozenset[str] = frozenset(t["name"] for t in TOOL_DEFINITIONS)


def _open_readonly_sqlite(db_path: Path) -> sqlite3.Connection | None:
    """以只读 URI 模式打开 SQLite，确保 MCP 服务绝不写入或建表。"""
    if not db_path.is_file() or db_path.stat().st_size == 0:
        return None
    uri = f"file:{db_path.resolve().as_posix()}?mode=ro"
    try:
        return _sqlite_connect(uri, uri=True)
    except sqlite3.Error:
        return None


def _load_all_rows_readonly(
    db_path: Path,
) -> tuple[list[dict[str, Any]], dict[str, tuple[Any, Any, Any, dict[str, Any]]]] | None:
    conn = _open_readonly_sqlite(db_path)
    if conn is None:
        return None
    try:
        with closing(conn):
            collector.filter_visible_events(conn)
            select_cols = offline._select_events_sql(conn)
            db_rows = conn.execute(f"SELECT {select_cols} FROM events").fetchall()
    except sqlite3.OperationalError:
        return None

    rows: list[dict[str, Any]] = []
    meta_by_uid: dict[str, tuple[Any, Any, Any, dict[str, Any]]] = {}
    for db_row in db_rows:
        row_dict, uid = offline._row_dict_from_db_tuple(db_row)
        rows.append(row_dict)
        meta_by_uid[uid] = (db_row[0], db_row[1], db_row[2], row_dict)
    return rows, meta_by_uid


def _lookup_single_row_readonly(
    db_path: Path,
    source: str,
    raw_id: str,
) -> tuple[Any, Any, Any, dict[str, Any], str] | None:
    conn = _open_readonly_sqlite(db_path)
    if conn is None:
        return None
    try:
        with closing(conn):
            collector.filter_visible_events(conn)
            select_cols = offline._select_events_sql(conn)
            row = conn.execute(
                f"SELECT {select_cols} FROM events WHERE source = ? AND id = ?",
                (source, raw_id),
            ).fetchone()
    except sqlite3.OperationalError:
        return None
    if row is None:
        return None
    row_dict, uid = offline._row_dict_from_db_tuple(row)
    return row[0], row[1], row[2], row_dict, uid


def _row_path_for_auth(row_dict: dict[str, Any]) -> str | None:
    """提取记录用于根目录授权判定的真实路径（优先 cwd，其次 source_file）。"""
    for key in ("cwd", "source_file"):
        val = row_dict.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return None


def _is_row_authorized(row_dict: dict[str, Any], allowed_projects: list[str]) -> bool:
    """严格判断单条记录的真实项目标识及根目录是否在已授权白名单中。"""
    if not allowed_projects:
        return False
    row_path = _row_path_for_auth(row_dict)
    raw_proj = row_dict.get("project")
    if isinstance(raw_proj, str) and raw_proj.strip():
        return collector.is_project_authorized(raw_proj.strip(), allowed_projects, row_path=row_path)
    pinfo = extract_project_info(row_dict)
    if pinfo.project:
        return collector.is_project_authorized(pinfo.project, allowed_projects, row_path=row_path)
    return collector.is_project_authorized(None, allowed_projects, row_path=row_path)


def _row_matches_project(row_dict: dict[str, Any], target_project: str) -> bool:
    """严格判断单条记录是否属于指定的授权项目（支持 <project>@<root> 根目录绑定）。"""
    row_path = _row_path_for_auth(row_dict)
    raw_proj = row_dict.get("project")
    label = raw_proj.strip() if isinstance(raw_proj, str) and raw_proj.strip() else extract_project_info(row_dict).project
    return collector.is_project_authorized(label, [target_project], row_path=row_path)


def _make_tool_result(payload: dict[str, Any], *, is_error: bool = False) -> dict[str, Any]:
    """按 MCP 规范构造 tools/call 返回结构。"""
    from source_plugins import redact_sensitive_text
    def scrub(value):
        if isinstance(value,dict):
            return {k:scrub(v) for k,v in value.items()}
        if isinstance(value,list):
            return [scrub(v) for v in value]
        return redact_sensitive_text(value) if isinstance(value,str) else value
    payload = scrub(payload)
    return {
        "content": [
            {
                "type": "text",
                "text": json.dumps(payload, ensure_ascii=False),
            }
        ],
        "structuredContent": payload,
        "isError": bool(is_error),
    }


def _empty_search_payload(
    *,
    ok: bool = True,
    error_code: str | None = None,
    error: str | None = None,
) -> dict[str, Any]:
    data: dict[str, Any] = {
        "ok": ok,
        "status": "UNKNOWN",
        "ids": [],
        "question": None,
        "quote": None,
        "evidence_valid": False,
        "project": None,
        "timestamp": None,
        "timeline": [],
    }
    if error_code is not None:
        data["error_code"] = error_code
    if error is not None:
        data["error"] = error
    return data


class ReadOnlyMCPServer:
    """个人数字记忆只读 MCP 服务核心处理器。"""

    def __init__(
        self,
        db_path: str | os.PathLike[str],
        *,
        cli_allowed_projects: Sequence[str] | None = None,
    ) -> None:
        self.db_path = Path(os.path.expanduser(os.fspath(db_path))).resolve()
        self.cli_allowed_projects = [
            p.strip() for p in (cli_allowed_projects or []) if isinstance(p, str) and p.strip()
        ]
        self.initialized = False

    def _load_auth_config(self) -> tuple[bool, list[str]]:
        cfg = collector.load_mcp_config(self.db_path)
        enabled = bool(cfg.get("enabled", False))
        db_allowed = list(cfg.get("allowed_projects", []))
        if not self.cli_allowed_projects:
            return enabled, db_allowed
        # 若启动命令额外传了 --allow-project，仅作为与 SQLite 白名单的交集收紧，绝不放宽授权边界
        narrowed = [
            proj
            for proj in db_allowed
            if collector.is_project_authorized(proj, self.cli_allowed_projects)
        ]
        return enabled, narrowed

    def _tool_memory_list_projects(self, arguments: dict[str, Any]) -> dict[str, Any]:
        enabled, allowed_projects = self._load_auth_config()
        if not enabled:
            return _make_tool_result(
                {
                    "ok": False,
                    "error_code": "MCP_DISABLED",
                    "error": "MCP 共享服务当前已关闭，请在本地授权设置中开启后再查询。",
                    "projects": [],
                },
                is_error=True,
            )

        if not allowed_projects:
            return _make_tool_result(
                {
                    "ok": True,
                    "allowed_projects": [],
                    "projects": [],
                },
                is_error=False,
            )

        order = str(arguments.get("order") or "desc").strip().lower()
        if order not in ("asc", "desc"):
            order = "desc"

        aggregated = offline.aggregate_projects(self.db_path, order=order, include_unassigned=False)
        authorized_projects: list[dict[str, Any]] = []
        seen_keys: set[str] = set()

        for item in aggregated:
            proj_name = item.get("project")
            proj_key = item.get("project_key")
            if not collector.is_project_authorized(proj_name, allowed_projects, project_key=proj_key):
                continue
            dedup_key = str(proj_key or proj_name or "").lower()
            if dedup_key in seen_keys:
                continue
            seen_keys.add(dedup_key)
            authorized_projects.append(
                {
                    "project": proj_name,
                    "project_key": proj_key,
                    "sources": list(item.get("sources", [])),
                    "record_count": int(item.get("record_count", 0)),
                    "earliest_timestamp": item.get("earliest_timestamp"),
                    "latest_timestamp": item.get("latest_timestamp"),
                }
            )

        return _make_tool_result(
            {
                "ok": True,
                "allowed_projects": allowed_projects,
                "projects": authorized_projects,
            },
            is_error=False,
        )

    def _tool_memory_search(self, arguments: dict[str, Any]) -> dict[str, Any]:
        enabled, allowed_projects = self._load_auth_config()
        if not enabled:
            return _make_tool_result(
                _empty_search_payload(
                    ok=False,
                    error_code="MCP_DISABLED",
                    error="MCP 共享服务当前已关闭，拒绝检索。",
                ),
                is_error=True,
            )

        if not allowed_projects:
            return _make_tool_result(
                _empty_search_payload(
                    ok=False,
                    error_code="NO_AUTHORIZED_PROJECTS",
                    error="当前未授权任何项目给 MCP 共享，拒绝检索（绝不回退全库）。",
                ),
                is_error=True,
            )

        raw_project = arguments.get("project")
        project_filter: str | None = None
        if raw_project is not None:
            if not isinstance(raw_project, str):
                return _make_tool_result(
                    _empty_search_payload(
                        ok=False,
                        error_code="INVALID_PROJECT",
                        error="参数 project 必须为字符串。",
                    ),
                    is_error=True,
                )
            cleaned_proj = raw_project.strip()
            if cleaned_proj:
                if cleaned_proj.lower() in ("all", "*", "全部", "全部项目"):
                    return _make_tool_result(
                        _empty_search_payload(
                            ok=False,
                            error_code="PROJECT_NOT_AUTHORIZED",
                            error="不允许使用通配符绕过项目级授权。",
                        ),
                        is_error=True,
                    )
                if not collector.is_project_authorized(cleaned_proj, allowed_projects):
                    return _make_tool_result(
                        _empty_search_payload(
                            ok=False,
                            error_code="PROJECT_NOT_AUTHORIZED",
                            error=f"项目「{cleaned_proj}」未在 MCP 授权白名单中，拒绝访问且绝不回退全库。",
                        ),
                        is_error=True,
                    )
                project_filter = cleaned_proj

        raw_selected_id = arguments.get("id")
        if isinstance(raw_selected_id, str) and raw_selected_id.strip():
            parsed = offline._split_uid(raw_selected_id.strip())
            if parsed is None:
                return _make_tool_result(_empty_search_payload(ok=True), is_error=False)
            src, rid = parsed
            found = _lookup_single_row_readonly(self.db_path, src, rid)
            if found is None:
                return _make_tool_result(_empty_search_payload(ok=True), is_error=False)
            rec_source, rec_id, db_text, row_dict, full_uid = found
            if not _is_row_authorized(row_dict, allowed_projects):
                return _make_tool_result(
                    _empty_search_payload(
                        ok=False,
                        error_code="PROJECT_NOT_AUTHORIZED",
                        error="目标记录所属项目未授权给 MCP 共享，拒绝访问。",
                    ),
                    is_error=True,
                )
            if project_filter is not None and not _row_matches_project(row_dict, project_filter):
                return _make_tool_result(
                    _empty_search_payload(
                        ok=False,
                        error_code="PROJECT_NOT_AUTHORIZED",
                        error=f"目标记录不属于指定的已授权项目「{project_filter}」。",
                    ),
                    is_error=True,
                )

            trace_result = collector.trace_event(self.db_path, rec_source, rec_id)
            is_valid, quote_text = offline._parse_trace_result(
                trace_result,
                db_text,
                plugin_hint=row_dict.get("plugin"),
            )
            if is_valid and quote_text is not None:
                entry = build_timeline_entry(row_dict)
                return _make_tool_result(
                    {
                        "ok": True,
                        "status": "FOUND",
                        "ids": [full_uid],
                        "question": None,
                        "quote": quote_text,
                        "evidence_valid": True,
                        "project": entry["project"],
                        "timestamp": entry["timestamp"],
                        "timeline": [entry],
                    },
                    is_error=False,
                )
            return _make_tool_result(_empty_search_payload(ok=True), is_error=False)

        raw_query = arguments.get("query", "")
        if not isinstance(raw_query, str):
            return _make_tool_result(
                _empty_search_payload(
                    ok=False,
                    error_code="INVALID_QUERY",
                    error="参数 query 必须为字符串。",
                ),
                is_error=True,
            )
        query_text = raw_query.strip()
        if not query_text and project_filter is None:
            return _make_tool_result(_empty_search_payload(ok=True), is_error=False)

        order_val = arguments.get("order")
        order = str(order_val).strip().lower() if isinstance(order_val, str) and order_val.strip() else None
        if order not in (None, "asc", "desc"):
            order = None

        loaded = _load_all_rows_readonly(self.db_path)
        if loaded is None:
            return _make_tool_result(_empty_search_payload(ok=True), is_error=False)
        all_rows, meta_by_uid = loaded

        # 核心红线：在进入 smart_search.resolve 之前硬过滤出已授权项目子集，
        # 确保未授权项目的任何信息绝不会进入检索引擎、得分排序或 ASK 消歧问题。
        authorized_rows = [
            row for row in all_rows
            if _is_row_authorized(row, allowed_projects)
            and (project_filter is None or _row_matches_project(row, project_filter))
        ]
        if not authorized_rows:
            return _make_tool_result(_empty_search_payload(ok=True), is_error=False)

        resolved = smart_resolve(query_text, authorized_rows, project=project_filter, order=order)
        matched_ids: list[str] = list(resolved.get("ids", []))
        timeline: list[dict[str, Any]] = list(resolved.get("timeline", []))
        resolved_project = resolved.get("project")
        resolved_timestamp = resolved.get("timestamp")

        if not matched_ids or resolved.get("status") == "UNKNOWN":
            return _make_tool_result(_empty_search_payload(ok=True), is_error=False)

        verifications: list[tuple[str, bool, str | None]] = []
        for uid in matched_ids:
            if uid not in meta_by_uid:
                return _make_tool_result(_empty_search_payload(ok=True), is_error=False)
            source, raw_id, db_text, row_dict = meta_by_uid[uid]
            # 二次防御性授权复核
            if not _is_row_authorized(row_dict, allowed_projects):
                return _make_tool_result(_empty_search_payload(ok=True), is_error=False)
            trace_result = collector.trace_event(self.db_path, source, raw_id)
            is_valid, quote_text = offline._parse_trace_result(
                trace_result,
                db_text,
                plugin_hint=row_dict.get("plugin"),
            )
            verifications.append((uid, is_valid, quote_text))

        valid_count = sum(1 for _, is_valid, _ in verifications if is_valid)

        if len(matched_ids) == 1:
            uid, is_valid, quote_text = verifications[0]
            if is_valid and quote_text is not None:
                return _make_tool_result(
                    {
                        "ok": True,
                        "status": "FOUND",
                        "ids": [uid],
                        "question": None,
                        "quote": quote_text,
                        "evidence_valid": True,
                        "project": resolved_project,
                        "timestamp": resolved_timestamp,
                        "timeline": timeline,
                    },
                    is_error=False,
                )
            return _make_tool_result(_empty_search_payload(ok=True), is_error=False)

        if valid_count == 0:
            return _make_tool_result(_empty_search_payload(ok=True), is_error=False)

        timeline_by_uid = {str(item.get("id")): item for item in timeline}
        candidate_refs: list[tuple[str, Any, Any, str | None, str | None]] = []
        for uid in matched_ids:
            src, raw_id, _, _ = meta_by_uid[uid]
            tl_item = timeline_by_uid.get(uid, {})
            candidate_refs.append((uid, src, raw_id, tl_item.get("project"), tl_item.get("timestamp")))

        return _make_tool_result(
            {
                "ok": True,
                "status": "ASK",
                "ids": matched_ids,
                "question": offline._build_safe_disambiguation_question(candidate_refs),
                "quote": None,
                "evidence_valid": valid_count == len(matched_ids),
                "project": resolved_project,
                "timestamp": resolved_timestamp,
                "timeline": timeline,
            },
            is_error=False,
        )

    def _tool_memory_get_evidence(self, arguments: dict[str, Any]) -> dict[str, Any]:
        enabled, allowed_projects = self._load_auth_config()
        if not enabled:
            return _make_tool_result(
                {
                    "ok": False,
                    "error_code": "MCP_DISABLED",
                    "error": "MCP 共享服务当前已关闭，拒绝读取证据。",
                    "evidence_valid": False,
                    "quote": None,
                },
                is_error=True,
            )

        if not allowed_projects:
            return _make_tool_result(
                {
                    "ok": False,
                    "error_code": "NO_AUTHORIZED_PROJECTS",
                    "error": "当前未授权任何项目给 MCP 共享，拒绝读取证据。",
                    "evidence_valid": False,
                    "quote": None,
                },
                is_error=True,
            )

        raw_id_arg = arguments.get("id")
        if not isinstance(raw_id_arg, str) or not raw_id_arg.strip():
            return _make_tool_result(
                {
                    "ok": False,
                    "error_code": "INVALID_ID",
                    "error": "必须提供格式为 '来源:编号' 的 id 参数。",
                    "evidence_valid": False,
                    "quote": None,
                },
                is_error=True,
            )

        parsed = offline._split_uid(raw_id_arg.strip())
        if parsed is None:
            return _make_tool_result(
                {
                    "ok": False,
                    "error_code": "INVALID_ID",
                    "error": f"无效的记录 id 格式：{raw_id_arg}（应为 '来源:编号'）。",
                    "evidence_valid": False,
                    "quote": None,
                },
                is_error=True,
            )

        source, event_id = parsed
        found = _lookup_single_row_readonly(self.db_path, source, event_id)
        if found is None:
            return _make_tool_result(
                {
                    "ok": False,
                    "id": raw_id_arg.strip(),
                    "status": "not_found",
                    "evidence_valid": False,
                    "quote": None,
                },
                is_error=False,
            )

        rec_source, rec_id, db_text, row_dict, full_uid = found
        if not _is_row_authorized(row_dict, allowed_projects):
            return _make_tool_result(
                {
                    "ok": False,
                    "error_code": "PROJECT_NOT_AUTHORIZED",
                    "error": "目标记录所属项目未授权给 MCP 共享，拒绝读取原文。",
                    "evidence_valid": False,
                    "quote": None,
                },
                is_error=True,
            )

        entry = build_timeline_entry(row_dict)
        trace = collector.trace_event(self.db_path, rec_source, rec_id)
        is_valid, quote_text = offline._parse_trace_result(
            trace,
            db_text,
            plugin_hint=row_dict.get("plugin"),
        )

        if is_valid and quote_text is not None:
            return _make_tool_result(
                {
                    "ok": True,
                    "id": full_uid,
                    "source": rec_source,
                    "project": entry["project"],
                    "timestamp": entry["timestamp"],
                    "evidence_valid": True,
                    "status": trace.status,
                    "quote": quote_text,
                    "source_file": None if rec_source in collector.EXPORTS else trace.source_file,
                    "byte_start": trace.byte_start,
                    "byte_end": trace.byte_end,
                    "line_start": trace.line_start,
                    "line_end": trace.line_end,
                    "sha256": trace.actual_sha256,
                },
                is_error=False,
            )

        return _make_tool_result(
            {
                "ok": False,
                "id": full_uid,
                "source": rec_source,
                "project": entry["project"],
                "timestamp": entry["timestamp"],
                "evidence_valid": False,
                "status": trace.status,
                "quote": None,
                "error_code": "EVIDENCE_INVALID",
                "error": "原始证据校验失败（文件缺失或内容已被篡改），已严格拒绝引用。",
            },
            is_error=False,
        )

    def _tool_memory_timeline(self, arguments: dict[str, Any]) -> dict[str, Any]:
        enabled, allowed_projects = self._load_auth_config()
        if not enabled:
            return _make_tool_result(
                {
                    "ok": False,
                    "error_code": "MCP_DISABLED",
                    "error": "MCP 共享服务当前已关闭，拒绝读取时间线。",
                    "items": [],
                },
                is_error=True,
            )

        if not allowed_projects:
            return _make_tool_result(
                {
                    "ok": False,
                    "error_code": "NO_AUTHORIZED_PROJECTS",
                    "error": "当前未授权任何项目给 MCP 共享，拒绝读取时间线。",
                    "items": [],
                },
                is_error=True,
            )

        raw_project = arguments.get("project")
        if not isinstance(raw_project, str) or not raw_project.strip():
            return _make_tool_result(
                {
                    "ok": False,
                    "error_code": "PROJECT_REQUIRED",
                    "error": "必须指定已授权的项目名（project），绝不回退返回全库时间线。",
                    "items": [],
                },
                is_error=True,
            )

        project_clean = raw_project.strip()
        if project_clean.lower() in ("all", "*", "全部", "全部项目"):
            return _make_tool_result(
                {
                    "ok": False,
                    "error_code": "PROJECT_NOT_AUTHORIZED",
                    "error": "不允许使用通配符查询全库时间线，请指定具体已授权项目。",
                    "items": [],
                },
                is_error=True,
            )

        if not collector.is_project_authorized(project_clean, allowed_projects):
            return _make_tool_result(
                {
                    "ok": False,
                    "error_code": "PROJECT_NOT_AUTHORIZED",
                    "error": f"项目「{project_clean}」未在 MCP 授权白名单中，拒绝访问。",
                    "items": [],
                },
                is_error=True,
            )

        order = str(arguments.get("order") or "desc").strip().lower()
        if order not in ("asc", "desc"):
            order = "desc"

        raw_source = arguments.get("source")
        source_filter = raw_source.strip() if isinstance(raw_source, str) and raw_source.strip() else None

        try:
            limit = int(arguments.get("limit", 50))
        except (TypeError, ValueError):
            limit = 50
        try:
            offset = int(arguments.get("offset", 0))
        except (TypeError, ValueError):
            offset = 0

        tl = collector.get_timeline(
            self.db_path,
            project=project_clean,
            source=source_filter,
            order=order,
            limit=limit,
            offset=offset,
            verify_evidence=True,
        )

        # 二次防御性过滤：确保每一条返回的条目都严格属于已授权项目
        safe_items = [
            item
            for item in tl.get("items", [])
            if collector.is_project_authorized(
                item.get("project"),
                allowed_projects,
                project_key=item.get("project_key"),
            )
        ]

        return _make_tool_result(
            {
                "ok": True,
                "project": project_clean,
                "order": order,
                "total": len(safe_items) if offset == 0 and len(safe_items) < limit else int(tl.get("total", len(safe_items))),
                "items": safe_items,
            },
            is_error=False,
        )

    def handle_message(self, message: Any) -> dict[str, Any] | None:
        """处理单条 JSON-RPC 2.0 消息；通知类消息返回 None（不回包）。"""
        if not isinstance(message, dict):
            return self._error_response(None, JSONRPC_INVALID_REQUEST, "Invalid Request: expected JSON object")

        has_id = "id" in message
        req_id = message.get("id")
        if message.get("jsonrpc") != "2.0" or not isinstance(message.get("method"), str):
            return self._error_response(req_id if has_id else None, JSONRPC_INVALID_REQUEST, "Invalid JSON-RPC 2.0 Request")

        method: str = message["method"]
        params = message.get("params")
        if params is None:
            params = {}
        elif not isinstance(params, dict):
            if not has_id:
                return None
            return self._error_response(req_id, JSONRPC_INVALID_PARAMS, "Invalid params: expected object")

        # 通知消息（无 id）：按 JSON-RPC 2.0 规范静默处理不回复
        if not has_id:
            if method == "notifications/initialized":
                self.initialized = True
            return None

        if method == "initialize":
            client_version = params.get("protocolVersion")
            negotiated = (
                client_version
                if isinstance(client_version, str) and client_version in SUPPORTED_PROTOCOL_VERSIONS
                else DEFAULT_PROTOCOL_VERSION
            )
            return self._result_response(
                req_id,
                {
                    "protocolVersion": negotiated,
                    "capabilities": {
                        "tools": {
                            "listChanged": False,
                        }
                    },
                    "serverInfo": {
                        "name": SERVER_NAME,
                        "version": SERVER_VERSION,
                    },
                    "instructions": (
                        "个人数字记忆只读 MCP 服务：仅返回用户已授权项目的可追溯原文证据，"
                        "不支持任何写入、删除或配置修改操作。"
                    ),
                },
            )

        if method == "ping":
            return self._result_response(req_id, {})

        if method == "tools/list":
            return self._result_response(req_id, {"tools": list(TOOL_DEFINITIONS)})

        if method == "tools/call":
            tool_name = params.get("name")
            arguments = params.get("arguments", {})
            if not isinstance(tool_name, str) or not tool_name.strip():
                return self._error_response(req_id, JSONRPC_INVALID_PARAMS, "Missing required tool name")
            if arguments is None:
                arguments = {}
            if not isinstance(arguments, dict):
                return self._error_response(req_id, JSONRPC_INVALID_PARAMS, "Tool arguments must be an object")

            if tool_name not in TOOL_NAMES:
                return self._error_response(
                    req_id,
                    JSONRPC_INVALID_PARAMS,
                    f"Unknown or forbidden tool: {tool_name} (read-only server)",
                )

            try:
                if tool_name == "memory_list_projects":
                    res = self._tool_memory_list_projects(arguments)
                elif tool_name == "memory_search":
                    res = self._tool_memory_search(arguments)
                elif tool_name == "memory_get_evidence":
                    res = self._tool_memory_get_evidence(arguments)
                elif tool_name == "memory_timeline":
                    res = self._tool_memory_timeline(arguments)
                else:
                    return self._error_response(req_id, JSONRPC_INVALID_PARAMS, f"Unknown tool: {tool_name}")
            except Exception as exc:
                return self._error_response(req_id, JSONRPC_INTERNAL_ERROR, f"Internal error: {exc}")

            return self._result_response(req_id, res)

        return self._error_response(req_id, JSONRPC_METHOD_NOT_FOUND, f"Method not found: {method}")

    @staticmethod
    def _result_response(req_id: Any, result: dict[str, Any]) -> dict[str, Any]:
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": result,
        }

    @staticmethod
    def _error_response(req_id: Any, code: int, message: str) -> dict[str, Any]:
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {
                "code": code,
                "message": message,
            },
        }


def _read_next_message(stream: BinaryIO) -> tuple[bytes | None, str]:
    """从 stdin 读取下一条 MCP 消息，自动支持标准 NDJSON 与 Content-Length 帧头。"""
    while True:
        first_line = stream.readline()
        if not first_line:
            return None, "ndjson"
        if first_line in (b"\r\n", b"\n"):
            continue

        lower = first_line.lower()
        if lower.startswith(b"content-length:"):
            try:
                content_length = int(first_line.split(b":", 1)[1].strip())
            except ValueError:
                return b"", "content_length"
            # 消费其余 header 直到空行
            while True:
                hdr = stream.readline()
                if not hdr or hdr in (b"\r\n", b"\n"):
                    break
            body = stream.read(content_length)
            return body, "content_length"

        return first_line.strip(), "ndjson"


def _write_message(stream: BinaryIO, payload: dict[str, Any], framing: str) -> None:
    encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if framing == "content_length":
        header = f"Content-Length: {len(encoded)}\r\n\r\n".encode("ascii")
        stream.write(header + encoded)
    else:
        stream.write(encoded + b"\n")
    stream.flush()


def serve_stdio(
    db_path: str | os.PathLike[str],
    *,
    in_stream: BinaryIO | None = None,
    out_stream: BinaryIO | None = None,
    cli_allowed_projects: Sequence[str] | None = None,
) -> int:
    """启动标准 MCP JSON-RPC 2.0 over stdio 事件循环。"""
    server = ReadOnlyMCPServer(db_path, cli_allowed_projects=cli_allowed_projects)
    reader = in_stream if in_stream is not None else sys.stdin.buffer
    writer = out_stream if out_stream is not None else sys.stdout.buffer

    while True:
        raw_bytes, framing = _read_next_message(reader)
        if raw_bytes is None:
            break
        if not raw_bytes:
            resp = server._error_response(None, JSONRPC_PARSE_ERROR, "Empty or malformed payload")
            _write_message(writer, resp, framing)
            continue

        try:
            message = json.loads(raw_bytes.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            resp = server._error_response(None, JSONRPC_PARSE_ERROR, f"Parse error: {exc}")
            _write_message(writer, resp, framing)
            continue

        response = server.handle_message(message)
        if response is not None:
            _write_message(writer, response, framing)

    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="个人数字记忆 M3 标准只读 MCP 服务（JSON-RPC 2.0 over stdio）。"
    )
    parser.add_argument(
        "--db",
        default=os.environ.get("PDM_DB_PATH", ""),
        help="本地 SQLite 数据库路径（必填，或通过环境变量 PDM_DB_PATH 指定）。",
    )
    parser.add_argument(
        "--read-only",
        action="store_true",
        default=True,
        help="强制只读模式（本服务始终只读，保留此参数以兼容客户端启动命令）。",
    )
    parser.add_argument(
        "--allow-project",
        action="append",
        default=[],
        help="可选：额外收紧允许访问的项目白名单（与 SQLite mcp_config 取交集，绝不放宽权限）。",
    )
    args = parser.parse_args(list(argv) if argv is not None else None)
    if not args.db or not args.db.strip():
        sys.stderr.write("错误：必须通过 --db 或环境变量 PDM_DB_PATH 指定本地 SQLite 数据库路径。\n")
        return 2

    return serve_stdio(args.db.strip(), cli_allowed_projects=args.allow_project)


if __name__ == "__main__":
    raise SystemExit(main())
