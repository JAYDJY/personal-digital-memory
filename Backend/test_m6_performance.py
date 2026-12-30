"""M6-B 万级记录检索性能优化与正确性自动化回归测试。"""

from __future__ import annotations

from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import stat
import sys
import tempfile
import time
import unittest

BACKEND_DIR = Path(__file__).resolve().parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import bench_m6_performance as bench  # noqa: E402
import blind_eval_m3  # noqa: E402
import collector  # noqa: E402
import offline  # noqa: E402


class TestM6PerformanceAndCorrectness(unittest.TestCase):
    def setUp(self) -> None:
        os.environ["PDM_DISABLE_OLLAMA"] = "1"

    def test_10k_records_latency_target_and_evidence_security(self) -> None:
        """验证 10,000 条记录下常规检索 P50 < 50ms、P95 < 120ms，且冲突拒答与篡改拒答严格生效。"""
        with tempfile.TemporaryDirectory(prefix="pdm_test_m6_10k_") as tmp_str:
            root = Path(tmp_str)
            jsonl_path, db_path = bench._generate_synthetic_corpus(root, 10000)

            imp = collector.import_events(jsonl_path, db_path)
            self.assertEqual(imp["inserted"], 10000)

            self.assertTrue(offline.ensure_search_index_for_db(db_path))

            queries = bench._build_bench_queries()
            latencies_ms: list[float] = []
            for _ in range(2):
                for bq in queries:
                    t0 = time.perf_counter()
                    res = offline.query(db_path, bq.query, use_fts_index=True)
                    latencies_ms.append((time.perf_counter() - t0) * 1000.0)

                    self.assertEqual(
                        res["status"],
                        bq.expected_status,
                        f"查询 {bq.qid} ({bq.query}) 状态不符: {res}",
                    )
                    if bq.expected_status == "FOUND":
                        self.assertEqual(set(res["ids"]), set(bq.expected_ids))
                        self.assertTrue(res["evidence_valid"])
                        self.assertIsNotNone(res["quote"])
                    elif bq.expected_status == "ASK":
                        self.assertTrue(set(bq.expected_ids).issubset(set(res["ids"])))
                        self.assertIsNone(res["quote"])
                        self.assertIsNotNone(res["question"])
                    else:
                        self.assertFalse(res["evidence_valid"])
                        self.assertIsNone(res["quote"])

            stats = bench._summarize_latencies(latencies_ms)
            self.assertLess(
                stats["p50_ms"],
                50.0,
                f"10,000 条记录检索 P50 超过 50ms 红线: {stats}",
            )
            self.assertLess(
                stats["p95_ms"],
                120.0,
                f"10,000 条记录检索 P95 超过 120ms 红线: {stats}",
            )

            # 篡改原始 JSONL 文件首行后，即使 FTS5 索引命中，仍须因 SHA-256 校验失败严格拒答
            raw_text = jsonl_path.read_text(encoding="utf-8")
            tampered = raw_text.replace("零点漂移校准", "已被外部篡改的校准值", 1)
            jsonl_path.write_text(tampered, encoding="utf-8")

            tampered_res = offline.query(db_path, "深林气象站", use_fts_index=True)
            self.assertEqual(tampered_res["status"], "UNKNOWN")
            self.assertFalse(tampered_res["evidence_valid"])
            self.assertIsNone(tampered_res["quote"])

    def test_index_incremental_sync_insert_update_delete(self) -> None:
        """验证新增、修改、删除记录后 FTS5 索引自动增量同步，不返回脏命中或漏召。"""
        with tempfile.TemporaryDirectory(prefix="pdm_test_m6_sync_") as tmp_str:
            root = Path(tmp_str)
            jsonl_path = root / "events.jsonl"
            db_path = root / "sync.sqlite"

            rec1 = {
                "id": "s1",
                "source": "Codex",
                "project": "苍穹天文台",
                "text": "苍穹天文台 射电望远镜阵列完成首次联调。",
                "timestamp": "2026-08-01T10:00:00+08:00",
            }
            jsonl_path.write_text(json.dumps(rec1, ensure_ascii=False) + "\n", encoding="utf-8")
            collector.import_events(jsonl_path, db_path)

            # 首次查询建索引
            r1 = offline.query(db_path, "苍穹天文台")
            self.assertEqual(r1["status"], "FOUND")
            self.assertEqual(r1["ids"], ["Codex:s1"])

            # 追加新记录 -> 自动尾部增量同步
            rec2 = {
                "id": "s2",
                "source": "Codex",
                "project": "白鹭湿地公园",
                "text": "白鹭湿地公园 候鸟迁徙观测站启动红外计数。",
                "timestamp": "2026-08-02T10:00:00+08:00",
            }
            with open(jsonl_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec2, ensure_ascii=False) + "\n")
            collector.import_events(jsonl_path, db_path)

            r2 = offline.query(db_path, "白鹭湿地公园")
            self.assertEqual(r2["status"], "FOUND")
            self.assertEqual(r2["ids"], ["Codex:s2"])

            # 删除 rec1 -> 触发器清理 FTS5，不可再查到
            with closing(sqlite3.connect(db_path)) as conn, conn:
                conn.execute("DELETE FROM events WHERE source = 'Codex' AND id = 's1'")
                conn.commit()
            r1_deleted = offline.query(db_path, "苍穹天文台")
            self.assertEqual(r1_deleted["status"], "UNKNOWN")

            # 更新 rec2 的项目名 -> 触发器失效旧索引并在下次查询重建
            with closing(sqlite3.connect(db_path)) as conn, conn:
                conn.execute(
                    "UPDATE events SET project = '丹顶鹤保护区' WHERE source = 'Codex' AND id = 's2'"
                )
                conn.commit()
            r2_new = offline.query(db_path, "丹顶鹤保护区")
            self.assertEqual(r2_new["status"], "FOUND")
            self.assertEqual(r2_new["ids"], ["Codex:s2"])

    def test_readonly_database_graceful_fallback(self) -> None:
        """验证未建索引的只读数据库自动优雅回退全表路径，不崩溃且结果正确。"""
        with tempfile.TemporaryDirectory(prefix="pdm_test_m6_ro_") as tmp_str:
            root = Path(tmp_str)
            jsonl_path = root / "ro.jsonl"
            db_path = root / "ro.sqlite"

            rec = {
                "id": "ro1",
                "source": "Codex",
                "project": "珊瑚礁实验室",
                "text": "珊瑚礁实验室 水温盐度自动记录仪运行正常。",
                "timestamp": "2026-08-03T10:00:00+08:00",
            }
            jsonl_path.write_text(json.dumps(rec, ensure_ascii=False) + "\n", encoding="utf-8")
            collector.import_events(jsonl_path, db_path)

            # 将数据库文件设为只读，阻止写入 FTS5 表
            os.chmod(db_path, stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH)
            try:
                res = offline.query(db_path, "珊瑚礁实验室", use_fts_index=True)
                self.assertEqual(res["status"], "FOUND")
                self.assertEqual(res["ids"], ["Codex:ro1"])
                self.assertTrue(res["evidence_valid"])
            finally:
                os.chmod(db_path, stat.S_IRUSR | stat.S_IWUSR)

    def test_optimized_and_baseline_equivalence_on_1000_records(self) -> None:
        """验证 1,000 条记录下 FTS5 预筛选与全表 fetchall() 在 24 类查询上结果 100% 等价。"""
        result = bench.run_scale_benchmark(1000, opt_rounds=1, baseline_rounds=1)
        self.assertTrue(
            result["equivalence_ok"],
            f"FTS5 优化与全表基线结果存在偏差: {result['equivalence_mismatches']}",
        )

    def test_m3_blind_eval_no_regression(self) -> None:
        """验证 45 题 M3 独立盲测有效覆盖率不降级，且错误直答率严格保持 0.00%。"""
        report = blind_eval_m3.run_blind_evaluation()
        metrics = report["metrics"]
        self.assertGreaterEqual(metrics["effective_coverage_rate"], 0.8214)
        self.assertGreaterEqual(metrics["conflict_clarification_rate"], 0.8333)
        self.assertEqual(metrics["tamper_rejection_rate"], 1.0)
        self.assertEqual(metrics["wrong_direct_answer_rate"], 0.0)


if __name__ == "__main__":
    unittest.main()
