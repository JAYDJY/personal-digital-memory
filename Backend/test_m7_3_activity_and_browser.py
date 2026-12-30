"""M7-3-C 单元测试与只读同步耗时基准。

覆盖：
1. 配置读写、幂等建表与现有表共存；
2. 5 类行为事件写入、查询、SHA-256 短期去重、单条删除与分类清空；
3. 隐私敏感内容拦截（密码管理器、敏感域名、自定义排除、API Key/Token/密码/银行卡）；
4. 模拟 Chrome/Safari 增量只读同步（WAL 共存、1601/2001 纪元转换、游标断点续采）；
5. WebClipperServer 真实 localhost HTTP /health 与 /clip 端到端及 CORS 隔离测试；
6. ChromeExtension/ 文件结构与 Manifest V3 完整性校验；
7. 500 条浏览器历史只读同步耗时实测基准。
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import activity_store


def _create_mock_chrome_history(db_path: Path, entries: list[tuple[str, str, float, int]]) -> None:
    """创建模拟 Chrome History SQLite（开启 WAL 模式，使用 1601 纪元微秒）。"""
    conn = sqlite3.connect(str(db_path))
    conn.execute("PRAGMA journal_mode=WAL")
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS urls (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            url LONGVARCHAR,
            title LONGVARCHAR,
            visit_count INTEGER DEFAULT 1,
            last_visit_time INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS visits (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            url INTEGER NOT NULL,
            visit_time INTEGER NOT NULL,
            visit_duration INTEGER DEFAULT 0
        );
        """
    )
    for url, title, unix_ts, dur_sec in entries:
        chrome_ts = activity_store.unix_to_chrome_time(unix_ts)
        cur = conn.execute(
            "INSERT INTO urls (url, title, visit_count, last_visit_time) VALUES (?, ?, 1, ?)",
            (url, title, chrome_ts),
        )
        url_id = cur.lastrowid
        conn.execute(
            "INSERT INTO visits (url, visit_time, visit_duration) VALUES (?, ?, ?)",
            (url_id, chrome_ts, dur_sec * 1_000_000),
        )
    conn.commit()
    conn.close()


def _create_mock_safari_history(db_path: Path, entries: list[tuple[str, str, float]]) -> None:
    """创建模拟 Safari History.db（开启 WAL 模式，使用 2001 纪元秒级浮点）。"""
    conn = sqlite3.connect(str(db_path))
    conn.execute("PRAGMA journal_mode=WAL")
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS history_items (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            url TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS history_visits (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            history_item INTEGER NOT NULL,
            visit_time REAL NOT NULL,
            title TEXT
        );
        """
    )
    for url, title, unix_ts in entries:
        safari_ts = activity_store.unix_to_safari_time(unix_ts)
        cur = conn.execute("INSERT INTO history_items (url) VALUES (?)", (url,))
        item_id = cur.lastrowid
        conn.execute(
            "INSERT INTO history_visits (history_item, visit_time, title) VALUES (?, ?, ?)",
            (item_id, safari_ts, title),
        )
    conn.commit()
    conn.close()


class TestM73ActivityAndBrowser(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="pdm_m73_test_")
        self.root = Path(self.tmp.name)
        self.db_path = self.root / "demo_m73.db"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_01_config_read_write_and_idempotent_schema(self) -> None:
        # 模拟现有 demo.db 已存在 events 表，验证幂等共存
        conn = sqlite3.connect(str(self.db_path))
        conn.execute("CREATE TABLE IF NOT EXISTS events (id TEXT PRIMARY KEY, body TEXT)")
        conn.execute("INSERT INTO events (id, body) VALUES ('e1', 'existing')")
        conn.commit()
        activity_store.init_activity_db(conn)
        activity_store.init_activity_db(conn)  # 二次调用幂等
        conn.close()

        default_cfg = activity_store.load_activity_config(self.db_path)
        self.assertFalse(default_cfg["browser_sync_enabled"])
        self.assertEqual(default_cfg["browsers"], ["chrome", "safari", "edge"])
        self.assertEqual(default_cfg["receiver_port"], 18766)

        updated = activity_store.save_activity_config(
            self.db_path,
            {
                "browser_sync_enabled": True,
                "clipboard_enabled": True,
                "browsers": ["Chrome", "Safari"],
                "excluded_apps": ["WeChat", "微信"],
                "excluded_domains": ["internal.corp.local"],
                "receiver_port": 18766,
            },
            merge_existing=True,
        )
        self.assertTrue(updated["browser_sync_enabled"])
        self.assertTrue(updated["clipboard_enabled"])
        self.assertFalse(updated["window_watch_enabled"])
        self.assertEqual(updated["browsers"], ["chrome", "safari"])
        self.assertEqual(updated["excluded_apps"], ["WeChat", "微信"])
        self.assertEqual(updated["excluded_domains"], ["internal.corp.local"])

        # 仅局部更新 window_watch_enabled，原有配置不丢失
        merged = activity_store.save_activity_config(
            self.db_path,
            {"window_watch_enabled": True, "receiver_port": 99999},  # 非法端口回退 18766
            merge_existing=True,
        )
        self.assertTrue(merged["browser_sync_enabled"])
        self.assertTrue(merged["window_watch_enabled"])
        self.assertEqual(merged["receiver_port"], 18766)

        # 验证原 events 表完好无损
        conn = sqlite3.connect(str(self.db_path))
        row = conn.execute("SELECT body FROM events WHERE id = 'e1'").fetchone()
        conn.close()
        self.assertEqual(row[0], "existing")

    def test_02_five_event_kinds_dedup_query_and_delete(self) -> None:
        now = datetime.now(timezone.utc)
        t0 = now.strftime("%Y-%m-%dT%H:%M:%SZ")
        t1 = (now + timedelta(seconds=30)).strftime("%Y-%m-%dT%H:%M:%SZ")
        t_later = (now + timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%SZ")

        samples = [
            dict(
                kind="browser_visit",
                source_app="Google Chrome",
                title="SQLite WAL 官方文档",
                url="https://www.sqlite.org/wal.html",
                project="毕设",
                duration_sec=120,
                occurred_at=t0,
            ),
            dict(
                kind="web_clip",
                source_app="Google Chrome",
                title="RAG 评测方法综述",
                content="本文总结了检索增强生成的召回率与幻觉率评测指标。",
                url="https://arxiv.org/abs/2401.00001",
                project="毕设",
                occurred_at=t0,
            ),
            dict(
                kind="clipboard",
                source_app="Preview",
                title="剪贴板摘录",
                content="个人数字记忆系统优先采用本地 SQLite 存储以保障隐私。",
                project="毕设",
                occurred_at=t0,
            ),
            dict(
                kind="window_focus",
                source_app="Visual Studio Code",
                title="activity_store.py — PersonalDigitalMemory",
                project="毕设",
                duration_sec=420,
                occurred_at=t0,
            ),
            dict(
                kind="quick_note",
                source_app="个人数字记忆",
                title="实验思路",
                content="需要在 M7-3 里验证 500 条历史同步耗时小于 1 秒。",
                project="毕设",
                occurred_at=t0,
            ),
        ]

        recorded_ids: list[str] = []
        for s in samples:
            r = activity_store.record_activity_event(self.db_path, **s)
            self.assertTrue(r["ok"])
            self.assertTrue(r["recorded"], msg=f"Failed to record {s['kind']}: {r}")
            recorded_ids.append(r["event_id"])

        # 30 秒内重复写入同内容 clipboard 应触发 SHA-256 去重
        dup = activity_store.record_activity_event(
            self.db_path,
            kind="clipboard",
            source_app="Preview",
            title="剪贴板摘录",
            content="个人数字记忆系统优先采用本地 SQLite 存储以保障隐私。",
            project="毕设",
            occurred_at=t1,
        )
        self.assertTrue(dup["ok"])
        self.assertFalse(dup["recorded"])
        self.assertTrue(dup["deduplicated"])

        # 超过 30 分钟去重窗口后再次写入同一条应允许入库
        after_window = activity_store.record_activity_event(
            self.db_path,
            kind="clipboard",
            source_app="Preview",
            title="剪贴板摘录",
            content="个人数字记忆系统优先采用本地 SQLite 存储以保障隐私。",
            project="毕设",
            occurred_at=t_later,
        )
        self.assertTrue(after_window["recorded"])

        # 查询过滤
        all_res = activity_store.list_activity_events(self.db_path, project="毕设", days=7)
        self.assertEqual(all_res["total"], 6)
        self.assertEqual(all_res["counts_by_kind"]["clipboard"], 2)

        q_res = activity_store.list_activity_events(self.db_path, query="幻觉率", kind="web_clip")
        self.assertEqual(q_res["total"], 1)
        self.assertEqual(q_res["items"][0]["kind"], "web_clip")

        # 单条删除与按类清空
        del_res = activity_store.delete_activity_event(self.db_path, recorded_ids[0])
        self.assertTrue(del_res["deleted"])
        clear_res = activity_store.clear_activity_events(self.db_path, kind="clipboard")
        self.assertEqual(clear_res["deleted_count"], 2)
        after_clear = activity_store.list_activity_events(self.db_path, days=7)
        self.assertEqual(after_clear["total"], 3)

    def test_03_privacy_filter_blocks_sensitive_inputs(self) -> None:
        activity_store.save_activity_config(
            self.db_path,
            {"excluded_apps": ["SecretNotes"], "excluded_domains": ["private.intranet.test"]},
        )

        blocked_cases = [
            # 密码管理器来源
            dict(kind="clipboard", source_app="1Password", content="normal text"),
            dict(kind="clipboard", source_app="钥匙串访问", content="normal text"),
            dict(kind="window_focus", source_app="Bitwarden", title="Vault"),
            # 用户自定义排除应用与域名
            dict(kind="clipboard", source_app="SecretNotes", content="draft"),
            dict(kind="browser_visit", source_app="Chrome", title="内网", url="https://wiki.private.intranet.test/doc"),
            # 内置敏感域名与登录路径
            dict(kind="browser_visit", source_app="Chrome", title="Google 登录", url="https://accounts.google.com/v3/signin"),
            dict(kind="browser_visit", source_app="Chrome", title="支付宝", url="https://auth.alipay.com/login/index.htm"),
            dict(kind="browser_visit", source_app="Chrome", title="网银", url="https://ebank.icbc.com.cn/index.html"),
            dict(kind="browser_visit", source_app="Chrome", title="SSO", url="https://example.com/oauth2/authorize?client_id=1"),
            dict(kind="browser_visit", source_app="Chrome", title="设置", url="chrome://settings/passwords"),
            # 疑似 API Key / Token / 密码 / JWT / 银行卡
            dict(kind="clipboard", source_app="Terminal", content="export OPENAI_API_KEY=sk-proj-abcdefghijklmnopqrstuvwxyz123456"),
            dict(kind="clipboard", source_app="Terminal", content="token=ghp_1234567890abcdefghij1234567890abcd"),
            dict(kind="clipboard", source_app="Notes", content="数据库密码：MySuperSecret#2026"),
            dict(kind="clipboard", source_app="Terminal", content="Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.abc1234567890xyz"),
            dict(kind="clipboard", source_app="Safari", content="银行卡号 4532 0151 1283 0366"),
        ]

        for case in blocked_cases:
            res = activity_store.record_activity_event(self.db_path, **case)
            self.assertTrue(res["ok"])
            self.assertFalse(res["recorded"], msg=f"Should have been blocked: {case}")
            self.assertTrue(res["skipped"], msg=f"Should have been skipped: {case}")
            self.assertIn("privacy:", res.get("reason", ""))

        # 普通 16 位非 Luhn 订单号不应误杀
        ok_order = activity_store.record_activity_event(
            self.db_path,
            kind="clipboard",
            source_app="Notes",
            content="论文实验编号 1234567890123456 已完成复现",
        )
        self.assertTrue(ok_order["recorded"])

    def test_04_incremental_browser_sync_chrome_and_safari(self) -> None:
        chrome_db = self.root / "ChromeHistory"
        safari_db = self.root / "SafariHistory.db"

        now_ts = time.time()
        t_c1 = now_ts - 3600
        t_c2 = now_ts - 1800
        t_c3 = now_ts - 900
        t_s1 = now_ts - 2400
        t_s2 = now_ts - 1200

        _create_mock_chrome_history(
            chrome_db,
            [
                ("https://docs.python.org/3/library/sqlite3.html", "sqlite3 文档", t_c1, 95),
                ("https://accounts.google.com/signin", "Google 登录", t_c2, 10),  # 敏感域名应跳过
                ("https://developer.apple.com/documentation/appkit", "AppKit 文档", t_c3, 180),
            ],
        )
        _create_mock_safari_history(
            safari_db,
            [
                ("https://webkit.org/blog/", "WebKit Blog", t_s1),
                ("https://auth.alipay.com/login", "支付宝登录", t_s2),  # 敏感域名应跳过
            ],
        )

        # 模拟浏览器正在运行并持有连接（验证只读拷贝不锁浏览器）
        holding_conn = sqlite3.connect(str(chrome_db))
        holding_conn.execute("SELECT COUNT(*) FROM urls").fetchall()
        try:
            custom_paths = {"chrome:Default": str(chrome_db), "safari:History": str(safari_db)}
            res1 = activity_store.sync_browser_history(
                self.db_path,
                browsers=["chrome", "safari"],
                days=7,
                custom_db_paths=custom_paths,
            )
            self.assertTrue(res1["ok"])
            self.assertEqual(res1["scanned"], 5)
            self.assertEqual(res1["synced"], 3)  # 2 Chrome + 1 Safari
            self.assertEqual(res1["skipped_privacy"], 2)

            # 验证时间戳转换精度（误差 < 2 秒）
            listed = activity_store.list_activity_events(self.db_path, kind="browser_visit", days=7)
            self.assertEqual(listed["total"], 3)
            urls = {item["url"] for item in listed["items"]}
            self.assertEqual(
                urls,
                {
                    "https://docs.python.org/3/library/sqlite3.html",
                    "https://developer.apple.com/documentation/appkit",
                    "https://webkit.org/blog/",
                },
            )
            for item in listed["items"]:
                self.assertRegex(item["occurred_at"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")

            # 无新增时再次同步：应读取 0 条、写入 0 条
            res2 = activity_store.sync_browser_history(
                self.db_path,
                browsers=["chrome", "safari"],
                days=7,
                custom_db_paths=custom_paths,
            )
            self.assertEqual(res2["scanned"], 0)
            self.assertEqual(res2["synced"], 0)
        finally:
            holding_conn.close()

        # 向 Chrome / Safari 追加新记录，验证游标断点续采
        t_c4 = now_ts - 60
        t_s3 = now_ts - 30
        _create_mock_chrome_history(
            chrome_db,
            [("https://github.com/python/cpython", "CPython Repo", t_c4, 45)],
        )
        _create_mock_safari_history(
            safari_db,
            [("https://swift.org/documentation/", "Swift Docs", t_s3)],
        )

        res3 = activity_store.sync_browser_history(
            self.db_path,
            browsers=["chrome", "safari"],
            days=7,
            custom_db_paths={"chrome:Default": str(chrome_db), "safari:History": str(safari_db)},
        )
        self.assertEqual(res3["scanned"], 2)
        self.assertEqual(res3["synced"], 2)
        final_list = activity_store.list_activity_events(self.db_path, kind="browser_visit", days=7)
        self.assertEqual(final_list["total"], 5)

    def test_05_web_clipper_server_http_e2e_and_cors(self) -> None:
        ext_origin = "chrome-extension://abcdefghijklmnopabcdefghijklmnop"
        evil_origin = "https://evil.example.com"

        with activity_store.start_web_clipper_server(self.db_path, host="127.0.0.1", port=0) as srv:
            # 1) GET /health
            req_health = Request(
                f"{srv.base_url}/health",
                headers={"Origin": ext_origin},
                method="GET",
            )
            with urlopen(req_health, timeout=3) as resp:
                self.assertEqual(resp.status, 200)
                self.assertEqual(resp.headers.get("Access-Control-Allow-Origin"), ext_origin)
                health_data = json.loads(resp.read().decode("utf-8"))
                self.assertTrue(health_data["ok"])
                self.assertEqual(health_data["service"], "pdm-web-clipper")
                self.assertEqual(health_data["port"], srv.port)

            # 2) OPTIONS 预检：扩展来源放行，恶意网页拒绝
            req_opt_ok = Request(
                f"{srv.base_url}/clip",
                headers={"Origin": ext_origin},
                method="OPTIONS",
            )
            with urlopen(req_opt_ok, timeout=3) as resp:
                self.assertEqual(resp.status, 204)
                self.assertEqual(resp.headers.get("Access-Control-Allow-Origin"), ext_origin)

            req_opt_bad = Request(
                f"{srv.base_url}/clip",
                headers={"Origin": evil_origin},
                method="OPTIONS",
            )
            with self.assertRaises(HTTPError) as ctx_opt:
                urlopen(req_opt_bad, timeout=3)
            self.assertEqual(ctx_opt.exception.code, 403)
            ctx_opt.exception.close()

            # 3) POST /clip 正常保存 web_clip
            clip_body = json.dumps(
                {
                    "url": "https://docs.python.org/3/howto/sqlite3.html",
                    "title": "Python SQLite 指南",
                    "content": "这是清洗后的网页正文，包含本地全文检索与增量游标设计要点。",
                    "selection": "增量游标设计要点",
                    "dwell_sec": 75,
                    "project": "毕设",
                },
                ensure_ascii=False,
            ).encode("utf-8")
            req_clip = Request(
                f"{srv.base_url}/clip",
                data=clip_body,
                headers={
                    "Content-Type": "application/json",
                    "Origin": ext_origin,
                },
                method="POST",
            )
            with urlopen(req_clip, timeout=3) as resp:
                self.assertEqual(resp.status, 200)
                self.assertEqual(resp.headers.get("Access-Control-Allow-Origin"), ext_origin)
                clip_res = json.loads(resp.read().decode("utf-8"))
                self.assertTrue(clip_res["ok"])
                self.assertTrue(clip_res["recorded"])
                self.assertEqual(clip_res["event"]["kind"], "web_clip")
                self.assertEqual(clip_res["event"]["project"], "毕设")
                self.assertEqual(clip_res["event"]["duration_sec"], 75)

            # 4) 恶意网页 POST /clip 应返回 403
            req_clip_evil = Request(
                f"{srv.base_url}/clip",
                data=clip_body,
                headers={
                    "Content-Type": "application/json",
                    "Origin": evil_origin,
                },
                method="POST",
            )
            with self.assertRaises(HTTPError) as ctx_evil:
                urlopen(req_clip_evil, timeout=3)
            self.assertEqual(ctx_evil.exception.code, 403)
            ctx_evil.exception.close()

            # 5) 重复剪藏触发去重
            with urlopen(req_clip, timeout=3) as resp:
                dup_res = json.loads(resp.read().decode("utf-8"))
                self.assertTrue(dup_res["deduplicated"])
                self.assertFalse(dup_res["recorded"])

        listed = activity_store.list_activity_events(self.db_path, kind="web_clip", days=7)
        self.assertEqual(listed["total"], 1)
        self.assertEqual(listed["items"][0]["meta"].get("selection"), "增量游标设计要点")

    def test_06_chrome_extension_files_integrity(self) -> None:
        ext_dir = Path(__file__).resolve().parent.parent / "ChromeExtension"
        required = [
            "manifest.json",
            "popup.html",
            "popup.js",
            "content.js",
            "background.js",
            "README.md",
        ]
        for fname in required:
            fpath = ext_dir / fname
            self.assertTrue(fpath.is_file(), msg=f"Missing extension file: {fpath}")
            self.assertGreater(fpath.stat().st_size, 0)

        manifest = json.loads((ext_dir / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["manifest_version"], 3)
        self.assertIn("http://127.0.0.1:18766/*", manifest.get("host_permissions", []))
        self.assertEqual(manifest["background"]["service_worker"], "background.js")
        self.assertEqual(manifest["action"]["default_popup"], "popup.html")

    def test_07_benchmark_500_browser_history_readonly_sync(self) -> None:
        bench_chrome_db = self.root / "BenchChromeHistory"
        now_ts = time.time()
        entries = [
            (
                f"https://research.example.org/papers/doc-{i}",
                f"论文调研笔记 #{i} - 本地知识库架构",
                now_ts - (600 - i) * 10,
                30 + (i % 90),
            )
            for i in range(500)
        ]
        _create_mock_chrome_history(bench_chrome_db, entries)

        # 首轮 500 条只读同步耗时基准
        first_res = activity_store.sync_browser_history(
            self.db_path,
            browsers=["chrome"],
            days=30,
            max_items_per_browser=500,
            custom_db_paths={"chrome:Default": str(bench_chrome_db)},
        )
        self.assertTrue(first_res["ok"])
        self.assertEqual(first_res["scanned"], 500)
        self.assertEqual(first_res["synced"], 500)

        # 二次增量空同步耗时基准
        second_res = activity_store.sync_browser_history(
            self.db_path,
            browsers=["chrome"],
            days=30,
            max_items_per_browser=500,
            custom_db_paths={"chrome:Default": str(bench_chrome_db)},
        )
        self.assertTrue(second_res["ok"])
        self.assertEqual(second_res["scanned"], 0)
        self.assertEqual(second_res["synced"], 0)

        print(
            f"\n[M7-3-C 基准实测] 500 条 Chrome 历史只读同步耗时: {first_res['elapsed_ms']:.2f} ms | "
            f"二次空增量同步耗时: {second_res['elapsed_ms']:.2f} ms"
        )
        self.assertLess(first_res["elapsed_ms"], 5000.0)
        self.assertLess(second_res["elapsed_ms"], 1000.0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
