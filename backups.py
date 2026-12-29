"""Local snapshots. Callers hold storage.locked for the entire read or change."""

import hashlib
import json
import logging
import re
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import storage


AUTO_LIMIT = 30
_RESTORE_VERSION = ".chat-restore.json"
_FILES = ("chat_data.json", "favorites.json", "tag_data.json")
_ID = re.compile(r"(?:[0-9]{8}T[0-9]{12}Z|s[0-9]+)-(manual|sync|favorites|tags|restore)-[0-9a-f]{16}")
_RESERVED_IDS = {
    "__proto__", "constructor", "hasOwnProperty", "isPrototypeOf", "propertyIsEnumerable",
    "toLocaleString", "toString", "valueOf", "__defineGetter__", "__defineSetter__",
    "__lookupGetter__", "__lookupSetter__",
}


class BackupError(ValueError):
    """A recoverable error safe to show in the backup dialog."""

    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def _folder_id(data):
    folder = data.get("folderId") if isinstance(data, dict) else None
    return folder if storage.valid_id(folder) else None


def current_folder(directory):
    try:
        return _folder_id(storage.read_json(directory / "chat_data.json", None))
    except (ValueError, RecursionError):
        return None


def _valid_id(value):
    # The graph uses plain object keys and joins endpoint IDs with "->".
    return (storage.valid_id(value) and value not in _RESERVED_IDS and "->" not in value
            and "/" not in value and not any(char.isspace() for char in value))


def _validate(files):
    if not isinstance(files, dict) or files.keys() != set(_FILES):
        raise ValueError("Invalid file set")
    data = files["chat_data.json"]
    if not _folder_id(data) or not isinstance(data.get("chats"), list):
        raise ValueError("Invalid chat map")
    seen = set()
    for chat in data["chats"]:
        file_id = chat.get("fileId") if isinstance(chat, dict) else None
        if not _valid_id(file_id) or file_id in seen or not isinstance(chat.get("fileName"), str):
            raise ValueError("Invalid or duplicate chat")
        seen.add(file_id)
        for field in ("createdDate", "modifiedDate", "description"):
            if chat.get(field) is not None and not isinstance(chat[field], str):
                raise ValueError("Invalid chat metadata")
        children = chat.get("children", [])
        if not isinstance(children, list):
            raise ValueError("Invalid chat children")
        links = children if chat.get("parent") is None else [chat["parent"], *children]
        for link in links:
            value = link.get("id") if isinstance(link, dict) else None
            target = value.removeprefix("prompts/") if isinstance(value, str) else None
            if not _valid_id(target) or target == file_id:
                raise ValueError("Invalid chat link")
    # A sync that returns an empty map intentionally keeps existing marks.
    storage.validate_favorites(files["favorites.json"])
    storage.validate_tag_data(files["tag_data.json"])


def _current(directory):
    return {
        "chat_data.json": storage.read_json(directory / "chat_data.json", None),
        "favorites.json": storage.read_favorites(directory),
        "tag_data.json": storage.read_tag_data(directory),
    }


def _root(directory):
    root = directory / "backups"
    if root.is_symlink() or root.is_junction():
        raise BackupError("The backups folder must be a local directory, not a link.")
    return root


def restore_version(directory: Path) -> str:
    """Read under the state lock so all processes see the same restore boundary."""
    missing = object()
    version = storage.read_json(directory / _RESTORE_VERSION, missing)
    if version is missing:
        return "0"
    if not isinstance(version, str) or not re.fullmatch(r"[0-9a-f]{32}", version):
        raise ValueError("Invalid restore version")
    return version


def _sequence(identifier):
    # Legacy names start with a timestamp and sort before all numbered snapshots.
    return int(identifier[1:].split("-", 1)[0]) if identifier.startswith("s") else 0


def _identifier(snapshot):
    # Bind the selected ID to the contents, including the original folder and metadata.
    payload = json.dumps(snapshot, ensure_ascii=False, allow_nan=False).encode()
    checksum = hashlib.sha256(payload).hexdigest()[:16]
    created = datetime.fromisoformat(snapshot["createdAt"])
    prefix = f"s{snapshot['sequence']}" if "sequence" in snapshot else created.strftime("%Y%m%dT%H%M%S%fZ")
    return f"{prefix}-{snapshot['reason']}-{checksum}"


def _summary(identifier, snapshot):
    files = snapshot["files"]
    return {
        "id": identifier, "createdAt": snapshot["createdAt"], "reason": snapshot["reason"],
        "chats": len(files["chat_data.json"]["chats"]),
        "favorites": len(files["favorites.json"]), "tags": len(files["tag_data.json"]["allTags"]),
    }


def _store(root, files, reason):
    _validate(files)
    # The writer lock protects allocation even when clocks repeat or move backwards.
    existing = _paths(root)
    snapshot = {
        "version": 1, "createdAt": datetime.now(UTC).isoformat(timespec="microseconds"),
        "sequence": _sequence(existing[0].stem) + 1 if existing else 1,
        "reason": reason, "files": files,
    }
    identifier = _identifier(snapshot)
    root.mkdir(mode=0o700, exist_ok=True)
    storage.write_json(root / f"{identifier}.json", snapshot)
    return _summary(identifier, snapshot)


def _load(path: Path):
    try:
        if path.is_symlink() or not path.is_file():
            raise ValueError("Missing backup")
        snapshot = json.loads(path.read_bytes())
        if not isinstance(snapshot, dict) or snapshot.get("version") != 1 or _identifier(snapshot) != path.stem:
            raise ValueError("Backup changed")
        _validate(snapshot["files"])
        return snapshot
    except (ValueError, TypeError, KeyError, RecursionError, FileNotFoundError) as error:
        raise BackupError("Backup missing or damaged. Select another backup.") from error


def _paths(root: Path) -> list[Path]:
    try:
        return sorted((p for p in root.iterdir() if p.suffix == ".json" and _ID.fullmatch(p.stem)),
                      key=lambda p: (_sequence(p.stem), p.stem), reverse=True)
    except FileNotFoundError:
        return []


def list_backups(directory: Path):
    root = _root(directory)
    folder_known = current_folder(directory) is not None
    items = []
    invalid = 0
    for path in _paths(root):
        try:
            snapshot = _load(path)
            item = _summary(path.stem, snapshot)
            if not folder_known:
                item["folderId"] = snapshot["files"]["chat_data.json"]["folderId"]
            items.append(item)
        except (BackupError, OSError):
            invalid += 1
    return {"backups": items, "invalidCount": invalid, "folderKnown": folder_known}


def create(directory: Path):
    root = _root(directory)
    try:
        return _store(root, _current(directory), "manual")
    except (ValueError, RecursionError) as error:
        raise BackupError("Cannot create a backup. Load a valid chat map, favorites and tags first.") from error


def _preserve_originals(directory, root):
    # A broken JSON document cannot be offered as a restorable snapshot.
    # Retain the exact bytes of affected files instead. Legacy tags are never overwritten.
    recovery = None
    for name in _FILES:
        try:
            original = (directory / name).read_bytes()
        except FileNotFoundError:
            continue
        if recovery is None:
            root.mkdir(mode=0o700, exist_ok=True)
            recovery = Path(tempfile.mkdtemp(dir=root, prefix="recovery-"))
        (recovery / name).write_bytes(original)


def _rotate(root, protected):
    try:
        automatic = [path for path in _paths(root) if "-manual-" not in path.stem]
        # Reserve slots for the selected backup and the one that can undo this change.
        automatic.sort(key=lambda path: path.stem not in protected)
        for path in automatic[AUTO_LIMIT:]:
            storage.cleanup(path)
    except OSError:
        logging.getLogger(__name__).warning("Could not prune old backups", exc_info=True)


def save_changes(directory: Path, updates: dict[Path, object], reason: str, *, keep=None):
    """Copy the old state under the writer's lock, before publishing any change."""
    root = _root(directory)
    saved = None
    try:
        current = _current(directory)
        if any(current[path.name] != value for path, value in updates.items()):
            saved = _store(root, current, reason)
        elif reason != "restore":
            # Equivalent data can still need a restore to replace a UTF-16 map with UTF-8.
            return
    except (ValueError, RecursionError):
        # Sync can repair malformed cached metadata. Restore can also replace
        # missing or damaged files. A disk error, however, must stop both.
        _preserve_originals(directory, root)

    try:
        if reason == "restore":
            # Invalidate stale edits before replacing any files, even if rollback fails.
            storage.write_json(directory / _RESTORE_VERSION, uuid4().hex)
        storage.write_sync_files(updates)
    except OSError:
        # The transaction rolled back. Keep the snapshot on RollbackError instead.
        if saved:
            storage.cleanup(root / (saved["id"] + ".json"))
        raise
    if saved:
        _rotate(root, {keep, saved["id"]})


def restore(directory: Path, identifier, *, require_folder_match=False):
    """Take the sync lock first, matching the CLI and background sync lock order."""
    if not isinstance(identifier, str) or len(identifier) > 250 or not _ID.fullmatch(identifier):
        raise BackupError("Invalid backup ID.")
    with storage.sync_lock(directory), storage.locked(directory):
        # The requested ID only selects a path returned by the directory listing.
        path = next((p for p in _paths(_root(directory)) if p.stem == identifier), None)
        if path is None:
            raise BackupError("Backup not found. Select another backup.")
        files = _load(path)["files"]
        folder = current_folder(directory)
        if require_folder_match and not folder:
            raise BackupError("The current Drive folder is no longer known. Reopen Backups to check the folder ID.", 409)
        if folder and folder != files["chat_data.json"]["folderId"]:
            raise BackupError("This backup belongs to a different Google Drive folder.", 409)
        updates = {directory / name: files[name] for name in _FILES}
        save_changes(directory, updates, "restore", keep=path.stem)
