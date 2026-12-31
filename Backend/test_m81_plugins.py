#!/usr/bin/env python3
"""M8.1-C 单元测试：单条解析、数据身份、11种格式、统一脱敏、来源区分、错误分类与时区处理。

仅使用合成样例，绝不读取真实用户库或凭据；建议在独立临时 HOME 下以 `python3 -B` 运行。
"""

from __future__ import annotations

from datetime import datetime, timezone
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent))

import source_plugins
from source_plugins import (
    classify_export_source,
    compute_sha256,
    extract_text_from_verified_raw,
    get_plugin,
    list_plugins,
    normalize_source_key,
    parse_export,
    redact_sensitive_text,
)


def _build_synthetic_docx(paragraphs: list[str], tables: list[list[list[str]]] | None = None) -> bytes:
    """构造含段落与表格的合成 DOCX 字节。"""
    body_parts: list[str] = []
    for p in paragraphs:
        body_parts.append(f"<w:p><w:r><w:t>{p}</w:t></w:r></w:p>")
    for tbl in tables or []:
        rows_xml = []
        for row in tbl:
            cells_xml = "".join(
                f"<w:tc><w:p><w:r><w:t>{cell}</w:t></w:r></w:p></w:tc>" for cell in row
            )
            rows_xml.append(f"<w:tr>{cells_xml}</w:tr>")
        body_parts.append(f"<w:tbl>{''.join(rows_xml)}</w:tbl>")

    doc_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f"<w:body>{''.join(body_parts)}</w:body>"
        "</w:document>"
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", '<?xml version="1.0" encoding="UTF-8"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"/>')
        zf.writestr("word/document.xml", doc_xml)
    return buf.getvalue()


def _build_full_office_xlsx() -> bytes:
    """构造完整办公软件结构（workbook + rels + 富文本 sharedStrings + 多工作表 + inlineStr + 公式结果 + 布尔值）的合成 XLSX。"""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "[Content_Types].xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"/>',
        )
        zf.writestr(
            "xl/workbook.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            "<sheets>"
            '<sheet name="预算汇总" sheetId="1" r:id="rId1"/>'
            '<sheet name="联系清单" sheetId="2" r:id="rId2"/>'
            "</sheets></workbook>",
        )
        zf.writestr(
            "xl/_rels/workbook.xml.rels",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
            '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet2.xml"/>'
            "</Relationships>",
        )
        zf.writestr(
            "xl/sharedStrings.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            "<si><r><t>算力</t></r><r><t>预算</t></r></si>"
            "<si><t>已批准</t></si>"
            "<si><t>负责人电话13812345678</t></si>"
            "</sst>",
        )
        zf.writestr(
            "xl/worksheets/sheet1.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
            '<row r="1">'
            '<c r="A1" t="s"><v>0</v></c>'
            '<c r="B1"><v>3200</v></c>'
            '<c r="C1" t="b"><v>1</v></c>'
            '<c r="D1" t="str"><f>CONCAT("A","B")</f><v>公式结果OK</v></c>'
            "</row>"
            '<row r="3">'
            '<c r="A3" t="inlineStr"><is><t>内联备注项</t></is></c>'
            '<c r="B3" t="s"><v>1</v></c>'
            "</row>"
            "</sheetData></worksheet>",
        )
        zf.writestr(
            "xl/worksheets/sheet2.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
            '<row r="1"><c r="A1" t="s"><v>2</v></c></row>'
            "</sheetData></worksheet>",
        )
    return buf.getvalue()


def _build_full_office_pptx() -> bytes:
    """构造完整办公软件结构（presentation + rels 决定幻灯片顺序 + 文本框 + 表格）的合成 PPTX。"""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "ppt/presentation.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<p:presentation xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            "<p:sldIdLst>"
            '<p:sldId id="256" r:id="rId2"/>'
            '<p:sldId id="257" r:id="rId1"/>'
            "</p:sldIdLst></p:presentation>",
        )
        zf.writestr(
            "ppt/_rels/presentation.xml.rels",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide" Target="slides/slide1.xml"/>'
            '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide" Target="slides/slide2.xml"/>'
            "</Relationships>",
        )
        zf.writestr(
            "ppt/slides/slide1.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
            'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
            "<p:cSld><p:spTree>"
            "<p:sp><p:txBody><a:p><a:r><a:t>第二页实验结论：联系人139-8765-4321</a:t></a:r></a:p></p:txBody></p:sp>"
            "</p:spTree></p:cSld></p:sld>",
        )
        zf.writestr(
            "ppt/slides/slide2.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
            'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
            "<p:cSld><p:spTree>"
            "<p:sp><p:txBody><a:p><a:r><a:t>首页封面：M8.1 架构汇报</a:t></a:r></a:p></p:txBody></p:sp>"
            "<p:graphicFrame><a:graphic><a:graphicData><a:tbl>"
            "<a:tr><a:tc><a:txBody><a:p><a:r><a:t>表格指标A</a:t></a:r></a:p></a:txBody></a:tc></a:tr>"
            "</a:tbl></a:graphicData></a:graphic></p:graphicFrame>"
            "</p:spTree></p:cSld></p:sld>",
        )
    return buf.getvalue()


def _build_synthetic_two_page_pdf(page1_text: str, page2_text: str) -> bytes:
    """用纯 Python 构造合法的 2 页 ASCII 文本 PDF（用于验证 macOS PDFKit 临时副本解析）。"""
    def _esc(s: str) -> str:
        return s.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")

    stream1 = f"BT /F1 12 Tf 50 700 Td ({_esc(page1_text)}) Tj ET".encode("latin-1")
    stream2 = f"BT /F1 12 Tf 50 700 Td ({_esc(page2_text)}) Tj ET".encode("latin-1")

    objs: list[bytes] = [
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n",
        b"2 0 obj\n<< /Type /Pages /Kids [3 0 R 4 0 R] /Count 2 >>\nendobj\n",
        b"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 5 0 R >> >> /Contents 6 0 R >>\nendobj\n",
        b"4 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 5 0 R >> >> /Contents 7 0 R >>\nendobj\n",
        b"5 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n",
        b"6 0 obj\n<< /Length " + str(len(stream1)).encode("ascii") + b" >>\nstream\n" + stream1 + b"\nendstream\nendobj\n",
        b"7 0 obj\n<< /Length " + str(len(stream2)).encode("ascii") + b" >>\nstream\n" + stream2 + b"\nendstream\nendobj\n",
    ]

    out = bytearray(b"%PDF-1.4\n")
    offsets: list[int] = [0]
    for obj in objs:
        offsets.append(len(out))
        out.extend(obj)
    xref_pos = len(out)
    out.extend(f"xref\n0 {len(objs) + 1}\n".encode("ascii"))
    out.extend(b"0000000000 65535 f \n")
    for off in offsets[1:]:
        out.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    out.extend(
        f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode("ascii")
    )
    return bytes(out)


class TestM81Plugins(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="pdm_m81_plugins_"))

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    # ------------------------------------------------------------------
    # 注册与接口兼容性
    # ------------------------------------------------------------------
    def test_documents_plugin_registered_and_verified_raw_no_fallback(self) -> None:
        plugin_names = {p["name"] for p in list_plugins()}
        self.assertIn("documents", plugin_names)
        self.assertIn("wechat", plugin_names)
        self.assertIn("codex", plugin_names)
        self.assertIn("antigravity", plugin_names)
        self.assertIsNotNone(get_plugin("documents"))
        self.assertEqual(normalize_source_key("普通文档"), "documents")
        self.assertEqual(normalize_source_key("文档"), "documents")
        # 禁止 wechat/documents 回退整文件原始文本
        self.assertIsNone(extract_text_from_verified_raw("整份文件机密内容", plugin_hint="wechat"))
        self.assertIsNone(extract_text_from_verified_raw("整份文件机密内容", plugin_hint="documents"))

    # ------------------------------------------------------------------
    # 02 / 07：单条定位、双模式 ID 一致、2000 行 CSV 严禁整文件泄漏
    # ------------------------------------------------------------------
    def test_02_07_dual_mode_same_ids_and_2000_row_csv_single_record(self) -> None:
        rows = ["id,时间,发送人,内容"]
        for i in range(1, 2001):
            if i == 1357:
                rows.append(f"row_{i},2026-12-30 10:15:00,张经理13812345678,命中目标行：项目甲交付确认，联系139-8765-4321")
            else:
                rows.append(f"row_{i},2026-12-30 09:00:00,成员{i},普通背景消息编号{i}")
        raw = ("\n".join(rows) + "\n").encode("utf-8")
        vpath = Path("/virtual/authorized/group_mix.csv")

        res_redacted = parse_export(vpath, raw, "wechat", local_original=False, timezone_name="Asia/Shanghai")
        res_original = parse_export(vpath, raw, "wechat", local_original=True, timezone_name="Asia/Shanghai")

        self.assertEqual(len(res_redacted.records), 2000)
        self.assertEqual(len(res_original.records), 2000)
        # 两种模式 ID 完全一致
        ids_redacted = [r.event_id for r in res_redacted.records]
        ids_original = [r.event_id for r in res_original.records]
        self.assertEqual(ids_redacted, ids_original)

        # 单条命中隔离与整文件摘要/范围
        hit_r = res_redacted.records[1356]
        hit_o = res_original.records[1356]
        self.assertEqual(hit_r.source_file, str(vpath))
        self.assertEqual(hit_r.byte_start, 0)
        self.assertEqual(hit_r.byte_end, len(raw))
        self.assertEqual(hit_r.raw_sha256, compute_sha256(raw))
        # 脱敏模式不含其他行、不含明文手机号
        self.assertIn("命中目标行", hit_r.text)
        self.assertNotIn("普通背景消息编号1", hit_r.text)
        self.assertNotIn("13812345678", hit_r.text)
        self.assertNotIn("139-8765-4321", hit_r.text)
        self.assertIn("138****5678", hit_r.text)
        self.assertIn("139****4321", hit_r.text)
        # 本机原文模式返回单条未脱敏原文（同样不含其他行）
        self.assertIn("13812345678", hit_o.text)
        self.assertIn("139-8765-4321", hit_o.text)
        self.assertNotIn("普通背景消息编号1", hit_o.text)

    # ------------------------------------------------------------------
    # 06：严格按传入 raw 字节解析、转换器只读临时副本、默认跳过符号链接
    # ------------------------------------------------------------------
    def test_06_raw_bytes_only_no_toctou_and_symlink_skipped(self) -> None:
        # 1. JSON：磁盘上放被篡改的内容，parse_export 必须只解析传入的 old_raw
        target_json = self.tmp / "toctou.json"
        old_raw = json.dumps([{"id": "m1", "sender": "甲", "content": "已授权旧字节内容"}], ensure_ascii=False).encode("utf-8")
        target_json.write_text('[{"id": "m1", "sender": "乙", "content": "磁盘被替换的新机密"}]', encoding="utf-8")

        res = parse_export(target_json, old_raw, "wechat", local_original=False)
        self.assertEqual(len(res.records), 1)
        self.assertIn("已授权旧字节内容", res.records[0].text)
        self.assertNotIn("磁盘被替换的新机密", res.records[0].text)
        self.assertEqual(res.records[0].raw_sha256, compute_sha256(old_raw))

        # 2. RTF（外部 textutil）：path 不存在于磁盘，仍通过临时副本成功解析
        rtf_raw = b"{\\rtf1\\ansi Hello Temp Copy RTF 13812345678}"
        ghost_rtf = self.tmp / "does_not_exist.rtf"
        res_rtf = parse_export(ghost_rtf, rtf_raw, "documents", local_original=False)
        self.assertIsNone(res_rtf.error_code)
        self.assertEqual(len(res_rtf.records), 1)
        self.assertEqual(res_rtf.records[0].source_file, str(ghost_rtf))
        self.assertIn("Hello Temp Copy RTF", res_rtf.records[0].text)
        self.assertIn("138****5678", res_rtf.records[0].text)
        self.assertNotIn("13812345678", res_rtf.records[0].text)

        # 3. PDF（外部 PDFKit）：磁盘 path 被篡改，仍严格解析传入的 pdf_raw
        pdf_raw = _build_synthetic_two_page_pdf("Page One Authorized 13812345678", "Page Two Summary")
        tampered_pdf = self.tmp / "tampered.pdf"
        tampered_pdf.write_bytes(b"NOT_A_PDF_TAMPERED_ON_DISK")
        res_pdf = parse_export(tampered_pdf, pdf_raw, "documents", local_original=False)
        self.assertIsNone(res_pdf.error_code)
        self.assertEqual(len(res_pdf.records), 2)
        self.assertIn("Page One Authorized", res_pdf.records[0].text)
        self.assertIn("138****5678", res_pdf.records[0].text)
        self.assertIn("Page Two Summary", res_pdf.records[1].text)
        self.assertEqual(res_pdf.records[0].raw_sha256, compute_sha256(pdf_raw))

        # 4. 符号链接默认跳过
        real_file = self.tmp / "secret.txt"
        real_file.write_text("外部机密文本", encoding="utf-8")
        sym_file = self.tmp / "link.txt"
        sym_file.symlink_to(real_file)
        wx_plugin = get_plugin("wechat")
        doc_plugin = get_plugin("documents")
        assert wx_plugin is not None and doc_plugin is not None
        self.assertFalse(wx_plugin.can_handle(sym_file))
        self.assertFalse(doc_plugin.can_handle(sym_file))
        sym_res = doc_plugin.extract_records(sym_file)
        self.assertEqual(sym_res.records, [])
        self.assertEqual(sym_res.error_code, "symlink_skipped")

    # ------------------------------------------------------------------
    # 08 / 30：11 种格式逐项解析（含完整办公 XLSX/PPTX/DOCX/DOC/RTF/PDF）+ 清晰错误码
    # ------------------------------------------------------------------
    def test_08_30_all_11_formats_and_error_taxonomy(self) -> None:
        # 1. TXT (documents)
        r_txt = parse_export(Path("/syn/note.txt"), "第一段内容\n\n第二段内容".encode("utf-8"), "documents")
        self.assertEqual(len(r_txt.records), 2)
        self.assertEqual(r_txt.records[0].role, "document")

        # 2. MD (with frontmatter & headings)
        md_raw = "---\nproject: 毕设实验\ndate: 2026-12-30 10:15:00\n---\n# 第一章\n正文A\n## 第二节\n正文B\n".encode("utf-8")
        r_md = parse_export(Path("/syn/report.md"), md_raw, "documents", timezone_name="Asia/Shanghai")
        self.assertEqual(len(r_md.records), 2)
        self.assertEqual(r_md.records[0].project, "毕设实验")
        self.assertEqual(r_md.records[0].timestamp, "2026-12-30T02:15:00Z")

        # 3. JSON
        r_json = parse_export(
            Path("/syn/chat.json"),
            json.dumps({"messages": [{"id": "1", "sender": "A", "content": "测试JSON"}]}).encode("utf-8"),
            "wechat",
        )
        self.assertEqual(len(r_json.records), 1)

        # 4. CSV (documents generic table)
        r_csv = parse_export(Path("/syn/table.csv"), "项目,预算\nM8.1,500元\n".encode("utf-8"), "documents")
        self.assertEqual(len(r_csv.records), 1)
        self.assertIn("项目: M8.1 | 预算: 500元", r_csv.records[0].text)

        # 5. HTML
        r_html = parse_export(
            Path("/syn/page.html"),
            b"<html><head><style>body{color:red}</style></head><body><h1>Title</h1><p>Body &amp; Text</p></body></html>",
            "documents",
        )
        self.assertEqual(len(r_html.records), 2)
        self.assertIn("Body & Text", r_html.records[1].text)

        # 6. DOCX (段落 + 表格)
        docx_raw = _build_synthetic_docx(
            ["评审意见段落，联系13812345678"],
            tables=[[["指标", "数值"], ["内存", "320MB"]]],
        )
        r_docx = parse_export(Path("/syn/review.docx"), docx_raw, "documents", local_original=False)
        self.assertIsNone(r_docx.error_code)
        self.assertEqual(len(r_docx.records), 3)
        self.assertIn("138****5678", r_docx.records[0].text)
        self.assertIn("内存 | 320MB", r_docx.records[2].text)
        self.assertIn(":docx:p1:", r_docx.records[0].event_id)
        self.assertIn(":docx:t1:r2:", r_docx.records[2].event_id)

        # 7. XLSX (完整办公结构：workbook + rels + 富文本 + 多sheet + 公式 + 布尔 + inlineStr)
        xlsx_raw = _build_full_office_xlsx()
        r_xlsx = parse_export(Path("/syn/budget.xlsx"), xlsx_raw, "documents", local_original=False)
        self.assertIsNone(r_xlsx.error_code)
        self.assertEqual(len(r_xlsx.records), 3)
        self.assertIn("算力预算 | 3200 | TRUE | 公式结果OK", r_xlsx.records[0].text)
        self.assertIn("内联备注项 | 已批准", r_xlsx.records[1].text)
        self.assertIn("负责人电话138****5678", r_xlsx.records[2].text)
        self.assertIn("预算汇总", r_xlsx.records[0].title or "")
        self.assertIn("联系清单", r_xlsx.records[2].title or "")

        # 8. PPTX (完整办公结构：presentation + rels 决定顺序 + 表格)
        pptx_raw = _build_full_office_pptx()
        r_pptx = parse_export(Path("/syn/slides.pptx"), pptx_raw, "documents", local_original=False)
        self.assertIsNone(r_pptx.error_code)
        self.assertEqual(len(r_pptx.records), 2)
        # rId2 -> slide2.xml 排第一页
        self.assertIn("[第1页]", r_pptx.records[0].text)
        self.assertIn("首页封面：M8.1 架构汇报", r_pptx.records[0].text)
        self.assertIn("表格指标A", r_pptx.records[0].text)
        # rId1 -> slide1.xml 排第二页且脱敏
        self.assertIn("[第2页]", r_pptx.records[1].text)
        self.assertIn("139****4321", r_pptx.records[1].text)
        self.assertNotIn("139-8765-4321", r_pptx.records[1].text)

        # 9. RTF
        r_rtf = parse_export(Path("/syn/memo.rtf"), b"{\\rtf1\\ansi Synthetic RTF Note}", "documents")
        self.assertIsNone(r_rtf.error_code)
        self.assertEqual(len(r_rtf.records), 1)
        self.assertIn("Synthetic RTF Note", r_rtf.records[0].text)

        # 10. DOC（用系统 textutil 从合成 RTF 现制合法 .doc 字节，仅在临时目录中）
        src_rtf = self.tmp / "gen.rtf"
        gen_doc = self.tmp / "gen.doc"
        src_rtf.write_bytes(b"{\\rtf1\\ansi Synthetic Legacy DOC 13812345678}")
        proc = subprocess.run(
            ["/usr/bin/textutil", "-convert", "doc", "-output", str(gen_doc), str(src_rtf)],
            capture_output=True,
            timeout=15,
        )
        self.assertEqual(proc.returncode, 0)
        doc_raw = gen_doc.read_bytes()
        r_doc = parse_export(Path("/syn/legacy.doc"), doc_raw, "documents", local_original=False)
        self.assertIsNone(r_doc.error_code)
        self.assertEqual(len(r_doc.records), 1)
        self.assertIn("Synthetic Legacy DOC", r_doc.records[0].text)
        self.assertIn("138****5678", r_doc.records[0].text)

        # 11. PDF
        pdf_raw = _build_synthetic_two_page_pdf("First Page", "Second Page")
        r_pdf = parse_export(Path("/syn/paper.pdf"), pdf_raw, "documents")
        self.assertIsNone(r_pdf.error_code)
        self.assertEqual(len(r_pdf.records), 2)
        self.assertIn(":pdf:p1:", r_pdf.records[0].event_id)
        self.assertIn(":pdf:p2:", r_pdf.records[1].event_id)

        # 错误分类（30：坏 DOCX 明示失败、不支持格式、空文件、坏 PDF、坏 JSON）
        bad_docx = parse_export(Path("/syn/broken.docx"), b"not-a-valid-zip-docx", "documents")
        self.assertEqual(bad_docx.records, [])
        self.assertEqual(bad_docx.error_code, "corrupt_file")
        self.assertEqual(bad_docx.invalid_lines, 1)
        self.assertTrue(bool(bad_docx.error_message))

        bad_pdf = parse_export(Path("/syn/broken.pdf"), b"corrupt-pdf-bytes", "documents")
        self.assertEqual(bad_pdf.error_code, "corrupt_file")

        bad_json = parse_export(Path("/syn/broken.json"), b"{bad json", "wechat")
        self.assertEqual(bad_json.error_code, "corrupt_file")

        unsupported = parse_export(Path("/syn/archive.bin"), b"\x00\x01\x02", "documents")
        self.assertEqual(unsupported.error_code, "unsupported_format")

        empty = parse_export(Path("/syn/empty.txt"), b"", "documents")
        self.assertEqual(empty.error_code, "empty_file")

    # ------------------------------------------------------------------
    # 09：统一脱敏（中文相邻、空格、连字符、发送人/会话名/标题）且不过度打码
    # ------------------------------------------------------------------
    def test_09_unified_redaction_and_no_over_redaction(self) -> None:
        raw_text = (
            "中文相邻手机13812345678请查收；空格手机139 8765 4321；连字符186-0000-1234；"
            "国际号+86 137-1111-2222；密钥sk-abcdefghijklmnop123456结束；"
            "身份证11010119900101123X和110101-19900101-1234；"
            "银行卡6222021234567890123与6222 0212 3456 7890；邮箱alice.wang@example.com。"
            "保留日期2026-12-30，版本v0.8.1与1.2.3.4，业务编号TITA-55、ORD-20261230-001，"
            "公告编号2026123000012345，京公网安备11010502030143号。"
        )
        redacted = redact_sensitive_text(raw_text)
        for secret in (
            "13812345678",
            "139 8765 4321",
            "186-0000-1234",
            "137-1111-2222",
            "sk-abcdefghijklmnop123456",
            "11010119900101123X",
            "110101-19900101-1234",
            "6222021234567890123",
            "6222 0212 3456 7890",
            "alice.wang@example.com",
        ):
            self.assertNotIn(secret, redacted)

        self.assertIn("138****5678", redacted)
        self.assertIn("139****4321", redacted)
        self.assertIn("186****1234", redacted)
        self.assertIn("[已脱敏密钥]", redacted)
        self.assertIn("a***@example.com", redacted)

        # 普通日期、版本号、业务编号与公告编号不过度打码
        for keep in (
            "2026-12-30",
            "v0.8.1",
            "1.2.3.4",
            "TITA-55",
            "ORD-20261230-001",
            "公告编号2026123000012345",
            "京公网安备11010502030143号",
        ):
            self.assertIn(keep, redacted)

        # 发送人、会话名、标题全部脱敏，且 event_id 不含敏感原串
        payload = json.dumps(
            [
                {
                    "id": "m9",
                    "sender": "王总13812345678",
                    "room": "客户13987654321沟通群",
                    "content": "请发至bob@example.com",
                    "timestamp": "2026-12-30 10:15:00",
                }
            ],
            ensure_ascii=False,
        ).encode("utf-8")
        res = parse_export(Path("/syn/客户13987654321.json"), payload, "wechat", local_original=False)
        rec = res.records[0]
        for field_val in (rec.text, rec.title or "", rec.project or "", rec.session_id or "", rec.event_id):
            self.assertNotIn("13812345678", field_val)
            self.assertNotIn("13987654321", field_val)
            self.assertNotIn("bob@example.com", field_val)

    # ------------------------------------------------------------------
    # 10：身份含路径且稳定（同名文件不冲突、重排/修改/重复消息/改名）
    # ------------------------------------------------------------------
    def test_10_identity_path_scoped_stable_reorder_modify_and_duplicates(self) -> None:
        raw = json.dumps(
            [
                {"id": "msg_a", "sender": "甲", "content": "第一条"},
                {"id": "msg_b", "sender": "乙", "content": "第二条"},
            ],
            ensure_ascii=False,
        ).encode("utf-8")

        # 两个同名不同目录的文件，ID 必须不同
        res_a = parse_export(Path("/dirA/chat.json"), raw, "wechat")
        res_b = parse_export(Path("/dirB/chat.json"), raw, "wechat")
        self.assertNotEqual(res_a.records[0].event_id, res_b.records[0].event_id)
        self.assertEqual(res_a.records[0].source_file, "/dirA/chat.json")
        self.assertEqual(res_b.records[0].source_file, "/dirB/chat.json")

        # 重排 JSON 消息：显式 ID 保持不变
        reordered = json.dumps(
            [
                {"id": "msg_b", "sender": "乙", "content": "第二条"},
                {"id": "msg_a", "sender": "甲", "content": "第一条"},
            ],
            ensure_ascii=False,
        ).encode("utf-8")
        res_reordered = parse_export(Path("/dirA/chat.json"), reordered, "wechat")
        self.assertEqual(res_reordered.records[0].event_id, res_a.records[1].event_id)
        self.assertEqual(res_reordered.records[1].event_id, res_a.records[0].event_id)

        # 同文件内完全重复的两条无 ID 消息：各自去重编号不静默丢失
        dup_raw = json.dumps(
            [
                {"sender": "甲", "content": "收到", "timestamp": "2026-12-30 10:00:00"},
                {"sender": "甲", "content": "收到", "timestamp": "2026-12-30 10:00:00"},
            ],
            ensure_ascii=False,
        ).encode("utf-8")
        res_dup = parse_export(Path("/dirA/dup.json"), dup_raw, "wechat")
        self.assertEqual(len(res_dup.records), 2)
        self.assertNotEqual(res_dup.records[0].event_id, res_dup.records[1].event_id)

        # CSV 同行修改后旧 ID 不指向新消息
        csv_v1 = "时间,发送人,内容\n2026-12-30 10:00:00,甲,旧内容\n".encode("utf-8")
        csv_v2 = "时间,发送人,内容\n2026-12-30 10:00:00,甲,新内容\n".encode("utf-8")
        id_v1 = parse_export(Path("/dirA/log.csv"), csv_v1, "wechat").records[0].event_id
        id_v2 = parse_export(Path("/dirA/log.csv"), csv_v2, "wechat").records[0].event_id
        self.assertNotEqual(id_v1, id_v2)

    # ------------------------------------------------------------------
    # 29 / 30：普通资料与微信区分、日记不算聊天、单字回复与噪音规则统一、计数对账
    # ------------------------------------------------------------------
    def test_29_30_classification_diary_single_char_and_reconciliation(self) -> None:
        # 日记 TXT 不自动算聊天
        diary_raw = "2026年12月30日 晴\n今天完成了 M8.1 单元测试。\n".encode("utf-8")
        cls_diary = classify_export_source(Path("/notes/日记.txt"), diary_raw)
        self.assertEqual(cls_diary["suggested_source"], "documents")
        self.assertFalse(cls_diary["uncertain"])

        # 微信 TXT 准确识别为 wechat
        wx_txt_raw = (
            "王老师 2026-12-30 10:15:00\n好\n\n"
            "王老师 2026-12-30 10:15:05\n[图片]\n\n"
            "小丁 2026-12-30 10:15:10\n请看[图片]里的实验数据\n"
        ).encode("utf-8")
        cls_wx = classify_export_source(Path("/exports/chat.txt"), wx_txt_raw)
        self.assertEqual(cls_wx["suggested_source"], "wechat")
        self.assertFalse(cls_wx["uncertain"])

        # 单字回复（"好"）在 TXT / CSV / JSON 均保留，纯 [图片]/[动画表情] 均过滤，含正文+[图片] 保留
        wx_csv_raw = (
            "时间,发送人,内容\n"
            "2026-12-30 10:15:00,王老师,好\n"
            "2026-12-30 10:15:05,王老师,[动画表情]\n"
            "2026-12-30 10:15:10,小丁,请看[图片]里的实验数据\n"
        ).encode("utf-8")
        wx_json_raw = json.dumps(
            {
                "messages": [
                    {"id": "1", "sender": "王老师", "content": "好", "timestamp": "2026-12-30 10:15:00"},
                    {"id": "2", "sender": "王老师", "content": "[撤回了一条消息]", "timestamp": "2026-12-30 10:15:05"},
                    {"id": "3", "sender": "小丁", "content": "请看[图片]里的实验数据", "timestamp": "2026-12-30 10:15:10"},
                ]
            },
            ensure_ascii=False,
        ).encode("utf-8")

        for name, raw in (("a.txt", wx_txt_raw), ("a.csv", wx_csv_raw), ("a.json", wx_json_raw)):
            res = parse_export(Path(f"/wx/{name}"), raw, "wechat", timezone_name="Asia/Shanghai")
            self.assertEqual(len(res.records), 2, msg=f"format={name}")
            self.assertEqual(res.skipped_items, 1, msg=f"format={name}")
            self.assertEqual(res.total_items, 3, msg=f"format={name}")
            self.assertEqual(len(res.records) + res.skipped_items + res.invalid_lines, res.total_items)
            self.assertEqual(res.records[0].text, "[王老师] 好")
            self.assertIn("请看[图片]里的实验数据", res.records[1].text)

        # 不确定分类的通用 JSON 标记 uncertain=True，可改选
        amb_json = json.dumps([{"text": "一段笔记"}]).encode("utf-8")
        cls_amb = classify_export_source(Path("/misc/data.json"), amb_json)
        self.assertTrue(cls_amb["uncertain"])

    # ------------------------------------------------------------------
    # 32：时区解析（北京时间 10:15 不变 18:15、跨日、带偏移保留原偏移）
    # ------------------------------------------------------------------
    def test_32_timezone_naive_offset_and_cross_day(self) -> None:
        raw = json.dumps(
            [
                # 无时区北京时间 10:15 -> UTC 02:15 -> 转回北京仍为 10:15（绝不变成 18:15）
                {"id": "t1", "sender": "甲", "content": "上午会议", "timestamp": "2026-12-30 10:15:00"},
                # 跨日（北京时间凌晨 01:30 -> UTC 前一日 17:30）
                {"id": "t2", "sender": "甲", "content": "凌晨提交", "timestamp": "2026-12-30 01:30:00"},
                # 带 +09:00 偏移（东京 10:15 -> UTC 01:15，按原偏移解析不受 Asia/Shanghai 覆盖）
                {"id": "t3", "sender": "乙", "content": "东京时间", "timestamp": "2026-12-30T10:15:00+09:00"},
                # 带 -05:00 偏移跨日（纽约 23:30 -> UTC 次日 04:30）
                {"id": "t4", "sender": "丙", "content": "纽约晚间", "timestamp": "2026-12-30T23:30:00-05:00"},
            ],
            ensure_ascii=False,
        ).encode("utf-8")

        res = parse_export(Path("/wx/tz.json"), raw, "wechat", timezone_name="Asia/Shanghai")
        self.assertEqual(len(res.records), 4)
        self.assertEqual(res.records[0].timestamp, "2026-12-30T02:15:00Z")
        self.assertEqual(res.records[1].timestamp, "2026-12-29T17:30:00Z")
        self.assertEqual(res.records[2].timestamp, "2026-12-30T01:15:00Z")
        self.assertEqual(res.records[3].timestamp, "2026-12-31T04:30:00Z")

        # 还原到北京时间验证 10:15 不变成 18:15
        dt_sh = datetime.fromisoformat(res.records[0].timestamp.replace("Z", "+00:00")).astimezone(
            ZoneInfo("Asia/Shanghai")
        )
        self.assertEqual((dt_sh.year, dt_sh.month, dt_sh.day, dt_sh.hour, dt_sh.minute), (2026, 12, 30, 10, 15))

        # 微信角色明确为 wechat，不混作 AI 对话
        for rec in res.records:
            self.assertEqual(rec.source, "wechat")
            self.assertEqual(rec.role, "wechat")


if __name__ == "__main__":
    unittest.main()
