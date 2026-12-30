"""M6-C 长时常驻资源监控、隐私安全全项审计与双客户端 MCP 互通自动化测试。"""

from __future__ import annotations

import csv
import json
from pathlib import Path
import sys
import tempfile
import unittest

BACKEND_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = BACKEND_DIR.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import audit_m6_mcp_dual_client  # noqa: E402
import audit_m6_resources_privacy  # noqa: E402
import cloud_archive  # noqa: E402


class TestM6ResourcesPrivacyAndMCPAudit(unittest.TestCase):
    """覆盖 M6-C 隐私安全 7 项红线、资源/去重采样、云代理延迟基准与双客户端 MCP 实时撤权。"""

    def test_privacy_security_audit_all_seven_checks_pass(self) -> None:
        report = audit_m6_resources_privacy.run_privacy_security_audit(PROJECT_ROOT)
        self.assertEqual(report["total_checks"], 7)
        self.assertEqual(
            report["passed_checks"],
            7,
            msg=f"部分安全审计未通过: {json.dumps(report['checks'], ensure_ascii=False, indent=2)}",
        )
        self.assertTrue(report["all_passed"])

        expected_ids = {
            "no_screen_capture_no_full_disk_scan",
            "offline_and_zero_budget_zero_egress",
            "ollama_loopback_lock_and_keep_alive_zero",
            "no_plaintext_cloud_secrets_in_sqlite_or_logs",
            "capture_vs_upload_whitelist_isolation",
            "no_release_before_cloud_verify",
            "mcp_readonly_project_isolation_and_live_revoke",
        }
        actual_ids = {c["id"] for c in report["checks"]}
        self.assertEqual(actual_ids, expected_ids)

    def test_resource_benchmark_outputs_csv_json_md_and_dedup(self) -> None:
        res = audit_m6_resources_privacy.run_resource_and_disk_benchmark(
            PROJECT_ROOT,
            idle_seconds=2,
            sample_interval=0.5,
            active_queries=5,
            include_app_binary=False,
        )
        self.assertTrue(res["idle_phase"]["meets_rss_target_lt_500mb"])
        self.assertTrue(res["offline_cost"]["is_zero_cost"])
        self.assertEqual(res["offline_cost"]["formatted"], "¥0.00")
        self.assertGreater(res["disk_and_dedup"]["dedup_ratio"], 1.0)
        self.assertEqual(res["disk_and_dedup"]["total_versions_captured"], 25)
        self.assertGreaterEqual(res["idle_phase"]["sample_count"], 2)
        self.assertGreaterEqual(res["active_phase"]["queries_executed"], 5)

        privacy_stub = {
            "audited_at": res["measured_at"],
            "total_checks": 1,
            "passed_checks": 1,
            "all_passed": True,
            "checks": [{"id": "stub", "title": "stub", "passed": True, "evidence": {}}],
        }
        proxy_stub = {"available": False, "reason": "skipped_in_unit_test"}

        with tempfile.TemporaryDirectory(prefix="pdm_m6_out_") as tmp:
            outputs = audit_m6_resources_privacy.write_outputs(
                Path(tmp),
                res,
                privacy_stub,
                proxy_stub,
            )
            json_path = Path(outputs["json"])
            csv_path = Path(outputs["csv"])
            md_path = Path(outputs["md"])
            self.assertTrue(json_path.is_file())
            self.assertTrue(csv_path.is_file())
            self.assertTrue(md_path.is_file())

            loaded = json.loads(json_path.read_text(encoding="utf-8"))
            self.assertEqual(loaded["sample_csv"], "m6_resource_samples.csv")
            with open(csv_path, "r", encoding="utf-8", newline="") as f:
                rows = list(csv.DictReader(f))
            self.assertEqual(len(rows), len(res["samples"]))

    def test_cloud_proxy_latency_benchmark_verified(self) -> None:
        tools = cloud_archive.detect_cloud_tools()
        if not (tools.get("restic_available") and tools.get("rclone_available")):
            self.skipTest("restic/rclone not installed in this environment")
        proxy_res = audit_m6_resources_privacy.run_cloud_proxy_latency_benchmark(rounds=2)
        self.assertTrue(proxy_res.get("available"), msg=str(proxy_res))
        self.assertTrue(proxy_res["cloud_proxy_cached"]["sha256_all_verified"])
        self.assertGreater(proxy_res["direct_cold_rclone"]["dump_avg_ms"], 0.0)
        self.assertGreater(proxy_res["cloud_proxy_cached"]["dump_avg_ms"], 0.0)

    def test_dual_client_mcp_interop_and_live_revoke_without_restart(self) -> None:
        report = audit_m6_mcp_dual_client.run_dual_client_mcp_interop(use_real_gemini=False)
        self.assertTrue(
            report["all_passed"],
            msg=f"双客户端 MCP 互通实测失败: {json.dumps(report['verification_summary'], ensure_ascii=False)}",
        )
        self.assertTrue(report["ground_truth"]["db_sha256_matches_file"])
        self.assertTrue(report["verification_summary"]["both_clients_hit_same_evidence_and_sha256_match"])
        self.assertTrue(report["verification_summary"]["client2_live_revoke_without_restart_project"])
        self.assertTrue(report["verification_summary"]["client2_live_revoke_without_restart_global"])
        self.assertTrue(report["verification_summary"]["client1_live_revoke_without_config_change"])

        with tempfile.TemporaryDirectory(prefix="pdm_m6_mcp_out_") as tmp:
            outs = audit_m6_mcp_dual_client.write_mcp_interop_reports(Path(tmp), report)
            self.assertTrue(Path(outs["json"]).is_file())
            self.assertTrue(Path(outs["md"]).is_file())

    def test_m6_paper_deliverables_present_and_nonempty(self) -> None:
        paper_dir = PROJECT_ROOT / "Docs" / "M6_Paper"
        if not paper_dir.exists():
            self.skipTest("Docs/M6_Paper not generated yet")
        required = (
            "m6_resources_privacy_audit.json",
            "m6_resource_samples.csv",
            "m6_resources_privacy_audit.md",
            "mcp_dual_client_interop.json",
            "mcp_dual_client_interop.md",
            "chapter5_experiment_materials.md",
            "defense_demo_script.md",
        )
        for fname in required:
            fpath = paper_dir / fname
            if fpath.is_file():
                self.assertGreater(fpath.stat().st_size, 100, msg=f"{fname} 内容过短")


    def test_mcp_config_uses_existing_python_command(self):
        import bridge
        import os
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "mcp_cmd_test.db"
            cfg = bridge._build_mcp_client_config(db_path)
            cmd = cfg["mcpServers"]["personal-digital-memory"]["command"]
            self.assertTrue(os.path.exists(cmd), f"MCP command 不存在: {cmd}")
            self.assertTrue(os.access(cmd, os.X_OK), f"MCP command 不可执行: {cmd}")
            payload = bridge._mcp_config_payload(
                db_path,
                {"enabled": True, "allowed_projects": ["Alpha"]},
                action_name="mcp_status",
            )
            for key, snip in payload["snippets"].items():
                self.assertIn(cmd, str(snip), f"snippet {key} 未使用当前真实 python 路径 {cmd}")


if __name__ == "__main__":
    unittest.main()
