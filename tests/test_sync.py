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
        self.tag_data = root / "tag_data.json"
        chats = [
            {"fileId": "a", "fileName": "A", "modifiedDate": "2025-01-01"},
            {"fileId": "b", "fileName": "B", "modifiedDate": "2025-01-01"},
        ]
        self.output.write_text(json.dumps({"folderId": "folder", "chats": chats}), encoding="utf-8")
        self.favorites.write_text(json.dumps(["a", "b"]), encoding="utf-8")
        self.tags.write_text(json.dumps({"a": ["Work"], "b": ["Home"]}), encoding="utf-8")
        self.cached = {"id": "a", "name": "A", "modifiedTime": "2025-01-01"}
        self.changed = {"id": "b", "name": "B", "modifiedTime": "2025-01-02"}
        self.folders = [{"files": [{"id": "folder"}]}]
        self.drive = Mock()

    def sync(self, *pages):
        def download(stream, payload):
            stream.write(payload)
            downloader = Mock()
            downloader.next_chunk.return_value = (None, True)
            return downloader

        self.drive.files.return_value.list.return_value.execute.side_effect = [*self.folders, *pages]
        with patch.multiple(
            read_chats,
            OUTPUT_FILE=str(self.output),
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
        self.assertFalse(self.tag_data.exists())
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

    def test_saved_folder_on_later_page_takes_priority(self):
        self.folders.insert(0, {"files": [{"id": "other"}], "nextPageToken": "next"})
        self.sync({"files": [self.cached]})
        calls = self.drive.files().list.call_args_list
        self.assertEqual(calls[-2].kwargs["pageToken"], "next")
        self.assertIn("'folder' in parents", calls[-1].kwargs["q"])
        self.assertEqual(json.loads(self.output.read_bytes())["folderId"], "folder")

    def test_unavailable_saved_folder_preserves_local_data(self):
        self.folders = [{"files": [{"id": "other"}]}]
        self.assert_sync_preserves_files({"files": [self.cached]})

    def test_first_sync_with_one_folder(self):
        self.output.unlink()
        self.favorites.unlink()
        self.tags.unlink()
        self.sync({"files": []})
        self.assertEqual(json.loads(self.output.read_bytes()), {"folderId": "folder", "chats": []})

    def test_missing_map_cannot_silently_prune_existing_marks(self):
        self.output.unlink()
        with self.assertRaisesRegex(RuntimeError, "previous chat map"):
            self.sync({"files": []})
        self.assertFalse(self.output.exists())
        self.assertEqual(json.loads(self.favorites.read_bytes()), ["a", "b"])
        self.assertFalse(self.tag_data.exists())

    def test_first_sync_requires_a_complete_unambiguous_search(self):
        self.output.unlink()
        for last_page in ({"files": [{"id": "other"}]}, {"incompleteSearch": True}):
            with self.subTest(last_page=last_page):
                self.folders = [{"files": [{"id": "folder"}], "nextPageToken": "next"}, last_page]
                with self.assertRaisesRegex(RuntimeError, "folder"):
                    self.sync({"files": []})
                self.assertFalse(self.output.exists())
                self.assertIn("incompleteSearch", self.drive.files().list.call_args.kwargs["fields"])

    def test_invalid_cache_cannot_reset_folder_selection(self):
        for data in (b"{", b'{"chats":[]}', b'{"folderId":"folder","chats":{}}'):
            with self.subTest(data=data):
                self.output.write_bytes(data)
                self.assert_sync_preserves_files({"files": [self.cached]})
        self.drive.files().list.assert_not_called()

    def test_complete_sync_removes_deleted_chat_and_its_metadata(self):
        self.drive.files().get_media.return_value = b'{"chunkedPrompt":{"chunks":[]}}'
        self.sync({"files": [self.changed]})

        chats = json.loads(self.output.read_bytes())["chats"]
        self.assertEqual([chat["fileId"] for chat in chats], ["b"])
        self.assertEqual(chats[0]["modifiedDate"], self.changed["modifiedTime"])
        self.assertEqual(json.loads(self.favorites.read_bytes()), ["b"])
        self.assertEqual(json.loads(self.tag_data.read_bytes()), {
            "tags": {"b": ["Home"]}, "allTags": ["Work", "Home"]
        })
        self.assertEqual(json.loads(self.tags.read_bytes()), {"a": ["Work"], "b": ["Home"]})


if __name__ == "__main__":
    unittest.main()
