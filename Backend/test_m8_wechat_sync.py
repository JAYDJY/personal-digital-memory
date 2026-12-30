#!/usr/bin/env python3
"""M8 微信轻量协同单元测试：导出聊天记录只读解析/脱敏/增量去重 + 微信接收文档白名单隔离。"""

from __future__ import annotations

import json
from pathlib import Path
import shutil
import sqlite3
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import collector
import source_plugins
import version_store


class TestM8WeChatSync(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="pdm_m8_wechat_"))
        self.db_path = self.tmp / "demo.db"
        self.export_dir = self.tmp / "wechat_exports"
        self.export_dir.mkdir()

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_wechat_plugin_four_formats_and_redaction(self) -> None:
        """验证 txt / json / csv / html 四种微信导出格式只读解析、隐私脱敏与增量幂等去重。"""
        # 1. TXT（微信桌面端复制格式）
        txt_file = self.export_dir / "毕设导师沟通.txt"
        txt_content = (
            "———— 2026-12-30 ————\n"
            "王老师 2026-12-30 10:15:00\n"
            "第五章实验数据很扎实，记得把夸克网盘吞吐率也补进去。\n\n"
            "小丁 2026-12-30 10:16:12\n"
            "收到老师，我的手机号 13812345678 和测试密钥 sk-abcdefghijklmnop123456 都会脱敏。\n"
            "王老师 2026-12-30 10:17:00\n"
            "[图片]\n"
        )
        txt_file.write_text(txt_content, encoding="utf-8")

        # 2. JSON（WeChatMsg / MemoTrace 导出格式）
        json_file = self.export_dir / "研发讨论群.json"
        json_file.write_text(
            json.dumps(
                {
                    "messages": [
                        {
                            "id": "m1",
                            "sender": "Alice",
                            "content": "M8 微信导出插件统一走只读模式，绝不碰微信本地 db。",
                            "timestamp": "2026-12-30 11:00:00",
                        },
                        {
                            "id": "m2",
                            "sender": "Bob",
                            "content": "[动画表情]",
                            "timestamp": "2026-12-30 11:00:05",
                        },
                    ]
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

        # 3. CSV（带中文表头）
        csv_file = self.export_dir / "项目周会.csv"
        csv_file.write_text(
            "时间,发送人,内容\n"
            "2026-12-30 14:00:00,产品经理,下周二前完成 M8 真机验收。\n",
            encoding="utf-8",
        )

        # 4. HTML（简单导出片段）
        html_file = self.export_dir / "资料备忘.html"
        html_file.write_text(
            "<html><body><div class='msg'>周四下午三点答辩预演</div></body></html>",
            encoding="utf-8",
        )

        # 5. DOCX（纯标准库生成最小合法 Word .docx，验证 Word 导出/整理记录可直读脱敏）
        import zipfile
        docx_file = self.export_dir / "导师评审纪要.docx"
        doc_xml = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            '<w:body><w:p><w:r><w:t>导师纪要：优先从夸克SVIP取回冷数据，联系人13987654321。</w:t></w:r></w:p></w:body>'
            '</w:document>'
        )
        with zipfile.ZipFile(docx_file, "w") as zf:
            zf.writestr("word/document.xml", doc_xml)

        # 6. XLSX（纯标准库生成最小合法 Excel .xlsx）
        xlsx_file = self.export_dir / "经费预算表.xlsx"
        with zipfile.ZipFile(xlsx_file, "w") as zf:
            zf.writestr(
                "xl/sharedStrings.xml",
                '<?xml version="1.0" encoding="UTF-8"?><sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><si><t>毕设GPU算力预算</t></si><si><t>3200元</t></si></sst>',
            )
            zf.writestr(
                "xl/worksheets/sheet1.xml",
                '<?xml version="1.0" encoding="UTF-8"?><worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData><row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1" t="s"><v>1</v></c></row></sheetData></worksheet>',
            )

        # 7. PPTX（纯标准库生成最小合法 PowerPoint .pptx）
        pptx_file = self.export_dir / "答辩汇报.pptx"
        with zipfile.ZipFile(pptx_file, "w") as zf:
            zf.writestr(
                "ppt/slides/slide1.xml",
                '<?xml version="1.0" encoding="UTF-8"?><p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"><p:cSld><p:spTree><p:sp><p:txBody><a:p><a:r><a:t>三云冗余架构与能效核调度</a:t></a:r></a:p></p:txBody></p:sp></p:spTree></p:cSld></p:sld>',
            )

        # 非微信配置文件应被跳过
        (self.export_dir / "package.json").write_text('{"name": "demo"}', encoding="utf-8")

        # 启用 wechat 来源并导入
        collector.save_sources_config(
            self.db_path,
            {
                "sources": {
                    "codex": {"enabled": False},
                    "antigravity": {"enabled": False},
                    "wechat": {"enabled": True},
                },
                "authorized_dirs": [str(self.export_dir)],
            },
        )
        res1 = collector.import_from_sources(self.db_path)
        self.assertTrue(res1["ok"])
        self.assertGreaterEqual(res1["inserted"], 5)

        # 二次重复导入必须 100% 幂等（0 新增）
        res2 = collector.import_from_sources(self.db_path)
        self.assertTrue(res2["ok"])
        self.assertEqual(res2["inserted"], 0)

        # 校验落库内容与隐私脱敏
        conn = sqlite3.connect(self.db_path)
        rows = conn.execute("SELECT source, text, project FROM events WHERE source = 'wechat'").fetchall()
        conn.close()
        all_text = "\n".join(r[1] for r in rows)
        self.assertIn("第五章实验数据很扎实", all_text)
        self.assertIn("绝不碰微信本地 db", all_text)
        self.assertIn("下周二前完成 M8 真机验收", all_text)
        self.assertIn("周四下午三点答辩预演", all_text)
        self.assertIn("优先从夸克SVIP取回冷数据", all_text)
        self.assertIn("毕设GPU算力预算 | 3200元", all_text)
        self.assertIn("[第1页] 三云冗余架构与能效核调度", all_text)
        self.assertIn("139****4321", all_text)
        self.assertNotIn("13987654321", all_text)
        # 确认敏感信息已脱敏且表情/图片占位符已过滤
        self.assertNotIn("13812345678", all_text)
        self.assertIn("138****5678", all_text)
        self.assertNotIn("sk-abcdefghijklmnop123456", all_text)
        self.assertIn("[已脱敏密钥]", all_text)
        self.assertNotIn("[动画表情]", all_text)
        # 确认源文件未被修改
        self.assertEqual(txt_file.read_text(encoding="utf-8"), txt_content)

    def test_wechat_docs_watch_ignores_db_and_tracks_office_docs(self) -> None:
        """验证微信接收文档目录仅追踪办公文档白名单，严格忽略微信加密 .db/.sqlite/.dat 文件。"""
        wx_dir = self.tmp / "xwechat_files" / "wxid_demo" / "msg" / "file"
        wx_dir.mkdir(parents=True)
        (wx_dir / "答辩PPT终稿.md").write_text("# 答辩提纲\nM8 微信文档自动归档", encoding="utf-8")
        (wx_dir / "msg_0.db").write_bytes(b"SQLite format 3\x00encrypted_wechat_db")
        (wx_dir / "image_cache.dat").write_bytes(b"\x89PNG\x0d\x0a\x1a\x0a")

        version_store.save_watch_config(
            self.db_path,
            {
                "enabled": True,
                "authorized_dirs": [str(wx_dir)],
                "allowed_extensions": list(version_store.DEFAULT_ALLOWED_EXTENSIONS),
            },
        )
        scan = version_store.scan_file_versions(self.db_path)
        self.assertTrue(scan["ok"])
        listed = version_store.list_versioned_files(self.db_path)
        names = [Path(item["file_path"]).name for item in listed.get("files", [])]
        self.assertIn("答辩PPT终稿.md", names)
        self.assertNotIn("msg_0.db", names)
        self.assertNotIn("image_cache.dat", names)


if __name__ == "__main__":
    unittest.main()
