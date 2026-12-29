/**
 * @file Backend API communication functions.
 */

import { state, API } from './state.js';

const REQUEST_TIMEOUT_MS = 30_000;
const RESTORE_HEADER = 'X-Restore-Version';
let restoreVersion = '0';

async function requestJSON(url, { versions, ...options } = {}) {
    // A timeout during a local write could leave the client guessing whether it succeeded.
    const signal = !options.method || url === API.refreshData ? AbortSignal.timeout(REQUEST_TIMEOUT_MS) : undefined;
    const response = await fetch(url, { ...options, signal });
    versions?.add(response.headers.get(RESTORE_HEADER) ?? '0');
    if (url === API.chatData && response.status === 404) return { chats: [] };
    if (!response.ok) {
        const error = await response.json().catch(() => null);
        if (error?.code === 'stale_restore') state.dataReady = false;
        const failure = new Error(error?.message || `Request failed (${response.status}).`);
        failure.status = response.status;
        throw failure;
    }
    return response.json();
}

function sendJSON(url, method, change) {
    const headers = { 'Content-Type': 'application/json' };
    if (method === 'PATCH') headers[RESTORE_HEADER] = restoreVersion;
    return requestJSON(url, {
        method,
        headers,
        body: JSON.stringify(change)
    });
}

function patch(url, change) {
    if (!state.dataReady) throw new Error('Reload the page before editing.');
    return sendJSON(url, 'PATCH', change);
}

export function listBackups() {
    return requestJSON(API.backups);
}

export async function createBackup() {
    const result = await sendJSON(API.backups, 'POST', {});
    if (!result?.backup?.id) throw new Error('Could not confirm creation. Reopen Backups to check the list.');
}

export async function restoreBackup(id, folderKnown) {
    try {
        const result = await sendJSON(API.restoreBackup, 'POST', { id, confirmed: true, folderKnown });
        if (result?.status !== 'success') throw new Error('Unexpected response.');
    } catch (error) {
        // A lost response or failed rollback can leave the displayed graph stale.
        if (error.status && error.status < 500) throw error;
        state.dataReady = false;
        const message = error.status ? error.message : 'Could not confirm the restore.';
        const failure = new Error(message + ' Reload the page before editing.', { cause: error });
        failure.restoreUncertain = true;
        throw failure;
    }
}

function applyTagData({ tags, allTags }) {
    if (!tags || typeof tags !== 'object' || Array.isArray(tags) ||
        !Object.values(tags).every(Array.isArray) || !Array.isArray(allTags)) {
        throw new Error('Invalid tag data.');
    }
    state.tagsData = tags;
    state.allTags = allTags;
}

function validChatId(id) {
    // IDs are keys in the tag lookup and are joined with "->" for graph edges.
    return typeof id === 'string' && id.length > 0 && id.length <= 255 &&
        !/[\s/]/.test(id) && !id.includes('->') && !Object.hasOwn(Object.prototype, id);
}

/**
 * Keep the last snapshot intact until every read succeeds.
 */
export async function loadInitialData() {
    state.dataReady = false;
    const versions = new Set();
    const [favorites, tagData, chatData] = await Promise.all([
        requestJSON(API.favorites, { versions }),
        requestJSON(API.tagData, { versions }),
        requestJSON(API.chatData, { versions })
    ]);
    if (versions.size !== 1) throw new Error('A backup was restored during loading. Reload the page.');
    const chats = chatData?.chats;
    if (!Array.isArray(favorites)) throw new Error('Invalid favorites data.');
    if (!Array.isArray(chats)) throw new Error('Invalid chat data.');
    const ids = new Set();
    for (const chat of chats) {
        if (!validChatId(chat?.fileId) || typeof chat.fileName !== 'string' ||
            [chat.description, chat.createdDate, chat.modifiedDate].some(
                value => value != null && typeof value !== 'string'
            )) {
            throw new Error('Invalid chat data.');
        }
        if (ids.has(chat.fileId)) throw new Error('Duplicate chat ID.');
        ids.add(chat.fileId);

        // A legacy map can contain invalid links until the first sync after an upgrade.
        const validLink = link => {
            if (typeof link?.id !== 'string') return false;
            const id = link.id.replace(/^prompts\//, '');
            return validChatId(id) && id !== chat.fileId;
        };
        if (!validLink(chat.parent)) chat.parent = null;
        chat.children = Array.isArray(chat.children) ? chat.children.filter(validLink) : [];
    }
    chats.sort((a, b) => new Date(b.modifiedDate || 0) - new Date(a.modifiedDate || 0));

    applyTagData(tagData);
    state.favoriteIds = new Set(favorites);
    state.fullChatData = chats;
    [restoreVersion] = versions;
    state.dataReady = true;
}

export async function setFavorite(chatId, favorite) {
    const { favorites } = await patch(API.favorites, { chatId, favorite });
    if (!Array.isArray(favorites)) throw new Error('Invalid favorites data.');
    state.favoriteIds = new Set(favorites);
}

export async function setChatTag(chatId, tag, assigned) {
    applyTagData(await patch(API.tags, { chatId, tag, assigned }));
}

export async function setGlobalTag(tag, present) {
    applyTagData(await patch(API.allTags, { tag, present }));
}

export function triggerRefresh() {
    return requestJSON(API.refreshData, { method: 'POST' });
}

export function queryRefreshStatus() {
    return requestJSON(API.refreshStatus);
}
