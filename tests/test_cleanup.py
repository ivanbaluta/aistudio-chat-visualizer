import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from read_chats import save_sync


class TestSyncCleanup(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.output = root / "chat_data.json"
        self.favorites = root / "favorites.json"
        self.tags = root / "tag_data.json"
        self.previous = b'{"folderId":"folder","chats":[{"fileId":"a"},{"fileId":"b"}]}'
        self.output.write_bytes(self.previous)
        self.favorites.write_bytes(b'["a","b"]')
        self.tags.write_bytes(b'{"tags":{"a":["Work"],"b":["Home"]},"allTags":["Work","Home"]}')

    def sync(self, *ids):
        save_sync(self.output, self.previous, "folder", [{"fileId": cid} for cid in ids])

    def test_removes_orphans_but_preserves_catalog_and_new_assignments(self):
        # The user changed favorites and tags while files were downloading.
        self.favorites.write_bytes(b'["b"]')
        self.tags.write_bytes(b'{"tags":{"a":["Work"],"b":["Home","Work"]},"allTags":["Work","Home"]}')
        self.sync("b")
        self.assertEqual(json.loads(self.favorites.read_bytes()), ["b"])
        self.assertEqual(json.loads(self.tags.read_bytes()), {
            "tags": {"b": ["Home", "Work"]}, "allTags": ["Work", "Home"]
        })

    def test_removes_only_deleted_favorites(self):
        self.sync("a")
        self.assertEqual(json.loads(self.favorites.read_bytes()), ["a"])

    def test_preserves_unchanged_files_and_guards_against_empty_map(self):
        for ids in (("a", "b"), ()):
            with self.subTest(ids=ids):
                self.output.write_bytes(self.previous)
                before = [self.favorites.read_bytes(), self.tags.read_bytes()]
                self.sync(*ids)
                self.assertEqual([self.favorites.read_bytes(), self.tags.read_bytes()], before)

    def test_missing_files_are_not_created_by_cleanup(self):
        self.favorites.unlink()
        self.tags.unlink()
        self.sync("a")
        self.assertFalse(self.favorites.exists())
        self.assertFalse(self.tags.exists())

    def test_corrupt_data_stops_sync_before_any_write(self):
        for path in (self.favorites, self.tags):
            with self.subTest(path=path):
                original = path.read_bytes()
                path.write_bytes(b"{")
                before = [self.favorites.read_bytes(), self.tags.read_bytes()]
                with self.assertRaises(json.JSONDecodeError):
                    self.sync("a")
                self.assertEqual(self.output.read_bytes(), self.previous)
                self.assertEqual([self.favorites.read_bytes(), self.tags.read_bytes()], before)
                path.write_bytes(original)

    def test_stale_sync_cannot_undo_a_newer_sync(self):
        self.sync("a", "b", "c")
        self.favorites.write_bytes(b'["c"]')
        with self.assertRaisesRegex(RuntimeError, "Another sync"):
            self.sync("a", "b")
        self.assertEqual(json.loads(self.output.read_bytes())["chats"][-1]["fileId"], "c")
        self.assertEqual(self.favorites.read_bytes(), b'["c"]')


if __name__ == "__main__":
    unittest.main()
