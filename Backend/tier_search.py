"""M5-B 冷热分层检索融合、冷数据标识与空间统计引擎（纯 Python 标准库）。

核心设计原则：
1. 与 M5-C 的 `cloud_archives` 表完全解耦兼容：动态探测 `file_versions` 与 `cloud_archives` 列，
   若 `cloud_archives` 表尚不存在，优雅返回全部为 `hot_local` 的零报错结果。
2. 冷热分层统计 `get_storage_tier_summary(db_path)`：
   统计热数据（`hot_local`）、双份已同步（`synced_both`）、纯云端冷数据（`cold_cloud`）
   的文件数、版本数、本地占用字节数与已释放空间字节数。
3. 冷热感知检索 `search_tiered_versions(db_path, query, tier=None, project=None)`：
   - 即使文件本地热副本已释放（`storage_tier == "cold_cloud"`），本地 SQLite 索引依然能秒搜命中，
     明确返回 `storage_tier`、`cloud_snapshot_id`、`remote_provider`、`needs_cloud_retrieve=True`
     与明确取回提示（绝不因本地热副本释放而丢失可搜索性，也绝不编造正文）；
   - 严格保留 P1-5 版本号防错引锁（搜「第 N 版」绝不错引其他版本）；
   - 本地热副本（`hot_local` / `synced_both`）仍坚持 SHA-256 实证校验，篡改严格拒答。
"""

from __future__ import annotations

from contextlib import closing
from datetime import tzinfo
import hashlib
import os
from pathlib import Path
import sqlite3
from bundled_tools import sqlite_connect as _sqlite_connect
import tempfile
from typing import Any, Iterable

from project_timeline import (
    build_timeline_entry,
    canonical_project_key,
    extract_project_info,
    project_keys_match,
    sort_timeline_entries,
)
import smart_search
import version_diff

try:
    import version_store
except ImportError:
    version_store = None  # type: ignore[assignment]

VALID_TIERS: tuple[str, str, str] = ("hot_local", "synced_both", "cold_cloud")

_TIER_ALIASES: dict[str, str] = {
    "hot_local": "hot_local",
    "hot": "hot_local",
    "local": "hot_local",
    "local_only": "hot_local",
    "synced_both": "synced_both",
    "synced": "synced_both",
    "both": "synced_both",
    "warm": "synced_both",
    "dual": "synced_both",
    "hot_and_cloud": "synced_both",
    "cold_cloud": "cold_cloud",
    "cold": "cold_cloud",
    "cloud": "cold_cloud",
    "cloud_only": "cold_cloud",
    "released": "cold_cloud",
    "evicted": "cold_cloud",
    "purged": "cold_cloud",
    "archived_only": "cold_cloud",
}

_COLD_STATUSES: frozenset[str] = frozenset(
    {
        "cold_cloud",
        "cold",
        "cloud_only",
        "released",
        "local_released",
        "evicted",
        "purged",
        "archived_only",
    }
)

_SYNCED_STATUSES: frozenset[str] = frozenset(
    {
        "synced_both",
        "synced",
        "archived",
        "uploaded",
        "completed",
        "complete",
        "ok",
        "verified",
        "both",
    }
)

_PENDING_OR_FAILED_STATUSES: frozenset[str] = frozenset(
    {
        "pending",
        "queued",
        "uploading",
        "failed",
        "error",
        "cancelled",
        "canceled",
        "local_only",
        "hot_local",
    }
)

_TIER_LABELS_ZH: dict[str, str] = {
    "hot_local": "本地热数据",
    "synced_both": "本地+云端双份已同步",
    "cold_cloud": "纯云端冷数据",
}


def normalize_tier(raw: Any) -> str | None:
    """将分层名称规范化为 hot_local / synced_both / cold_cloud 之一。"""
    if not isinstance(raw, str):
        return None
    cleaned = raw.strip().lower().replace("-", "_").replace(" ", "_")
    if not cleaned:
        return None
    return _TIER_ALIASES.get(cleaned)


def _parse_tier_filter(tier: str | Iterable[str] | None) -> tuple[set[str] | None, bool, str | None]:
    """解析 tier 过滤参数，返回 (allowed_set_or_None, is_valid, display_label)。"""
    if tier is None:
        return None, True, None
    if isinstance(tier, str):
        cleaned = tier.strip()
        if not cleaned or cleaned.lower() in ("all", "any", "*", "全部"):
            return None, True, None
        parts = [p.strip() for p in cleaned.split(",") if p.strip()]
    elif isinstance(tier, (list, tuple, set, frozenset)):
        parts = [str(p).strip() for p in tier if str(p).strip()]
        if not parts:
            return None, True, None
    else:
        return set(), False, str(tier)

    allowed: set[str] = set()
    for part in parts:
        if part.lower() in ("all", "any", "*", "全部"):
            return None, True, None
        norm = normalize_tier(part)
        if norm is None:
            return set(), False, part
        allowed.add(norm)
    ordered = [t for t in VALID_TIERS if t in allowed]
    return allowed, True, ",".join(ordered)


def _as_bool(val: Any) -> bool | None:
    if val is None:
        return None
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return bool(val)
    if isinstance(val, str):
        s = val.strip().lower()
        if s in ("1", "true", "yes", "y", "on"):
            return True
        if s in ("0", "false", "no", "n", "off", ""):
            return False
    return None


def _as_nonneg_int(val: Any) -> int | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        n = int(val)
        return n if n >= 0 else None
    except (TypeError, ValueError):
        return None


def _first_nonempty_str(rec: dict[str, Any] | None, keys: tuple[str, ...]) -> str | None:
    if not isinstance(rec, dict):
        return None
    for key in keys:
        val = rec.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return None


def _table_exists(conn: sqlite3.Connection, table_name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=? LIMIT 1",
        (table_name,),
    ).fetchone()
    return row is not None


def _extract_version_id(rec: dict[str, Any]) -> str:
    raw = rec.get("version_id") or rec.get("id")
    if raw is not None and str(raw).strip():
        return str(raw).strip()
    vnum = rec.get("version_num") or rec.get("version_no") or rec.get("version") or "0"
    fpath = _extract_file_path(rec)
    return f"{Path(fpath).name if fpath else 'file'}_v{vnum}"


def _extract_file_path(rec: dict[str, Any]) -> str:
    return (
        _first_nonempty_str(rec, ("file_path", "original_path", "source_file", "path"))
        or _first_nonempty_str(rec, ("file_name", "filename"))
        or ""
    )


def _extract_file_name(rec: dict[str, Any]) -> str:
    explicit = _first_nonempty_str(rec, ("file_name", "filename"))
    if explicit:
        return explicit
    fpath = _extract_file_path(rec)
    return Path(fpath).name if fpath else _extract_version_id(rec)


def _extract_version_num(rec: dict[str, Any]) -> int | None:
    for key in ("version_num", "version_no", "version_number", "version"):
        val = rec.get(key)
        if val is None:
            continue
        s = str(val).strip().lstrip("vV")
        if s.isdigit():
            return int(s)
    return None


def _archive_sort_key(rec: dict[str, Any], row_index: int) -> tuple[str, int]:
    ts = (
        _first_nonempty_str(
            rec,
            ("released_at", "local_released_at", "updated_at", "archived_at", "synced_at", "uploaded_at", "created_at"),
        )
        or ""
    )
    return (ts, row_index)


def canonicalize_path(path_str: str | None) -> str:
    """统一规范化路径别名（展开 ~、解析存在祖先的 realpath，处理 macOS /var 与 /private/var 等价路径）。"""
    raw = str(path_str or "").strip()
    if not raw:
        return ""
    expanded = os.path.expanduser(raw)
    p = Path(expanded)
    try:
        if p.exists():
            return os.path.normpath(os.path.realpath(expanded))
    except OSError:
        pass
    # 文件已释放或不存在时，向上找到最深存在祖先做 realpath，再拼回尾部组件
    tail: list[str] = []
    cur = p
    while True:
        try:
            if cur.exists():
                base = os.path.realpath(str(cur))
                return os.path.normpath(os.path.join(base, *reversed(tail))) if tail else os.path.normpath(base)
        except OSError:
            pass
        parent = cur.parent
        if parent == cur:
            break
        tail.append(cur.name)
        cur = parent
    return os.path.normpath(expanded)


def _format_size_display(size_bytes: int | None) -> str:
    if size_bytes is None:
        return "未知"
    return f"{size_bytes} B"


def match_version_scope(
    file_path: str | None,
    *,
    project: str | None = None,
    allowed_projects: Iterable[str] | None = None,
    allowed_dirs: Iterable[str] | None = None,
) -> tuple[bool, str]:
    """统一项目识别与真实路径白名单判定（返回 (matched, reason)）。

    - allowed_projects 与 allowed_dirs 均为 None：未启用范围限制 -> (True, 'unrestricted')
    - 显式传入空白名单（allowed_projects=[] 且 allowed_dirs=[]）：严格拒绝 -> (False, 'empty_whitelist')
    - 仅项目、仅目录、两者并用均按规范化项目键与真实路径前缀边界严格匹配。
    """
    if allowed_projects is None and allowed_dirs is None:
        return True, "unrestricted"

    proj_list = [str(p).strip() for p in (allowed_projects or []) if str(p).strip()]
    dir_list = [canonicalize_path(str(d)) for d in (allowed_dirs or []) if str(d).strip()]
    if not proj_list and not dir_list:
        return False, "empty_whitelist"

    canon_fp = canonicalize_path(file_path)
    eff_project = (project or "").strip()
    if not eff_project and file_path:
        pinfo = extract_project_info({"file_path": canon_fp or file_path, "source_file": canon_fp or file_path})
        eff_project = (pinfo.project or "").strip()

    proj_matched = False
    if proj_list and eff_project:
        eff_key = canonical_project_key(eff_project)
        for allowed_p in proj_list:
            allowed_key = canonical_project_key(allowed_p)
            if eff_key and allowed_key and project_keys_match(eff_key, allowed_key):
                proj_matched = True
                break
            if eff_project.lower() == allowed_p.lower():
                proj_matched = True
                break

    dir_matched = False
    if dir_list and canon_fp:
        for allowed_d in dir_list:
            if not allowed_d:
                continue
            if canon_fp == allowed_d or canon_fp.startswith(allowed_d.rstrip(os.sep) + os.sep):
                dir_matched = True
                break

    if proj_matched and dir_matched:
        return True, "project_and_dir_match"
    if proj_matched:
        return True, "project_match"
    if dir_matched:
        return True, "dir_match"
    return False, "not_in_scope"


def _load_tiered_version_entries(
    db_path: str | os.PathLike[str],
) -> tuple[list[dict[str, Any]], bool, bool]:
    """加载 file_versions 并按 version_id 严格关联可选 cloud_archives 表（禁止仅凭共享快照归因）。"""
    db_file = Path(os.path.expanduser(os.fspath(db_path)))
    if not db_file.is_file() or db_file.stat().st_size == 0:
        return [], False, False

    try:
        with closing(_sqlite_connect(db_file)) as conn:
            fv_exists = _table_exists(conn, "file_versions")
            ca_exists = _table_exists(conn, "cloud_archives")
            if not fv_exists:
                return [], False, ca_exists

            conn.row_factory = sqlite3.Row
            fv_rows = [dict(r) for r in conn.execute("SELECT * FROM file_versions").fetchall()]

            ca_by_vid: dict[str, list[tuple[tuple[str, int], dict[str, Any]]]] = {}
            ca_by_path_sha: dict[tuple[str, str], list[tuple[tuple[str, int], dict[str, Any]]]] = {}

            if ca_exists:
                ca_rows = [dict(r) for r in conn.execute("SELECT * FROM cloud_archives").fetchall()]
                for idx, ca in enumerate(ca_rows):
                    sk = _archive_sort_key(ca, idx)
                    vid = _first_nonempty_str(ca, ("version_id", "file_version_id"))
                    if vid:
                        ca_by_vid.setdefault(vid, []).append((sk, ca))
                    else:
                        # 仅对无 version_id 的极旧记录才按规范化 (path, sha256) 匹配，绝不按共享 local_snapshot_id 匹配
                        fpath = _first_nonempty_str(ca, ("file_path", "original_path", "path"))
                        sha = _first_nonempty_str(ca, ("sha256", "content_sha256"))
                        if fpath and sha:
                            k = (canonicalize_path(fpath), sha.lower())
                            ca_by_path_sha.setdefault(k, []).append((sk, ca))
    except sqlite3.OperationalError:
        return [], False, False

    entries: list[dict[str, Any]] = []
    for fv in fv_rows:
        vid = _extract_version_id(fv)
        fpath = _extract_file_path(fv)
        canon_path = canonicalize_path(fpath)
        sha = (_first_nonempty_str(fv, ("sha256", "content_sha256", "raw_sha256")) or "").lower()

        matched_pairs: list[tuple[tuple[str, int], dict[str, Any]]] = []
        if vid in ca_by_vid:
            matched_pairs = sorted(ca_by_vid[vid], key=lambda item: item[0])
        elif canon_path and sha and (canon_path, sha) in ca_by_path_sha:
            matched_pairs = sorted(ca_by_path_sha[(canon_path, sha)], key=lambda item: item[0])

        ca_list = [pair[1] for pair in matched_pairs]
        primary_ca = ca_list[-1] if ca_list else None
        meta = _resolve_version_tier_meta(fv, ca_list, canonical_path=canon_path)
        entries.append(
            {
                "fv": fv,
                "ca": primary_ca,
                "ca_list": ca_list,
                "meta": meta,
            }
        )

    return entries, fv_exists, ca_exists


def _resolve_version_tier_meta(
    fv: dict[str, Any],
    ca_or_list: dict[str, Any] | list[dict[str, Any]] | None,
    *,
    canonical_path: str | None = None,
) -> dict[str, Any]:
    """根据 file_versions 与可选多云 cloud_archives 记录推导冷热分层、多云校验与空间统计元数据。"""
    if isinstance(ca_or_list, list):
        ca_list = [c for c in ca_or_list if isinstance(c, dict)]
    elif isinstance(ca_or_list, dict):
        ca_list = [ca_or_list]
    else:
        ca_list = []
    ca = ca_list[-1] if ca_list else None

    version_id = _extract_version_id(fv)
    file_path = _extract_file_path(fv)
    canon_path = canonical_path if canonical_path is not None else canonicalize_path(file_path)
    file_name = _extract_file_name(fv)
    version_num = _extract_version_num(fv)
    sha256 = (_first_nonempty_str(fv, ("sha256", "content_sha256", "raw_sha256")) or "").lower()

    # 未知大小保留 None，绝不伪装成 0 B；合法 0 B 仍保留 0
    size_bytes = _as_nonneg_int(fv.get("size_bytes"))
    if size_bytes is None:
        size_bytes = _as_nonneg_int(fv.get("file_size"))
    if size_bytes is None:
        size_bytes = _as_nonneg_int(fv.get("size"))
    if size_bytes is None:
        for rec in reversed(ca_list):
            cand_sz = _as_nonneg_int(rec.get("size_bytes"))
            if cand_sz is None:
                cand_sz = _as_nonneg_int(rec.get("file_size"))
            if cand_sz is None:
                cand_sz = _as_nonneg_int(rec.get("freed_bytes"))
            if cand_sz is None:
                cand_sz = _as_nonneg_int(rec.get("released_bytes"))
            if cand_sz is not None:
                size_bytes = cand_sz
                break
    size_known = size_bytes is not None

    # 逐云副本聚合（保留多云列表与逐云真实校验状态，未验证绝不推定通过）
    copies_by_key: dict[tuple[str, str, str], dict[str, Any]] = {}
    copy_order: list[tuple[str, str, str]] = []
    for rec in ca_list:
        prov = _first_nonempty_str(
            rec,
            ("remote_provider", "provider", "cloud_provider", "remote_name", "backend"),
        ) or "unknown"
        snap = _first_nonempty_str(
            rec,
            (
                "cloud_snapshot_id",
                "remote_snapshot_id",
                "archive_id",
                "remote_object_key",
                "remote_path",
                "rclone_path",
                "snapshot_id",
            ),
        )
        repo = _first_nonempty_str(rec, ("remote_repo", "remote_path", "rclone_path")) or ""
        copy_tier = normalize_tier(_first_nonempty_str(rec, ("storage_tier", "tier")))
        copy_verified = bool(_as_bool(rec.get("verified")))
        copy_released = bool(_as_bool(rec.get("local_released")))
        copy_key = (prov, repo, snap or "")
        if copy_key not in copies_by_key:
            copy_order.append(copy_key)
        copies_by_key[copy_key] = {
            "remote_provider": prov,
            "cloud_snapshot_id": snap,
            "remote_repo": repo or None,
            "storage_tier": copy_tier or _first_nonempty_str(rec, ("storage_tier", "tier")),
            "verified": copy_verified,
            "verified_at": _first_nonempty_str(rec, ("verified_at",)),
            "uploaded_at": _first_nonempty_str(rec, ("uploaded_at", "archived_at", "synced_at", "created_at")),
            "released_at": _first_nonempty_str(rec, ("released_at", "local_released_at", "evicted_at", "purged_at")),
            "local_released": copy_released,
            "last_error": _first_nonempty_str(rec, ("last_error",)),
        }
    cloud_copies = [copies_by_key[k] for k in copy_order]

    remote_providers: list[str] = []
    verified_providers: list[str] = []
    for cp in cloud_copies:
        p = cp["remote_provider"]
        if p and p != "unknown" and p not in remote_providers:
            remote_providers.append(p)
        if cp["verified"] and p and p != "unknown" and p not in verified_providers:
            verified_providers.append(p)

    cloud_snapshot_id = _first_nonempty_str(
        ca,
        (
            "cloud_snapshot_id",
            "remote_snapshot_id",
            "archive_id",
            "remote_object_key",
            "remote_path",
            "rclone_path",
            "snapshot_id",
        ),
    ) or _first_nonempty_str(fv, ("cloud_snapshot_id", "remote_snapshot_id", "archive_id"))

    remote_provider = (
        remote_providers[0]
        if remote_providers
        else (
            _first_nonempty_str(ca, ("remote_provider", "provider", "cloud_provider", "remote_name", "backend"))
            or _first_nonempty_str(fv, ("remote_provider", "cloud_provider"))
        )
    )
    if remote_provider and remote_provider not in remote_providers:
        remote_providers.append(remote_provider)

    archived_at = _first_nonempty_str(
        ca,
        ("archived_at", "synced_at", "uploaded_at", "updated_at", "created_at"),
    ) or _first_nonempty_str(fv, ("archived_at",))

    released_at = _first_nonempty_str(
        ca,
        ("released_at", "local_released_at", "evicted_at", "purged_at"),
    ) or _first_nonempty_str(fv, ("released_at", "local_released_at"))

    # 多云情况下：只要任一云记录仍标 synced_both 或 local_released=0，则本地仍存在，不误判 cold_cloud
    explicit_tiers = [
        t
        for t in (
            normalize_tier(_first_nonempty_str(rec, ("storage_tier", "tier")))
            for rec in ca_list
        )
        if t is not None
    ]
    fv_explicit_tier = normalize_tier(_first_nonempty_str(fv, ("storage_tier", "tier")))
    if "synced_both" in explicit_tiers:
        explicit_tier: str | None = "synced_both"
    elif explicit_tiers:
        explicit_tier = explicit_tiers[-1]
    else:
        explicit_tier = fv_explicit_tier

    raw_status = (
        _first_nonempty_str(ca, ("status", "archive_status", "sync_status"))
        or _first_nonempty_str(fv, ("archive_status", "sync_status"))
        or ""
    ).lower()

    released_flags: list[bool] = []
    for rec in (*ca_list, fv):
        if not isinstance(rec, dict):
            continue
        found_flag: bool | None = None
        for k in (
            "local_released",
            "local_evicted",
            "local_purged",
            "local_cleaned",
            "local_deleted",
            "is_local_released",
        ):
            b = _as_bool(rec.get(k))
            if b is not None:
                found_flag = b
                break
        if found_flag is None:
            for k in ("local_exists", "has_local_copy"):
                b = _as_bool(rec.get(k))
                if b is not None:
                    found_flag = not b
                    break
        if found_flag is not None:
            released_flags.append(found_flag)

    if released_flags:
        is_local_released = all(released_flags) if ca_list else released_flags[0]
    else:
        is_local_released = bool(released_at) or (raw_status in _COLD_STATUSES)

    if explicit_tier is not None:
        storage_tier = explicit_tier
    elif is_local_released and (ca is not None or cloud_snapshot_id is not None or raw_status in _COLD_STATUSES):
        storage_tier = "cold_cloud"
    elif ca is not None and (
        raw_status in _SYNCED_STATUSES
        or (raw_status not in _PENDING_OR_FAILED_STATUSES and cloud_snapshot_id is not None)
    ):
        storage_tier = "synced_both"
    elif cloud_snapshot_id is not None and raw_status not in _PENDING_OR_FAILED_STATUSES:
        storage_tier = "synced_both"
    else:
        storage_tier = "hot_local"

    if storage_tier == "cold_cloud":
        freed_override = None
        for rec in reversed(ca_list):
            freed_override = _as_nonneg_int(rec.get("freed_bytes"))
            if freed_override is None:
                freed_override = _as_nonneg_int(rec.get("released_bytes"))
            if freed_override is not None:
                break
        freed_bytes: int | None = freed_override if freed_override is not None else size_bytes
        local_used_bytes: int | None = 0
        needs_cloud_retrieve = True
    else:
        freed_bytes = 0
        local_used_bytes = size_bytes
        needs_cloud_retrieve = False

    # 修订计划：单云当场校验通过即可释放且提醒冗余不足
    is_archived = storage_tier in ("synced_both", "cold_cloud") or bool(cloud_copies)
    low_redundancy = bool(is_archived and len(remote_providers) == 1)
    redundancy_warning = (
        "当前仅单云副本，冗余不足，建议补充第二家独立网盘备份。"
        if low_redundancy
        else None
    )

    return {
        "version_id": version_id,
        "file_path": file_path,
        "canonical_path": canon_path,
        "file_name": file_name,
        "version_num": version_num,
        "sha256": sha256,
        "size_bytes": size_bytes,
        "size_known": size_known,
        "size_display": _format_size_display(size_bytes),
        "total_bytes": size_bytes,
        "local_used_bytes": local_used_bytes,
        "freed_bytes": freed_bytes,
        "storage_tier": storage_tier,
        "cloud_snapshot_id": cloud_snapshot_id,
        "remote_provider": remote_provider,
        "remote_providers": remote_providers,
        "cloud_copies": cloud_copies,
        "cloud_copy_count": len(cloud_copies),
        "verified": len(verified_providers) > 0,
        "verified_providers": verified_providers,
        "low_redundancy": low_redundancy,
        "redundancy_warning": redundancy_warning,
        "archived_at": archived_at,
        "released_at": released_at,
        "needs_cloud_retrieve": needs_cloud_retrieve,
        "captured_at": _first_nonempty_str(fv, ("captured_at", "timestamp", "created_at")),
        "project": _first_nonempty_str(fv, ("project",)),
    }


def _aggregate_entries_summary(entries: list[dict[str, Any]]) -> dict[str, Any]:
    """按统一规范化路径与多云副本汇总冷热分层统计（支持 >4GB 整数与未知大小计数）。"""
    tier_files: dict[str, set[str]] = {t: set() for t in VALID_TIERS}
    tiers: dict[str, dict[str, int]] = {
        t: {
            "file_count": 0,
            "version_count": 0,
            "local_used_bytes": 0,
            "freed_bytes": 0,
            "total_bytes": 0,
            "unknown_size_count": 0,
        }
        for t in VALID_TIERS
    }
    all_files: set[str] = set()
    archived_files: set[str] = set()
    providers: dict[str, dict[str, int]] = {}

    total_local_used = 0
    total_freed = 0
    total_bytes = 0
    unknown_size_count = 0

    for entry in entries:
        meta = entry["meta"]
        t = meta["storage_tier"]
        file_key = meta.get("canonical_path") or meta["file_path"] or meta["file_name"] or meta["version_id"]
        all_files.add(file_key)
        tier_files[t].add(file_key)
        if t in ("synced_both", "cold_cloud"):
            archived_files.add(file_key)

        sz_opt = meta["size_bytes"]
        loc_opt = meta["local_used_bytes"]
        freed_opt = meta["freed_bytes"]

        tiers[t]["version_count"] += 1
        if sz_opt is None:
            unknown_size_count += 1
            tiers[t]["unknown_size_count"] += 1
        else:
            sz = int(sz_opt)
            tiers[t]["total_bytes"] += sz
            total_bytes += sz
        if loc_opt is not None:
            loc = int(loc_opt)
            tiers[t]["local_used_bytes"] += loc
            total_local_used += loc
        if freed_opt is not None:
            freed = int(freed_opt)
            tiers[t]["freed_bytes"] += freed
            total_freed += freed

        # 多云逐提供方统计
        seen_provs: set[str] = set()
        for cp in meta.get("cloud_copies") or []:
            prov = cp.get("remote_provider")
            if not prov or prov == "unknown" or prov in seen_provs:
                continue
            seen_provs.add(prov)
            pstat = providers.setdefault(
                prov,
                {
                    "version_count": 0,
                    "synced_version_count": 0,
                    "cold_version_count": 0,
                    "verified_version_count": 0,
                    "total_bytes": 0,
                    "freed_bytes": 0,
                },
            )
            pstat["version_count"] += 1
            if t == "cold_cloud":
                pstat["cold_version_count"] += 1
            else:
                pstat["synced_version_count"] += 1
            if cp.get("verified"):
                pstat["verified_version_count"] += 1
            if sz_opt is not None:
                pstat["total_bytes"] += int(sz_opt)
            if freed_opt is not None:
                pstat["freed_bytes"] += int(freed_opt)

        if not seen_provs:
            prov = meta.get("remote_provider")
            if prov and t in ("synced_both", "cold_cloud"):
                pstat = providers.setdefault(
                    prov,
                    {
                        "version_count": 0,
                        "synced_version_count": 0,
                        "cold_version_count": 0,
                        "verified_version_count": 0,
                        "total_bytes": 0,
                        "freed_bytes": 0,
                    },
                )
                pstat["version_count"] += 1
                if t == "synced_both":
                    pstat["synced_version_count"] += 1
                else:
                    pstat["cold_version_count"] += 1
                if meta.get("verified"):
                    pstat["verified_version_count"] += 1
                if sz_opt is not None:
                    pstat["total_bytes"] += int(sz_opt)
                if freed_opt is not None:
                    pstat["freed_bytes"] += int(freed_opt)

    for t in VALID_TIERS:
        tiers[t]["file_count"] = len(tier_files[t])

    return {
        "total_files": len(all_files),
        "archived_files": len(archived_files),
        "total_versions": len(entries),
        "local_used_bytes": total_local_used,
        "freed_bytes": total_freed,
        "total_bytes": total_bytes,
        "unknown_size_count": unknown_size_count,
        "tiers": tiers,
        "providers": providers,
    }


def get_storage_tier_summary(
    db_path: str | os.PathLike[str],
    *,
    allowed_projects: Iterable[str] | None = None,
    allowed_dirs: Iterable[str] | None = None,
    scope: str | None = None,
) -> dict[str, Any]:
    """统计热数据（hot_local）、双份已同步（synced_both）、纯云端冷数据（cold_cloud）的
    文件数、版本数、本地占用字节数与已释放空间字节数。

    - 按 version_id 严格关联 cloud_archives（禁止仅凭共享快照判断归档）；
    - 等价路径别名归一化后统计文件数；
    - 当显式传入白名单（allowed_projects / allowed_dirs）或 scope='current' 时，
      将当前范围与全部历史明确分开，空白名单严格返回 0 项。
    """
    entries, fv_exists, ca_exists = _load_tiered_version_entries(db_path)
    all_summary = _aggregate_entries_summary(entries)

    use_scope_filter = (
        allowed_projects is not None
        or allowed_dirs is not None
        or (isinstance(scope, str) and scope.strip().lower() == "current")
    )
    if use_scope_filter:
        scoped_entries: list[dict[str, Any]] = []
        for entry in entries:
            meta = entry["meta"]
            ok, _ = match_version_scope(
                meta["file_path"],
                project=meta.get("project"),
                allowed_projects=allowed_projects if allowed_projects is not None else [],
                allowed_dirs=allowed_dirs if allowed_dirs is not None else [],
            )
            if ok:
                scoped_entries.append(entry)
        scope_summary = _aggregate_entries_summary(scoped_entries)
        active = scope_summary
        active_scope_label = "current"
    else:
        scope_summary = all_summary
        active = all_summary
        active_scope_label = "all_history"

    return {
        "ok": True,
        "scope": active_scope_label,
        "file_versions_table_exists": fv_exists,
        "cloud_archives_table_exists": ca_exists,
        **active,
        "current_scope": scope_summary,
        "all_history": all_summary,
    }


def _build_enriched_search_row(entry: dict[str, Any]) -> dict[str, Any]:
    """将 file_versions 记录转为 smart_search 可检索行，兼容 M4-C note 字段并保留 P1-5 版本锁字段。"""
    fv = dict(entry["fv"])
    if not fv.get("summary") and isinstance(fv.get("note"), str) and fv["note"].strip():
        fv["summary"] = fv["note"].strip()
    row = version_diff.build_file_version_search_row(fv)
    row["storage_tier"] = entry["meta"]["storage_tier"]
    return row


def _verify_hot_version_bytes(
    db_path: str | os.PathLike[str],
    fv: dict[str, Any],
) -> tuple[bool, str | None]:
    """对本地热/双份版本执行 SHA-256 实证校验并返回真实预览（绝不编造）。"""
    expected_sha = (_first_nonempty_str(fv, ("sha256", "content_sha256", "raw_sha256")) or "").lower()
    if not expected_sha:
        return False, None

    file_path = _extract_file_path(fv)
    filename = _extract_file_name(fv)
    raw_bytes: bytes | None = None

    # 1. 优先通过 M4-C version_store 从 Restic / local_cas 真实仓库提取历史快照
    storage_backend = str(fv.get("backend") or "").strip().lower()
    if version_store is not None and storage_backend in ("restic", "local_cas") and fv.get("snapshot_id"):
        try:
            cfg = version_store.load_watch_config(db_path)
            repo_root = version_store.resolve_repo_root(db_path, cfg)
            with tempfile.TemporaryDirectory(prefix="pdm_tier_read_") as tmp_str:
                extracted = version_store._extract_version_to_temp(
                    fv,
                    repo_root=repo_root,
                    tmp_dir=Path(tmp_str),
                )
                raw_bytes = extracted.read_bytes()
        except Exception:
            raw_bytes = None

    # 2. 兼容显式快照路径（snapshot_path / blob_path / backup_path）
    if raw_bytes is None:
        for path_key in ("snapshot_path", "blob_path", "backup_path"):
            sp = fv.get(path_key)
            if isinstance(sp, str) and sp.strip():
                p = Path(os.path.expanduser(sp.strip()))
                if not p.is_file():
                    return False, None
                raw_bytes = p.read_bytes()
                break

    # 3. 兼容内联内容（content_blob / content）
    if raw_bytes is None:
        for blob_key in ("content_blob", "content"):
            blob = fv.get(blob_key)
            if isinstance(blob, (bytes, bytearray)):
                raw_bytes = bytes(blob)
                break
            if isinstance(blob, str):
                raw_bytes = blob.encode("utf-8")
                break

    # 4. 兜底读取原始文件路径
    if raw_bytes is None and file_path:
        p = Path(os.path.expanduser(file_path))
        if p.is_file():
            raw_bytes = p.read_bytes()

    if raw_bytes is None:
        return False, None

    actual_sha = hashlib.sha256(raw_bytes).hexdigest().lower()
    if actual_sha != expected_sha:
        return False, None

    preview_info = version_diff.preview_file_version(raw_bytes, filename, max_chars=2000)
    ver_num = _extract_version_num(fv)
    ver_prefix = f"[{filename} 第{ver_num}版] " if ver_num is not None else f"[{filename}] "
    quote_body = preview_info.get("preview") or str(fv.get("summary") or "")
    return True, f"{ver_prefix}{quote_body}"


def _build_cold_hint(meta: dict[str, Any]) -> str:
    provider = meta.get("remote_provider") or "未指定云端提供方"
    snap = meta.get("cloud_snapshot_id") or "未知云端快照"
    return (
        f"该版本本地热副本已释放，当前为纯云端冷数据（云端提供方：{provider}，云端快照：{snap}）。"
        f"本地索引已秒搜命中元数据，但未编造正文；请先按需从云端取回并完成 SHA-256 校验后再查看原文。"
    )


def _build_tiered_ask_question(items: list[dict[str, Any]]) -> str:
    """构造安全的冷热版本消歧提示（仅含文件名、版本号、冷热状态与云端标识，绝不泄露正文）。"""
    options: list[str] = []
    for idx, item in enumerate(items, start=1):
        tier_label = _TIER_LABELS_ZH.get(item["storage_tier"], item["storage_tier"])
        vnum = item.get("version_num")
        ver_desc = f"第{vnum}版" if vnum is not None else item["version_id"]
        extra = ""
        if item["storage_tier"] == "cold_cloud":
            prov = item.get("remote_provider") or "云端"
            extra = f" · 需云端取回({prov})"
        options.append(f"{idx}. {item['file_name']} {ver_desc} (id={item['id']}) [{tier_label}{extra}]")
    return f"找到 {len(items)} 个匹配的文件版本，请指定版本号或条目编号：{'；'.join(options)}"


def _empty_search_result(
    query: str,
    tier_label: str | None,
    project: str | None,
    ca_exists: bool,
    *,
    hint: str | None = None,
) -> dict[str, Any]:
    return {
        "ok": True,
        "status": "UNKNOWN",
        "query": query,
        "tier_filter": tier_label,
        "project_filter": project,
        "ids": [],
        "total": 0,
        "items": [],
        "storage_tier": None,
        "cloud_snapshot_id": None,
        "remote_provider": None,
        "needs_cloud_retrieve": False,
        "hint": hint,
        "evidence_valid": False,
        "quote": None,
        "question": None,
        "project": None,
        "timestamp": None,
        "timeline": [],
        "cloud_archives_table_exists": ca_exists,
    }


def search_tiered_versions(
    db_path: str | os.PathLike[str],
    query: str,
    tier: str | Iterable[str] | None = None,
    project: str | None = None,
    *,
    allowed_projects: Iterable[str] | None = None,
    allowed_dirs: Iterable[str] | None = None,
    scope: str | None = None,
    order: str = "desc",
    target_tz: tzinfo | None = None,
) -> dict[str, Any]:
    """冷热感知版本检索：
    - 即使文件本地热副本已释放（storage_tier == "cold_cloud"），本地 SQLite 索引依然能秒搜命中，
      明确返回 storage_tier、cloud_snapshot_id、remote_provider、remote_providers、cloud_copies、
      verified、needs_cloud_retrieve=True 与明确提示，绝不编造正文；
    - 保留真实大小（未知大小返回 None，不伪装成 0 B）、多云信息与逐云校验状态；
    - 严格保留 P1-5 版本号防错引锁（搜「第 N 版」绝不错引其他版本）；
    - 支持 allowed_projects / allowed_dirs 范围过滤（空白名单返回 0 条）；
    - 若 cloud_archives 表尚不存在，优雅按全部 hot_local 处理并零报错返回。
    """
    q_clean = str(query or "").strip()
    proj_clean = (
        project.strip()
        if isinstance(project, str) and project.strip() not in ("", "all", "全部项目")
        else None
    )
    allowed_tiers, tier_valid, tier_label = _parse_tier_filter(tier)
    entries, fv_exists, ca_exists = _load_tiered_version_entries(db_path)

    if not tier_valid:
        return _empty_search_result(
            q_clean,
            tier_label,
            proj_clean,
            ca_exists,
            hint=f"不支持的存储分层筛选值：{tier_label}（仅支持 hot_local / synced_both / cold_cloud）。",
        )

    if not fv_exists or not entries:
        return _empty_search_result(q_clean, tier_label, proj_clean, ca_exists)

    use_scope_filter = (
        allowed_projects is not None
        or allowed_dirs is not None
        or (isinstance(scope, str) and scope.strip().lower() == "current")
    )

    # 1. 构造检索行并按 tier 与白名单范围预过滤
    entry_by_uid: dict[str, dict[str, Any]] = {}
    search_rows: list[dict[str, Any]] = []
    for entry in entries:
        meta = entry["meta"]
        t = meta["storage_tier"]
        if allowed_tiers is not None and t not in allowed_tiers:
            continue
        scope_reason = "unrestricted"
        if use_scope_filter:
            in_scope, scope_reason = match_version_scope(
                meta["file_path"],
                project=meta.get("project"),
                allowed_projects=allowed_projects if allowed_projects is not None else [],
                allowed_dirs=allowed_dirs if allowed_dirs is not None else [],
            )
            if not in_scope:
                continue
        srow = _build_enriched_search_row(entry)
        uid = str(srow["id"])
        entry_by_uid[uid] = {**entry, "search_row": srow, "scope_match_reason": scope_reason}
        search_rows.append(srow)

    if not search_rows:
        return _empty_search_result(q_clean, tier_label, proj_clean, ca_exists)

    # 2. 执行检索（有 query 时走 smart_search.resolve，严格继承 P1-5 版本号防错引锁）
    matched_ids: list[str] = []
    timeline: list[dict[str, Any]] = []
    resolved_project: str | None = None
    resolved_timestamp: str | None = None

    if q_clean:
        resolved = smart_search.resolve(
            q_clean,
            search_rows,
            project=proj_clean,
            order=order or "desc",
            target_tz=target_tz,
        )
        if resolved.get("status") == "UNKNOWN" or not resolved.get("ids"):
            return _empty_search_result(q_clean, tier_label, proj_clean, ca_exists)
        matched_ids = [uid for uid in resolved["ids"] if uid in entry_by_uid]
        timeline = list(resolved.get("timeline") or [])
        resolved_project = resolved.get("project")
        resolved_timestamp = resolved.get("timestamp")
    else:
        # 空 query：仅当显式传了 tier 或 project 时按条件列出匹配版本
        if allowed_tiers is None and proj_clean is None:
            return _empty_search_result(q_clean, tier_label, proj_clean, ca_exists)
        target_proj_key = canonical_project_key(proj_clean) if proj_clean else None
        filtered_rows: list[dict[str, Any]] = []
        for srow in search_rows:
            if target_proj_key is not None:
                pinfo = extract_project_info(srow)
                if not project_keys_match(pinfo.project_key, target_proj_key):
                    continue
            filtered_rows.append(srow)
        if not filtered_rows:
            return _empty_search_result(q_clean, tier_label, proj_clean, ca_exists)
        tl_entries = sort_timeline_entries(
            [build_timeline_entry(r, target_tz=target_tz) for r in filtered_rows],
            order=order or "desc",
        )
        matched_ids = [str(item["id"]) for item in tl_entries]
        timeline = tl_entries
        resolved_project = tl_entries[0].get("project") if len({i.get("project") for i in tl_entries}) == 1 else None
        resolved_timestamp = tl_entries[0].get("timestamp") if len(tl_entries) == 1 else None

    if not matched_ids:
        return _empty_search_result(q_clean, tier_label, proj_clean, ca_exists)

    timeline_by_uid = {str(item.get("id")): item for item in timeline if isinstance(item, dict)}

    # 3. 逐条拼装冷热感知结果项（完整保留真实大小、多云副本、逐云校验与范围匹配原因）
    items: list[dict[str, Any]] = []
    single_match = len(matched_ids) == 1

    def _base_item_fields(
        uid_val: str,
        meta_val: dict[str, Any],
        tl_val: dict[str, Any],
        scope_reason_val: str,
    ) -> dict[str, Any]:
        return {
            "id": uid_val,
            "version_id": meta_val["version_id"],
            "file_path": meta_val["file_path"],
            "canonical_path": meta_val["canonical_path"],
            "file_name": meta_val["file_name"],
            "version_num": meta_val["version_num"],
            "sha256": meta_val["sha256"],
            "size_bytes": meta_val["size_bytes"],
            "size_known": meta_val["size_known"],
            "size_display": meta_val["size_display"],
            "total_bytes": meta_val["size_bytes"],
            "captured_at": meta_val["captured_at"],
            "project": tl_val.get("project") or meta_val.get("project"),
            "timestamp": tl_val.get("timestamp"),
            "storage_tier": meta_val["storage_tier"],
            "cloud_snapshot_id": meta_val["cloud_snapshot_id"],
            "remote_provider": meta_val["remote_provider"],
            "remote_providers": list(meta_val["remote_providers"]),
            "cloud_copies": list(meta_val["cloud_copies"]),
            "cloud_copy_count": meta_val["cloud_copy_count"],
            "verified": meta_val["verified"],
            "verified_providers": list(meta_val["verified_providers"]),
            "low_redundancy": meta_val["low_redundancy"],
            "redundancy_warning": meta_val["redundancy_warning"],
            "archived_at": meta_val["archived_at"],
            "released_at": meta_val["released_at"],
            "scope_match_reason": scope_reason_val,
        }

    for uid in matched_ids:
        bound = entry_by_uid[uid]
        fv = bound["fv"]
        meta = bound["meta"]
        scope_reason = bound.get("scope_match_reason", "unrestricted")
        tl_item = timeline_by_uid.get(uid) or build_timeline_entry(bound["search_row"], target_tz=target_tz)
        t = meta["storage_tier"]
        base_fields = _base_item_fields(uid, meta, tl_item, scope_reason)

        if t == "cold_cloud":
            items.append(
                {
                    **base_fields,
                    "needs_cloud_retrieve": True,
                    "hint": _build_cold_hint(meta),
                    "evidence_valid": False,
                    "quote": None,
                }
            )
            continue

        # 热数据（hot_local）或双份已同步（synced_both）
        if single_match:
            is_valid, quote_text = _verify_hot_version_bytes(db_path, fv)
            if is_valid and quote_text is not None:
                hint = (
                    "本地热副本已通过 SHA-256 校验，可直接查看原文。"
                    if t == "hot_local"
                    else f"本地热副本已通过 SHA-256 校验（云端 {', '.join(meta['remote_providers']) or '归档'} 亦有备份），可直接查看原文。"
                )
                items.append(
                    {
                        **base_fields,
                        "needs_cloud_retrieve": False,
                        "hint": hint,
                        "evidence_valid": True,
                        "quote": quote_text,
                    }
                )
            elif t == "synced_both":
                # 本地热副本损坏/缺失但云端有双份归档：绝不编造正文，提示从云端按需取回
                prov = ", ".join(meta["remote_providers"]) or meta.get("remote_provider") or "云端"
                snap = meta.get("cloud_snapshot_id") or "未知云端快照"
                items.append(
                    {
                        **base_fields,
                        "needs_cloud_retrieve": True,
                        "hint": f"本地副本缺失或 SHA-256 校验失败，已拒绝直接引用；可从云端（{prov}，快照：{snap}）按需取回并校验后查看。",
                        "evidence_valid": False,
                        "quote": None,
                    }
                )
            else:
                # 纯本地热副本缺失或被篡改：严格拒答 UNKNOWN，绝不编造正文
                return _empty_search_result(
                    q_clean,
                    tier_label,
                    proj_clean,
                    ca_exists,
                    hint="本地热副本缺失或 SHA-256 校验失败，已拒绝引用。",
                )
        else:
            # 多候选 ASK 场景：绝不泄露正文，仅返回安全元数据与冷热状态
            items.append(
                {
                    **base_fields,
                    "needs_cloud_retrieve": False,
                    "hint": f"本地热副本可用（{_TIER_LABELS_ZH.get(t, t)}），请指定版本号后校验原文。",
                    "evidence_valid": False,
                    "quote": None,
                }
            )

    known_sizes = [int(it["size_bytes"]) for it in items if it.get("size_bytes") is not None]
    total_bytes_val: int | None = sum(known_sizes) if known_sizes else None

    if len(items) == 1:
        top = items[0]
        return {
            "ok": True,
            "status": "FOUND",
            "query": q_clean,
            "tier_filter": tier_label,
            "project_filter": proj_clean,
            "ids": [top["id"]],
            "total": 1,
            "total_bytes": top["size_bytes"],
            "items": items,
            "storage_tier": top["storage_tier"],
            "cloud_snapshot_id": top["cloud_snapshot_id"],
            "remote_provider": top["remote_provider"],
            "remote_providers": top["remote_providers"],
            "verified": top["verified"],
            "verified_providers": top["verified_providers"],
            "low_redundancy": top["low_redundancy"],
            "redundancy_warning": top["redundancy_warning"],
            "needs_cloud_retrieve": top["needs_cloud_retrieve"],
            "hint": top["hint"],
            "evidence_valid": top["evidence_valid"],
            "quote": top["quote"],
            "question": None,
            "project": top["project"] or resolved_project,
            "timestamp": top["timestamp"] or resolved_timestamp,
            "timeline": timeline,
            "cloud_archives_table_exists": ca_exists,
        }

    any_cold = any(it["needs_cloud_retrieve"] for it in items)
    unique_tiers = {it["storage_tier"] for it in items}
    top_tier = next(iter(unique_tiers)) if len(unique_tiers) == 1 else "mixed"
    return {
        "ok": True,
        "status": "ASK",
        "query": q_clean,
        "tier_filter": tier_label,
        "project_filter": proj_clean,
        "ids": [it["id"] for it in items],
        "total": len(items),
        "total_bytes": total_bytes_val,
        "items": items,
        "storage_tier": top_tier,
        "cloud_snapshot_id": None,
        "remote_provider": None,
        "needs_cloud_retrieve": any_cold,
        "hint": "命中多个文件版本（含纯云端冷数据，需按需取回后查看原文）" if any_cold else "命中多个本地文件版本，请指定版本号或条目编号。",
        "evidence_valid": False,
        "quote": None,
        "question": _build_tiered_ask_question(items),
        "project": resolved_project,
        "timestamp": resolved_timestamp,
        "timeline": timeline,
        "cloud_archives_table_exists": ca_exists,
    }
