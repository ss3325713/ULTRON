/* Phase 4A: Subjects & Chapters/Topics Management Controller */

import { apiRequest, showToast } from './api.js';
import { confirmDestructive, escapeHtml, priorityInfo, renderEmptyState } from './ui_shared.js';

const TOPIC_STATUS_LABELS = {
    in_progress: 'In Progress',
    revision_needed: 'Needs Revision',
    completed: 'Completed',
};

export function initSubjectsTopicsController({ onCatalogChanged, onFocusSelect } = {}) {
    let subjects = [];
    let topics = [];
    let filterSubjectId = '';
    let editingSubjectId = null;
    let editingTopicOrig = null;

    const subjectsListEl = document.getElementById('subjects-list');
    const topicsListEl = document.getElementById('topics-list');
    const subjForm = document.getElementById('subject-form');
    const subjNameEl = document.getElementById('subj-name-input');
    const subjColorEl = document.getElementById('subj-color-input');
    const subjTargetEl = document.getElementById('subj-weekly-input');
    const subjSubmitBtn = document.getElementById('subj-submit-btn');
    const subjCancelBtn = document.getElementById('subj-cancel-btn');

    const topicForm = document.getElementById('topic-form');
    const topicNameEl = document.getElementById('topic-name-input');
    const topicSubjEl = document.getElementById('topic-subject-select');
    const topicPrioEl = document.getElementById('topic-priority-select');
    const topicTargetEl = document.getElementById('topic-target-input');
    const topicStatusEl = document.getElementById('topic-status-select');
    const topicNotesEl = document.getElementById('topic-notes-input');
    const topicSubmitBtn = document.getElementById('topic-submit-btn');
    const topicCancelBtn = document.getElementById('topic-cancel-btn');
    const topicFilterEl = document.getElementById('topics-subject-filter');

    function subjectNameById(sid) {
        if (!sid) return '';
        const found = subjects.find((s) => Number(s.id) === Number(sid));
        return found ? found.name : '';
    }

    function syncSubjectDropdowns() {
        const opts = ['<option value="">All / General</option>'].concat(
            subjects.map((s) => `<option value="${s.id}">${escapeHtml(s.name)}</option>`)
        ).join('');
        if (topicSubjEl) {
            const prev = topicSubjEl.value;
            topicSubjEl.innerHTML = opts;
            topicSubjEl.value = subjects.some((s) => String(s.id) === String(prev)) ? prev : '';
        }
        if (topicFilterEl) {
            topicFilterEl.innerHTML = opts;
            topicFilterEl.value = subjects.some((s) => String(s.id) === String(filterSubjectId)) ? filterSubjectId : '';
        }
    }

    function resetSubjectForm() {
        editingSubjectId = null;
        if (subjNameEl) subjNameEl.value = '';
        if (subjColorEl) subjColorEl.value = '#d99b43';
        if (subjTargetEl) subjTargetEl.value = '300';
        if (subjSubmitBtn) subjSubmitBtn.textContent = 'Add Subject';
        if (subjCancelBtn) subjCancelBtn.classList.add('hidden');
    }

    function resetTopicForm() {
        editingTopicOrig = null;
        if (topicNameEl) {
            topicNameEl.value = '';
            topicNameEl.readOnly = false;
        }
        if (topicSubjEl) topicSubjEl.value = filterSubjectId || '';
        if (topicPrioEl) topicPrioEl.value = '2';
        if (topicTargetEl) topicTargetEl.value = '120';
        if (topicStatusEl) topicStatusEl.value = 'in_progress';
        if (topicNotesEl) topicNotesEl.value = '';
        if (topicSubmitBtn) topicSubmitBtn.textContent = 'Save Topic';
        if (topicCancelBtn) topicCancelBtn.classList.add('hidden');
    }

    function renderSubjects() {
        if (!subjectsListEl) return;
        if (!subjects.length) {
            subjectsListEl.innerHTML = renderEmptyState(
                'fa-solid fa-book-open',
                'No subjects organized yet',
                'Add a subject (e.g. Physics, Organic Chemistry, Constitutional Law) to track weekly hours and chapters.'
            );
            return;
        }

        subjectsListEl.innerHTML = subjects.map((s) => {
            const isActiveFilter = String(filterSubjectId) === String(s.id);
            const topicCount = topics.filter((t) =>
                (t.subject_id && Number(t.subject_id) === Number(s.id)) ||
                (!t.subject_id && (t.subject || '').toLowerCase() === (s.name || '').toLowerCase())
            ).length;
            const studiedMin = Math.round(Number(s.total_minutes || 0));
            return `
                <div class="mgmt-item-card${isActiveFilter ? ' is-selected' : ''}" data-subj-id="${s.id}">
                    <div class="mgmt-item-main">
                        <div class="mgmt-item-title-row">
                            <span class="color-swatch-dot" style="background:${escapeHtml(s.color_hex || '#d99b43')}"></span>
                            <strong>${escapeHtml(s.name)}</strong>
                            <span class="badge-soft">${topicCount} topics</span>
                            <span class="badge-soft">${studiedMin} / ${Number(s.target_weekly_min || 300)}m</span>
                        </div>
                    </div>
                    <div class="mgmt-item-actions">
                        <button type="button" class="pill-btn btn-mini" data-action="focus-subj" data-id="${s.id}" title="Load into Focus Room">
                            <i class="fa-solid fa-play" aria-hidden="true"></i> Focus
                        </button>
                        <button type="button" class="pill-btn btn-mini" data-action="filter-subj" data-id="${s.id}" title="Filter topics for subject">
                            ${isActiveFilter ? 'All' : 'Topics'}
                        </button>
                        <button type="button" class="pill-btn btn-mini" data-action="edit-subj" data-id="${s.id}" title="Edit Subject">
                            <i class="fa-solid fa-pen" aria-hidden="true"></i>
                        </button>
                        <button type="button" class="pill-btn btn-mini btn-danger-soft" data-action="del-subj" data-id="${s.id}" title="Delete Subject">
                            <i class="fa-solid fa-trash" aria-hidden="true"></i>
                        </button>
                    </div>
                </div>
            `;
        }).join('');
    }

    function renderTopics() {
        if (!topicsListEl) return;
        const visible = topics.filter((t) => {
            if (!filterSubjectId) return true;
            const sName = subjectNameById(filterSubjectId).toLowerCase();
            return Number(t.subject_id) === Number(filterSubjectId) ||
                (!t.subject_id && (t.subject || '').toLowerCase() === sName);
        });

        if (!visible.length) {
            topicsListEl.innerHTML = renderEmptyState(
                'fa-solid fa-bookmark',
                filterSubjectId ? 'No chapters under this subject' : 'No chapters or topics yet',
                'Create chapters or revision topics with priority and target study time.'
            );
            return;
        }

        topicsListEl.innerHTML = visible.map((t) => {
            const pInfo = priorityInfo(t.priority);
            const stKey = t.status || 'in_progress';
            const stLbl = TOPIC_STATUS_LABELS[stKey] || escapeHtml(stKey);
            const targetMin = Number(t.target_minutes || 120);
            const studiedMin = Math.round(Number(t.total_minutes || 0));
            const sName = t.subject_id ? (subjectNameById(t.subject_id) || t.subject) : (t.subject || 'General');

            return `
                <div class="mgmt-item-card" data-topic="${escapeHtml(t.topic)}">
                    <div class="mgmt-item-main">
                        <div class="mgmt-item-title-row">
                            <strong>${escapeHtml(t.topic)}</strong>
                            <span class="badge-soft">${escapeHtml(sName)}</span>
                            <span class="badge-soft ${pInfo.cls}">${escapeHtml(pInfo.label)}</span>
                            <span class="badge-soft status-${escapeHtml(stKey)}">${escapeHtml(stLbl)}</span>
                        </div>
                        <div class="mgmt-item-meta">
                            Studied: <strong>${studiedMin}</strong> / ${targetMin} min
                            ${t.notes ? ` &bull; ${escapeHtml(t.notes)}` : ''}
                        </div>
                    </div>
                    <div class="mgmt-item-actions">
                        <button type="button" class="pill-btn btn-mini" data-action="focus-topic" data-topic="${escapeHtml(t.topic)}">
                            <i class="fa-solid fa-play" aria-hidden="true"></i> Focus
                        </button>
                        <button type="button" class="pill-btn btn-mini" data-action="cycle-topic-status" data-topic="${escapeHtml(t.topic)}" title="Advance Completion / Revision Status">
                            Status
                        </button>
                        <button type="button" class="pill-btn btn-mini" data-action="edit-topic" data-topic="${escapeHtml(t.topic)}" title="Edit Topic">
                            <i class="fa-solid fa-pen" aria-hidden="true"></i>
                        </button>
                        <button type="button" class="pill-btn btn-mini btn-danger-soft" data-action="del-topic" data-topic="${escapeHtml(t.topic)}" title="Delete Topic">
                            <i class="fa-solid fa-trash" aria-hidden="true"></i>
                        </button>
                    </div>
                </div>
            `;
        }).join('');
    }

    function renderAll() {
        syncSubjectDropdowns();
        renderSubjects();
        renderTopics();
    }

    if (subjForm) {
        subjForm.addEventListener('submit', async (ev) => {
            ev.preventDefault();
            const name = (subjNameEl && subjNameEl.value.trim()) || '';
            if (!name) {
                showToast('Please enter a subject name.');
                return;
            }
            const payload = {
                name,
                color_hex: (subjColorEl && subjColorEl.value) || '#d99b43',
                target_weekly_min: Math.max(15, parseInt((subjTargetEl && subjTargetEl.value) || '300', 10) || 300),
            };
            try {
                if (editingSubjectId) {
                    const res = await apiRequest(`/api/study/subjects/${editingSubjectId}`, { method: 'PATCH', json: payload });
                    subjects = subjects.map((s) => (s.id === editingSubjectId ? res.subject : s));
                    showToast('Subject updated.');
                } else {
                    const res = await apiRequest('/api/study/subjects', { method: 'POST', json: payload });
                    subjects.push(res.subject);
                    showToast('Subject created.');
                }
                resetSubjectForm();
                renderAll();
                if (onCatalogChanged) onCatalogChanged();
            } catch (err) {
                showToast(err.message);
            }
        });
    }

    if (subjCancelBtn) subjCancelBtn.addEventListener('click', resetSubjectForm);

    if (topicForm) {
        topicForm.addEventListener('submit', async (ev) => {
            ev.preventDefault();
            const topic = (topicNameEl && topicNameEl.value.trim()) || '';
            if (!topic) {
                showToast('Please enter a chapter or topic name.');
                return;
            }
            const rawSid = topicSubjEl ? topicSubjEl.value : '';
            const parsedSid = rawSid ? parseInt(rawSid, 10) : NaN;
            const sidVal = Number.isFinite(parsedSid) ? parsedSid : null;
            const payload = {
                topic,
                subject_id: sidVal,
                subject: sidVal ? subjectNameById(sidVal) : 'General',
                priority: parseInt((topicPrioEl && topicPrioEl.value) || '2', 10) || 2,
                target_minutes: Math.max(5, parseInt((topicTargetEl && topicTargetEl.value) || '120', 10) || 120),
                status: (topicStatusEl && topicStatusEl.value) || 'in_progress',
                notes: (topicNotesEl && topicNotesEl.value.trim()) || '',
            };
            try {
                const res = await apiRequest('/api/study/topics', { method: 'POST', json: payload });
                topics = res.topics || [];
                showToast(editingTopicOrig ? 'Topic updated.' : 'Topic saved.');
                resetTopicForm();
                renderAll();
                if (onCatalogChanged) onCatalogChanged();
            } catch (err) {
                showToast(err.message);
            }
        });
    }

    if (topicCancelBtn) topicCancelBtn.addEventListener('click', resetTopicForm);

    if (topicFilterEl) {
        topicFilterEl.addEventListener('change', () => {
            filterSubjectId = topicFilterEl.value || '';
            renderSubjects();
            renderTopics();
        });
    }

    if (subjectsListEl) {
        subjectsListEl.addEventListener('click', async (ev) => {
            const btn = ev.target.closest('button[data-action]');
            if (!btn) return;
            const act = btn.dataset.action;
            const id = parseInt(btn.dataset.id || '0', 10);
            const subj = subjects.find((s) => s.id === id);
            if (!subj) return;

            if (act === 'focus-subj') {
                if (onFocusSelect) onFocusSelect({ subject: subj.name, subject_id: subj.id, topic_text: '' });
            } else if (act === 'filter-subj') {
                filterSubjectId = String(filterSubjectId) === String(id) ? '' : String(id);
                if (topicFilterEl) topicFilterEl.value = filterSubjectId;
                renderAll();
            } else if (act === 'edit-subj') {
                editingSubjectId = id;
                if (subjNameEl) subjNameEl.value = subj.name || '';
                if (subjColorEl) subjColorEl.value = subj.color_hex || '#d99b43';
                if (subjTargetEl) subjTargetEl.value = String(subj.target_weekly_min || 300);
                if (subjSubmitBtn) subjSubmitBtn.textContent = 'Save Changes';
                if (subjCancelBtn) subjCancelBtn.classList.remove('hidden');
                if (subjNameEl) subjNameEl.focus();
            } else if (act === 'del-subj') {
                const ok = await confirmDestructive({
                    title: 'Delete Subject',
                    message: `Remove "${subj.name}"? Linked tasks and notes will stay intact as general items.`,
                    confirmLabel: 'Delete Subject',
                });
                if (!ok) return;
                try {
                    await apiRequest(`/api/study/subjects/${id}`, { method: 'DELETE' });
                    subjects = subjects.filter((s) => s.id !== id);
                    topics.forEach((t) => {
                        if (t.subject_id != null && Number(t.subject_id) === id) {
                            t.subject_id = null;
                        }
                    });
                    if (String(filterSubjectId) === String(id)) filterSubjectId = '';
                    if (editingSubjectId === id) resetSubjectForm();
                    showToast('Subject deleted.');
                    renderAll();
                    if (onCatalogChanged) onCatalogChanged();
                } catch (err) {
                    showToast(err.message);
                }
            }
        });
    }

    if (topicsListEl) {
        topicsListEl.addEventListener('click', async (ev) => {
            const btn = ev.target.closest('button[data-action]');
            if (!btn) return;
            const act = btn.dataset.action;
            const topicName = btn.dataset.topic || '';
            const topic = topics.find((t) => t.topic === topicName);
            if (!topic) return;

            if (act === 'focus-topic') {
                const sName = topic.subject_id ? (subjectNameById(topic.subject_id) || topic.subject) : (topic.subject || 'Core Learning');
                if (onFocusSelect) {
                    onFocusSelect({ subject: sName, subject_id: topic.subject_id ?? null, topic_text: topic.topic });
                }
            } else if (act === 'cycle-topic-status') {
                const order = ['in_progress', 'revision_needed', 'completed'];
                const nextStatus = order[(order.indexOf(topic.status || 'in_progress') + 1) % order.length];
                try {
                    const res = await apiRequest('/api/study/topics', {
                        method: 'POST',
                        json: { topic: topic.topic, subject: topic.subject || '', subject_id: topic.subject_id ?? null, status: nextStatus },
                    });
                    topics = res.topics || [];
                    showToast(`Topic marked ${TOPIC_STATUS_LABELS[nextStatus]}.`);
                    renderTopics();
                } catch (err) {
                    showToast(err.message);
                }
            } else if (act === 'edit-topic') {
                editingTopicOrig = topic.topic;
                if (topicNameEl) {
                    topicNameEl.value = topic.topic;
                    topicNameEl.readOnly = true;
                }
                if (topicSubjEl) topicSubjEl.value = topic.subject_id ? String(topic.subject_id) : '';
                if (topicPrioEl) topicPrioEl.value = String(topic.priority || 2);
                if (topicTargetEl) topicTargetEl.value = String(topic.target_minutes || 120);
                if (topicStatusEl) topicStatusEl.value = topic.status || 'in_progress';
                if (topicNotesEl) topicNotesEl.value = topic.notes || '';
                if (topicSubmitBtn) topicSubmitBtn.textContent = 'Update Topic';
                if (topicCancelBtn) topicCancelBtn.classList.remove('hidden');
            } else if (act === 'del-topic') {
                const ok = await confirmDestructive({
                    title: 'Delete Topic',
                    message: `Delete topic "${topic.topic}" from your curriculum list?`,
                    confirmLabel: 'Delete Topic',
                });
                if (!ok) return;
                try {
                    await apiRequest(`/api/study/topics?topic=${encodeURIComponent(topic.topic)}`, { method: 'DELETE' });
                    topics = topics.filter((t) => t.topic !== topic.topic);
                    if (editingTopicOrig === topic.topic) resetTopicForm();
                    showToast('Topic deleted.');
                    renderAll();
                    if (onCatalogChanged) onCatalogChanged();
                } catch (err) {
                    showToast(err.message);
                }
            }
        });
    }

    return {
        loadData(subjList, topicList) {
            subjects = Array.isArray(subjList) ? subjList : [];
            topics = Array.isArray(topicList) ? topicList : [];
            renderAll();
        },
        getSubjects: () => subjects,
        getTopics: () => topics,
    };
}
