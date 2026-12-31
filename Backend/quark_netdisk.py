#!/usr/bin/env python3
"""M8 夸克网盘纯 Python 驱动 + 本机 Restic REST v2 适配代理（零第三方依赖）。

核心设计原则：
1. 零第三方依赖：纯 Python 标准库实现夸克网盘 Cookie 认证、自动滚动更新 `__puus`、
   目录树解析与创建、OSS 分片直传（upload/pre -> update/hash 秒传检测 -> upload/auth ->
   OSS PUT 并发分片 -> CompleteMultipartUpload -> upload/finish）、直链下载（支持 HTTP Range
   与短 TTL 缓存）以及删除；
2. 严守安全红线：Cookie 凭据仅存放在运行期 0600 独立 JSON 文件（`quark_auth.json`，与 `demo.db`
   同目录），绝不写入 SQLite、日志或 Git 仓库；
3. 本机 Restic REST v2 适配代理（127.0.0.1）：
   - 对 Restic 暴露标准 `rest:http://127.0.0.1:<port>/` 仓库接口，100% 复用客户端加密、
     分块去重、冷热分层、多云冗余与按需取回链路；
   - 目录与元数据（/config、/keys/*、/index/*、/snapshots/*）内存缓存，`/data/*` 与 `/locks/*`
     绝不缓存字节内容，保证每次冷数据取回与 SHA-256 校验均 100% 真实从夸克网盘下载；
   - 写操作实时失效受影响缓存；连续 30 分钟无请求自动退出，零僵尸进程。
"""

from __future__ import annotations

import atexit
import base64
from concurrent.futures import ThreadPoolExecutor, as_completed
from email.utils import formatdate
from bundled_tools import read_private, save_windows_private
from platform_support import data_directory, exclusive_lock
import tempfile
from contextlib import contextmanager
import hashlib
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import signal
import socket
import ssl
import subprocess
import sys
import threading
import time
from typing import Any
import urllib.error
import urllib.parse
import urllib.request

QUARK_API_BASE = "https://drive-pc.quark.cn"
QUARK_ACCOUNT_INFO_URL = "https://pan.quark.cn/account/info?fr=pc&platform=pc"
QUARK_REFERER = "https://pan.quark.cn/"
QUARK_ORIGIN = "https://pan.quark.cn"
QUARK_USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) quark-cloud-drive/2.5.20 Chrome/100.0.4896.160 "
    "Electron/18.3.5.4-b478491100 Safari/537.36 Channel/pckk_other_ch"
)
OSS_USER_AGENT = "aliyun-sdk-js/6.6.1 Chrome 98.0.4758.80 on Windows 10 64-bit"

DEFAULT_QUARK_REMOTE_PATH = "/PersonalDigitalMemory/restic_repo"
DEFAULT_SLICE_SIZE = 4 * 1024 * 1024  # 默认 4 MB 分片（若服务端下发 part_size 则以其为准）
# M8 真机实测铁律：夸克底层 PDS/OSS 启用了 Sequential Multipart Upload，单文件内分片必须严格顺序上传
# （乱序并发会触发 HTTP 400 PartNotSequential）；文件间并发由 Restic 客户端自动调度。
DEFAULT_UPLOAD_CONCURRENCY = 1
DEFAULT_DLINK_TTL_SECONDS = 900  # 15 分钟下载直链缓存
IDLE_TIMEOUT_SECONDS = 1800

_RESTIC_SUBDIRS: tuple[str, ...] = ("data", "index", "keys", "locks", "snapshots")
_TRANSIENT_HTTP_CODES: frozenset[int] = frozenset({429, 500, 502, 503, 504})
_AUTH_ERROR_CODES: frozenset[int] = frozenset({31001, 31002, 40001, 401})


def _mask_secret(text: str, secrets: list[str] | None = None) -> str:
    cleaned = str(text or "").strip()
    for sec in secrets or []:
        if sec and len(sec) >= 6:
            cleaned = cleaned.replace(sec, "***REDACTED***")
    cleaned = re.sub(
        r"(?i)(cookie|__pus|__puus|authorization|auth_key|token|secret)\s*[:=]\s*[^\s,&;\"']+",
        r"\1=***REDACTED***",
        cleaned,
    )
    return cleaned[-800:]


def resolve_auth_file(repo_root: Path | None = None, db_path: Path | None = None) -> Path:
    """定位运行期夸克网盘凭据文件（0600 权限，绝不入 SQLite 或 Git）。"""
    env_override = os.environ.get("PDM_QUARK_AUTH_FILE", "").strip()
    if env_override:
        return Path(os.path.expanduser(env_override)).resolve()
    if db_path is not None:
        return Path(os.path.expanduser(os.fspath(db_path))).resolve().parent / "quark_auth.json"
    if repo_root is not None:
        rr = Path(os.path.expanduser(os.fspath(repo_root))).resolve()
        cand = rr.parent / "quark_auth.json"
        if cand.is_file() or rr.name == "version_repo":
            return cand
        return rr / "quark_auth.json"
    return data_directory() / "quark_auth.json"


def _normalize_cookie_string(raw_cookie: str) -> str:
    """清洗用户粘贴的 Cookie 字符串（兼容直接粘贴 Cookie: 头或带换行的文本）。"""
    text = str(raw_cookie or "").strip()
    if not text:
        return ""
    if text.lower().startswith("cookie:"):
        text = text.split(":", 1)[1].strip()
    text = re.sub(r"[\r\n]+", "; ", text)
    parts: list[str] = []
    seen: dict[str, int] = {}
    for seg in text.split(";"):
        s = seg.strip()
        if not s or "=" not in s:
            continue
        k, v = s.split("=", 1)
        k = k.strip()
        v = v.strip()
        if not k:
            continue
        pair = f"{k}={v}"
        if k in seen:
            parts[seen[k]] = pair
        else:
            seen[k] = len(parts)
            parts.append(pair)
    return "; ".join(parts)


def _merge_set_cookies(existing_cookie: str, set_cookie_headers: list[str]) -> str:
    """将服务端响应的 Set-Cookie（尤其是滚动刷新的 __puus）合并回本地 Cookie 串。"""
    if not set_cookie_headers:
        return existing_cookie
    jar: dict[str, str] = {}
    order: list[str] = []
    for seg in existing_cookie.split(";"):
        s = seg.strip()
        if not s or "=" not in s:
            continue
        k, v = s.split("=", 1)
        k = k.strip()
        if k:
            if k not in jar:
                order.append(k)
            jar[k] = v.strip()

    changed = False
    for hdr in set_cookie_headers:
        first = str(hdr or "").split(";", 1)[0].strip()
        if not first or "=" not in first:
            continue
        k, v = first.split("=", 1)
        k = k.strip()
        v = v.strip()
        if not k or v.lower() == "deleted":
            continue
        if jar.get(k) != v:
            if k not in jar:
                order.append(k)
            jar[k] = v
            changed = True
    if not changed:
        return existing_cookie
    return "; ".join(f"{k}={jar[k]}" for k in order if k in jar)


def load_auth_credentials(auth_path: Path) -> dict[str, Any]:
    """读取本机夸克网盘凭据文件（不存在时返回空模板）。"""
    base: dict[str, Any] = {
        "cookie": "",
        "nickname": "",
        "member_type": "",
        "total_bytes": 0,
        "used_bytes": 0,
        "updated_at": "",
    }
    if not auth_path.is_file():
        return base
    try:
        data = json.loads(read_private(auth_path))
        if isinstance(data, dict):
            base.update(data)
    except (OSError, json.JSONDecodeError):
        pass
    return base


def save_auth_credentials(auth_path: Path, updates: dict[str, Any]) -> dict[str, Any]:
    """原子写入夸克网盘凭据文件并强制 0600 权限（仅当前用户可读）。"""
    if os.name == "nt" and not os.environ.get("PDM_WINDOWS_STORAGE"):
        raise NotImplementedError("Windows 凭据保护尚未启用，拒绝明文保存")
    current = load_auth_credentials(auth_path)
    for k, v in updates.items():
        if v is not None:
            if k == "cookie":
                current[k] = _normalize_cookie_string(str(v))
            else:
                current[k] = v
    current["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    if os.name == "nt":
        save_windows_private(auth_path, json.dumps(current, ensure_ascii=False))
        return current
    auth_path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=auth_path.parent)
    tmp = Path(name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(current, f, ensure_ascii=False, indent=2)
    except Exception:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    os.chmod(tmp, 0o600)
    tmp.replace(auth_path)
    os.chmod(auth_path, 0o600)
    return current


@contextmanager
def _auth_lock(path):
    path.parent.mkdir(parents=True,exist_ok=True)
    with exclusive_lock(path.with_suffix(".lock")):
        yield


def clear_auth_credentials(auth_path: Path) -> None:
    with _auth_lock(auth_path):
        auth_path.unlink(missing_ok=True)


def public_auth_status(auth_path: Path) -> dict[str, Any]:
    """返回可安全展示给前端的脱敏授权状态（绝不返回 Cookie 原文）。"""
    creds = load_auth_credentials(auth_path)
    cookie = str(creds.get("cookie") or "").strip()
    has_cookie = bool(cookie)
    has_pus = "__pus=" in cookie or "__puus=" in cookie
    total_b = int(creds.get("total_bytes") or 0)
    used_b = int(creds.get("used_bytes") or 0)
    free_b = max(0, total_b - used_b)
    return {
        "auth_file": str(auth_path),
        "has_cookie": has_cookie,
        "has_session_keys": has_pus,
        "authorized": bool(has_cookie and creds.get("verified")),
        "verified": bool(has_cookie and creds.get("verified")),
        "nickname": str(creds.get("nickname") or ""),
        "member_type": str(creds.get("member_type") or ""),
        "total_gb": round(total_b / (1024 ** 3), 2) if total_b > 0 else 0.0,
        "free_gb": round(free_b / (1024 ** 3), 2) if total_b > 0 else 0.0,
        "updated_at": str(creds.get("updated_at") or ""),
    }


def normalize_quark_remote_path(raw_path: str | None) -> str:
    """规范化夸克网盘远端路径（确保以 / 开头，无尾斜杠，默认 /PersonalDigitalMemory/restic_repo）。"""
    cleaned = str(raw_path or "").strip()
    if not cleaned:
        return DEFAULT_QUARK_REMOTE_PATH
    cleaned = cleaned.replace("\\", "/")
    cleaned = re.sub(r"/+", "/", cleaned).strip("/")
    if not cleaned:
        return DEFAULT_QUARK_REMOTE_PATH
    return "/" + cleaned


class QuarkAPIError(RuntimeError):
    def __init__(self, message: str, code: int | None = None, status_code: int | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.status_code = status_code


class QuarkNetdiskClient:
    """纯 Python 标准库夸克网盘 API 客户端（支持并发 OSS 分片直传、秒传、Range 下载与直链缓存）。"""

    def __init__(
        self,
        auth_path: Path,
        *,
        api_base: str = QUARK_API_BASE,
        account_info_url: str = QUARK_ACCOUNT_INFO_URL,
        slice_size: int = DEFAULT_SLICE_SIZE,
        upload_concurrency: int = DEFAULT_UPLOAD_CONCURRENCY,
        timeout: int = 45,
        dlink_ttl: int = DEFAULT_DLINK_TTL_SECONDS,
    ) -> None:
        self.auth_path = auth_path
        self.api_base = api_base.rstrip("/")
        self.account_info_url = account_info_url
        self.slice_size = max(1 * 1024 * 1024, int(slice_size))
        self.upload_concurrency = max(1, min(8, int(upload_concurrency)))
        self.timeout = timeout
        self.dlink_ttl = max(60, int(dlink_ttl))
        self._lock = threading.RLock()
        self._creds = load_auth_credentials(auth_path)
        self._generation = self._creds.get("generation")
        self._dlink_cache: dict[str, tuple[str, float]] = {}  # fid -> (download_url, fetched_mono)
        # 夸克网盘为国内直连域名，禁用环境代理以免 Clash/系统代理拖慢或劫持
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        # 线程本地 HTTP/HTTPS Keep-Alive 连接池（消除单次快照 ~20 次重复 TCP+TLS 握手）
        self._tls_local = threading.local()
        self._ssl_ctx = ssl.create_default_context()

    def _get_keepalive_conn(self, scheme: str, host: str, port: int | None, timeout: int) -> http.client.HTTPConnection:
        conns: dict[tuple[str, str, int | None], http.client.HTTPConnection] = getattr(self._tls_local, "conns", None)
        if conns is None:
            conns = {}
            self._tls_local.conns = conns
        key = (scheme, host, port)
        conn = conns.get(key)
        if conn is not None and conn.sock is not None:
            return conn
        if scheme == "https":
            conn = http.client.HTTPSConnection(host, port or 443, timeout=timeout, context=self._ssl_ctx)
        else:
            conn = http.client.HTTPConnection(host, port or 80, timeout=timeout)
        conns[key] = conn
        return conn

    def _drop_keepalive_conn(self, scheme: str, host: str, port: int | None) -> None:
        conns = getattr(self._tls_local, "conns", None)
        if not conns:
            return
        conn = conns.pop((scheme, host, port), None)
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass

    def reload_credentials(self) -> dict[str, Any]:
        with self._lock:
            self._creds = load_auth_credentials(self.auth_path)
            return dict(self._creds)

    def _get_cookie(self) -> str:
        credentials = self.reload_credentials()
        cookie = str(credentials.get("cookie") or "").strip()
        if not cookie or credentials.get("generation") != self._generation:
            raise QuarkAPIError("授权已清除或变更，请重新连接。", code=401, status_code=401)
        self._tls_local.request_cookie = cookie
        return cookie

    def close(self):
        for key in list(getattr(self._tls_local, "conns", {})):
            self._drop_keepalive_conn(*key)

    def __del__(self):
        if hasattr(self,"_tls_local"):
            self.close()

    def _secrets(self) -> list[str]:
        with self._lock:
            c = str(self._creds.get("cookie") or "")
        return [c] if c else []

    def _maybe_update_cookies_from_response(self, headers: Any) -> None:
        if headers is None:
            return
        try:
            set_cookies = headers.get_all("Set-Cookie") or []
        except AttributeError:
            raw = headers.get("Set-Cookie")
            set_cookies = [raw] if raw else []
        if not set_cookies:
            return
        with self._lock:
            old_cookie = getattr(self._tls_local, "request_cookie", str(self._creds.get("cookie") or ""))
            new_cookie = _merge_set_cookies(old_cookie, set_cookies)
            if new_cookie and new_cookie != old_cookie:
                self._creds["cookie"] = new_cookie
                try:
                    with _auth_lock(self.auth_path):
                        disk = load_auth_credentials(self.auth_path)
                        if disk.get("cookie") == old_cookie and disk.get("generation") == self._generation:
                            save_auth_credentials(self.auth_path, {"cookie": new_cookie})
                except OSError:
                    pass

    def _http_json(
        self,
        url: str,
        *,
        method: str = "GET",
        json_body: dict[str, Any] | None = None,
        extra_headers: dict[str, str] | None = None,
        timeout: int | None = None,
        max_retries: int = 4,
    ) -> dict[str, Any]:
        parsed_u = urllib.parse.urlparse(url)
        scheme = parsed_u.scheme or "https"
        host = parsed_u.hostname or ""
        port = parsed_u.port
        req_path = parsed_u.path or "/"
        if parsed_u.query:
            req_path = f"{req_path}?{parsed_u.query}"

        last_exc: Exception | None = None
        for attempt in range(max_retries):
            cookie = self._get_cookie()
            hdrs = {
                "User-Agent": QUARK_USER_AGENT,
                "Referer": QUARK_REFERER,
                "Origin": QUARK_ORIGIN,
                "Accept": "application/json, text/plain, */*",
                "Connection": "keep-alive",
                "Cookie": cookie,
            }
            data: bytes | None = None
            if json_body is not None:
                data = json.dumps(json_body, ensure_ascii=False).encode("utf-8")
                hdrs["Content-Type"] = "application/json;charset=UTF-8"
            if extra_headers:
                hdrs.update(extra_headers)

            try:
                conn = self._get_keepalive_conn(scheme, host, port, timeout or self.timeout)
                conn.request(method, req_path, body=data, headers=hdrs)
                resp = conn.getresponse()
                raw_bytes = resp.read()
                if threading.current_thread() is not threading.main_thread():
                    self._drop_keepalive_conn(scheme, host, port)
                status_code = int(resp.status)
                resp_headers = resp.headers
            except (http.client.HTTPException, socket.timeout, TimeoutError, OSError) as exc:
                self._drop_keepalive_conn(scheme, host, port)
                last_exc = exc
                if attempt + 1 < max_retries:
                    time.sleep(min(0.25 * (2 ** attempt), 4.0))
                    continue
                raise ConnectionError(_mask_secret(f"夸克网盘网络请求失败：{exc}", self._secrets())) from exc

            self._maybe_update_cookies_from_response(resp_headers)
            raw = raw_bytes.decode("utf-8", errors="replace")
            if status_code >= 400:
                parsed_err: dict[str, Any] = {}
                try:
                    parsed_err = json.loads(raw) if raw.strip() else {}
                except json.JSONDecodeError:
                    pass
                code = parsed_err.get("code")
                msg = parsed_err.get("message") or raw or f"HTTP {status_code}"
                if status_code in _TRANSIENT_HTTP_CODES and attempt + 1 < max_retries:
                    time.sleep(min(0.4 * (2 ** attempt), 6.0))
                    continue
                raise QuarkAPIError(
                    _mask_secret(f"HTTP {status_code} (code={code}): {msg}", self._secrets()),
                    code=int(code) if isinstance(code, int) else status_code,
                    status_code=status_code,
                )

            parsed = json.loads(raw) if raw.strip() else {}

            # 夸克接口统一约定 status=200 且 code=0（或 account/info 返回 success=True）
            code_val = parsed.get("code")
            if isinstance(code_val, int) and code_val not in (0, 200):
                if code_val in (429, 500, 502, 503) and attempt + 1 < max_retries:
                    time.sleep(min(0.5 * (2 ** attempt), 6.0))
                    continue
                msg = parsed.get("message") or parsed.get("msg") or str(parsed)
                raise QuarkAPIError(
                    _mask_secret(f"夸克网盘接口错误 code={code_val}: {msg}", self._secrets()),
                    code=code_val,
                )
            return parsed

        raise ConnectionError(f"夸克网盘请求重试耗尽：{last_exc}")

    def _api_url(self, endpoint: str, params: dict[str, Any] | None = None) -> str:
        q: dict[str, Any] = {"pr": "ucpro", "fr": "pc", "uc_param_str": ""}
        if params:
            q.update(params)
        return f"{self.api_base}{endpoint}?{urllib.parse.urlencode(q)}"

    def get_account_info(self) -> dict[str, Any]:
        """获取账号昵称与基本资料。"""
        res = self._http_json(self.account_info_url, method="GET")
        data = res.get("data") if isinstance(res.get("data"), dict) else {}
        if not data and res.get("success") is False:
            raise QuarkAPIError("夸克网盘 Cookie 无效或已过期，请重新获取 Cookie。", code=401, status_code=401)
        return data

    def get_member_info(self) -> dict[str, Any]:
        """获取夸克网盘会员等级与空间容量。"""
        url = self._api_url(
            "/1/clouddrive/member",
            {
                "fetch_subscribe": "true",
                "_ch": "home",
                "fetch_identity": "true",
            },
        )
        res = self._http_json(url, method="GET")
        data = res.get("data") if isinstance(res.get("data"), dict) else {}
        return data

    def list_dir_by_fid(self, pdir_fid: str) -> list[dict[str, Any]]:
        """分页列出指定父目录 fid 下的全部直接子项。"""
        items: list[dict[str, Any]] = []
        page = 1
        page_size = 100
        while True:
            url = self._api_url(
                "/1/clouddrive/file/sort",
                {
                    "pdir_fid": str(pdir_fid),
                    "_page": page,
                    "_size": page_size,
                    "_fetch_total": 1,
                    "_fetch_sub_dirs": 0,
                    "_sort": "file_type:asc,updated_at:desc",
                },
            )
            res = self._http_json(url, method="GET")
            data = res.get("data") if isinstance(res.get("data"), dict) else {}
            batch = data.get("list") or []
            if not isinstance(batch, list) or not batch:
                break
            items.extend(batch)
            total = int((res.get("metadata") or {}).get("_total") or 0)
            if len(batch) < page_size or (total > 0 and len(items) >= total):
                break
            page += 1
        return items

    def create_dir(self, pdir_fid: str, dir_name: str) -> str:
        """在指定父目录下创建子目录，返回新目录 fid。"""
        url = self._api_url("/1/clouddrive/file")
        res = self._http_json(
            url,
            method="POST",
            json_body={
                "pdir_fid": str(pdir_fid),
                "file_name": str(dir_name),
                "dir_path": "",
                "dir_init_lock": False,
            },
        )
        data = res.get("data") if isinstance(res.get("data"), dict) else {}
        fid = str(data.get("fid") or "").strip()
        if not fid:
            raise QuarkAPIError(f"创建夸克目录失败（未返回 fid）：{dir_name}")
        return fid

    def ensure_dir_path(self, remote_dir: str) -> str:
        """逐级确保远端目录路径存在，返回最终目录 fid。"""
        norm = normalize_quark_remote_path(remote_dir)
        segments = [seg for seg in norm.split("/") if seg]
        cur_fid = "0"
        for seg in segments:
            entries = self.list_dir_by_fid(cur_fid)
            matched_fid = ""
            for item in entries:
                is_dir = bool(item.get("dir")) or int(item.get("file_type") or 0) == 0
                if is_dir and str(item.get("file_name") or "") == seg:
                    matched_fid = str(item.get("fid") or "")
                    break
            if matched_fid:
                cur_fid = matched_fid
            else:
                cur_fid = self.create_dir(cur_fid, seg)
        return cur_fid

    def delete_fids(self, fids: list[str]) -> None:
        """删除指定 fid 列表。"""
        clean_fids = [str(f).strip() for f in fids if str(f).strip()]
        if not clean_fids:
            return
        url = self._api_url("/1/clouddrive/file/delete")
        self._http_json(
            url,
            method="POST",
            json_body={
                "action_type": 2,
                "filelist": clean_fids,
                "exclude_fids": [],
            },
        )
        with self._lock:
            for f in clean_fids:
                self._dlink_cache.pop(f, None)

    def _upload_auth(self, task_id: str, auth_info: str, auth_meta: str) -> str:
        url = self._api_url("/1/clouddrive/file/upload/auth")
        res = self._http_json(
            url,
            method="POST",
            json_body={
                "auth_info": auth_info,
                "auth_meta": auth_meta,
                "task_id": task_id,
            },
        )
        data = res.get("data") if isinstance(res.get("data"), dict) else {}
        auth_key = str(data.get("auth_key") or "").strip()
        if not auth_key:
            raise QuarkAPIError("夸克上传签名授权失败（未返回 auth_key）")
        return auth_key

    def _oss_request(
        self,
        url: str,
        *,
        method: str,
        body: bytes,
        headers: dict[str, str],
        max_retries: int = 3,
    ) -> tuple[int, dict[str, str], bytes]:
        last_exc: Exception | None = None
        for attempt in range(max_retries):
            req = urllib.request.Request(url, data=body, headers=headers, method=method)
            try:
                with self._opener.open(req, timeout=max(60, self.timeout)) as resp:
                    resp_hdrs = {k.lower(): v for k, v in resp.headers.items()}
                    return resp.status, resp_hdrs, resp.read()
            except urllib.error.HTTPError as exc:
                err_body = ""
                try:
                    err_body = exc.read().decode("utf-8", errors="replace")
                except Exception:
                    pass
                if exc.code in _TRANSIENT_HTTP_CODES and attempt + 1 < max_retries:
                    time.sleep(min(0.4 * (2 ** attempt), 4.0))
                    continue
                raise QuarkAPIError(
                    _mask_secret(f"夸克 OSS {method} 失败 HTTP {exc.code}: {err_body}", self._secrets()),
                    status_code=exc.code,
                ) from exc
            except (urllib.error.URLError, socket.timeout, TimeoutError, OSError) as exc:
                last_exc = exc
                if attempt + 1 < max_retries:
                    time.sleep(min(0.4 * (2 ** attempt), 4.0))
                    continue
                raise ConnectionError(_mask_secret(f"夸克 OSS 传输失败：{exc}", self._secrets())) from exc
        raise ConnectionError(f"夸克 OSS 传输重试耗尽：{last_exc}")

    def upload_bytes_to_dir(
        self,
        pdir_fid: str,
        file_name: str,
        data: bytes,
        *,
        existing_fid: str | None = None,
    ) -> dict[str, Any]:
        """上传字节内容到指定父目录 fid（支持秒传检测 + 并发 OSS 分片直传 + 严格同名覆盖）。"""
        if existing_fid:
            try:
                self.delete_fids([existing_fid])
            except Exception:
                pass

        now_ms = int(time.time() * 1000)
        size = len(data)
        mime_type = "application/octet-stream"
        md5_hex = hashlib.md5(data).hexdigest()
        sha1_hex = hashlib.sha1(data).hexdigest()

        # 1. upload/pre
        pre_url = self._api_url("/1/clouddrive/file/upload/pre")
        pre_res = self._http_json(
            pre_url,
            method="POST",
            json_body={
                "ccp_hash_update": True,
                "dir_name": "",
                "file_name": file_name,
                "format_type": mime_type,
                "l_created_at": now_ms,
                "l_updated_at": now_ms,
                "pdir_fid": str(pdir_fid),
                "size": size,
            },
        )
        pre_data = pre_res.get("data") if isinstance(pre_res.get("data"), dict) else {}
        pre_meta = pre_res.get("metadata") if isinstance(pre_res.get("metadata"), dict) else {}

        if pre_data.get("finish"):
            return {"fid": str(pre_data.get("fid") or ""), "size": size, "rapid": True}

        task_id = str(pre_data.get("task_id") or "")
        obj_key = str(pre_data.get("obj_key") or "")
        upload_id = str(pre_data.get("upload_id") or "")
        bucket = str(pre_data.get("bucket") or "")
        upload_url = str(pre_data.get("upload_url") or "")
        auth_info = str(pre_data.get("auth_info") or "")
        callback_obj = pre_data.get("callback")
        if not (task_id and obj_key and bucket and upload_url):
            raise QuarkAPIError(f"夸克 upload/pre 返回缺少关键字段：{pre_data}")

        # 2. update/hash 秒传检测
        hash_url = self._api_url("/1/clouddrive/file/update/hash")
        hash_res = self._http_json(
            hash_url,
            method="POST",
            json_body={
                "md5": md5_hex,
                "sha1": sha1_hex,
                "task_id": task_id,
            },
        )
        hash_data = hash_res.get("data") if isinstance(hash_res.get("data"), dict) else {}
        if hash_data.get("finish"):
            fid = str(hash_data.get("fid") or pre_data.get("fid") or "")
            if not fid:
                fin = self._finish_upload(task_id, obj_key)
                fid = str(fin.get("fid") or "")
            return {"fid": fid, "size": size, "rapid": True}

        # 3. 并发分片上传至 OSS
        part_size = int(pre_meta.get("part_size") or self.slice_size)
        if part_size <= 0:
            part_size = self.slice_size

        parts: list[tuple[int, bytes]] = []
        if size == 0:
            parts.append((1, b""))
        else:
            part_no = 1
            for offset in range(0, size, part_size):
                parts.append((part_no, data[offset : offset + part_size]))
                part_no += 1

        parsed_up = urllib.parse.urlparse(upload_url if "://" in upload_url else f"https://{upload_url}")
        scheme = parsed_up.scheme or "https"
        host_base = parsed_up.netloc or parsed_up.path
        oss_host = host_base if host_base.startswith(f"{bucket}.") else f"{bucket}.{host_base}"

        def _upload_one_part(part_no: int, chunk: bytes) -> tuple[int, str]:
            gmt_date = formatdate(usegmt=True)
            auth_meta = (
                f"PUT\n\n{mime_type}\n{gmt_date}\n"
                f"x-oss-date:{gmt_date}\n"
                f"x-oss-user-agent:{OSS_USER_AGENT}\n"
                f"/{bucket}/{obj_key}?partNumber={part_no}&uploadId={upload_id}"
            )
            auth_key = self._upload_auth(task_id, auth_info, auth_meta)
            part_url = f"{scheme}://{oss_host}/{obj_key}?partNumber={part_no}&uploadId={upload_id}"
            _, resp_hdrs, _ = self._oss_request(
                part_url,
                method="PUT",
                body=chunk,
                headers={
                    "Authorization": auth_key,
                    "Content-Type": mime_type,
                    "x-oss-date": gmt_date,
                    "x-oss-user-agent": OSS_USER_AGENT,
                    "Referer": QUARK_REFERER,
                },
            )
            etag = resp_hdrs.get("etag") or f'"{hashlib.md5(chunk).hexdigest().upper()}"'
            return part_no, etag

        etags: dict[int, str] = {}
        if len(parts) == 1 or self.upload_concurrency <= 1:
            for pno, chunk in parts:
                no, etag = _upload_one_part(pno, chunk)
                etags[no] = etag
        else:
            workers = min(self.upload_concurrency, len(parts))
            with ThreadPoolExecutor(max_workers=workers) as pool:
                futs = [pool.submit(_upload_one_part, pno, chunk) for pno, chunk in parts]
                for fut in as_completed(futs):
                    no, etag = fut.result()
                    etags[no] = etag

        # 4. OSS CompleteMultipartUpload
        xml_parts = "".join(
            f"<Part><PartNumber>{pno}</PartNumber><ETag>{etags[pno]}</ETag></Part>"
            for pno in sorted(etags.keys())
        )
        xml_body = (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            f"<CompleteMultipartUpload>{xml_parts}</CompleteMultipartUpload>"
        ).encode("utf-8")
        content_md5 = base64.b64encode(hashlib.md5(xml_body).digest()).decode("ascii")
        gmt_date = formatdate(usegmt=True)

        cb_b64 = ""
        oss_headers_meta: list[str] = []
        req_headers: dict[str, str] = {
            "Content-Type": "application/xml",
            "Content-MD5": content_md5,
            "x-oss-date": gmt_date,
            "x-oss-user-agent": OSS_USER_AGENT,
            "Referer": QUARK_REFERER,
        }
        if callback_obj:
            cb_raw = json.dumps(callback_obj, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
            cb_b64 = base64.b64encode(cb_raw).decode("ascii")
            oss_headers_meta.append(f"x-oss-callback:{cb_b64}")
            req_headers["x-oss-callback"] = cb_b64
        oss_headers_meta.append(f"x-oss-date:{gmt_date}")
        oss_headers_meta.append(f"x-oss-user-agent:{OSS_USER_AGENT}")

        complete_meta = (
            f"POST\n{content_md5}\napplication/xml\n{gmt_date}\n"
            + "\n".join(oss_headers_meta)
            + f"\n/{bucket}/{obj_key}?uploadId={upload_id}"
        )
        complete_auth = self._upload_auth(task_id, auth_info, complete_meta)
        req_headers["Authorization"] = complete_auth
        complete_url = f"{scheme}://{oss_host}/{obj_key}?uploadId={upload_id}"
        self._oss_request(complete_url, method="POST", body=xml_body, headers=req_headers)

        # 5. upload/finish
        fin_data = self._finish_upload(task_id, obj_key)
        return {"fid": str(fin_data.get("fid") or pre_data.get("fid") or ""), "size": size, "rapid": False}

    def wait_until_listed(self, parent: str, name: str, fid: str, size: int) -> str:
        """Wait for a confirmed write to appear. Never repeat the write."""
        for delay in (0, 0.25, 0.75, 1.5):
            if delay:
                time.sleep(delay)
            for item in self.list_dir_by_fid(parent):
                actual = str(item.get("fid") or "")
                if (actual and (not fid or actual == fid)
                        and item.get("file_name") == name and int(item.get("size", -1)) == size):
                    return actual
        raise QuarkAPIError("上传已提交，目录暂未确认，请稍后重新校验")

    def _finish_upload(self, task_id: str, obj_key: str) -> dict[str, Any]:
        url = self._api_url("/1/clouddrive/file/upload/finish")
        res = self._http_json(
            url,
            method="POST",
            json_body={"obj_key": obj_key, "task_id": task_id},
        )
        return res.get("data") if isinstance(res.get("data"), dict) else {}

    def get_download_url(self, fid: str, *, force_refresh: bool = False) -> str:
        """获取文件临时下载直链（带短 TTL 缓存）。"""
        fid_s = str(fid).strip()
        now = time.monotonic()
        if not force_refresh:
            with self._lock:
                cached = self._dlink_cache.get(fid_s)
                if cached and (now - cached[1]) < self.dlink_ttl:
                    return cached[0]
        url = self._api_url("/1/clouddrive/file/download")
        res = self._http_json(url, method="POST", json_body={"fids": [fid_s]})
        data = res.get("data")
        if not isinstance(data, list) or not data or not isinstance(data[0], dict):
            raise QuarkAPIError(f"夸克网盘未返回文件下载直链（fid={fid_s}）")
        dlink = str(data[0].get("download_url") or "").strip()
        if not dlink:
            raise QuarkAPIError(f"夸克网盘下载直链为空（fid={fid_s}）")
        with self._lock:
            self._dlink_cache[fid_s] = (dlink, now)
        return dlink

    def download_by_fid(
        self,
        fid: str,
        *,
        range_header: str | None = None,
    ) -> tuple[int, list[tuple[str, str]], bytes]:
        """按 fid 下载文件内容（完整支持 HTTP Range 局部读取，403/401 自动刷新直链重试）。"""
        for attempt in range(2):
            dlink = self.get_download_url(fid, force_refresh=(attempt > 0))
            hdrs = {
                "User-Agent": QUARK_USER_AGENT,
                "Referer": QUARK_REFERER,
                "Cookie": self._get_cookie(),
            }
            if range_header:
                hdrs["Range"] = range_header
            req = urllib.request.Request(dlink, headers=hdrs, method="GET")
            try:
                with self._opener.open(req, timeout=max(60, self.timeout)) as resp:
                    status = int(resp.status)
                    resp_hdrs = [(k, v) for k, v in resp.headers.items()]
                    body = resp.read()
                    return status, resp_hdrs, body
            except urllib.error.HTTPError as exc:
                if exc.code in (401, 403, 404) and attempt == 0:
                    with self._lock:
                        self._dlink_cache.pop(str(fid), None)
                    continue
                raise QuarkAPIError(
                    _mask_secret(f"夸克网盘文件下载失败 HTTP {exc.code}", self._secrets()),
                    status_code=exc.code,
                ) from exc
            except (urllib.error.URLError, socket.timeout, TimeoutError, OSError) as exc:
                raise ConnectionError(_mask_secret(f"夸克网盘文件下载网络异常：{exc}", self._secrets())) from exc
        raise QuarkAPIError(f"夸克网盘文件下载失败（fid={fid}）")


# ---------------------------------------------------------------------------
# 本机 127.0.0.1 Restic REST v2 适配代理（将夸克网盘映射为标准 Restic REST 仓库）
# ---------------------------------------------------------------------------


def _pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _port_open(port: int, timeout: float = 0.15) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=timeout):
            return True
    except OSError:
        return False


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _quark_state_file(repo_root: Path) -> Path:
    return repo_root / ".quark_proxy.json"


class QuarkResticServer:
    """将夸克网盘目录树适配为标准 Restic REST v2 服务端。"""

    def __init__(self, client: QuarkNetdiskClient, remote_root: str) -> None:
        self.client = client
        self.remote_root = normalize_quark_remote_path(remote_root)
        self._lock = threading.RLock()
        self._bucket_fid: dict[str, str] = {}  # "" -> root_fid, "data" -> data_fid ...
        self._dir_cache: dict[str, dict[str, dict[str, Any]]] = {}  # bucket -> {name: {fid, size}}
        self._meta_bytes_cache: dict[tuple[str, str], bytes] = {}
        self.last_activity = time.monotonic()

    @staticmethod
    def _is_meta_bucket(bucket: str) -> bool:
        return bucket in ("", "keys", "index", "snapshots")

    @staticmethod
    def parse_restic_path(raw_path: str) -> tuple[str, str]:
        clean = urllib.parse.urlparse(raw_path).path
        parts = [p for p in clean.split("/") if p]
        if not parts:
            return "", ""
        if parts == ["config"]:
            return "", "config"
        if parts[0] in _RESTIC_SUBDIRS:
            if len(parts) == 1:
                return parts[0], ""
            return parts[0], parts[-1]
        return "", "/".join(parts)

    def _ensure_bucket_fid(self, bucket: str, *, create: bool = False) -> str | None:
        with self._lock:
            cached = self._bucket_fid.get(bucket)
            if cached:
                return cached

        root_fid = self._bucket_fid.get("")
        if not root_fid:
            if create:
                root_fid = self.client.ensure_dir_path(self.remote_root)
            else:
                root_fid = self._find_dir_path(self.remote_root)
            if not root_fid:
                return None
            with self._lock:
                self._bucket_fid[""] = root_fid

        if bucket == "":
            return root_fid

        entries = self.client.list_dir_by_fid(root_fid)
        for item in entries:
            is_dir = bool(item.get("dir")) or int(item.get("file_type") or 0) == 0
            if is_dir and str(item.get("file_name") or "") == bucket:
                fid = str(item.get("fid") or "")
                with self._lock:
                    self._bucket_fid[bucket] = fid
                return fid

        if create:
            fid = self.client.create_dir(root_fid, bucket)
            with self._lock:
                self._bucket_fid[bucket] = fid
            return fid
        return None

    def _find_dir_path(self, remote_dir: str) -> str | None:
        norm = normalize_quark_remote_path(remote_dir)
        segments = [seg for seg in norm.split("/") if seg]
        cur_fid = "0"
        for seg in segments:
            entries = self.client.list_dir_by_fid(cur_fid)
            matched = ""
            for item in entries:
                is_dir = bool(item.get("dir")) or int(item.get("file_type") or 0) == 0
                if is_dir and str(item.get("file_name") or "") == seg:
                    matched = str(item.get("fid") or "")
                    break
            if not matched:
                return None
            cur_fid = matched
        return cur_fid

    def init_repo_dirs(self) -> None:
        """初始化 Restic 远端仓库根目录及 5 个标准子目录。"""
        root_fid = self._ensure_bucket_fid("", create=True)
        if not root_fid:
            raise QuarkAPIError(f"无法创建夸克网盘仓库目录：{self.remote_root}")
        existing = self.client.list_dir_by_fid(root_fid)
        dir_map = {
            str(item.get("file_name") or ""): str(item.get("fid") or "")
            for item in existing
            if bool(item.get("dir")) or int(item.get("file_type") or 0) == 0
        }
        for sub in _RESTIC_SUBDIRS:
            if sub in dir_map:
                with self._lock:
                    self._bucket_fid[sub] = dir_map[sub]
            else:
                fid = self.client.create_dir(root_fid, sub)
                with self._lock:
                    self._bucket_fid[sub] = fid
        with self._lock:
            self._dir_cache.clear()

    def _list_bucket(self, bucket: str, *, force_refresh: bool = False) -> dict[str, dict[str, Any]]:
        if not force_refresh:
            with self._lock:
                if bucket in self._dir_cache:
                    return dict(self._dir_cache[bucket])
        bfid = self._ensure_bucket_fid(bucket, create=False)
        if not bfid:
            return {}
        raw_items = self.client.list_dir_by_fid(bfid)
        mapped: dict[str, dict[str, Any]] = {}
        for item in raw_items:
            is_dir = bool(item.get("dir")) or int(item.get("file_type") or 0) == 0
            if is_dir:
                continue
            name = str(item.get("file_name") or "")
            if not name:
                continue
            mapped[name] = {
                "fid": str(item.get("fid") or ""),
                "size": int(item.get("size") or 0),
            }
        with self._lock:
            self._dir_cache[bucket] = mapped
        return dict(mapped)

    def _lookup_file(self, bucket: str, name: str) -> dict[str, Any] | None:
        listing = self._list_bucket(bucket, force_refresh=False)
        if name in listing:
            return listing[name]
        listing = self._list_bucket(bucket, force_refresh=True)
        return listing.get(name)

    def warm_directory_caches(self) -> None:
        """后台预热仓库目录与轻量元数据缓存。"""
        try:
            self._list_bucket("", force_refresh=True)
            for b in ("keys", "index", "snapshots", "data"):
                self._list_bucket(b, force_refresh=True)
        except Exception:
            pass

    def create_http_server(self, host: str = "127.0.0.1", port: int = 0) -> ThreadingHTTPServer:
        parent = self

        class _Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, fmt: str, *args: Any) -> None:
                return

            def _send(
                self,
                status: int,
                body: bytes = b"",
                *,
                content_type: str = "application/octet-stream",
                extra_headers: list[tuple[str, str]] | None = None,
                is_head: bool = False,
            ) -> None:
                self.send_response(status)
                has_ct = False
                has_cl = False
                for k, v in extra_headers or []:
                    kl = k.lower()
                    if kl in ("transfer-encoding", "connection"):
                        continue
                    if kl == "content-type":
                        has_ct = True
                    if kl == "content-length":
                        has_cl = True
                    self.send_header(k, v)
                if not has_ct:
                    self.send_header("Content-Type", content_type)
                if not has_cl:
                    self.send_header("Content-Length", str(len(body)))
                self.send_header("Connection", "close")
                self.end_headers()
                if not is_head and body:
                    self.wfile.write(body)

            def _read_body(self) -> bytes:
                length = int(self.headers.get("Content-Length", "0") or "0")
                if length > 0:
                    return self.rfile.read(length)
                if self.headers.get("Transfer-Encoding", "").lower() == "chunked":
                    chunks: list[bytes] = []
                    while True:
                        line = self.rfile.readline().strip()
                        if not line:
                            break
                        sz = int(line.split(b";", 1)[0], 16)
                        if sz == 0:
                            self.rfile.readline()
                            break
                        chunks.append(self.rfile.read(sz))
                        self.rfile.readline()
                    return b"".join(chunks)
                return b""

            def _handle(self) -> None:
                parent.last_activity = time.monotonic()
                method = self.command
                parsed = urllib.parse.urlparse(self.path)
                if parsed.path == "/__pdm_health":
                    payload = json.dumps(
                        {"ok": True, "provider": "quark", "remote_root": parent.remote_root},
                        ensure_ascii=False,
                    ).encode("utf-8")
                    self._send(200, payload, content_type="application/json", is_head=(method == "HEAD"))
                    return

                try:
                    # 仓库初始化：POST /?create=true
                    if method == "POST" and parsed.path in ("", "/"):
                        qs = urllib.parse.parse_qs(parsed.query)
                        if qs.get("create") == ["true"]:
                            parent.init_repo_dirs()
                            self._send(200, b"")
                            return

                    bucket, name = parent.parse_restic_path(self.path)

                    # 列表请求：GET /<bucket>/
                    if method in ("GET", "HEAD") and bucket in _RESTIC_SUBDIRS and not name:
                        force = bucket == "locks"
                        listing = parent._list_bucket(bucket, force_refresh=force)
                        accept = self.headers.get("Accept", "")
                        if "vnd.x.restic.rest.v2" in accept:
                            arr = [{"name": k, "size": v["size"]} for k, v in sorted(listing.items())]
                            ct = "application/vnd.x.restic.rest.v2"
                        else:
                            arr = sorted(listing.keys())
                            ct = "application/json"
                        payload = json.dumps(arr).encode("utf-8")
                        self._send(200, payload, content_type=ct, is_head=(method == "HEAD"))
                        return

                    if not name:
                        self._send(404, b"not found", content_type="text/plain", is_head=(method == "HEAD"))
                        return

                    # HEAD 单文件
                    if method == "HEAD":
                        info = parent._lookup_file(bucket, name)
                        if info is None:
                            self._send(404, b"", is_head=True)
                            return
                        self._send(
                            200,
                            b"",
                            extra_headers=[("Content-Length", str(info["size"]))],
                            is_head=True,
                        )
                        return

                    # GET 单文件（元数据走缓存，/data 与 /locks 绝不缓存字节）
                    if method == "GET":
                        range_hdr = self.headers.get("Range")
                        if parent._is_meta_bucket(bucket) and not range_hdr:
                            with parent._lock:
                                hit = parent._meta_bytes_cache.get((bucket, name))
                            if hit is not None:
                                self._send(200, hit)
                                return

                        info = parent._lookup_file(bucket, name)
                        if info is None or not info.get("fid"):
                            self._send(404, b"not found", content_type="text/plain")
                            return

                        status, resp_hdrs, body = parent.client.download_by_fid(
                            info["fid"],
                            range_header=range_hdr,
                        )
                        if status == 200 and parent._is_meta_bucket(bucket) and not range_hdr:
                            with parent._lock:
                                parent._meta_bytes_cache[(bucket, name)] = body
                        fwd_hdrs = [
                            (k, v)
                            for k, v in resp_hdrs
                            if k.lower() in ("content-range", "accept-ranges", "content-type")
                        ]
                        self._send(status, body, extra_headers=fwd_hdrs)
                        return

                    # POST / PUT 上传单文件（仅查内存缓存去重，绝不对内容寻址新文件发起多余 file/sort 全目录回源）
                    if method in ("POST", "PUT"):
                        req_body = self._read_body()
                        bfid = parent._ensure_bucket_fid(bucket, create=True)
                        if not bfid:
                            raise QuarkAPIError(f"无法定位夸克目录：{bucket}")
                        with parent._lock:
                            existing = (parent._dir_cache.get(bucket) or {}).get(name)
                        existing_fid = str(existing.get("fid") or "") if existing else None
                        created = parent.client.upload_bytes_to_dir(
                            bfid,
                            name,
                            req_body,
                            existing_fid=existing_fid,
                        )
                        fid = str(created.get("fid") or "")
                        # A snapshot is the publication point for other readers.
                        if bucket == "snapshots" or not fid:
                            fid = parent.client.wait_until_listed(bfid, name, fid, len(req_body))
                        with parent._lock:
                            if bucket in parent._dir_cache:
                                parent._dir_cache[bucket][name] = {"fid": fid, "size": len(req_body)}
                            if parent._is_meta_bucket(bucket):
                                parent._meta_bytes_cache[(bucket, name)] = req_body
                        self._send(200, b"")
                        return

                    # DELETE 删除单文件（优先命中内存缓存，避免删锁时多余回源）
                    if method == "DELETE":
                        with parent._lock:
                            info = (parent._dir_cache.get(bucket) or {}).get(name)
                        if info is None:
                            info = parent._lookup_file(bucket, name)
                        if info and info.get("fid"):
                            parent.client.delete_fids([str(info["fid"])])
                        with parent._lock:
                            if bucket in parent._dir_cache:
                                parent._dir_cache[bucket].pop(name, None)
                            parent._meta_bytes_cache.pop((bucket, name), None)
                        self._send(200, b"")
                        return

                    self._send(405, b"method not allowed", content_type="text/plain")
                except ConnectionError as exc:
                    self._send(502, str(exc).encode("utf-8"), content_type="text/plain", is_head=(method == "HEAD"))
                except QuarkAPIError as exc:
                    code = 401 if (exc.code in _AUTH_ERROR_CODES or exc.status_code == 401) else 502
                    self._send(code, str(exc).encode("utf-8"), content_type="text/plain", is_head=(method == "HEAD"))
                except Exception as exc:
                    self._send(500, str(exc).encode("utf-8"), content_type="text/plain", is_head=(method == "HEAD"))

            do_GET = do_HEAD = do_POST = do_PUT = do_DELETE = _handle

        httpd = ThreadingHTTPServer((host, port), _Handler)
        httpd.daemon_threads = True
        return httpd


def _serve_quark_proxy_daemon(
    auth_path: Path,
    remote_root: str,
    state_path: Path,
    *,
    slice_size: int = DEFAULT_SLICE_SIZE,
    upload_concurrency: int = DEFAULT_UPLOAD_CONCURRENCY,
) -> None:
    client = QuarkNetdiskClient(
        auth_path,
        slice_size=slice_size,
        upload_concurrency=upload_concurrency,
    )
    server_adapter = QuarkResticServer(client, remote_root)
    port = _pick_free_port()
    httpd = server_adapter.create_http_server("127.0.0.1", port)

    def _cleanup() -> None:
        try:
            if state_path.is_file():
                data = json.loads(state_path.read_text(encoding="utf-8"))
                if int(data.get("pid", -1)) == os.getpid():
                    state_path.unlink(missing_ok=True)
        except Exception:
            pass

    atexit.register(_cleanup)

    def _on_signal(_signum: int, _frame: Any) -> None:
        threading.Thread(target=httpd.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, _on_signal)
    signal.signal(signal.SIGINT, _on_signal)

    state_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_state = state_path.with_suffix(".json.tmp")
    tmp_state.write_text(
        json.dumps(
            {
                "pid": os.getpid(),
                "port": port,
                "remote_root": server_adapter.remote_root,
                "auth_file": str(auth_path),
                "generation": load_auth_credentials(auth_path).get("generation"),
                "started_at": time.time(),
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    tmp_state.replace(state_path)

    def _watchdog() -> None:
        while True:
            time.sleep(5)
            if time.monotonic() - server_adapter.last_activity > IDLE_TIMEOUT_SECONDS:
                httpd.shutdown()
                return

    threading.Thread(target=_watchdog, daemon=True).start()
    threading.Thread(target=server_adapter.warm_directory_caches, daemon=True).start()
    try:
        httpd.serve_forever()
    finally:
        httpd.server_close()
        _cleanup()


def ensure_quark_proxy(
    auth_path: Path,
    remote_root: str,
    repo_root: Path,
    *,
    slice_size: int = DEFAULT_SLICE_SIZE,
    upload_concurrency: int = DEFAULT_UPLOAD_CONCURRENCY,
    wait_seconds: float = 8.0,
) -> str | None:
    """确保指向夸克网盘远端目录的本机 Restic REST 适配代理正在运行，返回 `rest:http://127.0.0.1:<port>/`。"""
    # Unix PID probes and termination are unsafe on Windows.
    if os.name == "nt":
        return None
    sp = _quark_state_file(repo_root)
    norm_root = normalize_quark_remote_path(remote_root)
    repo_root.mkdir(parents=True, exist_ok=True)
    lock_path = repo_root / ".quark_proxy.lock"
    with exclusive_lock(lock_path):
        if sp.is_file():
            try:
                data = json.loads(sp.read_text(encoding="utf-8"))
                pid = int(data.get("pid", -1))
                port = int(data.get("port", 0))
                if (
                    data.get("remote_root") == norm_root
                    and data.get("auth_file") == str(auth_path)
                    and data.get("generation") == load_auth_credentials(auth_path).get("generation")
                    and _pid_alive(pid)
                    and port > 0
                    and _port_open(port, timeout=0.15)
                ):
                    return f"rest:http://127.0.0.1:{port}/"
                if _pid_alive(pid):
                    try:
                        os.kill(pid, signal.SIGTERM)
                    except OSError:
                        pass
            except Exception:
                pass

        proc_env = dict(os.environ)
        proc_env["PYTHONDONTWRITEBYTECODE"] = "1"
        cmd = [
            sys.executable,
            "-B",
            str(Path(__file__).resolve()),
            "serve-proxy",
            "--auth-file",
            str(auth_path),
            "--remote-root",
            norm_root,
            "--state-file",
            str(sp),
            "--slice-size",
            str(slice_size),
            "--upload-concurrency",
            str(upload_concurrency),
        ]
        # 在 macOS 上通过 taskpolicy -b + nice -n 15 锁定能效核运行后台代理
        if sys.platform == "darwin" and Path("/usr/sbin/taskpolicy").is_file():
            cmd = ["/usr/sbin/taskpolicy", "-b", "/usr/bin/nice", "-n", "15", *cmd]

        try:
            subprocess.Popen(
                cmd,
                env=proc_env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        except OSError:
            return None

        deadline = time.monotonic() + wait_seconds
        while time.monotonic() < deadline:
            if sp.is_file():
                try:
                    data = json.loads(sp.read_text(encoding="utf-8"))
                    pid = int(data.get("pid", -1))
                    port = int(data.get("port", 0))
                    if (
                        data.get("remote_root") == norm_root
                        and _pid_alive(pid)
                        and port > 0
                        and _port_open(port, timeout=0.15)
                    ):
                        return f"rest:http://127.0.0.1:{port}/"
                except Exception:
                    pass
            time.sleep(0.08)
    return None


def configure_quark_cookie(
    auth_path: Path,
    cookie: str,
    *,
    verify: bool = True,
) -> dict[str, Any]:
    """保存并校验夸克网盘 Cookie，返回脱敏后的账号与容量信息。"""
    cleaned = _normalize_cookie_string(cookie)
    if not cleaned:
        return {"ok": False, "reason": "empty_cookie", "message": "Cookie 不能为空，请从浏览器复制 pan.quark.cn 的完整 Cookie。"}

    if not verify:
        return dict(ok=False,verified=False,message="请先校验，现有账户未改动。")
    auth_path.parent.mkdir(parents=True,exist_ok=True)
    previous = load_auth_credentials(auth_path)
    with tempfile.TemporaryDirectory(dir=auth_path.parent,prefix=".verify-") as scratch:
        candidate = Path(scratch) / "candidate.json"
        save_auth_credentials(candidate, {"cookie":cleaned, "generation":os.urandom(16).hex()})
        client = QuarkNetdiskClient(candidate, timeout=12)
        try:
            acct = client.get_account_info()
            member = client.get_member_info()
            if not acct or not member:
                raise ValueError("无法确认账户")
            save_auth_credentials(candidate, dict(
                nickname=str(acct.get("nickname") or "夸克用户"),
                member_type=str(member.get("member_type") or "NORMAL"),
                total_bytes=int(member.get("total_capacity") or 0),
                used_bytes=int(member.get("use_capacity") or 0),
                verified=True))
            with _auth_lock(auth_path):
                if previous != load_auth_credentials(auth_path):
                    return dict(ok=False,verified=False,message="授权已发生变化，请重试。")
                candidate.replace(auth_path)
            return dict(ok=True,**public_auth_status(auth_path),message="已验证并保存夸克账户。")
        except Exception:
            return dict(ok=False,verified=False,reason="quark_cookie_invalid",
                        message="验证失败，请检查网络与 Cookie 有效期。原授权未改动。")
        finally:
            client.close()


def main() -> None:
    import argparse

    parser = argparse.ArgumentParser(description="PDM M8 夸克网盘纯 Python 驱动与本机 Restic REST 适配代理")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_serve = sub.add_parser("serve-proxy")
    p_serve.add_argument("--auth-file", required=True)
    p_serve.add_argument("--remote-root", required=True)
    p_serve.add_argument("--state-file", required=True)
    p_serve.add_argument("--slice-size", type=int, default=DEFAULT_SLICE_SIZE)
    p_serve.add_argument("--upload-concurrency", type=int, default=DEFAULT_UPLOAD_CONCURRENCY)

    args = parser.parse_args()
    if args.cmd == "serve-proxy":
        _serve_quark_proxy_daemon(
            Path(args.auth_file),
            args.remote_root,
            Path(args.state_file),
            slice_size=args.slice_size,
            upload_concurrency=args.upload_concurrency,
        )


if __name__ == "__main__":
    main()
