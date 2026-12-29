import json
import sys
import tempfile
import unittest
from concurrent.futures import ProcessPoolExecutor
from multiprocessing import get_context
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import read_chats
import storage


def _edit_and_try_sync(output):
    with storage.locked(output.parent):
        storage.write_json(output.with_name("favorites.json"), ["b"])
    with patch.multiple(
        read_chats,
        OUTPUT_FILE=str(output),
        read_chat_map=Mock(side_effect=AssertionError("Concurrent sync read the map")),
        authenticate=Mock(side_effect=AssertionError("Concurrent sync reached authentication")),
    ):
        read_chats.main(interactive=False)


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

    def test_sync_blocks_other_processes_from_syncing_but_allows_edits(self):
        files = [self.cached, dict(self.cached, id="b", name="B")]

        def fetch_files(service, folder_id):
            other = pool.submit(_edit_and_try_sync, self.output)
            with self.assertRaisesRegex(RuntimeError, "already in progress"):
                other.result(timeout=10)
            return files

        with ProcessPoolExecutor(max_workers=1, mp_context=get_context("spawn")) as pool:
            with patch.object(read_chats, "fetch_all_files", fetch_files):
                self.sync()
        self.assertEqual(json.loads(self.favorites.read_bytes()), ["b"])
        saved = self.output.read_bytes()
        self.sync({"files": files})
        self.assertEqual(self.output.read_bytes(), saved)

    def test_sync_reclaims_only_a_local_stale_marker(self):
        marker = self.output.with_name(".chat-sync.active")
        marker.write_text("other-platform", encoding="ascii")
        with self.assertRaisesRegex(RuntimeError, "already in progress"):
            self.sync({"files": []})
        self.drive.files.assert_not_called()
        self.assertEqual(marker.read_text(encoding="ascii"), "other-platform")

        marker.write_text(sys.platform, encoding="ascii")
        with self.assertRaisesRegex(RuntimeError, "incomplete"):
            self.sync({"incompleteSearch": True})
        self.assertFalse(marker.exists())

    def test_empty_sync_marker_requires_manual_recovery(self):
        marker = self.output.with_name(".chat-sync.active")
        marker.touch()
        with self.assertRaises(RuntimeError) as raised:
            self.sync({"files": []})
        self.assertIn(marker.name, str(raised.exception))
        self.assertIn("stop all", str(raised.exception).lower())
        self.assertEqual(marker.read_bytes(), b"")
        self.drive.files.assert_not_called()

    def test_sync_rechecks_a_marker_another_platform_is_writing(self):
        marker = self.output.with_name(".chat-sync.active")
        marker.touch()
        with patch("storage.time.sleep", side_effect=lambda _: marker.write_bytes(b"other-platform")):
            with self.assertRaisesRegex(RuntimeError, "already in progress"):
                self.sync({"files": []})
        self.assertEqual(marker.read_bytes(), b"other-platform")

    def test_unreadable_prompt_preserves_local_data(self):
        for payload in (b"{", b"{}"):
            with self.subTest(payload=payload):
                self.drive.files().get_media.return_value = payload
                self.assert_sync_preserves_files({"files": [self.cached, self.changed]})

    def test_invalid_drive_id_cannot_trigger_cleanup(self):
        for file_id in (None, "", "prompts/", 42):
            with self.subTest(file_id=file_id):
                self.assert_sync_preserves_files({"files": [self.cached, {"id": file_id}]})

    def test_bad_branch_references_do_not_hide_chats_or_other_links(self):
        broken = [None, {}, {"promptId": None}, {"promptId": 42}, {"promptId": "prompts/ "},
                  {"promptId": "prompts/b"}]
        chunks = [{"branchParent": entry} for entry in broken]
        chunks.append({"branchChildren": [*broken, {"promptId": "prompts/a"}]})
        self.drive.files().get_media.return_value = json.dumps({"chunkedPrompt": {"chunks": chunks}}).encode()
        self.sync({"files": [self.cached, self.changed]})
        chats = {chat["fileId"]: chat for chat in json.loads(self.output.read_bytes())["chats"]}
        self.assertIsNone(chats["b"]["parent"])
        self.assertEqual(chats["b"]["children"], [{"id": "prompts/a"}])
        self.assertEqual(chats["a"]["parent"], {"id": "prompts/b", "inferred": True})

    def test_cache_hits_repair_metadata_from_drive_without_downloading(self):
        files = [dict(self.cached, createdTime="2024-12-01"), dict(self.changed, description="Updated")]
        self.output.write_bytes(b'{"folderId":"folder","chats":[]}')
        download = self.drive.files().get_media
        download.return_value = b'{"chunkedPrompt":{"chunks":[]}}'
        self.sync({"files": files})
        original = self.output.read_bytes()
        data = json.loads(original)
        for chat in data["chats"]:
            chat.update(createdDate=[], description={})
        self.output.write_text(json.dumps(data), encoding="utf-8")
        download.reset_mock()

        for _ in range(2):
            self.sync({"files": files})
            self.assertEqual(self.output.read_bytes(), original)
            download.assert_not_called()

    def test_invalid_drive_metadata_preserves_map_and_marks(self):
        for file in (self.cached, self.changed):
            for key, value in (("name", None), ("createdTime", []), ("modifiedTime", 42), ("description", {})):
                with self.subTest(file_id=file["id"], key=key):
                    self.assert_sync_preserves_files({"files": [{**file, key: value}]})
                    self.drive.files().get_media.assert_not_called()

    def test_file_extensions_only_trigger_downloads_during_cache_migration(self):
        files = [dict(self.cached, id=cid, name=name) for cid, name in (
            ("a", "Plan.txt"), ("b", "Notes.JSON"), ("c", "Draft.Lock"), ("d", "Other")
        )]
        chats = [dict(fileId=f["id"], fileName=f["name"], modifiedDate=f["modifiedTime"]) for f in files]
        self.output.write_text(json.dumps({"folderId": "folder", "chats": chats}), encoding="utf-8")
        download = self.drive.files().get_media
        download.return_value = b'{"chunkedPrompt":{"chunks":[]}}'

        self.sync({"files": files})
        self.assertCountEqual([call.kwargs["fileId"] for call in download.call_args_list], ["a", "b", "c"])
        migrated = self.output.read_bytes()

        download.reset_mock()
        self.sync({"files": files})
        download.assert_not_called()
        self.assertEqual(self.output.read_bytes(), migrated)

        files[0]["modifiedTime"] = "2025-01-02"
        self.sync({"files": files})
        download.assert_called_once_with(fileId="a")

    def test_legacy_and_invalid_links_are_refetched_once_and_preserve_explicit_parents(self):
        data = json.loads(self.output.read_bytes())
        data["chats"][1].update(parent={"id": "prompts/stale"})
        data["chats"].append({"fileId": "c", "fileName": "C", "modifiedDate": "2025-01-01",
                              "parent": {"id": None}, "children": [{"id": None}]})
        self.output.write_text(json.dumps(data), encoding="utf-8")
        files = [self.cached, dict(self.cached, id="b", name="B"), dict(self.cached, id="c", name="C")]
        self.drive.files().get_media.side_effect = TimeoutError()
        self.assert_sync_preserves_files({"files": files})
        self.drive.files().get_media.reset_mock()
        payloads = {
            "b": b'{"chunkedPrompt":{"chunks":[{"branchParent":{"promptId":"prompts/a"}},{"branchParent":{"promptId":null}}]}}',
            "c": b'{"chunkedPrompt":{"chunks":[{"branchChildren":[{"promptId":"prompts/b"}]}]}}',
        }
        self.drive.files().get_media.side_effect = lambda fileId: payloads[fileId]
        self.sync({"files": files})
        self.assertCountEqual([call.kwargs["fileId"] for call in self.drive.files().get_media.call_args_list], ["b", "c"])
        first = self.output.read_bytes()
        chats = {chat["fileId"]: chat for chat in json.loads(first)["chats"]}
        self.assertEqual(chats["b"]["parent"], {"id": "prompts/a", "inferred": False})
        self.assertIsNone(chats["c"]["parent"])
        self.drive.files().get_media.reset_mock()
        self.sync({"files": files})
        self.drive.files().get_media.assert_not_called()
        self.assertEqual(self.output.read_bytes(), first)

    def test_legacy_children_from_only_the_last_chunk_are_refetched_once(self):
        files = [dict(self.cached, id=cid, name=cid.upper()) for cid in "abcde"]
        chunks = [{"branchChildren": [{"promptId": f"prompts/{cid}"}]} for cid in "bc"]
        download = self.drive.files().get_media
        download.return_value = json.dumps({"chunkedPrompt": {"chunks": chunks}}).encode()
        for parent in (None, {"id": "prompts/d", "inferred": True}):
            with self.subTest(parent=parent):
                chats = [dict(fileId=f["id"], fileName=f["name"], modifiedDate=f["modifiedTime"]) for f in files]
                chats[0].update(parent=parent, children=[{"id": "prompts/c"}])
                chats[3].update(parent={"id": "prompts/e", "inferred": False},
                                children=[{"id": "prompts/a"}] if parent else [])
                self.output.write_text(json.dumps({"folderId": "folder", "chats": chats}), encoding="utf-8")

                self.sync({"files": files})
                download.assert_called_once_with(fileId="a")
                saved = json.loads(self.output.read_bytes())
                self.assertEqual(saved["cacheVersion"], read_chats.CACHE_VERSION)
                by_id = {chat["fileId"]: chat for chat in saved["chats"]}
                self.assertEqual(by_id["a"]["children"], [{"id": "prompts/b"}, {"id": "prompts/c"}])
                self.assertEqual(by_id["a"]["parent"], parent)
                self.assertEqual(by_id["b"]["parent"], {"id": "prompts/a", "inferred": True})
                download.reset_mock()
                self.sync({"files": files})
                download.assert_not_called()
                self.assertEqual(json.loads(self.output.read_bytes()), saved)

    def test_inferred_parent_is_rebuilt_when_only_the_parent_changes_or_disappears(self):
        parent = b'{"chunkedPrompt":{"chunks":[{"branchChildren":[{"promptId":"prompts/a"}]}]}}'
        root = b'{"chunkedPrompt":{"chunks":[]}}'
        self.output.write_bytes(b'{"folderId":"folder","chats":[]}')
        self.drive.files().get_media.side_effect = lambda fileId: parent if fileId == "b" else root
        self.sync({"files": [self.cached, self.changed]})
        child = json.loads(self.output.read_bytes())["chats"][-1]
        self.assertEqual(child["parent"], {"id": "prompts/b", "inferred": True})

        # The former parent removes its link. Two new parents claim the same child.
        files = [self.cached, dict(self.changed, modifiedTime="2025-01-03"),
                 dict(self.changed, id="c", name="C"), dict(self.changed, id="d", name="D")]
        self.drive.files().get_media.reset_mock()
        self.drive.files().get_media.side_effect = lambda fileId: parent if fileId in ("c", "d") else root
        self.sync({"files": files})
        incremental = json.loads(self.output.read_bytes())["chats"]
        self.assertEqual(incremental[-1]["parent"], {"id": "prompts/d", "inferred": True})
        self.assertEqual(self.drive.files().get_media.call_count, 3)
        self.output.write_bytes(b'{"folderId":"folder","chats":[]}')
        self.sync({"files": list(reversed(files))})
        full = json.loads(self.output.read_bytes())["chats"]
        self.assertEqual(full, incremental)
        self.drive.files().get_media.reset_mock()
        self.sync({"files": files[:2]})
        self.drive.files().get_media.assert_not_called()
        self.assertIsNone(json.loads(self.output.read_bytes())["chats"][-1]["parent"])

    def test_duplicate_drive_ids_across_pages_stop_sync_before_download_or_cleanup(self):
        for first, duplicate_id in ((self.cached, "a"), (self.changed, "prompts/b")):
            with self.subTest(duplicate_id=duplicate_id):
                self.assert_sync_preserves_files(
                    {"files": [first], "nextPageToken": "second"},
                    {"files": [dict(first, id=duplicate_id)]},
                )
                self.drive.files().get_media.assert_not_called()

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
        self.assertEqual(json.loads(self.output.read_bytes()), {
            "cacheVersion": read_chats.CACHE_VERSION, "folderId": "folder", "chats": []
        })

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
