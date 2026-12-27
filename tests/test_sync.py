import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import read_chats


class TestChatSync(unittest.TestCase):
    def setUp(self):
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        root = Path(temp_dir.name)
        self.output = root / "chat_data.json"
        self.favorites = root / "favorites.json"
        self.tags = root / "tags.json"
        chats = [
            {"fileId": "a", "fileName": "A", "modifiedDate": "2025-01-01"},
            {"fileId": "b", "fileName": "B", "modifiedDate": "2025-01-01"},
        ]
        self.output.write_text(json.dumps({"folderId": "folder", "chats": chats}), encoding="utf-8")
        self.favorites.write_text(json.dumps(["a", "b"]), encoding="utf-8")
        self.tags.write_text(json.dumps({"a": ["Work"], "b": ["Home"]}), encoding="utf-8")
        self.cached = {"id": "a", "name": "A", "modifiedTime": "2025-01-01"}
        self.changed = {"id": "b", "name": "B", "modifiedTime": "2025-01-02"}
        self.drive = Mock()

    def sync(self, *pages):
        def download(stream, payload):
            stream.write(payload)
            downloader = Mock()
            downloader.next_chunk.return_value = (None, True)
            return downloader

        self.drive.files().list().execute.side_effect = [
            {"files": [{"id": "folder"}]},
            *pages,
        ]
        with patch.multiple(
            read_chats,
            OUTPUT_FILE=str(self.output),
            FAVORITES_FILE=str(self.favorites),
            TAGS_FILE=str(self.tags),
            authenticate=Mock(return_value=object()),
            build=Mock(return_value=self.drive),
            get_thread_drive_service=Mock(return_value=self.drive),
            MediaIoBaseDownload=download,
        ):
            read_chats.main(interactive=False)

    def assert_sync_preserves_files(self, *pages):
        before = {path: path.read_bytes() for path in (self.output, self.favorites, self.tags)}
        with self.assertRaises(RuntimeError):
            self.sync(*pages)
        for path, contents in before.items():
            self.assertEqual(path.read_bytes(), contents, path.name)

    def test_download_timeout_preserves_map_favorites_and_tags(self):
        self.drive.files().get_media.side_effect = TimeoutError("Download timed out")
        self.assert_sync_preserves_files({"files": [self.cached, self.changed]})
        self.drive.files().get_media.assert_called_once_with(fileId="b")

    def test_unreadable_prompt_preserves_local_data(self):
        for payload in (b"{", b"{}"):
            with self.subTest(payload=payload):
                self.drive.files().get_media.return_value = payload
                self.assert_sync_preserves_files({"files": [self.cached, self.changed]})

    def test_incomplete_second_page_preserves_local_data(self):
        self.assert_sync_preserves_files(
            {"files": [self.cached], "nextPageToken": "second"},
            {"files": [], "incompleteSearch": True},
        )
        self.assertIn("incompleteSearch", self.drive.files().list.call_args.kwargs["fields"])

    def test_complete_sync_removes_deleted_chat_and_its_metadata(self):
        self.drive.files().get_media.return_value = b'{"chunkedPrompt":{"chunks":[]}}'
        self.sync({"files": [self.changed]})

        chats = json.loads(self.output.read_bytes())["chats"]
        self.assertEqual([chat["fileId"] for chat in chats], ["b"])
        self.assertEqual(chats[0]["modifiedDate"], self.changed["modifiedTime"])
        self.assertEqual(json.loads(self.favorites.read_bytes()), ["b"])
        self.assertEqual(json.loads(self.tags.read_bytes()), {"b": ["Home"]})


if __name__ == "__main__":
    unittest.main()
