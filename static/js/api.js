/**
 * @file Backend API communication functions.
 */

import { state, API } from './state.js';

async function requestJSON(url, options) {
    const response = await fetch(url, options);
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

/**
 * Keep the last snapshot intact until every read succeeds.
 */
export async function loadInitialData() {
    state.dataReady = false;
    const [favorites, tagData, { chats }] = await Promise.all([
        requestJSON(API.favorites),
        requestJSON(API.tagData),
        requestJSON(API.chatData)
    ]);
    if (!Array.isArray(favorites) || !Array.isArray(chats)) throw new Error('Invalid chat or favorites data.');
    // The server can still serve a legacy map before the first sync after an upgrade.
    for (const chat of chats) {
        const validLink = link => {
            if (typeof link?.id !== 'string') return false;
            const id = link.id.replace(/^prompts\//, '');
            return id.length > 0 && id.length <= 255 && !/[\s/]/.test(id) && id !== chat.fileId;
        };
        if (!validLink(chat.parent)) chat.parent = null;
        chat.children = Array.isArray(chat.children) ? chat.children.filter(validLink) : [];
    }
    chats.sort((a, b) => new Date(b.modifiedDate || 0) - new Date(a.modifiedDate || 0));
    const rootNode = chats.find(chat => chat.parent === null);

    applyTagData(tagData);
    state.favoriteIds = new Set(favorites);
    state.fullChatData = chats;
    state.focusNodeId = rootNode?.fileId ?? (chats[0]?.fileId ?? null);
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
