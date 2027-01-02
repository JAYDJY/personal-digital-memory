import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import bundled_tools
import collector
import platform_support as ps


class PlatformTest(unittest.TestCase):
    def test_paths(self):
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, {
            "LOCALAPPDATA": temp, "PDM_FORCE_BUNDLED": "1", "PDM_BUNDLED_BIN_DIR": temp,
        }):
            root = Path(temp) if os.name == "nt" else Path.home() / "Library/Application Support"
            self.assertEqual(ps.data_directory(), root / "个人数字记忆")
            tools = bundled_tools.tool_candidates("restic")
            self.assertEqual(Path(tools[0]), Path(temp) / ("restic.exe" if os.name == "nt" else "restic"))
            self.assertEqual(len(tools), 2)

    def test_lock_released_on_error(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "lock"
            with self.assertRaises(ValueError), ps.exclusive_lock(path):
                raise ValueError
            with ps.exclusive_lock(path):
                self.assertTrue(path.exists())

    def test_regular_source_in_system_temp(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "原文.txt"
            path.write_bytes(b"test")
            with collector._open_checked(path) as source:
                self.assertEqual(source.read(), b"test")

    def test_links_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            target = root / "目标"
            target.mkdir()
            (target / "source").write_bytes(b"abc")
            link = root / "link"
            if os.name == "nt":
                subprocess.run(["cmd", "/d", "/c", "mklink", "/J", str(link), str(target)], check=True)
            else:
                link.symlink_to(target, target_is_directory=True)
            with self.assertRaises(OSError), collector._open_checked(link / "source"):
                self.fail("link followed")

    @unittest.skipUnless(os.name == "nt", "NTFS")
    def test_no_alternate_streams(self):
        with self.assertRaises(PermissionError):
            ps.windows_source_fd(Path.cwd() / "file:stream")

    @unittest.skipUnless(os.name == "nt", "Windows cloud safety")
    def test_cloud_guards(self):
        import baidu_netdisk
        import cloud_proxy
        import quark_netdisk
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            auth = root / "auth.json"
            for save in (baidu_netdisk.save_oauth_credentials, quark_netdisk.save_auth_credentials):
                with self.assertRaises(NotImplementedError):
                    save(auth, {})
            self.assertIsNone(cloud_proxy.ensure_proxy("rclone", "remote", root))
            self.assertIsNone(baidu_netdisk.ensure_baidu_proxy(auth, "remote", root))
            self.assertIsNone(quark_netdisk.ensure_quark_proxy(auth, "remote", root))
            self.assertEqual(list(root.iterdir()), [])
