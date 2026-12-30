"""M7-2 专项单元测试：三层防臃肿过滤（白名单/代码开关 + 黑名单目录与锁文件 + 单文件大小上限）与 FSEvents 精准路径增量捕获。"""

from __future__ import annotations

import os
from pathlib import Path
import tempfile
import unittest

import bridge
import version_store


class TestM72LightweightWatch(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.db_path = self.root / "m72.db"
        self.watch_root = self.root / "MockDesktop"
        self.watch_root.mkdir(parents=True, exist_ok=True)
        self.old_disable_restic = os.environ.get("PDM_DISABLE_RESTIC")
        os.environ["PDM_DISABLE_RESTIC"] = "1"

    def tearDown(self) -> None:
        if self.old_disable_restic is None:
            os.environ.pop("PDM_DISABLE_RESTIC", None)
        else:
            os.environ["PDM_DISABLE_RESTIC"] = self.old_disable_restic
        self.tmp.cleanup()

    def test_three_layer_anti_bloat_filters(self) -> None:
        # 1) 正常深层子目录文档（应捕获）
        deep_dir = self.watch_root / "一级目录" / "二级目录" / "论文草稿"
        deep_dir.mkdir(parents=True, exist_ok=True)
        good_doc = deep_dir / "开题报告.md"
        good_doc.write_text("# 开题报告 v1\n", encoding="utf-8")

        # 2) 第一层过滤：非白名单后缀（视频/安装包/图片）与未开代码开关时的 .ts 代码文件（均应忽略）
        (self.watch_root / "演示录像.mp4").write_bytes(b"fake mp4 data")
        (self.watch_root / "安装包.dmg").write_bytes(b"fake dmg data")
        code_file = deep_dir / "app.ts"
        code_file.write_text("export const x = 1;\n", encoding="utf-8")

        # 3) 第二层过滤：内置黑名单目录（.git / node_modules / build / dist）与 Office ~$ 锁文件（均应忽略）
        for bad_dir in (".git", "node_modules", "build", "dist", "__pycache__"):
            d = self.watch_root / bad_dir
            d.mkdir(parents=True, exist_ok=True)
            (d / "should_ignore.md").write_text("ignore me", encoding="utf-8")
        (deep_dir / "~$开题报告.docx").write_text("lock file", encoding="utf-8")
        (deep_dir / "._开题报告.md").write_text("apple double", encoding="utf-8")

        # 4) 第三层过滤：单文件超过上限（设 1 MB 上限，写 1.2 MB 文件应跳过）
        big_file = deep_dir / "超大日志.txt"
        big_file.write_bytes(b"A" * (1200 * 1024))

        saved = version_store.save_watch_config(
            self.db_path,
            {
                "enabled": True,
                "authorized_dirs": [str(self.watch_root)],
                "excluded_dirs": [],
                "allowed_extensions": list(version_store.DOC_ALLOWED_EXTENSIONS),
                "include_code_files": False,
                "max_file_size_mb": 1,
            },
        )
        self.assertFalse(saved["include_code_files"])
        self.assertEqual(saved["max_file_size_mb"], 1)

        res = version_store.scan_file_versions(self.db_path, trigger_type="manual_scan")
        self.assertTrue(res["ok"])
        captured_names = [Path(v["file_path"]).name for v in res["captured_versions"]]
        self.assertEqual(captured_names, ["开题报告.md"])
        self.assertGreaterEqual(res["skipped_excluded"], 5)
        self.assertGreaterEqual(res["skipped_extension"], 3)
        self.assertEqual(res["skipped_oversize"], 1)

        # 开启 include_code_files=True 后应能捕获 app.ts
        version_store.save_watch_config(
            self.db_path,
            {"include_code_files": True},
            merge_existing=True,
        )
        res2 = version_store.scan_file_versions(self.db_path, trigger_type="manual_scan")
        captured_names2 = [Path(v["file_path"]).name for v in res2["captured_versions"]]
        self.assertEqual(captured_names2, ["app.ts"])

    def test_fsevents_target_paths_incremental_capture_and_isolation(self) -> None:
        deep_dir = self.watch_root / "项目A" / "子目录"
        deep_dir.mkdir(parents=True, exist_ok=True)
        doc1 = deep_dir / "笔记.md"
        doc2 = deep_dir / "未触发.md"
        doc1.write_text("v1 content", encoding="utf-8")
        doc2.write_text("other content", encoding="utf-8")

        # 授权目录之外的文件即便被传入 target_paths 也必须严格拒收
        outside_doc = self.root / "unauthorized.md"
        outside_doc.write_text("secret", encoding="utf-8")

        version_store.save_watch_config(
            self.db_path,
            {
                "enabled": True,
                "authorized_dirs": [str(self.watch_root)],
                "excluded_dirs": [],
                "allowed_extensions": list(version_store.DOC_ALLOWED_EXTENSIONS),
                "include_code_files": False,
                "max_file_size_mb": 50,
            },
        )

        # 通过 bridge.py 传入 target_paths 仅精准捕获 doc1
        res = bridge.run_action(
            self.db_path,
            "scan_file_versions",
            payload={"trigger_type": "auto_watch", "target_paths": [str(doc1), str(outside_doc)]},
        )
        self.assertTrue(res["ok"])
        captured_names = [Path(v["file_path"]).name for v in res["captured_versions"]]
        self.assertEqual(captured_names, ["笔记.md"])
        self.assertGreaterEqual(res["skipped_excluded"], 1)


if __name__ == "__main__":
    unittest.main()
