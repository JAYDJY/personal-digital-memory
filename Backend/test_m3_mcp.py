"""M3 只读 MCP 服务、按项目授权隔离、双客户端一致性与原文防篡改端到端测试。"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

BACKEND_DIR = Path(__file__).resolve().parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import collector  # noqa: E402

BRIDGE_SCRIPT = BACKEND_DIR / "bridge.py"
MCP_SERVER_SCRIPT = BACKEND_DIR / "mcp_server.py"
PYTHON_BIN = sys.executable


class MCPStdioClient:
    """独立子进程 MCP JSON-RPC 2.0 over stdio 客户端测试封装。"""

    def __init__(self, db_path: Path, *, framing: str = "ndjson") -> None:
        self.db_path = db_path
        self.framing = framing
        self._next_id = 1
        env = dict(os.environ)
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        self.proc = subprocess.Popen(
            [PYTHON_BIN, str(MCP_SERVER_SCRIPT), "--db", str(db_path)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
        )

    def _send_raw(self, payload: dict[str, Any]) -> None:
        assert self.proc.stdin is not None
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        if self.framing == "content_length":
            header = f"Content-Length: {len(body)}\r\n\r\n".encode("ascii")
            self.proc.stdin.write(header + body)
        else:
            self.proc.stdin.write(body + b"\n")
        self.proc.stdin.flush()

    def _recv_raw(self) -> dict[str, Any]:
        assert self.proc.stdout is not None
        if self.framing == "content_length":
            header_line = self.proc.stdout.readline()
            if not header_line:
                raise RuntimeError("MCP server closed stdout unexpectedly")
            if not header_line.lower().startswith(b"content-length:"):
                raise RuntimeError(f"Expected Content-Length header, got: {header_line!r}")
            length = int(header_line.split(b":", 1)[1].strip())
            while True:
                sep = self.proc.stdout.readline()
                if not sep or sep in (b"\r\n", b"\n"):
                    break
            data = self.proc.stdout.read(length)
            return json.loads(data.decode("utf-8"))

        line = self.proc.stdout.readline()
        if not line:
            stderr_out = self.proc.stderr.read().decode("utf-8", errors="replace") if self.proc.stderr else ""
            raise RuntimeError(f"MCP server closed stdout unexpectedly. stderr={stderr_out}")
        return json.loads(line.decode("utf-8"))

    def request(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        req_id = self._next_id
        self._next_id += 1
        msg: dict[str, Any] = {
            "jsonrpc": "2.0",
            "id": req_id,
            "method": method,
        }
        if params is not None:
            msg["params"] = params
        self._send_raw(msg)
        resp = self._recv_raw()
        if resp.get("id") != req_id:
            raise AssertionError(f"Mismatched JSON-RPC id: expected {req_id}, got {resp.get('id')}")
        return resp

    def notify(self, method: str, params: dict[str, Any] | None = None) -> None:
        msg: dict[str, Any] = {
            "jsonrpc": "2.0",
            "method": method,
        }
        if params is not None:
            msg["params"] = params
        self._send_raw(msg)

    def handshake(self, client_name: str) -> dict[str, Any]:
        init_resp = self.request(
            "initialize",
            {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": client_name, "version": "1.0.0"},
            },
        )
        self.notify("notifications/initialized", {})
        return init_resp

    def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> tuple[bool, dict[str, Any], dict[str, Any]]:
        resp = self.request(
            "tools/call",
            {
                "name": name,
                "arguments": arguments or {},
            },
        )
        if "error" in resp:
            raise AssertionError(f"Unexpected JSON-RPC error for tools/call {name}: {resp['error']}")
        result = resp["result"]
        is_error = bool(result.get("isError", False))
        text_blocks = [c["text"] for c in result.get("content", []) if c.get("type") == "text"]
        parsed = json.loads(text_blocks[0]) if text_blocks else {}
        return is_error, parsed, result

    def close(self) -> None:
        try:
            if self.proc.stdin and not self.proc.stdin.closed:
                self.proc.stdin.close()
        except Exception:
            pass
        try:
            self.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait(timeout=5)
        for stream in (self.proc.stdout, self.proc.stderr):
            try:
                if stream and not stream.closed:
                    stream.close()
            except Exception:
                pass

    def __enter__(self) -> "MCPStdioClient":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()


def _run_bridge(*args: str) -> dict[str, Any]:
    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    proc = subprocess.run(
        [PYTHON_BIN, str(BRIDGE_SCRIPT), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        check=True,
    )
    return json.loads(proc.stdout)


def _seed_mock_multi_project_db(root: Path) -> tuple[Path, Path]:
    """构建仅含虚构数据的多项目多来源 SQLite 库，返回 (db_path, codex_jsonl_path)。"""
    db_path = root / "memory_m3.db"
    codex_dir = root / "mock_codex"
    ag_dir = root / "mock_antigravity"
    codex_dir.mkdir(parents=True, exist_ok=True)
    ag_dir.mkdir(parents=True, exist_ok=True)

    codex_jsonl = codex_dir / "session_m3.jsonl"
    codex_records = [
        {
            "id": "brotato-1",
            "source": "Codex",
            "project": "Brotato",
            "cwd": "/mock/workspaces/Brotato",
            "timestamp": "2026-12-20T09:00:00Z",
            "text": "土豆兄弟 Codex 虚构记录：调整第 5 波近战武器攻速参数。",
        },
        {
            "id": "lunar-1",
            "source": "Codex",
            "project": "LunarLedger",
            "cwd": "/mock/workspaces/LunarLedger",
            "timestamp": "2026-12-21T10:30:00Z",
            "text": "LunarLedger 虚构月度账单同步模块完成本地校验。",
        },
        {
            "id": "secret-1",
            "source": "Codex",
            "project": "机密账本",
            "cwd": "/mock/workspaces/SecretVault",
            "timestamp": "2026-12-22T11:00:00Z",
            "text": "机密账本虚构敏感条目：机密口令XYZ999 绝不可跨项目泄露。",
        },
    ]
    with codex_jsonl.open("w", encoding="utf-8", newline="\n") as f:
        for rec in codex_records:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")

    ag_jsonl = ag_dir / "antigravity_m3.jsonl"
    ag_records = [
        {
            "id": "brotato-2",
            "source": "Antigravity",
            "project": "土豆兄弟",
            "cwd": "/mock/workspaces/brotato-main",
            "timestamp": "2026-12-23T14:00:00Z",
            "text": "土豆兄弟 Antigravity 虚构记录：整理远程流派装备合成表。",
        },
    ]
    with ag_jsonl.open("w", encoding="utf-8", newline="\n") as f:
        for rec in ag_records:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")

    res_codex = collector.import_events(codex_jsonl, db_path)
    res_ag = collector.import_events(ag_jsonl, db_path)
    assert res_codex["inserted"] == 3
    assert res_ag["inserted"] == 1
    return db_path, codex_jsonl


class TestM3ReadOnlyMCP(unittest.TestCase):
    def test_default_mcp_config_disabled_and_bridge_actions(self) -> None:
        """验证默认 mcp_config 关闭且为空列表，以及 bridge.py 读写与状态协议。"""
        with tempfile.TemporaryDirectory() as tmp:
            db_path, _ = _seed_mock_multi_project_db(Path(tmp))

            # 1. 默认配置：enabled=False, allowed_projects=[]
            cfg_sub = _run_bridge("get_mcp_config", "--db", str(db_path))
            self.assertTrue(cfg_sub["ok"])
            self.assertFalse(cfg_sub["enabled"])
            self.assertEqual(cfg_sub["allowed_projects"], [])
            self.assertEqual(cfg_sub["mcp_config"], {"enabled": False, "allowed_projects": []})
            self.assertIn("mcpServers", cfg_sub["client_config"])
            self.assertIn("personal-digital-memory", cfg_sub["client_config"]["mcpServers"])
            server_cfg = cfg_sub["client_config"]["mcpServers"]["personal-digital-memory"]
            self.assertEqual(server_cfg["env"].get("PYTHONDONTWRITEBYTECODE"), "1")
            self.assertIn("--db", server_cfg["args"])

            # 2. --action 模式 mcp_status
            st = _run_bridge("--db", str(db_path), "--action", "mcp_status")
            self.assertTrue(st["ok"])
            self.assertFalse(st["enabled"])
            self.assertTrue(st["read_only"])
            self.assertTrue(st["server_ready"])
            self.assertEqual(
                st["tools"],
                ["memory_list_projects", "memory_search", "memory_get_evidence", "memory_timeline"],
            )

            # 3. 关闭状态下 MCP 客户端所有工具均严格拒绝
            with MCPStdioClient(db_path) as client:
                client.handshake("client-disabled-check")
                for tool_name, args in (
                    ("memory_list_projects", {}),
                    ("memory_search", {"query": "土豆兄弟"}),
                    ("memory_get_evidence", {"id": "Codex:brotato-1"}),
                    ("memory_timeline", {"project": "土豆兄弟"}),
                ):
                    is_err, data, _ = client.call_tool(tool_name, args)
                    self.assertTrue(is_err, f"关闭状态下 {tool_name} 必须返回 isError=True")
                    self.assertEqual(data.get("error_code"), "MCP_DISABLED")
                    self.assertIsNone(data.get("quote"))

            # 4. 通过 --action save_mcp_config 持久化保存并复读
            saved = _run_bridge(
                "--db",
                str(db_path),
                "--action",
                "save_mcp_config",
                "--payload",
                json.dumps({"enabled": True, "allowed_projects": ["土豆兄弟", "LunarLedger"]}, ensure_ascii=False),
            )
            self.assertTrue(saved["ok"])
            self.assertTrue(saved["enabled"])
            self.assertEqual(saved["allowed_projects"], ["土豆兄弟", "LunarLedger"])

            reloaded = _run_bridge("--db", str(db_path), "--action", "get_mcp_config")
            self.assertTrue(reloaded["enabled"])
            self.assertEqual(reloaded["allowed_projects"], ["土豆兄弟", "LunarLedger"])

    def test_protocol_handshake_ping_readonly_tools_and_content_length_framing(self) -> None:
        """验证标准 JSON-RPC 2.0 握手、ping、仅暴露四个只读工具以及 Content-Length 帧兼容。"""
        with tempfile.TemporaryDirectory() as tmp:
            db_path, _ = _seed_mock_multi_project_db(Path(tmp))
            collector.save_mcp_config(db_path, {"enabled": True, "allowed_projects": ["LunarLedger"]})

            for framing in ("ndjson", "content_length"):
                with MCPStdioClient(db_path, framing=framing) as client:
                    init_resp = client.handshake(f"proto-client-{framing}")
                    self.assertIn("result", init_resp)
                    self.assertEqual(init_resp["result"]["protocolVersion"], "2024-11-05")
                    self.assertIn("tools", init_resp["result"]["capabilities"])

                    ping_resp = client.request("ping")
                    self.assertEqual(ping_resp["result"], {})

                    tools_resp = client.request("tools/list")
                    tools = tools_resp["result"]["tools"]
                    names = [t["name"] for t in tools]
                    self.assertEqual(
                        names,
                        ["memory_list_projects", "memory_search", "memory_get_evidence", "memory_timeline"],
                    )
                    for tool in tools:
                        ann = tool.get("annotations", {})
                        self.assertTrue(ann.get("readOnlyHint"), f"{tool['name']} 必须标记只读")
                        self.assertFalse(ann.get("destructiveHint", True), f"{tool['name']} 必须标记非破坏性")

                    # 尝试调用不存在的写/删工具 -> 严格 JSON-RPC 错误
                    bad_tool = client.request(
                        "tools/call",
                        {"name": "memory_delete_all", "arguments": {}},
                    )
                    self.assertIn("error", bad_tool)
                    self.assertEqual(bad_tool["error"]["code"], -32602)

                    # 未知方法 -> -32601
                    bad_method = client.request("resources/write", {})
                    self.assertIn("error", bad_method)
                    self.assertEqual(bad_method["error"]["code"], -32601)

    def test_dual_clients_concurrent_consistency_and_evidence_trace(self) -> None:
        """并发启动两个独立 MCP 客户端进程连接同一库，验证检索、证据与时间线完全一致。"""
        with tempfile.TemporaryDirectory() as tmp:
            db_path, _ = _seed_mock_multi_project_db(Path(tmp))
            collector.save_mcp_config(
                db_path,
                {"enabled": True, "allowed_projects": ["土豆兄弟", "LunarLedger"]},
            )

            with MCPStdioClient(db_path) as client_a, MCPStdioClient(db_path) as client_b:
                client_a.handshake("Client-A")
                client_b.handshake("Client-B")

                # 1. memory_list_projects：两客户端结果完全一致，且绝对不含未授权项目「机密账本」
                err_a, proj_a, _ = client_a.call_tool("memory_list_projects", {})
                err_b, proj_b, _ = client_b.call_tool("memory_list_projects", {})
                self.assertFalse(err_a)
                self.assertFalse(err_b)
                self.assertEqual(proj_a, proj_b)
                listed_names = {p["project"] for p in proj_a["projects"]}
                self.assertIn("土豆兄弟", listed_names)
                self.assertIn("LunarLedger", listed_names)
                self.assertNotIn("机密账本", listed_names)

                # 2. 跨来源项目检索触发 ASK（不泄露正文），两客户端完全一致
                err_a, ask_a, _ = client_a.call_tool("memory_search", {"query": "土豆兄弟"})
                err_b, ask_b, _ = client_b.call_tool("memory_search", {"query": "土豆兄弟"})
                self.assertFalse(err_a)
                self.assertFalse(err_b)
                self.assertEqual(ask_a, ask_b)
                self.assertEqual(ask_a["status"], "ASK")
                self.assertEqual(set(ask_a["ids"]), {"Codex:brotato-1", "Antigravity:brotato-2"})
                self.assertIsNone(ask_a["quote"])
                self.assertNotIn("近战武器", ask_a["question"])
                self.assertNotIn("合成表", ask_a["question"])

                # 3. 按 id 复核 FOUND + memory_get_evidence 校验字节范围与 SHA-256，两客户端完全一致
                err_a, found_a, _ = client_a.call_tool("memory_search", {"id": "Codex:brotato-1"})
                err_b, found_b, _ = client_b.call_tool("memory_search", {"id": "Codex:brotato-1"})
                self.assertFalse(err_a)
                self.assertFalse(err_b)
                self.assertEqual(found_a, found_b)
                self.assertEqual(found_a["status"], "FOUND")
                self.assertTrue(found_a["evidence_valid"])
                self.assertIn("攻速参数", found_a["quote"])
                self.assertEqual(found_a["project"], "土豆兄弟")
                self.assertIsNotNone(found_a["timestamp"])

                err_a, ev_a, _ = client_a.call_tool("memory_get_evidence", {"id": "Codex:brotato-1"})
                err_b, ev_b, _ = client_b.call_tool("memory_get_evidence", {"id": "Codex:brotato-1"})
                self.assertFalse(err_a)
                self.assertFalse(err_b)
                self.assertEqual(ev_a, ev_b)
                self.assertTrue(ev_a["evidence_valid"])
                self.assertEqual(ev_a["quote"], found_a["quote"])
                self.assertIsNotNone(ev_a["sha256"])

                # 4. 单条已授权项目直出 FOUND，两客户端完全一致
                err_a, lunar_a, _ = client_a.call_tool("memory_search", {"query": "LunarLedger"})
                err_b, lunar_b, _ = client_b.call_tool("memory_search", {"query": "LunarLedger"})
                self.assertFalse(err_a)
                self.assertFalse(err_b)
                self.assertEqual(lunar_a, lunar_b)
                self.assertEqual(lunar_a["status"], "FOUND")
                self.assertTrue(lunar_a["evidence_valid"])
                self.assertIn("月度账单同步", lunar_a["quote"])

                # 5. 正/倒序时间线，两客户端完全一致
                for order, expected_first in (("desc", "Antigravity:brotato-2"), ("asc", "Codex:brotato-1")):
                    err_a, tl_a, _ = client_a.call_tool("memory_timeline", {"project": "土豆兄弟", "order": order})
                    err_b, tl_b, _ = client_b.call_tool("memory_timeline", {"project": "土豆兄弟", "order": order})
                    self.assertFalse(err_a)
                    self.assertFalse(err_b)
                    self.assertEqual(tl_a, tl_b)
                    self.assertEqual(len(tl_a["items"]), 2)
                    self.assertEqual(tl_a["items"][0]["id"], expected_first)
                    self.assertTrue(all(item["evidence_valid"] for item in tl_a["items"]))

    def test_strict_project_isolation_no_fallback_and_live_revoke(self) -> None:
        """验证查询未授权项目、通配符绕过、无 project 检索敏感词及实时关闭开关时严格拒绝且零泄漏。"""
        with tempfile.TemporaryDirectory() as tmp:
            db_path, _ = _seed_mock_multi_project_db(Path(tmp))
            collector.save_mcp_config(db_path, {"enabled": True, "allowed_projects": ["LunarLedger"]})

            with MCPStdioClient(db_path) as client_a, MCPStdioClient(db_path) as client_b:
                client_a.handshake("Client-Iso-A")
                client_b.handshake("Client-Iso-B")

                # 1. 显式查询未授权项目 -> 严格拒绝且不回退全库
                for client in (client_a, client_b):
                    is_err, res, _ = client.call_tool(
                        "memory_search",
                        {"query": "机密口令XYZ999", "project": "机密账本"},
                    )
                    self.assertTrue(is_err)
                    self.assertEqual(res["error_code"], "PROJECT_NOT_AUTHORIZED")
                    self.assertEqual(res["status"], "UNKNOWN")
                    self.assertEqual(res["ids"], [])
                    self.assertIsNone(res["quote"])

                # 2. 不传 project 直接搜索未授权项目敏感词 -> 返回 UNKNOWN，零泄漏
                for client in (client_a, client_b):
                    is_err, res, _ = client.call_tool("memory_search", {"query": "机密口令XYZ999"})
                    self.assertFalse(is_err)
                    self.assertEqual(res["status"], "UNKNOWN")
                    self.assertEqual(res["ids"], [])
                    self.assertIsNone(res["quote"])
                    self.assertFalse(res["evidence_valid"])
                    self.assertNotIn("XYZ999", json.dumps(res, ensure_ascii=False))

                # 3. 通配符 project="all" / "*" 绕过尝试 -> 严格拒绝
                for bad_proj in ("all", "*", "全部项目"):
                    is_err, res, _ = client_a.call_tool("memory_search", {"query": "LunarLedger", "project": bad_proj})
                    self.assertTrue(is_err)
                    self.assertEqual(res["error_code"], "PROJECT_NOT_AUTHORIZED")

                    is_err_tl, res_tl, _ = client_b.call_tool("memory_timeline", {"project": bad_proj})
                    self.assertTrue(is_err_tl)
                    self.assertEqual(res_tl["error_code"], "PROJECT_NOT_AUTHORIZED")
                    self.assertEqual(res_tl["items"], [])

                # 4. 直接按 id 读取未授权记录原文 -> 严格拒绝
                for client in (client_a, client_b):
                    is_err, ev, _ = client.call_tool("memory_get_evidence", {"id": "Codex:secret-1"})
                    self.assertTrue(is_err)
                    self.assertEqual(ev["error_code"], "PROJECT_NOT_AUTHORIZED")
                    self.assertIsNone(ev["quote"])
                    self.assertFalse(ev["evidence_valid"])

                    is_err_s, sr, _ = client.call_tool("memory_search", {"id": "Codex:secret-1"})
                    self.assertTrue(is_err_s)
                    self.assertEqual(sr["error_code"], "PROJECT_NOT_AUTHORIZED")
                    self.assertIsNone(sr["quote"])

                # 5. 查询未授权项目时间线 / 省略 project -> 严格拒绝
                is_err, tl_unauth, _ = client_a.call_tool("memory_timeline", {"project": "土豆兄弟"})
                self.assertTrue(is_err)
                self.assertEqual(tl_unauth["error_code"], "PROJECT_NOT_AUTHORIZED")
                self.assertEqual(tl_unauth["items"], [])

                is_err, tl_missing, _ = client_b.call_tool("memory_timeline", {})
                self.assertTrue(is_err)
                self.assertEqual(tl_missing["error_code"], "PROJECT_REQUIRED")
                self.assertEqual(tl_missing["items"], [])

                # 6. 实时关闭 MCP 总开关（不重启客户端进程），两客户端立刻拒答
                _run_bridge(
                    "save_mcp_config",
                    "--db",
                    str(db_path),
                    "--config",
                    json.dumps({"enabled": False, "allowed_projects": ["LunarLedger"]}, ensure_ascii=False),
                )
                for client in (client_a, client_b):
                    is_err, res, _ = client.call_tool("memory_search", {"query": "LunarLedger"})
                    self.assertTrue(is_err)
                    self.assertEqual(res["error_code"], "MCP_DISABLED")
                    self.assertIsNone(res["quote"])

    def test_tampered_evidence_rejected_by_both_clients(self) -> None:
        """篡改原始证据文件后，两个独立 MCP 客户端均严格拒答（evidence_valid=False, quote=None）。"""
        with tempfile.TemporaryDirectory() as tmp:
            db_path, codex_jsonl = _seed_mock_multi_project_db(Path(tmp))
            collector.save_mcp_config(db_path, {"enabled": True, "allowed_projects": ["土豆兄弟"]})

            with MCPStdioClient(db_path) as client_a, MCPStdioClient(db_path) as client_b:
                client_a.handshake("Client-Tamper-A")
                client_b.handshake("Client-Tamper-B")

                # 篡改前：两客户端均校验通过
                _, pre_a, _ = client_a.call_tool("memory_get_evidence", {"id": "Codex:brotato-1"})
                _, pre_b, _ = client_b.call_tool("memory_get_evidence", {"id": "Codex:brotato-1"})
                self.assertTrue(pre_a["evidence_valid"])
                self.assertEqual(pre_a, pre_b)

                # 篡改原始 JSONL 文件中的第一个字（保持总长度或改变字节均触发 SHA-256 校验失败）
                original_text = codex_jsonl.read_text(encoding="utf-8")
                tampered_text = original_text.replace("攻速参数", "暴击参数", 1)
                self.assertNotEqual(original_text, tampered_text)
                codex_jsonl.write_text(tampered_text, encoding="utf-8")

                # 篡改后：两客户端 memory_get_evidence 均严格拒答
                for client in (client_a, client_b):
                    _, ev, _ = client.call_tool("memory_get_evidence", {"id": "Codex:brotato-1"})
                    self.assertFalse(ev["evidence_valid"])
                    self.assertIsNone(ev["quote"])
                    self.assertEqual(ev["status"], "content_changed")

                    # memory_search 按 id 复核亦严格拒答，返回 UNKNOWN 且不泄露被改原文
                    _, sr, _ = client.call_tool("memory_search", {"id": "Codex:brotato-1"})
                    self.assertEqual(sr["status"], "UNKNOWN")
                    self.assertFalse(sr["evidence_valid"])
                    self.assertIsNone(sr["quote"])
                    self.assertEqual(sr["ids"], [])

                    # memory_timeline 中该条记录标记失效且 quote 为 None，未篡改条目仍有效
                    _, tl, _ = client.call_tool("memory_timeline", {"project": "土豆兄弟"})
                    by_id = {item["id"]: item for item in tl["items"]}
                    self.assertFalse(by_id["Codex:brotato-1"]["evidence_valid"])
                    self.assertIsNone(by_id["Codex:brotato-1"]["quote"])
                    self.assertTrue(by_id["Antigravity:brotato-2"]["evidence_valid"])
                    self.assertIsNotNone(by_id["Antigravity:brotato-2"]["quote"])


if __name__ == "__main__":
    unittest.main()
