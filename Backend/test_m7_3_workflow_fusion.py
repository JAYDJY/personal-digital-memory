"""M7-3-B 工作流时间线串联 + 行为检索 + 智能复盘融合单元测试与性能实测。

运行方式（严禁留 __pycache__）：
    PYTHONDONTWRITEBYTECODE=1 python3 -B Backend/test_m7_3_workflow_fusion.py
"""

from __future__ import annotations

from contextlib import closing
from datetime import datetime, timedelta, timezone
import hashlib
from pathlib import Path
import sqlite3
import sys
import tempfile
import time
import unittest

BACKEND_DIR = Path(__file__).resolve().parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import workflow_timeline as wt


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _create_contract_tables(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS activity_events (
            event_id TEXT PRIMARY KEY,
            kind TEXT NOT NULL,
            source_app TEXT NOT NULL DEFAULT '',
            title TEXT NOT NULL DEFAULT '',
            content TEXT NOT NULL DEFAULT '',
            url TEXT,
            project TEXT NOT NULL DEFAULT '未分类',
            duration_sec INTEGER NOT NULL DEFAULT 0,
            content_sha256 TEXT NOT NULL DEFAULT '',
            occurred_at TEXT NOT NULL,
            created_at TEXT NOT NULL,
            meta_json TEXT NOT NULL DEFAULT '{}'
        );
        CREATE INDEX IF NOT EXISTS idx_activity_occurred ON activity_events(occurred_at DESC);
        CREATE INDEX IF NOT EXISTS idx_activity_kind_time ON activity_events(kind, occurred_at DESC);
        CREATE INDEX IF NOT EXISTS idx_activity_dedup ON activity_events(kind, content_sha256);

        CREATE TABLE IF NOT EXISTS file_versions (
            version_id TEXT PRIMARY KEY,
            file_path TEXT NOT NULL,
            file_name TEXT NOT NULL,
            version_num INTEGER NOT NULL,
            sha256 TEXT NOT NULL,
            size_bytes INTEGER NOT NULL,
            mtime_ns INTEGER NOT NULL,
            inode INTEGER,
            captured_at TEXT NOT NULL,
            backend TEXT NOT NULL,
            snapshot_id TEXT NOT NULL,
            repo_path TEXT NOT NULL,
            staged_rel_path TEXT,
            trigger_type TEXT NOT NULL DEFAULT 'scan',
            note TEXT,
            gap_detected INTEGER NOT NULL DEFAULT 0,
            gap_reason TEXT,
            parent_version_id TEXT
        );

        CREATE TABLE IF NOT EXISTS events (
            source TEXT NOT NULL,
            id TEXT NOT NULL,
            text TEXT NOT NULL,
            source_file TEXT,
            byte_start INTEGER,
            byte_end INTEGER,
            raw_sha256 TEXT,
            line_start INTEGER,
            line_end INTEGER,
            record_fingerprint TEXT,
            project TEXT,
            timestamp TEXT,
            session_id TEXT,
            role TEXT,
            plugin TEXT,
            title TEXT,
            cwd TEXT,
            PRIMARY KEY (source, id)
        );
        """
    )


class TestM73WorkflowFusion(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self._tmpdir.name)
        self.db_path = self.tmp_path / "m7_3_test.db"
        self.now = datetime.now(timezone.utc).replace(microsecond=0)
        self._seed_mixed_db()

    def tearDown(self) -> None:
        self._tmpdir.cleanup()

    def _seed_mixed_db(self) -> None:
        with closing(sqlite3.connect(self.db_path)) as conn:
            _create_contract_tables(conn)

            # 会话 1（较早，3 小时前，主题：土豆兄弟）
            t1 = self.now - timedelta(hours=3)
            act_rows = [
                (
                    "act-b1",
                    "browser_visit",
                    "Chrome",
                    "Brotato 波次刷怪机制 Wiki",
                    "查阅 Brotato 第 20 波 Boss 弹幕躲避策略",
                    "https://brotato.wiki.gg/wiki/Waves",
                    "土豆兄弟",
                    120,
                    _sha("act-b1"),
                    _iso(t1),
                    _iso(t1),
                    "{}",
                ),
                (
                    "act-c1",
                    "clipboard",
                    "VS Code",
                    "剪贴板片段",
                    "python3 -B run_bot.py --seed 42 --waves 20",
                    None,
                    "土豆兄弟",
                    0,
                    _sha("act-c1"),
                    _iso(t1 + timedelta(minutes=8)),
                    _iso(t1 + timedelta(minutes=8)),
                    "{}",
                ),
                (
                    "act-w1",
                    "window_focus",
                    "Xcode",
                    "BrotatoAgent — main.swift",
                    "调试避弹向量权重",
                    None,
                    "土豆兄弟",
                    480,
                    _sha("act-w1"),
                    _iso(t1 + timedelta(minutes=16)),
                    _iso(t1 + timedelta(minutes=16)),
                    "{}",
                ),
            ]

            # 会话 2（较近，40 分钟前，与会话 1 间隔 > 30 分钟，主题：毕设）
            t2 = self.now - timedelta(minutes=45)
            act_rows.extend(
                [
                    (
                        "act-g1",
                        "browser_visit",
                        "Chrome",
                        "SQLite FTS5 全文检索文档",
                        "官方 SQLite FTS5 索引语法与中文分词讨论",
                        "https://www.sqlite.org/fts5.html",
                        "毕设",
                        150,
                        _sha("act-g1"),
                        _iso(t2),
                        _iso(t2),
                        "{}",
                    ),
                    (
                        "act-g2",
                        "browser_visit",
                        "Safari",
                        "GitHub - PersonalDigitalMemory 设计参考",
                        "查看个人数字记忆架构与隐私隔离模式",
                        "https://github.com/example/pdm-architecture",
                        "毕设",
                        90,
                        _sha("act-g2"),
                        _iso(t2 + timedelta(minutes=5)),
                        _iso(t2 + timedelta(minutes=5)),
                        "{}",
                    ),
                    (
                        "act-g3",
                        "browser_visit",
                        "Chrome",
                        "ArXiv RAG 防幻觉综述",
                        "Evidence-first grounded summarization benchmarks",
                        "https://arxiv.org/abs/2401.12345",
                        "毕设",
                        210,
                        _sha("act-g3"),
                        _iso(t2 + timedelta(minutes=9)),
                        _iso(t2 + timedelta(minutes=9)),
                        "{}",
                    ),
                    (
                        "act-clip1",
                        "web_clip",
                        "Chrome",
                        "SQLite WAL 并发读写最佳实践",
                        "开启 WAL 模式并配合只读拷贝可避免锁住浏览器 History 数据库，实测查询延迟低于 10ms。",
                        "https://www.sqlite.org/wal.html",
                        "毕设",
                        60,
                        _sha("act-clip1"),
                        _iso(t2 + timedelta(minutes=12)),
                        _iso(t2 + timedelta(minutes=12)),
                        "{}",
                    ),
                    (
                        "act-note1",
                        "quick_note",
                        "个人数字记忆",
                        "M7-3 工作流切分方案拍板",
                        "决定按 30 分钟空闲间隔切分工作流会话，并把快速手记排在复盘证据最高优先级。",
                        None,
                        "毕设",
                        0,
                        _sha("act-note1"),
                        _iso(t2 + timedelta(minutes=20)),
                        _iso(t2 + timedelta(minutes=20)),
                        "{}",
                    ),
                    (
                        "act-win2",
                        "window_focus",
                        "Cursor",
                        "workflow_timeline.py",
                        "编写过程记忆聚类模块",
                        None,
                        "毕设",
                        600,
                        _sha("act-win2"),
                        _iso(t2 + timedelta(minutes=24)),
                        _iso(t2 + timedelta(minutes=24)),
                        "{}",
                    ),
                    # 超出 7 天的历史记录（15 天前）
                    (
                        "act-old1",
                        "quick_note",
                        "个人数字记忆",
                        "半个月前开题备忘",
                        "确定论文题目为个人数字记忆系统设计与实现",
                        None,
                        "毕设",
                        0,
                        _sha("act-old1"),
                        _iso(self.now - timedelta(days=15)),
                        _iso(self.now - timedelta(days=15)),
                        "{}",
                    ),
                ]
            )

            conn.executemany(
                """
                INSERT INTO activity_events (
                    event_id, kind, source_app, title, content, url, project,
                    duration_sec, content_sha256, occurred_at, created_at, meta_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                act_rows,
            )

            # 文档版本演变（落入会话 2）
            ver_rows = [
                (
                    "ver-1",
                    "/Users/tester/Desktop/毕设/论文草稿.md",
                    "论文草稿.md",
                    1,
                    _sha("v1"),
                    4096,
                    1,
                    1,
                    _iso(t2 + timedelta(minutes=15)),
                    "restic",
                    "snap-1",
                    "/tmp/repo",
                    "论文草稿.md",
                    "watch",
                    "补充第四章过程记忆架构图",
                    0,
                    None,
                    None,
                ),
                (
                    "ver-2",
                    "/Users/tester/Desktop/毕设/论文草稿.md",
                    "论文草稿.md",
                    2,
                    _sha("v2"),
                    4680,
                    2,
                    1,
                    _iso(t2 + timedelta(minutes=26)),
                    "restic",
                    "snap-2",
                    "/tmp/repo",
                    "论文草稿.md",
                    "watch",
                    "新增工作流聚类实验数据表",
                    0,
                    None,
                    "ver-1",
                ),
            ]
            conn.executemany(
                """
                INSERT INTO file_versions (
                    version_id, file_path, file_name, version_num, sha256, size_bytes,
                    mtime_ns, inode, captured_at, backend, snapshot_id, repo_path,
                    staged_rel_path, trigger_type, note, gap_detected, gap_reason, parent_version_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                ver_rows,
            )

            # AI 对话（分别落入会话 1 和会话 2）
            event_rows = [
                (
                    "Codex",
                    "ev-101",
                    "帮我分析 Brotato 第 20 波的躲避参数配置",
                    None,
                    None,
                    None,
                    _sha("ev-101"),
                    None,
                    None,
                    "fp-101",
                    "土豆兄弟",
                    _iso(t1 + timedelta(minutes=12)),
                    "sess-1",
                    "user",
                    "codex",
                    "Brotato 避弹策略讨论",
                    "/Users/tester/土豆兄弟",
                ),
                (
                    "Antigravity",
                    "ev-201",
                    "如何设计无第三方依赖的 SQLite 工作流时间线聚合算法",
                    None,
                    None,
                    None,
                    _sha("ev-201"),
                    None,
                    None,
                    "fp-201",
                    "毕设",
                    _iso(t2 + timedelta(minutes=18)),
                    "sess-2",
                    "assistant",
                    "antigravity",
                    "工作流聚类算法设计",
                    "/Users/tester/毕设",
                ),
            ]
            conn.executemany(
                """
                INSERT INTO events (
                    source, id, text, source_file, byte_start, byte_end, raw_sha256,
                    line_start, line_end, record_fingerprint, project, timestamp,
                    session_id, role, plugin, title, cwd
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                event_rows,
            )
            conn.commit()

    def test_cross_source_clustering_and_30min_split(self) -> None:
        res = wt.build_workflow_sessions(self.db_path, days=7, gap_minutes=30)
        self.assertTrue(res["ok"])
        # 近 7 天应切分为 2 个工作流会话（15 天前的 old1 不在 7 天窗口内）
        self.assertEqual(res["total_sessions"], 2)
        self.assertEqual(len(res["sessions"]), 2)

        latest = res["sessions"][0]
        earlier = res["sessions"][1]

        # 最新会话应为「毕设」，包含 3 网页 + 1 正文 + 2 文档 + 1 手记 + 1 AI 对话 + 1 窗口 = 9 条
        self.assertEqual(latest["primary_project"], "毕设")
        self.assertEqual(latest["counts"]["browser_visit"], 3)
        self.assertEqual(latest["counts"]["web_clip"], 1)
        self.assertEqual(latest["counts"]["file_version"], 2)
        self.assertEqual(latest["counts"]["quick_note"], 1)
        self.assertEqual(latest["counts"]["ai_chat"], 1)
        self.assertEqual(latest["counts"]["window_focus"], 1)
        self.assertEqual(len(latest["items"]), 9)
        self.assertIn("毕设", latest["headline"])
        self.assertIn("浏览 3 网页", latest["headline"])
        self.assertIn("保存 1 正文", latest["headline"])
        self.assertIn("修改 2 文档", latest["headline"])
        self.assertIn("1 条手记", latest["headline"])

        # 会话内事件严格按时间升序排列
        times = [it["occurred_at"] for it in latest["items"]]
        self.assertEqual(times, sorted(times))

        # 较早会话应为「土豆兄弟」
        self.assertEqual(earlier["primary_project"], "土豆兄弟")
        self.assertEqual(earlier["counts"]["browser_visit"], 1)
        self.assertEqual(earlier["counts"]["clipboard"], 1)
        self.assertEqual(earlier["counts"]["ai_chat"], 1)
        self.assertEqual(earlier["counts"]["window_focus"], 1)

        # 项目过滤与类型过滤
        only_proj = wt.build_workflow_sessions(self.db_path, days=30, project="土豆兄弟")
        self.assertEqual(only_proj["total_sessions"], 1)
        self.assertEqual(only_proj["sessions"][0]["primary_project"], "土豆兄弟")

        only_docs = wt.build_workflow_sessions(self.db_path, days=7, kind_filter=["file_version", "quick_note"])
        self.assertEqual(only_docs["total_sessions"], 1)
        self.assertEqual(only_docs["sessions"][0]["item_count"], 3)

        # 自定义更小切分间隔（例如 5 分钟）应拆出更多会话
        fine = wt.build_workflow_sessions(self.db_path, days=7, gap_minutes=5)
        self.assertGreater(fine["total_sessions"], 2)

    def test_search_activity_events_ranking_domain_and_fuzzy(self) -> None:
        # 1) 中文多词检索：命中标题/正文/项目，按相关性降序
        hits = wt.search_activity_events(self.db_path, "毕设 工作流 切分")
        self.assertGreaterEqual(len(hits), 1)
        top = hits[0]
        self.assertEqual(top["source_type"], "activity")
        self.assertEqual(top["kind"], "quick_note")
        self.assertEqual(top["event_id"], "act-note1")
        for req_key in ("source_type", "kind", "title", "snippet", "url", "occurred_at", "score"):
            self.assertIn(req_key, top)
        scores = [h["score"] for h in hits]
        self.assertEqual(scores, sorted(scores, reverse=True))

        # 2) URL / 域名匹配
        domain_hits = wt.search_activity_events(self.db_path, "sqlite.org")
        self.assertEqual(len(domain_hits), 2)
        self.assertTrue(all("sqlite.org" in (h["url"] or "") for h in domain_hits))

        # 3) 英文轻度拼写错字容错（benchmark -> benchmrk）
        typo_hits = wt.search_activity_events(self.db_path, "benchmrks")
        self.assertGreaterEqual(len(typo_hits), 1)
        self.assertEqual(typo_hits[0]["event_id"], "act-g3")

        # 4) 中文轻度错字容错（工作流切分 -> 工作流切份）
        cjk_fuzzy = wt.search_activity_events(self.db_path, "工作流切份")
        self.assertGreaterEqual(len(cjk_fuzzy), 1)
        self.assertEqual(cjk_fuzzy[0]["event_id"], "act-note1")

        # 5) 项目 + 类型过滤
        filtered = wt.search_activity_events(self.db_path, "Brotato", project="土豆兄弟", kind="browser_visit")
        self.assertEqual(len(filtered), 1)
        self.assertEqual(filtered[0]["event_id"], "act-b1")

    def test_gather_activity_review_evidence_priority_and_traceability(self) -> None:
        ev = wt.gather_activity_review_evidence(self.db_path, query="整理本周进展", days=7, limit=20)
        self.assertGreaterEqual(len(ev), 5)

        # 严格校验优先级顺序：quick_note(5) > web_clip(4) > clipboard(3) > browser_visit(2) > window_focus(1)
        ranks = [wt.ACTIVITY_REVIEW_PRIORITY[item["kind"]] for item in ev]
        self.assertEqual(ranks, sorted(ranks, reverse=True))
        self.assertEqual(ev[0]["kind"], "quick_note")
        self.assertEqual(ev[1]["kind"], "web_clip")
        self.assertEqual(ev[2]["kind"], "clipboard")

        # 核验字段完整性与真实溯源标注
        for item in ev:
            self.assertTrue(item["verified"])
            self.assertTrue(item["source"])
            self.assertTrue(item["timestamp"])
            self.assertTrue(item["display_time"])
            self.assertTrue(item["evidence_id"].startswith("activity:"))
            self.assertIn("来源：", item["full_text"])
            self.assertIn("时间：", item["full_text"])

        # 按关键词精准过滤
        wal_ev = wt.gather_activity_review_evidence(self.db_path, query="WAL 并发读写", days=30, project="毕设")
        self.assertEqual(len(wal_ev), 1)
        self.assertEqual(wal_ev[0]["event_id"], "act-clip1")

    def test_graceful_degradation_missing_db_and_missing_tables(self) -> None:
        # 1) 不存在的数据库文件：返回空且不创建文件
        missing_db = self.tmp_path / "does_not_exist.db"
        res_missing = wt.build_workflow_sessions(missing_db)
        self.assertTrue(res_missing["ok"])
        self.assertEqual(res_missing["sessions"], [])
        self.assertEqual(wt.search_activity_events(missing_db, "毕设"), [])
        self.assertEqual(wt.gather_activity_review_evidence(missing_db, query="复盘"), [])
        self.assertFalse(missing_db.exists())

        # 2) 空数据库（无任何表）
        empty_db = self.tmp_path / "empty_tables.db"
        with closing(sqlite3.connect(empty_db)) as conn:
            conn.execute("CREATE TABLE unrelated (id INTEGER PRIMARY KEY)")
            conn.commit()
        res_empty = wt.build_workflow_sessions(empty_db)
        self.assertTrue(res_empty["ok"])
        self.assertEqual(res_empty["sessions"], [])
        self.assertEqual(wt.search_activity_events(empty_db, "毕设"), [])
        self.assertEqual(wt.gather_activity_review_evidence(empty_db), [])

        # 3) 仅存在 events 表（缺少 activity_events 和 file_versions）
        partial_db = self.tmp_path / "only_events.db"
        with closing(sqlite3.connect(partial_db)) as conn:
            conn.execute(
                """
                CREATE TABLE events (
                    source TEXT NOT NULL,
                    id TEXT NOT NULL,
                    text TEXT NOT NULL,
                    project TEXT,
                    timestamp TEXT,
                    PRIMARY KEY (source, id)
                )
                """
            )
            conn.execute(
                "INSERT INTO events VALUES (?, ?, ?, ?, ?)",
                ("Codex", "e1", "仅 events 表降级测试", "毕设", _iso(self.now - timedelta(minutes=10))),
            )
            conn.commit()
        res_partial = wt.build_workflow_sessions(partial_db, days=7)
        self.assertTrue(res_partial["ok"])
        self.assertEqual(res_partial["total_sessions"], 1)
        self.assertEqual(res_partial["sessions"][0]["counts"]["ai_chat"], 1)
        self.assertEqual(wt.search_activity_events(partial_db, "降级"), [])
        self.assertEqual(wt.gather_activity_review_evidence(partial_db), [])

    def test_benchmark_1000_mixed_events_clustering_and_search(self) -> None:
        bench_db = self.tmp_path / "bench_1000.db"
        base_time = self.now - timedelta(days=5)
        projects = ["毕设", "土豆兄弟", "个人数字记忆", "算法复习", "工作流引擎"]
        act_kinds = ["browser_visit", "web_clip", "clipboard", "window_focus", "quick_note"]

        with closing(sqlite3.connect(bench_db)) as conn:
            _create_contract_tables(conn)
            act_batch = []
            ver_batch = []
            ev_batch = []

            # 共写入 1,000 条混合事件（700 activity_events + 150 file_versions + 150 events）
            # 每 25 条事件跨越一个 45 分钟的空闲间隔，形成约 40 个自然工作流会话
            cursor_dt = base_time
            for i in range(1000):
                if i > 0 and i % 25 == 0:
                    cursor_dt += timedelta(minutes=45)
                else:
                    cursor_dt += timedelta(minutes=1, seconds=(i % 40))

                proj = projects[i % len(projects)]
                ts_str = _iso(cursor_dt)

                if i < 700:
                    kind = act_kinds[i % len(act_kinds)]
                    url = f"https://docs.python.org/3/library/sqlite3.html#case-{i}" if kind in ("browser_visit", "web_clip") else None
                    act_batch.append(
                        (
                            f"b-act-{i}",
                            kind,
                            "Chrome" if url else "VS Code",
                            f"{proj} 第 {i} 项过程记录 SQLite 聚类",
                            f"这是第 {i} 条{proj}混合行为内容，包含关键词工作流时间线、evidence-first 与 sqlite3 性能实测。",
                            url,
                            proj,
                            (i % 180) + 10,
                            _sha(f"b-act-{i}"),
                            ts_str,
                            ts_str,
                            "{}",
                        )
                    )
                elif i < 850:
                    ver_batch.append(
                        (
                            f"b-ver-{i}",
                            f"/Users/tester/{proj}/report_{i % 10}.md",
                            f"report_{i % 10}.md",
                            (i % 15) + 1,
                            _sha(f"b-ver-{i}"),
                            2048 + i,
                            i,
                            1,
                            ts_str,
                            "restic",
                            f"snap-{i}",
                            "/tmp/repo",
                            f"report_{i % 10}.md",
                            "watch",
                            f"迭代修订 #{i}",
                            0,
                            None,
                            None,
                        )
                    )
                else:
                    ev_batch.append(
                        (
                            "Antigravity" if i % 2 == 0 else "Codex",
                            f"b-ev-{i}",
                            f"关于 {proj} 的第 {i} 轮工作流与检索融合架构讨论",
                            None,
                            None,
                            None,
                            _sha(f"b-ev-{i}"),
                            None,
                            None,
                            f"fp-{i}",
                            proj,
                            ts_str,
                            f"s-{i // 10}",
                            "assistant",
                            "antigravity",
                            f"{proj} 对话 #{i}",
                            f"/Users/tester/{proj}",
                        )
                    )

            conn.executemany(
                """
                INSERT INTO activity_events (
                    event_id, kind, source_app, title, content, url, project,
                    duration_sec, content_sha256, occurred_at, created_at, meta_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                act_batch,
            )
            conn.executemany(
                """
                INSERT INTO file_versions (
                    version_id, file_path, file_name, version_num, sha256, size_bytes,
                    mtime_ns, inode, captured_at, backend, snapshot_id, repo_path,
                    staged_rel_path, trigger_type, note, gap_detected, gap_reason, parent_version_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                ver_batch,
            )
            conn.executemany(
                """
                INSERT INTO events (
                    source, id, text, source_file, byte_start, byte_end, raw_sha256,
                    line_start, line_end, record_fingerprint, project, timestamp,
                    session_id, role, plugin, title, cwd
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                ev_batch,
            )
            conn.commit()

        # 实测 1,000 条混合事件聚类耗时
        t0 = time.perf_counter()
        sess_res = wt.build_workflow_sessions(bench_db, days=30, gap_minutes=30, limit=100)
        cluster_ms = (time.perf_counter() - t0) * 1000.0

        # 实测中文多词检索耗时
        t1 = time.perf_counter()
        search_zh = wt.search_activity_events(bench_db, "毕设 工作流时间线 聚类", limit=30)
        search_zh_ms = (time.perf_counter() - t1) * 1000.0

        # 实测域名 + 模糊检索耗时
        t2 = time.perf_counter()
        search_dom = wt.search_activity_events(bench_db, "docs.python.org sqlite3", limit=30)
        search_dom_ms = (time.perf_counter() - t2) * 1000.0

        # 实测复盘证据抽取耗时
        t3 = time.perf_counter()
        review_ev = wt.gather_activity_review_evidence(bench_db, query="复盘毕设进展", days=30, limit=30)
        review_ms = (time.perf_counter() - t3) * 1000.0

        print(
            f"\n[M7-3-B 1,000条混合事件性能实测] "
            f"聚类={cluster_ms:.2f}ms (会话数={sess_res['total_sessions']}, 覆盖事件={sess_res['total_items']}), "
            f"中文多词检索={search_zh_ms:.2f}ms (命中={len(search_zh)}), "
            f"域名检索={search_dom_ms:.2f}ms (命中={len(search_dom)}), "
            f"复盘证据抽取={review_ms:.2f}ms (输出={len(review_ev)})"
        )

        self.assertTrue(sess_res["ok"])
        self.assertEqual(sess_res["total_items"], 1000)
        self.assertGreaterEqual(sess_res["total_sessions"], 35)
        self.assertEqual(len(search_zh), 30)
        self.assertEqual(len(search_dom), 30)
        self.assertEqual(len(review_ev), 30)
        self.assertLess(cluster_ms, 500.0)
        self.assertLess(search_zh_ms, 500.0)
        self.assertLess(search_dom_ms, 500.0)
        self.assertLess(review_ms, 500.0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
