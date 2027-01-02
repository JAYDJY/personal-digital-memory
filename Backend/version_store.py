"""M4-C 授权目录文件版本采集、Restic 快照仓库与安全恢复引擎（纯 Python 标准库）。

核心设计原则（遵循 选型记录.md 工程结论）：
1. 默认仅监控用户明确授权目录（默认空列表，绝不扫描全盘），支持排除目录与常见文档白名单。
2. 自动探测本机 Restic（优先 `/Users/dingjinyu/Desktop/毕设/备份实验/bin/restic`，其次 PATH 中的 `restic`）；
   若环境无 Restic，自动降级为内置 SHA-256 内容寻址本地对象仓（`local_cas`），并如实返回 `backend`。
3. 捕获变更时先立即保留独立暂存副本，再写入 Restic 快照（或 local_cas），避免高频覆盖丢版。
4. 若检测到 mtime 回拨/跳跃、文件大小剧烈跳跃、读取期并发修改或上次采集失败，显式记录
   `gap_detected=True` 与 `gap_reason`，绝不脑补缺失版本。
5. 安全恢复（copy / overwrite）：
   - `overwrite` 覆盖原文件前，必须先为当前磁盘文件自动拍一份「恢复前安全快照」；
   - 恢复完成后必须重新计算目标文件 SHA-256 并与版本记录逐字节核对，不一致即报错。
"""

from __future__ import annotations

from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import secrets
import shutil
import sqlite3
from bundled_tools import sqlite_connect as _sqlite_connect
import subprocess
import sys
import tempfile
from typing import Any
import uuid

from bundled_tools import tool_candidates, read_private, save_windows_private, run_tool

import collector

DEFAULT_RESTIC_CANDIDATES: tuple[str, ...] = (
    "/Users/dingjinyu/Desktop/毕设/备份实验/bin/restic",
)

DOC_ALLOWED_EXTENSIONS: tuple[str, ...] = (
    ".docx",
    ".doc",
    ".wps",
    ".xlsx",
    ".xls",
    ".et",
    ".pptx",
    ".ppt",
    ".dps",
    ".pdf",
    ".md",
    ".txt",
    ".csv",
)

CODE_ALLOWED_EXTENSIONS: tuple[str, ...] = (
    ".py",
    ".swift",
    ".js",
    ".ts",
    ".tsx",
    ".jsx",
    ".java",
    ".c",
    ".cpp",
    ".h",
    ".go",
    ".rs",
    ".sh",
    ".sql",
    ".json",
    ".yaml",
    ".yml",
)

DEFAULT_ALLOWED_EXTENSIONS: tuple[str, ...] = (
    ".md",
    ".txt",
    ".csv",
    ".json",
    ".py",
    ".swift",
    ".docx",
    ".doc",
    ".xlsx",
    ".xls",
    ".pptx",
    ".pdf",
)

BUILTIN_EXCLUDED_DIR_NAMES: frozenset[str] = frozenset(
    {
        ".git",
        ".svn",
        ".hg",
        "node_modules",
        "build",
        "dist",
        "__pycache__",
        ".venv",
        "venv",
        ".tox",
        ".mypy_cache",
        ".pytest_cache",
        ".cache",
        ".next",
        ".nuxt",
        "target",
        "DerivedData",
        "Pods",
        ".Trash",
        ".Spotlight-V100",
        ".fseventsd",
    }
)

BUILTIN_EXCLUDED_BUNDLE_SUFFIXES: tuple[str, ...] = (
    ".app",
    ".framework",
    ".xcodeproj",
    ".xcworkspace",
    ".bundle",
    ".photoslibrary",
)

BUILTIN_LOCK_OR_TEMP_SUFFIXES: tuple[str, ...] = (
    ".tmp",
    ".temp",
    ".swp",
    ".swo",
    ".crdownload",
    ".part",
    ".download",
    ".lock",
)

DEFAULT_MAX_FILE_SIZE_MB: int = 50
DEFAULT_GAP_MTIME_JUMP_SEC: float = 3600.0
DEFAULT_GAP_SIZE_JUMP_BYTES: int = 1024 * 1024  # 1 MiB
_CHUNK_SIZE = 256 * 1024


BUILTIN_AUTO_GENERATED_FILENAMES: frozenset[str] = frozenset(
    {
        "package-lock.json",
        "yarn.lock",
        "pnpm-lock.yaml",
        "composer.lock",
        "poetry.lock",
        "cargo.lock",
        "pipfile.lock",
        "go.sum",
        "tsconfig.json",
        "jsconfig.json",
        "eslint.config.js",
        "babel.config.js",
        "postcss.config.js",
        "tailwind.config.js",
        "vite.config.ts",
        "webpack.config.js",
        "podfile.lock",
        "gemfile.lock",
        "pubspec.lock",
    }
)


def is_builtin_excluded_dir(dir_name: str) -> bool:
    """第二层过滤：自动跳过所有隐藏目录（.开头）、.git / node_modules / build / dist / 缓存与 macOS 包目录。"""
    name = (dir_name or "").strip()
    if not name or name.startswith("."):
        return True
    if name in BUILTIN_EXCLUDED_DIR_NAMES or name == "__MACOSX":
        return True
    low = name.lower()
    if any(low.endswith(suf) for suf in BUILTIN_EXCLUDED_BUNDLE_SUFFIXES):
        return True
    return False


def is_builtin_temp_or_lock_file(file_name: str) -> bool:
    """第二层过滤：自动跳过隐藏文件、Office ~$ 锁文件、自动生成锁/构建配置文件与临时文件。"""
    name = (file_name or "").strip()
    if not name:
        return True
    if name.startswith(".") or name.startswith("~$") or name.startswith("._"):
        return True
    low = name.lower()
    if low in BUILTIN_AUTO_GENERATED_FILENAMES:
        return True
    if low.endswith(".min.js") or low.endswith(".min.css") or low.endswith(".d.ts") or low.endswith(".map"):
        return True
    if any(low.endswith(suf) for suf in BUILTIN_LOCK_OR_TEMP_SUFFIXES):
        return True
    return False


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _sha256_file(path: str | os.PathLike[str]) -> tuple[str, int]:
    """流式计算文件 SHA-256 十六进制摘要与字节大小。"""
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


def _normalize_extensions(raw_exts: Any) -> list[str]:
    """规范化扩展名白名单（统一小写带前导点，去重保序；空列表回退默认白名单）。"""
    if not isinstance(raw_exts, (list, tuple, set)):
        return list(DEFAULT_ALLOWED_EXTENSIONS)
    out: list[str] = []
    seen: set[str] = set()
    for item in raw_exts:
        if not isinstance(item, str):
            continue
        cleaned = item.strip().lower()
        if not cleaned:
            continue
        if not cleaned.startswith("."):
            cleaned = "." + cleaned
        if cleaned not in seen:
            seen.add(cleaned)
            out.append(cleaned)
    return out if out else list(DEFAULT_ALLOWED_EXTENSIONS)


def _clean_path_list(items: Any) -> list[str]:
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


def _init_version_db(conn: sqlite3.Connection) -> None:
    """初始化 M4 版本仓库相关表结构（与 M1/M2/M3 表共存且零侵入）。"""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS watch_config (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            enabled INTEGER NOT NULL DEFAULT 0,
            authorized_dirs TEXT NOT NULL DEFAULT '[]',
            excluded_dirs TEXT NOT NULL DEFAULT '[]',
            allowed_extensions TEXT NOT NULL DEFAULT '[]',
            repo_dir TEXT,
            gap_mtime_jump_sec REAL NOT NULL DEFAULT 3600.0,
            gap_size_jump_bytes INTEGER NOT NULL DEFAULT 1048576,
            updated_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS file_versions (
            version_id TEXT PRIMARY KEY,
            file_path TEXT NOT NULL,
            file_name TEXT NOT NULL,
            version_num INTEGER NOT NULL,
            sha256 TEXT NOT NULL,
            size_bytes INTEGER NOT NULL,
            mtime_ns INTEGER NOT NULL,
            inode INTEGER,
            captured_at TEXT NOT NULL,
            backend TEXT NOT NULL,
            snapshot_id TEXT NOT NULL,
            repo_path TEXT NOT NULL,
            staged_rel_path TEXT,
            trigger_type TEXT NOT NULL DEFAULT 'scan',
            note TEXT,
            gap_detected INTEGER NOT NULL DEFAULT 0,
            gap_reason TEXT,
            parent_version_id TEXT
        )
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_file_versions_path_num
        ON file_versions(file_path, version_num DESC)
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_file_versions_captured
        ON file_versions(captured_at DESC)
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS file_watch_state (
            file_path TEXT PRIMARY KEY,
            last_version_id TEXT,
            last_sha256 TEXT,
            last_size_bytes INTEGER,
            last_mtime_ns INTEGER,
            last_inode INTEGER,
            last_status TEXT NOT NULL DEFAULT 'ok',
            last_error TEXT,
            updated_at TEXT NOT NULL
        )
        """
    )


def default_watch_config() -> dict[str, Any]:
    """返回默认空白监控配置（默认空目录，绝不扫全盘）。"""
    return {
        "enabled": False,
        "authorized_dirs": [],
        "excluded_dirs": [],
        "allowed_extensions": list(DEFAULT_ALLOWED_EXTENSIONS),
        "include_code_files": False,
        "max_file_size_mb": DEFAULT_MAX_FILE_SIZE_MB,
        "repo_dir": None,
        "gap_mtime_jump_sec": DEFAULT_GAP_MTIME_JUMP_SEC,
        "gap_size_jump_bytes": DEFAULT_GAP_SIZE_JUMP_BYTES,
        "updated_at": None,
    }


def _ensure_watch_config_columns(conn: sqlite3.Connection) -> None:
    """幂等升级 watch_config 表结构，补充 M7-2 的 include_code_files 与 max_file_size_mb 列。"""
    cols = {row[1] for row in conn.execute("PRAGMA table_info(watch_config)").fetchall()}
    if cols and "include_code_files" not in cols:
        conn.execute("ALTER TABLE watch_config ADD COLUMN include_code_files INTEGER NOT NULL DEFAULT 0")
    if cols and "max_file_size_mb" not in cols:
        conn.execute(
            f"ALTER TABLE watch_config ADD COLUMN max_file_size_mb INTEGER NOT NULL DEFAULT {DEFAULT_MAX_FILE_SIZE_MB}"
        )


def normalize_watch_config(raw: dict[str, Any] | None) -> dict[str, Any]:
    base = default_watch_config()
    if not isinstance(raw, dict):
        return base

    payload = raw.get("watch_config") if isinstance(raw.get("watch_config"), dict) else raw
    authorized = _clean_path_list(payload.get("authorized_dirs"))
    excluded = _clean_path_list(payload.get("excluded_dirs"))
    include_code = bool(payload.get("include_code_files", False))
    raw_exts = payload.get("allowed_extensions")
    extensions = _normalize_extensions(raw_exts)
    if include_code:
        for ext in CODE_ALLOWED_EXTENSIONS:
            if ext not in extensions:
                extensions.append(ext)

    try:
        max_size_mb = int(payload.get("max_file_size_mb", DEFAULT_MAX_FILE_SIZE_MB))
        if max_size_mb <= 0:
            max_size_mb = DEFAULT_MAX_FILE_SIZE_MB
        max_size_mb = min(max_size_mb, 2048)
    except (TypeError, ValueError):
        max_size_mb = DEFAULT_MAX_FILE_SIZE_MB

    repo_dir_raw = payload.get("repo_dir")
    repo_dir = (
        str(repo_dir_raw).strip()
        if isinstance(repo_dir_raw, str) and repo_dir_raw.strip()
        else None
    )

    try:
        gap_mtime = float(payload.get("gap_mtime_jump_sec", DEFAULT_GAP_MTIME_JUMP_SEC))
        if gap_mtime <= 0:
            gap_mtime = DEFAULT_GAP_MTIME_JUMP_SEC
    except (TypeError, ValueError):
        gap_mtime = DEFAULT_GAP_MTIME_JUMP_SEC

    try:
        gap_size = int(payload.get("gap_size_jump_bytes", DEFAULT_GAP_SIZE_JUMP_BYTES))
        if gap_size <= 0:
            gap_size = DEFAULT_GAP_SIZE_JUMP_BYTES
    except (TypeError, ValueError):
        gap_size = DEFAULT_GAP_SIZE_JUMP_BYTES

    enabled = bool(payload.get("enabled", bool(authorized)))
    return {
        "enabled": enabled,
        "authorized_dirs": authorized,
        "excluded_dirs": excluded,
        "allowed_extensions": extensions,
        "include_code_files": include_code,
        "max_file_size_mb": max_size_mb,
        "repo_dir": repo_dir,
        "gap_mtime_jump_sec": gap_mtime,
        "gap_size_jump_bytes": gap_size,
        "updated_at": payload.get("updated_at"),
    }


def load_watch_config(db_path: str | os.PathLike[str]) -> dict[str, Any]:
    """从 SQLite `watch_config` 表读取配置；不存在时返回默认空配置。"""
    db_file = Path(os.path.expanduser(os.fspath(db_path)))
    if not db_file.is_file() or db_file.stat().st_size == 0:
        return default_watch_config()
    try:
        with closing(_sqlite_connect(db_file)) as conn:
            cols = {r[1] for r in conn.execute("PRAGMA table_info(watch_config)").fetchall()}
            has_m72 = "include_code_files" in cols and "max_file_size_mb" in cols
            if has_m72:
                row = conn.execute(
                    """
                    SELECT enabled, authorized_dirs, excluded_dirs, allowed_extensions,
                           repo_dir, gap_mtime_jump_sec, gap_size_jump_bytes, updated_at,
                           include_code_files, max_file_size_mb
                    FROM watch_config
                    WHERE id = 1
                    """
                ).fetchone()
            else:
                row = conn.execute(
                    """
                    SELECT enabled, authorized_dirs, excluded_dirs, allowed_extensions,
                           repo_dir, gap_mtime_jump_sec, gap_size_jump_bytes, updated_at
                    FROM watch_config
                    WHERE id = 1
                    """
                ).fetchone()
    except sqlite3.OperationalError:
        return default_watch_config()

    if row is None:
        return default_watch_config()

    try:
        auth_dirs = json.loads(row[1]) if isinstance(row[1], str) else []
    except json.JSONDecodeError:
        auth_dirs = []
    try:
        excl_dirs = json.loads(row[2]) if isinstance(row[2], str) else []
    except json.JSONDecodeError:
        excl_dirs = []
    try:
        exts = json.loads(row[3]) if isinstance(row[3], str) else list(DEFAULT_ALLOWED_EXTENSIONS)
    except json.JSONDecodeError:
        exts = list(DEFAULT_ALLOWED_EXTENSIONS)

    return normalize_watch_config(
        {
            "enabled": bool(row[0]),
            "authorized_dirs": auth_dirs,
            "excluded_dirs": excl_dirs,
            "allowed_extensions": exts,
            "repo_dir": row[4],
            "gap_mtime_jump_sec": row[5],
            "gap_size_jump_bytes": row[6],
            "updated_at": row[7],
            "include_code_files": bool(row[8]) if len(row) > 8 else False,
            "max_file_size_mb": int(row[9]) if len(row) > 9 and row[9] is not None else DEFAULT_MAX_FILE_SIZE_MB,
        }
    )


def save_watch_config(
    db_path: str | os.PathLike[str],
    config: dict[str, Any],
    *,
    merge_existing: bool = False,
) -> dict[str, Any]:
    """持久化 `watch_config` 到 SQLite。"""
    db_file = Path(os.path.expanduser(os.fspath(db_path)))
    db_file.parent.mkdir(parents=True, exist_ok=True)

    incoming = config.get("watch_config") if isinstance(config.get("watch_config"), dict) else config
    if merge_existing:
        merged = dict(load_watch_config(db_file))
        for k in (
            "enabled",
            "authorized_dirs",
            "excluded_dirs",
            "allowed_extensions",
            "include_code_files",
            "max_file_size_mb",
            "repo_dir",
            "gap_mtime_jump_sec",
            "gap_size_jump_bytes",
        ):
            if k in incoming:
                merged[k] = incoming[k]
        normalized = normalize_watch_config(merged)
    else:
        normalized = normalize_watch_config(incoming)

    now = _now_iso()
    normalized["updated_at"] = now

    with closing(_sqlite_connect(db_file)) as conn, conn:
        _init_version_db(conn)
        _ensure_watch_config_columns(conn)
        conn.execute(
            """
            INSERT INTO watch_config (
                id, enabled, authorized_dirs, excluded_dirs, allowed_extensions,
                repo_dir, gap_mtime_jump_sec, gap_size_jump_bytes, updated_at,
                include_code_files, max_file_size_mb
            )
            VALUES (1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                enabled = excluded.enabled,
                authorized_dirs = excluded.authorized_dirs,
                excluded_dirs = excluded.excluded_dirs,
                allowed_extensions = excluded.allowed_extensions,
                repo_dir = excluded.repo_dir,
                gap_mtime_jump_sec = excluded.gap_mtime_jump_sec,
                gap_size_jump_bytes = excluded.gap_size_jump_bytes,
                updated_at = excluded.updated_at,
                include_code_files = excluded.include_code_files,
                max_file_size_mb = excluded.max_file_size_mb
            """,
            (
                1 if normalized["enabled"] else 0,
                json.dumps(normalized["authorized_dirs"], ensure_ascii=False),
                json.dumps(normalized["excluded_dirs"], ensure_ascii=False),
                json.dumps(normalized["allowed_extensions"], ensure_ascii=False),
                normalized["repo_dir"],
                float(normalized["gap_mtime_jump_sec"]),
                int(normalized["gap_size_jump_bytes"]),
                now,
                1 if normalized["include_code_files"] else 0,
                int(normalized["max_file_size_mb"]),
            ),
        )
        conn.commit()
    return normalized


def detect_restic_backend(restic_bin: str | None = None) -> dict[str, Any]:
    """自动探测 Restic 可执行文件及版本；不可用时回退 `local_cas`。"""
    env_override = os.environ.get("PDM_RESTIC_BIN")
    candidates: list[str] = []

    if restic_bin is not None:
        if restic_bin.strip() and restic_bin.strip().lower() not in ("none", "off", "disabled", "__disabled__"):
            candidates.append(os.path.expanduser(restic_bin.strip()))
    elif env_override is not None:
        cleaned = env_override.strip()
        if cleaned and cleaned.lower() not in ("none", "off", "disabled", "__disabled__"):
            candidates.append(os.path.expanduser(cleaned))
    else:
        candidates.extend(tool_candidates("restic"))

    if os.environ.get("PDM_FORCE_BUNDLED") == "1":
        candidates = tool_candidates("restic")

    for cand in candidates:
        p = Path(cand)
        if not p.is_file() or not os.access(p, os.X_OK):
            continue
        try:
            proc = run_tool(
                [str(p), "version"],
                capture_output=True,
                text=True,
                timeout=10,
            )
            if proc.returncode == 0:
                version_line = (proc.stdout or "").strip().splitlines()[0] if (proc.stdout or "").strip() else "restic"
                return {
                    "backend": "restic",
                    "restic_available": True,
                    "restic_bin": str(p),
                    "restic_version": version_line,
                }
        except (OSError, subprocess.SubprocessError):
            continue

    return {
        "backend": "local_cas",
        "restic_available": False,
        "restic_bin": None,
        "restic_version": None,
    }


def resolve_repo_root(db_path: str | os.PathLike[str], config: dict[str, Any] | None = None) -> Path:
    cfg = config if isinstance(config, dict) else load_watch_config(db_path)
    custom = cfg.get("repo_dir")
    if isinstance(custom, str) and custom.strip():
        return Path(os.path.expanduser(custom.strip())).resolve()
    db_file = Path(os.path.expanduser(os.fspath(db_path))).resolve()
    return db_file.parent / "version_repo"


def _ensure_repo_password(repo_root: Path) -> str:
    env_pw = os.environ.get("PDM_RESTIC_PASSWORD", "").strip()
    if env_pw:
        return env_pw
    repo_root.mkdir(parents=True, exist_ok=True)
    key_file = repo_root / ".repo_key"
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


def _run_restic(
    restic_bin: str,
    repo_root: Path,
    args: list[str],
    *,
    cwd: Path | None = None,
    timeout: int = 120,
    low_impact: bool = False,
) -> subprocess.CompletedProcess[str]:
    restic_repo = repo_root / "restic_repo"
    cache_dir = repo_root / "restic_cache"
    restic_repo.mkdir(parents=True, exist_ok=True)
    cache_dir.mkdir(parents=True, exist_ok=True)
    password = _ensure_repo_password(repo_root)

    env = dict(os.environ)
    env["RESTIC_REPOSITORY"] = str(restic_repo)
    env["RESTIC_PASSWORD"] = password
    env["RESTIC_CACHE_DIR"] = str(cache_dir)

    cmd: list[str] = [restic_bin, *args]
    if low_impact:
        # 锁能效核 + 低调度优先级 + 限 4 核并发，不抢前台性能核
        env.setdefault("GOMAXPROCS", "4")
        if sys.platform == "darwin" and shutil.which("taskpolicy"):
            cmd = ["taskpolicy", "-b", "nice", "-n", "15", *cmd]
        elif os.name != "nt" and shutil.which("nice"):
            cmd = ["nice", "-n", "15", *cmd]

    return run_tool(
        cmd,
        cwd=str(cwd) if cwd is not None else str(repo_root),
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def _ensure_restic_repo_initialized(restic_bin: str, repo_root: Path) -> Path:
    restic_repo = repo_root / "restic_repo"
    if not (restic_repo / "config").is_file():
        proc = _run_restic(restic_bin, repo_root, ["init"])
        if proc.returncode != 0:
            raise RuntimeError(f"初始化 Restic 仓库失败：{proc.stderr.strip() or proc.stdout.strip()}")
    return restic_repo


def _stage_file_copy(
    source_path: Path,
    staging_dir: Path,
) -> tuple[Path, str, int, int, int | str, bool]:
    """立即保留独立暂存副本，返回 (staged_path, sha256, size_bytes, mtime_ns, inode, concurrent_modified)。"""
    staging_dir.mkdir(parents=True, exist_ok=True)
    stat_before = os.stat(source_path)

    token = uuid.uuid4().hex[:12]
    safe_name = source_path.name.replace("/", "_").replace("\0", "_")
    batch_dir = staging_dir / token
    batch_dir.mkdir(parents=True, exist_ok=True)
    staged_path = batch_dir / safe_name

    digest = hashlib.sha256()
    total = 0
    with open(source_path, "rb") as src_f, open(staged_path, "wb") as dst_f:
        while True:
            chunk = src_f.read(_CHUNK_SIZE)
            if not chunk:
                break
            dst_f.write(chunk)
            digest.update(chunk)
            total += len(chunk)

    concurrent_modified = False
    try:
        stat_after = os.stat(source_path)
        if (
            stat_after.st_mtime_ns != stat_before.st_mtime_ns
            or stat_after.st_size != stat_before.st_size
            or stat_after.st_ino != stat_before.st_ino
        ):
            concurrent_modified = True
    except OSError:
        concurrent_modified = True

    return staged_path, digest.hexdigest(), total, stat_before.st_mtime_ns, collector.sqlite_file_id(stat_before.st_ino), concurrent_modified


def _store_in_local_cas(staged_path: Path, sha256_hex: str, repo_root: Path) -> tuple[str, Path]:
    """写入内置 SHA-256 内容寻址本地对象仓（原子替换）。"""
    cas_root = repo_root / "local_cas" / "objects"
    obj_dir = cas_root / sha256_hex[:2]
    obj_dir.mkdir(parents=True, exist_ok=True)
    obj_path = obj_dir / sha256_hex
    if not obj_path.is_file():
        tmp_path = obj_dir / f".tmp_{uuid.uuid4().hex}"
        shutil.copyfile(staged_path, tmp_path)
        os.replace(tmp_path, obj_path)
    return f"cas:{sha256_hex}", obj_path


def _store_in_restic(
    staged_path: Path,
    restic_bin: str,
    repo_root: Path,
    *,
    tag_file: str,
    low_impact: bool = True,
) -> tuple[str, str]:
    """将独立暂存副本写入 Restic 快照，返回 (snapshot_id, staged_rel_path)。"""
    _ensure_restic_repo_initialized(restic_bin, repo_root)
    rel_path = staged_path.relative_to(repo_root).as_posix()
    proc = _run_restic(
        restic_bin,
        repo_root,
        ["backup", "--force", "--compression", "auto", "--json", "--tag", "pdm", "--tag", tag_file, rel_path],
        cwd=repo_root,
        low_impact=low_impact,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"Restic 备份失败：{proc.stderr.strip() or proc.stdout.strip()}")

    snapshot_id: str | None = None
    for line in proc.stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict) and obj.get("snapshot_id"):
            snapshot_id = str(obj["snapshot_id"])
    if not snapshot_id:
        raise RuntimeError(f"Restic 未返回 snapshot_id：{proc.stdout[-400:]}")
    return snapshot_id, rel_path


def _store_batch_in_restic(
    staged_rel_paths: list[str],
    restic_bin: str,
    repo_root: Path,
    *,
    low_impact: bool = True,
) -> str:
    """将整批暂存文件通过 `--files-from` 合并为单次低打扰 Restic 快照（快 30–148 倍）。"""
    _ensure_restic_repo_initialized(restic_bin, repo_root)
    list_file = repo_root / "staging" / f".batch_list_{uuid.uuid4().hex[:10]}.txt"
    list_file.parent.mkdir(parents=True, exist_ok=True)
    try:
        list_file.write_text("\n".join(staged_rel_paths) + "\n", encoding="utf-8")
        proc = _run_restic(
            restic_bin,
            repo_root,
            [
                "backup",
                "--force",
                "--compression",
                "auto",
                "--json",
                "--tag",
                "pdm",
                "--tag",
                f"batch:{len(staged_rel_paths)}",
                "--files-from",
                str(list_file),
            ],
            cwd=repo_root,
            timeout=180,
            low_impact=low_impact,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"Restic 批量备份失败：{proc.stderr.strip() or proc.stdout.strip()}")

        snapshot_id: str | None = None
        for line in proc.stdout.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(obj, dict) and obj.get("snapshot_id"):
                snapshot_id = str(obj["snapshot_id"])
        if not snapshot_id:
            raise RuntimeError(f"Restic 批量备份未返回 snapshot_id：{proc.stdout[-400:]}")
        return snapshot_id
    finally:
        try:
            list_file.unlink(missing_ok=True)
        except OSError:
            pass


def _detect_gap(
    prev_state: dict[str, Any] | None,
    *,
    cur_size: int,
    cur_mtime_ns: int,
    concurrent_modified: bool,
    gap_mtime_jump_sec: float,
    gap_size_jump_bytes: int,
    trigger_type: str = "manual_scan",
) -> tuple[bool, str | None]:
    """检测是否存在版本缺口并生成显式原因说明（绝不脑补中间版本）。"""
    reasons: list[str] = []
    if concurrent_modified:
        reasons.append("文件在暂存读取期间发生并发修改，可能存在未捕获的中间版本")

    if prev_state is not None:
        if prev_state.get("last_status") == "error" or prev_state.get("last_error"):
            err = prev_state.get("last_error") or "未知错误"
            reasons.append(f"上次采集失败（{err}），期间可能存在未捕获版本")

        prev_mtime = prev_state.get("last_mtime_ns")
        if isinstance(prev_mtime, int) and prev_mtime > 0:
            delta_sec = (cur_mtime_ns - prev_mtime) / 1_000_000_000.0
            if delta_sec < 0:
                reasons.append("检测到文件修改时间回拨，可能存在外部覆盖或未捕获版本")
            elif delta_sec >= gap_mtime_jump_sec:
                reasons.append(
                    f"检测到修改时间跳跃（间隔 {delta_sec:.1f} 秒，阈值 {gap_mtime_jump_sec:.0f} 秒），期间可能存在未捕获版本"
                )

        prev_size = prev_state.get("last_size_bytes")
        if isinstance(prev_size, int) and prev_size > 0:
            size_diff = abs(cur_size - prev_size)
            if size_diff >= gap_size_jump_bytes or (
                size_diff >= 65536 and max(cur_size, prev_size) >= min(cur_size, prev_size) * 10
            ):
                reasons.append(
                    f"检测到文件大小剧烈跳跃（{prev_size} -> {cur_size} 字节），期间可能存在未捕获版本"
                )

        # 诚实边界：纯手动扫描模式下无法保证两次手动扫描之间未发生多次覆盖保存，
        # 若未命中上述具体异常，仍需显式提示可能存在未捕获的中间版本（实时监听 auto_watch 不触发此提示）。
        if trigger_type == "manual_scan" and not reasons:
            reasons.append(
                "手动扫描模式：两次手动扫描之间若发生多次保存，可能存在未捕获的中间版本（建议保持自动监听开启）"
            )

    if reasons:
        return True, "；".join(reasons)
    return False, None


def _capture_single_file(
    conn: sqlite3.Connection,
    file_path: Path,
    *,
    repo_root: Path,
    backend_info: dict[str, Any],
    gap_mtime_jump_sec: float,
    gap_size_jump_bytes: int,
    trigger_type: str = "scan",
    note: str | None = None,
    force_snapshot: bool = False,
) -> dict[str, Any]:
    """捕获单个文件的独立暂存副本并写入版本库与 SQLite。"""
    real_path = str(file_path.resolve())
    prev_row = conn.execute(
        """
        SELECT last_version_id, last_sha256, last_size_bytes, last_mtime_ns,
               last_inode, last_status, last_error
        FROM file_watch_state
        WHERE file_path = ?
        """,
        (real_path,),
    ).fetchone()
    prev_state: dict[str, Any] | None = None
    if prev_row is not None:
        prev_state = {
            "last_version_id": prev_row[0],
            "last_sha256": prev_row[1],
            "last_size_bytes": prev_row[2],
            "last_mtime_ns": prev_row[3],
            "last_inode": prev_row[4],
            "last_status": prev_row[5],
            "last_error": prev_row[6],
        }

    staging_dir = repo_root / "staging"
    staged_path: Path | None = None
    try:
        staged_path, sha256_hex, size_bytes, mtime_ns, inode, concurrent_mod = _stage_file_copy(
            file_path, staging_dir
        )

        # 内容未变化且上次采集正常，非强制拍照时直接跳过（去重）
        if (
            not force_snapshot
            and prev_state is not None
            and prev_state.get("last_status") == "ok"
            and prev_state.get("last_sha256") == sha256_hex
        ):
            conn.execute(
                """
                UPDATE file_watch_state
                SET last_mtime_ns = ?, last_size_bytes = ?, last_inode = ?, updated_at = ?
                WHERE file_path = ?
                """,
                (mtime_ns, size_bytes, inode, _now_iso(), real_path),
            )
            return {
                "captured": False,
                "unchanged": True,
                "file_path": real_path,
                "sha256": sha256_hex,
                "version_id": prev_state.get("last_version_id"),
            }

        gap_detected, gap_reason = _detect_gap(
            prev_state,
            cur_size=size_bytes,
            cur_mtime_ns=mtime_ns,
            concurrent_modified=concurrent_mod,
            gap_mtime_jump_sec=gap_mtime_jump_sec,
            gap_size_jump_bytes=gap_size_jump_bytes,
            trigger_type=trigger_type,
        )

        backend = str(backend_info["backend"])
        staged_rel_path: str | None = None
        if backend == "restic" and backend_info.get("restic_bin"):
            snapshot_id, staged_rel_path = _store_in_restic(
                staged_path,
                str(backend_info["restic_bin"]),
                repo_root,
                tag_file=f"sha:{sha256_hex[:12]}",
                low_impact=not (trigger_type == "auto_watch" and size_bytes <= 256 * 1024
                                and file_path.suffix.lower() in {".md", ".txt"}),
            )
            repo_path_str = str((repo_root / "restic_repo").resolve())
        else:
            backend = "local_cas"
            snapshot_id, obj_path = _store_in_local_cas(staged_path, sha256_hex, repo_root)
            staged_rel_path = obj_path.relative_to(repo_root).as_posix()
            repo_path_str = str((repo_root / "local_cas").resolve())

        max_num_row = conn.execute(
            "SELECT COALESCE(MAX(version_num), 0) FROM file_versions WHERE file_path = ?",
            (real_path,),
        ).fetchone()
        next_ver_num = int(max_num_row[0]) + 1 if max_num_row else 1
        version_id = f"ver_{uuid.uuid4().hex[:12]}"
        captured_at = _now_iso()
        parent_ver_id = prev_state.get("last_version_id") if prev_state else None

        conn.execute(
            """
            INSERT INTO file_versions (
                version_id, file_path, file_name, version_num, sha256, size_bytes,
                mtime_ns, inode, captured_at, backend, snapshot_id, repo_path,
                staged_rel_path, trigger_type, note, gap_detected, gap_reason, parent_version_id
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                version_id,
                real_path,
                file_path.name,
                next_ver_num,
                sha256_hex,
                size_bytes,
                mtime_ns,
                inode,
                captured_at,
                backend,
                snapshot_id,
                repo_path_str,
                staged_rel_path,
                trigger_type,
                note,
                1 if gap_detected else 0,
                gap_reason,
                parent_ver_id,
            ),
        )
        conn.execute(
            """
            INSERT INTO file_watch_state (
                file_path, last_version_id, last_sha256, last_size_bytes,
                last_mtime_ns, last_inode, last_status, last_error, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, 'ok', NULL, ?)
            ON CONFLICT(file_path) DO UPDATE SET
                last_version_id = excluded.last_version_id,
                last_sha256 = excluded.last_sha256,
                last_size_bytes = excluded.last_size_bytes,
                last_mtime_ns = excluded.last_mtime_ns,
                last_inode = excluded.last_inode,
                last_status = 'ok',
                last_error = NULL,
                updated_at = excluded.updated_at
            """,
            (real_path, version_id, sha256_hex, size_bytes, mtime_ns, inode, captured_at),
        )
        return {
            "captured": True,
            "unchanged": False,
            "version_id": version_id,
            "file_path": real_path,
            "file_name": file_path.name,
            "version_num": next_ver_num,
            "sha256": sha256_hex,
            "size_bytes": size_bytes,
            "mtime_ns": mtime_ns,
            "captured_at": captured_at,
            "backend": backend,
            "snapshot_id": snapshot_id,
            "trigger_type": trigger_type,
            "note": note,
            "gap_detected": gap_detected,
            "gap_reason": gap_reason,
            "parent_version_id": parent_ver_id,
        }
    except Exception as exc:
        err_msg = str(exc)
        conn.execute(
            """
            INSERT INTO file_watch_state (
                file_path, last_version_id, last_sha256, last_size_bytes,
                last_mtime_ns, last_inode, last_status, last_error, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, 'error', ?, ?)
            ON CONFLICT(file_path) DO UPDATE SET
                last_status = 'error',
                last_error = excluded.last_error,
                updated_at = excluded.updated_at
            """,
            (
                real_path,
                prev_state.get("last_version_id") if prev_state else None,
                prev_state.get("last_sha256") if prev_state else None,
                prev_state.get("last_size_bytes") if prev_state else None,
                prev_state.get("last_mtime_ns") if prev_state else None,
                prev_state.get("last_inode") if prev_state else None,
                err_msg,
                _now_iso(),
            ),
        )
        return {
            "captured": False,
            "error": err_msg,
            "file_path": real_path,
            "gap_detected": True,
            "gap_reason": f"本次采集失败：{err_msg}",
        }
    finally:
        if staged_path is not None:
            shutil.rmtree(staged_path.parent, ignore_errors=True)


def scan_file_versions(
    db_path: str | os.PathLike[str],
    *,
    watch_config: dict[str, Any] | None = None,
    restic_bin: str | None = None,
    trigger_type: str = "scan",
    target_paths: list[str] | None = None,
    max_capture_per_batch: int = 0,
) -> dict[str, Any]:
    """扫描用户明确授权目录，执行三层防臃肿过滤并为白名单文件捕获独立版本快照（支持分批断点续扫，绝不超时）。"""
    db_file = Path(os.path.expanduser(os.fspath(db_path)))
    db_file.parent.mkdir(parents=True, exist_ok=True)
    cfg = normalize_watch_config(watch_config) if isinstance(watch_config, dict) else load_watch_config(db_file)
    backend_info = detect_restic_backend(restic_bin=restic_bin)
    repo_root = resolve_repo_root(db_file, cfg)

    authorized_dirs = list(cfg.get("authorized_dirs") or [])
    excluded_dirs = list(cfg.get("excluded_dirs") or [])
    allowed_exts = set(cfg.get("allowed_extensions") or DEFAULT_ALLOWED_EXTENSIONS)
    max_file_size_mb = int(cfg.get("max_file_size_mb") or DEFAULT_MAX_FILE_SIZE_MB)
    max_file_size_bytes = max_file_size_mb * 1024 * 1024
    gap_mtime = float(cfg.get("gap_mtime_jump_sec", DEFAULT_GAP_MTIME_JUMP_SEC))
    gap_size = int(cfg.get("gap_size_jump_bytes", DEFAULT_GAP_SIZE_JUMP_BYTES))
    batch_cap = max(0, int(max_capture_per_batch or 0))

    if not authorized_dirs:
        with closing(_sqlite_connect(db_file)) as conn, conn:
            _init_version_db(conn)
        return {
            "ok": True,
            "backend": backend_info["backend"],
            "restic_available": backend_info["restic_available"],
            "restic_bin": backend_info["restic_bin"],
            "restic_version": backend_info["restic_version"],
            "repo_dir": str(repo_root),
            "scanned_files": 0,
            "total_candidates": 0,
            "remaining_pending": 0,
            "captured_count": 0,
            "unchanged_count": 0,
            "skipped_excluded": 0,
            "skipped_extension": 0,
            "skipped_oversize": 0,
            "error_count": 0,
            "gap_count": 0,
            "captured_versions": [],
            "errors": [],
            "message": "尚未配置授权目录，已安全跳过（绝不扫描全盘）。",
        }

    # 自动把版本仓库自身加入保护排除列表，避免递归备份仓库自身
    effective_excluded = [*excluded_dirs, str(repo_root)]
    auth_roots: list[Path] = []
    for raw_dir in authorized_dirs:
        rp = Path(os.path.expanduser(raw_dir))
        if rp.exists() and rp.is_dir():
            auth_roots.append(rp.resolve())

    scanned_files = 0
    captured_versions: list[dict[str, Any]] = []
    unchanged_count = 0
    skipped_excluded = 0
    skipped_extension = 0
    skipped_oversize = 0
    errors: list[dict[str, Any]] = []
    seen_real_files: set[str] = set()
    candidate_files: list[Path] = []

    def _collect_candidate(fpath: Path, root_real: Path) -> None:
        nonlocal skipped_excluded, skipped_extension, skipped_oversize
        if fpath.is_symlink() or not fpath.is_file():
            return
        if is_builtin_temp_or_lock_file(fpath.name):
            skipped_excluded += 1
            return
        try:
            rel_parts = fpath.resolve().relative_to(root_real).parts[:-1]
        except ValueError:
            skipped_excluded += 1
            return
        if any(is_builtin_excluded_dir(part) for part in rel_parts):
            skipped_excluded += 1
            return
        if collector.is_path_excluded(fpath, effective_excluded, root_dir=root_real):
            skipped_excluded += 1
            return
        if fpath.suffix.lower() not in allowed_exts:
            skipped_extension += 1
            return
        try:
            fsize = fpath.stat().st_size
        except OSError:
            return
        if fsize > max_file_size_bytes:
            skipped_oversize += 1
            return

        real_str = str(fpath.resolve())
        if real_str in seen_real_files:
            return
        seen_real_files.add(real_str)
        candidate_files.append(fpath)

    # 先快速收集所有符合三层过滤的候选文件，算出精准总数 total_candidates
    if target_paths:
        for raw_tp in target_paths:
            if not isinstance(raw_tp, str) or not raw_tp.strip():
                continue
            tp = Path(os.path.expanduser(raw_tp.strip()))
            if not tp.exists():
                continue
            tp_real = tp.resolve()
            matched_root = next(
                (ar for ar in auth_roots if tp_real == ar or str(tp_real).startswith(str(ar) + os.sep)),
                None,
            )
            if matched_root is None:
                skipped_excluded += 1
                continue
            if tp_real.is_file():
                _collect_candidate(tp_real, matched_root)
            elif tp_real.is_dir():
                for dirpath, dirnames, filenames in os.walk(tp_real):
                    dirnames[:] = [
                        d
                        for d in sorted(dirnames)
                        if not is_builtin_excluded_dir(d)
                        and not (os.name == "nt" and (Path(dirpath) / d).is_junction())
                        and not collector.is_path_excluded(Path(dirpath) / d, effective_excluded, root_dir=matched_root)
                    ]
                    for fname in sorted(filenames):
                        _collect_candidate(Path(dirpath) / fname, matched_root)
    else:
        for raw_dir in authorized_dirs:
            root_path = Path(os.path.expanduser(raw_dir))
            if not root_path.exists() or not root_path.is_dir():
                errors.append({"path": raw_dir, "error": "授权目录不存在或不是目录"})
                continue
            root_real = root_path.resolve()

            for dirpath, dirnames, filenames in os.walk(root_real):
                kept_dirs: list[str] = []
                for dname in sorted(dirnames):
                    full_dir = Path(dirpath) / dname
                    if (os.name == "nt" and (full_dir.is_symlink() or full_dir.is_junction())) or is_builtin_excluded_dir(dname) or collector.is_path_excluded(
                        full_dir, effective_excluded, root_dir=root_real
                    ):
                        skipped_excluded += 1
                        continue
                    kept_dirs.append(dname)
                dirnames[:] = kept_dirs

                for fname in sorted(filenames):
                    _collect_candidate(Path(dirpath) / fname, root_real)

    total_candidates = len(candidate_files)
    remaining_pending = 0

    with closing(_sqlite_connect(db_file)) as conn:
        _init_version_db(conn)
        _ensure_watch_config_columns(conn)
        # Obtain the write slot before reading state, avoiding stale snapshot
        # upgrades when two collectors capture the same file concurrently.
        conn.execute("BEGIN IMMEDIATE")
        # 快速查询已入库状态（mtime_ns + size_bytes 均未变的文件直接 O(1) 跳过，无需重算 SHA-256）
        existing_states: dict[str, tuple[int | None, int | None, str | None]] = {}
        for row in conn.execute("SELECT file_path, last_mtime_ns, last_size_bytes, last_status FROM file_watch_state").fetchall():
            existing_states[str(row[0])] = (row[1], row[2], row[3])

        pending_to_capture: list[Path] = []
        for fpath in candidate_files:
            real_str = str(fpath.resolve())
            try:
                st = fpath.stat()
            except OSError:
                continue
            prev = existing_states.get(real_str)
            if prev is not None and prev[2] == "ok" and prev[0] == st.st_mtime_ns and prev[1] == st.st_size:
                unchanged_count += 1
                scanned_files += 1
            else:
                pending_to_capture.append(fpath)

        to_process = pending_to_capture[:batch_cap] if batch_cap > 0 else pending_to_capture
        remaining_pending = max(0, len(pending_to_capture) - len(to_process))

        # 批量加速路径：当后端为 Restic 且本批待捕获文件 >= 2 时，合并为单次低打扰 Restic 快照
        if (
            len(to_process) >= 2
            and str(backend_info.get("backend")) == "restic"
            and backend_info.get("restic_bin")
        ):
            staging_dir = repo_root / "staging"
            staged_items: list[dict[str, Any]] = []
            batch_fallback_paths: list[Path] = []
            try:
                for fpath in to_process:
                    scanned_files += 1
                    real_path = str(fpath.resolve())
                    prev_row = conn.execute(
                        """
                        SELECT last_version_id, last_sha256, last_size_bytes, last_mtime_ns,
                               last_inode, last_status, last_error
                        FROM file_watch_state
                        WHERE file_path = ?
                        """,
                        (real_path,),
                    ).fetchone()
                    prev_state = (
                        {
                            "last_version_id": prev_row[0],
                            "last_sha256": prev_row[1],
                            "last_size_bytes": prev_row[2],
                            "last_mtime_ns": prev_row[3],
                            "last_inode": prev_row[4],
                            "last_status": prev_row[5],
                            "last_error": prev_row[6],
                        }
                        if prev_row is not None
                        else None
                    )
                    try:
                        staged_path, sha256_hex, size_bytes, mtime_ns, inode, concurrent_mod = _stage_file_copy(
                            fpath, staging_dir
                        )
                    except Exception as exc:
                        err_msg = str(exc)
                        conn.execute(
                            """
                            INSERT INTO file_watch_state (
                                file_path, last_version_id, last_sha256, last_size_bytes,
                                last_mtime_ns, last_inode, last_status, last_error, updated_at
                            ) VALUES (?, ?, ?, ?, ?, ?, 'error', ?, ?)
                            ON CONFLICT(file_path) DO UPDATE SET
                                last_status = 'error',
                                last_error = excluded.last_error,
                                updated_at = excluded.updated_at
                            """,
                            (
                                real_path,
                                prev_state.get("last_version_id") if prev_state else None,
                                prev_state.get("last_sha256") if prev_state else None,
                                prev_state.get("last_size_bytes") if prev_state else None,
                                prev_state.get("last_mtime_ns") if prev_state else None,
                                prev_state.get("last_inode") if prev_state else None,
                                err_msg,
                                _now_iso(),
                            ),
                        )
                        conn.commit()
                        errors.append(
                            {
                                "file_path": real_path,
                                "error": err_msg,
                                "gap_detected": True,
                                "gap_reason": f"本次采集失败：{err_msg}",
                            }
                        )
                        continue

                    if (
                        prev_state is not None
                        and prev_state.get("last_status") == "ok"
                        and prev_state.get("last_sha256") == sha256_hex
                    ):
                        shutil.rmtree(staged_path.parent, ignore_errors=True)
                        conn.execute(
                            """
                            UPDATE file_watch_state
                            SET last_mtime_ns = ?, last_size_bytes = ?, last_inode = ?, updated_at = ?
                            WHERE file_path = ?
                            """,
                            (mtime_ns, size_bytes, inode, _now_iso(), real_path),
                        )
                        unchanged_count += 1
                        continue

                    gap_detected, gap_reason = _detect_gap(
                        prev_state,
                        cur_size=size_bytes,
                        cur_mtime_ns=mtime_ns,
                        concurrent_modified=concurrent_mod,
                        gap_mtime_jump_sec=gap_mtime,
                        gap_size_jump_bytes=gap_size,
                        trigger_type=trigger_type,
                    )
                    staged_items.append(
                        {
                            "fpath": fpath,
                            "real_path": real_path,
                            "staged_path": staged_path,
                            "staged_rel_path": staged_path.relative_to(repo_root).as_posix(),
                            "sha256": sha256_hex,
                            "size_bytes": size_bytes,
                            "mtime_ns": mtime_ns,
                            "inode": inode,
                            "gap_detected": gap_detected,
                            "gap_reason": gap_reason,
                            "parent_version_id": prev_state.get("last_version_id") if prev_state else None,
                        }
                    )

                if staged_items:
                    try:
                        snapshot_id = _store_batch_in_restic(
                            [item["staged_rel_path"] for item in staged_items],
                            str(backend_info["restic_bin"]),
                            repo_root,
                            # Avoid background scheduling delays on a single small
                            # interactive text save. Large and bulk jobs stay throttled.
                            low_impact=not (
                                trigger_type == "auto_watch" and len(staged_items) == 1
                                and staged_items[0]["size_bytes"] <= 256 * 1024
                                and Path(staged_items[0]["real_path"]).suffix.lower() in {".md", ".txt"}
                            ),
                        )
                        repo_path_str = str((repo_root / "restic_repo").resolve())
                        captured_at = _now_iso()
                        for item in staged_items:
                            max_num_row = conn.execute(
                                "SELECT COALESCE(MAX(version_num), 0) FROM file_versions WHERE file_path = ?",
                                (item["real_path"],),
                            ).fetchone()
                            next_ver_num = int(max_num_row[0]) + 1 if max_num_row else 1
                            version_id = f"ver_{uuid.uuid4().hex[:12]}"
                            conn.execute(
                                """
                                INSERT INTO file_versions (
                                    version_id, file_path, file_name, version_num, sha256, size_bytes,
                                    mtime_ns, inode, captured_at, backend, snapshot_id, repo_path,
                                    staged_rel_path, trigger_type, note, gap_detected, gap_reason, parent_version_id
                                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                                """,
                                (
                                    version_id,
                                    item["real_path"],
                                    item["fpath"].name,
                                    next_ver_num,
                                    item["sha256"],
                                    item["size_bytes"],
                                    item["mtime_ns"],
                                    item["inode"],
                                    captured_at,
                                    "restic",
                                    snapshot_id,
                                    repo_path_str,
                                    item["staged_rel_path"],
                                    trigger_type,
                                    None,
                                    1 if item["gap_detected"] else 0,
                                    item["gap_reason"],
                                    item["parent_version_id"],
                                ),
                            )
                            conn.execute(
                                """
                                INSERT INTO file_watch_state (
                                    file_path, last_version_id, last_sha256, last_size_bytes,
                                    last_mtime_ns, last_inode, last_status, last_error, updated_at
                                ) VALUES (?, ?, ?, ?, ?, ?, 'ok', NULL, ?)
                                ON CONFLICT(file_path) DO UPDATE SET
                                    last_version_id = excluded.last_version_id,
                                    last_sha256 = excluded.last_sha256,
                                    last_size_bytes = excluded.last_size_bytes,
                                    last_mtime_ns = excluded.last_mtime_ns,
                                    last_inode = excluded.last_inode,
                                    last_status = 'ok',
                                    last_error = NULL,
                                    updated_at = excluded.updated_at
                                """,
                                (
                                    item["real_path"],
                                    version_id,
                                    item["sha256"],
                                    item["size_bytes"],
                                    item["mtime_ns"],
                                    item["inode"],
                                    captured_at,
                                ),
                            )
                            captured_versions.append(
                                {
                                    "captured": True,
                                    "unchanged": False,
                                    "version_id": version_id,
                                    "file_path": item["real_path"],
                                    "file_name": item["fpath"].name,
                                    "version_num": next_ver_num,
                                    "sha256": item["sha256"],
                                    "size_bytes": item["size_bytes"],
                                    "mtime_ns": item["mtime_ns"],
                                    "captured_at": captured_at,
                                    "backend": "restic",
                                    "snapshot_id": snapshot_id,
                                    "trigger_type": trigger_type,
                                    "note": None,
                                    "gap_detected": item["gap_detected"],
                                    "gap_reason": item["gap_reason"],
                                    "parent_version_id": item["parent_version_id"],
                                }
                            )
                        conn.commit()
                    except Exception:
                        # 极端兜底：批量失败时逐文件回退以精准定位单文件异常
                        batch_fallback_paths = [item["fpath"] for item in staged_items]
                else:
                    conn.commit()
            finally:
                for item in staged_items:
                    shutil.rmtree(item["staged_path"].parent, ignore_errors=True)

            for fpath in batch_fallback_paths:
                res = _capture_single_file(
                    conn,
                    fpath,
                    repo_root=repo_root,
                    backend_info=backend_info,
                    gap_mtime_jump_sec=gap_mtime,
                    gap_size_jump_bytes=gap_size,
                    trigger_type=trigger_type,
                )
                conn.commit()
                if res.get("captured"):
                    captured_versions.append(res)
                elif res.get("unchanged"):
                    unchanged_count += 1
                elif res.get("error"):
                    errors.append(
                        {
                            "file_path": res["file_path"],
                            "error": res["error"],
                            "gap_detected": True,
                            "gap_reason": res.get("gap_reason"),
                        }
                    )
        else:
            for fpath in to_process:
                scanned_files += 1
                res = _capture_single_file(
                    conn,
                    fpath,
                    repo_root=repo_root,
                    backend_info=backend_info,
                    gap_mtime_jump_sec=gap_mtime,
                    gap_size_jump_bytes=gap_size,
                    trigger_type=trigger_type,
                )
                # 每捕获一个文件立即提交，防止长任务中断导致进度丢失
                conn.commit()
                if res.get("captured"):
                    captured_versions.append(res)
                elif res.get("unchanged"):
                    unchanged_count += 1
                elif res.get("error"):
                    errors.append(
                        {
                            "file_path": res["file_path"],
                            "error": res["error"],
                            "gap_detected": True,
                            "gap_reason": res.get("gap_reason"),
                        }
                    )

    gap_count = sum(1 for item in captured_versions if item.get("gap_detected")) + len(errors)
    return {
        "ok": True,
        "backend": backend_info["backend"],
        "restic_available": backend_info["restic_available"],
        "restic_bin": backend_info["restic_bin"],
        "restic_version": backend_info["restic_version"],
        "repo_dir": str(repo_root),
        "scanned_files": scanned_files,
        "total_candidates": total_candidates,
        "remaining_pending": remaining_pending,
        "captured_count": len(captured_versions),
        "unchanged_count": unchanged_count,
        "skipped_excluded": skipped_excluded,
        "skipped_extension": skipped_extension,
        "skipped_oversize": skipped_oversize,
        "error_count": len(errors),
        "gap_count": gap_count,
        "captured_versions": captured_versions,
        "errors": errors,
    }


def _is_path_matching_watch_config(
    file_path_str: str,
    cfg: dict[str, Any],
    repo_root: Path,
) -> bool:
    """判断一条已入库文件路径是否符合当前 watch_config（授权目录 + 排除目录 + 后缀开关）。"""
    authorized_dirs = list(cfg.get("authorized_dirs") or [])
    if not authorized_dirs:
        return False
    excluded_dirs = [*list(cfg.get("excluded_dirs") or []), str(repo_root)]
    allowed_exts = {e.lower() for e in (cfg.get("allowed_extensions") or DOC_ALLOWED_EXTENSIONS)}
    if bool(cfg.get("include_code_files", False)):
        allowed_exts.update(e.lower() for e in CODE_ALLOWED_EXTENSIONS)

    p = Path(file_path_str)
    if is_builtin_temp_or_lock_file(p.name):
        return False
    if p.suffix.lower() not in allowed_exts:
        return False

    p_resolved = p.resolve() if p.exists() else Path(os.path.normpath(file_path_str))
    matched_root: Path | None = None
    for raw_dir in authorized_dirs:
        root_p = Path(os.path.expanduser(raw_dir))
        root_real = root_p.resolve() if root_p.exists() else Path(os.path.normpath(str(root_p)))
        if p_resolved == root_real or str(p_resolved).startswith(str(root_real) + os.sep):
            matched_root = root_real
            break
    if matched_root is None:
        return False
    try:
        rel_parts = p_resolved.relative_to(matched_root).parts[:-1]
    except ValueError:
        return False
    if any(is_builtin_excluded_dir(part) for part in rel_parts):
        return False
    if collector.is_path_excluded(p_resolved, excluded_dirs, root_dir=matched_root):
        return False
    return True


def list_versioned_files(
    db_path: str | os.PathLike[str],
    *,
    limit: int = 200,
    offset: int = 0,
    active_only: bool = False,
) -> dict[str, Any]:
    """列出已捕获历史版本的文件摘要（支持 active_only=True 仅看当前开启范围）。"""
    db_file = Path(os.path.expanduser(os.fspath(db_path)))
    limit = max(1, min(int(limit), 1000))
    offset = max(0, int(offset))
    if not db_file.is_file() or db_file.stat().st_size == 0:
        return {"ok": True, "total": 0, "all_total": 0, "untracked_count": 0, "files": []}

    cfg = load_watch_config(db_file)
    repo_root = resolve_repo_root(db_file, cfg)

    try:
        with closing(_sqlite_connect(db_file)) as conn:
            conn.row_factory = sqlite3.Row
            _init_version_db(conn)
            all_rows = conn.execute(
                """
                SELECT
                    fv.file_path,
                    fv.file_name,
                    COUNT(*) AS version_count,
                    MAX(fv.version_num) AS latest_version_num,
                    SUM(fv.gap_detected) AS gap_count,
                    MAX(fv.captured_at) AS latest_captured_at
                FROM file_versions fv
                GROUP BY fv.file_path
                ORDER BY latest_captured_at DESC, fv.file_path ASC
                """
            ).fetchall()

            all_total = len(all_rows)
            active_rows = [
                r for r in all_rows if _is_path_matching_watch_config(str(r["file_path"]), cfg, repo_root)
            ]
            untracked_count = max(0, all_total - len(active_rows))
            target_rows = active_rows if active_only else all_rows
            total = len(target_rows)
            page_rows = target_rows[offset : offset + limit]

            files_out: list[dict[str, Any]] = []
            for r in page_rows:
                fpath = str(r["file_path"])
                latest = conn.execute(
                    """
                    SELECT version_id, sha256, size_bytes, mtime_ns, backend, snapshot_id, captured_at,
                           gap_detected, gap_reason
                    FROM file_versions
                    WHERE file_path = ?
                    ORDER BY version_num DESC
                    LIMIT 1
                    """,
                    (fpath,),
                ).fetchone()
                p = Path(fpath)
                exists_on_disk = p.is_file()
                disk_modified = False
                if exists_on_disk and latest is not None:
                    try:
                        st = p.stat()
                        # 快速用 mtime_ns + size_bytes 比对，一致时免算全文件 SHA-256
                        if st.st_size != int(latest["size_bytes"]) or st.st_mtime_ns != int(latest["mtime_ns"]):
                            cur_sha, _ = _sha256_file(p)
                            disk_modified = cur_sha != str(latest["sha256"])
                    except OSError:
                        disk_modified = True
                files_out.append(
                    {
                        "file_path": fpath,
                        "file_name": str(r["file_name"]),
                        "version_count": int(r["version_count"]),
                        "latest_version_num": int(r["latest_version_num"]),
                        "latest_version_id": str(latest["version_id"]) if latest else None,
                        "latest_sha256": str(latest["sha256"]) if latest else None,
                        "latest_size_bytes": int(latest["size_bytes"]) if latest else 0,
                        "latest_backend": str(latest["backend"]) if latest else None,
                        "latest_snapshot_id": str(latest["snapshot_id"]) if latest else None,
                        "latest_captured_at": str(latest["captured_at"]) if latest else str(r["latest_captured_at"]),
                        "gap_count": int(r["gap_count"] or 0),
                        "has_gap": bool(r["gap_count"]),
                        "exists_on_disk": exists_on_disk,
                        "current_disk_modified": disk_modified,
                    }
                )
    except sqlite3.OperationalError:
        return {"ok": True, "total": 0, "all_total": 0, "untracked_count": 0, "files": []}

    return {
        "ok": True,
        "total": total,
        "all_total": all_total,
        "untracked_count": untracked_count,
        "active_only": bool(active_only),
        "files": files_out,
    }


def prune_untracked_versions(db_path: str | os.PathLike[str]) -> dict[str, Any]:
    """清理不再符合当前 watch_config（已取消后缀/已移除或排除目录）的历史版本索引（绝不删除用户原文件）。"""
    db_file = Path(os.path.expanduser(os.fspath(db_path)))
    if not db_file.is_file() or db_file.stat().st_size == 0:
        return {"ok": True, "removed_files": 0, "removed_versions": 0, "remaining_files": 0}

    cfg = load_watch_config(db_file)
    repo_root = resolve_repo_root(db_file, cfg)

    with closing(_sqlite_connect(db_file)) as conn:
        _init_version_db(conn)
        rows = conn.execute("SELECT DISTINCT file_path FROM file_versions").fetchall()
        to_remove = [
            str(r[0]) for r in rows if not _is_path_matching_watch_config(str(r[0]), cfg, repo_root)
        ]
        removed_versions = 0
        if to_remove:
            for fpath in to_remove:
                cur = conn.execute("DELETE FROM file_versions WHERE file_path = ?", (fpath,))
                removed_versions += int(cur.rowcount or 0)
                conn.execute("DELETE FROM file_watch_state WHERE file_path = ?", (fpath,))
            conn.commit()
        rem_row = conn.execute("SELECT COUNT(DISTINCT file_path) FROM file_versions").fetchone()
        remaining_files = int(rem_row[0]) if rem_row else 0

    return {
        "ok": True,
        "removed_files": len(to_remove),
        "removed_versions": removed_versions,
        "remaining_files": remaining_files,
        "message": f"已安全清理 {len(to_remove)} 个未追踪文件的 {removed_versions} 条历史索引（未触碰电脑上的任何原文件）。",
    }


def list_file_versions(
    db_path: str | os.PathLike[str],
    file_path: str,
    *,
    limit: int = 100,
    offset: int = 0,
) -> dict[str, Any]:
    """列出指定文件的历史版本列表（按版本号倒序）。"""
    db_file = Path(os.path.expanduser(os.fspath(db_path)))
    limit = max(1, min(int(limit), 1000))
    offset = max(0, int(offset))
    cleaned = str(Path(os.path.expanduser(file_path)).resolve()) if file_path and file_path.strip() else ""
    if not cleaned:
        raise ValueError("list_file_versions 需要提供有效的 file_path")
    if not db_file.is_file() or db_file.stat().st_size == 0:
        return {"ok": True, "file_path": cleaned, "total": 0, "versions": []}

    with closing(_sqlite_connect(db_file)) as conn:
        conn.row_factory = sqlite3.Row
        _init_version_db(conn)
        total_row = conn.execute(
            "SELECT COUNT(*) FROM file_versions WHERE file_path = ?",
            (cleaned,),
        ).fetchone()
        total = int(total_row[0]) if total_row else 0

        rows = conn.execute(
            """
            SELECT version_id, file_path, file_name, version_num, sha256, size_bytes,
                   mtime_ns, inode, captured_at, backend, snapshot_id, repo_path,
                   staged_rel_path, trigger_type, note, gap_detected, gap_reason,
                   parent_version_id
            FROM file_versions
            WHERE file_path = ?
            ORDER BY version_num DESC
            LIMIT ? OFFSET ?
            """,
            (cleaned, limit, offset),
        ).fetchall()

    versions = [
        {
            "version_id": str(r["version_id"]),
            "file_path": str(r["file_path"]),
            "file_name": str(r["file_name"]),
            "version_num": int(r["version_num"]),
            "sha256": str(r["sha256"]),
            "size_bytes": int(r["size_bytes"]),
            "mtime_ns": int(r["mtime_ns"]),
            "inode": int(str(r["inode"]).removeprefix("id:")) if r["inode"] is not None else None,
            "captured_at": str(r["captured_at"]),
            "backend": str(r["backend"]),
            "snapshot_id": str(r["snapshot_id"]),
            "repo_path": str(r["repo_path"]),
            "trigger_type": str(r["trigger_type"]),
            "note": r["note"],
            "gap_detected": bool(r["gap_detected"]),
            "gap_reason": r["gap_reason"],
            "parent_version_id": r["parent_version_id"],
        }
        for r in rows
    ]
    return {"ok": True, "file_path": cleaned, "total": total, "versions": versions}


def _extract_version_to_temp(
    version_row: sqlite3.Row,
    *,
    repo_root: Path,
    tmp_dir: Path,
    restic_bin: str | None = None,
) -> Path:
    """从 Restic 快照或 local_cas 提取版本内容到临时目录。"""
    backend = str(version_row["backend"])
    snapshot_id = str(version_row["snapshot_id"])
    staged_rel = version_row["staged_rel_path"]
    file_name = str(version_row["file_name"])

    if backend == "restic":
        backend_info = detect_restic_backend(restic_bin=restic_bin)
        if not backend_info["restic_available"] or not backend_info["restic_bin"]:
            raise RuntimeError("该版本存储在 Restic 仓库中，但当前环境未找到可用的 restic 可执行文件")
        restore_root = tmp_dir / "restic_out"
        restore_root.mkdir(parents=True, exist_ok=True)
        # 优先使用 --include 仅精准提取目标单文件（批量快照下也只需 ~0.7s，不解压整批）
        if isinstance(staged_rel, str) and staged_rel.strip():
            include_arg = "/" + staged_rel.strip().lstrip("/")
            proc_inc = _run_restic(
                str(backend_info["restic_bin"]),
                repo_root,
                ["--no-cache", "restore", snapshot_id, "--include", include_arg, "--target", str(restore_root)],
                cwd=repo_root,
                low_impact=False,
            )
            if proc_inc.returncode == 0:
                exact = restore_root / staged_rel
                if exact.is_file():
                    return exact

        proc = _run_restic(
            str(backend_info["restic_bin"]),
            repo_root,
            ["--no-cache", "restore", snapshot_id, "--target", str(restore_root)],
            cwd=repo_root,
            low_impact=False,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"Restic 恢复快照 {snapshot_id} 失败：{proc.stderr.strip() or proc.stdout.strip()}")

        if isinstance(staged_rel, str) and staged_rel.strip():
            exact = restore_root / staged_rel
            if exact.is_file():
                return exact
        # 兜底按文件名在恢复树中查找
        candidates = [p for p in restore_root.rglob("*") if p.is_file()]
        if len(candidates) == 1:
            return candidates[0]
        for cand in candidates:
            if cand.name == file_name:
                return cand
        raise RuntimeError(f"Restic 快照 {snapshot_id} 中未找到预期文件：{file_name}")

    if backend == "local_cas":
        sha_hex = str(version_row["sha256"])
        obj_path = repo_root / "local_cas" / "objects" / sha_hex[:2] / sha_hex
        if not obj_path.is_file() and isinstance(staged_rel, str) and staged_rel.strip():
            alt = repo_root / staged_rel
            if alt.is_file():
                obj_path = alt
        if not obj_path.is_file():
            raise RuntimeError(f"内置 CAS 对象缺失：{sha_hex}")
        out_file = tmp_dir / file_name
        shutil.copyfile(obj_path, out_file)
        return out_file

    raise RuntimeError(f"不支持的版本存储后端：{backend}")


def _default_copy_target(orig_path: Path, version_num: int, version_id: str) -> Path:
    short_id = version_id.replace("ver_", "")[:6]
    candidate = orig_path.with_name(f"{orig_path.stem}_restored_v{version_num}_{short_id}{orig_path.suffix}")
    idx = 1
    while candidate.exists():
        candidate = orig_path.with_name(
            f"{orig_path.stem}_restored_v{version_num}_{short_id}_{idx}{orig_path.suffix}"
        )
        idx += 1
    return candidate


def restore_version(
    db_path: str | os.PathLike[str],
    version_id: str,
    *,
    mode: str = "copy",
    target_path: str | os.PathLike[str] | None = None,
    restic_bin: str | None = None,
) -> dict[str, Any]:
    """安全恢复指定版本（copy 另存 / overwrite 覆盖）。

    安全不变量：
    1. overwrite 模式在覆盖原文件前，必须先为当前磁盘文件自动拍一份「恢复前安全快照」；
    2. 恢复写入前后均严格计算 SHA-256 并与版本记录逐字节核对，不一致即报错且不破坏目标文件。
    """
    mode_clean = str(mode or "copy").strip().lower()
    if mode_clean not in ("copy", "overwrite"):
        raise ValueError(f"不支持的恢复模式：{mode}（仅支持 copy 或 overwrite）")
    if not isinstance(version_id, str) or not version_id.strip():
        raise ValueError("restore_version 需要提供有效的 version_id")

    db_file = Path(os.path.expanduser(os.fspath(db_path)))
    cfg = load_watch_config(db_file)
    repo_root = resolve_repo_root(db_file, cfg)

    with closing(_sqlite_connect(db_file)) as conn:
        conn.row_factory = sqlite3.Row
        _init_version_db(conn)
        row = conn.execute(
            "SELECT * FROM file_versions WHERE version_id = ?",
            (version_id.strip(),),
        ).fetchone()
        if row is None:
            raise ValueError(f"未找到指定版本记录：{version_id}")

        orig_path = Path(str(row["file_path"]))
        expected_sha256 = str(row["sha256"])
        expected_size = int(row["size_bytes"])
        version_num = int(row["version_num"])

        if mode_clean == "copy":
            if target_path is not None and str(target_path).strip():
                dest = Path(os.path.expanduser(os.fspath(target_path)))
                if dest.is_dir():
                    dest = dest / f"{orig_path.stem}_v{version_num}{orig_path.suffix}"
                dest = dest.resolve()
                if dest == orig_path.resolve():
                    raise ValueError("copy 模式不允许直接覆盖原文件，请使用 overwrite 模式或指定其他另存路径")
            else:
                dest = _default_copy_target(orig_path, version_num, str(row["version_id"])).resolve()
        else:
            dest = (
                Path(os.path.expanduser(os.fspath(target_path))).resolve()
                if target_path is not None and str(target_path).strip()
                else orig_path.resolve()
            )

        # 步骤 1：先从仓库提取到隔离临时目录，并在动目标文件之前先完成 SHA-256 逐字节预检
        with tempfile.TemporaryDirectory(prefix="pdm_restore_") as tmp_str:
            tmp_dir = Path(tmp_str)
            extracted = _extract_version_to_temp(
                row, repo_root=repo_root, tmp_dir=tmp_dir, restic_bin=restic_bin
            )
            pre_sha, pre_size = _sha256_file(extracted)
            if pre_sha != expected_sha256 or pre_size != expected_size:
                raise ValueError(
                    f"版本内容校验失败，已中止恢复（期望 SHA-256={expected_sha256}，实际={pre_sha}）"
                )

            # 步骤 2：overwrite 覆盖前，若目标磁盘文件存在，必须先自动拍一份「恢复前安全快照」
            pre_restore_backup: dict[str, Any] | None = None
            if mode_clean == "overwrite" and dest.is_file():
                backend_info = detect_restic_backend(restic_bin=restic_bin)
                with conn:
                    backup_res = _capture_single_file(
                        conn,
                        dest,
                        repo_root=repo_root,
                        backend_info=backend_info,
                        gap_mtime_jump_sec=float(cfg.get("gap_mtime_jump_sec", DEFAULT_GAP_MTIME_JUMP_SEC)),
                        gap_size_jump_bytes=int(cfg.get("gap_size_jump_bytes", DEFAULT_GAP_SIZE_JUMP_BYTES)),
                        trigger_type="pre_restore_backup",
                        note=f"覆盖恢复至 {row['version_id']}（v{version_num}）前自动拍摄的安全快照",
                        force_snapshot=True,
                    )
                    conn.commit()
                if not backup_res.get("captured"):
                    raise RuntimeError(
                        f"覆盖恢复前自动备份当前文件失败，已中止覆盖：{backup_res.get('error', '未知错误')}"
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

            # 步骤 3：原子落盘
            dest.parent.mkdir(parents=True, exist_ok=True)
            stage_dest = dest.parent / f".pdm_restore_{uuid.uuid4().hex[:10]}.tmp"
            try:
                shutil.copyfile(extracted, stage_dest)
                os.replace(stage_dest, dest)
            finally:
                if stage_dest.exists():
                    try:
                        stage_dest.unlink()
                    except OSError:
                        pass

        # 步骤 4：落盘后重新计算目标文件 SHA-256 并与版本记录逐字节核对
        final_sha, final_size = _sha256_file(dest)
        if final_sha != expected_sha256 or final_size != expected_size:
            raise ValueError(
                f"落盘后 SHA-256 二次核对失败（期望={expected_sha256}，实际={final_sha}）"
            )

        return {
            "ok": True,
            "version_id": str(row["version_id"]),
            "version_num": version_num,
            "mode": mode_clean,
            "backend": str(row["backend"]),
            "snapshot_id": str(row["snapshot_id"]),
            "source_file_path": str(orig_path),
            "restored_path": str(dest),
            "expected_sha256": expected_sha256,
            "actual_sha256": final_sha,
            "size_bytes": final_size,
            "sha256_verified": True,
            "pre_restore_backup": pre_restore_backup,
        }


def verify_version_repo(
    db_path: str | os.PathLike[str],
    *,
    restic_bin: str | None = None,
) -> dict[str, Any]:
    """校验版本仓库完整性（Restic `check --read-data` + local_cas 全对象 SHA-256 校验）。"""
    db_file = Path(os.path.expanduser(os.fspath(db_path)))
    cfg = load_watch_config(db_file)
    repo_root = resolve_repo_root(db_file, cfg)
    backend_info = detect_restic_backend(restic_bin=restic_bin)

    total_files = 0
    total_versions = 0
    gap_count = 0
    restic_versions: list[dict[str, Any]] = []
    cas_versions: list[dict[str, Any]] = []

    if db_file.is_file() and db_file.stat().st_size > 0:
        with closing(_sqlite_connect(db_file)) as conn:
            conn.row_factory = sqlite3.Row
            _init_version_db(conn)
            stats = conn.execute(
                """
                SELECT COUNT(DISTINCT file_path) AS fcnt,
                       COUNT(*) AS vcnt,
                       COALESCE(SUM(gap_detected), 0) AS gcnt
                FROM file_versions
                """
            ).fetchone()
            if stats:
                total_files = int(stats["fcnt"])
                total_versions = int(stats["vcnt"])
                gap_count = int(stats["gcnt"])

            rows = conn.execute(
                "SELECT version_id, file_path, sha256, backend, snapshot_id, staged_rel_path FROM file_versions"
            ).fetchall()
            for r in rows:
                item = dict(r)
                if item["backend"] == "restic":
                    restic_versions.append(item)
                elif item["backend"] == "local_cas":
                    cas_versions.append(item)

    issues: list[str] = []
    restic_check: dict[str, Any] = {"checked": False, "ok": True, "snapshot_count": len(restic_versions)}
    if restic_versions or (repo_root / "restic_repo" / "config").is_file():
        if not backend_info["restic_available"] or not backend_info["restic_bin"]:
            restic_check["checked"] = False
            restic_check["ok"] = False
            issues.append("仓库存在 Restic 快照，但当前环境未检测到 restic 可执行文件")
        else:
            proc = _run_restic(
                str(backend_info["restic_bin"]),
                repo_root,
                ["--no-cache", "check", "--read-data"],
                cwd=repo_root,
                low_impact=True,
            )
            restic_check["checked"] = True
            restic_check["ok"] = proc.returncode == 0
            restic_check["detail"] = (proc.stdout or proc.stderr or "").strip()[-500:]
            if proc.returncode != 0:
                issues.append(f"Restic 仓库完整性校验失败：{restic_check['detail']}")

    cas_corrupted: list[str] = []
    cas_checked = 0
    for item in cas_versions:
        cas_checked += 1
        sha_hex = str(item["sha256"])
        obj_path = repo_root / "local_cas" / "objects" / sha_hex[:2] / sha_hex
        if not obj_path.is_file():
            cas_corrupted.append(str(item["version_id"]))
            issues.append(f"local_cas 对象缺失：{item['version_id']} ({sha_hex})")
            continue
        actual_sha, _ = _sha256_file(obj_path)
        if actual_sha != sha_hex:
            cas_corrupted.append(str(item["version_id"]))
            issues.append(f"local_cas 对象哈希不匹配：{item['version_id']} (期望 {sha_hex}，实际 {actual_sha})")

    local_cas_check = {
        "checked": cas_checked > 0,
        "ok": len(cas_corrupted) == 0,
        "checked_versions": cas_checked,
        "corrupted_versions": cas_corrupted,
    }

    overall_ok = len(issues) == 0
    return {
        "ok": overall_ok,
        "backend": backend_info["backend"],
        "restic_available": backend_info["restic_available"],
        "restic_bin": backend_info["restic_bin"],
        "restic_version": backend_info["restic_version"],
        "repo_dir": str(repo_root),
        "total_files": total_files,
        "total_versions": total_versions,
        "gap_count": gap_count,
        "restic_check": restic_check,
        "local_cas_check": local_cas_check,
        "issues": issues,
    }
