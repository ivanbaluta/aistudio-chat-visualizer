/**
 * @file Vis.js graph lifecycle, rendering, and camera focus logic.
 */

import { state } from './state.js';
import { DOM } from './dom.js';

/**
 * Initializes Vis.js DataSets for nodes and edges.
 */
export function initGraphDatasets() {
    const visLib = typeof window !== 'undefined' ? window.vis : null;
    if (!visLib) return;
    if (!state.nodesDataSet) {
        state.nodesDataSet = new visLib.DataSet([]);
    }
    if (!state.edgesDataSet) {
        state.edgesDataSet = new visLib.DataSet([]);
    }
}

/**
 * Creates and mounts an instance of the Vis.js network graph.
 * @param {Function} onGraphClick - Click event handler callback.
 */
export function createNetworkGraph(onGraphClick) {
    initGraphDatasets();
    const visLib = window.vis;
    const data = { nodes: state.nodesDataSet, edges: state.edgesDataSet };
    const options = {
        layout: {
            hierarchical: {
                enabled: true,
                sortMethod: "directed",
                shakeTowards: "roots",
                direction: 'LR',
                levelSeparation: 400,
                nodeSpacing: 150
            },
        },
        physics: {
            enabled: false
        },
        nodes: {
            shape: 'box',
            margin: 10,
        },
        interaction: {
            hover: true
        }
    };
    state.network = new visLib.Network(DOM.networkContainer, data, options);
    state.network.on("click", onGraphClick);
}

/**
 * Updates graph nodes and edges to match the filtered dataset.
 * @param {Array<object>} dataToRender
 * @returns {string|undefined} The first visible root, or a fallback for a cycle.
 */
export function renderGraph(dataToRender) {
    const { nodesDataSet: nodes, edgesDataSet: edges } = state;
    const nodeIds = dataToRender.map(c => c.fileId);
    const activeNodeIds = new Set(nodeIds);
    const activeEdges = [];
    let rootId;

    for (const { fileId: id, parent } of dataToRender) {
        const parentId = parent?.id.replace('prompts/', '');
        if (activeNodeIds.has(parentId)) {
            activeEdges.push({ id: `${parentId}->${id}`, from: parentId, to: id, arrows: 'to' });
        } else {
            rootId ??= id;
        }
    }

    // DataSet appends new nodes. Keep the longest prefix already in the right order.
    const removedIds = [];
    let retained = 0;
    for (const id of nodes.getIds()) {
        if (id === nodeIds[retained]) retained++;
        else removedIds.push(id);
    }

    // Hierarchical layout also depends on the order edges were attached to each node.
    const structureChanged = removedIds.length > 0 || retained !== nodeIds.length ||
        edges.length !== activeEdges.length || edges.getIds().some((id, i) => id !== activeEdges[i].id);
    if (structureChanged && edges.length) edges.clear();
    nodes.remove(removedIds);
    // An open vis-network tooltip keeps its own copy of the previous description.
    if (state.isFirstDraw || removedIds.length) {
        DOM.networkContainer.querySelector('.vis-tooltip')?.replaceChildren();
    }

    const changedNodes = [];
    for (const chat of dataToRender) {
        const id = chat.fileId;
        const label = chat.fileName.replace('.txt', '');
        const color = state.favoriteIds.has(id) ? '#FFD700' : '#97C2FC';
        // DataSet.update merges fields, so explicitly clear a removed tooltip.
        const title = chat.description || undefined;
        const current = nodes.get(id);
        if (!current || current.label !== label || current.color !== color || current.title !== title) {
            changedNodes.push({ id, label, color, title });
        }
    }
    nodes.update(changedNodes);
    if (structureChanged) edges.add(activeEdges);
    return rootId ?? dataToRender[0]?.fileId;
}

/**
 * Updates the visible chat counter text.
 * @param {number} visibleCount
 * @param {number} totalCount
 */
export function updateChatCounter(visibleCount, totalCount) {
    DOM.chatCounter.innerText = `Showing: ${visibleCount} of ${totalCount}`;
}

/**
 * Manages initial camera positioning and refocusing on filtered subsets.
 * @param {boolean} shouldRefocus
 * @param {string|undefined} focusNodeId
 */
export function handleFocus(shouldRefocus, focusNodeId) {
    if (!focusNodeId) return;
    if (state.isFirstDraw) {
        setTimeout(() => {
            if (state.nodesDataSet.get(focusNodeId)) {
                state.network.focus(focusNodeId, { scale: 1.0, animation: false });
            }
        }, 0);
        state.isFirstDraw = false;
    } else if (shouldRefocus) {
        state.network.focus(focusNodeId, {
            scale: 1.0,
            animation: { duration: 800, easingFunction: 'easeInOutQuad' }
        });
    }
}
