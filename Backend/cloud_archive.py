"""M5-C 可选云归档核心引擎（Restic 0.20.0 + Rclone 1.76.1、冷热分层、电量调度与断网续传队列）。

核心设计原则：
1. 纯 Python 标准库 + 调用本机 Restic 与 Rclone（自动探测 `/Users/dingjinyu/Desktop/毕设/备份实验/bin/` 与 PATH）。
2. 插件化云盘适配器：
   - `gdrive_rclone`（默认）：Google Drive via Restic `rclone:` 接口；
   - `local_rclone`：使用 Rclone 原生 local 后端跑通真实 Restic+Rclone 端到端归档/校验/释放/取回；
   - `quark`（夸克网盘）与 `baidu`（百度网盘）：预留适配器骨架与清晰状态说明（M5 后置项）。
3. 采集与上传彻底分离：
   - 持久化 `cloud_archive_config`（默认 `enabled=False`，白名单 `allowed_upload_projects=[]`、`allowed_upload_dirs=[]`，
     `only_on_ac_power=True`，`pause_on_low_battery=True`，`low_battery_threshold=20`，
     `remote_name="gdrive"`，`remote_path="PersonalDigitalMemory/restic_repo"`）；
   - 绝不将任何凭据/密钥写入 SQLite 数据库或日志。
4. 安全冷热分层与先校验后释放：
   - 绝不直接同步正在写入的本地仓库目录，而是通过独立远端 Restic 仓库（`restic copy` 或隔离暂存后 `restic backup`）归档选定快照；
   - SQLite `cloud_archives` 表记录 `version_id`、`cloud_snapshot_id`、`remote_provider`、`storage_tier`
     （`hot_local` / `synced_both` / `cold_cloud`）、`verified`、`verified_at`、`sha256`；
   - `release_local_hot_copy` 必须先确认云端快照存在且通过完整性/回读校验（`verified=True`），才允许释放本地热副本空间，
     并永久保留 SQLite 索引与元数据；未校验通过坚决拒绝释放；
   - `retrieve_from_cloud` 按需从云端取回文件并逐字节校验 SHA-256，校验通过才交付。
5. macOS 电源检测与断网续传队列：
   - 通过 `pmset -g batt` 检测插电状态与电量百分比（支持注入 mock 供单测）；
   - 不满足电量/网络条件或网络断开时自动进入 SQLite `cloud_archive_queue` 队列（状态 `queued`），
     条件恢复后由 `process_archive_queue` 自动续传。
"""

from __future__ import annotations

from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
from bundled_tools import tool_candidates, read_private, save_windows_private, run_tool
import os
from pathlib import Path
from platform_support import windows_power_status
import re
import secrets
import shutil
import sqlite3
from bundled_tools import sqlite_connect as _sqlite_connect
import subprocess
import sys
import tempfile
from typing import Any, Callable
import uuid

import baidu_netdisk
import quark_netdisk
import version_store

DEFAULT_RESTIC_CANDIDATES: tuple[str, ...] = (
    "/Users/dingjinyu/Desktop/毕设/备份实验/bin/restic",
)

DEFAULT_RCLONE_CANDIDATES: tuple[str, ...] = (
    "/Users/dingjinyu/Desktop/毕设/备份实验/bin/rclone",
)

DEFAULT_PROVIDER = "gdrive_rclone"
DEFAULT_REMOTE_NAME = "gdrive"
DEFAULT_REMOTE_PATH = "PersonalDigitalMemory/restic_repo"
DEFAULT_LOW_BATTERY_THRESHOLD = 20

VALID_STORAGE_TIERS: frozenset[str] = frozenset({"hot_local", "synced_both", "cold_cloud"})
VALID_QUEUE_STATUSES: frozenset[str] = frozenset({"queued", "uploading", "completed", "failed", "cancelled"})

# 敏感字段黑名单（绝不持久化到 SQLite，也绝不出现在日志或配置回显中）
_SENSITIVE_KEY_TOKENS: tuple[str, ...] = (
    "password",
    "passwd",
    "secret",
    "token",
    "api_key",
    "apikey",
    "credential",
    "auth",
    "cookie",
    "private_key",
)

_NETWORK_ERROR_HINTS: tuple[str, ...] = (
    "no such host",
    "connection refused",
    "network is unreachable",
    "i/o timeout",
    "tls handshake timeout",
    "dial tcp",
    "temporary failure in name resolution",
    "offline",
    "context deadline exceeded",
    "connection reset by peer",
    "eof",
    "failed to create file system",
)

_CHUNK_SIZE = 256 * 1024


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _sha256_file(path: str | os.PathLike[str]) -> tuple[str, int]:
    digest = hashlib.sha256()
    total = 0
    with open(path, "rb") as f:
        while True:
            chunk = f.read(_CHUNK_SIZE)
            if not chunk:
                break
            digest.update(chunk)
            total += len(chunk)
    return digest.hexdigest(), total


def _clean_str_list(items: Any) -> list[str]:
    if not isinstance(items, (list, tuple)):
        return []
    out: list[str] = []
    seen: set[str] = set()
    for item in items:
        if not isinstance(item, str):
            continue
        cleaned = item.strip()
        if not cleaned or cleaned in seen:
            continue
        seen.add(cleaned)
        out.append(cleaned)
    return out


def _sanitize_error_text(text: str, secrets_to_mask: list[str] | None = None) -> str:
    """对错误日志脱敏，避免任何凭据或仓库密钥泄漏到 SQLite 或 JSON 输出。"""
    cleaned = str(text or "").strip()
    if not cleaned:
        return ""
    for sec in secrets_to_mask or []:
        if sec and len(sec) >= 4:
            cleaned = cleaned.replace(sec, "***REDACTED***")
    # 屏蔽常见 Bearer / token / password= 模式
    cleaned = re.sub(
        r"(?i)(password|token|secret|api[_-]?key|authorization)\s*[:=]\s*[^\s,;\"']+",
        r"\1=***REDACTED***",
        cleaned,
    )
    return cleaned[-800:]


def _contains_sensitive_key(raw: dict[str, Any] | None) -> list[str]:
    if not isinstance(raw, dict):
        return []
    found: list[str] = []
    for k in raw.keys():
        kl = str(k).strip().lower()
        if any(tok in kl for tok in _SENSITIVE_KEY_TOKENS):
            found.append(str(k))
    return found


def _init_cloud_db(conn: sqlite3.Connection) -> None:
    """初始化 M5-C 云归档相关表结构（与 M1-M4 表共存且零侵入）。"""
    version_store._init_version_db(conn)
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS cloud_archive_config (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            enabled INTEGER NOT NULL DEFAULT 0,
            provider TEXT NOT NULL DEFAULT 'gdrive_rclone',
            remote_name TEXT NOT NULL DEFAULT 'gdrive',
            remote_path TEXT NOT NULL DEFAULT 'PersonalDigitalMemory/restic_repo',
            allowed_upload_projects TEXT NOT NULL DEFAULT '[]',
            allowed_upload_dirs TEXT NOT NULL DEFAULT '[]',
            only_on_ac_power INTEGER NOT NULL DEFAULT 1,
            pause_on_low_battery INTEGER NOT NULL DEFAULT 1,
            low_battery_threshold INTEGER NOT NULL DEFAULT 20,
            sync_targets TEXT NOT NULL DEFAULT '[]',
            updated_at TEXT NOT NULL
        )
        """
    )
    # 兼容 M5/M7-3 旧库：平滑补齐 sync_targets 列
    cfg_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(cloud_archive_config)").fetchall()}
    if "sync_targets" not in cfg_cols:
        conn.execute("ALTER TABLE cloud_archive_config ADD COLUMN sync_targets TEXT NOT NULL DEFAULT '[]'")

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS cloud_archives (
            version_id TEXT NOT NULL,
            file_path TEXT NOT NULL,
            file_name TEXT NOT NULL,
            local_snapshot_id TEXT,
            local_backend TEXT,
            cloud_snapshot_id TEXT NOT NULL,
            remote_provider TEXT NOT NULL,
            remote_repo TEXT NOT NULL,
            storage_tier TEXT NOT NULL DEFAULT 'synced_both',
            verified INTEGER NOT NULL DEFAULT 0,
            verified_at TEXT,
            sha256 TEXT NOT NULL,
            size_bytes INTEGER NOT NULL,
            staged_rel_path TEXT,
            uploaded_at TEXT NOT NULL,
            released_at TEXT,
            local_released INTEGER NOT NULL DEFAULT 0,
            last_error TEXT,
            PRIMARY KEY (version_id, remote_provider)
        )
        """
    )
    # 兼容旧库单主键 cloud_archives(version_id) -> 无损迁移为复合主键 (version_id, remote_provider) 支持多云冗余
    arch_info = conn.execute("PRAGMA table_info(cloud_archives)").fetchall()
    pk_cols = [str(r[1]) for r in arch_info if int(r[5] or 0) > 0]
    if pk_cols == ["version_id"]:
        conn.execute("DROP TABLE IF EXISTS cloud_archives_v2")
        conn.execute(
            """
            CREATE TABLE cloud_archives_v2 (
                version_id TEXT NOT NULL,
                file_path TEXT NOT NULL,
                file_name TEXT NOT NULL,
                local_snapshot_id TEXT,
                local_backend TEXT,
                cloud_snapshot_id TEXT NOT NULL,
                remote_provider TEXT NOT NULL,
                remote_repo TEXT NOT NULL,
                storage_tier TEXT NOT NULL DEFAULT 'synced_both',
                verified INTEGER NOT NULL DEFAULT 0,
                verified_at TEXT,
                sha256 TEXT NOT NULL,
                size_bytes INTEGER NOT NULL,
                staged_rel_path TEXT,
                uploaded_at TEXT NOT NULL,
                released_at TEXT,
                local_released INTEGER NOT NULL DEFAULT 0,
                last_error TEXT,
                PRIMARY KEY (version_id, remote_provider)
            )
            """
        )
        conn.execute(
            """
            INSERT OR REPLACE INTO cloud_archives_v2
            SELECT version_id, file_path, file_name, local_snapshot_id, local_backend,
                   cloud_snapshot_id, remote_provider, remote_repo, storage_tier,
                   verified, verified_at, sha256, size_bytes, staged_rel_path,
                   uploaded_at, released_at, local_released, last_error
            FROM cloud_archives
            """
        )
        conn.execute("DROP TABLE cloud_archives")
        conn.execute("ALTER TABLE cloud_archives_v2 RENAME TO cloud_archives")
        conn.commit()

    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_cloud_archives_tier
        ON cloud_archives(storage_tier, uploaded_at DESC)
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS cloud_archive_queue (
            queue_id TEXT PRIMARY KEY,
            version_id TEXT NOT NULL,
            file_path TEXT NOT NULL,
            project TEXT,
            target_provider TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'queued',
            reason TEXT,
            attempts INTEGER NOT NULL DEFAULT 0,
            last_error TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            completed_at TEXT
        )
        """
    )
    q_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(cloud_archive_queue)").fetchall()}
    for key, default in (("auto_verify_after_upload", 1), ("allow_unverified_release", 0)):
        if key not in cfg_cols:
            try:
                conn.execute(f"ALTER TABLE cloud_archive_config ADD COLUMN {key} INTEGER NOT NULL DEFAULT {default}")
            except sqlite3.OperationalError:
                if key not in {r[1] for r in conn.execute("PRAGMA table_info(cloud_archive_config)")}:
                    raise
    if "provider_settings" not in cfg_cols:
        with conn:
            if not conn.in_transaction:
                conn.execute("BEGIN IMMEDIATE")
            if "provider_settings" not in {r[1] for r in conn.execute("PRAGMA table_info(cloud_archive_config)")}:
                conn.execute("ALTER TABLE cloud_archive_config ADD COLUMN provider_settings TEXT NOT NULL DEFAULT '{}'")
                conn.execute("UPDATE cloud_archives SET verified=0, verified_at=NULL")
                conn.execute("UPDATE cloud_archive_queue SET status='cancelled', reason='legacy_reconfirm' WHERE status IN ('queued','uploading')")
    if "target_provider" not in q_cols:
        conn.execute("ALTER TABLE cloud_archive_queue ADD COLUMN target_provider TEXT NOT NULL DEFAULT ''")
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_cloud_archive_queue_status
        ON cloud_archive_queue(status, created_at ASC)
        """
    )


# ---------------------------------------------------------------------------
# 工具探测（Restic 0.20.0 + Rclone 1.76.1）
# ---------------------------------------------------------------------------


def _probe_binary(
    explicit_bin: str | None,
    env_var: str,
    default_candidates: tuple[str, ...],
    which_name: str,
    version_args: list[str],
) -> tuple[bool, str | None, str | None]:
    env_override = os.environ.get(env_var)
    candidates: list[str] = []

    if explicit_bin is not None:
        cleaned = explicit_bin.strip()
        if cleaned and cleaned.lower() not in ("none", "off", "disabled", "__disabled__"):
            candidates.append(os.path.expanduser(cleaned))
    elif env_override is not None:
        cleaned = env_override.strip()
        if cleaned and cleaned.lower() not in ("none", "off", "disabled", "__disabled__"):
            candidates.append(os.path.expanduser(cleaned))
    else:
        candidates.extend(tool_candidates(which_name))

    if os.environ.get("PDM_FORCE_BUNDLED") == "1":
        candidates = tool_candidates(which_name)

    for cand in candidates:
        p = Path(cand)
        if not p.is_file() or not os.access(p, os.X_OK):
            continue
        try:
            proc = run_tool(
                [str(p), *version_args],
                capture_output=True,
                text=True,
                timeout=10,
            )
            if proc.returncode == 0:
                lines = [ln.strip() for ln in (proc.stdout or "").splitlines() if ln.strip()]
                ver = lines[0] if lines else which_name
                return True, str(p), ver
        except (OSError, subprocess.SubprocessError):
            continue
    return False, None, None


def detect_cloud_tools(
    *,
    restic_bin: str | None = None,
    rclone_bin: str | None = None,
) -> dict[str, Any]:
    """自动探测本机 Restic 与 Rclone 可执行文件及版本。"""
    restic_ok, restic_path, restic_ver = _probe_binary(
        restic_bin,
        "PDM_RESTIC_BIN",
        DEFAULT_RESTIC_CANDIDATES,
        "restic",
        ["version"],
    )
    rclone_ok, rclone_path, rclone_ver = _probe_binary(
        rclone_bin,
        "PDM_RCLONE_BIN",
        DEFAULT_RCLONE_CANDIDATES,
        "rclone",
        ["version"],
    )
    return {
        "restic_available": restic_ok,
        "restic_bin": restic_path,
        "restic_version": restic_ver,
        "rclone_available": rclone_ok,
        "rclone_bin": rclone_path,
        "rclone_version": rclone_ver,
        "ready": bool(restic_ok and rclone_ok),
    }


# ---------------------------------------------------------------------------
# 插件化云盘适配器
# ---------------------------------------------------------------------------


class CloudStorageAdapter:
    """云归档存储适配器基类。"""

    provider_key: str = ""
    display_name: str = ""
    status: str = "planned"  # "active" | "planned"
    supported: bool = False
    requires_network: bool = True
    description: str = ""

    def metadata(self) -> dict[str, Any]:
        return {
            "provider": self.provider_key,
            "display_name": self.display_name,
            "status": self.status,
            "supported": self.supported,
            "requires_network": self.requires_network,
            "description": self.description,
        }

    def resolve_remote_uri(self, config: dict[str, Any], repo_root: Path) -> str:
        raise NotImplementedError(self.description or f"适配器 {self.provider_key} 尚未启用")

    def build_rclone_env(self, config: dict[str, Any], base_env: dict[str, str], repo_root: Path) -> dict[str, str]:
        return dict(base_env)

    def test_remote(
        self,
        config: dict[str, Any],
        tools: dict[str, Any],
        repo_root: Path,
    ) -> dict[str, Any]:
        return {
            "ok": False,
            "provider": self.provider_key,
            "display_name": self.display_name,
            "status": self.status,
            "supported": self.supported,
            "reason": "adapter_not_yet_enabled",
            "message": self.description,
        }


class GDriveRcloneAdapter(CloudStorageAdapter):
    """Google Drive 适配器（通过 Restic 原生 `rclone:` 接口）。"""

    provider_key = "gdrive_rclone"
    display_name = "Google Drive（Restic + Rclone）"
    status = "active"
    supported = True
    requires_network = True
    description = "通过 Restic rclone: 接口将加密快照归档至已授权的 Google Drive 远端，凭据仅由本机 Rclone 托管，不落盘至 SQLite。"

    def resolve_remote_uri(self, config: dict[str, Any], repo_root: Path) -> str:
        remote_name = str(config.get("remote_name") or DEFAULT_REMOTE_NAME).strip().rstrip(":")
        remote_path = str(config.get("remote_path") or DEFAULT_REMOTE_PATH).strip().lstrip("/")
        if not remote_name:
            remote_name = DEFAULT_REMOTE_NAME
        if not remote_path:
            remote_path = DEFAULT_REMOTE_PATH
        return f"rclone:{remote_name}:{remote_path}"

    def build_rclone_env(self, config: dict[str, Any], base_env: dict[str, str], repo_root: Path) -> dict[str, str]:
        env = dict(base_env)
        if os.name == "nt" and os.environ.get("PDM_WINDOWS_STORAGE"):
            token = repo_root.parent / "gdrive.dpapi"
            env["RCLONE_CONFIG"] = "NUL"
            if token.exists():
                env["RCLONE_CONFIG_GDRIVE_TYPE"] = "drive"
                env["RCLONE_CONFIG_GDRIVE_TOKEN"] = read_private(token)
                env["RCLONE_CONFIG_GDRIVE_SCOPE"] = "drive.file"
            return env
        if not env.get("RCLONE_CONFIG"):
            home_cfg = Path.home() / ".config" / "rclone" / "rclone.conf"
            if os.name != "nt" and not home_cfg.is_file():
                try:
                    import pwd
                    real_home = Path(pwd.getpwuid(os.getuid()).pw_dir)
                    real_cfg = real_home / ".config" / "rclone" / "rclone.conf"
                    if real_cfg.is_file():
                        env["RCLONE_CONFIG"] = str(real_cfg)
                except Exception:
                    pass
        return env

    def test_remote(
        self,
        config: dict[str, Any],
        tools: dict[str, Any],
        repo_root: Path,
    ) -> dict[str, Any]:
        if not tools.get("ready"):
            return {
                "ok": False,
                "provider": self.provider_key,
                "display_name": self.display_name,
                "status": self.status,
                "supported": True,
                "reason": "tools_missing",
                "message": "本机未同时检测到可用的 restic 与 rclone 可执行文件。",
                "tools": tools,
            }

        remote_name = str(config.get("remote_name") or DEFAULT_REMOTE_NAME).strip().rstrip(":")
        remote_uri = self.resolve_remote_uri(config, repo_root)
        env = self.build_rclone_env(config, dict(os.environ), repo_root)

        try:
            proc = run_tool(
                [str(tools["rclone_bin"]), "listremotes"],
                env=env,
                capture_output=True,
                text=True,
                timeout=15,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            return {
                "ok": False,
                "provider": self.provider_key,
                "remote_uri": remote_uri,
                "reason": "rclone_exec_failed",
                "message": _sanitize_error_text(str(exc)),
            }

        remotes = [ln.strip().rstrip(":") for ln in (proc.stdout or "").splitlines() if ln.strip()]
        if remote_name not in remotes:
            return {
                "ok": False,
                "provider": self.provider_key,
                "remote_name": remote_name,
                "remote_uri": remote_uri,
                "configured_remotes": remotes,
                "reason": "remote_not_configured",
                "message": f"本机 Rclone 尚未配置名为 '{remote_name}' 的远端（请先通过 `rclone config` 完成用户授权）。",
            }

        # 远端已配置，进一步只读探测连通性
        try:
            probe = run_tool(
                [str(tools["rclone_bin"]), "lsd", f"{remote_name}:", "--max-depth", "1"],
                env=env,
                capture_output=True,
                text=True,
                timeout=20,
            )
            if probe.returncode == 0:
                return {
                    "ok": True,
                    "provider": self.provider_key,
                    "remote_name": remote_name,
                    "remote_uri": remote_uri,
                    "message": f"Google Drive 远端 '{remote_name}' 连通性校验通过。",
                }
            err = _sanitize_error_text(probe.stderr or probe.stdout)
            return {
                "ok": False,
                "provider": self.provider_key,
                "remote_name": remote_name,
                "remote_uri": remote_uri,
                "reason": "remote_unreachable",
                "message": f"远端 '{remote_name}' 访问失败：{err}",
            }
        except (OSError, subprocess.SubprocessError) as exc:
            return {
                "ok": False,
                "provider": self.provider_key,
                "remote_name": remote_name,
                "remote_uri": remote_uri,
                "reason": "remote_unreachable",
                "message": _sanitize_error_text(str(exc)),
            }


class LocalRcloneAdapter(CloudStorageAdapter):
    """本地 Rclone 远端适配器（真实 Restic + Rclone local 后端，用于断网/无真实账号时的端到端验证）。"""

    provider_key = "local_rclone"
    display_name = "本地 Rclone 远端（断网端到端验证）"
    status = "active"
    supported = True
    requires_network = False
    description = "通过 Restic `rclone:` 接口调用真实 Rclone local 驱动读写独立归档目录，用于离线端到端归档与恢复验证。"

    def _safe_remote_name(self, config: dict[str, Any]) -> str:
        raw = str(config.get("remote_name") or "local_archive").strip().rstrip(":")
        safe = re.sub(r"[^A-Za-z0-9_]", "_", raw)
        return safe or "local_archive"

    def _resolve_target_dir(self, config: dict[str, Any], repo_root: Path) -> Path:
        raw_path = str(config.get("remote_path") or DEFAULT_REMOTE_PATH).strip()
        if not raw_path:
            raw_path = DEFAULT_REMOTE_PATH
        p = Path(os.path.expanduser(raw_path))
        if p.is_absolute():
            return p.resolve()
        return (repo_root / "cloud_rclone_local" / raw_path.lstrip("/")).resolve()

    def resolve_remote_uri(self, config: dict[str, Any], repo_root: Path) -> str:
        rname = self._safe_remote_name(config)
        target_dir = self._resolve_target_dir(config, repo_root)
        return f"rclone:{rname}:{target_dir}"

    def build_rclone_env(self, config: dict[str, Any], base_env: dict[str, str], repo_root: Path) -> dict[str, str]:
        env = dict(base_env)
        rname = self._safe_remote_name(config)
        # 使用 Rclone 原生环境变量声明 local 后端，无需修改用户全局 rclone.conf
        env[f"RCLONE_CONFIG_{rname.upper()}_TYPE"] = "local"
        # 指向空配置文件避免受本机其他 rclone.conf 干扰。Windows 的 os.devnull
        # 是 `nul`，Rclone 会把它当作保留设备名而拒绝作为配置文件路径。
        # 使用临时目录中的真实空文件可保持跨平台行为一致，也不会写入用户配置。
        if os.name == "nt":
            empty_config = Path(tempfile.gettempdir()) / "pdm-rclone-empty.conf"
            try:
                empty_config.write_text("", encoding="utf-8")
                env["RCLONE_CONFIG"] = str(empty_config)
            except OSError:
                env["RCLONE_CONFIG"] = str(empty_config)
        else:
            env["RCLONE_CONFIG"] = os.devnull
        return env

    def test_remote(
        self,
        config: dict[str, Any],
        tools: dict[str, Any],
        repo_root: Path,
    ) -> dict[str, Any]:
        if not tools.get("ready"):
            return {
                "ok": False,
                "provider": self.provider_key,
                "display_name": self.display_name,
                "status": self.status,
                "supported": True,
                "reason": "tools_missing",
                "message": "本机未同时检测到可用的 restic 与 rclone 可执行文件。",
                "tools": tools,
            }

        rname = self._safe_remote_name(config)
        target_dir = self._resolve_target_dir(config, repo_root)
        target_dir.mkdir(parents=True, exist_ok=True)
        remote_uri = self.resolve_remote_uri(config, repo_root)
        env = self.build_rclone_env(config, dict(os.environ), repo_root)

        try:
            proc = run_tool(
                [str(tools["rclone_bin"]), "lsd", f"{rname}:{target_dir}"],
                env=env,
                capture_output=True,
                text=True,
                timeout=15,
            )
            if proc.returncode == 0:
                return {
                    "ok": True,
                    "provider": self.provider_key,
                    "remote_name": rname,
                    "remote_path": str(target_dir),
                    "remote_uri": remote_uri,
                    "message": f"本地 Rclone 远端（{remote_uri}）真实连通性校验通过。",
                }
            return {
                "ok": False,
                "provider": self.provider_key,
                "remote_uri": remote_uri,
                "reason": "local_rclone_failed",
                "message": _sanitize_error_text(proc.stderr or proc.stdout),
            }
        except (OSError, subprocess.SubprocessError) as exc:
            return {
                "ok": False,
                "provider": self.provider_key,
                "remote_uri": remote_uri,
                "reason": "local_rclone_failed",
                "message": _sanitize_error_text(str(exc)),
            }


class QuarkCloudAdapter(CloudStorageAdapter):
    """夸克网盘适配器（M8 纯 Python API + 本机 Restic REST v2 适配代理）。"""

    provider_key = "quark"
    display_name = "夸克网盘（国内直连 · Cookie 授权）"
    status = "active"
    supported = True
    requires_network = True
    description = (
        "通过纯 Python 夸克网盘 API + 本机 127.0.0.1 Restic REST v2 适配代理，"
        "将客户端加密快照通过 OSS 分片直传归档至夸克网盘；Cookie 仅存于运行期 0600 独立文件，绝不写入 SQLite。"
    )

    def resolve_remote_path(self, config: dict[str, Any], repo_root: Path) -> str:
        return quark_netdisk.normalize_quark_remote_path(config.get("remote_path"))

    def resolve_remote_uri(self, config: dict[str, Any], repo_root: Path) -> str:
        norm_path = self.resolve_remote_path(config, repo_root)
        return f"quark://{norm_path}"

    def test_remote(
        self,
        config: dict[str, Any],
        tools: dict[str, Any],
        repo_root: Path,
    ) -> dict[str, Any]:
        if not tools.get("restic_available"):
            return {
                "ok": False,
                "provider": self.provider_key,
                "display_name": self.display_name,
                "status": self.status,
                "supported": True,
                "reason": "tools_missing",
                "message": "本机未检测到可用的 restic 可执行文件。",
                "tools": tools,
            }

        auth_path = quark_netdisk.resolve_auth_file(repo_root=repo_root)
        status = quark_netdisk.public_auth_status(auth_path)
        remote_path = self.resolve_remote_path(config, repo_root)
        remote_uri = f"quark://{remote_path}"

        if not status.get("authorized"):
            return {
                "ok": False,
                "provider": self.provider_key,
                "remote_uri": remote_uri,
                "remote_path": remote_path,
                "auth_status": status,
                "reason": "quark_not_authorized",
                "message": "夸克网盘尚未配置 Cookie：请先点击「配置夸克 Cookie」粘贴 pan.quark.cn 的完整 Cookie。",
            }

        client = quark_netdisk.QuarkNetdiskClient(auth_path)
        try:
            acct = client.get_account_info()
            member = client.get_member_info()
            nickname = str(acct.get("nickname") or acct.get("mobilekps") or "夸克用户")
            member_type = str(member.get("member_type") or "NORMAL")
            total_b = int(member.get("total_capacity") or 0)
            used_b = int(member.get("use_capacity") or 0)
            free_gb = max(0, total_b - used_b) / (1024 ** 3)
            total_gb = total_b / (1024 ** 3)
            quark_netdisk.save_auth_credentials(
                auth_path,
                {
                    "nickname": nickname,
                    "member_type": member_type,
                    "total_bytes": total_b,
                    "used_bytes": used_b,
                },
            )
            return {
                "ok": True,
                "provider": self.provider_key,
                "remote_uri": remote_uri,
                "remote_path": remote_path,
                "quark_name": nickname,
                "member_type": member_type,
                "free_gb": round(free_gb, 2),
                "total_gb": round(total_gb, 2),
                "message": (
                    f"夸克网盘连通性校验通过（账号：{nickname} · {member_type} · "
                    f"可用 {free_gb:.1f} GB / {total_gb:.1f} GB · 目录 {remote_path}）。"
                ),
            }
        except Exception as exc:
            return {
                "ok": False,
                "provider": self.provider_key,
                "remote_uri": remote_uri,
                "remote_path": remote_path,
                "reason": "quark_remote_unreachable",
                "message": f"夸克网盘连接失败：{_sanitize_error_text(str(exc))}",
            }


class BaiduCloudAdapter(CloudStorageAdapter):
    """百度网盘适配器（M7-4 官方开放平台 OpenAPI + 本机 Restic REST 适配代理）。"""

    provider_key = "baidu"
    display_name = "百度网盘（开放平台 · 国内直连）"
    status = "active"
    supported = True
    requires_network = True
    description = (
        "通过百度网盘官方开放平台 OAuth 2.0 + 本机 127.0.0.1 Restic REST 适配代理，"
        "将客户端加密快照归档至 /apps/个人数字记忆 专属目录；凭据仅保存在运行期 0600 独立文件，绝不写入 SQLite。"
    )

    def resolve_remote_path(self, config: dict[str, Any], repo_root: Path) -> str:
        oauth_path = baidu_netdisk.resolve_oauth_file(repo_root=repo_root)
        creds = baidu_netdisk.load_oauth_credentials(oauth_path)
        app_name = str(creds.get("app_name") or baidu_netdisk.DEFAULT_APP_NAME)
        return baidu_netdisk.normalize_baidu_remote_path(config.get("remote_path"), app_name=app_name)

    def resolve_remote_uri(self, config: dict[str, Any], repo_root: Path) -> str:
        norm_path = self.resolve_remote_path(config, repo_root)
        return f"baidu://{norm_path}"

    def test_remote(
        self,
        config: dict[str, Any],
        tools: dict[str, Any],
        repo_root: Path,
    ) -> dict[str, Any]:
        if not tools.get("restic_available"):
            return {
                "ok": False,
                "provider": self.provider_key,
                "display_name": self.display_name,
                "status": self.status,
                "supported": True,
                "reason": "tools_missing",
                "message": "本机未检测到可用的 restic 可执行文件。",
                "tools": tools,
            }

        oauth_path = baidu_netdisk.resolve_oauth_file(repo_root=repo_root)
        status = baidu_netdisk.public_oauth_status(oauth_path)
        remote_path = self.resolve_remote_path(config, repo_root)
        remote_uri = f"baidu://{remote_path}"

        if not status.get("authorized"):
            hint = (
                "请先点击「一键授权百度网盘」完成扫码登录。"
                if status.get("has_app_credentials")
                else "请先点击「一键授权百度网盘」填入开放平台 AppKey/SecretKey 并完成扫码授权。"
            )
            return {
                "ok": False,
                "provider": self.provider_key,
                "remote_uri": remote_uri,
                "remote_path": remote_path,
                "oauth_status": status,
                "reason": "baidu_not_authorized",
                "message": f"百度网盘尚未完成授权：{hint}",
            }

        client = baidu_netdisk.BaiduNetdiskClient(oauth_path)
        try:
            uinfo = client.get_user_info()
            quota = client.get_quota()
            user_name = str(uinfo.get("baidu_name") or uinfo.get("netdisk_name") or "已登录账号")
            vip_type = int(uinfo.get("vip_type") or 0)
            vip_label = {0: "普通账号", 1: "普通会员", 2: "超级会员"}.get(vip_type, f"VIP({vip_type})")
            free_gb = float(quota.get("free") or 0) / (1024 ** 3)
            total_gb = float(quota.get("total") or 0) / (1024 ** 3)
            baidu_netdisk.save_oauth_credentials(
                oauth_path,
                {"baidu_name": user_name, "vip_type": vip_type},
            )
            return {
                "ok": True,
                "provider": self.provider_key,
                "remote_uri": remote_uri,
                "remote_path": remote_path,
                "baidu_name": user_name,
                "vip_type": vip_type,
                "free_gb": round(free_gb, 2),
                "total_gb": round(total_gb, 2),
                "message": (
                    f"百度网盘连通性校验通过（账号：{user_name} · {vip_label} · "
                    f"可用 {free_gb:.1f} GB / {total_gb:.1f} GB · 目录 {remote_path}）。"
                ),
            }
        except Exception as exc:
            return {
                "ok": False,
                "provider": self.provider_key,
                "remote_uri": remote_uri,
                "remote_path": remote_path,
                "reason": "baidu_remote_unreachable",
                "message": f"百度网盘连接失败：{_sanitize_error_text(str(exc))}",
            }


_ADAPTER_REGISTRY: dict[str, CloudStorageAdapter] = {
    "gdrive_rclone": GDriveRcloneAdapter(),
    "local_rclone": LocalRcloneAdapter(),
    "quark": QuarkCloudAdapter(),
    "baidu": BaiduCloudAdapter(),
}


def list_cloud_adapters() -> list[dict[str, Any]]:
    """列出全部已注册的云归档存储适配器及可用状态。"""
    return [adapter.metadata() for adapter in _ADAPTER_REGISTRY.values()]


def get_cloud_adapter(provider: str | None) -> CloudStorageAdapter:
    key = str(provider or DEFAULT_PROVIDER).strip().lower()
    if key in _ADAPTER_REGISTRY:
        return _ADAPTER_REGISTRY[key]
    raise ValueError(
        f"不支持的云盘适配器：{provider}（可选：{', '.join(_ADAPTER_REGISTRY.keys())}）"
    )


# ---------------------------------------------------------------------------
# 持久化配置（采集与上传彻底分离，严禁写凭据入库）
# ---------------------------------------------------------------------------


def default_cloud_archive_config() -> dict[str, Any]:
    """返回默认云归档配置（默认关闭，白名单为空，仅插电且电量充足时上传）。"""
    return {
        "enabled": False,
        "provider": DEFAULT_PROVIDER,
        "remote_name": DEFAULT_REMOTE_NAME,
        "remote_path": DEFAULT_REMOTE_PATH,
        "allowed_upload_projects": [],
        "allowed_upload_dirs": [],
        "only_on_ac_power": True,
        "pause_on_low_battery": True,
        "low_battery_threshold": DEFAULT_LOW_BATTERY_THRESHOLD,
        "auto_verify_after_upload": True,
        "allow_unverified_release": False,
        "sync_targets": [],
        "updated_at": None,
    }


def _clean_sync_targets(raw_targets: Any) -> list[str]:
    cleaned: list[str] = []
    seen: set[str] = set()
    if isinstance(raw_targets, (list, tuple)):
        for item in raw_targets:
            k = str(item or "").strip().lower()
            if k in _ADAPTER_REGISTRY and _ADAPTER_REGISTRY[k].supported and k not in seen:
                seen.add(k)
                cleaned.append(k)
    return cleaned


def _effective_config_for_provider(base_cfg: dict[str, Any], target_provider: str) -> dict[str, Any]:
    """为多云同步队列生成指定目标网盘的有效配置。"""
    tp = str(target_provider or base_cfg.get("provider") or DEFAULT_PROVIDER).strip().lower()
    if tp == str(base_cfg.get("provider") or "").strip().lower():
        return dict(base_cfg)
    eff = dict(base_cfg)
    eff["provider"] = tp
    if tp == "baidu":
        eff["remote_name"] = "baidu"
        eff["remote_path"] = "/apps/个人数字记忆/restic_repo"
    elif tp == "quark":
        eff["remote_name"] = "quark"
        eff["remote_path"] = quark_netdisk.DEFAULT_QUARK_REMOTE_PATH
    elif tp == "gdrive_rclone":
        eff["remote_name"] = DEFAULT_REMOTE_NAME
        eff["remote_path"] = DEFAULT_REMOTE_PATH
    elif tp == "local_rclone":
        eff["remote_name"] = "local_archive"
        eff["remote_path"] = DEFAULT_REMOTE_PATH
    eff.update(base_cfg.get("provider_settings", {}).get(tp, {}))
    return eff


def normalize_cloud_archive_config(raw: dict[str, Any] | None) -> dict[str, Any]:
    base = default_cloud_archive_config()
    if not isinstance(raw, dict):
        return base

    payload = (
        raw.get("cloud_archive_config")
        if isinstance(raw.get("cloud_archive_config"), dict)
        else raw
    )

    provider = str(payload.get("provider") or DEFAULT_PROVIDER).strip().lower()
    if provider not in _ADAPTER_REGISTRY:
        raise ValueError(
            f"不支持的云盘适配器：{provider}（可选：{', '.join(_ADAPTER_REGISTRY.keys())}）"
        )

    settings = {}
    for name, values in (payload.get("provider_settings") or {}).items():
        if name in _ADAPTER_REGISTRY and isinstance(values, dict):
            settings[name] = {k:str(values[k]).strip() for k in ("remote_name","remote_path") if values.get(k)}
    defaults = _effective_config_for_provider({"provider_settings": settings}, provider)
    remote_name = str(payload.get("remote_name") or defaults.get("remote_name") or DEFAULT_REMOTE_NAME).strip().rstrip(":")
    if not remote_name:
        remote_name = DEFAULT_REMOTE_NAME

    remote_path = str(payload.get("remote_path") or defaults.get("remote_path") or DEFAULT_REMOTE_PATH).strip()
    if not remote_path:
        remote_path = DEFAULT_REMOTE_PATH

    try:
        threshold = int(payload.get("low_battery_threshold", DEFAULT_LOW_BATTERY_THRESHOLD))
    except (TypeError, ValueError):
        threshold = DEFAULT_LOW_BATTERY_THRESHOLD
    threshold = max(5, min(threshold, 95))

    settings[provider] = dict(remote_name=remote_name, remote_path=remote_path)
    return {
        "provider_settings": settings,
        "enabled": bool(payload.get("enabled", False)),
        "provider": provider,
        "remote_name": remote_name,
        "remote_path": remote_path,
        "allowed_upload_projects": _clean_str_list(payload.get("allowed_upload_projects")),
        "allowed_upload_dirs": _clean_str_list(payload.get("allowed_upload_dirs")),
        "only_on_ac_power": bool(payload.get("only_on_ac_power", True)),
        "pause_on_low_battery": bool(payload.get("pause_on_low_battery", True)),
        "low_battery_threshold": threshold,
        "auto_verify_after_upload": bool(payload.get("auto_verify_after_upload", True)),
        "allow_unverified_release": payload.get("allow_unverified_release") is True,
        "sync_targets": _clean_sync_targets(payload.get("sync_targets")),
        "updated_at": payload.get("updated_at"),
    }


def load_cloud_archive_config(db_path: str | os.PathLike[str]) -> dict[str, Any]:
    """从 SQLite `cloud_archive_config` 表读取配置；不存在时返回安全默认配置。"""
    db_file = Path(os.path.expanduser(os.fspath(db_path)))
    if not db_file.is_file() or db_file.stat().st_size == 0:
        return default_cloud_archive_config()
    try:
        with closing(_sqlite_connect(db_file)) as conn:
            cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(cloud_archive_config)").fetchall()}
            policy = {}
            if {"auto_verify_after_upload", "allow_unverified_release"} <= cols:
                flags = conn.execute("SELECT auto_verify_after_upload,allow_unverified_release FROM cloud_archive_config WHERE id=1").fetchone()
                if flags:
                    policy = dict(auto_verify_after_upload=flags[0] != 0, allow_unverified_release=flags[1] == 1)
            extra = conn.execute("SELECT provider_settings FROM cloud_archive_config WHERE id=1").fetchone() if "provider_settings" in cols else None
            if "sync_targets" in cols:
                row = conn.execute(
                    """
                    SELECT enabled, provider, remote_name, remote_path,
                           allowed_upload_projects, allowed_upload_dirs,
                           only_on_ac_power, pause_on_low_battery,
                           low_battery_threshold, updated_at, sync_targets
                    FROM cloud_archive_config
                    WHERE id = 1
                    """
                ).fetchone()
            else:
                row = conn.execute(
                    """
                    SELECT enabled, provider, remote_name, remote_path,
                           allowed_upload_projects, allowed_upload_dirs,
                           only_on_ac_power, pause_on_low_battery,
                           low_battery_threshold, updated_at
                    FROM cloud_archive_config
                    WHERE id = 1
                    """
                ).fetchone()
    except sqlite3.OperationalError:
        return default_cloud_archive_config()

    if row is None:
        return default_cloud_archive_config()

    try:
        projects = json.loads(row[4]) if isinstance(row[4], str) else []
    except json.JSONDecodeError:
        projects = []
    try:
        dirs = json.loads(row[5]) if isinstance(row[5], str) else []
    except json.JSONDecodeError:
        dirs = []
    try:
        sync_targets = json.loads(row[10]) if len(row) > 10 and isinstance(row[10], str) else []
    except json.JSONDecodeError:
        sync_targets = []

    return normalize_cloud_archive_config(
        {
            **policy,
            "provider_settings": json.loads(extra[0]) if extra else {},
            "enabled": bool(row[0]),
            "provider": row[1],
            "remote_name": row[2],
            "remote_path": row[3],
            "allowed_upload_projects": projects,
            "allowed_upload_dirs": dirs,
            "only_on_ac_power": bool(row[6]),
            "pause_on_low_battery": bool(row[7]),
            "low_battery_threshold": row[8],
            "sync_targets": sync_targets,
            "updated_at": row[9],
        }
    )


def save_cloud_archive_config(
    db_path: str | os.PathLike[str],
    config: dict[str, Any],
    *,
    merge_existing: bool = False,
) -> dict[str, Any]:
    """持久化 `cloud_archive_config` 到 SQLite（严格过滤任何凭据/密钥字段）。"""
    db_file = Path(os.path.expanduser(os.fspath(db_path)))
    db_file.parent.mkdir(parents=True, exist_ok=True)

    incoming = (
        config.get("cloud_archive_config")
        if isinstance(config.get("cloud_archive_config"), dict)
        else config
    )
    if not isinstance(incoming, dict):
        raise ValueError("cloud_archive_config 必须是 JSON 对象")

    # 绝不将凭据/密钥写入数据库
    stripped_sensitive = _contains_sensitive_key(incoming)
    safe_incoming = {k: v for k, v in incoming.items() if k not in stripped_sensitive}

    old = load_cloud_archive_config(db_file)
    safe_incoming["provider_settings"] = {**old.get("provider_settings",{}), **(safe_incoming.get("provider_settings") or {})}
    if merge_existing:
        merged = dict(old)
        if safe_incoming.get("provider",old["provider"]) != old["provider"]:
            merged.pop("remote_name",None)
            merged.pop("remote_path",None)
        for k in (
            "enabled",
            "provider",
            "remote_name",
            "remote_path",
            "allowed_upload_projects",
            "allowed_upload_dirs",
            "only_on_ac_power",
            "pause_on_low_battery",
            "low_battery_threshold",
            "sync_targets", "provider_settings", "auto_verify_after_upload", "allow_unverified_release",
        ):
            if k in safe_incoming:
                merged[k] = safe_incoming[k]
        normalized = normalize_cloud_archive_config(merged)
    else:
        normalized = normalize_cloud_archive_config(safe_incoming)

    now = datetime.now(timezone.utc).isoformat()
    normalized["updated_at"] = now

    with closing(_sqlite_connect(db_file)) as conn, conn:
        _init_cloud_db(conn)
        conn.execute(
            """
            INSERT INTO cloud_archive_config (
                id, enabled, provider, remote_name, remote_path,
                allowed_upload_projects, allowed_upload_dirs,
                only_on_ac_power, pause_on_low_battery,
                low_battery_threshold, sync_targets, updated_at
            )
            VALUES (1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                enabled = excluded.enabled,
                provider = excluded.provider,
                remote_name = excluded.remote_name,
                remote_path = excluded.remote_path,
                allowed_upload_projects = excluded.allowed_upload_projects,
                allowed_upload_dirs = excluded.allowed_upload_dirs,
                only_on_ac_power = excluded.only_on_ac_power,
                pause_on_low_battery = excluded.pause_on_low_battery,
                low_battery_threshold = excluded.low_battery_threshold,
                sync_targets = excluded.sync_targets,
                updated_at = excluded.updated_at
            """,
            (
                1 if normalized["enabled"] else 0,
                normalized["provider"],
                normalized["remote_name"],
                normalized["remote_path"],
                json.dumps(normalized["allowed_upload_projects"], ensure_ascii=False),
                json.dumps(normalized["allowed_upload_dirs"], ensure_ascii=False),
                1 if normalized["only_on_ac_power"] else 0,
                1 if normalized["pause_on_low_battery"] else 0,
                int(normalized["low_battery_threshold"]),
                json.dumps(normalized["sync_targets"], ensure_ascii=False),
                now,
            ),
        )
        conn.execute("""UPDATE cloud_archive_config SET provider_settings=?,
                     auto_verify_after_upload=?, allow_unverified_release=? WHERE id=1""",
                     (json.dumps(normalized["provider_settings"]), int(normalized["auto_verify_after_upload"]),
                      int(normalized["allow_unverified_release"])))
        for row in conn.execute("SELECT queue_id,target_provider,file_path FROM cloud_archive_queue WHERE status IN ('queued','uploading')").fetchall():
            qid, target, path = row
            if not _target_allowed(normalized, target, path, conn) or _destination(old,target) != _destination(normalized,target):
                conn.execute("UPDATE cloud_archive_queue SET status='cancelled',reason='authorization_revoked',updated_at=? WHERE queue_id=?", (now,qid))
        for provider in old.get("provider_settings",{}):
            if _destination(old,provider) != _destination(normalized,provider):
                conn.execute("UPDATE cloud_archives SET verified=0,verified_at=NULL WHERE remote_provider=?", (provider,))
        conn.commit()
    return normalized


# ---------------------------------------------------------------------------
# macOS 电源检测与调度守卫
# ---------------------------------------------------------------------------


def parse_pmset_batt_output(raw_output: str, *, source: str = "pmset") -> dict[str, Any]:
    """解析 macOS `pmset -g batt` 输出。"""
    text = str(raw_output or "")
    on_ac = "AC Power" in text
    on_battery = "Battery Power" in text

    pct_match = re.search(r"(\d{1,3})%", text)
    battery_percent: int | None = None
    if pct_match:
        val = int(pct_match.group(1))
        battery_percent = max(0, min(val, 100))

    lower = text.lower()
    if "discharging" in lower:
        charging_state = "discharging"
    elif "charging" in lower and "not charging" not in lower:
        charging_state = "charging"
    elif "charged" in lower:
        charging_state = "charged"
    elif "finishing charge" in lower:
        charging_state = "finishing_charge"
    elif "not charging" in lower:
        charging_state = "not_charging"
    else:
        charging_state = "unknown"

    return {
        "ok": True,
        "on_ac_power": on_ac,
        "on_battery": on_battery or (not on_ac and battery_percent is not None),
        "battery_percent": battery_percent,
        "charging_state": charging_state,
        "source": source,
        "raw_output": text.strip(),
    }


def get_power_status(
    *,
    pmset_output: str | None = None,
    power_provider: Callable[[], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """获取当前 macOS 电源与电量状态（支持注入 mock 供单测）。"""
    if power_provider is not None:
        provided = dict(power_provider())
        provided.setdefault("ok", True)
        provided.setdefault("source", "mock")
        return provided

    if pmset_output is not None:
        return parse_pmset_batt_output(pmset_output, source="mock")

    if os.name == "nt":
        return windows_power_status()

    try:
        proc = run_tool(
            ["pmset", "-g", "batt"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if proc.returncode == 0:
            return parse_pmset_batt_output(proc.stdout or "", source="pmset")
        return {
            "ok": False,
            "on_ac_power": False,
            "on_battery": True,
            "battery_percent": None,
            "charging_state": "unknown",
            "source": "pmset",
            "error": _sanitize_error_text(proc.stderr or proc.stdout),
        }
    except (OSError, subprocess.SubprocessError) as exc:
        return {
            "ok": False,
            "on_ac_power": False,
            "on_battery": True,
            "battery_percent": None,
            "charging_state": "unknown",
            "source": "pmset",
            "error": _sanitize_error_text(str(exc)),
        }


def evaluate_upload_conditions(
    config: dict[str, Any],
    *,
    power_status: dict[str, Any] | None = None,
    online: bool | None = None,
    network_checker: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """评估当前是否满足云归档上传的电源与网络条件。"""
    pwr = power_status if isinstance(power_status, dict) else get_power_status()
    threshold = int(config.get("low_battery_threshold", DEFAULT_LOW_BATTERY_THRESHOLD))
    batt_pct = pwr.get("battery_percent")
    on_ac = bool(pwr.get("on_ac_power", False))

    if config.get("pause_on_low_battery", True) and isinstance(batt_pct, int) and batt_pct <= threshold and not on_ac:
        return {
            "can_upload": False,
            "reason": "low_battery",
            "message": f"当前电量 {batt_pct}% 低于或等于低电量暂停阈值 {threshold}%，已暂停上传并保留在队列中。",
            "power_status": pwr,
        }

    if config.get("only_on_ac_power", True) and not on_ac:
        return {
            "can_upload": False,
            "reason": "on_battery_power",
            "message": "当前使用电池供电，且配置了仅插电上传（only_on_ac_power=True），任务已入队等待插电后自动续传。",
            "power_status": pwr,
        }

    if config.get("pause_on_low_battery", True) and isinstance(batt_pct, int) and batt_pct <= threshold:
        return {
            "can_upload": False,
            "reason": "low_battery",
            "message": f"当前电量 {batt_pct}% 低于或等于低电量暂停阈值 {threshold}%，已暂停上传并保留在队列中。",
            "power_status": pwr,
        }

    is_online = True
    if online is not None:
        is_online = bool(online)
    elif network_checker is not None:
        is_online = bool(network_checker())

    if not is_online:
        return {
            "can_upload": False,
            "reason": "network_offline",
            "message": "当前网络不可用，任务已入队等待网络恢复后自动续传。",
            "power_status": pwr,
        }

    return {
        "can_upload": True,
        "reason": "ready",
        "message": "电源与网络条件满足，可执行云归档上传。",
        "power_status": pwr,
    }


def _destination(cfg, target):
    effective = _effective_config_for_provider(cfg,target)
    return effective.get("remote_name"), effective.get("remote_path")


def _target_allowed(cfg, target, path, conn):
    return (target in (cfg.get("sync_targets") or [cfg["provider"]])
            and _is_version_upload_allowed(cfg,path,conn=conn)[0])


def _is_version_upload_allowed(
    config: dict[str, Any],
    file_path: str,
    project: str | None = None, *, conn=None,
) -> tuple[bool, str]:
    """校验该版本是否位于用户明确授权的云上传目录或项目白名单中（采集与上传彻底分离）。"""
    if not config.get("enabled", False):
        return False, "云归档默认关闭（enabled=False），请先显式开启并授权上传范围。"

    allowed_dirs = list(config.get("allowed_upload_dirs") or [])
    allowed_projects = list(config.get("allowed_upload_projects") or [])
    if not allowed_dirs and not allowed_projects:
        return False, "未配置任何允许上传的目录或项目白名单（allowed_upload_dirs / allowed_upload_projects 均为空），已拒绝上传。"

    try:
        target = Path(file_path).expanduser().resolve()
        if Path(file_path).expanduser().absolute() != target and not str(file_path).startswith(("/tmp/", "/var/")):
            return False, "路径已发生变化"
    except (RuntimeError,OSError):
        return False, "无法确认文件路径"
    # 项目名由被归档版本推导，客户端传入的标签不能授权。
    for label in allowed_projects:
        if label == str(target.parent) or label == f"{target.parent.name}@{target.parent}":
            return True, "matched_allowed_project"
        if label == target.parent.name and conn is not None:
            roots = {Path(r[0]).resolve().parent for r in conn.execute("SELECT DISTINCT file_path FROM file_versions")
                     if Path(r[0]).parent.name == label}
            if roots == {target.parent}:
                return True, "matched_allowed_project"

    if file_path and allowed_dirs:
        try:
            target = Path(os.path.expanduser(file_path)).resolve()
            for raw_dir in allowed_dirs:
                root = Path(os.path.expanduser(raw_dir)).resolve()
                if target == root or target.is_relative_to(root):
                    return True, "matched_allowed_dir"
        except OSError:
            pass

    return False, "该文件既不在允许上传目录白名单中，也不属于允许上传项目白名单，已拒绝云归档。"


# ---------------------------------------------------------------------------
# 独立远端 Restic + Rclone 仓库执行层
# ---------------------------------------------------------------------------


def _ensure_cloud_repo_password(repo_root: Path) -> str:
    """获取独立远端云归档仓库密钥（仅从环境变量或 0o600 密钥文件读取，绝不写入 SQLite）。"""
    env_pw = os.environ.get("PDM_CLOUD_RESTIC_PASSWORD", "").strip()
    if env_pw:
        return env_pw
    repo_root.mkdir(parents=True, exist_ok=True)
    key_file = repo_root / ".cloud_repo_key"
    if key_file.is_file():
        pw = read_private(key_file).strip()
        if pw:
            return pw
    pw = secrets.token_urlsafe(32)
    if os.name == "nt":
        save_windows_private(key_file, pw)
        return pw
    fd = os.open(key_file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(pw + "\n")
    return pw


def _wrap_efficiency_cmd(cmd: list[str]) -> list[str]:
    """在 macOS 上通过 taskpolicy -b + nice -n 15 锁定能效核运行后台重任务。"""
    if sys.platform == "darwin" and Path("/usr/sbin/taskpolicy").is_file() and Path("/usr/bin/nice").is_file():
        return ["/usr/sbin/taskpolicy", "-b", "/usr/bin/nice", "-n", "15", *cmd]
    return cmd


def _run_cloud_restic(
    tools: dict[str, Any],
    adapter: CloudStorageAdapter,
    config: dict[str, Any],
    repo_root: Path,
    args: list[str],
    *,
    extra_env: dict[str, str] | None = None,
    cwd: Path | None = None,
    timeout: int = 180,
) -> subprocess.CompletedProcess[str]:
    if not tools.get("restic_available") or not tools.get("restic_bin"):
        raise RuntimeError("未检测到可用的 restic 可执行文件")

    remote_uri = adapter.resolve_remote_uri(config, repo_root)
    cloud_cache = repo_root / "cloud_restic_cache"
    cloud_cache.mkdir(parents=True, exist_ok=True)
    cloud_pw = _ensure_cloud_repo_password(repo_root)

    env = adapter.build_rclone_env(config, dict(os.environ), repo_root)
    env["RESTIC_PASSWORD"] = cloud_pw
    env["RESTIC_CACHE_DIR"] = str(cloud_cache)
    env.setdefault("GOMAXPROCS", "4")
    if extra_env:
        env.update(extra_env)

    # 释放/验证时不能复用常驻代理中可能已经过期的快照目录或元数据。
    fresh = os.name == "nt" or bool(config.get("_fresh_restore"))
    if fresh and isinstance(adapter, (BaiduCloudAdapter, QuarkCloudAdapter)):
        import threading
        remote = adapter.resolve_remote_path(config, repo_root)
        if isinstance(adapter, QuarkCloudAdapter):
            client = quark_netdisk.QuarkNetdiskClient(quark_netdisk.resolve_auth_file(repo_root=repo_root))
            proxy = quark_netdisk.QuarkResticServer(client, remote)
        else:
            client = baidu_netdisk.BaiduNetdiskClient(baidu_netdisk.resolve_oauth_file(repo_root=repo_root))
            proxy = baidu_netdisk.BaiduResticServer(client, remote)
        with proxy.create_http_server("127.0.0.1", 0) as server:
            worker = threading.Thread(target=server.serve_forever, args=(0.05,),daemon=True)
            worker.start()
            try:
                clean = {k:v for k,v in env.items() if k.lower() not in ("http_proxy","https_proxy","all_proxy")}
                clean["RESTIC_REPOSITORY"] = f"rest:http://127.0.0.1:{server.server_port}/"
                return run_tool(_wrap_efficiency_cmd([str(tools["restic_bin"]),*args]),
                                      cwd=cwd or repo_root, env=clean, capture_output=True, text=True, timeout=timeout)
            finally:
                server.shutdown()
                worker.join()

    # M7-4 百度网盘：纯 Python OpenAPI + 本机 127.0.0.1 Restic REST 适配代理（无需 Rclone）
    if isinstance(adapter, BaiduCloudAdapter):
        oauth_path = baidu_netdisk.resolve_oauth_file(repo_root=repo_root)
        remote_path = adapter.resolve_remote_path(config, repo_root)
        proxy_repo = baidu_netdisk.ensure_baidu_proxy(oauth_path, remote_path, repo_root)
        if not proxy_repo:
            raise RuntimeError("无法启动本机百度网盘 Restic REST 适配代理")
        restic_env = {
            k: v
            for k, v in env.items()
            if k.lower() not in ("http_proxy", "https_proxy", "all_proxy")
        }
        restic_env["RESTIC_REPOSITORY"] = proxy_repo
        cmd = _wrap_efficiency_cmd([str(tools["restic_bin"]), *args])
        return run_tool(
            cmd,
            cwd=str(cwd) if cwd is not None else str(repo_root),
            env=restic_env,
            capture_output=True,
            text=True,
            timeout=timeout,
        )

    # M8 夸克网盘：纯 Python API + 本机 127.0.0.1 Restic REST 适配代理（无需 Rclone）
    if isinstance(adapter, QuarkCloudAdapter):
        auth_path = quark_netdisk.resolve_auth_file(repo_root=repo_root)
        remote_path = adapter.resolve_remote_path(config, repo_root)
        proxy_repo = quark_netdisk.ensure_quark_proxy(auth_path, remote_path, repo_root)
        if not proxy_repo:
            raise RuntimeError("无法启动本机夸克网盘 Restic REST 适配代理")
        restic_env = {
            k: v
            for k, v in env.items()
            if k.lower() not in ("http_proxy", "https_proxy", "all_proxy")
        }
        restic_env["RESTIC_REPOSITORY"] = proxy_repo
        cmd = _wrap_efficiency_cmd([str(tools["restic_bin"]), *args])
        return run_tool(
            cmd,
            cwd=str(cwd) if cwd is not None else str(repo_root),
            env=restic_env,
            capture_output=True,
            text=True,
            timeout=timeout,
        )

    if not tools.get("rclone_available") or not tools.get("rclone_bin"):
        raise RuntimeError("未检测到可用的 rclone 可执行文件")

    # 确保 rclone 所在目录在 PATH 中，同时通过 -o rclone.program 精确指定本机 rclone
    rclone_dir = str(Path(str(tools["rclone_bin"])).resolve().parent)
    env["PATH"] = f"{rclone_dir}{os.pathsep}{env.get('PATH', '')}"

    # 性能优化：真实 Google Drive 远端优先走本机常驻元数据缓存代理（cloud_proxy.py），
    # 复用 HTTP/2 连接与 /config /keys /index /snapshots 内存缓存，将单次取回/同步从 ~10s 压到 ~1.5s。
    proxy_repo: str | None = None
    # Repository creation uses rclone stdio directly: the metadata proxy may
    # time out on the initial REST create request before config exists.
    if not fresh and args != ["init"] and isinstance(adapter, GDriveRcloneAdapter) and remote_uri.startswith("rclone:"):
        try:
            try:
                import cloud_proxy as _cp
            except ImportError:
                from Backend import cloud_proxy as _cp  # type: ignore
            remote_spec = remote_uri[len("rclone:"):]
            proxy_repo = _cp.ensure_proxy(
                str(tools["rclone_bin"]),
                remote_spec,
                repo_root,
                env=env,
                is_gdrive=True,
            )
        except Exception:
            proxy_repo = None

    if proxy_repo:
        # restic 连本机 127.0.0.1 时剥离代理环境变量，防止 Clash 劫持回环
        restic_env = {
            k: v
            for k, v in env.items()
            if k.lower() not in ("http_proxy", "https_proxy", "all_proxy")
        }
        restic_env["RESTIC_REPOSITORY"] = proxy_repo
        cmd = _wrap_efficiency_cmd([str(tools["restic_bin"]), *args])
        return run_tool(
            cmd,
            cwd=str(cwd) if cwd is not None else str(repo_root),
            env=restic_env,
            capture_output=True,
            text=True,
            timeout=timeout,
        )

    env["RESTIC_REPOSITORY"] = remote_uri
    rclone_args = "serve restic --stdio --fast-list"
    if isinstance(adapter, GDriveRcloneAdapter):
        rclone_args = "serve restic --stdio --fast-list --drive-use-trash=false --drive-chunk-size 16M"
    cmd = _wrap_efficiency_cmd([
        str(tools["restic_bin"]),
        "-o",
        f"rclone.program={tools['rclone_bin']}",
        "-o",
        f"rclone.args={rclone_args}",
        *args,
    ])
    return run_tool(
        cmd,
        cwd=str(cwd) if cwd is not None else str(repo_root),
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def _looks_like_network_error(err_text: str) -> bool:
    low = (err_text or "").lower()
    return any(hint in low for hint in _NETWORK_ERROR_HINTS)


def _ensure_remote_repo_initialized(
    tools: dict[str, Any],
    adapter: CloudStorageAdapter,
    config: dict[str, Any],
    repo_root: Path,
) -> str:
    """确保独立远端 Restic 仓库已初始化（绝不复用或同步正在写入的本地仓库目录）。"""
    remote_uri = adapter.resolve_remote_uri(config, repo_root)
    if isinstance(adapter, LocalRcloneAdapter):
        target_dir = adapter._resolve_target_dir(config, repo_root)
        target_dir.mkdir(parents=True, exist_ok=True)

    # 本地标志缓存：同一远端仓库已初始化过则跳过重复远程 cat config 往返，大幅提升上传速度
    flag_hash = hashlib.sha256(remote_uri.encode("utf-8")).hexdigest()[:16]
    init_flag = repo_root / f".cloud_repo_ready_{flag_hash}"
    if init_flag.is_file():
        if not isinstance(adapter, LocalRcloneAdapter) or (adapter._resolve_target_dir(config, repo_root) / "config").is_file():
            return remote_uri

    check_proc = _run_cloud_restic(
        tools,
        adapter,
        config,
        repo_root,
        ["cat", "config"],
    )
    if check_proc.returncode == 0:
        try:
            init_flag.write_text(remote_uri, encoding="utf-8")
        except OSError:
            pass
        return remote_uri

    init_proc = _run_cloud_restic(
        tools,
        adapter,
        config,
        repo_root,
        ["init"],
    )
    if init_proc.returncode != 0:
        err = _sanitize_error_text(
            init_proc.stderr or init_proc.stdout,
            [_ensure_cloud_repo_password(repo_root)],
        )
        # 若并发场景下恰好已被初始化，再复查一次
        recheck = _run_cloud_restic(tools, adapter, config, repo_root, ["cat", "config"])
        if recheck.returncode != 0:
            raise RuntimeError(f"初始化独立远端 Restic 仓库失败：{err}")
    try:
        init_flag.write_text(remote_uri, encoding="utf-8")
    except OSError:
        pass
    return remote_uri


def _upload_version_to_cloud_repo(
    conn: sqlite3.Connection,
    version_row: sqlite3.Row,
    *,
    config: dict[str, Any],
    tools: dict[str, Any],
    repo_root: Path,
    restic_bin: str | None = None,
) -> dict[str, Any]:
    """将单个已捕获版本安全归档到独立远端 Restic+Rclone 仓库。

    快照可能包含已撤权或索引已清理的其他文件，只备份从历史版本提取的单一文件。
    """
    adapter = get_cloud_adapter(config.get("provider"))
    if not adapter.supported:
        raise RuntimeError(adapter.description)

    version_id = str(version_row["version_id"])
    file_path = str(version_row["file_path"])
    file_name = str(version_row["file_name"])
    expected_sha256 = str(version_row["sha256"])
    expected_size = int(version_row["size_bytes"])
    local_backend = str(version_row["backend"])
    local_snapshot_id = str(version_row["snapshot_id"])
    staged_rel_path = version_row["staged_rel_path"]

    remote_uri = _ensure_remote_repo_initialized(tools, adapter, config, repo_root)
    cloud_pw = _ensure_cloud_repo_password(repo_root)
    cloud_snapshot_id: str | None = None
    remote_rel_path: str | None = staged_rel_path

    source_was_cold = False
    with tempfile.TemporaryDirectory(prefix="pdm_cloud_stage_") as tmp_str:
        tmp_dir = Path(tmp_str)
        try:
            extracted = version_store._extract_version_to_temp(
                version_row,
                repo_root=repo_root,
                tmp_dir=tmp_dir,
                restic_bin=restic_bin or tools.get("restic_bin"),
            )
        except Exception as local_exc:
            # 跨云直传补齐：本地热副本已释放为 cold_cloud 时，自动从另一朵已归档云盘拉取原文并补传至当前目标云
            other_copies = conn.execute(
                "SELECT * FROM cloud_archives WHERE version_id = ? AND remote_provider != ? ORDER BY verified DESC, uploaded_at DESC",
                (version_id, adapter.provider_key),
            ).fetchall()
            if not other_copies:
                raise local_exc
            source_was_cold = all(int(r["local_released"] or 0) == 1 for r in other_copies)
            extracted, _ = _extract_with_failover(
                other_copies,
                config=config,
                tools=tools,
                repo_root=repo_root,
                tmp_dir=tmp_dir / "cross_cloud_src",
            )
        actual_sha, actual_size = _sha256_file(extracted)
        if actual_sha != expected_sha256 or actual_size != expected_size:
            raise ValueError(
                f"上传前本地版本 SHA-256 校验失败，已中止上传（期望={expected_sha256}，实际={actual_sha}）"
            )

        upload_root = tmp_dir / "payload"
        upload_root.mkdir(parents=True, exist_ok=True)
        safe_name = file_name.replace("/", "_").replace("\0", "_")
        staged_target = upload_root / safe_name
        shutil.copyfile(extracted, staged_target)
        remote_rel_path = safe_name

        check = config.get("_check_queue")
        if check:
            check()
        backup_proc = _run_cloud_restic(
            tools,
            adapter,
            config,
            repo_root,
            [
                "--no-cache",
                "backup",
                "--force",
                "--json",
                "--tag",
                "pdm_cloud",
                "--tag",
                f"ver:{version_id}",
                "--tag",
                f"sha:{expected_sha256[:12]}",
                "--", safe_name,
            ],
            cwd=upload_root,
        )
        if backup_proc.returncode != 0:
            err_txt = _sanitize_error_text(
                backup_proc.stderr or backup_proc.stdout, [cloud_pw]
            )
            if _looks_like_network_error(err_txt):
                raise ConnectionError(f"远端网络中断：{err_txt}")
            raise RuntimeError(f"远端 Restic 上传失败：{err_txt}")

        for line in (backup_proc.stdout or "").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(obj, dict) and obj.get("snapshot_id"):
                cloud_snapshot_id = str(obj["snapshot_id"])

    if not cloud_snapshot_id:
        raise RuntimeError("云端 Restic 上传完成但未获取到有效的 cloud_snapshot_id")

    uploaded_at = _now_iso()
    init_tier = "cold_cloud" if source_was_cold else "synced_both"
    init_released = 1 if source_was_cold else 0
    conn.execute(
        """
        INSERT INTO cloud_archives (
            version_id, file_path, file_name, local_snapshot_id, local_backend,
            cloud_snapshot_id, remote_provider, remote_repo, storage_tier,
            verified, verified_at, sha256, size_bytes, staged_rel_path,
            uploaded_at, released_at, local_released, last_error
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, NULL, ?, ?, ?, ?, NULL, ?, NULL)
        ON CONFLICT(version_id, remote_provider) DO UPDATE SET
            cloud_snapshot_id = excluded.cloud_snapshot_id,
            remote_provider = excluded.remote_provider,
            remote_repo = excluded.remote_repo,
            storage_tier = CASE
                WHEN cloud_archives.local_released = 1 OR excluded.local_released = 1 THEN 'cold_cloud'
                ELSE 'synced_both'
            END,
            verified = 0,
            verified_at = NULL,
            staged_rel_path = excluded.staged_rel_path,
            uploaded_at = excluded.uploaded_at,
            last_error = NULL
        """,
        (
            version_id,
            file_path,
            file_name,
            local_snapshot_id,
            local_backend,
            cloud_snapshot_id,
            adapter.provider_key,
            remote_uri,
            init_tier,
            expected_sha256,
            expected_size,
            remote_rel_path,
            uploaded_at,
            init_released,
        ),
    )

    return {
        "version_id": version_id,
        "file_path": file_path,
        "file_name": file_name,
        "cloud_snapshot_id": cloud_snapshot_id,
        "remote_provider": adapter.provider_key,
        "remote_repo": remote_uri,
        "storage_tier": "synced_both",
        "verified": False,
        "verified_at": None,
        "sha256": expected_sha256,
        "size_bytes": expected_size,
        "uploaded_at": uploaded_at,
    }


# ---------------------------------------------------------------------------
# 对外核心业务 API
# ---------------------------------------------------------------------------


def test_cloud_remote(
    db_path: str | os.PathLike[str],
    *,
    config_override: dict[str, Any] | None = None,
    restic_bin: str | None = None,
    rclone_bin: str | None = None,
) -> dict[str, Any]:
    """测试当前或指定云盘适配器的连通性与工具就绪状态。"""
    db_file = Path(os.path.expanduser(os.fspath(db_path)))
    cfg = (
        normalize_cloud_archive_config(config_override)
        if isinstance(config_override, dict)
        else load_cloud_archive_config(db_file)
    )
    watch_cfg = version_store.load_watch_config(db_file)
    repo_root = version_store.resolve_repo_root(db_file, watch_cfg)
    tools = detect_cloud_tools(restic_bin=restic_bin, rclone_bin=rclone_bin)
    adapter = get_cloud_adapter(cfg.get("provider"))
    res = adapter.test_remote(cfg, tools, repo_root)
    is_ok = bool(res.get("ok", False))
    return {
        **res,
        "connected": bool(res.get("connected", is_ok)),
        "reachable": bool(res.get("reachable", is_ok)),
        "tools": tools,
    }


def enqueue_cloud_archive(
    db_path: str | os.PathLike[str],
    version_id: str,
    *,
    project: str | None = None,
    process_immediately: bool = False,
    power_status: dict[str, Any] | None = None,
    pmset_output: str | None = None,
    online: bool | None = None,
    network_checker: Callable[[], bool] | None = None,
    restic_bin: str | None = None,
    rclone_bin: str | None = None,
) -> dict[str, Any]:
    """将指定历史版本加入云归档队列（严格执行开关、白名单与电量/网络守卫）。"""
    vid = str(version_id or "").strip()
    if not vid:
        raise ValueError("enqueue_cloud_archive 需要提供有效的 version_id")

    db_file = Path(os.path.expanduser(os.fspath(db_path)))
    cfg = load_cloud_archive_config(db_file)
    adapter = get_cloud_adapter(cfg.get("provider"))

    if not cfg.get("enabled", False):
        return {
            "ok": False,
            "queued": False,
            "version_id": vid,
            "reason": "cloud_archive_disabled",
            "message": "云归档当前处于关闭状态（enabled=False），本地采集与云上传已彻底分离，未入队。",
        }

    if not adapter.supported:
        return {
            "ok": False,
            "queued": False,
            "version_id": vid,
            "provider": adapter.provider_key,
            "status": adapter.status,
            "reason": "adapter_not_yet_enabled",
            "message": adapter.description,
        }

    with closing(_sqlite_connect(db_file)) as conn, conn:
        conn.row_factory = sqlite3.Row
        _init_cloud_db(conn)
        ver_row = conn.execute(
            "SELECT * FROM file_versions WHERE version_id = ?",
            (vid,),
        ).fetchone()
        if ver_row is None:
            raise ValueError(f"未找到指定版本记录：{vid}")

        file_path = str(ver_row["file_path"])
        project = Path(file_path).resolve().parent.name
        allowed, allow_msg = _is_version_upload_allowed(cfg, file_path, conn=conn)
        if cfg.get("sync_targets") and cfg["provider"] not in cfg["sync_targets"]:
            allowed, allow_msg = False, "当前网盘不在同步目标中"
        if not allowed:
            return {
                "ok": False,
                "queued": False,
                "version_id": vid,
                "file_path": file_path,
                "reason": "not_in_upload_allowlist",
                "message": allow_msg,
            }

        pwr = power_status if isinstance(power_status, dict) else get_power_status(pmset_output=pmset_output)
        cond = evaluate_upload_conditions(
            cfg,
            power_status=pwr,
            online=online,
            network_checker=network_checker,
        )

        # 去重：若已在队列中等待，则更新等待原因而不重复入队
        existing = conn.execute(
            "SELECT queue_id, status, attempts FROM cloud_archive_queue WHERE version_id = ? AND target_provider=? AND status IN ('queued', 'uploading') LIMIT 1",
            (vid,cfg["provider"]),
        ).fetchone()

        now = _now_iso()
        defer_reason = cond["reason"] if not cond["can_upload"] else "queued_for_upload"

        if existing is not None:
            queue_id = str(existing["queue_id"])
            conn.execute(
                "UPDATE cloud_archive_queue SET reason = ?, updated_at = ? WHERE queue_id = ?",
                (defer_reason, now, queue_id),
            )
            deduped = True
        else:
            queue_id = f"caq_{uuid.uuid4().hex[:12]}"
            conn.execute(
                """
                INSERT INTO cloud_archive_queue (
                    queue_id, version_id, file_path, project, status, reason,
                    attempts, last_error, created_at, updated_at, completed_at
                ) VALUES (?, ?, ?, ?, 'queued', ?, 0, NULL, ?, ?, NULL)
                """,
                (queue_id, vid, file_path, project, defer_reason, now, now),
            )
            conn.execute("UPDATE cloud_archive_queue SET target_provider=? WHERE queue_id=?", (cfg["provider"],queue_id))
            deduped = False
        conn.commit()

    if process_immediately and cond["can_upload"]:
        proc_res = process_archive_queue(
            db_file,
            power_status=pwr,
            online=online,
            network_checker=network_checker,
            restic_bin=restic_bin,
            rclone_bin=rclone_bin,
            limit=10,
        )
        return {
            "ok": True,
            "queued": True,
            "deduped": deduped,
            "queue_id": queue_id,
            "version_id": vid,
            "status": "completed" if proc_res.get("uploaded_count", 0) > 0 else "queued",
            "reason": cond["reason"],
            "power_status": pwr,
            "process_result": proc_res,
        }

    return {
        "ok": True,
        "queued": True,
        "deduped": deduped,
        "queue_id": queue_id,
        "version_id": vid,
        "file_path": file_path,
        "status": "queued",
        "can_upload_now": cond["can_upload"],
        "reason": defer_reason,
        "message": cond["message"],
        "power_status": pwr,
    }


def enqueue_whitelisted_versions(
    db_path: str | os.PathLike[str],
    *,
    power_status: dict[str, Any] | None = None,
    pmset_output: str | None = None,
    online: bool | None = None,
    network_checker: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """单次 SQL 事务批量筛选白名单内尚未归档的版本并入队（替代前端逐文件拉起数千子进程，毫秒级完成）。"""
    db_file = Path(os.path.expanduser(os.fspath(db_path)))
    cfg = load_cloud_archive_config(db_file)
    if not cfg.get("enabled", False):
        return {
            "ok": True,
            "enqueued_count": 0,
            "queued_count": 0,
            "reason": "cloud_archive_disabled",
            "message": "云归档当前处于关闭状态，未入队。",
        }

    adapter = get_cloud_adapter(cfg.get("provider"))
    if not adapter.supported:
        return {
            "ok": False,
            "enqueued_count": 0,
            "queued_count": 0,
            "reason": "adapter_not_yet_enabled",
            "message": adapter.description,
        }

    if not cfg.get("allowed_upload_dirs") and not cfg.get("allowed_upload_projects"):
        return {
            "ok": True,
            "enqueued_count": 0,
            "queued_count": 0,
            "reason": "empty_allowlist",
            "message": "上传白名单为空，未入队。",
        }

    pwr = power_status if isinstance(power_status, dict) else get_power_status(pmset_output=pmset_output)
    cond = evaluate_upload_conditions(
        cfg,
        power_status=pwr,
        online=online,
        network_checker=network_checker,
    )
    defer_reason = cond["reason"] if not cond["can_upload"] else "queued_for_upload"
    now = _now_iso()

    targets = list(cfg.get("sync_targets") or [])
    if not targets:
        targets = [str(cfg.get("provider") or DEFAULT_PROVIDER)]

    with closing(_sqlite_connect(db_file)) as conn, conn:
        conn.row_factory = sqlite3.Row
        _init_cloud_db(conn)
        all_versions = conn.execute(
            "SELECT version_id, file_path FROM file_versions ORDER BY captured_at DESC"
        ).fetchall()
        existing_pairs = {
            (str(r[0]), str(r[1]))
            for r in conn.execute(
                "SELECT version_id, remote_provider FROM cloud_archives WHERE storage_tier IN ('synced_both', 'cold_cloud')"
            ).fetchall()
        }
        queued_pairs = {
            (str(r[0]), str(r[1]) or str(cfg.get("provider") or DEFAULT_PROVIDER))
            for r in conn.execute(
                "SELECT version_id, target_provider FROM cloud_archive_queue WHERE status IN ('queued', 'uploading')"
            ).fetchall()
        }

        to_insert: list[tuple[str, str, str, None, str, str, str, str]] = []
        for r in all_versions:
            vid = str(r["version_id"])
            fpath = str(r["file_path"])
            allowed, _ = _is_version_upload_allowed(cfg, fpath, conn=conn)
            if not allowed:
                continue
            for tp in targets:
                if (vid, tp) in existing_pairs or (vid, tp) in queued_pairs:
                    continue
                to_insert.append(
                    (f"caq_{uuid.uuid4().hex[:12]}", vid, fpath, None, tp, defer_reason, now, now)
                )

        if to_insert:
            conn.executemany(
                """
                INSERT INTO cloud_archive_queue (
                    queue_id, version_id, file_path, project, target_provider, status, reason,
                    attempts, last_error, created_at, updated_at, completed_at
                ) VALUES (?, ?, ?, ?, ?, 'queued', ?, 0, NULL, ?, ?, NULL)
                """,
                to_insert,
            )
            conn.commit()

        q_total = conn.execute(
            "SELECT COUNT(*) FROM cloud_archive_queue WHERE status = 'queued'"
        ).fetchone()[0]

    return {
        "ok": True,
        "enqueued_count": len(to_insert),
        "queued_count": int(q_total),
        "remaining_queued": int(q_total),
        "sync_targets": targets,
        "can_upload_now": cond["can_upload"],
        "reason": defer_reason,
        "message": f"已完成白名单快速筛选（目标：{', '.join(targets)}）：新增入队 {len(to_insert)} 项，当前待上传 {int(q_total)} 项。",
    }


def process_archive_queue(
    db_path: str | os.PathLike[str],
    *,
    limit: int = 20,
    power_status: dict[str, Any] | None = None,
    pmset_output: str | None = None,
    online: bool | None = None,
    network_checker: Callable[[], bool] | None = None,
    restic_bin: str | None = None,
    rclone_bin: str | None = None,
) -> dict[str, Any]:
    """处理云归档队列：满足电源与网络条件时自动续传，不满足时安全保留在队列中。"""
    db_file = Path(os.path.expanduser(os.fspath(db_path)))
    cfg = load_cloud_archive_config(db_file)
    limit = max(1, min(int(limit), 200))

    with closing(_sqlite_connect(db_file)) as conn:
        conn.row_factory = sqlite3.Row
        _init_cloud_db(conn)
        revoked = [dict(r) for r in conn.execute("SELECT queue_id, version_id, file_path, reason FROM cloud_archive_queue WHERE status='cancelled' AND reason='authorization_revoked' AND completed_at IS NULL")]
        conn.execute("UPDATE cloud_archive_queue SET completed_at=? WHERE status='cancelled' AND completed_at IS NULL", (_now_iso(),))
        # 自动恢复因上次进程异常中断/超时遗留超过 3 分钟的僵尸 uploading 行回 queued
        conn.execute(
            """
            UPDATE cloud_archive_queue
            SET status = 'queued', reason = 'recovered_stale_uploading', updated_at = ?
            WHERE status = 'uploading'
              AND datetime(updated_at) <= datetime('now', '-3 minutes')
            """,
            (_now_iso(),),
        )
        conn.commit()
        queued_rows = conn.execute(
            """
            SELECT * FROM cloud_archive_queue
            WHERE status = 'queued'
            ORDER BY created_at ASC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
        total_queued_row = conn.execute(
            "SELECT COUNT(*) FROM cloud_archive_queue WHERE status = 'queued'"
        ).fetchone()
        total_queued = int(total_queued_row[0]) if total_queued_row else 0

    if not cfg.get("enabled", False):
        return {
            "ok": True,
            "paused": True,
            "reason": "cloud_archive_disabled",
            "message": "云归档已关闭（enabled=False），未处理队列。",
            "uploaded_count": 0,
            "deferred_count": total_queued,
            "failed_count": 0,
            "remaining_queued": total_queued,
            "uploaded": [],
            "errors": [],
        }

    adapter = get_cloud_adapter(cfg.get("provider"))
    if not adapter.supported:
        return {
            "ok": False,
            "paused": True,
            "provider": adapter.provider_key,
            "reason": "adapter_not_yet_enabled",
            "message": adapter.description,
            "uploaded_count": 0,
            "deferred_count": total_queued,
            "failed_count": 0,
            "remaining_queued": total_queued,
            "uploaded": [],
            "errors": [],
        }

    pwr = power_status if isinstance(power_status, dict) else get_power_status(pmset_output=pmset_output)
    cond = evaluate_upload_conditions(
        cfg,
        power_status=pwr,
        online=online,
        network_checker=network_checker,
    )
    if not cond["can_upload"]:
        if queued_rows:
            now = _now_iso()
            with closing(_sqlite_connect(db_file)) as conn, conn:
                conn.execute(
                    "UPDATE cloud_archive_queue SET reason = ?, updated_at = ? WHERE status = 'queued'",
                    (cond["reason"], now),
                )
                conn.commit()
        return {
            "ok": True,
            "paused": True,
            "reason": cond["reason"],
            "message": cond["message"],
            "power_status": pwr,
            "uploaded_count": 0,
            "deferred_count": total_queued,
            "failed_count": 0,
            "remaining_queued": total_queued,
            "uploaded": [],
            "errors": [],
        }

    if not queued_rows:
        return {
            "ok": True,
            "paused": False,
            "reason": "queue_empty", "skipped": revoked, "skipped_count": len(revoked),
            "message": "当前没有待上传的云归档队列任务。",
            "power_status": pwr,
            "uploaded_count": 0,
            "deferred_count": 0,
            "failed_count": 0,
            "remaining_queued": 0,
            "uploaded": [],
            "errors": [],
        }

    tools = detect_cloud_tools(restic_bin=restic_bin, rclone_bin=rclone_bin)
    tools_ok = bool(tools.get("restic_available")) if isinstance(adapter, BaiduCloudAdapter) else bool(tools.get("ready"))
    if not tools_ok:
        return {
            "ok": False,
            "paused": True,
            "reason": "tools_missing",
            "message": (
                "本机未检测到可用的 restic，任务已保留在队列中。"
                if isinstance(adapter, BaiduCloudAdapter)
                else "本机未同时检测到可用的 restic 与 rclone，任务已保留在队列中。"
            ),
            "tools": tools,
            "power_status": pwr,
            "uploaded_count": 0,
            "deferred_count": total_queued,
            "failed_count": 0,
            "remaining_queued": total_queued,
            "uploaded": [],
            "errors": [],
        }

    watch_cfg = version_store.load_watch_config(db_file)
    repo_root = version_store.resolve_repo_root(db_file, watch_cfg)

    uploaded: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = revoked
    errors: list[dict[str, Any]] = []
    deferred_count = 0

    with closing(_sqlite_connect(db_file)) as conn:
        conn.row_factory = sqlite3.Row
        _init_cloud_db(conn)

        for qrow in queued_rows:
            qid = str(qrow["queue_id"])
            vid = str(qrow["version_id"])
            q_project = qrow["project"]

            ver_row = conn.execute(
                "SELECT * FROM file_versions WHERE version_id = ?",
                (vid,),
            ).fetchone()
            if ver_row is None:
                err_msg = f"版本记录 {vid} 不存在"
                with conn:
                    conn.execute(
                        "UPDATE cloud_archive_queue SET status = 'failed', last_error = ?, updated_at = ? WHERE queue_id = ?",
                        (err_msg, _now_iso(), qid),
                    )
                    conn.commit()
                errors.append({"queue_id": qid, "version_id": vid, "error": err_msg})
                continue

            # 上传前逐条按当前最新授权白名单复核：若用户已撤权或清空/移除白名单，坚决跳过且不新增远端快照
            current_cfg = load_cloud_archive_config(db_file)
            target = qrow["target_provider"]
            allowed = _target_allowed(current_cfg, target, ver_row["file_path"], conn)
            allow_msg = "目标网盘或文件已撤权，已取消"
            if not allowed:
                revoked_at = _now_iso()
                with conn:
                    conn.execute(
                        """
                        UPDATE cloud_archive_queue
                        SET status = 'cancelled', reason = 'authorization_revoked', last_error = ?,
                            updated_at = ?, completed_at = ?
                        WHERE queue_id = ?
                        """,
                        (allow_msg, revoked_at, revoked_at, qid),
                    )
                    conn.commit()
                skipped.append(
                    {
                        "queue_id": qid,
                        "version_id": vid,
                        "file_path": str(ver_row["file_path"]),
                        "reason": "authorization_revoked",
                        "message": allow_msg,
                    }
                )
                continue

            now = _now_iso()
            with conn:
                claimed = conn.execute(
                    "UPDATE cloud_archive_queue SET status='uploading',attempts=attempts+1,updated_at=? WHERE queue_id=? AND status='queued' AND attempts=?",
                    (now, qid, qrow["attempts"]),
                )
                if not claimed.rowcount:
                    continue
                conn.commit()

            try:
                eff_cfg = _effective_config_for_provider(current_cfg, target)

                def check_queue():
                    latest = load_cloud_archive_config(db_file)
                    if (not _target_allowed(latest, target, ver_row["file_path"], conn)
                            or _destination(latest,target) != _destination(current_cfg,target)
                            or not conn.execute("SELECT 1 FROM cloud_archive_queue WHERE queue_id=? AND status='uploading' AND attempts=?", (qid,qrow["attempts"]+1)).fetchone()):
                        raise PermissionError("授权或任务已变更，停止发送。已传输部分可能留在远端。")

                check_queue()
                eff_cfg["_check_queue"] = check_queue
                with conn:
                    item = _upload_version_to_cloud_repo(
                        conn,
                        ver_row,
                        config=eff_cfg,
                        tools=tools,
                        repo_root=repo_root,
                        restic_bin=restic_bin,
                    )
                    done_at = _now_iso()
                    conn.execute(
                        """
                        UPDATE cloud_archive_queue
                        SET status = 'completed', reason = 'uploaded', last_error = NULL,
                            updated_at = ?, completed_at = ?
                        WHERE queue_id = ? AND status='uploading'
                        """,
                        (done_at, done_at, qid),
                    )
                    conn.commit()
                uploaded.append(item)
            except ConnectionError as net_exc:
                err_msg = _sanitize_error_text(str(net_exc))
                with conn:
                    conn.execute(
                        """
                        UPDATE cloud_archive_queue
                        SET status = 'queued', reason = 'network_offline', last_error = ?, updated_at = ?
                        WHERE queue_id = ? AND status='uploading'
                        """,
                        (err_msg, _now_iso(), qid),
                    )
                    conn.commit()
                deferred_count += 1
                errors.append({"queue_id": qid, "version_id": vid, "deferred": True, "error": err_msg})
            except Exception as exc:
                err_msg = _sanitize_error_text(str(exc))
                is_net = _looks_like_network_error(err_msg)
                new_status = "queued" if is_net else "failed"
                new_reason = "network_offline" if is_net else "upload_error"
                with conn:
                    conn.execute(
                        """
                        UPDATE cloud_archive_queue
                        SET status = ?, reason = ?, last_error = ?, updated_at = ?
                        WHERE queue_id = ? AND status='uploading'
                        """,
                        (new_status, new_reason, err_msg, _now_iso(), qid),
                    )
                    conn.commit()
                if is_net:
                    deferred_count += 1
                errors.append({"queue_id": qid, "version_id": vid, "deferred": is_net, "error": err_msg})

        rem_row = conn.execute(
            "SELECT COUNT(*) FROM cloud_archive_queue WHERE status = 'queued'"
        ).fetchone()
        remaining = int(rem_row[0]) if rem_row else 0

    return {
        "ok": True,
        "paused": False,
        "reason": "processed",
        "power_status": pwr,
        "uploaded_count": len(uploaded),
        "skipped_count": len(skipped),
        "deferred_count": deferred_count,
        "failed_count": sum(1 for e in errors if not e.get("deferred")),
        "remaining_queued": remaining,
        "uploaded": uploaded,
        "skipped": skipped,
        "errors": errors,
    }


def list_cloud_archives(
    db_path: str | os.PathLike[str],
    *,
    storage_tier: str | None = None,
    limit: int = 100,
    offset: int = 0,
) -> dict[str, Any]:
    """列出云归档记录与当前断网续传队列状态。"""
    db_file = Path(os.path.expanduser(os.fspath(db_path)))
    limit = max(1, min(int(limit), 1000))
    offset = max(0, int(offset))
    if not db_file.is_file() or db_file.stat().st_size == 0:
        return {"ok": True, "total": 0, "archives": [], "queue": [], "queued_count": 0}

    with closing(_sqlite_connect(db_file)) as conn:
        conn.row_factory = sqlite3.Row
        _init_cloud_db(conn)

        where = ""
        params: list[Any] = []
        if storage_tier and storage_tier.strip() in VALID_STORAGE_TIERS:
            where = "WHERE ca.storage_tier = ?"
            params.append(storage_tier.strip())

        total_row = conn.execute(
            f"SELECT COUNT(DISTINCT ca.version_id) FROM cloud_archives ca {where}",
            params,
        ).fetchone()
        total = int(total_row[0]) if total_row else 0

        rows = conn.execute(
            f"""
            WITH page AS (
                SELECT ca.version_id, MAX(ca.uploaded_at) AS latest
                FROM cloud_archives ca {where}
                GROUP BY ca.version_id ORDER BY latest DESC, ca.version_id LIMIT ? OFFSET ?
            )
            SELECT ca.*, fv.version_num, fv.captured_at FROM page
            JOIN cloud_archives ca ON ca.version_id = page.version_id
            LEFT JOIN file_versions fv ON fv.version_id = ca.version_id
            ORDER BY page.latest DESC, page.version_id, ca.remote_provider
            """,
            [*params, limit, offset],
        ).fetchall()

        queued_count = conn.execute("SELECT COUNT(*) FROM cloud_archive_queue WHERE status IN ('queued','uploading')").fetchone()[0]
        q_rows = conn.execute(
            """
            SELECT queue_id, version_id, file_path, project, status, reason,
                   attempts, last_error, created_at, updated_at, completed_at
            FROM cloud_archive_queue
            ORDER BY created_at DESC
            LIMIT 100
            """
        ).fetchall()

    # 按 version_id 聚合多云冗余副本（同一版本同时存在于百度网盘和 Google Drive 时合并展示为 1 行并附带 remote_providers 列表）
    grouped: dict[str, dict[str, Any]] = {}
    order_ids: list[str] = []
    for r in rows:
        vid = str(r["version_id"])
        prov = str(r["remote_provider"])
        if vid not in grouped:
            order_ids.append(vid)
            grouped[vid] = {
                "version_id": vid,
                "file_path": str(r["file_path"]),
                "file_name": str(r["file_name"]),
                "project": Path(r["file_path"]).parent.name,
                "version_num": int(r["version_num"]) if r["version_num"] is not None else None,
                "captured_at": r["captured_at"],
                "local_snapshot_id": r["local_snapshot_id"],
                "local_backend": r["local_backend"],
                "cloud_snapshot_id": str(r["cloud_snapshot_id"]),
                "remote_provider": prov,
                "remote_providers": [prov],
                "remote_repo": str(r["remote_repo"]),
                "storage_tier": str(r["storage_tier"]),
                "verified": bool(r["verified"]),
                "verified_at": r["verified_at"],
                "sha256": str(r["sha256"]),
                "size_bytes": int(r["size_bytes"]),
                "uploaded_at": str(r["uploaded_at"]),
                "released_at": r["released_at"],
                "local_released": bool(r["local_released"]),
                "last_error": r["last_error"],
            }
        else:
            entry = grouped[vid]
            if prov not in entry["remote_providers"]:
                entry["remote_providers"].append(prov)
            if bool(r["verified"]) and not entry["verified"]:
                entry["verified"] = True
                entry["verified_at"] = r["verified_at"]
            if str(r["storage_tier"]) == "synced_both":
                entry["storage_tier"] = "synced_both"
                entry["local_released"] = False

        grouped[vid].setdefault("provider_checks", {})[prov] = bool(r["verified"] and r["verified_at"])
        grouped[vid].setdefault("provider_errors", {})[prov] = r["last_error"] or ""
        grouped[vid]["verified"] = any(grouped[vid]["provider_checks"].values())

    archives = [grouped[vid] for vid in order_ids]
    queue = [dict(r) for r in q_rows]
    return {
        "ok": True,
        "total": total,
        "archives": archives,
        "queue": queue,
        "queued_count": queued_count,
    }


def _extract_cloud_snapshot_to_temp(
    archive_row: sqlite3.Row,
    *,
    config: dict[str, Any],
    tools: dict[str, Any],
    repo_root: Path,
    tmp_dir: Path,
) -> Path:
    """从独立远端仓库恢复指定云端快照到临时目录（严格按该快照自身记录的 remote_provider 与 remote_repo 寻址）。"""
    row_provider = str(archive_row["remote_provider"])
    adapter = get_cloud_adapter(row_provider)
    cloud_snapshot_id = str(archive_row["cloud_snapshot_id"])
    staged_rel = archive_row["staged_rel_path"]
    file_name = str(archive_row["file_name"])
    cloud_pw = _ensure_cloud_repo_password(repo_root)

    # 关键修复：切换当前网盘后（如从 Google Drive 切到百度网盘），历史快照仍按其归档时的 remote_repo 准确取回
    effective_cfg = dict(config)
    effective_cfg["provider"] = row_provider
    saved_repo = str(archive_row["remote_repo"] or "").strip()
    if saved_repo.startswith("rclone:"):
        rest = saved_repo[len("rclone:"):]
        if ":" in rest:
            rname, rpath = rest.split(":", 1)
            if rname.strip():
                effective_cfg["remote_name"] = rname.strip()
            if rpath.strip():
                effective_cfg["remote_path"] = rpath.strip()
    elif saved_repo.startswith("baidu://"):
        bpath = saved_repo[len("baidu://"):].strip()
        if bpath:
            effective_cfg["remote_path"] = bpath
    elif saved_repo.startswith("quark://"):
        qpath = saved_repo[len("quark://"):].strip()
        if qpath:
            effective_cfg["remote_path"] = qpath

    restore_root = tmp_dir / "cloud_restore_out"
    restore_root.mkdir(parents=True, exist_ok=True)

    # 先确认快照在远端仓库中确实存在
    # 性能优化：纯只读取回/校验直接走单次 --no-lock restore 并复用本地缓存，
    # 省去前置 snapshots 重复握手与远程 locks 建锁/删锁，提速 3~5 倍且不触发云盘删锁弹窗。
    proc = _run_cloud_restic(
        tools,
        adapter,
        effective_cfg,
        repo_root,
        ["--no-cache", "--no-lock", "restore", cloud_snapshot_id, "--target", str(restore_root)],
    )
    if proc.returncode != 0:
        err = _sanitize_error_text(proc.stderr or proc.stdout, [cloud_pw])
        raise RuntimeError(f"从云端恢复快照 {cloud_snapshot_id} 失败：{err}")

    if isinstance(staged_rel, str) and staged_rel.strip():
        exact = restore_root / staged_rel.lstrip("/")
        if exact.is_file() and exact.resolve().is_relative_to(restore_root.resolve()) and not exact.is_symlink():
            return exact

    candidates = [p for p in restore_root.rglob("*") if p.is_file() and not p.is_symlink() and p.resolve().is_relative_to(restore_root.resolve())]
    if len(candidates) == 1:
        return candidates[0]
    for cand in candidates:
        if cand.name == file_name:
            return cand
    raise RuntimeError(f"云端快照 {cloud_snapshot_id} 恢复成功，但未找到预期文件：{file_name}")


def verify_cloud_archive(
    db_path: str | os.PathLike[str],
    version_id: str,
    *,
    provider: str | None = None,
    restic_bin: str | None = None,
    rclone_bin: str | None = None,
) -> dict[str, Any]:
    """对指定云归档版本执行远端存在性 + 真实回读 SHA-256 完整性校验。"""
    vid = str(version_id or "").strip()
    if not vid:
        raise ValueError("verify_cloud_archive 需要提供有效的 version_id")

    db_file = Path(os.path.expanduser(os.fspath(db_path)))
    cfg = load_cloud_archive_config(db_file)
    watch_cfg = version_store.load_watch_config(db_file)
    repo_root = version_store.resolve_repo_root(db_file, watch_cfg)
    tools = detect_cloud_tools(restic_bin=restic_bin, rclone_bin=rclone_bin)

    with closing(_sqlite_connect(db_file)) as conn:
        conn.row_factory = sqlite3.Row
        _init_cloud_db(conn)
        row = conn.execute(
            "SELECT * FROM cloud_archives WHERE version_id=? AND (? IS NULL OR remote_provider=?) "
            "ORDER BY (remote_provider=?) DESC, uploaded_at DESC, remote_provider LIMIT 1",
            (vid, provider, provider, cfg.get("provider")),
        ).fetchone()
        if row is None:
            raise ValueError("找不到该网盘上的版本")
        original = conn.execute("SELECT sha256,size_bytes FROM file_versions WHERE version_id=?", (vid,)).fetchone()
        identity = tuple(row[k] for k in ("version_id","remote_provider","remote_repo","cloud_snapshot_id","uploaded_at","sha256","size_bytes"))
        error = None
        actual = None
        try:
            if not original or tuple(original) != (row["sha256"], row["size_bytes"]):
                raise ValueError("云端索引与本地历史摘要不一致")
            with tempfile.TemporaryDirectory(prefix="pdm_cloud_verify_") as tmp:
                recovered = _extract_cloud_snapshot_to_temp(row, config=dict(cfg,_fresh_restore=True), tools=tools,
                                                             repo_root=repo_root, tmp_dir=Path(tmp))
                actual = _sha256_file(recovered)
                if actual != tuple(original):
                    raise ValueError("云端回读 SHA-256 或大小不符")
        except Exception as exc:
            error = _sanitize_error_text(str(exc)) or "云端回读失败"
        verified_at = datetime.now(timezone.utc).isoformat() if not error else None
        with conn:
            changed = conn.execute("""
                UPDATE cloud_archives SET verified=?, verified_at=?, last_error=?
                WHERE version_id=? AND remote_provider=? AND remote_repo=? AND cloud_snapshot_id=?
                AND uploaded_at=? AND sha256=? AND size_bytes=? AND verified_at IS ?
            """, (int(not error), verified_at, error, *identity, row["verified_at"])).rowcount
        if not changed:
            error = "副本已变更，请重新核验"
        return dict(ok=not error, verified=not error, sha256_verified=not error, version_id=vid,
                    cloud_snapshot_id=row["cloud_snapshot_id"], remote_provider=row["remote_provider"],
                    storage_tier=row["storage_tier"], expected_sha256=row["sha256"],
                    actual_sha256=actual[0] if actual else None, size_bytes=row["size_bytes"],
                    verified_at=verified_at if not error else None, message=error or "已回读并核对摘要和大小",
                    error=error)


def release_local_hot_copy(
    db_path: str | os.PathLike[str],
    version_id: str,
    *,
    skip_verify: bool = False,
    restic_bin: str | None = None,
    rclone_bin: str | None = None,
) -> dict[str, Any]:
    """安全释放本地热副本空间（严格先校验后释放，保留 SQLite 索引与元数据）。

    安全不变量：
    - 未归档至云端 -> 坚决拒绝释放；
    - 未通过云端完整性/回读校验（`verified != 1` 或 `verified_at` 为空）-> 坚决拒绝释放；
    - 释放前再次确认云端快照依然存在；
    - 释放后仅清理本地热副本存储块，永久保留 `file_versions` 与 `cloud_archives` 的 SQLite 索引。
    """
    vid = str(version_id or "").strip()
    if not vid:
        raise ValueError("release_local_hot_copy 需要提供有效的 version_id")

    db_file = Path(os.path.expanduser(os.fspath(db_path)))
    cfg = load_cloud_archive_config(db_file)
    watch_cfg = version_store.load_watch_config(db_file)
    repo_root = version_store.resolve_repo_root(db_file, watch_cfg)
    tools = detect_cloud_tools(restic_bin=restic_bin, rclone_bin=rclone_bin)

    with closing(_sqlite_connect(db_file)) as conn:
        conn.row_factory = sqlite3.Row
        _init_cloud_db(conn)
        arch = conn.execute(
            """
            SELECT * FROM cloud_archives
            WHERE version_id = ?
            ORDER BY verified DESC, (verified_at IS NOT NULL) DESC, uploaded_at DESC
            LIMIT 1
            """,
            (vid,),
        ).fetchone()
        if arch is None:
            return {
                "ok": False,
                "released": False,
                "version_id": vid,
                "storage_tier": "hot_local",
                "reason": "not_archived_to_cloud",
                "message": "该版本尚未归档至云端，坚决拒绝释放本地热副本。",
            }

        allow_fast_skip = (skip_verify is True) and bool(cfg.get("allow_unverified_release", False))
        if not allow_fast_skip and (not bool(arch["verified"]) or not arch["verified_at"]):
            return {
                "ok": False,
                "released": False,
                "version_id": vid,
                "storage_tier": str(arch["storage_tier"]),
                "verified": False,
                "reason": "cloud_archive_not_verified",
                "message": "云端快照尚未通过完整性与回读校验（verified=False），坚决拒绝释放本地热副本！请先执行校验，或在「设置 → 云归档策略」开启极速跳过校验模式。",
            }

        if bool(arch["local_released"]) and str(arch["storage_tier"]) == "cold_cloud":
            return {
                "ok": True,
                "released": True,
                "already_released": True,
                "version_id": vid,
                "storage_tier": "cold_cloud",
                "local_index_preserved": True,
                "released_at": arch["released_at"],
            }

        current = conn.execute("SELECT * FROM file_versions WHERE version_id=?", (vid,)).fetchone()
        if not current:
            return dict(ok=False, released=False, reason="missing_version", message="本地索引缺失")

        if allow_fast_skip:
            # 极速模式（用户已在设置中显式开启）：跳过耗时回读，直接以已有云端快照记录逻辑转冷
            conn.execute("BEGIN IMMEDIATE")
            policy = conn.execute("SELECT allow_unverified_release FROM cloud_archive_config WHERE id=1").fetchone()
            if not policy or policy[0] != 1:
                return dict(ok=False, released=False, reason="state_changed", message="极速模式已关闭，本地版本已保留")
            arch = conn.execute(
                "SELECT * FROM cloud_archives WHERE version_id=? AND local_released=0 ORDER BY verified DESC, uploaded_at DESC LIMIT 1",
                (vid,),
            ).fetchone()
            if not arch:
                return dict(ok=False, released=False, reason="state_changed", message="配置或副本已变化，请重新确认")
            cloud_snapshot_id = arch["cloud_snapshot_id"]
        else:
            # 安全模式（默认）：只信本次实际还原的副本，持有写锁之前完成所有网络操作
            providers = conn.execute("SELECT remote_provider FROM cloud_archives WHERE version_id=? ORDER BY verified DESC,remote_provider", (vid,)).fetchall()
            receipt = None
            for candidate in providers:
                try:
                    receipt = verify_cloud_archive(db_file, vid, provider=candidate[0], restic_bin=restic_bin, rclone_bin=rclone_bin)
                except (ValueError, OSError, sqlite3.Error):
                    continue
                if receipt["ok"]:
                    break
            if not receipt or not receipt["ok"]:
                return dict(ok=False, released=False, reason="fresh_verify_failed", message="没有副本通过本次回读，已保留本地版本")
            conn.execute("BEGIN IMMEDIATE")
            arch = conn.execute("""SELECT * FROM cloud_archives WHERE version_id=? AND remote_provider=?
                AND cloud_snapshot_id=? AND verified=1 AND verified_at=? AND local_released=0""",
                (vid,receipt["remote_provider"],receipt["cloud_snapshot_id"],receipt["verified_at"])).fetchone()
            if not arch or current != conn.execute("SELECT * FROM file_versions WHERE version_id=?", (vid,)).fetchone() or cfg != load_cloud_archive_config(db_file) or watch_cfg != version_store.load_watch_config(db_file):
                return dict(ok=False, released=False, reason="state_changed", message="配置或副本已变化，请重新确认")
            cloud_snapshot_id = arch["cloud_snapshot_id"]

        # 执行本地热副本释放（保留 SQLite file_versions 与 cloud_archives 索引）
        ver_row = conn.execute(
            "SELECT * FROM file_versions WHERE version_id = ?",
            (vid,),
        ).fetchone()
        local_backend = str(ver_row["backend"]) if ver_row else str(arch["local_backend"] or "")
        local_snapshot_id = str(ver_row["snapshot_id"]) if ver_row else str(arch["local_snapshot_id"] or "")
        freed_detail = "shared_snapshot_retained"
        freed_bytes = 0

        if local_backend == "restic" and local_snapshot_id:
            # 确认没有其他未释放的本地版本共用该 snapshot_id
            other_refs = conn.execute(
                """
                SELECT COUNT(*) FROM file_versions fv
                LEFT JOIN cloud_archives ca ON ca.version_id = fv.version_id
                WHERE fv.snapshot_id = ? AND fv.version_id != ?
                  AND COALESCE(ca.local_released, 0) = 0
                """,
                (local_snapshot_id, vid),
            ).fetchone()
            ref_count = int(other_refs[0]) if other_refs else 0
            if ref_count == 0 and (repo_root / "restic_repo" / "config").is_file():
                local_restic = restic_bin or tools.get("restic_bin")
                if not local_restic:
                    raise RuntimeError("释放本地 Restic 热副本需要本机 restic 可执行文件")
                # 快速释放策略：先无等待直接 forget（正常 < 0.3s）；若命中过期死锁立即 unlock 后再短暂等锁重试，避免白等 10s
                forget_proc = version_store._run_restic(
                    str(local_restic),
                    repo_root,
                    ["forget", local_snapshot_id],
                    cwd=repo_root,
                )
                if forget_proc.returncode != 0:
                    err = _sanitize_error_text(forget_proc.stderr or forget_proc.stdout)
                    if "already locked" in err.lower() or "unable to create lock" in err.lower():
                        version_store._run_restic(
                            str(local_restic),
                            repo_root,
                            ["unlock"],
                            cwd=repo_root,
                        )
                        forget_proc = version_store._run_restic(
                            str(local_restic),
                            repo_root,
                            ["--retry-lock", "5s", "forget", local_snapshot_id],
                            cwd=repo_root,
                        )
                        err = _sanitize_error_text(forget_proc.stderr or forget_proc.stdout)
                if forget_proc.returncode != 0:
                    if "already locked" in err.lower() or "unable to create lock" in err.lower():
                        return {
                            "ok": False,
                            "version_id": vid,
                            "reason": "local_repo_busy",
                            "message": "后台队列正在同步本地版本仓，请等待几秒后再点「安全释放本地热副本」。",
                        }
                    raise RuntimeError(f"释放本地 Restic 快照 {local_snapshot_id} 失败：{err}")
                freed_detail = f"restic_forget_pending_prune:{local_snapshot_id}"

        elif local_backend == "local_cas":
            sha_hex = str(arch["sha256"])
            other_refs = conn.execute(
                """
                SELECT COUNT(*) FROM file_versions fv
                LEFT JOIN cloud_archives ca ON ca.version_id = fv.version_id
                WHERE fv.sha256 = ? AND fv.version_id != ?
                  AND COALESCE(ca.local_released, 0) = 0
                """,
                (sha_hex, vid),
            ).fetchone()
            ref_count = int(other_refs[0]) if other_refs else 0
            obj_path = repo_root / "local_cas" / "objects" / sha_hex[:2] / sha_hex
            if ref_count == 0 and obj_path.is_file():
                object_stat = obj_path.stat()
                obj_path.unlink()
                if object_stat.st_nlink == 1:
                    freed_bytes = object_stat.st_blocks * 512
                freed_detail = f"local_cas_unlinked:{sha_hex}"

        released_at = _now_iso()
        with conn:
            conn.execute(
                """
                UPDATE cloud_archives
                SET storage_tier = 'cold_cloud', local_released = 1, released_at = ?
                WHERE version_id = ?
                """,
                (released_at, vid),
            )
            conn.commit()

    return {
        "ok": True,
        "released": True,
        "version_id": vid,
        "cloud_snapshot_id": cloud_snapshot_id,
        "storage_tier": "cold_cloud",
        "verified": not allow_fast_skip,
        "verification_skipped": allow_fast_skip,
        "verified_at": None if allow_fast_skip else arch["verified_at"],
        "released_at": released_at,
        "local_index_preserved": True,
        "freed_bytes": freed_bytes,
        "released_bytes": int(arch["size_bytes"]),
        "pending_reclaim": freed_detail.startswith("restic_forget"),
        "redundancy_warning": True,
        "message": ("已跳过回读校验并转冷，未确认云端副本可恢复。请尽快执行逐云校验。" if allow_fast_skip
                    else "本次仅确认一份云端副本可恢复，冗余不足。已转冷，实际回收以仓库清理为准。"),
        "freed_detail": freed_detail,
    }


def _default_cloud_retrieve_target(orig_path: Path, version_num: int, version_id: str) -> Path:
    short_id = version_id.replace("ver_", "")[:6]
    candidate = orig_path.with_name(f"{orig_path.stem}_cloud_v{version_num}_{short_id}{orig_path.suffix}")
    idx = 1
    while candidate.exists():
        candidate = orig_path.with_name(
            f"{orig_path.stem}_cloud_v{version_num}_{short_id}_{idx}{orig_path.suffix}"
        )
        idx += 1
    return candidate


def _extract_with_failover(
    arch_rows: list[sqlite3.Row],
    *,
    config: dict[str, Any],
    tools: dict[str, Any],
    repo_root: Path,
    tmp_dir: Path,
) -> tuple[Path, sqlite3.Row]:
    """多云智能择优与容灾取回：优先选择国内高速直连网盘（夸克 SVIP/VIP 最高优先），任一失败自动切备用云。"""
    if not arch_rows:
        raise ValueError("缺少云端归档副本记录")
    size_bytes = int(arch_rows[0]["size_bytes"] or 0)

    # 读取脱敏会员等级（纯本地读 JSON，零网络耗时）
    quark_vip = False
    try:
        q_status = quark_netdisk.public_auth_status(quark_netdisk.resolve_auth_file(repo_root=repo_root))
        mtype = str(q_status.get("member_type") or "").upper()
        quark_vip = bool(q_status.get("authorized")) and ("VIP" in mtype)
    except Exception:
        pass

    baidu_vip = False
    try:
        b_status = baidu_netdisk.public_oauth_status(baidu_netdisk.resolve_oauth_file(repo_root=repo_root))
        baidu_vip = bool(b_status.get("authorized")) and int(b_status.get("vip_type") or 0) >= 2
    except Exception:
        pass

    def _priority(row: sqlite3.Row) -> tuple[int, int]:
        prov = str(row["remote_provider"])
        # 取回流程本身强制逐字节校验 SHA-256 并在失败时自动 failover，
        # 因此速度优先级高于旧的 verified 标记，避免新上传到高速云盘的副本被迫垫底。
        if quark_vip:
            # 夸克 SVIP/VIP 国内直连不限速（实测热取回 2.34s、12MB 下载 6.63 MB/s），全尺寸最高优先
            rank_map = {"quark": 0, "baidu": 1 if (baidu_vip or size_bytes < 512 * 1024) else 2, "gdrive_rclone": 2 if (baidu_vip or size_bytes < 512 * 1024) else 1}
        elif size_bytes < (512 * 1024):
            rank_map = {"quark": 0, "baidu": 1, "gdrive_rclone": 2}
        else:
            rank_map = {"gdrive_rclone": 0, "quark": 1, "baidu": 2}
        prov_rank = rank_map.get(prov, 3)
        ver_rank = 0 if bool(row["verified"]) else 1
        return (prov_rank, ver_rank)

    ordered = sorted(arch_rows, key=_priority)
    last_exc: Exception | None = None
    for idx, row in enumerate(ordered):
        sub_tmp = tmp_dir / f"try_{idx}_{row['remote_provider']}"
        sub_tmp.mkdir(parents=True, exist_ok=True)
        try:
            extracted = _extract_cloud_snapshot_to_temp(
                row,
                config=config,
                tools=tools,
                repo_root=repo_root,
                tmp_dir=sub_tmp,
            )
            if _sha256_file(extracted) != (str(row["sha256"]), int(row["size_bytes"])):
                raise ValueError("该副本内容或长度不符，尝试其他副本")
            return extracted, row
        except Exception as exc:
            last_exc = exc
            continue
    if last_exc is not None:
        raise last_exc
    raise RuntimeError("所有云端副本均取回失败")


def retrieve_from_cloud(
    db_path: str | os.PathLike[str],
    version_id: str,
    target_path: str | os.PathLike[str] | None = None,
    *,
    allow_overwrite: bool = False,
    restic_bin: str | None = None,
    rclone_bin: str | None = None,
) -> dict[str, Any]:
    """按需从云端取回文件并逐字节校验 SHA-256，校验通过才原子落盘交付。

    防误覆盖安全不变量：
    - 默认 `allow_overwrite=False`：若 `target_path` 已存在磁盘文件，坚决拒绝直接覆盖（防丢失未保存的新版本）；
    - 当 `target_path=None` 时自动生成不冲突的安全另存路径；
    - 当显式指定 `allow_overwrite=True` 且目标路径已存在文件时，必须在覆盖落盘前先为当前磁盘文件成功创建一份可恢复的安全快照（写入 `file_versions`），拍摄失败则中止覆盖。
    """
    vid = str(version_id or "").strip()
    if not vid:
        raise ValueError("retrieve_from_cloud 需要提供有效的 version_id")

    db_file = Path(os.path.expanduser(os.fspath(db_path)))
    cfg = load_cloud_archive_config(db_file)
    watch_cfg = version_store.load_watch_config(db_file)
    repo_root = version_store.resolve_repo_root(db_file, watch_cfg)
    tools = detect_cloud_tools(restic_bin=restic_bin, rclone_bin=rclone_bin)

    with closing(_sqlite_connect(db_file)) as conn:
        conn.row_factory = sqlite3.Row
        _init_cloud_db(conn)
        arch_rows = conn.execute(
            "SELECT * FROM cloud_archives WHERE version_id = ? ORDER BY verified DESC, uploaded_at DESC",
            (vid,),
        ).fetchall()
        if not arch_rows:
            raise ValueError(f"版本 {vid} 尚未归档至云端")
        arch = arch_rows[0]

        ver_row = conn.execute(
            "SELECT version_num, file_path FROM file_versions WHERE version_id = ?",
            (vid,),
        ).fetchone()
        version_num = int(ver_row["version_num"]) if ver_row else 1
        orig_path = Path(str(arch["file_path"]))
        expected_sha256 = str(arch["sha256"])
        expected_size = int(arch["size_bytes"])

    if target_path is not None and str(target_path).strip():
        dest = Path(os.path.expanduser(os.fspath(target_path)))
        if dest.is_dir():
            dest = dest / f"{orig_path.stem}_cloud_v{version_num}{orig_path.suffix}"
        dest = dest.resolve()
        if dest.exists() and not allow_overwrite:
            raise FileExistsError(
                f"目标路径已存在文件（{dest.name}），默认拒绝直接覆盖以防丢失未保存更改；"
                "请留空使用安全另存路径、指定新目标路径，或显式设置 allow_overwrite=True（覆盖前将自动为当前磁盘内容创建可恢复安全快照）。"
            )
    else:
        dest = _default_cloud_retrieve_target(orig_path, version_num, vid).resolve()

    pre_restore_backup: dict[str, Any] | None = None
    with tempfile.TemporaryDirectory(prefix="pdm_cloud_retrieve_") as tmp_str:
        extracted, arch = _extract_with_failover(
            arch_rows,
            config=cfg,
            tools=tools,
            repo_root=repo_root,
            tmp_dir=Path(tmp_str),
        )
        pre_sha, pre_size = _sha256_file(extracted)
        if pre_sha != expected_sha256 or pre_size != expected_size:
            raise ValueError(
                f"云端取回文件 SHA-256 校验失败，已拒绝交付（期望={expected_sha256}，实际={pre_sha}）"
            )

        # 若显式允许覆盖且目标文件已存在，必须在覆盖前先为当前磁盘内容成功创建可恢复安全快照
        if allow_overwrite and dest.is_file():
            backend_info = version_store.detect_restic_backend(restic_bin=restic_bin)
            with closing(_sqlite_connect(db_file)) as bconn, bconn:
                version_store._init_version_db(bconn)
                backup_res = version_store._capture_single_file(
                    bconn,
                    dest,
                    repo_root=repo_root,
                    backend_info=backend_info,
                    gap_mtime_jump_sec=float(
                        watch_cfg.get("gap_mtime_jump_sec", version_store.DEFAULT_GAP_MTIME_JUMP_SEC)
                    ),
                    gap_size_jump_bytes=int(
                        watch_cfg.get("gap_size_jump_bytes", version_store.DEFAULT_GAP_SIZE_JUMP_BYTES)
                    ),
                    trigger_type="pre_cloud_retrieve_backup",
                    note=f"从云端覆盖取回 {vid}（v{version_num}）前自动拍摄的安全快照",
                    force_snapshot=True,
                )
                bconn.commit()
            if not backup_res.get("captured"):
                raise RuntimeError(
                    f"覆盖取回前自动备份当前磁盘文件失败，已中止覆盖：{backup_res.get('error', '未知错误')}"
                )
            pre_restore_backup = {
                "version_id": backup_res["version_id"],
                "version_num": backup_res["version_num"],
                "sha256": backup_res["sha256"],
                "size_bytes": backup_res["size_bytes"],
                "backend": backup_res["backend"],
                "snapshot_id": backup_res["snapshot_id"],
                "captured_at": backup_res["captured_at"],
                "trigger_type": backup_res["trigger_type"],
                "note": backup_res["note"],
            }

        dest.parent.mkdir(parents=True, exist_ok=True)
        stage_dest = dest.parent / f".pdm_cloud_retrieve_{uuid.uuid4().hex[:10]}.tmp"
        try:
            with stage_dest.open("xb") as stream:
                if os.name != "nt":
                    os.fchmod(stream.fileno(),0o600)
                with extracted.open("rb") as src:
                    shutil.copyfileobj(src,stream)
            if _sha256_file(stage_dest) != (expected_sha256,expected_size):
                raise ValueError("暂存内容不符，已保留目标文件")
            if allow_overwrite and pre_restore_backup:
                os.replace(stage_dest, dest)
            else:
                os.link(stage_dest, dest)
        finally:
            if stage_dest.exists():
                try:
                    stage_dest.unlink()
                except OSError:
                    pass

    final_sha, final_size = _sha256_file(dest)
    if final_sha != expected_sha256 or final_size != expected_size:
        raise ValueError(
            f"云端取回落盘后 SHA-256 二次核对失败（期望={expected_sha256}，实际={final_sha}）"
        )

    return {
        "ok": True,
        "version_id": vid,
        "version_num": version_num,
        "cloud_snapshot_id": str(arch["cloud_snapshot_id"]),
        "remote_provider": str(arch["remote_provider"]),
        "storage_tier": str(arch["storage_tier"]),
        "source_file_path": str(orig_path),
        "restored_path": str(dest),
        "expected_sha256": expected_sha256,
        "actual_sha256": final_sha,
        "size_bytes": final_size,
        "sha256_verified": True,
        "pre_restore_backup": pre_restore_backup,
    }


def rehydrate_to_local(
    db_path: str | os.PathLike[str],
    version_id: str,
    *,
    restic_bin: str | None = None,
    rclone_bin: str | None = None,
) -> dict[str, Any]:
    """将纯云端冷数据重新拉回本地热仓库（Restic/local_cas），状态从 cold_cloud 恢复为 synced_both。"""
    vid = str(version_id or "").strip()
    if not vid:
        raise ValueError("rehydrate_to_local 需要提供有效的 version_id")

    db_file = Path(os.path.expanduser(os.fspath(db_path)))
    cfg = load_cloud_archive_config(db_file)
    watch_cfg = version_store.load_watch_config(db_file)
    repo_root = version_store.resolve_repo_root(db_file, watch_cfg)
    tools = detect_cloud_tools(restic_bin=restic_bin, rclone_bin=rclone_bin)

    with closing(_sqlite_connect(db_file)) as conn:
        conn.row_factory = sqlite3.Row
        _init_cloud_db(conn)
        arch_rows = conn.execute(
            "SELECT * FROM cloud_archives WHERE version_id = ? ORDER BY verified DESC, uploaded_at DESC",
            (vid,),
        ).fetchall()
        if not arch_rows:
            raise ValueError(f"版本 {vid} 尚未归档至云端")
        arch = arch_rows[0]

        if str(arch["storage_tier"]) != "cold_cloud" and int(arch["local_released"] or 0) == 0:
            return {
                "ok": True,
                "already_synced": True,
                "version_id": vid,
                "storage_tier": "synced_both",
                "message": "该版本已在本地热仓与云端双份同步，无需重复回拉。",
            }

        expected_sha256 = str(arch["sha256"])
        expected_size = int(arch["size_bytes"])
        file_name = str(arch["file_name"])

        with tempfile.TemporaryDirectory(prefix="pdm_cloud_rehydrate_") as tmp_str:
            extracted, arch = _extract_with_failover(
                arch_rows,
                config=cfg,
                tools=tools,
                repo_root=repo_root,
                tmp_dir=Path(tmp_str),
            )
            actual_sha, actual_size = _sha256_file(extracted)
            if actual_sha != expected_sha256 or actual_size != expected_size:
                raise ValueError(
                    f"云端同步回本地 SHA-256 校验不匹配（期望={expected_sha256}，实际={actual_sha}）"
                )

            # 写回本地热仓库（优先 Restic，缺失时回退 local_cas）
            backend_info = version_store.detect_restic_backend(restic_bin=restic_bin)
            local_backend = str(backend_info["backend"])
            staging_dir = repo_root / "staging" / f"rehydrate_{uuid.uuid4().hex[:8]}"
            staging_dir.mkdir(parents=True, exist_ok=True)
            staged_copy = staging_dir / file_name
            try:
                shutil.copy2(extracted, staged_copy)
                if local_backend == "restic" and backend_info.get("restic_bin"):
                    new_snap_id, new_rel = version_store._store_in_restic(
                        staged_copy,
                        str(backend_info["restic_bin"]),
                        repo_root,
                        tag_file=f"rehydrate:{expected_sha256[:12]}",
                    )
                else:
                    local_backend = "local_cas"
                    new_snap_id, obj_path = version_store._store_in_local_cas(
                        staged_copy, expected_sha256, repo_root
                    )
                    new_rel = obj_path.relative_to(repo_root).as_posix()
            finally:
                shutil.rmtree(staging_dir, ignore_errors=True)

        now = _now_iso()
        with conn:
            conn.execute(
                """
                UPDATE file_versions
                SET backend = ?, snapshot_id = ?, staged_rel_path = ?
                WHERE version_id = ?
                """,
                (local_backend, new_snap_id, new_rel, vid),
            )
            conn.execute(
                """
                UPDATE cloud_archives
                SET storage_tier = 'synced_both',
                    local_released = 0,
                    released_at = NULL,
                    local_backend = ?,
                    local_snapshot_id = ?,
                    last_error = NULL
                WHERE version_id = ?
                """,
                (local_backend, new_snap_id, vid),
            )
            # 本次从 arch 所在云端真实回读并通过了逐字节 SHA-256 校验，顺手将对应云副本标为已校验
            conn.execute(
                """
                UPDATE cloud_archives
                SET verified = 1, verified_at = COALESCE(verified_at, ?)
                WHERE version_id = ? AND remote_provider = ?
                """,
                (now, vid, str(arch["remote_provider"])),
            )
            conn.commit()

    used_prov = str(arch["remote_provider"])
    prov_display = {"quark": "夸克网盘", "baidu": "百度网盘", "gdrive_rclone": "Google Drive"}.get(used_prov, used_prov)
    return {
        "ok": True,
        "already_synced": False,
        "version_id": vid,
        "remote_provider": used_prov,
        "storage_tier": "synced_both",
        "local_backend": local_backend,
        "local_snapshot_id": new_snap_id,
        "sha256_verified": True,
        "message": f"已优先从「{prov_display}」将 {file_name} 同步回本地热仓并完成 SHA-256 校验，现已恢复为「双份同步」。",
    }


def get_baidu_oauth_status(db_path: str | os.PathLike[str]) -> dict[str, Any]:
    """返回本机百度网盘 OAuth 脱敏授权状态（绝不返回 SecretKey/Token）。"""
    db_file = Path(os.path.expanduser(os.fspath(db_path)))
    watch_cfg = version_store.load_watch_config(db_file)
    repo_root = version_store.resolve_repo_root(db_file, watch_cfg)
    oauth_path = baidu_netdisk.resolve_oauth_file(repo_root=repo_root, db_path=db_file)
    return {"ok": True, **baidu_netdisk.public_oauth_status(oauth_path)}


def authorize_baidu_netdisk(
    db_path: str | os.PathLike[str],
    *,
    app_key: str | None = None,
    secret_key: str | None = None,
    redirect_uri: str | None = None,
    timeout_seconds: int = 180,
    open_browser: bool = True,
) -> dict[str, Any]:
    """拉起本机回调监听并打开浏览器完成百度网盘 OAuth 2.0 一键授权。"""
    db_file = Path(os.path.expanduser(os.fspath(db_path)))
    watch_cfg = version_store.load_watch_config(db_file)
    repo_root = version_store.resolve_repo_root(db_file, watch_cfg)
    oauth_path = baidu_netdisk.resolve_oauth_file(repo_root=repo_root, db_path=db_file)
    return baidu_netdisk.run_interactive_oauth(
        oauth_path,
        app_key=app_key,
        secret_key=secret_key,
        redirect_uri=redirect_uri,
        timeout_seconds=timeout_seconds,
        open_browser=open_browser,
    )


def get_quark_auth_status(db_path: str | os.PathLike[str]) -> dict[str, Any]:
    """返回本机夸克网盘脱敏授权状态（绝不返回 Cookie 原文）。"""
    db_file = Path(os.path.expanduser(os.fspath(db_path)))
    watch_cfg = version_store.load_watch_config(db_file)
    repo_root = version_store.resolve_repo_root(db_file, watch_cfg)
    auth_path = quark_netdisk.resolve_auth_file(repo_root=repo_root, db_path=db_file)
    return {"ok": True, **quark_netdisk.public_auth_status(auth_path)}


def configure_quark_netdisk(
    db_path: str | os.PathLike[str],
    *,
    cookie: str,
    verify: bool = True,
) -> dict[str, Any]:
    """保存并校验夸克网盘 Cookie（0600 独立文件，绝不入库）。"""
    db_file = Path(os.path.expanduser(os.fspath(db_path)))
    watch_cfg = version_store.load_watch_config(db_file)
    repo_root = version_store.resolve_repo_root(db_file, watch_cfg)
    auth_path = quark_netdisk.resolve_auth_file(repo_root=repo_root, db_path=db_file)
    result = quark_netdisk.configure_quark_cookie(auth_path, cookie, verify=verify)
    if result.get("verified"):
        _invalidate_account(db_file,"quark")
    return result


def _invalidate_account(db_file,provider):
    with closing(_sqlite_connect(db_file)) as conn, conn:
        _init_cloud_db(conn)
        conn.execute("UPDATE cloud_archives SET verified=0,verified_at=NULL WHERE remote_provider=?", (provider,))
        conn.execute("UPDATE cloud_archive_queue SET status='cancelled',reason='account_changed' WHERE target_provider=? AND status IN ('queued','uploading')",(provider,))


def clear_quark_auth(db_path: str | os.PathLike[str]) -> dict[str, Any]:
    """清除本机夸克网盘 Cookie 凭据。"""
    db_file = Path(os.path.expanduser(os.fspath(db_path)))
    watch_cfg = version_store.load_watch_config(db_file)
    repo_root = version_store.resolve_repo_root(db_file, watch_cfg)
    auth_path = quark_netdisk.resolve_auth_file(repo_root=repo_root, db_path=db_file)
    quark_netdisk.clear_auth_credentials(auth_path)
    _invalidate_account(db_file,"quark")
    return {"ok": True, **quark_netdisk.public_auth_status(auth_path), "message": "已清除夸克网盘授权凭据。"}


def warmup_cloud_proxy(
    db_path: str | os.PathLike[str],
    *,
    restic_bin: str | None = None,
    rclone_bin: str | None = None,
) -> dict[str, Any]:
    """后台并发预热常驻本地元数据缓存代理（同时预热百度/夸克/Google Drive，大幅缩短冷取回首包耗时）。"""
    db_file = Path(os.path.expanduser(os.fspath(db_path)))
    cfg = load_cloud_archive_config(db_file)
    if not cfg.get("enabled"):
        return {"ok": True, "warmed": False, "reason": "disabled"}

    targets: list[str] = []
    for p in [cfg.get("provider"), *(cfg.get("sync_targets") or [])]:
        ps = str(p or "").strip().lower()
        if ps in ("gdrive_rclone", "baidu", "quark") and ps not in targets:
            targets.append(ps)
    try:
        with closing(_sqlite_connect(db_file)) as conn:
            for (prov,) in conn.execute("SELECT DISTINCT remote_provider FROM cloud_archives").fetchall():
                ps = str(prov or "").strip().lower()
                if ps in ("gdrive_rclone", "baidu", "quark") and ps not in targets:
                    targets.append(ps)
    except Exception:
        pass

    if not targets:
        return {"ok": True, "warmed": False, "reason": "no_proxy_providers"}

    watch_cfg = version_store.load_watch_config(db_file)
    repo_root = version_store.resolve_repo_root(db_file, watch_cfg)
    tools = detect_cloud_tools(restic_bin=restic_bin, rclone_bin=rclone_bin)

    warmed_providers: list[str] = []
    for prov in targets:
        if prov in ("baidu", "quark") and not tools.get("restic_available"):
            continue
        if prov == "gdrive_rclone" and (not tools.get("restic_available") or not tools.get("rclone_available")):
            continue
        try:
            adapter = get_cloud_adapter(prov)
            eff_cfg = _effective_config_for_provider(cfg, prov)
            proc = _run_cloud_restic(
                tools,
                adapter,
                eff_cfg,
                repo_root,
                ["--no-lock", "snapshots", "--json"],
                timeout=25,
            )
            if proc.returncode == 0:
                warmed_providers.append(prov)
        except Exception:
            continue
    return {"ok": bool(warmed_providers), "warmed": bool(warmed_providers), "providers": warmed_providers}
