"""M5-C 可选云归档引擎独立单元测试与真实 Restic+Rclone 端到端验证。"""

from __future__ import annotations

from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest

BACKEND_DIR = Path(__file__).resolve().parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import cloud_archive  # noqa: E402
import version_store  # noqa: E402

BRIDGE_SCRIPT = BACKEND_DIR / "bridge.py"

AC_POWER_PMSET = """Now drawing from 'AC Power'
 -InternalBattery-0 (id=7798883)\t100%; charged; 0:00 remaining present: true
"""

BATTERY_80_PMSET = """Now drawing from 'Battery Power'
 -InternalBattery-0 (id=7798883)\t80%; discharging; 5:12 remaining present: true
"""

BATTERY_15_PMSET = """Now drawing from 'Battery Power'
 -InternalBattery-0 (id=7798883)\t15%; discharging; 0:42 remaining present: true
"""


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class TestM5CloudArchive(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_obj = tempfile.TemporaryDirectory(prefix="pdm_m5_cloud_test_")
        self.root = Path(self.tmp_obj.name)
        self.db_path = self.root / "memory.db"
        self.watch_dir = self.root / "authorized_docs"
        self.watch_dir.mkdir(parents=True, exist_ok=True)
        self.other_dir = self.root / "unlisted_docs"
        self.other_dir.mkdir(parents=True, exist_ok=True)
        self.remote_dir = self.root / "rclone_remote_repo"
        self.remote_dir.mkdir(parents=True, exist_ok=True)

    def tearDown(self) -> None:
        self.tmp_obj.cleanup()

    def _capture_sample_file(self, filename: str, content: bytes, directory: Path | None = None) -> dict:
        target_dir = directory or self.watch_dir
        fpath = target_dir / filename
        fpath.write_bytes(content)
        version_store.save_watch_config(
            self.db_path,
            {
                "enabled": True,
                "authorized_dirs": [str(target_dir)],
                "excluded_dirs": [],
            },
        )
        scan_res = version_store.scan_file_versions(self.db_path, trigger_type="auto_watch")
        self.assertTrue(scan_res["ok"])
        self.assertGreaterEqual(scan_res["captured_count"], 1)
        return scan_res["captured_versions"][0]

    def _run_bridge_cli(self, args: list[str]) -> dict:
        proc = subprocess.run(
            [sys.executable, str(BRIDGE_SCRIPT), *args],
            capture_output=True,
            text=True,
            timeout=120,
        )
        self.assertTrue(
            (proc.stdout or "").strip(),
            f"bridge.py 无 stdout 输出，returncode={proc.returncode}, stderr={proc.stderr}",
        )
        return json.loads(proc.stdout.strip().splitlines()[-1])

    def test_default_config_separation_and_no_credentials_in_db(self) -> None:
        """验证默认关闭、采集与上传彻底分离、白名单拦截，以及敏感凭据绝不写入 SQLite。"""
        cfg = cloud_archive.load_cloud_archive_config(self.db_path)
        self.assertFalse(cfg["enabled"])
        self.assertEqual(cfg["provider"], "gdrive_rclone")
        self.assertEqual(cfg["remote_name"], "gdrive")
        self.assertEqual(cfg["remote_path"], "PersonalDigitalMemory/restic_repo")
        self.assertEqual(cfg["allowed_upload_projects"], [])
        self.assertEqual(cfg["allowed_upload_dirs"], [])
        self.assertTrue(cfg["only_on_ac_power"])
        self.assertTrue(cfg["pause_on_low_battery"])
        self.assertEqual(cfg["low_battery_threshold"], 20)

        # 本地采集绝不自动触发云上传或入队
        ver = self._capture_sample_file("notes.md", b"# Local Only\nhello\n")
        listed = cloud_archive.list_cloud_archives(self.db_path)
        self.assertEqual(listed["total"], 0)
        self.assertEqual(listed["queued_count"], 0)

        # enabled=False 时尝试入队必须拒绝
        enq_disabled = cloud_archive.enqueue_cloud_archive(
            self.db_path, ver["version_id"], pmset_output=AC_POWER_PMSET
        )
        self.assertFalse(enq_disabled["ok"])
        self.assertEqual(enq_disabled["reason"], "cloud_archive_disabled")

        # 开启但白名单为空 -> 拒绝上传；且故意传入敏感字段验证绝不落库
        secret_token = "ya29.SUPER_SECRET_OAUTH_TOKEN_DO_NOT_STORE"
        secret_pw = "MY_SUPER_SECRET_RESTIC_PASSWORD_123"
        saved = cloud_archive.save_cloud_archive_config(
            self.db_path,
            {
                "enabled": True,
                "provider": "local_rclone",
                "remote_name": "local_archive",
                "remote_path": str(self.remote_dir),
                "allowed_upload_projects": [],
                "allowed_upload_dirs": [],
                "password": secret_pw,
                "access_token": secret_token,
                "client_secret": "TOP_SECRET_VALUE",
            },
        )
        self.assertTrue(saved["enabled"])
        self.assertNotIn("password", saved)
        self.assertNotIn("access_token", saved)

        # 检查 SQLite 二进制内容与表数据中绝不含任何敏感凭据
        raw_db_bytes = self.db_path.read_bytes()
        self.assertNotIn(secret_token.encode("utf-8"), raw_db_bytes)
        self.assertNotIn(secret_pw.encode("utf-8"), raw_db_bytes)
        self.assertNotIn(b"TOP_SECRET_VALUE", raw_db_bytes)

        enq_no_allow = cloud_archive.enqueue_cloud_archive(
            self.db_path, ver["version_id"], pmset_output=AC_POWER_PMSET
        )
        self.assertFalse(enq_no_allow["ok"])
        self.assertEqual(enq_no_allow["reason"], "not_in_upload_allowlist")

        # 白名单配置为 other_dir 时，watch_dir 下文件仍应被拒绝
        cloud_archive.save_cloud_archive_config(
            self.db_path,
            {"allowed_upload_dirs": [str(self.other_dir)]},
            merge_existing=True,
        )
        enq_wrong_dir = cloud_archive.enqueue_cloud_archive(
            self.db_path, ver["version_id"], pmset_output=AC_POWER_PMSET
        )
        self.assertFalse(enq_wrong_dir["ok"])
        self.assertEqual(enq_wrong_dir["reason"], "not_in_upload_allowlist")

    def test_unarchived_release_rejected_and_sha_mismatch_rejected(self) -> None:
        """验证未归档版本拒绝释放，且期望 SHA-256 不一致时校验失败并拒绝交付。"""
        ver = self._capture_sample_file("integrity_check.md", b"strict sha256 verification body\n")
        vid = ver["version_id"]

        # 尚未归档至云端，直接释放必须拒绝
        rel_unarchived = cloud_archive.release_local_hot_copy(self.db_path, vid)
        self.assertFalse(rel_unarchived["ok"])
        self.assertFalse(rel_unarchived["released"])
        self.assertEqual(rel_unarchived["reason"], "not_archived_to_cloud")

        # 正常归档到 local_rclone
        cloud_archive.save_cloud_archive_config(
            self.db_path,
            {
                "enabled": True,
                "provider": "local_rclone",
                "remote_name": "local_archive",
                "remote_path": str(self.remote_dir),
                "allowed_upload_dirs": [str(self.watch_dir)],
            },
        )
        cloud_archive.enqueue_cloud_archive(
            self.db_path, vid, pmset_output=AC_POWER_PMSET, online=True
        )
        proc = cloud_archive.process_archive_queue(
            self.db_path, pmset_output=AC_POWER_PMSET, online=True
        )
        self.assertEqual(proc["uploaded_count"], 1)

        # 模拟期望 SHA-256 异常（代表远端内容与索引不一致）
        with closing(sqlite3.connect(self.db_path)) as conn, conn:
            conn.execute(
                "UPDATE cloud_archives SET sha256 = ? WHERE version_id = ?",
                ("0" * 64, vid),
            )
            conn.commit()

        ver_fail = cloud_archive.verify_cloud_archive(self.db_path, vid)
        self.assertFalse(ver_fail["ok"])
        self.assertFalse(ver_fail["verified"])

        # 校验失败后仍坚决拒绝释放
        rel_after_fail = cloud_archive.release_local_hot_copy(self.db_path, vid)
        self.assertFalse(rel_after_fail["ok"])
        self.assertEqual(rel_after_fail["reason"], "cloud_archive_not_verified")

        # 按需取回也必须拒绝交付，不产生目标文件
        bad_target = self.root / "must_not_exist.md"
        with self.assertRaises(ValueError):
            cloud_archive.retrieve_from_cloud(self.db_path, vid, target_path=bad_target)
        self.assertFalse(bad_target.exists())

    def test_real_restic_rclone_full_cold_tier_lifecycle(self) -> None:
        """真实 Restic 0.20.0 + Rclone 1.76.1 完整冷热分层生命周期与未校验拒绝释放验证。"""
        tools = cloud_archive.detect_cloud_tools()
        self.assertTrue(tools["ready"], f"本机 Restic/Rclone 未就绪: {tools}")

        content_bytes = (
            "# M5 可选云归档端到端验证文档\n"
            "逐字节 SHA-256 一致性测试内容：" + ("土卫六-Titan-M5-" * 200) + "\n"
        ).encode("utf-8")
        expected_sha = _sha256_bytes(content_bytes)

        ver = self._capture_sample_file("m5_lifecycle.md", content_bytes)
        vid = ver["version_id"]
        self.assertEqual(ver["backend"], "restic")
        self.assertEqual(ver["sha256"], expected_sha)

        cloud_archive.save_cloud_archive_config(
            self.db_path,
            {
                "enabled": True,
                "provider": "local_rclone",
                "remote_name": "local_archive",
                "remote_path": str(self.remote_dir),
                "allowed_upload_dirs": [str(self.watch_dir)],
                "only_on_ac_power": True,
                "pause_on_low_battery": True,
                "low_battery_threshold": 20,
            },
        )

        # 1. 测试真实 Rclone local 远端连通性
        test_res = cloud_archive.test_cloud_remote(self.db_path)
        self.assertTrue(test_res["ok"], f"local_rclone 连通测试失败: {test_res}")
        self.assertTrue(test_res["remote_uri"].startswith("rclone:local_archive:"))

        # 2. 入队并上传至独立远端 Restic+Rclone 仓库
        enq = cloud_archive.enqueue_cloud_archive(
            self.db_path, vid, pmset_output=AC_POWER_PMSET, online=True
        )
        self.assertTrue(enq["ok"])
        self.assertEqual(enq["status"], "queued")

        proc = cloud_archive.process_archive_queue(
            self.db_path, pmset_output=AC_POWER_PMSET, online=True
        )
        self.assertTrue(proc["ok"])
        self.assertEqual(proc["uploaded_count"], 1)
        self.assertEqual(proc["remaining_queued"], 0)
        uploaded_item = proc["uploaded"][0]
        self.assertEqual(uploaded_item["version_id"], vid)
        self.assertEqual(uploaded_item["storage_tier"], "synced_both")
        self.assertFalse(uploaded_item["verified"])
        self.assertTrue(uploaded_item["cloud_snapshot_id"])

        # 确认独立远端目录已初始化为真实 Restic 仓库（绝非直接拷贝本地仓库目录）
        self.assertTrue((self.remote_dir / "config").is_file())
        self.assertTrue((self.remote_dir / "snapshots").is_dir())

        # 3. 未校验前尝试释放本地热副本 -> 必须坚决拒绝！
        refused = cloud_archive.release_local_hot_copy(self.db_path, vid)
        self.assertFalse(refused["ok"])
        self.assertFalse(refused["released"])
        self.assertEqual(refused["reason"], "cloud_archive_not_verified")

        # 4. 执行远端存在性 + 回读 SHA-256 校验
        verify_res = cloud_archive.verify_cloud_archive(self.db_path, vid)
        self.assertTrue(verify_res["ok"], f"云端校验失败: {verify_res}")
        self.assertTrue(verify_res["verified"])
        self.assertTrue(verify_res["sha256_verified"])
        self.assertEqual(verify_res["actual_sha256"], expected_sha)
        self.assertTrue(verify_res["verified_at"])

        # 5. 校验通过后释放本地热副本空间，并确认 SQLite 索引保留、本地 Restic 快照已清理
        rel_res = cloud_archive.release_local_hot_copy(self.db_path, vid)
        self.assertTrue(rel_res["ok"], f"释放本地热副本失败: {rel_res}")
        self.assertTrue(rel_res["released"])
        self.assertEqual(rel_res["storage_tier"], "cold_cloud")
        self.assertTrue(rel_res["local_index_preserved"])

        # 验证 SQLite file_versions 索引仍然完整保留
        vers = version_store.list_file_versions(self.db_path, ver["file_path"])
        self.assertEqual(vers["total"], 1)
        self.assertEqual(vers["versions"][0]["version_id"], vid)

        # 验证本地热副本 Restic 快照确实已被 forget+prune 释放（本地直接 restore 应失败）
        with self.assertRaises(RuntimeError):
            version_store.restore_version(
                self.db_path, vid, mode="copy", target_path=self.root / "should_fail_local.md"
            )

        # 6. 按需从云端取回文件，并逐字节校验 SHA-256 完全一致
        out_path = self.root / "retrieved_from_cloud.md"
        ret_res = cloud_archive.retrieve_from_cloud(self.db_path, vid, target_path=out_path)
        self.assertTrue(ret_res["ok"])
        self.assertTrue(ret_res["sha256_verified"])
        self.assertEqual(ret_res["expected_sha256"], expected_sha)
        self.assertEqual(ret_res["actual_sha256"], expected_sha)
        self.assertEqual(ret_res["storage_tier"], "cold_cloud")
        self.assertTrue(out_path.is_file())
        self.assertEqual(out_path.read_bytes(), content_bytes)

    def test_power_battery_low_battery_offline_queue_and_resume(self) -> None:
        """验证 macOS 电源检测、电池/低电量/断网自动入队与条件恢复后自动续传。"""
        # 验证真实 pmset 解析及三种 mock 状态
        real_pwr = cloud_archive.get_power_status()
        self.assertIn("on_ac_power", real_pwr)
        self.assertIn("battery_percent", real_pwr)

        p_ac = cloud_archive.get_power_status(pmset_output=AC_POWER_PMSET)
        self.assertTrue(p_ac["on_ac_power"])
        self.assertEqual(p_ac["battery_percent"], 100)

        p_batt = cloud_archive.get_power_status(pmset_output=BATTERY_80_PMSET)
        self.assertFalse(p_batt["on_ac_power"])
        self.assertTrue(p_batt["on_battery"])
        self.assertEqual(p_batt["battery_percent"], 80)

        p_low = cloud_archive.get_power_status(pmset_output=BATTERY_15_PMSET)
        self.assertFalse(p_low["on_ac_power"])
        self.assertEqual(p_low["battery_percent"], 15)

        # 授权必须与历史版本真实父目录一致，客户端 project 不能代为授权。
        project_dir = self.root / "TitanThesis"
        project_dir.mkdir()
        ver = self._capture_sample_file("queued_doc.md", b"offline queue resume payload\n", project_dir)
        vid = ver["version_id"]

        cloud_archive.save_cloud_archive_config(
            self.db_path,
            {
                "enabled": True,
                "provider": "local_rclone",
                "remote_name": "local_archive",
                "remote_path": str(self.remote_dir),
                "allowed_upload_projects": ["TitanThesis"],
                "only_on_ac_power": True,
                "pause_on_low_battery": True,
                "low_battery_threshold": 20,
            },
        )

        # 场景 1：电池供电 -> 入队且暂停上传
        enq = cloud_archive.enqueue_cloud_archive(
            self.db_path,
            vid,
            project="TitanThesis",
            pmset_output=BATTERY_80_PMSET,
            online=True,
        )
        self.assertTrue(enq["ok"])
        self.assertEqual(enq["status"], "queued")
        self.assertEqual(enq["reason"], "on_battery_power")

        # 重复入队同一版本应去重，不产生冗余队列项
        enq_dup = cloud_archive.enqueue_cloud_archive(
            self.db_path,
            vid,
            project="TitanThesis",
            pmset_output=BATTERY_15_PMSET,
            online=True,
        )
        self.assertTrue(enq_dup["deduped"])
        self.assertEqual(enq_dup["queue_id"], enq["queue_id"])
        self.assertEqual(enq_dup["reason"], "low_battery")

        # 场景 2：低电量 -> 处理队列暂停
        p1 = cloud_archive.process_archive_queue(
            self.db_path, pmset_output=BATTERY_15_PMSET, online=True
        )
        self.assertTrue(p1["paused"])
        self.assertEqual(p1["reason"], "low_battery")
        self.assertEqual(p1["uploaded_count"], 0)
        self.assertEqual(p1["remaining_queued"], 1)

        # 场景 3：已插电但断网 -> 处理队列暂停
        p2 = cloud_archive.process_archive_queue(
            self.db_path, pmset_output=AC_POWER_PMSET, online=False
        )
        self.assertTrue(p2["paused"])
        self.assertEqual(p2["reason"], "network_offline")
        self.assertEqual(p2["uploaded_count"], 0)
        self.assertEqual(p2["remaining_queued"], 1)

        # 场景 4：插电且网络恢复 -> 自动续传成功
        p3 = cloud_archive.process_archive_queue(
            self.db_path, pmset_output=AC_POWER_PMSET, online=True
        )
        self.assertTrue(p3["ok"])
        self.assertFalse(p3["paused"])
        self.assertEqual(p3["uploaded_count"], 1)
        self.assertEqual(p3["remaining_queued"], 0)

    def test_quark_and_baidu_placeholder_adapters(self) -> None:
        """验证夸克网盘（M8）与百度网盘（M7-4）适配器已激活注册，且在未授权时安全拦截不外传。"""
        adapters = {a["provider"]: a for a in cloud_archive.list_cloud_adapters()}
        self.assertIn("gdrive_rclone", adapters)
        self.assertIn("local_rclone", adapters)
        self.assertIn("quark", adapters)
        self.assertIn("baidu", adapters)

        self.assertTrue(adapters["gdrive_rclone"]["supported"])
        self.assertTrue(adapters["local_rclone"]["supported"])
        self.assertTrue(adapters["quark"]["supported"])
        self.assertEqual(adapters["quark"]["status"], "active")
        self.assertTrue(adapters["baidu"]["supported"])
        self.assertEqual(adapters["baidu"]["status"], "active")

        old_baidu_env = os.environ.get("PDM_BAIDU_OAUTH_FILE")
        old_quark_env = os.environ.get("PDM_QUARK_AUTH_FILE")
        os.environ["PDM_BAIDU_OAUTH_FILE"] = str(self.db_path.parent / "missing_baidu_oauth.json")
        os.environ["PDM_QUARK_AUTH_FILE"] = str(self.db_path.parent / "missing_quark_auth.json")
        try:
            for prov, expected_reason in (("quark", "quark_not_authorized"), ("baidu", "baidu_not_authorized")):
                cloud_archive.save_cloud_archive_config(
                    self.db_path,
                    {
                        "enabled": True,
                        "provider": prov,
                        "allowed_upload_dirs": [str(self.watch_dir)],
                    },
                )
                t_res = cloud_archive.test_cloud_remote(self.db_path)
                self.assertFalse(t_res["ok"])
                self.assertEqual(t_res["provider"], prov)
                self.assertEqual(t_res["reason"], expected_reason)
                self.assertTrue(t_res["message"])
        finally:
            if old_baidu_env is None:
                os.environ.pop("PDM_BAIDU_OAUTH_FILE", None)
            else:
                os.environ["PDM_BAIDU_OAUTH_FILE"] = old_baidu_env
            if old_quark_env is None:
                os.environ.pop("PDM_QUARK_AUTH_FILE", None)
            else:
                os.environ["PDM_QUARK_AUTH_FILE"] = old_quark_env

    def test_bridge_cli_all_ten_m5_cloud_actions(self) -> None:
        """通过真实 bridge.py CLI 验证全部 10 个 M5-C 协议动作（--action 与子命令模式）。"""
        content = b"# Bridge CLI M5-C Test\nAll 10 actions end-to-end.\n"
        ver = self._capture_sample_file("bridge_m5.md", content)
        vid = ver["version_id"]

        # 1. get_cloud_archive_config (--action)
        r1 = self._run_bridge_cli(["--db", str(self.db_path), "--action", "get_cloud_archive_config"])
        self.assertTrue(r1["ok"])
        self.assertFalse(r1["config"]["enabled"])
        self.assertGreaterEqual(len(r1["adapters"]), 4)

        # 2. save_cloud_archive_config (子命令)
        save_payload = json.dumps(
            {
                "enabled": True,
                "provider": "local_rclone",
                "remote_name": "local_archive",
                "remote_path": str(self.remote_dir),
                "allowed_upload_dirs": [str(self.watch_dir)],
                "only_on_ac_power": True,
                "pause_on_low_battery": True,
                "low_battery_threshold": 20,
            }
        )
        r2 = self._run_bridge_cli(
            ["save_cloud_archive_config", "--db", str(self.db_path), "--payload", save_payload]
        )
        self.assertTrue(r2["ok"])
        self.assertTrue(r2["config"]["enabled"])
        self.assertEqual(r2["config"]["provider"], "local_rclone")

        # 3. test_cloud_remote (--action)
        r3 = self._run_bridge_cli(["--db", str(self.db_path), "--action", "test_cloud_remote"])
        self.assertTrue(r3["ok"])

        # 4. get_power_status (--action with mock)
        r4 = self._run_bridge_cli(
            [
                "--db",
                str(self.db_path),
                "--action",
                "get_power_status",
                "--payload",
                json.dumps({"pmset_output": AC_POWER_PMSET}),
            ]
        )
        self.assertTrue(r4["ok"])
        self.assertTrue(r4["on_ac_power"])
        self.assertEqual(r4["battery_percent"], 100)

        # 5. enqueue_cloud_archive (子命令)
        r5 = self._run_bridge_cli(
            [
                "enqueue_cloud_archive",
                "--db",
                str(self.db_path),
                "--version-id",
                vid,
                "--payload",
                json.dumps({"pmset_output": AC_POWER_PMSET, "online": True}),
            ]
        )
        self.assertTrue(r5["ok"])
        self.assertEqual(r5["status"], "queued")

        # 6. process_cloud_archive_queue (--action)
        r6 = self._run_bridge_cli(
            [
                "--db",
                str(self.db_path),
                "--action",
                "process_cloud_archive_queue",
                "--payload",
                json.dumps({"pmset_output": AC_POWER_PMSET, "online": True}),
            ]
        )
        self.assertTrue(r6["ok"])
        self.assertEqual(r6["uploaded_count"], 1)

        # 7. list_cloud_archives (子命令)
        r7 = self._run_bridge_cli(["list_cloud_archives", "--db", str(self.db_path)])
        self.assertTrue(r7["ok"])
        self.assertEqual(r7["total"], 1)
        self.assertEqual(r7["archives"][0]["storage_tier"], "synced_both")

        # 8. verify_cloud_archive (--action)
        r8 = self._run_bridge_cli(
            [
                "--db",
                str(self.db_path),
                "--action",
                "verify_cloud_archive",
                "--payload",
                json.dumps({"version_id": vid}),
            ]
        )
        self.assertTrue(r8["ok"])
        self.assertTrue(r8["verified"])

        # 9. release_local_copy (子命令)
        r9 = self._run_bridge_cli(
            ["release_local_copy", "--db", str(self.db_path), "--version-id", vid]
        )
        self.assertTrue(r9["ok"])
        self.assertTrue(r9["released"])
        self.assertEqual(r9["storage_tier"], "cold_cloud")

        # 10. retrieve_cloud_version (--action)
        target_out = self.root / "bridge_retrieved.md"
        r10 = self._run_bridge_cli(
            [
                "--db",
                str(self.db_path),
                "--action",
                "retrieve_cloud_version",
                "--payload",
                json.dumps({"version_id": vid, "target_path": str(target_out)}),
            ]
        )
        self.assertTrue(r10["ok"])
        self.assertTrue(r10["sha256_verified"])
        self.assertEqual(target_out.read_bytes(), content)

    def test_revoked_authorization_before_queue_process_skips_and_uploads_nothing(self) -> None:
        """回归缺陷 1：断网入队后撤权清空目录/项目白名单，插电联网处理队列必须逐条复核并跳过，远端零快照。"""
        ver = self._capture_sample_file("revoked_secret.md", b"must never upload after revoke\n")
        vid = ver["version_id"]

        cloud_archive.save_cloud_archive_config(
            self.db_path,
            {
                "enabled": True,
                "provider": "local_rclone",
                "remote_name": "local_archive",
                "remote_path": str(self.remote_dir),
                "allowed_upload_dirs": [str(self.watch_dir)],
                "allowed_upload_projects": [],
                "only_on_ac_power": True,
                "pause_on_low_battery": True,
                "low_battery_threshold": 20,
            },
        )

        # 断网入队
        enq = cloud_archive.enqueue_cloud_archive(
            self.db_path, vid, pmset_output=AC_POWER_PMSET, online=False
        )
        self.assertTrue(enq["ok"])
        self.assertEqual(enq["status"], "queued")
        self.assertEqual(enq["reason"], "network_offline")

        # 撤权：清空目录和项目白名单，保持 enabled=True
        cloud_archive.save_cloud_archive_config(
            self.db_path,
            {
                "allowed_upload_dirs": [],
                "allowed_upload_projects": [],
            },
            merge_existing=True,
        )
        reloaded = cloud_archive.load_cloud_archive_config(self.db_path)
        self.assertTrue(reloaded["enabled"])
        self.assertEqual(reloaded["allowed_upload_dirs"], [])
        self.assertEqual(reloaded["allowed_upload_projects"], [])

        # 插电联网执行队列处理 -> 必须逐条复核并跳过，严禁上传
        proc = cloud_archive.process_archive_queue(
            self.db_path, pmset_output=AC_POWER_PMSET, online=True
        )
        self.assertTrue(proc["ok"])
        self.assertEqual(proc["uploaded_count"], 0)
        self.assertEqual(proc["skipped_count"], 1)
        self.assertEqual(proc["remaining_queued"], 0)
        self.assertEqual(proc["skipped"][0]["version_id"], vid)
        self.assertEqual(proc["skipped"][0]["reason"], "authorization_revoked")

        # 确认 cloud_archives 为空，队列项已置 cancelled，且远端目录无任何新增快照
        listed = cloud_archive.list_cloud_archives(self.db_path)
        self.assertEqual(listed["total"], 0)
        self.assertEqual(listed["queued_count"], 0)
        self.assertEqual(listed["queue"][0]["status"], "cancelled")
        self.assertEqual(listed["queue"][0]["reason"], "authorization_revoked")
        self.assertEqual(list(self.remote_dir.iterdir()), [])

    def test_retrieve_from_cloud_refuses_overwrite_by_default_and_backs_up_b_when_allowed(self) -> None:
        """回归缺陷 2：云端取回默认拒绝覆盖已有未保存文件 B；安全另存不损 B；显式覆盖须先为 B 建可恢复快照。"""
        content_a = b"# Note Version A\noriginal archived content\n"
        content_b = b"# Note Version B\nunsaved local edits that must never be lost\n"
        ver_a = self._capture_sample_file("note.md", content_a)
        vid_a = ver_a["version_id"]
        orig_path = Path(ver_a["file_path"])

        cloud_archive.save_cloud_archive_config(
            self.db_path,
            {
                "enabled": True,
                "provider": "local_rclone",
                "remote_name": "local_archive",
                "remote_path": str(self.remote_dir),
                "allowed_upload_dirs": [str(self.watch_dir)],
            },
        )
        cloud_archive.enqueue_cloud_archive(
            self.db_path, vid_a, pmset_output=AC_POWER_PMSET, online=True
        )
        proc = cloud_archive.process_archive_queue(
            self.db_path, pmset_output=AC_POWER_PMSET, online=True
        )
        self.assertEqual(proc["uploaded_count"], 1)

        v_res = cloud_archive.verify_cloud_archive(self.db_path, vid_a)
        self.assertTrue(v_res["verified"])
        r_res = cloud_archive.release_local_hot_copy(self.db_path, vid_a)
        self.assertTrue(r_res["released"])

        # 将原文件改为未扫描的新内容 B
        orig_path.write_bytes(content_b)

        # 1. 默认不允许直接覆盖已存在的原路径，必须拒绝且 B 完好无损
        with self.assertRaises(FileExistsError):
            cloud_archive.retrieve_from_cloud(self.db_path, vid_a, target_path=orig_path)
        self.assertEqual(orig_path.read_bytes(), content_b)
        self.assertEqual(version_store.list_file_versions(self.db_path, str(orig_path))["total"], 1)

        # 2. 不传 target_path 时自动安全另存，不触碰原文件 B
        safe_copy = cloud_archive.retrieve_from_cloud(self.db_path, vid_a)
        self.assertTrue(safe_copy["ok"])
        self.assertNotEqual(Path(safe_copy["restored_path"]).resolve(), orig_path.resolve())
        self.assertEqual(Path(safe_copy["restored_path"]).read_bytes(), content_a)
        self.assertEqual(orig_path.read_bytes(), content_b)

        # 3. 显式 allow_overwrite=True 时，必须先为 B 成功创建可恢复安全快照，再覆写为 A
        ow_res = cloud_archive.retrieve_from_cloud(
            self.db_path, vid_a, target_path=orig_path, allow_overwrite=True
        )
        self.assertTrue(ow_res["ok"])
        self.assertEqual(orig_path.read_bytes(), content_a)
        backup = ow_res["pre_restore_backup"]
        self.assertIsNotNone(backup)
        self.assertEqual(backup["sha256"], _sha256_bytes(content_b))
        self.assertEqual(backup["trigger_type"], "pre_cloud_retrieve_backup")

        # 确认 file_versions 已有 2 行，且可从 B 的安全快照逐字节还原回 B
        vers_after = version_store.list_file_versions(self.db_path, str(orig_path))
        self.assertEqual(vers_after["total"], 2)
        recovered_b_path = self.root / "recovered_b.md"
        rec_b = version_store.restore_version(
            self.db_path, backup["version_id"], mode="copy", target_path=recovered_b_path
        )
        self.assertTrue(rec_b["ok"])
        self.assertEqual(recovered_b_path.read_bytes(), content_b)


if __name__ == "__main__":
    unittest.main()
