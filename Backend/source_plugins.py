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
from datetime import datetime, timezone
import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any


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


def compute_sha256(data: bytes) -> str:
    """计算字节序列的 SHA-256 十六进制摘要。"""
    return hashlib.sha256(data).hexdigest()


def _file_mtime_iso(file_path: Path) -> str:
    """将文件 mtime 转为 UTC ISO-8601 字符串，用作缺省时间戳。"""
    try:
        ts = file_path.stat().st_mtime
    except OSError:
        return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


_SOURCE_OWNER_ALIASES: dict[str, str] = {
    "codex": "codex",
    "antigravity": "antigravity",
    "agy": "antigravity",
    "反重力": "antigravity",
    "dsh": "dsh",
    "claude": "claude_code",
    "claude_code": "claude_code",
    "claudecode": "claude_code",
}


def normalize_source_key(raw: Any) -> str | None:
    """将来源名称或别名映射为规范插件键（如 codex / antigravity）。"""
    if not isinstance(raw, str) or not raw.strip():
        return None
    cleaned = raw.strip().lower()
    return _SOURCE_OWNER_ALIASES.get(cleaned, cleaned)


def detect_jsonl_source_owner(file_path: Path) -> str | None:
    """只读轻量嗅探 JSONL 文件的来源归属（用于共享授权目录避免跨插件误吞）。"""
    try:
        with open(file_path, "rb") as f:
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
                src_key = normalize_source_key(obj.get("source"))
                if src_key in ("codex", "antigravity", "dsh", "claude_code"):
                    return src_key
                if "conversation_id" in obj or "parts" in obj:
                    return "antigravity"
    except OSError:
        pass

    lower_name = file_path.name.lower()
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
    """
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
            with open(file_path, "rb") as f:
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

        with open(abs_path, "rb") as f:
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

        with open(abs_path, "rb") as f:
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

        with open(abs_path, "rb") as f:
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


# 注册内置插件
register_plugin(CodexSourcePlugin())
register_plugin(AntigravitySourcePlugin())
