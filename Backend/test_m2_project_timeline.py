"""M2 项目归属识别、时间线排序检索与 M1 兼容回归测试（纯虚构样本）。"""

from __future__ import annotations

from contextlib import closing
from datetime import timedelta, timezone
import json
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import collector  # noqa: E402
import offline  # noqa: E402
import project_timeline as pt  # noqa: E402
import smart_search  # noqa: E402

BRIDGE_SCRIPT = BACKEND_DIR / "bridge.py"
TZ_PLUS_8 = timezone(timedelta(hours=8))


def _write_jsonl_and_import(directory: Path, filename: str, records: list[dict], db_path: Path) -> Path:
    jsonl_path = directory / filename
    with jsonl_path.open("w", encoding="utf-8", newline="\n") as f:
        for rec in records:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    collector.import_events(jsonl_path, db_path)
    return jsonl_path


class TestProjectAttributionAndNormalization(unittest.TestCase):
    def test_cross_source_path_and_bilingual_alias_unification(self) -> None:
        """验证不同路径写法与中英文别名归一到同一逻辑项目。"""
        rows = [
            {
                "id": "Codex:101",
                "source": "Codex",
                "cwd": "/Users/mock/code/personal-digital-memory/Backend",
                "name": "完成 SQLite 游标断点续传",
                "timestamp": "2026-05-01T02:00:00Z",
            },
            {
                "id": "Antigravity:201",
                "source": "Antigravity",
                "cwd": "/Users/mock/workspaces/PersonalDigitalMemory-main/Sources",
                "name": "修复菜单栏弹窗焦点切换",
                "timestamp": "2026-05-01T11:30:00+08:00",
            },
            {
                "id": "Codex:102",
                "source": "Codex",
                "title": "【个人数字记忆】M2 检索设计",
                "name": "讨论时间线排序规则",
                "timestamp": "2026-05-02T01:00:00Z",
            },
            {
                "id": "Antigravity:202",
                "source": "Antigravity",
                "cwd": "/Users/mock/projects/brotato-v2/src",
                "name": "整理无尽模式装备路线",
                "timestamp": "2026-05-01T09:00:00+08:00",
            },
            {
                "id": "Codex:103",
                "source": "Codex",
                "name": "土豆兄弟 角色天赋记录",
                "timestamp": "2026-05-01T12:00:00+08:00",
            },
            {
                "id": "Codex:104",
                "source": "Codex",
                "cwd": "/Users/mock/repos/lunar-ledger/app",
                "name": "初始化离线账本架构",
                "timestamp": "2026-05-01T08:00:00+08:00",
            },
            {
                "id": "Antigravity:204",
                "source": "Antigravity",
                "title": "项目：LunarLedger 需求评审",
                "name": "确认导出格式",
                "timestamp": "2026-05-01T15:00:00+08:00",
            },
            {
                "id": "Codex:999",
                "source": "Codex",
                "name": "一条没有项目线索的随手备忘",
                "timestamp": "2026-05-01T07:00:00+08:00",
            },
        ]

        # 1. 逻辑项目归一
        p_pdm_1 = pt.extract_project_info(rows[0])
        p_pdm_2 = pt.extract_project_info(rows[1])
        p_pdm_3 = pt.extract_project_info(rows[2])
        self.assertEqual(p_pdm_1.project_key, "personal_digital_memory")
        self.assertEqual(p_pdm_2.project_key, "personal_digital_memory")
        self.assertEqual(p_pdm_3.project_key, "personal_digital_memory")
        self.assertEqual(p_pdm_1.project, "个人数字记忆")

        # 2. 土豆兄弟 / brotato-v2 归一
        self.assertEqual(pt.extract_project_info(rows[3]).project_key, "brotato")
        self.assertEqual(pt.extract_project_info(rows[4]).project_key, "brotato")

        # 3. 通用非预设项目 lunar-ledger 与 LunarLedger 归一（不靠硬编码）
        self.assertEqual(pt.extract_project_info(rows[5]).project_key, "lunar_ledger")
        self.assertEqual(pt.extract_project_info(rows[6]).project_key, "lunar_ledger")

        # 4. 无项目线索返回 None，不瞎猜
        self.assertIsNone(pt.extract_project_info(rows[7]).project_key)
        self.assertIsNone(pt.extract_project_info(rows[7]).project)

        # 5. 跨来源项目聚合视图
        projects = pt.aggregate_projects(rows, order="desc", target_tz=TZ_PLUS_8)
        by_key = {item["project_key"]: item for item in projects}
        self.assertEqual(set(by_key.keys()), {"personal_digital_memory", "brotato", "lunar_ledger"})

        pdm_agg = by_key["personal_digital_memory"]
        self.assertEqual(pdm_agg["project"], "个人数字记忆")
        self.assertEqual(pdm_agg["record_count"], 3)
        self.assertEqual(pdm_agg["sources"], ["Codex", "Antigravity"])
        self.assertEqual(pdm_agg["ids"], ["Codex:102", "Antigravity:201", "Codex:101"])
        self.assertEqual(pdm_agg["earliest_timestamp"], "2026-05-01T10:00:00+08:00")
        self.assertEqual(pdm_agg["latest_timestamp"], "2026-05-02T09:00:00+08:00")

        # 聚合与时间线绝不泄露正文
        serialized = json.dumps(projects, ensure_ascii=False)
        for secret_body in ("完成 SQLite 游标断点续传", "修复菜单栏弹窗焦点切换", "初始化离线账本架构"):
            self.assertNotIn(secret_body, serialized)


class TestTimestampAndTimeline(unittest.TestCase):
    def test_timestamp_normalization_various_formats(self) -> None:
        """验证 ISO8601 UTC/带偏移/无时区/Unix 秒与毫秒统一转本地可排序时间。"""
        ts_utc = pt.normalize_timestamp("2026-05-01T00:30:00Z", target_tz=TZ_PLUS_8)
        ts_offset = pt.normalize_timestamp("2026-05-01T09:30:00+09:00", target_tz=TZ_PLUS_8)
        ts_compact = pt.normalize_timestamp("2026-05-01 08:30:00+0800", target_tz=TZ_PLUS_8)
        ts_naive = pt.normalize_timestamp("2026-05-01 08:30:00", target_tz=TZ_PLUS_8)
        ts_sec = pt.normalize_timestamp(1777595400, target_tz=TZ_PLUS_8)
        ts_ms = pt.normalize_timestamp(1777595400000, target_tz=TZ_PLUS_8)

        assert ts_utc is not None and ts_offset is not None and ts_compact is not None
        assert ts_naive is not None and ts_sec is not None and ts_ms is not None

        self.assertEqual(ts_utc.iso_local, "2026-05-01T08:30:00+08:00")
        self.assertEqual(ts_offset.iso_local, "2026-05-01T08:30:00+08:00")
        self.assertEqual(ts_compact.iso_local, "2026-05-01T08:30:00+08:00")
        self.assertEqual(ts_naive.iso_local, "2026-05-01T08:30:00+08:00")
        self.assertEqual(ts_sec.epoch_ms, ts_utc.epoch_ms)
        self.assertEqual(ts_ms.epoch_ms, ts_utc.epoch_ms)

        self.assertIsNone(pt.normalize_timestamp("not-a-date", target_tz=TZ_PLUS_8))
        self.assertIsNone(pt.normalize_timestamp(None, target_tz=TZ_PLUS_8))

    def test_timeline_desc_and_asc_ordering_with_missing_timestamp(self) -> None:
        """验证时间线倒序/正序排列及无时间戳记录稳定置后。"""
        rows = [
            {"id": "Codex:1", "source": "Codex", "project": "个人数字记忆", "timestamp": "2026-05-01T02:00:00Z"},
            {"id": "Codex:2", "source": "Codex", "project": "个人数字记忆"},
            {"id": "Antigravity:1", "source": "Antigravity", "project": "PersonalDigitalMemory", "timestamp": "2026-05-01T15:00:00+08:00"},
            {"id": "Codex:3", "source": "Codex", "project": "pdm", "timestamp": "2026-05-01T12:00:00+08:00"},
        ]

        tl_desc = pt.build_timeline(rows, project="个人数字记忆", order="desc", target_tz=TZ_PLUS_8)
        self.assertEqual([x["id"] for x in tl_desc], ["Antigravity:1", "Codex:3", "Codex:1", "Codex:2"])
        # 字符串字典序与时间倒序严格一致（不含 None）
        iso_desc = [x["timestamp"] for x in tl_desc if x["timestamp"] is not None]
        self.assertEqual(iso_desc, sorted(iso_desc, reverse=True))

        tl_asc = pt.build_timeline(rows, project="个人数字记忆", order="asc", target_tz=TZ_PLUS_8)
        self.assertEqual([x["id"] for x in tl_asc], ["Codex:1", "Codex:3", "Antigravity:1", "Codex:2"])
        iso_asc = [x["timestamp"] for x in tl_asc if x["timestamp"] is not None]
        self.assertEqual(iso_asc, sorted(iso_asc))


class TestTimeIntentAndConflictSafety(unittest.TestCase):
    def setUp(self) -> None:
        self.rows = [
            {
                "id": "Codex:1",
                "source": "Codex",
                "cwd": "/Users/mock/code/personal-digital-memory/Backend",
                "name": "机密正文A：实现增量导入游标",
                "timestamp": "2026-05-01T01:00:00Z",  # 09:00+08
            },
            {
                "id": "Codex:2",
                "source": "Codex",
                "cwd": "/Users/mock/code/personal-digital-memory/Backend",
                "name": "机密正文B：补充时间线倒序排序",
                "timestamp": "2026-05-02T01:00:00Z",  # 09:00+08 next day
            },
            {
                "id": "Antigravity:1",
                "source": "Antigravity",
                "cwd": "/Users/mock/workspaces/PersonalDigitalMemory/Sources",
                "name": "机密正文C：调整菜单栏图标与搜索窗",
                "timestamp": "2026-05-03T01:00:00Z",  # 09:00+08 latest overall
            },
        ]

    def test_cross_source_time_query_must_ask_without_leaking_body(self) -> None:
        """同项目多来源冲突下，带时间意图的查询必须 ASK，绝不自动替用户选来源或泄露正文。"""
        res = smart_search.resolve("最近关于个人数字记忆做了什么", self.rows, target_tz=TZ_PLUS_8)
        self.assertEqual(res["status"], "ASK")
        self.assertEqual(res["ids"], ["Antigravity:1", "Codex:2", "Codex:1"])
        self.assertIsNone(res["quote"])
        self.assertEqual(res["project"], "个人数字记忆")
        self.assertEqual(res["timestamp"], "2026-05-03T09:00:00+08:00")
        self.assertEqual(len(res["timeline"]), 3)
        for secret in ("机密正文A", "机密正文B", "机密正文C"):
            self.assertNotIn(secret, str(res["question"]))
            self.assertNotIn(secret, json.dumps(res["timeline"], ensure_ascii=False))

    def test_single_source_latest_and_earliest_intent_resolves_precisely(self) -> None:
        """指定单一来源 + 最新/最早意图时，若极值时间唯一则精准命中目标记录。"""
        res_latest = smart_search.resolve("最近在 Codex 关于个人数字记忆做了什么", self.rows, target_tz=TZ_PLUS_8)
        self.assertEqual(res_latest["status"], "FOUND")
        self.assertEqual(res_latest["ids"], ["Codex:2"])
        self.assertEqual(res_latest["project"], "个人数字记忆")
        self.assertEqual(res_latest["timestamp"], "2026-05-02T09:00:00+08:00")
        # timeline 保留该来源该项目的倒序历史
        self.assertEqual([x["id"] for x in res_latest["timeline"]], ["Codex:2", "Codex:1"])

        res_earliest = smart_search.resolve("Codex 最早关于个人数字记忆做了什么", self.rows, target_tz=TZ_PLUS_8)
        self.assertEqual(res_earliest["status"], "FOUND")
        self.assertEqual(res_earliest["ids"], ["Codex:1"])
        self.assertEqual(res_earliest["timestamp"], "2026-05-01T09:00:00+08:00")

    def test_single_source_tied_or_missing_timestamp_must_ask(self) -> None:
        """同一来源若最新时间戳并列或缺少时间戳，绝不瞎猜，必须返回 ASK。"""
        tied_rows = [
            {"id": "Codex:1", "source": "Codex", "project": "星辰笔记", "name": "草稿1", "timestamp": "2026-05-02T10:00:00+08:00"},
            {"id": "Codex:2", "source": "Codex", "project": "星辰笔记", "name": "草稿2", "timestamp": "2026-05-02T10:00:00+08:00"},
        ]
        res_tied = smart_search.resolve("Codex 最近关于星辰笔记做了什么", tied_rows, target_tz=TZ_PLUS_8)
        self.assertEqual(res_tied["status"], "ASK")
        self.assertEqual(res_tied["ids"], ["Codex:1", "Codex:2"])

        no_ts_rows = [
            {"id": "Codex:1", "source": "Codex", "project": "星辰笔记", "name": "草稿1"},
            {"id": "Codex:2", "source": "Codex", "project": "星辰笔记", "name": "草稿2"},
        ]
        res_no_ts = smart_search.resolve("Codex 上次星辰笔记", no_ts_rows, target_tz=TZ_PLUS_8)
        self.assertEqual(res_no_ts["status"], "ASK")

    def test_timeline_query_returns_ordered_timeline_without_collapsing(self) -> None:
        """纯时间线查询返回排序后的 timeline，多条时不擅自挑单条当 FOUND。"""
        res = smart_search.resolve("按正序看 Codex 个人数字记忆的时间线", self.rows, target_tz=TZ_PLUS_8)
        self.assertEqual(res["status"], "ASK")
        self.assertEqual(res["ids"], ["Codex:1", "Codex:2"])
        self.assertEqual([x["id"] for x in res["timeline"]], ["Codex:1", "Codex:2"])

    def test_camel_case_and_hyphen_path_cross_source_recall_must_ask(self) -> None:
        """回归缺陷 1：驼峰/全小写/连字符/下划线非预设项目名跨路径完整召回并触发跨来源 ASK。"""
        rows = [
            {
                "id": "Codex:104",
                "source": "Codex",
                "cwd": "/Users/mock/repos/lunar-ledger/app",
                "name": "初始化离线账本架构",
                "timestamp": "2026-05-01T08:00:00+08:00",
            },
            {
                "id": "Antigravity:204",
                "source": "Antigravity",
                "title": "项目：LunarLedger 需求评审",
                "name": "确认导出格式",
                "timestamp": "2026-05-01T15:00:00+08:00",
            },
        ]

        for q in (
            "最近关于 LunarLedger 做了什么",
            "最近关于 lunarledger 做了什么",
            "最近关于 lunar-ledger 做了什么",
            "最近关于 lunar_ledger 做了什么",
        ):
            res = smart_search.resolve(q, rows, target_tz=TZ_PLUS_8)
            self.assertEqual(res["status"], "ASK", f"查询 {q!r} 应触发跨来源 ASK")
            self.assertEqual(res["ids"], ["Antigravity:204", "Codex:104"], f"查询 {q!r} 不得漏召回")
            self.assertIsNone(res["quote"])
            self.assertNotIn("初始化离线账本架构", str(res["question"]))
            self.assertNotIn("确认导出格式", str(res["question"]))

        # build_timeline / project 参数筛选同样兼容紧凑全小写
        tl = pt.build_timeline(rows, project="lunarledger", order="desc", target_tz=TZ_PLUS_8)
        self.assertEqual([x["id"] for x in tl], ["Antigravity:204", "Codex:104"])

    def test_explicit_order_opposite_to_time_intent_still_picks_correct_extremum(self) -> None:
        """回归缺陷 2：显式 order 与 latest/earliest 相反时仍严格按 max/min epoch_ms 取极值。"""
        rows = [
            {
                "id": "Codex:1",
                "source": "Codex",
                "project": "星辰",
                "name": "旧记录",
                "timestamp": "2026-05-01T08:00:00+08:00",
            },
            {
                "id": "Codex:2",
                "source": "Codex",
                "project": "星辰",
                "name": "新记录",
                "timestamp": "2026-05-02T08:00:00+08:00",
            },
            {
                "id": "Codex:3",
                "source": "Codex",
                "project": "星辰",
                "name": "无时间记录",
            },
        ]

        res_latest_asc = smart_search.resolve("Codex 最近关于星辰做了什么", rows, order="asc", target_tz=TZ_PLUS_8)
        self.assertEqual(res_latest_asc["status"], "FOUND")
        self.assertEqual(res_latest_asc["ids"], ["Codex:2"])
        self.assertEqual(res_latest_asc["timestamp"], "2026-05-02T08:00:00+08:00")
        # timeline 保持调用方请求的 asc 展示顺序（无时间置后）
        self.assertEqual([x["id"] for x in res_latest_asc["timeline"]], ["Codex:1", "Codex:2", "Codex:3"])

        res_earliest_desc = smart_search.resolve("Codex 最早关于星辰做了什么", rows, order="desc", target_tz=TZ_PLUS_8)
        self.assertEqual(res_earliest_desc["status"], "FOUND")
        self.assertEqual(res_earliest_desc["ids"], ["Codex:1"])
        self.assertEqual(res_earliest_desc["timestamp"], "2026-05-01T08:00:00+08:00")
        # timeline 保持调用方请求的 desc 展示顺序（无时间置后）
        self.assertEqual([x["id"] for x in res_earliest_desc["timeline"]], ["Codex:2", "Codex:1", "Codex:3"])

        # 反向 order 下若极值并列仍须 ASK
        tied_rows = [
            {"id": "Codex:1", "source": "Codex", "project": "星辰", "name": "最早1", "timestamp": "2026-05-01T08:00:00+08:00"},
            {"id": "Codex:2", "source": "Codex", "project": "星辰", "name": "最早2", "timestamp": "2026-05-01T08:00:00+08:00"},
            {"id": "Codex:3", "source": "Codex", "project": "星辰", "name": "最新", "timestamp": "2026-05-02T08:00:00+08:00"},
        ]
        res_earliest_tied = smart_search.resolve("Codex 最早关于星辰做了什么", tied_rows, order="desc", target_tz=TZ_PLUS_8)
        self.assertEqual(res_earliest_tied["status"], "ASK")


class TestOfflineAndBridgeEndToEndM2(unittest.TestCase):
    def test_sqlite_import_query_evidence_and_bridge_views(self) -> None:
        """端到端验证 JSONL 导入 -> 项目/时间线检索 -> 原文篡改拒引 -> bridge CLI 扩展视图。"""
        with tempfile.TemporaryDirectory() as tmp_dir:
            base = Path(tmp_dir)
            db_path = base / "m2_mock.db"
            records = [
                {
                    "source": "Codex",
                    "id": "10",
                    "cwd": "/Users/mock/code/personal-digital-memory/Backend",
                    "timestamp": "2026-05-01T02:00:00Z",
                    "text": "完成 M2 游标导入原型",
                },
                {
                    "source": "Codex",
                    "id": "11",
                    "cwd": "/Users/mock/code/personal-digital-memory/Backend",
                    "timestamp": "2026-05-02T03:00:00Z",
                    "text": "补充项目归属与时间线检索",
                },
                {
                    "source": "Antigravity",
                    "id": "20",
                    "cwd": "/Users/mock/workspaces/PersonalDigitalMemory/Sources",
                    "timestamp": "2026-05-03T04:00:00Z",
                    "text": "接入时间线侧边栏展示",
                },
                {
                    "source": "Codex",
                    "id": "1",
                    "text": "Brotato",
                },
                {
                    "source": "Antigravity",
                    "id": "1",
                    "text": "Brotato",
                },
            ]
            jsonl_path = _write_jsonl_and_import(base, "m2_events.jsonl", records, db_path)

            # 1. 多来源查“最近关于个人数字记忆做了什么” -> ASK，不泄正文，带 timeline
            res_ask = offline.query(db_path, "最近关于个人数字记忆做了什么", target_tz=TZ_PLUS_8)
            self.assertEqual(res_ask["status"], "ASK")
            self.assertEqual(res_ask["ids"], ["Antigravity:20", "Codex:11", "Codex:10"])
            self.assertTrue(res_ask["evidence_valid"])
            self.assertIsNone(res_ask["quote"])
            self.assertEqual(res_ask["project"], "个人数字记忆")
            self.assertNotIn("补充项目归属", str(res_ask["question"]))

            # 2. 指定 Codex 查最新 -> FOUND + 真实校验原文 + project + timestamp + timeline
            res_codex_latest = offline.query(db_path, "Codex 最近关于个人数字记忆做了什么", target_tz=TZ_PLUS_8)
            self.assertEqual(res_codex_latest["status"], "FOUND")
            self.assertEqual(res_codex_latest["ids"], ["Codex:11"])
            self.assertTrue(res_codex_latest["evidence_valid"])
            self.assertEqual(res_codex_latest["quote"], "补充项目归属与时间线检索")
            self.assertEqual(res_codex_latest["project"], "个人数字记忆")
            self.assertEqual(res_codex_latest["timestamp"], "2026-05-02T11:00:00+08:00")
            self.assertEqual([x["id"] for x in res_codex_latest["timeline"]], ["Codex:11", "Codex:10"])

            # 3. bridge.py CLI 验证 --view projects 与 --view timeline 与 --project
            proc_proj = subprocess.run(
                [sys.executable, str(BRIDGE_SCRIPT), "--db", str(db_path), "--view", "projects"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=True,
            )
            proj_payload = json.loads(proc_proj.stdout.strip())
            proj_keys = {p["project_key"] for p in proj_payload["projects"]}
            self.assertIn("personal_digital_memory", proj_keys)
            self.assertIn("brotato", proj_keys)

            proc_tl = subprocess.run(
                [
                    sys.executable,
                    str(BRIDGE_SCRIPT),
                    "--db",
                    str(db_path),
                    "--view",
                    "timeline",
                    "--project",
                    "PersonalDigitalMemory",
                    "--order",
                    "asc",
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=True,
            )
            tl_payload = json.loads(proc_tl.stdout.strip())
            self.assertEqual([x["id"] for x in tl_payload["timeline"]], ["Codex:10", "Codex:11", "Antigravity:20"])

            # 4. 原文篡改后，即使时间意图精准命中 Codex:11，也必须拒绝引用
            original = jsonl_path.read_text(encoding="utf-8")
            tampered = original.replace("补充项目归属与时间线检索", "篡改项目归属与时间线检索")
            jsonl_path.write_text(tampered, encoding="utf-8")

            res_tampered = offline.query(db_path, "Codex 最近关于个人数字记忆做了什么", target_tz=TZ_PLUS_8)
            self.assertEqual(res_tampered["status"], "UNKNOWN")
            self.assertFalse(res_tampered["evidence_valid"])
            self.assertIsNone(res_tampered["quote"])
            self.assertEqual(res_tampered["timeline"], [])

    def test_legacy_m1_schema_without_metadata_columns_remains_compatible(self) -> None:
        """验证未迁移的旧版 M1 SQLite 表（仅含 source,id,text+证据列）仍可正常检索与校验。"""
        with tempfile.TemporaryDirectory() as tmp_dir:
            base = Path(tmp_dir)
            db_path = base / "legacy_m1.db"
            jsonl_path = base / "legacy.jsonl"
            line1 = '{"source": "Codex", "id": "1", "text": "Brotato"}\n'
            line2 = '{"source": "Antigravity", "id": "1", "text": "Brotato"}\n'
            line3 = '{"source": "Codex", "id": "2", "text": "Slay the Spire"}\n'
            jsonl_path.write_text(line1 + line2 + line3, encoding="utf-8")

            raw_bytes = jsonl_path.read_bytes()
            b1 = len(line1.encode("utf-8"))
            b2 = b1 + len(line2.encode("utf-8"))
            b3 = b2 + len(line3.encode("utf-8"))

            with closing(sqlite3.connect(db_path)) as conn, conn:
                conn.execute(
                    """
                    CREATE TABLE events (
                        source TEXT NOT NULL,
                        id TEXT NOT NULL,
                        text TEXT NOT NULL,
                        source_file TEXT,
                        byte_start INTEGER,
                        byte_end INTEGER,
                        raw_sha256 TEXT,
                        PRIMARY KEY (source, id)
                    )
                    """
                )
                conn.execute(
                    "INSERT INTO events VALUES (?, ?, ?, ?, ?, ?, ?)",
                    ("Codex", "1", "Brotato", str(jsonl_path), 0, b1, collector._compute_sha256(raw_bytes[0:b1])),
                )
                conn.execute(
                    "INSERT INTO events VALUES (?, ?, ?, ?, ?, ?, ?)",
                    ("Antigravity", "1", "Brotato", str(jsonl_path), b1, b2, collector._compute_sha256(raw_bytes[b1:b2])),
                )
                conn.execute(
                    "INSERT INTO events VALUES (?, ?, ?, ?, ?, ?, ?)",
                    ("Codex", "2", "Slay the Spire", str(jsonl_path), b2, b3, collector._compute_sha256(raw_bytes[b2:b3])),
                )

            # M1 自然中文口语 + 多来源追问 + 选 Codex 见原文 + 未知拒答
            ask = offline.query(db_path, "帮我找一下土豆兄弟")
            self.assertEqual(ask["status"], "ASK")
            self.assertEqual(ask["ids"], ["Codex:1", "Antigravity:1"])
            self.assertIsNone(ask["quote"])
            self.assertEqual(ask["project"], "土豆兄弟")

            found = offline.query(db_path, "土豆兄弟", selected_id="Codex:1")
            self.assertEqual(found["status"], "FOUND")
            self.assertEqual(found["quote"], "Brotato")
            self.assertTrue(found["evidence_valid"])
            self.assertEqual(found["project"], "土豆兄弟")

            sts = offline.query(db_path, "查一下杀戮尖塔的记录")
            self.assertEqual(sts["status"], "FOUND")
            self.assertEqual(sts["ids"], ["Codex:2"])
            self.assertEqual(sts["quote"], "Slay the Spire")

            unk = offline.query(db_path, "请问有没有黑神话悟空")
            self.assertEqual(unk["status"], "UNKNOWN")
            self.assertFalse(unk["evidence_valid"])
            self.assertIsNone(unk["quote"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
