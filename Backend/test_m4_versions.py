"""M4-C 授权目录文件版本采集、Restic 快照仓库与安全恢复引擎独立测试。"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest

BACKEND_DIR = Path(__file__).resolve().parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import version_store  # noqa: E402

BRIDGE_PY = BACKEND_DIR / "bridge.py"


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class TestM4VersionStore(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="pdm_m4_test_")
        self.root = Path(self._tmp.name)
        self.db_path = self.root / "memory.db"
        self.auth_dir = self.root / "authorized_docs"
        self.auth_dir.mkdir(parents=True, exist_ok=True)

    def tearDown(self) -> None:
        # 若测试中修改了文件权限，清理前恢复以便 TemporaryDirectory 正常删除
        for p in self.root.rglob("*"):
            try:
                if p.is_file():
                    os.chmod(p, 0o600)
                elif p.is_dir():
                    os.chmod(p, 0o700)
            except OSError:
                pass
        self._tmp.cleanup()

    def _run_bridge(self, *args: str) -> dict:
        proc = subprocess.run(
            [sys.executable, str(BRIDGE_PY), *args],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(
            proc.returncode,
            0,
            f"bridge.py 退出非 0 ({proc.returncode}): stdout={proc.stdout} stderr={proc.stderr}",
        )
        return json.loads(proc.stdout.strip())

    def test_default_watch_config_empty_and_no_full_disk_scan(self) -> None:
        """默认 watch_config 授权目录为空，扫描时安全跳过且绝不扫全盘。"""
        cfg = version_store.load_watch_config(self.db_path)
        self.assertFalse(cfg["enabled"])
        self.assertEqual(cfg["authorized_dirs"], [])
        self.assertEqual(cfg["excluded_dirs"], [])
        self.assertIn(".md", cfg["allowed_extensions"])
        self.assertIn(".docx", cfg["allowed_extensions"])
        self.assertIn(".pdf", cfg["allowed_extensions"])

        res = version_store.scan_file_versions(self.db_path)
        self.assertTrue(res["ok"])
        self.assertEqual(res["scanned_files"], 0)
        self.assertEqual(res["captured_count"], 0)
        self.assertIn(res["backend"], ("restic", "local_cas"))

    def test_abc_restic_real_snapshot_and_copy_restore_sha256(self) -> None:
        """验证 A->B->C 三版真实 Restic 0.20.0 快照采集、去重、另存恢复与逐字节 SHA-256 核对。"""
        backend_info = version_store.detect_restic_backend()
        self.assertTrue(
            backend_info["restic_available"],
            "本机应探测到 /Users/dingjinyu/Desktop/毕设/备份实验/bin/restic 或 PATH 中的 restic",
        )
        self.assertEqual(backend_info["backend"], "restic")

        version_store.save_watch_config(
            self.db_path,
            {
                "enabled": True,
                "authorized_dirs": [str(self.auth_dir)],
                "excluded_dirs": [],
            },
        )

        doc = self.auth_dir / "thesis_draft.md"
        payloads = {
            "A": "# 毕设初稿 A\n预算 299 元。\n".encode("utf-8"),
            "B": "# 毕设修订 B\n预算调整为 259 元，补充实验数据。\n".encode("utf-8"),
            "C": "# 毕设终稿 C\n预算定稿 239 元，附完整 SHA-256 校验。\n".encode("utf-8"),
        }
        captured_ids: dict[str, str] = {}

        for tag in ("A", "B", "C"):
            doc.write_bytes(payloads[tag])
            scan = version_store.scan_file_versions(self.db_path)
            self.assertTrue(scan["ok"])
            self.assertEqual(scan["backend"], "restic")
            self.assertEqual(scan["captured_count"], 1)
            ver = scan["captured_versions"][0]
            self.assertEqual(ver["sha256"], _sha256_bytes(payloads[tag]))
            self.assertFalse(ver["gap_detected"])
            captured_ids[tag] = ver["version_id"]

        # 内容未变动再次扫描应去重跳过
        res_dup = version_store.scan_file_versions(self.db_path)
        self.assertEqual(res_dup["captured_count"], 0)
        self.assertEqual(res_dup["unchanged_count"], 1)

        # 核对版本列表
        vf = version_store.list_versioned_files(self.db_path)
        self.assertEqual(vf["total"], 1)
        self.assertEqual(vf["files"][0]["version_count"], 3)

        hist = version_store.list_file_versions(self.db_path, str(doc))
        self.assertEqual(hist["total"], 3)
        self.assertEqual([v["version_num"] for v in hist["versions"]], [3, 2, 1])

        # 另存恢复版本 A 到指定路径
        copy_target = self.root / "restored_A.md"
        r_a = version_store.restore_version(
            self.db_path, captured_ids["A"], mode="copy", target_path=copy_target
        )
        self.assertTrue(r_a["ok"])
        self.assertTrue(r_a["sha256_verified"])
        self.assertEqual(r_a["backend"], "restic")
        self.assertIsNone(r_a["pre_restore_backup"])
        self.assertEqual(copy_target.read_bytes(), payloads["A"])
        self.assertEqual(doc.read_bytes(), payloads["C"])  # 原稿 C 保持不动

        # 另存恢复版本 B（不传 target_path 自动生成不冲突路径）
        r_b = version_store.restore_version(self.db_path, captured_ids["B"], mode="copy")
        self.assertTrue(r_b["ok"])
        self.assertEqual(Path(r_b["restored_path"]).read_bytes(), payloads["B"])
        self.assertNotEqual(Path(r_b["restored_path"]).resolve(), doc.resolve())

        # copy 模式禁止直接指向原文件覆盖
        with self.assertRaises(ValueError):
            version_store.restore_version(
                self.db_path, captured_ids["A"], mode="copy", target_path=doc
            )

        # 仓库完整性校验（restic check --read-data）
        verify = version_store.verify_version_repo(self.db_path)
        self.assertTrue(verify["ok"], f"仓库校验应通过：{verify}")
        self.assertTrue(verify["restic_check"]["checked"])
        self.assertTrue(verify["restic_check"]["ok"])
        self.assertEqual(verify["total_versions"], 3)

    def test_overwrite_restore_creates_pre_restore_backup_and_roundtrip(self) -> None:
        """覆盖恢复前必须自动为当前磁盘稿拍摄安全快照，并支持从安全快照回滚。"""
        version_store.save_watch_config(
            self.db_path,
            {"enabled": True, "authorized_dirs": [str(self.auth_dir)]},
        )
        doc = self.auth_dir / "ledger.csv"
        ver_a_bytes = b"item,price\nkeyboard,299\n"
        ver_b_bytes = b"item,price\nkeyboard,259\n"
        unsaved_d_bytes = b"item,price\nkeyboard,199\n# local unsaved edit\n"

        doc.write_bytes(ver_a_bytes)
        s1 = version_store.scan_file_versions(self.db_path)
        ver_a_id = s1["captured_versions"][0]["version_id"]

        doc.write_bytes(ver_b_bytes)
        version_store.scan_file_versions(self.db_path)

        # 用户继续修改了本地文件但尚未手动扫描
        doc.write_bytes(unsaved_d_bytes)

        # 覆盖恢复到版本 A
        res = version_store.restore_version(self.db_path, ver_a_id, mode="overwrite")
        self.assertTrue(res["ok"])
        self.assertTrue(res["sha256_verified"])
        self.assertEqual(doc.read_bytes(), ver_a_bytes)
        self.assertEqual(res["actual_sha256"], _sha256_bytes(ver_a_bytes))

        # 必须自动生成恢复前安全快照，记录未扫描的改动 D
        backup = res["pre_restore_backup"]
        self.assertIsNotNone(backup)
        self.assertEqual(backup["trigger_type"], "pre_restore_backup")
        self.assertEqual(backup["sha256"], _sha256_bytes(unsaved_d_bytes))

        # 可再从该安全快照无损恢复回改动稿 D
        rollback = version_store.restore_version(
            self.db_path, backup["version_id"], mode="copy", target_path=self.root / "recovered_D.csv"
        )
        self.assertTrue(rollback["sha256_verified"])
        self.assertEqual((self.root / "recovered_D.csv").read_bytes(), unsaved_d_bytes)

    def test_excluded_dirs_and_extension_whitelist_isolation(self) -> None:
        """验证排除目录（绝对路径/相对路径/纯目录名、不误伤相似前缀）与扩展名白名单隔离。"""
        keep_file = self.auth_dir / "notes.md"
        keep_file.write_text("正常笔记", encoding="utf-8")

        # 相似前缀目录不应被误伤
        similar_dir = self.auth_dir / "secret_public"
        similar_dir.mkdir()
        similar_file = similar_dir / "readme.txt"
        similar_file.write_text("公开文档", encoding="utf-8")

        # 纯目录名排除
        secret_dir = self.auth_dir / "secret"
        secret_dir.mkdir()
        (secret_dir / "private.md").write_text("绝密内容", encoding="utf-8")

        # 绝对路径排除
        abs_excl = self.auth_dir / "tmp_cache"
        abs_excl.mkdir()
        (abs_excl / "cache.json").write_text('{"k": 1}', encoding="utf-8")

        # 非白名单扩展名应跳过
        (self.auth_dir / "binary.bin").write_bytes(b"\x00\x01\x02\x03")
        (self.auth_dir / "debug.log").write_text("log line", encoding="utf-8")

        version_store.save_watch_config(
            self.db_path,
            {
                "enabled": True,
                "authorized_dirs": [str(self.auth_dir)],
                "excluded_dirs": ["secret", str(abs_excl)],
            },
        )
        res = version_store.scan_file_versions(self.db_path)
        self.assertTrue(res["ok"])
        captured_paths = {v["file_path"] for v in res["captured_versions"]}
        self.assertEqual(
            captured_paths,
            {str(keep_file.resolve()), str(similar_file.resolve())},
        )
        self.assertGreaterEqual(res["skipped_excluded"], 2)
        self.assertGreaterEqual(res["skipped_extension"], 2)

    def test_gap_detection_mtime_size_and_previous_error(self) -> None:
        """验证 mtime 跳跃/回拨、文件大小剧烈跳跃及上次采集失败后恢复均显式标注缺口，绝不脑补。"""
        version_store.save_watch_config(
            self.db_path,
            {
                "enabled": True,
                "authorized_dirs": [str(self.auth_dir)],
                "gap_mtime_jump_sec": 60.0,
                "gap_size_jump_bytes": 1024,
            },
        )
        f1 = self.auth_dir / "gap_doc.txt"
        f1.write_text("v1 small", encoding="utf-8")
        # 设定一个较早的 mtime
        t0 = 1_700_000_000.0
        os.utime(f1, (t0, t0))
        s1 = version_store.scan_file_versions(self.db_path, restic_bin="__disabled__")
        self.assertFalse(s1["captured_versions"][0]["gap_detected"])

        # 场景 1：mtime 向前跳跃 200 秒 + 大小剧烈跳跃超过 1024 字节
        f1.write_text("v2 " + ("X" * 2048), encoding="utf-8")
        os.utime(f1, (t0 + 200.0, t0 + 200.0))
        s2 = version_store.scan_file_versions(self.db_path, restic_bin="__disabled__")
        v2 = s2["captured_versions"][0]
        self.assertTrue(v2["gap_detected"])
        self.assertIn("修改时间跳跃", v2["gap_reason"])
        self.assertIn("大小剧烈跳跃", v2["gap_reason"])

        # 场景 2：mtime 回拨
        f1.write_text("v3 backdated", encoding="utf-8")
        os.utime(f1, (t0 - 50.0, t0 - 50.0))
        s3 = version_store.scan_file_versions(self.db_path, restic_bin="__disabled__")
        v3 = s3["captured_versions"][0]
        self.assertTrue(v3["gap_detected"])
        self.assertIn("回拨", v3["gap_reason"])

        # 场景 3：上次采集失败（无读权限）后恢复可读
        f2 = self.auth_dir / "locked_doc.md"
        f2.write_text("initial", encoding="utf-8")
        os.chmod(f2, 0o000)
        try:
            s_err = version_store.scan_file_versions(self.db_path, restic_bin="__disabled__")
            self.assertEqual(s_err["error_count"], 1)
            self.assertEqual(s_err["errors"][0]["file_path"], str(f2.resolve()))
        finally:
            os.chmod(f2, 0o600)

        f2.write_text("recovered content", encoding="utf-8")
        s_rec = version_store.scan_file_versions(self.db_path, restic_bin="__disabled__")
        rec_items = [v for v in s_rec["captured_versions"] if v["file_path"] == str(f2.resolve())]
        self.assertEqual(len(rec_items), 1)
        self.assertTrue(rec_items[0]["gap_detected"])
        self.assertIn("上次采集失败", rec_items[0]["gap_reason"])

    def test_fallback_to_local_cas_and_tamper_rejection(self) -> None:
        """无 Restic 时自动降级 local_cas；底层对象被篡改时严格拒答并由 verify 检出。"""
        version_store.save_watch_config(
            self.db_path,
            {"enabled": True, "authorized_dirs": [str(self.auth_dir)]},
        )
        doc = self.auth_dir / "cas_test.json"
        raw_a = b'{"step": "A"}'
        raw_b = b'{"step": "B"}'

        doc.write_bytes(raw_a)
        s1 = version_store.scan_file_versions(self.db_path, restic_bin="__disabled__")
        self.assertEqual(s1["backend"], "local_cas")
        self.assertFalse(s1["restic_available"])
        ver_a = s1["captured_versions"][0]

        doc.write_bytes(raw_b)
        s2 = version_store.scan_file_versions(self.db_path, restic_bin="__disabled__")
        self.assertEqual(s2["backend"], "local_cas")

        # 正常恢复通过
        out_ok = self.root / "cas_ok.json"
        r_ok = version_store.restore_version(
            self.db_path, ver_a["version_id"], mode="copy", target_path=out_ok, restic_bin="__disabled__"
        )
        self.assertTrue(r_ok["sha256_verified"])
        self.assertEqual(out_ok.read_bytes(), raw_a)

        # 篡改 local_cas 底层对象字节
        repo_root = version_store.resolve_repo_root(self.db_path)
        sha_a = ver_a["sha256"]
        obj_file = repo_root / "local_cas" / "objects" / sha_a[:2] / sha_a
        obj_file.write_bytes(b'{"step": "TAMPERED"}')

        # 恢复必须因 SHA-256 逐字节校验不匹配而报错，且不破坏原文件
        with self.assertRaises(ValueError):
            version_store.restore_version(
                self.db_path, ver_a["version_id"], mode="overwrite", restic_bin="__disabled__"
            )
        self.assertEqual(doc.read_bytes(), raw_b)

        # verify_version_repo 必须检出篡改
        vrep = version_store.verify_version_repo(self.db_path, restic_bin="__disabled__")
        self.assertFalse(vrep["ok"])
        self.assertFalse(vrep["local_cas_check"]["ok"])
        self.assertIn(ver_a["version_id"], vrep["local_cas_check"]["corrupted_versions"])

    def test_bridge_cli_all_seven_m4_actions(self) -> None:
        """验证 bridge.py 全部 7 个 M4 协议动作（--action 模式与子命令模式）。"""
        # 1. get_watch_config（--action）
        r1 = self._run_bridge("--db", str(self.db_path), "--action", "get_watch_config")
        self.assertTrue(r1["ok"])
        self.assertEqual(r1["watch_config"]["authorized_dirs"], [])

        # 2. save_watch_config（--action）
        r2 = self._run_bridge(
            "--db",
            str(self.db_path),
            "--action",
            "save_watch_config",
            "--payload",
            json.dumps({"enabled": True, "authorized_dirs": [str(self.auth_dir)]}),
        )
        self.assertTrue(r2["ok"])
        self.assertEqual(r2["watch_config"]["authorized_dirs"], [str(self.auth_dir)])

        # 3. scan_file_versions（子命令）
        sample = self.auth_dir / "bridge_doc.py"
        sample.write_text("print('v1')\n", encoding="utf-8")
        r3 = self._run_bridge("scan_file_versions", "--db", str(self.db_path))
        self.assertTrue(r3["ok"])
        self.assertEqual(r3["captured_count"], 1)
        vid1 = r3["captured_versions"][0]["version_id"]

        sample.write_text("print('v2')\n", encoding="utf-8")
        r3b = self._run_bridge("--db", str(self.db_path), "--action", "scan_file_versions")
        self.assertEqual(r3b["captured_count"], 1)

        # 4. list_versioned_files（--action）
        r4 = self._run_bridge("--db", str(self.db_path), "--action", "list_versioned_files")
        self.assertTrue(r4["ok"])
        self.assertEqual(r4["total"], 1)

        # 5. list_file_versions（子命令）
        r5 = self._run_bridge(
            "list_file_versions", "--db", str(self.db_path), "--file-path", str(sample)
        )
        self.assertTrue(r5["ok"])
        self.assertEqual(r5["total"], 2)

        # 6. restore_file_version（子命令 copy + --action overwrite）
        out_copy = self.root / "bridge_copy.py"
        r6a = self._run_bridge(
            "restore_file_version",
            "--db",
            str(self.db_path),
            "--version-id",
            vid1,
            "--mode",
            "copy",
            "--target-path",
            str(out_copy),
        )
        self.assertTrue(r6a["ok"])
        self.assertTrue(r6a["sha256_verified"])
        self.assertEqual(out_copy.read_text(encoding="utf-8"), "print('v1')\n")

        r6b = self._run_bridge(
            "--db",
            str(self.db_path),
            "--action",
            "restore_file_version",
            "--payload",
            json.dumps({"version_id": vid1, "mode": "overwrite"}),
        )
        self.assertTrue(r6b["ok"])
        self.assertIsNotNone(r6b["pre_restore_backup"])
        self.assertEqual(sample.read_text(encoding="utf-8"), "print('v1')\n")

        # 7. verify_version_repo（子命令）
        r7 = self._run_bridge("verify_version_repo", "--db", str(self.db_path))
        self.assertTrue(r7["ok"])
        self.assertEqual(r7["total_versions"], 3)

    def test_manual_scan_consecutive_same_size_saves_flags_gap_while_auto_watch_does_not(self) -> None:
        """验证手动扫描连存同大小星桥A->B->C时显式标注缺口；自动监听模式(auto_watch)正常捕获不误报。"""
        watch_dir = self.root / "starbridge_docs"
        watch_dir.mkdir(parents=True, exist_ok=True)
        doc = watch_dir / "星桥.md"
        doc.write_text("星桥A", encoding="utf-8")

        version_store.save_watch_config(
            self.db_path,
            {"enabled": True, "authorized_dirs": [str(watch_dir)]},
        )
        # 1. 首次手动扫描捕获 A
        r1 = version_store.scan_file_versions(self.db_path, restic_bin="__NO_RESTIC__", trigger_type="manual_scan")
        self.assertEqual(r1["captured_count"], 1)

        # 2. 连续保存同大小的 B 和 C，再手动扫描 -> C 必须诚实标注 gap_detected=True
        doc.write_text("星桥B", encoding="utf-8")
        doc.write_text("星桥C", encoding="utf-8")
        r2 = version_store.scan_file_versions(self.db_path, restic_bin="__NO_RESTIC__", trigger_type="manual_scan")
        self.assertEqual(r2["captured_count"], 1)
        self.assertTrue(r2["captured_versions"][0]["gap_detected"])
        self.assertIn("手动扫描模式", r2["captured_versions"][0]["gap_reason"] or "")

        # 3. 自动监听模式(auto_watch)捕获 D -> 不误报缺口
        doc.write_text("星桥D", encoding="utf-8")
        r3 = version_store.scan_file_versions(self.db_path, restic_bin="__NO_RESTIC__", trigger_type="auto_watch")
        self.assertEqual(r3["captured_count"], 1)
        self.assertFalse(r3["captured_versions"][0]["gap_detected"])

    def test_pagination_beyond_100_files_and_100_versions(self) -> None:
        """验证超过 100 个文件和超过 100 个版本时，通过 limit/offset 分页可完整获取全部记录。"""
        import bridge

        watch_dir = self.root / "many_docs"
        watch_dir.mkdir(parents=True, exist_ok=True)
        for i in range(102):
            (watch_dir / f"doc_{i:03d}.txt").write_text(f"init-{i}", encoding="utf-8")

        version_store.save_watch_config(
            self.db_path,
            {"enabled": True, "authorized_dirs": [str(watch_dir)]},
        )
        version_store.scan_file_versions(self.db_path, restic_bin="__NO_RESTIC__", trigger_type="auto_watch")

        page1 = bridge.run_action(self.db_path, "list_versioned_files", payload={"limit": 100, "offset": 0})
        page2 = bridge.run_action(self.db_path, "list_versioned_files", payload={"limit": 100, "offset": 100})
        self.assertEqual(page1["total"], 102)
        self.assertEqual(len(page1["files"]), 100)
        self.assertEqual(len(page2["files"]), 2)

        # 对第 1 个文件再额外快速产生 100 版（共 101 版）
        target = watch_dir / "doc_000.txt"
        for v in range(1, 101):
            target.write_text(f"v-{v:03d}", encoding="utf-8")
            version_store.scan_file_versions(self.db_path, restic_bin="__NO_RESTIC__", trigger_type="auto_watch")

        vp1 = bridge.run_action(
            self.db_path,
            "list_file_versions",
            payload={"file_path": str(target.resolve()), "limit": 100, "offset": 0},
        )
        vp2 = bridge.run_action(
            self.db_path,
            "list_file_versions",
            payload={"file_path": str(target.resolve()), "limit": 100, "offset": 100},
        )
        self.assertEqual(vp1["total"], 101)
        self.assertEqual(len(vp1["versions"]), 100)
        self.assertEqual(len(vp2["versions"]), 1)
        self.assertEqual(vp2["versions"][0]["version_num"], 1)


if __name__ == "__main__":
    unittest.main()
