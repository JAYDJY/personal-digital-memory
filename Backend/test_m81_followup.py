import unittest
from unittest.mock import Mock, patch

from quark_netdisk import QuarkNetdiskClient, QuarkAPIError


class PublicationTests(unittest.TestCase):
    @patch("quark_netdisk.time.sleep")
    def test_delayed_snapshot(self, sleep):
        client = Mock()
        row = dict(file_name="snapshot", fid="new", size=23)
        client.list_dir_by_fid.side_effect = [[], [dict(row, fid="old")], [row]]
        self.assertEqual(QuarkNetdiskClient.wait_until_listed(client, "dir", "snapshot", "new", 23), "new")
        self.assertEqual(sleep.call_count, 2)

    @patch("quark_netdisk.time.sleep")
    def test_wrong_size_never_confirms(self, sleep):
        client = Mock()
        client.list_dir_by_fid.return_value = [dict(file_name="snapshot", fid="new", size=24)]
        with self.assertRaises(QuarkAPIError):
            QuarkNetdiskClient.wait_until_listed(client, "dir", "snapshot", "new", 23)
        self.assertEqual(client.list_dir_by_fid.call_count, 4)


class AliasTests(unittest.TestCase):
    def test_temp_path_is_not_a_project(self):
        from smart_search import _score_text_with_type
        def score(text):
            return _score_text_with_type(text, "个人数字记忆", ["pdm"], [])[0]
        self.assertEqual(score("/tmp/pdm81/build"), 0)
        self.assertGreater(score("/tmp/pdm/build"), 0)


class PreviewTests(unittest.TestCase):
    def test_no_plaintext_file_without_session(self):
        import os
        import bridge
        with patch.dict(os.environ, {"PDM_PREVIEW_DIR": ""}), patch.object(bridge.tempfile, "mkdtemp") as create:
            result = bridge._preview_file_version_response(":memory:", {"filename": "note.txt", "content": "test"})
        self.assertIsNone(result["preview_file_path"])
        create.assert_not_called()
