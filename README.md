# AI Studio Chat Visualizer

![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)
![Python Version](https://img.shields.io/badge/python-3.10+-blue.svg)
![PRs Welcome](https://img.shields.io/badge/PRs-welcome-brightgreen.svg)

> While working extensively with Google AI Studio, I found it difficult to keep track of dozens of branching conversations. This tool was created to solve that problem by providing a clear and convenient way to navigate the tree of my ideas.

A visualizer for Google AI Studio chats that helps you track and organize branching conversation trees.

This tool reads your chat history from the "Google AI Studio" folder on your Google Drive, builds an interactive graph of the relationships between them, and provides powerful tools for filtering, searching, and organizing with tags.

![alt text](screenshot.png)

## 🚀 Features

*   **Interactive visualization:** All chats are displayed as a graph where you can move nodes and zoom.
*   **Link integrity:** Automatically restores connections between parent and child branches, even if there are inconsistencies in the AI Studio data.
*   **Powerful filtering:**
    *   Real-time search by name.
    *   Filter by tags from a dropdown list.
    *   Display only favorite chats.
    *   Display only chats that have branches.
    *   Filter by last modification date. Both dates are inclusive and use the same local time zone as the details panel.
*   **Tagging system:**
    *   Centralized management of all tags through a convenient modal window.
    *   Assign tags to any chat from the existing list.
*   **Favorites:** Mark important chats with a star for quick access.
*   **Full chat details:** A side panel displays the title, description, creation/modification dates, and a list of tags for each chat.
*   **Quick source access:** A direct link from the side panel to the chat file in Google Drive for easy management.

## 🔒 Privacy & Security

Your data privacy is the highest priority. This application is designed with a "your data is your own" philosophy.

*   **Runs entirely locally:** The application runs **100% on your local machine**. Your data never leaves your computer and is not sent to any third-party servers.
*   **Direct Google Authentication:** The login process occurs directly between your computer and Google. No intermediary servers are involved.
*   **Local storage:** All processed information—the chat map, your list of favorites, and your tags—is stored in simple JSON files within the project folder on your own disk.
*   **Fully Open-Source:** You can review the code yourself to verify that it performs no hidden actions to send your data online.

### Sync and local data

The first sync requires exactly one accessible folder named "Google AI Studio". Later syncs use the folder ID saved in `chat_data.json`. If the folder was renamed or access changed, restore its name or access before retrying. The app will not switch to another folder automatically.

Only one sync can run per data directory. If the terminal or another server is already syncing, wait for it to finish before retrying. You can still edit favorites and tags in another tab during downloads.

If saving fails, the app tries to restore the files it already replaced. If recovery also fails, the error lists the temporary copies of the originals. Stop the server and any command-line sync before restoring those files. An abrupt shutdown can interrupt recovery.

After a crash, retry from the same platform first. An empty lock file may belong to a process that is still starting. If it stays empty or a stale lock prevents switching between Windows and Docker, stop all servers, containers and sync processes using this directory before removing the affected `.chat-sync.active` or `.chat-state.active` file.

When upgrading an older cache, the first sync re-downloads chats with an unknown parent source, potentially incomplete lists of child branches, or names ending in `.txt`, `.json`, or `.lock`. Later syncs recheck inferred parents against the current branches without downloading unchanged chats again. If the open chat changes, its details update after sync. If it disappears, the panel closes.

Favorites stay in `favorites.json`. The first change to tags or their assignments saves both in `tag_data.json`, including when sync removes assignments for deleted chats. The original `tags.json` and `all_tags.json` stay untouched. Once `tag_data.json` exists, back it up along with `favorites.json` and `chat_data.json`.

After upgrading, restart the server and reload any open tabs. The app now saves one change at a time. If a data file cannot be read, restore it from a backup and reload the page before editing.

## 🛠️ Setup & Installation

There are two ways to run this application: using Docker (recommended) or manually with Python.

### Step 1: Common Prerequisites (for both methods)

Both methods require **Python 3.10 or later** on the host for the initial Google sign-in.

**1. Clone the repository:**

```bash
git clone https://github.com/ivanbaluta/aistudio-chat-visualizer.git
cd aistudio-chat-visualizer
```

**2. Configure the Google Drive API:**
1.  **Go to the [Google Cloud Console](https://console.cloud.google.com/)**.
2.  **Create a new project** (e.g., "Chat-Visualizer").
3.  **Enable the "Google Drive API"** for this project (use the search bar at the top).
4.  Navigate to **"Credentials" -> "+ Create credentials" -> "OAuth client ID"**.
5.  If prompted, configure the "OAuth consent screen":
    *   Give your application a name and enter your email.
    *   User Type: **"External"**.
6.  Return to creating credentials:
    *   Application type: **"Desktop app"**.
    *   Give it a name and click "Create".
7.  **Download the JSON file** with your credentials. **Rename it to `credentials.json`** and place it in the root folder of the project.
8. In the "OAuth consent screen -> Audience" section, either exit testing mode by clicking **"Publish App"**, or remain in test mode and add your own email address under **"Test users"**.

> **Note:** On the authentication screen, Google will show a "Google hasn't verified this app" warning. This is expected. You need to click **"Advanced"** and then **"Go to [Your App Name] (unsafe)"** to proceed. The application only requests read-only access to your Google Drive files.

---

### Method 1: Running with Docker (Recommended)

Before signing in, follow steps 1 and 2 of [Manual Installation](#method-2-manual-installation-with-python) to create a virtual environment and install the dependencies on the host.

1.  **Initial authentication** (run once on the host to generate `token.json`):
    ```bash
    python read_chats.py
    ```
    *A browser window will open for one-time Google authentication. Once `token.json` is created in the project folder, Docker can use it directly.*

2.  **Start the application:**
    ```bash
    docker-compose up --build -d
    ```

3.  **Open the application** in your browser at [http://127.0.0.1:5000](http://127.0.0.1:5000).
    *(Subsequent data updates can be triggered directly via the "🔄 Refresh Data from Drive" button in the UI).*

**To stop the application:**
```bash
docker-compose down
```

---

### Method 2: Manual Installation (with Python)

Use this method if you prefer not to use Docker.

1.  **Create and activate a virtual environment:**

    ```bash
    # For macOS/Linux
    python3 -m venv venv
    source venv/bin/activate
    ```
    ```powershell
    # For Windows (PowerShell)
    python -m venv venv
    .\venv\Scripts\Activate.ps1
    ```
2.  **Install dependencies:**
    ```bash
    python -m pip install -r requirements.txt
    ```
3.  **Fetch your chat data** (run this on first launch and to update):
    ```bash
    python read_chats.py
    ```
4.  **Start the web server:**
    ```bash
    python server.py
    ```
5.  **Open the application** in your browser at [http://127.0.0.1:5000](http://127.0.0.1:5000).

## 📖 How to Use

*   **Navigation:** Drag the canvas to pan. Use the mouse wheel to zoom in and out.
*   **View details:** Click on a chat node to open the side panel with detailed information.
*   **Add to favorites:** Click the star icon (☆) in the side panel.
*   **Manage tags:**
    *   Click the "Manage Tags" button to create or delete global tags in the modal window.
    *   In the side panel, select a tag from the dropdown list to assign it to the current chat.
*   **Open source file:** Click the "↗️ Open source file in Google Drive" button in the side panel to navigate to the file on your Drive.

## 🔗 Related Projects

[git-to-context (gtc)](https://github.com/ivanbaluta/git-to-context) helps you prepare code for review in Google AI Studio. Run `gtc . --diff HEAD` in your repository to inspect local changes, then copy the text from **LLM** view into a chat.

## 📜 License

This project is distributed under the MIT License. See the `LICENSE` file for more details.