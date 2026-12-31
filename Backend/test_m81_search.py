"""M8.1-B 检索、冷热统计、智能复盘与工作流时间线合成样例回归测试。

运行方式（独立临时 HOME，不留 __pycache__）：
    python3 -B -m unittest test_m81_search
"""

from __future__ import annotations

from contextlib import closing
from datetime import datetime, timedelta, timezone
import hashlib
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest import mock

BACKEND_DIR = Path(__file__).resolve().parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import collector  # noqa: E402
import offline  # noqa: E402
import smart_review  # noqa: E402
import smart_search  # noqa: E402
import tier_search  # noqa: E402
import workflow_timeline  # noqa: E402


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _insert_event_with_file(
    db_path: Path,
    ev_dir: Path,
    *,
    source: str,
    event_id: str,
    project: str,
    text: str,
    filename: str,
    timestamp: str = "2026-12-30T10:15:00+08:00",
    plugin: str = "plain",
    title: str | None = None,
) -> Path:
    fpath = ev_dir / filename
    fpath.parent.mkdir(parents=True, exist_ok=True)
    raw = text.encode("utf-8")
    fpath.write_bytes(raw)
    sha = _sha256_bytes(raw)
    with closing(sqlite3.connect(db_path)) as conn, conn:
        collector._init_db(conn)
        conn.execute(
            """
            INSERT INTO events (
                source, id, text, source_file, byte_start, byte_end,
                raw_sha256, project, timestamp, title, plugin, record_fingerprint
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                source,
                event_id,
                text,
                str(fpath),
                0,
                len(raw),
                sha,
                project,
                timestamp,
                title or filename,
                plugin, "v81:" + sha,
            ),
        )
        conn.commit()
    return fpath


class TestM81SearchAndVisibility(unittest.TestCase):
    """覆盖 02/07/13：TEMP VIEW 撤权遮蔽、main.events FTS 保留、trace_event 脱敏、documents 独立来源、请求序号与耗时拆分。"""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="pdm_m81_b_search_")
        self.root = Path(self._tmp.name)
        self.db_path = self.root / "memory.sqlite"
        self.ev_dir = self.root / "evidence"
        self.ev_dir.mkdir(parents=True, exist_ok=True)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_02_07_temp_view_masking_and_fts_on_main_events(self) -> None:
        _insert_event_with_file(
            self.db_path,
            self.ev_dir,
            source="wechat",
            event_id="msg_a",
            project="Alpha",
            text="星海计划排期确认：周三提交验收",
            filename="alpha/chat.json",
            plugin="wechat",
        )
        _insert_event_with_file(
            self.db_path,
            self.ev_dir,
            source="wechat",
            event_id="msg_b",
            project="Beta",
            text="星海计划机密报价：内部底价九万元",
            filename="beta/chat.json",
            plugin="wechat",
        )
        _insert_event_with_file(
            self.db_path,
            self.ev_dir,
            source="documents",
            event_id="doc_1",
            project="Alpha",
            text="普通文档会议纪要：星海架构评审结论",
            filename="alpha/meeting.md",
            plugin="documents",
        )

        allowed_projects = {"Alpha"}

        def fake_filter_visible(conn: sqlite3.Connection) -> None:
            # 模拟主控提供的 TEMP VIEW（刻意不含 rowid 列，验证无 rowid 依赖）
            placeholders = ",".join(f"'{p}'" for p in sorted(allowed_projects))
            conn.execute("DROP VIEW IF EXISTS temp.events")
            conn.execute(
                f"CREATE TEMP VIEW events AS SELECT * FROM main.events WHERE project IN ({placeholders})"
            )

        def fake_trace_event(db_p, src, eid):
            if eid == "msg_b" and "Beta" not in allowed_projects:
                return {"valid": False, "status": "unauthorized"}
            if eid == "msg_a":
                return {
                    "valid": True,
                    "status": "valid",
                    "sanitized_quote": "星海计划排期确认：周三提交验收（已脱敏）",
                    "raw_line": '{"text":"不应泄漏的整文件明文"}',
                }
            return {"valid": True, "sanitized_quote": "星海架构评审结论" if eid == "doc_1" else "内部底价九万元"}

        with mock.patch.object(collector, "filter_visible_events", fake_filter_visible, create=True):
            with mock.patch.object(offline, "_get_collector") as mock_get_col:
                proxy_col = mock.MagicMock()
                proxy_col.filter_visible_events.side_effect = fake_filter_visible
                proxy_col.trace_event.side_effect = fake_trace_event
                mock_get_col.return_value = proxy_col

                # 1) FTS 路径只看到 Alpha 的 wechat 记录，绝不泄出 Beta；且采用 trace_event 脱敏输出
                res_fts = offline.query(self.db_path, "微信 星海计划", use_fts_index=True)
                self.assertEqual(res_fts["status"], "FOUND")
                self.assertEqual(res_fts["ids"], ["wechat:msg_a"])
                self.assertEqual(res_fts["quote"], "星海计划排期确认：周三提交验收（已脱敏）")
                self.assertNotIn("整文件明文", res_fts["quote"])

                # 2) FTS 索引保留在 main.events 上（撤权隐藏保留脱敏索引）
                with closing(sqlite3.connect(self.db_path)) as conn:
                    fts_cnt = conn.execute("SELECT COUNT(*) FROM events_fts_v1").fetchone()[0]
                self.assertEqual(fts_cnt, 3)

                # 3) 全表扫描路径同样遮蔽 Beta
                res_scan = offline.query(self.db_path, "内部底价九万元", use_fts_index=False)
                self.assertEqual(res_scan["status"], "UNKNOWN")
                self.assertIsNone(res_scan["quote"])

                # 4) select_id 访问被撤权记录直接拒答 UNKNOWN
                res_sel = offline.select_id(self.db_path, "wechat:msg_b")
                self.assertEqual(res_sel["status"], "UNKNOWN")
                self.assertIsNone(res_sel["quote"])

                # 5) documents 独立来源过滤
                res_doc = offline.query(self.db_path, "星海", source="documents", use_fts_index=True)
                self.assertEqual(res_doc["status"], "FOUND")
                self.assertEqual(res_doc["ids"], ["documents:doc_1"])

                # 6) 重新授权 Beta 后立即可查，无需丢失脱敏索引
                allowed_projects.add("Beta")
                res_reauth = offline.query(self.db_path, "内部底价九万元", use_fts_index=True)
                self.assertEqual(res_reauth["status"], "FOUND")
                self.assertEqual(res_reauth["ids"], ["wechat:msg_b"])

    def test_13_request_seq_data_version_and_miss_timing(self) -> None:
        _insert_event_with_file(
            self.db_path,
            self.ev_dir,
            source="Codex",
            event_id="c1",
            project="Aurora",
            text="极光导航模块性能调优记录",
            filename="aurora/c1.txt",
        )

        hit_res = offline.query(self.db_path, "极光导航", project="Aurora", request_seq=7)
        self.assertEqual(hit_res["status"], "FOUND")
        self.assertEqual(hit_res["request_seq"], 7)
        self.assertEqual(hit_res["project_filter"], "Aurora")
        self.assertTrue(hit_res["data_version"])
        self.assertTrue(hit_res["timing_ms"]["hit"])
        self.assertGreaterEqual(hit_res["timing_ms"]["local_ms"], 0.0)

        miss_res = offline.query(self.db_path, "完全不存在的星际关键词xyz", request_seq=8)
        self.assertEqual(miss_res["status"], "UNKNOWN")
        self.assertEqual(miss_res["request_seq"], 8)
        self.assertFalse(miss_res["timing_ms"]["hit"])
        self.assertLess(miss_res["timing_ms"]["local_ms"], 500.0)

        # 模拟 20 轮乱序响应接收端校验：仅接受 request_seq 最新且 data_version 一致的结果
        stale_overwrites = 0
        for round_idx in range(20):
            r_old = offline.query(self.db_path, "极光导航", request_seq=round_idx * 2 + 1)
            r_new = offline.query(self.db_path, "不存在关键词", request_seq=round_idx * 2 + 2)
            # 先到新结果，后到旧结果
            accepted = None
            for resp in (r_new, r_old):
                if accepted is None or resp["request_seq"] > accepted["request_seq"]:
                    accepted = resp
            if accepted["request_seq"] != r_new["request_seq"]:
                stale_overwrites += 1
        self.assertEqual(stale_overwrites, 0)


class TestM81TierSearch(unittest.TestCase):
    """覆盖 15/16/23/25：禁止共享快照误判、多云逐云校验、单云冗余提醒、未知大小!=0B、>4GB、等价路径、空白名单。"""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="pdm_m81_b_tier_")
        self.root = Path(self._tmp.name)
        self.db_path = self.root / "tier.sqlite"
        self.real_dir = self.root / "real_workspace"
        self.real_dir.mkdir(parents=True, exist_ok=True)
        self.alias_dir = self.root / "alias_workspace"
        os.symlink(self.real_dir, self.alias_dir)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _create_tables(self, conn: sqlite3.Connection) -> None:
        conn.executescript(
            """
            CREATE TABLE file_versions (
                version_id TEXT PRIMARY KEY,
                file_path TEXT NOT NULL,
                file_name TEXT NOT NULL,
                version_num INTEGER NOT NULL,
                summary TEXT,
                sha256 TEXT NOT NULL,
                size_bytes INTEGER,
                snapshot_id TEXT,
                snapshot_path TEXT,
                project TEXT,
                captured_at TEXT NOT NULL
            );
            CREATE TABLE cloud_archives (
                version_id TEXT NOT NULL,
                file_path TEXT NOT NULL,
                file_name TEXT NOT NULL,
                local_snapshot_id TEXT,
                cloud_snapshot_id TEXT NOT NULL,
                remote_provider TEXT NOT NULL,
                remote_repo TEXT NOT NULL,
                storage_tier TEXT NOT NULL DEFAULT 'synced_both',
                verified INTEGER NOT NULL DEFAULT 0,
                verified_at TEXT,
                sha256 TEXT NOT NULL,
                size_bytes INTEGER,
                uploaded_at TEXT NOT NULL,
                released_at TEXT,
                local_released INTEGER NOT NULL DEFAULT 0,
                last_error TEXT,
                PRIMARY KEY (version_id, remote_provider)
            );
            """
        )

    def test_25_shared_snapshot_not_falsely_archived_and_alias_paths(self) -> None:
        f1 = self.real_dir / "ProjA" / "a.txt"
        f2 = self.alias_dir / "ProjA" / "b.txt"
        f3 = self.real_dir / "ProjA" / "c.txt"
        f1.parent.mkdir(parents=True, exist_ok=True)
        b1, b2, b3 = b"A" * 834, b"B" * 37, b"C" * 100
        f1.write_bytes(b1)
        f2.write_bytes(b2)
        f3.write_bytes(b3)

        with closing(sqlite3.connect(self.db_path)) as conn, conn:
            self._create_tables(conn)
            # 三个文件共享同一个 local_snapshot_id = "batch_snap_001"，但只有 f1、f2 登记在 cloud_archives
            conn.executemany(
                "INSERT INTO file_versions VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    ("v_a", str(f1), "a.txt", 1, "报告A", _sha256_bytes(b1), 834, "batch_snap_001", str(f1), "ProjA", "2026-12-30T10:00:00Z"),
                    ("v_a_dup", str(self.alias_dir / "ProjA" / "a.txt"), "a.txt", 2, "报告A第二版", _sha256_bytes(b1), 834, "batch_snap_002", str(f1), "ProjA", "2026-12-30T11:00:00Z"),
                    ("v_b", str(f2), "b.txt", 1, "报告B", _sha256_bytes(b2), 37, "batch_snap_001", str(f2), "ProjA", "2026-12-30T10:00:00Z"),
                    ("v_c", str(f3), "c.txt", 1, "报告C未归档", _sha256_bytes(b3), 100, "batch_snap_001", str(f3), "ProjA", "2026-12-30T10:00:00Z"),
                ],
            )
            conn.executemany(
                "INSERT INTO cloud_archives VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    ("v_a", str(f1), "a.txt", "batch_snap_001", "cloud_s1", "baidu_netdisk", "baidu:repo", "synced_both", 1, "2026-12-30T10:05:00Z", _sha256_bytes(b1), 834, "2026-12-30T10:02:00Z", None, 0, None),
                    ("v_a", str(f1), "a.txt", "batch_snap_001", "cloud_s2", "quark_netdisk", "quark:repo", "synced_both", 0, None, _sha256_bytes(b1), 834, "2026-12-30T10:03:00Z", None, 0, None),
                    ("v_b", str(f2), "b.txt", "batch_snap_001", "cloud_s3", "google_drive", "gdrive:repo", "synced_both", 0, None, _sha256_bytes(b2), 37, "2026-12-30T10:04:00Z", None, 0, None),
                ],
            )
            conn.commit()

        summary = tier_search.get_storage_tier_summary(self.db_path)
        # a.txt 的 real_dir 与 alias_dir 路径等价，总文件数为 3（a, b, c），而非 4
        self.assertEqual(summary["total_files"], 3)
        # 仅 v_a 与 v_b 登记归档，共享快照的 v_c 必须是 hot_local，已归档文件数为 2
        self.assertEqual(summary["archived_files"], 2)
        self.assertEqual(summary["tiers"]["synced_both"]["version_count"], 2)
        self.assertEqual(summary["tiers"]["hot_local"]["version_count"], 2)

        # 搜索 v_a：保留 834 B、双云信息与逐云校验状态（baidu=True, quark=False）
        res_a = tier_search.search_tiered_versions(self.db_path, "报告A 第1版")
        self.assertEqual(res_a["status"], "FOUND")
        item_a = res_a["items"][0]
        self.assertEqual(item_a["size_bytes"], 834)
        self.assertEqual(set(item_a["remote_providers"]), {"baidu_netdisk", "quark_netdisk"})
        self.assertEqual(item_a["verified_providers"], ["baidu_netdisk"])
        self.assertTrue(item_a["verified"])
        self.assertFalse(item_a["low_redundancy"])

        # 搜索 v_b：未校验(verified=0) 绝不能推定为通过，且单云有冗余不足提醒
        res_b = tier_search.search_tiered_versions(self.db_path, "报告B")
        self.assertEqual(res_b["status"], "FOUND")
        item_b = res_b["items"][0]
        self.assertEqual(item_b["size_bytes"], 37)
        self.assertFalse(item_b["verified"])
        self.assertEqual(item_b["verified_providers"], [])
        self.assertTrue(item_b["low_redundancy"])
        self.assertIsNotNone(item_b["redundancy_warning"])

        # 空白名单绝不意外展示全部
        empty_sum = tier_search.get_storage_tier_summary(self.db_path, allowed_projects=[], allowed_dirs=[])
        self.assertEqual(empty_sum["scope"], "current")
        self.assertEqual(empty_sum["total_versions"], 0)
        self.assertEqual(empty_sum["all_history"]["total_versions"], 4)

        empty_search = tier_search.search_tiered_versions(self.db_path, "报告B", allowed_projects=[], allowed_dirs=[])
        self.assertEqual(empty_search["status"], "UNKNOWN")
        self.assertEqual(empty_search["total"], 0)

    def test_15_16_23_unknown_size_large_file_and_scope_reasons(self) -> None:
        huge_size = 5 * 1024 * 1024 * 1024 + 123  # > 4 GB
        p_zero = self.real_dir / "DirA" / "zero.bin"
        p_huge = self.real_dir / "DirA" / "huge.bin"
        p_unk = self.real_dir / "DirAB" / "unk.bin"
        p_zero.parent.mkdir(parents=True, exist_ok=True)
        p_unk.parent.mkdir(parents=True, exist_ok=True)
        p_zero.write_bytes(b"")

        with closing(sqlite3.connect(self.db_path)) as conn, conn:
            self._create_tables(conn)
            conn.executemany(
                "INSERT INTO file_versions VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    ("v_zero", str(p_zero), "zero.bin", 1, "空文件测试", _sha256_bytes(b""), 0, "s0", str(p_zero), "ProjZ", "2026-12-30T10:00:00Z"),
                    ("v_huge", str(p_huge), "huge.bin", 1, "超大文件测试", "a" * 64, huge_size, "s1", None, "ProjH", "2026-12-30T10:01:00Z"),
                    ("v_unk", str(p_unk), "unk.bin", 1, "未知大小测试", "b" * 64, None, "s2", None, "ProjU", "2026-12-30T10:02:00Z"),
                ],
            )
            conn.executemany(
                "INSERT INTO cloud_archives VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    ("v_huge", str(p_huge), "huge.bin", "s1", "cs_huge", "google_drive", "gdrive:r", "cold_cloud", 1, "2026-12-30T10:05:00Z", "a" * 64, huge_size, "2026-12-30T10:02:00Z", "2026-12-30T10:06:00Z", 1, None),
                    ("v_unk", str(p_unk), "unk.bin", "s2", "cs_unk", "google_drive", "gdrive:r", "cold_cloud", 0, None, "b" * 64, None, "2026-12-30T10:02:00Z", "2026-12-30T10:06:00Z", 1, None),
                ],
            )
            conn.commit()

        summary = tier_search.get_storage_tier_summary(self.db_path)
        self.assertEqual(summary["total_bytes"], huge_size)
        self.assertEqual(summary["unknown_size_count"], 1)

        # 未知大小绝不伪装成 0 B
        res_unk = tier_search.search_tiered_versions(self.db_path, "未知大小测试")
        self.assertEqual(res_unk["status"], "FOUND")
        self.assertIsNone(res_unk["items"][0]["size_bytes"])
        self.assertFalse(res_unk["items"][0]["size_known"])
        self.assertEqual(res_unk["items"][0]["size_display"], "未知")

        # 合法 0 B 仍保留 0
        res_zero = tier_search.search_tiered_versions(self.db_path, "空文件测试")
        self.assertEqual(res_zero["status"], "FOUND")
        self.assertEqual(res_zero["items"][0]["size_bytes"], 0)
        self.assertTrue(res_zero["items"][0]["size_known"])

        # 目录边界防相似前缀：DirA 不能误匹配 DirAB
        ok_a, reason_a = tier_search.match_version_scope(str(p_zero), project="ProjZ", allowed_dirs=[str(self.alias_dir / "DirA")])
        self.assertTrue(ok_a)
        self.assertEqual(reason_a, "dir_match")

        ok_ab, reason_ab = tier_search.match_version_scope(str(p_unk), project="ProjU", allowed_dirs=[str(self.alias_dir / "DirA")])
        self.assertFalse(ok_ab)
        self.assertEqual(reason_ab, "not_in_scope")

        ok_both, reason_both = tier_search.match_version_scope(
            str(p_zero),
            project="ProjZ",
            allowed_projects=["ProjZ"],
            allowed_dirs=[str(self.real_dir / "DirA")],
        )
        self.assertTrue(ok_both)
        self.assertEqual(reason_both, "project_and_dir_match")


class TestM81SmartReviewAndWorkflow(unittest.TestCase):
    """覆盖 21/32：复盘三态区分、不信任前端、不下载冷文件、微信分组 chat、时区不漂移。"""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="pdm_m81_b_rev_")
        self.root = Path(self._tmp.name)
        self.db_path = self.root / "rev.sqlite"
        self.ev_dir = self.root / "evidence"
        self.ev_dir.mkdir(parents=True, exist_ok=True)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_21_review_readability_states_and_rehydrate_rejects_forged_input(self) -> None:
        _insert_event_with_file(
            self.db_path,
            self.ev_dir,
            source="Codex",
            event_id="e_ok",
            project="Titan",
            text="真实库正文：完成检索模块优化",
            filename="titan/e_ok.txt",
            timestamp="2026-12-30 10:15:00",
        )
        good_file = self.ev_dir / "titan" / "good.md"
        good_bytes = b"good version body"
        good_file.write_bytes(good_bytes)

        with closing(sqlite3.connect(self.db_path)) as conn, conn:
            conn.executescript(
                """
                CREATE TABLE file_versions (
                    version_id TEXT PRIMARY KEY,
                    file_path TEXT NOT NULL,
                    file_name TEXT NOT NULL,
                    version_num INTEGER NOT NULL,
                    sha256 TEXT NOT NULL,
                    size_bytes INTEGER NOT NULL,
                    captured_at TEXT NOT NULL,
                    trigger_type TEXT DEFAULT 'scan',
                    note TEXT,
                    gap_detected INTEGER DEFAULT 0,
                    gap_reason TEXT,
                    snapshot_path TEXT,
                    project TEXT
                );
                CREATE TABLE cloud_archives (
                    version_id TEXT NOT NULL,
                    file_path TEXT NOT NULL,
                    file_name TEXT NOT NULL,
                    cloud_snapshot_id TEXT NOT NULL,
                    remote_provider TEXT NOT NULL,
                    remote_repo TEXT NOT NULL,
                    storage_tier TEXT NOT NULL,
                    verified INTEGER NOT NULL DEFAULT 0,
                    sha256 TEXT NOT NULL,
                    size_bytes INTEGER NOT NULL,
                    uploaded_at TEXT NOT NULL,
                    local_released INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (version_id, remote_provider)
                );
                """
            )
            conn.executemany(
                "INSERT INTO file_versions VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    ("v_good", str(good_file), "good.md", 1, _sha256_bytes(good_bytes), len(good_bytes), "2026-12-30T10:20:00+08:00", "scan", "可读版本", 0, None, str(good_file), "Titan"),
                    ("v_cold", str(self.ev_dir / "titan" / "cold.md"), "cold.md", 1, "c" * 64, 512, "2026-12-30T10:21:00+08:00", "scan", "冷数据版本", 0, None, str(self.ev_dir / "titan" / "missing_cold.md"), "Titan"),
                    ("v_dead", str(self.ev_dir / "titan" / "dead.md"), "dead.md", 1, "d" * 64, 256, "2026-12-30T10:22:00+08:00", "scan", "双端缺失版本", 0, None, str(self.ev_dir / "titan" / "missing_dead.md"), "Titan"),
                ],
            )
            conn.execute(
                "INSERT INTO cloud_archives VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                ("v_cold", str(self.ev_dir / "titan" / "cold.md"), "cold.md", "cs_cold", "google_drive", "gdrive:r", "cold_cloud", 1, "c" * 64, 512, "2026-12-30T10:22:00Z", 1),
            )
            conn.commit()

        gathered = smart_review.gather_review_evidence(self.db_path, "整理 Titan 进展", days=0)
        by_id = {it["evidence_id"]: it for it in gathered["items"]}

        # 可读版本：verified=True, selected_default=True
        self.assertTrue(by_id["version:v_good"]["verified"])
        self.assertTrue(by_id["version:v_good"]["currently_readable"])
        self.assertTrue(by_id["version:v_good"]["selected_default"])

        # 纯云端冷数据：有摘要 + 历史核验，但当前不可读、不默认勾选、离线元数据可查
        cold_item = by_id["version:v_cold"]
        self.assertTrue(cold_item["has_digest"])
        self.assertTrue(cold_item["historical_verified"])
        self.assertFalse(cold_item["currently_readable"])
        self.assertFalse(cold_item["verified"])
        self.assertFalse(cold_item["selected_default"])
        self.assertIn("冷数据", cold_item["unreadable_reason"])

        # 双端均无法恢复：绝不得标通过或默认勾选
        dead_item = by_id["version:v_dead"]
        self.assertTrue(dead_item["has_digest"])
        self.assertFalse(dead_item["historical_verified"])
        self.assertFalse(dead_item["currently_readable"])
        self.assertFalse(dead_item["verified"])
        self.assertFalse(dead_item["selected_default"])
        self.assertTrue(dead_item["unreadable_reason"])

        # 复盘生成不信任前端伪造内容，且拒绝把双端缺失/冷数据当作事实
        forged_payload = [
            {
                "evidence_id": "forged:999",
                "ref_code": "E1",
                "full_text": "前端伪造的假事实",
                "verified": True,
            },
            {
                "evidence_id": "version:v_dead",
                "ref_code": "E2",
                "full_text": "前端篡改的假版本内容",
                "verified": True,
            },
            {
                "evidence_id": "event:Codex:e_ok",
                "ref_code": "E3",
                "full_text": "前端注入的假正文",
                "verified": True,
            },
        ]
        synth = smart_review.synthesize_review(
            self.db_path,
            "复盘 Titan",
            forged_payload,
            target_engine="local_only",
        )
        self.assertEqual(synth["evidence_count"], 1)
        self.assertEqual(synth["skipped_unverified_count"], 1)
        self.assertIn("完成检索模块优化", synth["answer_markdown"])
        self.assertNotIn("前端伪造", synth["answer_markdown"])
        self.assertNotIn("前端注入", synth["answer_markdown"])

    def test_32_wechat_grouped_as_chat_and_timezone_no_drift(self) -> None:
        tz_bj = timezone(timedelta(hours=8))
        _insert_event_with_file(
            self.db_path,
            self.ev_dir,
            source="wechat",
            event_id="wx_1",
            project="Titan",
            text="微信讨论：明天十点评审",
            filename="titan/wx1.json",
            timestamp="2026-12-30 10:15:00",  # 无时区北京时间
            plugin="wechat",
        )
        _insert_event_with_file(
            self.db_path,
            self.ev_dir,
            source="Codex",
            event_id="ai_1",
            project="Titan",
            text="Codex 代码修改记录",
            filename="titan/ai1.jsonl",
            timestamp="2026-12-30T02:20:00Z",  # UTC 02:20 = 北京 10:20
            plugin="codex",
        )
        _insert_event_with_file(
            self.db_path,
            self.ev_dir,
            source="documents",
            event_id="doc_1",
            project="Titan",
            text="普通文档设计说明",
            filename="titan/doc1.md",
            timestamp="2026-12-30T23:30:00-05:00",  # -05:00 跨日 -> 北京 2026-12-31 12:30
            plugin="documents",
        )

        res = workflow_timeline.build_workflow_sessions(
            self.db_path,
            days=0,
            source_tz=tz_bj,
            target_tz=tz_bj,
        )
        all_items = [it for s in res["sessions"] for it in s["items"]]
        by_eid = {it["event_id"]: it for it in all_items}

        # 1) 北京时间 10:15 绝不变 18:15
        self.assertEqual(by_eid["wechat:wx_1"]["display_time"], "2026-12-30 10:15")
        # 2) UTC 02:20 -> 北京 10:20
        self.assertEqual(by_eid["Codex:ai_1"]["display_time"], "2026-12-30 10:20")
        # 3) 跨日偏移 -05:00 23:30 -> 北京次日 12:30
        self.assertEqual(by_eid["documents:doc_1"]["display_time"], "2026-12-31 12:30")

        # 4) 微信单列为 chat，绝不计入 ai_chat；documents 单列为 document，绝不计入 ai_chat
        self.assertEqual(by_eid["wechat:wx_1"]["kind"], "chat")
        self.assertEqual(by_eid["documents:doc_1"]["kind"], "document")
        self.assertEqual(by_eid["Codex:ai_1"]["kind"], "ai_chat")

        total_chat = sum(s["counts"].get("chat", 0) for s in res["sessions"])
        total_ai = sum(s["counts"].get("ai_chat", 0) for s in res["sessions"])
        total_doc = sum(s["counts"].get("document", 0) for s in res["sessions"])
        self.assertEqual(total_chat, 1)
        self.assertEqual(total_ai, 1)
        self.assertEqual(total_doc, 1)

        # 5) 过滤 kind="chat" 只返回微信，不返回 Codex
        chat_only = workflow_timeline.build_workflow_sessions(
            self.db_path,
            days=0,
            kind_filter="chat",
            source_tz=tz_bj,
            target_tz=tz_bj,
        )
        chat_ids = [it["event_id"] for s in chat_only["sessions"] for it in s["items"]]
        self.assertEqual(chat_ids, ["wechat:wx_1"])


if __name__ == "__main__":
    unittest.main()
