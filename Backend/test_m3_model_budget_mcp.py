"""M3 模型与预算控制、超预算拦截降级、MCP 只读共享与 0 文件导入提示单元测试。"""

from __future__ import annotations

from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

import bridge
import collector
import model_budget


class TestM3ModelBudgetAndMCP(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="pdm_m3_test_")
        self.root = Path(self._tmp.name)
        self.db_path = self.root / "m3_demo.db"
        # 初始化演示库
        bridge.run_bridge(self.db_path, query="")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_default_model_config_is_auto_local_and_cloud_disabled(self) -> None:
        res = bridge.run_action(self.db_path, "get_model_config")
        self.assertTrue(res["ok"])
        cfg = res["config"]
        self.assertEqual(cfg["mode"], "auto")
        self.assertEqual(cfg["ollama"]["keep_alive"], "0")
        self.assertFalse(cfg["cloud"]["enabled"])
        self.assertEqual(cfg["cloud"]["provider"], "deepseek")
        self.assertEqual(cfg["cloud"]["model"], "deepseek-flash@low")
        self.assertEqual(cfg["ollama"]["base_url"], "http://127.0.0.1:11434")
        self.assertEqual(cfg["ollama"]["model"], "qwen3:8b")
        self.assertFalse(cfg["ollama"]["think"])

    def test_save_ollama_config_and_unreachable_connection_test(self) -> None:
        saved = bridge.run_action(
            self.db_path,
            "save_model_config",
            payload={
                "mode": "ollama",
                "ollama": {
                    "base_url": "http://127.0.0.1:19999",
                    "model": "qwen3:4b",
                    "think": True,
                    "keep_alive": "15m",
                },
            },
        )
        self.assertTrue(saved["ok"])
        self.assertEqual(saved["config"]["mode"], "ollama")
        self.assertEqual(saved["config"]["ollama"]["model"], "qwen3:4b")
        self.assertTrue(saved["config"]["ollama"]["think"])
        self.assertEqual(saved["config"]["ollama"]["keep_alive"], "15m")

        # 指向未监听本地端口应快速失败且不影响离线检索
        test_res = bridge.run_action(
            self.db_path,
            "test_ollama",
            payload={"base_url": "http://127.0.0.1:19999", "timeout_sec": 0.5},
        )
        self.assertTrue(test_res["ok"])
        self.assertFalse(test_res["connected"])
        self.assertIn("无模型纯离线检索仍可正常使用", test_res["message"])

    def test_cloud_budget_guard_blocks_over_limit_and_falls_back_to_offline(self) -> None:
        # 配置云端模型（极低预算，且传入误传的明文 api_key 验证绝不落盘）
        save_res = bridge.run_action(
            self.db_path,
            "save_model_config",
            payload={
                "mode": "cloud",
                "cloud": {
                    "enabled": True,
                    "provider": "deepseek",
                    "model": "deepseek-chat",
                    "api_key_configured": True,
                    "api_key": "sk-MUST-NEVER-BE-STORED",
                },
                "budget": {
                    "per_call_limit_cny": 0.01,
                    "daily_limit_cny": 0.015,
                    "monthly_limit_cny": 0.02,
                },
            },
        )
        self.assertTrue(save_res["ok"])
        self.assertEqual(save_res["config"]["mode"], "cloud")

        # 验证 SQLite 中绝不存储明文 api_key
        with closing(sqlite3.connect(self.db_path)) as conn:
            raw_val = conn.execute(
                "SELECT value FROM import_config WHERE key = ?",
                (model_budget.CONFIG_KEY_MODEL_BUDGET,),
            ).fetchone()[0]
        self.assertNotIn("sk-MUST-NEVER-BE-STORED", raw_val)

        # 1. 超过单次上限 -> 强制拦截并降级回本地离线检索
        over_single = bridge.run_action(
            self.db_path,
            "check_budget",
            payload={"estimated_tokens": 2000, "override_cost_cny": 0.05},
        )
        self.assertTrue(over_single["ok"])
        self.assertFalse(over_single["allowed"])
        self.assertTrue(over_single["intercepted"])
        self.assertTrue(over_single["fallback_to_offline"])
        self.assertEqual(over_single["effective_mode"], "offline")
        self.assertEqual(over_single["reason"], "per_call_budget_exceeded")
        self.assertEqual(over_single["usage"]["blocked_count"], 1)

        # 2. 正常预算内记账一次（¥0.01）
        within = bridge.run_action(
            self.db_path,
            "check_budget",
            payload={"estimated_tokens": 1000, "override_cost_cny": 0.01, "record_on_allow": True},
        )
        self.assertTrue(within["allowed"])
        self.assertFalse(within["intercepted"])
        self.assertEqual(within["usage"]["cloud_calls"], 1)
        self.assertAlmostEqual(within["usage"]["daily_cost_cny"], 0.01, places=4)

        # 3. 再来一次 ¥0.008 -> 触发每日上限（0.01 + 0.008 > 0.015）强制拦截并降级
        over_daily = bridge.run_action(
            self.db_path,
            "check_budget",
            payload={"estimated_tokens": 1000, "override_cost_cny": 0.008, "record_on_allow": True},
        )
        self.assertFalse(over_daily["allowed"])
        self.assertTrue(over_daily["intercepted"])
        self.assertTrue(over_daily["fallback_to_offline"])
        self.assertEqual(over_daily["reason"], "daily_budget_exceeded")

        # 4. 在超预算状态下发起 search，仍正常返回本地离线检索结果并附带 budget_guard 拦截提示
        # 将单次上限设为 0.0001 以保证 search 估算即刻触发拦截
        bridge.run_action(
            self.db_path,
            "save_model_config",
            payload={
                "mode": "cloud",
                "cloud": {"enabled": True, "provider": "deepseek", "api_key_configured": True},
                "budget": {"per_call_limit_cny": 0.0001, "daily_limit_cny": 0.015, "monthly_limit_cny": 0.02},
            },
        )
        search_res = bridge.run_action(self.db_path, "search", query="杀戮尖塔")
        self.assertEqual(search_res["status"], "FOUND")
        self.assertEqual(search_res["quote"], "Slay the Spire")
        self.assertTrue(search_res["evidence_valid"])
        self.assertTrue(search_res["budget_guard"]["intercepted"])
        self.assertTrue(search_res["budget_guard"]["fallback_to_offline"])

        # 5. 重置统计
        reset_res = bridge.run_action(self.db_path, "reset_usage")
        self.assertTrue(reset_res["ok"])
        self.assertEqual(reset_res["usage"]["cloud_calls"], 0)
        self.assertEqual(reset_res["usage"]["blocked_count"], 0)

    def test_mcp_config_defaults_and_whitelist_snippets(self) -> None:
        default_mcp = bridge.run_action(self.db_path, "get_mcp_config")
        self.assertTrue(default_mcp["ok"])
        self.assertFalse(default_mcp["config"]["enabled"])
        self.assertTrue(default_mcp["config"]["read_only"])
        self.assertEqual(default_mcp["config"]["allowed_projects"], [])

        saved = bridge.run_action(
            self.db_path,
            "save_mcp_config",
            payload={"enabled": True, "allowed_projects": ["土豆兄弟", "杀戮尖塔"]},
        )
        self.assertTrue(saved["ok"])
        self.assertTrue(saved["config"]["enabled"])
        self.assertEqual(saved["config"]["allowed_projects"], ["土豆兄弟", "杀戮尖塔"])

        snippets = saved["snippets"]
        self.assertIn("--read-only", snippets["start_command"])
        self.assertIn("土豆兄弟", snippets["start_command"])
        parsed_generic = json.loads(snippets["generic_json"])
        self.assertIn("mcpServers", parsed_generic)
        parsed_codex = json.loads(snippets["codex_json"])
        self.assertIn("mcp_servers", parsed_codex)

    def test_zero_scanned_files_import_explains_supported_formats(self) -> None:
        docs_dir = self.root / "office_docs_only"
        docs_dir.mkdir(parents=True, exist_ok=True)
        (docs_dir / "thesis_draft.docx").write_text("mock docx", encoding="utf-8")
        (docs_dir / "report.pdf").write_text("mock pdf", encoding="utf-8")
        (docs_dir / "budget.xlsx").write_text("mock xlsx", encoding="utf-8")

        res = collector.import_from_sources(
            self.db_path,
            sources_config={
                "sources": {
                    "codex": {"enabled": True},
                    "antigravity": {"enabled": True},
                },
                "authorized_dirs": [str(docs_dir)],
                "excluded_dirs": [],
            },
            save_config=True,
        )
        self.assertTrue(res["ok"])
        self.assertEqual(res["scanned_files"], 0)
        self.assertIn("扫描 0 个文件", res["message"])
        self.assertIn("Codex (.jsonl)", res["message"])
        self.assertIn("Antigravity (.jsonl/.md)", res["message"])
        self.assertIn("Word/PDF/Excel", res["message"])


if __name__ == "__main__":
    unittest.main()
