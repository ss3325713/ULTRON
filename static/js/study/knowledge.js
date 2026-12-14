/* Phase 7.6: Shared Knowledge Library Controller */

import { apiRequest, showToast } from './api.js';
import { confirmDestructive, escapeHtml, renderEmptyState } from './ui_shared.js';

export function initKnowledgeController() {
    let documents = [];

    const uploadForm = document.getElementById('lib-upload-form');
    const fileInput = document.getElementById('lib-file-input');
    const titleInput = document.getElementById('lib-title-input');
    const folderInput = document.getElementById('lib-folder-input');
    const tagsInput = document.getElementById('lib-tags-input');
    const uploadBtn = document.getElementById('lib-upload-btn');

    const noteForm = document.getElementById('lib-note-form');
    const noteTitle = document.getElementById('lib-note-title');
    const noteFolder = document.getElementById('lib-note-folder');
    const noteTags = document.getElementById('lib-note-tags');
    const noteContent = document.getElementById('lib-note-content');
    const noteSubmitBtn = document.getElementById('lib-note-submit');

    const searchForm = document.getElementById('lib-search-form');
    const searchInput = document.getElementById('lib-search-input');
    const searchResultsEl = document.getElementById('lib-search-results');

    const folderFilterEl = document.getElementById('lib-filter-folder');
    const docsListEl = document.getElementById('lib-docs-list');

    const previewCard = document.getElementById('lib-preview-card');
    const previewTitle = document.getElementById('lib-preview-title');
    const previewMeta = document.getElementById('lib-preview-meta');
    const previewChunks = document.getElementById('lib-preview-chunks');
    const previewClose = document.getElementById('lib-preview-close');

    function renderDocuments() {
        if (!docsListEl) return;
        const folderFilter = (folderFilterEl?.value || '').trim().toLowerCase();
        const visible = folderFilter
            ? documents.filter((d) => (d.folder || '').toLowerCase().includes(folderFilter))
            : documents;

        if (!visible.length) {
            docsListEl.innerHTML = renderEmptyState(
                'fa-solid fa-folder-open',
                'Knowledge Library is empty',
                'Upload a PDF/Markdown/Text document or save a note to share context with Main ULTRON and Study Mentor.'
            );
            return;
        }

        docsListEl.innerHTML = visible.map((d) => {
            const tagsHtml = (d.tags || []).map((t) => `<span class="badge-soft">${escapeHtml(t)}</span>`).join('');
            const statusCls = d.processing_status === 'ready' ? 'badge-sage' : (d.processing_status === 'failed' ? 'badge-crimson' : 'badge-amber');
            return `
                <div class="mgmt-item-card" data-doc-id="${escapeHtml(d.id)}">
                    <div class="mgmt-item-main">
                        <div class="mgmt-item-title-row">
                            <strong>${escapeHtml(d.title)}</strong>
                            <span class="badge-soft">${escapeHtml(d.folder || 'General')}</span>
                            <span class="badge-soft ${statusCls}">${escapeHtml(d.processing_status)}</span>
                            <span class="badge-soft">${d.page_count || 1}p</span>
                            ${tagsHtml}
                        </div>
                        <div class="mgmt-item-meta">${escapeHtml(d.original_filename || '')} • ${Math.max(1, Math.round((d.byte_size || 0) / 1024))} KB</div>
                    </div>
                    <div class="mgmt-item-actions">
                        <button type="button" class="pill-btn btn-mini" data-action="preview-doc" data-id="${escapeHtml(d.id)}">Preview</button>
                        <button type="button" class="pill-btn btn-mini" data-action="rename-doc" data-id="${escapeHtml(d.id)}" title="Rename / Move Folder">
                            <i class="fa-solid fa-pen" aria-hidden="true"></i>
                        </button>
                        <a class="pill-btn btn-mini" href="/api/knowledge/documents/${encodeURIComponent(d.id)}/download" title="Download Original">
                            <i class="fa-solid fa-download" aria-hidden="true"></i>
                        </a>
                        <button type="button" class="pill-btn btn-mini btn-danger-soft" data-action="del-doc" data-id="${escapeHtml(d.id)}" title="Delete Document">
                            <i class="fa-solid fa-trash" aria-hidden="true"></i>
                        </button>
                    </div>
                </div>
            `;
        }).join('');
    }

    async function refresh() {
        try {
            const res = await apiRequest('/api/knowledge/documents');
            documents = res.documents || [];
            renderDocuments();
        } catch (err) {
            showToast(err.message);
        }
    }

    uploadForm?.addEventListener('submit', async (ev) => {
        ev.preventDefault();
        const file = fileInput?.files?.[0];
        if (!file) {
            showToast('Choose a PDF, TXT, or Markdown file first.');
            return;
        }
        if (uploadBtn) {
            uploadBtn.disabled = true;
            uploadBtn.textContent = 'Uploading...';
        }
        try {
            const buf = await file.arrayBuffer();
            const res = await fetch('/api/knowledge/documents/upload', {
                method: 'POST',
                credentials: 'same-origin',
                headers: {
                    'Content-Type': file.type || 'application/octet-stream',
                    'X-Document-Filename': encodeURIComponent(file.name),
                    'X-Document-Title': encodeURIComponent((titleInput?.value || '').trim()),
                    'X-Document-Folder': encodeURIComponent((folderInput?.value || 'General').trim()),
                    'X-Document-Tags': encodeURIComponent((tagsInput?.value || '').trim()),
                },
                body: buf,
            });
            const body = await res.json().catch(() => ({}));
            if (!res.ok) throw new Error(body.detail || `Upload failed (${res.status})`);
            uploadForm.reset();
            if (folderInput) folderInput.value = 'General';
            showToast('Document extracted & indexed.');
            await refresh();
        } catch (err) {
            showToast(err.message);
        } finally {
            if (uploadBtn) {
                uploadBtn.disabled = false;
                uploadBtn.textContent = 'Upload & Extract';
            }
        }
    });

    noteForm?.addEventListener('submit', async (ev) => {
        ev.preventDefault();
        if (noteSubmitBtn) noteSubmitBtn.disabled = true;
        try {
            const tags = (noteTags?.value || '').split(',').map((t) => t.trim()).filter(Boolean);
            await apiRequest('/api/knowledge/documents/note', {
                method: 'POST',
                json: {
                    title: noteTitle.value.trim(),
                    folder: (noteFolder?.value || 'Notes').trim(),
                    tags,
                    content: noteContent.value.trim(),
                },
            });
            noteForm.reset();
            if (noteFolder) noteFolder.value = 'Notes';
            showToast('Note saved to Knowledge Library.');
            await refresh();
        } catch (err) {
            showToast(err.message);
        } finally {
            if (noteSubmitBtn) noteSubmitBtn.disabled = false;
        }
    });

    searchForm?.addEventListener('submit', async (ev) => {
        ev.preventDefault();
        const q = (searchInput?.value || '').trim();
        if (!q) {
            if (searchResultsEl) searchResultsEl.innerHTML = '';
            return;
        }
        try {
            const res = await apiRequest(`/api/knowledge/search?q=${encodeURIComponent(q)}&limit=6`);
            const hits = res.results || [];
            if (!hits.length) {
                searchResultsEl.innerHTML = '<div class="mgmt-empty">No matching passages found.</div>';
                return;
            }
            searchResultsEl.innerHTML = hits.map((h) => `
                <div class="mgmt-item-card">
                    <div class="mgmt-item-main">
                        <div class="mgmt-item-title-row">
                            <strong>${escapeHtml(h.citation)}</strong>
                            <span class="badge-soft">${escapeHtml(h.folder)}</span>
                        </div>
                        <div class="mgmt-item-meta">${escapeHtml(h.snippet)}</div>
                    </div>
                </div>
            `).join('');
        } catch (err) {
            showToast(err.message);
        }
    });

    folderFilterEl?.addEventListener('input', renderDocuments);

    docsListEl?.addEventListener('click', async (ev) => {
        const btn = ev.target.closest('button[data-action]');
        if (!btn) return;
        const id = btn.dataset.id;
        const doc = documents.find((d) => String(d.id) === String(id));
        if (btn.dataset.action === 'preview-doc') {
            try {
                const res = await apiRequest(`/api/knowledge/documents/${encodeURIComponent(id)}`);
                const d = res.document;
                if (previewTitle) previewTitle.textContent = d.title;
                if (previewMeta) previewMeta.textContent = `${d.folder} • ${d.page_count} page(s) • ${(d.chunks || []).length} chunk(s)`;
                if (previewChunks) {
                    previewChunks.innerHTML = (d.chunks || []).length
                        ? d.chunks.map((c) => `
                            <div class="mgmt-item-card">
                                <div class="mgmt-item-main">
                                    <div class="mgmt-item-title-row">
                                        <span class="badge-soft badge-amber">Page ${c.page_number}</span>
                                        ${c.heading ? `<strong>${escapeHtml(c.heading)}</strong>` : ''}
                                    </div>
                                    <div class="mgmt-item-meta" style="white-space:pre-wrap;">${escapeHtml(c.content)}</div>
                                </div>
                            </div>
                        `).join('')
                        : '<div class="mgmt-empty">No extracted text chunks available.</div>';
                }
                previewCard?.classList.remove('hidden');
            } catch (err) {
                showToast(err.message);
            }
        } else if (btn.dataset.action === 'rename-doc' && doc) {
            const nextTitle = window.prompt('Document title', doc.title || '');
            if (nextTitle === null) return;
            const nextFolder = window.prompt('Folder name', doc.folder || 'General');
            if (nextFolder === null) return;
            try {
                await apiRequest(`/api/knowledge/documents/${encodeURIComponent(id)}`, {
                    method: 'PATCH',
                    json: { title: nextTitle.trim() || doc.title, folder: nextFolder.trim() || doc.folder },
                });
                await refresh();
            } catch (err) {
                showToast(err.message);
            }
        } else if (btn.dataset.action === 'del-doc') {
            const ok = await confirmDestructive({
                title: 'Delete Document',
                message: `Delete "${doc ? doc.title : 'this document'}" and all extracted chunks?`,
            });
            if (!ok) return;
            try {
                await apiRequest(`/api/knowledge/documents/${encodeURIComponent(id)}`, { method: 'DELETE' });
                previewCard?.classList.add('hidden');
                await refresh();
            } catch (err) {
                showToast(err.message);
            }
        }
    });

    previewClose?.addEventListener('click', () => previewCard?.classList.add('hidden'));

    refresh();
    return { refresh };
}
