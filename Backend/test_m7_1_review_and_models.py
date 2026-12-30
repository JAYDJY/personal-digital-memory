"""M7-1 专项自动化回归测试：智能复盘（证据先行+受控总结）与可搜索/可拉取多供应商模型选择器。"""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest

import bridge
import build_demo
import model_budget
import smart_review
import version_store


class _FakeModelServer:
    def __init__(self) -> None:
        self.requests: list[dict[str, object]] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):  # noqa: A002
                return

            def do_GET(self):
                outer.requests.append(
                    {
                        "method": "GET",
                        "path": self.path,
                        "auth": self.headers.get("Authorization"),
                        "x_api_key": self.headers.get("x-api-key"),
                    }
                )
                if self.path.endswith("/models"):
                    if self.headers.get("x-api-key"):
                        payload = {
                            "data": [
                                {"id": "claude-sonnet-4-6", "display_name": "Claude Sonnet 4.6"},
                                {"id": "claude-opus-4-6", "display_name": "Claude Opus 4.6"},
                            ]
                        }
                    else:
                        payload = {
                            "data": [
                                {"id": "gpt-5.4"},
                                {"id": "gpt-5.4-mini"},
                                {"id": "deepseek-reasoner"},
                            ]
                        }
                    raw = json.dumps(payload).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                    return
                self.send_response(404)
                self.end_headers()

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length).decode("utf-8", errors="replace") if length > 0 else ""
                outer.requests.append(
                    {
                        "method": "POST",
                        "path": self.path,
                        "auth": self.headers.get("Authorization"),
                        "x_api_key": self.headers.get("x-api-key"),
                        "body": body,
                    }
                )
                payload = {
                    "choices": [
                        {
                            "message": {
                                "content": "### 一、核心结论总览\n- 已核验项目进展与文档演变 [E1]。"
                            }
                        }
                    ],
                    "usage": {"total_tokens": 320},
                }
                raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_port
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}/v1"

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, exc_type, exc, tb):
        self.server.shutdown()
        self.server.server_close()


class TestM71ReviewAndModels(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self.tmp.name)
        self.db_path = self.tmp_dir / "m7_test.db"
        build_demo.ensure_demo_db(self.db_path)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_provider_presets_include_all_10_providers_and_ollama(self) -> None:
        res = bridge.run_action(self.db_path, "get_model_presets")
        self.assertTrue(res["ok"])
        ids = [p["id"] for p in res["providers"]]
        for expected in (
            "deepseek",
            "openai",
            "gemini",
            "claude",
            "qwen",
            "openrouter",
            "siliconflow",
            "zhipu",
            "moonshot",
            "custom",
        ):
            self.assertIn(expected, ids)
        self.assertGreaterEqual(len(res["ollama_presets"]), 4)

    def test_fetch_provider_models_live_and_host_guard(self) -> None:
        # 非官方域名必须被硬拦截
        blocked = model_budget.fetch_provider_models(
            "deepseek",
            base_url="https://evil.example.com/v1",
            api_key="sk-secret-test",
        )
        self.assertTrue(blocked["ok"])
        self.assertFalse(blocked["fetched_live"])
        self.assertEqual(blocked.get("error"), "untrusted_cloud_host_blocked")
        self.assertGreaterEqual(len(blocked["models"]), 2)

        # 回环测试服务端拉取 OpenAI 兼容与 Anthropic 格式
        old_flag = os.environ.get("PDM_ALLOW_LOOPBACK_CLOUD_TEST")
        os.environ["PDM_ALLOW_LOOPBACK_CLOUD_TEST"] = "1"
        try:
            with _FakeModelServer() as srv:
                res_oai = model_budget.fetch_provider_models(
                    "openai",
                    base_url=srv.base_url,
                    api_key="sk-oai-test",
                )
                self.assertTrue(res_oai["fetched_live"])
                live_ids = [m["id"] for m in res_oai["models"] if m.get("source") == "live"]
                self.assertIn("gpt-5.4", live_ids)
                self.assertEqual(srv.requests[-1]["auth"], "Bearer sk-oai-test")

                res_claude = model_budget.fetch_provider_models(
                    "claude",
                    base_url=srv.base_url,
                    api_key="sk-ant-test",
                )
                self.assertTrue(res_claude["fetched_live"])
                claude_ids = [m["id"] for m in res_claude["models"] if m.get("source") == "live"]
                self.assertIn("claude-sonnet-4-6", claude_ids)
                self.assertEqual(srv.requests[-1]["x_api_key"], "sk-ant-test")
        finally:
            if old_flag is None:
                os.environ.pop("PDM_ALLOW_LOOPBACK_CLOUD_TEST", None)
            else:
                os.environ["PDM_ALLOW_LOOPBACK_CLOUD_TEST"] = old_flag

    def test_fetch_ollama_models_blocks_non_loopback(self) -> None:
        res = model_budget.fetch_provider_models("ollama", base_url="https://remote-ollama.example.com")
        self.assertTrue(res["ok"])
        self.assertFalse(res["fetched_live"])
        self.assertEqual(res["live_count"], 0)

    def test_review_gather_evidence_first_with_events_and_file_versions(self) -> None:
        # 构造一份真实文档与两个版本，验证文档演变也能纳入智能复盘证据
        watch_dir = self.tmp_dir / "watch_docs"
        watch_dir.mkdir(parents=True, exist_ok=True)
        doc_path = watch_dir / "毕业论文提纲.md"
        doc_path.write_text("# 提纲 v1\n初始章节规划\n", encoding="utf-8")
        old_disable_restic = os.environ.get("PDM_DISABLE_RESTIC")
        os.environ["PDM_DISABLE_RESTIC"] = "1"
        try:
            version_store.save_watch_config(
                self.db_path,
                {"enabled": True, "authorized_dirs": [str(watch_dir)], "excluded_dirs": []},
            )
            version_store.scan_file_versions(self.db_path)
            doc_path.write_text("# 提纲 v2\n新增智能复盘章节\n", encoding="utf-8")
            version_store.scan_file_versions(self.db_path)
        finally:
            if old_disable_restic is None:
                os.environ.pop("PDM_DISABLE_RESTIC", None)
            else:
                os.environ["PDM_DISABLE_RESTIC"] = old_disable_restic

        res = bridge.run_action(
            self.db_path,
            "review_gather",
            payload={"query": "整理过去一个月项目进展与文档变化", "days": 0, "limit": 30},
        )
        self.assertTrue(res["ok"])
        self.assertGreater(res["total_events"], 0)
        self.assertGreater(res["total_versions"], 0)
        self.assertTrue(any(it["kind"] == "file_version" and "毕业论文提纲.md" in it["title"] for it in res["items"]))
        self.assertEqual(res["items"][0]["ref_code"], "E1")
        self.assertIn("一手证据本地汇总", res["local_summary"])

    def test_review_synthesize_local_only_and_empty_guard(self) -> None:
        empty = smart_review.synthesize_review(self.db_path, "复盘", [], target_engine="local_only")
        self.assertTrue(empty["ok"])
        self.assertEqual(empty["evidence_count"], 0)
        self.assertIn("无法生成复盘", empty["answer_markdown"])

        gathered = smart_review.gather_review_evidence(self.db_path, "整理进展", days=0, limit=5)
        local_res = smart_review.synthesize_review(
            self.db_path,
            "整理进展",
            gathered["items"][:3],
            target_engine="local_only",
            days=0,
        )
        self.assertTrue(local_res["ok"])
        self.assertTrue(local_res["fallback_to_local"])
        self.assertEqual(local_res["cost_cny"], 0.0)
        self.assertEqual(local_res["evidence_count"], min(3, len(gathered["items"])))

    def test_review_synthesize_cloud_records_usage_and_blocks_over_budget(self) -> None:
        gathered = smart_review.gather_review_evidence(self.db_path, "整理进展", days=0, limit=4)
        self.assertGreater(len(gathered["items"]), 0)

        old_flag = os.environ.get("PDM_ALLOW_LOOPBACK_CLOUD_TEST")
        os.environ["PDM_ALLOW_LOOPBACK_CLOUD_TEST"] = "1"
        try:
            with _FakeModelServer() as srv:
                # 1) 正常预算内调用云端复盘 -> 成功且据实入账
                cfg = model_budget.default_model_budget_config()
                cfg["mode"] = "auto"
                cfg["cloud"]["enabled"] = True
                cfg["cloud"]["provider"] = "deepseek"
                cfg["cloud"]["model"] = "deepseek-flash@high"
                cfg["cloud"]["base_url"] = srv.base_url
                cfg["cloud"]["api_key_configured"] = True
                cfg["budget"]["per_call_limit_cny"] = 0.50
                model_budget.save_model_budget_config(self.db_path, cfg)

                res_ok = smart_review.synthesize_review(
                    self.db_path,
                    "总结当前项目进展",
                    gathered["items"][:2],
                    target_engine="cloud",
                    provider="deepseek",
                    model="deepseek-flash@high",
                    base_url=srv.base_url,
                    api_key="sk-ds-test",
                    days=0,
                )
                self.assertTrue(res_ok["ok"])
                self.assertFalse(res_ok["fallback_to_local"])
                self.assertIn("[E1]", res_ok["answer_markdown"])
                self.assertGreater(res_ok["tokens"], 0)
                self.assertGreater(res_ok["cost_cny"], 0.0)
                self.assertEqual(len(srv.requests), 1)
                sent_body = json.loads(str(srv.requests[0]["body"]))
                self.assertEqual(sent_body["model"], "deepseek-flash")
                self.assertEqual(sent_body["reasoning_effort"], "high")

                # 2) 单次预算设为 0.0001 -> 强制拦截，0 新增请求，自动降级本地汇总
                cfg["budget"]["per_call_limit_cny"] = 0.0001
                model_budget.save_model_budget_config(self.db_path, cfg)
                res_blocked = smart_review.synthesize_review(
                    self.db_path,
                    "总结当前项目进展",
                    gathered["items"][:2],
                    target_engine="cloud",
                    provider="deepseek",
                    model="deepseek-flash@high",
                    base_url=srv.base_url,
                    api_key="sk-ds-test",
                    days=0,
                )
                self.assertTrue(res_blocked["ok"])
                self.assertTrue(res_blocked["fallback_to_local"])
                self.assertEqual(res_blocked.get("error"), "per_call_budget_exceeded")
                self.assertEqual(len(srv.requests), 1)
                sent_body = json.loads(str(srv.requests[0]["body"]))
                self.assertEqual(sent_body["model"], "deepseek-flash")
                self.assertEqual(sent_body["reasoning_effort"], "high")
        finally:
            if old_flag is None:
                os.environ.pop("PDM_ALLOW_LOOPBACK_CLOUD_TEST", None)
            else:
                os.environ["PDM_ALLOW_LOOPBACK_CLOUD_TEST"] = old_flag


if __name__ == "__main__":
    unittest.main()
