/**
 * @file Main client-side entry point for the "AI Studio Chat Visualizer" application.
 * @description Coordinates data loading, UI interactions, and graph rendering via native ES modules.
 * @author ivanbaluta
 * @version 2.1.0
 */

import { state, DEBOUNCE_DELAY } from './js/state.js';
import { DOM } from './js/dom.js';
import * as api from './js/api.js';
import * as graph from './js/graph.js';
import * as filters from './js/filters.js';
import * as ui from './js/ui.js';

let busy = false;

// A late response must not replace a newer snapshot in the same tab.
function setBusy(value) {
    busy = value;
    DOM.refreshDataBtn.disabled = busy;
    const disabled = busy || !state.dataReady;
    DOM.manageTagsBtn.disabled = disabled;
    DOM.newGlobalTagInput.readOnly = disabled;
    DOM.addTagSelect.disabled = disabled;
    DOM.favoriteStar.inert = disabled;
    DOM.descTagsList.inert = disabled;
    DOM.allTagsList.inert = disabled;
}

/**
 * Main graph update pipeline: gathers filters, filters chats, preserves branches, and renders.
 * @param {boolean} [shouldRefocus=false]
 */
export function updateGraph(shouldRefocus = false) {
    if (!state.network) return;
    const activeFilters = filters.getActiveFilters();
    const filteredChats = filters.applyFilters(activeFilters);
    const finalData = filters.preserveBranchIntegrity(filteredChats);

    graph.renderGraph(finalData);
    graph.updateChatCounter(finalData.length, state.fullChatData.length);
    graph.handleFocus(shouldRefocus, finalData);
}

/**
 * Filter change handler debouncing rapid inputs.
 */
export function onFilterChange() {
    filters.saveFiltersToLocalStorage();
    clearTimeout(state.debounceTimer);
    state.debounceTimer = setTimeout(() => updateGraph(true), DEBOUNCE_DELAY);
}

/**
 * Loads all data and renders the initial visualization.
 */
export async function loadAndRender() {
    state.isFirstDraw = true;
    DOM.loadingLabel.style.display = 'block';
    DOM.networkContainer.style.display = 'none';

    try {
        await api.loadInitialData();
    } catch (error) {
        DOM.loadingLabel.innerText = 'Could not load data. Reload the page to retry.';
        throw error;
    }
    ui.populateTagFilter(onFilterChange);
    ui.populateTagAddSelect();
    filters.loadFiltersFromLocalStorage(() => ui.populateTagFilter(onFilterChange));

    if (state.fullChatData.length === 0) {
        DOM.loadingLabel.innerText = "No chat data found. Click '🔄 Refresh Data from Drive' to sync your chats.";
        DOM.loadingLabel.style.display = 'block';
        DOM.chatCounter.innerText = "Showing: 0 of 0";
        return;
    }

    if (!state.network) {
        graph.createNetworkGraph(handleGraphClick);
    }
    onFilterChange();

    DOM.loadingLabel.style.display = 'none';
    DOM.networkContainer.style.display = 'block';
}

/**
 * Handles the Google Drive data refresh flow and polls background task status.
 */
async function handleRefreshClick() {
    if (busy) return;
    setBusy(true);
    DOM.refreshSpinner.classList.remove('hidden');
    ui.showNotification('Initiating sync with Google Drive...', 'success', 0);

    try {
        await api.triggerRefresh();

        await new Promise((resolve, reject) => {
            const pollInterval = setInterval(async () => {
                try {
                    const statusData = await api.queryRefreshStatus();

                    if (statusData.status === 'running') {
                        if (statusData.message) {
                            ui.showNotification(statusData.message, 'success', 0);
                        }
                    } else if (statusData.status === 'success') {
                        clearInterval(pollInterval);
                        ui.showNotification('Data updated! Reloading graph...', 'success', 4000);
                        resolve(statusData);
                    } else if (statusData.status === 'error') {
                        clearInterval(pollInterval);
                        ui.showNotification(statusData.message || 'Sync failed on server.', 'error', 6000);
                        reject(new Error(statusData.message || 'Sync failed on server.'));
                    }
                } catch (pollErr) {
                    clearInterval(pollInterval);
                    ui.showNotification(pollErr.message, 'error', 6000);
                    reject(pollErr);
                }
            }, 1000);
        });

        await loadAndRender();

    } catch (error) {
        console.error('Refresh failed:', error);
        ui.showNotification(error.message, 'error', 6000);
    } finally {
        setBusy(false);
        DOM.refreshSpinner.classList.add('hidden');
    }
}

async function saveChange(request, onSaved) {
    if (busy || !state.dataReady) return;
    setBusy(true);
    try {
        await request();
        onSaved();
        updateGraph();
    } catch (error) {
        ui.showNotification(error.message, 'error');
    } finally {
        setBusy(false);
    }
}

function handleFavoriteToggle() {
    const chatId = state.currentOpenChatId;
    if (!chatId) return;
    const favorite = !state.favoriteIds.has(chatId);
    return saveChange(() => api.setFavorite(chatId, favorite), () => {
        if (state.currentOpenChatId) ui.updateFavoriteStar(state.currentOpenChatId);
    });
}

function updateTagControls() {
    for (const tag of state.selectedTags) {
        if (!state.allTags.includes(tag)) state.selectedTags.delete(tag);
    }
    filters.saveFiltersToLocalStorage();
    ui.populateTagFilter(onFilterChange);
    ui.populateTagAddSelect();
    ui.renderAllTagsList(removeGlobalTag);
    if (state.currentOpenChatId) {
        ui.renderTagsForChat(state.currentOpenChatId, removeChatTag);
    }
}

function removeChatTag(chatId, tag) {
    return saveChange(() => api.setChatTag(chatId, tag, false), updateTagControls);
}

function handleAddTagToChat() {
    const chatId = state.currentOpenChatId;
    const tag = DOM.addTagSelect.value;
    DOM.addTagSelect.value = '';
    if (!chatId || !tag || state.tagsData[chatId]?.includes(tag)) return;
    return saveChange(() => api.setChatTag(chatId, tag, true), updateTagControls);
}

function removeGlobalTag(tag) {
    return saveChange(() => api.setGlobalTag(tag, false), updateTagControls);
}

function handleNewGlobalTag(event) {
    if (event.key !== 'Enter') return;
    const tag = event.target.value.trim().toLowerCase();
    if (!tag || state.allTags.includes(tag)) return;
    return saveChange(() => api.setGlobalTag(tag, true), () => {
        event.target.value = '';
        updateTagControls();
    });
}

/**
 * Vis.js click handler: displays details panel on node click or hides on background click.
 * @param {object} params
 */
function handleGraphClick(params) {
    if (params.nodes?.length > 0) {
        const nodeId = params.nodes[0];
        state.currentOpenChatId = nodeId;
        const chatData = state.fullChatData.find(c => c.fileId === nodeId);
        if (!chatData) return;

        ui.updateDescriptionPanel(chatData, removeChatTag);
        DOM.descriptionPanel.classList.remove('hidden');
    } else {
        DOM.descriptionPanel.classList.add('hidden');
        state.currentOpenChatId = null;
    }
}

/**
 * Attaches event listeners across all interactive UI controls.
 */
function setupEventListeners() {
    Object.values(DOM)
        .filter(el => el?.id?.startsWith('filter-') && el !== DOM.filterTagsList)
        .forEach(el => {
            el.addEventListener('input', onFilterChange);
            el.addEventListener('change', onFilterChange);
        });

    if (DOM.tagModeOrBtn) {
        DOM.tagModeOrBtn.addEventListener('click', () => filters.setTagMatchMode('OR', onFilterChange));
    }
    if (DOM.tagModeAndBtn) {
        DOM.tagModeAndBtn.addEventListener('click', () => filters.setTagMatchMode('AND', onFilterChange));
    }

    if (DOM.clearFiltersBtn) {
        DOM.clearFiltersBtn.addEventListener('click', () => {
            filters.clearFilters(() => {
                ui.populateTagFilter(onFilterChange);
                updateGraph(true);
            });
        });
    }

    DOM.manageTagsBtn.addEventListener('click', () => ui.openTagManager(removeGlobalTag));
    DOM.closeModalBtn.addEventListener('click', () => DOM.tagManagerModal.classList.add('hidden'));
    DOM.newGlobalTagInput.addEventListener('keyup', handleNewGlobalTag);
    DOM.closeDescPanelBtn.addEventListener('click', () => DOM.descriptionPanel.classList.add('hidden'));
    DOM.favoriteStar.addEventListener('click', handleFavoriteToggle);
    DOM.addTagSelect.addEventListener('change', handleAddTagToChat);
    DOM.refreshDataBtn.addEventListener('click', handleRefreshClick);
}

/**
 * Application bootstrapper called upon DOM readiness.
 */
async function initialize() {
    setupEventListeners();
    setBusy(true);
    try {
        await loadAndRender();
    } catch (error) {
        ui.showNotification(error.message, 'error');
        console.error("Initialization Error:", error);
    } finally {
        setBusy(false);
    }
}

document.addEventListener('DOMContentLoaded', initialize);