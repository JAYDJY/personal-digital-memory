#!/usr/bin/env python3
"""M7-4 百度网盘开放平台 OpenAPI 驱动 + 本机 Restic REST 适配代理（纯 Python 标准库）。

核心设计原则：
1. 零第三方依赖：纯 Python 标准库实现百度网盘 OAuth 2.0 授权/刷新、分片上传（precreate → superfile2 → create）、
   文件列表、dlink 下载（完整支持 HTTP Range 局部读取）与删除；
2. 严守安全红线：AppKey / SecretKey / access_token / refresh_token 仅存放在运行期 0600 独立 JSON 文件
   （`baidu_oauth.json`，与 `demo.db` 同目录），绝不写入 SQLite、日志或 Git 仓库；
3. 本机 Restic REST v2 适配代理（127.0.0.1）：
   - 对 Restic 暴露标准 `rest:http://127.0.0.1:<port>/` 仓库接口，100% 复用现有 Restic 客户端加密、分块去重、
     冷热分层、校验与按需取回链路；
   - 目录与元数据（/config、/keys/*、/index/*、/snapshots/*）内存缓存，`/data/*` 与 `/locks/*` 绝不缓存字节内容，
     保证每次冷数据取回与 SHA-256 校验均 100% 真实从百度网盘下载；
   - 写操作实时失效受影响缓存；连续 30 分钟无请求自动退出，零僵尸进程。
"""

from __future__ import annotations

import atexit
from concurrent.futures import ThreadPoolExecutor, as_completed
from bundled_tools import read_private, save_windows_private
from platform_support import data_directory, exclusive_lock
import hashlib
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import signal
import socket
import subprocess
import sys
import threading
import time
from typing import Any
import urllib.error
import urllib.parse
import urllib.request
import uuid

BAIDU_AUTHORIZE_URL = "https://openapi.baidu.com/oauth/2.0/authorize"
BAIDU_TOKEN_URL = "https://openapi.baidu.com/oauth/2.0/token"
BAIDU_PAN_API_BASE = "https://pan.baidu.com"
BAIDU_UPLOAD_BASE = "https://d.pcs.baidu.com"
BAIDU_USER_AGENT = "pan.baidu.com"

DEFAULT_APP_NAME = "个人数字记忆"
DEFAULT_REDIRECT_URI = "http://127.0.0.1:18767/callback"
DEFAULT_OAUTH_PORT = 18767
DEFAULT_SLICE_SIZE = 4 * 1024 * 1024  # 4 MB（百度网盘普通账号官方标准分片大小）
DEFAULT_UPLOAD_CONCURRENCY = 4  # M7-4 真机实测最优解：12MB 上传 1.76s (6.83 MB/s)，较单线程提速 2.26x
IDLE_TIMEOUT_SECONDS = 1800

_RESTIC_SUBDIRS: tuple[str, ...] = ("data", "index", "keys", "locks", "snapshots")
_TRANSIENT_ERRNOS: frozenset[int] = frozenset({-1, 10, 429, 31034, 31066, 31299})
_TOKEN_EXPIRED_ERRNOS: frozenset[int] = frozenset({-6, 110, 111})


def _mask_secret(text: str, secrets: list[str] | None = None) -> str:
    cleaned = str(text or "").strip()
    for sec in secrets or []:
        if sec and len(sec) >= 4:
            cleaned = cleaned.replace(sec, "***REDACTED***")
    cleaned = re.sub(
        r"(?i)(access_token|refresh_token|client_secret|secret_key|password|token)\s*[:=]\s*[^\s,&;\"']+",
        r"\1=***REDACTED***",
        cleaned,
    )
    return cleaned[-800:]


def resolve_oauth_file(repo_root: Path | None = None, db_path: Path | None = None) -> Path:
    """定位运行期百度网盘 OAuth 凭据文件（0600 权限，绝不入 SQLite 或 Git）。"""
    env_override = os.environ.get("PDM_BAIDU_OAUTH_FILE", "").strip()
    if env_override:
        return Path(os.path.expanduser(env_override)).resolve()
    if db_path is not None:
        return (Path(os.path.expanduser(os.fspath(db_path))).resolve().parent / "baidu_oauth.json")
    if repo_root is not None:
        rr = Path(os.path.expanduser(os.fspath(repo_root))).resolve()
        cand = rr.parent / "baidu_oauth.json"
        if cand.is_file() or rr.name == "version_repo":
            return cand
        return rr / "baidu_oauth.json"
    return data_directory() / "baidu_oauth.json"


def load_oauth_credentials(oauth_path: Path) -> dict[str, Any]:
    """读取本机百度网盘 OAuth 凭据文件（不存在时返回空模板）。"""
    base: dict[str, Any] = {
        "app_id": "",
        "app_key": "",
        "secret_key": "",
        "app_name": DEFAULT_APP_NAME,
        "redirect_uri": DEFAULT_REDIRECT_URI,
        "access_token": "",
        "refresh_token": "",
        "expires_at": 0,
        "baidu_name": "",
        "vip_type": 0,
    }
    if not oauth_path.is_file():
        return base
    try:
        raw = json.loads(read_private(oauth_path))
        if isinstance(raw, dict):
            base.update(raw)
    except (OSError, json.JSONDecodeError):
        pass
    return base


def save_oauth_credentials(oauth_path: Path, data: dict[str, Any]) -> dict[str, Any]:
    """原子保存百度网盘 OAuth 凭据文件并强制设置 0600 权限。"""
    if os.name == "nt" and not os.environ.get("PDM_WINDOWS_STORAGE"):
        raise NotImplementedError("Windows 凭据保护尚未启用，拒绝明文保存")
    current = load_oauth_credentials(oauth_path)
    for k in (
        "app_id",
        "app_key",
        "secret_key",
        "app_name",
        "redirect_uri",
        "access_token",
        "refresh_token",
        "expires_at",
        "baidu_name",
        "vip_type",
    ):
        if k in data and data[k] is not None:
            current[k] = data[k]
    if os.name == "nt":
        save_windows_private(oauth_path, json.dumps(current, ensure_ascii=False))
        return current
    oauth_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = oauth_path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(current, ensure_ascii=False, indent=2), encoding="utf-8")
    os.chmod(tmp, 0o600)
    tmp.replace(oauth_path)
    os.chmod(oauth_path, 0o600)
    return current


def public_oauth_status(oauth_path: Path) -> dict[str, Any]:
    """返回可安全回传给前端/日志的脱敏授权状态（绝不泄漏 SecretKey 或 Token）。"""
    creds = load_oauth_credentials(oauth_path)
    has_app = bool(str(creds.get("app_key") or "").strip() and str(creds.get("secret_key") or "").strip())
    has_token = bool(str(creds.get("access_token") or "").strip())
    expires_at = int(creds.get("expires_at") or 0)
    now = int(time.time())
    return {
        "has_app_credentials": has_app,
        "authorized": has_token,
        "token_expired": bool(has_token and expires_at > 0 and now >= expires_at),
        "expires_at": expires_at,
        "app_name": str(creds.get("app_name") or DEFAULT_APP_NAME),
        "app_key_preview": (str(creds.get("app_key") or "")[:6] + "…") if creds.get("app_key") else "",
        "redirect_uri": str(creds.get("redirect_uri") or DEFAULT_REDIRECT_URI),
        "baidu_name": str(creds.get("baidu_name") or ""),
        "vip_type": int(creds.get("vip_type") or 0),
        "oauth_file": str(oauth_path),
    }


def normalize_baidu_remote_path(remote_path: str | None, app_name: str = DEFAULT_APP_NAME) -> str:
    """将用户输入的远端路径规范化到百度网盘应用专属目录 `/apps/<app_name>/...` 下。"""
    app_prefix = f"/apps/{(app_name or DEFAULT_APP_NAME).strip('/')}"
    raw = str(remote_path or "").strip()
    if not raw:
        return f"{app_prefix}/restic_repo"
    if not raw.startswith("/"):
        raw = "/" + raw
    # 如果用户已经填写了 /apps/<app_name>/...，直接保留
    if raw == app_prefix or raw.startswith(app_prefix + "/"):
        return raw.rstrip("/")
    # 兼容从 Google Drive 切换过来时的默认路径 PersonalDigitalMemory/restic_repo
    return f"{app_prefix}/{raw.lstrip('/')}".rstrip("/")


def build_authorize_url(app_key: str, redirect_uri: str = DEFAULT_REDIRECT_URI) -> str:
    params = urllib.parse.urlencode(
        {
            "response_type": "code",
            "client_id": app_key.strip(),
            "redirect_uri": redirect_uri.strip() or DEFAULT_REDIRECT_URI,
            "scope": "basic,netdisk",
            "display": "page",
        }
    )
    return f"{BAIDU_AUTHORIZE_URL}?{params}"


def _build_direct_opener() -> urllib.request.OpenerDirector:
    """百度网盘为国内直连服务，默认绕过本机 HTTP 代理避免 Clash 分流抖动，支持环境变量覆写。"""
    if os.environ.get("PDM_BAIDU_USE_SYSTEM_PROXY") == "1":
        return urllib.request.build_opener()
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


class BaiduAPIError(RuntimeError):
    def __init__(self, message: str, errno: int | None = None, status_code: int | None = None):
        super().__init__(message)
        self.errno = errno
        self.status_code = status_code


class BaiduNetdiskClient:
    """百度网盘开放平台纯标准库客户端（支持自动续期、4 MB 分片并发上传、Range 下载与退避重试）。"""

    def __init__(
        self,
        oauth_path: Path,
        *,
        slice_size: int = DEFAULT_SLICE_SIZE,
        upload_concurrency: int = DEFAULT_UPLOAD_CONCURRENCY,
        timeout: int = 60,
        api_base: str = BAIDU_PAN_API_BASE,
        upload_base: str = BAIDU_UPLOAD_BASE,
        token_url: str = BAIDU_TOKEN_URL,
    ) -> None:
        self.oauth_path = Path(oauth_path)
        self.slice_size = max(256 * 1024, int(slice_size))
        self.upload_concurrency = max(1, min(int(upload_concurrency), 8))
        self.timeout = max(10, int(timeout))
        self.api_base = api_base.rstrip("/")
        self.upload_base = upload_base.rstrip("/")
        self.token_url = token_url
        self._lock = threading.Lock()
        self._opener = _build_direct_opener()
        self._creds = load_oauth_credentials(self.oauth_path)
        # fs_id -> (dlink, expires_at_monotonic)，百度 dlink 有效期 8h，本地缓存 30 分钟省去重复 filemetas 往返
        self._dlink_cache: dict[int, tuple[str, float]] = {}

    @property
    def app_name(self) -> str:
        return str(self._creds.get("app_name") or DEFAULT_APP_NAME)

    def _secrets(self) -> list[str]:
        return [
            str(self._creds.get("secret_key") or ""),
            str(self._creds.get("access_token") or ""),
            str(self._creds.get("refresh_token") or ""),
        ]

    def reload_credentials(self) -> dict[str, Any]:
        with self._lock:
            self._creds = load_oauth_credentials(self.oauth_path)
            return dict(self._creds)

    def _http_json(
        self,
        url: str,
        *,
        method: str = "GET",
        data: bytes | None = None,
        headers: dict[str, str] | None = None,
        timeout: int | None = None,
    ) -> dict[str, Any]:
        hdrs = {"User-Agent": BAIDU_USER_AGENT}
        if headers:
            hdrs.update(headers)
        req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
        try:
            with self._opener.open(req, timeout=timeout or self.timeout) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
                return json.loads(raw) if raw.strip() else {}
        except urllib.error.HTTPError as exc:
            body = ""
            try:
                body = exc.read().decode("utf-8", errors="replace")
            except Exception:
                pass
            parsed: dict[str, Any] = {}
            try:
                parsed = json.loads(body) if body.strip() else {}
            except json.JSONDecodeError:
                pass
            errno = parsed.get("errno")
            msg = parsed.get("errmsg") or parsed.get("error_description") or body or str(exc)
            raise BaiduAPIError(
                _mask_secret(f"HTTP {exc.code} (errno={errno}): {msg}", self._secrets()),
                errno=int(errno) if isinstance(errno, int) else None,
                status_code=exc.code,
            ) from exc
        except (urllib.error.URLError, socket.timeout, TimeoutError, OSError) as exc:
            raise ConnectionError(_mask_secret(f"百度网盘网络请求失败：{exc}", self._secrets())) from exc

    def exchange_code_for_token(
        self,
        code: str,
        *,
        app_key: str | None = None,
        secret_key: str | None = None,
        redirect_uri: str | None = None,
    ) -> dict[str, Any]:
        """用 OAuth 授权码换取 access_token / refresh_token 并安全落盘。"""
        self.reload_credentials()
        ak = (app_key or str(self._creds.get("app_key") or "")).strip()
        sk = (secret_key or str(self._creds.get("secret_key") or "")).strip()
        ru = (redirect_uri or str(self._creds.get("redirect_uri") or DEFAULT_REDIRECT_URI)).strip()
        if not ak or not sk:
            raise ValueError("缺少百度网盘 AppKey 或 SecretKey，无法换取授权令牌。")
        params = urllib.parse.urlencode(
            {
                "grant_type": "authorization_code",
                "code": code.strip(),
                "client_id": ak,
                "client_secret": sk,
                "redirect_uri": ru,
            }
        )
        res = self._http_json(f"{self.token_url}?{params}")
        if not res.get("access_token"):
            err = res.get("error_description") or res.get("error") or str(res)
            raise BaiduAPIError(_mask_secret(f"换取百度网盘 Token 失败：{err}", [sk]))
        expires_in = int(res.get("expires_in") or 2592000)
        saved = save_oauth_credentials(
            self.oauth_path,
            {
                "app_key": ak,
                "secret_key": sk,
                "redirect_uri": ru,
                "access_token": str(res["access_token"]),
                "refresh_token": str(res.get("refresh_token") or ""),
                "expires_at": int(time.time()) + expires_in,
            },
        )
        with self._lock:
            self._creds = saved
        # 顺手拉取用户名和会员等级（失败不影响授权结果）
        try:
            uinfo = self.get_user_info()
            save_oauth_credentials(
                self.oauth_path,
                {
                    "baidu_name": str(uinfo.get("baidu_name") or uinfo.get("netdisk_name") or ""),
                    "vip_type": int(uinfo.get("vip_type") or 0),
                },
            )
            self.reload_credentials()
        except Exception:
            pass
        return public_oauth_status(self.oauth_path)

    def refresh_access_token(self) -> str:
        """使用 refresh_token 自动续期 access_token。"""
        with self._lock:
            self._creds = load_oauth_credentials(self.oauth_path)
            ak = str(self._creds.get("app_key") or "").strip()
            sk = str(self._creds.get("secret_key") or "").strip()
            rt = str(self._creds.get("refresh_token") or "").strip()
            if not (ak and sk and rt):
                raise BaiduAPIError("百度网盘授权已过期且缺少 refresh_token，请重新点击「一键授权百度网盘」。", errno=-6)
            params = urllib.parse.urlencode(
                {
                    "grant_type": "refresh_token",
                    "refresh_token": rt,
                    "client_id": ak,
                    "client_secret": sk,
                }
            )
            res = self._http_json(f"{self.token_url}?{params}")
            if not res.get("access_token"):
                err = res.get("error_description") or res.get("error") or str(res)
                raise BaiduAPIError(_mask_secret(f"刷新百度网盘 Token 失败：{err}", [sk, rt]), errno=-6)
            expires_in = int(res.get("expires_in") or 2592000)
            self._creds = save_oauth_credentials(
                self.oauth_path,
                {
                    "access_token": str(res["access_token"]),
                    "refresh_token": str(res.get("refresh_token") or rt),
                    "expires_at": int(time.time()) + expires_in,
                },
            )
            return str(self._creds["access_token"])

    def get_valid_token(self) -> str:
        with self._lock:
            token = str(self._creds.get("access_token") or "").strip()
            expires_at = int(self._creds.get("expires_at") or 0)
            has_refresh = bool(str(self._creds.get("refresh_token") or "").strip())
        if not token:
            self.reload_credentials()
            token = str(self._creds.get("access_token") or "").strip()
            expires_at = int(self._creds.get("expires_at") or 0)
            has_refresh = bool(str(self._creds.get("refresh_token") or "").strip())
        if not token:
            raise BaiduAPIError("尚未授权百度网盘，请先点击「一键授权百度网盘」完成扫码登录。", errno=-6)
        if expires_at > 0 and time.time() >= (expires_at - 3600) and has_refresh:
            return self.refresh_access_token()
        return token

    def _call_pan_api(
        self,
        endpoint: str,
        *,
        params: dict[str, Any] | None = None,
        method: str = "GET",
        form_data: dict[str, Any] | None = None,
        base_url: str | None = None,
        raw_body: bytes | None = None,
        headers: dict[str, str] | None = None,
        allow_errnos: frozenset[int] = frozenset(),
        max_retries: int = 4,
    ) -> dict[str, Any]:
        """统一调用百度网盘接口（自带 Token 自动续期与限流/网络指数退避重试）。"""
        refreshed = False
        last_exc: Exception | None = None
        for attempt in range(max_retries):
            token = self.get_valid_token()
            q = dict(params or {})
            q["access_token"] = token
            url = f"{(base_url or self.api_base).rstrip('/')}{endpoint}?{urllib.parse.urlencode(q)}"
            body = raw_body
            hdrs = dict(headers or {})
            if form_data is not None and body is None:
                body = urllib.parse.urlencode(form_data).encode("utf-8")
                hdrs.setdefault("Content-Type", "application/x-www-form-urlencoded")

            try:
                res = self._http_json(url, method=method, data=body, headers=hdrs)
            except BaiduAPIError as exc:
                last_exc = exc
                if exc.errno in _TOKEN_EXPIRED_ERRNOS and not refreshed:
                    refreshed = True
                    self.refresh_access_token()
                    continue
                if exc.status_code in (429, 500, 502, 503, 504) or exc.errno in _TRANSIENT_ERRNOS:
                    time.sleep(min(0.4 * (2 ** attempt), 6.0))
                    continue
                raise
            except ConnectionError as exc:
                last_exc = exc
                if attempt + 1 < max_retries:
                    time.sleep(min(0.4 * (2 ** attempt), 6.0))
                    continue
                raise

            errno = res.get("errno", 0)
            if isinstance(errno, int) and errno != 0:
                if errno in allow_errnos:
                    return res
                if errno in _TOKEN_EXPIRED_ERRNOS and not refreshed:
                    refreshed = True
                    self.refresh_access_token()
                    continue
                if errno in _TRANSIENT_ERRNOS and attempt + 1 < max_retries:
                    time.sleep(min(0.5 * (2 ** attempt), 6.0))
                    continue
                raise BaiduAPIError(
                    _mask_secret(f"百度网盘接口返回错误 errno={errno}: {res.get('errmsg') or res}", self._secrets()),
                    errno=errno,
                )
            return res

        if last_exc is not None:
            raise last_exc
        raise BaiduAPIError("百度网盘接口重试耗尽")

    def get_user_info(self) -> dict[str, Any]:
        return self._call_pan_api("/rest/2.0/xpan/nas", params={"method": "uinfo"})

    def get_quota(self) -> dict[str, Any]:
        return self._call_pan_api("/api/quota", params={"checkfree": 1, "checkexpire": 1})

    def list_dir(self, remote_dir: str) -> list[dict[str, Any]]:
        """分页列出指定目录下的全部条目（目录不存在时返回空列表）。"""
        d = "/" + remote_dir.strip("/")
        items: list[dict[str, Any]] = []
        start = 0
        limit = 1000
        while True:
            res = self._call_pan_api(
                "/rest/2.0/xpan/file",
                params={"method": "list", "dir": d, "order": "name", "start": start, "limit": limit},
                allow_errnos=frozenset({-9}),
            )
            if res.get("errno") == -9:
                return []
            batch = res.get("list") or []
            if not isinstance(batch, list) or not batch:
                break
            items.extend(batch)
            if len(batch) < limit:
                break
            start += len(batch)
        return items

    def ensure_dir(self, remote_dir: str) -> None:
        """创建远端目录（已存在时自动忽略 errno=-8）。"""
        d = "/" + remote_dir.strip("/")
        self._call_pan_api(
            "/rest/2.0/xpan/file",
            params={"method": "create"},
            method="POST",
            form_data={"path": d, "isdir": "1", "rtype": "0"},
            allow_errnos=frozenset({-8}),
        )

    def _upload_single_slice(self, remote_path: str, uploadid: str, partseq: int, chunk: bytes) -> str:
        boundary = f"----PDMBaiduBoundary{uuid.uuid4().hex}"
        body = (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="file"; filename="part_{partseq}"\r\n'
            f"Content-Type: application/octet-stream\r\n\r\n"
        ).encode("utf-8") + chunk + f"\r\n--{boundary}--\r\n".encode("utf-8")
        res = self._call_pan_api(
            "/rest/2.0/pcs/superfile2",
            params={
                "method": "upload",
                "type": "tmpfile",
                "path": remote_path,
                "uploadid": uploadid,
                "partseq": str(partseq),
            },
            method="POST",
            base_url=self.upload_base,
            raw_body=body,
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
        )
        return str(res.get("md5") or "")

    def upload_bytes(self, remote_path: str, payload: bytes) -> dict[str, Any]:
        """三步分片上传文件到百度网盘（precreate → superfile2 并发分片 → create，支持秒传与覆写）。"""
        rpath = "/" + remote_path.strip("/")
        total_size = len(payload)
        chunks: list[bytes] = []
        if total_size == 0:
            chunks = [b""]
        else:
            for offset in range(0, total_size, self.slice_size):
                chunks.append(payload[offset : offset + self.slice_size])
        block_md5s = [hashlib.md5(c).hexdigest() for c in chunks]
        block_list_json = json.dumps(block_md5s)

        pre = self._call_pan_api(
            "/rest/2.0/xpan/file",
            params={"method": "precreate"},
            method="POST",
            form_data={
                "path": rpath,
                "size": str(total_size),
                "isdir": "0",
                "autoinit": "1",
                "rtype": "3",
                "block_list": block_list_json,
            },
        )
        # return_type == 2 表示秒传已直接落盘
        if int(pre.get("return_type") or 1) == 2 and isinstance(pre.get("info"), dict):
            return pre["info"]

        uploadid = str(pre.get("uploadid") or "")
        if not uploadid:
            raise BaiduAPIError(f"precreate 未返回有效 uploadid：{pre}")

        need_parts = pre.get("block_list")
        if not isinstance(need_parts, list) or not need_parts:
            need_parts = list(range(len(chunks)))

        if len(need_parts) == 1 or self.upload_concurrency <= 1:
            for seq in need_parts:
                idx = int(seq)
                self._upload_single_slice(rpath, uploadid, idx, chunks[idx])
        else:
            workers = min(self.upload_concurrency, len(need_parts))
            with ThreadPoolExecutor(max_workers=workers) as pool:
                futs = {
                    pool.submit(self._upload_single_slice, rpath, uploadid, int(seq), chunks[int(seq)]): int(seq)
                    for seq in need_parts
                }
                for fut in as_completed(futs):
                    fut.result()

        created = self._call_pan_api(
            "/rest/2.0/xpan/file",
            params={"method": "create"},
            method="POST",
            form_data={
                "path": rpath,
                "size": str(total_size),
                "isdir": "0",
                "rtype": "3",
                "uploadid": uploadid,
                "block_list": block_list_json,
            },
        )
        return created

    def get_dlink(self, fs_id: int, *, force_refresh: bool = False) -> str:
        fid = int(fs_id)
        now = time.monotonic()
        if not force_refresh:
            with self._lock:
                hit = self._dlink_cache.get(fid)
                if hit is not None and now < hit[1]:
                    return hit[0]
        res = self._call_pan_api(
            "/rest/2.0/xpan/multimedia",
            params={"method": "filemetas", "fsids": json.dumps([fid]), "dlink": "1"},
        )
        lst = res.get("list") or []
        if not lst or not isinstance(lst[0], dict) or not lst[0].get("dlink"):
            raise BaiduAPIError(f"未能获取 fs_id={fid} 的下载链接 dlink")
        dlink = str(lst[0]["dlink"])
        with self._lock:
            self._dlink_cache[fid] = (dlink, now + 1800.0)
        return dlink

    def download_by_fsid(
        self,
        fs_id: int,
        *,
        range_header: str | None = None,
        max_retries: int = 3,
    ) -> tuple[int, list[tuple[str, str]], bytes]:
        """通过 dlink 下载文件字节（完整透传 Range 请求，支持 200 / 206，命中 403 自动刷新 dlink 缓存）。"""
        last_exc: Exception | None = None
        for attempt in range(max_retries):
            dlink = self.get_dlink(fs_id, force_refresh=(attempt > 0))
            token = self.get_valid_token()
            sep = "&" if "?" in dlink else "?"
            url = f"{dlink}{sep}access_token={urllib.parse.quote(token)}"
            hdrs = {"User-Agent": BAIDU_USER_AGENT}
            if range_header:
                hdrs["Range"] = range_header
            req = urllib.request.Request(url, headers=hdrs, method="GET")
            try:
                with self._opener.open(req, timeout=max(self.timeout, 120)) as resp:
                    status = int(getattr(resp, "status", 200))
                    body = resp.read()
                    resp_headers = list(resp.headers.items())
                    return status, resp_headers, body
            except urllib.error.HTTPError as exc:
                last_exc = exc
                if exc.code in (403, 404, 410):
                    with self._lock:
                        self._dlink_cache.pop(int(fs_id), None)
                if exc.code in (403, 404, 410, 429, 500, 502, 503, 504) and attempt + 1 < max_retries:
                    time.sleep(min(0.4 * (2 ** attempt), 4.0))
                    continue
                raise BaiduAPIError(f"百度网盘下载失败 HTTP {exc.code}", status_code=exc.code) from exc
            except (urllib.error.URLError, socket.timeout, TimeoutError, OSError) as exc:
                last_exc = exc
                if attempt + 1 < max_retries:
                    time.sleep(min(0.5 * (2 ** attempt), 4.0))
                    continue
                raise ConnectionError(_mask_secret(f"百度网盘下载网络中断：{exc}", self._secrets())) from exc
        raise ConnectionError(f"百度网盘下载重试失败：{last_exc}")

    def delete_path(self, remote_path: str) -> None:
        rpath = "/" + remote_path.strip("/")
        self._call_pan_api(
            "/rest/2.0/xpan/file",
            params={"method": "filemanager", "opera": "delete"},
            method="POST",
            form_data={"async": "0", "filelist": json.dumps([rpath])},
            allow_errnos=frozenset({-9, 12}),
        )


# ---------------------------------------------------------------------------
# 本机 OAuth 2.0 一键回调授权服务（127.0.0.1:18767/callback）
# ---------------------------------------------------------------------------


def run_interactive_oauth(
    oauth_path: Path,
    *,
    app_key: str | None = None,
    secret_key: str | None = None,
    redirect_uri: str | None = None,
    timeout_seconds: int = 180,
    open_browser: bool = True,
) -> dict[str, Any]:
    """拉起本机 127.0.0.1 回调监听并打开系统浏览器完成百度网盘 OAuth 2.0 一键授权。"""
    if app_key or secret_key or redirect_uri:
        save_oauth_credentials(
            oauth_path,
            {
                **({"app_key": app_key.strip()} if app_key and app_key.strip() else {}),
                **({"secret_key": secret_key.strip()} if secret_key and secret_key.strip() else {}),
                **({"redirect_uri": redirect_uri.strip()} if redirect_uri and redirect_uri.strip() else {}),
            },
        )
    creds = load_oauth_credentials(oauth_path)
    ak = str(creds.get("app_key") or "").strip()
    sk = str(creds.get("secret_key") or "").strip()
    ru = str(creds.get("redirect_uri") or DEFAULT_REDIRECT_URI).strip()
    if not ak or not sk:
        return {
            "ok": False,
            "reason": "missing_app_credentials",
            "message": "请先填写百度网盘开放平台的 AppKey 和 SecretKey。",
        }

    parsed_ru = urllib.parse.urlparse(ru)
    listen_host = parsed_ru.hostname or "127.0.0.1"
    listen_port = parsed_ru.port or DEFAULT_OAUTH_PORT
    expected_path = parsed_ru.path or "/callback"

    result_box: dict[str, Any] = {"code": None, "error": None}
    done_evt = threading.Event()

    class _OAuthCallbackHandler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: Any) -> None:
            return

        def do_GET(self) -> None:
            p = urllib.parse.urlparse(self.path)
            if p.path != expected_path:
                self.send_response(404)
                self.end_headers()
                return
            qs = urllib.parse.parse_qs(p.query)
            if "code" in qs and qs["code"]:
                result_box["code"] = qs["code"][0]
                html = (
                    "<!doctype html><meta charset='utf-8'>"
                    "<title>百度网盘授权成功</title>"
                    "<body style='font-family:-apple-system,sans-serif;text-align:center;padding:60px;'>"
                    "<h2>✅ 百度网盘授权成功</h2>"
                    "<p>令牌已安全保存到本机，你可以关闭此页面并返回「个人数字记忆」。</p>"
                    "</body>"
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(html)))
                self.end_headers()
                self.wfile.write(html)
                done_evt.set()
            else:
                result_box["error"] = (qs.get("error_description") or qs.get("error") or ["用户取消授权"])[0]
                html = (
                    "<!doctype html><meta charset='utf-8'>"
                    "<title>授权未完成</title>"
                    "<body style='font-family:-apple-system,sans-serif;text-align:center;padding:60px;'>"
                    "<h2>⚠️ 授权未完成</h2><p>你可以关闭此页面后在应用内重试。</p></body>"
                ).encode("utf-8")
                self.send_response(400)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(html)))
                self.end_headers()
                self.wfile.write(html)
                done_evt.set()

    try:
        httpd = ThreadingHTTPServer((listen_host, listen_port), _OAuthCallbackHandler)
    except OSError as exc:
        return {
            "ok": False,
            "reason": "callback_port_busy",
            "message": f"无法监听本地 OAuth 回调端口 {listen_host}:{listen_port}：{exc}",
        }

    srv_thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    srv_thread.start()
    auth_url = build_authorize_url(ak, ru)
    try:
        if open_browser:
            if sys.platform == "darwin":
                subprocess.Popen(["open", auth_url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            else:
                import webbrowser
                webbrowser.open(auth_url)
        done_evt.wait(timeout=max(10, int(timeout_seconds)))
    finally:
        httpd.shutdown()
        httpd.server_close()

    if result_box["error"]:
        return {
            "ok": False,
            "reason": "oauth_denied",
            "message": f"百度网盘授权未完成：{result_box['error']}",
        }
    if not result_box["code"]:
        return {
            "ok": False,
            "reason": "oauth_timeout",
            "message": "等待浏览器完成百度网盘授权超时，请重试。",
        }

    client = BaiduNetdiskClient(oauth_path)
    try:
        status = client.exchange_code_for_token(str(result_box["code"]), app_key=ak, secret_key=sk, redirect_uri=ru)
        return {
            "ok": True,
            "message": f"百度网盘授权成功（账号：{status.get('baidu_name') or '已登录'}）。",
            "status": status,
        }
    except Exception as exc:
        return {
            "ok": False,
            "reason": "token_exchange_failed",
            "message": _mask_secret(str(exc), [sk]),
        }


# ---------------------------------------------------------------------------
# 本机 Restic REST v2 适配代理（将 Restic REST 请求翻译为百度网盘 OpenAPI）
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


def _baidu_state_file(repo_root: Path) -> Path:
    return repo_root / ".baidu_proxy.json"


class BaiduResticServer:
    """将百度网盘远端目录封装为标准 Restic REST v2 Server（含元数据缓存与 /data 零缓存校验）。"""

    def __init__(self, client: BaiduNetdiskClient, remote_root: str) -> None:
        self.client = client
        self.remote_root = "/" + remote_root.strip("/")
        self._lock = threading.Lock()
        # dir_cache[rel_dir] = {filename: {"fs_id": int, "size": int}}
        self._dir_cache: dict[str, dict[str, dict[str, int]]] = {}
        # meta_bytes_cache[(rel_dir, name)] = bytes（仅缓存 /config、/keys、/index、/snapshots）
        self._meta_bytes_cache: dict[tuple[str, str], bytes] = {}
        self.last_activity = time.monotonic()

    def _is_meta_bucket(self, bucket: str) -> bool:
        return bucket in ("", "keys", "index", "snapshots")

    def _remote_dir(self, bucket: str) -> str:
        return f"{self.remote_root}/{bucket}" if bucket else self.remote_root

    def _remote_file(self, bucket: str, name: str) -> str:
        return f"{self._remote_dir(bucket)}/{name}"

    def _list_bucket(self, bucket: str, *, force_refresh: bool = False) -> dict[str, dict[str, int]]:
        if not force_refresh:
            with self._lock:
                cached = self._dir_cache.get(bucket)
                if cached is not None:
                    return dict(cached)
        entries = self.client.list_dir(self._remote_dir(bucket))
        mapping: dict[str, dict[str, int]] = {}
        for item in entries:
            if not isinstance(item, dict) or int(item.get("isdir") or 0) == 1:
                continue
            fname = str(item.get("server_filename") or "")
            if not fname:
                continue
            mapping[fname] = {
                "fs_id": int(item.get("fs_id") or 0),
                "size": int(item.get("size") or 0),
            }
        with self._lock:
            self._dir_cache[bucket] = mapping
        return dict(mapping)

    def _lookup_file(self, bucket: str, name: str) -> dict[str, int] | None:
        listing = self._list_bucket(bucket, force_refresh=False)
        if name in listing:
            return listing[name]
        # 未命中时强刷一次远端目录（避免其他会话或刚写入未同步）
        listing = self._list_bucket(bucket, force_refresh=True)
        return listing.get(name)

    def init_repo_dirs(self) -> None:
        self.client.ensure_dir(self.remote_root)
        for sub in _RESTIC_SUBDIRS:
            self.client.ensure_dir(self._remote_dir(sub))
        with self._lock:
            self._dir_cache.clear()
            self._meta_bytes_cache.clear()

    def warm_directory_caches(self) -> None:
        """后台并发预热 /、keys、index、snapshots、data 目录清单，避免首次冷取回串行列目录。"""
        buckets = ("", "keys", "index", "snapshots", "data")
        with ThreadPoolExecutor(max_workers=len(buckets)) as pool:
            futs = [pool.submit(self._list_bucket, b, force_refresh=True) for b in buckets]
            for fut in futs:
                try:
                    fut.result()
                except Exception:
                    pass

    def parse_restic_path(self, raw_path: str) -> tuple[str, str]:
        """解析 Restic REST 路径为 (bucket, name)。"""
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
                        {"ok": True, "provider": "baidu", "remote_root": parent.remote_root},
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
                        if info is None or not info.get("fs_id"):
                            self._send(404, b"not found", content_type="text/plain")
                            return

                        status, resp_hdrs, body = parent.client.download_by_fsid(
                            info["fs_id"],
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

                    # POST / PUT 上传单文件
                    if method in ("POST", "PUT"):
                        req_body = self._read_body()
                        rpath = parent._remote_file(bucket, name)
                        created = parent.client.upload_bytes(rpath, req_body)
                        fs_id = int(created.get("fs_id") or 0)
                        with parent._lock:
                            if bucket in parent._dir_cache:
                                parent._dir_cache[bucket][name] = {"fs_id": fs_id, "size": len(req_body)}
                            if parent._is_meta_bucket(bucket):
                                parent._meta_bytes_cache[(bucket, name)] = req_body
                        self._send(200, b"")
                        return

                    # DELETE 删除单文件
                    if method == "DELETE":
                        rpath = parent._remote_file(bucket, name)
                        parent.client.delete_path(rpath)
                        with parent._lock:
                            if bucket in parent._dir_cache:
                                parent._dir_cache[bucket].pop(name, None)
                            parent._meta_bytes_cache.pop((bucket, name), None)
                        self._send(200, b"")
                        return

                    self._send(405, b"method not allowed", content_type="text/plain")
                except ConnectionError as exc:
                    self._send(502, str(exc).encode("utf-8"), content_type="text/plain", is_head=(method == "HEAD"))
                except BaiduAPIError as exc:
                    code = 401 if exc.errno in _TOKEN_EXPIRED_ERRNOS else 502
                    self._send(code, str(exc).encode("utf-8"), content_type="text/plain", is_head=(method == "HEAD"))
                except Exception as exc:
                    self._send(500, str(exc).encode("utf-8"), content_type="text/plain", is_head=(method == "HEAD"))

            do_GET = do_HEAD = do_POST = do_PUT = do_DELETE = _handle

        httpd = ThreadingHTTPServer((host, port), _Handler)
        httpd.daemon_threads = True
        return httpd


def _serve_baidu_proxy_daemon(
    oauth_path: Path,
    remote_root: str,
    state_path: Path,
    *,
    slice_size: int = DEFAULT_SLICE_SIZE,
    upload_concurrency: int = DEFAULT_UPLOAD_CONCURRENCY,
) -> None:
    client = BaiduNetdiskClient(
        oauth_path,
        slice_size=slice_size,
        upload_concurrency=upload_concurrency,
    )
    server_adapter = BaiduResticServer(client, remote_root)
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
                "oauth_file": str(oauth_path),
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


def ensure_baidu_proxy(
    oauth_path: Path,
    remote_root: str,
    repo_root: Path,
    *,
    slice_size: int = DEFAULT_SLICE_SIZE,
    upload_concurrency: int = DEFAULT_UPLOAD_CONCURRENCY,
    wait_seconds: float = 8.0,
) -> str | None:
    """确保指向百度网盘远端目录的本机 Restic REST 适配代理正在运行，返回 `rest:http://127.0.0.1:<port>/`。"""
    # Unix PID probes and termination are unsafe on Windows.
    if os.name == "nt":
        return None
    sp = _baidu_state_file(repo_root)
    norm_root = "/" + remote_root.strip("/")
    repo_root.mkdir(parents=True, exist_ok=True)
    lock_path = repo_root / ".baidu_proxy.lock"
    with exclusive_lock(lock_path):
        if sp.is_file():
            try:
                data = json.loads(sp.read_text(encoding="utf-8"))
                pid = int(data.get("pid", -1))
                port = int(data.get("port", 0))
                if (
                    data.get("remote_root") == norm_root
                    and data.get("oauth_file") == str(oauth_path)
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
            "--oauth-file",
            str(oauth_path),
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


def main() -> None:
    import argparse

    parser = argparse.ArgumentParser(description="PDM M7-4 百度网盘 OpenAPI 与本机 Restic REST 适配代理")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_serve = sub.add_parser("serve-proxy")
    p_serve.add_argument("--oauth-file", required=True)
    p_serve.add_argument("--remote-root", required=True)
    p_serve.add_argument("--state-file", required=True)
    p_serve.add_argument("--slice-size", type=int, default=DEFAULT_SLICE_SIZE)
    p_serve.add_argument("--upload-concurrency", type=int, default=DEFAULT_UPLOAD_CONCURRENCY)

    p_auth = sub.add_parser("oauth")
    p_auth.add_argument("--oauth-file", required=True)
    p_auth.add_argument("--app-key", default=None)
    p_auth.add_argument("--secret-key", default=None)
    p_auth.add_argument("--redirect-uri", default=None)
    p_auth.add_argument("--timeout", type=int, default=180)
    p_auth.add_argument("--no-browser", action="store_true")

    args = parser.parse_args()
    if args.cmd == "serve-proxy":
        _serve_baidu_proxy_daemon(
            Path(args.oauth_file),
            args.remote_root,
            Path(args.state_file),
            slice_size=args.slice_size,
            upload_concurrency=args.upload_concurrency,
        )
    elif args.cmd == "oauth":
        res = run_interactive_oauth(
            Path(args.oauth_file),
            app_key=args.app_key,
            secret_key=args.secret_key,
            redirect_uri=args.redirect_uri,
            timeout_seconds=args.timeout,
            open_browser=not args.no_browser,
        )
        print(json.dumps(res, ensure_ascii=False))
        sys.exit(0 if res.get("ok") else 1)


if __name__ == "__main__":
    main()
