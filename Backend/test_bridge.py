"""M1 离线采集库与查询桥接（bridge.py）自动化测试。"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent
BRIDGE_SCRIPT = BACKEND_DIR / "bridge.py"
REQUIRED_M1_KEYS = {"status", "ids", "question", "quote", "evidence_valid"}
EXPECTED_KEYS = REQUIRED_M1_KEYS | {"project", "timestamp", "timeline"}


def run_cli(
    db_path: Path,
    query: str,
    selected_id: str | None = None,
    cwd: Path | None = None,
) -> dict[str, object]:
    """通过子进程调用 bridge.py 并断言 stdout 仅为单个合法 JSON。"""
    cmd = [sys.executable, str(BRIDGE_SCRIPT), "--db", str(db_path), "--query", query]
    if selected_id is not None:
        cmd.extend(["--id", selected_id])

    proc = subprocess.run(
        cmd,
        cwd=str(cwd) if cwd is not None else None,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    if proc.returncode != 0:
        raise AssertionError(
            f"bridge.py 退出码异常: {proc.returncode}\nstdout={proc.stdout}\nstderr={proc.stderr}"
        )

    raw_out = proc.stdout.strip()
    lines = [line for line in raw_out.splitlines() if line.strip()]
    if len(lines) != 1:
        raise AssertionError(f"stdout 必须仅输出单个 JSON，实际输出:\n{proc.stdout}")

    data = json.loads(raw_out)
    if not isinstance(data, dict):
        raise AssertionError(f"JSON 根节点必须是对象，实际: {type(data)}")
    if not REQUIRED_M1_KEYS.issubset(set(data.keys())):
        raise AssertionError(f"缺少 M1 必需字段，期望包含 {REQUIRED_M1_KEYS}，实际 {set(data.keys())}")
    if set(data.keys()) != EXPECTED_KEYS:
        raise AssertionError(f"JSON 字段不匹配，期望 {EXPECTED_KEYS}，实际 {set(data.keys())}")
    if not isinstance(data.get("timeline"), list):
        raise AssertionError(f"timeline 字段必须是列表，实际: {type(data.get('timeline'))}")
    return data


class TestBridgeEndToEnd(unittest.TestCase):
    def test_first_init_space_and_chinese_path_cross_source_and_select(self) -> None:
        """验证含空格与中文路径首次初始化、跨来源 ASK、不泄露正文、选择 ID 后复核原文。"""
        with tempfile.TemporaryDirectory() as tmp_dir:
            # 模拟 macOS 应用可写数据目录（含空格与中文）与外部 CWD
            data_dir = Path(tmp_dir) / "Application Support" / "个人数字记忆 演示数据"
            db_path = data_dir / "本地 演示库.db"
            other_cwd = Path(tmp_dir)

            # 1. 首次运行：自动初始化演示库并跨来源命中 ASK
            res_ask = run_cli(db_path, "土豆兄弟", cwd=other_cwd)
            self.assertTrue(db_path.is_file())
            jsonl_path = data_dir / "demo_events.jsonl"
            self.assertTrue(jsonl_path.is_file())

            self.assertEqual(res_ask["status"], "ASK")
            self.assertEqual(res_ask["ids"], ["Codex:1", "Antigravity:1"])
            self.assertIsNone(res_ask["quote"])
            self.assertTrue(res_ask["evidence_valid"])
            self.assertIsInstance(res_ask["question"], str)
            self.assertIn("Codex", str(res_ask["question"]))
            self.assertIn("Antigravity", str(res_ask["question"]))
            # ASK 绝不泄露正文内容
            self.assertNotIn("Brotato", str(res_ask["question"]))

            # 2. 选择 Codex:1 后重新校验并返回原文
            res_codex = run_cli(db_path, "土豆兄弟", selected_id="Codex:1", cwd=other_cwd)
            self.assertEqual(res_codex["status"], "FOUND")
            self.assertEqual(res_codex["ids"], ["Codex:1"])
            self.assertEqual(res_codex["quote"], "Brotato")
            self.assertIsNone(res_codex["question"])
            self.assertTrue(res_codex["evidence_valid"])

            # 3. 选择 Antigravity:1 后重新校验并返回原文
            res_ag = run_cli(db_path, "土豆兄弟", selected_id="Antigravity:1", cwd=other_cwd)
            self.assertEqual(res_ag["status"], "FOUND")
            self.assertEqual(res_ag["ids"], ["Antigravity:1"])
            self.assertEqual(res_ag["quote"], "Brotato")
            self.assertIsNone(res_ag["question"])
            self.assertTrue(res_ag["evidence_valid"])

            # 4. 唯一命中直接返回 FOUND
            res_sts = run_cli(db_path, "杀戮尖塔", cwd=other_cwd)
            self.assertEqual(res_sts["status"], "FOUND")
            self.assertEqual(res_sts["ids"], ["Codex:2"])
            self.assertEqual(res_sts["quote"], "Slay the Spire")
            self.assertIsNone(res_sts["question"])
            self.assertTrue(res_sts["evidence_valid"])

            # 5. 不存在的项目与非法 ID 返回 UNKNOWN 不猜
            for q, sel in (
                ("不存在的项目", None),
                ("土豆兄弟", "Codex:999"),
                ("土豆兄弟", "无冒号非法ID"),
                ("", None),
            ):
                res_unk = run_cli(db_path, q, selected_id=sel, cwd=other_cwd)
                self.assertEqual(res_unk["status"], "UNKNOWN")
                self.assertEqual(res_unk["ids"], [])
                self.assertIsNone(res_unk["quote"])
                self.assertIsNone(res_unk["question"])
                self.assertFalse(res_unk["evidence_valid"])

    def test_tampered_evidence_rejected_and_never_overwritten(self) -> None:
        """验证改动原文后不会被覆盖恢复，且单选与直查均拒绝引用。"""
        with tempfile.TemporaryDirectory() as tmp_dir:
            data_dir = Path(tmp_dir) / "个人记忆 测试目录"
            db_path = data_dir / "demo.db"
            jsonl_path = data_dir / "demo_events.jsonl"

            # 首次初始化
            init_res = run_cli(db_path, "杀戮尖塔")
            self.assertEqual(init_res["status"], "FOUND")

            # 等长篡改 Codex:1 ("Brotato" -> "BrotatX") 和 Codex:2 ("Slay the Spire" -> "Slay the SpirX")
            original = jsonl_path.read_text(encoding="utf-8")
            tampered = original.replace(
                '{"source": "Codex", "id": "1", "text": "Brotato"}',
                '{"source": "Codex", "id": "1", "text": "BrotatX"}',
            ).replace(
                '{"source": "Codex", "id": "2", "text": "Slay the Spire"}',
                '{"source": "Codex", "id": "2", "text": "Slay the SpirX"}',
            )
            self.assertNotEqual(original, tampered)
            jsonl_path.write_text(tampered, encoding="utf-8")

            # 1. 查询 Codex:2 -> 证据失效，拒绝引用
            res_sts = run_cli(db_path, "杀戮尖塔")
            self.assertEqual(res_sts["status"], "UNKNOWN")
            self.assertEqual(res_sts["ids"], [])
            self.assertIsNone(res_sts["quote"])
            self.assertFalse(res_sts["evidence_valid"])

            # 2. 跨来源查土豆兄弟 -> 一条失效一条有效，仍为 ASK 且 evidence_valid=False，不泄正文
            res_ask = run_cli(db_path, "土豆兄弟")
            self.assertEqual(res_ask["status"], "ASK")
            self.assertEqual(res_ask["ids"], ["Codex:1", "Antigravity:1"])
            self.assertFalse(res_ask["evidence_valid"])
            self.assertIsNone(res_ask["quote"])

            # 3. 选择被篡改的 Codex:1 -> 重新校验失败，拒绝引用
            res_codex = run_cli(db_path, "土豆兄弟", selected_id="Codex:1")
            self.assertEqual(res_codex["status"], "UNKNOWN")
            self.assertEqual(res_codex["ids"], [])
            self.assertIsNone(res_codex["quote"])
            self.assertFalse(res_codex["evidence_valid"])

            # 4. 选择未被篡改的 Antigravity:1 -> 仍有效并返回原文
            res_ag = run_cli(db_path, "土豆兄弟", selected_id="Antigravity:1")
            self.assertEqual(res_ag["status"], "FOUND")
            self.assertEqual(res_ag["ids"], ["Antigravity:1"])
            self.assertEqual(res_ag["quote"], "Brotato")
            self.assertTrue(res_ag["evidence_valid"])

            # 5. 确认 demo_events.jsonl 绝未被 bridge.py 覆盖还原
            self.assertEqual(jsonl_path.read_text(encoding="utf-8"), tampered)

    def test_missing_evidence_file_rejected_without_recreating(self) -> None:
        """验证已有库对应的原文文件被删除后拒绝引用，且不会偷偷重建覆盖。"""
        with tempfile.TemporaryDirectory() as tmp_dir:
            data_dir = Path(tmp_dir) / "证据缺失 目录"
            db_path = data_dir / "demo.db"
            jsonl_path = data_dir / "demo_events.jsonl"

            self.assertEqual(run_cli(db_path, "杀戮尖塔")["status"], "FOUND")
            jsonl_path.unlink()

            res = run_cli(db_path, "杀戮尖塔")
            self.assertEqual(res["status"], "UNKNOWN")
            self.assertIsNone(res["quote"])
            self.assertFalse(res["evidence_valid"])
            self.assertFalse(jsonl_path.exists())

            res_sel = run_cli(db_path, "土豆兄弟", selected_id="Codex:1")
            self.assertEqual(res_sel["status"], "UNKNOWN")
            self.assertIsNone(res_sel["quote"])
            self.assertFalse(res_sel["evidence_valid"])

    def test_preexisting_modified_jsonl_not_overwritten_on_first_db_init(self) -> None:
        """验证首次建库时若目录中已存在手工修改的 demo_events.jsonl，绝不覆盖它。"""
        with tempfile.TemporaryDirectory() as tmp_dir:
            data_dir = Path(tmp_dir) / "预置原文 目录"
            data_dir.mkdir(parents=True, exist_ok=True)
            jsonl_path = data_dir / "demo_events.jsonl"
            custom_line = '{"source": "Codex", "id": "9", "text": "Slay the Spire"}\n'
            jsonl_path.write_text(custom_line, encoding="utf-8")

            db_path = data_dir / "custom.db"
            res = run_cli(db_path, "杀戮尖塔")
            self.assertEqual(res["status"], "FOUND")
            self.assertEqual(res["ids"], ["Codex:9"])
            self.assertEqual(res["quote"], "Slay the Spire")
            self.assertTrue(res["evidence_valid"])
            self.assertEqual(jsonl_path.read_text(encoding="utf-8"), custom_line)


if __name__ == "__main__":
    unittest.main(verbosity=2)
