"""M4-B 文件版本差异对比与可读预览模块（零第三方依赖，纯 Python 标准库）。

支持以下文件类型的版本对比与预览：
1. 文本 / Markdown / 代码 / CSV / JSON：基于 difflib 输出结构化行级 diff、上下文与变更摘要统计。
2. Excel (.xlsx)：基于 zipfile + xml.etree.ElementTree 解析 sharedStrings.xml 与 sheet*.xml，
   输出精准单元格级变更（如 `Sheet1!C2: 299 -> 259`）。
3. Word (.docx)：基于 zipfile + xml.etree.ElementTree 解析 word/document.xml 段落与表格文本，
   并输出结构化行级 diff。
4. PDF 与其他二进制文件：输出文件大小、修改时间与 SHA-256 对比摘要。
"""

from __future__ import annotations

from datetime import datetime, timezone
import difflib
import hashlib
import io
import os
from pathlib import Path
import re
from typing import Any, Sequence
import xml.etree.ElementTree as ET
import zipfile

TEXT_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".txt",
        ".md",
        ".markdown",
        ".rst",
        ".csv",
        ".tsv",
        ".json",
        ".jsonl",
        ".yaml",
        ".yml",
        ".toml",
        ".ini",
        ".cfg",
        ".conf",
        ".xml",
        ".html",
        ".htm",
        ".css",
        ".scss",
        ".less",
        ".py",
        ".js",
        ".jsx",
        ".ts",
        ".tsx",
        ".swift",
        ".c",
        ".h",
        ".cpp",
        ".hpp",
        ".cc",
        ".java",
        ".kt",
        ".go",
        ".rs",
        ".rb",
        ".php",
        ".sh",
        ".bash",
        ".zsh",
        ".sql",
        ".r",
        ".m",
        ".tex",
        ".log",
        ".env",
        ".gitignore",
    }
)

BINARY_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".pdf",
        ".png",
        ".jpg",
        ".jpeg",
        ".gif",
        ".webp",
        ".bmp",
        ".ico",
        ".heic",
        ".mp3",
        ".wav",
        ".m4a",
        ".mp4",
        ".mov",
        ".avi",
        ".zip",
        ".tar",
        ".gz",
        ".7z",
        ".rar",
        ".dmg",
        ".pkg",
        ".exe",
        ".dll",
        ".so",
        ".dylib",
        ".sqlite",
        ".db",
        ".bin",
        ".ppt",
        ".pptx",
        ".xls",
        ".doc",
    }
)

_CELL_REF_RE = re.compile(r"^([A-Za-z]+)([0-9]+)$")
_SHEET_FILE_RE = re.compile(r"^xl/worksheets/sheet([0-9]+)\.xml$", re.IGNORECASE)

DEFAULT_PREVIEW_MAX_CHARS = 8000
DEFAULT_DIFF_MAX_HUNKS = 200
DEFAULT_UNIFIED_DIFF_MAX_CHARS = 60000


def compute_sha256(data: bytes) -> str:
    """计算字节序列的 SHA-256 十六进制摘要。"""
    return hashlib.sha256(data).hexdigest()


def format_mtime_iso(mtime: float | int | str | None) -> str | None:
    """将 Unix 时间戳或 ISO 字符串统一格式化为本地/UTC ISO8601 字符串。"""
    if mtime is None:
        return None
    if isinstance(mtime, str):
        cleaned = mtime.strip()
        return cleaned if cleaned else None
    try:
        dt = datetime.fromtimestamp(float(mtime), tz=timezone.utc)
        return dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    except (OSError, OverflowError, ValueError):
        return None


def _is_probably_text(data: bytes) -> bool:
    """启发式判断未知扩展名字节流是否为纯文本（不含 NUL 字节且 UTF-8/GB18030 可读）。"""
    if not data:
        return True
    sample = data[:4096]
    if b"\x00" in sample:
        return False
    try:
        sample.decode("utf-8")
        return True
    except UnicodeDecodeError:
        pass
    try:
        decoded = sample.decode("gb18030")
        non_printable = sum(
            1 for ch in decoded if ord(ch) < 32 and ch not in ("\n", "\r", "\t")
        )
        return non_printable <= max(2, len(decoded) // 50)
    except UnicodeDecodeError:
        return False


def detect_file_kind(filename: str | None, data: bytes = b"") -> tuple[str, str]:
    """判定文件类别与子类型，返回 (kind, subtype)。

    kind 取值：'text' | 'xlsx' | 'docx' | 'binary'
    """
    ext = Path(filename or "").suffix.lower()
    if ext == ".xlsx":
        return "xlsx", "xlsx"
    if ext == ".docx":
        return "docx", "docx"
    if ext == ".pdf":
        return "binary", "pdf"
    if ext in TEXT_EXTENSIONS:
        subtype = ext.lstrip(".") or "text"
        return "text", subtype
    if ext in BINARY_EXTENSIONS:
        return "binary", ext.lstrip(".") or "binary"

    # 未知扩展名：根据内容特征兜底
    if data.startswith(b"%PDF-"):
        return "binary", "pdf"
    if data.startswith(b"PK\x03\x04"):
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as zf:
                names = set(zf.namelist())
                if "word/document.xml" in names:
                    return "docx", "docx"
                if "xl/workbook.xml" in names or any(
                    _SHEET_FILE_RE.match(n) for n in names
                ):
                    return "xlsx", "xlsx"
        except zipfile.BadZipFile:
            pass
        return "binary", "zip"
    if _is_probably_text(data):
        return "text", "text"
    return "binary", ext.lstrip(".") or "binary"


def decode_text_bytes(data: bytes) -> tuple[str, str]:
    """将文本字节流安全解码为字符串，返回 (text, encoding)。"""
    for enc in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            return data.decode(enc), enc
        except UnicodeDecodeError:
            continue
    return data.decode("latin-1", errors="replace"), "latin-1"


def _local_tag(tag: str) -> str:
    if "}" in tag:
        return tag.rsplit("}", 1)[1]
    return tag


def _col_index_to_letters(col_idx: int) -> str:
    """将 1-based 列号转为 Excel 列标（1->A, 27->AA）。"""
    letters: list[str] = []
    n = max(1, col_idx)
    while n > 0:
        n, rem = divmod(n - 1, 26)
        letters.append(chr(ord("A") + rem))
    return "".join(reversed(letters))


def _col_letters_to_index(col_letters: str) -> int:
    val = 0
    for ch in col_letters.upper():
        if "A" <= ch <= "Z":
            val = val * 26 + (ord(ch) - ord("A") + 1)
    return val


def _cell_sort_key(cell_ref: str) -> tuple[int, int, str]:
    m = _CELL_REF_RE.match(cell_ref)
    if not m:
        return (10**9, 10**9, cell_ref)
    col_letters, row_str = m.group(1), m.group(2)
    return (int(row_str), _col_letters_to_index(col_letters), cell_ref)


def _extract_xml_text_fragments(elem: ET.Element) -> str:
    """拼接元素下所有 <t> 节点的文本（兼容共享字符串与富文本 <r><t>）。"""
    parts: list[str] = []
    for node in elem.iter():
        if _local_tag(node.tag) == "t" and node.text is not None:
            parts.append(node.text)
    return "".join(parts)


def parse_xlsx_sheets(file_bytes: bytes) -> list[tuple[str, dict[str, str]]]:
    """使用纯标准库 zipfile + ElementTree 解析 .xlsx，返回 [(sheet_name, {cell_ref: value}), ...]。"""
    with zipfile.ZipFile(io.BytesIO(file_bytes)) as zf:
        names = set(zf.namelist())

        # 1. 解析共享字符串表 xl/sharedStrings.xml
        shared_strings: list[str] = []
        if "xl/sharedStrings.xml" in names:
            sst_root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            for child in sst_root:
                if _local_tag(child.tag) == "si":
                    shared_strings.append(_extract_xml_text_fragments(child))

        # 2. 解析 workbook.xml + workbook.xml.rels 获取真实 Sheet 名称与路径顺序
        sheet_entries: list[tuple[str, str]] = []
        rels_map: dict[str, str] = {}
        if "xl/_rels/workbook.xml.rels" in names:
            rels_root = ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
            for rel in rels_root:
                if _local_tag(rel.tag) == "Relationship":
                    rid = rel.attrib.get("Id")
                    target = rel.attrib.get("Target")
                    if rid and target:
                        norm_target = target.lstrip("/")
                        if not norm_target.startswith("xl/"):
                            norm_target = f"xl/{norm_target}"
                        rels_map[rid] = norm_target

        if "xl/workbook.xml" in names:
            wb_root = ET.fromstring(zf.read("xl/workbook.xml"))
            sheet_idx = 0
            for node in wb_root.iter():
                if _local_tag(node.tag) == "sheet":
                    sheet_idx += 1
                    sheet_name = node.attrib.get("name") or f"Sheet{sheet_idx}"
                    # r:id 属性带命名空间
                    rid = None
                    for k, v in node.attrib.items():
                        if k == "id" or k.endswith("}id"):
                            rid = v
                            break
                    target_path = rels_map.get(rid or "")
                    if not target_path or target_path not in names:
                        fallback = f"xl/worksheets/sheet{sheet_idx}.xml"
                        if fallback in names:
                            target_path = fallback
                    if target_path and target_path in names:
                        sheet_entries.append((sheet_name, target_path))

        # 若缺少 workbook.xml，回退按 xl/worksheets/sheet*.xml 数字序扫描
        if not sheet_entries:
            matched_sheets: list[tuple[int, str]] = []
            for n in names:
                m = _SHEET_FILE_RE.match(n)
                if m:
                    matched_sheets.append((int(m.group(1)), n))
            matched_sheets.sort(key=lambda x: x[0])
            for num, path in matched_sheets:
                sheet_entries.append((f"Sheet{num}", path))

        # 3. 逐表解析单元格值
        result: list[tuple[str, dict[str, str]]] = []
        for sheet_name, sheet_path in sheet_entries:
            sheet_root = ET.fromstring(zf.read(sheet_path))
            cells: dict[str, str] = {}
            current_row_num = 0
            for elem in sheet_root.iter():
                if _local_tag(elem.tag) != "row":
                    continue
                row_attr = elem.attrib.get("r")
                if row_attr and row_attr.isdigit():
                    current_row_num = int(row_attr)
                else:
                    current_row_num += 1
                col_seq = 0
                for c_elem in elem:
                    if _local_tag(c_elem.tag) != "c":
                        continue
                    col_seq += 1
                    ref = c_elem.attrib.get("r")
                    if not ref:
                        ref = f"{_col_index_to_letters(col_seq)}{current_row_num}"
                    else:
                        ref = ref.strip().upper()
                        m_ref = _CELL_REF_RE.match(ref)
                        if m_ref:
                            col_seq = _col_letters_to_index(m_ref.group(1))

                    cell_type = c_elem.attrib.get("t", "")
                    val_str: str | None = None

                    if cell_type == "inlineStr":
                        for sub in c_elem:
                            if _local_tag(sub.tag) == "is":
                                val_str = _extract_xml_text_fragments(sub)
                                break
                    else:
                        v_text: str | None = None
                        for sub in c_elem:
                            if _local_tag(sub.tag) == "v":
                                v_text = sub.text if sub.text is not None else ""
                                break
                        if v_text is not None:
                            if cell_type == "s":
                                try:
                                    idx = int(v_text.strip())
                                    val_str = (
                                        shared_strings[idx]
                                        if 0 <= idx < len(shared_strings)
                                        else v_text
                                    )
                                except ValueError:
                                    val_str = v_text
                            elif cell_type == "b":
                                val_str = "TRUE" if v_text.strip() in ("1", "true", "TRUE") else "FALSE"
                            else:
                                val_str = v_text

                    if val_str is not None and val_str != "":
                        cells[ref] = val_str
            result.append((sheet_name, cells))

        return result


def parse_docx_paragraphs(file_bytes: bytes) -> list[str]:
    """使用纯标准库 zipfile + ElementTree 解析 .docx 的 word/document.xml 段落文本。"""
    with zipfile.ZipFile(io.BytesIO(file_bytes)) as zf:
        if "word/document.xml" not in zf.namelist():
            raise ValueError("docx 文件缺少 word/document.xml")
        root = ET.fromstring(zf.read("word/document.xml"))

    paragraphs: list[str] = []

    def _paragraph_text(p_elem: ET.Element) -> str:
        parts: list[str] = []
        for node in p_elem.iter():
            tag = _local_tag(node.tag)
            if tag == "t" and node.text is not None:
                parts.append(node.text)
            elif tag == "tab":
                parts.append("\t")
            elif tag in ("br", "cr"):
                parts.append("\n")
        return "".join(parts)

    body = None
    for child in root:
        if _local_tag(child.tag) == "body":
            body = child
            break
    container = body if body is not None else root

    for block in container:
        tag = _local_tag(block.tag)
        if tag == "p":
            txt = _paragraph_text(block)
            if txt.strip():
                paragraphs.append(txt)
        elif tag == "tbl":
            for tr in block:
                if _local_tag(tr.tag) != "tr":
                    continue
                row_cells: list[str] = []
                for tc in tr:
                    if _local_tag(tc.tag) != "tc":
                        continue
                    cell_paras = [
                        _paragraph_text(p).strip()
                        for p in tc
                        if _local_tag(p.tag) == "p"
                    ]
                    cell_txt = " / ".join(p for p in cell_paras if p)
                    row_cells.append(cell_txt)
                if any(row_cells):
                    paragraphs.append(" | ".join(row_cells))
        else:
            # 兜底处理嵌套内容控件（如 sdt）中的段落
            for p_node in block.iter():
                if _local_tag(p_node.tag) == "p":
                    txt = _paragraph_text(p_node)
                    if txt.strip():
                        paragraphs.append(txt)

    return paragraphs


def _diff_lines_structured(
    old_lines: Sequence[str],
    new_lines: Sequence[str],
    *,
    old_label: str = "old",
    new_label: str = "new",
    context_lines: int = 3,
    max_hunks: int = DEFAULT_DIFF_MAX_HUNKS,
) -> dict[str, Any]:
    """基于 difflib 生成结构化行级 diff、hunks、统计摘要与 unified_diff。"""
    matcher = difflib.SequenceMatcher(a=old_lines, b=new_lines, autojunk=False)
    added_lines = 0
    removed_lines = 0
    unchanged_lines = 0

    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            unchanged_lines += i2 - i1
        elif tag == "insert":
            added_lines += j2 - j1
        elif tag == "delete":
            removed_lines += i2 - i1
        elif tag == "replace":
            removed_lines += i2 - i1
            added_lines += j2 - j1

    hunks: list[dict[str, Any]] = []
    truncated_hunks = False
    for group in matcher.get_grouped_opcodes(max(0, int(context_lines))):
        if len(hunks) >= max_hunks:
            truncated_hunks = True
            break
        first, last = group[0], group[-1]
        old_start = first[1] + 1
        old_count = last[2] - first[1]
        new_start = first[3] + 1
        new_count = last[4] - first[3]
        hunk_lines: list[dict[str, Any]] = []
        for tag, i1, i2, j1, j2 in group:
            if tag == "equal":
                for offset in range(i2 - i1):
                    hunk_lines.append(
                        {
                            "type": "context",
                            "old_line": i1 + offset + 1,
                            "new_line": j1 + offset + 1,
                            "content": old_lines[i1 + offset],
                        }
                    )
            elif tag in ("delete", "replace"):
                for idx in range(i1, i2):
                    hunk_lines.append(
                        {
                            "type": "remove",
                            "old_line": idx + 1,
                            "new_line": None,
                            "content": old_lines[idx],
                        }
                    )
                if tag == "replace":
                    for idx in range(j1, j2):
                        hunk_lines.append(
                            {
                                "type": "add",
                                "old_line": None,
                                "new_line": idx + 1,
                                "content": new_lines[idx],
                            }
                        )
            elif tag == "insert":
                for idx in range(j1, j2):
                    hunk_lines.append(
                        {
                            "type": "add",
                            "old_line": None,
                            "new_line": idx + 1,
                            "content": new_lines[idx],
                        }
                    )
        hunks.append(
            {
                "old_start": old_start,
                "old_count": old_count,
                "new_start": new_start,
                "new_count": new_count,
                "lines": hunk_lines,
            }
        )

    unified = "\n".join(
        difflib.unified_diff(
            old_lines,
            new_lines,
            fromfile=old_label,
            tofile=new_label,
            n=max(0, int(context_lines)),
            lineterm="",
        )
    )
    unified_truncated = False
    if len(unified) > DEFAULT_UNIFIED_DIFF_MAX_CHARS:
        unified = unified[:DEFAULT_UNIFIED_DIFF_MAX_CHARS] + "\n... (diff 已截断)"
        unified_truncated = True

    identical = added_lines == 0 and removed_lines == 0
    if identical:
        summary_text = f"内容完全一致（共 {len(new_lines)} 行，无变更）"
    else:
        summary_text = (
            f"新增 {added_lines} 行，删除 {removed_lines} 行，"
            f"未变 {unchanged_lines} 行，共 {len(hunks)} 处变更块"
        )

    return {
        "identical": identical,
        "hunks": hunks,
        "hunks_truncated": truncated_hunks,
        "unified_diff": unified,
        "unified_diff_truncated": unified_truncated,
        "summary": {
            "identical": identical,
            "old_lines": len(old_lines),
            "new_lines": len(new_lines),
            "added_lines": added_lines,
            "removed_lines": removed_lines,
            "unchanged_lines": unchanged_lines,
            "changed_hunks": len(hunks),
            "summary_text": summary_text,
        },
    }


def _diff_binary(
    old_bytes: bytes,
    new_bytes: bytes,
    *,
    filename: str,
    subtype: str,
    old_mtime: float | int | str | None = None,
    new_mtime: float | int | str | None = None,
    parse_warning: str | None = None,
) -> dict[str, Any]:
    old_sha = compute_sha256(old_bytes)
    new_sha = compute_sha256(new_bytes)
    identical = old_sha == new_sha
    old_size = len(old_bytes)
    new_size = len(new_bytes)
    size_delta = new_size - old_size
    old_mtime_iso = format_mtime_iso(old_mtime)
    new_mtime_iso = format_mtime_iso(new_mtime)

    if identical:
        summary_text = (
            f"二进制文件（{subtype}）字节完全一致："
            f"大小 {new_size} 字节，SHA-256={new_sha[:16]}..."
        )
    else:
        sign = "+" if size_delta >= 0 else ""
        summary_text = (
            f"二进制文件（{subtype}）已变化："
            f"大小 {old_size} -> {new_size} 字节（{sign}{size_delta}），"
            f"SHA-256 {old_sha[:12]}... -> {new_sha[:12]}..."
        )
    if old_mtime_iso or new_mtime_iso:
        summary_text += f"；修改时间 {old_mtime_iso or '未知'} -> {new_mtime_iso or '未知'}"

    out: dict[str, Any] = {
        "ok": True,
        "kind": "binary",
        "subtype": subtype,
        "filename": filename,
        "identical": identical,
        "old_meta": {
            "size": old_size,
            "sha256": old_sha,
            "mtime": old_mtime_iso,
        },
        "new_meta": {
            "size": new_size,
            "sha256": new_sha,
            "mtime": new_mtime_iso,
        },
        "summary": {
            "identical": identical,
            "old_size": old_size,
            "new_size": new_size,
            "size_delta": size_delta,
            "old_sha256": old_sha,
            "new_sha256": new_sha,
            "old_mtime": old_mtime_iso,
            "new_mtime": new_mtime_iso,
            "summary_text": summary_text,
        },
    }
    if parse_warning:
        out["parse_warning"] = parse_warning
    return out


def _diff_xlsx(
    old_bytes: bytes,
    new_bytes: bytes,
    *,
    filename: str,
    old_mtime: float | int | str | None = None,
    new_mtime: float | int | str | None = None,
) -> dict[str, Any]:
    old_sha = compute_sha256(old_bytes)
    new_sha = compute_sha256(new_bytes)
    try:
        old_sheets_list = parse_xlsx_sheets(old_bytes)
        new_sheets_list = parse_xlsx_sheets(new_bytes)
    except Exception as exc:
        return _diff_binary(
            old_bytes,
            new_bytes,
            filename=filename,
            subtype="xlsx",
            old_mtime=old_mtime,
            new_mtime=new_mtime,
            parse_warning=f"解析 xlsx 失败，已降级为二进制摘要对比：{exc}",
        )

    old_map = dict(old_sheets_list)
    new_map = dict(new_sheets_list)

    ordered_sheet_names: list[str] = []
    for s_name, _ in old_sheets_list:
        if s_name not in ordered_sheet_names:
            ordered_sheet_names.append(s_name)
    for s_name, _ in new_sheets_list:
        if s_name not in ordered_sheet_names:
            ordered_sheet_names.append(s_name)

    sheets_added = [s for s in ordered_sheet_names if s not in old_map]
    sheets_removed = [s for s in ordered_sheet_names if s not in new_map]

    changes: list[dict[str, Any]] = []
    modified_cells = 0
    added_cells = 0
    removed_cells = 0

    for sheet_name in ordered_sheet_names:
        old_cells = old_map.get(sheet_name, {})
        new_cells = new_map.get(sheet_name, {})
        all_refs = sorted(set(old_cells.keys()) | set(new_cells.keys()), key=_cell_sort_key)
        for ref in all_refs:
            in_old = ref in old_cells
            in_new = ref in new_cells
            old_val = old_cells.get(ref)
            new_val = new_cells.get(ref)
            if in_old and in_new:
                if old_val != new_val:
                    modified_cells += 1
                    changes.append(
                        {
                            "sheet": sheet_name,
                            "cell": ref,
                            "ref": f"{sheet_name}!{ref}",
                            "type": "modified",
                            "old_value": old_val,
                            "new_value": new_val,
                            "display": f"{sheet_name}!{ref}: {old_val} -> {new_val}",
                        }
                    )
            elif in_new and not in_old:
                added_cells += 1
                changes.append(
                    {
                        "sheet": sheet_name,
                        "cell": ref,
                        "ref": f"{sheet_name}!{ref}",
                        "type": "added",
                        "old_value": None,
                        "new_value": new_val,
                        "display": f"{sheet_name}!{ref}: (空) -> {new_val}",
                    }
                )
            elif in_old and not in_new:
                removed_cells += 1
                changes.append(
                    {
                        "sheet": sheet_name,
                        "cell": ref,
                        "ref": f"{sheet_name}!{ref}",
                        "type": "removed",
                        "old_value": old_val,
                        "new_value": None,
                        "display": f"{sheet_name}!{ref}: {old_val} -> (空)",
                    }
                )

    identical = len(changes) == 0 and not sheets_added and not sheets_removed
    if identical:
        summary_text = f"工作表单元格内容完全一致（共对比 {len(ordered_sheet_names)} 个工作表，无单元格变更）"
    else:
        preview_items = "；".join(ch["display"] for ch in changes[:5])
        more = f" 等共 {len(changes)} 处" if len(changes) > 5 else ""
        summary_text = (
            f"共 {len(changes)} 个单元格变更"
            f"（修改 {modified_cells}、新增 {added_cells}、删除 {removed_cells}）："
            f"{preview_items}{more}"
        )

    return {
        "ok": True,
        "kind": "xlsx",
        "subtype": "xlsx",
        "filename": filename,
        "identical": identical,
        "sheets_compared": ordered_sheet_names,
        "sheets_added": sheets_added,
        "sheets_removed": sheets_removed,
        "changes": changes,
        "old_meta": {
            "size": len(old_bytes),
            "sha256": old_sha,
            "mtime": format_mtime_iso(old_mtime),
            "sheet_count": len(old_sheets_list),
        },
        "new_meta": {
            "size": len(new_bytes),
            "sha256": new_sha,
            "mtime": format_mtime_iso(new_mtime),
            "sheet_count": len(new_sheets_list),
        },
        "summary": {
            "identical": identical,
            "changed_cells": len(changes),
            "modified_cells": modified_cells,
            "added_cells": added_cells,
            "removed_cells": removed_cells,
            "sheets_compared": ordered_sheet_names,
            "summary_text": summary_text,
        },
    }


def _diff_docx(
    old_bytes: bytes,
    new_bytes: bytes,
    *,
    filename: str,
    old_label: str,
    new_label: str,
    old_mtime: float | int | str | None = None,
    new_mtime: float | int | str | None = None,
    context_lines: int = 3,
    max_hunks: int = DEFAULT_DIFF_MAX_HUNKS,
) -> dict[str, Any]:
    old_sha = compute_sha256(old_bytes)
    new_sha = compute_sha256(new_bytes)
    try:
        old_paras = parse_docx_paragraphs(old_bytes)
        new_paras = parse_docx_paragraphs(new_bytes)
    except Exception as exc:
        return _diff_binary(
            old_bytes,
            new_bytes,
            filename=filename,
            subtype="docx",
            old_mtime=old_mtime,
            new_mtime=new_mtime,
            parse_warning=f"解析 docx 失败，已降级为二进制摘要对比：{exc}",
        )

    diff_res = _diff_lines_structured(
        old_paras,
        new_paras,
        old_label=old_label,
        new_label=new_label,
        context_lines=context_lines,
        max_hunks=max_hunks,
    )
    return {
        "ok": True,
        "kind": "docx",
        "subtype": "docx",
        "filename": filename,
        "identical": diff_res["identical"],
        "hunks": diff_res["hunks"],
        "hunks_truncated": diff_res["hunks_truncated"],
        "unified_diff": diff_res["unified_diff"],
        "unified_diff_truncated": diff_res["unified_diff_truncated"],
        "old_meta": {
            "size": len(old_bytes),
            "sha256": old_sha,
            "mtime": format_mtime_iso(old_mtime),
            "paragraph_count": len(old_paras),
        },
        "new_meta": {
            "size": len(new_bytes),
            "sha256": new_sha,
            "mtime": format_mtime_iso(new_mtime),
            "paragraph_count": len(new_paras),
        },
        "summary": diff_res["summary"],
    }


def diff_file_versions(
    old_bytes: bytes,
    new_bytes: bytes,
    filename: str,
    *,
    old_label: str | None = None,
    new_label: str | None = None,
    old_mtime: float | int | str | None = None,
    new_mtime: float | int | str | None = None,
    context_lines: int = 3,
    max_hunks: int = DEFAULT_DIFF_MAX_HUNKS,
) -> dict[str, Any]:
    """统一版本对比入口：按文件类型自动分发至文本、Excel(.xlsx)、Word(.docx)或二进制对比器。"""
    if not isinstance(old_bytes, (bytes, bytearray)) or not isinstance(
        new_bytes, (bytes, bytearray)
    ):
        raise TypeError("old_bytes 与 new_bytes 必须为 bytes")

    old_b = bytes(old_bytes)
    new_b = bytes(new_bytes)
    fname = filename or "unknown"
    kind, subtype = detect_file_kind(fname, new_b or old_b)
    lbl_old = old_label or f"old/{Path(fname).name}"
    lbl_new = new_label or f"new/{Path(fname).name}"

    if kind == "xlsx":
        return _diff_xlsx(
            old_b,
            new_b,
            filename=fname,
            old_mtime=old_mtime,
            new_mtime=new_mtime,
        )

    if kind == "docx":
        return _diff_docx(
            old_b,
            new_b,
            filename=fname,
            old_label=lbl_old,
            new_label=lbl_new,
            old_mtime=old_mtime,
            new_mtime=new_mtime,
            context_lines=context_lines,
            max_hunks=max_hunks,
        )

    if kind == "text":
        old_text, old_enc = decode_text_bytes(old_b)
        new_text, new_enc = decode_text_bytes(new_b)
        old_lines = old_text.splitlines()
        new_lines = new_text.splitlines()
        diff_res = _diff_lines_structured(
            old_lines,
            new_lines,
            old_label=lbl_old,
            new_label=lbl_new,
            context_lines=context_lines,
            max_hunks=max_hunks,
        )
        return {
            "ok": True,
            "kind": "text",
            "subtype": subtype,
            "filename": fname,
            "identical": diff_res["identical"],
            "hunks": diff_res["hunks"],
            "hunks_truncated": diff_res["hunks_truncated"],
            "unified_diff": diff_res["unified_diff"],
            "unified_diff_truncated": diff_res["unified_diff_truncated"],
            "old_meta": {
                "size": len(old_b),
                "sha256": compute_sha256(old_b),
                "mtime": format_mtime_iso(old_mtime),
                "encoding": old_enc,
                "lines": len(old_lines),
            },
            "new_meta": {
                "size": len(new_b),
                "sha256": compute_sha256(new_b),
                "mtime": format_mtime_iso(new_mtime),
                "encoding": new_enc,
                "lines": len(new_lines),
            },
            "summary": diff_res["summary"],
        }

    return _diff_binary(
        old_b,
        new_b,
        filename=fname,
        subtype=subtype,
        old_mtime=old_mtime,
        new_mtime=new_mtime,
    )


def diff_file_paths(
    old_path: str | os.PathLike[str],
    new_path: str | os.PathLike[str],
    *,
    filename: str | None = None,
    context_lines: int = 3,
    max_hunks: int = DEFAULT_DIFF_MAX_HUNKS,
) -> dict[str, Any]:
    """按两个本地文件路径读取字节与修改时间并执行版本对比。"""
    p_old = Path(os.path.expanduser(os.fspath(old_path)))
    p_new = Path(os.path.expanduser(os.fspath(new_path)))
    if not p_old.is_file():
        raise FileNotFoundError(f"旧版本文件不存在：{p_old}")
    if not p_new.is_file():
        raise FileNotFoundError(f"新版本文件不存在：{p_new}")

    old_stat = p_old.stat()
    new_stat = p_new.stat()
    resolved_name = filename or p_new.name or p_old.name
    return diff_file_versions(
        p_old.read_bytes(),
        p_new.read_bytes(),
        resolved_name,
        old_label=str(p_old.name),
        new_label=str(p_new.name),
        old_mtime=old_stat.st_mtime,
        new_mtime=new_stat.st_mtime,
        context_lines=context_lines,
        max_hunks=max_hunks,
    )


def _truncate_preview(text: str, max_chars: int) -> tuple[str, bool, int]:
    limit = max(64, int(max_chars))
    total = len(text)
    if total <= limit:
        return text, False, total
    suffix = f"\n... [已截断，共 {total} 字符，仅展示前 {limit} 字符]"
    return text[:limit] + suffix, True, total


def preview_file_version(
    file_bytes: bytes,
    filename: str,
    *,
    max_chars: int = DEFAULT_PREVIEW_MAX_CHARS,
) -> dict[str, Any]:
    """返回任意文件版本的可读文本预览（带超长截断保护）。"""
    if not isinstance(file_bytes, (bytes, bytearray)):
        raise TypeError("file_bytes 必须为 bytes")

    data = bytes(file_bytes)
    fname = filename or "unknown"
    sha256 = compute_sha256(data)
    kind, subtype = detect_file_kind(fname, data)
    meta: dict[str, Any] = {"subtype": subtype}

    if kind == "xlsx":
        try:
            sheets = parse_xlsx_sheets(data)
            lines: list[str] = []
            total_cells = 0
            for sheet_name, cells in sheets:
                lines.append(f"[{sheet_name}]")
                by_row: dict[int, list[tuple[int, str, str]]] = {}
                for ref, val in cells.items():
                    r_num, c_num, _ = _cell_sort_key(ref)
                    by_row.setdefault(r_num, []).append((c_num, ref, val))
                    total_cells += 1
                for r_num in sorted(by_row.keys()):
                    row_items = sorted(by_row[r_num], key=lambda x: x[0])
                    lines.append(" | ".join(f"{ref}: {val}" for _, ref, val in row_items))
            raw_preview = "\n".join(lines) if lines else "(空工作簿)"
            meta["sheet_count"] = len(sheets)
            meta["cell_count"] = total_cells
            preview_text, truncated, total_chars = _truncate_preview(raw_preview, max_chars)
            return {
                "ok": True,
                "filename": fname,
                "kind": "xlsx",
                "subtype": subtype,
                "size": len(data),
                "sha256": sha256,
                "truncated": truncated,
                "total_chars": total_chars,
                "preview": preview_text,
                "meta": meta,
            }
        except Exception as exc:
            meta["parse_warning"] = f"xlsx 解析失败：{exc}"
            kind = "binary"

    if kind == "docx":
        try:
            paras = parse_docx_paragraphs(data)
            raw_preview = "\n".join(paras) if paras else "(空文档)"
            meta["paragraph_count"] = len(paras)
            preview_text, truncated, total_chars = _truncate_preview(raw_preview, max_chars)
            return {
                "ok": True,
                "filename": fname,
                "kind": "docx",
                "subtype": subtype,
                "size": len(data),
                "sha256": sha256,
                "truncated": truncated,
                "total_chars": total_chars,
                "preview": preview_text,
                "meta": meta,
            }
        except Exception as exc:
            meta["parse_warning"] = f"docx 解析失败：{exc}"
            kind = "binary"

    if kind == "text":
        decoded, enc = decode_text_bytes(data)
        meta["encoding"] = enc
        meta["lines"] = len(decoded.splitlines())
        preview_text, truncated, total_chars = _truncate_preview(decoded, max_chars)
        return {
            "ok": True,
            "filename": fname,
            "kind": "text",
            "subtype": subtype,
            "size": len(data),
            "sha256": sha256,
            "truncated": truncated,
            "total_chars": total_chars,
            "preview": preview_text,
            "meta": meta,
        }

    # PDF / 二进制文件预览摘要
    pdf_header = None
    if data.startswith(b"%PDF-"):
        first_line = data[:32].split(b"\n", 1)[0].decode("ascii", errors="ignore").strip()
        if first_line:
            pdf_header = first_line
            meta["pdf_header"] = pdf_header
    header_hint = f"，文件头 {pdf_header}" if pdf_header else ""
    summary = (
        f"[二进制文件预览摘要] 文件：{Path(fname).name}，"
        f"类型：{subtype}，大小：{len(data)} 字节{header_hint}，"
        f"SHA-256：{sha256}"
    )
    preview_text, truncated, total_chars = _truncate_preview(summary, max_chars)
    return {
        "ok": True,
        "filename": fname,
        "kind": "binary",
        "subtype": subtype,
        "size": len(data),
        "sha256": sha256,
        "truncated": truncated,
        "total_chars": total_chars,
        "preview": preview_text,
        "meta": meta,
    }


def build_file_version_search_row(record: dict[str, Any]) -> dict[str, Any]:
    """将单条 file_versions 记录规范化为 smart_search 可检索的 row 字典（保留版本号锁字段）。"""
    version_id = str(
        record.get("version_id")
        or record.get("id")
        or f"v{record.get('version_no') or record.get('version') or '0'}"
    ).strip()
    source = str(record.get("source") or "FileVersion").strip() or "FileVersion"
    uid = version_id if ":" in version_id else f"{source}:{version_id}"

    file_path = str(
        record.get("file_path")
        or record.get("original_path")
        or record.get("source_file")
        or record.get("path")
        or ""
    ).strip()
    filename = str(
        record.get("filename")
        or record.get("file_name")
        or (Path(file_path).name if file_path else "")
    ).strip()

    raw_ver = (
        record.get("version_no")
        if record.get("version_no") is not None
        else (
            record.get("version_num")
            if record.get("version_num") is not None
            else (
                record.get("version_number")
                if record.get("version_number") is not None
                else record.get("version")
            )
        )
    )
    ver_str = str(raw_ver).strip().lstrip("vV") if raw_ver is not None and str(raw_ver).strip() else None

    summary = str(
        record.get("summary")
        or record.get("preview")
        or record.get("content_preview")
        or record.get("diff_summary")
        or record.get("text")
        or ""
    ).strip()

    ver_label = f"第{ver_str}版 (v{ver_str})" if ver_str else ""
    title_parts = [p for p in (filename, ver_label) if p]
    title = str(record.get("title") or " ".join(title_parts)).strip()
    name_parts = [p for p in (filename, ver_label, summary) if p]
    name = " ".join(name_parts).strip()

    row: dict[str, Any] = {
        "id": uid,
        "raw_id": version_id,
        "source": source,
        "name": name,
        "record_type": "file_version",
    }
    if title:
        row["title"] = title
    if ver_str is not None:
        row["version_no"] = ver_str
    if file_path:
        row["source_file"] = file_path
        row["path"] = file_path
    project = record.get("project")
    if isinstance(project, str) and project.strip():
        row["project"] = project.strip()
    ts = (
        record.get("captured_at")
        or record.get("timestamp")
        or record.get("created_at")
        or record.get("mtime")
    )
    if ts is not None and str(ts).strip():
        row["timestamp"] = format_mtime_iso(ts) if isinstance(ts, (int, float)) else str(ts).strip()
    sha = record.get("sha256") or record.get("content_sha256") or record.get("raw_sha256")
    if isinstance(sha, str) and sha.strip():
        row["sha256"] = sha.strip()
    return row
