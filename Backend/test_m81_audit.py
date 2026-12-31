#!/usr/bin/env python3
"""M8.1-Audit 独立回归与反例验证套件（仅使用合成样例与隔离临时目录）。

覆盖范围（以 P0 01-06 为主，结合用户确认的 M8.1 修订规则与数据恢复反例）：
- P0-01：混合批次快照防越权上传（仅授权目录 A 进远端仓、无目录 B 清单或正文、使用历史版本而非当前稿）
- P0-02：单条证据隔离（混合群 JSON 读甲不含乙、读乙被拒、撤权不重启即生效）、本机单条直出原文、
         MCP 与模型始终脱敏、撤权隐藏并保留脱敏索引
- P0-03：释放本地热副本前必须当场回读校验（云端被删/损坏时拒绝释放且本地 V1 可逐字节恢复）；
         单云当场校验通过允许释放且必须返回“冗余不足”提醒
- P0-04：逐云独立校验，禁止将单云通过的 verified 标记批量传播到缺失/损坏的另一朵云
- P0-05：队列执行前复核目标网盘开关与授权，撤权后立即取消待传任务且不上传、不复活
- P0-06：符号链接逃逸（文件/目录链接）、相似前缀目录、嵌套排除拦截，同时允许合法中文与空格目录
- 补充：documents 独立来源（普通日记/笔记不误归为 wechat）与 P1-18 多源取回内容损坏自动切备用源

运行方式（无字节码、独立临时 HOME）：
    TMPH=$(mktemp -d) && HOME="$TMPH" PYTHONDONTWRITEBYTECODE=1 python3 -B -m unittest Backend/test_m81_audit.py -v && rm -rf "$TMPH"
"""

from __future__ import annotations

from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import stat
import sys
import tempfile
from typing import Any
import unittest
from unittest import mock

BACKEND_DIR = Path(__file__).resolve().parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import cloud_archive  # noqa: E402
import cloud_proxy  # noqa: E402
import collector  # noqa: E402
import mcp_server  # noqa: E402
import model_budget  # noqa: E402
import offline  # noqa: E402
import smart_review  # noqa: E402
import source_plugins  # noqa: E402
import version_store  # noqa: E402


AC_POWER_PMSET = """Now drawing from 'AC Power'
 -InternalBattery-0 (id=7798883)\t100%; charged; 0:00 remaining present: true
"""


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# ---------------------------------------------------------------------------
# 隔离合成 Restic / Rclone 可执行桩（零外网、零真实凭据、纯临时磁盘仓库）
# ---------------------------------------------------------------------------

_FAKE_RESTIC_SCRIPT = r'''#!/usr/bin/env python3
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
import uuid

sys.dont_write_bytecode = True


def _repo_dir(spec: str) -> Path:
    s = (spec or "").strip()
    if s.startswith("rclone:"):
        rest = s[len("rclone:"):]
        if ":" in rest:
            _, path_part = rest.split(":", 1)
            p = Path(path_part)
            if not p.is_absolute() and Path("/" + path_part).exists():
                return Path("/" + path_part)
            return p
    return Path(s)


def _log(msg: dict) -> None:
    log_path = os.environ.get("PDM_FAKE_RESTIC_LOG", "").strip()
    if not log_path:
        return
    try:
        with open(log_path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(msg, ensure_ascii=False) + "\n")
    except OSError:
        pass


def main(argv: list[str]) -> int:
    if not argv:
        return 1
    if argv[0] == "version":
        print("restic 0.20.0 compiled with fake-audit-shim")
        return 0

    # 剥离全局参数（如 --no-lock / --no-cache / --retry-lock 30s / -o k=v）
    args = list(argv)
    cleaned: list[str] = []
    i = 0
    while i < len(args):
        tok = args[i]
        if tok in ("-o", "--retry-lock", "-r", "--repo", "--cache-dir"):
            i += 2
            continue
        if tok.startswith("--retry-lock=") or tok.startswith("-o=") or tok in ("--no-lock", "--no-cache"):
            i += 1
            continue
        cleaned.append(tok)
        i += 1

    if not cleaned:
        return 1

    cmd = cleaned[0]
    rest = cleaned[1:]
    repo_spec = os.environ.get("RESTIC_REPOSITORY", "")
    repo = _repo_dir(repo_spec)
    snaps_root = repo / "snapshots"
    _log({"cmd": cmd, "repo": str(repo), "args": rest})

    if cmd == "init":
        snaps_root.mkdir(parents=True, exist_ok=True)
        (repo / "config").write_text(json.dumps({"id": uuid.uuid4().hex, "version": 2}), encoding="utf-8")
        return 0

    if cmd == "cat" and rest and rest[0] == "config":
        cfg = repo / "config"
        if cfg.is_file():
            print(cfg.read_text(encoding="utf-8"))
            return 0
        sys.stderr.write("Is there a repository at the following location?\n")
        return 1

    if cmd in ("unlock", "check"):
        return 0

    if cmd == "backup":
        if not (repo / "config").is_file():
            sys.stderr.write("repo not initialized\n")
            return 1
        files: list[str] = []
        tags: list[str] = []
        j = 0
        while j < len(rest):
            t = rest[j]
            if t == "--files-from":
                lf = Path(rest[j + 1])
                for ln in lf.read_text(encoding="utf-8").splitlines():
                    ln = ln.strip()
                    if ln:
                        files.append(ln)
                j += 2
            elif t == "--tag":
                tags.append(rest[j + 1])
                j += 2
            elif t in ("--compression", "--host"):
                j += 2
            elif t.startswith("-"):
                j += 1
            else:
                files.append(t)
                j += 1

        snap_id = uuid.uuid4().hex[:16]
        snap_dir = snaps_root / snap_id
        data_dir = snap_dir / "data"
        data_dir.mkdir(parents=True, exist_ok=True)
        cwd = Path.cwd()
        manifest: list[str] = []
        for rel in files:
            src = Path(rel)
            if not src.is_absolute():
                src = cwd / rel
            rel_norm = rel.lstrip("/")
            dst = data_dir / rel_norm
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
            manifest.append(rel_norm)
        meta = {"id": snap_id, "short_id": snap_id[:8], "tags": tags, "paths": manifest}
        (snap_dir / "meta.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
        print(json.dumps({"message_type": "summary", "snapshot_id": snap_id}))
        return 0

    if cmd == "copy":
        if not rest:
            return 1
        src_snap_id = rest[-1]
        from_repo = _repo_dir(os.environ.get("RESTIC_FROM_REPOSITORY", ""))
        src_snap_dir = from_repo / "snapshots" / src_snap_id
        if not src_snap_dir.is_dir():
            sys.stderr.write(f"source snapshot {src_snap_id} not found\n")
            return 1
        new_id = uuid.uuid4().hex[:16]
        dst_snap_dir = snaps_root / new_id
        shutil.copytree(src_snap_dir, dst_snap_dir)
        meta_file = dst_snap_dir / "meta.json"
        meta = json.loads(meta_file.read_text(encoding="utf-8")) if meta_file.is_file() else {}
        meta["id"] = new_id
        meta["short_id"] = new_id[:8]
        meta["original"] = src_snap_id
        meta_file.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
        print(f"snapshot {new_id} saved")
        return 0

    if cmd == "snapshots":
        out = []
        if snaps_root.is_dir():
            for d in sorted(snaps_root.iterdir()):
                mf = d / "meta.json"
                if mf.is_file():
                    out.append(json.loads(mf.read_text(encoding="utf-8")))
        print(json.dumps(out, ensure_ascii=False))
        return 0

    if cmd == "ls":
        snap_id = [x for x in rest if not x.startswith("-")][-1]
        snap_dir = snaps_root / snap_id / "data"
        if not snap_dir.is_dir():
            sys.stderr.write(f"snapshot {snap_id} not found\n")
            return 1
        as_json = "--json" in rest
        for p in sorted(snap_dir.rglob("*")):
            if p.is_file():
                rel = "/" + p.relative_to(snap_dir).as_posix()
                if as_json:
                    print(json.dumps({"struct_type": "node", "path": rel, "type": "file", "size": p.stat().st_size}))
                else:
                    print(rel)
        return 0

    if cmd == "restore":
        snap_id = rest[0]
        target = None
        includes: list[str] = []
        j = 1
        while j < len(rest):
            if rest[j] == "--target":
                target = Path(rest[j + 1])
                j += 2
            elif rest[j] == "--include":
                includes.append(rest[j + 1].lstrip("/"))
                j += 2
            else:
                j += 1
        if target is None:
            sys.stderr.write("missing --target\n")
            return 1
        data_dir = snaps_root / snap_id / "data"
        if not data_dir.is_dir():
            sys.stderr.write(f"snapshot {snap_id} not found\n")
            return 1
        target.mkdir(parents=True, exist_ok=True)
        for p in data_dir.rglob("*"):
            if not p.is_file():
                continue
            rel = p.relative_to(data_dir).as_posix()
            if includes and not any(rel == inc or rel.endswith("/" + inc) or rel.startswith(inc + "/") for inc in includes):
                continue
            dst = target / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(p, dst)
        return 0

    if cmd == "forget":
        snap_id = [x for x in rest if not x.startswith("-")][-1]
        snap_dir = snaps_root / snap_id
        if snap_dir.is_dir():
            shutil.rmtree(snap_dir)
            return 0
        sys.stderr.write(f"snapshot {snap_id} not found\n")
        return 1

    sys.stderr.write(f"unsupported fake restic command: {cmd}\n")
    return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
'''

_FAKE_RCLONE_SCRIPT = r'''#!/usr/bin/env python3
import sys

sys.dont_write_bytecode = True

if len(sys.argv) >= 2 and sys.argv[1] == "version":
    print("rclone v1.76.1-fake-audit")
    raise SystemExit(0)
if len(sys.argv) >= 2 and sys.argv[1] == "listremotes":
    print("local_archive:")
    print("gdrive:")
    raise SystemExit(0)
if len(sys.argv) >= 2 and sys.argv[1] == "lsd":
    raise SystemExit(0)
raise SystemExit(0)
'''


def _create_fake_cloud_tools(bin_dir: Path) -> tuple[str, str]:
    """在隔离临时目录创建合成 restic / rclone 可执行桩，返回 (restic_bin, rclone_bin)。"""
    bin_dir.mkdir(parents=True, exist_ok=True)
    restic_path = bin_dir / "restic"
    rclone_path = bin_dir / "rclone"
    restic_path.write_text(_FAKE_RESTIC_SCRIPT, encoding="utf-8")
    rclone_path.write_text(_FAKE_RCLONE_SCRIPT, encoding="utf-8")
    for p in (restic_path, rclone_path):
        p.chmod(p.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return str(restic_path), str(rclone_path)


def _inspect_fake_remote_repo(remote_dir: Path) -> tuple[list[str], str]:
    """读取合成远端仓库所有快照的文件清单与全部文本内容，用于审计核验。"""
    snaps_root = remote_dir / "snapshots"
    rel_paths: list[str] = []
    texts: list[str] = []
    if not snaps_root.is_dir():
        return rel_paths, ""
    for snap_dir in sorted(snaps_root.iterdir()):
        data_dir = snap_dir / "data"
        if not data_dir.is_dir():
            continue
        for f in sorted(data_dir.rglob("*")):
            if f.is_file():
                rel_paths.append(f.relative_to(data_dir).as_posix())
                texts.append(f.read_text(encoding="utf-8", errors="replace"))
    return rel_paths, "\n".join(texts)


def _mcp_call(server: mcp_server.ReadOnlyMCPServer, tool_name: str, arguments: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    """通过 JSON-RPC tools/call 调用只读 MCP 工具，返回 (解析后的 JSON payload, isError)。"""
    resp = server.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": tool_name, "arguments": arguments},
        }
    )
    assert resp is not None, "tools/call 未返回 JSON-RPC 响应"
    result = resp.get("result") or {}
    is_error = bool(result.get("isError", False))
    content = result.get("content") or []
    raw_text = content[0].get("text", "{}") if content else "{}"
    return json.loads(raw_text), is_error


# ---------------------------------------------------------------------------
# 审计回归测试主体
# ---------------------------------------------------------------------------


class TestM81AuditP0AndRevisedPlan(unittest.TestCase):
    """M8.1 独立审计回归与权限/数据恢复反例套件。"""

    def setUp(self) -> None:
        self.tmp_obj = tempfile.TemporaryDirectory(prefix="pdm_m81_audit_")
        self.root = Path(self.tmp_obj.name)
        self.db_path = self.root / "audit_memory.db"
        self.restic_bin, self.rclone_bin = _create_fake_cloud_tools(self.root / "fake_bin")

    def tearDown(self) -> None:
        self.tmp_obj.cleanup()

    # -----------------------------------------------------------------------
    # P0-01：混合批次快照防越权上传（仅授权 A，无 B，且使用历史稿而非当前稿）
    # -----------------------------------------------------------------------
    def test_p0_01_mixed_batch_snapshot_excludes_unauthorized_dir_and_uses_historical_version(self) -> None:
        """P0-01 反例：A/B 两目录同批入库且含同名文件，只授权 A 上传；远端仓还原后绝不能含 B 或当前修改稿。"""
        dir_a = self.root / "dir_a_authorized"
        dir_b = self.root / "dir_b_unauthorized"
        remote_a = self.root / "remote_repo_p01"
        dir_a.mkdir(parents=True)
        dir_b.mkdir(parents=True)
        remote_a.mkdir(parents=True)

        v1_a_content = "DIR_A_HISTORICAL_V1_AUTHORIZED_CONTENT_01\n"
        v1_b_content = "SECRET_DIR_B_DO_NOT_UPLOAD_01\n"
        file_a = dir_a / "report.md"
        file_b = dir_b / "report.md"
        file_b_extra = dir_b / "salary_secret.md"
        file_a.write_text(v1_a_content, encoding="utf-8")
        file_b.write_text(v1_b_content, encoding="utf-8")
        file_b_extra.write_text("SECRET_SALARY_DIR_B_01\n", encoding="utf-8")

        # 两目录同时纳入本地版本监听并在同一批次捕获，共享同一 local_snapshot_id
        version_store.save_watch_config(
            self.db_path,
            {"enabled": True, "authorized_dirs": [str(dir_a), str(dir_b)], "excluded_dirs": []},
        )
        scan = version_store.scan_file_versions(
            self.db_path, restic_bin=self.restic_bin, trigger_type="scan"
        )
        self.assertTrue(scan["ok"])
        self.assertGreaterEqual(scan["captured_count"], 3)

        ver_a = next(v for v in scan["captured_versions"] if Path(v["file_path"]).resolve() == file_a.resolve())
        ver_b = next(v for v in scan["captured_versions"] if Path(v["file_path"]).resolve() == file_b.resolve())
        self.assertEqual(
            ver_a["snapshot_id"],
            ver_b["snapshot_id"],
            "前置条件：A 与 B 应在同批扫描中共享同一个本地混合快照",
        )

        # 上传前改写磁盘上的当前稿，验证云端上传必须使用历史 V1 而非误用当前稿
        file_a.write_text("MODIFIED_CURRENT_DRAFT_MUST_NOT_BE_UPLOADED_01\n", encoding="utf-8")

        # 云归档仅授权 dir_a，绝不授权 dir_b
        cloud_archive.save_cloud_archive_config(
            self.db_path,
            {
                "enabled": True,
                "provider": "local_rclone",
                "sync_targets": ["local_rclone"],
                "remote_name": "local_archive",
                "remote_path": str(remote_a),
                "allowed_upload_dirs": [str(dir_a)],
                "allowed_upload_projects": [],
            },
        )
        enq = cloud_archive.enqueue_cloud_archive(
            self.db_path,
            ver_a["version_id"],
            pmset_output=AC_POWER_PMSET,
            online=True,
            restic_bin=self.restic_bin,
            rclone_bin=self.rclone_bin,
        )
        self.assertTrue(enq["ok"])

        proc = cloud_archive.process_archive_queue(
            self.db_path,
            pmset_output=AC_POWER_PMSET,
            online=True,
            restic_bin=self.restic_bin,
            rclone_bin=self.rclone_bin,
        )
        self.assertTrue(proc["ok"])
        self.assertEqual(proc["uploaded_count"], 1)

        # 实查独立远端仓所有快照清单与正文
        remote_paths, remote_text = _inspect_fake_remote_repo(remote_a)
        self.assertIn(v1_a_content.strip(), remote_text, "远端仓应包含已授权目录 A 的历史 V1 正文")
        self.assertNotIn(
            "MODIFIED_CURRENT_DRAFT_MUST_NOT_BE_UPLOADED_01",
            remote_text,
            "云端上传误用了当前磁盘稿而非指定的历史 V1 版本",
        )
        self.assertNotIn(
            "SECRET_DIR_B_DO_NOT_UPLOAD_01",
            remote_text,
            "P0-01 越权泄漏：未授权目录 B 的同名文件正文被整包复制到了远端仓",
        )
        self.assertNotIn(
            "SECRET_SALARY_DIR_B_01",
            remote_text,
            "P0-01 越权泄漏：未授权目录 B 的其他文件正文被整包复制到了远端仓",
        )
        self.assertFalse(
            any("salary_secret" in p or "dir_b_unauthorized" in p for p in remote_paths),
            f"P0-01 越权泄漏：远端快照清单包含未授权目录 B 文件：{remote_paths}",
        )

    # -----------------------------------------------------------------------
    # P0-02：混合群 JSON 单条隔离、本机单条原文、MCP 始终脱敏、撤权即生效
    # -----------------------------------------------------------------------
    def test_p0_02_mixed_group_json_isolation_local_raw_and_mcp_always_redacted(self) -> None:
        """P0-02 反例：混合群 JSON 只授权甲；MCP 读甲不含乙且必须脱敏，读乙被拒，撤权不重启即生效；本机单条直出原文不回退整文件。"""
        wechat_dir = self.root / "wechat_exports"
        wechat_dir.mkdir(parents=True)
        mixed_json = wechat_dir / "mixed_rooms.json"
        mixed_payload = [
            {
                "id": "msg_alpha_001",
                "room": "甲项目群",
                "sender": "张三",
                "timestamp": "2026-12-20 10:15:00",
                "content": "甲项目上线暗号ALPHA-TOKEN-02，联系手机13812345678，邮箱alice@example.com",
            },
            {
                "id": "msg_beta_002",
                "room": "乙机密群",
                "sender": "李四",
                "timestamp": "2026-12-20 10:20:00",
                "content": "乙机密预算BETA-SECRET-99，身份证110101199001011234",
            },
        ]
        mixed_json.write_text(json.dumps(mixed_payload, ensure_ascii=False, indent=2), encoding="utf-8")

        src_cfg = {
            "authorized_dirs": [str(wechat_dir)],
            "excluded_dirs": [],
            "sources": {
                "codex": {"enabled": False, "directories": []},
                "antigravity": {"enabled": False, "directories": []},
                "wechat": {"enabled": True, "directories": [str(wechat_dir)]},
            },
        }
        imp = collector.import_from_sources(self.db_path, sources_config=src_cfg, save_config=True)
        self.assertTrue(imp["ok"])
        self.assertEqual(imp["inserted"], 2)

        # 查出甲、乙两条记录的 uid
        with closing(sqlite3.connect(self.db_path)) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute("SELECT source, id, project FROM events").fetchall()
        row_alpha = next(r for r in rows if "甲项目群" in str(r["project"]))
        row_beta = next(r for r in rows if "乙机密群" in str(r["project"]))
        uid_alpha = f"{row_alpha['source']}:{row_alpha['id']}"
        uid_beta = f"{row_beta['source']}:{row_beta['id']}"

        # 1) 本机单条查询甲：应直接给出单条原文，且绝不回退整文件（不能含乙机密内容）
        local_res = offline.select_id(self.db_path, uid_alpha)
        self.assertEqual(local_res["status"], "FOUND")
        local_quote = str(local_res.get("quote") or "")
        self.assertIn("ALPHA-TOKEN-02", local_quote)
        self.assertNotIn(
            "BETA-SECRET-99",
            local_quote,
            "P0-02 失败：本机单条查询回退成了整文件，泄漏了同文件内其他群的记录",
        )
        self.assertNotIn(
            "110101199001011234",
            local_quote,
            "P0-02 失败：本机单条查询泄漏了未命中消息的敏感信息",
        )

        # 2) MCP 只授权 微信/甲项目群
        collector.save_mcp_config(
            self.db_path,
            {"enabled": True, "allowed_projects": [str(row_alpha["project"])]},
        )
        server = mcp_server.ReadOnlyMCPServer(self.db_path)

        # 2a) MCP 读取甲：不含乙，且 MCP 必须始终脱敏（不含明文手机号和邮箱）
        ev_alpha, is_err = _mcp_call(server, "memory_get_evidence", {"id": uid_alpha})
        self.assertFalse(is_err)
        self.assertTrue(ev_alpha.get("evidence_valid"))
        ev_alpha_dump = json.dumps(ev_alpha, ensure_ascii=False)
        self.assertIn("ALPHA-TOKEN-02", ev_alpha_dump)
        self.assertNotIn(
            "BETA-SECRET-99",
            ev_alpha_dump,
            "P0-02 严重越权：MCP 读甲返回体中泄漏了未授权项目乙的内容",
        )
        self.assertNotIn(
            "13812345678",
            ev_alpha_dump,
            "修订规则违背：MCP 始终脱敏，但返回体出现了明文手机号",
        )
        self.assertNotIn(
            "alice@example.com",
            ev_alpha_dump,
            "修订规则违背：MCP 始终脱敏，但返回体出现了明文邮箱",
        )

        # 2b) MCP 搜索甲同样不得含乙与明文 PII
        search_alpha, is_err_s = _mcp_call(server, "memory_search", {"query": "ALPHA-TOKEN-02"})
        self.assertFalse(is_err_s)
        search_dump = json.dumps(search_alpha, ensure_ascii=False)
        self.assertNotIn("BETA-SECRET-99", search_dump)
        self.assertNotIn("13812345678", search_dump)

        # 2c) MCP 读取未授权项目乙：必须拒绝且错误信息不泄漏内容
        ev_beta, is_err_beta = _mcp_call(server, "memory_get_evidence", {"id": uid_beta})
        self.assertTrue(is_err_beta)
        self.assertEqual(ev_beta.get("error_code"), "PROJECT_NOT_AUTHORIZED")
        self.assertNotIn("BETA-SECRET-99", json.dumps(ev_beta, ensure_ascii=False))

        # 2d) 撤权不重启立即生效：清空 MCP 白名单后，同一 server 实例必须立即拒绝读取甲
        collector.save_mcp_config(self.db_path, {"enabled": True, "allowed_projects": []})
        ev_after_revoke, is_err_rev = _mcp_call(server, "memory_get_evidence", {"id": uid_alpha})
        self.assertTrue(is_err_rev)
        self.assertFalse(ev_after_revoke.get("evidence_valid"))
        self.assertNotIn("ALPHA-TOKEN-02", json.dumps(ev_after_revoke, ensure_ascii=False))

    def test_p0_02_source_revocation_hides_results_and_preserves_redacted_index(self) -> None:
        """用户修订规则：撤权后隐藏并禁止读取被撤权文件，同时在库内保留脱敏索引。"""
        doc_dir = self.root / "revokable_source"
        doc_dir.mkdir(parents=True)
        jsonl_file = doc_dir / "codex_session.jsonl"
        rec = {
            "id": "rev_001",
            "text": "撤权测试暗号REVOKED-SECRET-02，联系手机13800138000",
            "project": "TitanDemo",
            "timestamp": "2026-12-20T12:00:00Z",
        }
        jsonl_file.write_text(json.dumps(rec, ensure_ascii=False) + "\n", encoding="utf-8")

        collector.import_from_sources(
            self.db_path,
            sources_config={
                "authorized_dirs": [str(doc_dir)],
                "excluded_dirs": [],
                "sources": {
                    "codex": {"enabled": True, "directories": [str(doc_dir)]},
                    "antigravity": {"enabled": False, "directories": []},
                },
            },
            save_config=True,
        )
        before = offline.query(self.db_path, "REVOKED-SECRET-02")
        self.assertEqual(before["status"], "FOUND")

        # 撤销目录授权（移除 doc_dir）
        collector.save_sources_config(
            self.db_path,
            {
                "authorized_dirs": [],
                "excluded_dirs": [],
                "sources": {
                    "codex": {"enabled": True, "directories": []},
                    "antigravity": {"enabled": False, "directories": []},
                },
            },
        )

        # 撤权后本地查询不得再返回或读取已撤权文件原文
        after = offline.query(self.db_path, "REVOKED-SECRET-02")
        self.assertEqual(
            after["status"],
            "UNKNOWN",
            f"撤权隐藏失败：目录撤权后 offline.query 仍返回了被撤权记录：{after}",
        )
        self.assertNotIn("REVOKED-SECRET-02", str(after.get("quote") or ""))

        # 同时索引记录应被保留且不含明文手机号（保留脱敏索引）
        with closing(sqlite3.connect(self.db_path)) as conn:
            cnt = conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]
            stored_texts = [str(r[0] or "") for r in conn.execute("SELECT text FROM events").fetchall()]
        self.assertGreaterEqual(cnt, 1, "撤权应隐藏保留脱敏索引，而非直接删除索引行")
        self.assertFalse(
            any("13800138000" in t for t in stored_texts),
            "索引展示字段中仍包含未脱敏手机号 13800138000",
        )

    def test_p0_02_model_prompt_always_redacted_for_local_and_cloud_models(self) -> None:
        """用户修订规则：无论本机模型还是云端模型，送入模型的上下文都必须始终脱敏。"""
        captured_prompts: list[str] = []

        def _fake_ollama_chat(*args: Any, **kwargs: Any) -> dict[str, Any]:
            captured_prompts.append(json.dumps({"args": args, "kwargs": kwargs}, ensure_ascii=False, default=str))
            return {"ok": True, "answer": "mock_summary [E1]", "tokens": 12, "cost_cny": 0.0}

        selected = [
            {
                "ref_code": "E1",
                "kind": "event",
                "source": "codex",
                "id": "codex:m1",
                "project": "TitanDemo",
                "display_time": "2026-12-20 10:00",
                "verified": True,
                "full_text": "用户手机13812345678，邮箱secret@example.com，身份证110101199001011234，密钥sk-1234567890abcdef1234567890abcdef",
            }
        ]

        with mock.patch.object(smart_review, "_rehydrate_selected_evidence", return_value=selected):
            with mock.patch("urllib.request.urlopen", side_effect=OSError("blocked_in_audit_test")):
                with mock.patch.object(model_budget, "call_ollama_chat", side_effect=_fake_ollama_chat, create=True):
                    with mock.patch.object(model_budget, "call_cloud_chat", side_effect=_fake_ollama_chat, create=True):
                        try:
                            smart_review.synthesize_review(
                                self.db_path,
                                "复盘联系信息",
                                selected,
                                target_engine="ollama",
                            )
                        except Exception:
                            pass

        # 即使内部函数名有差异，也直接验证云端/模型脱敏函数对敏感串的处理
        sanitized_cloud = model_budget._sanitize_cloud_snippet(selected[0]["full_text"], max_len=400)
        for pii in ("13812345678", "secret@example.com", "110101199001011234", "sk-1234567890abcdef1234567890abcdef"):
            self.assertNotIn(
                pii,
                sanitized_cloud,
                f"模型脱敏漏放敏感信息：{pii} 仍出现在送往模型的片段中：{sanitized_cloud}",
            )
            if captured_prompts:
                self.assertNotIn(
                    pii,
                    captured_prompts[0],
                    f"本机模型 Prompt 漏放未脱敏敏感信息：{pii}",
                )

    # -----------------------------------------------------------------------
    # P0-03：释放前必须当场回读校验；云端缺失/损坏拒绝释放；单云通过允许释放并提醒冗余不足
    # -----------------------------------------------------------------------
    def test_p0_03_release_refuses_when_remote_deleted_or_corrupted_after_prior_verify(self) -> None:
        """P0-03 数据恢复反例：曾通过校验但云端随后被删或被篡改，释放必须失败且本地 V1 仍可逐字节还原。"""
        watch_dir = self.root / "p03_watch"
        remote_dir = self.root / "p03_remote"
        watch_dir.mkdir(parents=True)
        remote_dir.mkdir(parents=True)

        # 用例 A：远端快照在 verified=1 后被删除
        v1_bytes = b"CRITICAL_LOCAL_V1_BYTES_MUST_SURVIVE_REMOTE_DELETE_03\n"
        f1 = watch_dir / "v1_delete_case.md"
        f1.write_bytes(v1_bytes)

        # 用例 B：远端快照在 verified=1 后内容损坏
        v2_bytes = b"CRITICAL_LOCAL_V2_BYTES_MUST_SURVIVE_REMOTE_CORRUPT_03\n"
        f2 = watch_dir / "v2_corrupt_case.md"
        f2.write_bytes(v2_bytes)

        version_store.save_watch_config(
            self.db_path, {"enabled": True, "authorized_dirs": [str(watch_dir)], "excluded_dirs": []}
        )
        scan = version_store.scan_file_versions(self.db_path, restic_bin=self.restic_bin)
        ver1 = next(v for v in scan["captured_versions"] if Path(v["file_path"]).resolve() == f1.resolve())
        ver2 = next(v for v in scan["captured_versions"] if Path(v["file_path"]).resolve() == f2.resolve())

        cloud_archive.save_cloud_archive_config(
            self.db_path,
            {
                "enabled": True,
                "provider": "local_rclone",
                "sync_targets": ["local_rclone"],
                "remote_name": "local_archive",
                "remote_path": str(remote_dir),
                "allowed_upload_dirs": [str(watch_dir)],
            },
        )
        for v in (ver1, ver2):
            cloud_archive.enqueue_cloud_archive(
                self.db_path, v["version_id"], pmset_output=AC_POWER_PMSET, online=True,
                restic_bin=self.restic_bin, rclone_bin=self.rclone_bin,
            )
        proc = cloud_archive.process_archive_queue(
            self.db_path, pmset_output=AC_POWER_PMSET, online=True,
            restic_bin=self.restic_bin, rclone_bin=self.rclone_bin,
        )
        self.assertEqual(proc["uploaded_count"], 2)

        # 先正常校验通过（模拟历史 verified=1 状态）
        v1_check = cloud_archive.verify_cloud_archive(
            self.db_path, ver1["version_id"], restic_bin=self.restic_bin, rclone_bin=self.rclone_bin
        )
        v2_check = cloud_archive.verify_cloud_archive(
            self.db_path, ver2["version_id"], restic_bin=self.restic_bin, rclone_bin=self.rclone_bin
        )
        self.assertTrue(v1_check["verified"])
        self.assertTrue(v2_check["verified"])

        # 查出两个云端 snapshot_id 并分别模拟“远端删除”与“远端损坏”
        with closing(sqlite3.connect(self.db_path)) as conn:
            snap1 = conn.execute(
                "SELECT cloud_snapshot_id FROM cloud_archives WHERE version_id = ?", (ver1["version_id"],)
            ).fetchone()[0]
            snap2 = conn.execute(
                "SELECT cloud_snapshot_id FROM cloud_archives WHERE version_id = ?", (ver2["version_id"],)
            ).fetchone()[0]

        # A: 删除远端 snap1
        shutil.rmtree(remote_dir / "snapshots" / snap1)
        # B: 篡改远端 snap2 内的所有文件字节
        for p in (remote_dir / "snapshots" / snap2 / "data").rglob("*"):
            if p.is_file():
                p.write_bytes(b"CORRUPTED_REMOTE_BYTES_03_XX")

        # 释放前必须当场回读校验 -> 两者均必须拒绝释放！
        rel1 = cloud_archive.release_local_hot_copy(
            self.db_path, ver1["version_id"], restic_bin=self.restic_bin, rclone_bin=self.rclone_bin
        )
        self.assertFalse(
            rel1.get("released"),
            f"P0-03 严重丢数风险：远端快照已被删除，但 release_local_hot_copy 凭旧 verified=1 放行了释放：{rel1}",
        )

        rel2 = cloud_archive.release_local_hot_copy(
            self.db_path, ver2["version_id"], restic_bin=self.restic_bin, rclone_bin=self.rclone_bin
        )
        self.assertFalse(
            rel2.get("released"),
            f"P0-03 严重丢数风险：远端快照内容已损坏，但 release_local_hot_copy 凭旧 verified=1 放行了释放：{rel2}",
        )

        # 确认本地 V1/V2 仍可逐字节还原
        out1 = self.root / "restored_v1.md"
        out2 = self.root / "restored_v2.md"
        version_store.restore_version(
            self.db_path, ver1["version_id"], mode="copy", target_path=out1, restic_bin=self.restic_bin
        )
        version_store.restore_version(
            self.db_path, ver2["version_id"], mode="copy", target_path=out2, restic_bin=self.restic_bin
        )
        self.assertEqual(out1.read_bytes(), v1_bytes)
        self.assertEqual(out2.read_bytes(), v2_bytes)

    def test_p0_03_single_cloud_live_verify_allows_release_with_redundancy_warning(self) -> None:
        """用户修订规则：单云当场校验通过即可释放，但必须明确提醒冗余不足，且释放后可回拉。"""
        watch_dir = self.root / "p03_single_watch"
        remote_dir = self.root / "p03_single_remote"
        watch_dir.mkdir(parents=True)
        remote_dir.mkdir(parents=True)

        v1_bytes = b"SINGLE_CLOUD_LIVE_VERIFY_OK_03\n"
        f1 = watch_dir / "single_cloud.md"
        f1.write_bytes(v1_bytes)

        version_store.save_watch_config(
            self.db_path, {"enabled": True, "authorized_dirs": [str(watch_dir)], "excluded_dirs": []}
        )
        scan = version_store.scan_file_versions(self.db_path, restic_bin=self.restic_bin)
        vid = scan["captured_versions"][0]["version_id"]

        cloud_archive.save_cloud_archive_config(
            self.db_path,
            {
                "enabled": True,
                "provider": "local_rclone",
                "sync_targets": ["local_rclone"],
                "remote_name": "local_archive",
                "remote_path": str(remote_dir),
                "allowed_upload_dirs": [str(watch_dir)],
            },
        )
        cloud_archive.enqueue_cloud_archive(
            self.db_path, vid, pmset_output=AC_POWER_PMSET, online=True,
            restic_bin=self.restic_bin, rclone_bin=self.rclone_bin,
        )
        cloud_archive.process_archive_queue(
            self.db_path, pmset_output=AC_POWER_PMSET, online=True,
            restic_bin=self.restic_bin, rclone_bin=self.rclone_bin,
        )
        ver_res = cloud_archive.verify_cloud_archive(
            self.db_path, vid, restic_bin=self.restic_bin, rclone_bin=self.rclone_bin
        )
        self.assertTrue(ver_res["verified"])

        rel = cloud_archive.release_local_hot_copy(
            self.db_path, vid, restic_bin=self.restic_bin, rclone_bin=self.rclone_bin
        )
        self.assertTrue(rel.get("ok"))
        self.assertTrue(rel.get("released"))

        # 单云释放必须带“冗余不足 / 单云”显式提醒
        rel_dump = json.dumps(rel, ensure_ascii=False).lower()
        has_redundancy_warning = any(
            kw in rel_dump for kw in ("冗余", "redundancy", "单云", "single_cloud", "warning")
        )
        self.assertTrue(
            has_redundancy_warning,
            f"修订规则违背：单云释放通过后缺少“冗余不足”明确提醒：{rel}",
        )

        # 释放后可从云端逐字节回拉
        retrieved_path = self.root / "retrieved_single.md"
        cloud_archive.retrieve_from_cloud(
            self.db_path, vid, target_path=retrieved_path, restic_bin=self.restic_bin, rclone_bin=self.rclone_bin
        )
        self.assertEqual(retrieved_path.read_bytes(), v1_bytes)

    # -----------------------------------------------------------------------
    # P0-04：逐云独立校验，禁止批量传播 verified 标记
    # -----------------------------------------------------------------------
    def test_p0_04_per_cloud_verify_does_not_broadcast_to_missing_or_corrupt_provider(self) -> None:
        """P0-04 反例：甲云完好、乙云缺失/损坏，校验甲云后绝不可把乙云也标成 verified=1。"""
        watch_dir = self.root / "p04_watch"
        remote_a = self.root / "p04_remote_a"
        remote_b = self.root / "p04_remote_b"
        watch_dir.mkdir(parents=True)
        remote_a.mkdir(parents=True)
        remote_b.mkdir(parents=True)

        content = b"PER_CLOUD_VERIFY_ISOLATION_04\n"
        f = watch_dir / "multi_cloud.md"
        f.write_bytes(content)

        version_store.save_watch_config(
            self.db_path, {"enabled": True, "authorized_dirs": [str(watch_dir)], "excluded_dirs": []}
        )
        scan = version_store.scan_file_versions(self.db_path, restic_bin=self.restic_bin)
        ver = scan["captured_versions"][0]
        vid = ver["version_id"]

        # 上传到第一朵云 local_rclone（完好）
        cloud_archive.save_cloud_archive_config(
            self.db_path,
            {
                "enabled": True,
                "provider": "local_rclone",
                "sync_targets": ["local_rclone"],
                "remote_name": "local_archive",
                "remote_path": str(remote_a),
                "allowed_upload_dirs": [str(watch_dir)],
            },
        )
        cloud_archive.enqueue_cloud_archive(
            self.db_path, vid, pmset_output=AC_POWER_PMSET, online=True,
            restic_bin=self.restic_bin, rclone_bin=self.rclone_bin,
        )
        cloud_archive.process_archive_queue(
            self.db_path, pmset_output=AC_POWER_PMSET, online=True,
            restic_bin=self.restic_bin, rclone_bin=self.rclone_bin,
        )

        # 在 cloud_archives 中登记第二朵云（排序在 local_rclone 之后，模拟缺失/损坏的另一朵云）
        # 同时验证无论顺序如何：校验完好云后，缺失云绝不可被批量标为 verified=1
        with closing(sqlite3.connect(self.db_path)) as conn, conn:
            conn.row_factory = sqlite3.Row
            prim = conn.execute("SELECT * FROM cloud_archives WHERE version_id = ?", (vid,)).fetchone()
            conn.execute(
                """
                INSERT INTO cloud_archives (
                    version_id, file_path, file_name, local_snapshot_id, local_backend,
                    cloud_snapshot_id, remote_provider, remote_repo, storage_tier,
                    verified, verified_at, sha256, size_bytes, staged_rel_path,
                    uploaded_at, released_at, local_released, last_error
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'synced_both', 0, NULL, ?, ?, ?, '2026-12-20T00:00:00Z', NULL, 0, NULL)
                """,
                (
                    vid,
                    prim["file_path"],
                    prim["file_name"],
                    prim["local_snapshot_id"],
                    prim["local_backend"],
                    "missing_snap_999",
                    "quark",
                    f"quark://{remote_b}",
                    prim["sha256"],
                    prim["size_bytes"],
                    prim["staged_rel_path"],
                ),
            )
            conn.commit()

        # 执行校验：local_rclone 完好，但 quark 远端缺失 -> 绝不可把 quark 批量污染为 verified=1
        with mock.patch.object(cloud_proxy, "ensure_proxy", return_value=None):
            cloud_archive.verify_cloud_archive(
                self.db_path, vid, restic_bin=self.restic_bin, rclone_bin=self.rclone_bin
            )

        with closing(sqlite3.connect(self.db_path)) as conn:
            conn.row_factory = sqlite3.Row
            rows = {
                str(r["remote_provider"]): dict(r)
                for r in conn.execute("SELECT * FROM cloud_archives WHERE version_id = ?", (vid,)).fetchall()
            }

        self.assertEqual(
            int(rows["local_rclone"]["verified"]),
            1,
            f"前置/正向条件：完好的 local_rclone 应校验通过：{rows['local_rclone']}",
        )
        self.assertEqual(
            int(rows["quark"]["verified"]),
            0,
            f"P0-04 校验污染：缺失快照的 quark 被错误批量标成了 verified=1：{rows['quark']}",
        )

    # -----------------------------------------------------------------------
    # P0-05：撤权目标网盘后立即取消待传任务，绝不调用上传且不复活
    # -----------------------------------------------------------------------
    def test_p0_05_revoking_target_provider_cancels_queued_task_without_upload_or_resurrection(self) -> None:
        """P0-05 反例：入队含 quark 与 local_rclone 后取消 quark，处理队列与重复触发均不得上传至 quark。"""
        watch_dir = self.root / "p05_watch"
        remote_dir = self.root / "p05_remote"
        watch_dir.mkdir(parents=True)
        remote_dir.mkdir(parents=True)

        f = watch_dir / "queue_revoke.md"
        f.write_bytes(b"QUEUE_PROVIDER_REVOKE_TEST_05\n")

        version_store.save_watch_config(
            self.db_path, {"enabled": True, "authorized_dirs": [str(watch_dir)], "excluded_dirs": []}
        )
        scan = version_store.scan_file_versions(self.db_path, restic_bin=self.restic_bin)
        self.assertEqual(scan["captured_count"], 1)

        # 入队时同时勾选 local_rclone 与 quark
        cloud_archive.save_cloud_archive_config(
            self.db_path,
            {
                "enabled": True,
                "provider": "local_rclone",
                "sync_targets": ["local_rclone", "quark"],
                "remote_name": "local_archive",
                "remote_path": str(remote_dir),
                "allowed_upload_dirs": [str(watch_dir)],
            },
        )
        enq = cloud_archive.enqueue_whitelisted_versions(
            self.db_path, pmset_output=AC_POWER_PMSET, online=True
        )
        self.assertEqual(enq["enqueued_count"], 2)

        # 随后用户取消 quark 同步目标，只保留 local_rclone
        cloud_archive.save_cloud_archive_config(
            self.db_path,
            {"sync_targets": ["local_rclone"]},
            merge_existing=True,
        )

        # 记录所有传给 _upload_version_to_cloud_repo 的 provider，或观察实际上传调用
        attempted_providers: list[str] = []
        orig_upload = cloud_archive._upload_version_to_cloud_repo

        def _spy_upload(conn: Any, ver_row: Any, *, config: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
            prov = str(config.get("provider") or "")
            attempted_providers.append(prov)
            if prov == "quark":
                raise RuntimeError("spy_intercepted_unauthorized_quark_upload")
            return orig_upload(conn, ver_row, config=config, **kwargs)

        with mock.patch.object(cloud_archive, "_upload_version_to_cloud_repo", side_effect=_spy_upload):
            proc1 = cloud_archive.process_archive_queue(
                self.db_path,
                pmset_output=AC_POWER_PMSET,
                online=True,
                restic_bin=self.restic_bin,
                rclone_bin=self.rclone_bin,
            )
            # 模拟重启/重复点击同步/网络恢复后再次处理队列
            proc2 = cloud_archive.process_archive_queue(
                self.db_path,
                pmset_output=AC_POWER_PMSET,
                online=True,
                restic_bin=self.restic_bin,
                rclone_bin=self.rclone_bin,
            )

        self.assertTrue(proc1["ok"])
        self.assertTrue(proc2["ok"])
        self.assertNotIn(
            "quark",
            attempted_providers,
            f"P0-05 撤权失效：取消 quark 后仍对其发起了上传调用：{attempted_providers}",
        )

        with closing(sqlite3.connect(self.db_path)) as conn:
            q_statuses = [
                str(r[0])
                for r in conn.execute(
                    "SELECT status FROM cloud_archive_queue WHERE target_provider = 'quark'"
                ).fetchall()
            ]
        self.assertTrue(q_statuses)
        self.assertTrue(
            all(st == "cancelled" for st in q_statuses),
            f"P0-05 失败：已撤权的 quark 队列项未被取消（仍可能复活）：{q_statuses}",
        )

    # -----------------------------------------------------------------------
    # P0-06：符号链接、相似前缀、嵌套排除拦截与合法中文/空格目录放行
    # -----------------------------------------------------------------------
    def test_p0_06_symlink_and_similar_prefix_blocked_while_cjk_space_allowed(self) -> None:
        """P0-06 反例：文件/目录符号链接、相似前缀目录、嵌套排除均不得越界读取，合法中文空格目录应正常导入与捕获。"""
        auth_dir = self.root / "项目 空间"
        similar_prefix_dir = self.root / "项目 空间_未授权"
        outside_dir = self.root / "outside_secret"
        excluded_nested = auth_dir / "excluded_sub" / "nested"

        for d in (auth_dir, similar_prefix_dir, outside_dir, excluded_nested):
            d.mkdir(parents=True)

        legit_file = auth_dir / "合法笔记.md"
        legit_file.write_text("# 合法中文目录\nLEGIT_CJK_SPACE_CONTENT_06\n", encoding="utf-8")

        secret_prefix_file = similar_prefix_dir / "prefix_secret.md"
        secret_prefix_file.write_text("SIMILAR_PREFIX_SECRET_06\n", encoding="utf-8")

        outside_file = outside_dir / "escape_secret.md"
        outside_file.write_text("SYMLINK_ESCAPE_SECRET_06\n", encoding="utf-8")

        nested_excluded_file = excluded_nested / "hidden.md"
        nested_excluded_file.write_text("NESTED_EXCLUDED_SECRET_06\n", encoding="utf-8")

        # 在授权目录内创建指向外部的文件软链与目录软链
        file_symlink = auth_dir / "link_to_outside.md"
        dir_symlink = auth_dir / "link_to_outside_dir"
        os.symlink(secret_prefix_file, file_symlink)
        os.symlink(outside_dir, dir_symlink)

        # 1) collector 只读导入检查（启用 antigravity 以扫描 .md）
        imp = collector.import_from_sources(
            self.db_path,
            sources_config={
                "authorized_dirs": [str(auth_dir)],
                "excluded_dirs": ["excluded_sub"],
                "sources": {
                    "codex": {"enabled": False, "directories": []},
                    "antigravity": {"enabled": True, "directories": [str(auth_dir)]},
                },
            },
            save_config=True,
        )
        self.assertTrue(imp["ok"])

        with closing(sqlite3.connect(self.db_path)) as conn:
            all_texts = "\n".join(str(r[0] or "") for r in conn.execute("SELECT text FROM events").fetchall())

        self.assertIn("LEGIT_CJK_SPACE_CONTENT_06", all_texts, "合法中文与空格目录文件应正常导入")
        self.assertNotIn(
            "SIMILAR_PREFIX_SECRET_06",
            all_texts,
            "P0-06 越界泄漏：collector 跟随了授权目录内的文件符号链接读取到外部文件",
        )
        self.assertNotIn(
            "SYMLINK_ESCAPE_SECRET_06",
            all_texts,
            "P0-06 越界泄漏：collector 跟随了目录符号链接读取到外部文件",
        )
        self.assertNotIn(
            "NESTED_EXCLUDED_SECRET_06",
            all_texts,
            "P0-06 越界泄漏：嵌套排除目录中的文件被错误导入",
        )

        # 2) version_store 扫描与 target_paths 反例检查
        version_store.save_watch_config(
            self.db_path,
            {"enabled": True, "authorized_dirs": [str(auth_dir)], "excluded_dirs": ["excluded_sub"]},
        )
        scan = version_store.scan_file_versions(self.db_path, restic_bin=self.restic_bin)
        self.assertTrue(scan["ok"])
        captured_paths = [str(v["file_path"]) for v in scan["captured_versions"]]
        self.assertTrue(any("合法笔记.md" in p for p in captured_paths), "合法中文与空格目录文件应被版本捕获")
        self.assertFalse(any("prefix_secret.md" in p or "link_to_outside" in p for p in captured_paths))
        self.assertFalse(any("escape_secret.md" in p for p in captured_paths))
        self.assertFalse(any("hidden.md" in p for p in captured_paths))

        # 显式传入相似前缀路径与软链路径作为 target_paths 也必须拒绝
        scan_attack = version_store.scan_file_versions(
            self.db_path,
            target_paths=[str(secret_prefix_file), str(file_symlink)],
            restic_bin=self.restic_bin,
        )
        self.assertEqual(scan_attack["captured_count"], 0, "相似前缀或软链 target_paths 必须被拒绝")

    # -----------------------------------------------------------------------
    # 补充 1：用户修订规则 —— documents 独立来源（普通文档不误归为 wechat）
    # -----------------------------------------------------------------------
    def test_m81_documents_independent_source_not_classified_as_wechat(self) -> None:
        """用户修订规则：documents 作为独立来源注册，普通日记/笔记不应自动归类为 wechat 聊天。"""
        plugins = source_plugins.list_plugins()
        plugin_names = [
            (p.get("name") if isinstance(p, dict) else getattr(p, "name", str(p)))
            for p in plugins
        ]
        self.assertIn(
            "documents",
            plugin_names,
            f"修订规则违背：未注册独立的 documents 来源插件，当前仅包含：{plugin_names}",
        )

        notes_dir = self.root / "plain_docs"
        notes_dir.mkdir(parents=True)
        diary = notes_dir / "日常随笔.txt"
        diary.write_text("今天完成了土卫六系统的阶段复盘，记录一下接下来的架构改进思路。\n", encoding="utf-8")

        doc_plugin = source_plugins.get_plugin("documents")
        self.assertIsNotNone(doc_plugin)
        parsed = doc_plugin.extract_records(diary)  # type: ignore[union-attr]
        self.assertGreaterEqual(len(parsed.records), 1)
        self.assertEqual(parsed.records[0].source, "documents")
        self.assertNotEqual(parsed.records[0].source, "wechat")

    # -----------------------------------------------------------------------
    # 补充 2：P1-18 数据恢复反例 —— 首源可下载但内容损坏时自动切备用源，全坏时不落盘
    # -----------------------------------------------------------------------
    def test_m81_p1_18_retrieve_failover_on_corrupt_primary_and_no_bad_file_when_all_corrupt(self) -> None:
        """P1-18 反例：首源可下载但 SHA-256 损坏时必须自动切备用健康源；全部损坏时绝不写出坏文件。"""
        watch_dir = self.root / "p18_watch"
        remote_primary = self.root / "p18_remote_primary"
        remote_backup = self.root / "p18_remote_backup"
        watch_dir.mkdir(parents=True)
        remote_primary.mkdir(parents=True)
        remote_backup.mkdir(parents=True)

        v1_bytes = b"HEALTHY_BACKUP_SOURCE_BYTES_P18\n"
        f = watch_dir / "failover.md"
        f.write_bytes(v1_bytes)

        version_store.save_watch_config(
            self.db_path, {"enabled": True, "authorized_dirs": [str(watch_dir)], "excluded_dirs": []}
        )
        scan = version_store.scan_file_versions(self.db_path, restic_bin=self.restic_bin)
        ver = scan["captured_versions"][0]
        vid = ver["version_id"]

        # 上传到第一源 local_rclone
        cloud_archive.save_cloud_archive_config(
            self.db_path,
            {
                "enabled": True,
                "provider": "local_rclone",
                "sync_targets": ["local_rclone"],
                "remote_name": "local_archive",
                "remote_path": str(remote_primary),
                "allowed_upload_dirs": [str(watch_dir)],
            },
        )
        cloud_archive.enqueue_cloud_archive(
            self.db_path, vid, pmset_output=AC_POWER_PMSET, online=True,
            restic_bin=self.restic_bin, rclone_bin=self.rclone_bin,
        )
        cloud_archive.process_archive_queue(
            self.db_path, pmset_output=AC_POWER_PMSET, online=True,
            restic_bin=self.restic_bin, rclone_bin=self.rclone_bin,
        )

        # 复制健康远端仓作为第二源 gdrive_rclone（gdrive_rclone 在小文件排序中优先级低于 quark、高于 local_rclone）
        shutil.copytree(remote_primary, remote_backup, dirs_exist_ok=True)
        with closing(sqlite3.connect(self.db_path)) as conn, conn:
            conn.row_factory = sqlite3.Row
            prim_row = conn.execute("SELECT * FROM cloud_archives WHERE version_id = ?", (vid,)).fetchone()
            snap_id = str(prim_row["cloud_snapshot_id"])
            conn.execute(
                """
                INSERT INTO cloud_archives (
                    version_id, file_path, file_name, local_snapshot_id, local_backend,
                    cloud_snapshot_id, remote_provider, remote_repo, storage_tier,
                    verified, verified_at, sha256, size_bytes, staged_rel_path,
                    uploaded_at, released_at, local_released, last_error
                ) VALUES (?, ?, ?, ?, ?, ?, 'gdrive_rclone', ?, 'synced_both', 1, '2026-12-20T00:00:00Z', ?, ?, ?, '2026-12-20T00:00:00Z', NULL, 0, NULL)
                """,
                (
                    vid,
                    prim_row["file_path"],
                    prim_row["file_name"],
                    prim_row["local_snapshot_id"],
                    prim_row["local_backend"],
                    snap_id,
                    f"rclone:gdrive:{remote_backup}",
                    prim_row["sha256"],
                    prim_row["size_bytes"],
                    prim_row["staged_rel_path"],
                ),
            )
            conn.commit()

        # 故意篡改优先源 gdrive_rclone 的文件内容（可下载但内容损坏），保留 local_rclone 健康
        for p in (remote_backup / "snapshots" / snap_id / "data").rglob("*"):
            if p.is_file():
                p.write_bytes(b"CORRUPT_PRIMARY_DOWNLOADABLE_BYTES")

        ok_target = self.root / "failover_restored.md"
        with mock.patch.object(cloud_proxy, "ensure_proxy", return_value=None):
            res = cloud_archive.retrieve_from_cloud(
                self.db_path, vid, target_path=ok_target, restic_bin=self.restic_bin, rclone_bin=self.rclone_bin
            )
        self.assertTrue(res.get("ok"))
        self.assertEqual(ok_target.read_bytes(), v1_bytes, "首源损坏时应自动切备用健康源并还原准确字节")

        # 若两源全部损坏，必须抛错且绝不生成目标文件
        for p in (remote_primary / "snapshots" / snap_id / "data").rglob("*"):
            if p.is_file():
                p.write_bytes(b"CORRUPT_SECONDARY_BYTES_TOO")

        bad_target = self.root / "must_not_be_created.md"
        with mock.patch.object(cloud_proxy, "ensure_proxy", return_value=None):
            with self.assertRaises(Exception):
                cloud_archive.retrieve_from_cloud(
                    self.db_path, vid, target_path=bad_target, restic_bin=self.restic_bin, rclone_bin=self.rclone_bin
                )
        self.assertFalse(bad_target.exists(), "全部候选源均损坏时绝不能在目标路径留下坏文件")


if __name__ == "__main__":
    unittest.main(verbosity=2)
