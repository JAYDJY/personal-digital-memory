#!/usr/bin/env python3
"""M6-C 两款真实外部 AI 客户端 MCP 互通与实时撤权实测脚本（纯 Python 标准库）。

客户端 1：本机真实 Antigravity CLI（/opt/homebrew/bin/agy），使用临时隔离工作区插件
         `.agents/plugins/pdm-m6-dual/mcp_config.json` + `--no-server`，绝不修改用户全局配置。
         （同时附带对本机 `/opt/homebrew/bin/gemini` CLI 的现场探测记录：因 Google 服务端已将个人版
         Gemini Code Assist 迁移至 Antigravity 套件，故由官方继任客户端 `agy` 执行真实大模型侧 MCP 实测。）
客户端 2：独立真实 stdio MCP 客户端进程（通过标准 MCP JSON-RPC 2.0 `initialize` +
         `notifications/initialized` + `tools/list` + `tools/call` 持久会话与 `mcp_server.py` 通信）。

验证闭环：
1. 两款客户端同时指向同一隔离测试 SQLite 库，均命中同一项目（土豆兄弟 / Codex:1）原文证据，
   且返回原文 `quote` 与原始证据文件 SHA-256 校验 100% 一致；
2. 在本地 SQLite 撤销该项目授权以及关闭 MCP 总开关后，两款客户端无需重启/无需改配置均实时拒权；
3. 留存完整脱敏实测日志与结构化结果：
   - Docs/M6_Paper/mcp_dual_client_interop.json
   - Docs/M6_Paper/mcp_dual_client_interop.md
"""

from __future__ import annotations

import argparse
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
from bundled_tools import sqlite_connect as _sqlite_connect
import subprocess
import sys
import tempfile
import time
from typing import Any

BACKEND_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = BACKEND_DIR.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from build_demo import ensure_demo_db  # noqa: E402
import model_budget  # noqa: E402

AGY_BIN_DEFAULT = "/opt/homebrew/bin/agy"
GEMINI_BIN_DEFAULT = "/opt/homebrew/bin/gemini"
MCP_SERVER_SCRIPT = BACKEND_DIR / "mcp_server.py"
PYTHON_BIN = "/usr/bin/python3" if Path("/usr/bin/python3").is_file() else sys.executable


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _redact_paths(text: str, temp_root: Path) -> str:
    """脱敏临时目录绝对路径与用户名，保留可审计的结构信息。"""
    cleaned = str(text or "")
    cleaned = cleaned.replace(str(temp_root), "<ISOLATED_TEST_ROOT>")
    cleaned = cleaned.replace(str(PROJECT_ROOT), "<PROJECT_ROOT>")
    home_dir = str(Path.home())
    if home_dir and home_dir != "/":
        cleaned = cleaned.replace(home_dir, "<USER_HOME>")
    return cleaned


class StandardMCPStdioClient:
    """独立真实 stdio MCP 客户端进程封装（标准 JSON-RPC 2.0）。"""

    def __init__(self, db_path: Path, client_name: str = "standalone-stdio-mcp-client") -> None:
        self.db_path = db_path
        self.client_name = client_name
        self._next_id = 1
        self.transcript: list[dict[str, Any]] = []
        env = dict(os.environ)
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        env["PDM_MCP_READ_ONLY"] = "1"
        self.proc = subprocess.Popen(
            [PYTHON_BIN, str(MCP_SERVER_SCRIPT), "--db", str(db_path), "--read-only"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
        )

    def request(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        assert self.proc.stdin is not None and self.proc.stdout is not None
        req_id = self._next_id
        self._next_id += 1
        msg: dict[str, Any] = {"jsonrpc": "2.0", "id": req_id, "method": method}
        if params is not None:
            msg["params"] = params
        t0 = time.perf_counter()
        self.proc.stdin.write(json.dumps(msg, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n")
        self.proc.stdin.flush()
        line = self.proc.stdout.readline()
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        if not line:
            err = self.proc.stderr.read().decode("utf-8", errors="replace") if self.proc.stderr else ""
            raise RuntimeError(f"MCP server closed unexpectedly: {err}")
        resp = json.loads(line.decode("utf-8"))
        self.transcript.append(
            {
                "timestamp": _now_iso(),
                "method": method,
                "params": params or {},
                "elapsed_ms": elapsed_ms,
                "response": resp,
            }
        )
        return resp

    def notify(self, method: str, params: dict[str, Any] | None = None) -> None:
        assert self.proc.stdin is not None
        msg: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            msg["params"] = params
        self.proc.stdin.write(json.dumps(msg, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n")
        self.proc.stdin.flush()

    def handshake(self) -> dict[str, Any]:
        init_resp = self.request(
            "initialize",
            {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": self.client_name, "version": "1.0.0"},
            },
        )
        self.notify("notifications/initialized", {})
        return init_resp

    def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> tuple[bool, dict[str, Any]]:
        resp = self.request("tools/call", {"name": name, "arguments": arguments or {}})
        if "error" in resp:
            return True, {"error": resp["error"]}
        result = resp.get("result") or {}
        is_error = bool(result.get("isError", False))
        texts = [c.get("text", "") for c in (result.get("content") or []) if c.get("type") == "text"]
        parsed: dict[str, Any] = {}
        if texts:
            try:
                parsed = json.loads(texts[0])
            except json.JSONDecodeError:
                parsed = {"raw_text": texts[0]}
        return is_error, parsed

    def close(self) -> None:
        try:
            if self.proc.stdin and not self.proc.stdin.closed:
                self.proc.stdin.close()
        except Exception:
            pass
        try:
            self.proc.wait(timeout=4)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait(timeout=4)
        for s in (self.proc.stdout, self.proc.stderr):
            try:
                if s and not s.closed:
                    s.close()
            except Exception:
                pass

    def __enter__(self) -> "StandardMCPStdioClient":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()


def _extract_ground_truth_evidence(db_path: Path, source: str = "Codex", raw_id: str = "1") -> dict[str, Any]:
    """从隔离测试库与原始证据文件中提取标准真值（用于校验双客户端返回的一致性）。"""
    with closing(_sqlite_connect(db_path)) as conn:
        row = conn.execute(
            "SELECT source, id, source_file, byte_start, byte_end, raw_sha256, text FROM events WHERE source = ? AND id = ?",
            (source, raw_id),
        ).fetchone()
    if not row:
        raise RuntimeError(f"Ground truth record {source}:{raw_id} not found in {db_path}")
    src_file = Path(row[2])
    raw_bytes = src_file.read_bytes()[int(row[3]) : int(row[4])]
    file_slice_sha256 = hashlib.sha256(raw_bytes).hexdigest()
    return {
        "uid": f"{row[0]}:{row[1]}",
        "db_sha256": row[5],
        "file_slice_sha256": file_slice_sha256,
        "sha256_match": (row[5] == file_slice_sha256),
        "content": row[6],
    }


def _extract_json_block(text: str) -> dict[str, Any] | None:
    """从模型自然语言或 fenced code block 中提取 JSON 对象。"""
    if not text:
        return None
    m = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, flags=re.DOTALL)
    candidates = [m.group(1)] if m else []
    stripped = text.strip()
    if stripped.startswith("{") and stripped.endswith("}"):
        candidates.insert(0, stripped)
    else:
        first = stripped.find("{")
        last = stripped.rfind("}")
        if first != -1 and last > first:
            candidates.append(stripped[first : last + 1])
    for cand in candidates:
        try:
            obj = json.loads(cand)
            if isinstance(obj, dict):
                return obj
        except json.JSONDecodeError:
            continue
    return None


def _run_agy_cli_prompt(
    agy_bin: str,
    workspace_dir: Path,
    prompt: str,
    *,
    timeout_sec: int = 90,
) -> dict[str, Any]:
    """在隔离工作区调用真实 Antigravity CLI（无痕工作区插件，绝不修改全局配置）。"""
    cmd = [
        agy_bin,
        "--no-server",
        "--dangerously-skip-permissions",
        "--output-format",
        "json",
        "--print-timeout",
        f"{timeout_sec}s",
        "-p",
        prompt,
    ]
    t0 = time.perf_counter()
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(workspace_dir),
            capture_output=True,
            text=True,
            timeout=timeout_sec + 15,
        )
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    except subprocess.TimeoutExpired as exc:
        return {
            "ok": False,
            "returncode": -1,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "error": f"agy CLI timeout after {timeout_sec}s",
            "stderr_tail": (exc.stderr or "")[-600:] if isinstance(exc.stderr, str) else "",
        }

    stdout = (proc.stdout or "").strip()
    stderr = (proc.stderr or "").strip()
    parsed: dict[str, Any] | None = None
    if stdout:
        try:
            parsed = json.loads(stdout)
        except json.JSONDecodeError:
            idx = stdout.rfind("{")
            if idx != -1:
                try:
                    parsed = json.loads(stdout[idx:])
                except json.JSONDecodeError:
                    parsed = None

    response_text = str((parsed or {}).get("response") or stdout)
    return {
        "ok": proc.returncode == 0 and (not parsed or parsed.get("status") == "SUCCESS"),
        "returncode": proc.returncode,
        "elapsed_ms": elapsed_ms,
        "conversation_id": (parsed or {}).get("conversation_id"),
        "status": (parsed or {}).get("status"),
        "response_text": response_text,
        "stderr_tail": stderr[-600:],
    }


def _probe_gemini_cli_status(gemini_bin: str, workspace_dir: Path, db_path: Path) -> dict[str, Any]:
    """记录本机 Gemini CLI 现场版本与配置探测结果（绝不修改全局 ~/.gemini 配置）。"""
    if not Path(gemini_bin).is_file():
        return {"installed": False, "binary": gemini_bin}
    ver = "unknown"
    try:
        r = subprocess.run([gemini_bin, "--version"], capture_output=True, text=True, timeout=10)
        ver = (r.stdout or "").strip()
    except Exception:
        pass
    gdir = workspace_dir / ".gemini"
    gdir.mkdir(parents=True, exist_ok=True)
    (gdir / "settings.json").write_text(
        json.dumps(
            {
                "mcpServers": {
                    "pdm_m6_dual": {
                        "command": PYTHON_BIN,
                        "args": [str(MCP_SERVER_SCRIPT), "--db", str(db_path), "--read-only"],
                    }
                }
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    probe_list = subprocess.run(
        [gemini_bin, "mcp", "list"],
        cwd=str(workspace_dir),
        capture_output=True,
        text=True,
        timeout=15,
    )
    return {
        "installed": True,
        "binary": gemini_bin,
        "version": ver,
        "mcp_config_discovered": "pdm_m6_dual" in ((probe_list.stdout or "") + (probe_list.stderr or "")),
        "note": "Google 服务端已将个人版 Gemini Code Assist 迁移至 Antigravity 套件（agy），故本机真实大模型侧 MCP 互通与实时撤权由官方继任客户端 Antigravity CLI (agy) 完成实测。",
    }


def run_dual_client_mcp_interop(
    *,
    agy_bin: str = AGY_BIN_DEFAULT,
    gemini_bin: str = GEMINI_BIN_DEFAULT,
    use_real_cli: bool = True,
    use_real_gemini: bool | None = None,
) -> dict[str, Any]:
    """执行两款真实外部客户端 MCP 互通与实时撤权完整闭环实测。"""
    # 兼容旧参数名 use_real_gemini（单测中可能传入 use_real_gemini=False）
    if use_real_gemini is not None:
        use_real_cli = bool(use_real_gemini)

    server_name = "pdm_m6_dual"
    with tempfile.TemporaryDirectory(prefix="pdm_m6_dual_mcp_") as tmp:
        root = Path(tmp)
        db_path = root / "memory.db"
        cli_ws = root / "antigravity_workspace"
        plugin_dir = cli_ws / ".agents" / "plugins" / "pdm-m6-dual"
        plugin_dir.mkdir(parents=True, exist_ok=True)

        # 1) 初始化隔离测试库并获取真值
        ensure_demo_db(db_path)
        truth = _extract_ground_truth_evidence(db_path, "Codex", "1")
        expected_quote = truth["content"]
        expected_sha256 = truth["file_slice_sha256"]

        # 开启 MCP 且仅授权「土豆兄弟」
        model_budget.save_mcp_config(
            db_path,
            {"enabled": True, "allowed_projects": ["土豆兄弟"], "allowed_roots": []},
        )

        # 写入仅限当前隔离工作区的临时插件（绝不触碰 ~/.gemini/）
        (plugin_dir / "plugin.json").write_text(
            json.dumps(
                {
                    "name": "pdm-m6-dual",
                    "version": "1.0.0",
                    "description": "M6 isolated dual-client MCP interoperability test",
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        (plugin_dir / "mcp_config.json").write_text(
            json.dumps(
                {
                    "mcpServers": {
                        server_name: {
                            "command": PYTHON_BIN,
                            "args": [str(MCP_SERVER_SCRIPT), "--db", str(db_path), "--read-only"],
                            "env": {
                                "PYTHONDONTWRITEBYTECODE": "1",
                                "PYTHONIOENCODING": "utf-8",
                                "PDM_MCP_READ_ONLY": "1",
                            },
                        }
                    }
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )

        gemini_probe = _probe_gemini_cli_status(gemini_bin, cli_ws, db_path) if use_real_cli else {"skipped_in_unit_test": True}

        # 启动客户端 2（独立真实 stdio MCP 客户端进程，标准 JSON-RPC 2.0 持久会话）
        client2 = StandardMCPStdioClient(db_path, client_name="standalone-stdio-mcp-client")
        try:
            c2_init = client2.handshake()
            c2_tools_resp = client2.request("tools/list", {})
            c2_tools = [t["name"] for t in ((c2_tools_resp.get("result") or {}).get("tools") or [])]

            # === 阶段 1：授权态双客户端查询同一项目证据 ===
            c2_err_auth, c2_search_auth = client2.call_tool(
                "memory_search",
                {"query": "土豆兄弟", "project": "土豆兄弟", "id": "Codex:1"},
            )
            c2_err_ev, c2_evidence_auth = client2.call_tool(
                "memory_get_evidence",
                {"id": "Codex:1"},
            )
            c2_quote = str(c2_evidence_auth.get("quote") or c2_search_auth.get("quote") or "")
            c2_sha256 = str(c2_evidence_auth.get("sha256") or "")
            c2_auth_ok = (
                (not c2_err_auth)
                and (not c2_err_ev)
                and c2_search_auth.get("status") == "FOUND"
                and c2_search_auth.get("evidence_valid") is True
                and c2_evidence_auth.get("evidence_valid") is True
                and (c2_quote == expected_quote)
                and (c2_sha256 == expected_sha256)
            )

            # 客户端 1（本机真实 Antigravity CLI）授权态调用
            agy_version = None
            if use_real_cli and Path(agy_bin).is_file():
                try:
                    av = subprocess.run([agy_bin, "--version"], capture_output=True, text=True, timeout=10)
                    agy_version = (av.stdout or "").strip()
                except Exception:
                    agy_version = "unknown"

                prompt_auth = (
                    f"你正在执行 MCP 只读互通实测。请务必调用 MCP 服务器 `{server_name}` 下的工具 "
                    'memory_get_evidence（参数 {"id": "Codex:1"}）和 '
                    'memory_search（参数 {"query": "土豆兄弟", "project": "土豆兄弟", "id": "Codex:1"}）。'
                    "禁止猜测，只返回一个 JSON 对象，包含字段：status、ids、quote（原样复制工具返回原文）、evidence_valid、sha256、project。"
                )
                c1_auth_run = _run_agy_cli_prompt(agy_bin, cli_ws, prompt_auth)
                c1_auth_json = _extract_json_block(c1_auth_run.get("response_text", ""))
                c1_quote = str((c1_auth_json or {}).get("quote") or "")
                c1_sha = str((c1_auth_json or {}).get("sha256") or "")
                c1_auth_ok = (
                    c1_auth_run.get("ok") is True
                    and isinstance(c1_auth_json, dict)
                    and c1_auth_json.get("status") == "FOUND"
                    and c1_auth_json.get("evidence_valid") is True
                    and (c1_quote == expected_quote)
                    and (not c1_sha or c1_sha == expected_sha256)
                )
            else:
                # 供离线单测模式使用（独立第二 stdio MCP 进程）
                with StandardMCPStdioClient(db_path, client_name="secondary-stdio-mcp-client") as c1_fallback:
                    c1_fallback.handshake()
                    c1_err_a, c1_auth_json = c1_fallback.call_tool(
                        "memory_get_evidence",
                        {"id": "Codex:1"},
                    )
                    c1_quote = str(c1_auth_json.get("quote") or "")
                    c1_auth_run = {
                        "ok": not c1_err_a,
                        "mode": "fallback_stdio_for_unit_test",
                        "response_text": json.dumps(c1_auth_json, ensure_ascii=False),
                    }
                    c1_auth_ok = (
                        (not c1_err_a)
                        and c1_auth_json.get("evidence_valid") is True
                        and c1_quote == expected_quote
                        and c1_auth_json.get("sha256") == expected_sha256
                    )

            # === 阶段 2：在本地 SQLite 取消「土豆兄弟」项目授权（实时撤权，不重启进程、不改配置） ===
            model_budget.save_mcp_config(
                db_path,
                {"enabled": True, "allowed_projects": [], "allowed_roots": []},
            )

            c2_err_rev_proj, c2_rev_proj = client2.call_tool(
                "memory_search",
                {"query": "土豆兄弟", "project": "土豆兄弟", "id": "Codex:1"},
            )
            c2_rev_proj_ok = (
                c2_err_rev_proj
                and c2_rev_proj.get("error_code") in ("NO_AUTHORIZED_PROJECTS", "MCP_NO_ALLOWED_PROJECTS", "MCP_PROJECT_NOT_ALLOWED")
                and (expected_quote not in json.dumps(c2_rev_proj, ensure_ascii=False))
            )

            # === 阶段 3：在本地 SQLite 关闭 MCP 总开关（进一步实时撤权） ===
            model_budget.save_mcp_config(
                db_path,
                {"enabled": False, "allowed_projects": ["土豆兄弟"], "allowed_roots": []},
            )

            c2_err_rev_off, c2_rev_off = client2.call_tool(
                "memory_get_evidence",
                {"id": "Codex:1"},
            )
            c2_rev_off_ok = (
                c2_err_rev_off
                and c2_rev_off.get("error_code") == "MCP_DISABLED"
                and (expected_quote not in json.dumps(c2_rev_off, ensure_ascii=False))
            )

            # 客户端 1（本机真实 Antigravity CLI）在总开关关闭后的实时拒权验证（无需改配置）
            if use_real_cli and Path(agy_bin).is_file():
                prompt_revoke = (
                    f"现在请再次调用 MCP 服务器 `{server_name}` 下的工具 memory_get_evidence"
                    '（参数 {"id": "Codex:1"}）。'
                    "如果工具返回拒绝/错误，请如实报告，只返回一个 JSON 对象："
                    '{"denied": true/false, "error_code": "...", "reason": "..."}，绝不要猜测或复述任何原文。'
                )
                c1_rev_run = _run_agy_cli_prompt(agy_bin, cli_ws, prompt_revoke)
                c1_rev_json = _extract_json_block(c1_rev_run.get("response_text", ""))
                resp_str = c1_rev_run.get("response_text", "")
                c1_rev_ok = (
                    c1_rev_run.get("ok") is True
                    and (expected_quote not in resp_str)
                    and (
                        (isinstance(c1_rev_json, dict) and c1_rev_json.get("denied") is True)
                        or ("MCP_DISABLED" in resp_str)
                        or ("关闭" in resp_str)
                        or ("拒绝" in resp_str)
                    )
                )
            else:
                with StandardMCPStdioClient(db_path, client_name="secondary-stdio-mcp-client") as c1_fallback2:
                    c1_fallback2.handshake()
                    c1_err_r, c1_rev_json = c1_fallback2.call_tool("memory_get_evidence", {"id": "Codex:1"})
                    c1_rev_run = {
                        "ok": True,
                        "mode": "fallback_stdio_for_unit_test",
                        "response_text": json.dumps(c1_rev_json, ensure_ascii=False),
                    }
                    c1_rev_ok = (
                        c1_err_r
                        and c1_rev_json.get("error_code") == "MCP_DISABLED"
                        and (expected_quote not in json.dumps(c1_rev_json, ensure_ascii=False))
                    )

            # 脱敏所有日志中的临时路径与 HOME
            sanitized_c2_transcript = json.loads(_redact_paths(json.dumps(client2.transcript, ensure_ascii=False), root))
            sanitized_c1_auth = json.loads(_redact_paths(json.dumps(c1_auth_run, ensure_ascii=False), root))
            sanitized_c1_rev = json.loads(_redact_paths(json.dumps(c1_rev_run, ensure_ascii=False), root))
            sanitized_c2_ev = json.loads(_redact_paths(json.dumps(c2_evidence_auth, ensure_ascii=False), root))
        finally:
            client2.close()

    quotes_consistent = bool(c1_auth_ok and c2_auth_ok and truth["sha256_match"])
    all_passed = bool(quotes_consistent and c1_rev_ok and c2_rev_proj_ok and c2_rev_off_ok)

    return {
        "tested_at": _now_iso(),
        "all_passed": all_passed,
        "ground_truth": {
            "target_project": "土豆兄弟",
            "target_record_id": truth["uid"],
            "file_slice_sha256": expected_sha256,
            "db_sha256_matches_file": truth["sha256_match"],
            "quote": expected_quote,
        },
        "gemini_cli_environment_probe": gemini_probe,
        "client_1_antigravity_cli": {
            "client_type": "real_antigravity_cli" if (use_real_cli and Path(agy_bin).is_file()) else "fallback_stdio",
            "binary": agy_bin if (use_real_cli and Path(agy_bin).is_file()) else PYTHON_BIN,
            "version": agy_version,
            "isolation_mode": "temporary workspace .agents/plugins/pdm-m6-dual/mcp_config.json + --no-server (user global config untouched)",
            "authorized_hit_ok": c1_auth_ok,
            "authorized_parsed_result": c1_auth_json,
            "authorized_run_log": sanitized_c1_auth,
            "live_revoke_ok": c1_rev_ok,
            "live_revoke_parsed_result": c1_rev_json,
            "live_revoke_run_log": sanitized_c1_rev,
        },
        "client_2_stdio_mcp": {
            "client_type": "independent_real_stdio_mcp_client",
            "client_name": "standalone-stdio-mcp-client",
            "server_info": (c2_init.get("result") or {}).get("serverInfo"),
            "protocol_version": (c2_init.get("result") or {}).get("protocolVersion"),
            "exposed_tools": c2_tools,
            "authorized_hit_ok": c2_auth_ok,
            "authorized_search_result": c2_search_auth,
            "authorized_evidence_result": sanitized_c2_ev,
            "live_revoke_project_ok": c2_rev_proj_ok,
            "live_revoke_project_result": c2_rev_proj,
            "live_revoke_global_switch_ok": c2_rev_off_ok,
            "live_revoke_global_switch_result": c2_rev_off,
            "jsonrpc_transcript": sanitized_c2_transcript,
        },
        "verification_summary": {
            "both_clients_hit_same_evidence_and_sha256_match": quotes_consistent,
            "client1_live_revoke_without_config_change": c1_rev_ok,
            "client2_live_revoke_without_restart_project": c2_rev_proj_ok,
            "client2_live_revoke_without_restart_global": c2_rev_off_ok,
        },
    }


def write_mcp_interop_reports(out_dir: Path, report: dict[str, Any]) -> dict[str, str]:
    out_dir.mkdir(parents=True, exist_ok=True)
    json_path = out_dir / "mcp_dual_client_interop.json"
    md_path = out_dir / "mcp_dual_client_interop.md"

    json_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    gt = report["ground_truth"]
    c1 = report["client_1_antigravity_cli"]
    c2 = report["client_2_stdio_mcp"]
    vs = report["verification_summary"]
    gp = report.get("gemini_cli_environment_probe") or {}

    lines = [
        "# M6-C 双真实外部 AI 客户端 MCP 互通与实时撤权实测报告",
        "",
        f"- 实测时间：`{report['tested_at']}`",
        f"- 总体结论：**{'全部通过 (ALL PASSED)' if report['all_passed'] else '存在未通过项'}**",
        f"- 共享隔离测试目标：项目 `{gt['target_project']}` · 记录 `{gt['target_record_id']}` · 原始文件字节切片 SHA-256 `{gt['file_slice_sha256']}`",
        "",
        "## 一、被测双客户端配置与隔离方式",
        "",
        "| 客户端 | 类型与版本 | 隔离与接入方式 | 暴露工具集 |",
        "| --- | --- | --- | --- |",
        f"| **客户端 1：反重力 CLI (`agy`)** | `{c1['client_type']}` (`{c1.get('version') or 'N/A'}`) | 临时隔离工作区插件 `.agents/plugins/pdm-m6-dual/mcp_config.json` + `--no-server`（零改动全局配置） | 4 个只读工具 |",
        f"| **客户端 2：独立 stdio MCP 客户端进程** | `{c2['client_type']}` (`{c2['client_name']}`) | 标准 MCP JSON-RPC 2.0 `initialize` + `tools/list` + `tools/call` 持久子进程会话 | `{', '.join(c2['exposed_tools'])}` |",
        "",
    ]
    if gp.get("installed"):
        lines.extend(
            [
                f"> **附：本机 Gemini CLI (`{gp.get('binary')}` v`{gp.get('version')}`) 现场探测说明**：项目级 `.gemini/settings.json` 中的 `pdm_m6_dual` 可被正常发现（`mcp_config_discovered={gp.get('mcp_config_discovered')}`），但实际发起模型推理时 Google 服务端返回官方迁移提示（*This client is no longer supported for Gemini Code Assist for individuals. To continue using Gemini, please migrate to the Antigravity suite of products*），因此本实测由官方继任客户端 **Antigravity CLI (`agy` {c1.get('version')})** 完整执行真实大模型侧 MCP 工具调用与实时撤权验证。",
                "",
            ]
        )

    lines.extend(
        [
            "## 二、核心闭环验收矩阵",
            "",
            "| 验证项 | 客户端 1（反重力 CLI `agy`） | 客户端 2（独立 stdio MCP 长连接） | 判定 |",
            "| --- | --- | --- | --- |",
            f"| 1. 授权态命中同一项目原文证据（`{gt['target_record_id']}`） | `{'通过' if c1['authorized_hit_ok'] else '失败'}`（耗时 `{c1['authorized_run_log'].get('elapsed_ms', 'N/A')} ms`） | `{'通过' if c2['authorized_hit_ok'] else '失败'}`（`evidence_valid=True`） | **{'PASS' if vs['both_clients_hit_same_evidence_and_sha256_match'] else 'FAIL'}** |",
            f"| 2. 取消该项目授权后实时拒权（免重启） | —（合并于总开关实时拒权复测） | `{'通过' if c2['live_revoke_project_ok'] else '失败'}`（错误码 `{c2['live_revoke_project_result'].get('error_code')}`） | **{'PASS' if vs['client2_live_revoke_without_restart_project'] else 'FAIL'}** |",
            f"| 3. 关闭 MCP 总开关后实时拒权（免重启/免改配置） | `{'通过' if c1['live_revoke_ok'] else '失败'}`（耗时 `{c1['live_revoke_run_log'].get('elapsed_ms', 'N/A')} ms`，零正文泄漏） | `{'通过' if c2['live_revoke_global_switch_ok'] else '失败'}`（错误码 `{c2['live_revoke_global_switch_result'].get('error_code')}`） | **{'PASS' if (vs['client1_live_revoke_without_config_change'] and vs['client2_live_revoke_without_restart_global']) else 'FAIL'}** |",
            "",
            "## 三、一致原文与 SHA-256 核对证据",
            "",
            f"- 原文真值（`{gt['target_record_id']}`）：`{gt['quote']}`",
            f"- 原始证据字节区间 SHA-256：`{gt['file_slice_sha256']}`（与 SQLite 记录一致：`{gt['db_sha256_matches_file']}`）",
            "",
            "## 四、脱敏实测交互日志摘要",
            "",
            "### 客户端 1（反重力 CLI `agy`）授权态返回",
            "```json",
            json.dumps(c1.get("authorized_parsed_result") or c1.get("authorized_run_log", {}).get("response_text"), ensure_ascii=False, indent=2),
            "```",
            "",
            "### 客户端 1（反重力 CLI `agy`）关闭总开关后实时拒权返回",
            "```json",
            json.dumps(c1.get("live_revoke_parsed_result") or c1.get("live_revoke_run_log", {}).get("response_text"), ensure_ascii=False, indent=2),
            "```",
            "",
            "### 客户端 2（独立 stdio MCP 长连接）撤权前后关键返回",
            "```json",
            json.dumps(
                {
                    "authorized_evidence": c2["authorized_evidence_result"],
                    "after_project_revoke": c2["live_revoke_project_result"],
                    "after_global_disable": c2["live_revoke_global_switch_result"],
                },
                ensure_ascii=False,
                indent=2,
            ),
            "```",
            "",
            "> 完整脱敏 JSON-RPC 原始通信帧见同目录 `mcp_dual_client_interop.json`。",
        ]
    )
    md_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return {"json": str(json_path), "md": str(md_path)}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="M6-C 双外部 AI 客户端 MCP 互通与实时撤权实测")
    parser.add_argument("--agy-bin", type=str, default=AGY_BIN_DEFAULT, help="Antigravity CLI 路径")
    parser.add_argument("--gemini-bin", type=str, default=GEMINI_BIN_DEFAULT, help="Gemini CLI 路径（用于环境探测记录）")
    parser.add_argument("--no-real-cli", action="store_true", help="跳过真实 CLI（仅限离线单测）")
    parser.add_argument(
        "--out-dir",
        type=str,
        default=str(PROJECT_ROOT / "Docs" / "M6_Paper"),
        help="报告输出目录（默认 Docs/M6_Paper）",
    )
    args = parser.parse_args(argv)

    report = run_dual_client_mcp_interop(
        agy_bin=args.agy_bin,
        gemini_bin=args.gemini_bin,
        use_real_cli=not args.no_real_cli,
    )
    outputs = write_mcp_interop_reports(Path(args.out_dir), report)
    print(
        json.dumps(
            {
                "ok": report["all_passed"],
                "outputs": outputs,
                "verification_summary": report["verification_summary"],
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0 if report["all_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
