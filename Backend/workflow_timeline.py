"""M7-3 做事过程工作流时间线串联 + 行为检索与智能复盘融合模块（纯 Python 标准库）。

核心职责（只读查询本地 SQLite，不修改表结构，缺表/空库优雅降级）：
1. `build_workflow_sessions`: 联合 `activity_events`、`file_versions`、`events` 三张表，
   按时间间隔（默认 30 分钟）自动聚类为「做事过程工作流会话」，推断主项目、生成中文摘要与分类计数。
2. `search_activity_events`: 针对 `activity_events` 提供中英文多词拆分、URL/域名匹配、
   项目过滤与轻度模糊容错检索，返回可直接融入 `smart_search.py` 的标准化候选结构。
3. `gather_activity_review_evidence`: 按价值优先级（`quick_note` > `web_clip` > `clipboard`
   > `browser_visit` > `window_focus`）抽取高信号行为记录，输出可直接并入 `smart_review.py`
   的一手核验证据结构（标注真实来源与时间戳，绝不编造）。
"""

from __future__ import annotations

from contextlib import closing
from datetime import datetime, timedelta, timezone, tzinfo
import hashlib
import os
from pathlib import Path
import re
import sqlite3
from bundled_tools import sqlite_connect as _sqlite_connect
from typing import Any, Iterable
from urllib.parse import urlparse

try:
    import collector  # type: ignore[import-not-found]
except ImportError:
    collector = None  # type: ignore[assignment]

__all__ = [
    "ACTIVITY_KIND_LABELS",
    "ACTIVITY_REVIEW_PRIORITY",
    "build_workflow_sessions",
    "search_activity_events",
    "gather_activity_review_evidence",
]

# 统一事件类型中文标签
ACTIVITY_KIND_LABELS: dict[str, str] = {
    "quick_note": "手记",
    "web_clip": "正文",
    "clipboard": "剪贴板",
    "browser_visit": "网页",
    "window_focus": "窗口",
    "file_version": "文档",
    "ai_chat": "AI对话",
    "chat": "聊天",
    "document": "文档资料",
}

# 复盘证据价值优先级（数值越大越优先）
ACTIVITY_REVIEW_PRIORITY: dict[str, int] = {
    "quick_note": 5,
    "web_clip": 4,
    "clipboard": 3,
    "browser_visit": 2,
    "window_focus": 1,
}

# 工作流摘要中各类别的展示顺序与中文模板
_HEADLINE_ORDER: tuple[tuple[str, str], ...] = (
    ("browser_visit", "浏览 {n} 网页"),
    ("web_clip", "保存 {n} 正文"),
    ("file_version", "修改 {n} 文档"),
    ("document", "{n} 份文档资料"),
    ("quick_note", "{n} 条手记"),
    ("clipboard", "{n} 条剪贴板"),
    ("ai_chat", "{n} 次 AI 对话"),
    ("chat", "{n} 条聊天"),
    ("window_focus", "切换 {n} 窗口"),
)

# 推断项目名时，高信号事件权重更高
_PROJECT_INFER_WEIGHT: dict[str, float] = {
    "quick_note": 3.0,
    "file_version": 2.6,
    "document": 2.4,
    "web_clip": 2.4,
    "ai_chat": 2.2,
    "chat": 1.8,
    "clipboard": 1.6,
    "browser_visit": 1.2,
    "window_focus": 0.8,
}

# 搜索时按类型给予轻量先验加分（相关性始终占主导）
_SEARCH_KIND_PRIOR: dict[str, float] = {
    "quick_note": 0.35,
    "web_clip": 0.30,
    "clipboard": 0.18,
    "browser_visit": 0.12,
    "window_focus": 0.04,
}

# kind 别名归一化
_KIND_ALIASES: dict[str, str] = {
    "browser_visit": "browser_visit",
    "browser": "browser_visit",
    "web": "browser_visit",
    "网页": "browser_visit",
    "web_clip": "web_clip",
    "clip": "web_clip",
    "正文": "web_clip",
    "clipboard": "clipboard",
    "剪贴板": "clipboard",
    "window_focus": "window_focus",
    "window": "window_focus",
    "窗口": "window_focus",
    "quick_note": "quick_note",
    "note": "quick_note",
    "手记": "quick_note",
    "file_version": "file_version",
    "version": "file_version",
    "doc": "file_version",
    "文档": "file_version",
    "document": "document",
    "documents": "document",
    "普通文档": "document",
    "文档资料": "document",
    "ai_chat": "ai_chat",
    "event": "ai_chat",
    "events": "ai_chat",
    "ai": "ai_chat",
    "ai对话": "ai_chat",
    "chat": "chat",
    "wechat": "chat",
    "微信": "chat",
    "聊天": "chat",
}

_ALL_WORKFLOW_KINDS: tuple[str, ...] = (
    "browser_visit",
    "web_clip",
    "clipboard",
    "window_focus",
    "quick_note",
    "file_version",
    "document",
    "ai_chat",
    "chat",
)

_GENERIC_DIR_NAMES: frozenset[str] = frozenset(
    {
        "",
        ".",
        "/",
        "users",
        "home",
        "desktop",
        "documents",
        "downloads",
        "tmp",
        "var",
        "private",
        "src",
        "sources",
        "backend",
        "frontend",
        "docs",
        "tests",
        "test",
        "scripts",
        "build",
        "dist",
        "workdir",
        "个人数字记忆",
    }
)

_BROAD_REVIEW_HINTS: tuple[str, ...] = (
    "整理",
    "复盘",
    "总结",
    "汇总",
    "回顾",
    "梳理",
    "盘点",
    "进展",
    "变化",
    "工作流",
    "过程",
    "过去",
    "本周",
    "本月",
    "近期",
    "最近",
    "所有",
    "全部",
)

_STOP_TERMS: frozenset[str] = frozenset(
    {
        "整理",
        "复盘",
        "总结",
        "汇总",
        "回顾",
        "梳理",
        "盘点",
        "一下",
        "帮我",
        "请问",
        "过去",
        "最近",
        "近期",
        "本周",
        "本月",
        "一个月",
        "不同",
        "工具",
        "项目",
        "文档",
        "重点",
        "变化",
        "进展",
        "关键",
        "决策",
        "工作",
        "记录",
        "所有",
        "全部",
        "以及",
        "相关",
        "内容",
    }
)

_ISO_RE = re.compile(
    r"^\s*(\d{4})[-/](\d{1,2})[-/](\d{1,2})"
    r"(?:[T\s]+(\d{1,2}):(\d{1,2})(?::(\d{1,2})(?:\.(\d+))?)?)?"
    r"\s*(Z|z|[+-]\d{2}:?\d{2})?\s*$"
)
_CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff]+")
_ASCII_TOKEN_RE = re.compile(r"[a-z0-9][a-z0-9._:/-]*", re.IGNORECASE)
_DOMAIN_LIKE_RE = re.compile(r"^(?:https?://)?([a-z0-9-]+(?:\.[a-z0-9-]+)+)(?:/.*)?$", re.IGNORECASE)
_WHITESPACE_RE = re.compile(r"\s+")


def _local_tz() -> tzinfo:
    return datetime.now().astimezone().tzinfo or timezone.utc


def _apply_visible_events_filter(conn: sqlite3.Connection) -> None:
    """Apply collector.filter_visible_events(conn) TEMP VIEW mask if available."""
    mod = collector
    if mod is None:
        try:
            import collector as runtime_collector  # type: ignore[import-not-found]
            mod = runtime_collector
        except ImportError:
            return
    filter_fn = getattr(mod, "filter_visible_events", None)
    if callable(filter_fn):
        filter_fn(conn)


def _classify_event_kind(source: str, plugin: str | None = None) -> str:
    """区分微信聊天(chat)、普通文档(document)与 AI 对话(ai_chat)，微信消息绝不计入 AI 次数。"""
    src_low = (source or "").strip().lower()
    plug_low = (plugin or "").strip().lower()
    if (
        src_low in ("wechat", "wx", "微信", "wechat_export")
        or plug_low in ("wechat", "wx")
        or "wechat" in src_low
        or "微信" in src_low
    ):
        return "chat"
    if (
        src_low in ("documents", "document", "普通文档", "本地文档")
        or plug_low in ("documents", "document")
    ):
        return "document"
    return "ai_chat"


def _parse_utc_dt(raw: Any, *, default_tz: tzinfo | None = None) -> datetime | None:
    """将常见 ISO-8601 / Unix 时间戳解析为 UTC datetime；无时区时间按确认的来源/本地时区解析，带偏移按原始偏移解析。"""
    if raw is None or isinstance(raw, bool):
        return None
    fallback_tz = default_tz or _local_tz()
    if isinstance(raw, datetime):
        dt = raw if raw.tzinfo is not None else raw.replace(tzinfo=fallback_tz)
        return dt.astimezone(timezone.utc)
    if isinstance(raw, (int, float)):
        val = float(raw)
        if val <= 0:
            return None
        sec = val / 1000.0 if abs(val) >= 1e11 else val
        try:
            return datetime.fromtimestamp(sec, tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None

    text = str(raw).strip()
    if not text:
        return None

    if re.fullmatch(r"\d+(?:\.\d+)?", text):
        return _parse_utc_dt(float(text), default_tz=fallback_tz)

    m = _ISO_RE.match(text)
    if not m:
        return None
    try:
        year, month, day = int(m.group(1)), int(m.group(2)), int(m.group(3))
        hour = int(m.group(4) or 0)
        minute = int(m.group(5) or 0)
        second = int(m.group(6) or 0)
        frac = m.group(7) or ""
        microsecond = int((frac + "000000")[:6]) if frac else 0
        tz_tok = m.group(8)
        if not tz_tok:
            tz: tzinfo = fallback_tz
        elif tz_tok.upper() == "Z":
            tz = timezone.utc
        else:
            sign = 1 if tz_tok[0] == "+" else -1
            digits = tz_tok[1:].replace(":", "")
            tz = timezone(timedelta(hours=sign * int(digits[:2]), minutes=sign * int(digits[2:4])))
        return datetime(year, month, day, hour, minute, second, microsecond, tzinfo=tz).astimezone(timezone.utc)
    except ValueError:
        return None


def _to_iso_utc(dt: datetime | None, fallback: str = "") -> str:
    if dt is None:
        return fallback
    return dt.astimezone(timezone.utc).replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")


def _format_display_time(
    dt: datetime | None,
    fallback: str = "",
    *,
    target_tz: tzinfo | None = None,
) -> str:
    if dt is None:
        return (fallback or "")[:19] or "未知时间"
    return dt.astimezone(target_tz or _local_tz()).strftime("%Y-%m-%d %H:%M")


def _normalize_project_filter(project: str | None) -> str | None:
    if not isinstance(project, str):
        return None
    cleaned = project.strip()
    if not cleaned or cleaned in ("全部", "全部项目", "all", "ALL", "*"):
        return None
    return cleaned


def _normalize_kind_filter(kind_filter: str | Iterable[str] | None) -> set[str] | None:
    if kind_filter is None:
        return None
    raw_items: list[str] = []
    if isinstance(kind_filter, str):
        for part in re.split(r"[,，\s]+", kind_filter.strip()):
            if part:
                raw_items.append(part)
    else:
        for item in kind_filter:
            if item is not None:
                text = str(item).strip()
                if text:
                    raw_items.append(text)
    if not raw_items:
        return None

    normalized: set[str] = set()
    for item in raw_items:
        low = item.lower()
        if low in ("all", "全部", "*"):
            return None
        normalized.add(_KIND_ALIASES.get(low, low))
    return normalized


def _infer_project_from_path(path_str: str | None) -> str:
    """从文件路径向上提取最像项目名的目录，跳过通用容器目录。"""
    text = (path_str or "").strip()
    if not text:
        return "未分类"
    p = Path(text)
    # 若路径以文件结尾则从父目录开始；否则从自身开始
    candidates = list(p.parents) if "." in p.name else [p, *p.parents]
    for parent in candidates[:6]:
        name = parent.name.strip()
        if not name:
            continue
        low = name.lower()
        if low in _GENERIC_DIR_NAMES:
            continue
        if re.fullmatch(r"tmp[a-z0-9_]{5,}", low):
            continue
        return name
    return "未分类"


def _compact_snippet(text: str, max_len: int = 200) -> str:
    clean = _WHITESPACE_RE.sub(" ", (text or "").strip())
    if len(clean) <= max_len:
        return clean
    return clean[: max_len - 1].rstrip() + "…"


def _open_readonly_db(db_path: str | os.PathLike[str]) -> sqlite3.Connection | None:
    """以只读方式打开 SQLite；若文件不存在或为空则返回 None，绝不新建空库。"""
    db_file = Path(os.path.expanduser(os.fspath(db_path)))
    if not db_file.is_file():
        return None
    try:
        if db_file.stat().st_size == 0:
            return None
    except OSError:
        return None

    try:
        conn = _sqlite_connect(f"file:{db_file.as_posix()}?mode=ro", uri=True)
    except sqlite3.Error:
        try:
            conn = _sqlite_connect(str(db_file))
        except sqlite3.Error:
            return None
    conn.row_factory = sqlite3.Row
    return conn


def _get_tables_and_columns(conn: sqlite3.Connection) -> dict[str, set[str]]:
    """安全探测当前 SQLite 存在的表及其列名。"""
    result: dict[str, set[str]] = {}
    try:
        rows = conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    except sqlite3.Error:
        return result
    for row in rows:
        tname = str(row[0])
        if tname not in ("activity_events", "file_versions", "events"):
            continue
        try:
            cols = {str(r[1]) for r in conn.execute(f"PRAGMA table_info({tname})").fetchall()}
            result[tname] = cols
        except sqlite3.Error:
            continue
    return result


def _project_matches(candidate: str | None, project_filter: str | None) -> bool:
    if project_filter is None:
        return True
    cand = (candidate or "").strip()
    if not cand:
        return False
    return cand.lower() == project_filter.lower()


def _extract_domain(url: str | None) -> str:
    raw = (url or "").strip()
    if not raw:
        return ""
    if "://" not in raw:
        m = _DOMAIN_LIKE_RE.match(raw)
        return m.group(1).lower() if m else ""
    try:
        host = (urlparse(raw).hostname or "").lower()
    except ValueError:
        return ""
    if host.startswith("www."):
        host = host[4:]
    return host


def _build_session_headline(primary_project: str, counts: dict[str, int]) -> str:
    parts: list[str] = []
    for kind, tmpl in _HEADLINE_ORDER:
        n = int(counts.get(kind, 0))
        if n > 0:
            parts.append(tmpl.format(n=n))
    if not parts:
        return f"{primary_project} · 工作流记录"
    return f"{primary_project} · " + " + ".join(parts[:5])


def _infer_primary_project(items: list[dict[str, Any]]) -> str:
    scores: dict[str, float] = {}
    latest_ts: dict[str, float] = {}
    display_name: dict[str, str] = {}

    for item in items:
        proj = str(item.get("project") or "").strip()
        if not proj or proj == "未分类":
            continue
        key = proj.lower()
        weight = _PROJECT_INFER_WEIGHT.get(str(item.get("kind") or ""), 1.0)
        scores[key] = scores.get(key, 0.0) + weight
        ts = float(item.get("_epoch_sec") or 0.0)
        if ts >= latest_ts.get(key, -1.0):
            latest_ts[key] = ts
            display_name[key] = proj

    if not scores:
        return "未分类"
    best_key = max(scores.keys(), key=lambda k: (scores[k], latest_ts.get(k, 0.0), k))
    return display_name[best_key]


def build_workflow_sessions(
    db_path: str | os.PathLike[str],
    *,
    days: int = 7,
    project: str | None = None,
    kind_filter: str | Iterable[str] | None = None,
    gap_minutes: int = 30,
    limit: int = 50,
    source_tz: tzinfo | None = None,
    target_tz: tzinfo | None = None,
) -> dict[str, Any]:
    """跨源聚合「做事过程」工作流会话（activity_events + file_versions + events）。"""
    safe_days = max(0, int(days)) if days is not None else 0
    safe_gap = max(1, int(gap_minutes or 30))
    safe_limit = max(1, min(int(limit or 50), 500))
    proj_filter = _normalize_project_filter(project)
    allowed_kinds = _normalize_kind_filter(kind_filter)
    cutoff_dt = (datetime.now(timezone.utc) - timedelta(days=safe_days)) if safe_days > 0 else None
    eff_source_tz = source_tz or _local_tz()
    eff_target_tz = target_tz or _local_tz()

    empty_payload = {
        "ok": True,
        "days": safe_days,
        "project": proj_filter,
        "gap_minutes": safe_gap,
        "total_sessions": 0,
        "total_items": 0,
        "available_projects": [],
        "sessions": [],
    }

    conn = _open_readonly_db(db_path)
    if conn is None:
        return empty_payload

    unified_items: list[dict[str, Any]] = []
    available_projects: set[str] = set()

    with closing(conn):
        schema = _get_tables_and_columns(conn)
        if not schema:
            return empty_payload

        # 1. 读取 activity_events（网页/正文/剪贴板/窗口/手记）
        activity_kinds = {"browser_visit", "web_clip", "clipboard", "window_focus", "quick_note"}
        if "activity_events" in schema and (allowed_kinds is None or bool(allowed_kinds & activity_kinds)):
            cols = schema["activity_events"]
            wanted = [
                c
                for c in (
                    "event_id",
                    "kind",
                    "source_app",
                    "title",
                    "content",
                    "url",
                    "project",
                    "duration_sec",
                    "occurred_at",
                )
                if c in cols
            ]
            if "event_id" in wanted and "kind" in wanted and "occurred_at" in wanted:
                try:
                    rows = conn.execute(
                        f"SELECT {', '.join(wanted)} FROM activity_events ORDER BY occurred_at DESC LIMIT 5000"
                    ).fetchall()
                except sqlite3.Error:
                    rows = []

                for row in rows:
                    rd = dict(row)
                    kind = str(rd.get("kind") or "").strip()
                    if not kind:
                        continue
                    if allowed_kinds is not None and kind not in allowed_kinds:
                        continue
                    dt = _parse_utc_dt(rd.get("occurred_at"), default_tz=eff_source_tz)
                    if dt is None:
                        continue
                    if cutoff_dt is not None and dt < cutoff_dt:
                        continue

                    proj = str(rd.get("project") or "").strip() or "未分类"
                    if proj != "未分类":
                        available_projects.add(proj)
                    if not _project_matches(proj, proj_filter):
                        continue

                    title = str(rd.get("title") or "").strip()
                    content = str(rd.get("content") or "").strip()
                    url = str(rd.get("url") or "").strip() or None
                    source_app = str(rd.get("source_app") or "").strip()
                    duration_sec = max(0, int(rd.get("duration_sec") or 0))
                    snippet_src = content or title or (url or "")
                    if not title:
                        title = _compact_snippet(content, 48) if content else (
                            _extract_domain(url) or ACTIVITY_KIND_LABELS.get(kind, kind)
                        )

                    event_id = str(rd["event_id"])
                    unified_items.append(
                        {
                            "item_id": f"activity:{event_id}",
                            "event_id": event_id,
                            "kind": kind,
                            "kind_label": ACTIVITY_KIND_LABELS.get(kind, kind),
                            "source_table": "activity_events",
                            "source_app": source_app or ACTIVITY_KIND_LABELS.get(kind, kind),
                            "title": title,
                            "snippet": _compact_snippet(snippet_src, 180),
                            "url": url,
                            "project": proj,
                            "duration_sec": duration_sec,
                            "occurred_at": _to_iso_utc(dt, str(rd.get("occurred_at") or "")),
                            "display_time": _format_display_time(dt, target_tz=eff_target_tz),
                            "file_path": None,
                            "version_id": None,
                            "_epoch_sec": dt.timestamp(),
                        }
                    )

        # 2. 读取 file_versions（文档版本演变）
        if "file_versions" in schema and (allowed_kinds is None or "file_version" in allowed_kinds):
            cols = schema["file_versions"]
            wanted = [
                c
                for c in (
                    "version_id",
                    "file_path",
                    "file_name",
                    "version_num",
                    "size_bytes",
                    "captured_at",
                    "trigger_type",
                    "note",
                )
                if c in cols
            ]
            if "version_id" in wanted and "captured_at" in wanted:
                try:
                    rows = conn.execute(
                        f"SELECT {', '.join(wanted)} FROM file_versions ORDER BY captured_at DESC LIMIT 2000"
                    ).fetchall()
                except sqlite3.Error:
                    rows = []

                for row in rows:
                    rd = dict(row)
                    dt = _parse_utc_dt(rd.get("captured_at"), default_tz=eff_source_tz)
                    if dt is None:
                        continue
                    if cutoff_dt is not None and dt < cutoff_dt:
                        continue

                    fp = str(rd.get("file_path") or "").strip()
                    fname = str(rd.get("file_name") or (Path(fp).name if fp else "未命名文档")).strip()
                    proj = _infer_project_from_path(fp)
                    if proj != "未分类":
                        available_projects.add(proj)
                    if not _project_matches(proj, proj_filter):
                        continue

                    ver_num = int(rd.get("version_num") or 1)
                    size_bytes = int(rd.get("size_bytes") or 0)
                    note = str(rd.get("note") or "").strip()
                    snippet = f"保存《{fname}》v{ver_num}（{size_bytes} B）"
                    if note:
                        snippet += f" · {note}"
                    ver_id = str(rd["version_id"])

                    unified_items.append(
                        {
                            "item_id": f"version:{ver_id}",
                            "event_id": ver_id,
                            "kind": "file_version",
                            "kind_label": ACTIVITY_KIND_LABELS["file_version"],
                            "source_table": "file_versions",
                            "source_app": "文件历史",
                            "title": f"{fname} (v{ver_num})",
                            "snippet": _compact_snippet(snippet, 180),
                            "url": None,
                            "project": proj,
                            "duration_sec": 0,
                            "occurred_at": _to_iso_utc(dt, str(rd.get("captured_at") or "")),
                            "display_time": _format_display_time(dt, target_tz=eff_target_tz),
                            "file_path": fp or None,
                            "version_id": ver_id,
                            "_epoch_sec": dt.timestamp(),
                        }
                    )

        # 3. 读取 events（AI 对话 / 微信聊天 / 普通文档，经 TEMP VIEW 遮蔽未授权记录）
        event_kinds = {"ai_chat", "chat", "document"}
        if "events" in schema and (allowed_kinds is None or bool(allowed_kinds & event_kinds)):
            _apply_visible_events_filter(conn)
            cols = schema["events"]
            wanted = [
                c
                for c in ("source", "id", "text", "project", "timestamp", "title", "source_file", "cwd", "plugin")
                if c in cols
            ]
            if "source" in wanted and "id" in wanted and "timestamp" in wanted:
                try:
                    rows = conn.execute(
                        f"SELECT {', '.join(wanted)} FROM events WHERE timestamp IS NOT NULL AND timestamp != '' "
                        "ORDER BY timestamp DESC LIMIT 2000"
                    ).fetchall()
                except sqlite3.Error:
                    rows = []

                for row in rows:
                    rd = dict(row)
                    src = str(rd.get("source") or "AI").strip()
                    ev_kind = _classify_event_kind(src, rd.get("plugin"))
                    if allowed_kinds is not None and ev_kind not in allowed_kinds:
                        continue
                    dt = _parse_utc_dt(rd.get("timestamp"), default_tz=eff_source_tz)
                    if dt is None:
                        continue
                    if cutoff_dt is not None and dt < cutoff_dt:
                        continue

                    proj = str(rd.get("project") or "").strip()
                    if not proj:
                        proj = _infer_project_from_path(str(rd.get("cwd") or rd.get("source_file") or ""))
                    if proj != "未分类":
                        available_projects.add(proj)
                    if not _project_matches(proj, proj_filter):
                        continue

                    eid = str(rd.get("id") or "").strip()
                    text = str(rd.get("text") or "").strip()
                    default_title_prefix = "微信聊天" if ev_kind == "chat" else ("文档资料" if ev_kind == "document" else f"{src} 对话")
                    title = str(rd.get("title") or "").strip() or f"{default_title_prefix} · {eid}"
                    uid = f"{src}:{eid}"

                    unified_items.append(
                        {
                            "item_id": f"event:{uid}",
                            "event_id": uid,
                            "kind": ev_kind,
                            "kind_label": ACTIVITY_KIND_LABELS.get(ev_kind, ev_kind),
                            "source_table": "events",
                            "source_app": src,
                            "title": title,
                            "snippet": _compact_snippet(text or title, 180),
                            "url": None,
                            "project": proj,
                            "duration_sec": 0,
                            "occurred_at": _to_iso_utc(dt, str(rd.get("timestamp") or "")),
                            "display_time": _format_display_time(dt, target_tz=eff_target_tz),
                            "file_path": str(rd.get("source_file") or "").strip() or None,
                            "version_id": None,
                            "_epoch_sec": dt.timestamp(),
                        }
                    )

    if not unified_items:
        empty_payload["available_projects"] = sorted(available_projects)
        return empty_payload

    # 按时间升序排列并按 gap_minutes 切分工作流会话
    unified_items.sort(key=lambda x: (x["_epoch_sec"], x["item_id"]))
    gap_sec = safe_gap * 60.0

    raw_clusters: list[list[dict[str, Any]]] = []
    current_cluster: list[dict[str, Any]] = [unified_items[0]]
    for item in unified_items[1:]:
        prev_ts = current_cluster[-1]["_epoch_sec"]
        if (item["_epoch_sec"] - prev_ts) > gap_sec:
            raw_clusters.append(current_cluster)
            current_cluster = [item]
        else:
            current_cluster.append(item)
    raw_clusters.append(current_cluster)

    sessions: list[dict[str, Any]] = []
    for cluster in raw_clusters:
        start_ts = cluster[0]["_epoch_sec"]
        end_ts = cluster[-1]["_epoch_sec"]
        span_sec = max(0.0, end_ts - start_ts)
        # 若为单条或同秒事件，结合自身持续时长估算分钟数
        if span_sec == 0.0:
            dur_sum = sum(int(x.get("duration_sec") or 0) for x in cluster)
            duration_minutes = int(round(dur_sum / 60.0)) if dur_sum > 0 else 0
        else:
            duration_minutes = max(1, int(round(span_sec / 60.0)))

        counts = {k: 0 for k in _ALL_WORKFLOW_KINDS}
        for it in cluster:
            k = it["kind"]
            counts[k] = counts.get(k, 0) + 1

        primary_project = _infer_primary_project(cluster)
        headline = _build_session_headline(primary_project, counts)

        seed = f"{cluster[0]['occurred_at']}|{cluster[0]['item_id']}|{len(cluster)}"
        session_id = "wf-" + hashlib.sha1(seed.encode("utf-8")).hexdigest()[:12]

        public_items = [{k: v for k, v in it.items() if not k.startswith("_")} for it in cluster]
        sessions.append(
            {
                "session_id": session_id,
                "started_at": cluster[0]["occurred_at"],
                "ended_at": cluster[-1]["occurred_at"],
                "display_start": cluster[0]["display_time"],
                "display_end": cluster[-1]["display_time"],
                "duration_minutes": duration_minutes,
                "primary_project": primary_project,
                "headline": headline,
                "counts": counts,
                "item_count": len(public_items),
                "items": public_items,
                "_end_epoch": end_ts,
            }
        )

    # 最新工作流排在最前
    sessions.sort(key=lambda s: (s["_end_epoch"], s["session_id"]), reverse=True)
    total_sessions = len(sessions)
    selected = [{k: v for k, v in s.items() if not k.startswith("_")} for s in sessions[:safe_limit]]

    return {
        "ok": True,
        "days": safe_days,
        "project": proj_filter,
        "gap_minutes": safe_gap,
        "total_sessions": total_sessions,
        "total_items": sum(s["item_count"] for s in selected),
        "available_projects": sorted(available_projects),
        "sessions": selected,
    }


def _damerau_within(a: str, b: str, max_dist: int) -> int | None:
    """带早停的轻量 Damerau-Levenshtein 距离；超过 max_dist 返回 None。"""
    la, lb = len(a), len(b)
    if abs(la - lb) > max_dist:
        return None
    if a == b:
        return 0
    if la == 0:
        return lb if lb <= max_dist else None
    if lb == 0:
        return la if la <= max_dist else None

    prev2: list[int] | None = None
    prev1 = list(range(lb + 1))
    for i in range(1, la + 1):
        curr = [i] + [0] * lb
        row_min = i
        ca = a[i - 1]
        for j in range(1, lb + 1):
            cost = 0 if ca == b[j - 1] else 1
            val = min(prev1[j] + 1, curr[j - 1] + 1, prev1[j - 1] + cost)
            if (
                prev2 is not None
                and i > 1
                and j > 1
                and ca == b[j - 2]
                and a[i - 2] == b[j - 1]
            ):
                val = min(val, prev2[j - 2] + 1)
            curr[j] = val
            if val < row_min:
                row_min = val
        if row_min > max_dist:
            return None
        prev2 = prev1
        prev1 = curr
    return prev1[lb] if prev1[lb] <= max_dist else None


def _tokenize_search_query(query: str) -> dict[str, Any]:
    """拆分中英文多词、识别域名/URL 片段并准备中文子词。"""
    raw = (query or "").strip()
    low = raw.lower()
    if not raw:
        return {"raw": "", "low": "", "terms": [], "domains": []}

    terms: list[str] = []
    domains: list[str] = []
    seen: set[str] = set()

    for m in _ASCII_TOKEN_RE.finditer(low):
        tok = m.group(0).strip("._:/-")
        if not tok:
            continue
        dm = _DOMAIN_LIKE_RE.match(tok)
        if dm:
            dom = dm.group(1).lower()
            if dom.startswith("www."):
                dom = dom[4:]
            if dom not in domains:
                domains.append(dom)
            if dom not in seen:
                seen.add(dom)
                terms.append(dom)
            # 同时提取域名中的主标签（如 github / python）
            for label in dom.split("."):
                if len(label) >= 3 and label not in ("com", "org", "net", "gov", "edu", "www") and label not in seen:
                    seen.add(label)
                    terms.append(label)
        else:
            for part in re.split(r"[/._:-]+", tok):
                if len(part) >= 2 and part not in seen:
                    seen.add(part)
                    terms.append(part)
            if tok not in seen and len(tok) >= 2:
                seen.add(tok)
                terms.append(tok)

    for m in _CJK_RUN_RE.finditer(raw):
        seg = m.group(0)
        if seg and seg not in seen:
            seen.add(seg)
            terms.append(seg)

    # 避免极长查询导致过多 term
    return {"raw": raw, "low": low, "terms": terms[:16], "domains": domains}


def _cjk_fuzzy_hit(term: str, haystack: str) -> float:
    """对长度 >= 3 的中文词执行轻度模糊匹配（单字错别字或 2-gram 重叠）。"""
    tlen = len(term)
    if tlen < 3 or not haystack:
        return 0.0

    # 1) 2-gram 重叠检测（适合多字词局部变体或插入单字）
    bigrams = [term[i : i + 2] for i in range(tlen - 1)]
    hits = sum(1 for bg in bigrams if bg in haystack)
    if hits > 0:
        ratio = hits / len(bigrams)
        if ratio >= 0.5:
            return 0.55 + 0.25 * ratio

    # 2) 等长滑窗单字错别字（仅在长度 <= 6 且存在至少首尾之一匹配时检查，保证极快）
    if tlen <= 6 and (term[0] in haystack or term[-1] in haystack):
        cjk_segments = _CJK_RUN_RE.findall(haystack)
        for seg in cjk_segments:
            if len(seg) < tlen:
                continue
            for idx in range(0, len(seg) - tlen + 1):
                window = seg[idx : idx + tlen]
                diff = sum(1 for a, b in zip(term, window) if a != b)
                if diff == 1:
                    return 0.65
    return 0.0


def _ascii_fuzzy_hit(term: str, ascii_words: list[str]) -> float:
    """对英文词执行轻度拼写错字容错（编辑距离 <= 1 或长词 <= 2）。"""
    tlen = len(term)
    if tlen < 4 or not ascii_words:
        return 0.0
    max_dist = 1 if tlen < 7 else 2
    best = 0.0
    for w in ascii_words:
        if abs(len(w) - tlen) > max_dist:
            continue
        # 首尾字符至少有一个在附近以加速剪枝
        if w[0] != term[0] and w[-1] != term[-1] and max_dist == 1:
            continue
        dist = _damerau_within(term, w, max_dist)
        if dist is not None and dist > 0:
            score = 0.72 if dist == 1 else 0.52
            if score > best:
                best = score
                if dist == 1:
                    break
    return best


def _extract_centered_snippet(content: str, title: str, url: str | None, terms: list[str], max_len: int = 200) -> str:
    """围绕最先命中的关键词截取上下文摘要；无正文时回退标题或 URL。"""
    source_text = _WHITESPACE_RE.sub(" ", (content or "").strip())
    if not source_text:
        return _compact_snippet(title or (url or ""), max_len)
    if len(source_text) <= max_len:
        return source_text

    low = source_text.lower()
    pos = -1
    for t in terms:
        idx = low.find(t.lower())
        if idx >= 0:
            pos = idx
            break
    if pos < 0:
        return source_text[: max_len - 1].rstrip() + "…"

    start = max(0, pos - 45)
    end = min(len(source_text), start + max_len)
    prefix = "…" if start > 0 else ""
    suffix = "…" if end < len(source_text) else ""
    return prefix + source_text[start:end].strip() + suffix


def search_activity_events(
    db_path: str | os.PathLike[str],
    query: str,
    *,
    project: str | None = None,
    kind: str | Iterable[str] | None = None,
    limit: int = 30,
) -> list[dict[str, Any]]:
    """检索 activity_events，返回可直接融入 smart_search.py 的标准候选列表。"""
    safe_limit = max(1, min(int(limit or 30), 200))
    proj_filter = _normalize_project_filter(project)
    allowed_kinds = _normalize_kind_filter(kind)
    qinfo = _tokenize_search_query(query)
    terms: list[str] = qinfo["terms"]
    query_domains: list[str] = qinfo["domains"]
    raw_query_low: str = qinfo["low"]

    if not raw_query_low and proj_filter is None and allowed_kinds is None:
        return []

    conn = _open_readonly_db(db_path)
    if conn is None:
        return []

    rows: list[sqlite3.Row] = []
    with closing(conn):
        schema = _get_tables_and_columns(conn)
        if "activity_events" not in schema:
            return []
        cols = schema["activity_events"]
        wanted = [
            c
            for c in (
                "event_id",
                "kind",
                "source_app",
                "title",
                "content",
                "url",
                "project",
                "duration_sec",
                "occurred_at",
            )
            if c in cols
        ]
        if "event_id" not in wanted or "kind" not in wanted:
            return []

        where_parts: list[str] = []
        params: list[Any] = []
        if proj_filter is not None and "project" in cols:
            where_parts.append("LOWER(project) = LOWER(?)")
            params.append(proj_filter)
        if allowed_kinds is not None:
            placeholders = ", ".join("?" for _ in allowed_kinds)
            where_parts.append(f"kind IN ({placeholders})")
            params.extend(sorted(allowed_kinds))

        where_sql = f"WHERE {' AND '.join(where_parts)}" if where_parts else ""
        order_sql = "ORDER BY occurred_at DESC" if "occurred_at" in cols else "ORDER BY rowid DESC"
        try:
            rows = conn.execute(
                f"SELECT {', '.join(wanted)} FROM activity_events {where_sql} {order_sql} LIMIT 5000",
                params,
            ).fetchall()
        except sqlite3.Error:
            return []

    if not rows:
        return []

    now_ts = datetime.now(timezone.utc).timestamp()
    candidates: list[dict[str, Any]] = []

    for row in rows:
        rd = dict(row)
        ev_kind = str(rd.get("kind") or "").strip()
        title = str(rd.get("title") or "").strip()
        content = str(rd.get("content") or "").strip()
        url = str(rd.get("url") or "").strip() or None
        source_app = str(rd.get("source_app") or "").strip()
        ev_project = str(rd.get("project") or "").strip() or "未分类"
        occurred_raw = str(rd.get("occurred_at") or "").strip()
        dt = _parse_utc_dt(occurred_raw)
        epoch_sec = dt.timestamp() if dt is not None else 0.0
        domain = _extract_domain(url)

        # 空查询但带 project/kind 过滤时，按时间倒序返回最近记录
        if not raw_query_low:
            base_score = 1.0 + _SEARCH_KIND_PRIOR.get(ev_kind, 0.0)
            candidates.append(
                {
                    "source_type": "activity",
                    "event_id": str(rd["event_id"]),
                    "uid": f"activity:{rd['event_id']}",
                    "kind": ev_kind,
                    "kind_label": ACTIVITY_KIND_LABELS.get(ev_kind, ev_kind),
                    "source": source_app or ACTIVITY_KIND_LABELS.get(ev_kind, ev_kind),
                    "source_app": source_app,
                    "project": ev_project,
                    "title": title or _compact_snippet(content, 48) or domain or ev_kind,
                    "snippet": _compact_snippet(content or title or (url or ""), 200),
                    "text": content[:1000] if content else title,
                    "url": url,
                    "occurred_at": _to_iso_utc(dt, occurred_raw),
                    "timestamp": _to_iso_utc(dt, occurred_raw),
                    "display_time": _format_display_time(dt, occurred_raw),
                    "duration_sec": max(0, int(rd.get("duration_sec") or 0)),
                    "score": round(base_score, 4),
                    "match_reasons": ["filter_only"],
                    "_epoch_sec": epoch_sec,
                }
            )
            continue

        title_low = title.lower()
        content_low = content.lower()
        url_low = (url or "").lower()
        proj_low = ev_project.lower()
        app_low = source_app.lower()

        score = 0.0
        reasons: list[str] = []

        # 完整短语精确命中加分
        if len(raw_query_low) >= 2:
            if raw_query_low in title_low:
                score += 6.0
                reasons.append("exact_title")
            elif raw_query_low in proj_low:
                score += 4.5
                reasons.append("exact_project")
            elif url_low and raw_query_low in url_low:
                score += 4.5
                reasons.append("exact_url")
            elif raw_query_low in content_low:
                score += 3.5
                reasons.append("exact_content")

        # 域名专项加分
        if domain and query_domains:
            for qd in query_domains:
                if qd == domain or domain.endswith("." + qd) or qd in domain:
                    score += 5.0
                    if "domain" not in reasons:
                        reasons.append("domain")
                    break

        # 多词拆分匹配 + 轻度模糊容错
        matched_terms = 0
        ascii_words_cache: list[str] | None = None
        full_haystack_low = f"{title_low} {proj_low} {domain} {app_low} {content_low}"

        for term in terms:
            tl = term.lower()
            term_score = 0.0
            if tl in title_low:
                term_score = max(term_score, 3.2)
            if tl in proj_low:
                term_score = max(term_score, 2.8)
            if domain and tl in domain:
                term_score = max(term_score, 2.8)
            if url_low and tl in url_low:
                term_score = max(term_score, 2.2)
            if tl in app_low:
                term_score = max(term_score, 1.5)
            if tl in content_low:
                term_score = max(term_score, 1.8)

            # 精确未命中时尝试轻度模糊容错
            if term_score == 0.0:
                if _CJK_RUN_RE.fullmatch(term):
                    fz = _cjk_fuzzy_hit(term, full_haystack_low)
                    if fz > 0.0:
                        term_score = fz * 1.8
                        if "fuzzy_cjk" not in reasons:
                            reasons.append("fuzzy_cjk")
                elif len(tl) >= 4 and tl.isascii():
                    if ascii_words_cache is None:
                        ascii_words_cache = list(
                            dict.fromkeys(
                                w
                                for w in re.findall(r"[a-z0-9]{3,}", f"{title_low} {proj_low} {domain} {url_low} {content_low[:600]}")
                            )
                        )[:80]
                    fz = _ascii_fuzzy_hit(tl, ascii_words_cache)
                    if fz > 0.0:
                        term_score = fz * 1.9
                        if "fuzzy_typo" not in reasons:
                            reasons.append("fuzzy_typo")

            if term_score > 0.0:
                matched_terms += 1
                score += term_score

        if score <= 0.0:
            continue

        # 多词覆盖率奖励（所有关键词都命中的记录明显排在前面）
        if len(terms) > 1:
            coverage = matched_terms / len(terms)
            score += coverage * 2.5
            if matched_terms == len(terms):
                reasons.append("all_terms")

        # 类型先验与时间新鲜度微调
        score += _SEARCH_KIND_PRIOR.get(ev_kind, 0.0)
        if epoch_sec > 0:
            age_days = max(0.0, (now_ts - epoch_sec) / 86400.0)
            score += 0.25 / (1.0 + age_days / 14.0)

        candidates.append(
            {
                "source_type": "activity",
                "event_id": str(rd["event_id"]),
                "uid": f"activity:{rd['event_id']}",
                "kind": ev_kind,
                "kind_label": ACTIVITY_KIND_LABELS.get(ev_kind, ev_kind),
                "source": source_app or ACTIVITY_KIND_LABELS.get(ev_kind, ev_kind),
                "source_app": source_app,
                "project": ev_project,
                "title": title or _compact_snippet(content, 48) or domain or ev_kind,
                "snippet": _extract_centered_snippet(content, title, url, terms, max_len=200),
                "text": content[:1000] if content else title,
                "url": url,
                "occurred_at": _to_iso_utc(dt, occurred_raw),
                "timestamp": _to_iso_utc(dt, occurred_raw),
                "display_time": _format_display_time(dt, occurred_raw),
                "duration_sec": max(0, int(rd.get("duration_sec") or 0)),
                "score": round(score, 4),
                "match_reasons": reasons or ["keyword"],
                "_epoch_sec": epoch_sec,
            }
        )

    candidates.sort(key=lambda c: (c["score"], c["_epoch_sec"], c["event_id"]), reverse=True)
    return [{k: v for k, v in c.items() if not k.startswith("_")} for c in candidates[:safe_limit]]


_REVIEW_FILLER_RE = re.compile(
    r"(?:我这两天|这两天|这几天|前两天|最近两天|近两天|这两周|这周|本周|本月|过去一个月|过去|最近|近期|今天|昨天|帮我|给我|请问|查一下|找一下|看一下|整理|复盘|总结|汇总|回顾|梳理|盘点|一下|做关于|关于|做的|的项目|项目|用的|使用|不同|工具|文档|重点|变化|进展|关键|决策|工作|记录|所有|全部|以及|相关|内容|什么|哪些|怎么|如何|里面|其中|之间|的|了|在|和|与|用|做|我|你|他|它)"
)
_ACT_WEAK_TERMS: frozenset[str] = frozenset({
    "ai", "llm", "app", "doc", "docs", "code", "file", "files", "test", "demo", "chat", "note", "notes",
    "代码", "文件", "对话", "聊天", "笔记", "资料",
})


def _extract_review_terms(query: str) -> tuple[list[str], bool]:
    q = (query or "").strip()
    if not q:
        return [], True
    terms: list[str] = []
    seen_low: set[str] = set()

    def _add(tok: str) -> None:
        t = tok.strip()
        if len(t) < 2 or t in _STOP_TERMS:
            return
        tl = t.lower()
        if tl not in seen_low:
            seen_low.add(tl)
            terms.append(t)

    try:
        import smart_search as _ss
        q_low = q.lower()
        for group in _ss.SYNONYM_GROUPS:
            if any(g.lower() in q_low for g in group):
                for alias in group:
                    _add(alias)
    except Exception:
        pass

    cleaned = _REVIEW_FILLER_RE.sub(" ", q)
    raw_tokens = re.findall(r"[A-Za-z0-9_.\-]{2,}|[\u4e00-\u9fff]{2,}", cleaned)
    for tok in raw_tokens:
        _add(tok)

    core = [t for t in terms if t.lower() not in _ACT_WEAK_TERMS]
    is_broad = (not terms) or ((not core) and any(h in q for h in _BROAD_REVIEW_HINTS))
    return terms[:16], is_broad


def _format_activity_source_label(kind: str, source_app: str) -> str:
    kind_name = {
        "quick_note": "快速手记",
        "web_clip": "网页正文",
        "clipboard": "剪贴板",
        "browser_visit": "网页浏览",
        "window_focus": "窗口活动",
    }.get(kind, kind)
    app = (source_app or "").strip()
    if app and app != kind_name:
        return f"{kind_name} · {app}"
    return kind_name


def gather_activity_review_evidence(
    db_path: str | os.PathLike[str],
    *,
    query: str = "",
    days: int = 30,
    project: str | None = None,
    limit: int = 30,
) -> list[dict[str, Any]]:
    """按价值优先级抽取高信号行为记录，格式化为 smart_review.py 可直接并入的一手核验证据。"""
    safe_days = max(0, int(days)) if days is not None else 0
    safe_limit = max(1, min(int(limit or 30), 200))
    proj_filter = _normalize_project_filter(project)
    cutoff_dt = (datetime.now(timezone.utc) - timedelta(days=safe_days)) if safe_days > 0 else None
    terms, is_broad = _extract_review_terms(query)

    conn = _open_readonly_db(db_path)
    if conn is None:
        return []

    rows: list[sqlite3.Row] = []
    with closing(conn):
        schema = _get_tables_and_columns(conn)
        if "activity_events" not in schema:
            return []
        cols = schema["activity_events"]
        wanted = [
            c
            for c in (
                "event_id",
                "kind",
                "source_app",
                "title",
                "content",
                "url",
                "project",
                "duration_sec",
                "content_sha256",
                "occurred_at",
            )
            if c in cols
        ]
        if "event_id" not in wanted or "kind" not in wanted:
            return []

        order_sql = "ORDER BY occurred_at DESC" if "occurred_at" in cols else "ORDER BY rowid DESC"
        try:
            rows = conn.execute(f"SELECT {', '.join(wanted)} FROM activity_events {order_sql} LIMIT 3000").fetchall()
        except sqlite3.Error:
            return []

    if not rows:
        return []

    collected: list[dict[str, Any]] = []
    for row in rows:
        rd = dict(row)
        ev_kind = str(rd.get("kind") or "").strip()
        priority = ACTIVITY_REVIEW_PRIORITY.get(ev_kind, 0)
        if priority <= 0:
            continue

        ev_project = str(rd.get("project") or "").strip() or "未分类"
        if not _project_matches(ev_project, proj_filter):
            continue

        occurred_raw = str(rd.get("occurred_at") or "").strip()
        dt = _parse_utc_dt(occurred_raw)
        if cutoff_dt is not None and dt is not None and dt < cutoff_dt:
            continue

        title = str(rd.get("title") or "").strip()
        content = str(rd.get("content") or "").strip()
        url = str(rd.get("url") or "").strip() or None
        source_app = str(rd.get("source_app") or "").strip()
        duration_sec = max(0, int(rd.get("duration_sec") or 0))
        sha256 = str(rd.get("content_sha256") or "").strip()

        # 过滤完全没有有效信息的空白行为
        if not title and not content and not url:
            continue

        domain = _extract_domain(url)
        haystack = f"{ev_project} {title} {source_app} {domain} {url or ''} {content}".lower()
        match_score = 0.0
        if terms:
            core_terms = [t for t in terms if t.lower() not in _ACT_WEAK_TERMS]
            core_hits = 0
            for t in terms:
                tl = t.lower()
                hit = (
                    re.search(rf"(?<![a-z0-9]){re.escape(tl)}(?![a-z0-9])", haystack) is not None
                    if (tl.isascii() and len(tl) <= 3)
                    else (tl in haystack)
                )
                if hit:
                    if t in core_terms:
                        match_score += 3.0
                        core_hits += 1
                    else:
                        match_score += 0.6
            if not is_broad:
                if core_terms and core_hits == 0:
                    continue
                if match_score <= 0.0:
                    continue
        else:
            match_score = 1.0

        source_label = _format_activity_source_label(ev_kind, source_app)
        iso_utc = _to_iso_utc(dt, occurred_raw)
        display_time = _format_display_time(dt, occurred_raw)
        display_title = title or _compact_snippet(content, 48) or domain or source_label

        # 真实原文摘录（绝不编造）
        if content:
            snippet = _compact_snippet(content, 220)
        elif title and url:
            snippet = _compact_snippet(f"{title}（{url}）", 220)
        else:
            snippet = _compact_snippet(title or (url or ""), 220)

        full_lines = [
            f"来源：{source_label}",
            f"时间：{display_time}（{iso_utc}）",
            f"项目：{ev_project}",
            f"标题：{display_title}",
        ]
        if url:
            full_lines.append(f"链接：{url}")
        if duration_sec > 0:
            full_lines.append(f"停留时长：{duration_sec} 秒")
        if content:
            full_lines.append(f"原文：{content[:1500]}")
        full_text = "\n".join(full_lines)[:2000]

        ev_id = str(rd["event_id"])
        epoch_sec = dt.timestamp() if dt is not None else 0.0
        # 综合排序键：严格尊重价值优先级，同优先级按相关性与时间排序
        collected.append(
            {
                "evidence_id": f"activity:{ev_id}",
                "uid": f"activity:{ev_id}",
                "event_id": ev_id,
                "source_type": "activity",
                "kind": ev_kind,
                "activity_kind": ev_kind,
                "kind_label": ACTIVITY_KIND_LABELS.get(ev_kind, ev_kind),
                "priority_rank": priority,
                "project": ev_project,
                "source": source_label,
                "source_app": source_app,
                "title": display_title,
                "snippet": snippet,
                "full_text": full_text,
                "url": url,
                "timestamp": iso_utc,
                "occurred_at": iso_utc,
                "display_time": display_time,
                "source_file": None,
                "version_id": None,
                "version_count": 0,
                "verified": True,
                "content_sha256": sha256,
                "selected_default": True,
                "match_score": round(match_score + priority * 0.5, 4),
                "_priority": priority,
                "_match_raw": match_score,
                "_epoch_sec": epoch_sec,
            }
        )

    if is_broad:
        collected.sort(key=lambda x: (x["_priority"], x["_epoch_sec"], x["_match_raw"]), reverse=True)
    else:
        collected.sort(key=lambda x: (x["_priority"], x["_match_raw"], x["_epoch_sec"]), reverse=True)

    return [{k: v for k, v in item.items() if not k.startswith("_")} for item in collected[:safe_limit]]
