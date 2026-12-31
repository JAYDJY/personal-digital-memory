#!/usr/bin/env python3
"""M8 夸克网盘纯 Python 驱动 + 本机 Restic REST v2 适配代理端到端单元测试。"""

from __future__ import annotations

import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.parse

sys.path.insert(0, str(Path(__file__).resolve().parent))

import cloud_archive
import quark_netdisk


class _MockQuarkAndOSSServer:
    """在 127.0.0.1 模拟夸克网盘 API（drive-pc.quark.cn / pan.quark.cn）与阿里云 OSS 分片上传。"""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self.dirs: dict[str, dict[str, Any]] = {"0": {"fid": "0", "pdir_fid": "", "name": ""}}
        self.files: dict[str, dict[str, Any]] = {}  # fid -> {fid, pdir_fid, name, content}
        self.upload_tasks: dict[str, dict[str, Any]] = {}
        self._seq = 100
        self.range_requests = 0
        self.set_cookie_refreshed = False

        parent = self

        class _Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, fmt: str, *args: object) -> None:
                return

            def _read_body(self) -> bytes:
                n = int(self.headers.get("Content-Length", "0") or "0")
                return self.rfile.read(n) if n > 0 else b""

            def _send_json(self, obj: dict, status: int = 200, extra_headers: list[tuple[str, str]] | None = None) -> None:
                raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                for k, v in extra_headers or []:
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(raw)

            def _next_fid(self, prefix: str = "fid") -> str:
                with parent._lock:
                    parent._seq += 1
                    return f"{prefix}_{parent._seq}"

            def do_GET(self) -> None:
                parsed = urllib.parse.urlparse(self.path)
                qs = urllib.parse.parse_qs(parsed.query)
                if parsed.path == "/account/info":
                    hdrs = []
                    if not parent.set_cookie_refreshed:
                        parent.set_cookie_refreshed = True
                        hdrs.append(("Set-Cookie", "__puus=refreshed_puus_value_999; Path=/; HttpOnly"))
                    self._send_json(
                        {"success": True, "data": {"nickname": "测试夸克用户"}},
                        extra_headers=hdrs,
                    )
                    return

                if parsed.path == "/1/clouddrive/member":
                    self._send_json(
                        {
                            "status": 200,
                            "code": 0,
                            "data": {
                                "member_type": "SUPER_VIP",
                                "total_capacity": 6 * 1024 * 1024 * 1024 * 1024,
                                "use_capacity": 1 * 1024 * 1024 * 1024 * 1024,
                            },
                        }
                    )
                    return

                if parsed.path == "/1/clouddrive/file/sort":
                    pdir = (qs.get("pdir_fid") or ["0"])[0]
                    items: list[dict] = []
                    with parent._lock:
                        for d in parent.dirs.values():
                            if d["pdir_fid"] == pdir:
                                items.append({"fid": d["fid"], "file_name": d["name"], "dir": True, "file_type": 0, "size": 0})
                        for f in parent.files.values():
                            if f["pdir_fid"] == pdir:
                                items.append(
                                    {
                                        "fid": f["fid"],
                                        "file_name": f["name"],
                                        "dir": False,
                                        "file_type": 1,
                                        "size": len(f["content"]),
                                    }
                                )
                    self._send_json(
                        {
                            "status": 200,
                            "code": 0,
                            "data": {"list": items},
                            "metadata": {"_total": len(items)},
                        }
                    )
                    return

                if parsed.path.startswith("/dl/"):
                    fid = parsed.path[len("/dl/") :]
                    with parent._lock:
                        fobj = parent.files.get(fid)
                    if not fobj:
                        self.send_response(404)
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                    data: bytes = fobj["content"]
                    rng = self.headers.get("Range")
                    if rng and rng.startswith("bytes="):
                        parent.range_requests += 1
                        spec = rng[len("bytes=") :].split(",", 1)[0]
                        s_str, e_str = spec.split("-", 1)
                        start = int(s_str) if s_str else 0
                        end = int(e_str) if e_str else len(data) - 1
                        end = min(end, len(data) - 1)
                        chunk = data[start : end + 1]
                        self.send_response(206)
                        self.send_header("Content-Type", "application/octet-stream")
                        self.send_header("Content-Range", f"bytes {start}-{end}/{len(data)}")
                        self.send_header("Accept-Ranges", "bytes")
                        self.send_header("Content-Length", str(len(chunk)))
                        self.end_headers()
                        self.wfile.write(chunk)
                        return
                    self.send_response(200)
                    self.send_header("Content-Type", "application/octet-stream")
                    self.send_header("Accept-Ranges", "bytes")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                    return

                self._send_json({"code": 404, "message": "not found"}, status=404)

            def do_PUT(self) -> None:
                parsed = urllib.parse.urlparse(self.path)
                qs = urllib.parse.parse_qs(parsed.query)
                upload_id = (qs.get("uploadId") or [""])[0]
                part_no = int((qs.get("partNumber") or ["1"])[0])
                body = self._read_body()
                with parent._lock:
                    task = next((t for t in parent.upload_tasks.values() if t["upload_id"] == upload_id), None)
                    if not task:
                        self.send_response(404)
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                    task["parts"][part_no] = body
                etag = f'"{hashlib.md5(body).hexdigest().upper()}"'
                self.send_response(200)
                self.send_header("ETag", etag)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def do_POST(self) -> None:
                parsed = urllib.parse.urlparse(self.path)
                qs = urllib.parse.parse_qs(parsed.query)
                raw = self._read_body()

                # OSS CompleteMultipartUpload
                if "uploadId" in qs:
                    upload_id = qs["uploadId"][0]
                    with parent._lock:
                        task = next((t for t in parent.upload_tasks.values() if t["upload_id"] == upload_id), None)
                        if not task:
                            self.send_response(404)
                            self.send_header("Content-Length", "0")
                            self.end_headers()
                            return
                        assembled = b"".join(task["parts"][k] for k in sorted(task["parts"].keys()))
                        task["assembled"] = assembled
                    self.send_response(200)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return

                payload = json.loads(raw.decode("utf-8")) if raw else {}

                if parsed.path == "/1/clouddrive/file":
                    pdir = str(payload.get("pdir_fid") or "0")
                    name = str(payload.get("file_name") or "")
                    fid = self._next_fid("dir")
                    with parent._lock:
                        parent.dirs[fid] = {"fid": fid, "pdir_fid": pdir, "name": name}
                    self._send_json({"status": 200, "code": 0, "data": {"fid": fid}})
                    return

                if parsed.path == "/1/clouddrive/file/upload/pre":
                    task_id = self._next_fid("task")
                    upload_id = self._next_fid("up")
                    fid = self._next_fid("file")
                    obj_key = f"obj/{task_id}/{payload.get('file_name', 'blob')}"
                    host_port = f"127.0.0.1:{parent.port}"
                    with parent._lock:
                        parent.upload_tasks[task_id] = {
                            "task_id": task_id,
                            "upload_id": upload_id,
                            "fid": fid,
                            "pdir_fid": str(payload.get("pdir_fid") or "0"),
                            "file_name": str(payload.get("file_name") or ""),
                            "obj_key": obj_key,
                            "parts": {},
                            "assembled": b"",
                        }
                    self._send_json(
                        {
                            "status": 200,
                            "code": 0,
                            "data": {
                                "task_id": task_id,
                                "upload_id": upload_id,
                                "fid": fid,
                                "obj_key": obj_key,
                                "bucket": "mockbucket",
                                "upload_url": f"http://{host_port}",
                                "auth_info": "mock_auth_info",
                                "callback": {"callbackUrl": "https://example.invalid/cb"},
                                "finish": False,
                            },
                            "metadata": {"part_size": 1024 * 1024},
                        }
                    )
                    return

                if parsed.path == "/1/clouddrive/file/update/hash":
                    self._send_json({"status": 200, "code": 0, "data": {"finish": False}})
                    return

                if parsed.path == "/1/clouddrive/file/upload/auth":
                    self._send_json({"status": 200, "code": 0, "data": {"auth_key": "OSS mock:sig"}})
                    return

                if parsed.path == "/1/clouddrive/file/upload/finish":
                    task_id = str(payload.get("task_id") or "")
                    with parent._lock:
                        task = parent.upload_tasks.get(task_id)
                        if not task:
                            self._send_json({"code": 404, "message": "task missing"}, status=404)
                            return
                        fid = task["fid"]
                        parent.files[fid] = {
                            "fid": fid,
                            "pdir_fid": task["pdir_fid"],
                            "name": task["file_name"],
                            "content": task["assembled"],
                        }
                    self._send_json({"status": 200, "code": 0, "data": {"fid": fid}})
                    return

                if parsed.path == "/1/clouddrive/file/download":
                    fids = payload.get("fids") or []
                    out = [{"fid": f, "download_url": f"http://127.0.0.1:{parent.port}/dl/{f}"} for f in fids]
                    self._send_json({"status": 200, "code": 0, "data": out})
                    return

                if parsed.path == "/1/clouddrive/file/delete":
                    fids = payload.get("filelist") or []
                    with parent._lock:
                        for f in fids:
                            parent.files.pop(str(f), None)
                    self._send_json({"status": 200, "code": 0, "data": {"deleted": len(fids)}})
                    return

                self._send_json({"code": 404, "message": "unknown post"}, status=404)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.httpd.daemon_threads = True
        self.port = int(self.httpd.server_address[1])
        self._thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()


class TestM8QuarkNetdisk(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="pdm_m8_quark_"))
        self.auth_path = self.tmp / "quark_auth.json"
        self.mock = _MockQuarkAndOSSServer()
        self.mock.start()

    def tearDown(self) -> None:
        self.mock.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_cookie_storage_0600_and_puus_auto_refresh(self) -> None:
        """验证 Cookie 仅存 0600 独立文件、脱敏状态不泄露 Cookie、以及 Set-Cookie 自动刷新 __puus。"""
        quark_netdisk.save_auth_credentials(
            self.auth_path,
            {"cookie": "Cookie: __pus=abc123; __puus=old_val\nother=1"},
        )
        mode = stat.S_IMODE(os.stat(self.auth_path).st_mode)
        self.assertEqual(mode, 0o600)

        pub = quark_netdisk.public_auth_status(self.auth_path)
        self.assertTrue(pub["has_cookie"])
        self.assertFalse(pub["authorized"], "尚未验证的 Cookie 只代表已保存")
        self.assertTrue(pub["has_session_keys"])
        self.assertNotIn("abc123", json.dumps(pub))
        self.assertNotIn("old_val", json.dumps(pub))

        # 替换 oss_host 解析以适配 127.0.0.1 mock（在 client 中 host_base 含 127.0.0.1）
        client = quark_netdisk.QuarkNetdiskClient(
            self.auth_path,
            api_base=f"http://127.0.0.1:{self.mock.port}",
            account_info_url=f"http://127.0.0.1:{self.mock.port}/account/info",
        )
        acct = client.get_account_info()
        self.assertEqual(acct["nickname"], "测试夸克用户")

        # 确认 __puus 已被服务端 Set-Cookie 自动滚动更新并落盘
        reloaded = quark_netdisk.load_auth_credentials(self.auth_path)
        self.assertIn("__puus=refreshed_puus_value_999", reloaded["cookie"])
        self.assertIn("__pus=abc123", reloaded["cookie"])

    def test_restic_end_to_end_over_quark_proxy(self) -> None:
        """验证真实 Restic 0.20.0 通过 QuarkResticServer 完成 init / backup / restore 与 SHA-256 校验。"""
        tools = cloud_archive.detect_cloud_tools()
        if not tools.get("restic_available"):
            self.skipTest("restic binary not available")

        quark_netdisk.save_auth_credentials(self.auth_path, {"cookie": "__pus=ok; __puus=ok"})

        class _LocalMockQuarkClient(quark_netdisk.QuarkNetdiskClient):
            """重写 OSS host 拼接避免在 127.0.0.1 前拼 mockbucket. 导致本地回环 DNS 失败。"""

            def _oss_request(self, url, *, method, body, headers, max_retries=3):
                fixed = url.replace("mockbucket.127.0.0.1", "127.0.0.1")
                return super()._oss_request(fixed, method=method, body=body, headers=headers, max_retries=max_retries)

        client = _LocalMockQuarkClient(
            self.auth_path,
            api_base=f"http://127.0.0.1:{self.mock.port}",
            account_info_url=f"http://127.0.0.1:{self.mock.port}/account/info",
            slice_size=1024 * 1024,
            upload_concurrency=2,
        )
        server = quark_netdisk.QuarkResticServer(client, "/PersonalDigitalMemory/restic_repo")
        httpd = server.create_http_server("127.0.0.1", 0)
        proxy_port = int(httpd.server_address[1])
        t = threading.Thread(target=httpd.serve_forever, daemon=True)
        t.start()

        try:
            src_dir = self.tmp / "src"
            src_dir.mkdir()
            sample = src_dir / "thesis_chapter8.txt"
            payload = ("个人数字记忆系统 M8 夸克网盘端到端加密归档测试内容\n" * 5000).encode("utf-8")
            sample.write_bytes(payload)
            expected_sha = hashlib.sha256(payload).hexdigest()

            env = {
                k: v
                for k, v in os.environ.items()
                if k.lower() not in ("http_proxy", "https_proxy", "all_proxy")
            }
            env["RESTIC_REPOSITORY"] = f"rest:http://127.0.0.1:{proxy_port}/"
            env["RESTIC_PASSWORD"] = "pdm-m8-test-secret-pw"
            env["RESTIC_CACHE_DIR"] = str(self.tmp / "cache")

            restic_bin = str(tools["restic_bin"])
            p_init = subprocess.run([restic_bin, "init"], env=env, capture_output=True, text=True, timeout=30)
            self.assertEqual(p_init.returncode, 0, msg=p_init.stderr)

            p_bak = subprocess.run(
                [restic_bin, "backup", str(sample)],
                env=env,
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(p_bak.returncode, 0, msg=p_bak.stderr)

            restore_dir = self.tmp / "restored"
            p_res = subprocess.run(
                [restic_bin, "--no-lock", "restore", "latest", "--target", str(restore_dir)],
                env=env,
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(p_res.returncode, 0, msg=p_res.stderr)

            restored_files = list(restore_dir.rglob("thesis_chapter8.txt"))
            self.assertEqual(len(restored_files), 1)
            actual_sha = hashlib.sha256(restored_files[0].read_bytes()).hexdigest()
            self.assertEqual(actual_sha, expected_sha)
            # 确认 HTTP Range 请求确实走通了
            self.assertGreater(self.mock.range_requests, 0)
        finally:
            httpd.shutdown()
            httpd.server_close()

    def test_quark_adapter_registered_and_active(self) -> None:
        adapters = {a["provider"]: a for a in cloud_archive.list_cloud_adapters()}
        self.assertIn("quark", adapters)
        self.assertTrue(adapters["quark"]["supported"])
        self.assertEqual(adapters["quark"]["status"], "active")


if __name__ == "__main__":
    unittest.main()
