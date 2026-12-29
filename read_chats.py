import os
import json
import io
import threading
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor, as_completed
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from collections.abc import Callable
from typing import Any

from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from googleapiclient.http import MediaIoBaseDownload

import backups
import storage

# --- Configuration ---
SCOPES = ["https://www.googleapis.com/auth/drive.readonly"]
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CREDENTIALS_FILE = os.path.join(BASE_DIR, "credentials.json")
TOKEN_FILE = os.path.join(BASE_DIR, "token.json")
OUTPUT_FILE = os.path.join(BASE_DIR, "chat_data.json")
# This is a literal folder name and should not be changed unless your folder is named differently.
AI_STUDIO_FOLDER_NAME = "Google AI Studio"
MAX_WORKERS = 6
CACHE_VERSION = 2

# Thread-local storage for Drive API services to ensure thread safety
_thread_local = threading.local()

def get_thread_drive_service(creds: Credentials) -> Any:
    """Returns a thread-local instance of the Google Drive service."""
    if not hasattr(_thread_local, "service"):
        _thread_local.service = build("drive", "v3", credentials=creds, cache_discovery=False)
    return _thread_local.service

# --- Core Functions ---

def authenticate(interactive: bool = True) -> Credentials | None:
    """
    Handles user authentication via OAuth2.
    Creates or refreshes the token.json file.
    Returns the credentials object.
    """
    if not os.path.exists(CREDENTIALS_FILE):
        raise FileNotFoundError(
            f"'{CREDENTIALS_FILE}' not found. Download OAuth credentials from Google Cloud Console."
        )

    creds = None
    if os.path.exists(TOKEN_FILE):
        try:
            creds = Credentials.from_authorized_user_file(TOKEN_FILE, SCOPES)
        except Exception as e:
            print(f"Failed to read token file: {e}")
            creds = None

    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            try:
                creds.refresh(Request())
            except Exception as e:
                print(f"Failed to refresh token: {e}. Please authenticate again.")
                creds = None

        if not creds:
            if not interactive:
                raise RuntimeError(
                    f"'{TOKEN_FILE}' not found or expired. Run 'python read_chats.py' in terminal to authenticate."
                )

            flow = InstalledAppFlow.from_client_secrets_file(CREDENTIALS_FILE, SCOPES)
            creds = flow.run_local_server(port=0)

        with open(TOKEN_FILE, "w", encoding="utf-8") as token:
            token.write(creds.to_json())
    return creds

def find_aistudio_folder_id(service: Any, saved_id: str | None = None) -> str | None:
    """Keep the previous source even if Drive returns another matching folder first."""
    query = f"mimeType='application/vnd.google-apps.folder' and name='{AI_STUDIO_FOLDER_NAME}' and trashed=false"
    folder_ids = set()
    page_token = None
    while True:
        response = service.files().list(
            q=query, spaces="drive", fields="nextPageToken, incompleteSearch, files(id)", pageToken=page_token
        ).execute()
        if response.get("incompleteSearch"):
            raise RuntimeError("Google Drive returned an incomplete folder list. Please retry the sync.")
        folder_ids.update(folder["id"] for folder in response.get("files", []))
        page_token = response.get("nextPageToken")
        if not page_token:
            break

    if saved_id:
        if saved_id not in folder_ids:
            raise RuntimeError(f"The previous '{AI_STUDIO_FOLDER_NAME}' folder is unavailable. Check its name and access.")
        return saved_id
    if len(folder_ids) > 1:
        raise RuntimeError(f"Multiple '{AI_STUDIO_FOLDER_NAME}' folders found. Rename the extra folders before syncing.")
    return next(iter(folder_ids), None)

def fetch_all_files(service: Any, folder_id: str) -> list[dict[str, Any]]:
    """Retrieves a list of all prompt files from the specified folder, handling pagination."""
    files = []
    page_token = None
    query = (
        f"'{folder_id}' in parents and "
        "mimeType='application/vnd.google-makersuite.prompt' and "
        "trashed=false"
    )

    print("--- Fetching prompt files from Google Drive... ---")
    while True:
        response = service.files().list(
            q=query, spaces='drive', pageSize=1000,
            orderBy='modifiedTime desc',
            fields="nextPageToken, incompleteSearch, files(id, name, description, createdTime, modifiedTime, mimeType)",
            pageToken=page_token
        ).execute()
        if response.get("incompleteSearch"):
            raise RuntimeError("Google Drive returned an incomplete file list. Please retry the sync.")
        files.extend(response.get('files', []))
        page_token = response.get('nextPageToken', None)
        if page_token is None:
            break
    print(f"--- Found {len(files)} total chats in folder. ---")
    return files

def read_chat_map(path: Path) -> bytes | None:
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def prompt_id(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    file_id = value.removeprefix("prompts/")
    if not storage.valid_id(file_id) or "/" in file_id or any(c.isspace() for c in file_id):
        return None
    return file_id


def linked_id(link: Any, file_id: str, key: str = "id") -> str | None:
    target = prompt_id(link.get(key)) if isinstance(link, dict) else None
    return target if target != file_id else None


def load_existing_cache(snapshot: bytes | None) -> tuple[str | None, dict[str, dict[str, Any]]]:
    """Only a missing cache allows automatic selection of a new source folder."""
    if snapshot is None:
        return None, {}
    try:
        data = json.loads(snapshot)
    except ValueError as e:
        raise RuntimeError("Cannot read the previous chat map. Restore it before syncing.") from e

    if (not isinstance(data, dict) or not isinstance(data.get("folderId"), str)
            or not data["folderId"].strip() or not isinstance(data.get("chats"), list)):
        raise RuntimeError("The previous chat map is invalid. Restore it before syncing.")
    legacy_cache = data.get("cacheVersion") != CACHE_VERSION
    cache = {}
    for chat in data["chats"]:
        if not isinstance(chat, dict) or not prompt_id(chat.get("fileId")):
            continue
        file_id = chat["fileId"]
        name = chat.get("fileName", "")
        # Older imports could include non-chat files before Drive listings were filtered by MIME type.
        if not isinstance(name, str) or (legacy_cache and name.lower().endswith((".json", ".txt", ".lock"))):
            continue
        parent = chat.get("parent")
        # Older maps mixed explicit and inferred parents.
        if parent is not None and (not linked_id(parent, file_id) or not isinstance(parent.get("inferred"), bool)):
            continue
        children = chat.get("children", [])
        if not isinstance(children, list) or not all(linked_id(child, file_id) for child in children):
            continue
        # Older imports kept only the last non-empty branchChildren list. An inferred
        # parent can be added to a cached root without downloading the chat.
        if legacy_cache and children and (parent is None or parent["inferred"]):
            continue
        cache[file_id] = chat
    print(f"--- Loaded {len(cache)} chats from cache. ---")
    return data["folderId"], cache

def download_and_parse_single_file(creds: Credentials, file_data: dict[str, Any]) -> dict[str, Any]:
    """Downloads content, parses JSON, and extracts chat metadata."""
    file_id = file_data["id"].removeprefix("prompts/")
    file_name = file_data.get("name", "Unknown")

    try:
        service = get_thread_drive_service(creds)
        request = service.files().get_media(fileId=file_data.get("id"))
        fh = io.BytesIO()
        downloader = MediaIoBaseDownload(fh, request)
        done = False
        while not done:
            _, done = downloader.next_chunk()

        file_content = fh.getvalue().decode('utf-8')
        data = json.loads(file_content)

        if not isinstance(data, dict) or not isinstance(data.get("chunkedPrompt"), dict):
            raise ValueError("Missing or invalid chunkedPrompt")

        parent_info = None
        children_info = []
        chunks = data["chunkedPrompt"].get("chunks", [])
        for chunk in chunks:
            parent = chunk.get("branchParent")
            if linked_id(parent, file_id, "promptId"):
                parent_info = {"id": parent["promptId"], "inferred": False}
            children = chunk.get("branchChildren")
            if isinstance(children, list):
                children_info.extend(
                    {"id": child["promptId"]} for child in children if linked_id(child, file_id, "promptId")
                )

        return {
            "fileName": file_name,
            "fileId": file_id,
            "parent": parent_info,
            "children": children_info,
            "createdDate": file_data.get("createdTime"),
            "modifiedDate": file_data.get("modifiedTime"),
            "description": file_data.get("description")
        }

    except Exception as e:
        # A missing chat in the saved map would cause cleanup to delete its favorites and tags.
        raise RuntimeError(f'Could not read chat "{file_name}". Sync stopped without saving changes.') from e

def process_files(
    creds: Credentials,
    files: list[dict[str, Any]],
    existing_cache: dict[str, dict[str, Any]],
    progress_callback: Callable[[int, int, str], None] | None = None
) -> list[dict[str, Any]]:
    """Processes files incrementally and downloads new or modified chats in parallel."""
    known_non_chat_types = {
        'application/javascript',
        'text/css',
        'image/png',
        'image/jpeg',
        'image/gif',
        'image/webp',
        'video/mp4',
        'audio/mpeg',
        'application/pdf',
        'application/zip'
    }

    files_to_download: list[dict[str, Any]] = []
    chat_map: list[dict[str, Any]] = []
    seen_ids = set()
    cached_count = 0

    for file_data in files:
        mime_type = file_data.get("mimeType", "")
        if mime_type in known_non_chat_types:
            continue

        file_id = prompt_id(file_data.get("id"))
        if not file_id:
            raise RuntimeError("Invalid Drive file ID. Sync stopped without saving changes.")
        # Overlapping pages may also omit chats, so pruning marks would be unsafe.
        if file_id in seen_ids:
            raise RuntimeError("Duplicate Drive file ID. Sync stopped without saving changes. Please retry.")
        seen_ids.add(file_id)
        name = file_data.get("name", "Unknown")
        created_time = file_data.get("createdTime")
        modified_time = file_data.get("modifiedTime")
        description = file_data.get("description")
        if not isinstance(name, str) or any(
            value is not None and not isinstance(value, str) for value in (created_time, modified_time, description)
        ):
            raise RuntimeError("Invalid Drive file metadata. Sync stopped without saving changes.")

        if file_id in existing_cache:
            cached_chat = existing_cache[file_id]
            if cached_chat.get("modifiedDate") == modified_time:
                # Match a full download even when Drive omits a cleared description.
                cached_chat.update(fileName=name, createdDate=created_time, description=description)
                chat_map.append(cached_chat)
                cached_count += 1
                continue

        files_to_download.append(file_data)

    total_needed = len(files_to_download)
    total_all = len(files)
    print(f"--- Cache hit: {cached_count} chats up to date. Need to download: {total_needed} files. ---")

    if progress_callback:
        progress_callback(cached_count, total_all, f"Found {cached_count} cached chats. Downloading {total_needed} updated...")

    if files_to_download:
        completed_downloads = 0
        with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
            futures = [executor.submit(download_and_parse_single_file, creds, f) for f in files_to_download]
            for future in as_completed(futures):
                chat_map.append(future.result())
                completed_downloads += 1

                msg = f"Downloaded {completed_downloads}/{total_needed} files"
                print(f"\r--- {msg} ---", end="")
                if progress_callback:
                    progress_callback(cached_count + completed_downloads, total_all, msg)

        print("\n--- File downloading complete. ---")
    else:
        print("--- All files are up to date in cache. ---")

    # Ties between possible parents must not depend on download completion order.
    chat_map.sort(key=lambda c: (c.get("modifiedDate") or "", c["fileId"]), reverse=True)
    return chat_map

def sanitize_chat_links(chat_map: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Rebuild inferred parents from the current links, preserving explicit parents."""
    print("\n--- Checking link integrity... ---")
    chat_map_by_id = {}
    fixed_links_count = 0

    for chat in chat_map:
        chat_map_by_id[chat["fileId"]] = chat
        parent = chat.get("parent")
        if not linked_id(parent, chat["fileId"]) or parent.get("inferred"):
            chat["parent"] = None

    for parent_chat in chat_map:
        parent_id = parent_chat["fileId"]
        for link in parent_chat.get("children") or []:
            child = chat_map_by_id.get(linked_id(link, parent_id))
            if child is not None and child["parent"] is None:
                child["parent"] = {"id": f"prompts/{parent_id}", "inferred": True}
                fixed_links_count += 1

    print(f"--- Check complete. Fixed links: {fixed_links_count}. ---")
    return chat_map

def save_sync(output: Path, previous: bytes | None, folder_id: str, chats: list[dict[str, Any]]):
    """Publish the map and prune only confirmed deletions, preserving edits made during download."""
    directory = output.parent
    valid_ids = {chat["fileId"] for chat in chats if chat.get("fileId")}
    with storage.locked(directory):
        # Also reject external changes made while downloading.
        if read_chat_map(output) != previous:
            raise RuntimeError("Another sync updated the chat map. Please retry.")

        favorites = storage.read_favorites(directory)
        data = storage.read_tag_data(directory)
        kept_favorites = [fid for fid in favorites if fid in valid_ids]
        kept_tags = {cid: tags for cid, tags in data["tags"].items() if cid in valid_ids}
        if previous is None and (kept_favorites != favorites or kept_tags != data["tags"]):
            raise RuntimeError("Existing favorites or tags do not match this folder. Restore the previous chat map before syncing.")

        updates = {output: {"cacheVersion": CACHE_VERSION, "folderId": folder_id, "chats": chats}}
        if valid_ids and kept_favorites != favorites:
            updates[directory / "favorites.json"] = kept_favorites
        if valid_ids and kept_tags != data["tags"]:
            data["tags"] = kept_tags
            updates[directory / "tag_data.json"] = data
        backups.save_changes(directory, updates, "sync")


# --- Main Execution ---

def main(interactive: bool = True, progress_callback: Callable[[int, int, str], None] | None = None):
    """Use the same sync lock for the CLI and background refreshes."""
    output = Path(OUTPUT_FILE)
    with storage.sync_lock(output.parent):
        _sync(output, interactive, progress_callback)


def _sync(output: Path, interactive: bool, progress_callback: Callable[[int, int, str], None] | None):
    try:
        previous = read_chat_map(output)
        saved_id, existing_cache = load_existing_cache(previous)
        creds = authenticate(interactive=interactive)
        if not creds:
            print("Authentication failed. Exiting.")
            raise RuntimeError("Authentication failed")

        service = build("drive", "v3", credentials=creds, cache_discovery=False)

        folder_id = find_aistudio_folder_id(service, saved_id)
        if not folder_id:
            print(f"Folder '{AI_STUDIO_FOLDER_NAME}' not found on your Google Drive.")
            raise FileNotFoundError(f"Folder '{AI_STUDIO_FOLDER_NAME}' not found on Google Drive.")
        print(f"--- Folder '{AI_STUDIO_FOLDER_NAME}' found (ID: {folder_id}). ---")

        all_files = fetch_all_files(service, folder_id)

        raw_chat_map = process_files(creds, all_files, existing_cache, progress_callback)
        sanitized_chat_map = sanitize_chat_links(raw_chat_map)
        save_sync(output, previous, folder_id, sanitized_chat_map)

        if progress_callback:
            progress_callback(len(all_files), len(all_files), f"Successfully synced {len(sanitized_chat_map)} chats.")

    except HttpError as error:
        print(f"\nAn error occurred with the Google Drive API: {error}")
        raise
    except Exception as e:
        print(f"\nAn unexpected error occurred: {e}")
        raise

if __name__ == "__main__":
    main()
