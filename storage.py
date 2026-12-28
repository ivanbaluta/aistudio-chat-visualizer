"""Shared JSON storage for the Flask API and Drive sync."""

import json
import os
import tempfile
import threading
from contextlib import contextmanager
from pathlib import Path

if os.name == "nt":
    import msvcrt
else:
    import fcntl


_lock = threading.Lock()
_missing = object()


@contextmanager
def locked(directory: Path):
    """Serialize read-modify-write across Flask threads and standalone sync processes."""
    with _lock, (directory / ".chat-state.lock").open("a+b") as handle:
        if os.name == "nt":
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
        else:
            fcntl.flock(handle, fcntl.LOCK_EX)
        # Closing the handle releases the lock, including on exceptions.
        yield


def write_json(path: Path, data):
    """Publish only a complete file, keeping the temporary file on the same volume."""
    tmp = tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=path.parent, prefix=path.name + ".", suffix=".tmp", delete=False
    )
    try:
        with tmp:
            json.dump(data, tmp, indent=2, ensure_ascii=False)
            tmp.flush()
            os.fsync(tmp.fileno())
        os.replace(tmp.name, path)
    finally:
        Path(tmp.name).unlink(missing_ok=True)


def _read(path: Path, default):
    try:
        with path.open(encoding="utf-8") as file:
            return json.load(file)
    except FileNotFoundError:
        return default


def valid_id(value):
    return isinstance(value, str) and bool(value.strip()) and len(value) <= 255


def valid_tag(value):
    return isinstance(value, str) and 0 < len(value.strip()) <= 100


def chat_exists(directory: Path, chat_id: str) -> bool:
    """Check the current map under the same lock as sync and the pending edit."""
    data = _read(directory / "chat_data.json", _missing)
    if data is _missing:
        return False
    if not isinstance(data, dict) or not isinstance(data.get("chats"), list):
        raise ValueError("Invalid chat map")
    return any(isinstance(chat, dict) and chat.get("fileId") == chat_id for chat in data["chats"])


def read_favorites(directory: Path) -> list[str]:
    favorites = _read(directory / "favorites.json", [])
    if not isinstance(favorites, list) or not all(map(valid_id, favorites)):
        raise ValueError("Invalid favorites.json")
    return favorites


def read_tag_data(directory: Path) -> dict:
    """Read legacy files only until the first successful write of tag_data.json."""
    data = _read(directory / "tag_data.json", _missing)
    legacy = data is _missing
    if legacy:
        data = {
            "tags": _read(directory / "tags.json", {}),
            "allTags": _read(directory / "all_tags.json", []),
        }
    if not isinstance(data, dict) or not isinstance(data.get("tags"), dict):
        raise ValueError("Invalid tag assignments")
    if not isinstance(data.get("allTags"), list) or not all(map(valid_tag, data["allTags"])):
        raise ValueError("Invalid tag list")
    known = set(data["allTags"])
    for chat_id, tags in data["tags"].items():
        if not valid_id(chat_id) or not isinstance(tags, list) or not all(map(valid_tag, tags)):
            raise ValueError("Invalid tag assignment")
        for tag in tags:
            if tag not in known:
                if not legacy:
                    raise ValueError("Assigned tag missing from tag catalog")
                # Older versions could save assignments without updating the catalog.
                data["allTags"].append(tag)
                known.add(tag)
    return data
