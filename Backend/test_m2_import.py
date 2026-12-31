"""M2 只读多源导入插件、断点增量去重、排除目录、清除记录与统一桥接协议自动化测试。

安全纪律：
- 严禁读取任何用户真实私人目录或密钥；
- 全部测试在 tempfile.TemporaryDirectory() 隔离目录中使用虚构的 Codex / 反重力导出文件完成。
"""

from __future__ import annotations

from contextlib import closing
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

BACKEND_DIR = Path(__file__).resolve().parent
BRIDGE_SCRIPT = BACKEND_DIR / "bridge.py"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import collector  # noqa: E402
from source_plugins import (  # noqa: E402
    ParseResult,
    ParsedRecord,
    ReadOnlySourcePlugin,
    compute_sha256,
    list_plugins,
    register_plugin,
)


def run_bridge_cli(args: list[str], stdin_text: str | None = None) -> dict[str, Any]:
    """通过独立子进程调用 bridge.py，模拟真实跨进程重启并断言 stdout 仅为单个 JSON。"""
    cmd = [sys.executable, str(BRIDGE_SCRIPT), *args]
    proc = subprocess.run(
        cmd,
        input=stdin_text,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    if proc.returncode != 0:
        raise AssertionError(
            f"bridge.py 退出码异常: {proc.returncode}\ncmd={cmd}\nstdout={proc.stdout}\nstderr={proc.stderr}"
        )
    raw = proc.stdout.strip()
    lines = [line for line in raw.splitlines() if line.strip()]
    if len(lines) != 1:
        raise AssertionError(f"stdout 必须仅输出单个 JSON，实际:\n{proc.stdout}")
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise AssertionError(f"根节点必须是 JSON 对象，实际: {type(data)}")
    return data


def _count_db_rows(db_path: Path) -> tuple[int, int]:
    with closing(sqlite3.connect(db_path)) as conn:
        ev_cnt = conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]
        cur_cnt = conn.execute("SELECT COUNT(*) FROM file_cursors").fetchone()[0]
    return int(ev_cnt), int(cur_cnt)


def _create_mock_codex_rollout(path: Path) -> None:
    lines = [
        {
            "timestamp": "2026-12-01T10:00:00Z",
            "type": "session_meta",
            "payload": {
                "id": "mock-sess-01",
                "cwd": "/mock/workspace/alpha-game",
                "timestamp": "2026-12-01T10:00:00Z",
            },
        },
        {
            "timestamp": "2026-12-01T10:01:00Z",
            "type": "response_item",
            "payload": {
                "type": "message",
                "role": "user",
                "content": [{"type": "input_text", "text": "星露谷物语春季种植计划虚构记录"}],
            },
        },
        {
            "timestamp": "2026-12-01T10:01:30Z",
            "type": "response_item",
            "payload": {
                "type": "function_call",
                "name": "noop_tool",
                "arguments": "{}",
            },
        },
        {
            "timestamp": "2026-12-01T10:02:00Z",
            "type": "response_item",
            "payload": {
                "type": "message",
                "role": "assistant",
                "content": [{"type": "output_text", "text": "建议优先在春季第1天种草莓种子虚构回复"}],
            },
        },
    ]
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as f:
        for obj in lines:
            f.write(json.dumps(obj, ensure_ascii=False) + "\n")


def _create_mock_codex_compact(path: Path) -> None:
    lines = [
        {
            "id": "cx-compact-1",
            "source": "codex",
            "project": "beta-notes",
            "timestamp": "2026-12-02T08:00:00Z",
            "text": "空洞骑士地图探索虚构备忘",
        }
    ]
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as f:
        for obj in lines:
            f.write(json.dumps(obj, ensure_ascii=False) + "\n")


def _create_mock_antigravity_files(ag_dir: Path) -> tuple[Path, Path]:
    ag_dir.mkdir(parents=True, exist_ok=True)

    jsonl_file = ag_dir / "ag_chat.jsonl"
    jsonl_lines = [
        {
            "id": "ag-msg-1",
            "source": "antigravity",
            "project": "alpha-game",
            "timestamp": "2026-12-03T09:00:00Z",
            "role": "user",
            "parts": [{"text": "反重力虚构记录：戴森球计划产线蓝图"}],
        }
    ]
    with jsonl_file.open("w", encoding="utf-8", newline="\n") as f:
        for obj in jsonl_lines:
            f.write(json.dumps(obj, ensure_ascii=False) + "\n")

    md_file = ag_dir / "ag_notes.md"
    md_content = (
        "---\n"
        "project: gamma-thesis\n"
        "timestamp: 2026-12-04T12:00:00Z\n"
        "session_id: ag-md-01\n"
        "---\n"
        "\n"
        "## User\n"
        "土卫六毕设架构草案虚构笔记第一段\n"
        "\n"
        "## Assistant\n"
        "采用 SQLite 本地水位与原文哈希核验方案\n"
    )
    md_file.write_text(md_content, encoding="utf-8")
    return jsonl_file, md_file


class TestM2MultiSourceImport(unittest.TestCase):
    def test_incremental_import_restart_idempotency_and_partial_line(self) -> None:
        """验证两种格式增量导入、跨进程重启绝不重复、半行保护与续写增量入库。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db_path = root / "m2.db"
            codex_dir = root / "codex_export"
            ag_dir = root / "ag_export"

            rollout_file = codex_dir / "rollout-2026-12-01.jsonl"
            compact_file = codex_dir / "compact.jsonl"
            _create_mock_codex_rollout(rollout_file)
            _create_mock_codex_compact(compact_file)
            ag_jsonl, ag_md = _create_mock_antigravity_files(ag_dir)

            # 记录源文件初始指纹，验证只读插件绝不修改任何源文件
            before_hashes = {
                p: compute_sha256(p.read_bytes())
                for p in (rollout_file, compact_file, ag_jsonl, ag_md)
            }

            cfg = {
                "sources": {
                    "codex": {"enabled": True, "directories": [str(codex_dir)]},
                    "antigravity": {"enabled": True, "directories": [str(ag_dir)]},
                },
                "excluded_dirs": [],
            }

            # 1. 保存配置并回读
            save_res = run_bridge_cli(
                ["save_config", "--db", str(db_path), "--config", "-"],
                stdin_text=json.dumps(cfg, ensure_ascii=False),
            )
            self.assertTrue(save_res["ok"])
            list_res = run_bridge_cli(["list_config", "--db", str(db_path)])
            self.assertTrue(list_res["ok"])
            self.assertEqual(list_res["sources_config"]["sources"]["codex"]["directories"], [str(codex_dir)])
            plugin_names = {p["name"] for p in list_res["available_plugins"]}
            self.assertIn("codex", plugin_names)
            self.assertIn("antigravity", plugin_names)

            # 2. 首次导入（不传 --config，自动读取已保存配置）
            imp1 = run_bridge_cli(["import_sources", "--db", str(db_path)])
            self.assertTrue(imp1["ok"])
            # rollout 2条 + compact 1条 + ag_jsonl 1条 + ag_md 2节 = 6 条
            self.assertEqual(imp1["inserted"], 6)
            self.assertEqual(imp1["duplicates"], 0)
            self.assertEqual(imp1["imported_files"], 4)
            self.assertEqual(_count_db_rows(db_path), (6, 4))

            # 3. 模拟进程重启后重复导入同一目录 -> 绝不重复，全部走跳过路径
            imp2 = run_bridge_cli(["import_sources", "--db", str(db_path)])
            self.assertTrue(imp2["ok"])
            self.assertEqual(imp2["inserted"], 0)
            self.assertEqual(imp2["skipped_files"], 4)
            self.assertEqual(_count_db_rows(db_path), (6, 4))

            # 验证只读：源文件字节一字未改
            for p, h in before_hashes.items():
                self.assertEqual(compute_sha256(p.read_bytes()), h)

            # 4. Codex rollout 末尾写入半行（无换行符）-> 暂不消费
            partial_rec = {
                "timestamp": "2026-12-01T10:05:00Z",
                "type": "response_item",
                "payload": {
                    "type": "message",
                    "role": "user",
                    "content": [{"type": "input_text", "text": "秋季南瓜种植虚构增量记录"}],
                },
            }
            partial_json = json.dumps(partial_rec, ensure_ascii=False)
            with rollout_file.open("ab") as f:
                f.write(partial_json[:20].encode("utf-8"))

            imp3 = run_bridge_cli(["import_sources", "--db", str(db_path)])
            self.assertEqual(imp3["inserted"], 0)
            self.assertEqual(_count_db_rows(db_path)[0], 6)

            # 补全该行与换行符 -> 增量入库 1 条，并继承 session_meta 中的 alpha-game 项目
            with rollout_file.open("ab") as f:
                f.write((partial_json[20:] + "\n").encode("utf-8"))

            # 同时在 Markdown 末尾追加一个新章节 -> 仅新增 1 节，旧节绝不重复
            with ag_md.open("a", encoding="utf-8") as f:
                f.write("\n## User\n新增虚构追问：如何在离线环境校验 Markdown 节指纹\n")

            imp4 = run_bridge_cli(["import_sources", "--db", str(db_path)])
            self.assertTrue(imp4["ok"])
            self.assertEqual(imp4["inserted"], 2)
            self.assertEqual(_count_db_rows(db_path)[0], 8)

            # 再次重复导入 -> 0 新增
            imp5 = run_bridge_cli(["import_sources", "--db", str(db_path)])
            self.assertEqual(imp5["inserted"], 0)
            self.assertEqual(_count_db_rows(db_path)[0], 8)

            # 检索增量写入的 Codex 与 Markdown 新记录，验证都能 FOUND 且 evidence_valid=True
            q_codex = run_bridge_cli(["search", "--db", str(db_path), "--query", "秋季南瓜种植"])
            self.assertEqual(q_codex["status"], "FOUND")
            self.assertTrue(q_codex["evidence_valid"])
            self.assertIn("秋季南瓜种植", q_codex["quote"])

            q_md = run_bridge_cli(["search", "--db", str(db_path), "--query", "Markdown 节指纹"])
            self.assertEqual(q_md["status"], "FOUND")
            self.assertTrue(q_md["evidence_valid"])
            self.assertIn("Markdown 节指纹", q_md["quote"])

            # 验证 list_projects 与 timeline
            projs = run_bridge_cli(["list_projects", "--db", str(db_path)])
            self.assertTrue(projs["ok"])
            proj_map = {p["project"]: p for p in projs["projects"]}
            self.assertIn("alpha-game", proj_map)
            self.assertIn("beta-notes", proj_map)
            self.assertIn("gamma-thesis", proj_map)
            # alpha-game 包含 rollout 原2条 + 增量1条 + ag_jsonl 1条 = 4条
            self.assertEqual(proj_map["alpha-game"]["record_count"], 4)

            tl = run_bridge_cli(["timeline", "--db", str(db_path), "--project", "alpha-game", "--limit", "10"])
            self.assertTrue(tl["ok"])
            self.assertEqual(tl["total"], 4)
            self.assertEqual(len(tl["items"]), 4)
            self.assertTrue(all(item["evidence_valid"] for item in tl["items"]))
            # 验证按时间倒序（ag_jsonl 2026-12-03 排在 rollout 2026-12-01 之前）
            self.assertEqual(tl["items"][0]["source"], "antigravity")

    def test_excluded_dirs_never_imported(self) -> None:
        """验证绝对路径、相对路径和纯目录名排除规则生效，且不误伤相似前缀目录。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db_path = root / "excl.db"
            codex_dir = root / "codex"
            ag_dir = root / "ag"

            # 允许入库的文件
            allowed_codex = codex_dir / "allowed.jsonl"
            allowed_codex.parent.mkdir(parents=True, exist_ok=True)
            allowed_codex.write_text(
                json.dumps({"id": "ok-1", "text": "允许入库的公开虚构记录"}, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )

            # 相似前缀但不应被误排除的目录 private_allowed
            similar_dir = codex_dir / "private_allowed"
            similar_dir.mkdir(parents=True, exist_ok=True)
            (similar_dir / "ok.jsonl").write_text(
                json.dumps({"id": "ok-2", "text": "相似前缀目录允许入库记录"}, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )

            # 被排除目录 1：绝对路径
            secret_abs = codex_dir / "secret_zone"
            secret_abs.mkdir(parents=True, exist_ok=True)
            (secret_abs / "leak1.jsonl").write_text(
                json.dumps({"id": "leak-1", "text": "绝密令牌绝对路径不应入库"}, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )

            # 被排除目录 2：纯目录名匹配（任意层级）
            nested_private = ag_dir / "sub" / "private"
            nested_private.mkdir(parents=True, exist_ok=True)
            (nested_private / "leak2.md").write_text("## Note\n私有目录绝不应入库\n", encoding="utf-8")

            # 被排除目录 3：相对路径匹配
            rel_excl = ag_dir / "drafts" / "ignored"
            rel_excl.mkdir(parents=True, exist_ok=True)
            (rel_excl / "leak3.jsonl").write_text(
                json.dumps({"id": "leak-3", "text": "相对排除目录内容不应入库"}, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )

            cfg = {
                "sources": {
                    "codex": {"enabled": True, "directories": [str(codex_dir)]},
                    "antigravity": {"enabled": True, "directories": [str(ag_dir)]},
                },
                "excluded_dirs": [
                    str(secret_abs),
                    "private",
                    "drafts/ignored",
                ],
            }

            res = run_bridge_cli(
                ["import_sources", "--db", str(db_path), "--config", json.dumps(cfg, ensure_ascii=False)]
            )
            self.assertTrue(res["ok"])
            self.assertEqual(res["inserted"], 2)
            self.assertGreaterEqual(res["excluded_files"], 3)

            # 允许的文件能查到
            q_ok1 = run_bridge_cli(["search", "--db", str(db_path), "--query", "允许入库的公开虚构记录"])
            self.assertEqual(q_ok1["status"], "FOUND")
            q_ok2 = run_bridge_cli(["search", "--db", str(db_path), "--query", "相似前缀目录允许入库记录"])
            self.assertEqual(q_ok2["status"], "FOUND")

            # 被排除的文件绝不入库，搜不到
            for forbidden in ("绝密令牌", "私有目录绝不应入库", "相对排除目录内容"):
                q_no = run_bridge_cli(["search", "--db", str(db_path), "--query", forbidden])
                self.assertEqual(q_no["status"], "UNKNOWN")
                self.assertFalse(q_no["evidence_valid"])

    def test_clear_records_by_source_and_all_then_reimport(self) -> None:
        """验证按来源清除与一键清空全部记录及水位，清除后可完整重新导入。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db_path = root / "clear.db"
            codex_dir = root / "codex"
            ag_dir = root / "ag"

            _create_mock_codex_rollout(codex_dir / "rollout-1.jsonl")
            _create_mock_antigravity_files(ag_dir)

            cfg = {
                "sources": {
                    "codex": {"enabled": True, "directories": [str(codex_dir)]},
                    "antigravity": {"enabled": True, "directories": [str(ag_dir)]},
                },
                "excluded_dirs": [],
            }
            run_bridge_cli(
                ["import_sources", "--db", str(db_path), "--config", json.dumps(cfg, ensure_ascii=False), "--save"]
            )
            self.assertEqual(_count_db_rows(db_path), (5, 3))

            # 1. 仅清除 codex
            clr_codex = run_bridge_cli(["clear_records", "--db", str(db_path), "--source", "codex"])
            self.assertTrue(clr_codex["ok"])
            self.assertEqual(clr_codex["scope"], "codex")
            self.assertEqual(clr_codex["deleted_events"], 2)
            self.assertEqual(clr_codex["deleted_cursors"], 1)
            self.assertEqual(_count_db_rows(db_path), (3, 2))

            # codex 查不到，antigravity 仍可查
            self.assertEqual(
                run_bridge_cli(["search", "--db", str(db_path), "--query", "星露谷物语"])["status"],
                "UNKNOWN",
            )
            self.assertEqual(
                run_bridge_cli(["search", "--db", str(db_path), "--query", "戴森球计划"])["status"],
                "FOUND",
            )

            # 重新导入 -> 仅恢复 codex 的 2 条，antigravity 跳过不重复
            reimp1 = run_bridge_cli(["import_sources", "--db", str(db_path)])
            self.assertEqual(reimp1["inserted"], 2)
            self.assertEqual(reimp1["skipped_files"], 2)
            self.assertEqual(_count_db_rows(db_path), (5, 3))

            # 2. 一键清空全部
            clr_all = run_bridge_cli(["clear_records", "--db", str(db_path)])
            self.assertTrue(clr_all["ok"])
            self.assertEqual(clr_all["scope"], "all")
            self.assertEqual(clr_all["deleted_events"], 5)
            self.assertEqual(clr_all["deleted_cursors"], 3)
            self.assertEqual(_count_db_rows(db_path), (0, 0))

            # 全部清除后仍保留已保存配置，一键重新导入恢复全部 5 条
            reimp2 = run_bridge_cli(["import_sources", "--db", str(db_path)])
            self.assertEqual(reimp2["inserted"], 5)
            self.assertEqual(_count_db_rows(db_path), (5, 3))

    def test_tampered_or_missing_evidence_rejected(self) -> None:
        """验证导入后的 Codex JSONL 与 Antigravity Markdown 原文被篡改或删除时严格拒答。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db_path = root / "evidence.db"
            codex_dir = root / "codex"
            ag_dir = root / "ag"

            rollout_file = codex_dir / "rollout-ev.jsonl"
            _create_mock_codex_rollout(rollout_file)
            ag_jsonl, ag_md = _create_mock_antigravity_files(ag_dir)

            cfg = {
                "sources": {
                    "codex": {"enabled": True, "directories": [str(codex_dir)]},
                    "antigravity": {"enabled": True, "directories": [str(ag_dir)]},
                },
                "excluded_dirs": [],
            }
            run_bridge_cli(
                ["import_sources", "--db", str(db_path), "--config", json.dumps(cfg, ensure_ascii=False)]
            )

            # 篡改前均正常 FOUND
            self.assertEqual(
                run_bridge_cli(["search", "--db", str(db_path), "--query", "星露谷物语"])["status"],
                "FOUND",
            )
            self.assertEqual(
                run_bridge_cli(["search", "--db", str(db_path), "--query", "土卫六毕设架构草案"])["status"],
                "FOUND",
            )

            # 1. 篡改 Codex rollout 中某条消息 1 个字
            orig_rollout = rollout_file.read_text(encoding="utf-8")
            rollout_file.write_text(
                orig_rollout.replace("星露谷物语春季种植计划虚构记录", "星露谷物语冬季种植计划虚构记录"),
                encoding="utf-8",
            )
            res_tampered_codex = run_bridge_cli(["search", "--db", str(db_path), "--query", "星露谷物语"])
            self.assertEqual(res_tampered_codex["status"], "UNKNOWN")
            self.assertFalse(res_tampered_codex["evidence_valid"])
            self.assertIsNone(res_tampered_codex["quote"])

            # 同文件未篡改的另一条仍有效
            res_valid_codex = run_bridge_cli(["search", "--db", str(db_path), "--query", "草莓种子"])
            self.assertEqual(res_valid_codex["status"], "FOUND")
            self.assertTrue(res_valid_codex["evidence_valid"])

            # 2. 篡改 Antigravity Markdown 第一节（UTF-8 等字节替换：一 -> 九，保证第二节字节偏移不变）
            orig_md = ag_md.read_text(encoding="utf-8")
            ag_md.write_text(
                orig_md.replace("土卫六毕设架构草案虚构笔记第一段", "土卫六毕设架构草案虚构笔记第九段"),
                encoding="utf-8",
            )
            res_tampered_md = run_bridge_cli(["search", "--db", str(db_path), "--query", "土卫六毕设架构草案"])
            self.assertEqual(res_tampered_md["status"], "UNKNOWN")
            self.assertFalse(res_tampered_md["evidence_valid"])
            self.assertIsNone(res_tampered_md["quote"])

            # timeline 中对应被篡改记录必须标记 evidence_valid=False 且 quote=None
            tl = run_bridge_cli(["timeline", "--db", str(db_path), "--project", "gamma-thesis"])
            invalid_items = [it for it in tl["items"] if not it["evidence_valid"]]
            valid_items = [it for it in tl["items"] if it["evidence_valid"]]
            self.assertEqual(len(invalid_items), 1)
            self.assertIsNone(invalid_items[0]["quote"])
            self.assertEqual(len(valid_items), 1)
            self.assertIn("原文哈希核验", valid_items[0]["quote"])

            # 3. 删除 Antigravity JSONL 文件 -> 缺失证据拒答
            os.unlink(ag_jsonl)
            res_missing = run_bridge_cli(["search", "--db", str(db_path), "--query", "戴森球计划"])
            self.assertEqual(res_missing["status"], "UNKNOWN")
            self.assertFalse(res_missing["evidence_valid"])
            self.assertIsNone(res_missing["quote"])

    def test_plugin_registration_extensibility(self) -> None:
        """验证预留插件注册接口可扩展新来源（如未来 DSH / Claude Code）。"""

        class MockDSHPlugin(ReadOnlySourcePlugin):
            name = "dsh_mock"
            display_name = "DSH Mock"
            supported_extensions = (".txt",)

            def extract_records(
                self,
                file_path: Path,
                start_offset: int = 0,
                start_line: int = 0,
            ) -> ParseResult:
                abs_path = os.path.abspath(os.fspath(file_path))
                raw = file_path.read_bytes()
                text = raw.decode("utf-8").strip()
                recs = []
                if text:
                    recs.append(
                        ParsedRecord(
                            source=self.name,
                            event_id=f"{file_path.stem}:1",
                            text=text,
                            source_file=abs_path,
                            byte_start=0,
                            byte_end=len(raw),
                            raw_sha256=compute_sha256(raw),
                            line_start=1,
                            line_end=max(1, len(raw.splitlines())),
                            project="dsh-ext-proj",
                            timestamp="2026-12-05T00:00:00Z",
                            role="note",
                            plugin=self.name,
                        )
                    )
                return ParseResult(records=recs, offset=len(raw), line_number=1)

        register_plugin(MockDSHPlugin())
        self.assertIn("dsh_mock", {p["name"] for p in list_plugins()})

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db_path = root / "ext.db"
            dsh_dir = root / "dsh_export"
            dsh_dir.mkdir(parents=True, exist_ok=True)
            (dsh_dir / "note1.txt").write_text("扩展插件虚构记录验证成功", encoding="utf-8")

            res = collector.import_from_sources(
                db_path,
                sources_config={
                    "sources": {"dsh_mock": {"enabled": True, "directories": [str(dsh_dir)]}},
                    "excluded_dirs": [],
                },
            )
            self.assertTrue(res["ok"])
            self.assertEqual(res["inserted"], 1)
            trace = collector.trace_event(db_path, "dsh_mock", "note1:1")
            self.assertTrue(trace.valid)


if __name__ == "__main__":
    unittest.main(verbosity=2)
