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
    "wechat": "wechat",
    "weixin": "wechat",
    "微信": "wechat",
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


_WECHAT_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\b(sk-[A-Za-z0-9_-]{16,}|ghp_[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16})\b"), "[已脱敏密钥]"),
    (re.compile(r"(?<!\d)(1[3-9]\d)\d{4}(\d{4})(?!\d)"), r"\1****\2"),
    (re.compile(r"(?<!\d)(\d{4})\d{8,11}(\d{4})(?!\d)"), r"\1********\2"),
)

_WECHAT_TXT_HEADER_PATTERNS: tuple[re.Pattern[str], ...] = (
    # 格式1: 张三 2026-12-30 14:20:11  或  张三 2026/12/30 14:20
    re.compile(r"^([^\r\n:：]{1,40}?)\s+(\d{4}[-/]\d{1,2}[-/]\d{1,2}\s+\d{1,2}:\d{2}(?::\d{2})?)\s*$"),
    # 格式2: 2026-12-30 14:20:11 张三:  或  [2026-12-30 14:20:11] 张三
    re.compile(r"^\[?(\d{4}[-/]\d{1,2}[-/]\d{1,2}\s+\d{1,2}:\d{2}(?::\d{2})?)\]?\s+([^\r\n:：]{1,40}?)\s*[:：]?\s*$"),
)


def _sanitize_wechat_text(text: str) -> str:
    """对微信导出文本执行轻量隐私脱敏（屏蔽手机号中间位、银行卡号与常见密钥）。"""
    out = str(text or "").strip()
    if not out:
        return ""
    for pat, repl in _WECHAT_SECRET_PATTERNS:
        out = pat.sub(repl, out)
    return out


def _normalize_wechat_ts(raw_ts: Any, fallback: str) -> str:
    if isinstance(raw_ts, (int, float)) and raw_ts > 1_000_000_000:
        sec = raw_ts / 1000.0 if raw_ts > 10_000_000_000 else float(raw_ts)
        return datetime.fromtimestamp(sec, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    if isinstance(raw_ts, str):
        s = raw_ts.strip()
        if not s:
            return fallback
        if s.isdigit() and len(s) in (10, 13):
            return _normalize_wechat_ts(int(s), fallback)
        s_norm = s.replace("/", "-")
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M:%SZ"):
            try:
                dt = datetime.strptime(s_norm, fmt).replace(tzinfo=timezone.utc)
                return dt.strftime("%Y-%m-%dT%H:%M:%SZ")
            except ValueError:
                continue
        return s
    return fallback


class WeChatSourcePlugin(ReadOnlySourcePlugin):
    """M8 微信导出/复制聊天记录只读导入插件（绝不触碰微信加密数据库）。

    支持用户主动导出的 4 种主流格式：
    - `.json`：WeChatMsg / MemoTrace / PyWxDump 导出的消息列表或 `{messages/records/data: [...]}`
    - `.csv`：带表头的聊天导出 CSV（兼容中英文常见列名）
    - `.txt`：微信桌面端「多选 → 复制」的纯文本聊天记录
    - `.html` / `.htm`：聊天导出 HTML（自动剥离标签提取正文）
    """

    name = "wechat"
    display_name = "微信导出记录（只读）"
    supported_extensions = (
        ".docx",
        ".doc",
        ".pdf",
        ".xlsx",
        ".pptx",
        ".rtf",
        ".md",
        ".json",
        ".csv",
        ".txt",
        ".html",
        ".htm",
    )

    def can_handle_file(self, file_path: Path) -> bool:
        suffix = file_path.suffix.lower()
        if suffix not in self.supported_extensions:
            return False
        lower_name = file_path.name.lower()
        if lower_name.startswith(".") or lower_name.endswith(".tmp"):
            return False
        # 避免误吞项目里的 package.json / tsconfig.json 等非微信 JSON
        if suffix == ".json" and lower_name in (
            "package.json",
            "package-lock.json",
            "tsconfig.json",
            "manifest.json",
            "composer.json",
            "settings.json",
        ):
            return False
        return True

    def _chat_session_name(self, file_path: Path) -> str:
        stem = file_path.stem.strip()
        return stem or "wechat_export"

    def _extract_json(self, file_path: Path, raw_bytes: bytes) -> ParseResult:
        try:
            obj = json.loads(raw_bytes.decode("utf-8", errors="replace"))
        except json.JSONDecodeError:
            return ParseResult(records=[], offset=len(raw_bytes), line_number=0, invalid_lines=1)

        items: list[Any] = []
        if isinstance(obj, list):
            items = obj
        elif isinstance(obj, dict):
            for key in ("messages", "records", "data", "list", "chats"):
                if isinstance(obj.get(key), list):
                    items = obj[key]
                    break
            if not items and any(k in obj for k in ("content", "StrContent", "text", "msg")):
                items = [obj]

        abs_path = str(file_path.resolve())
        file_sha = compute_sha256(raw_bytes)
        fallback_ts = _file_mtime_iso(file_path)
        session_name = self._chat_session_name(file_path)
        records: list[ParsedRecord] = []

        for idx, item in enumerate(items, start=1):
            if not isinstance(item, dict):
                continue
            raw_content = (
                item.get("content")
                or item.get("StrContent")
                or item.get("text")
                or item.get("msg")
                or item.get("message")
                or ""
            )
            content = _sanitize_wechat_text(str(raw_content))
            if not content or len(content) < 2:
                continue
            # 跳过纯系统/表情占位噪音
            if content in ("[图片]", "[动画表情]", "[语音]", "[视频]", "[撤回了一条消息]"):
                continue

            sender = str(
                item.get("sender")
                or item.get("NickName")
                or item.get("nickname")
                or item.get("talker")
                or item.get("from")
                or item.get("Sender")
                or ""
            ).strip()
            ts = _normalize_wechat_ts(
                item.get("timestamp")
                or item.get("StrTime")
                or item.get("CreateTime")
                or item.get("time")
                or item.get("create_time"),
                fallback_ts,
            )
            chat_room = str(item.get("room") or item.get("chat_name") or session_name).strip()
            full_text = f"[{sender}] {content}" if sender else content
            msg_id = str(item.get("id") or item.get("MsgSvrID") or item.get("localId") or idx)
            records.append(
                ParsedRecord(
                    source=self.name,
                    event_id=f"{session_name}:json:{msg_id}:{idx}",
                    text=full_text,
                    source_file=abs_path,
                    byte_start=0,
                    byte_end=len(raw_bytes),
                    raw_sha256=file_sha,
                    line_start=idx,
                    line_end=idx,
                    project=f"微信/{chat_room}",
                    timestamp=ts,
                    session_id=f"wechat:{chat_room}",
                    role="wechat",
                    plugin=self.name,
                    title=chat_room,
                )
            )
        return ParseResult(records=records, offset=len(raw_bytes), line_number=len(items))

    def _extract_csv(self, file_path: Path, raw_bytes: bytes) -> ParseResult:
        import csv
        import io

        text_all = raw_bytes.decode("utf-8-sig", errors="replace")
        reader = csv.DictReader(io.StringIO(text_all))
        if not reader.fieldnames:
            return ParseResult(records=[], offset=len(raw_bytes), line_number=0)

        abs_path = str(file_path.resolve())
        file_sha = compute_sha256(raw_bytes)
        fallback_ts = _file_mtime_iso(file_path)
        session_name = self._chat_session_name(file_path)
        records: list[ParsedRecord] = []

        def _pick(row: dict[str, Any], keys: tuple[str, ...]) -> str:
            lower_map = {str(k).strip().lower(): (v or "") for k, v in row.items() if k is not None}
            for k in keys:
                val = lower_map.get(k.lower())
                if val and str(val).strip():
                    return str(val).strip()
            return ""

        row_no = 1
        for row in reader:
            row_no += 1
            content = _sanitize_wechat_text(
                _pick(row, ("content", "strcontent", "text", "msg", "内容", "消息内容"))
            )
            if not content or content in ("[图片]", "[动画表情]", "[语音]", "[视频]"):
                continue
            sender = _pick(row, ("sender", "nickname", "talker", "from", "发送人", "昵称", "发送者"))
            raw_ts = _pick(row, ("timestamp", "strtime", "createtime", "time", "时间", "发送时间"))
            ts = _normalize_wechat_ts(raw_ts, fallback_ts)
            full_text = f"[{sender}] {content}" if sender else content
            records.append(
                ParsedRecord(
                    source=self.name,
                    event_id=f"{session_name}:csv:L{row_no}",
                    text=full_text,
                    source_file=abs_path,
                    byte_start=0,
                    byte_end=len(raw_bytes),
                    raw_sha256=file_sha,
                    line_start=row_no,
                    line_end=row_no,
                    project=f"微信/{session_name}",
                    timestamp=ts,
                    session_id=f"wechat:{session_name}",
                    role="wechat",
                    plugin=self.name,
                    title=session_name,
                )
            )
        return ParseResult(records=records, offset=len(raw_bytes), line_number=row_no)

    def _extract_txt(self, file_path: Path, raw_bytes: bytes) -> ParseResult:
        abs_path = str(file_path.resolve())
        fallback_ts = _file_mtime_iso(file_path)
        session_name = self._chat_session_name(file_path)
        lines = raw_bytes.splitlines(keepends=True)

        records: list[ParsedRecord] = []
        cur_sender = ""
        cur_ts = fallback_ts
        cur_lines: list[str] = []
        cur_byte_start = 0
        cur_line_start = 1
        cur_byte_end = 0
        cur_line_end = 1
        byte_pos = 0

        def _flush(idx_hint: int) -> None:
            nonlocal cur_lines
            body = _sanitize_wechat_text("\n".join(cur_lines))
            cur_lines = []
            if not body:
                return
            if body in ("[图片]", "[动画表情]", "[语音]", "[视频]"):
                return
            slice_bytes = raw_bytes[cur_byte_start:cur_byte_end] or raw_bytes
            full_text = f"[{cur_sender}] {body}" if cur_sender else body
            records.append(
                ParsedRecord(
                    source=self.name,
                    event_id=f"{session_name}:txt:L{cur_line_start}:{idx_hint}",
                    text=full_text,
                    source_file=abs_path,
                    byte_start=cur_byte_start,
                    byte_end=cur_byte_end,
                    raw_sha256=compute_sha256(slice_bytes),
                    line_start=cur_line_start,
                    line_end=cur_line_end,
                    project=f"微信/{session_name}",
                    timestamp=cur_ts,
                    session_id=f"wechat:{session_name}",
                    role="wechat",
                    plugin=self.name,
                    title=session_name,
                )
            )

        for line_no, raw_line in enumerate(lines, start=1):
            line_len = len(raw_line)
            decoded = raw_line.decode("utf-8", errors="replace").strip()

            # 跳过微信复制记录的日期分隔线（如 ———— 2026-12-30 ————）
            if decoded.startswith("————") and decoded.endswith("————"):
                _flush(line_no)
                byte_pos += line_len
                continue

            matched_header = False
            m1 = _WECHAT_TXT_HEADER_PATTERNS[0].match(decoded)
            if m1:
                _flush(line_no)
                cur_sender = m1.group(1).strip()
                cur_ts = _normalize_wechat_ts(m1.group(2).strip(), fallback_ts)
                cur_byte_start = byte_pos
                cur_line_start = line_no
                cur_byte_end = byte_pos + line_len
                cur_line_end = line_no
                matched_header = True
            else:
                m2 = _WECHAT_TXT_HEADER_PATTERNS[1].match(decoded)
                if m2:
                    _flush(line_no)
                    cur_ts = _normalize_wechat_ts(m2.group(1).strip(), fallback_ts)
                    cur_sender = m2.group(2).strip()
                    cur_byte_start = byte_pos
                    cur_line_start = line_no
                    cur_byte_end = byte_pos + line_len
                    cur_line_end = line_no
                    matched_header = True

            if not matched_header:
                if decoded:
                    if not cur_lines and cur_byte_end <= cur_byte_start:
                        cur_byte_start = byte_pos
                        cur_line_start = line_no
                    cur_lines.append(decoded)
                    cur_byte_end = byte_pos + line_len
                    cur_line_end = line_no
                elif cur_lines:
                    _flush(line_no)

            byte_pos += line_len

        _flush(len(lines) + 1)
        return ParseResult(records=records, offset=len(raw_bytes), line_number=len(lines))

    def _extract_html(self, file_path: Path, raw_bytes: bytes) -> ParseResult:
        from html.parser import HTMLParser

        class _TextExtractor(HTMLParser):
            def __init__(self) -> None:
                super().__init__()
                self.blocks: list[str] = []
                self._buf: list[str] = []
                self._skip = False

            def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
                t = tag.lower()
                if t in ("script", "style"):
                    self._skip = True
                elif t in ("p", "div", "li", "tr", "br", "h1", "h2", "h3"):
                    self._flush()

            def handle_endtag(self, tag: str) -> None:
                t = tag.lower()
                if t in ("script", "style"):
                    self._skip = False
                elif t in ("p", "div", "li", "tr"):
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
        parser.feed(raw_bytes.decode("utf-8", errors="replace"))
        parser._flush()

        abs_path = str(file_path.resolve())
        file_sha = compute_sha256(raw_bytes)
        fallback_ts = _file_mtime_iso(file_path)
        session_name = self._chat_session_name(file_path)
        records: list[ParsedRecord] = []

        for idx, block in enumerate(parser.blocks, start=1):
            cleaned = _sanitize_wechat_text(block)
            if len(cleaned) < 2:
                continue
            records.append(
                ParsedRecord(
                    source=self.name,
                    event_id=f"{session_name}:html:B{idx}",
                    text=cleaned,
                    source_file=abs_path,
                    byte_start=0,
                    byte_end=len(raw_bytes),
                    raw_sha256=file_sha,
                    line_start=idx,
                    line_end=idx,
                    project=f"微信/{session_name}",
                    timestamp=fallback_ts,
                    session_id=f"wechat:{session_name}",
                    role="wechat",
                    plugin=self.name,
                    title=session_name,
                )
            )
        return ParseResult(records=records, offset=len(raw_bytes), line_number=len(parser.blocks))

    def _emit_office_paragraphs(
        self,
        file_path: Path,
        raw_bytes: bytes,
        tag: str,
        paragraphs: list[str],
    ) -> ParseResult:
        abs_path = str(file_path.resolve())
        file_sha = compute_sha256(raw_bytes)
        fallback_ts = _file_mtime_iso(file_path)
        session_name = self._chat_session_name(file_path)
        records: list[ParsedRecord] = []

        for idx, para in enumerate(paragraphs, start=1):
            cleaned = _sanitize_wechat_text(para)
            if len(cleaned) < 2 or cleaned in ("[图片]", "[动画表情]", "[语音]", "[视频]"):
                continue
            records.append(
                ParsedRecord(
                    source=self.name,
                    event_id=f"{session_name}:{tag}:P{idx}",
                    text=cleaned,
                    source_file=abs_path,
                    byte_start=0,
                    byte_end=len(raw_bytes),
                    raw_sha256=file_sha,
                    line_start=idx,
                    line_end=idx,
                    project=f"微信/{session_name}",
                    timestamp=fallback_ts,
                    session_id=f"wechat:{session_name}",
                    role="wechat",
                    plugin=self.name,
                    title=session_name,
                )
            )
        return ParseResult(records=records, offset=len(raw_bytes), line_number=len(paragraphs))

    def _extract_docx(self, file_path: Path, raw_bytes: bytes) -> ParseResult:
        """纯 Python 标准库解析 Word (.docx) 段落文本并自动隐私脱敏。"""
        import io
        import xml.etree.ElementTree as ET
        import zipfile

        paragraphs: list[str] = []
        try:
            with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
                if "word/document.xml" not in zf.namelist():
                    return ParseResult(records=[], offset=len(raw_bytes), line_number=0)
                xml_data = zf.read("word/document.xml")
            root = ET.fromstring(xml_data)
            ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
            for p in root.findall(".//w:p", ns):
                runs = [t.text for t in p.findall(".//w:t", ns) if t.text]
                line = "".join(runs).strip()
                if line:
                    paragraphs.append(line)
        except Exception:
            return ParseResult(records=[], offset=len(raw_bytes), line_number=0, invalid_lines=1)
        return self._emit_office_paragraphs(file_path, raw_bytes, "docx", paragraphs)

    def _extract_xlsx(self, file_path: Path, raw_bytes: bytes) -> ParseResult:
        """纯 Python 标准库解析 Excel (.xlsx) 单元格文本并按行汇总。"""
        import io
        import xml.etree.ElementTree as ET
        import zipfile

        rows_out: list[str] = []
        try:
            with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
                names = zf.namelist()
                shared: list[str] = []
                if "xl/sharedStrings.xml" in names:
                    sroot = ET.fromstring(zf.read("xl/sharedStrings.xml"))
                    for si in sroot.iter():
                        if si.tag.endswith("}si") or si.tag == "si":
                            parts = [t.text for t in si.iter() if (t.tag.endswith("}t") or t.tag == "t") and t.text]
                            shared.append("".join(parts))

                sheet_files = sorted(n for n in names if n.startswith("xl/worksheets/sheet") and n.endswith(".xml"))
                for sf in sheet_files:
                    root = ET.fromstring(zf.read(sf))
                    for row in root.iter():
                        if not (row.tag.endswith("}row") or row.tag == "row"):
                            continue
                        vals: list[str] = []
                        for cell in row:
                            if not (cell.tag.endswith("}c") or cell.tag == "c"):
                                continue
                            ctype = cell.attrib.get("t", "")
                            txt = ""
                            if ctype == "inlineStr":
                                txt = "".join(t.text for t in cell.iter() if (t.tag.endswith("}t") or t.tag == "t") and t.text)
                            else:
                                v_el = next((ch for ch in cell if ch.tag.endswith("}v") or ch.tag == "v"), None)
                                if v_el is not None and v_el.text:
                                    if ctype == "s":
                                        try:
                                            txt = shared[int(v_el.text)]
                                        except (ValueError, IndexError):
                                            txt = v_el.text
                                    else:
                                        txt = v_el.text
                            txt = txt.strip()
                            if txt:
                                vals.append(txt)
                        if vals:
                            rows_out.append(" | ".join(vals))
        except Exception:
            return ParseResult(records=[], offset=len(raw_bytes), line_number=0, invalid_lines=1)
        return self._emit_office_paragraphs(file_path, raw_bytes, "xlsx", rows_out)

    def _extract_pptx(self, file_path: Path, raw_bytes: bytes) -> ParseResult:
        """纯 Python 标准库解析 PowerPoint (.pptx) 每页幻灯片正文。"""
        import io
        import xml.etree.ElementTree as ET
        import zipfile

        slides_out: list[str] = []
        try:
            with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
                slide_files = sorted(
                    (n for n in zf.namelist() if n.startswith("ppt/slides/slide") and n.endswith(".xml")),
                    key=lambda x: int(re.sub(r"\D+", "", x) or "0"),
                )
                for idx, sf in enumerate(slide_files, start=1):
                    root = ET.fromstring(zf.read(sf))
                    texts = [el.text.strip() for el in root.iter() if (el.tag.endswith("}t") or el.tag == "t") and el.text and el.text.strip()]
                    if texts:
                        slides_out.append(f"[第{idx}页] " + " ".join(texts))
        except Exception:
            return ParseResult(records=[], offset=len(raw_bytes), line_number=0, invalid_lines=1)
        return self._emit_office_paragraphs(file_path, raw_bytes, "pptx", slides_out)

    def _extract_doc_or_rtf(self, file_path: Path, raw_bytes: bytes) -> ParseResult:
        """使用 macOS 原生 /usr/bin/textutil 只读提取 .doc / .rtf 正文文本。"""
        import subprocess

        text = ""
        try:
            proc = subprocess.run(
                ["/usr/bin/textutil", "-convert", "txt", "-stdout", str(file_path)],
                capture_output=True,
                text=True,
                timeout=15,
            )
            if proc.returncode == 0:
                text = proc.stdout or ""
        except Exception:
            return ParseResult(records=[], offset=len(raw_bytes), line_number=0, invalid_lines=1)
        paras = [line.strip() for line in text.splitlines() if line.strip()]
        return self._emit_office_paragraphs(file_path, raw_bytes, file_path.suffix.lstrip(".").lower(), paras)

    def _extract_pdf(self, file_path: Path, raw_bytes: bytes) -> ParseResult:
        """使用 macOS 原生 PDFKit（通过 osascript JXA，零第三方依赖）只读提取 PDF 各页正文。"""
        import subprocess

        jxa = (
            "ObjC.import('PDFKit'); ObjC.import('Foundation'); "
            "function run(argv) { "
            "var url = $.NSURL.fileURLWithPath(argv[0]); "
            "var doc = $.PDFDocument.alloc.initWithURL(url); "
            "if (!doc || doc.isNil()) return ''; "
            "var n = doc.pageCount; var out = []; "
            "for (var i = 0; i < n; i++) { "
            "  var s = ObjC.unwrap(doc.pageAtIndex(i).string) || ''; "
            "  if (s.trim()) out.push(s.trim()); "
            "} return out.join('\\n---PAGE---\\n'); }"
        )
        text = ""
        try:
            proc = subprocess.run(
                ["/usr/bin/osascript", "-l", "JavaScript", "-e", jxa, str(file_path)],
                capture_output=True,
                text=True,
                timeout=20,
            )
            if proc.returncode == 0:
                text = proc.stdout or ""
        except Exception:
            return ParseResult(records=[], offset=len(raw_bytes), line_number=0, invalid_lines=1)
        paras = [p.strip() for p in text.split("\n---PAGE---\n") if p.strip()]
        return self._emit_office_paragraphs(file_path, raw_bytes, "pdf", paras)

    def extract_records(
        self,
        file_path: Path,
        start_offset: int = 0,
        start_line: int = 0,
    ) -> ParseResult:
        try:
            raw_bytes = file_path.read_bytes()
        except OSError:
            return ParseResult(records=[], offset=start_offset, line_number=start_line)
        if not raw_bytes:
            return ParseResult(records=[], offset=0, line_number=0)

        suffix = file_path.suffix.lower()
        if suffix == ".docx":
            return self._extract_docx(file_path, raw_bytes)
        if suffix == ".xlsx":
            return self._extract_xlsx(file_path, raw_bytes)
        if suffix == ".pptx":
            return self._extract_pptx(file_path, raw_bytes)
        if suffix in (".doc", ".rtf"):
            return self._extract_doc_or_rtf(file_path, raw_bytes)
        if suffix == ".pdf":
            return self._extract_pdf(file_path, raw_bytes)
        if suffix == ".json":
            return self._extract_json(file_path, raw_bytes)
        if suffix == ".csv":
            return self._extract_csv(file_path, raw_bytes)
        if suffix in (".html", ".htm"):
            return self._extract_html(file_path, raw_bytes)
        return self._extract_txt(file_path, raw_bytes)


# 注册内置插件
register_plugin(CodexSourcePlugin())
register_plugin(AntigravitySourcePlugin())
register_plugin(WeChatSourcePlugin())
