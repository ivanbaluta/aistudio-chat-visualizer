import hashlib
import json
import os
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from threading import Event
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import read_chats
import server
import storage


class TestBackups(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(server, "BASE_DIR", self.root))
        self.client = server.app.test_client()
        self.map = self.root / "chat_data.json"
        self.favorites = self.root / "favorites.json"
        self.tags = self.root / "tag_data.json"
        self.chats = [{"fileId": "a", "fileName": "First"}, {"fileId": "b", "fileName": "Second"}]
        self.original = {"cacheVersion": read_chats.CACHE_VERSION, "folderId": "folder", "chats": self.chats}
        self.tag_data = {"tags": {"a": ["Work"], "b": ["Work"]}, "allTags": ["Work", "Home", "Other"]}
        self.map.write_text(json.dumps(self.original), encoding="utf-8")
        self.favorites.write_bytes(b'["b"]')
        self.tags.write_text(json.dumps(self.tag_data), encoding="utf-8")

    def listing(self):
        response = self.client.get("/api/backups")
        self.assertEqual(response.status_code, 200)
        return response.get_json()

    def create(self):
        response = self.client.post("/api/backups", json={})
        self.assertEqual(response.status_code, 201)
        return response.get_json()["backup"]

    def restore(self, item):
        response = self.client.post("/api/backups/restore", json={"id": item["id"], "confirmed": True})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["status"], "success")

    def assert_original(self):
        self.assertEqual(self.client.get("/chat_data.json").get_json(), self.original)
        self.assertEqual(self.client.get("/api/favorites").get_json(), ["b"])
        self.assertEqual(self.client.get("/api/tag-data").get_json(), self.tag_data)

    def test_manual_snapshot_and_undo_restore(self):
        item = self.create()
        self.assertEqual(item["reason"], "manual")
        self.assertTrue(item["createdAt"])
        self.assertEqual((item["chats"], item["favorites"], item["tags"]), (2, 1, 3))
        self.favorites.write_bytes(b'["a"]')
        self.restore(item)
        self.assert_original()
        undo, manual = self.listing()["backups"]
        self.assertEqual(manual, item)
        self.assertEqual(undo["reason"], "restore")
        self.restore(undo)
        self.assertEqual(self.client.get("/api/favorites").get_json(), ["a"])

    def test_backups_do_not_include_secrets_or_expose_data_over_http(self):
        for name in ("token.json", "credentials.json", "other.json"):
            (self.root / name).write_text('{"private":"do-not-copy"}', encoding="utf-8")
        item = self.create()
        path, = (self.root / "backups").iterdir()
        self.assertNotIn(b"do-not-copy", path.read_bytes())
        self.assertNotIn("First", json.dumps(self.listing()))
        self.assertEqual(self.client.get("/backups/" + path.name).status_code, 404)
        self.assertEqual(self.client.get("/api/backups/" + item["id"]).status_code, 404)

    def test_rotation_only_prunes_old_automatic_backups(self):
        manual = self.create()
        keep = self.root / "backups" / "unrelated.json"
        keep.write_bytes(b"{}")
        for n in range(32):
            edit = {"chatId": "a", "favorite": n % 2 == 0}
            self.assertEqual(self.client.patch("/api/favorites", json=edit).status_code, 200)
            if n == 0:
                first = self.listing()["backups"][0]
        items = self.listing()["backups"]
        self.assertEqual(len(items), 31)
        self.assertEqual(items[-1], manual)
        self.assertNotIn(first, items)
        self.assertEqual(keep.read_bytes(), b"{}")
        oldest = items[-2]
        self.favorites.write_bytes(b"[]")
        self.restore(oldest)
        items = self.listing()["backups"]
        self.assertEqual(len(items), 31)
        self.assertIn(oldest, items)
        self.assertEqual(items[0]["reason"], "restore")
        self.assertIn(manual, items)

    def test_clock_rollback_preserves_undo_after_further_edits(self):
        manual = self.create()

        def add_tag(tag):
            version = self.client.get("/api/tag-data").headers["X-Restore-Version"]
            response = self.client.patch("/api/all-tags", json={"tag": tag, "present": True},
                                         headers={"X-Restore-Version": version})
            self.assertEqual(response.status_code, 200)

        with patch("backups.datetime", wraps=datetime) as clock:
            clock.now.return_value = datetime(2026, 12, 30, tzinfo=UTC)
            for n in range(30):
                add_tag(f"Tag {n}")
            before = self.client.get("/api/tag-data").get_json()

            clock.now.return_value = datetime(2026, 12, 29, tzinfo=UTC)
            self.restore(manual)
            items = self.listing()["backups"]
            undo = items[0]
            self.assertEqual(undo["reason"], "restore")
            self.assertLess(undo["createdAt"], items[1]["createdAt"])
            add_tag("After restore")
            add_tag("One more change")
            items = self.listing()["backups"]
            self.assertEqual(len(items), 31)
            self.assertEqual(items[2], undo)
            self.restore(undo)
            self.assertEqual(self.client.get("/api/tag-data").get_json(), before)

    def test_old_ids_still_restore_and_same_time_snapshots_are_distinct(self):
        root = self.root / "backups"
        root.mkdir()
        legacy = {
            "version": 1, "createdAt": "2099-01-01T00:00:00.000000+00:00", "reason": "manual",
            "files": {"chat_data.json": self.original, "favorites.json": ["a"], "tag_data.json": self.tag_data},
        }
        payload = json.dumps(legacy).encode()
        legacy_id = "20990101T000000000000Z-manual-" + hashlib.sha256(payload).hexdigest()[:16]
        (root / f"{legacy_id}.json").write_bytes(payload)
        with patch("backups.datetime", wraps=datetime) as clock:
            clock.now.return_value = datetime(2026, 12, 29, tzinfo=UTC)
            first = self.create()
            second = self.create()
        self.assertNotEqual(first["id"], second["id"])
        newest, previous, oldest = self.listing()["backups"]
        self.assertEqual([newest, previous], [second, first])
        self.assertEqual(oldest["id"], legacy_id)
        self.restore(oldest)
        self.assertEqual(self.client.get("/api/favorites").get_json(), ["a"])

    def test_backup_write_failure_stops_edits_and_sync(self):
        (self.root / "backups").write_bytes(b"not a directory")
        with self.assertLogs(server.app.logger, level="ERROR"):
            edit = {"chatId": "a", "favorite": True}
            self.assertEqual(self.client.patch("/api/favorites", json=edit).status_code, 500)
        with self.assertRaises(OSError):
            read_chats.save_sync(self.map, self.map.read_bytes(), "folder", self.chats[:1])
        self.assert_original()

    def test_restore_failure_rolls_back_all_files_and_keeps_selected_backup(self):
        item = self.create()
        self.map.unlink()
        self.favorites.write_bytes(b"[]")
        replace = os.replace

        def fail_tags(source, target):
            if Path(target) == self.tags:
                raise PermissionError("Busy")
            replace(source, target)

        with patch("storage.os.replace", side_effect=fail_tags), self.assertLogs(server.app.logger):
            response = self.client.post("/api/backups/restore", json={"id": item["id"], "confirmed": True})
        self.assertEqual(response.status_code, 500)
        self.assertFalse(self.map.exists())
        self.assertEqual(self.favorites.read_bytes(), b"[]")
        self.assertEqual(self.listing()["backups"], [{**item, "folderId": "folder"}])
        stale = self.client.patch("/api/all-tags", json={"tag": "Work", "present": False})
        self.assertEqual(stale.status_code, 409)
        self.restore(item)
        self.assert_original()

    def test_failed_version_write_leaves_all_data_and_previous_version_intact(self):
        item = self.create()
        self.restore(item)
        self.map.write_text(json.dumps(dict(self.original, chats=self.chats[:1])), encoding="utf-8")
        self.favorites.write_bytes(b"[]")
        self.tags.write_bytes(b'{"tags": {}, "allTags": []}')
        marker = self.root / ".chat-restore.json"
        before = {path: path.read_bytes() for path in (self.map, self.favorites, self.tags, marker)}
        replace = os.replace

        def fail_version(source, target):
            if Path(target) == marker:
                raise PermissionError("Busy")
            replace(source, target)

        with patch("storage.os.replace", side_effect=fail_version), self.assertLogs(server.app.logger):
            response = self.client.post("/api/backups/restore", json={"id": item["id"], "confirmed": True})
        self.assertEqual(response.status_code, 500)
        self.assertEqual({path: path.read_bytes() for path in before}, before)
        self.assertEqual(self.listing()["backups"], [item])

    def test_restore_rewrites_equivalent_utf16_map_in_utf8_without_an_extra_backup(self):
        item = self.create()
        self.map.write_text(json.dumps(self.original), encoding="utf-16")
        self.restore(item)
        response = self.client.get("/chat_data.json")
        self.assertEqual(json.loads(response.data.decode("utf-8")), self.original)
        self.assertEqual(self.listing()["backups"], [item])

    def test_tag_deletion_queued_during_restore_cannot_remove_restored_assignments(self):
        body = {"id": self.create()["id"], "confirmed": True}
        self.tags.write_text(json.dumps(dict(self.tag_data, tags={})), encoding="utf-8")
        other = server.app.test_client()
        previous = other.get("/api/tag-data")
        self.assertEqual(previous.get_json()["tags"], {})
        headers = {"X-Restore-Version": previous.headers["X-Restore-Version"]}
        writing, queued = Event(), Event()
        write, lock = storage.write_sync_files, storage.locked

        def pause_restore(updates):
            if self.map in updates:
                writing.set()
                self.assertTrue(queued.wait(5))
            write(updates)

        @contextmanager
        def observe_lock(directory):
            if writing.is_set():
                queued.set()
            with lock(directory):
                yield

        with (patch.object(storage, "write_sync_files", pause_restore),
              patch.object(storage, "locked", observe_lock), ThreadPoolExecutor(2) as pool):
            restore = pool.submit(self.client.post, "/api/backups/restore", json=body)
            self.assertTrue(writing.wait(5))
            edit = pool.submit(other.patch, "/api/all-tags", headers=headers, json={"tag": "Work", "present": False})
            self.assertEqual(restore.result(timeout=10).status_code, 200)
            rejected = edit.result(timeout=10)
        self.assertEqual(rejected.status_code, 409)
        self.assertEqual(rejected.get_json()["code"], "stale_restore")
        self.assert_original()

    def test_only_a_fresh_snapshot_can_edit_after_each_restore(self):
        item = self.create()
        header = "X-Restore-Version"
        self.restore(item)
        old = self.client.get("/api/favorites").headers[header]
        self.restore(item)
        current = self.client.get("/chat_data.json").headers[header]
        self.assertNotEqual(current, old)
        for url in ("/api/favorites", "/api/tags", "/api/all-tags", "/api/tag-data"):
            response = self.client.get(url)
            self.assertEqual(response.headers[header], current)
            self.assertTrue(response.cache_control.no_store)
        for url, edit in (
            ("/api/favorites", {"chatId": "b", "favorite": False}),
            ("/api/tags", {"chatId": "a", "tag": "Work", "assigned": False}),
            ("/api/all-tags", {"tag": "Work", "present": False}),
        ):
            for headers in ({}, {header: old}):
                response = self.client.patch(url, json=edit, headers=headers)
                self.assertEqual(response.status_code, 409)
                self.assertEqual(response.get_json()["code"], "stale_restore")
        self.assert_original()
        self.assertEqual(self.listing()["backups"], [item])
        edit = {"chatId": "b", "favorite": False}
        response = self.client.patch("/api/favorites", json=edit, headers={header: current})
        self.assertEqual(response.get_json()["favorites"], [])
        self.map.unlink()
        missing = self.client.get("/chat_data.json")
        self.assertEqual(missing.status_code, 404)
        self.assertEqual(missing.headers[header], current)

    def test_invalid_restore_version_blocks_edits_but_allows_recovery(self):
        item = self.create()
        (self.root / ".chat-restore.json").write_bytes(b'"0"')
        with self.assertLogs(server.app.logger):
            response = self.client.patch("/api/all-tags", json={"tag": "Work", "present": False})
        self.assertEqual(response.status_code, 500)
        self.assertEqual(json.loads(self.tags.read_bytes()), self.tag_data)
        self.restore(item)
        self.assert_original()

    def test_legacy_tags_survive_migration_and_global_tag_deletion(self):
        self.tags.unlink()
        for key, name in (("tags", "tags.json"), ("allTags", "all_tags.json")):
            (self.root / name).write_text(json.dumps(self.tag_data[key]), encoding="utf-8")
        for _ in range(2):
            response = self.client.patch("/api/all-tags", json={"tag": "Work", "present": False})
            self.assertEqual(response.status_code, 200)
        self.assertNotIn("Work", response.get_json()["allTags"])
        item, = self.listing()["backups"]
        self.assertEqual(item["reason"], "tags")
        self.restore(item)
        self.assert_original()
        self.assertEqual(json.loads(self.tags.read_bytes()), self.tag_data)

    def test_favorite_and_assignment_edits_skip_repeated_requests(self):
        for url, change in (
            ("/api/favorites", {"chatId": "a", "favorite": True}),
            ("/api/tags", {"chatId": "a", "tag": "Home", "assigned": True}),
        ):
            for _ in range(2):
                self.assertEqual(self.client.patch(url, json=change).status_code, 200)
        tags, favorites = self.listing()["backups"]
        self.assertEqual([tags["reason"], favorites["reason"]], ["tags", "favorites"])
        self.restore(tags)
        self.assertEqual(self.client.get("/api/favorites").get_json(), ["b", "a"])
        self.assertEqual(self.client.get("/api/tag-data").get_json(), self.tag_data)
        self.restore(favorites)
        self.assert_original()

    def test_sync_snapshots_before_pruning_and_skips_unchanged_data(self):
        for chats in (self.chats, self.chats[:1], self.chats[:1]):
            read_chats.save_sync(self.map, self.map.read_bytes(), "folder", chats)
        self.assertEqual(self.client.get("/api/favorites").get_json(), [])
        self.assertNotIn("b", self.client.get("/api/tag-data").get_json()["tags"])
        item, = self.listing()["backups"]
        self.assertEqual(item["reason"], "sync")
        self.restore(item)
        self.assert_original()

    def test_missing_or_broken_local_files_do_not_block_recovery(self):
        item = self.create()
        for missing in (True, False):
            with self.subTest(missing=missing):
                for path in (self.map, self.favorites, self.tags):
                    if missing:
                        path.unlink()
                    else:
                        path.write_bytes(b"{")
                listing = self.listing()
                self.assertFalse(listing["folderKnown"])
                self.assertIn({**item, "folderId": "folder"}, listing["backups"])
                self.restore(item)
                self.assert_original()

    def test_list_shows_each_source_folder_only_when_the_current_folder_is_unknown(self):
        first = self.create()
        self.map.write_text(json.dumps(dict(self.original, folderId="other")), encoding="utf-8")
        second = self.create()
        self.assertEqual(self.listing()["backups"], [second, first])
        self.map.write_bytes(b"{")
        # The map disappeared after the dialog opened without showing the source folder.
        body = {"id": first["id"], "confirmed": True, "folderKnown": True}
        self.assertEqual(self.client.post("/api/backups/restore", json=body).status_code, 409)
        self.assertEqual(self.listing()["backups"], [
            {**second, "folderId": "other"}, {**first, "folderId": "folder"}
        ])
        self.restore(first)
        self.assertEqual(self.listing()["backups"], [second, first])
        self.assert_original()

    def test_broken_snapshot_is_skipped_and_cannot_be_restored(self):
        broken = self.create()
        path, = (self.root / "backups").glob("*.json")
        path.write_bytes(b"{")
        good = self.create()
        listing = self.listing()
        self.assertEqual(listing["backups"], [good])
        self.assertEqual(listing["invalidCount"], 1)
        response = self.client.post("/api/backups/restore", json={"id": broken["id"], "confirmed": True})
        self.assertIn(response.status_code, (400, 404, 409, 422))
        self.assert_original()

    def test_restore_only_uses_files_listed_in_the_backup_directory(self):
        item = self.create()
        self.favorites.write_bytes(b"[]")
        body = {"id": item["id"], "confirmed": True}
        # Keep the file on disk so opening a path built from the request would succeed.
        with patch.object(Path, "iterdir", return_value=iter(())):
            response = self.client.post("/api/backups/restore", json=body)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.favorites.read_bytes(), b"[]")
        self.assertEqual(self.listing()["backups"], [item])
        self.restore(item)
        self.assert_original()

    def test_changed_snapshot_with_valid_json_is_rejected(self):
        item = self.create()
        path, = (self.root / "backups").glob("*.json")
        path.write_bytes(path.read_bytes().replace(b"First", b"Different"))
        self.assertEqual(self.listing()["invalidCount"], 1)
        response = self.client.post("/api/backups/restore", json={"id": item["id"], "confirmed": True})
        self.assertEqual(response.status_code, 400)
        self.assert_original()

    def test_invalid_data_cannot_be_saved_manually_but_can_be_recovered(self):
        item = self.create()
        for original in (b"\xff", b"{", json.dumps(dict(self.original, chats=self.chats * 2)).encode(),
                         json.dumps(dict(self.original, extra="\ud800")).encode(),
                         json.dumps(dict(self.original, extra=float("nan"))).encode()):
            with self.subTest(original=original):
                self.map.write_bytes(original)
                self.assertEqual(self.client.post("/api/backups", json={}).status_code, 400)
                self.restore(item)
                self.assert_original()
                copies = (self.root / "backups").glob("recovery-*/chat_data.json")
                self.assertIn(original, [path.read_bytes() for path in copies])

    def test_restore_conflicts_with_sync_and_different_folder(self):
        body = {"id": self.create()["id"], "confirmed": True}
        self.favorites.write_bytes(b'[]')
        with storage.sync_lock(self.root):
            self.assertEqual(self.client.post("/api/backups/restore", json=body).status_code, 409)
        self.map.write_text(json.dumps(dict(self.original, folderId="different")), encoding="utf-8-sig")
        self.assertTrue(self.listing()["folderKnown"])
        self.assertEqual(self.client.post("/api/backups/restore", json=body).status_code, 409)
        self.assertEqual(json.loads(self.map.read_bytes())["folderId"], "different")
        self.assertEqual(self.favorites.read_bytes(), b'[]')

    def test_restore_requires_json_valid_id_and_explicit_confirmation(self):
        item = self.create()
        url = "/api/backups/restore"
        self.favorites.write_bytes(b'[]')
        for endpoint in ("/api/backups", url):
            self.assertIn(self.client.post(endpoint, data="{}").status_code, (400, 415))
        for body in ({"id": item["id"]}, {"id": item["id"], "confirmed": 1},
                     {"id": "../favorites.json", "confirmed": True}, {"id": [], "confirmed": True}):
            with self.subTest(body=body):
                self.assertIn(self.client.post(url, json=body).status_code, (400, 404))
        self.assertEqual(self.favorites.read_bytes(), b'[]')
        self.assertEqual(self.listing()["backups"], [item])


if __name__ == "__main__":
    unittest.main()
