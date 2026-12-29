import assert from 'node:assert/strict';
import test from 'node:test';
import vis from '../static/vis-network.min.js';
import * as api from '../static/js/api.js';
import { state, STORAGE_KEY } from '../static/js/state.js';

function mockServer(t) {
    const data = {
        '/api/favorites': ['A'],
        '/api/tag-data': { tags: { B: ['work'] }, allTags: ['work'] },
        'chat_data.json': { chats: [] }
    };
    const writes = [];
    t.mock.method(globalThis, 'fetch', async (url, { method = 'GET', body, signal, headers } = {}) => {
        if (method !== 'GET') writes.push([method, url, body && JSON.parse(body)]);
        const result = typeof data[url] === 'function' ? await data[url](signal, method, headers) : data[url];
        return result instanceof Response ? result : Response.json(result);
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

test('invalid chat records and duplicate IDs cannot replace the last good snapshot', async t => {
    const { data, writes } = mockServer(t);
    const root = { fileId: 'A', fileName: 'Root', description: null, createdDate: null, modifiedDate: null };
    const child = { fileId: 'B', fileName: 'Child', parent: { id: 'prompts/A' } };
    data['chat_data.json'] = { chats: [root] };
    await api.loadInitialData();
    const previous = state.fullChatData;
    data['/api/favorites'] = [];
    data['/api/tag-data'] = { tags: {}, allTags: [] };

    const invalidRecords = [
        null, [], {}, { ...root, fileName: null }, { ...root, fileId: 1 },
        { ...root, fileId: '' }, { ...root, fileId: 'a b' }, { ...root, fileId: 'a/b' },
        { ...root, fileId: 'A->B' }, { ...root, fileId: 'x'.repeat(256) },
        { ...root, fileId: 'constructor' }, { ...root, fileId: '__proto__' },
        { ...root, description: {} }, { ...root, createdDate: [] }, { ...root, modifiedDate: false }
    ];
    for (const map of [null, {}, { chats: {} }, ...invalidRecords.map(record => ({ chats: [child, record] }))]) {
        data['chat_data.json'] = map;
        await assert.rejects(api.loadInitialData(), /Invalid chat/);
        assert.equal(state.dataReady, false);
        assert.equal(state.fullChatData, previous);
    }
    data['chat_data.json'] = { chats: [root, child, child] };
    await assert.rejects(api.loadInitialData(), /Duplicate chat ID/);
    assert.equal(state.dataReady, false);
    assert.equal(state.fullChatData, previous);
    assert.deepEqual(state.favoriteIds, new Set(['A']));
    assert.deepEqual(state.tagsData, { B: ['work'] });
    assert.deepEqual(state.allTags, ['work']);
    await assert.rejects(api.setFavorite('A', false));
    assert.deepEqual(writes, []);

    data['chat_data.json'] = { chats: [root, child] };
    await api.loadInitialData();
    assert.equal(state.dataReady, true);
    assert.equal(state.fullChatData.length, 2);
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

test('a restore between reads cannot mix versions, even with a missing map', async t => {
    const { data } = mockServer(t);
    await api.loadInitialData();
    const headers = { 'X-Restore-Version': 'first' };
    data['/api/favorites'] = () => Response.json(['C'], { headers });
    data['/api/tag-data'] = () => Response.json({ tags: {}, allTags: [] }, { headers });
    data['chat_data.json'] = new Response(null, { status: 404 });
    await assert.rejects(api.loadInitialData(), /restored during loading/);
    assert.equal(state.dataReady, false);
    assert.deepEqual(state.favoriteIds, new Set(['A']));
    assert.deepEqual(state.tagsData, { B: ['work'] });
    data['chat_data.json'] = new Response(null, { status: 404, headers });
    await api.loadInitialData();
    assert.deepEqual(state.favoriteIds, new Set(['C']));
});

test('edits send the loaded version and a stale restore conflict stops further edits', async t => {
    const { data, writes } = mockServer(t);
    const headers = { 'X-Restore-Version': 'first' };
    for (const url of Object.keys(data)) data[url] = Response.json(data[url], { headers });
    await api.loadInitialData();
    data['/api/tags'] = (_, method, sent) => {
        assert.equal(sent['X-Restore-Version'], 'first');
        return Response.json({ message: 'Missing tag' }, { status: 409 });
    };
    await assert.rejects(api.setChatTag('B', 'work', false), /Missing tag/);
    assert.equal(state.dataReady, true);
    data['/api/all-tags'] = (_, method, sent) => {
        assert.equal(sent['X-Restore-Version'], 'first');
        return Response.json({ code: 'stale_restore', message: 'Reload the page' }, { status: 409 });
    };
    await assert.rejects(api.setGlobalTag('work', false), /Reload/);
    assert.equal(state.dataReady, false);
    await assert.rejects(api.setFavorite('A', false), /Reload/);
    assert.equal(writes.length, 2);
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
        style: {}, dataset: {}, value: '', checked: false,
        classList: {
            add(name) { this[name] = true; },
            remove(name) { this[name] = false; },
            toggle(name, enabled) { this[name] = enabled; }
        },
        append(...children) { this.lastChild = children.at(-1); },
        appendChild(child) { this.lastChild = child; },
        showModal() { this.open = true; },
        close() { this.open = false; },
        querySelector() { return null; },
        replaceChildren() { this.lastChild = null; },
        addEventListener(type, callback) { this[type] = callback; }
    };
}

const documentStub = { ...element(), getElementById: element, querySelector: element, createElement: element };

class TestBroadcastChannel {
    postMessage() {}
}

async function mockClient(t) {
    globalThis.document = documentStub;
    const saved = new Map();
    globalThis.localStorage = {
        getItem: key => saved.get(key) ?? null,
        setItem: (key, value) => saved.set(key, value),
        removeItem: key => saved.delete(key)
    };
    globalThis.window = { BroadcastChannel: TestBroadcastChannel, vis: {
        DataSet: vis.DataSet,
        Network: class {
            on(type, callback) { this[type] = callback; }
            focus(id) { this.focused = id; }
        }
    } };
    t.after(() => {
        clearFilters();
        delete globalThis.document;
        delete globalThis.localStorage;
        delete globalThis.window;
        state.currentOpenChatId = null;
        state.network = null;
        state.nodesDataSet = null;
        state.edgesDataSet = null;
    });
    t.mock.method(globalThis, 'setTimeout', (callback, delay) => { if (!delay) callback(); });
    const { loadAndRender, updateGraph } = await import('../static/script.js');
    const { clearFilters } = await import('../static/js/filters.js');
    const { DOM } = await import('../static/js/dom.js');
    return { DOM, loadAndRender, updateGraph, initialize: document.DOMContentLoaded };
}

test('a legacy map with invalid links still renders valid chats and branches', async t => {
    const { data } = mockServer(t);
    const { initialize } = await mockClient(t);
    const { applyFilters, preserveBranchIntegrity } = await import('../static/js/filters.js');
    const badLinks = [null, {}, { id: null }, { id: 42 }, { id: 'prompts/' }, { id: ' ' }, { id: 'A' }];
    data['chat_data.json'].chats = [
        { fileId: 'A', fileName: 'Root', parent: { id: null }, children: [...badLinks, { id: 'prompts/B' }] },
        { fileId: 'B', fileName: 'Child', parent: { id: 'prompts/A' } },
        { fileId: 'C', fileName: 'Other', parent: { id: 42 }, children: 'invalid' }
    ];
    await initialize();
    const [root, child] = state.fullChatData;
    assert.deepEqual(root.children, [{ id: 'prompts/B' }]);
    assert.deepEqual(applyFilters({ showHasBranches: true }), [root, child]);
    assert.deepEqual(preserveBranchIntegrity([child]), [root, child]);

    assert.equal(state.network.focused, 'A');
    assert.equal(state.nodesDataSet.length, 3);
    assert.deepEqual(state.edgesDataSet.getIds(), ['A->B']);
});

test('rendering the same graph is a no-op and changing a favorite updates only its node', async t => {
    const { data } = mockServer(t);
    const { initialize, updateGraph } = await mockClient(t);
    data['chat_data.json'].chats = [
        { fileId: 'B', fileName: 'Child', parent: { id: 'prompts/A' } },
        { fileId: 'A', fileName: 'Root' }
    ];
    await initialize();
    const events = [];
    state.nodesDataSet.on('*', (event, { items }) => events.push(['nodes', event, items]));
    state.edgesDataSet.on('*', (event, { items }) => events.push(['edges', event, items]));
    updateGraph();
    assert.deepEqual(events, []);
    state.favoriteIds.add('B');
    updateGraph();
    assert.deepEqual(events, [['nodes', 'update', ['B']]]);
    assert.equal(state.nodesDataSet.get('B').color, '#FFD700');
});

test('resetting filters and refreshing restore the sorted node and sibling order', async t => {
    const { data } = mockServer(t);
    const { DOM, initialize, updateGraph, loadAndRender } = await mockClient(t);
    const chats = [
        { fileId: 'A', fileName: 'Root' },
        { fileId: 'B', fileName: 'First', parent: { id: 'A' } },
        { fileId: 'C', fileName: 'Second', parent: { id: 'A' } },
        { fileId: 'D', fileName: 'Other' }
    ];
    data['chat_data.json'].chats = chats;
    await initialize();
    DOM.searchInput.value = 'Second';
    updateGraph(true);
    assert.deepEqual(state.nodesDataSet.getIds(), ['A', 'C']);
    const removed = [];
    state.nodesDataSet.on('remove', (_, { items }) => removed.push(...items));
    DOM.clearFiltersBtn.click();
    assert.deepEqual(state.nodesDataSet.getIds(), ['A', 'B', 'C', 'D']);
    assert.deepEqual(state.edgesDataSet.getIds(), ['A->B', 'A->C']);
    assert.deepEqual(removed, ['C']);

    chats[2].modifiedDate = '2026-01-02T00:00:00Z';
    chats[3].modifiedDate = '2026-01-03T00:00:00Z';
    await loadAndRender();
    assert.deepEqual(state.nodesDataSet.getIds(), ['D', 'C', 'A', 'B']);
    assert.deepEqual(state.edgesDataSet.getIds(), ['A->C', 'A->B']);
    assert.equal(state.network.focused, 'D');
});

test('restoring a nested branch reconnects even the edges that survived filtering', async t => {
    const { data } = mockServer(t);
    const { DOM, initialize, updateGraph } = await mockClient(t);
    data['chat_data.json'].chats = [
        { fileId: 'D', fileName: 'D', parent: { id: 'C' } },
        { fileId: 'A', fileName: 'A' },
        { fileId: 'B', fileName: 'B', parent: { id: 'A' } },
        { fileId: 'C', fileName: 'C', parent: { id: 'A' } }
    ];
    await initialize();
    const initialEdges = state.edgesDataSet.getIds();
    DOM.searchInput.value = 'D';
    updateGraph(true);
    assert.deepEqual(state.nodesDataSet.getIds(), ['D', 'A', 'C']);

    // Keeping C->D attached makes vis-network place C above B after reset.
    const reconnected = [];
    state.edgesDataSet.on('add', (_, { items }) => reconnected.push(...items));
    DOM.clearFiltersBtn.click();
    assert.deepEqual(state.nodesDataSet.getIds(), ['D', 'A', 'B', 'C']);
    assert.deepEqual(reconnected, initialEdges);
});

test('filter and sync changes remove obsolete nodes, links and descriptions', async t => {
    const { data } = mockServer(t);
    const { initialize } = await mockClient(t);
    const { renderGraph } = await import('../static/js/graph.js');
    data['chat_data.json'].chats = [
        { fileId: 'B', fileName: 'Child', description: 'Old', parent: { id: 'prompts/A' } },
        { fileId: 'A', fileName: 'Root' }
    ];
    await initialize();
    const [child, root] = state.fullChatData;
    assert.equal(state.network.focused, root.fileId);
    const moved = { ...child, parent: { id: 'C' }, fileName: 'New.txt', description: null };
    const other = { fileId: 'C', fileName: 'Other' };
    assert.equal(renderGraph([moved, other]), 'C');
    assert.equal(state.nodesDataSet.get('A'), null);
    assert.equal(state.nodesDataSet.get('B').label, 'New');
    assert.equal(state.nodesDataSet.get('B').title, undefined);
    assert.deepEqual(state.edgesDataSet.getIds(), ['C->B']);
    assert.equal(renderGraph([moved]), 'B');
    assert.equal(state.edgesDataSet.length, 0);
    renderGraph([]);
    assert.equal(state.nodesDataSet.length, 0);
});

test('an open tooltip survives a favorite change but clears on refresh or filtering out its node', async t => {
    const { data } = mockServer(t);
    const { DOM, initialize, loadAndRender, updateGraph } = await mockClient(t);
    const chat = { fileId: 'A', fileName: 'Root', description: 'Original' };
    data['chat_data.json'].chats = [chat];
    await initialize();
    const tooltip = element();
    t.mock.method(DOM.networkContainer, 'querySelector', selector => selector === '.vis-tooltip' ? tooltip : null);
    tooltip.appendChild(chat.description);
    state.favoriteIds.delete('A');
    updateGraph();
    assert.equal(tooltip.lastChild, 'Original');
    chat.description = 'New';
    await loadAndRender();
    assert.equal(tooltip.lastChild, null);
    assert.equal(state.nodesDataSet.get('A').title, 'New');
    tooltip.appendChild(chat.description);
    DOM.searchInput.value = 'missing';
    updateGraph(true);
    assert.equal(tooltip.lastChild, null);
});

test('saved filters focus the visible branch and ignore deleted tags', async t => {
    const { data } = mockServer(t);
    const { DOM, initialize } = await mockClient(t);
    data['chat_data.json'].chats = [
        { fileId: 'A', fileName: 'Hidden' },
        { fileId: 'B', fileName: 'Branch', parent: { id: 'prompts/C' } },
        { fileId: 'C', fileName: 'Visible root' }
    ];
    localStorage.setItem(STORAGE_KEY, JSON.stringify({
        searchText: 'BRanch', selectedTags: ['work', 'deleted'], tagMatchMode: 'AND'
    }));
    await initialize();
    assert.deepEqual(state.nodesDataSet.getIds(), ['B', 'C']);
    assert.equal(state.network.focused, 'C');
    assert.equal(DOM.chatCounter.innerText, 'Showing: 2 of 3');
    const saved = JSON.parse(localStorage.getItem(STORAGE_KEY));
    assert.equal(saved.searchText, 'BRanch');
    assert.deepEqual(saved.selectedTags, ['work']);
    DOM.clearFiltersBtn.click();
    assert.equal(localStorage.getItem(STORAGE_KEY), null);
    assert.equal(state.nodesDataSet.length, 3);
    assert.equal(state.network.focused, 'A');
});

test('tag matching combines with favorites and preserves a shared ancestor only once', async t => {
    const { data } = mockServer(t);
    const { initialize } = await mockClient(t);
    const { applyFilters, preserveBranchIntegrity } = await import('../static/js/filters.js');
    data['chat_data.json'].chats = [
        { fileId: 'A', fileName: 'One', parent: { id: 'C' } },
        { fileId: 'B', fileName: 'Two', parent: { id: 'C' } },
        { fileId: 'C', fileName: 'Parent' }
    ];
    data['/api/tag-data'] = { tags: { A: ['one'], B: ['one', 'two'] }, allTags: ['one', 'two'] };
    await initialize();
    const [a, b, parent] = state.fullChatData;
    const selectedTags = new Set(['one', 'two']);
    assert.deepEqual(applyFilters({ selectedTags, tagMatchMode: 'AND' }), [b]);
    assert.deepEqual(applyFilters({ selectedTags, showFavorites: true }), [a]);
    const matches = applyFilters({ selectedTags, tagMatchMode: 'OR' });
    assert.deepEqual(matches, [a, b]);
    assert.deepEqual(preserveBranchIntegrity(matches), [a, b, parent]);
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
    assert.equal(state.nodesDataSet.get('B').label, 'Renamed');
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
    assert.equal(DOM.networkContainer.style.display, 'none');
    assert.equal(state.nodesDataSet.length, 0);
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

const backup = {
    id: 'sample', createdAt: '2026-08-24T12:30:00Z', reason: 'manual', chats: 2, favorites: 1, tags: 3
};

test('manual creation refreshes the list and blocks concurrent writes', async t => {
    const { data, writes } = mockServer(t);
    const { DOM, initialize } = await mockClient(t);
    const result = { backups: [], folderKnown: true, invalidCount: 0 };
    let finish;
    data['/api/backups'] = (_, method) => {
        if (method === 'GET') return result;
        return new Promise(resolve => { finish = resolve; });
    };
    await initialize();
    await DOM.backupsBtn.click();
    assert.equal(DOM.backupsDialog.open, true);
    assert.match(DOM.backupStatus.textContent, /No backups/);

    const saving = DOM.createBackupBtn.click();
    assert.equal(DOM.createBackupBtn.disabled, true);
    assert.equal(DOM.refreshDataBtn.disabled, true);
    assert.equal(DOM.backupList.inert, true);
    await DOM.createBackupBtn.click();
    await DOM.refreshDataBtn.click();
    result.backups.push(backup);
    finish({ backup });
    await saving;
    assert.deepEqual(writes, [['POST', '/api/backups', {}]]);
    assert.equal(DOM.createBackupBtn.disabled, false);
    assert.equal(DOM.backupList.inert, false);
    assert.match(DOM.backupStatus.textContent, /Backup created/);
    assert.match(DOM.backupList.lastChild.lastChild.ariaLabel, /Manual/);
    DOM.backupsDialog.close();
});

test('a missing map allows browsing backups before the first sync but not creating one', async t => {
    const { data, writes } = mockServer(t);
    const { DOM, initialize } = await mockClient(t);
    data['chat_data.json'] = new Response(null, { status: 404 });
    data['/api/backups'] = { backups: [], invalidCount: 0, folderKnown: false };
    await initialize();
    await DOM.backupsBtn.click();
    assert.equal(DOM.createBackupBtn.disabled, true);
    assert.match(DOM.backupWarning.textContent, /readable chat map/);
    await DOM.createBackupBtn.click();
    assert.deepEqual(writes, []);
    DOM.backupsDialog.close();
});

test('a failed initial load still allows a confirmed local restore without syncing Drive', async t => {
    const { data, writes } = mockServer(t);
    const { DOM, initialize } = await mockClient(t);
    t.mock.method(console, 'error', () => {});
    data['chat_data.json'] = new Response('{');
    data['/api/backups'] = { backups: [backup], invalidCount: 1, folderKnown: false };
    await initialize();
    assert.match(DOM.notificationBar.textContent, /open Backups/);
    assert.equal(DOM.backupsBtn.disabled, false);
    await DOM.backupsBtn.click();
    assert.equal(DOM.createBackupBtn.disabled, true);
    assert.equal(DOM.backupWarning.hidden, false);
    const restore = DOM.backupList.lastChild.lastChild;
    restore.click();
    assert.equal(DOM.restoreDialog.open, true);
    assert.match(DOM.restoreWarning.textContent, /Drive folder/);
    assert.match(DOM.restoreDetails.textContent, /Chats: 2 · Favorites: 1 · Tags: 3/);
    DOM.restoreDialog.close();
    assert.deepEqual(writes, []);

    data['/api/backups/restore'] = () => {
        data['chat_data.json'] = { chats: [{ fileId: 'A', fileName: 'Restored' }] };
        data['/api/favorites'] = ['B'];
        data['/api/tag-data'] = { tags: { A: ['new'] }, allTags: ['new'] };
        return { status: 'success' };
    };
    restore.click();
    await DOM.confirmRestoreBtn.onclick();
    assert.deepEqual(writes, [['POST', '/api/backups/restore', { id: 'sample', confirmed: true, folderKnown: false }]]);
    assert.equal(DOM.backupsDialog.open, false);
    assert.equal(DOM.restoreDialog.open, false);
    assert.equal(DOM.manageTagsBtn.disabled, false);
    assert.equal(state.nodesDataSet.get('A').label, 'Restored');
    assert.deepEqual(state.favoriteIds, new Set(['B']));
    assert.deepEqual(state.tagsData, { A: ['new'] });
});

test('a lost restore response blocks further edits until the current state is loaded', async t => {
    const { data, writes } = mockServer(t);
    await api.loadInitialData();
    data['/api/backups/restore'] = () => { throw new TypeError('Network error'); };
    await assert.rejects(api.restoreBackup(backup.id), /Reload the page/);
    await assert.rejects(api.setFavorite('A', false), /Reload the page/);
    assert.equal(writes.length, 1);
    await api.loadInitialData();
    assert.equal(state.dataReady, true);
});

test('an uncertain restore notifies other tabs and blocks local edits', async t => {
    const { data } = mockServer(t);
    const { DOM, initialize } = await mockClient(t);
    const notify = t.mock.method(TestBroadcastChannel.prototype, 'postMessage');
    data['/api/backups'] = { backups: [backup], invalidCount: 0, folderKnown: true };
    for (const reply of [
        () => { throw new TypeError('Network error'); },
        Response.json({ message: 'Disk error' }, { status: 500 }),
        new Response('{'),
        { status: 'unknown' }
    ]) {
        await initialize();
        data['/api/backups/restore'] = reply;
        await DOM.backupsBtn.click();
        DOM.backupList.lastChild.lastChild.click();
        await DOM.confirmRestoreBtn.onclick();
        assert.equal(DOM.manageTagsBtn.disabled, true);
        assert.match(DOM.backupStatus.textContent, /Reload the page/);
        assert.equal(DOM.createBackupBtn.disabled, true);
        assert.equal(notify.mock.callCount(), 1);
        notify.mock.resetCalls();
        DOM.backupsDialog.close();
    }
});

test('restore distinguishes a rejected request from failure to reload after success', async t => {
    const { data, writes } = mockServer(t);
    const { DOM, initialize } = await mockClient(t);
    const notify = t.mock.method(TestBroadcastChannel.prototype, 'postMessage');
    data['/api/backups'] = { backups: [backup], invalidCount: 0, folderKnown: true };
    data['/api/backups/restore'] = Response.json({ message: 'Sync in progress' }, { status: 409 });
    await initialize();
    await DOM.backupsBtn.click();
    const restore = DOM.backupList.lastChild.lastChild;
    restore.click();
    assert.equal(DOM.restoreWarning.textContent, '');
    await DOM.confirmRestoreBtn.onclick();
    assert.equal(DOM.backupStatus.textContent, 'Sync in progress');
    assert.equal(writes[0][2].folderKnown, true);
    assert.equal(notify.mock.callCount(), 0);
    assert.equal(DOM.backupsDialog.open, true);
    assert.equal(DOM.backupList.inert, false);
    assert.equal(DOM.createBackupBtn.disabled, false);

    data['/api/backups/restore'] = { status: 'success' };
    data['/api/favorites'] = Response.json({ message: 'Disk error' }, { status: 500 });
    restore.click();
    await DOM.confirmRestoreBtn.onclick();
    assert.match(DOM.backupStatus.textContent, /Backup restored.*Reload/);
    assert.equal(notify.mock.callCount(), 1);
    assert.equal(DOM.manageTagsBtn.disabled, true);
    assert.equal(DOM.backupsBtn.disabled, false);
    DOM.backupsDialog.close();
});

async function mockRefresh(t) {
    const { data } = mockServer(t);
    const { DOM, initialize } = await mockClient(t);
    data['chat_data.json'].chats = [{ fileId: 'A', fileName: 'Original' }];
    data['/api/refresh-data'] = { status: 'started' };
    await initialize();
    t.mock.method(console, 'error', () => {});
    setTimeout.mock.mockImplementation((callback, delay) => {
        if (!delay || delay === 1000) callback();
    });
    return { data, DOM };
}

test('interrupted syncs stop polling and release the controls for another refresh', async t => {
    const { data, DOM } = await mockRefresh(t);
    for (const [reply, expected] of [
        [{ status: 'idle' }, /refresh again/i],
        [{ status: 'error', message: 'Drive unavailable' }, /Drive unavailable/],
        [{ status: 'unknown' }, /Unexpected sync status/]
    ]) {
        data['/api/refresh-status'] = reply;
        await DOM.refreshDataBtn.click();
        assert.match(DOM.notificationBar.textContent, expected);
        assert.equal(DOM.notificationBar.className, 'error');
        assert.equal(DOM.refreshDataBtn.disabled, false);
        assert.equal(DOM.refreshSpinner.classList.hidden, true);
        assert.equal(DOM.favoriteStar.inert, false);
        assert.equal(DOM.manageTagsBtn.disabled, false);
    }
    data['/api/refresh-status'] = { status: 'success' };
    data['chat_data.json'].chats[0].fileName = 'Updated';
    await DOM.refreshDataBtn.click();
    assert.equal(state.nodesDataSet.get('A').label, 'Updated');
    assert.equal(DOM.notificationBar.className, 'success');
});

test('a slow status request finishes before the next poll is scheduled', async t => {
    const { data, DOM } = await mockRefresh(t);
    let release;
    let polls = 0;
    data['/api/refresh-status'] = () => {
        if (++polls === 1) return new Promise(resolve => { release = resolve; });
        return { status: 'success' };
    };
    const refresh = DOM.refreshDataBtn.click();
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(polls, 1);
    assert.equal(DOM.refreshDataBtn.disabled, true);
    assert.equal(DOM.refreshSpinner.classList.hidden, false);
    release({ status: 'running', current: 1 });
    await refresh;
    assert.equal(polls, 2);
    assert.equal(DOM.notificationBar.className, 'success');
});

test('the sync timeout measures time without progress, not total download time', async t => {
    const { data, DOM } = await mockRefresh(t);
    let now = 0;
    t.mock.method(Date, 'now', () => now);
    let polls = 0;
    data['/api/refresh-status'] = () => {
        now += 4 * 60_000;
        if (++polls > 3) return { status: 'success' };
        return { status: 'running', current: 1 };
    };
    await DOM.refreshDataBtn.click();
    assert.equal(polls, 3);
    assert.match(DOM.notificationBar.textContent, /No sync progress/);
    assert.equal(DOM.refreshDataBtn.disabled, false);
    assert.equal(DOM.manageTagsBtn.disabled, false);
});

test('a timeout starting or polling a sync releases the controls', async t => {
    const { data, DOM } = await mockRefresh(t);
    t.mock.method(AbortSignal, 'timeout', () =>
        AbortSignal.abort(new DOMException('Timeout', 'TimeoutError')));
    for (const url of ['/api/refresh-data', '/api/refresh-status']) {
        data[url] = signal => signal.throwIfAborted();
        await DOM.refreshDataBtn.click();
        assert.match(DOM.notificationBar.textContent, /timed out/);
        assert.equal(DOM.refreshDataBtn.disabled, false);
        assert.equal(DOM.manageTagsBtn.disabled, false);
        data[url] = { status: 'started' };
    }
});

test('a rejected map keeps the old graph read-only until the next successful refresh', async t => {
    const { data, DOM } = await mockRefresh(t);
    data['/api/refresh-status'] = { status: 'success' };
    data['chat_data.json'].chats[0].fileName = null;
    await DOM.refreshDataBtn.click();
    assert.equal(state.nodesDataSet.get('A').label, 'Original');
    assert.equal(DOM.networkContainer.style.display, 'block');
    assert.equal(DOM.notificationBar.className, 'error');
    assert.equal(DOM.refreshDataBtn.disabled, false);
    assert.equal(DOM.manageTagsBtn.disabled, true);
    data['chat_data.json'].chats[0].fileName = 'Recovered';
    await DOM.refreshDataBtn.click();
    assert.equal(state.nodesDataSet.get('A').label, 'Recovered');
    assert.equal(DOM.manageTagsBtn.disabled, false);
});

test('only a stale restore closes Manage Tags and keeps the reload warning visible', async t => {
    const { data } = mockServer(t);
    const { DOM, initialize } = await mockClient(t);
    await initialize();
    DOM.manageTagsBtn.click();
    setTimeout.mock.resetCalls();
    data['/api/all-tags'] = Response.json({ message: 'Save failed' }, { status: 409 });
    await DOM.allTagsList.lastChild.lastChild.onclick();
    assert.equal(DOM.tagManagerModal.classList.hidden, false);
    assert.equal(DOM.allTagsList.inert, false);
    assert.equal(DOM.notificationBar.textContent, 'Save failed');
    const [hide, delay] = setTimeout.mock.calls[0].arguments;
    assert.ok(delay > 0);
    hide();
    assert.equal(DOM.notificationBar.className, 'hidden');

    setTimeout.mock.resetCalls();
    data['/api/all-tags'] = Response.json({
        code: 'stale_restore', message: 'A backup was restored. Reload the page before editing.'
    }, { status: 409 });
    await DOM.allTagsList.lastChild.lastChild.onclick();
    assert.equal(DOM.tagManagerModal.classList.hidden, true);
    assert.equal(DOM.notificationBar.className, 'error');
    assert.match(DOM.notificationBar.textContent, /Reload the page/);
    assert.equal(setTimeout.mock.callCount(), 0);
    assert.equal(DOM.manageTagsBtn.disabled, true);
    assert.equal(DOM.allTagsList.inert, true);
    assert.deepEqual(state.allTags, ['work']);
    assert.deepEqual(state.tagsData, { B: ['work'] });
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

test('backup labels disambiguate matching snapshots and expose folder IDs only during recovery', async t => {
    const { DOM } = await mockClient(t);
    const { renderBackups } = await import('../static/js/ui.js');
    const details = [];
    const buttons = [];
    t.mock.method(document, 'createElement', tag => {
        const node = element();
        if (tag === 'small') details.push(node);
        if (tag === 'button') buttons.push(node);
        return node;
    });
    const copies = ['1', '2'].map(prefix => ({
        ...backup, id: `20260824T123000000000Z-manual-${prefix.repeat(8)}deadbeef`, folderId: `folder-${prefix.repeat(36)}`
    }));
    renderBackups({ backups: copies, folderKnown: false });
    for (const [index, copy] of copies.entries()) {
        const label = `#${copy.id.slice(-12)}`;
        assert.ok(buttons[index].ariaLabel.includes(label));
        assert.ok(details[index].textContent.includes(label));
        assert.ok(details[index].textContent.includes(copy.folderId));
        buttons[index].click();
        assert.ok(DOM.restoreDetails.textContent.includes(details[index].textContent));
        DOM.restoreDialog.close();
    }

    renderBackups({ backups: [copies[0]], folderKnown: true });
    assert.match(buttons.at(-1).ariaLabel, /#deadbeef/);
    assert.ok(!details.at(-1).textContent.includes(copies[0].folderId));
    buttons.at(-1).click();
    assert.ok(!DOM.restoreDetails.textContent.includes(copies[0].folderId));
    DOM.restoreDialog.close();
});
