"""M2 bridge.py 统一 JSON 协议自动化测试（list_config / save_config / import_sources / clear_records / timeline / search）。"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent
BRIDGE_SCRIPT = BACKEND_DIR / "bridge.py"


def run_action_cli(
    db_path: Path,
    action: str,
    *,
    query: str | None = None,
    selected_id: str | None = None,
    project: str | None = None,
    source: str | None = None,
    payload: dict[str, object] | None = None,
) -> dict[str, object]:
    cmd = [sys.executable, str(BRIDGE_SCRIPT), "--db", str(db_path), "--action", action]
    if query is not None:
        cmd.extend(["--query", query])
    if selected_id is not None:
        cmd.extend(["--id", selected_id])
    if project is not None:
        cmd.extend(["--project", project])
    if source is not None:
        cmd.extend(["--source", source])
    if payload is not None:
        cmd.extend(["--payload", json.dumps(payload, ensure_ascii=False)])

    proc = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    if proc.returncode != 0:
        raise AssertionError(f"退出码异常 {proc.returncode}: stderr={proc.stderr}")
    lines = [line for line in proc.stdout.strip().splitlines() if line.strip()]
    if len(lines) != 1:
        raise AssertionError(f"stdout 必须为单行 JSON，实际:\n{proc.stdout}")
    return json.loads(lines[0])


class TestM2BridgeProtocol(unittest.TestCase):
    def test_default_config_is_empty_and_dsh_claude_disabled(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            db_path = Path(tmp_dir) / "m2_test.db"
            res = run_action_cli(db_path, "list_config")
            self.assertTrue(res["ok"])
            cfg = res["config"]
            self.assertEqual(cfg["authorized_dirs"], [])
            self.assertEqual(cfg["excluded_dirs"], [])
            self.assertFalse(cfg["sources"]["codex"]["enabled"])
            self.assertFalse(cfg["sources"]["antigravity"]["enabled"])
            self.assertTrue(cfg["sources"]["dsh"]["supported"])
            self.assertFalse(cfg["sources"]["dsh"]["enabled"])
            self.assertTrue(cfg["sources"]["claude_code"]["supported"])
            self.assertFalse(cfg["sources"]["claude_code"]["enabled"])

            # 未授权任何目录时调用 import_sources，绝不扫描
            imp = run_action_cli(db_path, "import_sources")
            self.assertTrue(imp["ok"])
            self.assertEqual(imp["inserted"], 0)
            self.assertEqual(imp["scanned_files"], 0)

    def test_authorized_incremental_import_exclusion_dedup_timeline_and_clear(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            base = Path(tmp_dir)
            db_path = base / "应用 数据" / "m2.db"
            auth_dir = base / "授权导出目录"
            excluded_dir = auth_dir / "隐私排除子目录"
            auth_dir.mkdir(parents=True)
            excluded_dir.mkdir(parents=True)

            # 虚构 Codex 与 Antigravity 导出文件
            codex_file = auth_dir / "codex_export.jsonl"
            codex_file.write_text(
                json.dumps(
                    {
                        "source": "Codex",
                        "id": "m2-c1",
                        "text": "Hades II 构筑笔记",
                        "project": "黑帝斯2",
                        "timestamp": "2026-12-29 10:00:00",
                    },
                    ensure_ascii=False,
                )
                + "\n",
                encoding="utf-8",
            )
            agy_file = auth_dir / "antigravity_export.jsonl"
            agy_file.write_text(
                json.dumps(
                    {
                        "source": "Antigravity",
                        "id": "m2-a1",
                        "text": "Hades II 构筑笔记",
                        "project": "黑帝斯2",
                        "timestamp": "2026-12-29 11:00:00",
                    },
                    ensure_ascii=False,
                )
                + "\n",
                encoding="utf-8",
            )
            # 排除目录中的文件，严禁入库
            secret_file = excluded_dir / "codex_secret.jsonl"
            secret_file.write_text(
                json.dumps(
                    {
                        "source": "Codex",
                        "id": "secret-1",
                        "text": "不应被导入的排除记录",
                        "project": "排除项目",
                        "timestamp": "2026-12-29 12:00:00",
                    },
                    ensure_ascii=False,
                )
                + "\n",
                encoding="utf-8",
            )

            # 1. 保存配置：开启 Codex 与已支持的 DSH，关闭 Antigravity，授权 auth_dir，排除 excluded_dir
            saved = run_action_cli(
                db_path,
                "save_config",
                payload={
                    "sources": {
                        "codex": {"enabled": True},
                        "antigravity": {"enabled": False},
                        "dsh": {"enabled": True},
                    },
                    "authorized_dirs": [str(auth_dir)],
                    "excluded_dirs": [str(excluded_dir)],
                },
            )
            self.assertTrue(saved["config"]["sources"]["codex"]["enabled"])
            self.assertFalse(saved["config"]["sources"]["antigravity"]["enabled"])
            self.assertTrue(saved["config"]["sources"]["dsh"]["enabled"])

            # 2. 首次增量导入：仅入库 Codex 1 条，Antigravity 被跳过，排除目录被排除
            imp1 = run_action_cli(db_path, "import_sources")
            self.assertEqual(imp1["inserted"], 1)
            self.assertGreaterEqual(imp1["excluded"], 1)
            self.assertGreaterEqual(imp1["skipped"], 1)

            # 3. 重复点击增量导入：幂等不重复
            imp2 = run_action_cli(db_path, "import_sources")
            self.assertEqual(imp2["inserted"], 0)

            # 4. 开启 Antigravity 后再次增量导入：新增 1 条
            run_action_cli(
                db_path,
                "save_config",
                payload={"sources": {"codex": {"enabled": True}, "antigravity": {"enabled": True}}},
            )
            imp3 = run_action_cli(db_path, "import_sources")
            self.assertEqual(imp3["inserted"], 1)

            # 5. 验证时间线与项目筛选（排除项目绝不能入库）
            tl_all = run_action_cli(db_path, "timeline")
            self.assertIn("黑帝斯2", tl_all["projects"])
            self.assertNotIn("排除项目", tl_all["projects"])

            tl_hades = run_action_cli(db_path, "timeline", project="黑帝斯2")
            self.assertEqual(len(tl_hades["items"]), 2)
            self.assertEqual(tl_hades["items"][0]["id"], "Antigravity:m2-a1")
            self.assertEqual(tl_hades["items"][1]["id"], "Codex:m2-c1")

            # 6. 验证按 ID 复核原文并带时间线元数据
            sel = run_action_cli(db_path, "search", selected_id="Codex:m2-c1")
            self.assertEqual(sel["status"], "FOUND")
            self.assertTrue(sel["evidence_valid"])
            self.assertEqual(sel["quote"], "Hades II 构筑笔记")
            self.assertEqual(sel["project"], "黑帝斯2")
            self.assertTrue(str(sel["timestamp"]).startswith("2026-12-29T10:00:00"))

            # 7. 按来源清除 Codex，不影响 Antigravity，且原始文件完好
            clr_codex = run_action_cli(db_path, "clear_records", payload={"source": "Codex"})
            self.assertGreaterEqual(clr_codex["deleted_count"], 1)
            self.assertTrue(codex_file.exists())

            tl_after_codex = run_action_cli(db_path, "timeline", project="黑帝斯2")
            self.assertEqual([x["id"] for x in tl_after_codex["items"]], ["Antigravity:m2-a1"])

            # 8. 全部清除后剩余 0 条，再次查询不会偷偷重建演示数据
            clr_all = run_action_cli(db_path, "clear_records", payload={"source": "all"})
            self.assertEqual(clr_all["remaining_count"], 0)
            tl_empty = run_action_cli(db_path, "timeline")
            self.assertEqual(tl_empty["items"], [])
            self.assertTrue(agy_file.exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
