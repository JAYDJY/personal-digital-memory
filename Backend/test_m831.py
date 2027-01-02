"""Regression checks for M8.3.1. Use only synthetic files and a private database."""
from contextlib import closing
import base64
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import cloud_archive as cloud
import collector
import smart_review
import source_plugins

# Two synthetic messages plus a system reminder. Decoding must work without a host compressor.
SAMPLE = base64.b64decode("KLUv/QRYrQsA5thJITBL1QGC+YnoFV4OK7IRt0gsDQy7dNFMYwlIuHgRwVUFB0MAPgBBANoK7viBmNSRRuTSI0k5Fh4/GgrWimvFxQgWYjRmvLaaqqg+wLTLlhZVhTJjzp5GwmRURWUcVYVCkTNnT1VRe+HBNRHtULSwfhxXVSAIcs5+DqnnT/qghM+OJfB538Lntwp8blizz86xfX5uSZ4bBvdZVdSEiipdMqqKpqIy9FRVBEdAP6qlCEJwBKRmIOdpyXja58MMYO5g0l2S5JlxDOCZNeU9t17eM4Ms+7x63wKA7/mtts+MtffcrQt1h3YDFdWhiGmaDiZtayHPDVn47ORq9+w22eeWCzLNvWfmmPesLAmft5l9TtrC5wY27rmlkjzLRiGSNKHirkPSpzOnDBwA2ysqA5fQmausGhH2RYXWvRYEAoB8cDO89eRkkIVPJAOcAvetp5Fv0CynDAarXLbY3jAlgLhLS7wNw5cbOOxncFQ8Q1ciCrqUGfmb3XA=")


class TestM831(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.root = Path(td.name)
        self.db = self.root / "test.db"

    def test_policy_roundtrip_and_merge(self):
        cloud.save_cloud_archive_config(self.db, {"enabled": True, "remote_path": "QA-only"})
        for merge in (True, False):
            for auto in (True, False):
                for fast in (True, False):
                    p = dict(auto_verify_after_upload=auto, allow_unverified_release=fast)
                    cloud.save_cloud_archive_config(self.db, p, merge_existing=merge)
                    loaded = cloud.load_cloud_archive_config(self.db)
                    if merge:
                        self.assertEqual(loaded["remote_path"], "QA-only")
                    for key in p:
                        self.assertIs(loaded[key], p[key])
        self.assertFalse(cloud.normalize_cloud_archive_config({"allow_unverified_release": "false"})["allow_unverified_release"])

    def test_policy_legacy(self):
        cloud.save_cloud_archive_config(self.db, {"remote_path": "QA-old"})
        with closing(sqlite3.connect(self.db)) as con:
            for col in ("auto_verify_after_upload", "allow_unverified_release"):
                con.execute("ALTER TABLE cloud_archive_config DROP COLUMN " + col)
        old = cloud.load_cloud_archive_config(self.db)
        self.assertTrue(old["auto_verify_after_upload"])
        self.assertFalse(old["allow_unverified_release"])
        cloud.save_cloud_archive_config(self.db, {"auto_verify_after_upload": False}, merge_existing=True)
        self.assertEqual(cloud.load_cloud_archive_config(self.db)["remote_path"], "QA-old")

    def test_import_retry(self):
        root = self.root / ".dsh/sessions/qa/session"
        root.mkdir(parents=True)
        sample = root / "session.jsonl.zstd"
        sample.write_bytes(SAMPLE)
        collector.save_sources_config(self.db, dict(sources={"dsh": True}, authorized_dirs=[str(root)]))
        with patch.object(source_plugins, "_find_zstd_binary", return_value=None):
            failed = collector.import_from_sources(self.db)
            self.assertEqual(failed["failed_files"], 1)
            self.assertIn("解压失败", failed["message"])
        if not source_plugins._find_zstd_binary():
            self.skipTest("standalone decoder absent")
        self.assertEqual(collector.import_from_sources(self.db)["inserted"], 2)
        self.assertEqual(collector.import_from_sources(self.db)["inserted"], 0)
        q = "综合复盘当前本地记忆库中的所有项目与文档演变"
        self.assertEqual(len(smart_review.gather_review_evidence(self.db, q, days=0)["items"]), 2)
        sample.write_bytes(b"corrupt")
        self.assertEqual(collector.import_from_sources(self.db)["failed_files"], 1)
        self.assertEqual(sample.read_bytes(), b"corrupt")

    def test_demo_reimport_honors_source_switches(self):
        import build_demo
        build_demo.build_demo(self.root, self.db)
        collector.clear_records(self.db)
        for allow, expected in [(False, 2), (True, 1), (True, 0)]:
            collector.save_sources_config(self.db, dict(
                sources={"codex": True, "antigravity": allow}, authorized_dirs=[str(self.root)]))
            self.assertEqual(collector.import_from_sources(self.db)["inserted"], expected)
        demo = self.root / build_demo.DEMO_JSONL_FILENAME
        demo.write_bytes(demo.read_bytes() + b"\n")
        self.assertFalse(collector._is_builtin_demo(demo))

    def test_preset_decisions_are_scoped(self):
        terms = ["决策", "决定", "采用", "选型", "待办", "下一步", "TODO", "decision"]
        self.assertFalse(smart_review._is_broad_review_query("梳理近期做出的关键技术决策与待办事项", terms))
        self.assertFalse(smart_review._is_broad_review_query("土豆兄弟项目进展", ["土豆兄弟"]))
