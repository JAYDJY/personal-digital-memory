"""M2 只读来源插件体系（纯 Python 标准库）。

内置插件：
- codex: 兼容 Codex 会话导出 JSONL（rollout-*.jsonl 的 session_meta / response_item / event_msg 及精简 JSONL）。
- antigravity: 兼容反重力导出的 JSONL 与 Markdown 对话/笔记记录。

扩展接口：
- 继承 ReadOnlySourcePlugin 并调用 register_plugin(plugin) 即可注册新来源（如 DSH、Claude Code）。
- 所有插件严格以只读方式访问文件，绝不修改、创建或删除任何源目录文件。
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone, tzinfo
import hashlib
import io
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


@dataclass(frozen=True)
class ParsedRecord:
    """从只读源文件中提取的单条标准记录及原文位置指纹。"""

    source: str
    event_id: str
    text: str
    source_file: str
    byte_start: int
    byte_end: int
    raw_sha256: str
    line_start: int
    line_end: int
    project: str | None = None
    timestamp: str | None = None
    session_id: str | None = None
    role: str | None = None
    plugin: str = ""
    cwd: str | None = None
    title: str | None = None


@dataclass(frozen=True)
class ParseResult:
    """单次文件解析结果与增量水位信息。"""

    records: list[ParsedRecord]
    offset: int
    line_number: int
    partial_line: bool = False
    invalid_lines: int = 0
    error_code: str | None = None
    error_message: str | None = None
    detected_source: str | None = None
    classification_confidence: str | None = None
    total_items: int = 0
    skipped_items: int = 0


def compute_sha256(data: bytes) -> str:
    """计算字节序列的 SHA-256 十六进制摘要。"""
    return hashlib.sha256(data).hexdigest()


def _file_mtime_iso(file_path: Path) -> str:
    """将文件 mtime 转为 UTC ISO-8601 字符串，用作缺省时间戳（绝不跟随符号链接）。"""
    try:
        st = os.lstat(file_path)
        import stat as _stat

        if not _stat.S_ISREG(st.st_mode):
            return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        ts = st.st_mtime
    except OSError:
        return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


_SOURCE_OWNER_ALIASES: dict[str, str] = {
    "codex": "codex",
    "antigravity": "antigravity",
    "agy": "antigravity",
    "反重力": "antigravity",
    "wechat": "wechat",
    "weixin": "wechat",
    "微信": "wechat",
    "documents": "documents",
    "document": "documents",
    "docs": "documents",
    "doc": "documents",
    "普通文档": "documents",
    "文档": "documents",
    "dsh": "dsh",
    "deepseek_harness": "dsh",
    "claude": "claude_code",
    "claude_code": "claude_code",
    "claudecode": "claude_code",
    "kimi": "kimi",
    "moonshot": "kimi",
    "qwen": "qwen",
    "qianwen": "qwen",
    "千问": "qwen",
    "通义千问": "qwen",
    "chatgpt": "chatgpt",
    "openai": "chatgpt",
    "deepseek_export": "deepseek_export",
    "deepseek": "deepseek_export",
    "doubao": "doubao",
    "豆包": "doubao",
    "cursor": "cursor",
    "windsurf": "cursor",
    "other_ai": "other_ai",
}


def normalize_source_key(raw: Any) -> str | None:
    """将来源名称或别名映射为规范插件键（如 codex / antigravity）。"""
    if not isinstance(raw, str) or not raw.strip():
        return None
    cleaned = raw.strip().lower()
    return _SOURCE_OWNER_ALIASES.get(cleaned, cleaned)


def _open_source(path):
    from collector import _open_checked
    return _open_checked(path)


def detect_jsonl_source_owner(file_path: Path) -> str | None:
    """只读轻量嗅探 JSONL 文件的来源归属（用于共享授权目录避免跨插件误吞）。"""
    try:
        with _open_source(file_path) as f:
            for _ in range(16):
                raw = f.readline()
                if not raw:
                    break
                if not raw.strip():
                    continue
                try:
                    obj = json.loads(raw.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError):
                    continue
                if not isinstance(obj, dict):
                    continue
                rec_type = obj.get("type")
                if rec_type in ("session_meta", "response_item", "event_msg"):
                    return "codex"
                if rec_type in ("session", "user/message", "assistant/message", "turn/start", "permission/preset"):
                    return "dsh"
                if ("parentUuid" in obj or "sessionId" in obj) and rec_type in (
                    "user", "assistant", "queue-operation", "attachment", "progress", "file-history-snapshot", "system"
                ):
                    return "claude_code"
                src_key = normalize_source_key(obj.get("source"))
                if src_key in ("codex", "antigravity", "dsh", "claude_code", "kimi", "qwen", "chatgpt", "deepseek_export", "doubao", "cursor", "other_ai"):
                    return src_key
                if "conversation_id" in obj or "parts" in obj:
                    return "antigravity"
    except OSError:
        pass

    lower_path = str(file_path).lower()
    lower_name = file_path.name.lower()
    if "/.claude/" in lower_path or "claude" in lower_name:
        return "claude_code"
    if "/.dsh/" in lower_path or "deepseek-harness" in lower_path or "dsh" in lower_name:
        return "dsh"
    if "codex" in lower_name or "rollout" in lower_name:
        return "codex"
    if "antigravity" in lower_name or "agy" in lower_name or "反重力" in lower_name:
        return "antigravity"
    return None


def _project_from_cwd(cwd: Any) -> str | None:
    """从工作目录路径提取简洁项目名（优先使用 project_timeline 的智能路径段提取，跳过 src/app/backend 等子目录）。"""
    if not isinstance(cwd, str) or not cwd.strip():
        return None
    try:
        from project_timeline import _extract_project_from_path

        extracted = _extract_project_from_path(cwd)
        if extracted:
            return extracted
    except Exception:
        pass
    cleaned = cwd.strip().rstrip("/\\")
    if not cleaned:
        return None
    name = os.path.basename(cleaned)
    return name or None


def _extract_content_text(content: Any) -> str:
    """从字符串或分段内容列表中提取纯文本。"""
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str):
                s = item.strip()
                if s:
                    parts.append(s)
            elif isinstance(item, dict):
                item_type = str(item.get("type", "")).lower()
                if item_type in ("", "text", "input_text", "output_text", "markdown"):
                    val = item.get("text")
                    if not isinstance(val, str):
                        val = item.get("content")
                    if isinstance(val, str) and val.strip():
                        parts.append(val.strip())
        return "\n".join(parts).strip()
    if isinstance(content, dict):
        for key in ("text", "content", "message"):
            val = content.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()
    return ""


def extract_text_from_verified_raw(raw_text: str, plugin_hint: str | None = None) -> str | None:
    """从已通过 SHA-256 校验的原始片段中提取展示用文本。

    用于 offline.py 证据校验通过后的文本还原，支持精简 JSONL、Codex rollout JSONL、
    Antigravity JSONL 与 Markdown 片段。
    wechat / documents 多记录或二进制导出文件禁止回退整文件文本，必须走 parse_export 单条定位。
    """
    if plugin_hint in ("wechat", "documents"):
        return None
    if not isinstance(raw_text, str) or not raw_text.strip():
        return None

    stripped = raw_text.strip()
    if stripped.startswith("{"):
        try:
            payload = json.loads(stripped)
        except json.JSONDecodeError:
            payload = None
        if isinstance(payload, dict):
            # 1. M1 精简 JSONL
            if isinstance(payload.get("text"), str) and payload["text"].strip():
                return payload["text"]
            # 2. Codex response_item / event_msg
            inner = payload.get("payload")
            if isinstance(inner, dict):
                extracted = _extract_content_text(inner.get("content"))
                if extracted:
                    return extracted
                for key in ("message", "text"):
                    val = inner.get(key)
                    if isinstance(val, str) and val.strip():
                        return val.strip()
            # 2.5 Claude Code / DSH 嵌套结构
            msg_obj = payload.get("message")
            if isinstance(msg_obj, dict) and "content" in msg_obj:
                extracted = _extract_content_text(msg_obj.get("content"))
                if extracted:
                    return extracted
            data_obj = payload.get("data")
            if isinstance(data_obj, dict):
                if "content" in data_obj:
                    extracted = _extract_content_text(data_obj.get("content"))
                    if extracted:
                        return extracted
                if isinstance(data_obj.get("message"), dict):
                    extracted = _extract_content_text(data_obj["message"].get("content"))
                    if extracted:
                        return extracted
            # 3. 通用对话 JSONL
            for key in ("content", "parts", "message"):
                if key in payload:
                    extracted = _extract_content_text(payload.get(key))
                    if extracted:
                        return extracted

    if plugin_hint == "antigravity" or not stripped.startswith("{"):
        return stripped
    return None


class ReadOnlySourcePlugin(ABC):
    """只读来源插件抽象基类。"""

    name: str = ""
    display_name: str = ""
    supported_extensions: tuple[str, ...] = ()
    supports_byte_resume: bool = True

    def can_handle(self, file_path: Path) -> bool:
        """判断该插件是否支持处理目标文件（仅做路径/后缀检查）。"""
        return file_path.suffix.lower() in self.supported_extensions

    @abstractmethod
    def extract_records(
        self,
        file_path: Path,
        start_offset: int = 0,
        start_line: int = 0,
    ) -> ParseResult:
        """以只读方式解析文件并返回记录列表及最新水位。"""


class CodexSourcePlugin(ReadOnlySourcePlugin):
    """Codex 导出格式只读插件。

    支持：
    1. Codex 会话导出 rollout-*.jsonl（session_meta / response_item / event_msg）。
    2. 精简 JSONL（包含 text/content 字段）。
    """

    name = "codex"
    display_name = "Codex"
    supported_extensions = (".jsonl",)
    supports_byte_resume = True

    def _scan_session_meta(
        self, file_path: Path
    ) -> tuple[str | None, str | None, str | None, str | None]:
        """当增量续读 start_offset > 0 时，只读扫描文件前若干行恢复 session_meta 上下文。"""
        session_id: str | None = None
        project: str | None = None
        timestamp: str | None = None
        cwd: str | None = None
        try:
            with _open_source(file_path) as f:
                for _ in range(32):
                    raw = f.readline()
                    if not raw or not raw.endswith(b"\n"):
                        break
                    try:
                        obj = json.loads(raw.decode("utf-8"))
                    except (UnicodeDecodeError, json.JSONDecodeError):
                        continue
                    if not isinstance(obj, dict):
                        continue
                    if obj.get("type") == "session_meta":
                        meta = obj.get("payload")
                        if isinstance(meta, dict):
                            if isinstance(meta.get("id"), str) and meta["id"].strip():
                                session_id = meta["id"].strip()
                            if isinstance(meta.get("cwd"), str) and meta["cwd"].strip():
                                cwd = meta["cwd"].strip()
                            project = (
                                meta.get("project")
                                if isinstance(meta.get("project"), str) and meta["project"].strip()
                                else _project_from_cwd(cwd)
                            )
                            ts = meta.get("timestamp") or obj.get("timestamp")
                            if isinstance(ts, str) and ts.strip():
                                timestamp = ts.strip()
                        break
        except OSError:
            pass
        return session_id, project, timestamp, cwd

    def extract_records(
        self,
        file_path: Path,
        start_offset: int = 0,
        start_line: int = 0,
    ) -> ParseResult:
        abs_path = os.path.abspath(os.fspath(file_path))
        file_stem = file_path.stem
        default_ts = _file_mtime_iso(file_path)

        session_id: str | None = None
        session_project: str | None = None
        session_ts: str | None = None
        session_cwd: str | None = None
        if start_offset > 0:
            session_id, session_project, session_ts, session_cwd = self._scan_session_meta(file_path)

        records: list[ParsedRecord] = []
        invalid_lines = 0
        partial_line = False
        offset = start_offset
        line_no = start_line

        with _open_source(abs_path) as f:
            f.seek(start_offset)
            while True:
                line_start_byte = f.tell()
                raw_line = f.readline()
                if not raw_line:
                    break
                if not raw_line.endswith(b"\n"):
                    partial_line = True
                    break

                line_end_byte = f.tell()
                offset = line_end_byte
                line_no += 1

                if not raw_line.strip():
                    continue

                try:
                    payload = json.loads(raw_line.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError):
                    invalid_lines += 1
                    continue

                if not isinstance(payload, dict):
                    invalid_lines += 1
                    continue

                rec_type = payload.get("type")
                if rec_type == "session_meta":
                    meta = payload.get("payload")
                    if isinstance(meta, dict):
                        if isinstance(meta.get("id"), str) and meta["id"].strip():
                            session_id = meta["id"].strip()
                        if isinstance(meta.get("cwd"), str) and meta["cwd"].strip():
                            session_cwd = meta["cwd"].strip()
                        proj = (
                            meta.get("project")
                            if isinstance(meta.get("project"), str) and meta["project"].strip()
                            else _project_from_cwd(session_cwd)
                        )
                        if proj:
                            session_project = proj
                        ts = meta.get("timestamp") or payload.get("timestamp")
                        if isinstance(ts, str) and ts.strip():
                            session_ts = ts.strip()
                    continue

                text = ""
                role: str | None = None
                event_id: str | None = None
                rec_project: str | None = session_project
                rec_ts: str | None = None
                rec_cwd: str | None = session_cwd
                rec_title: str | None = None
                rec_source: str = self.name

                if rec_type == "response_item":
                    inner = payload.get("payload")
                    if not isinstance(inner, dict):
                        continue
                    inner_type = str(inner.get("type", "")).lower()
                    if inner_type and inner_type != "message":
                        continue
                    role_val = inner.get("role")
                    role = str(role_val).strip() if isinstance(role_val, str) and role_val.strip() else None
                    text = _extract_content_text(inner.get("content"))
                    if not text:
                        continue
                    raw_id = inner.get("id") or payload.get("id")
                    if isinstance(raw_id, str) and raw_id.strip():
                        event_id = raw_id.strip()
                    else:
                        prefix = session_id or file_stem
                        event_id = f"{prefix}:L{line_no}"
                    rec_ts = payload.get("timestamp") if isinstance(payload.get("timestamp"), str) else session_ts
                elif rec_type == "event_msg":
                    inner = payload.get("payload")
                    if not isinstance(inner, dict):
                        continue
                    inner_type = str(inner.get("type", "")).lower()
                    if inner_type in ("user_message", "agent_message", "message"):
                        role = "user" if "user" in inner_type else "assistant"
                        text = _extract_content_text(inner.get("message") or inner.get("text") or inner.get("content"))
                    if not text:
                        continue
                    prefix = session_id or file_stem
                    event_id = f"{prefix}:L{line_no}"
                    rec_ts = payload.get("timestamp") if isinstance(payload.get("timestamp"), str) else session_ts
                else:
                    # 精简 JSONL 兼容模式：若显式标注了其他来源，跳过不误吞
                    explicit_source = payload.get("source")
                    if isinstance(explicit_source, str) and explicit_source.strip():
                        norm_src = normalize_source_key(explicit_source)
                        if norm_src and norm_src != self.name:
                            continue
                        rec_source = explicit_source.strip()

                    text = _extract_content_text(
                        payload.get("text")
                        if "text" in payload
                        else (payload.get("content") if "content" in payload else payload.get("message"))
                    )
                    if not text:
                        if "id" not in payload and "text" not in payload and "content" not in payload:
                            invalid_lines += 1
                        continue
                    raw_id = payload.get("id")
                    if isinstance(raw_id, (str, int)) and str(raw_id).strip():
                        event_id = str(raw_id).strip()
                    else:
                        event_id = f"{file_stem}:L{line_no}"
                    role_val = payload.get("role")
                    role = str(role_val).strip() if isinstance(role_val, str) and role_val.strip() else None
                    if isinstance(payload.get("cwd"), str) and payload["cwd"].strip():
                        rec_cwd = payload["cwd"].strip()
                    if isinstance(payload.get("title"), str) and payload["title"].strip():
                        rec_title = payload["title"].strip()
                    proj_val = payload.get("project")
                    if isinstance(proj_val, str) and proj_val.strip():
                        rec_project = proj_val.strip()
                    elif rec_cwd:
                        rec_project = _project_from_cwd(rec_cwd) or rec_project
                    ts_val = payload.get("timestamp") or payload.get("created_at") or payload.get("event_time")
                    if isinstance(ts_val, str) and ts_val.strip():
                        rec_ts = ts_val.strip()
                    sid_val = payload.get("session_id")
                    if isinstance(sid_val, str) and sid_val.strip():
                        session_id = sid_val.strip()

                records.append(
                    ParsedRecord(
                        source=rec_source,
                        event_id=event_id,
                        text=text,
                        source_file=abs_path,
                        byte_start=line_start_byte,
                        byte_end=line_end_byte,
                        raw_sha256=compute_sha256(raw_line),
                        line_start=line_no,
                        line_end=line_no,
                        project=rec_project,
                        timestamp=rec_ts or default_ts,
                        session_id=session_id,
                        role=role,
                        plugin=self.name,
                        cwd=rec_cwd,
                        title=rec_title,
                    )
                )

        return ParseResult(
            records=records,
            offset=offset,
            line_number=line_no,
            partial_line=partial_line,
            invalid_lines=invalid_lines,
        )


_MD_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
_MD_ROLE_HINT_RE = re.compile(r"^(user|assistant|system|用户|助手|笔记|note)\b", re.IGNORECASE)


class AntigravitySourcePlugin(ReadOnlySourcePlugin):
    """反重力（Antigravity）导出格式只读插件。

    支持：
    1. JSONL 对话与事件记录（支持 text / content / parts / message 字段）。
    2. Markdown（.md / .markdown）对话与笔记记录（支持可选 YAML frontmatter 与按标题分段）。
    """

    name = "antigravity"
    display_name = "Antigravity"
    supported_extensions = (".jsonl", ".md", ".markdown")
    supports_byte_resume = True

    def _extract_jsonl(
        self,
        file_path: Path,
        start_offset: int,
        start_line: int,
    ) -> ParseResult:
        abs_path = os.path.abspath(os.fspath(file_path))
        file_stem = file_path.stem
        default_ts = _file_mtime_iso(file_path)

        records: list[ParsedRecord] = []
        invalid_lines = 0
        partial_line = False
        offset = start_offset
        line_no = start_line

        with _open_source(abs_path) as f:
            f.seek(start_offset)
            while True:
                line_start_byte = f.tell()
                raw_line = f.readline()
                if not raw_line:
                    break
                if not raw_line.endswith(b"\n"):
                    partial_line = True
                    break

                line_end_byte = f.tell()
                offset = line_end_byte
                line_no += 1

                if not raw_line.strip():
                    continue

                try:
                    payload = json.loads(raw_line.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError):
                    invalid_lines += 1
                    continue

                if not isinstance(payload, dict):
                    invalid_lines += 1
                    continue

                rec_source = self.name
                explicit_source = payload.get("source")
                if isinstance(explicit_source, str) and explicit_source.strip():
                    norm_src = normalize_source_key(explicit_source)
                    if norm_src and norm_src != self.name:
                        continue
                    rec_source = explicit_source.strip()

                text = _extract_content_text(
                    payload.get("text")
                    if "text" in payload
                    else (
                        payload.get("content")
                        if "content" in payload
                        else (payload.get("parts") if "parts" in payload else payload.get("message"))
                    )
                )
                if not text:
                    invalid_lines += 1
                    continue

                raw_id = payload.get("id")
                if isinstance(raw_id, (str, int)) and str(raw_id).strip():
                    event_id = str(raw_id).strip()
                else:
                    conv_id = payload.get("conversation_id") or payload.get("session_id")
                    prefix = str(conv_id).strip() if isinstance(conv_id, str) and conv_id.strip() else file_stem
                    event_id = f"{prefix}:L{line_no}"

                rec_cwd = payload.get("cwd").strip() if isinstance(payload.get("cwd"), str) and payload["cwd"].strip() else None
                rec_title = payload.get("title").strip() if isinstance(payload.get("title"), str) and payload["title"].strip() else None

                proj_val = payload.get("project")
                if isinstance(proj_val, str) and proj_val.strip():
                    project = proj_val.strip()
                elif rec_cwd:
                    project = _project_from_cwd(rec_cwd)
                else:
                    project = None

                ts_val = payload.get("timestamp") or payload.get("created_at") or payload.get("event_time")
                timestamp = ts_val.strip() if isinstance(ts_val, str) and ts_val.strip() else default_ts

                sid_val = payload.get("session_id") or payload.get("conversation_id")
                session_id = sid_val.strip() if isinstance(sid_val, str) and sid_val.strip() else None

                role_val = payload.get("role")
                role = role_val.strip() if isinstance(role_val, str) and role_val.strip() else None

                records.append(
                    ParsedRecord(
                        source=rec_source,
                        event_id=event_id,
                        text=text,
                        source_file=abs_path,
                        byte_start=line_start_byte,
                        byte_end=line_end_byte,
                        raw_sha256=compute_sha256(raw_line),
                        line_start=line_no,
                        line_end=line_no,
                        project=project,
                        timestamp=timestamp,
                        session_id=session_id,
                        role=role,
                        plugin=self.name,
                        cwd=rec_cwd,
                        title=rec_title,
                    )
                )

        return ParseResult(
            records=records,
            offset=offset,
            line_number=line_no,
            partial_line=partial_line,
            invalid_lines=invalid_lines,
        )

    def _extract_markdown(self, file_path: Path) -> ParseResult:
        """按节解析 Markdown 对话与笔记，保留每节精确字节范围、行号与 SHA-256 指纹。"""
        abs_path = os.path.abspath(os.fspath(file_path))
        file_stem = file_path.stem
        default_ts = _file_mtime_iso(file_path)

        with _open_source(abs_path) as f:
            raw_bytes = f.read()

        if not raw_bytes:
            return ParseResult(records=[], offset=0, line_number=0)

        # 逐行记录 (line_no, byte_start, byte_end, raw_line_bytes, decoded_str)
        lines: list[tuple[int, int, int, bytes, str]] = []
        pos = 0
        line_no = 0
        for raw_line in raw_bytes.splitlines(keepends=True):
            line_no += 1
            start = pos
            end = pos + len(raw_line)
            pos = end
            try:
                decoded = raw_line.decode("utf-8")
            except UnicodeDecodeError:
                decoded = raw_line.decode("utf-8", errors="replace")
            lines.append((line_no, start, end, raw_line, decoded))

        # 解析可选 YAML frontmatter
        frontmatter: dict[str, str] = {}
        body_start_idx = 0
        if lines and lines[0][4].strip() == "---":
            for idx in range(1, len(lines)):
                if lines[idx][4].strip() == "---":
                    for fm_idx in range(1, idx):
                        fm_line = lines[fm_idx][4].strip()
                        if ":" in fm_line:
                            k, v = fm_line.split(":", 1)
                            k = k.strip().lower()
                            v = v.strip().strip('"').strip("'")
                            if k and v:
                                frontmatter[k] = v
                    body_start_idx = idx + 1
                    break

        project = frontmatter.get("project")
        base_ts = frontmatter.get("timestamp") or frontmatter.get("date") or default_ts
        session_id = frontmatter.get("session_id") or frontmatter.get("conversation_id")
        md_cwd = frontmatter.get("cwd")

        # 按 Markdown 标题切分段落（若无标题则整篇正文为一段）
        sections: list[tuple[str | None, list[tuple[int, int, int, bytes, str]]]] = []
        current_heading: str | None = None
        current_lines: list[tuple[int, int, int, bytes, str]] = []

        for item in lines[body_start_idx:]:
            heading_match = _MD_HEADING_RE.match(item[4].strip())
            if heading_match:
                if current_lines:
                    sections.append((current_heading, current_lines))
                current_heading = heading_match.group(2).strip()
                current_lines = [item]
            else:
                current_lines.append(item)

        if current_lines:
            sections.append((current_heading, current_lines))

        records: list[ParsedRecord] = []
        sec_index = 0
        for heading, sec_lines in sections:
            # 去掉首尾纯空行，但保留原始字节精确范围
            non_empty = [idx for idx, it in enumerate(sec_lines) if it[4].strip()]
            if not non_empty:
                continue
            trimmed = sec_lines[non_empty[0] : non_empty[-1] + 1]
            byte_start = trimmed[0][1]
            byte_end = trimmed[-1][2]
            line_start = trimmed[0][0]
            line_end = trimmed[-1][0]
            slice_bytes = raw_bytes[byte_start:byte_end]
            text = slice_bytes.decode("utf-8", errors="replace").strip()
            if not text:
                continue

            sec_index += 1
            role: str | None = "note"
            if heading:
                m_role = _MD_ROLE_HINT_RE.match(heading)
                if m_role:
                    matched = m_role.group(1).lower()
                    if matched in ("user", "用户"):
                        role = "user"
                    elif matched in ("assistant", "助手"):
                        role = "assistant"
                    elif matched in ("system",):
                        role = "system"
                    else:
                        role = "note"

            event_id = f"{file_stem}:S{sec_index}:L{line_start}"
            records.append(
                ParsedRecord(
                    source=self.name,
                    event_id=event_id,
                    text=text,
                    source_file=abs_path,
                    byte_start=byte_start,
                    byte_end=byte_end,
                    raw_sha256=compute_sha256(slice_bytes),
                    line_start=line_start,
                    line_end=line_end,
                    project=project,
                    timestamp=base_ts,
                    session_id=session_id,
                    role=role,
                    plugin=self.name,
                    cwd=md_cwd,
                    title=heading,
                )
            )

        return ParseResult(
            records=records,
            offset=len(raw_bytes),
            line_number=line_no,
            partial_line=False,
            invalid_lines=0,
        )

    def extract_records(
        self,
        file_path: Path,
        start_offset: int = 0,
        start_line: int = 0,
    ) -> ParseResult:
        suffix = file_path.suffix.lower()
        if suffix == ".jsonl":
            return self._extract_jsonl(file_path, start_offset=start_offset, start_line=start_line)
        return self._extract_markdown(file_path)


# 全局插件注册表（便于后续注册 DSH、Claude Code 等新插件）
_PLUGIN_REGISTRY: dict[str, ReadOnlySourcePlugin] = {}


def register_plugin(plugin: ReadOnlySourcePlugin) -> None:
    """注册一个只读来源插件。"""
    key = plugin.name.strip().lower()
    if not key:
        raise ValueError("Plugin name must be non-empty")
    _PLUGIN_REGISTRY[key] = plugin


def get_plugin(name: str) -> ReadOnlySourcePlugin | None:
    """按规范名称获取已注册插件。"""
    if not isinstance(name, str):
        return None
    return _PLUGIN_REGISTRY.get(name.strip().lower())


def list_plugins() -> list[dict[str, Any]]:
    """列出所有已注册只读来源插件的元信息。"""
    return [
        {
            "name": plugin.name,
            "display_name": plugin.display_name or plugin.name,
            "supported_extensions": list(plugin.supported_extensions),
        }
        for _, plugin in sorted(_PLUGIN_REGISTRY.items())
    ]


_SECRET_TOKEN_RE = re.compile(
    r"(?<![A-Za-z0-9_])("
    r"sk-[A-Za-z0-9_-]{16,}|"
    r"ghp_[A-Za-z0-9]{20,}|"
    r"gho_[A-Za-z0-9]{20,}|"
    r"github_pat_[A-Za-z0-9_]{20,}|"
    r"AKIA[0-9A-Z]{16}|"
    r"AIza[0-9A-Za-z_-]{20,}|"
    r"xox[baprs]-[A-Za-z0-9-]{10,}"
    r")(?![A-Za-z0-9_])"
)

# 18 位中国居民身份证号（兼容中文相邻、空格、连字符分组 6-8-4）
_CN_ID_CARD_RE = re.compile(
    r"(?<![\dA-Za-z])"
    r"([1-9]\d{3})\d{2}[\s-]?"
    r"(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])[\s-]?"
    r"\d{2}(\d[\dXx])"
    r"(?![\dA-Za-z])"
)

# 16-19 位银行卡号（纯数字或 4-4-4-4[(-| )1-3] 分组）
_BANK_CARD_RE = re.compile(
    r"(?<![\dA-Za-z])"
    r"(?:\d{16,19}|\d{4}(?:[\s-]\d{4}){3}(?:[\s-]\d{1,3})?)"
    r"(?![\dA-Za-z])"
)

_NON_CARD_PREFIX_RE = re.compile(
    r"(?:公告编号|公告号|公告|备案号|公网安备|ICP备|文号|批号|订单号|订单编号|业务编号|合同编号|发票号|运单号|单号|流水号|ISBN|ISSN)[:：\s#-]*$",
    re.IGNORECASE,
)

_EXPLICIT_CARD_PREFIX_RE = re.compile(
    r"(?:银行卡|储蓄卡|信用卡|借记卡|卡号)[:：\s#-]*$"
)

# 11 位中国大陆手机号（兼容中文相邻、+86/86 前缀、空格或连字符 3-4-4 分隔）
_CN_PHONE_RE = re.compile(
    r"(?<![\dA-Za-z])"
    r"(?P<cc>\+?86[\s-]?)?"
    r"(?P<p1>1[3-9]\d)[\s-]?\d{4}[\s-]?(?P<p3>\d{4})"
    r"(?![\dA-Za-z])"
)

# 常见电子邮箱（要求域名含点号，不误伤 @dataclass / @提及）
_EMAIL_RE = re.compile(
    r"(?<![A-Za-z0-9._%+-])([A-Za-z0-9._%+-]{1,64})@([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+)"
)

_WECHAT_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (_SECRET_TOKEN_RE, "[已脱敏密钥]"),
)


def _redact_bank_card_match(match: re.Match[str]) -> str:
    raw_token = match.group(0)
    digits = re.sub(r"[\s-]+", "", raw_token)
    if not (16 <= len(digits) <= 19):
        return raw_token
    prefix_ctx = match.string[max(0, match.start() - 24) : match.start()]
    if _NON_CARD_PREFIX_RE.search(prefix_ctx):
        return raw_token
    # 年份开头的 16-19 位编号（如 2026123000012345）多为业务/公告编号，除非显式标注卡号
    if digits[:2] in ("19", "20") and not _EXPLICIT_CARD_PREFIX_RE.search(prefix_ctx):
        return raw_token
    return f"{digits[:4]}********{digits[-4:]}"


def _redact_phone_match(match: re.Match[str]) -> str:
    prefix_ctx = match.string[max(0, match.start() - 24) : match.start()]
    if _NON_CARD_PREFIX_RE.search(prefix_ctx):
        return match.group(0)
    cc = match.group("cc") or ""
    p1 = match.group("p1")
    p3 = match.group("p3")
    if cc:
        cc_clean = cc.strip()
        return f"{cc_clean} {p1}****{p3}" if cc_clean else f"{p1}****{p3}"
    return f"{p1}****{p3}"


def _redact_email_match(match: re.Match[str]) -> str:
    local_part = match.group(1)
    domain_part = match.group(2)
    return f"{local_part[0]}***@{domain_part}"


def redact_sensitive_text(text: str) -> str:
    """统一隐私脱敏（正文、发送人、会话名、标题、摘要共用）。

    覆盖密钥、身份证号、银行卡号、手机号（含中文相邻/空格/连字符）与邮箱，
    同时避免对普通日期、版本号、公告编号与业务编号过度打码。
    """
    out = str(text or "").strip()
    if not out:
        return ""
    out = _SECRET_TOKEN_RE.sub("[已脱敏密钥]", out)
    out = _CN_ID_CARD_RE.sub(r"\1************\2", out)
    out = _BANK_CARD_RE.sub(_redact_bank_card_match, out)
    out = _CN_PHONE_RE.sub(_redact_phone_match, out)
    out = _EMAIL_RE.sub(_redact_email_match, out)
    return out


def _sanitize_wechat_text(text: str) -> str:
    """兼容旧调用名的微信脱敏入口，统一委托 redact_sensitive_text。"""
    return redact_sensitive_text(text)


_WECHAT_NOISE_PLACEHOLDERS: frozenset[str] = frozenset(
    {
        "[图片]",
        "[动画表情]",
        "[语音]",
        "[视频]",
        "[撤回了一条消息]",
        "你撤回了一条消息",
        "撤回了一条消息",
        "[系统消息]",
    }
)


def _is_wechat_noise_message(content: str) -> bool:
    """统一判断微信图片/表情/撤回等纯系统占位噪音（TXT/CSV/JSON/HTML 共用）。"""
    return content.strip() in _WECHAT_NOISE_PLACEHOLDERS


_WECHAT_TXT_HEADER_PATTERNS: tuple[re.Pattern[str], ...] = (
    # 格式1: 张三 2026-12-30 14:20:11  或  张三 2026/12/30 14:20  或带 ISO/时区偏移
    re.compile(
        r"^([^\r\n:：]{1,60}?)\s+"
        r"(\d{4}[-/]\d{1,2}[-/]\d{1,2}[T\s]\d{1,2}:\d{2}(?::\d{2})?(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?)\s*$"
    ),
    # 格式2: 2026-12-30 14:20:11 张三:  或  [2026-12-30 14:20:11+08:00] 张三
    re.compile(
        r"^\[?(\d{4}[-/]\d{1,2}[-/]\d{1,2}[T\s]\d{1,2}:\d{2}(?::\d{2})?(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?)\]?\s+"
        r"([^\r\n:：]{1,60}?)\s*[:：]?\s*$"
    ),
)

_FIXED_TZ_OFFSET_RE = re.compile(
    r"^(?:UTC|GMT)?\s*([+-])(\d{1,2})(?::?(\d{2}))?$",
    re.IGNORECASE,
)

_EXPLICIT_OFFSET_TS_RE = re.compile(
    r"^(\d{4})-(\d{1,2})-(\d{1,2})[T\s](\d{1,2}):(\d{2})(?::(\d{2}))?(?:\.(\d+))?\s*(Z|[+-]\d{2}:?\d{2}|[+-]\d{2})$",
    re.IGNORECASE,
)

_NAIVE_TS_RE = re.compile(
    r"^(\d{4})-(\d{1,2})-(\d{1,2})(?:[T\s](\d{1,2}):(\d{2})(?::(\d{2}))?(?:\.(\d+))?)?$"
)


def _resolve_timezone(timezone_name: str = "") -> tzinfo:
    """解析来源时区名称；为空时使用本机当前时区。"""
    tz_str = (timezone_name or "").strip()
    if not tz_str:
        return datetime.now().astimezone().tzinfo or timezone.utc
    upper = tz_str.upper()
    if upper in ("UTC", "Z", "GMT"):
        return timezone.utc
    m = _FIXED_TZ_OFFSET_RE.match(tz_str)
    if m:
        sign = 1 if m.group(1) == "+" else -1
        hours = int(m.group(2))
        minutes = int(m.group(3) or "0")
        if hours <= 23 and minutes <= 59:
            return timezone(timedelta(hours=sign * hours, minutes=sign * minutes))
    try:
        return ZoneInfo(tz_str)
    except (ZoneInfoNotFoundError, ValueError, KeyError):
        return datetime.now().astimezone().tzinfo or timezone.utc


def _parse_offset_str(offset_str: str) -> tzinfo:
    s = offset_str.strip().upper()
    if s == "Z":
        return timezone.utc
    sign = 1 if s[0] == "+" else -1
    rest = s[1:].replace(":", "")
    hours = int(rest[:2])
    minutes = int(rest[2:4]) if len(rest) >= 4 else 0
    return timezone(timedelta(hours=sign * hours, minutes=sign * minutes))


def _normalize_timestamp(raw_ts: Any, fallback: str, timezone_name: str = "") -> str:
    """将各类时间戳规范化为 UTC ISO-8601（保留原偏移；无时区时间按来源时区解析）。"""
    if isinstance(raw_ts, (int, float)) and raw_ts > 1_000_000_000:
        sec = raw_ts / 1000.0 if raw_ts > 10_000_000_000 else float(raw_ts)
        return datetime.fromtimestamp(sec, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    if isinstance(raw_ts, str):
        s = raw_ts.strip()
        if not s:
            return fallback
        if s.isdigit() and len(s) in (10, 13):
            return _normalize_timestamp(int(s), fallback, timezone_name=timezone_name)
        s_norm = s.replace("/", "-")

        m_off = _EXPLICIT_OFFSET_TS_RE.match(s_norm)
        if m_off:
            try:
                year, month, day = int(m_off.group(1)), int(m_off.group(2)), int(m_off.group(3))
                hour, minute = int(m_off.group(4)), int(m_off.group(5))
                second = int(m_off.group(6) or "0")
                tz = _parse_offset_str(m_off.group(8))
                dt = datetime(year, month, day, hour, minute, second, tzinfo=tz)
                return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            except ValueError:
                pass

        m_naive = _NAIVE_TS_RE.match(s_norm)
        if m_naive:
            try:
                year, month, day = int(m_naive.group(1)), int(m_naive.group(2)), int(m_naive.group(3))
                hour = int(m_naive.group(4) or "0")
                minute = int(m_naive.group(5) or "0")
                second = int(m_naive.group(6) or "0")
                default_tz = _resolve_timezone(timezone_name)
                dt = datetime(year, month, day, hour, minute, second, tzinfo=default_tz)
                return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            except ValueError:
                pass

        return s
    return fallback


def _normalize_wechat_ts(raw_ts: Any, fallback: str, timezone_name: str = "") -> str:
    """兼容旧调用名的微信时间戳规范化入口。"""
    return _normalize_timestamp(raw_ts, fallback, timezone_name=timezone_name)


def _decode_text_bytes(raw: bytes) -> str:
    """按 UTF-8(含 BOM) -> GB18030 -> UTF-8(replace) 顺序稳健解码中文文本。"""
    for enc in ("utf-8-sig", "gb18030"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _path_identity_key(path: Path) -> str:
    """由传入 path 生成稳定的路径标识（不跟随符号链接、不暴露原始文件名中的敏感串）。"""
    return hashlib.sha256(os.fspath(path).encode("utf-8")).hexdigest()[:12]


def _short_digest(*parts: str, length: int = 8) -> str:
    joined = "\x1f".join(parts)
    return hashlib.sha256(joined.encode("utf-8")).hexdigest()[:length]


def _dedup_event_id(base_id: str, seen: dict[str, int]) -> str:
    count = seen.get(base_id, 0) + 1
    seen[base_id] = count
    return base_id if count == 1 else f"{base_id}#{count}"


def _safe_explicit_id(raw_id: str) -> str:
    cleaned = raw_id.strip()
    if re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", cleaned):
        return cleaned
    return _short_digest(cleaned, length=12)


_SUPPORTED_EXPORT_EXTENSIONS: tuple[str, ...] = (
    ".docx",
    ".doc",
    ".pdf",
    ".xlsx",
    ".pptx",
    ".rtf",
    ".md",
    ".markdown",
    ".json",
    ".csv",
    ".txt",
    ".html",
    ".htm",
)

_DOCUMENT_ONLY_EXTENSIONS: frozenset[str] = frozenset(
    {".docx", ".doc", ".pdf", ".xlsx", ".pptx", ".rtf", ".md", ".markdown"}
)

_PROJECT_CONFIG_JSON_NAMES: frozenset[str] = frozenset(
    {
        "package.json",
        "package-lock.json",
        "tsconfig.json",
        "manifest.json",
        "composer.json",
        "settings.json",
    }
)


def classify_export_source(path: Path, raw: bytes) -> dict[str, Any]:
    """导入前预览：基于路径后缀与原始字节判断建议来源（wechat / documents / codex / antigravity）与不确定度。

    规则：
    - 办公文档与 Markdown 默认归类为 documents（不自动算微信聊天）。
    - 纯文本 TXT 仅在命中微信聊天头或日期分隔线时归为 wechat；普通日记/笔记归为 documents。
    - 分类不确定时标明 uncertain=True 供用户改选。
    """
    p = Path(path)
    suffix = p.suffix.lower()

    if suffix == ".jsonl":
        sample_lines = raw[:16384].splitlines()[:16]
        for line in sample_lines:
            if not line.strip():
                continue
            try:
                obj = json.loads(line.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                continue
            if not isinstance(obj, dict):
                continue
            if obj.get("type") in ("session_meta", "response_item", "event_msg"):
                return {
                    "suggested_source": "codex",
                    "confidence": "high",
                    "uncertain": False,
                    "reason": "检测到 Codex rollout JSONL 结构",
                    "supported": True,
                    "format": "jsonl",
                }
            src_key = normalize_source_key(obj.get("source"))
            if src_key in ("codex", "antigravity", "dsh", "claude_code"):
                return {
                    "suggested_source": src_key,
                    "confidence": "high",
                    "uncertain": False,
                    "reason": f"JSONL 显式声明来源 {src_key}",
                    "supported": True,
                    "format": "jsonl",
                }
            if "conversation_id" in obj or "parts" in obj:
                return {
                    "suggested_source": "antigravity",
                    "confidence": "high",
                    "uncertain": False,
                    "reason": "检测到 Antigravity 对话 JSONL 字段",
                    "supported": True,
                    "format": "jsonl",
                }
        return {
            "suggested_source": "antigravity",
            "confidence": "low",
            "uncertain": True,
            "reason": "通用 JSONL 结构，来源不确定",
            "supported": True,
            "format": "jsonl",
        }

    if suffix not in _SUPPORTED_EXPORT_EXTENSIONS:
        return {
            "suggested_source": "unknown",
            "confidence": "low",
            "uncertain": True,
            "reason": f"不支持的文件格式: {suffix or '(无扩展名)'}",
            "supported": False,
            "format": suffix.lstrip(".") or "unknown",
        }

    fmt = suffix.lstrip(".")
    if suffix in _DOCUMENT_ONLY_EXTENSIONS:
        return {
            "suggested_source": "documents",
            "confidence": "high",
            "uncertain": False,
            "reason": f"办公/Markdown 文档（{suffix}）归类为普通文档",
            "supported": True,
            "format": fmt,
        }

    if suffix == ".txt":
        text_sample = _decode_text_bytes(raw[:32768])
        header_hits = 0
        sep_hits = 0
        colon_dialogue_hits = 0
        for line in text_sample.splitlines()[:120]:
            s = line.strip()
            if not s:
                continue
            if s.startswith("————") and s.endswith("————"):
                sep_hits += 1
                continue
            if _WECHAT_TXT_HEADER_PATTERNS[0].match(s) or _WECHAT_TXT_HEADER_PATTERNS[1].match(s):
                header_hits += 1
                continue
            if re.match(r"^[^\s:：]{1,16}[:：]\s*\S+", s):
                colon_dialogue_hits += 1
        if header_hits >= 1 or sep_hits >= 1:
            return {
                "suggested_source": "wechat",
                "confidence": "high",
                "uncertain": False,
                "reason": "检测到微信桌面端聊天头/日期分隔线",
                "supported": True,
                "format": "txt",
            }
        if colon_dialogue_hits >= 3:
            return {
                "suggested_source": "documents",
                "confidence": "low",
                "uncertain": True,
                "reason": "包含多行冒号对话形式但无时间戳，请确认归属普通文档或聊天记录",
                "supported": True,
                "format": "txt",
            }
        return {
            "suggested_source": "documents",
            "confidence": "high",
            "uncertain": False,
            "reason": "纯文本文档/日记，无聊天记录头特征",
            "supported": True,
            "format": "txt",
        }

    if suffix == ".json":
        try:
            obj = json.loads(_decode_text_bytes(raw))
        except json.JSONDecodeError:
            return {
                "suggested_source": "documents",
                "confidence": "low",
                "uncertain": True,
                "reason": "JSON 解析失败",
                "supported": True,
                "format": "json",
            }
        items: list[Any] = []
        if isinstance(obj, list):
            items = obj
        elif isinstance(obj, dict):
            for key in ("messages", "records", "data", "list", "chats"):
                if isinstance(obj.get(key), list):
                    items = obj[key]
                    break
            if not items:
                items = [obj]
        wechat_keys = {"StrContent", "StrTime", "CreateTime", "MsgSvrID", "NickName", "talker"}
        chat_keys = {"sender", "from", "nickname", "room", "chat_name"}
        content_keys = {"content", "text", "msg", "message", "StrContent"}
        for it in items[:20]:
            if not isinstance(it, dict):
                continue
            keys = set(it.keys())
            if keys & wechat_keys:
                return {
                    "suggested_source": "wechat",
                    "confidence": "high",
                    "uncertain": False,
                    "reason": "检测到微信导出 JSON 专用字段",
                    "supported": True,
                    "format": "json",
                }
            if (keys & chat_keys) and (keys & content_keys):
                return {
                    "suggested_source": "wechat",
                    "confidence": "high",
                    "uncertain": False,
                    "reason": "检测到包含发送人与消息正文的聊天 JSON",
                    "supported": True,
                    "format": "json",
                }
        return {
            "suggested_source": "documents",
            "confidence": "medium",
            "uncertain": True,
            "reason": "通用 JSON 结构，未见明确聊天字段，可按需改选",
            "supported": True,
            "format": "json",
        }

    if suffix == ".csv":
        import csv

        text_sample = _decode_text_bytes(raw[:16384])
        reader = csv.reader(io.StringIO(text_sample))
        header = next(reader, None) or []
        lower_cols = {c.strip().lower() for c in header if c is not None}
        has_sender = bool(lower_cols & {"sender", "nickname", "talker", "from", "发送人", "昵称", "发送者"})
        has_content = bool(lower_cols & {"content", "strcontent", "text", "msg", "内容", "消息内容"})
        has_wx_specific = bool(lower_cols & {"strcontent", "strtime", "createtime", "talker", "msgsvrid"})
        if has_wx_specific or (has_sender and has_content):
            return {
                "suggested_source": "wechat",
                "confidence": "high",
                "uncertain": False,
                "reason": "检测到聊天导出 CSV 表头（发送人+内容）",
                "supported": True,
                "format": "csv",
            }
        if has_content and not has_sender:
            return {
                "suggested_source": "documents",
                "confidence": "low",
                "uncertain": True,
                "reason": "CSV 含内容列但无发送人列，请确认归属",
                "supported": True,
                "format": "csv",
            }
        return {
            "suggested_source": "documents",
            "confidence": "high",
            "uncertain": False,
            "reason": "普通数据表格 CSV",
            "supported": True,
            "format": "csv",
        }

    # .html / .htm
    text_sample = _decode_text_bytes(raw[:16384]).lower()
    if any(tok in text_sample for tok in ("wechat", "chat-msg", "msg-item", "wxid_", "聊天记录")):
        return {
            "suggested_source": "wechat",
            "confidence": "medium",
            "uncertain": True,
            "reason": "HTML 包含疑似聊天导出标记，可按需改选",
            "supported": True,
            "format": "html",
        }
    return {
        "suggested_source": "documents",
        "confidence": "medium",
        "uncertain": True,
        "reason": "HTML 网页文档，可按需改选",
        "supported": True,
        "format": "html",
    }


def _apply_redaction(text: str, *, local_original: bool) -> str:
    cleaned = str(text or "").strip()
    if not cleaned:
        return ""
    return cleaned if local_original else redact_sensitive_text(cleaned)


def _source_meta(source_norm: str, raw_room_or_title: str, *, local_original: bool) -> tuple[str, str, str, str]:
    """返回 (role, project, session_id, title)，展示字段按 local_original 决定是否脱敏。"""
    display_name = _apply_redaction(raw_room_or_title, local_original=local_original) or (
        "wechat_export" if source_norm == "wechat" else "document"
    )
    if source_norm == "wechat":
        return "wechat", f"微信/{display_name}", f"wechat:{display_name}", display_name
    if source_norm == "documents":
        return "document", f"文档/{display_name}", f"documents:{display_name}", display_name
    return source_norm, f"{source_norm}/{display_name}", f"{source_norm}:{display_name}", display_name


def _parse_export_json(
    path: Path,
    raw: bytes,
    source_norm: str,
    *,
    local_original: bool,
    timezone_name: str,
    classification: dict[str, Any],
) -> ParseResult:
    try:
        obj = json.loads(_decode_text_bytes(raw))
    except json.JSONDecodeError as exc:
        return ParseResult(
            records=[],
            offset=len(raw),
            line_number=0,
            invalid_lines=1,
            error_code="corrupt_file",
            error_message=f"JSON 解析失败: {exc.msg}",
            detected_source=classification["suggested_source"],
            classification_confidence=classification["confidence"],
        )

    items: list[Any] = []
    if isinstance(obj, list):
        items = obj
    elif isinstance(obj, dict):
        for key in ("messages", "records", "data", "list", "chats"):
            if isinstance(obj.get(key), list):
                items = obj[key]
                break
        if not items and any(k in obj for k in ("content", "StrContent", "text", "msg", "message")):
            items = [obj]

    source_file = os.fspath(path)
    path_key = _path_identity_key(path)
    file_sha = compute_sha256(raw)
    fallback_ts = _file_mtime_iso(path)
    session_stem = path.stem.strip() or ("wechat_export" if source_norm == "wechat" else "document")

    records: list[ParsedRecord] = []
    seen_ids: dict[str, int] = {}
    skipped_items = 0
    invalid_lines = 0

    for idx, item in enumerate(items, start=1):
        if not isinstance(item, dict):
            invalid_lines += 1
            continue
        raw_content_val = (
            item.get("content")
            if item.get("content") is not None
            else (
                item.get("StrContent")
                if item.get("StrContent") is not None
                else (
                    item.get("text")
                    if item.get("text") is not None
                    else (item.get("msg") if item.get("msg") is not None else item.get("message"))
                )
            )
        )
        raw_content = str(raw_content_val if raw_content_val is not None else "").strip()
        if not raw_content:
            skipped_items += 1
            continue
        if source_norm == "wechat" and _is_wechat_noise_message(raw_content):
            skipped_items += 1
            continue

        raw_sender = str(
            item.get("sender")
            or item.get("NickName")
            or item.get("nickname")
            or item.get("talker")
            or item.get("from")
            or item.get("Sender")
            or ""
        ).strip()
        raw_ts_val = (
            item.get("timestamp")
            or item.get("StrTime")
            or item.get("CreateTime")
            or item.get("time")
            or item.get("create_time")
        )
        ts = _normalize_timestamp(raw_ts_val, fallback_ts, timezone_name=timezone_name)
        raw_room = str(item.get("room") or item.get("chat_name") or session_stem).strip() or session_stem

        explicit_id_val = (
            item.get("id")
            if item.get("id") is not None
            else (
                item.get("MsgSvrID")
                if item.get("MsgSvrID") is not None
                else (
                    item.get("msg_id")
                    if item.get("msg_id") is not None
                    else (item.get("localId") if item.get("localId") is not None else item.get("message_id"))
                )
            )
        )
        if explicit_id_val is not None and str(explicit_id_val).strip():
            base_id = f"{source_norm}:{path_key}:json:id:{_safe_explicit_id(str(explicit_id_val))}"
        else:
            digest = _short_digest(raw_room, raw_sender, str(raw_ts_val or ""), raw_content, length=12)
            base_id = f"{source_norm}:{path_key}:json:msg:{digest}"
        event_id = _dedup_event_id(base_id, seen_ids)

        body_display = _apply_redaction(raw_content, local_original=local_original)
        sender_display = _apply_redaction(raw_sender, local_original=local_original)
        full_text = f"[{sender_display}] {body_display}" if sender_display else body_display
        role, project, session_id, title = _source_meta(source_norm, raw_room, local_original=local_original)

        records.append(
            ParsedRecord(
                source=source_norm,
                event_id=event_id,
                text=full_text,
                source_file=source_file,
                byte_start=0,
                byte_end=len(raw),
                raw_sha256=file_sha,
                line_start=idx,
                line_end=idx,
                project=project,
                timestamp=ts,
                session_id=session_id,
                role=role,
                plugin=source_norm,
                title=title,
            )
        )

    return ParseResult(
        records=records,
        offset=len(raw),
        line_number=len(items),
        invalid_lines=invalid_lines,
        detected_source=classification["suggested_source"],
        classification_confidence=classification["confidence"],
        total_items=len(items),
        skipped_items=skipped_items,
    )


def _parse_export_csv(
    path: Path,
    raw: bytes,
    source_norm: str,
    *,
    local_original: bool,
    timezone_name: str,
    classification: dict[str, Any],
) -> ParseResult:
    import csv

    text_all = _decode_text_bytes(raw)
    try:
        reader = csv.DictReader(io.StringIO(text_all))
        fieldnames = reader.fieldnames
    except csv.Error as exc:
        return ParseResult(
            records=[],
            offset=len(raw),
            line_number=0,
            invalid_lines=1,
            error_code="corrupt_file",
            error_message=f"CSV 解析失败: {exc}",
            detected_source=classification["suggested_source"],
            classification_confidence=classification["confidence"],
        )

    if not fieldnames:
        return ParseResult(
            records=[],
            offset=len(raw),
            line_number=0,
            invalid_lines=1,
            error_code="corrupt_file",
            error_message="CSV 缺少表头",
            detected_source=classification["suggested_source"],
            classification_confidence=classification["confidence"],
        )

    source_file = os.fspath(path)
    path_key = _path_identity_key(path)
    file_sha = compute_sha256(raw)
    fallback_ts = _file_mtime_iso(path)
    session_stem = path.stem.strip() or ("wechat_export" if source_norm == "wechat" else "document")

    def _pick(row: dict[str, Any], keys: tuple[str, ...]) -> str:
        lower_map = {str(k).strip().lower(): (v or "") for k, v in row.items() if k is not None}
        for k in keys:
            val = lower_map.get(k.lower())
            if val is not None and str(val).strip():
                return str(val).strip()
        return ""

    records: list[ParsedRecord] = []
    seen_ids: dict[str, int] = {}
    row_no = 1
    total_items = 0
    skipped_items = 0

    for row in reader:
        row_no += 1
        total_items += 1
        raw_content = _pick(row, ("content", "strcontent", "text", "msg", "内容", "消息内容"))
        raw_sender = _pick(row, ("sender", "nickname", "talker", "from", "发送人", "昵称", "发送者"))
        raw_ts = _pick(row, ("timestamp", "strtime", "createtime", "time", "时间", "发送时间"))
        raw_room = _pick(row, ("room", "chat_name", "群名", "会话", "会话名")) or session_stem
        raw_explicit_id = _pick(row, ("id", "msgsvrid", "msg_id", "localid", "message_id"))

        if not raw_content and source_norm == "documents":
            # 普通表格 CSV：按“列: 值”拼接整行非空单元格
            cells = [
                f"{str(k).strip()}: {str(v).strip()}"
                for k, v in row.items()
                if k is not None and v is not None and str(v).strip()
            ]
            raw_content = " | ".join(cells)

        if not raw_content:
            skipped_items += 1
            continue
        if source_norm == "wechat" and _is_wechat_noise_message(raw_content):
            skipped_items += 1
            continue

        ts = _normalize_timestamp(raw_ts, fallback_ts, timezone_name=timezone_name)
        if raw_explicit_id:
            base_id = f"{source_norm}:{path_key}:csv:id:{_safe_explicit_id(raw_explicit_id)}"
        else:
            digest = _short_digest(raw_room, raw_sender, raw_ts, raw_content, length=8)
            base_id = f"{source_norm}:{path_key}:csv:r{row_no}:{digest}"
        event_id = _dedup_event_id(base_id, seen_ids)

        body_display = _apply_redaction(raw_content, local_original=local_original)
        sender_display = _apply_redaction(raw_sender, local_original=local_original)
        full_text = f"[{sender_display}] {body_display}" if sender_display else body_display
        role, project, session_id, title = _source_meta(source_norm, raw_room, local_original=local_original)

        records.append(
            ParsedRecord(
                source=source_norm,
                event_id=event_id,
                text=full_text,
                source_file=source_file,
                byte_start=0,
                byte_end=len(raw),
                raw_sha256=file_sha,
                line_start=row_no,
                line_end=row_no,
                project=project,
                timestamp=ts,
                session_id=session_id,
                role=role,
                plugin=source_norm,
                title=title,
            )
        )

    return ParseResult(
        records=records,
        offset=len(raw),
        line_number=row_no,
        detected_source=classification["suggested_source"],
        classification_confidence=classification["confidence"],
        total_items=total_items,
        skipped_items=skipped_items,
    )


def _parse_export_txt(
    path: Path,
    raw: bytes,
    source_norm: str,
    *,
    local_original: bool,
    timezone_name: str,
    classification: dict[str, Any],
) -> ParseResult:
    source_file = os.fspath(path)
    path_key = _path_identity_key(path)
    file_sha = compute_sha256(raw)
    fallback_ts = _file_mtime_iso(path)
    session_stem = path.stem.strip() or ("wechat_export" if source_norm == "wechat" else "document")
    role, project, session_id, title = _source_meta(source_norm, session_stem, local_original=local_original)

    text_all = _decode_text_bytes(raw)
    lines = text_all.splitlines()
    records: list[ParsedRecord] = []
    seen_ids: dict[str, int] = {}
    total_items = 0
    skipped_items = 0

    if source_norm == "documents":
        # 普通文本文档按空行切分段落（保留精确起止行号）
        para_lines: list[str] = []
        para_start = 1
        para_end = 1

        def _flush_doc_para() -> None:
            nonlocal para_lines, total_items, skipped_items
            if not para_lines:
                return
            raw_body = "\n".join(para_lines).strip()
            para_lines = []
            if not raw_body:
                return
            total_items += 1
            digest = _short_digest(raw_body, length=8)
            event_id = _dedup_event_id(f"{source_norm}:{path_key}:txt:L{para_start}:{digest}", seen_ids)
            records.append(
                ParsedRecord(
                    source=source_norm,
                    event_id=event_id,
                    text=_apply_redaction(raw_body, local_original=local_original),
                    source_file=source_file,
                    byte_start=0,
                    byte_end=len(raw),
                    raw_sha256=file_sha,
                    line_start=para_start,
                    line_end=para_end,
                    project=project,
                    timestamp=fallback_ts,
                    session_id=session_id,
                    role=role,
                    plugin=source_norm,
                    title=title,
                )
            )

        for line_no, line in enumerate(lines, start=1):
            stripped = line.strip()
            if stripped:
                if not para_lines:
                    para_start = line_no
                para_lines.append(stripped)
                para_end = line_no
            else:
                _flush_doc_para()
        _flush_doc_para()

        return ParseResult(
            records=records,
            offset=len(raw),
            line_number=len(lines),
            detected_source=classification["suggested_source"],
            classification_confidence=classification["confidence"],
            total_items=total_items,
            skipped_items=skipped_items,
        )

    # 微信桌面端复制 TXT 格式
    cur_sender = ""
    cur_raw_ts = ""
    cur_ts = fallback_ts
    cur_lines: list[str] = []
    cur_line_start = 1
    cur_line_end = 1
    has_header = False

    def _flush_wx() -> None:
        nonlocal cur_lines, has_header, total_items, skipped_items
        raw_body = "\n".join(cur_lines).strip()
        cur_lines = []
        if not raw_body:
            has_header = False
            return
        total_items += 1
        if _is_wechat_noise_message(raw_body):
            skipped_items += 1
            has_header = False
            return
        digest = _short_digest(cur_sender, cur_raw_ts, raw_body, length=8)
        event_id = _dedup_event_id(f"{source_norm}:{path_key}:txt:L{cur_line_start}:{digest}", seen_ids)
        body_display = _apply_redaction(raw_body, local_original=local_original)
        sender_display = _apply_redaction(cur_sender, local_original=local_original)
        full_text = f"[{sender_display}] {body_display}" if sender_display else body_display
        records.append(
            ParsedRecord(
                source=source_norm,
                event_id=event_id,
                text=full_text,
                source_file=source_file,
                byte_start=0,
                byte_end=len(raw),
                raw_sha256=file_sha,
                line_start=cur_line_start,
                line_end=cur_line_end,
                project=project,
                timestamp=cur_ts,
                session_id=session_id,
                role=role,
                plugin=source_norm,
                title=title,
            )
        )
        has_header = False

    for line_no, raw_line in enumerate(lines, start=1):
        decoded = raw_line.strip()
        if decoded.startswith("————") and decoded.endswith("————"):
            _flush_wx()
            continue

        m1 = _WECHAT_TXT_HEADER_PATTERNS[0].match(decoded)
        if m1:
            _flush_wx()
            cur_sender = m1.group(1).strip()
            cur_raw_ts = m1.group(2).strip()
            cur_ts = _normalize_timestamp(cur_raw_ts, fallback_ts, timezone_name=timezone_name)
            cur_line_start = line_no
            cur_line_end = line_no
            has_header = True
            continue

        m2 = _WECHAT_TXT_HEADER_PATTERNS[1].match(decoded)
        if m2:
            _flush_wx()
            cur_raw_ts = m2.group(1).strip()
            cur_ts = _normalize_timestamp(cur_raw_ts, fallback_ts, timezone_name=timezone_name)
            cur_sender = m2.group(2).strip()
            cur_line_start = line_no
            cur_line_end = line_no
            has_header = True
            continue

        if decoded:
            if not cur_lines and not has_header:
                cur_line_start = line_no
            cur_lines.append(decoded)
            cur_line_end = line_no
        elif cur_lines:
            _flush_wx()

    _flush_wx()
    return ParseResult(
        records=records,
        offset=len(raw),
        line_number=len(lines),
        detected_source=classification["suggested_source"],
        classification_confidence=classification["confidence"],
        total_items=total_items,
        skipped_items=skipped_items,
    )


def _parse_export_markdown(
    path: Path,
    raw: bytes,
    source_norm: str,
    *,
    local_original: bool,
    timezone_name: str,
    classification: dict[str, Any],
) -> ParseResult:
    source_file = os.fspath(path)
    path_key = _path_identity_key(path)
    file_sha = compute_sha256(raw)
    fallback_ts = _file_mtime_iso(path)
    session_stem = path.stem.strip() or "document"

    text_all = _decode_text_bytes(raw)
    lines = text_all.splitlines()
    if not lines:
        return ParseResult(
            records=[],
            offset=len(raw),
            line_number=0,
            detected_source=classification["suggested_source"],
            classification_confidence=classification["confidence"],
        )

    frontmatter: dict[str, str] = {}
    body_start_idx = 0
    if lines[0].strip() == "---":
        for idx in range(1, len(lines)):
            if lines[idx].strip() == "---":
                for fm_idx in range(1, idx):
                    fm_line = lines[fm_idx].strip()
                    if ":" in fm_line:
                        k, v = fm_line.split(":", 1)
                        k = k.strip().lower()
                        v = v.strip().strip('"').strip("'")
                        if k and v:
                            frontmatter[k] = v
                body_start_idx = idx + 1
                break

    base_ts = _normalize_timestamp(
        frontmatter.get("timestamp") or frontmatter.get("date"),
        fallback_ts,
        timezone_name=timezone_name,
    )
    fm_project = frontmatter.get("project")
    fm_cwd = frontmatter.get("cwd")

    sections: list[tuple[str | None, list[tuple[int, str]]]] = []
    cur_heading: str | None = None
    cur_lines: list[tuple[int, str]] = []
    for idx in range(body_start_idx, len(lines)):
        line_no = idx + 1
        line_str = lines[idx]
        m = _MD_HEADING_RE.match(line_str.strip())
        if m:
            if cur_lines:
                sections.append((cur_heading, cur_lines))
            cur_heading = m.group(2).strip()
            cur_lines = [(line_no, line_str)]
        else:
            cur_lines.append((line_no, line_str))
    if cur_lines:
        sections.append((cur_heading, cur_lines))

    records: list[ParsedRecord] = []
    seen_ids: dict[str, int] = {}
    sec_idx = 0
    for heading, sec_lines in sections:
        non_empty = [i for i, (_, s) in enumerate(sec_lines) if s.strip()]
        if not non_empty:
            continue
        trimmed = sec_lines[non_empty[0] : non_empty[-1] + 1]
        line_start = trimmed[0][0]
        line_end = trimmed[-1][0]
        raw_text = "\n".join(s for _, s in trimmed).strip()
        if not raw_text:
            continue
        sec_idx += 1
        digest = _short_digest(heading or "", raw_text, length=8)
        event_id = _dedup_event_id(
            f"{source_norm}:{path_key}:md:s{sec_idx}:L{line_start}:{digest}",
            seen_ids,
        )
        role, default_project, session_id, default_title = _source_meta(
            source_norm,
            heading or session_stem,
            local_original=local_original,
        )
        project = _apply_redaction(fm_project, local_original=local_original) if fm_project else default_project
        records.append(
            ParsedRecord(
                source=source_norm,
                event_id=event_id,
                text=_apply_redaction(raw_text, local_original=local_original),
                source_file=source_file,
                byte_start=0,
                byte_end=len(raw),
                raw_sha256=file_sha,
                line_start=line_start,
                line_end=line_end,
                project=project,
                timestamp=base_ts,
                session_id=session_id,
                role=role,
                plugin=source_norm,
                cwd=fm_cwd,
                title=default_title,
            )
        )

    return ParseResult(
        records=records,
        offset=len(raw),
        line_number=len(lines),
        detected_source=classification["suggested_source"],
        classification_confidence=classification["confidence"],
        total_items=len(records),
        skipped_items=0,
    )


def _parse_export_html(
    path: Path,
    raw: bytes,
    source_norm: str,
    *,
    local_original: bool,
    timezone_name: str,
    classification: dict[str, Any],
) -> ParseResult:
    from html.parser import HTMLParser

    class _TextExtractor(HTMLParser):
        def __init__(self) -> None:
            super().__init__(convert_charrefs=True)
            self.blocks: list[str] = []
            self._buf: list[str] = []
            self._skip = False

        def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
            t = tag.lower()
            if t in ("script", "style"):
                self._skip = True
            elif t in ("p", "div", "li", "tr", "br", "h1", "h2", "h3", "h4", "h5", "h6", "section", "article"):
                self._flush()

        def handle_endtag(self, tag: str) -> None:
            t = tag.lower()
            if t in ("script", "style"):
                self._skip = False
            elif t in ("p", "div", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "section", "article"):
                self._flush()

        def handle_data(self, data: str) -> None:
            if not self._skip:
                s = data.strip()
                if s:
                    self._buf.append(s)

        def _flush(self) -> None:
            if self._buf:
                joined = " ".join(self._buf).strip()
                if joined:
                    self.blocks.append(joined)
                self._buf = []

    parser = _TextExtractor()
    parser.feed(_decode_text_bytes(raw))
    parser._flush()

    source_file = os.fspath(path)
    path_key = _path_identity_key(path)
    file_sha = compute_sha256(raw)
    fallback_ts = _file_mtime_iso(path)
    session_stem = path.stem.strip() or ("wechat_export" if source_norm == "wechat" else "document")
    role, project, session_id, title = _source_meta(source_norm, session_stem, local_original=local_original)

    records: list[ParsedRecord] = []
    seen_ids: dict[str, int] = {}
    skipped_items = 0

    for idx, block in enumerate(parser.blocks, start=1):
        raw_block = block.strip()
        if not raw_block:
            skipped_items += 1
            continue
        if source_norm == "wechat" and _is_wechat_noise_message(raw_block):
            skipped_items += 1
            continue
        digest = _short_digest(raw_block, length=8)
        event_id = _dedup_event_id(f"{source_norm}:{path_key}:html:b{idx}:{digest}", seen_ids)
        records.append(
            ParsedRecord(
                source=source_norm,
                event_id=event_id,
                text=_apply_redaction(raw_block, local_original=local_original),
                source_file=source_file,
                byte_start=0,
                byte_end=len(raw),
                raw_sha256=file_sha,
                line_start=idx,
                line_end=idx,
                project=project,
                timestamp=fallback_ts,
                session_id=session_id,
                role=role,
                plugin=source_norm,
                title=title,
            )
        )

    return ParseResult(
        records=records,
        offset=len(raw),
        line_number=len(parser.blocks),
        detected_source=classification["suggested_source"],
        classification_confidence=classification["confidence"],
        total_items=len(parser.blocks),
        skipped_items=skipped_items,
    )


def _emit_located_items(
    path: Path,
    raw: bytes,
    source_norm: str,
    fmt_tag: str,
    located_items: list[tuple[str, int, str, str | None]],
    *,
    local_original: bool,
    classification: dict[str, Any],
) -> ParseResult:
    """将 (locator, line_no, raw_text, item_title_opt) 列表统一转为标准 ParsedRecord。"""
    source_file = os.fspath(path)
    path_key = _path_identity_key(path)
    file_sha = compute_sha256(raw)
    fallback_ts = _file_mtime_iso(path)
    session_stem = path.stem.strip() or ("wechat_export" if source_norm == "wechat" else "document")
    role, project, session_id, default_title = _source_meta(
        source_norm, session_stem, local_original=local_original
    )

    records: list[ParsedRecord] = []
    seen_ids: dict[str, int] = {}
    skipped_items = 0

    for locator, line_no, raw_text, item_title in located_items:
        cleaned_raw = str(raw_text or "").strip()
        if not cleaned_raw:
            skipped_items += 1
            continue
        if source_norm == "wechat" and _is_wechat_noise_message(cleaned_raw):
            skipped_items += 1
            continue
        digest = _short_digest(locator, cleaned_raw, length=8)
        event_id = _dedup_event_id(f"{source_norm}:{path_key}:{fmt_tag}:{locator}:{digest}", seen_ids)
        title_display = (
            _apply_redaction(item_title, local_original=local_original) if item_title else default_title
        )
        records.append(
            ParsedRecord(
                source=source_norm,
                event_id=event_id,
                text=_apply_redaction(cleaned_raw, local_original=local_original),
                source_file=source_file,
                byte_start=0,
                byte_end=len(raw),
                raw_sha256=file_sha,
                line_start=line_no,
                line_end=line_no,
                project=project,
                timestamp=fallback_ts,
                session_id=session_id,
                role=role,
                plugin=source_norm,
                title=title_display,
            )
        )

    return ParseResult(
        records=records,
        offset=len(raw),
        line_number=len(located_items),
        detected_source=classification["suggested_source"],
        classification_confidence=classification["confidence"],
        total_items=len(located_items),
        skipped_items=skipped_items,
    )


def _xml_local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _parse_export_docx(
    path: Path,
    raw: bytes,
    source_norm: str,
    *,
    local_original: bool,
    classification: dict[str, Any],
) -> ParseResult:
    """纯 Python 标准库解析 Word (.docx) 段落与表格（严格基于传入 raw 字节）。"""
    import xml.etree.ElementTree as ET
    import zipfile

    located: list[tuple[str, int, str, str | None]] = []
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as zf:
            if "word/document.xml" not in zf.namelist():
                return ParseResult(
                    records=[],
                    offset=len(raw),
                    line_number=0,
                    invalid_lines=1,
                    error_code="corrupt_file",
                    error_message="DOCX 缺少 word/document.xml，文件可能损坏",
                    detected_source=classification["suggested_source"],
                    classification_confidence=classification["confidence"],
                )
            xml_data = zf.read("word/document.xml")
        root = ET.fromstring(xml_data)
    except (zipfile.BadZipFile, ET.ParseError, KeyError, OSError, ValueError) as exc:
        return ParseResult(
            records=[],
            offset=len(raw),
            line_number=0,
            invalid_lines=1,
            error_code="corrupt_file",
            error_message=f"DOCX 解析失败（文件损坏或格式无效）: {exc}",
            detected_source=classification["suggested_source"],
            classification_confidence=classification["confidence"],
        )

    body = next((el for el in root.iter() if _xml_local_name(el.tag) == "body"), root)
    para_idx = 0
    tbl_idx = 0
    seq_no = 0

    def _extract_p_text(p_el: ET.Element) -> str:
        parts: list[str] = []
        for node in p_el.iter():
            lname = _xml_local_name(node.tag)
            if lname == "t" and node.text:
                parts.append(node.text)
            elif lname == "tab":
                parts.append("\t")
            elif lname in ("br", "cr"):
                parts.append("\n")
        return "".join(parts).strip()

    for child in list(body):
        lname = _xml_local_name(child.tag)
        if lname == "p":
            txt = _extract_p_text(child)
            if txt:
                para_idx += 1
                seq_no += 1
                located.append((f"p{para_idx}", seq_no, txt, None))
        elif lname == "tbl":
            tbl_idx += 1
            row_idx = 0
            for tr in child:
                if _xml_local_name(tr.tag) != "tr":
                    continue
                row_idx += 1
                cell_texts: list[str] = []
                for tc in tr:
                    if _xml_local_name(tc.tag) != "tc":
                        continue
                    p_texts = [
                        _extract_p_text(p_el)
                        for p_el in tc.iter()
                        if _xml_local_name(p_el.tag) == "p"
                    ]
                    joined_cell = " ".join(t for t in p_texts if t).strip()
                    if joined_cell:
                        cell_texts.append(joined_cell)
                if cell_texts:
                    seq_no += 1
                    located.append((f"t{tbl_idx}:r{row_idx}", seq_no, " | ".join(cell_texts), None))

    return _emit_located_items(
        path,
        raw,
        source_norm,
        "docx",
        located,
        local_original=local_original,
        classification=classification,
    )


def _parse_export_xlsx(
    path: Path,
    raw: bytes,
    source_norm: str,
    *,
    local_original: bool,
    classification: dict[str, Any],
) -> ParseResult:
    """纯 Python 标准库解析 Excel (.xlsx)，兼容完整办公软件导出与最小 XML。"""
    import xml.etree.ElementTree as ET
    import zipfile

    located: list[tuple[str, int, str, str | None]] = []
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as zf:
            names = set(zf.namelist())
            shared: list[str] = []
            if "xl/sharedStrings.xml" in names:
                sroot = ET.fromstring(zf.read("xl/sharedStrings.xml"))
                for si in sroot:
                    if _xml_local_name(si.tag) == "si":
                        parts = [
                            t.text
                            for t in si.iter()
                            if _xml_local_name(t.tag) == "t" and t.text
                        ]
                        shared.append("".join(parts))

            # 优先读取 workbook.xml + _rels/workbook.xml.rels 获取真实工作表名与顺序
            sheets: list[tuple[str, str]] = []
            if "xl/workbook.xml" in names:
                rel_map: dict[str, str] = {}
                if "xl/_rels/workbook.xml.rels" in names:
                    rroot = ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
                    for rel in rroot.iter():
                        if _xml_local_name(rel.tag) == "Relationship":
                            rid = rel.attrib.get("Id", "")
                            target = rel.attrib.get("Target", "")
                            if rid and target:
                                norm_target = target.lstrip("/")
                                if not norm_target.startswith("xl/"):
                                    norm_target = f"xl/{norm_target}"
                                rel_map[rid] = norm_target
                wb_root = ET.fromstring(zf.read("xl/workbook.xml"))
                for sh in wb_root.iter():
                    if _xml_local_name(sh.tag) == "sheet":
                        sh_name = sh.attrib.get("name", "").strip()
                        rid = ""
                        for ak, av in sh.attrib.items():
                            if ak.endswith("}id"):
                                rid = av
                                break
                        if not rid:
                            rid = sh.attrib.get("id", "")
                        target_path = rel_map.get(rid, "")
                        if target_path in names:
                            sheets.append((sh_name or Path(target_path).stem, target_path))

            if not sheets:
                sheet_files = sorted(
                    n for n in names if n.startswith("xl/worksheets/sheet") and n.endswith(".xml")
                )
                sheets = [(Path(sf).stem, sf) for sf in sheet_files]

            if not sheets:
                return ParseResult(
                    records=[],
                    offset=len(raw),
                    line_number=0,
                    invalid_lines=1,
                    error_code="corrupt_file",
                    error_message="XLSX 缺少工作表 XML，文件可能损坏",
                    detected_source=classification["suggested_source"],
                    classification_confidence=classification["confidence"],
                )

            seq_no = 0
            for sheet_idx, (sheet_name, sf) in enumerate(sheets, start=1):
                root = ET.fromstring(zf.read(sf))
                row_fallback = 0
                for row in root.iter():
                    if _xml_local_name(row.tag) != "row":
                        continue
                    row_fallback += 1
                    row_attr = row.attrib.get("r", "")
                    row_no = int(row_attr) if row_attr.isdigit() else row_fallback
                    vals: list[str] = []
                    for cell in row:
                        if _xml_local_name(cell.tag) != "c":
                            continue
                        ctype = cell.attrib.get("t", "")
                        txt = ""
                        if ctype == "inlineStr":
                            txt = "".join(
                                t.text
                                for t in cell.iter()
                                if _xml_local_name(t.tag) == "t" and t.text
                            )
                        else:
                            v_el = next((ch for ch in cell if _xml_local_name(ch.tag) == "v"), None)
                            if v_el is not None and v_el.text is not None:
                                if ctype == "s":
                                    try:
                                        txt = shared[int(v_el.text)]
                                    except (ValueError, IndexError):
                                        txt = v_el.text
                                elif ctype == "b":
                                    txt = "TRUE" if v_el.text.strip() == "1" else "FALSE"
                                else:
                                    txt = v_el.text
                        txt = txt.strip()
                        if txt:
                            vals.append(txt)
                    if vals:
                        seq_no += 1
                        title_hint = f"{path.stem}/{sheet_name}" if sheet_name else None
                        located.append((f"s{sheet_idx}:r{row_no}", seq_no, " | ".join(vals), title_hint))
    except (zipfile.BadZipFile, ET.ParseError, KeyError, OSError, ValueError) as exc:
        return ParseResult(
            records=[],
            offset=len(raw),
            line_number=0,
            invalid_lines=1,
            error_code="corrupt_file",
            error_message=f"XLSX 解析失败（文件损坏或格式无效）: {exc}",
            detected_source=classification["suggested_source"],
            classification_confidence=classification["confidence"],
        )

    return _emit_located_items(
        path,
        raw,
        source_norm,
        "xlsx",
        located,
        local_original=local_original,
        classification=classification,
    )


def _parse_export_pptx(
    path: Path,
    raw: bytes,
    source_norm: str,
    *,
    local_original: bool,
    classification: dict[str, Any],
) -> ParseResult:
    """纯 Python 标准库解析 PowerPoint (.pptx)，支持幻灯片顺序、文本框与表格。"""
    import xml.etree.ElementTree as ET
    import zipfile

    located: list[tuple[str, int, str, str | None]] = []
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as zf:
            names = set(zf.namelist())
            slide_files: list[str] = []
            if "ppt/presentation.xml" in names and "ppt/_rels/presentation.xml.rels" in names:
                rel_map: dict[str, str] = {}
                rroot = ET.fromstring(zf.read("ppt/_rels/presentation.xml.rels"))
                for rel in rroot.iter():
                    if _xml_local_name(rel.tag) == "Relationship":
                        rid = rel.attrib.get("Id", "")
                        target = rel.attrib.get("Target", "")
                        if rid and target:
                            norm_target = target.lstrip("/")
                            if not norm_target.startswith("ppt/"):
                                norm_target = f"ppt/{norm_target}"
                            rel_map[rid] = norm_target
                proot = ET.fromstring(zf.read("ppt/presentation.xml"))
                for sld_id in proot.iter():
                    if _xml_local_name(sld_id.tag) == "sldId":
                        rid = ""
                        for ak, av in sld_id.attrib.items():
                            if ak.endswith("}id"):
                                rid = av
                                break
                        if not rid:
                            rid = sld_id.attrib.get("id", "")
                        target_path = rel_map.get(rid, "")
                        if target_path in names and target_path not in slide_files:
                            slide_files.append(target_path)

            if not slide_files:
                slide_files = sorted(
                    (n for n in names if n.startswith("ppt/slides/slide") and n.endswith(".xml")),
                    key=lambda x: int(re.sub(r"\D+", "", x) or "0"),
                )

            if not slide_files:
                return ParseResult(
                    records=[],
                    offset=len(raw),
                    line_number=0,
                    invalid_lines=1,
                    error_code="corrupt_file",
                    error_message="PPTX 缺少幻灯片 XML，文件可能损坏",
                    detected_source=classification["suggested_source"],
                    classification_confidence=classification["confidence"],
                )

            for idx, sf in enumerate(slide_files, start=1):
                root = ET.fromstring(zf.read(sf))
                chunks: list[str] = []
                for p_el in root.iter():
                    if _xml_local_name(p_el.tag) == "p":
                        runs = [
                            el.text
                            for el in p_el.iter()
                            if _xml_local_name(el.tag) == "t" and el.text
                        ]
                        line = "".join(runs).strip()
                        if line:
                            chunks.append(line)
                if not chunks:
                    chunks = [
                        el.text.strip()
                        for el in root.iter()
                        if _xml_local_name(el.tag) == "t" and el.text and el.text.strip()
                    ]
                if chunks:
                    located.append((f"slide{idx}", idx, f"[第{idx}页] " + " ".join(chunks), None))
    except (zipfile.BadZipFile, ET.ParseError, KeyError, OSError, ValueError) as exc:
        return ParseResult(
            records=[],
            offset=len(raw),
            line_number=0,
            invalid_lines=1,
            error_code="corrupt_file",
            error_message=f"PPTX 解析失败（文件损坏或格式无效）: {exc}",
            detected_source=classification["suggested_source"],
            classification_confidence=classification["confidence"],
        )

    return _emit_located_items(
        path,
        raw,
        source_norm,
        "pptx",
        located,
        local_original=local_original,
        classification=classification,
    )


def _windows_document_text(raw: bytes, suffix: str) -> str:
    """Parse only the verified byte snapshot. Never launch Word or run document macros."""
    if suffix == ".pdf":
        from pypdf import PdfReader
        doc = PdfReader(io.BytesIO(raw))
        if doc.is_encrypted and not doc.decrypt(""):
            raise ValueError("PDF 需要密码")
        return "\n---PAGE---\n".join(page.extract_text() or "" for page in doc.pages)
    if suffix == ".rtf":
        from striprtf.striprtf import rtf_to_text
        return rtf_to_text(raw.decode("latin1"), errors="replace")
    # Legacy binary .doc only. Do not pick an arbitrary executable from PATH.
    for env in ("ProgramFiles", "ProgramFiles(x86)"):
        root = os.environ.get(env)
        if not root:
            continue
        exe = Path(root) / "LibreOffice/program/soffice.com"
        if exe.is_file():
            with tempfile.TemporaryDirectory() as folder:
                tmp = Path(folder)
                src = tmp / "input.doc"
                src.write_bytes(raw)
                subprocess.run([str(exe), "-env:UserInstallation=" + (tmp / "profile").as_uri(),
                                "--headless", "--convert-to", "txt:Text (encoded):UTF8",
                                "--outdir", folder, str(src)], capture_output=True, check=True,
                               timeout=25, creationflags=subprocess.CREATE_NO_WINDOW)
                return (tmp / "input.txt").read_text(encoding="utf-8-sig")
    raise ValueError("旧版 DOC 需要 LibreOffice，请另存为 DOCX 或 TXT")


def _parse_export_doc_or_rtf(
    path: Path,
    raw: bytes,
    source_norm: str,
    *,
    local_original: bool,
    classification: dict[str, Any],
) -> ParseResult:
    """使用 macOS 原生 /usr/bin/textutil 仅读取 raw 的私有临时副本，绝不触碰原路径。"""
    suffix = path.suffix.lower()
    if suffix == ".rtf" and not raw.lstrip()[:16].startswith(b"{\\rtf"):
        return ParseResult(
            records=[],
            offset=len(raw),
            line_number=0,
            invalid_lines=1,
            error_code="corrupt_file",
            error_message="RTF 文件头无效，文件可能损坏",
            detected_source=classification["suggested_source"],
            classification_confidence=classification["confidence"],
        )

    text = ""
    try:
        if os.name == "nt":
            try:
                text = _windows_document_text(raw, suffix)
            except Exception as error:
                raise OSError("文档转换失败，请检查文件格式、密码和转换工具") from error
        else:
            with tempfile.TemporaryDirectory(prefix="pdm_textutil_") as tmp_dir:
                tmp_copy = Path(tmp_dir) / f"input{suffix}"
                tmp_copy.write_bytes(raw)
                os.chmod(tmp_copy, 0o600)
                proc = subprocess.run(
                    ["/usr/bin/textutil", "-convert", "txt", "-stdout", os.fspath(tmp_copy)],
                    capture_output=True,
                    text=True,
                    timeout=15,
                )
                if proc.returncode != 0:
                    err_detail = (proc.stderr or "").strip() or f"exit={proc.returncode}"
                    return ParseResult(
                        records=[],
                        offset=len(raw),
                        line_number=0,
                        invalid_lines=1,
                        error_code="converter_error",
                        error_message=f"textutil 转换 {suffix} 失败: {err_detail}",
                        detected_source=classification["suggested_source"],
                        classification_confidence=classification["confidence"],
                    )
                text = proc.stdout or ""
    except (subprocess.TimeoutExpired, OSError) as exc:
        return ParseResult(
            records=[],
            offset=len(raw),
            line_number=0,
            invalid_lines=1,
            error_code="converter_error",
            error_message=f"textutil 调用异常: {exc}",
            detected_source=classification["suggested_source"],
            classification_confidence=classification["confidence"],
        )

    paras = [line.strip() for line in text.splitlines() if line.strip()]
    located = [(f"p{idx}", idx, para, None) for idx, para in enumerate(paras, start=1)]
    return _emit_located_items(
        path,
        raw,
        source_norm,
        suffix.lstrip("."),
        located,
        local_original=local_original,
        classification=classification,
    )


def _parse_export_pdf(
    path: Path,
    raw: bytes,
    source_norm: str,
    *,
    local_original: bool,
    classification: dict[str, Any],
) -> ParseResult:
    """使用 macOS 原生 PDFKit（osascript JXA）仅读取 raw 的私有临时副本提取各页正文。"""
    if b"%PDF-" not in raw[:1024]:
        return ParseResult(
            records=[],
            offset=len(raw),
            line_number=0,
            invalid_lines=1,
            error_code="corrupt_file",
            error_message="PDF 文件头无效（缺少 %PDF- 标识）",
            detected_source=classification["suggested_source"],
            classification_confidence=classification["confidence"],
        )

    jxa = (
        "ObjC.import('PDFKit'); ObjC.import('Foundation'); "
        "function run(argv) { "
        "var url = $.NSURL.fileURLWithPath(argv[0]); "
        "var doc = $.PDFDocument.alloc.initWithURL(url); "
        "if (!doc || doc.isNil()) return '__PDF_INVALID__'; "
        "var n = doc.pageCount; var out = []; "
        "for (var i = 0; i < n; i++) { "
        "  var s = ObjC.unwrap(doc.pageAtIndex(i).string) || ''; "
        "  out.push(s.trim()); "
        "} return out.join('\\n---PAGE---\\n'); }"
    )
    text = ""
    try:
        if os.name == "nt":
            try:
                text = _windows_document_text(raw, ".pdf")
            except Exception as error:
                raise OSError("文档转换失败，请检查文件格式、密码和转换工具") from error
        else:
            with tempfile.TemporaryDirectory(prefix="pdm_pdfkit_") as tmp_dir:
                tmp_copy = Path(tmp_dir) / "input.pdf"
                tmp_copy.write_bytes(raw)
                os.chmod(tmp_copy, 0o600)
                proc = subprocess.run(
                    ["/usr/bin/osascript", "-l", "JavaScript", "-e", jxa, os.fspath(tmp_copy)],
                    capture_output=True,
                    text=True,
                    timeout=20,
                )
                if proc.returncode != 0:
                    err_detail = (proc.stderr or "").strip() or f"exit={proc.returncode}"
                    return ParseResult(
                        records=[],
                        offset=len(raw),
                        line_number=0,
                        invalid_lines=1,
                        error_code="converter_error",
                        error_message=f"PDFKit 解析失败: {err_detail}",
                        detected_source=classification["suggested_source"],
                        classification_confidence=classification["confidence"],
                    )
                text = (proc.stdout or "").rstrip("\r\n")
    except (subprocess.TimeoutExpired, OSError) as exc:
        return ParseResult(
            records=[],
            offset=len(raw),
            line_number=0,
            invalid_lines=1,
            error_code="converter_error",
            error_message=f"PDFKit 调用异常: {exc}",
            detected_source=classification["suggested_source"],
            classification_confidence=classification["confidence"],
        )

    if text == "__PDF_INVALID__":
        return ParseResult(
            records=[],
            offset=len(raw),
            line_number=0,
            invalid_lines=1,
            error_code="corrupt_file",
            error_message="PDF 文件损坏或无法打开",
            detected_source=classification["suggested_source"],
            classification_confidence=classification["confidence"],
        )

    pages = text.split("\n---PAGE---\n") if text else []
    located = [
        (f"p{page_no}", page_no, page_txt.strip(), None)
        for page_no, page_txt in enumerate(pages, start=1)
        if page_txt.strip()
    ]
    return _emit_located_items(
        path,
        raw,
        source_norm,
        "pdf",
        located,
        local_original=local_original,
        classification=classification,
    )


def _parse_export_jsonl(
    path: Path,
    raw: bytes,
    source_norm: str,
    *,
    local_original: bool,
    timezone_name: str,
    classification: dict[str, Any],
) -> ParseResult:
    """严格按传入 raw 字节解析 JSONL（Codex / Antigravity），输出整文件摘要与路径稳定 ID。"""
    source_file = os.fspath(path)
    path_key = _path_identity_key(path)
    file_sha = compute_sha256(raw)
    fallback_ts = _file_mtime_iso(path)

    records: list[ParsedRecord] = []
    seen_ids: dict[str, int] = {}
    invalid_lines = 0
    skipped_items = 0
    session_id: str | None = None
    session_project: str | None = None
    session_ts: str | None = None
    session_cwd: str | None = None

    raw_lines = raw.splitlines()
    for line_no, raw_line in enumerate(raw_lines, start=1):
        if not raw_line.strip():
            continue
        try:
            payload = json.loads(raw_line.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            invalid_lines += 1
            continue
        if not isinstance(payload, dict):
            invalid_lines += 1
            continue

        rec_type = payload.get("type")
        if rec_type == "session_meta":
            meta = payload.get("payload")
            if isinstance(meta, dict):
                if isinstance(meta.get("id"), str) and meta["id"].strip():
                    session_id = meta["id"].strip()
                if isinstance(meta.get("cwd"), str) and meta["cwd"].strip():
                    session_cwd = meta["cwd"].strip()
                proj = (
                    meta.get("project")
                    if isinstance(meta.get("project"), str) and meta["project"].strip()
                    else _project_from_cwd(session_cwd)
                )
                if proj:
                    session_project = proj
                ts = meta.get("timestamp") or payload.get("timestamp")
                if isinstance(ts, str) and ts.strip():
                    session_ts = _normalize_timestamp(ts, fallback_ts, timezone_name=timezone_name)
            continue

        raw_text = ""
        role: str | None = None
        raw_explicit_id: str | None = None
        rec_project = session_project
        rec_ts = session_ts
        rec_cwd = session_cwd
        rec_title: str | None = None

        if rec_type == "response_item":
            inner = payload.get("payload")
            if not isinstance(inner, dict):
                skipped_items += 1
                continue
            inner_type = str(inner.get("type", "")).lower()
            if inner_type and inner_type != "message":
                skipped_items += 1
                continue
            role_val = inner.get("role")
            role = str(role_val).strip() if isinstance(role_val, str) and role_val.strip() else None
            raw_text = _extract_content_text(inner.get("content"))
            rid = inner.get("id") or payload.get("id")
            if isinstance(rid, (str, int)) and str(rid).strip():
                raw_explicit_id = str(rid).strip()
            ts_val = payload.get("timestamp")
            if ts_val:
                rec_ts = _normalize_timestamp(ts_val, fallback_ts, timezone_name=timezone_name)
        elif rec_type == "event_msg":
            inner = payload.get("payload")
            if not isinstance(inner, dict):
                skipped_items += 1
                continue
            inner_type = str(inner.get("type", "")).lower()
            if inner_type in ("user_message", "agent_message", "message"):
                role = "user" if "user" in inner_type else "assistant"
                raw_text = _extract_content_text(
                    inner.get("message") or inner.get("text") or inner.get("content")
                )
            ts_val = payload.get("timestamp")
            if ts_val:
                rec_ts = _normalize_timestamp(ts_val, fallback_ts, timezone_name=timezone_name)
        else:
            raw_text = _extract_content_text(
                payload.get("text")
                if "text" in payload
                else (
                    payload.get("content")
                    if "content" in payload
                    else (payload.get("parts") if "parts" in payload else payload.get("message"))
                )
            )
            rid = payload.get("id")
            if isinstance(rid, (str, int)) and str(rid).strip():
                raw_explicit_id = str(rid).strip()
            role_val = payload.get("role")
            role = str(role_val).strip() if isinstance(role_val, str) and role_val.strip() else None
            if isinstance(payload.get("cwd"), str) and payload["cwd"].strip():
                rec_cwd = payload["cwd"].strip()
            if isinstance(payload.get("title"), str) and payload["title"].strip():
                rec_title = payload["title"].strip()
            proj_val = payload.get("project")
            if isinstance(proj_val, str) and proj_val.strip():
                rec_project = proj_val.strip()
            elif rec_cwd:
                rec_project = _project_from_cwd(rec_cwd) or rec_project
            ts_val = payload.get("timestamp") or payload.get("created_at") or payload.get("event_time")
            if ts_val:
                rec_ts = _normalize_timestamp(ts_val, fallback_ts, timezone_name=timezone_name)
            sid_val = payload.get("session_id") or payload.get("conversation_id")
            if isinstance(sid_val, str) and sid_val.strip():
                session_id = sid_val.strip()

        if not raw_text:
            skipped_items += 1
            continue

        if raw_explicit_id:
            base_id = f"{source_norm}:{path_key}:jsonl:id:{_safe_explicit_id(raw_explicit_id)}"
        else:
            digest = _short_digest(str(line_no), raw_text, length=8)
            base_id = f"{source_norm}:{path_key}:jsonl:L{line_no}:{digest}"
        event_id = _dedup_event_id(base_id, seen_ids)

        records.append(
            ParsedRecord(
                source=source_norm,
                event_id=event_id,
                text=_apply_redaction(raw_text, local_original=local_original),
                source_file=source_file,
                byte_start=0,
                byte_end=len(raw),
                raw_sha256=file_sha,
                line_start=line_no,
                line_end=line_no,
                project=_apply_redaction(rec_project, local_original=local_original) if rec_project else None,
                timestamp=rec_ts or fallback_ts,
                session_id=session_id,
                role=role,
                plugin=source_norm,
                cwd=rec_cwd,
                title=_apply_redaction(rec_title, local_original=local_original) if rec_title else None,
            )
        )

    return ParseResult(
        records=records,
        offset=len(raw),
        line_number=len(raw_lines),
        invalid_lines=invalid_lines,
        detected_source=classification["suggested_source"],
        classification_confidence=classification["confidence"],
        total_items=len(records) + skipped_items + invalid_lines,
        skipped_items=skipped_items,
    )


def parse_export(
    path: Path,
    raw: bytes,
    source: str,
    *,
    local_original: bool = False,
    timezone_name: str = "",
) -> ParseResult:
    """严格按传入的 raw 字节解析单文件并生成带路径稳定 ID 的单条记录。

    约定：
    - 绝不重新从磁盘读取 path；外部转换器（textutil / PDFKit）仅读取 raw 的私有临时副本。
    - 每条记录的 source_file 严格等于 str(path)，byte_start=0，byte_end=len(raw)，raw_sha256=整文件摘要。
    - event_id 包含来源、路径摘要与消息标识，local_original=False 与 local_original=True 产生完全相同的 ID。
    - 默认 local_original=False（全字段脱敏）；仅本机单条原文查看传入 local_original=True。
    """
    p = Path(path)
    source_norm = normalize_source_key(source) or "documents"
    classification = classify_export_source(p, raw)

    if not raw:
        return ParseResult(
            records=[],
            offset=0,
            line_number=0,
            error_code="empty_file",
            error_message="文件内容为空",
            detected_source=classification["suggested_source"],
            classification_confidence=classification["confidence"],
        )

    suffix = p.suffix.lower()
    if suffix == ".jsonl":
        return _parse_export_jsonl(
            p,
            raw,
            source_norm,
            local_original=local_original,
            timezone_name=timezone_name,
            classification=classification,
        )
    if suffix == ".docx":
        return _parse_export_docx(
            p, raw, source_norm, local_original=local_original, classification=classification
        )
    if suffix == ".xlsx":
        return _parse_export_xlsx(
            p, raw, source_norm, local_original=local_original, classification=classification
        )
    if suffix == ".pptx":
        return _parse_export_pptx(
            p, raw, source_norm, local_original=local_original, classification=classification
        )
    if suffix in (".doc", ".rtf"):
        return _parse_export_doc_or_rtf(
            p, raw, source_norm, local_original=local_original, classification=classification
        )
    if suffix == ".pdf":
        return _parse_export_pdf(
            p, raw, source_norm, local_original=local_original, classification=classification
        )
    if suffix == ".json":
        return _parse_export_json(
            p,
            raw,
            source_norm,
            local_original=local_original,
            timezone_name=timezone_name,
            classification=classification,
        )
    if suffix == ".csv":
        return _parse_export_csv(
            p,
            raw,
            source_norm,
            local_original=local_original,
            timezone_name=timezone_name,
            classification=classification,
        )
    if suffix in (".md", ".markdown"):
        return _parse_export_markdown(
            p,
            raw,
            source_norm,
            local_original=local_original,
            timezone_name=timezone_name,
            classification=classification,
        )
    if suffix in (".html", ".htm"):
        return _parse_export_html(
            p,
            raw,
            source_norm,
            local_original=local_original,
            timezone_name=timezone_name,
            classification=classification,
        )
    if suffix == ".txt":
        return _parse_export_txt(
            p,
            raw,
            source_norm,
            local_original=local_original,
            timezone_name=timezone_name,
            classification=classification,
        )

    return ParseResult(
        records=[],
        offset=len(raw),
        line_number=0,
        invalid_lines=1,
        error_code="unsupported_format",
        error_message=f"不支持的文件格式: {suffix or '(无扩展名)'}",
        detected_source=classification["suggested_source"],
        classification_confidence=classification["confidence"],
    )


class WeChatSourcePlugin(ReadOnlySourcePlugin):
    """M8/M8.1 微信导出聊天记录只读导入插件（绝不触碰微信加密数据库）。

    支持用户主动导出的聊天记录及常见附件格式（.json/.csv/.txt/.html/.htm/.md/.markdown/.docx/.doc/.pdf/.xlsx/.pptx/.rtf），
    默认严格脱敏，所有解析与外部转换均基于已读字节的隔离副本。
    """

    name = "wechat"
    display_name = "微信导出记录（只读）"
    supported_extensions = _SUPPORTED_EXPORT_EXTENSIONS
    supports_byte_resume = False

    def can_handle(self, file_path: Path) -> bool:
        suffix = file_path.suffix.lower()
        if suffix not in self.supported_extensions:
            return False
        lower_name = file_path.name.lower()
        if lower_name.startswith(".") or lower_name.endswith(".tmp"):
            return False
        if suffix == ".json" and lower_name in _PROJECT_CONFIG_JSON_NAMES:
            return False
        try:
            if file_path.is_symlink():
                return False
        except OSError:
            return False
        return True

    def can_handle_file(self, file_path: Path) -> bool:
        """兼容旧调用名。"""
        return self.can_handle(file_path)

    def extract_records(
        self,
        file_path: Path,
        start_offset: int = 0,
        start_line: int = 0,
    ) -> ParseResult:
        try:
            if file_path.is_symlink():
                return ParseResult(
                    records=[],
                    offset=start_offset,
                    line_number=start_line,
                    invalid_lines=1,
                    error_code="symlink_skipped",
                    error_message="默认跳过符号链接文件",
                )
            raw_bytes = file_path.read_bytes()
        except OSError as exc:
            return ParseResult(
                records=[],
                offset=start_offset,
                line_number=start_line,
                invalid_lines=1,
                error_code="read_error",
                error_message=f"无法读取文件: {exc}",
            )
        if not raw_bytes:
            return ParseResult(records=[], offset=0, line_number=0, error_code="empty_file", error_message="文件内容为空")
        return parse_export(file_path, raw_bytes, self.name, local_original=False)


class DocumentsSourcePlugin(ReadOnlySourcePlugin):
    """M8.1 普通文档独立只读导入插件（与微信聊天记录明确区分）。

    支持 11 种常见资料格式（.docx/.doc/.pdf/.xlsx/.pptx/.rtf/.md/.markdown/.txt/.csv/.html/.htm/.json），
    默认严格脱敏，保留段落/表格/页/幻灯片定位与路径稳定 ID。
    """

    name = "documents"
    display_name = "普通文档（只读）"
    supported_extensions = _SUPPORTED_EXPORT_EXTENSIONS
    supports_byte_resume = False

    def can_handle(self, file_path: Path) -> bool:
        suffix = file_path.suffix.lower()
        if suffix not in self.supported_extensions:
            return False
        lower_name = file_path.name.lower()
        if lower_name.startswith(".") or lower_name.endswith(".tmp"):
            return False
        if suffix == ".json" and lower_name in _PROJECT_CONFIG_JSON_NAMES:
            return False
        try:
            if file_path.is_symlink():
                return False
        except OSError:
            return False
        return True

    def extract_records(
        self,
        file_path: Path,
        start_offset: int = 0,
        start_line: int = 0,
    ) -> ParseResult:
        try:
            if file_path.is_symlink():
                return ParseResult(
                    records=[],
                    offset=start_offset,
                    line_number=start_line,
                    invalid_lines=1,
                    error_code="symlink_skipped",
                    error_message="默认跳过符号链接文件",
                )
            raw_bytes = file_path.read_bytes()
        except OSError as exc:
            return ParseResult(
                records=[],
                offset=start_offset,
                line_number=start_line,
                invalid_lines=1,
                error_code="read_error",
                error_message=f"无法读取文件: {exc}",
            )
        if not raw_bytes:
            return ParseResult(records=[], offset=0, line_number=0, error_code="empty_file", error_message="文件内容为空")
        return parse_export(file_path, raw_bytes, self.name, local_original=False)


def _find_zstd_binary() -> str | None:
    """定位 zstd 可执行文件（优先包内 Resources/bin/zstd，其次 Homebrew 与系统 PATH）。"""
    import shutil
    candidates: list[str] = []
    # 内置随包二进制（位于 .../Contents/Resources/backend -> ../bin/zstd）
    try:
        bundled = Path(__file__).resolve().parent.parent / "bin" / "zstd"
        candidates.append(str(bundled))
    except Exception:
        pass
    candidates.extend([
        "/opt/homebrew/bin/zstd",
        "/usr/local/bin/zstd",
        "/usr/bin/zstd",
    ])
    for c in candidates:
        if os.path.isfile(c) and os.access(c, os.X_OK):
            return c
    return shutil.which("zstd")


def _decompress_zstd_bytes(raw_bytes: bytes) -> bytes:
    """只读内存流式解压 zstd 数据（不修改任何源文件，不触碰锁文件）。"""
    if os.name == "nt":
        import zstandard
        with zstandard.ZstdDecompressor().stream_reader(io.BytesIO(raw_bytes)) as stream:
            data = stream.read(128 * 1024 * 1024 + 1)
            if len(data) > 128 * 1024 * 1024:
                raise RuntimeError("解压内容超过 128 MiB")
            return data
    zstd_bin = _find_zstd_binary()
    if not zstd_bin:
        raise RuntimeError("未找到 zstd 解压工具（请安装 zstd 或使用完整安装包）")
    proc = subprocess.run(
        [zstd_bin, "-dc", "--no-check"],
        input=raw_bytes,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=20,
        check=False,
    )
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", errors="replace").strip()[:160]
        raise RuntimeError(f"zstd 解压失败: {err or proc.returncode}")
    return proc.stdout


def _strip_dsh_system_reminders(text: str) -> str:
    """过滤 DSH 注入的 <system-reminder> 元数据块，只保留用户与助手的真实对话内容。"""
    cleaned = (text or "").strip()
    if not cleaned:
        return ""
    if cleaned.startswith("<system-reminder>") and cleaned.endswith("</system-reminder>"):
        return ""
    cleaned = re.sub(r"<system-reminder>.*?</system-reminder>", "", cleaned, flags=re.DOTALL).strip()
    return cleaned


class DshSourcePlugin(ReadOnlySourcePlugin):
    """M8.2 DSH（DeepSeek Harness 官方版/社区版/旧版 CLI）只读增量导入插件。

    严格只读访问（绝不打开 .lock、绝不写入 ~/.dsh），多版本隔离环境零冲突：
    - 支持 DSH v4 压缩会话文件（*.jsonl.zstd / *.zstd / *.zst）
    - 兼容旧版 CLI 与社区版的纯文本 .jsonl / .json / .md 会话导出
    """

    name = "dsh"
    display_name = "DSH（DeepSeek Harness）"
    supported_extensions = (".zstd", ".zst", ".jsonl", ".json", ".md")
    supports_byte_resume = False

    def can_handle(self, file_path: Path) -> bool:
        lower_name = file_path.name.lower()
        if lower_name.startswith(".") or lower_name.endswith(".lock") or lower_name.endswith(".tmp"):
            return False
        suffix = file_path.suffix.lower()
        if suffix not in self.supported_extensions:
            return False
        lower_path = str(file_path).lower()
        if "/cache/" in lower_path or "/attachments/" in lower_path:
            return False
        try:
            if file_path.is_symlink():
                return False
        except OSError:
            return False
        if suffix in (".zstd", ".zst"):
            return "session" in lower_name or ".jsonl" in lower_name or "dsh" in lower_path
        if "/.dsh/" in lower_path or "deepseek-harness" in lower_path or "dsh" in lower_name:
            return True
        if suffix == ".jsonl":
            return detect_jsonl_source_owner(file_path) == "dsh"
        return False

    def _parse_dsh_jsonl_lines(
        self,
        lines: list[bytes],
        *,
        abs_path: str,
        file_sha: str,
        file_size: int,
        is_compressed: bool,
        file_mtime_ts: str,
    ) -> ParseResult:
        records: list[ParsedRecord] = []
        session_id = Path(abs_path).parent.name or Path(abs_path).stem
        session_cwd: str | None = None
        session_project: str | None = None
        session_title: str | None = None
        base_ts = file_mtime_ts
        invalid_lines = 0
        offset = 0

        for idx, raw_line in enumerate(lines, start=1):
            line_len = len(raw_line)
            line_start_off = offset
            offset += line_len
            stripped = raw_line.strip()
            if not stripped:
                continue
            try:
                obj = json.loads(stripped.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                invalid_lines += 1
                continue
            if not isinstance(obj, dict):
                continue

            ev_type = str(obj.get("type") or "").strip()
            ev_time = obj.get("time") or obj.get("timestamp") or obj.get("createdAt")
            ts_str = str(ev_time).strip() if isinstance(ev_time, str) and ev_time.strip() else base_ts
            if isinstance(ev_time, (int, float)) and ev_time > 0:
                sec = float(ev_time) / 1000.0 if ev_time > 1e11 else float(ev_time)
                ts_str = datetime.fromtimestamp(sec, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

            if ev_type == "session":
                if isinstance(obj.get("id"), str) and obj["id"].strip():
                    session_id = obj["id"].strip()
                if isinstance(obj.get("cwd"), str) and obj["cwd"].strip():
                    session_cwd = obj["cwd"].strip()
                    session_project = _project_from_cwd(session_cwd)
                if ts_str:
                    base_ts = ts_str
                continue

            if ev_type == "session/title":
                data = obj.get("data")
                if isinstance(data, dict) and isinstance(data.get("title"), str) and data["title"].strip():
                    session_title = data["title"].strip()
                continue

            role: str | None = None
            text = ""
            if ev_type == "user/message":
                role = "user"
                data = obj.get("data")
                if isinstance(data, dict):
                    raw_t = _extract_content_text(data.get("content"))
                    text = _strip_dsh_system_reminders(raw_t)
            elif ev_type == "assistant/message":
                role = "assistant"
                data = obj.get("data")
                if isinstance(data, dict):
                    msg = data.get("message")
                    if isinstance(msg, dict):
                        text = _extract_content_text(msg.get("content"))
                    elif "content" in data:
                        text = _extract_content_text(data.get("content"))
            elif ev_type in ("user", "assistant") or obj.get("role") in ("user", "assistant"):
                # 兼容旧版 DSH CLI / 社区版通用 JSONL
                role = str(obj.get("role") or ev_type)
                text = _strip_dsh_system_reminders(
                    _extract_content_text(obj.get("content") or obj.get("text") or obj.get("message"))
                )
            else:
                continue

            if not text:
                continue

            seq = obj.get("seq")
            ev_id = f"{session_id[:20]}:seq{seq}" if seq is not None else f"{session_id[:20]}:L{idx}"
            if is_compressed:
                b_start, b_end, r_sha = 0, file_size, file_sha
            else:
                b_start, b_end, r_sha = line_start_off, line_start_off + line_len, compute_sha256(raw_line)

            records.append(
                ParsedRecord(
                    source=self.name,
                    event_id=ev_id,
                    text=text,
                    source_file=abs_path,
                    byte_start=b_start,
                    byte_end=b_end,
                    raw_sha256=r_sha,
                    line_start=idx,
                    line_end=idx,
                    project=session_project,
                    timestamp=ts_str,
                    session_id=session_id,
                    role=role,
                    plugin=self.name,
                    cwd=session_cwd,
                    title=session_title,
                )
            )

        return ParseResult(
            records=records,
            offset=file_size,
            line_number=len(lines),
            partial_line=False,
            invalid_lines=invalid_lines,
        )

    def extract_records(
        self,
        file_path: Path,
        start_offset: int = 0,
        start_line: int = 0,
    ) -> ParseResult:
        abs_path = os.path.abspath(str(file_path))
        file_mtime_ts = _file_mtime_iso(file_path)
        try:
            with _open_source(file_path) as f:
                raw_bytes = f.read()
        except OSError as exc:
            return ParseResult(records=[], offset=start_offset, line_number=start_line, error_code="read_error", error_message=str(exc))

        if not raw_bytes:
            return ParseResult(records=[], offset=0, line_number=0)

        file_sha = compute_sha256(raw_bytes)
        suffix = file_path.suffix.lower()
        if suffix in (".zstd", ".zst"):
            try:
                decompressed = _decompress_zstd_bytes(raw_bytes)
            except Exception as exc:
                return ParseResult(records=[], offset=0, line_number=0, error_code="zstd_error", error_message=str(exc))
            lines = decompressed.splitlines(keepends=True)
            return self._parse_dsh_jsonl_lines(
                lines,
                abs_path=abs_path,
                file_sha=file_sha,
                file_size=len(raw_bytes),
                is_compressed=True,
                file_mtime_ts=file_mtime_ts,
            )

        if suffix == ".jsonl":
            lines = raw_bytes.splitlines(keepends=True)
            return self._parse_dsh_jsonl_lines(
                lines,
                abs_path=abs_path,
                file_sha=file_sha,
                file_size=len(raw_bytes),
                is_compressed=False,
                file_mtime_ts=file_mtime_ts,
            )

        # .json / .md 通用回退（复用通用 AI 对话解析器）
        return _parse_generic_ai_export_bytes(
            file_path=file_path,
            raw_bytes=raw_bytes,
            source_name=self.name,
            file_mtime_ts=file_mtime_ts,
        )


class ClaudeCodeSourcePlugin(ReadOnlySourcePlugin):
    """M8.2 Claude Code 只读增量导入插件（支持 ~/.claude/projects/**/*.jsonl 与导出文件）。"""

    name = "claude_code"
    display_name = "Claude Code"
    supported_extensions = (".jsonl",)
    supports_byte_resume = True

    def can_handle(self, file_path: Path) -> bool:
        if file_path.suffix.lower() != ".jsonl":
            return False
        lower_name = file_path.name.lower()
        if lower_name.startswith(".") or lower_name in ("history.jsonl",):
            return False
        try:
            if file_path.is_symlink():
                return False
        except OSError:
            return False
        lower_path = str(file_path).lower()
        if "/.claude/" in lower_path or "claude" in lower_name:
            owner = detect_jsonl_source_owner(file_path)
            return owner in (None, "claude_code")
        return detect_jsonl_source_owner(file_path) == "claude_code"

    def extract_records(
        self,
        file_path: Path,
        start_offset: int = 0,
        start_line: int = 0,
    ) -> ParseResult:
        abs_path = os.path.abspath(str(file_path))
        file_mtime_ts = _file_mtime_iso(file_path)
        records: list[ParsedRecord] = []
        invalid_lines = 0
        partial_line = False
        offset = max(0, int(start_offset))
        line_no = max(0, int(start_line))
        stem = file_path.stem

        try:
            with _open_source(file_path) as f:
                f.seek(offset)
                while True:
                    byte_start = f.tell()
                    raw_line = f.readline()
                    if not raw_line:
                        break
                    if not raw_line.endswith(b"\n"):
                        # 兼容文件末尾无换行符的完整 JSON
                        try:
                            json.loads(raw_line.decode("utf-8"))
                        except Exception:
                            partial_line = True
                            break
                    byte_end = f.tell()
                    line_no += 1
                    offset = byte_end

                    stripped = raw_line.strip()
                    if not stripped:
                        continue
                    try:
                        obj = json.loads(stripped.decode("utf-8"))
                    except (UnicodeDecodeError, json.JSONDecodeError):
                        invalid_lines += 1
                        continue
                    if not isinstance(obj, dict):
                        continue

                    ev_type = str(obj.get("type") or "").strip().lower()
                    if ev_type not in ("user", "assistant"):
                        continue

                    msg = obj.get("message")
                    if isinstance(msg, dict):
                        text = _extract_content_text(msg.get("content"))
                        role = str(msg.get("role") or ev_type)
                    else:
                        text = _extract_content_text(obj.get("content") or obj.get("text"))
                        role = ev_type

                    if not text:
                        continue

                    cwd = obj.get("cwd") if isinstance(obj.get("cwd"), str) and obj.get("cwd").strip() else None
                    project = _project_from_cwd(cwd) if cwd and cwd != "/" else None
                    session_id = str(obj.get("sessionId") or stem).strip()
                    ts_val = obj.get("timestamp")
                    ts_str = str(ts_val).strip() if isinstance(ts_val, str) and ts_val.strip() else file_mtime_ts
                    uid = str(obj.get("uuid") or f"{stem}:L{line_no}").strip()

                    records.append(
                        ParsedRecord(
                            source=self.name,
                            event_id=uid,
                            text=text,
                            source_file=abs_path,
                            byte_start=byte_start,
                            byte_end=byte_end,
                            raw_sha256=compute_sha256(raw_line),
                            line_start=line_no,
                            line_end=line_no,
                            project=project,
                            timestamp=ts_str,
                            session_id=session_id,
                            role=role,
                            plugin=self.name,
                            cwd=cwd,
                            title=None,
                        )
                    )
        except OSError as exc:
            return ParseResult(records=[], offset=start_offset, line_number=start_line, error_code="read_error", error_message=str(exc))

        return ParseResult(
            records=records,
            offset=offset,
            line_number=line_no,
            partial_line=partial_line,
            invalid_lines=invalid_lines,
        )


def _parse_generic_ai_export_bytes(
    *,
    file_path: Path,
    raw_bytes: bytes,
    source_name: str,
    file_mtime_ts: str,
) -> ParseResult:
    """通用只读 AI 对话导出解析器（兼容 ChatGPT conversations.json / Kimi / 千问 / DeepSeek / 豆包 / Cursor / Markdown）。"""
    abs_path = os.path.abspath(str(file_path))
    file_sha = compute_sha256(raw_bytes)
    file_size = len(raw_bytes)
    stem = file_path.stem
    suffix = file_path.suffix.lower()
    records: list[ParsedRecord] = []

    def _epoch_to_iso(val: Any) -> str:
        if isinstance(val, str) and val.strip():
            return val.strip()
        if isinstance(val, (int, float)) and val > 0:
            sec = float(val) / 1000.0 if val > 1e11 else float(val)
            try:
                return datetime.fromtimestamp(sec, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            except Exception:
                pass
        return file_mtime_ts

    if suffix == ".jsonl":
        offset = 0
        for idx, raw_line in enumerate(raw_bytes.splitlines(keepends=True), start=1):
            b_start = offset
            offset += len(raw_line)
            s = raw_line.strip()
            if not s:
                continue
            try:
                obj = json.loads(s.decode("utf-8"))
            except Exception:
                continue
            if not isinstance(obj, dict):
                continue
            text = _extract_content_text(obj.get("content") or obj.get("text") or obj.get("message") or obj.get("parts"))
            if not text:
                continue
            role = str(obj.get("role") or obj.get("sender") or "message").strip().lower()
            ts = _epoch_to_iso(obj.get("timestamp") or obj.get("create_time") or obj.get("created_at"))
            ev_id = str(obj.get("id") or f"{stem}:L{idx}")
            records.append(
                ParsedRecord(
                    source=source_name,
                    event_id=ev_id,
                    text=text,
                    source_file=abs_path,
                    byte_start=b_start,
                    byte_end=offset,
                    raw_sha256=compute_sha256(raw_line),
                    line_start=idx,
                    line_end=idx,
                    project=None,
                    timestamp=ts,
                    session_id=str(obj.get("session_id") or obj.get("conversation_id") or stem),
                    role=role,
                    plugin=source_name,
                    title=str(obj.get("title") or "").strip() or None,
                )
            )
        return ParseResult(records=records, offset=file_size, line_number=len(records))

    if suffix == ".json":
        try:
            parsed = json.loads(raw_bytes.decode("utf-8"))
        except Exception as exc:
            return ParseResult(records=[], offset=0, line_number=0, error_code="json_error", error_message=str(exc))

        conv_list: list[dict[str, Any]] = []
        if isinstance(parsed, list):
            conv_list = [x for x in parsed if isinstance(x, dict)]
        elif isinstance(parsed, dict):
            for list_key in ("conversations", "chats", "sessions", "messages", "data", "items", "records"):
                val = parsed.get(list_key)
                if isinstance(val, list) and val:
                    if list_key == "messages":
                        conv_list = [parsed]
                    else:
                        conv_list = [x for x in val if isinstance(x, dict)]
                    break
            if not conv_list:
                conv_list = [parsed]

        msg_idx = 0
        for c_idx, conv in enumerate(conv_list, start=1):
            conv_title = str(conv.get("title") or conv.get("name") or stem).strip()
            conv_id = str(conv.get("id") or conv.get("conversation_id") or f"{stem}:C{c_idx}").strip()
            conv_ts = _epoch_to_iso(conv.get("update_time") or conv.get("create_time") or conv.get("created_at"))

            # 1) ChatGPT conversations.json mapping 树结构
            mapping = conv.get("mapping")
            if isinstance(mapping, dict):
                for node_id, node in mapping.items():
                    if not isinstance(node, dict):
                        continue
                    msg = node.get("message")
                    if not isinstance(msg, dict):
                        continue
                    author = msg.get("author") if isinstance(msg.get("author"), dict) else {}
                    role = str(author.get("role") or "").strip().lower()
                    if role in ("system", "tool"):
                        continue
                    content = msg.get("content")
                    text = ""
                    if isinstance(content, dict) and isinstance(content.get("parts"), list):
                        text = _extract_content_text(content.get("parts"))
                    else:
                        text = _extract_content_text(content)
                    if not text:
                        continue
                    msg_idx += 1
                    ts = _epoch_to_iso(msg.get("create_time") or conv_ts)
                    records.append(
                        ParsedRecord(
                            source=source_name,
                            event_id=f"{conv_id[:18]}:{str(node_id)[:12]}:{msg_idx}",
                            text=text,
                            source_file=abs_path,
                            byte_start=0,
                            byte_end=file_size,
                            raw_sha256=file_sha,
                            line_start=msg_idx,
                            line_end=msg_idx,
                            project=None,
                            timestamp=ts,
                            session_id=conv_id,
                            role=role or "message",
                            plugin=source_name,
                            title=conv_title,
                        )
                    )
                continue

            # 2) Kimi / 千问 / DeepSeek / 豆包 / 通用 messages 列表
            msgs = conv.get("messages") or conv.get("chat_messages") or conv.get("turns") or conv.get("history")
            if isinstance(msgs, list):
                for m in msgs:
                    if not isinstance(m, dict):
                        continue
                    role = str(m.get("role") or m.get("sender") or m.get("from") or "message").strip().lower()
                    text = _extract_content_text(m.get("content") or m.get("text") or m.get("message") or m.get("fragments"))
                    if not text:
                        continue
                    msg_idx += 1
                    ts = _epoch_to_iso(m.get("timestamp") or m.get("created_at") or m.get("create_time") or conv_ts)
                    records.append(
                        ParsedRecord(
                            source=source_name,
                            event_id=f"{conv_id[:18]}:M{msg_idx}",
                            text=text,
                            source_file=abs_path,
                            byte_start=0,
                            byte_end=file_size,
                            raw_sha256=file_sha,
                            line_start=msg_idx,
                            line_end=msg_idx,
                            project=None,
                            timestamp=ts,
                            session_id=conv_id,
                            role=role,
                            plugin=source_name,
                            title=conv_title,
                        )
                    )
                continue

            # 3) 扁平单条记录对象（如 [{"role":"user","content":"..."}]）
            text = _extract_content_text(conv.get("content") or conv.get("text") or conv.get("prompt") or conv.get("response"))
            if text:
                msg_idx += 1
                role = str(conv.get("role") or conv.get("sender") or "message").strip().lower()
                records.append(
                    ParsedRecord(
                        source=source_name,
                        event_id=f"{stem}:M{msg_idx}",
                        text=text,
                        source_file=abs_path,
                        byte_start=0,
                        byte_end=file_size,
                        raw_sha256=file_sha,
                        line_start=msg_idx,
                        line_end=msg_idx,
                        project=None,
                        timestamp=conv_ts,
                        session_id=conv_id,
                        role=role,
                        plugin=source_name,
                        title=conv_title,
                    )
                )

        return ParseResult(records=records, offset=file_size, line_number=msg_idx)

    # .md / .markdown / .txt 按标题或角色段落分段
    decoded = raw_bytes.decode("utf-8", errors="replace")
    sections = re.split(r"(?m)(?=^#{1,3}\s+)", decoded)
    sec_idx = 0
    for sec in sections:
        text = sec.strip()
        if not text:
            continue
        sec_idx += 1
        first_line = text.splitlines()[0].lstrip("#").strip() if text else stem
        records.append(
            ParsedRecord(
                source=source_name,
                event_id=f"{stem}:S{sec_idx}",
                text=text,
                source_file=abs_path,
                byte_start=0,
                byte_end=file_size,
                raw_sha256=file_sha,
                line_start=sec_idx,
                line_end=sec_idx,
                project=None,
                timestamp=file_mtime_ts,
                session_id=stem,
                role="note",
                plugin=source_name,
                title=first_line[:80],
            )
        )
    return ParseResult(records=records, offset=file_size, line_number=sec_idx)


class OtherAISourcePlugin(ReadOnlySourcePlugin):
    """M8.2 可扩展第三方 AI 对话导出适配器（Kimi / 通义千问 / ChatGPT / DeepSeek / 豆包 / Cursor / 通用）。"""

    supported_extensions = (".json", ".jsonl", ".md", ".markdown", ".txt")
    supports_byte_resume = False

    def __init__(self, name: str, display_name: str, path_keywords: tuple[str, ...]) -> None:
        self.name = name
        self.display_name = display_name
        self.path_keywords = tuple(k.lower() for k in path_keywords)

    def can_handle(self, file_path: Path) -> bool:
        suffix = file_path.suffix.lower()
        if suffix not in self.supported_extensions:
            return False
        lower_name = file_path.name.lower()
        if lower_name.startswith(".") or lower_name.endswith(".tmp"):
            return False
        if suffix == ".json" and lower_name in _PROJECT_CONFIG_JSON_NAMES:
            return False
        try:
            if file_path.is_symlink():
                return False
        except OSError:
            return False
        lower_path = str(file_path).lower()
        # 绝不误吞已由专用插件管理的目录
        if any(seg in lower_path for seg in ("/.codex/", "/.gemini/antigravity/", "/.claude/", "/.dsh/")):
            return False
        if self.path_keywords:
            return any(kw in lower_path for kw in self.path_keywords)
        # other_ai 兜底：仅接收包含 ai/chat/export/conversation 等明显对话导出特征的文件
        return any(kw in lower_path for kw in ("chat", "conversation", "ai_export", "ai导出", "对话导出", "export"))

    def extract_records(
        self,
        file_path: Path,
        start_offset: int = 0,
        start_line: int = 0,
    ) -> ParseResult:
        try:
            with _open_source(file_path) as f:
                raw_bytes = f.read()
        except OSError as exc:
            return ParseResult(records=[], offset=start_offset, line_number=start_line, error_code="read_error", error_message=str(exc))
        if not raw_bytes:
            return ParseResult(records=[], offset=0, line_number=0)
        return _parse_generic_ai_export_bytes(
            file_path=file_path,
            raw_bytes=raw_bytes,
            source_name=self.name,
            file_mtime_ts=_file_mtime_iso(file_path),
        )


# 注册内置插件
register_plugin(CodexSourcePlugin())
register_plugin(AntigravitySourcePlugin())
register_plugin(DshSourcePlugin())
register_plugin(ClaudeCodeSourcePlugin())
register_plugin(WeChatSourcePlugin())
register_plugin(DocumentsSourcePlugin())
# 注册「更多 AI 适配」插件（默认关闭，用户在授权导入下拉框按需开启）
register_plugin(OtherAISourcePlugin("kimi", "Kimi", ("kimi", "moonshot")))
register_plugin(OtherAISourcePlugin("qwen", "通义千问 (Qwen)", ("qwen", "qianwen", "千问", "通义")))
register_plugin(OtherAISourcePlugin("chatgpt", "ChatGPT 导出", ("chatgpt", "openai", "conversations.json")))
register_plugin(OtherAISourcePlugin("deepseek_export", "DeepSeek 导出", ("deepseek",)))
register_plugin(OtherAISourcePlugin("doubao", "豆包", ("doubao", "豆包")))
register_plugin(OtherAISourcePlugin("cursor", "Cursor / Windsurf", ("cursor", "windsurf")))
register_plugin(OtherAISourcePlugin("other_ai", "通用 AI 对话导出", ()))
