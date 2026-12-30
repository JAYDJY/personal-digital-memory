"""M4-B 独立测试：文本/Excel(.xlsx)/Word(.docx)/PDF 版本差异对比、预览、历史版本检索融合与防错引。"""

from __future__ import annotations

import base64
from contextlib import closing
import hashlib
import io
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from xml.sax.saxutils import escape as xml_escape
import zipfile

BACKEND_DIR = Path(__file__).resolve().parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import bridge  # noqa: E402
import collector  # noqa: E402
import offline  # noqa: E402
import version_diff  # noqa: E402


def _build_real_xlsx_bytes(sheets: list[tuple[str, list[list[str | int | float]]]]) -> bytes:
    """用纯标准库 zipfile 构造真实合法的 .xlsx 字节流（包含 sharedStrings.xml 与 sheet*.xml）。"""
    shared_strings: list[str] = []
    ss_index: dict[str, int] = {}

    def _intern(s: str) -> int:
        if s not in ss_index:
            ss_index[s] = len(shared_strings)
            shared_strings.append(s)
        return ss_index[s]

    def _col_letters(idx: int) -> str:
        out: list[str] = []
        n = idx
        while n > 0:
            n, rem = divmod(n - 1, 26)
            out.append(chr(ord("A") + rem))
        return "".join(reversed(out))

    sheet_xmls: list[tuple[str, str]] = []
    for s_idx, (sheet_name, rows) in enumerate(sheets, start=1):
        row_xml_parts: list[str] = []
        for r_idx, row in enumerate(rows, start=1):
            cell_xml_parts: list[str] = []
            for c_idx, val in enumerate(row, start=1):
                if val is None or val == "":
                    continue
                ref = f"{_col_letters(c_idx)}{r_idx}"
                if isinstance(val, (int, float)) and not isinstance(val, bool):
                    cell_xml_parts.append(f'<c r="{ref}"><v>{val}</v></c>')
                else:
                    si = _intern(str(val))
                    cell_xml_parts.append(f'<c r="{ref}" t="s"><v>{si}</v></c>')
            row_xml_parts.append(f'<row r="{r_idx}">{"".join(cell_xml_parts)}</row>')
        sheet_xml = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            f'<sheetData>{"".join(row_xml_parts)}</sheetData>'
            "</worksheet>"
        )
        sheet_xmls.append((sheet_name, sheet_xml))

    sst_items = "".join(f"<si><t>{xml_escape(s)}</t></si>" for s in shared_strings)
    sst_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        f'count="{len(shared_strings)}" uniqueCount="{len(shared_strings)}">'
        f"{sst_items}</sst>"
    )

    wb_sheets = "".join(
        f'<sheet name="{xml_escape(name)}" sheetId="{i}" r:id="rId{i}"/>'
        for i, (name, _) in enumerate(sheet_xmls, start=1)
    )
    wb_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        f"<sheets>{wb_sheets}</sheets></workbook>"
    )

    rels_items = "".join(
        f'<Relationship Id="rId{i}" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
        f'Target="worksheets/sheet{i}.xml"/>'
        for i in range(1, len(sheet_xmls) + 1)
    )
    rels_items += (
        f'<Relationship Id="rId{len(sheet_xmls) + 1}" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/sharedStrings" '
        'Target="sharedStrings.xml"/>'
    )
    wb_rels_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        f"{rels_items}</Relationships>"
    )

    root_rels_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
        'Target="xl/workbook.xml"/>'
        "</Relationships>"
    )

    sheet_overrides = "".join(
        f'<Override PartName="/xl/worksheets/sheet{i}.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        for i in range(1, len(sheet_xmls) + 1)
    )
    content_types_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        f"{sheet_overrides}"
        '<Override PartName="/xl/sharedStrings.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml"/>'
        "</Types>"
    )

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types_xml)
        zf.writestr("_rels/.rels", root_rels_xml)
        zf.writestr("xl/workbook.xml", wb_xml)
        zf.writestr("xl/_rels/workbook.xml.rels", wb_rels_xml)
        zf.writestr("xl/sharedStrings.xml", sst_xml)
        for i, (_, s_xml) in enumerate(sheet_xmls, start=1):
            zf.writestr(f"xl/worksheets/sheet{i}.xml", s_xml)
    return buf.getvalue()


def _build_real_docx_bytes(
    paragraphs: list[str],
    table_rows: list[list[str]] | None = None,
) -> bytes:
    """用纯标准库 zipfile 构造真实合法的 .docx 字节流（包含 word/document.xml）。"""
    p_xml = "".join(
        f"<w:p><w:r><w:t>{xml_escape(p)}</w:t></w:r></w:p>"
        for p in paragraphs
    )
    tbl_xml = ""
    if table_rows:
        tr_parts: list[str] = []
        for row in table_rows:
            tc_parts = [
                f"<w:tc><w:p><w:r><w:t>{xml_escape(cell)}</w:t></w:r></w:p></w:tc>"
                for cell in row
            ]
            tr_parts.append(f"<w:tr>{''.join(tc_parts)}</w:tr>")
        tbl_xml = f"<w:tbl>{''.join(tr_parts)}</w:tbl>"

    doc_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f"<w:body>{p_xml}{tbl_xml}</w:body>"
        "</w:document>"
    )
    content_types_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/word/document.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
        "</Types>"
    )
    root_rels_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
        'Target="word/document.xml"/>'
        "</Relationships>"
    )

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types_xml)
        zf.writestr("_rels/.rels", root_rels_xml)
        zf.writestr("word/document.xml", doc_xml)
    return buf.getvalue()


class TestM4DiffAndSearch(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="pdm_m4_b_")
        self.root = Path(self._tmp.name)
        self.db_path = self.root / "memory.sqlite"
        self.snap_dir = self.root / "snapshots"
        self.snap_dir.mkdir(parents=True, exist_ok=True)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_text_a_b_c_structured_diff_and_preview_truncation(self) -> None:
        ver_a = "# 毕设方案\n第一行背景说明\n报价：299元\n状态：草稿\n".encode("utf-8")
        ver_b = "# 毕设方案\n第一行背景说明\n报价：259元\n状态：评审中\n补充：支持离线校验\n".encode("utf-8")
        ver_c = "# 毕设方案\n第一行背景说明\n报价：239元\n状态：终稿\n补充：支持离线校验\n验收：全部通过\n".encode("utf-8")

        ab = version_diff.diff_file_versions(ver_a, ver_b, "plan.md")
        self.assertTrue(ab["ok"])
        self.assertEqual(ab["kind"], "text")
        self.assertEqual(ab["subtype"], "md")
        self.assertFalse(ab["identical"])
        self.assertEqual(ab["summary"]["removed_lines"], 2)
        self.assertEqual(ab["summary"]["added_lines"], 3)
        self.assertEqual(ab["summary"]["unchanged_lines"], 2)
        self.assertGreaterEqual(len(ab["hunks"]), 1)
        self.assertIn("-报价：299元", ab["unified_diff"])
        self.assertIn("+报价：259元", ab["unified_diff"])

        bc = version_diff.diff_file_versions(ver_b, ver_c, "plan.md")
        self.assertEqual(bc["summary"]["removed_lines"], 2)
        self.assertEqual(bc["summary"]["added_lines"], 3)
        self.assertIn("-报价：259元", bc["unified_diff"])
        self.assertIn("+报价：239元", bc["unified_diff"])

        same = version_diff.diff_file_versions(ver_c, ver_c, "plan.md")
        self.assertTrue(same["identical"])
        self.assertEqual(same["summary"]["added_lines"], 0)
        self.assertEqual(same["summary"]["removed_lines"], 0)

        # 超长预览截断保护
        long_bytes = ("很长的日志行 0123456789\n" * 500).encode("utf-8")
        prev = version_diff.preview_file_version(long_bytes, "big.log", max_chars=200)
        self.assertTrue(prev["ok"])
        self.assertTrue(prev["truncated"])
        self.assertGreater(prev["total_chars"], 200)
        self.assertIn("已截断", prev["preview"])

    def test_real_xlsx_c2_299_to_259_to_239_cell_diff_and_preview(self) -> None:
        xlsx_v1 = _build_real_xlsx_bytes(
            [("Sheet1", [["商品", "规格", "单价"], ["无线耳机", "标准版", 299], ["数据线", "1米", 39]])]
        )
        xlsx_v2 = _build_real_xlsx_bytes(
            [("Sheet1", [["商品", "规格", "单价"], ["无线耳机", "标准版", 259], ["数据线", "1米", 39]])]
        )
        xlsx_v3 = _build_real_xlsx_bytes(
            [
                (
                    "Sheet1",
                    [
                        ["商品", "规格", "单价", "备注"],
                        ["无线耳机", "标准版", 239, "双十一促销"],
                        ["数据线", "1米", 39, ""],
                    ],
                )
            ]
        )

        diff_12 = version_diff.diff_file_versions(xlsx_v1, xlsx_v2, "报价表.xlsx")
        self.assertTrue(diff_12["ok"])
        self.assertEqual(diff_12["kind"], "xlsx")
        self.assertFalse(diff_12["identical"])
        self.assertEqual(len(diff_12["changes"]), 1)
        ch12 = diff_12["changes"][0]
        self.assertEqual(ch12["ref"], "Sheet1!C2")
        self.assertEqual(ch12["old_value"], "299")
        self.assertEqual(ch12["new_value"], "259")
        self.assertEqual(ch12["display"], "Sheet1!C2: 299 -> 259")

        diff_23 = version_diff.diff_file_versions(xlsx_v2, xlsx_v3, "报价表.xlsx")
        self.assertEqual(diff_23["kind"], "xlsx")
        displays_23 = [c["display"] for c in diff_23["changes"]]
        self.assertIn("Sheet1!C2: 259 -> 239", displays_23)
        self.assertIn("Sheet1!D1: (空) -> 备注", displays_23)
        self.assertIn("Sheet1!D2: (空) -> 双十一促销", displays_23)

        diff_13 = version_diff.diff_file_versions(xlsx_v1, xlsx_v3, "报价表.xlsx")
        c2_changes = [c for c in diff_13["changes"] if c["ref"] == "Sheet1!C2"]
        self.assertEqual(len(c2_changes), 1)
        self.assertEqual(c2_changes[0]["display"], "Sheet1!C2: 299 -> 239")

        prev = version_diff.preview_file_version(xlsx_v2, "报价表.xlsx")
        self.assertEqual(prev["kind"], "xlsx")
        self.assertIn("[Sheet1]", prev["preview"])
        self.assertIn("C2: 259", prev["preview"])
        self.assertIn("无线耳机", prev["preview"])

        # 损坏的 xlsx 优雅降级为二进制对比而不抛异常
        corrupt = version_diff.diff_file_versions(b"not-a-zip-1", b"not-a-zip-22", "broken.xlsx")
        self.assertTrue(corrupt["ok"])
        self.assertEqual(corrupt["kind"], "binary")
        self.assertIn("parse_warning", corrupt)

    def test_real_docx_paragraph_and_table_diff_and_preview(self) -> None:
        docx_v1 = _build_real_docx_bytes(
            ["第一章 绪论", "系统采用本地离线架构。", "计划交付时间：2026年5月"],
            table_rows=[["模块", "负责人"], ["检索", "B组"]],
        )
        docx_v2 = _build_real_docx_bytes(
            ["第一章 绪论", "系统采用本地离线且可校验架构。", "计划交付时间：2026年5月", "新增：支持文件版本对比。"],
            table_rows=[["模块", "负责人"], ["检索与版本对比", "B组"]],
        )

        diff = version_diff.diff_file_versions(docx_v1, docx_v2, "论文初稿.docx")
        self.assertTrue(diff["ok"])
        self.assertEqual(diff["kind"], "docx")
        self.assertFalse(diff["identical"])
        self.assertIn("-系统采用本地离线架构。", diff["unified_diff"])
        self.assertIn("+系统采用本地离线且可校验架构。", diff["unified_diff"])
        self.assertIn("+新增：支持文件版本对比。", diff["unified_diff"])
        self.assertIn("+检索与版本对比 | B组", diff["unified_diff"])

        prev = version_diff.preview_file_version(docx_v2, "论文初稿.docx")
        self.assertEqual(prev["kind"], "docx")
        self.assertIn("系统采用本地离线且可校验架构。", prev["preview"])

    def test_pdf_binary_diff_summary_and_preview(self) -> None:
        pdf_v1 = b"%PDF-1.7\n1 0 obj << /Type /Catalog >> endobj\n%%EOF\n"
        pdf_v2 = b"%PDF-1.7\n1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n%%EOF\n"
        diff = version_diff.diff_file_versions(
            pdf_v1,
            pdf_v2,
            "验收报告.pdf",
            old_mtime="2026-05-01T10:00:00Z",
            new_mtime="2026-05-02T12:30:00Z",
        )
        self.assertTrue(diff["ok"])
        self.assertEqual(diff["kind"], "binary")
        self.assertEqual(diff["subtype"], "pdf")
        self.assertFalse(diff["identical"])
        self.assertEqual(diff["summary"]["size_delta"], len(pdf_v2) - len(pdf_v1))
        self.assertEqual(diff["old_meta"]["sha256"], hashlib.sha256(pdf_v1).hexdigest())
        self.assertEqual(diff["new_meta"]["sha256"], hashlib.sha256(pdf_v2).hexdigest())
        self.assertEqual(diff["old_meta"]["mtime"], "2026-05-01T10:00:00Z")
        self.assertEqual(diff["new_meta"]["mtime"], "2026-05-02T12:30:00Z")

        prev = version_diff.preview_file_version(pdf_v1, "验收报告.pdf")
        self.assertEqual(prev["kind"], "binary")
        self.assertIn("%PDF-1.7", prev["preview"])
        self.assertIn(hashlib.sha256(pdf_v1).hexdigest(), prev["preview"])

    def test_file_versions_search_fusion_and_p1_5_version_lock(self) -> None:
        # 构造三个真实 .xlsx 快照并写入 SQLite file_versions 表
        versions = [
            (
                "fv_1",
                1,
                299,
                "2026-05-01T09:00:00Z",
                "2026年3月2日初始报价：无线耳机单价299元",  # 故意在 v1 摘要中放数字 2、3，验证不会被错引！
            ),
            (
                "fv_2",
                2,
                259,
                "2026-05-02T09:00:00Z",
                "2026年5月调整报价：Sheet1!C2 299 -> 259",
            ),
            (
                "fv_3",
                3,
                239,
                "2026-05-03T09:00:00Z",
                "2026年5月终版促销报价：Sheet1!C2 259 -> 239",
            ),
        ]

        with closing(sqlite3.connect(self.db_path)) as conn, conn:
            collector._init_db(conn)
            conn.execute(
                """
                CREATE TABLE file_versions (
                    version_id TEXT PRIMARY KEY,
                    file_path TEXT NOT NULL,
                    filename TEXT NOT NULL,
                    version_no INTEGER NOT NULL,
                    summary TEXT NOT NULL,
                    sha256 TEXT NOT NULL,
                    snapshot_path TEXT NOT NULL,
                    project TEXT,
                    captured_at TEXT NOT NULL
                )
                """
            )
            for vid, vno, price, ts, summary in versions:
                raw = _build_real_xlsx_bytes(
                    [("Sheet1", [["商品", "规格", "单价"], ["无线耳机", "标准版", price]])]
                )
                snap_file = self.snap_dir / f"quote_{vid}.xlsx"
                snap_file.write_bytes(raw)
                sha = hashlib.sha256(raw).hexdigest()
                conn.execute(
                    """
                    INSERT INTO file_versions (
                        version_id, file_path, filename, version_no, summary,
                        sha256, snapshot_path, project, captured_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        vid,
                        "/authorized/报价中心/报价表.xlsx",
                        "报价表.xlsx",
                        vno,
                        summary,
                        sha,
                        str(snap_file),
                        "报价中心",
                        ts,
                    ),
                )

        # 1. 搜「报价表 第 2 版」「报价表第2版」「报价表 第二版」「报价表 v2」均精准命中 fv_2，绝不错引 v1/v3
        for q in ("报价表 第 2 版", "报价表第2版", "报价表 第二版", "报价表 v2"):
            res = offline.query(self.db_path, q)
            self.assertEqual(res["status"], "FOUND", f"query={q!r} -> {res}")
            self.assertEqual(res["ids"], ["FileVersion:fv_2"])
            self.assertTrue(res["evidence_valid"])
            self.assertIn("259", res["quote"])
            self.assertNotIn("299", res["quote"])
            self.assertNotIn("239", res["quote"])

        # 2. 搜不存在的版本「报价表 第 99 版」-> 严格 UNKNOWN（P1-5 版本锁绝不降级错引）
        res_missing = offline.query(self.db_path, "报价表 第 99 版")
        self.assertEqual(res_missing["status"], "UNKNOWN")
        self.assertIsNone(res_missing["quote"])
        self.assertFalse(res_missing["evidence_valid"])

        # 3. 不指定版本号搜「报价表」-> 多版本返回 ASK 且不泄露正文，显式选 fv_3 后返回 FOUND
        res_ask = offline.query(self.db_path, "报价表")
        self.assertEqual(res_ask["status"], "ASK")
        self.assertEqual(len(res_ask["ids"]), 3)
        self.assertIsNone(res_ask["quote"])
        self.assertNotIn("299", res_ask["question"])
        self.assertNotIn("259", res_ask["question"])
        self.assertNotIn("239", res_ask["question"])

        res_sel = offline.select_id(self.db_path, "FileVersion:fv_3")
        self.assertEqual(res_sel["status"], "FOUND")
        self.assertTrue(res_sel["evidence_valid"])
        self.assertIn("239", res_sel["quote"])

        # 4. 篡改 v2 快照后，检索与单选均严格拒答 UNKNOWN
        (self.snap_dir / "quote_fv_2.xlsx").write_bytes(b"tampered-bytes")
        res_tampered = offline.query(self.db_path, "报价表 第 2 版")
        self.assertEqual(res_tampered["status"], "UNKNOWN")
        self.assertFalse(res_tampered["evidence_valid"])
        self.assertIsNone(res_tampered["quote"])

        res_sel_tampered = offline.select_id(self.db_path, "FileVersion:fv_2")
        self.assertEqual(res_sel_tampered["status"], "UNKNOWN")
        self.assertFalse(res_sel_tampered["evidence_valid"])

    def test_bridge_preview_and_diff_actions_cli_and_python(self) -> None:
        # 准备两个真实 .xlsx 文件路径
        p1 = self.root / "price_v1.xlsx"
        p2 = self.root / "price_v2.xlsx"
        b1 = _build_real_xlsx_bytes([("Sheet1", [["名称", "类别", "价格"], ["键盘", "外设", 299]])])
        b2 = _build_real_xlsx_bytes([("Sheet1", [["名称", "类别", "价格"], ["键盘", "外设", 259]])])
        p1.write_bytes(b1)
        p2.write_bytes(b2)

        # 1. bridge.run_action: 按路径对比
        res_path_diff = bridge.run_action(
            self.db_path,
            "diff_file_versions",
            payload={"old_path": str(p1), "new_path": str(p2), "filename": "报价表.xlsx"},
        )
        self.assertTrue(res_path_diff["ok"])
        self.assertEqual(res_path_diff["kind"], "xlsx")
        self.assertEqual(res_path_diff["changes"][0]["display"], "Sheet1!C2: 299 -> 259")

        # 2. bridge.run_action: 按 base64 预览（完全解耦于 M4-C 与本地磁盘）
        res_b64_prev = bridge.run_action(
            self.db_path,
            "preview_file_version",
            payload={
                "filename": "报价表.xlsx",
                "content_base64": base64.b64encode(b2).decode("ascii"),
            },
        )
        self.assertTrue(res_b64_prev["ok"])
        self.assertEqual(res_b64_prev["kind"], "xlsx")
        self.assertIn("C2: 259", res_b64_prev["preview"])

        # 3. CLI --action 协议端到端调用
        proc = subprocess.run(
            [
                sys.executable,
                str(BACKEND_DIR / "bridge.py"),
                "--db",
                str(self.db_path),
                "--action",
                "diff_file_versions",
                "--payload",
                json.dumps(
                    {
                        "filename": "notes.md",
                        "old_content": "第一行\n旧内容\n",
                        "new_content": "第一行\n新内容\n新增行\n",
                    },
                    ensure_ascii=False,
                ),
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        cli_json = json.loads(proc.stdout)
        self.assertTrue(cli_json["ok"])
        self.assertEqual(cli_json["action"], "diff_file_versions")
        self.assertEqual(cli_json["kind"], "text")
        self.assertEqual(cli_json["summary"]["removed_lines"], 1)
        self.assertEqual(cli_json["summary"]["added_lines"], 2)

        # 4. CLI 子命令协议端到端调用 preview_file_version
        proc_prev = subprocess.run(
            [
                sys.executable,
                str(BACKEND_DIR / "bridge.py"),
                "preview_file_version",
                "--db",
                str(self.db_path),
                "--payload",
                json.dumps({"file_path": str(p1)}, ensure_ascii=False),
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        cli_prev = json.loads(proc_prev.stdout)
        self.assertTrue(cli_prev["ok"])
        self.assertEqual(cli_prev["command"], "preview_file_version")
        self.assertIn("C2: 299", cli_prev["preview"])

    def test_bridge_version_id_diff_preview_and_tamper_rejection(self) -> None:
        b1 = _build_real_xlsx_bytes([("Sheet1", [["商品", "规格", "单价"], ["无线耳机", "标准版", 299]])])
        b2 = _build_real_xlsx_bytes([("Sheet1", [["商品", "规格", "单价"], ["无线耳机", "标准版", 259]])])
        s1 = self.snap_dir / "s1.xlsx"
        s2 = self.snap_dir / "s2.xlsx"
        s1.write_bytes(b1)
        s2.write_bytes(b2)

        with closing(sqlite3.connect(self.db_path)) as conn, conn:
            collector._init_db(conn)
            conn.execute(
                """
                CREATE TABLE file_versions (
                    version_id TEXT PRIMARY KEY,
                    file_path TEXT NOT NULL,
                    filename TEXT NOT NULL,
                    version_no INTEGER NOT NULL,
                    summary TEXT NOT NULL,
                    sha256 TEXT NOT NULL,
                    snapshot_path TEXT NOT NULL,
                    captured_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                "INSERT INTO file_versions VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                ("v1", "/doc/报价表.xlsx", "报价表.xlsx", 1, "初始版", hashlib.sha256(b1).hexdigest(), str(s1), "2026-05-01T09:00:00Z"),
            )
            conn.execute(
                "INSERT INTO file_versions VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                ("v2", "/doc/报价表.xlsx", "报价表.xlsx", 2, "调价版", hashlib.sha256(b2).hexdigest(), str(s2), "2026-05-02T09:00:00Z"),
            )

        diff_vid = bridge.run_action(
            self.db_path,
            "diff_file_versions",
            payload={"old_version_id": "v1", "new_version_id": "v2"},
        )
        self.assertTrue(diff_vid["ok"])
        self.assertEqual(diff_vid["kind"], "xlsx")
        self.assertEqual(diff_vid["changes"][0]["display"], "Sheet1!C2: 299 -> 259")

        # 篡改 v2 快照后，bridge.py preview_file_version 与 diff_file_versions 必须拒绝读取
        s2.write_bytes(b"corrupted")
        with self.assertRaises(ValueError):
            bridge.run_action(self.db_path, "preview_file_version", payload={"version_id": "v2"})
        with self.assertRaises(ValueError):
            bridge.run_action(
                self.db_path,
                "diff_file_versions",
                payload={"old_version_id": "v1", "new_version_id": "v2"},
            )


if __name__ == "__main__":
    unittest.main()
