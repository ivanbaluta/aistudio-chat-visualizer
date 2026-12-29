"""Shared JSON storage for the Flask API and Drive sync."""

import errno
import json
import logging
import os
import sys
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path

if os.name == "nt":
    import msvcrt
else:
    import fcntl


_logger = logging.getLogger(__name__)
_lock = threading.Lock()
_missing = object()
_SYNC_BUSY = "A sync is already in progress. Please retry later."


class SyncBusy(RuntimeError):
    """Another process owns the sync lock."""


class RollbackError(RuntimeError):
    """Some of the original files need manual recovery."""


class EmptyLockMarker(RuntimeError):
    """The lock owner is unknown, so automatic recovery is unsafe."""


def cleanup(path: Path):
    """Keep the original write or rollback result even if cleanup fails."""
    try:
        path.unlink(missing_ok=True)
    except OSError as error:
        _logger.warning("Could not remove %s (%s)", path.name, error)


def _lock_file(handle, *, wait: bool):
    # Closing the handle releases the lock, including on exceptions.
    if os.name == "nt":
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK if wait else msvcrt.LK_NBLCK, 1)
    else:
        flags = fcntl.LOCK_EX if wait else fcntl.LOCK_EX | fcntl.LOCK_NB
        fcntl.flock(handle, flags)


def _claim_marker(marker: Path, *, wait: bool):
    # Windows and Docker can both hold a native lock on the same bind mount.
    # Exclusive creation crosses that boundary. Holding the native lock lets us
    # reclaim a marker left by a crashed process on the same platform.
    deadline = time.monotonic() + 10
    while True:
        try:
            return marker.open("x", encoding="ascii")
        except FileExistsError:
            try:
                platform = marker.read_text(encoding="ascii")
                if not platform:
                    # A different platform may still be writing its name.
                    time.sleep(0.05)
                    platform = marker.read_text(encoding="ascii")
            except FileNotFoundError:
                continue
            if not platform:
                raise EmptyLockMarker(
                    f"{marker.name} is empty. Retry first. If it stays empty, stop all servers, "
                    "containers and sync processes using this directory before removing the file."
                ) from None
            if platform == sys.platform:
                return None
            if not wait:
                raise SyncBusy(_SYNC_BUSY) from None
            if time.monotonic() >= deadline:
                raise TimeoutError("Local data is busy. Please retry later.") from None
            time.sleep(0.05)


@contextmanager
def _shared_lock(path: Path, *, wait: bool):
    """Coordinate native processes and containers sharing the same data directory."""
    with path.open("a+b") as handle:
        try:
            _lock_file(handle, wait=wait)
        except OSError as error:
            if wait or error.errno not in (errno.EACCES, errno.EAGAIN):
                raise
            raise SyncBusy(_SYNC_BUSY) from error

        marker = path.with_suffix(".active")
        owner = _claim_marker(marker, wait=wait)
        try:
            if owner is not None:
                with owner:
                    owner.write(sys.platform)
            yield
        finally:
            cleanup(marker)


@contextmanager
def locked(directory: Path):
    """Serialize read-modify-write across Flask threads and standalone sync processes."""
    with _lock, _shared_lock(directory / ".chat-state.lock", wait=True):
        yield


def sync_lock(directory: Path):
    """Reject overlapping syncs without blocking edits while Drive is being read."""
    return _shared_lock(directory / ".chat-sync.lock", wait=False)


def _temporary_file(path: Path, **options):
    return tempfile.NamedTemporaryFile(
        dir=path.parent, prefix=path.name + ".", suffix=".tmp", delete=False, **options
    )


def write_json(path: Path, data):
    """Publish only a complete file, keeping the temporary file on the same volume."""
    tmp = _temporary_file(path, mode="w", encoding="utf-8")
    try:
        with tmp:
            json.dump(data, tmp, indent=2, ensure_ascii=False)
            tmp.flush()
            os.fsync(tmp.fileno())
        os.replace(tmp.name, path)
    finally:
        cleanup(Path(tmp.name))


def write_sync_files(updates: dict[Path, object]):
    """Publish under locked(), restoring earlier replacements if a later write fails."""
    backups = {}
    written = []
    *earlier, last = updates
    try:
        # Stage the original bytes before publishing so rollback needs no extra file space.
        for path in earlier:
            try:
                original = path.read_bytes()
            except FileNotFoundError:
                # Restoring into a partial or empty data directory can create several files.
                continue
            with _temporary_file(path) as tmp:
                backups[path] = Path(tmp.name)
                tmp.write(original)
                tmp.flush()
                os.fsync(tmp.fileno())

        for path in earlier:
            write_json(path, updates[path])
            written.append(path)
        write_json(last, updates[last])
    except BaseException as error:
        failed = []
        for path in reversed(written):
            backup = backups.pop(path, None)
            try:
                if backup is None:
                    path.unlink(missing_ok=True)
                else:
                    os.replace(backup, path)
            except OSError:
                if backup is None:
                    failed.append(f"Remove newly created {path.name}.")
                else:
                    failed.append(f"Restore {path.name} from {backup.name}.")
        if failed:
            raise RollbackError("Save failed and rollback was incomplete. " + " ".join(failed)) from error
        raise
    finally:
        for backup in backups.values():
            cleanup(backup)


def read_json(path: Path, default):
    try:
        # Match the sync reader, including UTF-8 files with a byte order mark.
        with path.open("rb") as file:
            return json.load(file)
    except FileNotFoundError:
        return default


def valid_id(value):
    return isinstance(value, str) and bool(value.strip()) and len(value) <= 255


def valid_tag(value):
    return isinstance(value, str) and 0 < len(value.strip()) <= 100


def chat_exists(directory: Path, chat_id: str) -> bool:
    """Check the current map under the same lock as sync and the pending edit."""
    data = read_json(directory / "chat_data.json", _missing)
    if data is _missing:
        return False
    if not isinstance(data, dict) or not isinstance(data.get("chats"), list):
        raise ValueError("Invalid chat map")
    return any(isinstance(chat, dict) and chat.get("fileId") == chat_id for chat in data["chats"])


def read_favorites(directory: Path) -> list[str]:
    return validate_favorites(read_json(directory / "favorites.json", []))


def validate_favorites(favorites) -> list[str]:
    if not isinstance(favorites, list) or not all(map(valid_id, favorites)):
        raise ValueError("Invalid favorites.json")
    return favorites


def read_tag_data(directory: Path) -> dict:
    """Read legacy files only until the first successful write of tag_data.json."""
    data = read_json(directory / "tag_data.json", _missing)
    legacy = data is _missing
    if legacy:
        data = {
            "tags": read_json(directory / "tags.json", {}),
            "allTags": read_json(directory / "all_tags.json", []),
        }
    return validate_tag_data(data, legacy=legacy)


def validate_tag_data(data, *, legacy=False) -> dict:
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
