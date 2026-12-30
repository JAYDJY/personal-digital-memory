#!/usr/bin/env python3
"""M7-4 百度网盘 OpenAPI 驱动 + Restic REST 适配代理 + 云归档全链路单元测试。"""

from __future__ import annotations

import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse

BACKEND_DIR = Path(__file__).resolve().parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import baidu_netdisk
import cloud_archive
import version_store


class _MockBaiduPanServer:
    """内存模拟百度网盘开放平台全套接口（含 OAuth 刷新、分片上传、dlink Range 下载与删除）。"""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.files: dict[str, dict] = {}  # path -> {"fs_id": int, "data": bytes, "isdir": int}
        self.uploads: dict[str, dict[int, bytes]] = {}
        self.next_fsid = 10001
        self.valid_token = "mock_access_token_v1"
        self.refresh_count = 0
        self.expire_next_call = False
        self.httpd = self._start()
        self.base_url = f"http://127.0.0.1:{self.httpd.server_address[1]}"

    def _start(self) -> ThreadingHTTPServer:
        mock = self

        class _Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                return

            def _send_json(self, obj: dict, status: int = 200):
                body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _check_token(self, qs: dict) -> bool:
                tok = (qs.get("access_token") or [""])[0]
                if mock.expire_next_call:
                    mock.expire_next_call = False
                    self._send_json({"errno": -6, "errmsg": "token expired"})
                    return False
                if tok != mock.valid_token:
                    self._send_json({"errno": -6, "errmsg": "invalid token"})
                    return False
                return True

            def do_GET(self):
                p = urllib.parse.urlparse(self.path)
                qs = urllib.parse.parse_qs(p.query)

                if p.path == "/oauth/2.0/token":
                    gt = (qs.get("grant_type") or [""])[0]
                    if gt == "refresh_token":
                        mock.refresh_count += 1
                        mock.valid_token = f"mock_access_token_v{mock.refresh_count + 1}"
                    self._send_json(
                        {
                            "access_token": mock.valid_token,
                            "refresh_token": "mock_refresh_token_1",
                            "expires_in": 2592000,
                        }
                    )
                    return

                if not self._check_token(qs):
                    return

                if p.path == "/rest/2.0/xpan/nas" and (qs.get("method") or [""])[0] == "uinfo":
                    self._send_json({"errno": 0, "baidu_name": "测试用户", "netdisk_name": "测试网盘", "vip_type": 0})
                    return

                if p.path == "/api/quota":
                    self._send_json({"errno": 0, "total": 2048 * 1024 ** 3, "used": 100 * 1024 ** 3, "free": 1948 * 1024 ** 3})
                    return

                if p.path == "/rest/2.0/xpan/file" and (qs.get("method") or [""])[0] == "list":
                    target_dir = ((qs.get("dir") or ["/"])[0]).rstrip("/")
                    with mock.lock:
                        entries = []
                        prefix = target_dir + "/"
                        for fpath, info in mock.files.items():
                            if not fpath.startswith(prefix):
                                continue
                            rel = fpath[len(prefix):]
                            if "/" in rel:
                                continue
                            entries.append(
                                {
                                    "fs_id": info["fs_id"],
                                    "path": fpath,
                                    "server_filename": rel,
                                    "size": len(info["data"]),
                                    "isdir": info["isdir"],
                                }
                            )
                    self._send_json({"errno": 0, "list": entries})
                    return

                if p.path == "/rest/2.0/xpan/multimedia" and (qs.get("method") or [""])[0] == "filemetas":
                    fsids = json.loads((qs.get("fsids") or ["[]"])[0])
                    out = []
                    with mock.lock:
                        for fsid in fsids:
                            for fpath, info in mock.files.items():
                                if info["fs_id"] == int(fsid):
                                    out.append({"fs_id": int(fsid), "dlink": f"{mock.base_url}/dlink/{fsid}"})
                    self._send_json({"errno": 0, "list": out})
                    return

                if p.path.startswith("/dlink/"):
                    fsid = int(p.path.rsplit("/", 1)[-1])
                    found = None
                    with mock.lock:
                        for info in mock.files.values():
                            if info["fs_id"] == fsid:
                                found = info["data"]
                                break
                    if found is None:
                        self.send_response(404)
                        self.end_headers()
                        return
                    range_hdr = self.headers.get("Range")
                    if range_hdr and range_hdr.startswith("bytes="):
                        spec = range_hdr[len("bytes="):].split(",", 1)[0]
                        s_str, e_str = spec.split("-", 1)
                        start = int(s_str) if s_str else 0
                        end = int(e_str) if e_str else len(found) - 1
                        end = min(end, len(found) - 1)
                        slice_data = found[start : end + 1]
                        self.send_response(206)
                        self.send_header("Content-Range", f"bytes {start}-{end}/{len(found)}")
                        self.send_header("Content-Length", str(len(slice_data)))
                        self.end_headers()
                        self.wfile.write(slice_data)
                        return
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(found)))
                    self.end_headers()
                    self.wfile.write(found)
                    return

                self.send_response(404)
                self.end_headers()

            def do_POST(self):
                p = urllib.parse.urlparse(self.path)
                qs = urllib.parse.parse_qs(p.query)
                if not self._check_token(qs):
                    return
                length = int(self.headers.get("Content-Length", "0") or "0")
                raw = self.rfile.read(length) if length > 0 else b""
                method = (qs.get("method") or [""])[0]

                if p.path == "/rest/2.0/pcs/superfile2" and method == "upload":
                    uploadid = (qs.get("uploadid") or [""])[0]
                    partseq = int((qs.get("partseq") or ["0"])[0])
                    # 解析 multipart body 中 file 内容
                    sep = b"\r\n\r\n"
                    idx = raw.find(sep)
                    end_idx = raw.rfind(b"\r\n--")
                    chunk = raw[idx + len(sep) : end_idx] if idx != -1 and end_idx != -1 else raw
                    with mock.lock:
                        mock.uploads.setdefault(uploadid, {})[partseq] = chunk
                    self._send_json({"md5": hashlib.md5(chunk).hexdigest()})
                    return

                form = urllib.parse.parse_qs(raw.decode("utf-8", errors="replace"))
                if p.path == "/rest/2.0/xpan/file" and method == "precreate":
                    bl = json.loads((form.get("block_list") or ["[]"])[0])
                    uid = f"up_{time.time_ns()}"
                    with mock.lock:
                        mock.uploads[uid] = {}
                    self._send_json({"errno": 0, "return_type": 1, "uploadid": uid, "block_list": list(range(len(bl)))})
                    return

                if p.path == "/rest/2.0/xpan/file" and method == "create":
                    rpath = (form.get("path") or [""])[0]
                    isdir = int((form.get("isdir") or ["0"])[0])
                    with mock.lock:
                        if isdir == 1:
                            if rpath not in mock.files:
                                fsid = mock.next_fsid
                                mock.next_fsid += 1
                                mock.files[rpath] = {"fs_id": fsid, "data": b"", "isdir": 1}
                            self._send_json({"errno": 0, "fs_id": mock.files[rpath]["fs_id"], "path": rpath})
                            return
                        uid = (form.get("uploadid") or [""])[0]
                        parts = mock.uploads.pop(uid, {})
                        assembled = b"".join(parts[k] for k in sorted(parts.keys()))
                        fsid = mock.files[rpath]["fs_id"] if rpath in mock.files else mock.next_fsid
                        if rpath not in mock.files:
                            mock.next_fsid += 1
                        mock.files[rpath] = {"fs_id": fsid, "data": assembled, "isdir": 0}
                    self._send_json({"errno": 0, "fs_id": fsid, "path": rpath, "size": len(assembled)})
                    return

                if p.path == "/rest/2.0/xpan/file" and method == "filemanager":
                    flist = json.loads((form.get("filelist") or ["[]"])[0])
                    with mock.lock:
                        for fp in flist:
                            mock.files.pop(fp, None)
                    self._send_json({"errno": 0})
                    return

                self.send_response(404)
                self.end_headers()

        httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        return httpd

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()


class TestM74BaiduNetdisk(unittest.TestCase):
    def test_oauth_file_permissions_and_path_normalization(self):
        with tempfile.TemporaryDirectory() as td:
            oauth_path = Path(td) / "baidu_oauth.json"
            baidu_netdisk.save_oauth_credentials(
                oauth_path,
                {
                    "app_key": "AK_TEST_123456",
                    "secret_key": "SK_SUPER_SECRET_XYZ",
                    "access_token": "TOK_SECRET_999",
                    "refresh_token": "REF_SECRET_888",
                    "expires_at": int(time.time()) + 7200,
                },
            )
            mode = os.stat(oauth_path).st_mode & 0o777
            self.assertEqual(mode, 0o600)

            pub = baidu_netdisk.public_oauth_status(oauth_path)
            self.assertTrue(pub["has_app_credentials"])
            self.assertTrue(pub["authorized"])
            self.assertNotIn("SK_SUPER_SECRET_XYZ", json.dumps(pub))
            self.assertNotIn("TOK_SECRET_999", json.dumps(pub))

            self.assertEqual(
                baidu_netdisk.normalize_baidu_remote_path("restic_repo"),
                "/apps/个人数字记忆/restic_repo",
            )
            self.assertEqual(
                baidu_netdisk.normalize_baidu_remote_path("/apps/个人数字记忆/custom_repo"),
                "/apps/个人数字记忆/custom_repo",
            )

    def test_mock_baidu_chunked_upload_range_download_and_token_refresh(self):
        mock = _MockBaiduPanServer()
        try:
            with tempfile.TemporaryDirectory() as td:
                oauth_path = Path(td) / "baidu_oauth.json"
                baidu_netdisk.save_oauth_credentials(
                    oauth_path,
                    {
                        "app_key": "AK_TEST",
                        "secret_key": "SK_TEST",
                        "access_token": mock.valid_token,
                        "refresh_token": "mock_refresh_token_1",
                        "expires_at": int(time.time()) + 7200,
                    },
                )
                # 256 KB 分片测试多分片并发上传
                client = baidu_netdisk.BaiduNetdiskClient(
                    oauth_path,
                    slice_size=256 * 1024,
                    upload_concurrency=2,
                    api_base=mock.base_url,
                    upload_base=mock.base_url,
                    token_url=f"{mock.base_url}/oauth/2.0/token",
                )
                payload = os.urandom(600 * 1024)  # 3 slices
                created = client.upload_bytes("/apps/个人数字记忆/test/blob.bin", payload)
                fs_id = int(created["fs_id"])

                # 模拟 Token 过期并触发自动续期
                mock.expire_next_call = True
                status, _, full_bytes = client.download_by_fsid(fs_id)
                self.assertEqual(status, 200)
                self.assertEqual(full_bytes, payload)
                self.assertEqual(mock.refresh_count, 1)

                # 验证 HTTP Range 206 局部读取（Restic 读取 pack 索引强依赖）
                status2, _, part_bytes = client.download_by_fsid(fs_id, range_header="bytes=1024-2047")
                self.assertEqual(status2, 206)
                self.assertEqual(part_bytes, payload[1024:2048])
        finally:
            mock.close()

    def test_real_restic_end_to_end_via_baidu_restic_server(self):
        tools = cloud_archive.detect_cloud_tools()
        if not tools.get("restic_available"):
            self.skipTest("restic not available")

        mock = _MockBaiduPanServer()
        try:
            with tempfile.TemporaryDirectory() as td:
                root = Path(td)
                oauth_path = root / "baidu_oauth.json"
                baidu_netdisk.save_oauth_credentials(
                    oauth_path,
                    {
                        "app_key": "AK_TEST",
                        "secret_key": "SK_TEST",
                        "access_token": mock.valid_token,
                        "refresh_token": "mock_refresh_token_1",
                        "expires_at": int(time.time()) + 7200,
                    },
                )
                client = baidu_netdisk.BaiduNetdiskClient(
                    oauth_path,
                    slice_size=256 * 1024,
                    upload_concurrency=2,
                    api_base=mock.base_url,
                    upload_base=mock.base_url,
                    token_url=f"{mock.base_url}/oauth/2.0/token",
                )
                rest_adapter = baidu_netdisk.BaiduResticServer(client, "/apps/个人数字记忆/restic_repo")
                httpd = rest_adapter.create_http_server("127.0.0.1", 0)
                port = httpd.server_address[1]
                threading.Thread(target=httpd.serve_forever, daemon=True).start()
                try:
                    src_dir = root / "src"
                    src_dir.mkdir()
                    sample = src_dir / "thesis_chapter.txt"
                    sample_bytes = ("个人数字记忆 M7-4 百度网盘加密归档端到端验证内容。\n" * 4000).encode("utf-8")
                    sample.write_bytes(sample_bytes)
                    expected_sha = hashlib.sha256(sample_bytes).hexdigest()

                    env = {
                        k: v
                        for k, v in os.environ.items()
                        if k.lower() not in ("http_proxy", "https_proxy", "all_proxy")
                    }
                    env["RESTIC_REPOSITORY"] = f"rest:http://127.0.0.1:{port}/"
                    env["RESTIC_PASSWORD"] = "pdm-m7-4-test-secret"
                    env["RESTIC_CACHE_DIR"] = str(root / "cache")

                    rbin = str(tools["restic_bin"])
                    self.assertEqual(subprocess.run([rbin, "init"], env=env, capture_output=True).returncode, 0)
                    b_proc = subprocess.run([rbin, "backup", str(sample)], env=env, capture_output=True, text=True)
                    self.assertEqual(b_proc.returncode, 0, b_proc.stderr)
                    c_proc = subprocess.run([rbin, "check", "--read-data"], env=env, capture_output=True, text=True)
                    self.assertEqual(c_proc.returncode, 0, c_proc.stderr)

                    restore_dir = root / "restored"
                    r_proc = subprocess.run(
                        [rbin, "restore", "latest", "--target", str(restore_dir)],
                        env=env,
                        capture_output=True,
                        text=True,
                    )
                    self.assertEqual(r_proc.returncode, 0, r_proc.stderr)
                    restored_files = list(restore_dir.rglob("thesis_chapter.txt"))
                    self.assertEqual(len(restored_files), 1)
                    self.assertEqual(hashlib.sha256(restored_files[0].read_bytes()).hexdigest(), expected_sha)
                finally:
                    httpd.shutdown()
                    httpd.server_close()
        finally:
            mock.close()

    def test_cloud_archive_adapter_registration_and_no_secrets_in_sqlite(self):
        adapters = {a["provider"]: a for a in cloud_archive.list_cloud_adapters()}
        self.assertIn("baidu", adapters)
        self.assertTrue(adapters["baidu"]["supported"])
        self.assertEqual(adapters["baidu"]["status"], "active")

        with tempfile.TemporaryDirectory() as td:
            db_path = Path(td) / "test.db"
            cloud_archive.save_cloud_archive_config(
                db_path,
                {
                    "enabled": True,
                    "provider": "baidu",
                    "remote_name": "baidu",
                    "remote_path": "/apps/个人数字记忆/restic_repo",
                    "allowed_upload_projects": ["毕设"],
                    "secret_key": "SHOULD_NEVER_BE_STORED",
                    "access_token": "SHOULD_NEVER_BE_STORED",
                },
            )
            raw_db = db_path.read_bytes()
            self.assertNotIn(b"SHOULD_NEVER_BE_STORED", raw_db)
            cfg = cloud_archive.load_cloud_archive_config(db_path)
            self.assertEqual(cfg["provider"], "baidu")


if __name__ == "__main__":
    unittest.main()
