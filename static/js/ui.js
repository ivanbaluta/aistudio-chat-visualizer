/**
 * @file UI component rendering, modal dialogs, and notifications.
 */

import { state } from './state.js';
import { DOM } from './dom.js';

let notificationTimeout = null;

/**
 * Displays a floating notification banner to the user.
 * @param {string} message
 * @param {'success' | 'error'} type
 * @param {number} [duration=5000]
 */
export function showNotification(message, type, duration = 5000) {
    if (notificationTimeout) {
        clearTimeout(notificationTimeout);
        notificationTimeout = null;
    }

    DOM.notificationBar.textContent = message;
    DOM.notificationBar.className = type;

    if (duration > 0) {
        notificationTimeout = setTimeout(() => {
            DOM.notificationBar.className = 'hidden';
            notificationTimeout = null;
        }, duration);
    }
}

export function showBackupStatus(message, failed = false) {
    if (!DOM.backupsDialog.open) {
        if (message) showNotification(message, failed ? 'error' : 'success');
        return;
    }
    DOM.backupStatus.textContent = message;
    DOM.backupStatus.classList.toggle('error', failed);
}

const backupReasons = {
    manual: 'Manual',
    sync: 'Before sync',
    favorites: 'Before favorites changed',
    tags: 'Before tags changed',
    restore: 'Before restore'
};

export function renderBackups({ backups, invalidCount, folderKnown }, onRestore) {
    DOM.backupList.replaceChildren();
    const warnings = [];
    if (!state.dataReady || !folderKnown) warnings.push('Creating a backup requires a readable chat map, favorites and tags.');
    if (invalidCount) warnings.push(`Unreadable backups skipped: ${invalidCount}.`);
    DOM.backupWarning.hidden = !warnings.length;
    DOM.backupWarning.textContent = warnings.join(' ');
    // Multiple snapshots can share the same local timestamp, reason and counts.
    const ids = backups.map(backup => backup.id);
    const distinctIds = new Set(ids).size;
    let labelLength = 8;
    while (new Set(ids.map(id => id.slice(-labelLength))).size < distinctIds) labelLength += 4;

    for (const backup of backups) {
        const date = new Date(backup.createdAt).toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'medium' });
        const reason = backupReasons[backup.reason];
        const label = `#${backup.id.slice(-labelLength)}`;
        const counts = `Chats: ${backup.chats} · Favorites: ${backup.favorites} · Tags: ${backup.tags}`;
        const folder = !folderKnown && backup.folderId ? `\nDrive folder ID: ${backup.folderId}` : '';
        const summary = `${label} · ${counts}${folder}`;
        const row = document.createElement('li');
        const info = document.createElement('div');
        const heading = document.createElement('time');
        heading.dateTime = backup.createdAt;
        heading.textContent = date;
        const details = document.createElement('small');
        details.textContent = summary;
        info.append(heading, ` · ${reason}`, details);
        const restore = document.createElement('button');
        restore.type = 'button';
        restore.textContent = 'Restore';
        restore.ariaLabel = `Restore backup ${label} from ${date} (${reason})`;
        restore.addEventListener('click', () => {
            DOM.restoreDetails.textContent = `${date} · ${reason}\n${summary}`;
            DOM.restoreWarning.textContent = folderKnown ? '' :
                'The current Drive folder could not be verified. Only restore a backup you recognize.';
            DOM.confirmRestoreBtn.onclick = () => onRestore(backup.id);
            DOM.restoreDialog.showModal();
        });
        row.append(info, restore);
        DOM.backupList.appendChild(row);
    }
}

/**
 * Renders tag filter chips in the sidebar filter section.
 * @param {Function} [onFilterChange]
 */
export function populateTagFilter(onFilterChange) {
    if (!DOM.filterTagsList) return;
    DOM.filterTagsList.innerHTML = '';

    if (state.allTags.length === 0) {
        const emptyMsg = document.createElement('span');
        emptyMsg.className = 'filter-tags-empty';
        emptyMsg.innerText = 'No tags available';
        DOM.filterTagsList.appendChild(emptyMsg);
        return;
    }

    state.allTags.forEach(tag => {
        const chip = document.createElement('button');
        chip.type = 'button';
        chip.className = 'filter-tag-chip';
        chip.textContent = tag;
        chip.dataset.tag = tag;
        if (state.selectedTags.has(tag)) {
            chip.classList.add('active');
        }

        chip.addEventListener('click', () => {
            if (state.selectedTags.has(tag)) {
                state.selectedTags.delete(tag);
                chip.classList.remove('active');
            } else {
                state.selectedTags.add(tag);
                chip.classList.add('active');
            }
            if (onFilterChange) onFilterChange();
        });

        DOM.filterTagsList.appendChild(chip);
    });
}

/**
 * Populates the dropdown select for adding tags in the details panel.
 */
export function populateTagAddSelect() {
    DOM.addTagSelect.innerHTML = '<option value="">-- Select a tag to add --</option>';
    state.allTags.forEach(tag => {
        const option = document.createElement('option');
        option.value = tag;
        option.innerText = tag;
        DOM.addTagSelect.appendChild(option);
    });
}

/**
 * Updates star icon filled/empty appearance for a chat ID.
 * @param {string} nodeId
 */
export function updateFavoriteStar(nodeId) {
    const isFav = state.favoriteIds.has(nodeId);
    DOM.favoriteStar.classList.toggle('is-favorite', isFav);
    DOM.favoriteStar.innerText = isFav ? '★' : '☆';
}

const pad = n => String(n).padStart(2, '0');

function formatLocalDate(value) {
    const date = new Date(value);
    if (!value || Number.isNaN(date.getTime())) return 'Unknown';
    return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`;
}

/**
 * Generates and sets a scoped Google Drive search URL for the chat file.
 * @param {object} chatData
 */
export function updateSourceFileLink(chatData) {
    const sanitizedName = chatData.fileName.replace(/"/g, '');
    const queryParts = [`title:"${sanitizedName}"`];

    if (chatData.createdDate) {
        const created = new Date(chatData.createdDate);
        if (!isNaN(created.getTime())) {
            const formatDate = (d) => `${d.getUTCFullYear()}-${pad(d.getUTCMonth() + 1)}-${pad(d.getUTCDate())}`;
            const afterBound = new Date(created.getTime() - 24 * 60 * 60 * 1000);
            const beforeBound = new Date(created.getTime() + 2 * 24 * 60 * 60 * 1000);
            queryParts.push(`createdafter:${formatDate(afterBound)}`);
            queryParts.push(`createdbefore:${formatDate(beforeBound)}`);
        }
    }

    let exclusions = '-type:image -type:document -type:spreadsheet -type:pdf -type:presentation -type:drawing -type:form -type:folder';
    const branchDepth = (chatData.fileName.match(/Branch of /g) ?? []).length;
    if (branchDepth === 0) {
        exclusions += ' -"Branch of"';
    } else {
        const nextLevelPrefix = "Branch of ".repeat(branchDepth + 1);
        exclusions += ` -"${nextLevelPrefix}"`;
    }
    queryParts.push(exclusions);

    DOM.sourceFileLink.href = `https://drive.google.com/drive/search?q=${encodeURIComponent(queryParts.join(' '))}`;
}

/**
 * Renders tag chips for a single chat in the details panel.
 * @param {string} chatId
 * @param {Function} onRemoveTag
 */
export function renderTagsForChat(chatId, onRemoveTag) {
    DOM.descTagsList.innerHTML = '';
    const tags = state.tagsData[chatId] || [];
    tags.forEach(tag => {
        const tagEl = document.createElement('span');
        tagEl.className = 'tag-item';
        tagEl.innerText = tag;
        const removeBtn = document.createElement('span');
        removeBtn.className = 'remove-tag';
        removeBtn.innerText = '×';
        removeBtn.onclick = () => onRemoveTag(chatId, tag);
        tagEl.appendChild(removeBtn);
        DOM.descTagsList.appendChild(tagEl);
    });
}

/**
 * Fills details panel with metadata of the selected chat.
 * @param {object} chatData
 * @param {Function} onRemoveTag
 */
export function updateDescriptionPanel(chatData, onRemoveTag) {
    DOM.descTitle.replaceChildren();
    const titleLink = document.createElement('a');
    titleLink.href = `https://aistudio.google.com/prompts/${encodeURIComponent(chatData.fileId)}`;
    titleLink.target = '_blank';
    titleLink.rel = 'noopener noreferrer';
    titleLink.textContent = chatData.fileName;
    DOM.descTitle.appendChild(titleLink);

    DOM.descContent.innerText = chatData.description || 'No description provided.';
    DOM.createdDateEl.innerText = `Created: ${formatLocalDate(chatData.createdDate)}`;
    DOM.modifiedDateEl.innerText = `Modified: ${formatLocalDate(chatData.modifiedDate)}`;
    updateFavoriteStar(chatData.fileId);
    updateSourceFileLink(chatData);
    renderTagsForChat(chatData.fileId, onRemoveTag);
}

/**
 * Opens global tag management modal dialog.
 * @param {Function} onDeleteTag
 */
export function openTagManager(onDeleteTag) {
    renderAllTagsList(onDeleteTag);
    DOM.tagManagerModal.classList.remove('hidden');
}

/**
 * Renders the global list of tags in the tag manager modal.
 * @param {Function} onDeleteTag
 */
export function renderAllTagsList(onDeleteTag) {
    DOM.allTagsList.innerHTML = '';
    state.allTags.forEach(tag => {
        const tagEl = document.createElement('div');
        tagEl.className = 'tag-item';
        tagEl.innerText = tag;
        const removeBtn = document.createElement('span');
        removeBtn.className = 'remove-tag';
        removeBtn.innerText = '×';
        removeBtn.onclick = () => onDeleteTag(tag);
        tagEl.appendChild(removeBtn);
        DOM.allTagsList.appendChild(tagEl);
    });
}
