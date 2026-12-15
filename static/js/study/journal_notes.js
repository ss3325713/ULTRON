/* Phase 4D & 4E: Revision Journal, Completed Study Sessions & Structured Cornell Notes */

import { apiRequest, showToast } from './api.js';
import { confirmDestructive, escapeHtml, formatDateTimeCompact, formatShortDate, renderEmptyState, todayYmd } from './ui_shared.js';

export function initJournalNotesController({ getSubjects, onSessionLogged, onJournalChanged, switchDeskTab } = {}) {
    let sessions = [];
    let entries = [];
    let notes = [];
    let editingJournalId = null;
    let editingNoteId = null;

    // Sessions + Journal DOM
    const sessionsListEl = document.getElementById('recent-sessions-list');
    const manualSessionForm = document.getElementById('manual-session-form');
    const manSubjEl = document.getElementById('man-sess-subj');
    const manSubjIdEl = document.getElementById('man-sess-subject-select');
    const manTopicEl = document.getElementById('man-sess-topic');
    const manMinEl = document.getElementById('man-sess-minutes');
    const manNotesEl = document.getElementById('man-sess-notes');

    const journalForm = document.getElementById('journal-form');
    const jDateEl = document.getElementById('journal-date-input');
    const jSubjEl = document.getElementById('journal-subject-select');
    const jTopicEl = document.getElementById('journal-topic-input');
    const jSessEl = document.getElementById('journal-session-select');
    const jNoteEl = document.getElementById('journal-note-select');
    const jConfEl = document.getElementById('journal-confidence-select');
    const jSummaryEl = document.getElementById('journal-summary-input');
    const jTakeawaysEl = document.getElementById('journal-takeaways-input');
    const jGapsEl = document.getElementById('journal-gaps-input');
    const jSubmitBtn = document.getElementById('journal-submit-btn');
    const jCancelBtn = document.getElementById('journal-cancel-btn');
    const journalListEl = document.getElementById('journal-entries-list');

    // Cornell DOM
    const noteSearchEl = document.getElementById('notes-search-input');
    const noteFilterSubjEl = document.getElementById('notes-subject-filter');
    const noteForm = document.getElementById('cornell-form');
    const nTopicEl = document.getElementById('cornell-topic-input');
    const nSubjEl = document.getElementById('cornell-subject-select');
    const nSessEl = document.getElementById('cornell-session-select');
    const nCuesEl = document.getElementById('cornell-cues-input');
    const nBodyEl = document.getElementById('cornell-notes-input');
    const nSummaryEl = document.getElementById('cornell-summary-input');
    const nSubmitBtn = document.getElementById('cornell-submit-btn');
    const nCancelBtn = document.getElementById('cornell-cancel-btn');
    const notesListEl = document.getElementById('cornell-notes-list');

    if (jDateEl && !jDateEl.value) jDateEl.value = todayYmd();

    function subjName(sid) {
        if (!sid || !getSubjects) return '';
        const found = getSubjects().find((s) => Number(s.id) === Number(sid));
        return found ? found.name : '';
    }

    function syncSelectors() {
        const subjs = getSubjects ? getSubjects() : [];
        const subjOpts = ['<option value="">General / All</option>'].concat(
            subjs.map((s) => `<option value="${s.id}">${escapeHtml(s.name)}</option>`)
        ).join('');
        [manSubjIdEl, jSubjEl, nSubjEl, noteFilterSubjEl].forEach((sel) => {
            if (!sel) return;
            const prev = sel.value;
            sel.innerHTML = subjOpts;
            if (prev) sel.value = prev;
        });

        const sessOpts = ['<option value="">No Linked Session</option>'].concat(
            sessions.map((s) => `<option value="${s.id}">#${s.id} ${escapeHtml(s.subject)} (${Number(s.actual_minutes || 0).toFixed(1)}m)</option>`)
        ).join('');
        [jSessEl, nSessEl].forEach((sel) => {
            if (!sel) return;
            const prev = sel.value;
            sel.innerHTML = sessOpts;
            if (prev) sel.value = prev;
        });

        if (jNoteEl) {
            const prev = jNoteEl.value;
            jNoteEl.innerHTML = ['<option value="">Optional: Link Cornell Note</option>'].concat(
                notes.map((n) => `<option value="${n.id}">${escapeHtml(n.topic)}</option>`)
            ).join('');
            if (prev) jNoteEl.value = prev;
        }
    }

    function resetJournalForm() {
        editingJournalId = null;
        if (jDateEl) jDateEl.value = todayYmd();
        if (jSubjEl) jSubjEl.value = '';
        if (jTopicEl) jTopicEl.value = '';
        if (jSessEl) jSessEl.value = '';
        if (jNoteEl) jNoteEl.value = '';
        if (jConfEl) jConfEl.value = '3';
        if (jSummaryEl) jSummaryEl.value = '';
        if (jTakeawaysEl) jTakeawaysEl.value = '';
        if (jGapsEl) jGapsEl.value = '';
        if (jSubmitBtn) jSubmitBtn.textContent = 'Save Journal Entry';
        if (jCancelBtn) jCancelBtn.classList.add('hidden');
    }

    function resetNoteForm() {
        editingNoteId = null;
        if (nTopicEl) nTopicEl.value = '';
        if (nSubjEl) nSubjEl.value = '';
        if (nSessEl) nSessEl.value = '';
        if (nCuesEl) nCuesEl.value = '';
        if (nBodyEl) nBodyEl.value = '';
        if (nSummaryEl) nSummaryEl.value = '';
        if (nSubmitBtn) nSubmitBtn.textContent = 'Save Cornell Note';
        if (nCancelBtn) nCancelBtn.classList.add('hidden');
    }

    function renderSessions() {
        if (!sessionsListEl) return;
        if (!sessions.length) {
            sessionsListEl.innerHTML = renderEmptyState(
                'fa-solid fa-clock-rotate-left',
                'No completed sessions recorded yet',
                'Finish a Focus Room timer block or log a past session below.'
            );
            return;
        }
        sessionsListEl.innerHTML = sessions.slice(0, 8).map((s) => `
            <div class="mgmt-item-card compact-row">
                <div class="mgmt-item-main">
                    <div class="mgmt-item-title-row">
                        <strong>${escapeHtml(s.subject || 'Core Learning')}</strong>
                        <span class="badge-soft badge-amber">${Number(s.actual_minutes || 0).toFixed(1)} min</span>
                        <span class="badge-soft">${escapeHtml((s.pomodoro_phase === 'manual' ? 'manual' : s.timer_mode) || 'countdown')}</span>
                    </div>
                    <div class="mgmt-item-meta">
                        ${s.topic_text ? `Topic: ${escapeHtml(s.topic_text)} &bull; ` : ''}
                        ${escapeHtml(formatDateTimeCompact(s.end_time || s.start_time))}
                    </div>
                </div>
                <div class="mgmt-item-actions">
                    <button type="button" class="pill-btn btn-mini" data-action="reflect-session" data-id="${s.id}">
                        Reflect
                    </button>
                </div>
            </div>
        `).join('');
    }

    function renderJournal() {
        if (!journalListEl) return;
        if (!entries.length) {
            journalListEl.innerHTML = renderEmptyState(
                'fa-solid fa-feather-pointed',
                'Revision journal is empty',
                'Record what clicked cleanly, stumbling blocks, and what needs another pass.'
            );
            return;
        }
        journalListEl.innerHTML = entries.map((e) => {
            const sName = subjName(e.subject_id);
            const conf = Number(e.confidence || 3);
            return `
                <div class="mgmt-item-card" data-journal-id="${e.id}">
                    <div class="mgmt-item-main">
                        <div class="mgmt-item-title-row">
                            <span class="badge-soft badge-amber">${escapeHtml(formatShortDate(e.entry_date))}</span>
                            ${sName ? `<span class="badge-soft">${escapeHtml(sName)}</span>` : ''}
                            ${e.topic_text ? `<span class="badge-soft">${escapeHtml(e.topic_text)}</span>` : ''}
                            <span class="badge-soft">Confidence ${conf}/5</span>
                            ${e.session_id ? `<span class="badge-soft">Session #${e.session_id}</span>` : ''}
                        </div>
                        <div class="journal-body-copy">${escapeHtml(e.summary)}</div>
                        ${e.key_takeaways ? `<div class="mgmt-item-meta"><strong>Understood:</strong> ${escapeHtml(e.key_takeaways)}</div>` : ''}
                        ${e.mistakes_or_gaps ? `<div class="mgmt-item-meta"><strong>Revision Needed / Gaps:</strong> ${escapeHtml(e.mistakes_or_gaps)}</div>` : ''}
                    </div>
                    <div class="mgmt-item-actions">
                        <button type="button" class="pill-btn btn-mini" data-action="edit-journal" data-id="${e.id}">
                            <i class="fa-solid fa-pen" aria-hidden="true"></i>
                        </button>
                        <button type="button" class="pill-btn btn-mini btn-danger-soft" data-action="del-journal" data-id="${e.id}">
                            <i class="fa-solid fa-trash" aria-hidden="true"></i>
                        </button>
                    </div>
                </div>
            `;
        }).join('');
    }

    function renderCornellNotes() {
        if (!notesListEl) return;
        if (!notes.length) {
            notesListEl.innerHTML = renderEmptyState(
                'fa-solid fa-scroll',
                'No Cornell notes found',
                'Capture structured Cues/Questions on the left, lecture notes on the right, and a synthesis summary below.'
            );
            return;
        }
        notesListEl.innerHTML = notes.map((n) => {
            const sName = subjName(n.subject_id);
            return `
                <div class="cornell-card" data-note-id="${n.id}">
                    <div class="cornell-card-header">
                        <div class="mgmt-item-title-row">
                            <strong>${escapeHtml(n.topic)}</strong>
                            ${sName ? `<span class="badge-soft">${escapeHtml(sName)}</span>` : ''}
                            ${n.session_id ? `<span class="badge-soft">Session #${n.session_id}</span>` : ''}
                            <span class="badge-soft">${escapeHtml(formatShortDate(n.updated_at || n.created_at))}</span>
                        </div>
                        <div class="mgmt-item-actions">
                            <button type="button" class="pill-btn btn-mini" data-action="journal-from-note" data-id="${n.id}" title="Create Revision Journal Entry">
                                +Journal
                            </button>
                            <button type="button" class="pill-btn btn-mini" data-action="edit-note" data-id="${n.id}">
                                <i class="fa-solid fa-pen" aria-hidden="true"></i> Edit
                            </button>
                            <button type="button" class="pill-btn btn-mini btn-danger-soft" data-action="del-note" data-id="${n.id}">
                                <i class="fa-solid fa-trash" aria-hidden="true"></i>
                            </button>
                        </div>
                    </div>
                    <div class="cornell-sheet-preview">
                        <div class="cornell-col-cues">
                            <div class="cornell-label">Cues &amp; Questions</div>
                            <pre class="cornell-pre">${escapeHtml(n.cues)}</pre>
                        </div>
                        <div class="cornell-col-notes">
                            <div class="cornell-label">Main Notes</div>
                            <pre class="cornell-pre">${escapeHtml(n.notes)}</pre>
                        </div>
                    </div>
                    <div class="cornell-summary-box">
                        <span class="cornell-label">Summary:</span> ${escapeHtml(n.summary)}
                    </div>
                </div>
            `;
        }).join('');
    }

    async function fetchNotesFiltered() {
        const params = new URLSearchParams();
        const q = noteSearchEl ? noteSearchEl.value.trim() : '';
        const sid = noteFilterSubjEl ? noteFilterSubjEl.value : '';
        if (q) params.set('q', q);
        if (sid) params.set('subject_id', sid);
        const qs = params.toString() ? '?' + params.toString() : '';
        try {
            const [res, ytRes] = await Promise.all([
                apiRequest(`/api/study/notes${qs}`),
                apiRequest(`/api/study/youtube/notes${qs}`).catch(() => ({ notes: [] })),
            ]);
            notes = res.notes || [];
            renderCornellNotes();
            renderUnifiedYouTubeNotes(ytRes.notes || []);
        } catch (err) {
            showToast(err.message);
        }
    }

    function renderUnifiedYouTubeNotes(ytNotes) {
        const listEl = document.getElementById('yt-unified-notes-list');
        const cntEl = document.getElementById('yt-unified-notes-count');
        if (cntEl) cntEl.textContent = `${ytNotes.length} note${ytNotes.length === 1 ? '' : 's'}`;
        if (!listEl) return;
        if (!ytNotes.length) {
            listEl.innerHTML = '<div class="mgmt-empty">No YouTube lecture notes captured yet.</div>';
            return;
        }
        listEl.innerHTML = ytNotes.map((n) => {
            const sec = Math.max(0, Math.floor(Number(n.timestamp_sec || 0)));
            const mm = Math.floor(sec / 60);
            const rr = sec % 60;
            const tsLabel = `${mm}:${String(rr).padStart(2, '0')}`;
            return `
                <div class="mgmt-item">
                    <div class="mgmt-item-main">
                        <div class="mgmt-item-title">
                            <button type="button" class="preset-chip" style="padding:0.1rem 0.45rem; margin-right:0.35rem;" data-yt-jump="${escapeHtml(n.video_record_id)}" data-yt-sec="${sec}">[${tsLabel}]</button>
                            ${escapeHtml(n.content)}
                        </div>
                        <div class="mgmt-item-meta">${escapeHtml(n.video_title || 'YouTube Video')}${n.subtopic_text ? ` · ${escapeHtml(n.subtopic_text)}` : ''}</div>
                    </div>
                </div>
            `;
        }).join('');
        listEl.querySelectorAll('[data-yt-jump]').forEach((btn) => {
            btn.addEventListener('click', () => {
                if (typeof window.__ultronOpenVideo === 'function') {
                    window.__ultronOpenVideo(btn.dataset.ytJump, Number(btn.dataset.ytSec || 0));
                }
            });
        });
    }

    if (manualSessionForm) {
        manualSessionForm.addEventListener('submit', async (ev) => {
            ev.preventDefault();
            const sid = manSubjIdEl && manSubjIdEl.value ? parseInt(manSubjIdEl.value, 10) : null;
            const subjTxt = (manSubjEl && manSubjEl.value.trim()) || subjName(sid) || 'Core Learning';
            const mins = Math.max(1, parseFloat((manMinEl && manMinEl.value) || '25') || 25);
            try {
                const res = await apiRequest('/api/study/sessions', {
                    method: 'POST',
                    json: {
                        subject: subjTxt,
                        subject_id: sid,
                        topic_text: (manTopicEl && manTopicEl.value.trim()) || '',
                        actual_minutes: mins,
                        notes: (manNotesEl && manNotesEl.value.trim()) || '',
                    },
                });
                if (res.session) sessions.unshift(res.session);
                if (manTopicEl) manTopicEl.value = '';
                if (manNotesEl) manNotesEl.value = '';
                showToast('Study session recorded.');
                syncSelectors();
                renderSessions();
                if (onSessionLogged) onSessionLogged();
            } catch (err) {
                showToast(err.message);
            }
        });
    }

    if (sessionsListEl) {
        sessionsListEl.addEventListener('click', (ev) => {
            const btn = ev.target.closest('button[data-action="reflect-session"]');
            if (!btn) return;
            const id = parseInt(btn.dataset.id || '0', 10);
            const sess = sessions.find((s) => s.id === id);
            if (!sess) return;
            if (jSessEl) jSessEl.value = String(sess.id);
            if (jSubjEl && sess.subject_id) jSubjEl.value = String(sess.subject_id);
            if (jTopicEl) jTopicEl.value = sess.topic_text || sess.subject || '';
            if (jSummaryEl && !jSummaryEl.value.trim()) {
                jSummaryEl.value = `Reviewed ${sess.topic_text || sess.subject} for ${Number(sess.actual_minutes || 0).toFixed(1)} min.`;
            }
            if (jSummaryEl) jSummaryEl.focus();
            showToast(`Pre-filled reflection for Session #${sess.id}.`);
        });
    }

    if (journalForm) {
        journalForm.addEventListener('submit', async (ev) => {
            ev.preventDefault();
            const summary = (jSummaryEl && jSummaryEl.value.trim()) || '';
            if (!summary) {
                showToast('Please summarize what you studied or understood.');
                return;
            }
            const payload = {
                entry_date: (jDateEl && jDateEl.value) || todayYmd(),
                subject_id: jSubjEl && jSubjEl.value ? parseInt(jSubjEl.value, 10) : null,
                topic_text: (jTopicEl && jTopicEl.value.trim()) || '',
                session_id: jSessEl && jSessEl.value ? parseInt(jSessEl.value, 10) : null,
                cornell_note_id: jNoteEl && jNoteEl.value ? parseInt(jNoteEl.value, 10) : null,
                confidence: parseInt((jConfEl && jConfEl.value) || '3', 10) || 3,
                summary,
                key_takeaways: (jTakeawaysEl && jTakeawaysEl.value.trim()) || '',
                mistakes_or_gaps: (jGapsEl && jGapsEl.value.trim()) || '',
            };
            try {
                if (editingJournalId) {
                    const res = await apiRequest(`/api/study/journal/${editingJournalId}`, { method: 'PATCH', json: payload });
                    entries = entries.map((e) => (e.id === editingJournalId ? res.entry : e));
                    showToast('Journal entry updated.');
                } else {
                    const res = await apiRequest('/api/study/journal', { method: 'POST', json: payload });
                    entries.unshift(res.entry);
                    showToast('Journal entry saved.');
                    if (onJournalChanged) onJournalChanged();
                }
                resetJournalForm();
                renderJournal();
            } catch (err) {
                showToast(err.message);
            }
        });
    }

    if (jCancelBtn) jCancelBtn.addEventListener('click', resetJournalForm);

    if (journalListEl) {
        journalListEl.addEventListener('click', async (ev) => {
            const btn = ev.target.closest('button[data-action]');
            if (!btn) return;
            const act = btn.dataset.action;
            const id = parseInt(btn.dataset.id || '0', 10);
            const entry = entries.find((e) => e.id === id);
            if (!entry) return;

            if (act === 'edit-journal') {
                editingJournalId = id;
                if (jDateEl) jDateEl.value = entry.entry_date || todayYmd();
                if (jSubjEl) jSubjEl.value = entry.subject_id ? String(entry.subject_id) : '';
                if (jTopicEl) jTopicEl.value = entry.topic_text || '';
                if (jSessEl) jSessEl.value = entry.session_id ? String(entry.session_id) : '';
                if (jNoteEl) jNoteEl.value = entry.cornell_note_id ? String(entry.cornell_note_id) : '';
                if (jConfEl) jConfEl.value = String(entry.confidence || 3);
                if (jSummaryEl) jSummaryEl.value = entry.summary || '';
                if (jTakeawaysEl) jTakeawaysEl.value = entry.key_takeaways || '';
                if (jGapsEl) jGapsEl.value = entry.mistakes_or_gaps || '';
                if (jSubmitBtn) jSubmitBtn.textContent = 'Update Entry';
                if (jCancelBtn) jCancelBtn.classList.remove('hidden');
                if (jSummaryEl) jSummaryEl.focus();
            } else if (act === 'del-journal') {
                const ok = await confirmDestructive({
                    title: 'Delete Journal Entry',
                    message: 'Delete this revision journal reflection?',
                    confirmLabel: 'Delete Entry',
                });
                if (!ok) return;
                try {
                    await apiRequest(`/api/study/journal/${id}`, { method: 'DELETE' });
                    entries = entries.filter((e) => e.id !== id);
                    if (editingJournalId === id) resetJournalForm();
                    showToast('Journal entry deleted.');
                    renderJournal();
                    if (onJournalChanged) onJournalChanged();
                } catch (err) {
                    showToast(err.message);
                }
            }
        });
    }

    let searchTimer = null;
    if (noteSearchEl) {
        noteSearchEl.addEventListener('input', () => {
            clearTimeout(searchTimer);
            searchTimer = setTimeout(fetchNotesFiltered, 180);
        });
    }
    if (noteFilterSubjEl) {
        noteFilterSubjEl.addEventListener('change', fetchNotesFiltered);
    }

    if (noteForm) {
        noteForm.addEventListener('submit', async (ev) => {
            ev.preventDefault();
            const topic = (nTopicEl && nTopicEl.value.trim()) || '';
            if (!topic) {
                showToast('Cornell note topic / title is required.');
                return;
            }
            const payload = {
                topic,
                cues: (nCuesEl && nCuesEl.value.trim()) || '',
                notes: (nBodyEl && nBodyEl.value.trim()) || '',
                summary: (nSummaryEl && nSummaryEl.value.trim()) || '',
                subject_id: nSubjEl && nSubjEl.value ? parseInt(nSubjEl.value, 10) : null,
                session_id: nSessEl && nSessEl.value ? parseInt(nSessEl.value, 10) : null,
            };
            try {
                if (editingNoteId) {
                    await apiRequest(`/api/study/notes/${editingNoteId}`, { method: 'PATCH', json: payload });
                    showToast('Cornell note updated.');
                } else {
                    await apiRequest('/api/study/notes', { method: 'POST', json: payload });
                    showToast('Cornell note created.');
                }
                resetNoteForm();
                await fetchNotesFiltered();
                syncSelectors();
            } catch (err) {
                showToast(err.message);
            }
        });
    }

    if (nCancelBtn) nCancelBtn.addEventListener('click', resetNoteForm);

    if (notesListEl) {
        notesListEl.addEventListener('click', async (ev) => {
            const btn = ev.target.closest('button[data-action]');
            if (!btn) return;
            const act = btn.dataset.action;
            const id = parseInt(btn.dataset.id || '0', 10);
            const note = notes.find((n) => n.id === id);
            if (!note) return;

            if (act === 'edit-note') {
                editingNoteId = id;
                if (nTopicEl) nTopicEl.value = note.topic || '';
                if (nSubjEl) nSubjEl.value = note.subject_id ? String(note.subject_id) : '';
                if (nSessEl) nSessEl.value = note.session_id ? String(note.session_id) : '';
                if (nCuesEl) nCuesEl.value = note.cues || '';
                if (nBodyEl) nBodyEl.value = note.notes || '';
                if (nSummaryEl) nSummaryEl.value = note.summary || '';
                if (nSubmitBtn) nSubmitBtn.textContent = 'Update Cornell Note';
                if (nCancelBtn) nCancelBtn.classList.remove('hidden');
                if (nTopicEl) nTopicEl.focus();
            } else if (act === 'journal-from-note') {
                if (jNoteEl) jNoteEl.value = String(note.id);
                if (jSubjEl && note.subject_id) jSubjEl.value = String(note.subject_id);
                if (jTopicEl) jTopicEl.value = note.topic || '';
                if (jSummaryEl && !jSummaryEl.value.trim()) jSummaryEl.value = note.summary || `Notes review on ${note.topic}`;
                if (switchDeskTab) switchDeskTab('journal');
                showToast('Linked Cornell note to Revision Journal form.');
            } else if (act === 'del-note') {
                const ok = await confirmDestructive({
                    title: 'Delete Cornell Note',
                    message: `Delete Cornell note "${note.topic}"?`,
                    confirmLabel: 'Delete Note',
                });
                if (!ok) return;
                try {
                    await apiRequest(`/api/study/notes/${id}`, { method: 'DELETE' });
                    if (editingNoteId === id) resetNoteForm();
                    showToast('Cornell note deleted.');
                    await fetchNotesFiltered();
                    syncSelectors();
                } catch (err) {
                    showToast(err.message);
                }
            }
        });
    }

    return {
        async loadData(recentSessions, recentJournal) {
            sessions = Array.isArray(recentSessions) ? recentSessions : [];
            entries = Array.isArray(recentJournal) ? recentJournal : [];
            syncSelectors();
            renderSessions();
            renderJournal();
            await fetchNotesFiltered();
            syncSelectors();
        },
        refreshSelectors: syncSelectors,
        refresh: fetchNotesFiltered,
    };
}
