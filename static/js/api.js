/**
 * @file Backend API communication functions.
 */

import { state, API } from './state.js';

const REQUEST_TIMEOUT_MS = 30_000;

async function requestJSON(url, options) {
    // The server starts a background job, so no individual read needs to wait for Drive.
    const signal = options?.method === 'PATCH' ? undefined : AbortSignal.timeout(REQUEST_TIMEOUT_MS);
    const response = await fetch(url, { ...options, signal });
    if (url === API.chatData && response.status === 404) return { chats: [] };
    if (!response.ok) {
        const error = await response.json().catch(() => null);
        throw new Error(error?.message || `Request failed (${response.status}).`);
    }
    return response.json();
}

function patch(url, change) {
    if (!state.dataReady) throw new Error('Reload the page before editing.');
    return requestJSON(url, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(change)
    });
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
    const [favorites, tagData, chatData] = await Promise.all([
        requestJSON(API.favorites),
        requestJSON(API.tagData),
        requestJSON(API.chatData)
    ]);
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
