/* Phase 8.1 / 9: YouTube Learning Integration Controller */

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

let ytApiPromise = null;

function ensureYouTubeIframeApi() {
    if (window.YT && typeof window.YT.Player === 'function') {
        return Promise.resolve(window.YT);
    }
    if (ytApiPromise) return ytApiPromise;
    ytApiPromise = new Promise((resolve) => {
        const prevReady = window.onYouTubeIframeAPIReady;
        let done = false;
        const finish = (yt) => {
            if (done) return;
            done = true;
            resolve(yt || null);
        };
        window.onYouTubeIframeAPIReady = () => {
            if (typeof prevReady === 'function') {
                try { prevReady(); } catch (e) {}
            }
            finish(window.YT);
        };
        if (!document.querySelector('script[src*="youtube.com/iframe_api"]')) {
            const tag = document.createElement('script');
            tag.src = 'https://www.youtube.com/iframe_api';
            tag.async = true;
            tag.onerror = () => finish(null);
            document.head.appendChild(tag);
        }
        setTimeout(() => {
            finish(window.YT && typeof window.YT.Player === 'function' ? window.YT : null);
        }, 4500);
    });
    return ytApiPromise;
}

export function initYouTubeController({ onQuizGenerated, onLibraryChanged } = {}) {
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
    const fallbackLink = document.getElementById('yt-fallback-link');
    const progressBadge = document.getElementById('yt-progress-badge');
    const watchedBadge = document.getElementById('yt-watched-badge');
    const availabilityBadge = document.getElementById('yt-availability-badge');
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
    const newTopicInput = document.getElementById('yt-new-topic-input');
    const saveClassBtn = document.getElementById('yt-save-class-btn');
    const summaryBox = document.getElementById('yt-summary-box');

    const noteForm = document.getElementById('yt-note-form');
    const noteTs = document.getElementById('yt-note-ts');
    const noteText = document.getElementById('yt-note-text');
    const notesList = document.getElementById('yt-notes-list');

    let activeVideo = null;
    let searchDebounce = null;
    let ytPlayer = null;
    let ytPlayerReady = false;
    let loadedYoutubeVideoId = '';

    // Real wall-clock playback tracker (ignores playbackRate and seek jumps)
    let isPlaying = false;
    let playSegmentStartedMs = 0;
    let pendingWatchMs = 0;
    let flushTimer = null;
    let watchTokenSeq = 0;
    let flushing = false;

    function stopTrackingClock() {
        if (isPlaying && playSegmentStartedMs > 0) {
            pendingWatchMs += Math.max(0, Date.now() - playSegmentStartedMs);
        }
        isPlaying = false;
        playSegmentStartedMs = 0;
    }

    function startTrackingClock() {
        if (!isPlaying) {
            isPlaying = true;
            playSegmentStartedMs = Date.now();
        }
    }

    function currentPlayerPositionSec() {
        if (ytPlayer && ytPlayerReady && typeof ytPlayer.getCurrentTime === 'function') {
            try {
                const t = Number(ytPlayer.getCurrentTime());
                if (Number.isFinite(t) && t >= 0) return Math.floor(t);
            } catch (e) {}
        }
        return Math.max(0, Math.floor(Number((posInput && posInput.value) || (activeVideo && activeVideo.last_position_sec) || 0)));
    }

    function currentPlayerDurationSec() {
        if (ytPlayer && ytPlayerReady && typeof ytPlayer.getDuration === 'function') {
            try {
                const d = Number(ytPlayer.getDuration());
                if (Number.isFinite(d) && d > 0) return Math.floor(d);
            } catch (e) {}
        }
        return Number((activeVideo && activeVideo.duration_sec) || 0) || undefined;
    }

    function updateProgressBadges(v) {
        if (!v) return;
        if (progressBadge) progressBadge.textContent = `${Math.round(v.progress_pct || 0)}% (${v.completion_status})`;
        if (watchedBadge) watchedBadge.textContent = `Actual watch: ${fmtTime(v.watched_sec || 0)}`;
        if (activeMeta) {
            activeMeta.textContent = `${v.channel_title || 'YouTube'} · ${v.duration_sec ? fmtTime(v.duration_sec) : 'Duration unknown'} · Watched ${fmtTime(v.watched_sec || 0)}`;
        }
    }

    async function flushWatchProgress({ keepalive = false, forcePos = false } = {}) {
        if (!activeVideo) return;
        if (flushing && !keepalive) return;

        if (isPlaying && playSegmentStartedMs > 0) {
            const now = Date.now();
            pendingWatchMs += Math.max(0, now - playSegmentStartedMs);
            playSegmentStartedMs = now;
        }

        const deltaSec = Math.floor(pendingWatchMs / 1000);
        if (deltaSec <= 0 && !forcePos) return;

        const consumedMs = deltaSec * 1000;
        pendingWatchMs = Math.max(0, pendingWatchMs - consumedMs);

        const posSec = currentPlayerPositionSec();
        const durSec = currentPlayerDurationSec();
        if (posInput && !posInput.matches(':focus')) posInput.value = String(posSec);
        if (noteTs && !noteTs.matches(':focus')) noteTs.value = String(posSec);

        watchTokenSeq += 1;
        const watchToken = `${activeVideo.id}:${watchTokenSeq}:${Date.now()}`;
        const url = `/api/study/youtube/${encodeURIComponent(activeVideo.id)}/progress`;
        const payload = {
            last_position_sec: posSec,
            watched_delta_sec: deltaSec,
            duration_sec: durSec,
            watch_token: watchToken,
        };

        if (keepalive) {
            try {
                fetch(url, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify(payload),
                    keepalive: true,
                }).catch(() => {});
            } catch (e) {}
            return;
        }

        flushing = true;
        try {
            const res = await apiRequest(url, { method: 'POST', json: payload });
            if (res && res.video && activeVideo && res.video.id === activeVideo.id) {
                activeVideo = res.video;
                updateProgressBadges(activeVideo);
                updateListItemMeta(activeVideo);
            }
        } catch (e) {
            // Re-credit unsent delta cleanly if request fails
            pendingWatchMs += consumedMs;
        } finally {
            flushing = false;
        }
    }

    function updateListItemMeta(v) {
        if (!videosList || !v) return;
        const row = videosList.querySelector(`[data-yt-id="${CSS.escape(v.id)}"] .mgmt-item-meta`);
        if (row) {
            row.textContent = `${v.channel_title || 'YouTube'} · ${Math.round(v.progress_pct || 0)}% · ${fmtTime(v.watched_sec || 0)} watched · ${v.completion_status}`;
        }
    }

    function startFlushHeartbeat() {
        if (flushTimer) clearInterval(flushTimer);
        flushTimer = setInterval(() => {
            if (isPlaying) {
                flushWatchProgress();
            }
        }, 10000);
    }

    function destroyYouTubePlayer() {
        stopTrackingClock();
        pendingWatchMs = 0;
        ytPlayerReady = false;
        loadedYoutubeVideoId = '';
        if (ytPlayer && typeof ytPlayer.destroy === 'function') {
            try { ytPlayer.destroy(); } catch (e) {}
        }
        ytPlayer = null;
        if (embedWrap && !document.getElementById('yt-player-host')) {
            const host = document.createElement('div');
            host.id = 'yt-player-host';
            host.style.cssText = 'position:absolute; top:0; left:0; width:100%; height:100%;';
            embedWrap.prepend(host);
        }
    }

    async function handlePlayerError(errCode) {
        stopTrackingClock();
        pendingWatchMs = 0;
        const unavailableCodes = new Set([100]);
        const availability = unavailableCodes.has(Number(errCode)) ? 'unavailable' : 'embed_restricted';
        showEmbedFallback(availability);
        if (activeVideo) {
            try {
                const res = await apiRequest(`/api/study/youtube/${encodeURIComponent(activeVideo.id)}`, {
                    method: 'PATCH',
                    json: { embed_allowed: false, availability_status: availability },
                });
                if (res && res.video) activeVideo = res.video;
            } catch (e) {}
        }
    }

    function showEmbedFallback(status = 'embed_restricted') {
        if (embedWrap) embedWrap.classList.add('hidden');
        if (embedFallback) {
            embedFallback.classList.remove('hidden');
            const url = (activeVideo && activeVideo.url) || '#';
            const msg = status === 'unavailable'
                ? 'This video appears unavailable, private, or deleted on YouTube.'
                : 'Embedding is restricted by the video owner.';
            embedFallback.innerHTML = `${esc(msg)} <a id="yt-fallback-link" href="${esc(url)}" target="_blank" rel="noopener" class="pill-btn btn-mini" style="margin-left:0.4rem;">Open on YouTube ↗</a>`;
        }
        if (openExternal) {
            openExternal.classList.remove('hidden');
            if (activeVideo) openExternal.href = activeVideo.url;
        }
        if (availabilityBadge) {
            availabilityBadge.textContent = status === 'unavailable' ? 'Status: Unavailable' : 'Embed: Restricted';
        }
    }

    async function mountOrLoadEmbed(v) {
        const startSec = Math.max(0, Math.floor(Number(v.last_position_sec || 0)));
        if (embedWrap) embedWrap.classList.remove('hidden');
        if (embedFallback) embedFallback.classList.add('hidden');
        if (openExternal) openExternal.classList.add('hidden');
        if (availabilityBadge) availabilityBadge.textContent = 'Embed: Ready';

        const YT = await ensureYouTubeIframeApi();
        if (!activeVideo || activeVideo.id !== v.id) return;

        if (YT && typeof YT.Player === 'function') {
            if (iframe) iframe.classList.add('hidden');
            if (ytPlayer && ytPlayerReady && loadedYoutubeVideoId === v.video_id && typeof ytPlayer.seekTo === 'function') {
                ytPlayer.seekTo(startSec, true);
                return;
            }
            if (ytPlayer && ytPlayerReady && typeof ytPlayer.cueVideoById === 'function') {
                loadedYoutubeVideoId = v.video_id;
                ytPlayer.cueVideoById({ videoId: v.video_id, startSeconds: startSec });
                return;
            }

            destroyYouTubePlayer();
            loadedYoutubeVideoId = v.video_id;
            const hostEl = document.getElementById('yt-player-host');
            if (!hostEl) return;

            ytPlayer = new YT.Player(hostEl, {
                videoId: v.video_id,
                playerVars: {
                    enablejsapi: 1,
                    rel: 0,
                    modestbranding: 1,
                    start: startSec,
                    origin: window.location.origin,
                },
                events: {
                    onReady: (ev) => {
                        ytPlayerReady = true;
                        if (startSec > 0 && ev.target && typeof ev.target.seekTo === 'function') {
                            try { ev.target.seekTo(startSec, true); } catch (e) {}
                        }
                    },
                    onStateChange: (ev) => {
                        const state = ev.data;
                        if (state === YT.PlayerState.PLAYING) {
                            startTrackingClock();
                            startFlushHeartbeat();
                        } else if (
                            state === YT.PlayerState.PAUSED ||
                            state === YT.PlayerState.BUFFERING ||
                            state === YT.PlayerState.ENDED ||
                            state === YT.PlayerState.CUED
                        ) {
                            stopTrackingClock();
                            flushWatchProgress({ forcePos: state === YT.PlayerState.PAUSED || state === YT.PlayerState.ENDED });
                        }
                    },
                    onError: (ev) => {
                        handlePlayerError(ev && ev.data);
                    },
                },
            });
        } else if (iframe) {
            // Fallback plain iframe if YouTube IFrame API JS cannot load (e.g. offline test env)
            iframe.classList.remove('hidden');
            iframe.src = `https://www.youtube.com/embed/${encodeURIComponent(v.video_id)}?enablejsapi=1&rel=0&start=${startSec}`;
        }
    }

    function seekPlayerTo(sec) {
        const s = Math.max(0, Math.floor(Number(sec || 0)));
        if (posInput) posInput.value = String(s);
        if (noteTs) noteTs.value = String(s);
        // Reset active play segment so seeking cannot count skipped video spans
        if (isPlaying) playSegmentStartedMs = Date.now();
        if (ytPlayer && ytPlayerReady && typeof ytPlayer.seekTo === 'function') {
            try { ytPlayer.seekTo(s, true); } catch (e) {}
        } else if (iframe && iframe.contentWindow) {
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
                        <div class="mgmt-item-meta">${esc(v.channel_title || 'YouTube')} · ${Math.round(v.progress_pct || 0)}% · ${esc(fmtTime(v.watched_sec || 0))} watched · ${esc(v.completion_status)}</div>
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
                            destroyYouTubePlayer();
                            activeVideo = null;
                            if (playerPanel) playerPanel.classList.add('hidden');
                            if (emptyBox) emptyBox.classList.remove('hidden');
                        }
                        showToast('Video removed.');
                        await refresh();
                        if (onLibraryChanged) onLibraryChanged();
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
        if (activeVideo && activeVideo.id !== id) {
            stopTrackingClock();
            await flushWatchProgress({ forcePos: true });
        }
        try {
            const res = await apiRequest(`/api/study/youtube/${encodeURIComponent(id)}`);
            renderActiveVideo(res.video, { reloadPlayer: true });
        } catch (e) {
            showToast(e.message);
        }
    }

    function renderActiveVideo(v, { reloadPlayer = false } = {}) {
        const switching = !activeVideo || activeVideo.id !== v.id || reloadPlayer;
        activeVideo = v;
        if (emptyBox) emptyBox.classList.add('hidden');
        if (playerPanel) playerPanel.classList.remove('hidden');
        if (activeTitle) activeTitle.textContent = v.title || 'YouTube Video';
        if (openExternal) openExternal.href = v.url;
        if (fallbackLink) fallbackLink.href = v.url;
        if (posInput) posInput.value = String(v.last_position_sec || 0);
        if (noteTs) noteTs.value = String(v.last_position_sec || 0);

        updateProgressBadges(v);

        if (v.embed_allowed && (v.availability_status || 'available') === 'available') {
            if (switching) mountOrLoadEmbed(v);
        } else {
            destroyYouTubePlayer();
            showEmbedFallback(v.availability_status || 'embed_restricted');
        }

        if (transcriptBadge) {
            const avail = v.transcript_status === 'available';
            transcriptBadge.textContent = avail ? 'Transcript: Available' : 'Transcript: Unavailable';
            if (summarizeBtn) {
                summarizeBtn.title = avail
                    ? 'Summarize accessible transcript'
                    : 'Transcript unavailable for this video';
            }
        }
        if (assignSubject) assignSubject.value = v.subject_id ? String(v.subject_id) : '';
        if (assignTopic) assignTopic.value = v.topic_node_id ? String(v.topic_node_id) : '';
        if (newTopicInput) {
            newTopicInput.value = (v.classification_status === 'needs_review' && v.suggested_new_topic)
                ? v.suggested_new_topic
                : '';
        }
        if (classMsg) {
            const pct = Math.round((v.classification_confidence || 0) * 100);
            const reasonText = v.classification_reason ? ` — ${v.classification_reason}` : '';
            classMsg.textContent = v.classification_status === 'needs_review'
                ? `Classification needs confirmation (${pct}% confidence)${reasonText}`
                : `Academic location confirmed (${pct}% confidence)${reasonText}`;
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
                if (onLibraryChanged) onLibraryChanged();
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
                watchTokenSeq += 1;
                const res = await apiRequest(`/api/study/youtube/${encodeURIComponent(activeVideo.id)}/progress`, {
                    method: 'POST',
                    json: {
                        last_position_sec: pos,
                        watched_delta_sec: 0,
                        duration_sec: currentPlayerDurationSec(),
                        watch_token: `${activeVideo.id}:manual:${watchTokenSeq}:${Date.now()}`,
                    },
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
                const newTitle = newTopicInput ? newTopicInput.value.trim() : '';
                if (newTitle) {
                    updates.new_topic_title = newTitle;
                } else if (assignTopic && assignTopic.value) {
                    updates.topic_node_id = assignTopic.value;
                }
                const res = await apiRequest(`/api/study/youtube/${encodeURIComponent(activeVideo.id)}`, {
                    method: 'PATCH',
                    json: updates,
                });
                await refreshSelectors();
                renderActiveVideo(res.video);
                showToast('Academic location saved.');
                await refresh();
                if (onLibraryChanged) onLibraryChanged();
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
                const ts = Number(noteTs ? noteTs.value : currentPlayerPositionSec()) || 0;
                await apiRequest(`/api/study/youtube/${encodeURIComponent(activeVideo.id)}/notes`, {
                    method: 'POST',
                    json: {
                        timestamp_sec: ts,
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

    window.addEventListener('pagehide', () => {
        stopTrackingClock();
        flushWatchProgress({ keepalive: true, forcePos: true });
    });

    refreshSelectors();
    refresh();
    return { refresh, refreshSelectors };
}
