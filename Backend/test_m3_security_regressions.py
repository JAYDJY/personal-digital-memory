"""M3.1 安全、预算、项目隔离、MCP 授权边界与版本防错引对抗回归测试。

覆盖 Codex 审计提出的全部 P0-1~P0-4 与 P1-5~P1-7 反例，使用本机临时假 HTTP 服务抓包计数，
确保所有外发拦截请求数严格为 0，所有隔离与计费逻辑可复现、不可回退。
"""

from __future__ import annotations

from contextlib import closing
import hashlib
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest

import bridge
import collector
import mcp_server
import model_budget
import offline


class _CaptureCloudServer:
    """本机临时假云端 API 服务：记录所有收到的请求头与载荷，并按需返回模拟回包。"""

    def __init__(self, *, total_tokens: int = 200, reply_json: dict | None = None) -> None:
        self.requests: list[dict] = []
        self.total_tokens = total_tokens
        self.reply_json = reply_json or {"matched": False, "keyword": ""}
        parent = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("Content-Length", "0") or "0")
                raw = self.rfile.read(length).decode("utf-8", errors="replace")
                try:
                    parsed = json.loads(raw)
                except json.JSONDecodeError:
                    parsed = {"raw": raw}
                parent.requests.append(
                    {
                        "path": self.path,
                        "auth": self.headers.get("Authorization", ""),
                        "body": parsed,
                        "raw": raw,
                    }
                )
                resp_obj = {
                    "choices": [
                        {
                            "message": {
                                "content": json.dumps(parent.reply_json, ensure_ascii=False)
                            }
                        }
                    ],
                    "usage": {"total_tokens": parent.total_tokens},
                }
                encoded = json.dumps(resp_obj, ensure_ascii=False).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(encoded)))
                self.end_headers()
                self.wfile.write(encoded)

            def log_message(self, format: str, *args) -> None:  # noqa: A002
                return

        self._httpd = HTTPServer(("127.0.0.1", 0), Handler)
        self.port = self._httpd.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}/v1"
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)

    def __enter__(self) -> "_CaptureCloudServer":
        self._thread.start()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()
        self._thread.join(timeout=2.0)


def _insert_verified_event(
    db_path: Path,
    evidence_dir: Path,
    *,
    source: str,
    raw_id: str,
    project: str,
    text: str,
    filename: str,
    timestamp: str = "2026-12-29T10:00:00+08:00",
) -> Path:
    file_path = evidence_dir / filename
    file_path.parent.mkdir(parents=True, exist_ok=True)
    raw_bytes = text.encode("utf-8")
    file_path.write_bytes(raw_bytes)
    sha = hashlib.sha256(raw_bytes).hexdigest()

    with closing(sqlite3.connect(db_path)) as conn, conn:
        collector._init_db(conn)
        conn.execute(
            """
            INSERT INTO events (
                source, id, timestamp, title, text,
                source_file, byte_start, byte_end, raw_sha256,
                project, plugin
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                source,
                raw_id,
                timestamp,
                filename,
                text,
                str(file_path),
                0,
                len(raw_bytes),
                sha,
                project,
                "plain",
            ),
        )
        conn.commit()
    return file_path


class TestM3SecurityRegressions(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="pdm_m3_sec_")
        self.root = Path(self._tmp.name)
        self.db_path = self.root / "sec.db"
        self.ev_dir = self.root / "evidence"
        self.ev_dir.mkdir(parents=True, exist_ok=True)
        self._orig_env = dict(os.environ)
        os.environ["PDM_DISABLE_OLLAMA"] = "1"
        os.environ["PDM_ALLOW_LOOPBACK_CLOUD_TEST"] = "1"
        for k in list(os.environ.keys()):
            if k.startswith("PDM_CLOUD_API_KEY"):
                os.environ.pop(k, None)

    def tearDown(self) -> None:
        os.environ.clear()
        os.environ.update(self._orig_env)
        self._tmp.cleanup()

    def test_p0_1_offline_and_zero_budget_force_ai_sends_zero_cloud_requests(self) -> None:
        _insert_verified_event(
            self.db_path,
            self.ev_dir,
            source="Codex",
            raw_id="pine_1",
            project="Aurora",
            text="松塔报价方案一：单价七元",
            filename="aurora/pine1.md",
        )
        _insert_verified_event(
            self.db_path,
            self.ev_dir,
            source="Antigravity",
            raw_id="pine_2",
            project="Aurora",
            text="松塔报价方案二：单价九元",
            filename="aurora/pine2.md",
        )

        with _CaptureCloudServer(reply_json={"picks": [1]}) as srv:
            # 1) offline + 零预算 + 开启云开关 + 假密钥 -> force_ai 必须 0 请求
            bridge.run_action(
                self.db_path,
                "save_model_config",
                payload={
                    "mode": "offline",
                    "cloud": {
                        "enabled": True,
                        "provider": "deepseek",
                        "model": "deepseek-chat",
                        "base_url": srv.base_url,
                        "api_key_configured": True,
                    },
                    "budget": {
                        "per_call_limit_cny": 0.0,
                        "daily_limit_cny": 0.0,
                        "monthly_limit_cny": 0.0,
                    },
                },
            )
            os.environ["PDM_CLOUD_API_KEY_DEEPSEEK"] = "sk-fake-deepseek-key"
            res_offline = bridge.run_action(
                self.db_path,
                "search",
                payload={"query": "松塔报价", "force_ai": True},
            )
            self.assertEqual(len(srv.requests), 0)
            self.assertTrue(res_offline["budget_guard"]["intercepted"])
            self.assertEqual(res_offline["budget_guard"]["reason"], "offline_mode_locked")

            # 2) auto + 零预算 + force_ai -> 也必须 0 请求
            bridge.run_action(
                self.db_path,
                "save_model_config",
                payload={
                    "mode": "auto",
                    "cloud": {
                        "enabled": True,
                        "provider": "deepseek",
                        "model": "deepseek-chat",
                        "base_url": srv.base_url,
                        "api_key_configured": True,
                    },
                    "budget": {
                        "per_call_limit_cny": 0.0,
                        "daily_limit_cny": 0.0,
                        "monthly_limit_cny": 0.0,
                    },
                },
            )
            res_zero = bridge.run_action(
                self.db_path,
                "search",
                payload={"query": "松塔报价", "force_ai": True},
            )
            self.assertEqual(len(srv.requests), 0)
            self.assertTrue(res_zero["budget_guard"]["intercepted"])

    def test_p0_2_project_scoped_cloud_search_never_leaks_other_projects(self) -> None:
        _insert_verified_event(
            self.db_path,
            self.ev_dir,
            source="Codex",
            raw_id="a1",
            project="Aurora",
            text="Aurora 内部备忘：松塔单价七元",
            filename="aurora/a1.md",
        )
        _insert_verified_event(
            self.db_path,
            self.ev_dir,
            source="Codex",
            raw_id="o1",
            project="Other",
            text="Other 绝密内容：冬青水库私人密码",
            filename="other/o1.md",
        )

        with _CaptureCloudServer(reply_json={"matched": False, "keyword": ""}) as srv:
            bridge.run_action(
                self.db_path,
                "save_model_config",
                payload={
                    "mode": "auto",
                    "cloud": {
                        "enabled": True,
                        "provider": "deepseek",
                        "model": "deepseek-chat",
                        "base_url": srv.base_url,
                        "api_key_configured": True,
                    },
                    "budget": {
                        "per_call_limit_cny": 0.50,
                        "daily_limit_cny": 5.00,
                        "monthly_limit_cny": 50.00,
                    },
                },
            )
            os.environ["PDM_CLOUD_API_KEY_DEEPSEEK"] = "sk-fake-deepseek-key"
            bridge.run_action(
                self.db_path,
                "search",
                payload={"query": "zzqaxp999", "project": "Aurora"},
            )
            self.assertEqual(len(srv.requests), 1)
            sent_raw = srv.requests[0]["raw"]
            self.assertIn("Aurora", sent_raw)
            self.assertNotIn("冬青", sent_raw)
            self.assertNotIn("Other", sent_raw)

    def test_p0_3_provider_key_isolation_never_sends_deepseek_key_to_custom(self) -> None:
        _insert_verified_event(
            self.db_path,
            self.ev_dir,
            source="Codex",
            raw_id="a1",
            project="Aurora",
            text="Aurora 文档内容",
            filename="aurora/a1.md",
        )

        with _CaptureCloudServer(reply_json={"matched": False, "keyword": ""}) as srv:
            bridge.run_action(
                self.db_path,
                "save_model_config",
                payload={
                    "mode": "auto",
                    "cloud": {
                        "enabled": True,
                        "provider": "custom",
                        "model": "custom-model",
                        "base_url": srv.base_url,
                        "api_key_configured": True,
                    },
                    "budget": {
                        "per_call_limit_cny": 0.50,
                        "daily_limit_cny": 5.00,
                        "monthly_limit_cny": 50.00,
                    },
                },
            )
            # 仅配置了 deepseek 会话密钥，切到 custom 后绝不能把 deepseek key 发往 custom 地址
            os.environ["PDM_CLOUD_API_KEY_DEEPSEEK"] = "sk-deepseek-only-secret"
            bridge.run_action(
                self.db_path,
                "search",
                payload={"query": "zzqaxp999"},
            )
            self.assertEqual(len(srv.requests), 0)

    def test_p0_4_mcp_authorization_never_merges_redfox_and_red_hyphen_fox(self) -> None:
        _insert_verified_event(
            self.db_path,
            self.ev_dir,
            source="Codex",
            raw_id="rf_1",
            project="RedFox",
            text="RedFox 公开纪要：苹果报价三元",
            filename="redfox/rf1.md",
        )
        _insert_verified_event(
            self.db_path,
            self.ev_dir,
            source="Codex",
            raw_id="rhf_1",
            project="Red-Fox",
            text="Red-Fox 独立团队机密：芒果底价十二元",
            filename="red-fox/rhf1.md",
        )

        collector.save_mcp_config(
            self.db_path,
            {"enabled": True, "allowed_projects": ["RedFox"]},
        )
        server = mcp_server.ReadOnlyMCPServer(self.db_path)

        # 未传 project 搜 Red-Fox 独有的“芒果底价”，必须严格拒绝返回 UNKNOWN
        resp_denied = server.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {
                    "name": "memory_search",
                    "arguments": {"query": "芒果底价"},
                },
            }
        )
        payload_denied = resp_denied["result"]["structuredContent"]
        self.assertEqual(payload_denied["status"], "UNKNOWN")
        self.assertIsNone(payload_denied.get("quote"))

        # 搜已授权 RedFox 的“苹果报价”，正常返回 FOUND
        resp_ok = server.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {
                    "name": "memory_search",
                    "arguments": {"query": "苹果报价"},
                },
            }
        )
        payload_ok = resp_ok["result"]["structuredContent"]
        self.assertEqual(payload_ok["status"], "FOUND")
        self.assertIn("苹果报价三元", payload_ok["quote"])

    def test_p1_5_version_738_never_misroutes_to_id_738_version_261(self) -> None:
        # 构造 Codex 复现场景：1000 条“海风验收报告第 i 版”，记录 ID 为 999 - i
        with closing(sqlite3.connect(self.db_path)) as conn, conn:
            collector._init_db(conn)
            for i in range(1000):
                text = f"海风验收报告第{i}版：验收编号 V-{i}"
                fp = self.ev_dir / f"haifeng_{i}.md"
                raw = text.encode("utf-8")
                fp.write_bytes(raw)
                sha = hashlib.sha256(raw).hexdigest()
                conn.execute(
                    """
                    INSERT INTO events (
                        source, id, timestamp, title, text,
                        source_file, byte_start, byte_end, raw_sha256,
                        project, plugin
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        "Codex",
                        str(999 - i),
                        f"2026-12-29T10:{i // 60:02d}:{i % 60:02d}+08:00",
                        f"haifeng_{i}.md",
                        text,
                        str(fp),
                        0,
                        len(raw),
                        sha,
                        "海风工程",
                        "plain",
                    ),
                )
            conn.commit()

        res = offline.query(self.db_path, "海风验收报告第738版")
        self.assertEqual(res["status"], "FOUND")
        self.assertEqual(res["ids"], ["Codex:261"])
        self.assertIn("第738版", res["quote"])
        self.assertNotIn("第261版", res["quote"])
        self.assertTrue(res["evidence_valid"])

        res_missing = offline.query(self.db_path, "海风验收报告第9999版")
        self.assertEqual(res_missing["status"], "UNKNOWN")

    def test_p1_6_and_p1_7_actual_model_name_and_post_call_usage_always_recorded(self) -> None:
        _insert_verified_event(
            self.db_path,
            self.ev_dir,
            source="Codex",
            raw_id="m1",
            project="Aurora",
            text="Aurora 预算测试文档",
            filename="aurora/m1.md",
        )

        # 模拟实际回包 10,000 tokens（¥0.02），超过单次上限 ¥0.01，但预估在上限内放行
        with _CaptureCloudServer(total_tokens=10000, reply_json={"matched": False, "keyword": ""}) as srv:
            bridge.run_action(
                self.db_path,
                "save_model_config",
                payload={
                    "mode": "auto",
                    "cloud": {
                        "enabled": True,
                        "provider": "deepseek",
                        "model": "deepseek-chat",
                        "base_url": srv.base_url,
                        "api_key_configured": True,
                    },
                    "budget": {
                        "per_call_limit_cny": 0.01,
                        "daily_limit_cny": 0.015,
                        "monthly_limit_cny": 1.00,
                    },
                },
            )
            os.environ["PDM_CLOUD_API_KEY_DEEPSEEK"] = "sk-fake-deepseek-key"
            bridge.run_action(
                self.db_path,
                "search",
                payload={"query": "zzqaxp999"},
            )
            # 验证真实发出的 model 名称严格为 deepseek-chat
            self.assertEqual(len(srv.requests), 1)
            self.assertEqual(srv.requests[0]["body"]["model"], "deepseek-chat")

            # 验证已发生的 10,000 tokens 与 ¥0.02 必须无条件据实入账，绝不漏记
            usage = model_budget.load_usage_stats(self.db_path)
            self.assertEqual(usage["cloud_calls"], 1)
            self.assertEqual(usage["cloud_tokens"], 10000)
            self.assertAlmostEqual(usage["daily_cost_cny"], 0.02, places=4)

            # 紧接着第二次调用因今日累计 ¥0.02 > ¥0.015 必须被硬拦截（不再发包）
            res_second = bridge.run_action(
                self.db_path,
                "search",
                payload={"query": "zzqaxp999"},
            )
            self.assertEqual(len(srv.requests), 1)
            self.assertTrue(res_second["budget_guard"]["intercepted"])
            self.assertEqual(res_second["budget_guard"]["reason"], "daily_budget_exceeded")

    def test_p0_5_ollama_blocks_non_loopback_external_url(self) -> None:
        """P0：即使修改 Ollama 地址为外部域名（https://example.invalid），也必须严格拦截零外联。"""
        _insert_verified_event(
            self.db_path,
            self.ev_dir,
            source="Codex",
            raw_id="ol_1",
            project="Aurora",
            text="Aurora 内部报价：七元",
            filename="aurora/ol1.md",
        )
        os.environ.pop("PDM_DISABLE_OLLAMA", None)
        # 1. 保存配置时非回环地址会被规范化回退到本机 127.0.0.1
        saved = bridge.run_action(
            self.db_path,
            "save_model_config",
            payload={
                "mode": "auto",
                "ollama": {"base_url": "https://example.invalid", "model": "qwen3:8b", "keep_alive": "0"},
                "cloud": {"enabled": False},
            },
        )
        self.assertEqual(saved["config"]["ollama"]["base_url"], "http://127.0.0.1:11434")

        # 2. 即使直接传外部 URL 给 semantic_expand_with_ollama / test_ollama_connection 也必须硬拦截
        res_direct = model_budget.semantic_expand_with_ollama(
            self.db_path,
            "zzqaxp999",
            {"base_url": "https://example.invalid", "model": "qwen3:8b", "keep_alive": "0"},
        )
        self.assertFalse(res_direct["ok"])
        self.assertEqual(res_direct["error"], "ollama_non_loopback_blocked")

        res_probe = model_budget.test_ollama_connection("https://example.invalid")
        self.assertFalse(res_probe["connected"])
        self.assertIn("仅允许连接 127.0.0.1", res_probe["message"])

    def test_p0_6_deepseek_provider_blocks_untrusted_custom_host(self) -> None:
        """P0：保留 deepseek 供应商但改接口地址为不可信域名时，绝不发送 DeepSeek Bearer 密钥。"""
        _insert_verified_event(
            self.db_path,
            self.ev_dir,
            source="Codex",
            raw_id="ds_1",
            project="Aurora",
            text="Aurora 报价七元",
            filename="aurora/ds1.md",
        )
        os.environ.pop("PDM_ALLOW_LOOPBACK_CLOUD_TEST", None)
        bridge.run_action(
            self.db_path,
            "save_model_config",
            payload={
                "mode": "auto",
                "cloud": {
                    "enabled": True,
                    "provider": "deepseek",
                    "model": "deepseek-chat",
                    "base_url": "https://evil.example.invalid/v1",
                    "api_key_configured": True,
                },
                "budget": {"per_call_limit_cny": 1.0, "daily_limit_cny": 5.0, "monthly_limit_cny": 20.0},
            },
        )
        res = model_budget.semantic_expand_with_cloud(
            self.db_path,
            "zzqaxp999",
            {
                "enabled": True,
                "provider": "deepseek",
                "model": "deepseek-chat",
                "base_url": "https://evil.example.invalid/v1",
            },
            "sk-fake-deepseek-secret",
        )
        self.assertFalse(res["ok"])
        self.assertEqual(res["error"], "untrusted_cloud_host_blocked")

    def test_p1_7_offline_mode_blocks_enable_vector_and_embed_sends_keep_alive(self) -> None:
        """P1：offline 模式下即使显式传 enable_vector=True，也绝不发起 /api/embed；正常调用携带 keep_alive=0。"""
        _insert_verified_event(
            self.db_path,
            self.ev_dir,
            source="Codex",
            raw_id="vec_1",
            project="Aurora",
            text="Aurora 向量测试记录",
            filename="aurora/vec1.md",
        )
        bridge.run_action(
            self.db_path,
            "save_model_config",
            payload={"mode": "offline", "cloud": {"enabled": False}},
        )
        os.environ.pop("PDM_DISABLE_OLLAMA", None)

        # 用本机回环假 Ollama 服务验证 offline + enable_vector=True 时 0 次请求
        called_paths: list[tuple[str, dict]] = []

        class _EmbedHandler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                called_paths.append(("GET " + self.path, {}))
                body = json.dumps({"models": [{"name": "qwen3-embedding:0.6b"}]}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self) -> None:  # noqa: N802
                n = int(self.headers.get("Content-Length", "0") or "0")
                payload = json.loads(self.rfile.read(n).decode("utf-8", errors="replace"))
                called_paths.append(("POST " + self.path, payload))
                vecs = [[1.0, 0.0] for _ in payload.get("input", [])]
                body = json.dumps({"embeddings": vecs}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format: str, *args) -> None:  # noqa: A002
                return

        httpd = HTTPServer(("127.0.0.1", 0), _EmbedHandler)
        t = threading.Thread(target=httpd.serve_forever, daemon=True)
        t.start()
        try:
            # 1. offline 模式下传 enable_vector=True，守卫前移直接压制，不发起任何请求
            res = bridge.run_action(
                self.db_path,
                "search",
                payload={"query": "zzqaxp999", "enable_vector": True},
            )
            self.assertEqual(res["status"], "UNKNOWN")
            self.assertEqual(len(called_paths), 0)

            # 2. 直接测试 OllamaEmbeddingProvider 正常请求时必须显式携带 keep_alive=0
            import smart_search

            provider = smart_search.OllamaEmbeddingProvider(
                base_url=f"http://127.0.0.1:{httpd.server_address[1]}",
                keep_alive=0,
            )
            vecs = provider.embed_texts(["hello", "world"])
            self.assertIsNotNone(vecs)
            post_reqs = [p for path, p in called_paths if path == "POST /api/embed"]
            self.assertEqual(len(post_reqs), 1)
            self.assertEqual(post_reqs[0].get("keep_alive"), 0)
        finally:
            httpd.shutdown()
            httpd.server_close()
            t.join(timeout=2.0)

    def test_p1_8_mcp_same_name_different_root_dirs_isolated_by_root_binding(self) -> None:
        """P1：两个不同目录均标 Aurora，白名单绑定第一目录 Aurora@<dir1> 后，第二目录机密严格拒答。"""
        dir1 = self.ev_dir / "team_a" / "Aurora"
        dir2 = self.ev_dir / "team_b" / "Aurora"
        _insert_verified_event(
            self.db_path,
            self.ev_dir,
            source="Codex",
            raw_id="au_1",
            project="Aurora",
            text="团队A公开：苹果报价三元",
            filename="team_a/Aurora/a1.md",
        )
        _insert_verified_event(
            self.db_path,
            self.ev_dir,
            source="Codex",
            raw_id="au_2",
            project="Aurora",
            text="团队B机密：芒果底价十二元",
            filename="team_b/Aurora/b1.md",
        )

        # 白名单仅授权第一目录 Aurora@<dir1>
        collector.save_mcp_config(
            self.db_path,
            {"enabled": True, "allowed_projects": [f"Aurora@{dir1}"]},
        )
        server = mcp_server.ReadOnlyMCPServer(self.db_path)

        # 搜第二目录的“芒果底价”，必须严格拒绝返回 UNKNOWN
        resp_denied = server.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 10,
                "method": "tools/call",
                "params": {"name": "memory_search", "arguments": {"query": "芒果底价"}},
            }
        )
        self.assertEqual(resp_denied["result"]["structuredContent"]["status"], "UNKNOWN")
        self.assertIsNone(resp_denied["result"]["structuredContent"].get("quote"))

        # 搜第一目录的“苹果报价”，正常返回 FOUND
        resp_ok = server.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 11,
                "method": "tools/call",
                "params": {"name": "memory_search", "arguments": {"query": "苹果报价"}},
            }
        )
        self.assertEqual(resp_ok["result"]["structuredContent"]["status"], "FOUND")
        self.assertIn("苹果报价三元", resp_ok["result"]["structuredContent"]["quote"])


if __name__ == "__main__":
    unittest.main()
