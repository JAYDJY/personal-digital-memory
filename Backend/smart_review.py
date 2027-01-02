"""M7-1 智能复盘与问答引擎（证据先行 + 受控大模型总结，纯 Python 标准库）。

核心设计原则（防幻觉护城河）：
1. 证据先行（第一段 · 纯本地毫秒级 · 断网可用）：
   先从本地 SQLite 真实库聚合 `events`（多工具对话/记录，经确定性原文校验）与 `file_versions`
   （文档版本演变轨迹），按项目/文档分组列出全部一手证据，每条带稳定引用编号 [E1]..[En]，
   支持用户人工增删勾选、点击直达原文或跳转「文件历史」看两版对比。
2. 受控总结（第二段 · 严格基于已选真实证据）：
   仅将用户勾选且经过本地复核的一手证据喂给所选模型（纯本地汇总 / 本机 Ollama / 云端强模型），
   强制要求每条结论标注 [E编号] 溯源，严禁编造未出现的事实；所有云端调用均受单次/日/月预算、
   可信域名锁与离线锁硬性保护，超限自动降级回纯本地结构化复盘。
"""

from __future__ import annotations

from contextlib import closing
from datetime import datetime, timedelta, timezone, tzinfo
import json
import os
from pathlib import Path
import re
import sqlite3
from bundled_tools import sqlite_connect as _sqlite_connect
from typing import Any

import collector
import model_budget
import offline
import smart_search
import tier_search
import workflow_timeline


_BROAD_REVIEW_HINTS = (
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
    "过去",
    "本周",
    "本月",
    "近期",
    "最近",
    "所有项目",
    "不同工具",
    "跨工具",
)


def _local_tz() -> tzinfo:
    return datetime.now().astimezone().tzinfo or timezone.utc


def _apply_visible_events_filter(conn: sqlite3.Connection) -> None:
    """Apply collector.filter_visible_events(conn) TEMP VIEW mask if provided."""
    filter_fn = getattr(collector, "filter_visible_events", None)
    if callable(filter_fn):
        filter_fn(conn)


def _parse_iso_dt(raw: str | None, *, default_tz: tzinfo | None = None) -> datetime | None:
    """解析时间字符串：无时区时间采用确认的来源/本地时区（绝不误当 UTC），带偏移时间按原始偏移解析。"""
    text = (raw or "").strip()
    if not text:
        return None
    normalized = text.replace("Z", "+00:00").replace("z", "+00:00")
    fallback_tz = default_tz or _local_tz()
    for fmt in (None, "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            dt = datetime.fromisoformat(normalized) if fmt is None else datetime.strptime(normalized[:19], fmt)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=fallback_tz)
            return dt.astimezone(timezone.utc)
        except ValueError:
            continue
    return None


def _format_short_time(
    raw: str | None,
    *,
    default_tz: tzinfo | None = None,
    target_tz: tzinfo | None = None,
) -> str:
    dt = _parse_iso_dt(raw, default_tz=default_tz)
    if dt is None:
        return (raw or "").strip()[:19] or "未知时间"
    return dt.astimezone(target_tz or _local_tz()).strftime("%Y-%m-%d %H:%M")


def _extract_safe_trace_quote(
    trace: Any,
    fallback_text: str,
    *,
    plugin_hint: str | None = None,
) -> tuple[bool, str | None, str | None]:
    """统一复用 offline._parse_trace_result 提取单条脱敏核验结果与不可读原因。"""
    is_valid, quote = offline._parse_trace_result(trace, fallback_text, plugin_hint=plugin_hint)
    if is_valid and quote is not None:
        return True, quote, None
    status = str(getattr(trace, "status", "") or (trace.get("status") if isinstance(trace, dict) else "") or "unverified")
    reason_map = {
        "file_missing": "源文件缺失，无法核验原文",
        "content_changed": "源文件内容已变更（SHA-256 校验失败）",
        "range_invalid": "源文件字节范围失效，无法定位单条原文",
        "missing_evidence": "缺少原文回溯摘要，无法核验",
        "not_found": "记录不存在或已撤销授权",
        "unauthorized": "来源或项目未授权，已拒绝读取",
    }
    return False, None, reason_map.get(status, f"原文核验未通过（{status}）")


def _check_file_version_readability(
    db_path: Path,
    version_row: dict[str, Any],
    cloud_rows: list[dict[str, Any]],
) -> dict[str, Any]:
    """区分有摘要(has_digest)、历史核验(historical_verified)、当前可读(currently_readable)。

    绝不自动下载纯云端冷文件；双端均无法恢复时不得标成通过或默认勾选。
    """
    sha = str(version_row.get("sha256") or "").strip()
    has_digest = bool(sha)
    meta = tier_search._resolve_version_tier_meta(version_row, cloud_rows)
    storage_tier = meta["storage_tier"]
    historical_verified = bool(meta["verified"])

    if storage_tier == "cold_cloud":
        return {
            "has_digest": has_digest,
            "historical_verified": historical_verified,
            "currently_readable": False,
            "verified": False,
            "verification_status": "cold_cloud_metadata_only",
            "unreadable_reason": "本地副本已释放为纯云端冷数据，未自动下载，仅保留离线元数据",
            "storage_tier": storage_tier,
        }

    # 本地热/双份版本：仅做本地只读 SHA-256 核验，绝不触发云端下载
    local_ok, _ = tier_search._verify_hot_version_bytes(db_path, version_row)
    if local_ok:
        return {
            "has_digest": has_digest,
            "historical_verified": historical_verified,
            "currently_readable": True,
            "verified": True,
            "verification_status": "verified_readable",
            "unreadable_reason": None,
            "storage_tier": storage_tier,
        }

    if historical_verified:
        return {
            "has_digest": has_digest,
            "historical_verified": True,
            "currently_readable": False,
            "verified": False,
            "verification_status": "unverified_unavailable",
            "unreadable_reason": "本地副本不可读或校验失败，仅存历史云端核验记录，未自动下载",
            "storage_tier": storage_tier,
        }

    return {
        "has_digest": has_digest,
        "historical_verified": False,
        "currently_readable": False,
        "verified": False,
        "verification_status": "unverified_unavailable",
        "unreadable_reason": "本地快照不可读且无当前可用已校验云副本，双端均无法恢复",
        "storage_tier": storage_tier,
    }


_QUERY_FILLER_RE = re.compile(
    r"(?:我这两天|这两天|这几天|前两天|最近两天|近两天|这两周|这周|本周|本月|过去一个月|过去|最近|近期|今天|昨天|帮我|给我|请问|查一下|找一下|看一下|整理|复盘|总结|汇总|回顾|梳理|盘点|一下|做关于|关于|做的|的项目|项目|用的|使用|不同|工具|文档|重点|变化|进展|关键|决策|工作|记录|所有|全部|以及|相关|内容|什么|哪些|怎么|如何|里面|其中|之间|的|了|在|和|与|用|做|我|你|他|它)"
)

_GENERIC_WEAK_TERMS: frozenset[str] = frozenset({
    "ai", "llm", "app", "doc", "docs", "code", "file", "files", "test", "demo", "chat", "note", "notes",
    "代码", "文件", "对话", "聊天", "笔记", "资料",
})


def _expand_synonym_terms(terms: list[str]) -> list[str]:
    expanded: list[str] = []
    seen: set[str] = set()
    for t in terms:
        clean = t.strip()
        if not clean:
            continue
        low = clean.lower()
        if low not in seen:
            seen.add(low)
            expanded.append(clean)
        for group in smart_search.SYNONYM_GROUPS:
            if any(low == g.lower() or g.lower() in low for g in group):
                for alias in group:
                    al = alias.lower()
                    if al not in seen:
                        seen.add(al)
                        expanded.append(alias)
    return expanded


def _extract_query_terms(query: str) -> list[str]:
    q = (query or "").strip()
    if not q:
        return []
    terms: list[str] = []
    seen_low: set[str] = set()

    def _add(tok: str) -> None:
        t = tok.strip()
        if len(t) < 2:
            return
        tl = t.lower()
        if tl not in seen_low:
            seen_low.add(tl)
            terms.append(t)

    # 1) 优先直接从原句命中已知双语/项目同义词组（例如“土豆兄弟”→同时展开“brotato”）
    q_low = q.lower()
    for group in smart_search.SYNONYM_GROUPS:
        if any(g.lower() in q_low for g in group):
            for alias in group:
                _add(alias)

    # 2) 剥离口语停用词后再提取剩余实体词（彻底避免“做关于土豆兄弟的项目”连成一大串）
    cleaned = _QUERY_FILLER_RE.sub(" ", q)
    raw_tokens = re.findall(r"[A-Za-z0-9_.\-]{2,}|[\u4e00-\u9fff]{2,}", cleaned)
    for tok in raw_tokens:
        _add(tok)

    return _expand_synonym_terms(terms)[:16]


def _split_core_terms(terms: list[str]) -> list[str]:
    core = [t for t in terms if t.lower() not in _GENERIC_WEAK_TERMS]
    return core if core else list(terms)


def _is_broad_review_query(query: str, terms: list[str]) -> bool:
    q = (query or "").strip()
    if not q or not terms:
        return True
    core = [t for t in terms if t.lower() not in _GENERIC_WEAK_TERMS]
    if core:
        # 只要提到了明确具体实体/项目词（如“土豆兄弟”“brotato”），绝不当成宽泛复盘
        return False
    if any(h in q for h in _BROAD_REVIEW_HINTS):
        return True
    return False


def _term_in_text(term: str, text_low: str) -> bool:
    tl = term.lower()
    if not tl:
        return False
    if tl.isascii() and len(tl) <= 3:
        return re.search(rf"(?<![a-z0-9]){re.escape(tl)}(?![a-z0-9])", text_low) is not None
    return tl in text_low


def _score_text_match(text: str, terms: list[str], *, core_terms: list[str] | None = None) -> float:
    if not terms:
        return 1.0
    low = (text or "").lower()
    effective_core = core_terms if core_terms is not None else _split_core_terms(terms)
    core_hits = 0
    hits = 0.0
    for t in terms:
        if _term_in_text(t, low):
            if t in effective_core:
                hits += 3.0
                core_hits += 1
            else:
                hits += 0.8
    if effective_core and core_hits == 0:
        return 0.0
    return hits


def _ai_expand_query_terms(
    db_file: Path,
    query: str,
    *,
    target_engine: str | None = None,
    provider: str | None = None,
    model: str | None = None,
    base_url: str | None = None,
    api_key: str | None = None,
) -> tuple[list[str], str | None]:
    """智能复盘第一步可选 AI（如 DeepSeek / 本机 Ollama）语义提词：仅发送用户问题提取检索关键词与中英别名，不上传任何本地私密记录。"""
    eng = (target_engine or "").strip().lower()
    if eng not in ("cloud", "ollama") or not query.strip():
        return [], None

    cfg = model_budget.load_model_budget_config(db_file)
    if cfg.get("offline_lock", False) or cfg.get("mode") == "offline":
        return [], None

    sys_prompt = (
        "你是个人数字记忆系统的检索词提取器。只根据用户的中文/英文提问，提取最核心的项目名、实体名和常见中英文别名"
        "（如 土豆兄弟 -> brotato），剔除“我这两天”“帮我”“关于”“项目”“复盘”等口语废词。"
        "严格只输出一行 JSON：{\"keywords\": [\"词1\", \"词2\"]}，最多 6 个词，不要任何额外解释。"
    )
    user_prompt = f"用户提问：{query.strip()}"

    try:
        prov = (provider or cfg["cloud"].get("provider") or "deepseek").strip().lower()
        mdl = (model or (cfg["cloud"].get("model") if eng == "cloud" else cfg["ollama"].get("model")) or "").strip()
        b_url = (base_url or (cfg["cloud"].get("base_url") if eng == "cloud" else cfg["ollama"].get("base_url")) or "").strip() or None
        key = (api_key or os.environ.get(f"PDM_CLOUD_API_KEY_{prov.upper()}", "") or "").strip() if eng == "cloud" else ""
        if eng == "cloud" and not key:
            return [], None
        res = model_budget.call_llm_chat(
            db_file,
            sys_prompt,
            user_prompt,
            target_engine=eng,
            provider=prov,
            model=mdl or None,
            base_url=b_url,
            api_key=key,
            max_output_tokens=120,
            timeout_sec=5.0,
        )
        if not res.get("ok"):
            return [], None
        raw_text = str(res.get("content") or "")
        engine_label = f"{prov.upper()} ({res.get('model_used') or mdl})" if eng == "cloud" else f"Ollama ({res.get('model_used') or mdl})"

        if not raw_text:
            return [], None

        m = re.search(r"\{.*\}", raw_text, flags=re.DOTALL)
        if not m:
            return [], None
        obj = json.loads(m.group(0))
        kws = obj.get("keywords")
        if not isinstance(kws, list):
            return [], None
        cleaned = [str(k).strip() for k in kws if isinstance(k, str) and len(str(k).strip()) >= 2][:6]
        if not cleaned:
            return [], None
        return _expand_synonym_terms(cleaned), f"已由 {engine_label} 语义提词：{'、'.join(cleaned)}"
    except Exception:
        return [], None


def _build_local_markdown_summary(
    query: str,
    items: list[dict[str, Any]],
    project_groups: list[dict[str, Any]],
    *,
    days: int,
) -> str:
    range_label = f"近 {days} 天" if days > 0 else "全部时间"
    if not items:
        return (
            f"### 本地证据核验结果（{range_label}）\n\n"
            f"针对提问「{query or '阶段复盘'}」，当前时间范围与筛选条件下未命中真实记录或文件版本。\n\n"
            "建议：\n"
            "- 放宽时间范围（如切换为「近 90 天」或「全部」）；\n"
            "- 切换到「全部项目」或先在「授权导入 / 文件历史」导入更多本地数据。"
        )

    event_count = sum(1 for it in items if it.get("kind") == "event")
    ver_count = sum(1 for it in items if it.get("kind") == "file_version")
    verified_count = sum(1 for it in items if it.get("verified"))

    lines: list[str] = [
        f"### 一手证据本地汇总（{range_label} · 零模型费用）",
        f"- **复盘主题**：{query or '综合工作复盘'}",
        f"- **已核验证据**：共 {len(items)} 条（记录/对话 {event_count} 条，文档演变 {ver_count} 项，其中 {verified_count} 条已通过原文/哈希核验）",
        "",
        "#### 1. 涉及项目与来源分布",
    ]
    for grp in project_groups[:10]:
        sources = "、".join(grp.get("sources") or []) or "本地库"
        lines.append(
            f"- **{grp['project']}**：记录 {grp['event_count']} 条 · 文档演变 {grp['version_count']} 项 · 来源：{sources}"
        )

    lines.append("")
    lines.append("#### 2. 关键一手证据摘录（含可追溯编号）")
    for it in items[:16]:
        ref = it["ref_code"]
        proj = it.get("project") or "未分类"
        ts = it.get("display_time") or ""
        badge = "文档演变" if it.get("kind") == "file_version" else (it.get("source") or "记录")
        verify_mark = "已核验" if it.get("verified") else "待核验"
        snippet = (it.get("snippet") or "").replace("\n", " ").strip()[:130]
        lines.append(f"- **[{ref}]**（{proj} · {badge} · {ts} · {verify_mark}）{snippet}")

    if len(items) > 16:
        lines.append(f"- ……另有 {len(items) - 16} 条证据已在左侧列表列出。")

    lines.append("")
    lines.append("> 提示：可在左侧勾选/剔除证据后，点击右上角「② 基于已选证据生成复盘」调用本机 Ollama 或云端强模型输出深度结构化总结。")
    return "\n".join(lines)


def gather_review_evidence(
    db_path: str | os.PathLike[str],
    query: str,
    *,
    days: int = 30,
    project: str | None = None,
    limit: int = 40,
    target_engine: str | None = None,
    provider: str | None = None,
    model: str | None = None,
    base_url: str | None = None,
    api_key: str | None = None,
) -> dict[str, Any]:
    """智能复盘第一段：全库索引检索（可选 DeepSeek/Ollama 语义提词）并核验一手证据（events + file_versions），按项目分组返回。"""
    db_file = Path(os.path.expanduser(os.fspath(db_path)))
    q = (query or "").strip()
    proj_filter = project.strip() if isinstance(project, str) and project.strip() and project.strip() != "全部项目" else None
    safe_days = max(0, int(days or 0))
    safe_limit = max(5, min(int(limit or 40), 120))
    cutoff_dt = (datetime.now(timezone.utc) - timedelta(days=safe_days)) if safe_days > 0 else None

    if not db_file.is_file() or db_file.stat().st_size == 0:
        empty_summary = _build_local_markdown_summary(q, [], [], days=safe_days)
        return {
            "ok": True,
            "query": q,
            "days": safe_days,
            "project": proj_filter,
            "items": [],
            "project_groups": [],
            "total_events": 0,
            "total_versions": 0,
            "verified_count": 0,
            "local_summary": empty_summary,
            "estimated_tokens": 0,
            "estimated_cost_cny": 0.0,
            "message": "当前本地库暂无记录。",
        }

    # Exact UI presets only. A user-specified project or keyword must never be broadened.
    documents_only = q == "总结本周文档重点变化与版本演变"
    all_in_range = documents_only or q in {
        "综合复盘当前本地记忆库中的所有项目与文档演变",
        "整理过去一个月在不同工具做的项目进展与产出",
    }
    if q == "梳理近期做出的关键技术决策与待办事项":
        terms = ["决策", "决定", "采用", "选型", "待办", "下一步", "TODO", "decision"]
    else:
        terms = [] if all_in_range else _extract_query_terms(q)
    broad = _is_broad_review_query(q, terms)
    ai_search_note: str | None = None
    if not broad and q and (target_engine in ("cloud", "ollama")):
        ai_terms, ai_search_note = _ai_expand_query_terms(
            db_file,
            q,
            target_engine=target_engine,
            provider=provider,
            model=model,
            base_url=base_url,
            api_key=api_key,
        )
        if ai_terms:
            terms = _expand_synonym_terms(terms + ai_terms)[:18]
    core_terms = _split_core_terms(terms)

    export_cache = {}
    raw_items: list[dict[str, Any]] = []
    available_projects: set[str] = set()

    with closing(_sqlite_connect(db_file)) as conn:
        conn.row_factory = sqlite3.Row
        tables = {
            r[0]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }

        # 1) 采集 events 表可见记录并逐条调用 collector.trace_event 做授权与脱敏核验
        if "events" in tables and not documents_only:
            _apply_visible_events_filter(conn)
            cols = {r[1] for r in conn.execute("PRAGMA table_info(events)").fetchall()}
            has_project = "project" in cols
            has_ts = "timestamp" in cols
            has_title = "title" in cols
            has_source_file = "source_file" in cols
            has_sha = "raw_sha256" in cols
            has_plugin = "plugin" in cols

            select_cols = ["source", "id", "text"]
            for c, present in [
                ("project", has_project),
                ("timestamp", has_ts),
                ("title", has_title),
                ("source_file", has_source_file),
                ("raw_sha256", has_sha),
                ("plugin", has_plugin),
            ]:
                if present:
                    select_cols.append(c)

            order_clause = (
                "ORDER BY COALESCE(timestamp, '') DESC, source ASC, id ASC"
                if has_ts
                else "ORDER BY source ASC, id ASC"
            )
            if not broad and core_terms:
                where_parts: list[str] = []
                params: list[Any] = []
                for term in core_terms[:10]:
                    pat = f"%{term.lower()}%"
                    sub = ["lower(text) LIKE ?"]
                    params.append(pat)
                    if has_title:
                        sub.append("lower(COALESCE(title, '')) LIKE ?")
                        params.append(pat)
                    if has_project:
                        sub.append("lower(COALESCE(project, '')) LIKE ?")
                        params.append(pat)
                    if has_source_file:
                        sub.append("lower(COALESCE(source_file, '')) LIKE ?")
                        params.append(pat)
                    where_parts.append("(" + " OR ".join(sub) + ")")
                where_sql = " WHERE " + " OR ".join(where_parts)
                rows = conn.execute(
                    f"SELECT {', '.join(select_cols)} FROM events{where_sql} {order_clause} LIMIT 500",
                    params,
                ).fetchall()
            else:
                rows = conn.execute(
                    f"SELECT {', '.join(select_cols)} FROM events {order_clause} LIMIT 600"
                ).fetchall()

            event_candidates: list[tuple[float, float, dict[str, Any], str, str, str, str, str, Any]] = []
            for row in rows:
                row_dict = dict(row)
                proj = str(row_dict.get("project") or "").strip()
                src_file = str(row_dict.get("source_file") or "").strip()
                if not proj and src_file:
                    parent_name = Path(src_file).parent.name
                    if parent_name and parent_name not in (".", "/", "个人数字记忆"):
                        proj = parent_name
                if proj:
                    available_projects.add(proj)
                if proj_filter and proj.lower() != proj_filter.lower():
                    continue

                ts_raw = str(row_dict.get("timestamp") or "").strip()
                dt = _parse_iso_dt(ts_raw)
                if cutoff_dt is not None and dt is not None and dt < cutoff_dt:
                    continue

                text = str(row_dict.get("text") or "").strip()
                title = str(row_dict.get("title") or "").strip()
                if not text:
                    continue

                haystack = f"{proj} {title} {row_dict.get('source', '')} {src_file} {text}"
                score = _score_text_match(haystack, terms, core_terms=core_terms)
                if not broad and score <= 0.0:
                    continue
                # 降权纯系统提示词模板，优先突出真实 AI 对话与核心文档
                if text.startswith("Response MUST end with a remark-directive block"):
                    score *= 0.35
                elif str(row_dict.get("source") or "").lower() in ("codex", "antigravity", "dsh", "claude_code", "kimi", "qwen", "chatgpt"):
                    score += 1.5

                event_candidates.append((score, dt.timestamp() if dt else 0.0, row_dict, proj, src_file, ts_raw, text, title, dt))

            if broad:
                event_candidates.sort(key=lambda x: (x[1], x[0]), reverse=True)
            else:
                event_candidates.sort(key=lambda x: (x[0], x[1]), reverse=True)

            for score, _sort_ts, row_dict, proj, src_file, ts_raw, text, title, dt in event_candidates[: safe_limit]:
                has_digest = bool(str(row_dict.get("raw_sha256") or "").strip())
                verified = False
                safe_quote: str | None = None
                unreadable_reason: str | None = None
                try:
                    trace = collector.trace_event(
                        db_file,
                        str(row_dict.get("source") or ""),
                        str(row_dict.get("id") or ""), export_cache=export_cache,
                    )
                    verified, safe_quote, unreadable_reason = _extract_safe_trace_quote(
                        trace,
                        text,
                        plugin_hint=row_dict.get("plugin"),
                    )
                except Exception:
                    verified = False
                    safe_quote = None
                    unreadable_reason = "原文核验过程异常，已拒绝直接引用"

                uid = f"{row_dict['source']}:{row_dict['id']}"
                if verified and safe_quote is not None:
                    display_body = safe_quote
                    snippet = " ".join(display_body.split())[:220]
                    full_text = display_body[:2000]
                    v_status = "verified_readable"
                else:
                    # 原文不可用时不把未核验正文当作事实，仅提供离线元数据与不可读原因
                    snippet = f"（原文不可用：{unreadable_reason or '核验未通过'}）"
                    full_text = snippet
                    v_status = "unverified_unavailable"

                raw_items.append(
                    {
                        "evidence_id": f"event:{uid}",
                        "uid": uid,
                        "kind": "event",
                        "project": proj or "未分类",
                        "source": str(row_dict.get("source") or "local"),
                        "title": title or f"{proj or '记录'} · {uid}",
                        "snippet": snippet,
                        "full_text": full_text,
                        "timestamp": ts_raw,
                        "display_time": _format_short_time(ts_raw),
                        "sort_ts": dt.timestamp() if dt else 0.0,
                        "source_file": src_file or None,
                        "version_id": None,
                        "version_count": 0,
                        "verified": verified,
                        "has_digest": has_digest,
                        "historical_verified": False,
                        "currently_readable": verified,
                        "verification_status": v_status,
                        "unreadable_reason": unreadable_reason,
                        "selected_default": verified,
                        "match_score": score + (1.0 if verified else 0.0),
                    }
                )

        # 2) 采集 file_versions 表真实文档演变记录（区分有摘要、历史核验、当前可读，不自动下载冷文件）
        if "file_versions" in tables:
            ca_by_vid: dict[str, list[dict[str, Any]]] = {}
            if "cloud_archives" in tables:
                for ca_r in conn.execute("SELECT * FROM cloud_archives").fetchall():
                    cad = dict(ca_r)
                    cvid = str(cad.get("version_id") or "").strip()
                    if cvid:
                        ca_by_vid.setdefault(cvid, []).append(cad)

            fv_cols = {r[1] for r in conn.execute("PRAGMA table_info(file_versions)").fetchall()}
            if not broad and core_terms:
                fv_where_parts: list[str] = []
                fv_params: list[Any] = []
                for term in core_terms[:10]:
                    pat = f"%{term.lower()}%"
                    fv_where_parts.append("(lower(file_path) LIKE ? OR lower(file_name) LIKE ? OR lower(COALESCE(note, '')) LIKE ?)")
                    fv_params.extend([pat, pat, pat])
                vrows = conn.execute(
                    f"""
                    SELECT * FROM file_versions
                    WHERE {' OR '.join(fv_where_parts)}
                    ORDER BY captured_at DESC, version_num DESC
                    LIMIT 400
                    """,
                    fv_params,
                ).fetchall()
            else:
                vrows = conn.execute(
                    """
                    SELECT * FROM file_versions
                    ORDER BY captured_at DESC, version_num DESC
                    LIMIT 400
                    """
                ).fetchall()

            grouped_files: dict[str, list[dict[str, Any]]] = {}
            for vr in vrows:
                vd = dict(vr)
                fp = str(vd.get("file_path") or "").strip()
                if not fp:
                    continue
                grouped_files.setdefault(fp, []).append(vd)

            fv_candidates: list[tuple[float, float, dict[str, Any]]] = []
            for fp, vlist in grouped_files.items():
                vlist_sorted = sorted(vlist, key=lambda x: int(x.get("version_num") or 0))
                latest = vlist_sorted[-1]
                earliest = vlist_sorted[0]
                ts_raw = str(latest.get("captured_at") or "").strip()
                dt = _parse_iso_dt(ts_raw)
                if cutoff_dt is not None and dt is not None and dt < cutoff_dt:
                    continue

                proj = (str(latest.get("project") or "").strip() if "project" in fv_cols else "") or Path(fp).parent.name or "文档历史"
                available_projects.add(proj)
                if proj_filter and proj.lower() != proj_filter.lower():
                    continue

                fname = str(latest.get("file_name") or Path(fp).name)
                notes = [str(v.get("note") or "").strip() for v in vlist_sorted if str(v.get("note") or "").strip()]
                gaps = sum(1 for v in vlist_sorted if int(v.get("gap_detected") or 0) > 0)
                ver_span = (
                    f"v{earliest['version_num']} → v{latest['version_num']}（共 {len(vlist_sorted)} 版）"
                    if len(vlist_sorted) > 1
                    else f"v{latest['version_num']}（1 版）"
                )
                note_part = f"；备注：{' / '.join(notes[-2:])}" if notes else ""
                gap_part = f"；含 {gaps} 处缺口提示" if gaps > 0 else ""
                sz_raw = latest.get("size_bytes")
                sz_desc = f"{int(sz_raw)} B" if isinstance(sz_raw, int) and sz_raw >= 0 else "未知大小"
                summary_line = f"文档《{fname}》发生版本演变 {ver_span}，最新大小 {sz_desc}{note_part}{gap_part}"

                haystack = f"{proj} {fname} {fp} {summary_line}"
                score = _score_text_match(haystack, terms, core_terms=core_terms)
                if not broad and score <= 0.0 and "文档" not in q and "版本" not in q and "变化" not in q:
                    continue
                # 人类可读文档（md/docx/pdf/txt）优先于压缩源码/快照（.js/.json）
                low_fn = fname.lower()
                if low_fn.endswith((".md", ".markdown", ".docx", ".doc", ".pdf", ".pptx", ".xlsx", ".txt")):
                    score += 1.0
                elif low_fn.endswith((".js", ".min.js", ".map", ".wasm", ".pck")) or "snapshots" in fp.lower():
                    score *= 0.45

                fv_candidates.append(
                    (
                        score,
                        dt.timestamp() if dt else 0.0,
                        {
                            "fp": fp,
                            "latest": latest,
                            "proj": proj,
                            "fname": fname,
                            "ver_span": ver_span,
                            "summary_line": summary_line,
                            "ts_raw": ts_raw,
                            "vcount": len(vlist_sorted),
                        },
                    )
                )

            fv_candidates.sort(key=lambda x: (x[0], x[1]), reverse=True)
            fv_cap = min(safe_limit, 8) if len(raw_items) >= 10 else min(safe_limit, 14)
            for score, sort_ts, meta_d in fv_candidates[:fv_cap]:
                latest = meta_d["latest"]
                fp = meta_d["fp"]
                proj = meta_d["proj"]
                fname = meta_d["fname"]
                ver_span = meta_d["ver_span"]
                summary_line = meta_d["summary_line"]
                ts_raw = meta_d["ts_raw"]
                vid_str = str(latest["version_id"])
                read_state = _check_file_version_readability(db_file, latest, ca_by_vid.get(vid_str, []))
                reason_suffix = (
                    f"\n不可读原因：{read_state['unreadable_reason']}"
                    if read_state["unreadable_reason"]
                    else ""
                )

                raw_items.append(
                    {
                        "evidence_id": f"version:{vid_str}",
                        "uid": vid_str,
                        "kind": "file_version",
                        "project": proj,
                        "source": "文件历史",
                        "title": f"{fname}（{ver_span}）",
                        "snippet": summary_line,
                        "full_text": f"文件路径：{fp}\n{summary_line}\n最新 SHA-256：{latest.get('sha256', '')}{reason_suffix}",
                        "timestamp": ts_raw,
                        "display_time": _format_short_time(ts_raw),
                        "sort_ts": sort_ts,
                        "source_file": fp,
                        "version_id": vid_str,
                        "version_count": meta_d["vcount"],
                        "verified": read_state["verified"],
                        "has_digest": read_state["has_digest"],
                        "historical_verified": read_state["historical_verified"],
                        "currently_readable": read_state["currently_readable"],
                        "verification_status": read_state["verification_status"],
                        "unreadable_reason": read_state["unreadable_reason"],
                        "selected_default": read_state["verified"],
                        "match_score": score + (1.2 if read_state["verified"] else 0.2),
                    }
                )

    # 3) M7-3 融合高信号行为过程证据（快速手记 / 收藏网页正文 / 剪贴板 / 浏览记录）
    try:
        act_items = workflow_timeline.gather_activity_review_evidence(
            db_file,
            query=q,
            days=safe_days if safe_days > 0 else 365,
            project=proj_filter,
            limit=min(20, safe_limit),
        )
        for ait in act_items:
            proj = str(ait.get("project") or "未分类").strip() or "未分类"
            available_projects.add(proj)
            ts_raw = str(ait.get("timestamp") or ait.get("occurred_at") or "").strip()
            dt = _parse_iso_dt(ts_raw)
            is_act_verified = bool(ait.get("verified", True))
            raw_items.append(
                {
                    "evidence_id": str(ait.get("evidence_id") or f"activity:{ait.get('event_id', '')}"),
                    "uid": str(ait.get("uid") or ait.get("event_id") or ""),
                    "kind": str(ait.get("kind") or "activity"),
                    "project": proj,
                    "source": str(ait.get("source") or "过程记忆"),
                    "title": str(ait.get("title") or ""),
                    "snippet": str(ait.get("snippet") or "")[:240],
                    "full_text": str(ait.get("full_text") or ait.get("snippet") or ""),
                    "timestamp": ts_raw,
                    "display_time": _format_short_time(ts_raw),
                    "sort_ts": dt.timestamp() if dt else 0.0,
                    "source_file": str(ait.get("url") or ""),
                    "version_id": None,
                    "version_count": 0,
                    "verified": is_act_verified,
                    "has_digest": bool(ait.get("content_sha256")),
                    "historical_verified": False,
                    "currently_readable": is_act_verified,
                    "verification_status": "verified_readable" if is_act_verified else "unverified_unavailable",
                    "unreadable_reason": None if is_act_verified else "行为记录不可读",
                    "selected_default": is_act_verified,
                    "match_score": float(ait.get("match_score") or 1.0),
                }
            )
    except Exception:
        pass

    # 排序：若为宽泛复盘按时间倒序兼顾项目均衡；若带明确关键词按相关性 + 时间排序
    if broad:
        raw_items.sort(key=lambda x: (x["sort_ts"], x["match_score"]), reverse=True)
    else:
        raw_items.sort(key=lambda x: (x["match_score"], x["sort_ts"]), reverse=True)

    selected_items = raw_items[:safe_limit]

    # 分配稳定引用编号 E1..En
    final_items: list[dict[str, Any]] = []
    group_map: dict[str, dict[str, Any]] = {}
    for idx, it in enumerate(selected_items, start=1):
        ref_code = f"E{idx}"
        is_verified = bool(it.get("verified", False))
        entry = {
            "evidence_id": it["evidence_id"],
            "ref_code": ref_code,
            "uid": it["uid"],
            "kind": it["kind"],
            "project": it["project"],
            "source": it["source"],
            "title": it["title"],
            "snippet": it["snippet"],
            "full_text": it["full_text"],
            "timestamp": it["timestamp"],
            "display_time": it["display_time"],
            "source_file": it["source_file"],
            "version_id": it["version_id"],
            "version_count": it["version_count"],
            "verified": is_verified,
            "has_digest": bool(it.get("has_digest", False)),
            "historical_verified": bool(it.get("historical_verified", False)),
            "currently_readable": bool(it.get("currently_readable", is_verified)),
            "verification_status": str(it.get("verification_status") or ("verified_readable" if is_verified else "unverified_unavailable")),
            "unreadable_reason": it.get("unreadable_reason"),
            "selected_default": bool(it.get("selected_default", is_verified)),
        }
        final_items.append(entry)

        grp = group_map.setdefault(
            it["project"],
            {
                "project": it["project"],
                "event_count": 0,
                "version_count": 0,
                "sources": [],
                "latest_time": it["display_time"],
            },
        )
        if it["kind"] == "file_version":
            grp["version_count"] += 1
        else:
            grp["event_count"] += 1
        if it["source"] not in grp["sources"]:
            grp["sources"].append(it["source"])

    project_groups = sorted(
        group_map.values(),
        key=lambda g: (g["event_count"] + g["version_count"], g["project"]),
        reverse=True,
    )

    local_summary = _build_local_markdown_summary(q, final_items, project_groups, days=safe_days)
    if ai_search_note:
        local_summary = f"> 🤖 {ai_search_note}\n\n" + local_summary

    # 预估若调用当前云端模型生成复盘的 token 与费用
    cfg = model_budget.load_model_budget_config(db_file)
    eff_provider = str(provider or cfg["cloud"].get("provider") or "deepseek")
    evidence_text_len = sum(len(x["snippet"]) + 40 for x in final_items)
    est_tokens = model_budget.estimate_prompt_tokens("review_sys", "x" * evidence_text_len, max_output_tokens=900)
    est_cost = model_budget.estimate_cloud_call_cost(eff_provider, est_tokens)

    total_events = sum(1 for x in final_items if x["kind"] == "event")
    total_versions = sum(1 for x in final_items if x["kind"] == "file_version")
    verified_count = sum(1 for x in final_items if x["verified"])
    note_suffix = f"（{ai_search_note}）" if ai_search_note else ""

    return {
        "ok": True,
        "query": q,
        "days": safe_days,
        "project": proj_filter,
        "available_projects": sorted(available_projects),
        "items": final_items,
        "project_groups": project_groups,
        "total_events": total_events,
        "total_versions": total_versions,
        "verified_count": verified_count,
        "local_summary": local_summary,
        "estimated_tokens": est_tokens,
        "estimated_cost_cny": est_cost,
        "ai_search_note": ai_search_note,
        "message": (
            f"已核验命中 {len(final_items)} 条一手证据（记录 {total_events} 条 · 文档演变 {total_versions} 项 · 已核验 {verified_count} 条）{note_suffix}。"
            if final_items
            else f"当前条件下未命中真实证据，请调整时间范围或关键词{note_suffix}。"
        ),
    }


def _rehydrate_selected_evidence(
    db_path: str | os.PathLike[str],
    selected_evidence: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """严格按 evidence_id 从本地 SQLite 重新取证并复核，绝不信任前端传入的正文、来源或核验标记。"""
    db_file = Path(os.path.expanduser(os.fspath(db_path)))
    if not selected_evidence or not db_file.is_file() or db_file.stat().st_size == 0:
        return []

    rehydrated: list[dict[str, Any]] = []
    seen_ids: set[str] = set()

    with closing(_sqlite_connect(db_file)) as conn:
        conn.row_factory = sqlite3.Row
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        if "events" in tables:
            _apply_visible_events_filter(conn)

        ca_by_vid: dict[str, list[dict[str, Any]]] = {}
        if "cloud_archives" in tables:
            for ca_r in conn.execute("SELECT * FROM cloud_archives").fetchall():
                cad = dict(ca_r)
                cvid = str(cad.get("version_id") or "").strip()
                if cvid:
                    ca_by_vid.setdefault(cvid, []).append(cad)

        for idx, item in enumerate(selected_evidence[:45], start=1):
            if not isinstance(item, dict):
                continue
            ref_code = str(item.get("ref_code") or f"E{idx}").strip()
            ev_id = str(item.get("evidence_id") or "").strip()
            if not ev_id or ev_id in seen_ids:
                continue
            seen_ids.add(ev_id)

            if ev_id.startswith("event:") and "events" in tables:
                uid = ev_id[len("event:") :]
                if ":" not in uid:
                    continue
                src, rid = uid.split(":", 1)
                cols = {r[1] for r in conn.execute("PRAGMA table_info(events)").fetchall()}
                sel = ["source", "id", "text"]
                for opt in ("project", "timestamp", "source_file", "raw_sha256", "plugin"):
                    if opt in cols:
                        sel.append(opt)
                row = conn.execute(
                    f"SELECT {', '.join(sel)} FROM events WHERE source = ? AND id = ? LIMIT 1",
                    (src, rid),
                ).fetchone()
                if row is None:
                    continue
                rd = dict(row)
                db_text = str(rd.get("text") or "")
                proj = str(rd.get("project") or "未分类").strip() or "未分类"
                source = str(rd.get("source") or src)
                display_time = _format_short_time(str(rd.get("timestamp") or ""))
                has_digest = bool(str(rd.get("raw_sha256") or "").strip())
                try:
                    trace = collector.trace_event(db_file, source, str(rd.get("id") or rid))
                    verified, safe_quote, unreadable_reason = _extract_safe_trace_quote(
                        trace,
                        db_text,
                        plugin_hint=rd.get("plugin"),
                    )
                except Exception:
                    verified = False
                    safe_quote = None
                    unreadable_reason = "原文核验异常"

                if verified and safe_quote is not None:
                    full_text = safe_quote[:1200]
                    snippet = " ".join(full_text.split())[:220]
                    v_status = "verified_readable"
                else:
                    full_text = ""
                    snippet = f"（原文不可用：{unreadable_reason or '核验未通过'}）"
                    v_status = "unverified_unavailable"

                rehydrated.append(
                    {
                        "ref_code": ref_code,
                        "evidence_id": ev_id,
                        "kind": "event",
                        "project": proj,
                        "source": source,
                        "display_time": display_time,
                        "snippet": snippet,
                        "full_text": full_text,
                        "verified": verified,
                        "has_digest": has_digest,
                        "historical_verified": False,
                        "currently_readable": verified,
                        "verification_status": v_status,
                        "unreadable_reason": unreadable_reason,
                    }
                )
            elif ev_id.startswith("version:") and "file_versions" in tables:
                vid = ev_id[len("version:") :]
                row = conn.execute(
                    "SELECT * FROM file_versions WHERE version_id = ? LIMIT 1",
                    (vid,),
                ).fetchone()
                if row is None:
                    continue
                rd = dict(row)
                fname = str(rd.get("file_name") or "")
                fp = str(rd.get("file_path") or "")
                proj = str(rd.get("project") or "").strip() or (Path(fp).parent.name if fp else "文档历史")
                display_time = _format_short_time(str(rd.get("captured_at") or ""))
                note = str(rd.get("note") or "").strip()
                sz_raw = rd.get("size_bytes")
                sz_desc = f"{int(sz_raw)} B" if isinstance(sz_raw, int) and sz_raw >= 0 else "未知大小"
                full_text = f"文档《{fname}》（{fp}）版本 v{rd.get('version_num')}，大小 {sz_desc}" + (
                    f"，备注：{note}" if note else ""
                )
                snippet = full_text[:220]
                read_state = _check_file_version_readability(db_file, rd, ca_by_vid.get(vid, []))
                rehydrated.append(
                    {
                        "ref_code": ref_code,
                        "evidence_id": ev_id,
                        "kind": "file_version",
                        "project": proj,
                        "source": "文件历史",
                        "display_time": display_time,
                        "snippet": snippet,
                        "full_text": full_text if read_state["currently_readable"] else "",
                        "verified": read_state["verified"],
                        "has_digest": read_state["has_digest"],
                        "historical_verified": read_state["historical_verified"],
                        "currently_readable": read_state["currently_readable"],
                        "verification_status": read_state["verification_status"],
                        "unreadable_reason": read_state["unreadable_reason"],
                    }
                )
            elif ev_id.startswith("activity:") and "activity_events" in tables:
                act_id = ev_id[len("activity:") :]
                cols = {r[1] for r in conn.execute("PRAGMA table_info(activity_events)").fetchall()}
                if "event_id" not in cols:
                    continue
                row = conn.execute(
                    "SELECT * FROM activity_events WHERE event_id = ? LIMIT 1",
                    (act_id,),
                ).fetchone()
                if row is None:
                    continue
                rd = dict(row)
                act_kind = str(rd.get("kind") or "activity").strip()
                proj = str(rd.get("project") or "未分类").strip() or "未分类"
                source_app = str(rd.get("source_app") or "").strip()
                title = str(rd.get("title") or "").strip()
                content = str(rd.get("content") or "").strip()
                url = str(rd.get("url") or "").strip()
                display_time = _format_short_time(str(rd.get("occurred_at") or ""))
                body_parts = [p for p in (title, url, content[:1000]) if p]
                full_text = "\n".join(body_parts)
                snippet = " ".join((content or title or url).split())[:220]
                if not full_text:
                    continue
                rehydrated.append(
                    {
                        "ref_code": ref_code,
                        "evidence_id": ev_id,
                        "kind": act_kind,
                        "project": proj,
                        "source": source_app or act_kind,
                        "display_time": display_time,
                        "snippet": snippet,
                        "full_text": full_text,
                        "verified": True,
                        "has_digest": bool(str(rd.get("content_sha256") or "").strip()),
                        "historical_verified": False,
                        "currently_readable": True,
                        "verification_status": "verified_readable",
                        "unreadable_reason": None,
                    }
                )
            # 未知 evidence_id 前缀或库中不存在的记录一律丢弃，绝不信任前端输入
    return rehydrated


def synthesize_review(
    db_path: str | os.PathLike[str],
    query: str,
    selected_evidence: list[dict[str, Any]],
    *,
    target_engine: str = "auto",
    provider: str | None = None,
    model: str | None = None,
    base_url: str | None = None,
    api_key: str = "",
    days: int = 30,
    stream_progress: bool = False,
) -> dict[str, Any]:
    """智能复盘第二段：严格基于按 ID 重新核验且当前可读的一手脱敏证据生成结构化复盘。"""
    q = (query or "").strip() or "整理当前已选证据的工作进展、文档变化与关键决策"
    all_checked = _rehydrate_selected_evidence(db_path, selected_evidence)
    checked = [it for it in all_checked if it.get("currently_readable") and it.get("verified")]
    skipped_unverified = [it for it in all_checked if not (it.get("currently_readable") and it.get("verified"))]
    unverified_reasons = [
        f"{it['ref_code']}: {it.get('unreadable_reason') or '当前不可读或核验未通过'}"
        for it in skipped_unverified
    ]

    if not checked:
        detail_lines = (
            "\n".join(f"- {r}" for r in unverified_reasons)
            if unverified_reasons
            else "请先在左侧至少勾选 1 条经过本地核验且当前可读的一手证据，再点击生成复盘。"
        )
        return {
            "ok": True,
            "fallback_to_local": True,
            "engine_used": "local_only",
            "provider_used": "local",
            "model_used": "纯本地证据汇总",
            "tokens": 0,
            "cost_cny": 0.0,
            "evidence_count": 0,
            "skipped_unverified_count": len(skipped_unverified),
            "unverified_reasons": unverified_reasons,
            "answer_markdown": f"### 无法生成复盘\n\n未检测到当前可读且核验通过的一手证据（未核验/冷数据/已撤权内容不得作为事实）：\n\n{detail_lines}",
            "message": "未勾选当前可读且核验通过的有效证据，已拒绝无根据生成（防幻觉）。",
            "usage": model_budget.load_usage_stats(db_path),
        }

    # 构建本地保底结构化汇总（纯本地模式、离线锁或预算超限时无缝回退）
    group_map: dict[str, dict[str, Any]] = {}
    for it in checked:
        grp = group_map.setdefault(
            it["project"],
            {"project": it["project"], "event_count": 0, "version_count": 0, "sources": []},
        )
        if it["kind"] == "file_version":
            grp["version_count"] += 1
        else:
            grp["event_count"] += 1
        if it["source"] not in grp["sources"]:
            grp["sources"].append(it["source"])
    local_md = _build_local_markdown_summary(q, checked, list(group_map.values()), days=int(days or 0))

    engine = (target_engine or "auto").strip().lower()
    if engine == "local_only":
        return {
            "ok": True,
            "fallback_to_local": True,
            "engine_used": "local_only",
            "provider_used": "local",
            "model_used": "纯本地汇总（零费用）",
            "tokens": 0,
            "cost_cny": 0.0,
            "evidence_count": len(checked),
            "skipped_unverified_count": len(skipped_unverified),
            "unverified_reasons": unverified_reasons,
            "answer_markdown": local_md,
            "message": f"已基于勾选的 {len(checked)} 条真实证据完成纯本地结构化汇总（零费用、不联网）。",
            "usage": model_budget.load_usage_stats(db_path),
        }

    # 模型输入始终脱敏（本机 Ollama 与云端模型统一执行最小化脱敏，绝不送未脱敏敏感片段）
    for_cloud = engine == "cloud" or (engine == "auto" and bool((api_key or "").strip()))
    max_len = 280 if for_cloud else 420
    evidence_blocks: list[str] = []
    for it in checked:
        body = model_budget._sanitize_cloud_snippet(it["full_text"], max_len=max_len)
        kind_label = "文档版本演变" if it["kind"] == "file_version" else it["source"]
        evidence_blocks.append(
            f"[{it['ref_code']}] ({it['project']} | {kind_label} | {it['display_time']} | 已核验)\n{body}"
        )

    sys_prompt = (
        "你是个人数字记忆系统的「智能复盘」专家。你只能严格依据下方提供的带编号一手证据 [E1]..[En] 回答用户的复盘提问。\n"
        "写作与防幻觉硬性规则：\n"
        "1. **说人话、重提炼、拒绝逐分钟报流水账**：把同一阶段/同一小时的细碎操作合并成清晰要点，让人一眼看懂“干了什么、产出了什么、现在到哪一步了”。\n"
        "2. **每一条核心事实或结论后必须用方括号标注证据来源编号**（如 [E1]、[E2][E5]），严禁编造证据中未出现的项目、数字、日期或结论。\n"
        "3. **必须按以下 5 段简洁结构输出**（使用干净的中文 Markdown，适合直接阅读）：\n"
        "   - 开头用引用块 `>` 写 **「一句话总结」**（2–3 句大白话直接回答用户问题，让人 3 秒抓重点）。\n"
        "   - `## 一、核心进展与产出`（优先用简明 Markdown 表格或精炼要点汇总各项目/文档的阶段成果，不写冗长流水账）。\n"
        "   - `## 二、关键决策与文档演变`（只列真正改变方向的关键决定和重要文档变化）。\n"
        "   - `## 三、证据缺口提醒`（只列 2–4 条最影响判断的缺失信息，忽略无意义的附件/心跳噪声）。\n"
        "   - `## 四、总结与下一步建议`（**必须有清晰收尾**！用 1 段话收束全局现状，并给出 2–3 条具体可执行的下一步行动建议）。"
    )
    user_prompt = (
        f"用户复盘提问：{q}\n\n"
        f"以下为已通过本地筛选与核验的 {len(checked)} 条一手真实证据：\n\n"
        + "\n\n".join(evidence_blocks)
    )

    from source_plugins import redact_sensitive_text
    user_prompt = redact_sensitive_text(user_prompt)
    llm_res = model_budget.call_llm_chat(
        db_path,
        sys_prompt,
        user_prompt,
        target_engine=engine,
        provider=provider,
        model=model,
        base_url=base_url,
        api_key=api_key,
        max_output_tokens=8192,
        timeout_sec=90.0,
        stream_progress=stream_progress,
    )

    if not llm_res.get("ok") or not str(llm_res.get("content") or "").strip():
        reason_msg = str(llm_res.get("message") or llm_res.get("error") or "模型调用未成功")
        fallback_md = f"> **已自动降级为纯本地证据汇总**：{reason_msg}\n\n{local_md}"
        return {
            "ok": True,
            "fallback_to_local": True,
            "engine_used": str(llm_res.get("engine_used") or "local_only"),
            "provider_used": str(llm_res.get("provider_used") or "local"),
            "model_used": str(llm_res.get("model_used") or "纯本地降级汇总"),
            "tokens": 0,
            "cost_cny": 0.0,
            "evidence_count": len(checked),
            "answer_markdown": fallback_md,
            "budget_guard": llm_res.get("budget_guard"),
            "error": llm_res.get("error"),
            "message": reason_msg,
            "usage": llm_res.get("usage") or model_budget.load_usage_stats(db_path),
        }

    return {
        "ok": True,
        "fallback_to_local": False,
        "engine_used": str(llm_res.get("engine_used") or engine),
        "provider_used": str(llm_res.get("provider_used") or provider or ""),
        "model_used": str(llm_res.get("model_used") or model or ""),
        "tokens": int(llm_res.get("tokens") or 0),
        "cost_cny": float(llm_res.get("cost_cny") or 0.0),
        "evidence_count": len(checked),
        "answer_markdown": str(llm_res["content"]),
        "thinking_text": str(llm_res.get("thinking") or ""),
        "elapsed_sec": float(llm_res.get("elapsed_sec") or 0.0),
        "message": str(llm_res.get("message") or "复盘生成完成。"),
        "usage": llm_res.get("usage") or model_budget.load_usage_stats(db_path),
    }
