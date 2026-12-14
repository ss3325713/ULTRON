/* Phase 8.1: YouTube Learning Integration Controller */

import { apiRequest, showToast } from './api.js';

function esc(val) {
    return String(val ?? '')
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;');
}

function fmtTime(sec) {
    const s = Math.max(0, Math.floor(Number(sec || 0)));
    const h = Math.floor(s / 3600);
    const m = Math.floor((s % 3600) / 60);
    const r = s % 60;
    return h > 0
        ? `${h}:${String(m).padStart(2, '0')}:${String(r).padStart(2, '0')}`
        : `${m}:${String(r).padStart(2, '0')}`;
}

export function initYouTubeController({ onQuizGenerated } = {}) {
    const addForm = document.getElementById('yt-add-form');
    const addBtn = document.getElementById('yt-add-btn');
    const urlInput = document.getElementById('yt-url-input');
    const subjectSelect = document.getElementById('yt-subject-select');
    const subtopicInput = document.getElementById('yt-subtopic-input');
    const searchInput = document.getElementById('yt-search-input');
    const filterStatus = document.getElementById('yt-filter-status');
    const filterSubject = document.getElementById('yt-filter-subject');
    const videosList = document.getElementById('yt-videos-list');

    const emptyBox = document.getElementById('yt-player-empty');
    const playerPanel = document.getElementById('yt-player-panel');
    const activeTitle = document.getElementById('yt-active-title');
    const activeMeta = document.getElementById('yt-active-meta');
    const openExternal = document.getElementById('yt-open-external');
    const embedWrap = document.getElementById('yt-embed-wrap');
    const iframe = document.getElementById('yt-iframe');
    const embedFallback = document.getElementById('yt-embed-fallback');
    const progressBadge = document.getElementById('yt-progress-badge');
    const transcriptBadge = document.getElementById('yt-transcript-badge');
    const posInput = document.getElementById('yt-pos-input');
    const savePosBtn = document.getElementById('yt-save-pos-btn');
    const markCompleteBtn = document.getElementById('yt-mark-complete-btn');
    const summarizeBtn = document.getElementById('yt-summarize-btn');
    const quizBtn = document.getElementById('yt-quiz-btn');
    const chaptersBox = document.getElementById('yt-chapters-box');

    const classMsg = document.getElementById('yt-classification-msg');
    const assignSubject = document.getElementById('yt-assign-subject');
    const assignTopic = document.getElementById('yt-assign-topic');
    const saveClassBtn = document.getElementById('yt-save-class-btn');
    const summaryBox = document.getElementById('yt-summary-box');

    const noteForm = document.getElementById('yt-note-form');
    const noteTs = document.getElementById('yt-note-ts');
    const noteText = document.getElementById('yt-note-text');
    const notesList = document.getElementById('yt-notes-list');

    let activeVideo = null;
    let searchDebounce = null;

    function seekPlayerTo(sec) {
        const s = Math.max(0, Math.floor(Number(sec || 0)));
        if (posInput) posInput.value = String(s);
        if (noteTs) noteTs.value = String(s);
        if (iframe && iframe.contentWindow) {
            try {
                iframe.contentWindow.postMessage(
                    JSON.stringify({ event: 'command', func: 'seekTo', args: [s, true] }),
                    '*'
                );
            } catch (e) {}
        }
    }

    async function refreshSelectors() {
        try {
            const [subRes, goalRes] = await Promise.all([
                apiRequest('/api/study/subjects'),
                apiRequest('/api/study/academic/goals?status=active'),
            ]);
            const subs = subRes.subjects || [];
            const subOpts = subs.map((s) => `<option value="${s.id}">${esc(s.name)}</option>`).join('');
            if (subjectSelect) subjectSelect.innerHTML = `<option value="">Auto-classify Subject</option>${subOpts}`;
            if (filterSubject) filterSubject.innerHTML = `<option value="">All Subjects</option>${subOpts}`;
            if (assignSubject) assignSubject.innerHTML = `<option value="">Select Subject</option>${subOpts}`;

            const goals = Array.isArray(goalRes) ? goalRes : (goalRes.goals || []);
            const nodeLists = await Promise.all(
                goals.slice(0, 6).map((g) => apiRequest(`/api/study/academic/goals/${encodeURIComponent(g.id)}/nodes`).catch(() => []))
            );
            const nodes = nodeLists.flatMap((nl) => (Array.isArray(nl) ? nl : (nl.nodes || [])));
            const nodeOpts = nodes.map((n) => `<option value="${esc(n.id)}">${esc(n.title)} (${esc(n.node_type)})</option>`).join('');
            if (assignTopic) assignTopic.innerHTML = `<option value="">Select Topic/Node</option>${nodeOpts}`;
        } catch (e) {}
    }

    async function refresh() {
        if (!videosList) return;
        try {
            const params = new URLSearchParams();
            if (filterSubject && filterSubject.value) params.set('subject_id', filterSubject.value);
            if (filterStatus && filterStatus.value) params.set('completion_status', filterStatus.value);
            if (searchInput && searchInput.value.trim()) params.set('search', searchInput.value.trim());
            const qs = params.toString() ? `?${params.toString()}` : '';
            const res = await apiRequest(`/api/study/youtube${qs}`);
            const videos = res.videos || [];
            if (!videos.length) {
                videosList.innerHTML = '<div class="mgmt-empty">No matching YouTube videos found.</div>';
                return;
            }
            videosList.innerHTML = videos.map((v) => `
                <div class="mgmt-item" data-yt-id="${esc(v.id)}">
                    <div class="mgmt-item-main" style="cursor:pointer;" data-yt-open="${esc(v.id)}">
                        <div class="mgmt-item-title">${esc(v.title)}</div>
                        <div class="mgmt-item-meta">${esc(v.channel_title || 'YouTube')} · ${Math.round(v.progress_pct || 0)}% · ${esc(v.completion_status)}</div>
                    </div>
                    <button type="button" class="btn-secondary btn-mini" data-yt-del="${esc(v.id)}">Delete</button>
                </div>
            `).join('');

            videosList.querySelectorAll('[data-yt-open]').forEach((el) => {
                el.addEventListener('click', () => loadVideo(el.dataset.ytOpen));
            });
            videosList.querySelectorAll('[data-yt-del]').forEach((btn) => {
                btn.addEventListener('click', async () => {
                    btn.disabled = true;
                    try {
                        await apiRequest(`/api/study/youtube/${encodeURIComponent(btn.dataset.ytDel)}`, { method: 'DELETE' });
                        if (activeVideo && activeVideo.id === btn.dataset.ytDel) {
                            activeVideo = null;
                            if (playerPanel) playerPanel.classList.add('hidden');
                            if (emptyBox) emptyBox.classList.remove('hidden');
                        }
                        showToast('Video removed.');
                        await refresh();
                    } catch (e) {
                        btn.disabled = false;
                        showToast(e.message);
                    }
                });
            });
        } catch (e) {
            videosList.innerHTML = `<div class="mgmt-empty">${esc(e.message)}</div>`;
        }
    }

    async function loadVideo(id) {
        try {
            const res = await apiRequest(`/api/study/youtube/${encodeURIComponent(id)}`);
            renderActiveVideo(res.video);
        } catch (e) {
            showToast(e.message);
        }
    }

    function renderActiveVideo(v) {
        activeVideo = v;
        if (emptyBox) emptyBox.classList.add('hidden');
        if (playerPanel) playerPanel.classList.remove('hidden');
        if (activeTitle) activeTitle.textContent = v.title || 'YouTube Video';
        if (activeMeta) activeMeta.textContent = `${v.channel_title || 'YouTube'} · ${v.duration_sec ? fmtTime(v.duration_sec) : 'Duration unknown'}`;
        if (openExternal) openExternal.href = v.url;
        if (posInput) posInput.value = String(v.last_position_sec || 0);

        if (v.embed_allowed) {
            if (embedWrap) embedWrap.classList.remove('hidden');
            if (embedFallback) embedFallback.classList.add('hidden');
            if (iframe) {
                const start = Math.max(0, Number(v.last_position_sec || 0));
                iframe.src = `https://www.youtube.com/embed/${encodeURIComponent(v.video_id)}?enablejsapi=1&rel=0&start=${start}`;
            }
        } else {
            if (embedWrap) embedWrap.classList.add('hidden');
            if (embedFallback) embedFallback.classList.remove('hidden');
        }

        if (progressBadge) progressBadge.textContent = `${Math.round(v.progress_pct || 0)}% (${v.completion_status})`;
        if (transcriptBadge) {
            transcriptBadge.textContent = v.transcript_status === 'available'
                ? 'Transcript: Available'
                : 'Transcript: Unavailable';
        }
        if (assignSubject) assignSubject.value = v.subject_id ? String(v.subject_id) : '';
        if (assignTopic) assignTopic.value = v.topic_node_id ? String(v.topic_node_id) : '';
        if (classMsg) {
            classMsg.textContent = v.classification_status === 'needs_review'
                ? `Classification needs confirmation (confidence ${Math.round((v.classification_confidence || 0) * 100)}%).`
                : `Academic location confirmed (${Math.round((v.classification_confidence || 0) * 100)}% confidence).`;
        }
        if (summaryBox) {
            if (v.ai_summary) {
                summaryBox.textContent = v.ai_summary;
                summaryBox.classList.remove('hidden');
            } else {
                summaryBox.classList.add('hidden');
            }
        }
        renderChapters(v.chapters || []);
        renderNotes(v.notes || []);
    }

    function renderChapters(chapters) {
        if (!chaptersBox) return;
        if (!chapters.length) {
            chaptersBox.classList.add('hidden');
            chaptersBox.innerHTML = '';
            return;
        }
        chaptersBox.classList.remove('hidden');
        chaptersBox.innerHTML = chapters.slice(0, 12).map((ch) => `
            <button type="button" class="preset-chip" style="padding:0.2rem 0.55rem;" data-yt-chap="${Number(ch.timestamp_sec || 0)}">
                ${esc(fmtTime(ch.timestamp_sec))} ${esc(ch.title)}
            </button>
        `).join('');
        chaptersBox.querySelectorAll('[data-yt-chap]').forEach((btn) => {
            btn.addEventListener('click', () => seekPlayerTo(Number(btn.dataset.ytChap || 0)));
        });
    }

    function renderNotes(notes) {
        if (!notesList) return;
        if (!notes.length) {
            notesList.innerHTML = '<div class="mgmt-empty">No timestamped notes yet.</div>';
            return;
        }
        notesList.innerHTML = notes.map((n) => `
            <div class="mgmt-item">
                <div class="mgmt-item-main">
                    <div class="mgmt-item-title">
                        <button type="button" class="preset-chip" style="padding:0.1rem 0.45rem; margin-right:0.35rem;" data-yt-seek="${Number(n.timestamp_sec || 0)}">[${esc(fmtTime(n.timestamp_sec))}]</button>
                        ${esc(n.content)}
                    </div>
                </div>
                <button type="button" class="btn-secondary btn-mini" data-yt-del-note="${esc(n.id)}">Remove</button>
            </div>
        `).join('');
        notesList.querySelectorAll('[data-yt-seek]').forEach((btn) => {
            btn.addEventListener('click', () => seekPlayerTo(Number(btn.dataset.ytSeek || 0)));
        });
        notesList.querySelectorAll('[data-yt-del-note]').forEach((btn) => {
            btn.addEventListener('click', async () => {
                if (!activeVideo) return;
                try {
                    await apiRequest(`/api/study/youtube/${encodeURIComponent(activeVideo.id)}/notes/${encodeURIComponent(btn.dataset.ytDelNote)}`, { method: 'DELETE' });
                    await loadVideo(activeVideo.id);
                } catch (e) {
                    showToast(e.message);
                }
            });
        });
    }

    if (addForm) {
        addForm.addEventListener('submit', async (ev) => {
            ev.preventDefault();
            if (addBtn) {
                addBtn.disabled = true;
                addBtn.textContent = 'Analyzing...';
            }
            try {
                const payload = {
                    url: urlInput.value.trim(),
                    subtopic_text: subtopicInput ? subtopicInput.value.trim() : '',
                };
                if (subjectSelect && subjectSelect.value) payload.subject_id = Number(subjectSelect.value);
                const res = await apiRequest('/api/study/youtube', { method: 'POST', json: payload });
                urlInput.value = '';
                if (subtopicInput) subtopicInput.value = '';
                showToast(res.already_saved ? 'Video already in Study Space.' : 'Video added!');
                await refresh();
                if (res.video) await loadVideo(res.video.id);
            } catch (e) {
                showToast(e.message);
            } finally {
                if (addBtn) {
                    addBtn.disabled = false;
                    addBtn.textContent = 'Add & Analyze Video';
                }
            }
        });
    }

    if (filterSubject) filterSubject.addEventListener('change', refresh);
    if (filterStatus) filterStatus.addEventListener('change', refresh);
    if (searchInput) {
        searchInput.addEventListener('input', () => {
            clearTimeout(searchDebounce);
            searchDebounce = setTimeout(refresh, 220);
        });
    }

    if (savePosBtn) {
        savePosBtn.addEventListener('click', async () => {
            if (!activeVideo) return;
            const pos = Math.max(0, Math.floor(Number((posInput && posInput.value) || 0)));
            savePosBtn.disabled = true;
            try {
                const res = await apiRequest(`/api/study/youtube/${encodeURIComponent(activeVideo.id)}/progress`, {
                    method: 'POST',
                    json: { last_position_sec: pos, watched_delta_sec: 0 },
                });
                renderActiveVideo(res.video);
                showToast(`Saved resume position at ${fmtTime(pos)}.`);
                await refresh();
            } catch (e) {
                showToast(e.message);
            } finally {
                savePosBtn.disabled = false;
            }
        });
    }

    if (saveClassBtn) {
        saveClassBtn.addEventListener('click', async () => {
            if (!activeVideo) return;
            saveClassBtn.disabled = true;
            try {
                const updates = { classification_status: 'confirmed' };
                if (assignSubject && assignSubject.value) updates.subject_id = Number(assignSubject.value);
                if (assignTopic && assignTopic.value) updates.topic_node_id = assignTopic.value;
                const res = await apiRequest(`/api/study/youtube/${encodeURIComponent(activeVideo.id)}`, {
                    method: 'PATCH',
                    json: updates,
                });
                renderActiveVideo(res.video);
                showToast('Academic location saved.');
                await refresh();
            } catch (e) {
                showToast(e.message);
            } finally {
                saveClassBtn.disabled = false;
            }
        });
    }

    if (markCompleteBtn) {
        markCompleteBtn.addEventListener('click', async () => {
            if (!activeVideo) return;
            markCompleteBtn.disabled = true;
            try {
                const res = await apiRequest(`/api/study/youtube/${encodeURIComponent(activeVideo.id)}`, {
                    method: 'PATCH',
                    json: { completion_status: 'completed' },
                });
                renderActiveVideo(res.video);
                showToast('Marked as completed.');
                await refresh();
            } catch (e) {
                showToast(e.message);
            } finally {
                markCompleteBtn.disabled = false;
            }
        });
    }

    if (summarizeBtn) {
        summarizeBtn.addEventListener('click', async () => {
            if (!activeVideo) return;
            summarizeBtn.disabled = true;
            summarizeBtn.textContent = 'Summarizing...';
            try {
                const res = await apiRequest(`/api/study/youtube/${encodeURIComponent(activeVideo.id)}/summarize`, { method: 'POST' });
                if (summaryBox) {
                    summaryBox.textContent = res.summary || '';
                    summaryBox.classList.remove('hidden');
                }
                showToast('Transcript summary ready.');
            } catch (e) {
                showToast(e.message);
            } finally {
                summarizeBtn.disabled = false;
                summarizeBtn.textContent = 'Summarize Transcript';
            }
        });
    }

    if (quizBtn) {
        quizBtn.addEventListener('click', async () => {
            if (!activeVideo) return;
            quizBtn.disabled = true;
            quizBtn.textContent = 'Generating...';
            try {
                await apiRequest(`/api/study/youtube/${encodeURIComponent(activeVideo.id)}/generate-quiz`, {
                    method: 'POST',
                    json: { num_questions: 3 },
                });
                showToast('Practice quiz created in Assessments tab.');
                if (onQuizGenerated) onQuizGenerated();
            } catch (e) {
                showToast(e.message);
            } finally {
                quizBtn.disabled = false;
                quizBtn.textContent = 'Generate Quiz';
            }
        });
    }

    if (noteForm) {
        noteForm.addEventListener('submit', async (ev) => {
            ev.preventDefault();
            if (!activeVideo) return;
            try {
                await apiRequest(`/api/study/youtube/${encodeURIComponent(activeVideo.id)}/notes`, {
                    method: 'POST',
                    json: {
                        timestamp_sec: Number(noteTs ? noteTs.value : 0) || 0,
                        content: noteText.value.trim(),
                    },
                });
                noteText.value = '';
                await loadVideo(activeVideo.id);
            } catch (e) {
                showToast(e.message);
            }
        });
    }

    refreshSelectors();
    refresh();
    return { refresh, refreshSelectors };
}
