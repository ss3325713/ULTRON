/* Phase 7.6: Shared Knowledge Library Controller (Subjects/Topics + PDF Slide Viewer) */

import { apiRequest, showToast } from './api.js';
import { confirmDestructive, escapeHtml, renderEmptyState } from './ui_shared.js';

export function initKnowledgeController({ getSubjects, getTopics } = {}) {
    let documents = [];
    let previewDoc = null;
    let currentSlide = 1;
    let previewMode = 'slide'; // 'slide' | 'full' | 'text'

    const uploadForm = document.getElementById('lib-upload-form');
    const fileInput = document.getElementById('lib-file-input');
    const titleInput = document.getElementById('lib-title-input');
    const subjectSelect = document.getElementById('lib-subject-select');
    const topicSelect = document.getElementById('lib-topic-select');
    const tagsInput = document.getElementById('lib-tags-input');
    const uploadBtn = document.getElementById('lib-upload-btn');

    const noteForm = document.getElementById('lib-note-form');
    const noteTitle = document.getElementById('lib-note-title');
    const noteSubjectSelect = document.getElementById('lib-note-subject');
    const noteTopicSelect = document.getElementById('lib-note-topic');
    const noteTags = document.getElementById('lib-note-tags');
    const noteContent = document.getElementById('lib-note-content');
    const noteSubmitBtn = document.getElementById('lib-note-submit');

    const searchForm = document.getElementById('lib-search-form');
    const searchInput = document.getElementById('lib-search-input');
    const searchResultsEl = document.getElementById('lib-search-results');

    const filterSubjectEl = document.getElementById('lib-filter-subject');
    const filterTopicEl = document.getElementById('lib-filter-topic');
    const docsListEl = document.getElementById('lib-docs-list');

    const previewCard = document.getElementById('lib-preview-card');
    const previewTitle = document.getElementById('lib-preview-title');
    const previewMeta = document.getElementById('lib-preview-meta');
    const openTabLink = document.getElementById('lib-open-tab-link');
    const slideControls = document.getElementById('lib-slide-controls');
    const slidePrevBtn = document.getElementById('lib-slide-prev');
    const slideNextBtn = document.getElementById('lib-slide-next');
    const slideIndicator = document.getElementById('lib-slide-indicator');
    const viewSlideBtn = document.getElementById('lib-view-slide-btn');
    const viewFullBtn = document.getElementById('lib-view-full-btn');
    const viewTextBtn = document.getElementById('lib-view-text-btn');
    const pdfFrame = document.getElementById('lib-pdf-frame');
    const previewChunks = document.getElementById('lib-preview-chunks');
    const previewClose = document.getElementById('lib-preview-close');

    function subjectsList() {
        return typeof getSubjects === 'function' ? (getSubjects() || []) : [];
    }

    function topicsList() {
        return typeof getTopics === 'function' ? (getTopics() || []) : [];
    }

    function subjectNameById(sid) {
        if (!sid) return '';
        const found = subjectsList().find((s) => Number(s.id) === Number(sid));
        return found ? found.name : '';
    }

    function populateTopicSelect(subjEl, topEl, emptyLabel) {
        if (!topEl) return;
        const sid = subjEl ? subjEl.value : '';
        const sName = sid ? subjectNameById(sid).toLowerCase() : '';
        const prevVal = topEl.value;
        const filtered = topicsList().filter((t) => {
            if (!sid) return true;
            return (t.subject_id != null && Number(t.subject_id) === Number(sid)) ||
                (!t.subject_id && (t.subject || '').trim().toLowerCase() === sName);
        });
        const opts = [`<option value="">${escapeHtml(emptyLabel)}</option>`].concat(
            filtered.map((t) => `<option value="${escapeHtml(t.topic)}">${escapeHtml(t.topic)}</option>`)
        );
        topEl.innerHTML = opts.join('');
        topEl.value = filtered.some((t) => t.topic === prevVal) ? prevVal : '';
    }

    function refreshSelectors() {
        const subjs = subjectsList();
        const subjOpts = (emptyLabel) => [`<option value="">${escapeHtml(emptyLabel)}</option>`].concat(
            subjs.map((s) => `<option value="${s.id}">${escapeHtml(s.name)}</option>`)
        ).join('');

        [
            [subjectSelect, topicSelect, 'All / General Subject', 'Select Topic (optional)'],
            [noteSubjectSelect, noteTopicSelect, 'All / General Subject', 'Select Topic (optional)'],
            [filterSubjectEl, filterTopicEl, 'All Subjects', 'All Topics'],
        ].forEach(([sEl, tEl, sEmpty, tEmpty]) => {
            if (sEl) {
                const prev = sEl.value;
                sEl.innerHTML = subjOpts(sEmpty);
                sEl.value = subjs.some((s) => String(s.id) === String(prev)) ? prev : '';
            }
            populateTopicSelect(sEl, tEl, tEmpty);
        });
    }

    function renderDocuments() {
        if (!docsListEl) return;
        const filterSubjId = filterSubjectEl?.value || '';
        const filterTopic = (filterTopicEl?.value || '').trim().toLowerCase();
        const filterSubjName = filterSubjId ? subjectNameById(filterSubjId).toLowerCase() : '';

        const visible = documents.filter((d) => {
            if (filterSubjId) {
                const matchId = d.subject_id != null && String(d.subject_id) === String(filterSubjId);
                const matchFolder = (d.folder || '').trim().toLowerCase() === filterSubjName;
                if (!matchId && !matchFolder) return false;
            }
            if (filterTopic && (d.topic_text || '').trim().toLowerCase() !== filterTopic) return false;
            return true;
        });

        if (!visible.length) {
            docsListEl.innerHTML = renderEmptyState(
                'fa-solid fa-folder-open',
                'Knowledge Library is empty',
                'Upload a PDF/Markdown/Text document or save a note linked to your Subjects & Topics.'
            );
            return;
        }

        docsListEl.innerHTML = visible.map((d) => {
            const tagsHtml = (d.tags || []).map((t) => `<span class="badge-soft">${escapeHtml(t)}</span>`).join('');
            const statusCls = d.processing_status === 'ready' ? 'badge-sage' : (d.processing_status === 'failed' ? 'badge-crimson' : 'badge-amber');
            const subjLabel = d.subject_id ? (subjectNameById(d.subject_id) || d.folder || 'General') : (d.folder || 'General');
            return `
                <div class="mgmt-item-card" data-doc-id="${escapeHtml(d.id)}">
                    <div class="mgmt-item-main">
                        <div class="mgmt-item-title-row">
                            <strong>${escapeHtml(d.title)}</strong>
                            <span class="badge-soft">${escapeHtml(subjLabel)}</span>
                            ${d.topic_text ? `<span class="badge-soft badge-amber">${escapeHtml(d.topic_text)}</span>` : ''}
                            <span class="badge-soft ${statusCls}">${escapeHtml(d.processing_status)}</span>
                            <span class="badge-soft">${d.page_count || 1}p</span>
                            ${tagsHtml}
                        </div>
                        <div class="mgmt-item-meta">${escapeHtml(d.original_filename || '')} • ${Math.max(1, Math.round((d.byte_size || 0) / 1024))} KB</div>
                    </div>
                    <div class="mgmt-item-actions">
                        <button type="button" class="pill-btn btn-mini" data-action="preview-doc" data-id="${escapeHtml(d.id)}">Preview</button>
                        <button type="button" class="pill-btn btn-mini" data-action="rename-doc" data-id="${escapeHtml(d.id)}" title="Rename">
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

    function renderPreview() {
        if (!previewCard || !previewDoc) return;
        const d = previewDoc;
        const isPdf = d.file_ext === '.pdf';
        const totalPages = Math.max(1, Number(d.page_count || 1));
        currentSlide = Math.max(1, Math.min(totalPages, currentSlide));

        const subjLabel = d.subject_id ? (subjectNameById(d.subject_id) || d.folder || 'General') : (d.folder || 'General');
        if (previewTitle) previewTitle.textContent = d.title;
        if (previewMeta) {
            previewMeta.textContent = `${subjLabel}${d.topic_text ? ' › ' + d.topic_text : ''} • ${totalPages} page(s)/slide(s) • ${(d.chunks || []).length} chunk(s)`;
        }
        if (openTabLink) {
            openTabLink.href = `/api/knowledge/documents/${encodeURIComponent(d.id)}/view`;
            openTabLink.classList.toggle('hidden', !isPdf);
        }

        if (isPdf) {
            slideControls?.classList.remove('hidden');
            if (slideIndicator) slideIndicator.textContent = `Slide ${currentSlide} / ${totalPages}`;
            if (slidePrevBtn) slidePrevBtn.disabled = currentSlide <= 1 || previewMode !== 'slide';
            if (slideNextBtn) slideNextBtn.disabled = currentSlide >= totalPages || previewMode !== 'slide';

            viewSlideBtn?.classList.toggle('active', previewMode === 'slide');
            viewFullBtn?.classList.toggle('active', previewMode === 'full');
            viewTextBtn?.classList.toggle('active', previewMode === 'text');

            if (previewMode === 'text') {
                pdfFrame?.classList.add('hidden');
                if (pdfFrame) pdfFrame.src = 'about:blank';
                previewChunks?.classList.remove('hidden');
            } else {
                previewChunks?.classList.add('hidden');
                if (pdfFrame) {
                    const base = `/api/knowledge/documents/${encodeURIComponent(d.id)}/view`;
                    pdfFrame.src = previewMode === 'slide'
                        ? `${base}?page=${currentSlide}#toolbar=0&navpanes=0&view=Fit`
                        : base;
                    pdfFrame.classList.remove('hidden');
                }
            }
        } else {
            slideControls?.classList.add('hidden');
            pdfFrame?.classList.add('hidden');
            if (pdfFrame) pdfFrame.src = 'about:blank';
            previewChunks?.classList.remove('hidden');
        }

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
        previewCard.classList.remove('hidden');
    }

    async function refresh() {
        try {
            refreshSelectors();
            const res = await apiRequest('/api/knowledge/documents');
            documents = res.documents || [];
            renderDocuments();
        } catch (err) {
            showToast(err.message);
        }
    }

    subjectSelect?.addEventListener('change', () => populateTopicSelect(subjectSelect, topicSelect, 'Select Topic (optional)'));
    noteSubjectSelect?.addEventListener('change', () => populateTopicSelect(noteSubjectSelect, noteTopicSelect, 'Select Topic (optional)'));
    filterSubjectEl?.addEventListener('change', () => {
        populateTopicSelect(filterSubjectEl, filterTopicEl, 'All Topics');
        renderDocuments();
    });
    filterTopicEl?.addEventListener('change', renderDocuments);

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
            const sid = subjectSelect?.value || '';
            const subjName = sid ? subjectNameById(sid) : 'General';
            const topicTxt = topicSelect?.value || '';
            const headers = {
                'Content-Type': file.type || 'application/octet-stream',
                'X-Document-Filename': encodeURIComponent(file.name),
                'X-Document-Title': encodeURIComponent((titleInput?.value || '').trim()),
                'X-Document-Folder': encodeURIComponent(subjName || 'General'),
                'X-Document-Tags': encodeURIComponent((tagsInput?.value || '').trim()),
                'X-Topic-Text': encodeURIComponent(topicTxt),
            };
            if (sid) headers['X-Subject-Id'] = sid;
            const res = await fetch('/api/knowledge/documents/upload', {
                method: 'POST',
                credentials: 'same-origin',
                headers,
                body: buf,
            });
            const body = await res.json().catch(() => ({}));
            if (!res.ok) throw new Error(body.detail || `Upload failed (${res.status})`);
            uploadForm.reset();
            refreshSelectors();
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
            const sid = noteSubjectSelect?.value ? parseInt(noteSubjectSelect.value, 10) : null;
            const subjName = sid ? subjectNameById(sid) : 'Notes';
            const topicTxt = noteTopicSelect?.value || '';
            const tags = (noteTags?.value || '').split(',').map((t) => t.trim()).filter(Boolean);
            await apiRequest('/api/knowledge/documents/note', {
                method: 'POST',
                json: {
                    title: noteTitle.value.trim(),
                    folder: subjName || 'Notes',
                    subject_id: sid,
                    topic_text: topicTxt,
                    tags,
                    content: noteContent.value.trim(),
                },
            });
            noteForm.reset();
            refreshSelectors();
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

    docsListEl?.addEventListener('click', async (ev) => {
        const btn = ev.target.closest('button[data-action]');
        if (!btn) return;
        const id = btn.dataset.id;
        const doc = documents.find((d) => String(d.id) === String(id));
        if (btn.dataset.action === 'preview-doc') {
            try {
                const res = await apiRequest(`/api/knowledge/documents/${encodeURIComponent(id)}`);
                previewDoc = res.document;
                currentSlide = 1;
                previewMode = previewDoc?.file_ext === '.pdf' ? 'slide' : 'text';
                renderPreview();
            } catch (err) {
                showToast(err.message);
            }
        } else if (btn.dataset.action === 'rename-doc' && doc) {
            const nextTitle = window.prompt('Document title', doc.title || '');
            if (nextTitle === null) return;
            try {
                await apiRequest(`/api/knowledge/documents/${encodeURIComponent(id)}`, {
                    method: 'PATCH',
                    json: { title: nextTitle.trim() || doc.title },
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
                if (previewDoc && String(previewDoc.id) === String(id)) {
                    previewDoc = null;
                    if (pdfFrame) pdfFrame.src = 'about:blank';
                    previewCard?.classList.add('hidden');
                }
                await refresh();
            } catch (err) {
                showToast(err.message);
            }
        }
    });

    slidePrevBtn?.addEventListener('click', () => {
        if (currentSlide > 1) {
            currentSlide -= 1;
            renderPreview();
        }
    });
    slideNextBtn?.addEventListener('click', () => {
        const total = Math.max(1, Number(previewDoc?.page_count || 1));
        if (currentSlide < total) {
            currentSlide += 1;
            renderPreview();
        }
    });
    viewSlideBtn?.addEventListener('click', () => { previewMode = 'slide'; renderPreview(); });
    viewFullBtn?.addEventListener('click', () => { previewMode = 'full'; renderPreview(); });
    viewTextBtn?.addEventListener('click', () => { previewMode = 'text'; renderPreview(); });

    previewClose?.addEventListener('click', () => {
        previewDoc = null;
        if (pdfFrame) pdfFrame.src = 'about:blank';
        previewCard?.classList.add('hidden');
    });

    document.addEventListener('keydown', (ev) => {
        if (!previewDoc || previewDoc.file_ext !== '.pdf' || previewMode !== 'slide') return;
        if (previewCard?.classList.contains('hidden')) return;
        const tag = (ev.target && ev.target.tagName) ? ev.target.tagName.toLowerCase() : '';
        if (tag === 'input' || tag === 'textarea' || tag === 'select') return;
        const total = Math.max(1, Number(previewDoc.page_count || 1));
        if (ev.key === 'ArrowLeft' && currentSlide > 1) {
            currentSlide -= 1;
            renderPreview();
        } else if (ev.key === 'ArrowRight' && currentSlide < total) {
            currentSlide += 1;
            renderPreview();
        }
    });

    refresh();
    return { refresh, refreshSelectors };
}
