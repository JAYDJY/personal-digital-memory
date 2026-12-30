"""M5-B 独立测试：冷热分层检索融合、冷数据标识、空间统计、P1-5 版本锁与旧库兼容。"""

from __future__ import annotations

from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest

BACKEND_DIR = Path(__file__).resolve().parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import bridge  # noqa: E402
import collector  # noqa: E402
import tier_search  # noqa: E402


class TestM5ColdTierSearch(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="pdm_m5_b_")
        self.root = Path(self._tmp.name)
        self.db_path = self.root / "memory.sqlite"
        self.snap_dir = self.root / "snapshots"
        self.snap_dir.mkdir(parents=True, exist_ok=True)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _seed_mixed_tier_db(self) -> dict[str, Path]:
        """构造包含 hot_local / synced_both / cold_cloud 三类版本的演示库。"""
        # 报价表.xlsx 有 3 个版本：
        #   v1 -> cold_cloud (本地热副本已物理删除，400 字节已释放)
        #   v2 -> cold_cloud (本地热副本已物理删除，600 字节已释放)
        #   v3 -> synced_both (本地与云端双份，800 字节)
        # 论文初稿.md 有 1 个版本：
        #   v1 -> hot_local (纯本地热数据，500 字节)
        b_q1 = ("报价表第一版初始内容：无线耳机单价299元\n" * 10).encode("utf-8")
        b_q2 = ("报价表第二版调价内容：无线耳机单价259元\n" * 15).encode("utf-8")
        b_q3 = ("报价表第三版终稿内容：无线耳机单价239元\n" * 20).encode("utf-8")
        b_paper = ("个人数字记忆系统毕设论文初稿内容：冷热分层存储架构\n" * 8).encode("utf-8")

        s_q1 = self.snap_dir / "quote_v1.txt"
        s_q2 = self.snap_dir / "quote_v2.txt"
        s_q3 = self.snap_dir / "quote_v3.txt"
        s_paper = self.snap_dir / "paper_v1.md"

        # 仅保留 v3 与 paper 的本地快照，v1 与 v2 本地热副本不写入磁盘（模拟已释放清理）
        s_q3.write_bytes(b_q3)
        s_paper.write_bytes(b_paper)

        with closing(sqlite3.connect(self.db_path)) as conn, conn:
            collector._init_db(conn)
            conn.execute(
                """
                CREATE TABLE file_versions (
                    version_id TEXT PRIMARY KEY,
                    file_path TEXT NOT NULL,
                    file_name TEXT NOT NULL,
                    version_num INTEGER NOT NULL,
                    summary TEXT,
                    sha256 TEXT NOT NULL,
                    size_bytes INTEGER NOT NULL,
                    snapshot_path TEXT,
                    project TEXT,
                    captured_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE cloud_archives (
                    archive_id TEXT PRIMARY KEY,
                    version_id TEXT NOT NULL,
                    storage_tier TEXT NOT NULL,
                    cloud_snapshot_id TEXT,
                    remote_provider TEXT,
                    local_released INTEGER NOT NULL DEFAULT 0,
                    freed_bytes INTEGER NOT NULL DEFAULT 0,
                    archived_at TEXT,
                    released_at TEXT
                )
                """
            )

            rows_fv = [
                (
                    "fv_q1",
                    "/authorized/报价中心/报价表.txt",
                    "报价表.txt",
                    1,
                    "2026年3月2日初始报价（故意含数字2和3验证防错引）",
                    hashlib.sha256(b_q1).hexdigest(),
                    len(b_q1),
                    str(s_q1),  # 磁盘上已释放不存在
                    "报价中心",
                    "2026-05-01T09:00:00Z",
                ),
                (
                    "fv_q2",
                    "/authorized/报价中心/报价表.txt",
                    "报价表.txt",
                    2,
                    "2026年5月调价方案：单价调整记录",
                    hashlib.sha256(b_q2).hexdigest(),
                    len(b_q2),
                    str(s_q2),  # 磁盘上已释放不存在
                    "报价中心",
                    "2026-05-02T09:00:00Z",
                ),
                (
                    "fv_q3",
                    "/authorized/报价中心/报价表.txt",
                    "报价表.txt",
                    3,
                    "2026年5月终版促销报价",
                    hashlib.sha256(b_q3).hexdigest(),
                    len(b_q3),
                    str(s_q3),
                    "报价中心",
                    "2026-05-03T09:00:00Z",
                ),
                (
                    "fv_p1",
                    "/authorized/毕业论文/论文初稿.md",
                    "论文初稿.md",
                    1,
                    "冷热分层与云归档章节草稿",
                    hashlib.sha256(b_paper).hexdigest(),
                    len(b_paper),
                    str(s_paper),
                    "毕业论文",
                    "2026-05-04T10:00:00Z",
                ),
            ]
            conn.executemany(
                "INSERT INTO file_versions VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                rows_fv,
            )

            rows_ca = [
                (
                    "ca_1",
                    "fv_q1",
                    "cold_cloud",
                    "gdrive_snap_q1_001",
                    "google_drive",
                    1,
                    len(b_q1),
                    "2026-05-01T12:00:00Z",
                    "2026-05-10T01:00:00Z",
                ),
                (
                    "ca_2",
                    "fv_q2",
                    "cold_cloud",
                    "gdrive_snap_q2_002",
                    "google_drive",
                    1,
                    len(b_q2),
                    "2026-05-02T12:00:00Z",
                    "2026-05-10T01:05:00Z",
                ),
                (
                    "ca_3",
                    "fv_q3",
                    "synced_both",
                    "gdrive_snap_q3_003",
                    "google_drive",
                    0,
                    0,
                    "2026-05-03T12:00:00Z",
                    None,
                ),
            ]
            conn.executemany(
                "INSERT INTO cloud_archives VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                rows_ca,
            )

        return {
            "q1": s_q1,
            "q2": s_q2,
            "q3": s_q3,
            "paper": s_paper,
            "sizes": {  # type: ignore[dict-item]
                "q1": len(b_q1),
                "q2": len(b_q2),
                "q3": len(b_q3),
                "paper": len(b_paper),
            },
        }

    def test_storage_tier_summary_counts_and_bytes(self) -> None:
        info = self._seed_mixed_tier_db()
        sizes = info["sizes"]  # type: ignore[assignment]

        summary = tier_search.get_storage_tier_summary(self.db_path)
        self.assertTrue(summary["ok"])
        self.assertTrue(summary["file_versions_table_exists"])
        self.assertTrue(summary["cloud_archives_table_exists"])
        self.assertEqual(summary["total_files"], 2)
        self.assertEqual(summary["total_versions"], 4)

        hot = summary["tiers"]["hot_local"]
        synced = summary["tiers"]["synced_both"]
        cold = summary["tiers"]["cold_cloud"]

        self.assertEqual(hot["file_count"], 1)
        self.assertEqual(hot["version_count"], 1)
        self.assertEqual(hot["local_used_bytes"], sizes["paper"])
        self.assertEqual(hot["freed_bytes"], 0)

        self.assertEqual(synced["file_count"], 1)
        self.assertEqual(synced["version_count"], 1)
        self.assertEqual(synced["local_used_bytes"], sizes["q3"])
        self.assertEqual(synced["freed_bytes"], 0)

        self.assertEqual(cold["file_count"], 1)
        self.assertEqual(cold["version_count"], 2)
        self.assertEqual(cold["local_used_bytes"], 0)
        self.assertEqual(cold["freed_bytes"], sizes["q1"] + sizes["q2"])

        self.assertEqual(summary["local_used_bytes"], sizes["paper"] + sizes["q3"])
        self.assertEqual(summary["freed_bytes"], sizes["q1"] + sizes["q2"])
        self.assertEqual(
            summary["total_bytes"],
            sizes["q1"] + sizes["q2"] + sizes["q3"] + sizes["paper"],
        )
        self.assertIn("google_drive", summary["providers"])
        self.assertEqual(summary["providers"]["google_drive"]["cold_version_count"], 2)
        self.assertEqual(summary["providers"]["google_drive"]["synced_version_count"], 1)

    def test_cold_cloud_searchable_after_local_release_without_fabricating_quote(self) -> None:
        info = self._seed_mixed_tier_db()
        # 确认 v2 的本地热副本在磁盘上确实不存在
        self.assertFalse(info["q2"].exists())

        # 本地热副本已释放，依然可以通过本地 SQLite 索引秒搜命中，并准确标识需云端取回、绝不编造正文
        for q in ("报价表 第 2 版", "报价表第2版", "报价表 第二版", "报价表 v2"):
            res = tier_search.search_tiered_versions(self.db_path, q)
            self.assertTrue(res["ok"])
            self.assertEqual(res["status"], "FOUND", f"query={q!r} -> {res}")
            self.assertEqual(res["ids"], ["FileVersion:fv_q2"])
            self.assertEqual(res["storage_tier"], "cold_cloud")
            self.assertEqual(res["cloud_snapshot_id"], "gdrive_snap_q2_002")
            self.assertEqual(res["remote_provider"], "google_drive")
            self.assertTrue(res["needs_cloud_retrieve"])
            self.assertFalse(res["evidence_valid"])
            self.assertIsNone(res["quote"])
            self.assertIn("云端取回", res["hint"])
            self.assertEqual(len(res["items"]), 1)
            self.assertTrue(res["items"][0]["needs_cloud_retrieve"])
            self.assertIsNone(res["items"][0]["quote"])

        # P1-5 版本号防错引锁：搜不存在的版本「报价表 第 99 版」必须严格 UNKNOWN，绝不错引 v1/v2/v3
        res_missing = tier_search.search_tiered_versions(self.db_path, "报价表 第 99 版")
        self.assertEqual(res_missing["status"], "UNKNOWN")
        self.assertEqual(res_missing["ids"], [])
        self.assertIsNone(res_missing["quote"])
        self.assertFalse(res_missing["needs_cloud_retrieve"])

        # 命中本地仍存在的 synced_both（v3）与 hot_local（论文初稿）应经 SHA-256 校验通过并返回真实预览
        res_v3 = tier_search.search_tiered_versions(self.db_path, "报价表 第 3 版")
        self.assertEqual(res_v3["status"], "FOUND")
        self.assertEqual(res_v3["storage_tier"], "synced_both")
        self.assertFalse(res_v3["needs_cloud_retrieve"])
        self.assertTrue(res_v3["evidence_valid"])
        self.assertIn("239元", res_v3["quote"])

        res_hot = tier_search.search_tiered_versions(self.db_path, "论文初稿")
        self.assertEqual(res_hot["status"], "FOUND")
        self.assertEqual(res_hot["storage_tier"], "hot_local")
        self.assertFalse(res_hot["needs_cloud_retrieve"])
        self.assertTrue(res_hot["evidence_valid"])
        self.assertIn("冷热分层存储架构", res_hot["quote"])

        # 篡改 hot_local 快照后必须严格拒答 UNKNOWN
        info["paper"].write_bytes(b"tampered-paper-bytes")
        res_hot_tampered = tier_search.search_tiered_versions(self.db_path, "论文初稿")
        self.assertEqual(res_hot_tampered["status"], "UNKNOWN")
        self.assertFalse(res_hot_tampered["evidence_valid"])
        self.assertIsNone(res_hot_tampered["quote"])

    def test_tier_and_project_filtering(self) -> None:
        self._seed_mixed_tier_db()

        # 按 tier=cold_cloud 过滤搜「报价表」：仅返回冷数据 v1、v2（ASK 且不泄露正文）
        res_cold = tier_search.search_tiered_versions(self.db_path, "报价表", tier="cold_cloud")
        self.assertEqual(res_cold["status"], "ASK")
        self.assertEqual(set(res_cold["ids"]), {"FileVersion:fv_q1", "FileVersion:fv_q2"})
        self.assertTrue(res_cold["needs_cloud_retrieve"])
        self.assertIsNone(res_cold["quote"])
        for it in res_cold["items"]:
            self.assertEqual(it["storage_tier"], "cold_cloud")
            self.assertTrue(it["needs_cloud_retrieve"])
            self.assertIsNone(it["quote"])

        # 按 tier=hot_local 过滤搜「报价表」：报价表无 hot_local 版本，返回 UNKNOWN
        res_hot_quote = tier_search.search_tiered_versions(self.db_path, "报价表", tier="hot_local")
        self.assertEqual(res_hot_quote["status"], "UNKNOWN")
        self.assertEqual(res_hot_quote["total"], 0)

        # 按 tier=hot_local 过滤搜「论文初稿」：精准命中
        res_hot_paper = tier_search.search_tiered_versions(self.db_path, "论文初稿", tier="hot_local")
        self.assertEqual(res_hot_paper["status"], "FOUND")
        self.assertEqual(res_hot_paper["ids"], ["FileVersion:fv_p1"])
        self.assertEqual(res_hot_paper["storage_tier"], "hot_local")

        # 按 tier=synced_both + project=报价中心 过滤搜「报价表」：唯一命中 v3
        res_synced = tier_search.search_tiered_versions(
            self.db_path,
            "报价表",
            tier="synced_both",
            project="报价中心",
        )
        self.assertEqual(res_synced["status"], "FOUND")
        self.assertEqual(res_synced["ids"], ["FileVersion:fv_q3"])
        self.assertEqual(res_synced["storage_tier"], "synced_both")

        # 空 query + tier=cold_cloud：列出全部纯云端冷数据版本
        res_browse_cold = tier_search.search_tiered_versions(self.db_path, "", tier="cold_cloud")
        self.assertEqual(res_browse_cold["status"], "ASK")
        self.assertEqual(res_browse_cold["total"], 2)
        self.assertTrue(all(it["storage_tier"] == "cold_cloud" for it in res_browse_cold["items"]))

    def test_legacy_db_without_cloud_archives_table_graceful_compatibility(self) -> None:
        """旧库尚未建 cloud_archives 表时，零报错且全部归类为 hot_local。"""
        content = "旧版 M4 历史文件正文：本地未接入云归档\n".encode("utf-8")
        snap = self.snap_dir / "legacy_v1.md"
        snap.write_bytes(content)

        with closing(sqlite3.connect(self.db_path)) as conn, conn:
            collector._init_db(conn)
            conn.execute(
                """
                CREATE TABLE file_versions (
                    version_id TEXT PRIMARY KEY,
                    file_path TEXT NOT NULL,
                    file_name TEXT NOT NULL,
                    version_num INTEGER NOT NULL,
                    sha256 TEXT NOT NULL,
                    size_bytes INTEGER NOT NULL,
                    snapshot_path TEXT NOT NULL,
                    captured_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                "INSERT INTO file_versions VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    "legacy_v1",
                    "/authorized/旧项目/旧方案.md",
                    "旧方案.md",
                    1,
                    hashlib.sha256(content).hexdigest(),
                    len(content),
                    str(snap),
                    "2026-04-01T08:00:00Z",
                ),
            )

        summary = tier_search.get_storage_tier_summary(self.db_path)
        self.assertTrue(summary["ok"])
        self.assertTrue(summary["file_versions_table_exists"])
        self.assertFalse(summary["cloud_archives_table_exists"])
        self.assertEqual(summary["total_files"], 1)
        self.assertEqual(summary["total_versions"], 1)
        self.assertEqual(summary["tiers"]["hot_local"]["version_count"], 1)
        self.assertEqual(summary["tiers"]["hot_local"]["local_used_bytes"], len(content))
        self.assertEqual(summary["tiers"]["synced_both"]["version_count"], 0)
        self.assertEqual(summary["tiers"]["cold_cloud"]["version_count"], 0)
        self.assertEqual(summary["freed_bytes"], 0)

        res = tier_search.search_tiered_versions(self.db_path, "旧方案 第 1 版")
        self.assertEqual(res["status"], "FOUND")
        self.assertFalse(res["cloud_archives_table_exists"])
        self.assertEqual(res["storage_tier"], "hot_local")
        self.assertFalse(res["needs_cloud_retrieve"])
        self.assertTrue(res["evidence_valid"])
        self.assertIn("本地未接入云归档", res["quote"])

        # 甚至连 file_versions 都不存在的新库也应零报错返回全 0 / UNKNOWN
        empty_db = self.root / "empty.sqlite"
        empty_summary = tier_search.get_storage_tier_summary(empty_db)
        self.assertTrue(empty_summary["ok"])
        self.assertEqual(empty_summary["total_versions"], 0)
        empty_search = tier_search.search_tiered_versions(empty_db, "任意内容")
        self.assertTrue(empty_search["ok"])
        self.assertEqual(empty_search["status"], "UNKNOWN")

    def test_decoupled_cloud_archives_schema_inference(self) -> None:
        """即使 M5-C 的 cloud_archives 表不含显式 storage_tier 列，仅靠 status/local_released 也能准确推导。"""
        b1 = b"version-one-bytes"
        b2 = b"version-two-bytes-longer"
        s2 = self.snap_dir / "infer_v2.txt"
        s2.write_bytes(b2)

        with closing(sqlite3.connect(self.db_path)) as conn, conn:
            conn.execute(
                """
                CREATE TABLE file_versions (
                    version_id TEXT PRIMARY KEY,
                    file_path TEXT NOT NULL,
                    file_name TEXT NOT NULL,
                    version_num INTEGER NOT NULL,
                    sha256 TEXT NOT NULL,
                    size_bytes INTEGER NOT NULL,
                    snapshot_path TEXT,
                    captured_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE cloud_archives (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    version_id TEXT NOT NULL,
                    status TEXT NOT NULL,
                    local_released INTEGER NOT NULL DEFAULT 0,
                    remote_snapshot_id TEXT,
                    provider TEXT,
                    synced_at TEXT
                )
                """
            )
            conn.execute(
                "INSERT INTO file_versions VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                ("v1", "/work/合同.txt", "合同.txt", 1, hashlib.sha256(b1).hexdigest(), len(b1), None, "2026-05-01T00:00:00Z"),
            )
            conn.execute(
                "INSERT INTO file_versions VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                ("v2", "/work/合同.txt", "合同.txt", 2, hashlib.sha256(b2).hexdigest(), len(b2), str(s2), "2026-05-02T00:00:00Z"),
            )
            conn.execute(
                "INSERT INTO cloud_archives (version_id, status, local_released, remote_snapshot_id, provider, synced_at) VALUES (?, ?, ?, ?, ?, ?)",
                ("v1", "archived", 1, "rclone_snap_1", "rclone_gdrive", "2026-05-01T01:00:00Z"),
            )
            conn.execute(
                "INSERT INTO cloud_archives (version_id, status, local_released, remote_snapshot_id, provider, synced_at) VALUES (?, ?, ?, ?, ?, ?)",
                ("v2", "synced", 0, "rclone_snap_2", "rclone_gdrive", "2026-05-02T01:00:00Z"),
            )

        summary = tier_search.get_storage_tier_summary(self.db_path)
        self.assertEqual(summary["tiers"]["cold_cloud"]["version_count"], 1)
        self.assertEqual(summary["tiers"]["cold_cloud"]["freed_bytes"], len(b1))
        self.assertEqual(summary["tiers"]["synced_both"]["version_count"], 1)
        self.assertEqual(summary["tiers"]["synced_both"]["local_used_bytes"], len(b2))

        res_v1 = tier_search.search_tiered_versions(self.db_path, "合同 第 1 版")
        self.assertEqual(res_v1["status"], "FOUND")
        self.assertEqual(res_v1["storage_tier"], "cold_cloud")
        self.assertEqual(res_v1["cloud_snapshot_id"], "rclone_snap_1")
        self.assertEqual(res_v1["remote_provider"], "rclone_gdrive")
        self.assertTrue(res_v1["needs_cloud_retrieve"])
        self.assertIsNone(res_v1["quote"])

    def test_bridge_cli_and_python_actions_for_m5_tier_search(self) -> None:
        self._seed_mixed_tier_db()

        # 1. Python bridge.run_action
        py_sum = bridge.run_action(self.db_path, "get_storage_tier_summary")
        self.assertTrue(py_sum["ok"])
        self.assertEqual(py_sum["action"], "get_storage_tier_summary")
        self.assertEqual(py_sum["tiers"]["cold_cloud"]["version_count"], 2)

        py_search = bridge.run_action(
            self.db_path,
            "search_tiered_versions",
            query="报价表 第 2 版",
            payload={"tier": "cold_cloud"},
        )
        self.assertTrue(py_search["ok"])
        self.assertEqual(py_search["status"], "FOUND")
        self.assertEqual(py_search["storage_tier"], "cold_cloud")
        self.assertTrue(py_search["needs_cloud_retrieve"])

        # 2. CLI --action 模式
        proc_sum = subprocess.run(
            [
                sys.executable,
                str(BACKEND_DIR / "bridge.py"),
                "--db",
                str(self.db_path),
                "--action",
                "get_storage_tier_summary",
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        cli_sum = json.loads(proc_sum.stdout)
        self.assertTrue(cli_sum["ok"])
        self.assertEqual(cli_sum["action"], "get_storage_tier_summary")
        self.assertEqual(cli_sum["total_versions"], 4)

        proc_act_search = subprocess.run(
            [
                sys.executable,
                str(BACKEND_DIR / "bridge.py"),
                "--db",
                str(self.db_path),
                "--action",
                "search_tiered_versions",
                "--query",
                "报价表 第 1 版",
                "--tier",
                "cold_cloud",
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        cli_act_search = json.loads(proc_act_search.stdout)
        self.assertTrue(cli_act_search["ok"])
        self.assertEqual(cli_act_search["status"], "FOUND")
        self.assertEqual(cli_act_search["ids"], ["FileVersion:fv_q1"])
        self.assertEqual(cli_act_search["cloud_snapshot_id"], "gdrive_snap_q1_001")
        self.assertTrue(cli_act_search["needs_cloud_retrieve"])
        self.assertIsNone(cli_act_search["quote"])

        # 3. CLI 子命令模式
        proc_sub_search = subprocess.run(
            [
                sys.executable,
                str(BACKEND_DIR / "bridge.py"),
                "search_tiered_versions",
                "--db",
                str(self.db_path),
                "--query",
                "论文初稿",
                "--tier",
                "hot_local",
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        cli_sub_search = json.loads(proc_sub_search.stdout)
        self.assertTrue(cli_sub_search["ok"])
        self.assertEqual(cli_sub_search["command"], "search_tiered_versions")
        self.assertEqual(cli_sub_search["status"], "FOUND")
        self.assertEqual(cli_sub_search["storage_tier"], "hot_local")
        self.assertTrue(cli_sub_search["evidence_valid"])


if __name__ == "__main__":
    unittest.main()
