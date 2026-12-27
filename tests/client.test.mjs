import assert from 'node:assert/strict';
import test from 'node:test';
import * as api from '../static/js/api.js';
import { state } from '../static/js/state.js';

function mockServer(t) {
    const data = {
        '/api/favorites': ['A'],
        '/api/tag-data': { tags: { B: ['work'] }, allTags: ['work'] },
        'chat_data.json': { chats: [] }
    };
    const writes = [];
    t.mock.method(globalThis, 'fetch', async (url, { method = 'GET', body } = {}) => {
        if (method !== 'GET') writes.push([method, url, JSON.parse(body)]);
        return data[url] instanceof Response ? data[url] : Response.json(data[url]);
    });
    return { data, writes };
}

test('a failed reload keeps the previous data and blocks writes until recovery', async t => {
    const { data, writes } = mockServer(t);
    await api.loadInitialData();
    data['/api/favorites'] = Response.json({ message: 'Read failed' }, { status: 500 });
    data['/api/tag-data'] = { tags: {}, allTags: [] };

    await assert.rejects(api.loadInitialData());
    assert.deepEqual(state.favoriteIds, new Set(['A']));
    assert.deepEqual(state.tagsData, { B: ['work'] });
    assert.deepEqual(state.allTags, ['work']);
    await assert.rejects(api.setFavorite('B', true));
    await assert.rejects(api.setChatTag('A', 'work', true));
    await assert.rejects(api.setGlobalTag('work', false));
    assert.deepEqual(writes, []);

    data['/api/favorites'] = ['C'];
    await api.loadInitialData();
    data['/api/favorites'] = { favorites: ['C', 'D', 'B'] };
    await api.setFavorite('B', true);
    assert.deepEqual(writes, [['PATCH', '/api/favorites', { chatId: 'B', favorite: true }]]);
    assert.deepEqual(state.favoriteIds, new Set(['C', 'D', 'B']));
});

test('deleting a global tag updates its assignments in the same request', async t => {
    const { data, writes } = mockServer(t);
    await api.loadInitialData();
    data['/api/all-tags'] = { tags: {}, allTags: [] };
    await api.setGlobalTag('work', false);
    assert.deepEqual(writes, [['PATCH', '/api/all-tags', { tag: 'work', present: false }]]);
    assert.deepEqual(state.tagsData, {});
    assert.deepEqual(state.allTags, []);
});

test('a failed tag assignment cannot remove a tag from a newly opened chat', async t => {
    const { data, writes } = mockServer(t);
    data['/api/tags'] = Response.json({ message: 'Save failed' }, { status: 500 });
    const element = () => ({
        style: {}, dataset: {}, classList: { add() {}, remove() {}, toggle() {} },
        appendChild() {}, addEventListener(type, callback) { this[type] = callback; }
    });
    globalThis.document = { ...element(), getElementById: element, querySelector: element, createElement: element };
    globalThis.localStorage = { getItem: () => null };
    t.after(() => {
        delete globalThis.document;
        delete globalThis.localStorage;
    });
    t.mock.method(globalThis, 'setTimeout', () => {});
    await import('../static/script.js');
    const { DOM } = await import('../static/js/dom.js');
    await document.DOMContentLoaded();

    state.currentOpenChatId = 'A';
    DOM.addTagSelect.value = 'work';
    const saving = DOM.addTagSelect.change();
    state.currentOpenChatId = 'B';
    assert.equal(DOM.addTagSelect.disabled, true);
    await saving;

    assert.equal(DOM.addTagSelect.disabled, false);
    assert.equal(DOM.notificationBar.textContent, 'Save failed');
    assert.deepEqual(writes, [['PATCH', '/api/tags', { chatId: 'A', tag: 'work', assigned: true }]]);
    assert.deepEqual(state.tagsData, { B: ['work'] });
});
