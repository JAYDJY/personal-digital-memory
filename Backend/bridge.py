#!/usr/bin/env python3
"""M1/M2 统一本地离线桥接入口（纯 Python 标准库，无任何模拟回退）。

完整兼容三种调用约定并统一路由至真实 B/C 后端（collector + source_plugins + project_timeline + smart_search + offline）：

1. M1 / B 组传统查询与视图协议：
   python3 bridge.py --db <本地库路径> --query <中文> [--id 来源:id] [--project 项目] [--order desc|asc] [--view query|timeline|projects]

2. C 组子命令协议：
   python3 bridge.py search         --db <库> --query <中文> [--id 来源:id] [--project 项目] [--order desc|asc]
   python3 bridge.py import_sources --db <库> [--config <JSON|->] [--config-file <路径>] [--save]
   python3 bridge.py list_config    --db <库>
   python3 bridge.py save_config    --db <库> (--config <JSON|-> | --config-file <路径>)
   python3 bridge.py clear_records  --db <库> [--source <来源|all>]
   python3 bridge.py list_projects  --db <库> [--source <来源>] [--order desc|asc]
   python3 bridge.py timeline       --db <库> [--project <项目>] [--source <来源>] [--order desc|asc] [--limit N] [--offset N]

3. UI 组 --action 统一协议：
   python3 bridge.py --db <库> --action <search|import_sources|list_config|save_config|clear_records|list_projects|timeline>
                     [--query ...] [--id ...] [--project ...] [--source ...] [--order desc|asc] [--limit N] [--offset N] [--payload <JSON>]
"""

from __future__ import annotations

import argparse
import base64
from contextlib import closing
from functools import wraps
import hashlib
import json
import os
import sqlite3
from bundled_tools import retry_locked, sqlite_connect as _sqlite_connect
import sys
import tempfile
from pathlib import Path
from typing import Any, Sequence

# 确保从任意工作目录（如 .app 打包环境）调用时都能优先导入同目录模块
_BACKEND_DIR = str(Path(__file__).resolve().parent)
if _BACKEND_DIR not in sys.path:
    sys.path.insert(0, _BACKEND_DIR)

from build_demo import ensure_demo_db  # noqa: E402
# A search launches a short-lived interpreter. Do not load network drivers
# or their HTTP servers until an action actually needs them.
class _DeferredModule:
    def __init__(self, name: str):
        self.name = name

    def __getattr__(self, attr: str) -> Any:
        import importlib
        return getattr(importlib.import_module(self.name), attr)


activity_store = _DeferredModule("activity_store")
cloud_archive = _DeferredModule("cloud_archive")
import collector  # noqa: E402
import model_budget  # noqa: E402
import offline  # noqa: E402
smart_review = _DeferredModule("smart_review")
from source_plugins import list_plugins, normalize_source_key  # noqa: E402
tier_search = _DeferredModule("tier_search")
import version_diff  # noqa: E402
import version_store  # noqa: E402
workflow_timeline = _DeferredModule("workflow_timeline")

KNOWN_SUBCOMMANDS: frozenset[str] = frozenset(
    {
        "search",
        "query",
        "capabilities",
        "import_sources", "preview_import", "count_records",
        "list_config",
        "save_config",
        "clear_records",
        "list_projects",
        "timeline",
        "get_model_config",
        "save_model_config",
        "get_model_presets",
        "fetch_provider_models",
        "review_gather",
        "review_synthesize",
        "summarize_quote",
        "test_ollama",
        "check_budget",
        "reset_usage",
        "get_mcp_config",
        "save_mcp_config",
        "mcp_status",
        "get_watch_config",
        "save_watch_config",
        "scan_file_versions",
        "list_versioned_files",
        "prune_untracked_versions",
        "list_file_versions",
        "restore_file_version",
        "verify_version_repo",
        "preview_file_version",
        "diff_file_versions",
        "get_cloud_archive_config",
        "save_cloud_archive_config",
        "test_cloud_remote",
        "enqueue_cloud_archive",
        "enqueue_whitelisted_versions",
        "process_cloud_archive_queue",
        "list_cloud_archives",
        "verify_cloud_archive",
        "release_local_copy",
        "retrieve_cloud_version",
        "rehydrate_cloud_version",
        "warmup_cloud_proxy",
        "get_baidu_oauth_status",
        "authorize_baidu_netdisk",
        "get_quark_auth_status",
        "configure_quark_netdisk",
        "clear_quark_auth",
        "get_power_status",
        "get_storage_tier_summary",
        "search_tiered_versions",
        "get_activity_config",
        "save_activity_config",
        "record_activity_event",
        "sync_browser_history",
        "build_workflow_sessions",
        "delete_activity_event",
        "clear_activity_events",
        "serve_web_clipper",
    }
)

MCP_READONLY_TOOLS: tuple[str, ...] = (
    "memory_list_projects",
    "memory_search",
    "memory_get_evidence",
    "memory_timeline",
)

MCP_PROTOCOL_VERSION = "2024-11-05"


def _configure_utf8_io() -> None:
    """在非 UTF-8 locale 的子进程环境下确保 stdout/stderr 输出 UTF-8。"""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8")
            except Exception:
                pass


def _canonical_display_source(raw: str) -> str:
    key = normalize_source_key(raw)
    mapping = {
        "codex": "Codex",
        "antigravity": "Antigravity",
        "dsh": "DSH",
        "claude_code": "Claude Code",
        "wechat": "微信导出",
        "documents": "普通文档",
        "kimi": "Kimi",
        "qwen": "通义千问",
        "chatgpt": "ChatGPT",
        "deepseek_export": "DeepSeek",
        "doubao": "豆包",
        "cursor": "Cursor / Windsurf",
        "other_ai": "其他 AI",
    }
    if key in mapping:
        return mapping[key]
    return raw.strip() or "未知来源"


def _compute_record_counts(db_path: str | Path) -> dict[str, int]:
    """统计本地 SQLite 中各来源已入库记录数（大小写归一，供 UI 面板展示）。"""
    db_file = Path(os.path.expanduser(os.fspath(db_path)))
    counts: dict[str, int] = {"total": 0}
    if not db_file.is_file() or db_file.stat().st_size == 0:
        return counts
    try:
        with closing(_sqlite_connect(db_file)) as conn:
            rows = conn.execute("SELECT source, COUNT(*) FROM events GROUP BY source").fetchall()
    except sqlite3.OperationalError:
        return counts

    total = 0
    for src, cnt in rows:
        n = int(cnt)
        total += n
        label = _canonical_display_source(str(src or ""))
        counts[label] = counts.get(label, 0) + n
    counts["total"] = total
    return counts


_AI_CHAT_SOURCE_KEYS: frozenset[str] = frozenset({
    "codex", "antigravity", "dsh", "claude_code",
    "kimi", "qwen", "chatgpt", "deepseek_export", "doubao", "cursor", "other_ai",
})

_HUMAN_DOC_EXTS: tuple[str, ...] = (".md", ".markdown", ".docx", ".doc", ".pdf", ".pptx", ".xlsx", ".rtf", ".txt")


def _classify_candidate_meta(uid: str, src: str, tl: dict[str, Any]) -> tuple[str, bool, str | None]:
    """仅基于来源/项目/标题/文件名等安全元数据分类（严禁泄露正文），返回 (category, recommended, title)。"""
    norm_src = (normalize_source_key(src) or src.strip().lower())
    raw_id = uid.split(":", 1)[1] if ":" in uid else uid
    title = tl.get("title") if isinstance(tl.get("title"), str) and tl.get("title").strip() else None
    source_file = str(tl.get("source_file") or tl.get("file_path") or "").strip()
    fname = Path(source_file).name if source_file else ""
    low_fname = fname.lower()
    low_id = raw_id.lower()

    if norm_src in _AI_CHAT_SOURCE_KEYS:
        is_noise_skill = low_id.startswith("skill:") or low_fname == "skill.md"
        is_md_or_dialog = (":s" in low_id or low_fname.endswith(".md") or norm_src in _AI_CHAT_SOURCE_KEYS)
        recommended = (not is_noise_skill) and is_md_or_dialog
        return "ai_chat", recommended, (title or (fname if fname else None))

    if norm_src in ("documents", "wechat"):
        return "document", True, (title or (fname if fname else None))

    if norm_src == "fileversion" or uid.startswith("FileVersion:"):
        if low_fname.endswith(_HUMAN_DOC_EXTS):
            return "document", low_fname.endswith((".md", ".markdown", ".docx", ".pdf")), (title or (fname if fname else None))
        return "code_version", False, (title or (fname if fname else None))

    return "document", False, (title or (fname if fname else None))


def _build_safe_candidates(ids: list[str], timeline: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """构造仅含来源、项目、时间与编号的候选元数据（严禁包含正文），附带推荐与分类标签。"""
    tl_by_id = {str(item.get("id")): item for item in timeline if isinstance(item, dict)}
    candidates: list[dict[str, Any]] = []
    for uid in ids:
        tl = tl_by_id.get(uid, {})
        parts = uid.split(":", 1)
        src = str(tl.get("source") or (parts[0] if parts else "未知来源"))
        raw_id = parts[1] if len(parts) > 1 else uid
        proj = tl.get("project")
        ts = tl.get("timestamp")
        category, recommended, title = _classify_candidate_meta(uid, src, tl)
        summary_parts: list[str] = []
        if title:
            summary_parts.append(title[:60])
        if proj:
            summary_parts.append(f"项目：{proj}")
        if ts:
            summary_parts.append(f"时间：{ts}")
        summary_parts.append(f"编号：{raw_id}")
        candidates.append(
            {
                "id": uid,
                "source": src,
                "project": proj,
                "timestamp": ts,
                "summary": " · ".join(summary_parts),
                "category": category,
                "recommended": recommended,
                "title": title,
            }
        )
    return candidates


def _normalize_response(
    raw: dict[str, Any],
    *,
    include_ui_meta: bool = False,
) -> dict[str, Any]:
    """严格规范化查询响应结构：确保 M1 五字段契约与 M2 project/timestamp/timeline 扩展字段一致。"""
    status = str(raw.get("status", "UNKNOWN"))
    if status not in ("FOUND", "ASK", "UNKNOWN"):
        status = "UNKNOWN"

    raw_ids = raw.get("ids")
    ids = [str(item) for item in raw_ids] if isinstance(raw_ids, list) else []
    evidence_valid = bool(raw.get("evidence_valid", False))
    question = raw.get("question")
    quote = raw.get("quote")
    project = raw.get("project") if isinstance(raw.get("project"), str) else None
    timestamp = raw.get("timestamp") if isinstance(raw.get("timestamp"), str) else None
    raw_timeline = raw.get("timeline")
    timeline = list(raw_timeline) if isinstance(raw_timeline, list) else []

    if status == "FOUND":
        if not evidence_valid or not isinstance(quote, str) or len(ids) != 1:
            status = "UNKNOWN"
            ids = []
            question = None
            quote = None
            evidence_valid = False
            project = None
            timestamp = None
            timeline = []
        else:
            question = None
    elif status == "ASK":
        quote = None
        if not isinstance(question, str) or not question.strip():
            question = "找到多条匹配记录，请按来源和编号选择具体条目。"
    else:
        ids = []
        question = None
        quote = None
        evidence_valid = False
        project = None
        timestamp = None
        timeline = []

    out: dict[str, Any] = {
        "status": status,
        "ids": ids,
        "question": question,
        "quote": quote,
        "evidence_valid": evidence_valid,
        "project": project,
        "timestamp": timestamp,
        "timeline": timeline,
    }

    if include_ui_meta:
        candidates = _build_safe_candidates(ids, timeline)
        primary_source = None
        if len(ids) == 1:
            if candidates:
                primary_source = candidates[0]["source"]
            elif ":" in ids[0]:
                primary_source = ids[0].split(":", 1)[0]
        out.update(
            {
                "ok": True,
                "action": "search",
                "source": primary_source,
                "candidates": candidates,
            }
        )
    return out


def _lookup_record_file_meta(db_path: Path, uid: str) -> dict[str, str | None]:
    """根据 'source:id' 查出原始文件路径、工作目录 cwd 与会话 ID，供前端「在 Finder 中显示 / 打开文件 / 跳转 Codex」使用。"""
    if ":" not in uid:
        return {"source_file": None, "cwd": None, "session_id": None}
    src, rid = uid.split(":", 1)
    try:
        with closing(_sqlite_connect(db_path)) as conn:
            conn.row_factory = sqlite3.Row
            collector.filter_visible_events(conn)
            cols = {r[1] for r in conn.execute("PRAGMA table_info(events)").fetchall()}
            sel_cwd = "cwd" if "cwd" in cols else "NULL AS cwd"
            sel_sid = "session_id" if "session_id" in cols else "NULL AS session_id"
            row = conn.execute(
                f"SELECT source_file, {sel_cwd}, {sel_sid} FROM events WHERE source = ? AND id = ? LIMIT 1",
                (src, rid),
            ).fetchone()
            if row:
                return {
                    "source_file": str(row["source_file"]) if row["source_file"] else None,
                    "cwd": str(row["cwd"]) if row["cwd"] else None,
                    "session_id": str(row["session_id"]) if row["session_id"] else None,
                }
    except sqlite3.OperationalError:
        pass
    return {"source_file": None, "cwd": None, "session_id": None}


def run_bridge(
    db_path: str | Path,
    query: str = "",
    selected_id: str | None = None,
    *,
    project: str | None = None,
    order: str | None = None,
    view: str = "query",
    include_ui_meta: bool = False,
    enable_vector: bool = False,
) -> dict[str, Any]:
    """执行首次库初始化并运行真实 B/C 查询、显式 ID 复核或项目聚合/时间线视图。"""
    resolved_db = ensure_demo_db(db_path)

    if view == "projects":
        return {
            "projects": offline.aggregate_projects(
                resolved_db,
                order=order or "desc",
            )
        }

    if view == "timeline":
        return {
            "project": project,
            "order": order or "desc",
            "timeline": offline.project_timeline(
                resolved_db,
                project=project,
                order=order or "desc",
            ),
        }

    proj_clean = project.strip() if isinstance(project, str) and project.strip() not in ("", "all", "全部项目") else None

    if isinstance(selected_id, str) and selected_id.strip():
        result = offline.select_id(resolved_db, selected_id.strip())
    elif (isinstance(query, str) and query.strip()) or proj_clean is not None:
        result = offline.query(
            resolved_db,
            query,
            project=proj_clean,
            order=order,
            enable_vector=enable_vector,
        )
    else:
        result = {
            "status": "UNKNOWN",
            "ids": [],
            "question": None,
            "quote": None,
            "evidence_valid": False,
            "project": None,
            "timestamp": None,
            "timeline": [],
        }

    out = _normalize_response(result, include_ui_meta=include_ui_meta)
    if include_ui_meta and out.get("status") == "FOUND" and out.get("ids"):
        source, _, event_id = out["ids"][0].partition(":")
        if source in collector.EXPORTS:
            trace = collector.trace_event(resolved_db,source,event_id,local_original=True)
            if not trace.valid:
                return _normalize_response({},include_ui_meta=True)
            out["quote"] = trace.event_text
    if include_ui_meta and out.get("ids"):
        meta = _lookup_record_file_meta(resolved_db, out["ids"][0])
        out["source_file"] = meta["source_file"]
        out["cwd"] = meta["cwd"]
        out["session_id"] = meta["session_id"]
    return out


def _list_config_response(db_path: str | Path, *, action_name: str = "list_config") -> dict[str, Any]:
    cfg = collector.load_sources_config(db_path)
    tl_meta = collector.get_timeline(db_path, limit=1, verify_evidence=False)
    counts = _compute_record_counts(db_path)
    return {
        "ok": True,
        "command": action_name,
        "action": action_name,
        "config": cfg,
        "sources_config": cfg,
        "available_plugins": list_plugins(),
        "projects": tl_meta.get("projects", []),
        "record_counts": counts,
    }


def _save_config_response(
    db_path: str | Path,
    incoming: dict[str, Any],
    *,
    merge_existing: bool = False,
) -> dict[str, Any]:
    if merge_existing:
        current = collector.load_sources_config(db_path)
        merged = dict(current)
        if "sources" in incoming and isinstance(incoming["sources"], dict):
            cur_sources = dict(current.get("sources", {}))
            for k, v in incoming["sources"].items():
                key = str(k).strip().lower()
                if isinstance(v, dict) and isinstance(cur_sources.get(key), dict):
                    combined = dict(cur_sources[key])
                    combined.update(v)
                    cur_sources[key] = combined
                else:
                    cur_sources[key] = v
            merged["sources"] = cur_sources
        if "authorized_dirs" in incoming:
            merged["authorized_dirs"] = incoming["authorized_dirs"]
        if "excluded_dirs" in incoming:
            merged["excluded_dirs"] = incoming["excluded_dirs"]
        if "timezone_name" in incoming:
            merged["timezone_name"] = incoming["timezone_name"]
        target_cfg = merged
    else:
        target_cfg = incoming

    saved = collector.save_sources_config(db_path, target_cfg)
    tl_meta = collector.get_timeline(db_path, limit=1, verify_evidence=False)
    counts = _compute_record_counts(db_path)
    return {
        "ok": True,
        "command": "save_config",
        "action": "save_config",
        "config": saved,
        "sources_config": saved,
        "available_plugins": list_plugins(),
        "projects": tl_meta.get("projects", []),
        "record_counts": counts,
    }


def _list_projects_response(
    db_path: str | Path,
    *,
    source: str | None = None,
    order: str = "desc",
) -> dict[str, Any]:
    # 合并 B 组跨来源项目归一聚合与 C 组文件/记录统计
    c_projects = collector.list_projects(db_path, source=source)
    b_projects = offline.aggregate_projects(db_path, order=order, include_unassigned=False)

    # 若指定了 source 过滤或数据库里仅存原始 project 字段，保留兼容信息
    if source and source.strip():
        return {
            "ok": True,
            "command": "list_projects",
            "action": "list_projects",
            "projects": c_projects,
        }

    # 为每个 C 组项目补充归一化元数据，同时对外暴露 B 组聚合视图
    merged_by_key: dict[str, dict[str, Any]] = {}
    for item in b_projects:
        key = item.get("project_key") or item["project"]
        merged_by_key[key] = {
            **item,
            "first_timestamp": item.get("earliest_timestamp"),
            "last_timestamp": item.get("latest_timestamp"),
        }

    # 补充 C 组中存在但未在 B 组（如未归类）出现的项目统计
    c_by_name = {p["project"]: p for p in c_projects}
    projects_out: list[dict[str, Any]] = []
    seen_names: set[str] = set()
    for p in c_projects:
        seen_names.add(p["project"])
        projects_out.append(p)

    return {
        "ok": True,
        "command": "list_projects",
        "action": "list_projects",
        "projects": projects_out,
        "aggregated_projects": list(merged_by_key.values()),
    }


def _resolve_mcp_python_command() -> str:
    """动态解析当前运行副本的内置便携 Python 路径，避免 ZIP/用户目录运行时硬编码 /Applications 导致找不到解释器。"""
    resources_dir = Path(__file__).resolve().parent.parent
    bundled_py = resources_dir / "runtime" / "python" / "bin" / "python3"
    if bundled_py.exists() and os.access(bundled_py, os.X_OK):
        return str(bundled_py)
    if sys.executable and os.access(sys.executable, os.X_OK):
        return str(Path(sys.executable).resolve())
    return "/Applications/个人数字记忆.app/Contents/Resources/runtime/python/bin/python3"


def _build_mcp_client_config(db_path: str | Path) -> dict[str, Any]:
    """构造标准只读 MCP 客户端配置 JSON（指向当前运行副本的真实解释器与 mcp_server.py）。"""
    server_script = str((Path(__file__).resolve().parent / "mcp_server.py").resolve())
    resolved_db = str(Path(os.path.expanduser(os.fspath(db_path))).resolve())
    python_cmd = _resolve_mcp_python_command()
    return {
        "mcpServers": {
            "personal-digital-memory": {
                "command": python_cmd,
                "args": ["-B", server_script, "--db", resolved_db, "--read-only"],
                "env": {
                    "PYTHONDONTWRITEBYTECODE": "1",
                    "PYTHONIOENCODING": "utf-8",
                    "PDM_MCP_READ_ONLY": "1",
                },
            }
        }
    }


def _collect_available_projects(db_path: str | Path) -> list[str]:
    """收集本地库中可供用户勾选授权的逻辑项目名列表。"""
    names: list[str] = []
    seen_lower: set[str] = set()
    for item in offline.aggregate_projects(db_path, order="desc", include_unassigned=False):
        proj = item.get("project")
        if isinstance(proj, str) and proj.strip() and proj.strip().lower() not in seen_lower:
            seen_lower.add(proj.strip().lower())
            names.append(proj.strip())
    for item in collector.list_projects(db_path):
        proj = item.get("project")
        if (
            isinstance(proj, str)
            and proj.strip()
            and proj.strip() != "未分类"
            and proj.strip().lower() not in seen_lower
        ):
            seen_lower.add(proj.strip().lower())
            names.append(proj.strip())
    return names


def _mcp_config_payload(
    db_path: str | Path,
    mcp_cfg: dict[str, Any],
    *,
    action_name: str,
) -> dict[str, Any]:
    """统一构造同时兼容 A 组界面与 C 组 MCP CLI 的只读配置响应。"""
    client_cfg = _build_mcp_client_config(db_path)
    snippets = model_budget.build_mcp_client_snippets(
        python_path=_resolve_mcp_python_command(),
        bridge_script_path=str(Path(__file__).resolve()),
        db_path=str(db_path),
        mcp_config=mcp_cfg,
    )
    available = _collect_available_projects(db_path)
    return {
        "ok": True,
        "command": action_name,
        "action": action_name,
        "config": {**mcp_cfg, "read_only": True},
        "mcp_config": mcp_cfg,
        "enabled": mcp_cfg["enabled"],
        "allowed_projects": mcp_cfg["allowed_projects"],
        "available_projects": available,
        "snippets": snippets,
        "client_config": client_cfg,
        "client_config_json": json.dumps(client_cfg, ensure_ascii=False, indent=2),
    }


def _save_mcp_config_response(
    db_path: str | Path,
    incoming: dict[str, Any],
    *,
    merge_existing: bool = False,
) -> dict[str, Any]:
    raw_in = incoming.get("mcp_config") if isinstance(incoming.get("mcp_config"), dict) else incoming
    if merge_existing:
        current = collector.load_mcp_config(db_path)
        target = dict(current)
        if "enabled" in raw_in:
            target["enabled"] = bool(raw_in["enabled"])
        if "allowed_projects" in raw_in:
            target["allowed_projects"] = raw_in["allowed_projects"]
    else:
        target = dict(raw_in)

    saved = collector.save_mcp_config(db_path, target)
    return _mcp_config_payload(db_path, saved, action_name="save_mcp_config")


def _mcp_status_response(db_path: str | Path) -> dict[str, Any]:
    mcp_cfg = collector.load_mcp_config(db_path)
    server_script = Path(__file__).resolve().parent / "mcp_server.py"
    resolved_db = str(Path(os.path.expanduser(os.fspath(db_path))).resolve())
    base = _mcp_config_payload(db_path, mcp_cfg, action_name="mcp_status")
    return {
        **base,
        "read_only": True,
        "transport": "stdio",
        "protocol_version": MCP_PROTOCOL_VERSION,
        "server_script": str(server_script),
        "server_ready": server_script.is_file(),
        "db_path": resolved_db,
        "authorized_project_count": len(mcp_cfg["allowed_projects"]),
        "tools": list(MCP_READONLY_TOOLS),
    }


def _load_json_config_arg(config_text: str | None, config_file: str | None) -> dict[str, Any] | None:
    """从 --config（支持 '-' 从 stdin 读取）或 --config-file 解析 JSON 配置对象。"""
    raw: str | None = None
    if config_file is not None:
        raw = Path(config_file).read_text(encoding="utf-8")
    elif config_text is not None:
        raw = sys.stdin.read() if config_text == "-" else config_text

    if raw is None:
        return None
    parsed = json.loads(raw)
    if not isinstance(parsed, dict):
        raise ValueError("sources_config 必须是 JSON 对象")
    if "sources_config" in parsed and isinstance(parsed["sources_config"], dict):
        return parsed["sources_config"]
    return parsed


def _resolve_version_bytes_from_db(
    db_path: str | Path,
    version_id: str,
) -> tuple[bytes, str, float | int | str | None]:
    """从 SQLite file_versions 表加载并 SHA-256 校验指定版本字节流（与 M4-C 解耦）。"""
    row = _hot_version_row(db_path, version_id)
    rec = dict(row)
    vid = version_id.strip()
    expected_sha = str(
        rec.get("sha256") or rec.get("content_sha256") or rec.get("raw_sha256") or ""
    ).strip().lower()
    file_path = str(
        rec.get("file_path")
        or rec.get("original_path")
        or rec.get("source_file")
        or rec.get("path")
        or ""
    ).strip()
    filename = str(
        rec.get("filename")
        or rec.get("file_name")
        or (Path(file_path).name if file_path else vid)
    ).strip()
    mtime_val = (
        rec.get("mtime")
        or rec.get("captured_at")
        or rec.get("timestamp")
        or rec.get("created_at")
    )

    raw_bytes: bytes | None = None
    # 优先通过 M4-C version_store 从 Restic / local_cas 真实仓库提取历史快照字节
    storage_backend = str(rec.get("backend") or "").strip().lower()
    if storage_backend in ("restic", "local_cas") and rec.get("snapshot_id"):
        cfg = version_store.load_watch_config(db_path)
        repo_root = version_store.resolve_repo_root(db_path, cfg)
        with tempfile.TemporaryDirectory(prefix="pdm_ver_read_") as tmp_str:
            extracted = version_store._extract_version_to_temp(
                row,
                repo_root=repo_root,
                tmp_dir=Path(tmp_str),
            )
            raw_bytes = extracted.read_bytes()

    if raw_bytes is None:
        for path_key in ("snapshot_path", "blob_path", "backup_path"):
            sp = rec.get(path_key)
            if isinstance(sp, str) and sp.strip():
                p = Path(os.path.expanduser(sp.strip()))
                if not p.is_file():
                    raise ValueError(f"版本 {vid} 对应的快照文件缺失：{p}")
                raw_bytes = p.read_bytes()
                break
    if raw_bytes is None:
        for blob_key in ("content_blob", "content"):
            blob = rec.get(blob_key)
            if isinstance(blob, (bytes, bytearray)):
                raw_bytes = bytes(blob)
                break
            if isinstance(blob, str):
                raw_bytes = blob.encode("utf-8")
                break
    if raw_bytes is None and file_path:
        p = Path(os.path.expanduser(file_path))
        if not p.is_file():
            raise ValueError(f"版本 {vid} 对应的原始文件缺失：{p}")
        raw_bytes = p.read_bytes()
    if raw_bytes is None:
        raise ValueError(f"版本 {vid} 缺少可读取的快照或内容")

    if expected_sha:
        actual_sha = hashlib.sha256(raw_bytes).hexdigest().lower()
        if actual_sha != expected_sha:
            raise ValueError(f"版本 {vid} SHA-256 校验失败，已拒绝读取")
    return raw_bytes, filename, mtime_val


def _hot_version_row(db_path: str | Path, version_id: str) -> sqlite3.Row:
    vid = version_id.strip()
    if not vid:
        raise ValueError("version_id 不能为空")
    with closing(_sqlite_connect(db_path)) as conn:
        tbl = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='file_versions'"
        ).fetchone()
        if tbl is None:
            raise ValueError("当前数据库尚未初始化 file_versions 表")
        conn.row_factory = sqlite3.Row
        cols = {r[1] for r in conn.execute("PRAGMA table_info(file_versions)").fetchall()}
        row = None
        if "version_id" in cols:
            row = conn.execute(
                "SELECT * FROM file_versions WHERE version_id = ? LIMIT 1", (vid,)
            ).fetchone()
        if row is None and "id" in cols:
            row = conn.execute(
                "SELECT * FROM file_versions WHERE id = ? LIMIT 1", (vid,)
            ).fetchone()
        if row is None:
            raise ValueError(f"未找到指定版本记录：{vid}")
        rec = dict(row)
        # 若该版本已安全释放本地热副本进入云端冷归档，直接给出清晰的中文引导，不抛底层 Restic 英文报错
        ca_tbl = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='cloud_archives'"
        ).fetchone()
        if ca_tbl is not None:
            ca_row = conn.execute(
                "SELECT storage_tier, local_released, remote_provider, cloud_snapshot_id FROM cloud_archives WHERE version_id = ? LIMIT 1",
                (vid,),
            ).fetchone()
            if ca_row is not None and (
                str(ca_row["storage_tier"] or "") == "cold_cloud"
                or int(ca_row["local_released"] or 0) == 1
            ):
                ver_num = rec.get("version_num")
                v_tag = f"V{ver_num}" if ver_num else vid
                prov = str(ca_row["remote_provider"] or "云端")
                snap = str(ca_row["cloud_snapshot_id"] or "")[:10]
                raise ValueError(
                    f"该版本（{v_tag}）已释放本地热副本，当前为纯云端冷归档（{prov} · 快照 {snap}）。\n"
                    f"如需查看或恢复内容，请切换到顶部「云归档」标签页，选中该版本后点击「云端同步回本地」（恢复预览与对比）或「另存为取回…」。"
                )

    return row


def _resolve_diff_side(
    db_path: str | Path,
    body: dict[str, Any],
    *,
    side: str,
    default_filename: str | None = None,
) -> tuple[bytes, str, float | int | str | None]:
    """解析 diff_file_versions 单侧输入（支持路径、base64、文本或 file_versions.version_id）。"""
    path_keys = (f"{side}_path", f"{side}_file_path", "path_a" if side == "old" else "path_b", "left_path" if side == "old" else "right_path")
    for k in path_keys:
        val = body.get(k)
        if isinstance(val, str) and val.strip():
            p = Path(os.path.expanduser(val.strip()))
            if not p.is_file():
                raise FileNotFoundError(f"{side} 文件不存在：{p}")
            st = p.stat()
            fname = str(body.get(f"{side}_filename") or default_filename or p.name)
            return p.read_bytes(), fname, body.get(f"{side}_mtime", st.st_mtime)

    vid_keys = (
        (f"{side}_version_id", "from_version_id", "version_a")
        if side == "old"
        else (f"{side}_version_id", "to_version_id", "version_b")
    )
    vid = None
    for vk in vid_keys:
        cand = body.get(vk)
        if isinstance(cand, str) and cand.strip():
            vid = cand.strip()
            break
    if vid:
        data, fname, mt = _resolve_version_bytes_from_db(db_path, vid)
        return data, str(body.get(f"{side}_filename") or default_filename or fname), body.get(f"{side}_mtime", mt)

    b64 = body.get(f"{side}_content_base64") or body.get(f"{side}_bytes_base64")
    if isinstance(b64, str) and b64.strip():
        data = base64.b64decode(b64.strip())
        fname = str(body.get(f"{side}_filename") or default_filename or f"{side}.bin")
        return data, fname, body.get(f"{side}_mtime")

    txt = body.get(f"{side}_content")
    if isinstance(txt, str):
        fname = str(body.get(f"{side}_filename") or default_filename or f"{side}.txt")
        return txt.encode("utf-8"), fname, body.get(f"{side}_mtime")

    raise ValueError(f"diff_file_versions 缺少 {side} 侧输入（需提供 {side}_path / {side}_content / {side}_content_base64 / {side}_version_id）")


def _preview_file_version_response(db_path: str | Path, body: dict[str, Any]) -> dict[str, Any]:
    max_chars = int(body.get("max_chars", version_diff.DEFAULT_PREVIEW_MAX_CHARS) or version_diff.DEFAULT_PREVIEW_MAX_CHARS)
    explicit_name = body.get("filename") if isinstance(body.get("filename"), str) and body["filename"].strip() else None

    fpath = body.get("file_path") or body.get("path")
    if isinstance(fpath, str) and fpath.strip():
        p = Path(os.path.expanduser(fpath.strip()))
        if not p.is_file():
            raise FileNotFoundError(f"待预览文件不存在：{p}")
        data = p.read_bytes()
        fname = explicit_name or p.name
    elif isinstance(body.get("version_id"), str) and body["version_id"].strip():
        if body.get("cached_sha256"):
            # Never return cached content from the bridge. Recheck live tier, identity and scope.
            row = dict(_hot_version_row(db_path, body["version_id"]))
            cfg = version_store.load_watch_config(db_path)
            if not version_store._is_path_matching_watch_config(
                    row["file_path"], cfg, version_store.resolve_repo_root(db_path, cfg)):
                raise ValueError("该文件已不在当前监听授权范围，预览已失效")
            if row.get("sha256") == body["cached_sha256"] and row.get("snapshot_id") == body.get("cached_snapshot"):
                return {"ok": True, "action": "preview_file_version", "cache_valid": True}
        data, db_fname, _ = _resolve_version_bytes_from_db(db_path, body["version_id"])
        fname = explicit_name or db_fname
    elif isinstance(body.get("content_base64") or body.get("file_bytes_base64"), str):
        raw_b64 = str(body.get("content_base64") or body.get("file_bytes_base64") or "").strip()
        data = base64.b64decode(raw_b64)
        fname = explicit_name or "preview.bin"
    elif isinstance(body.get("content"), str) or isinstance(body.get("text"), str):
        raw_txt = body["content"] if isinstance(body.get("content"), str) else body["text"]
        data = str(raw_txt).encode("utf-8")
        fname = explicit_name or "preview.txt"
    else:
        raise ValueError("preview_file_version 需要提供 file_path、version_id、content_base64 或 content")

    res = version_diff.preview_file_version(data, fname, max_chars=max_chars)
    # Only a GUI session owns and cleans Quick Look files. CLI previews
    # return the parsed representation without persisting a plaintext copy.
    preview_dir = os.environ.get("PDM_PREVIEW_DIR")
    if not preview_dir:
        return {"command": "preview_file_version", "action": "preview_file_version",
                "preview_file_path": None, **res}
    preview_file_path: str | None = None
    try:
        # 写入独立只读临时预览文件（保留原始扩展名），供 macOS 原生 QuickLook (QLPreviewView) 原版渲染（含 Excel 颜色/Sheet 标签与 Word/PDF 排版）
        ql_dir = Path(tempfile.mkdtemp(prefix="pdm-preview-",dir=preview_dir))
        ql_file = ql_dir / ("preview" + Path(fname or "preview.bin").suffix)
        with ql_file.open("xb") as handle:
            os.fchmod(handle.fileno(),0o600)
            handle.write(data)
        preview_file_path = str(ql_file)
    except Exception:
        preview_file_path = None
    return {
        "command": "preview_file_version",
        "action": "preview_file_version",
        "preview_file_path": preview_file_path,
        **res,
    }


def _diff_file_versions_response(db_path: str | Path, body: dict[str, Any]) -> dict[str, Any]:
    explicit_name = body.get("filename") if isinstance(body.get("filename"), str) and body["filename"].strip() else None
    if body.get("old_version_id") and body.get("new_version_id"):
        # Independent SQLite reads and private extraction directories. Keep both
        # integrity checks; only the two reads of immutable versions overlap.
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=2) as pool:
            old = pool.submit(_resolve_diff_side, db_path, body, side="old", default_filename=explicit_name)
            new = pool.submit(_resolve_diff_side, db_path, body, side="new", default_filename=explicit_name)
            old_bytes, old_fname, old_mtime = old.result()
            new_bytes, new_fname, new_mtime = new.result()
            if not explicit_name and not body.get("new_filename"):
                new_fname = old_fname
    else:
        old_bytes, old_fname, old_mtime = _resolve_diff_side(
            db_path, body, side="old", default_filename=explicit_name
        )
        new_bytes, new_fname, new_mtime = _resolve_diff_side(
            db_path, body, side="new", default_filename=explicit_name or old_fname
        )
    target_name = explicit_name or new_fname or old_fname
    context_lines = int(body.get("context_lines", 3) if body.get("context_lines") is not None else 3)
    max_hunks = int(body.get("max_hunks", version_diff.DEFAULT_DIFF_MAX_HUNKS) or version_diff.DEFAULT_DIFF_MAX_HUNKS)

    res = version_diff.diff_file_versions(
        old_bytes,
        new_bytes,
        target_name,
        old_label=str(body.get("old_label") or old_fname),
        new_label=str(body.get("new_label") or new_fname),
        old_mtime=old_mtime,
        new_mtime=new_mtime,
        context_lines=context_lines,
        max_hunks=max_hunks,
    )
    return {
        "command": "diff_file_versions",
        "action": "diff_file_versions",
        **res,
    }


def _retry_bridge_db_locks(func):
    """对顶层动作分发再加一层有界锁重试，覆盖非 SQL 的连接边界。"""
    @wraps(func)
    def wrapped(*args, **kwargs):
        return retry_locked(lambda: func(*args, **kwargs))
    return wrapped


@_retry_bridge_db_locks
def run_action(
    db_path: str | Path,
    action: str,
    *,
    query: str = "",
    selected_id: str | None = None,
    project: str | None = None,
    source: str | None = None,
    order: str = "desc",
    limit: int = 100,
    offset: int = 0,
    payload: dict[str, Any] | None = None,
    save_flag: bool = False,
    merge_config: bool = True,
    enable_vector: bool = False,
) -> dict[str, Any]:
    """M2/M3 统一动作调度入口（全部路由至真实 A/B/C 后端，无任何模拟实现）。"""
    act = action.strip().lower()
    body = payload if isinstance(payload, dict) else {}

    if act in ("search", "query"):
        q = str(body.get("query", query) or "")
        sid = body.get("id", selected_id)
        proj = body.get("project", project)
        ord_val = body.get("order", order)
        force_ai = bool(body.get("force_ai", False))
        # P1 守卫前移：先加载模型模式；若处于仅纯离线（offline），硬性压制 enable_vector=False，
        # 绝不允许任何入口（包括显式传 enable_vector=True 或 force_ai=True）触发本地/云端模型请求。
        model_cfg = model_budget.load_model_budget_config(db_path)
        vec_flag = False if model_cfg["mode"] == "offline" else bool(body.get("enable_vector", enable_vector))
        res = run_bridge(
            db_path=db_path,
            query=q,
            selected_id=str(sid) if isinstance(sid, str) and sid.strip() else None,
            project=str(proj) if isinstance(proj, str) and proj.strip() else None,
            order=str(ord_val) if isinstance(ord_val, str) and ord_val.strip() else None,
            include_ui_meta=True,
            enable_vector=vec_flag,
        )
        # M3 A1/A2/A3 三层智能分级路由 + 预算守卫：
        # 1. 平时短关键词高置信直接走纯本地秒搜（零延迟、零内存、零费用）；
        # 2. 当纯本地 UNKNOWN、或自然长句命中过杂(>8条)、或用户主动点「用 AI 深搜重查」(force_ai=True)时：
        #    先叫醒本机 Ollama (keep_alive="0" 用完即卸) 语义匹配/精筛；
        # 3. 本地仍搞不定且开启云端未超预算时，自动升级到云端 DeepSeek 复核，所有结果仍须过 SHA-256 校验。
        res["model_mode"] = model_cfg["mode"]
        q_clean = q.strip()
        proj_clean = str(proj).strip() if isinstance(proj, str) and proj.strip() else None

        # P0-1 硬守卫：仅纯离线模式（offline）在任何入口（包括 force_ai）都绝对禁止调用本地或云端模型
        if model_cfg["mode"] == "offline":
            if force_ai:
                res["budget_guard"] = {
                    "intercepted": True,
                    "effective_mode": "offline",
                    "fallback_to_offline": True,
                    "reason": "offline_mode_locked",
                    "message": "当前处于仅纯离线模式，已硬性拦截 AI 深搜请求（未调用任何本地或云端模型）。如需使用 AI 深搜，请先在「模型与预算」中切换为无感自动兜底模式。",
                }
            return res

        def _resolve_provider_cloud_key(provider_name: str) -> str:
            prov = (provider_name or "deepseek").strip().upper()
            prov_key = os.environ.get(f"PDM_CLOUD_API_KEY_{prov}", "").strip()
            if prov_key:
                return prov_key
            # 仅当调用方显式指明了目标供应商或测试环境单次注入时才读取通用变量，避免跨供应商串发
            bound_prov = os.environ.get("PDM_CLOUD_API_KEY_PROVIDER", "").strip().upper()
            if bound_prov and bound_prov != prov:
                return ""
            return os.environ.get("PDM_CLOUD_API_KEY", "").strip()

        is_long_natural = len(q_clean) >= 8 and any(ch in q_clean for ch in "的了呢吗啥哪么什怎为")
        too_noisy_ask = res.get("status") == "ASK" and len(res.get("ids") or []) > 8 and is_long_natural
        need_ai = force_ai or model_cfg["mode"] == "cloud" or res.get("status") == "UNKNOWN" or too_noisy_ask

        if q_clean and not (isinstance(sid, str) and sid.strip()) and need_ai:
            if res.get("status") == "UNKNOWN":
                print("LOCAL_MISS",file=sys.stderr,flush=True)
            # 情况 A：纯本地已有候选但太杂 / 用户主动深搜重排 -> 精筛置顶
            if res.get("status") in ("ASK", "FOUND") and res.get("ids"):
                if model_cfg["mode"] in ("auto", "ollama"):
                    rr = model_budget.semantic_rerank_with_ollama(
                        db_path, q_clean, list(res["ids"]), model_cfg["ollama"], project=proj_clean
                    )
                    if rr.get("ranked_ids"):
                        top_ids = list(rr["ranked_ids"])
                        rest = [i for i in res["ids"] if i not in top_ids]
                        new_ids = top_ids + rest
                        res["ids"] = new_ids
                        res["candidates"] = _build_safe_candidates(new_ids, res.get("timeline") or [])
                        res["budget_guard"] = {
                            "intercepted": False,
                            "effective_mode": "ollama",
                            "fallback_to_offline": False,
                            "reason": "ai_ollama_rerank",
                            "message": f"已通过本地 Ollama（{model_cfg['ollama']['model']}）语义精筛，将最相关的 {len(top_ids)} 条置顶（用完即卸）。",
                        }
                        return res
                # 本地未命中或不可用 -> 尝试云端精筛（受出口完整载荷预算硬守卫保护）
                if model_cfg["cloud"].get("enabled"):
                    cloud_key = _resolve_provider_cloud_key(model_cfg["cloud"]["provider"])
                    if cloud_key:
                        rr_c = model_budget.semantic_rerank_with_cloud(
                            db_path, q_clean, list(res["ids"]), model_cfg["cloud"], cloud_key, project=proj_clean
                        )
                        if rr_c.get("ranked_ids"):
                            top_ids = list(rr_c["ranked_ids"])
                            rest = [i for i in res["ids"] if i not in top_ids]
                            new_ids = top_ids + rest
                            res["ids"] = new_ids
                            res["candidates"] = _build_safe_candidates(new_ids, res.get("timeline") or [])
                            res["budget_guard"] = {
                                "intercepted": False,
                                "effective_mode": "cloud",
                                "fallback_to_offline": False,
                                "reason": "ai_cloud_rerank",
                                "message": f"已通过云端 {model_cfg['cloud']['provider']}（{model_cfg['cloud']['model']}）语义精筛，将最相关的 {len(top_ids)} 条置顶。",
                            }
                            return res
                        if isinstance(rr_c.get("budget_guard"), dict):
                            guard = rr_c["budget_guard"]
                            res["budget_guard"] = {
                                "intercepted": guard["intercepted"],
                                "effective_mode": guard["effective_mode"],
                                "fallback_to_offline": guard["fallback_to_offline"],
                                "reason": guard["reason"],
                                "message": guard["message"],
                            }
                            return res
                    else:
                        guard = model_budget.evaluate_budget_guard(
                            db_path, estimated_tokens=max(300, len(q_clean) * 8 + 600), record_on_allow=False
                        )
                        res["budget_guard"] = {
                            "intercepted": True,
                            "effective_mode": "offline",
                            "fallback_to_offline": True,
                            "reason": guard["reason"] or "api_key_missing",
                            "message": guard["message"] if guard["intercepted"] else f"未找到 {model_cfg['cloud']['provider']} 的会话 API Key，已降级回本地离线检索。",
                        }
                return res

            # 情况 B：纯本地为 UNKNOWN -> 语义扩展回查
            if res.get("status") == "UNKNOWN" and model_cfg["mode"] in ("auto", "ollama"):
                if not vec_flag:
                    vec_res = run_bridge(
                        db_path=db_path,
                        query=q,
                        selected_id=None,
                        project=proj_clean,
                        order=str(ord_val) if isinstance(ord_val, str) and ord_val.strip() else None,
                        include_ui_meta=True,
                        enable_vector=True,
                    )
                    if vec_res.get("status") != "UNKNOWN":
                        res = vec_res
                        res["model_mode"] = model_cfg["mode"]
                        res["budget_guard"] = {
                            "intercepted": False,
                            "effective_mode": "ollama",
                            "fallback_to_offline": False,
                            "reason": "auto_local_vector_fallback",
                            "message": f"纯本地词法未命中，已通过本机 Ollama 向量无感兜底命中（卸载策略：{model_cfg['ollama']['keep_alive']}）。",
                        }
                        return res

                llm_local = model_budget.semantic_expand_with_ollama(
                    db_path, q_clean, model_cfg["ollama"], project=proj_clean
                )
                if llm_local.get("matched") and llm_local.get("keyword"):
                    kw = str(llm_local["keyword"])
                    recheck = run_bridge(
                        db_path=db_path,
                        query=kw,
                        selected_id=None,
                        project=proj_clean,
                        order=str(ord_val) if isinstance(ord_val, str) and ord_val.strip() else None,
                        include_ui_meta=True,
                        enable_vector=False,
                    )
                    if recheck.get("status") != "UNKNOWN":
                        res = recheck
                        res["model_mode"] = model_cfg["mode"]
                        res["budget_guard"] = {
                            "intercepted": False,
                            "effective_mode": "ollama",
                            "fallback_to_offline": False,
                            "reason": "auto_ollama_semantic_fallback",
                            "message": f"纯本地未命中，已无感调用本地 Ollama（{model_cfg['ollama']['model']}）语义定位到「{kw}」并通过原文 SHA-256 校验（卸载策略：{model_cfg['ollama']['keep_alive']}）。",
                        }
                        return res

            # 情况 C：本地仍 UNKNOWN 且开启云端 -> 预算护栏 + 云端语义兜底（严格限定 project）
            if (res.get("status") == "UNKNOWN" and model_cfg["cloud"].get("enabled")) or model_cfg["mode"] == "cloud":
                cloud_key = _resolve_provider_cloud_key(model_cfg["cloud"]["provider"])
                if res.get("status") == "UNKNOWN" and cloud_key and model_cfg["cloud"].get("enabled"):
                    llm_cloud = model_budget.semantic_expand_with_cloud(
                        db_path, q_clean, model_cfg["cloud"], cloud_key, project=proj_clean
                    )
                    if llm_cloud.get("matched") and llm_cloud.get("keyword"):
                        kw = str(llm_cloud["keyword"])
                        recheck = run_bridge(
                            db_path=db_path,
                            query=kw,
                            selected_id=None,
                            project=proj_clean,
                            order=str(ord_val) if isinstance(ord_val, str) and ord_val.strip() else None,
                            include_ui_meta=True,
                            enable_vector=False,
                        )
                        if recheck.get("status") != "UNKNOWN":
                            res = recheck
                            res["model_mode"] = model_cfg["mode"]
                            res["budget_guard"] = {
                                "intercepted": False,
                                "effective_mode": "cloud",
                                "fallback_to_offline": False,
                                "reason": "auto_cloud_semantic_fallback",
                                "message": f"本地未命中，已通过云端 {model_cfg['cloud']['provider']}（{model_cfg['cloud']['model']}）语义定位到「{kw}」并通过原文 SHA-256 校验。",
                            }
                            return res
                    if isinstance(llm_cloud.get("budget_guard"), dict):
                        guard = llm_cloud["budget_guard"]
                        res["budget_guard"] = {
                            "intercepted": guard["intercepted"],
                            "effective_mode": guard["effective_mode"],
                            "fallback_to_offline": guard["fallback_to_offline"],
                            "reason": guard["reason"],
                            "message": guard["message"],
                        }
                        return res
                est_tokens = max(200, len(q_clean) * 8 + 400)
                guard = model_budget.evaluate_budget_guard(
                    db_path, estimated_tokens=est_tokens, record_on_allow=False
                )
                res["budget_guard"] = {
                    "intercepted": guard["intercepted"],
                    "effective_mode": guard["effective_mode"],
                    "fallback_to_offline": guard["fallback_to_offline"],
                    "reason": guard["reason"],
                    "message": guard["message"],
                }
        return res

    if act == "capabilities":
        probe_ollama = bool(body.get("probe_ollama", False))
        return {
            "ok": True,
            "command": "capabilities",
            "action": "capabilities",
            "capabilities": offline.detect_capabilities(probe_ollama=probe_ollama),
        }

    if act == "get_model_config":
        cfg = model_budget.load_model_budget_config(db_path)
        usage = model_budget.load_usage_stats(db_path)
        return {
            "ok": True,
            "command": "get_model_config",
            "action": "get_model_config",
            "config": cfg,
            "usage": usage,
            "providers": model_budget.CLOUD_PROVIDER_PRESETS,
        }

    if act == "save_model_config":
        if not body:
            raise ValueError("save_model_config 需要提供配置内容")
        saved = model_budget.save_model_budget_config(db_path, body)
        usage = model_budget.load_usage_stats(db_path)
        return {
            "ok": True,
            "command": "save_model_config",
            "action": "save_model_config",
            "config": saved,
            "usage": usage,
            "providers": model_budget.CLOUD_PROVIDER_PRESETS,
        }

    if act == "test_ollama":
        cfg = model_budget.load_model_budget_config(db_path)
        url = str(body.get("base_url") or cfg["ollama"]["base_url"])
        timeout_sec = float(body.get("timeout_sec", 2.0) or 2.0)
        res = model_budget.test_ollama_connection(base_url=url, timeout_sec=timeout_sec)
        return {"command": "test_ollama", "action": "test_ollama", **res}

    if act == "get_model_presets":
        res = model_budget.list_provider_presets()
        return {"command": "get_model_presets", "action": "get_model_presets", **res}

    if act == "fetch_provider_models":
        cfg = model_budget.load_model_budget_config(db_path)
        prov = str(body.get("provider") or cfg["cloud"]["provider"]).strip().lower()
        base_url = body.get("base_url")
        if prov == "ollama":
            url = str(base_url or cfg["ollama"]["base_url"])
            api_key = ""
        else:
            url = str(base_url or "").strip() or None
            api_key = os.environ.get(f"PDM_CLOUD_API_KEY_{prov.upper()}", "").strip()
        timeout_sec = float(body.get("timeout_sec", 8.0) or 8.0)
        res = model_budget.fetch_provider_models(
            prov,
            base_url=url,
            api_key=api_key,
            timeout_sec=timeout_sec,
        )
        return {"command": "fetch_provider_models", "action": "fetch_provider_models", **res}

    if act == "review_gather":
        cfg = model_budget.load_model_budget_config(db_path)
        q_text = str(body.get("query") or query or "").strip()
        days_val = int(body.get("days", 30) if body.get("days") is not None else 30)
        proj_val = body.get("project") if body.get("project") is not None else project
        lim_val = int(body.get("limit", 40) or 40)
        target_engine = str(body.get("target_engine") or "").strip().lower() or None
        prov = str(body.get("provider") or cfg["cloud"]["provider"]).strip().lower()
        mdl = str(body.get("model") or "").strip() or None
        b_url = str(body.get("base_url") or "").strip() or None
        api_key = os.environ.get(f"PDM_CLOUD_API_KEY_{prov.upper()}", "").strip() or None
        res = smart_review.gather_review_evidence(
            db_path,
            q_text,
            days=days_val,
            project=str(proj_val) if proj_val else None,
            limit=lim_val,
            target_engine=target_engine,
            provider=prov,
            model=mdl,
            base_url=b_url,
            api_key=api_key,
        )
        return {"command": "review_gather", "action": "review_gather", **res}

    if act == "review_synthesize":
        cfg = model_budget.load_model_budget_config(db_path)
        q_text = str(body.get("query") or query or "").strip()
        selected_ev = body.get("selected_evidence") if isinstance(body.get("selected_evidence"), list) else []
        target_engine = str(body.get("target_engine") or "auto").strip().lower()
        prov = str(body.get("provider") or cfg["cloud"]["provider"]).strip().lower()
        mdl = str(body.get("model") or "").strip() or None
        b_url = str(body.get("base_url") or "").strip() or None
        days_val = int(body.get("days", 30) if body.get("days") is not None else 30)
        api_key = (
            os.environ.get(f"PDM_CLOUD_API_KEY_{prov.upper()}", "").strip()
            if target_engine in ("cloud", "auto")
            else ""
        )
        res = smart_review.synthesize_review(
            db_path,
            q_text,
            selected_ev,
            target_engine=target_engine,
            provider=prov,
            model=mdl,
            base_url=b_url,
            api_key=api_key,
            days=days_val,
            stream_progress=bool(body.get("stream_progress", False)),
        )
        return {"command": "review_synthesize", "action": "review_synthesize", **res}

    if act == "summarize_quote":
        cfg = model_budget.load_model_budget_config(db_path)
        quote_text = str(body.get("quote") or "").strip()
        if not quote_text:
            return {"ok": False, "command": "summarize_quote", "action": "summarize_quote", "error": "当前没有可总结的原文内容。"}
        prov = str(body.get("provider") or cfg["cloud"].get("provider") or "deepseek").strip().lower()
        mdl = str(body.get("model") or cfg["cloud"].get("model") or "deepseek-chat").strip()
        b_url = str(body.get("base_url") or cfg["cloud"].get("base_url") or "").strip() or None
        src_name = str(body.get("source") or "未知来源").strip()
        proj_name = str(body.get("project") or "未分类").strip()
        ts_val = str(body.get("timestamp") or "未知时间").strip()
        src_file = str(body.get("source_file") or "").strip()
        api_key = os.environ.get(f"PDM_CLOUD_API_KEY_{prov.upper()}", "").strip()

        sys_prompt = (
            "你是个人数字记忆系统的中文速览助手。请严格只根据下面这段已核验的本地原文与元信息，"
            "用通俗易懂的简体中文大白话做精炼总结（绝不编造原文里没出现的信息）。请按以下 4 点输出 Markdown：\n"
            "- **📌 这是什么**：一句话说明这份文件/记录是干嘛的（如果是代码、系统提示词或对话，直接直白告诉用户）\n"
            "- **🕒 时间与项目**：说明记录时间、来源与所属项目\n"
            "- **📝 核心内容**：2～4 条大白话要点，帮用户快速看懂重点\n"
            "- **🚀 进度与结论**：总结当前做到了哪一步、有什么结论或待办（若原文没提进度，就诚实写“原文未明确提及进度”）"
        )
        user_prompt = (
            f"来源：{src_name}\n项目：{proj_name}\n时间：{ts_val}\n"
            + (f"文件路径：{src_file}\n" if src_file else "")
            + f"\n【已核验原文片段】\n{quote_text[:6000]}"
        )
        target_eng = "cloud" if api_key else ("ollama" if cfg.get("ollama", {}).get("enabled") else "auto")
        res_llm = model_budget.call_llm_chat(
            db_path,
            sys_prompt,
            user_prompt,
            target_engine=target_eng,
            provider=prov,
            model=mdl if target_eng == "cloud" else str(cfg.get("ollama", {}).get("model") or ""),
            base_url=b_url if target_eng == "cloud" else str(cfg.get("ollama", {}).get("base_url") or "") or None,
            api_key=api_key,
            max_output_tokens=700,
            timeout_sec=35.0,
        )
        if res_llm.get("ok"):
            usage_after = model_budget.load_usage_stats(db_path)
            eng_used = str(res_llm.get("engine_used") or target_eng)
            mdl_used = str(res_llm.get("model_used") or mdl)
            lbl = f"{prov.upper()} · {mdl_used}" if eng_used == "cloud" else f"本机 Ollama · {mdl_used}"
            return {
                "ok": True,
                "command": "summarize_quote",
                "action": "summarize_quote",
                "summary": str(res_llm.get("content") or "").strip(),
                "model_label": lbl,
                "cost_cny": float(res_llm.get("cost_cny") or 0.0),
                "monthly_spend_cny": float(usage_after.get("monthly_cost_cny", 0.0)),
            }
        return {
            "ok": False,
            "command": "summarize_quote",
            "action": "summarize_quote",
            "error": str(res_llm.get("message") or res_llm.get("error") or "调用 AI 总结失败，请检查模型与密钥配置。"),
        }

    if act == "check_budget":
        est_tokens = int(body.get("estimated_tokens", 800) or 800)
        override_cost = body.get("override_cost_cny")
        record_on_allow = bool(body.get("record_on_allow", False))
        guard = model_budget.evaluate_budget_guard(
            db_path,
            estimated_tokens=est_tokens,
            override_cost_cny=float(override_cost) if override_cost is not None else None,
            record_on_allow=record_on_allow,
        )
        return {"ok": True, "command": "check_budget", "action": "check_budget", **guard}

    if act == "reset_usage":
        usage = model_budget.reset_usage_stats(db_path)
        return {"ok": True, "command": "reset_usage", "action": "reset_usage", "usage": usage}

    if act == "get_mcp_config":
        cfg = collector.load_mcp_config(db_path)
        return _mcp_config_payload(db_path, cfg, action_name="get_mcp_config")

    if act == "save_mcp_config":
        if not body:
            raise ValueError("save_mcp_config 需要提供配置内容（--config / --config-file / --payload）")
        return _save_mcp_config_response(db_path, body, merge_existing=merge_config)

    if act == "mcp_status":
        return _mcp_status_response(db_path)

    if act == "get_watch_config":
        cfg = version_store.load_watch_config(db_path)
        backend_info = version_store.detect_restic_backend()
        repo_root = version_store.resolve_repo_root(db_path, cfg)
        vf = version_store.list_versioned_files(db_path, limit=1, offset=0)
        total_versions = 0
        db_file = Path(os.path.expanduser(os.fspath(db_path)))
        if db_file.is_file() and db_file.stat().st_size > 0:
            try:
                with closing(_sqlite_connect(db_file)) as conn:
                    vrow = conn.execute("SELECT COUNT(*) FROM file_versions").fetchone()
                    total_versions = int(vrow[0]) if vrow else 0
            except sqlite3.OperationalError:
                total_versions = 0
        return {
            "ok": True,
            "command": "get_watch_config",
            "action": "get_watch_config",
            "config": cfg,
            "watch_config": cfg,
            "backend": backend_info["backend"],
            "restic_available": backend_info["restic_available"],
            "restic_bin": backend_info["restic_bin"],
            "restic_version": backend_info["restic_version"],
            "repo_dir": str(repo_root),
            "repo_path": str(repo_root),
            "tracked_files": int(vf.get("total", 0)),
            "total_versions": total_versions,
            "default_extensions": list(version_store.DEFAULT_ALLOWED_EXTENSIONS),
        }

    if act == "save_watch_config":
        if not body:
            raise ValueError("save_watch_config 需要提供配置内容（--config / --config-file / --payload）")
        normalized_body = dict(body)
        if "watch_dirs" in normalized_body and "authorized_dirs" not in normalized_body:
            normalized_body["authorized_dirs"] = normalized_body["watch_dirs"]
        saved = version_store.save_watch_config(db_path, normalized_body, merge_existing=merge_config)
        backend_info = version_store.detect_restic_backend()
        repo_root = version_store.resolve_repo_root(db_path, saved)
        vf = version_store.list_versioned_files(db_path, limit=1, offset=0)
        return {
            "ok": True,
            "command": "save_watch_config",
            "action": "save_watch_config",
            "config": saved,
            "watch_config": saved,
            "backend": backend_info["backend"],
            "restic_available": backend_info["restic_available"],
            "restic_bin": backend_info["restic_bin"],
            "restic_version": backend_info["restic_version"],
            "repo_dir": str(repo_root),
            "repo_path": str(repo_root),
            "tracked_files": int(vf.get("total", 0)),
        }

    if act == "scan_file_versions":
        cfg_override = (
            body
            if (
                body
                and any(
                    k in body
                    for k in ("authorized_dirs", "watch_dirs", "watch_config", "excluded_dirs", "allowed_extensions", "repo_dir")
                )
            )
            else None
        )
        if cfg_override is not None and "watch_dirs" in cfg_override and "authorized_dirs" not in cfg_override:
            cfg_override = dict(cfg_override)
            cfg_override["authorized_dirs"] = cfg_override["watch_dirs"]
        if cfg_override is not None and save_flag:
            version_store.save_watch_config(db_path, cfg_override, merge_existing=merge_config)
            cfg_override = None
        restic_override = body.get("restic_bin") if isinstance(body.get("restic_bin"), str) else None
        trigger_val = str(body.get("trigger_type") or "manual_scan").strip() or "manual_scan"
        raw_targets = body.get("target_paths")
        target_paths = [str(p) for p in raw_targets if isinstance(p, str) and p.strip()] if isinstance(raw_targets, list) else None
        max_batch = int(body.get("max_capture_per_batch", 0) or 0)
        res = version_store.scan_file_versions(
            db_path,
            watch_config=cfg_override,
            restic_bin=restic_override,
            trigger_type=trigger_val,
            target_paths=target_paths,
            max_capture_per_batch=max_batch,
        )
        # 无痕自动入队：若云归档已启用，捕获到新版本后自动为白名单内的新版本静默入队
        auto_enqueued = 0
        if res.get("ok") and res.get("captured_versions"):
            try:
                cloud_cfg = cloud_archive.load_cloud_archive_config(db_path)
                if cloud_cfg.get("enabled"):
                    for item in res["captured_versions"]:
                        vid = str(item.get("version_id") or "").strip()
                        if not vid:
                            continue
                        eq = cloud_archive.enqueue_cloud_archive(
                            db_path,
                            vid,
                            process_immediately=False,
                        )
                        if eq.get("ok") and eq.get("queued"):
                            auto_enqueued += 1
            except Exception:
                pass
        return {
            "command": "scan_file_versions",
            "action": "scan_file_versions",
            "auto_enqueued_cloud": auto_enqueued,
            **res,
        }

    if act == "list_versioned_files":
        lim = int(body.get("limit", limit) or 200)
        off = int(body.get("offset", offset) or 0)
        active_only = bool(body.get("active_only", False))
        res = version_store.list_versioned_files(db_path, limit=lim, offset=off, active_only=active_only)
        return {"command": "list_versioned_files", "action": "list_versioned_files", **res}

    if act == "prune_untracked_versions":
        res = version_store.prune_untracked_versions(db_path)
        return {"command": "prune_untracked_versions", "action": "prune_untracked_versions", **res}

    if act == "list_file_versions":
        fpath = str(body.get("file_path") or "")
        lim = int(body.get("limit", limit) or 100)
        off = int(body.get("offset", offset) or 0)
        res = version_store.list_file_versions(db_path, fpath, limit=lim, offset=off)
        return {"command": "list_file_versions", "action": "list_file_versions", **res}

    if act == "restore_file_version":
        vid = str(body.get("version_id") or "")
        mode_val = str(body.get("mode") or "copy")
        tpath = body.get("target_path")
        restic_override = body.get("restic_bin") if isinstance(body.get("restic_bin"), str) else None
        res = version_store.restore_version(
            db_path,
            vid,
            mode=mode_val,
            target_path=str(tpath) if isinstance(tpath, str) and tpath.strip() else None,
            restic_bin=restic_override,
        )
        return {"command": "restore_file_version", "action": "restore_file_version", **res}

    if act == "verify_version_repo":
        restic_override = body.get("restic_bin") if isinstance(body.get("restic_bin"), str) else None
        res = version_store.verify_version_repo(db_path, restic_bin=restic_override)
        return {"command": "verify_version_repo", "action": "verify_version_repo", **res}

    if act == "list_config":
        return _list_config_response(db_path, action_name="list_config")

    if act == "save_config":
        if not body:
            raise ValueError("save_config 需要提供配置内容（--config / --config-file / --payload）")
        return _save_config_response(db_path, body, merge_existing=merge_config)

    if act == "preview_import":
        return collector.import_from_sources(db_path, preview=True)
    if act == "count_records":
        scope = str(body.get("source") or "all").lower()
        counts = _compute_record_counts(db_path)
        if scope == "all":
            return dict(ok=True,count=counts["total"])
        with closing(_sqlite_connect(db_path)) as conn:
            count = conn.execute("SELECT COUNT(*) FROM events WHERE lower(source)=? OR lower(plugin)=?", (scope,scope)).fetchone()[0]
        return dict(ok=True,count=count)

    if act == "import_sources":
        cfg_override: dict[str, Any] | None = body if body else None
        if cfg_override is not None and merge_config and save_flag:
            _save_config_response(db_path, cfg_override, merge_existing=True)
            cfg_override = None
        res = collector.import_from_sources(
            db_path=db_path,
            sources_config=cfg_override,
            save_config=bool(save_flag and cfg_override is not None),
        )
        return {"command": "import_sources", "action": "import_sources", **res}

    if act == "clear_records":
        target_source = body.get("source", source)
        res = collector.clear_records(
            db_path,
            source=str(target_source) if isinstance(target_source, str) else None,
        )
        return {"command": "clear_records", "action": "clear_records", **res}

    if act == "list_projects":
        src = body.get("source", source)
        ord_val = str(body.get("order", order) or "desc")
        return _list_projects_response(
            db_path,
            source=str(src) if isinstance(src, str) and src.strip() else None,
            order=ord_val,
        )

    if act == "timeline":
        proj = body.get("project", project)
        src = body.get("source", source)
        ord_val = str(body.get("order", order) or "desc")
        lim = int(body.get("limit", limit) or 100)
        off = int(body.get("offset", offset) or 0)
        tl = collector.get_timeline(
            db_path,
            project=str(proj) if isinstance(proj, str) and proj.strip() else None,
            source=str(src) if isinstance(src, str) and src.strip() else None,
            order=ord_val,
            limit=lim,
            offset=off,
            verify_evidence=True,
        )
        return {
            "ok": True,
            "command": "timeline",
            "action": "timeline",
            "order": ord_val,
            "total": tl["total"],
            "projects": tl.get("projects", []),
            "items": tl["items"],
        }

    if act == "preview_file_version":
        return _preview_file_version_response(db_path, body)

    if act == "diff_file_versions":
        return _diff_file_versions_response(db_path, body)

    if act == "get_cloud_archive_config":
        cfg = cloud_archive.load_cloud_archive_config(db_path)
        tools = cloud_archive.detect_cloud_tools(
            restic_bin=body.get("restic_bin") if isinstance(body.get("restic_bin"), str) else None,
            rclone_bin=body.get("rclone_bin") if isinstance(body.get("rclone_bin"), str) else None,
        )
        summary = cloud_archive.list_cloud_archives(db_path, limit=1, offset=0)
        return {
            "ok": True,
            "command": "get_cloud_archive_config",
            "action": "get_cloud_archive_config",
            "config": cfg,
            "cloud_archive_config": cfg,
            "adapters": cloud_archive.list_cloud_adapters(),
            "tools": tools,
            "archived_count": int(summary.get("total", 0)),
            "queued_count": int(summary.get("queued_count", 0)),
        }

    if act == "save_cloud_archive_config":
        if not body:
            raise ValueError("save_cloud_archive_config 需要提供配置内容（--config / --config-file / --payload）")
        saved = cloud_archive.save_cloud_archive_config(db_path, body, merge_existing=merge_config)
        tools = cloud_archive.detect_cloud_tools()
        return {
            "ok": True,
            "command": "save_cloud_archive_config",
            "action": "save_cloud_archive_config",
            "config": saved,
            "cloud_archive_config": saved,
            "adapters": cloud_archive.list_cloud_adapters(),
            "tools": tools,
        }

    if act == "test_cloud_remote":
        cfg_override = (
            body
            if (
                body
                and any(
                    k in body
                    for k in ("provider", "remote_name", "remote_path", "cloud_archive_config")
                )
            )
            else None
        )
        res = cloud_archive.test_cloud_remote(
            db_path,
            config_override=cfg_override,
            restic_bin=body.get("restic_bin") if isinstance(body.get("restic_bin"), str) else None,
            rclone_bin=body.get("rclone_bin") if isinstance(body.get("rclone_bin"), str) else None,
        )
        return {"command": "test_cloud_remote", "action": "test_cloud_remote", **res}

    if act == "enqueue_cloud_archive":
        vid = str(body.get("version_id") or "")
        proj = body.get("project", project)
        pmset_mock = body.get("pmset_output") if isinstance(body.get("pmset_output"), str) else None
        pwr_mock = body.get("power_status") if isinstance(body.get("power_status"), dict) else None
        online_flag = body.get("online") if "online" in body else None
        res = cloud_archive.enqueue_cloud_archive(
            db_path,
            vid,
            project=str(proj) if isinstance(proj, str) and proj.strip() else None,
            process_immediately=bool(body.get("process_immediately", False)),
            power_status=pwr_mock,
            pmset_output=pmset_mock,
            online=bool(online_flag) if online_flag is not None else None,
            restic_bin=body.get("restic_bin") if isinstance(body.get("restic_bin"), str) else None,
            rclone_bin=body.get("rclone_bin") if isinstance(body.get("rclone_bin"), str) else None,
        )
        return {"command": "enqueue_cloud_archive", "action": "enqueue_cloud_archive", **res}

    if act == "enqueue_whitelisted_versions":
        pmset_mock = body.get("pmset_output") if isinstance(body.get("pmset_output"), str) else None
        pwr_mock = body.get("power_status") if isinstance(body.get("power_status"), dict) else None
        online_flag = body.get("online") if "online" in body else None
        res = cloud_archive.enqueue_whitelisted_versions(
            db_path,
            power_status=pwr_mock,
            pmset_output=pmset_mock,
            online=bool(online_flag) if online_flag is not None else None,
        )
        return {"command": "enqueue_whitelisted_versions", "action": "enqueue_whitelisted_versions", **res}

    if act == "process_cloud_archive_queue":
        lim = int(body.get("limit", limit) or 20)
        pmset_mock = body.get("pmset_output") if isinstance(body.get("pmset_output"), str) else None
        pwr_mock = body.get("power_status") if isinstance(body.get("power_status"), dict) else None
        online_flag = body.get("online") if "online" in body else None
        res = cloud_archive.process_archive_queue(
            db_path,
            limit=lim,
            power_status=pwr_mock,
            pmset_output=pmset_mock,
            online=bool(online_flag) if online_flag is not None else None,
            restic_bin=body.get("restic_bin") if isinstance(body.get("restic_bin"), str) else None,
            rclone_bin=body.get("rclone_bin") if isinstance(body.get("rclone_bin"), str) else None,
        )
        return {"command": "process_cloud_archive_queue", "action": "process_cloud_archive_queue", **res}

    if act == "list_cloud_archives":
        tier = body.get("storage_tier") if isinstance(body.get("storage_tier"), str) else None
        lim = int(body.get("limit", limit) or 100)
        off = int(body.get("offset", offset) or 0)
        res = cloud_archive.list_cloud_archives(
            db_path,
            storage_tier=tier,
            limit=lim,
            offset=off,
        )
        return {"command": "list_cloud_archives", "action": "list_cloud_archives", **res}

    if act == "verify_cloud_archive":
        vid = str(body.get("version_id") or "")
        res = cloud_archive.verify_cloud_archive(
            db_path,
            vid, provider=body.get("provider") or None,
            restic_bin=body.get("restic_bin") if isinstance(body.get("restic_bin"), str) else None,
            rclone_bin=body.get("rclone_bin") if isinstance(body.get("rclone_bin"), str) else None,
        )
        return {"command": "verify_cloud_archive", "action": "verify_cloud_archive", **res}

    if act == "release_local_copy":
        vid = str(body.get("version_id") or "")
        res = cloud_archive.release_local_hot_copy(
            db_path,
            vid,
            skip_verify=body.get("skip_verify") is True,
            restic_bin=body.get("restic_bin") if isinstance(body.get("restic_bin"), str) else None,
            rclone_bin=body.get("rclone_bin") if isinstance(body.get("rclone_bin"), str) else None,
        )
        return {"command": "release_local_copy", "action": "release_local_copy", **res}

    if act == "retrieve_cloud_version":
        vid = str(body.get("version_id") or "")
        tpath = body.get("target_path")
        allow_ow = bool(body.get("allow_overwrite", False))
        res = cloud_archive.retrieve_from_cloud(
            db_path,
            vid,
            target_path=str(tpath) if isinstance(tpath, str) and tpath.strip() else None,
            allow_overwrite=allow_ow,
            restic_bin=body.get("restic_bin") if isinstance(body.get("restic_bin"), str) else None,
            rclone_bin=body.get("rclone_bin") if isinstance(body.get("rclone_bin"), str) else None,
        )
        return {"command": "retrieve_cloud_version", "action": "retrieve_cloud_version", **res}

    if act == "rehydrate_cloud_version":
        vid = str(body.get("version_id") or "")
        res = cloud_archive.rehydrate_to_local(
            db_path,
            vid,
            restic_bin=body.get("restic_bin") if isinstance(body.get("restic_bin"), str) else None,
            rclone_bin=body.get("rclone_bin") if isinstance(body.get("rclone_bin"), str) else None,
        )
        return {"command": "rehydrate_cloud_version", "action": "rehydrate_cloud_version", **res}

    if act == "warmup_cloud_proxy":
        res = cloud_archive.warmup_cloud_proxy(
            db_path,
            restic_bin=body.get("restic_bin") if isinstance(body.get("restic_bin"), str) else None,
            rclone_bin=body.get("rclone_bin") if isinstance(body.get("rclone_bin"), str) else None,
        )
        return {"command": "warmup_cloud_proxy", "action": "warmup_cloud_proxy", **res}

    if act == "get_baidu_oauth_status":
        res = cloud_archive.get_baidu_oauth_status(db_path)
        return {"command": "get_baidu_oauth_status", "action": "get_baidu_oauth_status", **res}

    if act == "authorize_baidu_netdisk":
        res = cloud_archive.authorize_baidu_netdisk(
            db_path,
            app_key=body.get("app_key") if isinstance(body.get("app_key"), str) else None,
            secret_key=body.get("secret_key") if isinstance(body.get("secret_key"), str) else None,
            redirect_uri=body.get("redirect_uri") if isinstance(body.get("redirect_uri"), str) else None,
            timeout_seconds=int(body.get("timeout_seconds", 180) or 180),
            open_browser=bool(body.get("open_browser", True)),
        )
        return {"command": "authorize_baidu_netdisk", "action": "authorize_baidu_netdisk", **res}

    if act == "get_quark_auth_status":
        res = cloud_archive.get_quark_auth_status(db_path)
        return {"command": "get_quark_auth_status", "action": "get_quark_auth_status", **res}

    if act == "configure_quark_netdisk":
        res = cloud_archive.configure_quark_netdisk(
            db_path,
            cookie=str(body.get("cookie") or ""),
            verify=bool(body.get("verify", True)),
        )
        return {"command": "configure_quark_netdisk", "action": "configure_quark_netdisk", **res}

    if act == "clear_quark_auth":
        res = cloud_archive.clear_quark_auth(db_path)
        return {"command": "clear_quark_auth", "action": "clear_quark_auth", **res}

    if act == "get_power_status":
        pmset_mock = body.get("pmset_output") if isinstance(body.get("pmset_output"), str) else None
        res = cloud_archive.get_power_status(pmset_output=pmset_mock)
        return {"command": "get_power_status", "action": "get_power_status", **res}

    if act == "get_storage_tier_summary":
        res = tier_search.get_storage_tier_summary(db_path)
        return {
            "command": "get_storage_tier_summary",
            "action": "get_storage_tier_summary",
            **res,
        }

    if act == "search_tiered_versions":
        q_val = str(body.get("query", query) or "")
        tier_val = body.get("tier") or body.get("storage_tier")
        proj_val = body.get("project", project)
        ord_val = str(body.get("order", order) or "desc")
        res = tier_search.search_tiered_versions(
            db_path,
            q_val,
            tier=tier_val,
            project=str(proj_val) if isinstance(proj_val, str) and proj_val.strip() else None,
            order=ord_val,
        )
        return {
            "command": "search_tiered_versions",
            "action": "search_tiered_versions",
            **res,
        }

    # --- M7-3 电脑全行为过程记忆 ---
    if act == "get_activity_config":
        cfg = activity_store.load_activity_config(db_path)
        return {"ok": True, "command": "get_activity_config", "action": "get_activity_config", "config": cfg}

    if act == "save_activity_config":
        saved = activity_store.save_activity_config(db_path, body, merge_existing=True)
        return {"ok": True, "command": "save_activity_config", "action": "save_activity_config", "config": saved}

    if act == "record_activity_event":
        res = activity_store.record_activity_event(
            db_path,
            kind=str(body.get("kind") or "quick_note"),
            source_app=str(body.get("source_app") or ""),
            title=str(body.get("title") or ""),
            content=str(body.get("content") or ""),
            url=body.get("url"),
            project=body.get("project"),
            duration_sec=int(body.get("duration_sec") or 0),
            occurred_at=body.get("occurred_at"),
            meta=body.get("meta") if isinstance(body.get("meta"), dict) else None,
            respect_privacy=bool(body.get("respect_privacy", True)),
        )
        return {"command": "record_activity_event", "action": "record_activity_event", **res}

    if act == "sync_browser_history":
        browsers = body.get("browsers") if isinstance(body.get("browsers"), list) else None
        days_val = int(body.get("days", 30) or 30)
        max_items = int(body.get("max_items_per_browser", 500) or 500)
        res = activity_store.sync_browser_history(
            db_path,
            browsers=browsers,
            days=days_val,
            max_items_per_browser=max_items,
        )
        return {"command": "sync_browser_history", "action": "sync_browser_history", **res}

    if act == "build_workflow_sessions":
        days_val = int(body.get("days", 7) or 7)
        proj_val = body.get("project", project)
        kind_filter = body.get("kind_filter") or body.get("kind")
        if isinstance(kind_filter, str) and kind_filter.strip() in ("", "all", "全部"):
            kind_filter = None
        gap_min = int(body.get("gap_minutes", 30) or 30)
        lim = int(body.get("limit", limit or 50) or 50)
        res = workflow_timeline.build_workflow_sessions(
            db_path,
            days=days_val,
            project=str(proj_val) if isinstance(proj_val, str) and proj_val.strip() and proj_val != "全部项目" else None,
            kind_filter=kind_filter,
            gap_minutes=gap_min,
            limit=lim,
        )
        return {"command": "build_workflow_sessions", "action": "build_workflow_sessions", **res}

    if act == "delete_activity_event":
        eid = str(body.get("event_id") or selected_id or "").strip()
        res = activity_store.delete_activity_event(db_path, eid)
        return {"command": "delete_activity_event", "action": "delete_activity_event", **res}

    if act == "clear_activity_events":
        k = body.get("kind")
        res = activity_store.clear_activity_events(db_path, kind=str(k) if isinstance(k, str) and k.strip() else None)
        return {"command": "clear_activity_events", "action": "clear_activity_events", **res}

    if act == "serve_web_clipper":
        cfg = activity_store.load_activity_config(db_path)
        port = int(body.get("port") or cfg.get("receiver_port") or 18766)
        server = activity_store.start_web_clipper_server(db_path, host="127.0.0.1", port=port)
        sys.stdout.write(json.dumps({"ok": True, "service": "pdm-web-clipper", "port": server.port}, ensure_ascii=False) + "\n")
        sys.stdout.flush()
        try:
            import time
            owner = int(body.get("owner_pid") or 0)
            while not owner or os.getppid() == owner:
                time.sleep(0.5 if owner else 60)
        except KeyboardInterrupt:
            pass
        finally:
            server.stop()
        return {"ok": True, "action": "serve_web_clipper", "stopped": True}

    return {
        "ok": False,
        "action": act,
        "error": f"不支持的动作：{action}",
    }


def _build_legacy_and_action_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="个人数字记忆 M1/M2 统一离线查询与授权导入桥接入口（stdout 仅输出单个 UTF-8 JSON）。"
    )
    parser.add_argument(
        "--db",
        required=True,
        help="本地 SQLite 数据库文件路径（支持含空格与中文路径）。",
    )
    parser.add_argument(
        "--action",
        default=None,
        choices=[
            "search",
            "query",
            "capabilities",
            "import_sources", "preview_import", "count_records",
            "list_config",
            "save_config",
            "clear_records",
            "list_projects",
            "timeline",
            "get_model_config",
            "save_model_config",
            "get_model_presets",
            "fetch_provider_models",
            "review_gather",
            "review_synthesize",
            "summarize_quote",
            "test_ollama",
            "check_budget",
            "reset_usage",
            "get_mcp_config",
            "save_mcp_config",
            "mcp_status",
            "get_watch_config",
            "save_watch_config",
            "scan_file_versions",
            "list_versioned_files",
            "prune_untracked_versions",
            "list_file_versions",
            "restore_file_version",
            "verify_version_repo",
            "preview_file_version",
            "diff_file_versions",
            "get_cloud_archive_config",
            "save_cloud_archive_config",
            "test_cloud_remote",
            "enqueue_cloud_archive",
            "enqueue_whitelisted_versions",
            "process_cloud_archive_queue",
            "list_cloud_archives",
            "verify_cloud_archive",
            "release_local_copy",
            "retrieve_cloud_version",
            "rehydrate_cloud_version",
            "warmup_cloud_proxy",
            "get_baidu_oauth_status",
            "authorize_baidu_netdisk",
            "get_quark_auth_status",
            "configure_quark_netdisk",
            "clear_quark_auth",
            "get_power_status",
            "get_storage_tier_summary",
            "search_tiered_versions",
            "get_activity_config",
            "save_activity_config",
            "record_activity_event",
            "sync_browser_history",
            "build_workflow_sessions",
            "delete_activity_event",
            "clear_activity_events",
            "serve_web_clipper",
        ],
        help="M2/M3 统一协议动作名称；省略时保持 M1/B 组查询与视图协议。",
    )
    parser.add_argument("--query", default="", help="待检索的中文或英文查询文本。")
    parser.add_argument(
        "--id",
        dest="selected_id",
        default=None,
        help="可选：在 ASK 后选择的候选唯一标识，格式为 '来源:id'（如 'Codex:1'）。",
    )
    parser.add_argument("--project", default=None, help="可选：按逻辑项目名或别名筛选。")
    parser.add_argument("--tier", default=None, help="可选：按冷热分层筛选（hot_local|synced_both|cold_cloud）。")
    parser.add_argument("--source", default=None, help="可选：按来源筛选或清除。")
    parser.add_argument("--order", choices=("desc", "asc"), default=None, help="可选：时间线排序方向。")
    parser.add_argument("--view", choices=("query", "timeline", "projects"), default="query", help="可选：B 组视图模式。")
    parser.add_argument("--limit", type=int, default=100, help="可选：时间线返回条数上限。")
    parser.add_argument("--offset", type=int, default=0, help="可选：时间线分页偏移。")
    parser.add_argument("--vector", action="store_true", help="可选：启用本地 Ollama 向量候选兜底（离线自动降级）。")
    parser.add_argument("--payload", default=None, help="可选：JSON 字符串参数（用于 --action 模式）。")
    return parser


def _build_subcommand_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="个人数字记忆 M1/M2/M3 离线统一桥接 CLI（stdout 仅输出单个 UTF-8 JSON）。"
    )
    sub = parser.add_subparsers(dest="command", required=True)

    for cmd_name in ("search", "query"):
        p_search = sub.add_parser(cmd_name, help="执行离线检索与原文证据校验。")
        p_search.add_argument("--db", required=True, help="本地 SQLite 数据库路径。")
        p_search.add_argument("--query", default="", help="检索文本。")
        p_search.add_argument("--id", dest="selected_id", default=None, help="显式选择的 '来源:id'。")
        p_search.add_argument("--project", default=None, help="可选：按项目筛选。")
        p_search.add_argument("--order", choices=("desc", "asc"), default=None, help="可选：排序方向。")
        p_search.add_argument("--vector", action="store_true", help="可选：启用本地向量候选兜底。")

    p_cap = sub.add_parser("capabilities", help="探测本地混合检索能力（拼音/模糊/可选向量）。")
    p_cap.add_argument("--db", required=False, default="", help="可选：数据库路径。")
    p_cap.add_argument("--probe-ollama", action="store_true", help="是否探测本机 Ollama Embedding 服务。")

    p_import = sub.add_parser("import_sources", help="按授权多源配置执行只读增量导入与断点去重。")
    p_import.add_argument("--db", required=True, help="本地 SQLite 数据库路径。")
    p_import.add_argument("--config", default=None, help="JSON 格式 sources_config 字符串，传 '-' 表示从 stdin 读取。")
    p_import.add_argument("--config-file", default=None, help="包含 sources_config 的 JSON 文件路径。")
    p_import.add_argument("--save", action="store_true", help="同时将该配置持久化到数据库。")

    p_list_cfg = sub.add_parser("list_config", help="读取已保存的多源授权配置与可用只读插件列表。")
    p_list_cfg.add_argument("--db", required=True, help="本地 SQLite 数据库路径。")

    p_save_cfg = sub.add_parser("save_config", help="保存多源授权配置与排除目录。")
    p_save_cfg.add_argument("--db", required=True, help="本地 SQLite 数据库路径。")
    p_save_cfg.add_argument("--config", default=None, help="JSON 格式 sources_config 字符串，传 '-' 表示从 stdin 读取。")
    p_save_cfg.add_argument("--config-file", default=None, help="包含 sources_config 的 JSON 文件路径。")

    p_clear = sub.add_parser("clear_records", help="按来源或一键清空全部导入记录与文件水位。")
    p_clear.add_argument("--db", required=True, help="本地 SQLite 数据库路径。")
    p_clear.add_argument("--source", default=None, help="可选：指定清除的来源名（如 codex / antigravity）；省略则清空全部。")

    p_proj = sub.add_parser("list_projects", help="按项目维度聚合统计已导入记录。")
    p_proj.add_argument("--db", required=True, help="本地 SQLite 数据库路径。")
    p_proj.add_argument("--source", default=None, help="可选：按来源过滤。")
    p_proj.add_argument("--order", choices=("desc", "asc"), default="desc", help="排序方向。")

    p_tl = sub.add_parser("timeline", help="按时间倒序/正序输出时间线记录并实时核验原文证据。")
    p_tl.add_argument("--db", required=True, help="本地 SQLite 数据库路径。")
    p_tl.add_argument("--project", default=None, help="可选：按项目名或别名过滤。")
    p_tl.add_argument("--source", default=None, help="可选：按来源过滤。")
    p_tl.add_argument("--order", choices=("desc", "asc"), default="desc", help="可选：时间线排序方向。")
    p_tl.add_argument("--limit", type=int, default=50, help="返回条数上限（默认 50，最大 500）。")
    p_tl.add_argument("--offset", type=int, default=0, help="分页偏移（默认 0）。")

    for simple_cmd, help_txt in (
        ("get_model_config", "读取 M3 模型与预算配置及当前用量统计。"),
        ("reset_usage", "重置 M3 模型用量统计。"),
        ("get_mcp_config", "读取 M3 MCP 只读共享配置与客户端接入片段。"),
        ("mcp_status", "查看只读 MCP 服务状态、授权项目与客户端接入配置。"),
    ):
        p_simple = sub.add_parser(simple_cmd, help=help_txt)
        p_simple.add_argument("--db", required=True, help="本地 SQLite 数据库路径。")

    for payload_cmd, help_txt in (
        ("save_model_config", "保存 M3 模型与预算配置。"),
        ("get_model_presets", "获取 M7-1 多供应商模型预设目录。"),
        ("fetch_provider_models", "实时拉取指定云端供应商 /v1/models 或本地 Ollama /api/tags 模型列表。"),
        ("review_gather", "M7-1 智能复盘第一段：本地检索并核验一手证据。"),
        ("review_synthesize", "M7-1 智能复盘第二段：基于已选证据生成结构化复盘。"),
        ("summarize_quote", "M8.2 单条已核验原文大白话 AI 总结。"),
        ("test_ollama", "测试本地 Ollama 连通性。"),
        ("check_budget", "评估预算守卫（超预算拦截并降级本地离线检索）。"),
        ("preview_file_version", "预览指定文件或历史版本的可读内容（带超长截断保护）。"),
        ("diff_file_versions", "对比两个文件或历史版本的差异（支持文本/Excel/Word/二进制）。"),
    ):
        p_pay = sub.add_parser(payload_cmd, help=help_txt)
        p_pay.add_argument("--db", required=True, help="本地 SQLite 数据库路径。")
        p_pay.add_argument("--payload", default=None, help="JSON 参数对象。")

    p_save_mcp = sub.add_parser("save_mcp_config", help="保存 M3 MCP 只读共享开关与项目白名单。")
    p_save_mcp.add_argument("--db", required=True, help="本地 SQLite 数据库路径。")
    p_save_mcp.add_argument("--config", default=None, help="JSON 格式 mcp_config 字符串，传 '-' 表示从 stdin 读取。")
    p_save_mcp.add_argument("--config-file", default=None, help="包含 mcp_config 的 JSON 文件路径。")
    p_save_mcp.add_argument("--payload", default=None, help="JSON 参数对象。")

    p_get_watch = sub.add_parser("get_watch_config", help="读取 M4 授权目录文件版本监控配置与版本库状态。")
    p_get_watch.add_argument("--db", required=True, help="本地 SQLite 数据库路径。")

    p_save_watch = sub.add_parser("save_watch_config", help="保存 M4 授权目录、排除目录与文件扩展名白名单配置。")
    p_save_watch.add_argument("--db", required=True, help="本地 SQLite 数据库路径。")
    p_save_watch.add_argument("--config", default=None, help="JSON 格式 watch_config 字符串，传 '-' 表示从 stdin 读取。")
    p_save_watch.add_argument("--config-file", default=None, help="包含 watch_config 的 JSON 文件路径。")
    p_save_watch.add_argument("--payload", default=None, help="JSON 参数对象。")

    p_scan_ver = sub.add_parser("scan_file_versions", help="扫描授权目录并采集变更文件的独立版本快照。")
    p_scan_ver.add_argument("--db", required=True, help="本地 SQLite 数据库路径。")
    p_scan_ver.add_argument("--config", default=None, help="可选：临时 JSON 格式 watch_config。")
    p_scan_ver.add_argument("--config-file", default=None, help="可选：包含 watch_config 的 JSON 文件路径。")
    p_scan_ver.add_argument("--payload", default=None, help="可选：JSON 参数对象。")
    p_scan_ver.add_argument("--save", action="store_true", help="同时持久化提供的监控配置。")

    p_list_vf = sub.add_parser("list_versioned_files", help="列出所有已有历史版本记录的文件。")
    p_list_vf.add_argument("--db", required=True, help="本地 SQLite 数据库路径。")
    p_list_vf.add_argument("--limit", type=int, default=200, help="返回条数上限。")
    p_list_vf.add_argument("--offset", type=int, default=0, help="分页偏移。")

    p_list_fv = sub.add_parser("list_file_versions", help="列出指定文件的历史版本记录。")
    p_list_fv.add_argument("--db", required=True, help="本地 SQLite 数据库路径。")
    p_list_fv.add_argument("--file-path", dest="file_path", default=None, help="目标文件绝对路径。")
    p_list_fv.add_argument("--limit", type=int, default=100, help="返回条数上限。")
    p_list_fv.add_argument("--offset", type=int, default=0, help="分页偏移。")
    p_list_fv.add_argument("--payload", default=None, help="可选：JSON 参数对象。")

    p_restore_fv = sub.add_parser("restore_file_version", help="安全恢复指定文件版本（支持另存与覆盖前自动安全快照）。")
    p_restore_fv.add_argument("--db", required=True, help="本地 SQLite 数据库路径。")
    p_restore_fv.add_argument("--version-id", dest="version_id", default=None, help="待恢复的 version_id。")
    p_restore_fv.add_argument("--mode", choices=("copy", "overwrite"), default="copy", help="恢复模式。")
    p_restore_fv.add_argument("--target-path", dest="target_path", default=None, help="可选：恢复目标路径。")
    p_restore_fv.add_argument("--payload", default=None, help="可选：JSON 参数对象。")

    p_verify_repo = sub.add_parser("verify_version_repo", help="校验版本仓库完整性（Restic/CAS 对象核验）。")
    p_verify_repo.add_argument("--db", required=True, help="本地 SQLite 数据库路径。")
    p_verify_repo.add_argument("--payload", default=None, help="可选：JSON 参数对象。")

    p_get_cloud = sub.add_parser("get_cloud_archive_config", help="读取 M5 可选云归档配置、适配器列表与工具状态。")
    p_get_cloud.add_argument("--db", required=True, help="本地 SQLite 数据库路径。")
    p_get_cloud.add_argument("--payload", default=None, help="可选：JSON 参数对象。")

    p_save_cloud = sub.add_parser("save_cloud_archive_config", help="保存 M5 可选云归档配置（严禁写入凭据/密钥）。")
    p_save_cloud.add_argument("--db", required=True, help="本地 SQLite 数据库路径。")
    p_save_cloud.add_argument("--config", default=None, help="JSON 格式 cloud_archive_config 字符串，传 '-' 表示从 stdin 读取。")
    p_save_cloud.add_argument("--config-file", default=None, help="包含 cloud_archive_config 的 JSON 文件路径。")
    p_save_cloud.add_argument("--payload", default=None, help="JSON 参数对象。")

    p_test_cloud = sub.add_parser("test_cloud_remote", help="测试 M5 云归档远端适配器连通性。")
    p_test_cloud.add_argument("--db", required=True, help="本地 SQLite 数据库路径。")
    p_test_cloud.add_argument("--payload", default=None, help="可选：JSON 参数对象。")

    p_enq_cloud = sub.add_parser("enqueue_cloud_archive", help="将指定版本加入 M5 云归档队列。")
    p_enq_cloud.add_argument("--db", required=True, help="本地 SQLite 数据库路径。")
    p_enq_cloud.add_argument("--version-id", dest="version_id", default=None, help="待归档的 version_id。")
    p_enq_cloud.add_argument("--project", default=None, help="可选：所属项目名称。")
    p_enq_cloud.add_argument("--payload", default=None, help="可选：JSON 参数对象。")

    p_proc_cloud = sub.add_parser("process_cloud_archive_queue", help="按电源与网络条件处理 M5 云归档续传队列。")
    p_proc_cloud.add_argument("--db", required=True, help="本地 SQLite 数据库路径。")
    p_proc_cloud.add_argument("--limit", type=int, default=20, help="单次最多处理的队列任务数。")
    p_proc_cloud.add_argument("--payload", default=None, help="可选：JSON 参数对象。")

    p_list_cloud = sub.add_parser("list_cloud_archives", help="列出已归档云端记录与当前续传队列。")
    p_list_cloud.add_argument("--db", required=True, help="本地 SQLite 数据库路径。")
    p_list_cloud.add_argument("--storage-tier", dest="storage_tier", default=None, help="可选：按存储层级过滤。")
    p_list_cloud.add_argument("--limit", type=int, default=100, help="返回条数上限。")
    p_list_cloud.add_argument("--offset", type=int, default=0, help="分页偏移。")
    p_list_cloud.add_argument("--payload", default=None, help="可选：JSON 参数对象。")

    p_ver_cloud = sub.add_parser("verify_cloud_archive", help="对云端归档快照执行存在性与回读 SHA-256 校验。")
    p_ver_cloud.add_argument("--db", required=True, help="本地 SQLite 数据库路径。")
    p_ver_cloud.add_argument("--version-id", dest="version_id", default=None, help="待校验的 version_id。")
    p_ver_cloud.add_argument("--payload", default=None, help="可选：JSON 参数对象。")

    p_rel_cloud = sub.add_parser("release_local_copy", help="在云端校验通过后安全释放本地热副本（保留索引）。")
    p_rel_cloud.add_argument("--db", required=True, help="本地 SQLite 数据库路径。")
    p_rel_cloud.add_argument("--version-id", dest="version_id", default=None, help="待释放的 version_id。")
    p_rel_cloud.add_argument("--payload", default=None, help="可选：JSON 参数对象。")

    p_ret_cloud = sub.add_parser("retrieve_cloud_version", help="按需从云端取回文件并逐字节校验 SHA-256。")
    p_ret_cloud.add_argument("--db", required=True, help="本地 SQLite 数据库路径。")
    p_ret_cloud.add_argument("--version-id", dest="version_id", default=None, help="待取回的 version_id。")
    p_ret_cloud.add_argument("--target-path", dest="target_path", default=None, help="可选：目标输出路径。")
    p_ret_cloud.add_argument("--payload", default=None, help="可选：JSON 参数对象。")

    p_pwr = sub.add_parser("get_power_status", help="检测当前 macOS 电源插电状态与电量百分比。")
    p_pwr.add_argument("--db", required=False, default="", help="可选：数据库路径。")
    p_pwr.add_argument("--payload", default=None, help="可选：JSON 参数对象。")

    p_tier_summary = sub.add_parser(
        "get_storage_tier_summary",
        help="统计本地热数据、双份已同步与纯云端冷数据的文件数、版本数及空间占用/释放情况。",
    )
    p_tier_summary.add_argument("--db", required=True, help="本地 SQLite 数据库路径。")

    p_tier_search = sub.add_parser(
        "search_tiered_versions",
        help="执行冷热感知版本检索（本地热副本释放后仍可秒搜并标记需云端取回，保留 P1-5 版本锁）。",
    )
    p_tier_search.add_argument("--db", required=True, help="本地 SQLite 数据库路径。")
    p_tier_search.add_argument("--query", default="", help="待检索的中文或英文查询文本。")
    p_tier_search.add_argument("--tier", default=None, help="可选：按冷热分层筛选（hot_local|synced_both|cold_cloud）。")
    p_tier_search.add_argument("--project", default=None, help="可选：按逻辑项目名或别名筛选。")
    p_tier_search.add_argument("--order", choices=("desc", "asc"), default="desc", help="排序方向。")
    p_tier_search.add_argument("--payload", default=None, help="可选：JSON 参数对象。")

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    _configure_utf8_io()
    argv_list = list(sys.argv[1:] if argv is None else argv)

    # 1. C 组子命令模式
    if argv_list and argv_list[0] in KNOWN_SUBCOMMANDS:
        parser = _build_subcommand_parser()
        args = parser.parse_args(argv_list)
        try:
            cmd = args.command
            if cmd in ("search", "query"):
                payload = run_bridge(
                    db_path=args.db,
                    query=args.query,
                    selected_id=args.selected_id,
                    project=args.project,
                    order=args.order,
                    include_ui_meta=False,
                    enable_vector=bool(args.vector),
                )
            elif cmd == "capabilities":
                payload = run_action(
                    args.db,
                    "capabilities",
                    payload={"probe_ollama": bool(args.probe_ollama)},
                )
            elif cmd == "import_sources":
                cfg = _load_json_config_arg(args.config, args.config_file)
                payload = run_action(
                    args.db,
                    "import_sources",
                    payload=cfg,
                    save_flag=bool(args.save),
                    merge_config=False,
                )
            elif cmd == "list_config":
                payload = run_action(args.db, "list_config")
            elif cmd == "save_config":
                cfg = _load_json_config_arg(args.config, args.config_file)
                if cfg is None:
                    raise ValueError("save_config 需要提供 --config 或 --config-file")
                payload = run_action(args.db, "save_config", payload=cfg, merge_config=False)
            elif cmd == "clear_records":
                payload = run_action(args.db, "clear_records", source=args.source)
            elif cmd == "list_projects":
                payload = run_action(args.db, "list_projects", source=args.source, order=args.order)
            elif cmd == "timeline":
                payload = run_action(
                    args.db,
                    "timeline",
                    project=args.project,
                    source=args.source,
                    order=args.order,
                    limit=args.limit,
                    offset=args.offset,
                )
            elif cmd == "save_mcp_config":
                cfg = _load_json_config_arg(args.config, args.config_file)
                if cfg is None:
                    raw_pay = getattr(args, "payload", None)
                    cfg = json.loads(raw_pay) if isinstance(raw_pay, str) and raw_pay.strip() else None
                if cfg is None:
                    raise ValueError("save_mcp_config 需要提供 --config、--config-file 或 --payload")
                payload = run_action(args.db, "save_mcp_config", payload=cfg, merge_config=False)
            elif cmd in (
                "get_model_config",
                "save_model_config",
                "get_model_presets",
                "fetch_provider_models",
                "review_gather",
                "review_synthesize",
                "summarize_quote",
                "test_ollama",
                "check_budget",
                "reset_usage",
                "get_mcp_config",
                "mcp_status",
                "get_watch_config",
                "verify_version_repo",
                "preview_file_version",
                "diff_file_versions",
                "get_cloud_archive_config",
                "test_cloud_remote",
                "get_power_status",
                "get_storage_tier_summary",
            ):
                raw_pay = getattr(args, "payload", None)
                parsed_pay = json.loads(raw_pay) if isinstance(raw_pay, str) and raw_pay.strip() else None
                payload = run_action(args.db, cmd, payload=parsed_pay)
            elif cmd == "search_tiered_versions":
                raw_pay = getattr(args, "payload", None)
                parsed_pay = json.loads(raw_pay) if isinstance(raw_pay, str) and raw_pay.strip() else {}
                if args.tier is not None and "tier" not in parsed_pay:
                    parsed_pay["tier"] = args.tier
                payload = run_action(
                    args.db,
                    "search_tiered_versions",
                    query=args.query,
                    project=args.project,
                    order=args.order,
                    payload=parsed_pay,
                )
            elif cmd == "save_cloud_archive_config":
                cfg = _load_json_config_arg(args.config, args.config_file)
                if cfg is None:
                    raw_pay = getattr(args, "payload", None)
                    cfg = json.loads(raw_pay) if isinstance(raw_pay, str) and raw_pay.strip() else None
                if cfg is None:
                    raise ValueError("save_cloud_archive_config 需要提供 --config、--config-file 或 --payload")
                payload = run_action(args.db, "save_cloud_archive_config", payload=cfg, merge_config=False)
            elif cmd == "enqueue_cloud_archive":
                raw_pay = getattr(args, "payload", None)
                parsed_pay = json.loads(raw_pay) if isinstance(raw_pay, str) and raw_pay.strip() else {}
                if args.version_id:
                    parsed_pay["version_id"] = args.version_id
                if args.project:
                    parsed_pay["project"] = args.project
                payload = run_action(args.db, "enqueue_cloud_archive", payload=parsed_pay)
            elif cmd == "process_cloud_archive_queue":
                raw_pay = getattr(args, "payload", None)
                parsed_pay = json.loads(raw_pay) if isinstance(raw_pay, str) and raw_pay.strip() else {}
                payload = run_action(
                    args.db,
                    "process_cloud_archive_queue",
                    limit=args.limit,
                    payload=parsed_pay,
                )
            elif cmd == "list_cloud_archives":
                raw_pay = getattr(args, "payload", None)
                parsed_pay = json.loads(raw_pay) if isinstance(raw_pay, str) and raw_pay.strip() else {}
                if args.storage_tier:
                    parsed_pay["storage_tier"] = args.storage_tier
                payload = run_action(
                    args.db,
                    "list_cloud_archives",
                    limit=args.limit,
                    offset=args.offset,
                    payload=parsed_pay,
                )
            elif cmd in ("verify_cloud_archive", "release_local_copy"):
                raw_pay = getattr(args, "payload", None)
                parsed_pay = json.loads(raw_pay) if isinstance(raw_pay, str) and raw_pay.strip() else {}
                if args.version_id:
                    parsed_pay["version_id"] = args.version_id
                payload = run_action(args.db, cmd, payload=parsed_pay)
            elif cmd == "retrieve_cloud_version":
                raw_pay = getattr(args, "payload", None)
                parsed_pay = json.loads(raw_pay) if isinstance(raw_pay, str) and raw_pay.strip() else {}
                if args.version_id:
                    parsed_pay["version_id"] = args.version_id
                if args.target_path:
                    parsed_pay["target_path"] = args.target_path
                payload = run_action(args.db, "retrieve_cloud_version", payload=parsed_pay)
            elif cmd == "save_watch_config":
                cfg = _load_json_config_arg(args.config, args.config_file)
                if cfg is None:
                    raw_pay = getattr(args, "payload", None)
                    cfg = json.loads(raw_pay) if isinstance(raw_pay, str) and raw_pay.strip() else None
                if cfg is None:
                    raise ValueError("save_watch_config 需要提供 --config、--config-file 或 --payload")
                payload = run_action(args.db, "save_watch_config", payload=cfg, merge_config=False)
            elif cmd == "scan_file_versions":
                cfg = _load_json_config_arg(args.config, args.config_file)
                if cfg is None:
                    raw_pay = getattr(args, "payload", None)
                    cfg = json.loads(raw_pay) if isinstance(raw_pay, str) and raw_pay.strip() else None
                payload = run_action(
                    args.db,
                    "scan_file_versions",
                    payload=cfg,
                    save_flag=bool(args.save),
                    merge_config=False,
                )
            elif cmd == "list_versioned_files":
                payload = run_action(args.db, "list_versioned_files", limit=args.limit, offset=args.offset)
            elif cmd == "list_file_versions":
                raw_pay = getattr(args, "payload", None)
                parsed_pay = json.loads(raw_pay) if isinstance(raw_pay, str) and raw_pay.strip() else {}
                if args.file_path:
                    parsed_pay["file_path"] = args.file_path
                payload = run_action(
                    args.db,
                    "list_file_versions",
                    limit=args.limit,
                    offset=args.offset,
                    payload=parsed_pay,
                )
            elif cmd == "restore_file_version":
                raw_pay = getattr(args, "payload", None)
                parsed_pay = json.loads(raw_pay) if isinstance(raw_pay, str) and raw_pay.strip() else {}
                if args.version_id:
                    parsed_pay["version_id"] = args.version_id
                if args.mode:
                    parsed_pay["mode"] = args.mode
                if args.target_path:
                    parsed_pay["target_path"] = args.target_path
                payload = run_action(args.db, "restore_file_version", payload=parsed_pay)
            else:
                raise ValueError(f"未知子命令: {cmd}")
        except Exception as exc:
            err_payload = {
                "ok": False,
                "command": getattr(args, "command", "unknown"),
                "error": str(exc),
            }
            sys.stdout.write(json.dumps(err_payload, ensure_ascii=False) + "\n")
            return 1

        sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
        return 0

    if argv_list and argv_list[0] in ("-h", "--help"):
        _build_subcommand_parser().print_help()
        return 0

    # 2. UI 组 --action 模式 或 M1/B 组传统查询与视图模式
    parser = _build_legacy_and_action_parser()
    args = parser.parse_args(argv_list)

    if args.action is None:
        result = run_bridge(
            db_path=args.db,
            query=args.query,
            selected_id=args.selected_id,
            project=args.project,
            order=args.order,
            view=args.view,
            include_ui_meta=False,
            enable_vector=bool(args.vector),
        )
    else:
        parsed_payload: dict[str, Any] | None = None
        if args.payload is not None and args.payload.strip():
            try:
                loaded = json.loads(sys.stdin.read() if args.payload=="-" else args.payload)
                if not isinstance(loaded, dict):
                    raise ValueError("payload 必须是 JSON 对象")
                parsed_payload = loaded
            except Exception as exc:
                err = {
                    "ok": False,
                    "action": args.action,
                    "error": f"无效的 --payload JSON：{exc}",
                }
                sys.stdout.write(json.dumps(err, ensure_ascii=False) + "\n")
                return 0
        if args.tier is not None:
            parsed_payload = dict(parsed_payload) if isinstance(parsed_payload, dict) else {}
            parsed_payload.setdefault("tier", args.tier)
        try:
            result = run_action(
                args.db,
                args.action,
                query=args.query,
                selected_id=args.selected_id,
                project=args.project,
                source=args.source,
                order=args.order or "desc",
                limit=args.limit,
                offset=args.offset,
                payload=parsed_payload,
                merge_config=True,
                enable_vector=bool(args.vector),
            )
        except Exception as exc:
            result = {
                "ok": False,
                "action": args.action,
                "error": str(exc),
            }

    sys.stdout.write(json.dumps(result, ensure_ascii=False) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
