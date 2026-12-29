import json
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import server


class TestServerEndpoints(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        base = patch.object(server, "BASE_DIR", self.root)
        base.start()
        self.addCleanup(base.stop)
        self.favorites = self.root / "favorites.json"
        self.assignments = self.root / "tags.json"
        self.catalog = self.root / "all_tags.json"
        self.tag_data = self.root / "tag_data.json"
        self.chat_map = self.root / "chat_data.json"
        self.set_chats("a", "b", "c")
        self.favorites.write_text('["a"]', encoding="utf-8")
        self.assignments.write_text('{"a":["Work"],"b":["Work","Home"]}', encoding="utf-8")
        self.catalog.write_text('["Work","Home"]', encoding="utf-8")
        self.client = server.app.test_client()

    def set_chats(self, *ids):
        data = {"folderId": "folder", "chats": [{"fileId": chat_id} for chat_id in ids]}
        self.chat_map.write_text(json.dumps(data), encoding="utf-8")

    def test_serve_index(self):
        with self.client.get("/") as response:
            self.assertEqual(response.status_code, 200)
            self.assertIn(b"AI Studio Chat Visualizer", response.data)

    def test_get_favorites(self):
        self.assertEqual(self.client.get("/api/favorites").get_json(), ["a"])

    def test_empty_state_marker_returns_recovery_instructions(self):
        marker = self.root / ".chat-state.active"
        marker.touch()
        response = self.client.get("/api/favorites")
        self.assertEqual(response.status_code, 503)
        self.assertIn(marker.name, response.get_json()["message"])
        self.assertIn("stop all", response.get_json()["message"].lower())
        self.assertEqual(marker.read_bytes(), b"")

    def test_missing_files_start_empty(self):
        for path in (self.favorites, self.assignments, self.catalog):
            path.unlink()
        self.assertEqual(self.client.get("/api/favorites").get_json(), [])
        self.assertEqual(self.client.get("/api/tag-data").get_json(), {"tags": {}, "allTags": []})
        self.assertFalse(self.tag_data.exists())

    def test_corrupted_favorites_are_not_replaced(self):
        for original in (b'["a",', b'{}', b'[""]', b'null', b'\xff'):
            with self.subTest(original=original), self.assertLogs(server.app.logger, level="ERROR"):
                self.favorites.write_bytes(original)
                self.assertEqual(self.client.get("/api/favorites").status_code, 500)
                response = self.client.patch("/api/favorites", json={"chatId": "b", "favorite": True})
                self.assertEqual(response.status_code, 500)
                self.assertEqual(self.favorites.read_bytes(), original)

    def test_invalid_tags_do_not_fall_back_or_migrate(self):
        for path, original in ((self.catalog, b'{}'), (self.assignments, b'{"a":"Work"}'),
                               (self.tag_data, b'{'), (self.tag_data, b'null'), (self.tag_data, b'{"tags":{}}')):
            with self.subTest(path=path, data=original), self.assertLogs(server.app.logger, level="ERROR"):
                previous = path.read_bytes() if path.exists() else None
                path.write_bytes(original)
                self.assertEqual(self.client.get("/api/tag-data").status_code, 500)
                response = self.client.patch("/api/all-tags", json={"tag": "Work", "present": False})
                self.assertEqual(response.status_code, 500)
                self.assertEqual(path.read_bytes(), original)
                if previous is not None:
                    self.assertFalse(self.tag_data.exists())
                    path.write_bytes(previous)
                else:
                    path.unlink()

    def test_bulk_replacements_are_rejected(self):
        for endpoint, payload in (("favorites", []), ("tags", {}), ("all-tags", [])):
            with self.subTest(endpoint=endpoint):
                self.assertEqual(self.client.post("/api/" + endpoint, json=payload).status_code, 405)

    def test_rejects_invalid_changes(self):
        for endpoint, payload in (
            ("favorites", []), ("favorites", {"chatId": "", "favorite": True}),
            ("favorites", {"chatId": "a", "favorite": 1}),
            ("tags", {"chatId": "a", "tag": "", "assigned": True}),
            ("tags", {"chatId": 0, "tag": "Work", "assigned": True}),
            ("tags", {"chatId": "a", "tag": "Work", "assigned": "false"}),
            ("all-tags", {"tag": "x" * 101, "present": True}),
            ("all-tags", {"tag": "Work"}),
        ):
            with self.subTest(endpoint=endpoint, payload=payload):
                self.assertEqual(self.client.patch("/api/" + endpoint, json=payload).status_code, 400)
        self.assertEqual(self.client.patch("/api/favorites", data="text").status_code, 400)
        self.assertFalse(self.tag_data.exists())

    def test_tabs_change_individual_favorites_without_replacing_each_other(self):
        second = server.app.test_client()
        for client in (self.client, second):
            self.assertEqual(client.get("/api/favorites").get_json(), ["a"])
        for client, chat in ((self.client, "b"), (second, "c"), (second, "c")):
            result = client.patch("/api/favorites", json={"chatId": chat, "favorite": True})
            self.assertEqual(result.status_code, 200)
        self.assertEqual(result.get_json()["favorites"], ["a", "b", "c"])
        second.patch("/api/favorites", json={"chatId": "b", "favorite": False})
        self.assertEqual(json.loads(self.favorites.read_bytes()), ["a", "c"])

    def test_parallel_edits_survive(self):
        def edit(chat):
            client = server.app.test_client()
            fav = client.patch("/api/favorites", json={"chatId": chat, "favorite": True})
            tag = client.patch("/api/tags", json={"chatId": chat, "tag": "Home", "assigned": True})
            return fav.status_code, tag.status_code

        chats = [str(i) for i in range(8)]
        self.set_chats("a", "b", *chats)
        with ThreadPoolExecutor(max_workers=4) as pool:
            self.assertEqual(list(pool.map(edit, chats)), [(200, 200)] * len(chats))
        self.assertCountEqual(json.loads(self.favorites.read_bytes()), ["a", *chats])
        assignments = json.loads(self.tag_data.read_bytes())["tags"]
        self.assertTrue(all(assignments[chat] == ["Home"] for chat in chats))

    def test_stale_tab_cannot_restore_marks_after_sync(self):
        with self.client.get("/chat_data.json") as response:
            self.assertIn({"fileId": "c"}, response.get_json()["chats"])
        self.set_chats("a", "b")
        for endpoint, change in (("favorites", {"favorite": True}), ("tags", {"tag": "Home", "assigned": True})):
            response = self.client.patch("/api/" + endpoint, json={"chatId": "c", **change})
            self.assertEqual(response.status_code, 409)
        self.assertEqual(self.client.get("/api/favorites").get_json(), ["a"])
        self.assertFalse(self.tag_data.exists())

    def test_missing_or_unreadable_map_blocks_new_marks(self):
        new_favorite = {"chatId": "b", "favorite": True}
        self.chat_map.unlink()
        self.assertEqual(self.client.patch("/api/favorites", json=new_favorite).status_code, 409)
        self.chat_map.write_bytes(b'{"chats":null}')
        with self.assertLogs(server.app.logger, level="ERROR"):
            self.assertEqual(self.client.patch("/api/favorites", json=new_favorite).status_code, 500)
        self.assertEqual(self.client.get("/api/favorites").get_json(), ["a"])

    def test_legacy_reads_and_first_write_preserve_both_originals(self):
        originals = [self.assignments.read_bytes(), self.catalog.read_bytes()]
        self.assertEqual(self.client.get("/api/tags").get_json(), json.loads(originals[0]))
        self.assertEqual(self.client.get("/api/all-tags").get_json(), json.loads(originals[1]))
        self.assertFalse(self.tag_data.exists())
        response = self.client.patch("/api/all-tags", json={"tag": "Work", "present": False})
        expected = {"tags": {"a": [], "b": ["Home"]}, "allTags": ["Home"]}
        self.assertEqual(response.get_json(), expected)
        self.assertEqual(json.loads(self.tag_data.read_bytes()), expected)
        self.assertEqual([self.assignments.read_bytes(), self.catalog.read_bytes()], originals)
        self.assertEqual(self.client.get("/api/tag-data").get_json(), expected)
        stale = self.client.patch("/api/tags", json={"chatId": "a", "tag": "Work", "assigned": True})
        self.assertEqual(stale.status_code, 409)
        self.assertEqual(json.loads(self.tag_data.read_bytes()), expected)

    def test_add_and_remove_one_tag(self):
        self.client.patch("/api/all-tags", json={"tag": "New", "present": True})
        change = {"chatId": "a", "tag": "New", "assigned": True}
        for _ in range(2):
            response = self.client.patch("/api/tags", json=change)
            self.assertEqual(response.get_json()["tags"]["a"], ["Work", "New"])
        response = self.client.patch("/api/tags", json={**change, "assigned": False})
        self.assertEqual(response.get_json()["tags"]["a"], ["Work"])
        self.assertIn("New", response.get_json()["allTags"])

    def test_failed_tag_deletion_preserves_catalog_and_assignments(self):
        for migrated in (False, True):
            if migrated:
                self.client.patch("/api/all-tags", json={"tag": "New", "present": True})
            before = self.client.get("/api/tag-data").get_json()
            with patch("storage.os.replace", side_effect=OSError("Disk full")), self.assertLogs(server.app.logger):
                response = self.client.patch("/api/all-tags", json={"tag": "Work", "present": False})
            self.assertEqual(response.status_code, 500)
            self.assertEqual(self.tag_data.exists(), migrated)
            self.assertEqual(self.client.get("/api/tag-data").get_json(), before)
            self.assertFalse(list(self.root.glob("*.tmp")))

    def test_refresh_status(self):
        response = self.client.get("/api/refresh-status")
        self.assertEqual(response.status_code, 200)
        data = response.get_json()
        self.assertIn("status", data)
        self.assertIn("message", data)


if __name__ == "__main__":
    unittest.main()
