#!/usr/bin/env python3
"""
M5 可选云归档 · 本地常驻元数据缓存代理（cloud_proxy.py）

核心原理：
1. Restic 的远端仓库对象中，/config、/keys/*、/index/*、/snapshots/* 均为极小（合计 < 50 KB）
   且内容寻址的元数据；每次冷启动 `rclone serve restic --stdio` 都需要耗费 8~12 秒执行
   进程拉起、OAuth/TLS 握手、Google Drive 路径 ID 解析以及重复拉取 /config /keys /index。
2. 本模块按需在后台拉起一个仅绑定 127.0.0.1 的轻量守护进程：
   - 内部托管单个长驻 `rclone serve restic`（复用 HTTP/2 连接池与目录树缓存）；
   - 在内存中缓存只读元数据响应（兼容 200 与 206 Partial Content + Range）；
   - 绝不缓存 `/data/*` 与 `/locks/*`，保证每次冷数据取回/同步均 100% 真实从云端下载并校验 SHA-256；
   - 任何 POST/PUT/DELETE 写操作立即清空元数据缓存，杜绝脏数据；
   - 连续 30 分钟无请求自动退出并清理子进程，零僵尸进程、零常驻硬盘占用。
"""

from __future__ import annotations

import atexit
import http.client
import json
from bundled_tools import resolve_tool
import os
import signal
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

IDLE_TIMEOUT_SECONDS = 1800  # 30 分钟无请求自动退出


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


def _state_file(repo_root: Path) -> Path:
    return repo_root / ".cloud_proxy.json"


def _is_cacheable_meta(method: str, path: str) -> bool:
    if method not in ("GET", "HEAD"):
        return False
    if path.startswith("/data/") or path.startswith("/locks/"):
        return False
    return path == "/config" or path.startswith(("/keys/", "/index/", "/snapshots/"))


def _serve_daemon(rclone_bin: str, remote_spec: str, state_path: Path, is_gdrive: bool) -> None:
    rclone_bin = resolve_tool("rclone", rclone_bin)
    rclone_port = _pick_free_port()
    proxy_port = _pick_free_port()

    rclone_cmd = [
        rclone_bin,
        "serve",
        "restic",
        remote_spec,
        "--addr",
        f"127.0.0.1:{rclone_port}",
        "--fast-list",
    ]
    if is_gdrive:
        rclone_cmd.extend(
            [
                "--drive-use-trash=false",
                "--drive-chunk-size",
                "16M",
                "--drive-pacer-min-sleep",
                "10ms",
                "--checkers",
                "16",
                "--transfers",
                "8",
            ]
        )

    rclone_proc = subprocess.Popen(
        rclone_cmd,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    def _cleanup() -> None:
        try:
            if rclone_proc.poll() is None:
                rclone_proc.terminate()
                try:
                    rclone_proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    rclone_proc.kill()
        except Exception:
            pass
        try:
            if state_path.is_file():
                data = json.loads(state_path.read_text(encoding="utf-8"))
                if int(data.get("pid", -1)) == os.getpid():
                    state_path.unlink(missing_ok=True)
        except Exception:
            pass

    atexit.register(_cleanup)

    # 等待 rclone 端口监听就绪（最多 12 秒）
    ready = False
    for _ in range(240):
        if rclone_proc.poll() is not None:
            break
        if _port_open(rclone_port, timeout=0.1):
            ready = True
            break
        time.sleep(0.05)

    if not ready:
        _cleanup()
        sys.exit(1)

    meta_cache: dict[tuple[str, str, str, str], tuple[int, list[tuple[str, str]], bytes]] = {}
    cache_lock = threading.Lock()
    last_activity = [time.monotonic()]

    class _ProxyHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt: str, *args: Any) -> None:
            return

        def _send_payload(
            self,
            method: str,
            status: int,
            headers: list[tuple[str, str]],
            body: bytes,
        ) -> None:
            self.send_response(status)
            has_cl = False
            for k, v in headers:
                kl = k.lower()
                if kl in ("transfer-encoding", "connection"):
                    continue
                if kl == "content-length":
                    has_cl = True
                self.send_header(k, v)
            if not has_cl:
                self.send_header("Content-Length", str(len(body)))
            self.send_header("Connection", "close")
            self.end_headers()
            if method != "HEAD" and body:
                self.wfile.write(body)

        def _handle(self) -> None:
            last_activity[0] = time.monotonic()
            method = self.command
            path = self.path
            if path == "/__pdm_health":
                payload = json.dumps({"ok": True, "remote_spec": remote_spec}).encode("utf-8")
                self._send_payload(
                    method,
                    200,
                    [("Content-Type", "application/json"), ("Content-Length", str(len(payload)))],
                    payload,
                )
                return

            accept = self.headers.get("Accept", "")
            range_hdr = self.headers.get("Range", "")
            cache_key = (method, path, accept, range_hdr)
            if _is_cacheable_meta(method, path):
                with cache_lock:
                    hit = meta_cache.get(cache_key)
                if hit is not None:
                    self._send_payload(method, hit[0], hit[1], hit[2])
                    return

            length = int(self.headers.get("Content-Length", "0") or "0")
            req_body = self.rfile.read(length) if length > 0 else None
            fwd_headers = {
                k: v
                for k, v in self.headers.items()
                if k.lower() not in ("host", "connection", "proxy-connection")
            }

            try:
                conn = http.client.HTTPConnection("127.0.0.1", rclone_port, timeout=120)
                conn.request(method, path, body=req_body, headers=fwd_headers)
                resp = conn.getresponse()
                body = b"" if method == "HEAD" else resp.read()
                headers = resp.getheaders()
                status = resp.status
                conn.close()
            except Exception as exc:
                err_bytes = f"cloud_proxy upstream error: {exc}".encode("utf-8")
                self._send_payload(
                    method,
                    502,
                    [("Content-Type", "text/plain"), ("Content-Length", str(len(err_bytes)))],
                    err_bytes,
                )
                return

            if method in ("POST", "PUT", "DELETE"):
                with cache_lock:
                    meta_cache.clear()
            elif status in (200, 206) and _is_cacheable_meta(method, path):
                with cache_lock:
                    meta_cache[cache_key] = (status, headers, body)

            self._send_payload(method, status, headers, body)

        do_GET = do_HEAD = do_POST = do_PUT = do_DELETE = _handle

    httpd = ThreadingHTTPServer(("127.0.0.1", proxy_port), _ProxyHandler)
    httpd.daemon_threads = True

    def _on_signal(_signum: int, _frame: Any) -> None:
        threading.Thread(target=httpd.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, _on_signal)
    signal.signal(signal.SIGINT, _on_signal)

    # 写入状态文件供调用方发现
    state_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_state = state_path.with_suffix(".json.tmp")
    tmp_state.write_text(
        json.dumps(
            {
                "pid": os.getpid(),
                "rclone_pid": rclone_proc.pid,
                "port": proxy_port,
                "rclone_port": rclone_port,
                "remote_spec": remote_spec,
                "started_at": time.time(),
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    tmp_state.replace(state_path)

    # 空闲监控线程：rclone 意外退出或 30 分钟无请求自动关闭
    def _watchdog() -> None:
        while True:
            time.sleep(5)
            if rclone_proc.poll() is not None:
                httpd.shutdown()
                return
            if time.monotonic() - last_activity[0] > IDLE_TIMEOUT_SECONDS:
                httpd.shutdown()
                return

    threading.Thread(target=_watchdog, daemon=True).start()
    try:
        httpd.serve_forever()
    finally:
        httpd.server_close()
        _cleanup()


def ensure_proxy(
    rclone_bin: str,
    remote_spec: str,
    repo_root: Path,
    env: dict[str, str] | None = None,
    *,
    is_gdrive: bool = True,
    wait_seconds: float = 8.0,
    owned_processes: list | None = None,
) -> str | None:
    """
    确保指向 remote_spec 的本地元数据缓存代理正在运行。
    成功返回 `rest:http://127.0.0.1:<port>/`，失败返回 None（调用方可回退 rclone:stdio）。
    """
    # Unix PID probes and termination are unsafe on Windows.
    if os.name == "nt":
        return None
    sp = _state_file(repo_root)
    if sp.is_file():
        try:
            data = json.loads(sp.read_text(encoding="utf-8"))
            pid = int(data.get("pid", -1))
            port = int(data.get("port", 0))
            if (
                data.get("remote_spec") == remote_spec
                and _pid_alive(pid)
                and port > 0
                and _port_open(port, timeout=0.15)
            ):
                return f"rest:http://127.0.0.1:{port}/"
            # 旧代理指向不同远端或已死亡，清理后重建
            if _pid_alive(pid):
                try:
                    os.kill(pid, signal.SIGTERM)
                except OSError:
                    pass
        except Exception:
            pass

    proc_env = dict(env) if env is not None else dict(os.environ)
    proc_env["PYTHONDONTWRITEBYTECODE"] = "1"
    cmd = [
        sys.executable,
        "-B",
        str(Path(__file__).resolve()),
        "--rclone-bin",
        str(rclone_bin),
        "--remote-spec",
        str(remote_spec),
        "--state-file",
        str(sp),
    ]
    if is_gdrive:
        cmd.append("--gdrive")

    try:
        process = subprocess.Popen(
            cmd,
            env=proc_env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except OSError:
        return None

    if owned_processes is not None:
        owned_processes.append(process)
    deadline = time.monotonic() + wait_seconds
    while time.monotonic() < deadline:
        if sp.is_file():
            try:
                data = json.loads(sp.read_text(encoding="utf-8"))
                pid = int(data.get("pid", -1))
                port = int(data.get("port", 0))
                if (
                    data.get("remote_spec") == remote_spec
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

    parser = argparse.ArgumentParser(description="PDM 本地常驻云归档元数据缓存代理")
    parser.add_argument("--rclone-bin", required=True)
    parser.add_argument("--remote-spec", required=True)
    parser.add_argument("--state-file", required=True)
    parser.add_argument("--gdrive", action="store_true")
    args = parser.parse_args()
    _serve_daemon(args.rclone_bin, args.remote_spec, Path(args.state_file), bool(args.gdrive))


if __name__ == "__main__":
    main()
