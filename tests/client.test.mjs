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

function setTimeZone(t, zone) {
    const original = process.env.TZ;
    const local = Intl.DateTimeFormat().resolvedOptions().timeZone;
    t.after(() => {
        process.env.TZ = original ?? local;
        if (original === undefined) delete process.env.TZ;
    });
    process.env.TZ = zone;
}

function element() {
    return {
        style: {}, dataset: {},
        classList: {
            add(name) { this[name] = true; },
            remove(name) { this[name] = false; },
            toggle(name, enabled) { this[name] = enabled; }
        },
        appendChild(child) { this.lastChild = child; },
        replaceChildren() { this.lastChild = null; },
        addEventListener(type, callback) { this[type] = callback; }
    };
}

const documentStub = { ...element(), getElementById: element, querySelector: element, createElement: element };

async function mockClient(t) {
    globalThis.document = documentStub;
    globalThis.localStorage = { getItem: () => null, setItem() {} };
    globalThis.window = { vis: {
        DataSet: class {
            clear() { this.items = []; }
            add(items) { this.items.push(...items); }
        },
        Network: class { on(type, callback) { this[type] = callback; } }
    } };
    t.after(() => {
        delete globalThis.document;
        delete globalThis.localStorage;
        delete globalThis.window;
        state.currentOpenChatId = null;
        state.network = null;
        state.nodesDataSet = null;
        state.edgesDataSet = null;
    });
    t.mock.method(globalThis, 'setTimeout', () => {});
    const { loadAndRender } = await import('../static/script.js');
    const { DOM } = await import('../static/js/dom.js');
    return { DOM, loadAndRender, initialize: document.DOMContentLoaded };
}

test('a legacy map with invalid links still renders valid chats and branches', async t => {
    const { data } = mockServer(t);
    const { initialize } = await mockClient(t);
    const { applyFilters, preserveBranchIntegrity } = await import('../static/js/filters.js');
    const { renderGraph } = await import('../static/js/graph.js');
    const badLinks = [null, {}, { id: null }, { id: 42 }, { id: 'prompts/' }, { id: ' ' }, { id: 'A' }];
    data['chat_data.json'].chats = [
        { fileId: 'A', fileName: 'Root', parent: { id: null }, children: [...badLinks, { id: 'prompts/B' }] },
        { fileId: 'B', fileName: 'Child', parent: { id: 'prompts/A' } },
        { fileId: 'C', fileName: 'Other', parent: { id: 42 }, children: 'invalid' }
    ];
    await initialize();
    const [root, child] = state.fullChatData;
    assert.equal(state.focusNodeId, 'A');
    assert.deepEqual(root.children, [{ id: 'prompts/B' }]);
    assert.deepEqual(applyFilters({ showHasBranches: true }), [root, child]);
    assert.deepEqual(preserveBranchIntegrity([child]), [root, child]);

    renderGraph(state.fullChatData);
    assert.equal(state.nodesDataSet.items.length, 3);
    assert.deepEqual(state.edgesDataSet.items.map(edge => edge.id), ['A->B']);
});

test('reloading updates the open chat and closes it when the chat disappears', async t => {
    setTimeZone(t, 'Asia/Bangkok');
    const { data, writes } = mockServer(t);
    const { DOM, loadAndRender, initialize } = await mockClient(t);
    data['chat_data.json'].chats = [{ fileId: 'B', fileName: 'Original' }];
    await initialize();
    state.network.click({ nodes: ['B'] });
    assert.equal(DOM.descTitle.lastChild.textContent, 'Original');
    assert.equal(DOM.createdDateEl.innerText, 'Created: Unknown');
    data['chat_data.json'].chats = [{
        fileId: 'B', fileName: 'Renamed', description: 'Updated',
        createdDate: '2025-12-31T17:00:00Z', modifiedDate: '2026-01-01T17:00:00Z'
    }];
    data['/api/favorites'] = ['B'];
    data['/api/tag-data'] = { tags: { B: ['new'] }, allTags: ['new'] };
    await loadAndRender();
    assert.equal(DOM.descriptionPanel.classList.hidden, false);
    assert.equal(DOM.descTitle.lastChild.textContent, 'Renamed');
    assert.equal(DOM.descContent.innerText, 'Updated');
    assert.equal(DOM.createdDateEl.innerText, 'Created: 2026-01-01');
    assert.equal(DOM.modifiedDateEl.innerText, 'Modified: 2026-01-02');
    assert.equal(DOM.favoriteStar.innerText, '★');
    assert.equal(DOM.descTagsList.lastChild.innerText, 'new');

    data['chat_data.json'].chats = [];
    data['/api/favorites'] = [];
    data['/api/tag-data'].tags = {};
    await loadAndRender();
    assert.equal(DOM.descriptionPanel.classList.hidden, true);
    assert.equal(state.currentOpenChatId, null);
    state.network.click({ nodes: ['B'] });
    await DOM.favoriteStar.click();
    DOM.addTagSelect.value = 'new';
    await DOM.addTagSelect.change();
    assert.deepEqual(writes, []);
});

test('reloading does not reopen a manually closed chat', async t => {
    const { data } = mockServer(t);
    const { DOM, loadAndRender, initialize } = await mockClient(t);
    data['chat_data.json'].chats = [{ fileId: 'A', fileName: 'Still here' }];
    await initialize();
    state.network.click({ nodes: ['A'] });
    DOM.closeDescPanelBtn.click();
    await loadAndRender();
    assert.equal(state.currentOpenChatId, null);
    assert.equal(DOM.descriptionPanel.classList.hidden, true);
});

test('a failed tag assignment cannot remove a tag from a newly opened chat', async t => {
    const { data, writes } = mockServer(t);
    data['/api/tags'] = Response.json({ message: 'Save failed' }, { status: 500 });
    const { DOM, initialize } = await mockClient(t);
    await initialize();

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

for (const [zone, midnight, nextMidnight] of [
    ['Asia/Bangkok', '2025-03-08T17:00:00Z', '2025-03-09T17:00:00Z'],
    ['America/New_York', '2025-03-09T05:00:00Z', '2025-03-10T04:00:00Z']
]) {
    test(`date filters include the full local day in ${zone}`, async t => {
        setTimeZone(t, zone);
        await mockClient(t);
        const { applyFilters } = await import('../static/js/filters.js');
        const start = Date.parse(midnight);
        const end = Date.parse(nextMidnight);
        const chats = [start - 1, start, end - 1, end].map(time => ({ modifiedDate: new Date(time).toISOString() }));
        const previous = state.fullChatData;
        t.after(() => { state.fullChatData = previous; });
        state.fullChatData = chats;

        const date = '2025-03-09';
        assert.deepEqual(applyFilters({ startDate: date, endDate: date }), chats.slice(1, 3));
        assert.deepEqual(applyFilters({ startDate: date }), chats.slice(1));
        assert.deepEqual(applyFilters({ endDate: date }), chats.slice(0, 3));
    });
}
