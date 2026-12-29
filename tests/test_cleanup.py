import json
import sys
import tempfile
import unittest
from os import replace
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from read_chats import save_sync


def block_cleanup(pattern):
    unlink = Path.unlink

    def unlink_unlocked(path, **kwargs):
        if path.match(pattern) and path.exists():
            raise PermissionError("File in use")
        return unlink(path, **kwargs)

    return patch.object(Path, "unlink", unlink_unlocked)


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

    def assert_rollback_and_retry(self, blocked):
        root = self.output.parent
        error = PermissionError(f"Cannot replace {blocked.name}")

        def replace_unlocked(source, target):
            if Path(target) == blocked:
                raise error
            replace(source, target)

        def snapshot():
            return {path.name: path.read_bytes() for path in root.glob("*.json")}

        before = snapshot()
        with patch("storage.os.replace", side_effect=replace_unlocked), self.assertRaises(PermissionError) as raised:
            self.sync("a")
        self.assertIs(raised.exception, error)
        self.assertEqual(snapshot(), before)
        self.assertFalse(list(root.glob("*.tmp")))

        self.sync("a")
        self.assertEqual(json.loads(self.output.read_bytes())["chats"], [{"fileId": "a"}])
        self.assertEqual(json.loads(self.favorites.read_bytes()), ["a"])
        self.assertEqual(json.loads(self.tags.read_bytes())["tags"], {"a": ["Work"]})

    def test_failed_favorites_write_restores_chat_map(self):
        self.assert_rollback_and_retry(self.favorites)

    def test_failed_tag_write_restores_chat_map_and_favorites(self):
        self.assert_rollback_and_retry(self.tags)

    def test_failed_backup_cleanup_warns_and_preserves_successful_sync(self):
        with block_cleanup("chat_data.json.*.tmp"), self.assertLogs("storage", level="WARNING") as logs:
            self.sync("a")
        self.assertEqual(json.loads(self.output.read_bytes())["chats"], [{"fileId": "a"}])
        self.assertEqual(json.loads(self.favorites.read_bytes()), ["a"])
        self.assertEqual(json.loads(self.tags.read_bytes())["tags"], {"a": ["Work"]})
        backup, = self.output.parent.glob("*.tmp")
        self.assertEqual(backup.read_bytes(), self.previous)
        self.assertIn(backup.name, logs.output[0])

    def test_failed_temp_cleanup_preserves_the_write_error(self):
        error = OSError("Cannot replace chat map")
        with (
            patch("storage.os.replace", side_effect=error),
            block_cleanup("*.tmp"),
            self.assertLogs("storage", level="WARNING") as logs,
            self.assertRaises(OSError) as raised,
        ):
            self.sync("a", "b")
        self.assertIs(raised.exception, error)
        self.assertEqual(self.output.read_bytes(), self.previous)
        temporary, = self.output.parent.glob("*.tmp")
        self.assertIn(temporary.name, logs.output[0])

    def test_failed_rollback_keeps_the_original_and_restores_other_files(self):
        original = self.favorites.read_bytes()

        def replace_unlocked(source, target):
            if target == self.tags or (target == self.favorites and self.favorites.read_bytes() != original):
                raise PermissionError("File in use")
            replace(source, target)

        with (
            patch("storage.os.replace", side_effect=replace_unlocked),
            block_cleanup(".chat-state.active"),
            self.assertLogs("storage", level="WARNING") as logs,
            self.assertRaises(RuntimeError) as raised,
        ):
            self.sync("a")
        self.assertIn(".chat-state.active", logs.output[0])
        self.assertEqual(self.output.read_bytes(), self.previous)
        backup, = self.output.parent.glob("*.tmp")
        self.assertIn(backup.name, str(raised.exception))
        self.assertEqual(backup.read_bytes(), original)

    def test_failed_first_tag_migration_preserves_legacy_files(self):
        self.tags.unlink()
        assignments = self.tags.with_name("tags.json")
        catalog = self.tags.with_name("all_tags.json")
        assignments.write_bytes(b'{"a":["Work"],"b":["Home"]}')
        catalog.write_bytes(b'["Work","Home"]')
        self.assert_rollback_and_retry(self.tags)
        self.assertEqual(assignments.read_bytes(), b'{"a":["Work"],"b":["Home"]}')
        self.assertEqual(catalog.read_bytes(), b'["Work","Home"]')

    def test_stale_sync_cannot_undo_a_newer_sync(self):
        self.sync("a", "b", "c")
        self.favorites.write_bytes(b'["c"]')
        with self.assertRaisesRegex(RuntimeError, "Another sync"):
            self.sync("a", "b")
        self.assertEqual(json.loads(self.output.read_bytes())["chats"][-1]["fileId"], "c")
        self.assertEqual(self.favorites.read_bytes(), b'["c"]')


if __name__ == "__main__":
    unittest.main()
