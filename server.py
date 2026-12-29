import os
import traceback
import threading
from pathlib import Path

import backups
import read_chats
import storage
from flask import Flask, request, jsonify, send_from_directory

# --- Configuration ---
app = Flask(__name__)
app.config['MAX_CONTENT_LENGTH'] = 2 * 1024 * 1024  # Limit request payloads to 2MB

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"
RESTORE_HEADER = "X-Restore-Version"


def error_response(message, status=400):
    return jsonify(status="error", message=message), status


@app.errorhandler(storage.EmptyLockMarker)
def empty_lock_marker(error):
    return error_response(str(error), 503)


@app.errorhandler(storage.SyncBusy)
def sync_busy(error):
    return error_response(str(error), 409)


@app.errorhandler(backups.BackupError)
def backup_error(error):
    return error_response(str(error), error.status)


@app.errorhandler(storage.RollbackError)
def rollback_error(error):
    app.logger.exception("Rollback failed")
    return error_response(str(error), 500)


@app.errorhandler(OSError)
@app.errorhandler(ValueError)
def storage_error(error):
    app.logger.exception("Failed to access local data")
    return error_response("Cannot read or save local data. Check the JSON files and retry.", 500)


# --- Frontend Serving ---

@app.route('/')
def serve_index():
    """Serves the main index.html page."""
    return send_from_directory(STATIC_DIR, 'index.html')

@app.route('/<path:path>')
def serve_static_files(path):
    """Serves static files (CSS, JS, favicon, etc.)."""
    return send_from_directory(STATIC_DIR, path)

def state_response(response):
    """Tag each part of a snapshot while the caller still holds the state lock."""
    response.headers[RESTORE_HEADER] = backups.restore_version(BASE_DIR)
    response.cache_control.no_store = True
    return response


def stale_edit():
    # Old clients without a version can edit only until the first restore.
    if request.headers.get(RESTORE_HEADER, "0") != backups.restore_version(BASE_DIR):
        return jsonify(status="error", code="stale_restore",
                       message="A backup was restored. Reload the page before editing."), 409


@app.route('/chat_data.json')
def serve_chat_data():
    """Serves the generated chat data JSON file."""
    # Do not expose a map that may still be rolled back, or stream an open file on Windows.
    with storage.locked(BASE_DIR):
        snapshot = read_chats.read_chat_map(BASE_DIR / "chat_data.json")
        if snapshot is None:
            return state_response(jsonify(chats=[], message="Chat data not found. Please refresh data.")), 404
        return state_response(app.response_class(snapshot, mimetype="application/json"))

# --- API Endpoints ---

@app.route("/api/favorites", methods=["GET", "PATCH"])
def handle_favorites():
    with storage.locked(BASE_DIR):
        favorites = storage.read_favorites(BASE_DIR)
        if request.method != "PATCH":
            return state_response(jsonify(favorites))
        if conflict := stale_edit():
            return conflict

        body = request.get_json(silent=True)
        if (not isinstance(body, dict) or not storage.valid_id(body.get("chatId"))
                or not isinstance(body.get("favorite"), bool)):
            return error_response("Expected a chat ID and a boolean favorite value.")
        chat_id = body["chatId"]
        if body["favorite"] and not storage.chat_exists(BASE_DIR, chat_id):
            return error_response("This chat no longer exists. Reload the page.", 409)
        if body["favorite"] != (chat_id in favorites):
            if body["favorite"]:
                favorites.append(chat_id)
            else:
                favorites = [item for item in favorites if item != chat_id]
            backups.save_changes(BASE_DIR, {BASE_DIR / "favorites.json": favorites}, "favorites")
        return jsonify(favorites=favorites)


@app.get("/api/tag-data")
@app.route("/api/tags", methods=["GET", "PATCH"])
@app.route("/api/all-tags", methods=["GET", "PATCH"])
def handle_tags():
    with storage.locked(BASE_DIR):
        data = storage.read_tag_data(BASE_DIR)
        tags, catalog = data["tags"], data["allTags"]
        if request.method != "PATCH":
            if request.path == "/api/tags":
                return state_response(jsonify(tags))
            if request.path == "/api/all-tags":
                return state_response(jsonify(catalog))
            return state_response(jsonify(data))
        if conflict := stale_edit():
            return conflict

        body = request.get_json(silent=True)
        if not isinstance(body, dict) or not storage.valid_tag(body.get("tag")):
            return error_response("Expected a non-empty tag (max 100 characters).")
        tag = body["tag"]
        if request.path == "/api/tags":
            chat_id = body.get("chatId")
            if not storage.valid_id(chat_id) or not isinstance(body.get("assigned"), bool):
                return error_response("Expected a chat ID and a boolean assigned value.")
            if body["assigned"]:
                if not storage.chat_exists(BASE_DIR, chat_id):
                    return error_response("This chat no longer exists. Reload the page.", 409)
                if tag not in catalog:
                    return error_response("This tag no longer exists. Reload the page.", 409)
                current = tags.setdefault(chat_id, [])
                if tag not in current:
                    current.append(tag)
            elif chat_id in tags:
                tags[chat_id] = [item for item in tags[chat_id] if item != tag]
        else:
            if not isinstance(body.get("present"), bool):
                return error_response("Expected a boolean present value.")
            if body["present"]:
                if tag not in catalog:
                    catalog.append(tag)
                    catalog.sort()
            else:
                data["allTags"] = [item for item in catalog if item != tag]
                for chat_id, current in tags.items():
                    tags[chat_id] = [item for item in current if item != tag]

        backups.save_changes(BASE_DIR, {BASE_DIR / "tag_data.json": data}, "tags")
        return jsonify(data)


@app.route("/api/backups", methods=["GET", "POST"])
def handle_backups():
    if request.method == "POST" and request.get_json(silent=True) != {}:
        return error_response("Send an empty JSON object to create a backup.")
    with storage.locked(BASE_DIR):
        if request.method == "POST":
            return jsonify(backup=backups.create(BASE_DIR)), 201
        return jsonify(backups.list_backups(BASE_DIR))


@app.post("/api/backups/restore")
def restore_backup():
    body = request.get_json(silent=True)
    if not isinstance(body, dict) or body.get("confirmed") is not True:
        return error_response("Confirm the restore and select a backup.")
    backups.restore(BASE_DIR, body.get("id"), require_folder_match=body.get("folderKnown") is True)
    return jsonify(status="success")


# --- Background Sync Management ---

sync_lock = threading.Lock()
sync_state = {
    "status": "idle",       # "idle", "running", "success", "error"
    "message": "",
    "current": 0,
    "total": 0,
    "error": None
}

def run_sync_task():
    """Executes the Google Drive sync in a background daemon thread."""
    global sync_state
    try:
        def on_progress(current, total, msg):
            with sync_lock:
                sync_state["current"] = current
                sync_state["total"] = total
                sync_state["message"] = msg

        print("--- Background sync task started. ---")
        read_chats.main(interactive=False, progress_callback=on_progress)
        print("--- Background sync task finished successfully. ---")
        with sync_lock:
            sync_state["status"] = "success"
            sync_state["message"] = "Data updated successfully"
            sync_state["error"] = None
    except Exception as e:
        error_details = traceback.format_exc()
        print(f"--- ERROR during background data refresh: {e} ---")
        print(error_details)
        with sync_lock:
            sync_state["status"] = "error"
            sync_state["message"] = str(e) or "An error occurred while fetching data from Google Drive."
            sync_state["error"] = error_details

@app.route('/api/refresh-data', methods=['POST'])
def handle_refresh():
    """Runs the read_chats.py script in the background to refresh data from Google Drive."""
    global sync_state
    with sync_lock:
        if sync_state["status"] == "running":
            return jsonify({
                "status": "running",
                "message": "Sync is already in progress.",
                "current": sync_state["current"],
                "total": sync_state["total"]
            }), 200

        sync_state = {
            "status": "running",
            "message": "Connecting to Google Drive...",
            "current": 0,
            "total": 0,
            "error": None
        }

    thread = threading.Thread(target=run_sync_task, daemon=True)
    thread.start()
    return jsonify({"status": "started", "message": "Data refresh started in background"}), 202

@app.route('/api/refresh-status', methods=['GET'])
def handle_refresh_status():
    """Returns the current background sync status and progress."""
    with sync_lock:
        return jsonify(sync_state)

if __name__ == '__main__':
    host = os.environ.get('FLASK_RUN_HOST', '127.0.0.1')
    port = int(os.environ.get('FLASK_RUN_PORT', 5000))
    debug = os.environ.get('FLASK_DEBUG', 'False').lower() in ('true', '1')
    print(f"Server is running! Open http://{host}:{port} in your browser.")
    app.run(host=host, port=port, debug=debug)
