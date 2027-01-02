"""M7-3-C 电脑全行为过程记忆：行为存储层、浏览器历史增量只读同步与本机网页剪藏接收服务。

严格纯 Python 标准库实现，零第三方依赖，与现有 demo.db 幂等共存。
核心能力：
1. 幂等建表：`activity_config`、`activity_events`、`browser_sync_state`。
2. 隐私过滤与 SHA-256 短期去重：拦截密码管理器、敏感域名、疑似 API Key/Token/密码/银行卡。
3. 浏览器历史增量只读同步：自动发现 macOS Chrome / Safari / Edge 历史 SQLite，
   仅只读拷贝到临时目录（含 -wal/-shm）再查询，绝不锁浏览器，使用增量游标续采。
4. 本机 127.0.0.1:18766 轻量 HTTP 接收服务（WebClipperServer）：
   GET /health、POST /clip，CORS 仅允许 chrome-extension://，落库 kind="web_clip"。
"""

from __future__ import annotations

from contextlib import closing
from datetime import datetime, timedelta, timezone
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
from bundled_tools import sqlite_connect as _sqlite_connect
import tempfile
import threading
import time
from typing import Any
from urllib.parse import urlparse
import uuid


VALID_EVENT_KINDS: tuple[str, ...] = (
    "browser_visit",
    "web_clip",
    "clipboard",
    "window_focus",
    "quick_note",
)

SUPPORTED_BROWSERS: tuple[str, ...] = ("chrome", "safari", "edge")

DEFAULT_RECEIVER_HOST = "127.0.0.1"
DEFAULT_RECEIVER_PORT = 18766
MAX_CLIP_BODY_BYTES = 2 * 1024 * 1024  # 2 MB
DEFAULT_DEDUP_WINDOW_SEC = 1800  # 30 分钟短期去重窗口

# 纪元偏移常量
CHROME_EPOCH_OFFSET_SEC = 11644473600.0  # 1601-01-01 -> 1970-01-01
SAFARI_EPOCH_OFFSET_SEC = 978307200.0  # 2001-01-01 -> 1970-01-01

# 内置敏感应用（密码管理器 / 钥匙串 / 验证器）
SENSITIVE_SOURCE_APPS: frozenset[str] = frozenset(
    {
        "1password",
        "1password 7",
        "1password 8",
        "bitwarden",
        "keepass",
        "keepassxc",
        "keychain access",
        "钥匙串访问",
        "dashlane",
        "lastpass",
        "enpass",
        "proton pass",
        "passwords",
        "密码",
        "authy",
        "authenticator",
        "google authenticator",
        "microsoft authenticator",
    }
)

# 内置敏感域名（精确或后缀匹配）
SENSITIVE_EXACT_DOMAINS: tuple[str, ...] = (
    "accounts.google.com",
    "myaccount.google.com",
    "login.microsoftonline.com",
    "login.live.com",
    "appleid.apple.com",
    "id.apple.com",
    "alipay.com",
    "mybank.cn",
    "icbc.com.cn",
    "cmbchina.com",
    "ccb.com",
    "boc.cn",
    "abchina.com",
    "bankcomm.com",
    "psbc.com",
    "pingan.com",
    "paypal.com",
    "stripe.com",
    "vault.bitwarden.com",
    "1password.com",
    "lastpass.com",
    "dashlane.com",
)

# 域名片段/路径中的高敏词
SENSITIVE_HOST_TOKENS: tuple[str, ...] = (
    "login",
    "signin",
    "sign-in",
    "auth",
    "oauth",
    "sso",
    "bank",
    "ebank",
    "alipay",
    "paypal",
    "passwd",
    "password",
    "wallet",
    "vault",
)

SENSITIVE_PATH_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?:^|/)(?:login|signin|sign-in|logout|oauth2?|sso|auth|authorize|2fa|mfa|otp|reset[-_]?password|forgot[-_]?password)(?:/|$|\?)", re.IGNORECASE),
)

IGNORED_URL_SCHEMES: frozenset[str] = frozenset(
    {
        "chrome",
        "chrome-extension",
        "edge",
        "about",
        "devtools",
        "safari-resource",
        "safari-web-extension",
        "javascript",
        "data",
        "blob",
    }
)

# 疑似密钥 / Token / 密码文本正则
SENSITIVE_TEXT_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("api_key_sk", re.compile(r"\bsk-(?:proj-|ant-|live-|test-)?[A-Za-z0-9_-]{16,}\b")),
    ("github_token", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})\b")),
    ("google_api_key", re.compile(r"\bAIza[0-9A-Za-z_-]{30,}\b")),
    ("aws_access_key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("slack_token", re.compile(r"\bxox[baprs]-[0-9A-Za-z-]{10,}\b")),
    ("jwt_token", re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b")),
    ("private_key_block", re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")),
    ("bearer_token", re.compile(r"\bBearer\s+[A-Za-z0-9._~+/=-]{20,}\b", re.IGNORECASE)),
    (
        "credential_assignment",
        re.compile(
            r"(?:api[_-]?key|secret[_-]?key|access[_-]?token|auth[_-]?token|refresh[_-]?token|client[_-]?secret|password|passwd|pwd|登录密码|支付密码|密码)\s*[:=：]\s*['\"]?[^\s'\"]{6,}",
            re.IGNORECASE,
        ),
    ),
)

_CARD_CANDIDATE_RE = re.compile(r"(?<!\d)(?:\d[ -]?){15,18}\d(?!\d)")


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _format_utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _now_iso() -> str:
    return _format_utc(_utc_now())


def _parse_iso_to_ts(value: str | None) -> float | None:
    if not value:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        dt = datetime.fromisoformat(text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except ValueError:
        return None


def _normalize_occurred_at(value: str | int | float | datetime | None) -> str:
    if value is None:
        return _now_iso()
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return _format_utc(value)
    if isinstance(value, (int, float)):
        return _format_utc(datetime.fromtimestamp(float(value), tz=timezone.utc))
    text = str(value).strip()
    if not text:
        return _now_iso()
    ts = _parse_iso_to_ts(text)
    if ts is not None:
        return _format_utc(datetime.fromtimestamp(ts, tz=timezone.utc))
    return _now_iso()


def chrome_time_to_unix(webkit_microseconds: int | float | None) -> float:
    """将 Chrome/Edge 1601 纪元微秒时间戳转换为 Unix 秒级时间戳。"""
    if not webkit_microseconds:
        return 0.0
    val = float(webkit_microseconds)
    if val <= 0:
        return 0.0
    return (val / 1_000_000.0) - CHROME_EPOCH_OFFSET_SEC


def unix_to_chrome_time(unix_ts: float) -> int:
    """将 Unix 秒级时间戳转换为 Chrome/Edge 1601 纪元微秒时间戳。"""
    if unix_ts <= 0:
        return 0
    return int((float(unix_ts) + CHROME_EPOCH_OFFSET_SEC) * 1_000_000)


def safari_time_to_unix(cocoa_seconds: int | float | None) -> float:
    """将 Safari 2001 纪元秒级时间戳转换为 Unix 秒级时间戳。"""
    if not cocoa_seconds:
        return 0.0
    val = float(cocoa_seconds)
    if val <= 0:
        return 0.0
    return val + SAFARI_EPOCH_OFFSET_SEC


def unix_to_safari_time(unix_ts: float) -> float:
    """将 Unix 秒级时间戳转换为 Safari 2001 纪元秒级时间戳。"""
    if unix_ts <= 0:
        return 0.0
    return float(unix_ts) - SAFARI_EPOCH_OFFSET_SEC


def _luhn_check(digits: str) -> bool:
    if not (16 <= len(digits) <= 19) or not digits.isdigit():
        return False
    total = 0
    reverse_digits = digits[::-1]
    for idx, ch in enumerate(reverse_digits):
        n = int(ch)
        if idx % 2 == 1:
            n *= 2
            if n > 9:
                n -= 9
        total += n
    return total % 10 == 0


def _contains_bank_card(text: str) -> bool:
    for match in _CARD_CANDIDATE_RE.finditer(text):
        digits = re.sub(r"[ -]", "", match.group(0))
        if _luhn_check(digits):
            return True
    return False


def _normalize_string_list(values: Any, *, lower: bool = False) -> list[str]:
    if not values:
        return []
    if isinstance(values, str):
        raw_items = [x.strip() for x in values.split(",")]
    elif isinstance(values, (list, tuple, set)):
        raw_items = [str(x).strip() for x in values]
    else:
        return []
    seen: set[str] = set()
    result: list[str] = []
    for item in raw_items:
        if not item:
            continue
        key = item.lower() if lower else item
        norm = item.lower() if lower else item
        if key not in seen:
            seen.add(key)
            result.append(norm)
    return result


def _connect(db_path: str | Path) -> sqlite3.Connection:
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = _sqlite_connect(str(path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout = 15000")
    init_activity_db(conn)
    return conn


def init_activity_db(conn: sqlite3.Connection) -> None:
    """幂等创建 M7-3 行为记忆相关表结构，与现有 demo.db 共存。"""
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS activity_config (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            browser_sync_enabled INTEGER NOT NULL DEFAULT 0,
            browsers_json TEXT NOT NULL DEFAULT '["chrome","safari","edge"]',
            clipboard_enabled INTEGER NOT NULL DEFAULT 0,
            window_watch_enabled INTEGER NOT NULL DEFAULT 0,
            allowed_apps_json TEXT NOT NULL DEFAULT '[]',
            excluded_apps_json TEXT NOT NULL DEFAULT '[]',
            excluded_domains_json TEXT NOT NULL DEFAULT '[]',
            receiver_port INTEGER NOT NULL DEFAULT 18766,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS activity_events (
            event_id TEXT PRIMARY KEY,
            kind TEXT NOT NULL,
            source_app TEXT NOT NULL DEFAULT '',
            title TEXT NOT NULL DEFAULT '',
            content TEXT NOT NULL DEFAULT '',
            url TEXT,
            project TEXT NOT NULL DEFAULT '未分类',
            duration_sec INTEGER NOT NULL DEFAULT 0,
            content_sha256 TEXT NOT NULL DEFAULT '',
            occurred_at TEXT NOT NULL,
            created_at TEXT NOT NULL,
            meta_json TEXT NOT NULL DEFAULT '{}'
        );

        CREATE INDEX IF NOT EXISTS idx_activity_occurred
            ON activity_events(occurred_at DESC);
        CREATE INDEX IF NOT EXISTS idx_activity_kind_time
            ON activity_events(kind, occurred_at DESC);
        CREATE INDEX IF NOT EXISTS idx_activity_dedup
            ON activity_events(kind, content_sha256);

        CREATE TABLE IF NOT EXISTS browser_sync_state (
            browser_key TEXT PRIMARY KEY,
            db_path TEXT NOT NULL,
            last_visit_ts REAL NOT NULL DEFAULT 0,
            last_synced_at TEXT NOT NULL,
            synced_count INTEGER NOT NULL DEFAULT 0
        );
        """
    )
    # 幂等迁移：补充 window_filter_mode（whitelist | blacklist）
    cfg_cols = {r[1] for r in conn.execute("PRAGMA table_info(activity_config)").fetchall()}
    if cfg_cols and "window_filter_mode" not in cfg_cols:
        conn.execute(
            "ALTER TABLE activity_config ADD COLUMN window_filter_mode TEXT NOT NULL DEFAULT 'whitelist'"
        )
    conn.execute(
        """
        INSERT OR IGNORE INTO activity_config (
            id,
            browser_sync_enabled,
            browsers_json,
            clipboard_enabled,
            window_watch_enabled,
            allowed_apps_json,
            excluded_apps_json,
            excluded_domains_json,
            receiver_port,
            updated_at
        ) VALUES (1, 0, '["chrome","safari","edge"]', 0, 0, '[]', '[]', '[]', ?, ?)
        """,
        (DEFAULT_RECEIVER_PORT, _now_iso()),
    )
    conn.commit()


def _row_to_config(row: sqlite3.Row) -> dict[str, Any]:
    def _parse_json_list(raw: str | None, default: list[str]) -> list[str]:
        if not raw:
            return list(default)
        try:
            data = json.loads(raw)
            return _normalize_string_list(data)
        except (json.JSONDecodeError, TypeError):
            return list(default)

    return {
        "browser_sync_enabled": bool(row["browser_sync_enabled"]),
        "browsers": _parse_json_list(row["browsers_json"], list(SUPPORTED_BROWSERS)),
        "clipboard_enabled": bool(row["clipboard_enabled"]),
        "window_watch_enabled": bool(row["window_watch_enabled"]),
        "allowed_apps": _parse_json_list(row["allowed_apps_json"], []),
        "excluded_apps": _parse_json_list(row["excluded_apps_json"], []),
        "excluded_domains": _parse_json_list(row["excluded_domains_json"], []),
        "window_filter_mode": (
            str(row["window_filter_mode"]).strip().lower()
            if "window_filter_mode" in row.keys() and str(row["window_filter_mode"] or "").strip().lower() in ("whitelist", "blacklist")
            else "whitelist"
        ),
        "receiver_port": int(row["receiver_port"] or DEFAULT_RECEIVER_PORT),
        "updated_at": str(row["updated_at"]),
    }


def _load_config_from_conn(conn: sqlite3.Connection) -> dict[str, Any]:
    row = conn.execute("SELECT * FROM activity_config WHERE id = 1").fetchone()
    if row is None:
        init_activity_db(conn)
        row = conn.execute("SELECT * FROM activity_config WHERE id = 1").fetchone()
    assert row is not None
    return _row_to_config(row)


def load_activity_config(db_path: str | Path) -> dict[str, Any]:
    """读取行为采集隐私与监听配置（单行 id=1）。"""
    with closing(_connect(db_path)) as conn:
        return _load_config_from_conn(conn)


def save_activity_config(
    db_path: str | Path,
    cfg: dict[str, Any] | None,
    *,
    merge_existing: bool = True,
) -> dict[str, Any]:
    """保存行为采集隐私与监听配置。"""
    incoming = dict(cfg or {})
    with closing(_connect(db_path)) as conn:
        base = (
            _load_config_from_conn(conn)
            if merge_existing
            else {
                "browser_sync_enabled": False,
                "browsers": list(SUPPORTED_BROWSERS),
                "clipboard_enabled": False,
                "window_watch_enabled": False,
                "allowed_apps": [],
                "excluded_apps": [],
                "excluded_domains": [],
                "receiver_port": DEFAULT_RECEIVER_PORT,
            }
        )
        merged = dict(base)
        merged.update(incoming)

        browsers = _normalize_string_list(merged.get("browsers"), lower=True)
        browsers = [b for b in browsers if b in SUPPORTED_BROWSERS] or list(SUPPORTED_BROWSERS)
        allowed_apps = _normalize_string_list(merged.get("allowed_apps"))
        excluded_apps = _normalize_string_list(merged.get("excluded_apps"))
        excluded_domains = _normalize_string_list(merged.get("excluded_domains"), lower=True)
        raw_mode = str(merged.get("window_filter_mode") or "whitelist").strip().lower()
        window_filter_mode = raw_mode if raw_mode in ("whitelist", "blacklist") else "whitelist"

        try:
            receiver_port = int(merged.get("receiver_port", DEFAULT_RECEIVER_PORT))
        except (TypeError, ValueError):
            receiver_port = DEFAULT_RECEIVER_PORT
        if not (1024 <= receiver_port <= 65535):
            receiver_port = DEFAULT_RECEIVER_PORT

        now_iso = _now_iso()
        conn.execute(
            """
            INSERT INTO activity_config (
                id,
                browser_sync_enabled,
                browsers_json,
                clipboard_enabled,
                window_watch_enabled,
                allowed_apps_json,
                excluded_apps_json,
                excluded_domains_json,
                window_filter_mode,
                receiver_port,
                updated_at
            ) VALUES (1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                browser_sync_enabled = excluded.browser_sync_enabled,
                browsers_json = excluded.browsers_json,
                clipboard_enabled = excluded.clipboard_enabled,
                window_watch_enabled = excluded.window_watch_enabled,
                allowed_apps_json = excluded.allowed_apps_json,
                excluded_apps_json = excluded.excluded_apps_json,
                excluded_domains_json = excluded.excluded_domains_json,
                window_filter_mode = excluded.window_filter_mode,
                receiver_port = excluded.receiver_port,
                updated_at = excluded.updated_at
            """,
            (
                1 if merged.get("browser_sync_enabled") else 0,
                json.dumps(browsers, ensure_ascii=False),
                1 if merged.get("clipboard_enabled") else 0,
                1 if merged.get("window_watch_enabled") else 0,
                json.dumps(allowed_apps, ensure_ascii=False),
                json.dumps(excluded_apps, ensure_ascii=False),
                json.dumps(excluded_domains, ensure_ascii=False),
                window_filter_mode,
                receiver_port,
                now_iso,
            ),
        )
        conn.commit()
        return _load_config_from_conn(conn)


def check_privacy_filter(
    *,
    source_app: str = "",
    title: str = "",
    content: str = "",
    url: str | None = None,
    excluded_apps: list[str] | None = None,
    excluded_domains: list[str] | None = None,
) -> tuple[bool, str]:
    """隐私过滤器：返回 (is_blocked, reason)。"""
    app_norm = (source_app or "").strip().lower()
    if app_norm:
        for sensitive_app in SENSITIVE_SOURCE_APPS:
            if app_norm == sensitive_app or sensitive_app in app_norm:
                return True, f"sensitive_app:{sensitive_app}"
        for user_app in excluded_apps or ():
            ua = user_app.strip().lower()
            if ua and (app_norm == ua or ua in app_norm):
                return True, f"excluded_app:{ua}"

    if url:
        url_str = str(url).strip()
        parsed = urlparse(url_str)
        scheme = (parsed.scheme or "").lower()
        if scheme in IGNORED_URL_SCHEMES:
            return True, f"ignored_scheme:{scheme}"

        host = (parsed.hostname or "").lower().strip(".")
        path = parsed.path or ""

        if host:
            for exact in SENSITIVE_EXACT_DOMAINS:
                if host == exact or host.endswith("." + exact):
                    return True, f"sensitive_domain:{exact}"

            for user_dom in excluded_domains or ():
                ud = user_dom.strip().lower().lstrip(".")
                if ud and (host == ud or host.endswith("." + ud) or ud in host):
                    return True, f"excluded_domain:{ud}"

            host_labels = [seg for seg in re.split(r"[.-]", host) if seg]
            for token in SENSITIVE_HOST_TOKENS:
                if token in host_labels or (len(token) >= 5 and token in host):
                    return True, f"sensitive_host_keyword:{token}"

        for pat in SENSITIVE_PATH_PATTERNS:
            if pat.search(path):
                return True, "sensitive_url_path"

    combined_text = "\n".join(x for x in (title, content) if x)
    if combined_text:
        for label, pattern in SENSITIVE_TEXT_PATTERNS:
            if pattern.search(combined_text):
                return True, f"sensitive_text:{label}"
        if _contains_bank_card(combined_text):
            return True, "sensitive_text:bank_card"

    return False, ""


def compute_content_sha256(
    *,
    kind: str,
    source_app: str = "",
    title: str = "",
    content: str = "",
    url: str | None = None,
) -> str:
    """计算行为事件的规范化 SHA-256 指纹用于短期去重。"""
    norm_kind = (kind or "").strip().lower()
    norm_app = (source_app or "").strip().lower()
    norm_title = re.sub(r"\s+", " ", (title or "").strip())
    norm_content = re.sub(r"\s+", " ", (content or "").strip())
    norm_url = (url or "").strip()

    if norm_kind == "browser_visit":
        payload = f"{norm_kind}|{norm_url}|{norm_title}"
    elif norm_kind == "window_focus":
        payload = f"{norm_kind}|{norm_app}|{norm_title}"
    else:
        payload = f"{norm_kind}|{norm_url}|{norm_title}|{norm_content}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _row_to_event(row: sqlite3.Row) -> dict[str, Any]:
    meta_raw = row["meta_json"] or "{}"
    try:
        meta = json.loads(meta_raw)
        if not isinstance(meta, dict):
            meta = {}
    except (json.JSONDecodeError, TypeError):
        meta = {}
    return {
        "event_id": str(row["event_id"]),
        "kind": str(row["kind"]),
        "source_app": str(row["source_app"] or ""),
        "title": str(row["title"] or ""),
        "content": str(row["content"] or ""),
        "url": row["url"],
        "project": str(row["project"] or "未分类"),
        "duration_sec": int(row["duration_sec"] or 0),
        "content_sha256": str(row["content_sha256"] or ""),
        "occurred_at": str(row["occurred_at"]),
        "created_at": str(row["created_at"]),
        "meta": meta,
    }


def _record_event_on_conn(
    conn: sqlite3.Connection,
    cfg: dict[str, Any],
    *,
    kind: str,
    source_app: str = "",
    title: str = "",
    content: str = "",
    url: str | None = None,
    project: str | None = None,
    duration_sec: int = 0,
    occurred_at: str | int | float | datetime | None = None,
    meta: dict[str, Any] | None = None,
    respect_privacy: bool = True,
    dedup_window_sec: int = DEFAULT_DEDUP_WINDOW_SEC,
) -> dict[str, Any]:
    norm_kind = (kind or "").strip()
    if norm_kind not in VALID_EVENT_KINDS:
        raise ValueError(f"Unsupported activity kind: {kind!r}. Must be one of {VALID_EVENT_KINDS}")

    norm_app = str(source_app or "").strip()
    norm_title = str(title or "").strip()
    norm_content = str(content or "").strip()
    norm_url = str(url).strip() if url else None
    norm_project = str(project or "").strip() or "未分类"
    norm_duration = max(0, int(duration_sec or 0))
    norm_occurred = _normalize_occurred_at(occurred_at)
    norm_meta = dict(meta or {})

    if not norm_title and not norm_content and not norm_url:
        return {
            "ok": True,
            "recorded": False,
            "deduplicated": False,
            "skipped": True,
            "reason": "empty_event",
        }

    if respect_privacy:
        blocked, reason = check_privacy_filter(
            source_app=norm_app,
            title=norm_title,
            content=norm_content,
            url=norm_url,
            excluded_apps=cfg.get("excluded_apps"),
            excluded_domains=cfg.get("excluded_domains"),
        )
        if blocked:
            return {
                "ok": True,
                "recorded": False,
                "deduplicated": False,
                "skipped": True,
                "reason": f"privacy:{reason}",
                "privacy_reason": reason,
            }

    digest = compute_content_sha256(
        kind=norm_kind,
        source_app=norm_app,
        title=norm_title,
        content=norm_content,
        url=norm_url,
    )

    existing = conn.execute(
        """
        SELECT event_id, occurred_at
        FROM activity_events
        WHERE kind = ? AND content_sha256 = ?
        ORDER BY occurred_at DESC
        LIMIT 1
        """,
        (norm_kind, digest),
    ).fetchone()

    if existing is not None:
        existing_ts = _parse_iso_to_ts(existing["occurred_at"])
        current_ts = _parse_iso_to_ts(norm_occurred)
        if (
            existing["occurred_at"] == norm_occurred
            or (
                existing_ts is not None
                and current_ts is not None
                and abs(current_ts - existing_ts) <= max(0, int(dedup_window_sec))
            )
        ):
            return {
                "ok": True,
                "recorded": False,
                "deduplicated": True,
                "skipped": False,
                "event_id": str(existing["event_id"]),
                "content_sha256": digest,
            }

    # 针对 web_clip（如知乎展开/评论微变）：10 分钟内同 URL + 同标题视为同一帖子，原地更新为更完整版本，绝不生成重复卡片
    if norm_kind == "web_clip" and norm_url and norm_title:
        norm_title_clean = re.sub(r"^\[展开/评论\]\s*", "", norm_title).strip()
        same_title_row = conn.execute(
            """
            SELECT event_id, occurred_at, content, duration_sec
            FROM activity_events
            WHERE kind = 'web_clip' AND url = ? AND (title = ? OR title = ?)
            ORDER BY occurred_at DESC
            LIMIT 1
            """,
            (norm_url, norm_title, norm_title_clean),
        ).fetchone()
        if same_title_row is not None:
            prev_ts = _parse_iso_to_ts(same_title_row["occurred_at"])
            cur_ts = _parse_iso_to_ts(norm_occurred)
            if prev_ts is not None and cur_ts is not None and abs(cur_ts - prev_ts) <= 600:
                prev_content = str(same_title_row["content"] or "")
                if len(norm_content) > len(prev_content):
                    conn.execute(
                        """
                        UPDATE activity_events
                        SET content = ?, content_sha256 = ?, duration_sec = MAX(duration_sec, ?), occurred_at = ?
                        WHERE event_id = ?
                        """,
                        (norm_content, digest, norm_duration, norm_occurred, str(same_title_row["event_id"])),
                    )
                return {
                    "ok": True,
                    "recorded": False,
                    "deduplicated": True,
                    "skipped": False,
                    "event_id": str(same_title_row["event_id"]),
                    "content_sha256": digest,
                }

    event_id = f"act_{uuid.uuid4().hex[:16]}"
    created_at = _now_iso()
    conn.execute(
        """
        INSERT INTO activity_events (
            event_id,
            kind,
            source_app,
            title,
            content,
            url,
            project,
            duration_sec,
            content_sha256,
            occurred_at,
            created_at,
            meta_json
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            event_id,
            norm_kind,
            norm_app,
            norm_title,
            norm_content,
            norm_url,
            norm_project,
            norm_duration,
            digest,
            norm_occurred,
            created_at,
            json.dumps(norm_meta, ensure_ascii=False),
        ),
    )

    event_obj = {
        "event_id": event_id,
        "kind": norm_kind,
        "source_app": norm_app,
        "title": norm_title,
        "content": norm_content,
        "url": norm_url,
        "project": norm_project,
        "duration_sec": norm_duration,
        "content_sha256": digest,
        "occurred_at": norm_occurred,
        "created_at": created_at,
        "meta": norm_meta,
    }
    return {
        "ok": True,
        "recorded": True,
        "deduplicated": False,
        "skipped": False,
        "event_id": event_id,
        "event": event_obj,
    }


def record_activity_event(
    db_path: str | Path,
    *,
    kind: str,
    source_app: str = "",
    title: str = "",
    content: str = "",
    url: str | None = None,
    project: str | None = None,
    duration_sec: int = 0,
    occurred_at: str | int | float | datetime | None = None,
    meta: dict[str, Any] | None = None,
    respect_privacy: bool = True,
) -> dict[str, Any]:
    """写入一条行为事件，自动执行隐私过滤与 SHA-256 短期去重。"""
    with closing(_connect(db_path)) as conn:
        cfg = _load_config_from_conn(conn)
        result = _record_event_on_conn(
            conn,
            cfg,
            kind=kind,
            source_app=source_app,
            title=title,
            content=content,
            url=url,
            project=project,
            duration_sec=duration_sec,
            occurred_at=occurred_at,
            meta=meta,
            respect_privacy=respect_privacy,
        )
        if result.get("recorded"):
            conn.commit()
        return result


def list_activity_events(
    db_path: str | Path,
    *,
    kind: str | list[str] | tuple[str, ...] | None = None,
    project: str | None = None,
    query: str | None = None,
    days: int | None = 30,
    limit: int = 100,
    offset: int = 0,
) -> dict[str, Any]:
    """按条件分页查询行为事件列表。"""
    clauses: list[str] = []
    params: list[Any] = []

    if kind:
        if isinstance(kind, str):
            kinds = [k.strip() for k in kind.split(",") if k.strip()]
        else:
            kinds = [str(k).strip() for k in kind if str(k).strip()]
        if len(kinds) == 1:
            clauses.append("kind = ?")
            params.append(kinds[0])
        elif len(kinds) > 1:
            placeholders = ",".join("?" for _ in kinds)
            clauses.append(f"kind IN ({placeholders})")
            params.extend(kinds)

    if project:
        clauses.append("project = ?")
        params.append(str(project).strip())

    if days is not None and int(days) > 0:
        cutoff = _format_utc(_utc_now() - timedelta(days=int(days)))
        clauses.append("occurred_at >= ?")
        params.append(cutoff)

    if query and str(query).strip():
        like_pat = f"%{str(query).strip()}%"
        clauses.append(
            "(title LIKE ? OR content LIKE ? OR COALESCE(url, '') LIKE ? OR source_app LIKE ? OR project LIKE ?)"
        )
        params.extend([like_pat, like_pat, like_pat, like_pat, like_pat])

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    safe_limit = max(1, min(int(limit or 100), 1000))
    safe_offset = max(0, int(offset or 0))

    with closing(_connect(db_path)) as conn:
        total_row = conn.execute(
            f"SELECT COUNT(*) AS cnt FROM activity_events {where_sql}",
            params,
        ).fetchone()
        total = int(total_row["cnt"]) if total_row else 0

        rows = conn.execute(
            f"""
            SELECT * FROM activity_events
            {where_sql}
            ORDER BY occurred_at DESC, created_at DESC
            LIMIT ? OFFSET ?
            """,
            [*params, safe_limit, safe_offset],
        ).fetchall()

        kind_rows = conn.execute(
            f"SELECT kind, COUNT(*) AS cnt FROM activity_events {where_sql} GROUP BY kind",
            params,
        ).fetchall()
        counts_by_kind = {str(r["kind"]): int(r["cnt"]) for r in kind_rows}

    return {
        "ok": True,
        "total": total,
        "limit": safe_limit,
        "offset": safe_offset,
        "counts_by_kind": counts_by_kind,
        "items": [_row_to_event(r) for r in rows],
    }


def delete_activity_event(db_path: str | Path, event_id: str) -> dict[str, Any]:
    """按 event_id 删除单条行为事件。"""
    with closing(_connect(db_path)) as conn:
        cur = conn.execute(
            "DELETE FROM activity_events WHERE event_id = ?",
            (str(event_id),),
        )
        conn.commit()
        deleted = cur.rowcount
    return {
        "ok": True,
        "deleted": deleted > 0,
        "deleted_count": deleted,
        "event_id": str(event_id),
    }


def clear_activity_events(
    db_path: str | Path,
    *,
    kind: str | None = None,
) -> dict[str, Any]:
    """清空全部或指定类型的行为事件。"""
    with closing(_connect(db_path)) as conn:
        if kind:
            cur = conn.execute(
                "DELETE FROM activity_events WHERE kind = ?",
                (str(kind).strip(),),
            )
        else:
            cur = conn.execute("DELETE FROM activity_events")
        conn.commit()
        deleted = cur.rowcount
    return {
        "ok": True,
        "deleted_count": deleted,
        "kind": kind,
    }


def discover_browser_history_dbs(
    browsers: list[str] | tuple[str, ...] | None = None,
) -> list[dict[str, str]]:
    """自动发现本机 macOS Chrome / Safari / Edge 历史 SQLite 数据库路径。"""
    wanted = set(_normalize_string_list(browsers or SUPPORTED_BROWSERS, lower=True))
    home = Path.home()
    found: list[dict[str, str]] = []

    def _scan_chromium(browser: str, base_dir: Path, app_name: str) -> None:
        try:
            if not base_dir.exists() or not base_dir.is_dir():
                return
        except PermissionError:
            found.append(
                {
                    "browser": browser,
                    "browser_key": f"{browser}:Default",
                    "source_app": app_name,
                    "db_path": str(base_dir / "Default" / "History"),
                }
            )
            return
        candidates: list[Path] = []
        default_hist = base_dir / "Default" / "History"
        try:
            if default_hist.is_file():
                candidates.append(default_hist)
        except PermissionError:
            candidates.append(default_hist)
        try:
            for child in sorted(base_dir.iterdir()):
                try:
                    if child.is_dir() and child.name.startswith("Profile "):
                        hist = child / "History"
                        if hist.is_file():
                            candidates.append(hist)
                except PermissionError:
                    continue
        except PermissionError:
            if not candidates:
                candidates.append(default_hist)
        for hist in candidates:
            profile_name = hist.parent.name
            found.append(
                {
                    "browser": browser,
                    "browser_key": f"{browser}:{profile_name}",
                    "source_app": app_name,
                    "db_path": str(hist),
                }
            )

    if "chrome" in wanted:
        _scan_chromium(
            "chrome",
            home / "Library" / "Application Support" / "Google" / "Chrome",
            "Google Chrome",
        )
    if "edge" in wanted:
        _scan_chromium(
            "edge",
            home / "Library" / "Application Support" / "Microsoft Edge",
            "Microsoft Edge",
        )
    if "safari" in wanted:
        safari_db = home / "Library" / "Safari" / "History.db"
        try:
            safari_exists = safari_db.exists()
        except PermissionError:
            safari_exists = True
        if safari_exists:
            found.append(
                {
                    "browser": "safari",
                    "browser_key": "safari:History",
                    "source_app": "Safari",
                    "db_path": str(safari_db),
                }
            )

    return found


def _expand_custom_db_paths(
    custom_db_paths: Any,
    wanted_browsers: set[str],
) -> list[dict[str, str]]:
    app_names = {
        "chrome": "Google Chrome",
        "edge": "Microsoft Edge",
        "safari": "Safari",
    }
    sources: list[dict[str, str]] = []

    if isinstance(custom_db_paths, dict):
        for raw_key, raw_val in custom_db_paths.items():
            key_str = str(raw_key).strip()
            if ":" in key_str:
                browser, profile = key_str.split(":", 1)
                browser = browser.strip().lower()
                profile = profile.strip() or "Default"
            else:
                browser = key_str.lower()
                profile = "History" if browser == "safari" else "Default"
            if browser not in wanted_browsers:
                continue
            paths = raw_val if isinstance(raw_val, (list, tuple)) else [raw_val]
            for idx, p in enumerate(paths):
                if not p:
                    continue
                bkey = f"{browser}:{profile}" if idx == 0 else f"{browser}:{profile}_{idx + 1}"
                sources.append(
                    {
                        "browser": browser,
                        "browser_key": bkey,
                        "source_app": app_names.get(browser, browser.title()),
                        "db_path": str(p),
                    }
                )
    elif isinstance(custom_db_paths, (list, tuple)):
        for idx, item in enumerate(custom_db_paths):
            if not isinstance(item, dict):
                continue
            browser = str(item.get("browser", "")).strip().lower()
            if browser not in wanted_browsers:
                continue
            profile = str(item.get("profile") or ("History" if browser == "safari" else f"Profile_{idx}")).strip()
            bkey = str(item.get("browser_key") or f"{browser}:{profile}").strip()
            db_p = item.get("db_path") or item.get("path")
            if not db_p:
                continue
            sources.append(
                {
                    "browser": browser,
                    "browser_key": bkey,
                    "source_app": str(item.get("source_app") or app_names.get(browser, browser.title())),
                    "db_path": str(db_p),
                }
            )
    return sources


def _copy_sqlite_readonly_bundle(src_db: Path, tmp_dir: Path) -> Path:
    """只读拷贝 SQLite 主库及可能存在的 -wal / -shm 文件到临时目录，绝不触碰原文件锁。"""
    dst_db = tmp_dir / src_db.name
    shutil.copy2(src_db, dst_db)
    for suffix in ("-wal", "-shm"):
        sidecar = Path(f"{src_db}{suffix}")
        if sidecar.is_file():
            try:
                shutil.copy2(sidecar, Path(f"{dst_db}{suffix}"))
            except OSError:
                pass
    return dst_db


def _open_temp_sqlite(copied_db: Path) -> sqlite3.Connection:
    """优先只读 URI 打开临时副本；若 WAL 需要恢复则直接打开临时副本（绝不触碰源文件）。"""
    conn: sqlite3.Connection | None = None
    try:
        conn = _sqlite_connect(f"file:{copied_db}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        conn.execute("SELECT name FROM sqlite_master LIMIT 1").fetchall()
        return conn
    except sqlite3.Error:
        if conn is not None:
            conn.close()
        conn = _sqlite_connect(str(copied_db))
        conn.row_factory = sqlite3.Row
        return conn


def _query_chromium_history(
    src_conn: sqlite3.Connection,
    *,
    min_unix_ts: float,
    strict_after: bool,
    max_items: int,
) -> list[dict[str, Any]]:
    tables = {
        str(r["name"])
        for r in src_conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    }
    cutoff_chrome = unix_to_chrome_time(min_unix_ts)
    op = ">" if strict_after else ">="
    order_dir = "ASC" if strict_after else "DESC"

    records: list[dict[str, Any]] = []
    if "visits" in tables and "urls" in tables:
        visit_cols = {
            str(r["name"]) for r in src_conn.execute("PRAGMA table_info(visits)").fetchall()
        }
        has_duration = "visit_duration" in visit_cols
        duration_expr = "COALESCE(v.visit_duration, 0)" if has_duration else "0"
        rows = src_conn.execute(
            f"""
            SELECT
                u.url AS url,
                COALESCE(u.title, '') AS title,
                v.visit_time AS visit_time,
                {duration_expr} AS visit_duration
            FROM visits v
            JOIN urls u ON v.url = u.id
            WHERE v.visit_time {op} ?
            ORDER BY v.visit_time {order_dir}
            LIMIT ?
            """,
            (cutoff_chrome, max_items),
        ).fetchall()
        for r in rows:
            unix_ts = chrome_time_to_unix(r["visit_time"])
            dur_us = int(r["visit_duration"] or 0)
            records.append(
                {
                    "url": str(r["url"] or ""),
                    "title": str(r["title"] or ""),
                    "visit_ts": unix_ts,
                    "duration_sec": max(0, int(round(dur_us / 1_000_000.0))),
                }
            )
    elif "urls" in tables:
        rows = src_conn.execute(
            f"""
            SELECT
                url,
                COALESCE(title, '') AS title,
                last_visit_time AS visit_time
            FROM urls
            WHERE last_visit_time {op} ?
            ORDER BY last_visit_time {order_dir}
            LIMIT ?
            """,
            (cutoff_chrome, max_items),
        ).fetchall()
        for r in rows:
            unix_ts = chrome_time_to_unix(r["visit_time"])
            records.append(
                {
                    "url": str(r["url"] or ""),
                    "title": str(r["title"] or ""),
                    "visit_ts": unix_ts,
                    "duration_sec": 0,
                }
            )

    if not strict_after:
        records.reverse()
    return records


def _query_safari_history(
    src_conn: sqlite3.Connection,
    *,
    min_unix_ts: float,
    strict_after: bool,
    max_items: int,
) -> list[dict[str, Any]]:
    tables = {
        str(r["name"])
        for r in src_conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    }
    if "history_visits" not in tables or "history_items" not in tables:
        return []

    cutoff_safari = unix_to_safari_time(min_unix_ts)
    op = ">" if strict_after else ">="
    order_dir = "ASC" if strict_after else "DESC"

    rows = src_conn.execute(
        f"""
        SELECT
            i.url AS url,
            COALESCE(v.title, '') AS title,
            v.visit_time AS visit_time
        FROM history_visits v
        JOIN history_items i ON v.history_item = i.id
        WHERE v.visit_time {op} ?
        ORDER BY v.visit_time {order_dir}
        LIMIT ?
        """,
        (cutoff_safari, max_items),
    ).fetchall()

    records: list[dict[str, Any]] = []
    for r in rows:
        unix_ts = safari_time_to_unix(r["visit_time"])
        records.append(
            {
                "url": str(r["url"] or ""),
                "title": str(r["title"] or ""),
                "visit_ts": unix_ts,
                "duration_sec": 0,
            }
        )
    if not strict_after:
        records.reverse()
    return records


def sync_browser_history(
    db_path: str | Path,
    *,
    browsers: list[str] | tuple[str, ...] | None = None,
    days: int = 30,
    max_items_per_browser: int = 500,
    custom_db_paths: Any = None,
) -> dict[str, Any]:
    """增量只读同步 Chrome / Safari / Edge 浏览历史，绝不锁浏览器。"""
    t0 = time.perf_counter()
    safe_days = max(1, int(days or 30))
    safe_max = max(1, int(max_items_per_browser or 500))

    with closing(_connect(db_path)) as conn:
        cfg = _load_config_from_conn(conn)
        wanted_list = _normalize_string_list(browsers or cfg.get("browsers") or SUPPORTED_BROWSERS, lower=True)
        wanted_set = {b for b in wanted_list if b in SUPPORTED_BROWSERS} or set(SUPPORTED_BROWSERS)

        if custom_db_paths is not None:
            sources = _expand_custom_db_paths(custom_db_paths, wanted_set)
        else:
            sources = discover_browser_history_dbs(sorted(wanted_set))

        now_unix = _utc_now().timestamp()
        window_cutoff_unix = now_unix - safe_days * 86400.0

        total_scanned = 0
        total_inserted = 0
        total_privacy = 0
        total_dedup = 0
        source_reports: list[dict[str, Any]] = []

        for src in sources:
            src_t0 = time.perf_counter()
            browser = src["browser"]
            browser_key = src["browser_key"]
            source_app = src["source_app"]
            src_path = Path(src["db_path"])

            report: dict[str, Any] = {
                "browser_key": browser_key,
                "browser": browser,
                "db_path": str(src_path),
                "status": "ok",
                "scanned": 0,
                "inserted": 0,
                "skipped_privacy": 0,
                "skipped_dedup": 0,
                "last_visit_ts": 0.0,
                "elapsed_ms": 0.0,
            }

            try:
                src_exists = src_path.is_file()
            except PermissionError as exc:
                report["status"] = "permission_denied"
                report["error"] = f"macOS 隐私保护拦截了 {source_app} 历史读取（需授予完全磁盘访问权限）：{exc}"
                report["last_visit_ts"] = prev_ts
                report["elapsed_ms"] = round((time.perf_counter() - src_t0) * 1000.0, 2)
                source_reports.append(report)
                continue

            if not src_exists:
                report["status"] = "not_found"
                report["elapsed_ms"] = round((time.perf_counter() - src_t0) * 1000.0, 2)
                source_reports.append(report)
                continue

            state_row = conn.execute(
                "SELECT last_visit_ts, synced_count FROM browser_sync_state WHERE browser_key = ?",
                (browser_key,),
            ).fetchone()
            prev_ts = float(state_row["last_visit_ts"]) if state_row else 0.0
            prev_count = int(state_row["synced_count"]) if state_row else 0
            strict_after = prev_ts > 0.0
            min_unix_ts = max(prev_ts, window_cutoff_unix) if strict_after else window_cutoff_unix

            try:
                with tempfile.TemporaryDirectory(prefix="pdm_browser_sync_") as tmp_dir_str:
                    copied_db = _copy_sqlite_readonly_bundle(src_path, Path(tmp_dir_str))
                    with closing(_open_temp_sqlite(copied_db)) as src_conn:
                        if browser == "safari":
                            rows = _query_safari_history(
                                src_conn,
                                min_unix_ts=min_unix_ts,
                                strict_after=strict_after,
                                max_items=safe_max,
                            )
                        else:
                            rows = _query_chromium_history(
                                src_conn,
                                min_unix_ts=min_unix_ts,
                                strict_after=strict_after,
                                max_items=safe_max,
                            )
            except PermissionError as exc:
                report["status"] = "permission_denied"
                report["error"] = f"无权读取浏览器历史数据库（macOS 需授予完全磁盘访问权限）：{exc}"
                report["last_visit_ts"] = prev_ts
                report["elapsed_ms"] = round((time.perf_counter() - src_t0) * 1000.0, 2)
                source_reports.append(report)
                continue
            except (OSError, sqlite3.Error) as exc:
                report["status"] = "error"
                report["error"] = str(exc)
                report["last_visit_ts"] = prev_ts
                report["elapsed_ms"] = round((time.perf_counter() - src_t0) * 1000.0, 2)
                source_reports.append(report)
                continue

            max_seen_ts = prev_ts
            for item in rows:
                report["scanned"] += 1
                visit_ts = float(item["visit_ts"])
                if visit_ts > max_seen_ts:
                    max_seen_ts = visit_ts

                res = _record_event_on_conn(
                    conn,
                    cfg,
                    kind="browser_visit",
                    source_app=source_app,
                    title=item["title"],
                    content="",
                    url=item["url"],
                    project="未分类",
                    duration_sec=item["duration_sec"],
                    occurred_at=visit_ts,
                    meta={"browser": browser, "browser_key": browser_key},
                    respect_privacy=True,
                )
                if res.get("recorded"):
                    report["inserted"] += 1
                elif res.get("deduplicated"):
                    report["skipped_dedup"] += 1
                elif res.get("skipped"):
                    report["skipped_privacy"] += 1

            now_iso = _now_iso()
            conn.execute(
                """
                INSERT INTO browser_sync_state (
                    browser_key, db_path, last_visit_ts, last_synced_at, synced_count
                ) VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(browser_key) DO UPDATE SET
                    db_path = excluded.db_path,
                    last_visit_ts = excluded.last_visit_ts,
                    last_synced_at = excluded.last_synced_at,
                    synced_count = excluded.synced_count
                """,
                (
                    browser_key,
                    str(src_path),
                    max_seen_ts,
                    now_iso,
                    prev_count + report["inserted"],
                ),
            )
            conn.commit()

            report["last_visit_ts"] = max_seen_ts
            report["elapsed_ms"] = round((time.perf_counter() - src_t0) * 1000.0, 2)
            source_reports.append(report)

            total_scanned += report["scanned"]
            total_inserted += report["inserted"]
            total_privacy += report["skipped_privacy"]
            total_dedup += report["skipped_dedup"]

    total_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    return {
        "ok": True,
        "synced": total_inserted,
        "scanned": total_scanned,
        "skipped_privacy": total_privacy,
        "skipped_dedup": total_dedup,
        "elapsed_ms": total_ms,
        "sources": source_reports,
    }


def _is_allowed_extension_origin(origin: str | None) -> bool:
    if not origin:
        return False
    return origin.strip().lower().startswith("chrome-extension://")


class WebClipperServer:
    """本机 127.0.0.1 轻量 HTTP 网页剪藏接收服务（纯标准库 ThreadingHTTPServer）。"""

    def __init__(
        self,
        db_path: str | Path,
        *,
        host: str = DEFAULT_RECEIVER_HOST,
        port: int = DEFAULT_RECEIVER_PORT,
    ) -> None:
        self.db_path = Path(db_path)
        self.host = host
        self._requested_port = int(port)
        self._httpd: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        # 确保建表就绪
        with closing(_connect(self.db_path)):
            pass

    @property
    def port(self) -> int:
        if self._httpd is not None:
            return int(self._httpd.server_address[1])
        return self._requested_port

    @property
    def base_url(self) -> str:
        return f"http://{self.host}:{self.port}"

    @property
    def is_running(self) -> bool:
        return self._httpd is not None and self._thread is not None and self._thread.is_alive()

    def _build_handler(self) -> type[BaseHTTPRequestHandler]:
        server_ref = self

        class _ClipperHandler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                # 静默标准错误输出，避免污染 CLI / JSON 通道
                return

            def _write_json(
                self,
                status_code: int,
                payload: dict[str, Any],
                *,
                cors_origin: str | None = None,
            ) -> None:
                body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(status_code)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                if cors_origin and _is_allowed_extension_origin(cors_origin):
                    self.send_header("Access-Control-Allow-Origin", cors_origin)
                    self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
                    self.send_header("Access-Control-Allow-Headers", "Content-Type")
                    self.send_header("Vary", "Origin")
                self.end_headers()
                self.wfile.write(body)

            def do_OPTIONS(self) -> None:  # noqa: N802
                origin = self.headers.get("Origin")
                if not _is_allowed_extension_origin(origin):
                    self._write_json(403, {"ok": False, "error": "origin_not_allowed"})
                    return
                self.send_response(204)
                self.send_header("Access-Control-Allow-Origin", str(origin))
                self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
                self.send_header("Access-Control-Allow-Headers", "Content-Type")
                self.send_header("Access-Control-Max-Age", "600")
                self.send_header("Content-Length", "0")
                self.send_header("Vary", "Origin")
                self.end_headers()

            def do_GET(self) -> None:  # noqa: N802
                origin = self.headers.get("Origin")
                if origin and not _is_allowed_extension_origin(origin):
                    self._write_json(403, {"ok": False, "error": "origin_not_allowed"})
                    return
                path = urlparse(self.path).path
                if path == "/health":
                    self._write_json(
                        200,
                        {
                            "ok": True,
                            "service": "pdm-web-clipper",
                            "port": server_ref.port,
                        },
                        cors_origin=origin,
                    )
                    return
                self._write_json(404, {"ok": False, "error": "not_found"}, cors_origin=origin)

            def do_POST(self) -> None:  # noqa: N802
                origin = self.headers.get("Origin")
                if origin and not _is_allowed_extension_origin(origin):
                    self._write_json(403, {"ok": False, "error": "origin_not_allowed"})
                    return
                path = urlparse(self.path).path
                if path != "/clip":
                    self._write_json(404, {"ok": False, "error": "not_found"}, cors_origin=origin)
                    return

                try:
                    content_length = int(self.headers.get("Content-Length", "0"))
                except ValueError:
                    self._write_json(400, {"ok": False, "error": "invalid_content_length"}, cors_origin=origin)
                    return

                if content_length <= 0 or content_length > MAX_CLIP_BODY_BYTES:
                    self._write_json(
                        413 if content_length > MAX_CLIP_BODY_BYTES else 400,
                        {"ok": False, "error": "invalid_body_size"},
                        cors_origin=origin,
                    )
                    return

                raw = self.rfile.read(content_length)
                try:
                    payload = json.loads(raw.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError):
                    self._write_json(400, {"ok": False, "error": "invalid_json"}, cors_origin=origin)
                    return

                if not isinstance(payload, dict):
                    self._write_json(400, {"ok": False, "error": "json_object_required"}, cors_origin=origin)
                    return

                url = str(payload.get("url") or "").strip()
                title = str(payload.get("title") or "").strip()
                selection = str(payload.get("selection") or "").strip()
                content = str(payload.get("content") or "").strip()
                final_content = content or selection
                project = str(payload.get("project") or "").strip() or "未分类"
                source_app = str(payload.get("source_app") or "Google Chrome").strip()
                occurred_at = payload.get("occurred_at")
                try:
                    dwell_sec = max(0, int(payload.get("dwell_sec") or 0))
                except (TypeError, ValueError):
                    dwell_sec = 0

                if not url and not final_content:
                    self._write_json(
                        400,
                        {"ok": False, "error": "url_or_content_required"},
                        cors_origin=origin,
                    )
                    return

                meta: dict[str, Any] = {}
                if isinstance(payload.get("meta"), dict):
                    meta.update(payload["meta"])
                if selection:
                    meta["selection"] = selection[:4000]
                meta["clipped_via"] = "chrome_extension"

                result = record_activity_event(
                    server_ref.db_path,
                    kind="web_clip",
                    source_app=source_app,
                    title=title,
                    content=final_content,
                    url=url or None,
                    project=project,
                    duration_sec=dwell_sec,
                    occurred_at=occurred_at,
                    meta=meta,
                    respect_privacy=True,
                )
                self._write_json(200, result, cors_origin=origin)

        return _ClipperHandler

    def start(self) -> WebClipperServer:
        with self._lock:
            if self.is_running:
                return self
            handler_cls = self._build_handler()
            httpd = ThreadingHTTPServer((self.host, self._requested_port), handler_cls)
            httpd.daemon_threads = True
            self._httpd = httpd
            thread = threading.Thread(
                target=httpd.serve_forever,
                kwargs={"poll_interval": 0.2},
                name="pdm-web-clipper",
                daemon=True,
            )
            thread.start()
            self._thread = thread
        return self

    def stop(self) -> None:
        with self._lock:
            httpd = self._httpd
            thread = self._thread
            self._httpd = None
            self._thread = None
        if httpd is not None:
            httpd.shutdown()
            httpd.server_close()
        if thread is not None and thread.is_alive():
            thread.join(timeout=3.0)

    def close(self) -> None:
        self.stop()

    def __enter__(self) -> WebClipperServer:
        return self.start()

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self.stop()


def start_web_clipper_server(
    db_path: str | Path,
    *,
    host: str = DEFAULT_RECEIVER_HOST,
    port: int = DEFAULT_RECEIVER_PORT,
) -> WebClipperServer:
    """启动并返回本机网页剪藏 HTTP 服务实例。"""
    server = WebClipperServer(db_path, host=host, port=port)
    return server.start()


__all__ = [
    "VALID_EVENT_KINDS",
    "SUPPORTED_BROWSERS",
    "DEFAULT_RECEIVER_HOST",
    "DEFAULT_RECEIVER_PORT",
    "CHROME_EPOCH_OFFSET_SEC",
    "SAFARI_EPOCH_OFFSET_SEC",
    "chrome_time_to_unix",
    "unix_to_chrome_time",
    "safari_time_to_unix",
    "unix_to_safari_time",
    "init_activity_db",
    "load_activity_config",
    "save_activity_config",
    "check_privacy_filter",
    "compute_content_sha256",
    "record_activity_event",
    "list_activity_events",
    "delete_activity_event",
    "clear_activity_events",
    "discover_browser_history_dbs",
    "sync_browser_history",
    "WebClipperServer",
    "start_web_clipper_server",
]
