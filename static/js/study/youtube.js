/* Phase 8.1 / 9: Complete YouTube Learning Workspace, Layouts & Zero-Reload Mini Player */

import { apiRequest, showToast } from './api.js';
import {
    YouTubeSyncQueue,
    broadcastYouTubeSync,
    getDeviceId,
    loadLocalPlayerState,
    saveLocalPlayerState,
    subscribeYouTubeSync,
} from './youtube_sync.js';

const LAYOUT_KEY = 'ultron_yt_layout_v1';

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

export function initYouTubeController({
    onQuizGenerated,
    onFlashcardsGenerated,
    onLibraryChanged,
    onNotesChanged,
    switchDeskTab,
} = {}) {
    const addForm = document.getElementById('yt-add-form');
    const addBtn = document.getElementById('yt-add-btn');
    const urlInput = document.getElementById('yt-url-input');
    const subjectSelect = document.getElementById('yt-subject-select');
    const subtopicInput = document.getElementById('yt-subtopic-input');
    const searchInput = document.getElementById('yt-search-input');
    const filterStatus = document.getElementById('yt-filter-status');
    const filterSubject = document.getElementById('yt-filter-subject');
    const syncBadge = document.getElementById('yt-sync-badge');
    const videosList = document.getElementById('yt-videos-list');

    const emptyBox = document.getElementById('yt-player-empty');
    const playerPanel = document.getElementById('yt-player-panel');
    const workspaceGrid = document.getElementById('yt-workspace-grid');
    const videoSlot = document.getElementById('yt-video-slot');
    const activeTitle = document.getElementById('yt-active-title');
    const activeMeta = document.getElementById('yt-active-meta');
    const hierarchyBreadcrumb = document.getElementById('yt-hierarchy-breadcrumb');
    const openExternal = document.getElementById('yt-open-external');
    const minimizeBtn = document.getElementById('yt-minimize-btn');

    const playerStage = document.getElementById('yt-player-stage');
    const embedWrap = document.getElementById('yt-embed-wrap');
    const iframe = document.getElementById('yt-iframe');
    const embedFallback = document.getElementById('yt-embed-fallback');
    const fallbackLink = document.getElementById('yt-fallback-link');

    const miniTitle = document.getElementById('yt-mini-title');
    const miniPlayBtn = document.getElementById('yt-mini-play');
    const miniBackBtn = document.getElementById('yt-mini-back10');
    const miniFwdBtn = document.getElementById('yt-mini-fwd10');
    const miniRestoreBtn = document.getElementById('yt-mini-restore');
    const miniCloseBtn = document.getElementById('yt-mini-close');

    const progressBadge = document.getElementById('yt-progress-badge');
    const watchedBadge = document.getElementById('yt-watched-badge');
    const availabilityBadge = document.getElementById('yt-availability-badge');
    const transcriptBadge = document.getElementById('yt-transcript-badge');
    const posInput = document.getElementById('yt-pos-input');
    const savePosBtn = document.getElementById('yt-save-pos-btn');
    const markCompleteBtn = document.getElementById('yt-mark-complete-btn');
    const materialsBtn = document.getElementById('yt-materials-btn');
    const summarizeBtn = document.getElementById('yt-summarize-btn');
    const flashcardsBtn = document.getElementById('yt-flashcards-btn');
    const quizBtn = document.getElementById('yt-quiz-btn');
    const chaptersBox = document.getElementById('yt-chapters-box');

    const classMsg = document.getElementById('yt-classification-msg');
    const assignGoal = document.getElementById('yt-assign-goal');
    const assignExam = document.getElementById('yt-assign-exam');
    const assignCourse = document.getElementById('yt-assign-course');
    const assignSubject = document.getElementById('yt-assign-subject');
    const assignChapter = document.getElementById('yt-assign-chapter');
    const assignTopic = document.getElementById('yt-assign-topic');
    const newTopicInput = document.getElementById('yt-new-topic-input');
    const editSubtopic = document.getElementById('yt-edit-subtopic');
    const saveClassBtn = document.getElementById('yt-save-class-btn');
    const classHistoryEl = document.getElementById('yt-classification-history');

    const summaryBox = document.getElementById('yt-summary-box');
    const conceptsList = document.getElementById('yt-concepts-list');
    const chapterNotesList = document.getElementById('yt-chapter-notes-list');
    const videoAnalyticsBox = document.getElementById('yt-video-analytics-box');

    const noteForm = document.getElementById('yt-note-form');
    const noteTs = document.getElementById('yt-note-ts');
    const captureTsBtn = document.getElementById('yt-capture-ts-btn');
    const noteText = document.getElementById('yt-note-text');
    const notesList = document.getElementById('yt-notes-list');

    const layoutBtns = Array.from(document.querySelectorAll('[data-yt-layout]'));
    const learnTabBtns = Array.from(document.querySelectorAll('[data-yt-panel-tab]'));
    const learnPanes = Array.from(document.querySelectorAll('[data-yt-pane]'));

    let activeVideo = null;
    let searchDebounce = null;
    let ytPlayer = null;
    let ytPlayerReady = false;
    let loadedYoutubeVideoId = '';
    let activeLayout = 'right';
    let currentDeskTab = 'focus';
    let manualMinimized = false;
    let miniDismissed = false;
    let allNodes = [];
    let geoRaf = 0;

    // 4-metric independent watch tracker
    let isPlaying = false;
    let playSegmentStartedMs = 0;
    let sessionWallStartedSec = 0;
    let pendingWatchMs = 0;
    let segStartPos = null;
    let segLastPos = null;
    let completedSegs = [];
    let seekCount = 0;
    let pauseCount = 0;
    let flushTimer = null;
    let watchTokenSeq = 0;
    let flushing = false;

    function updateSyncBadge({ pendingCount = 0, state = 'synced' } = {}) {
        if (!syncBadge) return;
        if (state === 'auth_required') {
            syncBadge.textContent = 'Auth Required';
            syncBadge.className = 'badge-soft badge-crimson';
        } else if (pendingCount > 0) {
            syncBadge.textContent = `Queued (${pendingCount})`;
            syncBadge.className = 'badge-soft badge-amber';
        } else if (state === 'syncing') {
            syncBadge.textContent = 'Syncing...';
            syncBadge.className = 'badge-soft badge-amber';
        } else {
            syncBadge.textContent = navigator.onLine === false ? 'Offline' : 'Synced';
            syncBadge.className = 'badge-soft';
        }
    }

    const syncQueue = new YouTubeSyncQueue({
        onStatusChange: updateSyncBadge,
        onSyncedItem: (item, data) => {
            if (data && data.video && activeVideo && data.video.id === activeVideo.id) {
                activeVideo = data.video;
                updateProgressBadges(activeVideo);
            }
            if (item && (item.kind === 'note_create' || item.kind === 'note_delete')) {
                if (activeVideo) loadVideo(activeVideo.id);
                if (onNotesChanged) onNotesChanged();
            }
            refresh();
        },
    });

    // ------------------------------------------------------------------
    // Zero-Reload Stage Positioning (Inline Slot <-> Persistent Mini Player)
    // ------------------------------------------------------------------
    function isModalOrDrawerOpen() {
        const cust = document.getElementById('emw-customize-drawer');
        const cmdk = document.getElementById('emw-cmdk-modal');
        const conf = document.getElementById('study-confirm-modal');
        return Boolean(
            (cust && !cust.classList.contains('hidden')) ||
            (cmdk && !cmdk.classList.contains('hidden')) ||
            (conf && !conf.classList.contains('hidden'))
        );
    }

    function updateStagePosition() {
        if (!playerStage) return;
        const hasPlayable = Boolean(
            activeVideo &&
            activeVideo.embed_allowed &&
            (activeVideo.availability_status || 'available') === 'available'
        );
        if (!hasPlayable || miniDismissed) {
            playerStage.classList.add('hidden');
            return;
        }

        const wantMini = manualMinimized || currentDeskTab !== 'videos';
        if (wantMini) {
            playerStage.classList.remove('hidden', 'yt-stage--inline');
            playerStage.classList.add('yt-stage--mini');
            playerStage.style.top = '';
            playerStage.style.left = '';
            playerStage.style.width = '';
            playerStage.style.height = '';
            return;
        }

        if (!videoSlot || isModalOrDrawerOpen()) {
            playerStage.classList.add('hidden');
            return;
        }

        const rect = videoSlot.getBoundingClientRect();
        if (rect.width < 40 || rect.height < 40 || rect.bottom < 0 || rect.top > window.innerHeight) {
            // Slot scrolled off-screen: collapse smoothly to Mini Player instead of disappearing
            playerStage.classList.remove('hidden', 'yt-stage--inline');
            playerStage.classList.add('yt-stage--mini');
            playerStage.style.top = '';
            playerStage.style.left = '';
            playerStage.style.width = '';
            playerStage.style.height = '';
            return;
        }

        playerStage.classList.remove('hidden', 'yt-stage--mini');
        playerStage.classList.add('yt-stage--inline');
        playerStage.style.top = `${Math.round(rect.top)}px`;
        playerStage.style.left = `${Math.round(rect.left)}px`;
        playerStage.style.width = `${Math.round(rect.width)}px`;
        playerStage.style.height = `${Math.round(rect.height)}px`;
    }

    function scheduleStagePosition() {
        if (geoRaf) cancelAnimationFrame(geoRaf);
        geoRaf = requestAnimationFrame(updateStagePosition);
    }

    if (videoSlot && typeof ResizeObserver !== 'undefined') {
        new ResizeObserver(scheduleStagePosition).observe(videoSlot);
    }
    window.addEventListener('resize', scheduleStagePosition);
    window.addEventListener('scroll', scheduleStagePosition, true);

    // ------------------------------------------------------------------
    // Layout Switcher (Right | Below | Theatre) with DB + localStorage Persist
    // ------------------------------------------------------------------
    function applyLayout(layoutName, { persist = false } = {}) {
        const clean = ['right', 'below', 'theatre'].includes(layoutName) ? layoutName : 'right';
        activeLayout = clean;
        if (workspaceGrid) {
            workspaceGrid.classList.remove('yt-layout-right', 'yt-layout-below', 'yt-layout-theatre');
            workspaceGrid.classList.add(`yt-layout-${clean}`);
        }
        layoutBtns.forEach((b) => b.classList.toggle('active', b.dataset.ytLayout === clean));
        try { localStorage.setItem(LAYOUT_KEY, clean); } catch (e) {}
        scheduleStagePosition();
        if (persist) {
            syncQueue.sendOrQueue({
                kind: 'prefs',
                url: '/api/study/preferences',
                method: 'PUT',
                json: { yt_player_layout: clean },
            }).catch(() => {});
        }
    }

    try {
        const savedLayout = localStorage.getItem(LAYOUT_KEY);
        if (savedLayout) applyLayout(savedLayout);
    } catch (e) {}

    layoutBtns.forEach((btn) => {
        btn.addEventListener('click', () => applyLayout(btn.dataset.ytLayout, { persist: true }));
    });

    function switchLearningTab(tabKey) {
        learnTabBtns.forEach((b) => b.classList.toggle('active', b.dataset.ytPanelTab === tabKey));
        learnPanes.forEach((p) => p.classList.toggle('hidden', p.dataset.ytPane !== tabKey));
        scheduleStagePosition();
    }
    learnTabBtns.forEach((b) => {
        b.addEventListener('click', () => switchLearningTab(b.dataset.ytPanelTab));
    });

    // ------------------------------------------------------------------
    // Watch Tracking Clock & Unique Segment Sampler
    // ------------------------------------------------------------------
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

    function currentPlaybackRate() {
        if (ytPlayer && ytPlayerReady && typeof ytPlayer.getPlaybackRate === 'function') {
            try {
                const r = Number(ytPlayer.getPlaybackRate());
                if (Number.isFinite(r) && r > 0) return r;
            } catch (e) {}
        }
        return 1.0;
    }

    function samplePlayingSegment() {
        if (!isPlaying) return;
        const pos = currentPlayerPositionSec();
        if (segStartPos === null) {
            segStartPos = pos;
            segLastPos = pos;
            return;
        }
        // If position jumped beyond normal continuous play delta, close prior segment and drop seek gap
        if (Math.abs(pos - segLastPos) > 6) {
            seekCount += 1;
            if (segLastPos > segStartPos) completedSegs.push([segStartPos, segLastPos]);
            segStartPos = pos;
        }
        segLastPos = pos;
        if (posInput && !posInput.matches(':focus')) posInput.value = String(pos);
        if (noteTs && !noteTs.matches(':focus')) noteTs.value = String(pos);
    }

    function startTrackingClock() {
        if (!isPlaying) {
            isPlaying = true;
            playSegmentStartedMs = Date.now();
            if (!sessionWallStartedSec) sessionWallStartedSec = Date.now() / 1000;
            samplePlayingSegment();
        }
        if (miniPlayBtn) miniPlayBtn.innerHTML = '<i class="fa-solid fa-pause"></i>';
    }

    function stopTrackingClock({ isPause = false } = {}) {
        if (isPlaying) {
            samplePlayingSegment();
            if (playSegmentStartedMs > 0) {
                pendingWatchMs += Math.max(0, Date.now() - playSegmentStartedMs);
            }
            if (isPause) pauseCount += 1;
        }
        isPlaying = false;
        playSegmentStartedMs = 0;
        if (segStartPos !== null && segLastPos !== null && segLastPos > segStartPos) {
            completedSegs.push([segStartPos, segLastPos]);
        }
        segStartPos = null;
        segLastPos = null;
        if (miniPlayBtn) miniPlayBtn.innerHTML = '<i class="fa-solid fa-play"></i>';
    }

    function syncCrossPagePlayerState(playbackStateOverride = null) {
        if (!activeVideo) return;
        const pos = currentPlayerPositionSec();
        const st = saveLocalPlayerState({
            video_record_id: activeVideo.id,
            video_id: activeVideo.video_id,
            title: activeVideo.title,
            url: activeVideo.url,
            position_sec: pos,
            playback_state: playbackStateOverride || (isPlaying ? 'playing' : 'paused'),
            minimized: manualMinimized || currentDeskTab !== 'videos',
            updated_at: Date.now() / 1000,
        });
        broadcastYouTubeSync({ type: 'player_state', state: st });
        fetch('/api/study/youtube/player-state', {
            method: 'PUT',
            credentials: 'same-origin',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(st),
        }).catch(() => {});
    }

    function updateProgressBadges(v) {
        if (!v) return;
        const cov = v.coverage_pct ?? v.progress_pct ?? 0;
        if (progressBadge) progressBadge.textContent = `${Math.round(cov)}% (${v.completion_status})`;
        if (watchedBadge) watchedBadge.textContent = fmtTime(v.watched_sec || 0);
        if (activeMeta) {
            activeMeta.textContent = `${v.channel_title || 'YouTube'} · ${v.duration_sec ? fmtTime(v.duration_sec) : 'Duration unknown'} · Actual ${fmtTime(v.watched_sec || 0)} · Unique ${Math.round(cov)}%`;
        }
    }

    function updateListItemMeta(v) {
        if (!videosList || !v) return;
        const row = videosList.querySelector(`[data-yt-id="${CSS.escape(v.id)}"] .mgmt-item-meta`);
        if (row) {
            const cov = Math.round(v.coverage_pct ?? v.progress_pct ?? 0);
            row.textContent = `${v.channel_title || 'YouTube'} · ${cov}% unique · ${fmtTime(v.watched_sec || 0)} watched · ${v.completion_status}`;
        }
    }

    async function flushWatchProgress({ keepalive = false, forcePos = false } = {}) {
        if (!activeVideo) return;
        if (flushing && !keepalive) return;

        samplePlayingSegment();
        if (isPlaying && playSegmentStartedMs > 0) {
            const now = Date.now();
            pendingWatchMs += Math.max(0, now - playSegmentStartedMs);
            playSegmentStartedMs = now;
        }

        const deltaSec = Math.floor(pendingWatchMs / 1000);
        const segsToSend = completedSegs.slice();
        if (segStartPos !== null && segLastPos !== null && segLastPos > segStartPos) {
            segsToSend.push([segStartPos, segLastPos]);
            segStartPos = segLastPos;
        }
        if (deltaSec <= 0 && !segsToSend.length && !forcePos) return;

        completedSegs = [];
        const consumedMs = deltaSec * 1000;
        pendingWatchMs = Math.max(0, pendingWatchMs - consumedMs);

        const posSec = currentPlayerPositionSec();
        const durSec = currentPlayerDurationSec();
        const rate = currentPlaybackRate();
        const nowEpoch = Date.now() / 1000;

        watchTokenSeq += 1;
        const watchToken = `${activeVideo.id}:${watchTokenSeq}:${Date.now()}`;
        const url = `/api/study/youtube/${encodeURIComponent(activeVideo.id)}/progress`;
        const payload = {
            last_position_sec: posSec,
            watched_delta_sec: deltaSec,
            duration_sec: durSec,
            watch_token: watchToken,
            playback_rate: rate,
            segments: segsToSend,
            position_updated_at: nowEpoch,
            started_at: sessionWallStartedSec || Math.max(0, nowEpoch - deltaSec),
            ended_at: nowEpoch,
            device_id: getDeviceId(),
            seek_count: seekCount,
            pause_count: pauseCount,
        };
        seekCount = 0;
        pauseCount = 0;
        sessionWallStartedSec = isPlaying ? nowEpoch : 0;

        syncCrossPagePlayerState();

        if (keepalive) {
            try {
                fetch(url, {
                    method: 'POST',
                    credentials: 'same-origin',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify(payload),
                    keepalive: true,
                }).catch(() => {});
            } catch (e) {}
            return;
        }

        flushing = true;
        try {
            const res = await syncQueue.sendOrQueue({
                kind: 'progress',
                url,
                method: 'POST',
                json: payload,
            });
            if (!res.queued && res.data && res.data.video && activeVideo && res.data.video.id === activeVideo.id) {
                activeVideo = res.data.video;
                updateProgressBadges(activeVideo);
                updateListItemMeta(activeVideo);
                loadVideoAnalytics(activeVideo.id);
            }
        } catch (e) {
            pendingWatchMs += consumedMs;
        } finally {
            flushing = false;
        }
    }

    function startFlushHeartbeat() {
        if (flushTimer) clearInterval(flushTimer);
        flushTimer = setInterval(() => {
            if (isPlaying) {
                samplePlayingSegment();
                flushWatchProgress();
            }
        }, 5000);
    }

    function destroyYouTubePlayer() {
        stopTrackingClock();
        pendingWatchMs = 0;
        completedSegs = [];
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
        scheduleStagePosition();
    }

    function showEmbedFallback(status = 'embed_restricted') {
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
            availabilityBadge.textContent = status === 'unavailable' ? 'Unavailable' : 'Restricted';
        }
        scheduleStagePosition();
    }

    async function handlePlayerError(errCode) {
        stopTrackingClock();
        pendingWatchMs = 0;
        const availability = Number(errCode) === 100 ? 'unavailable' : 'embed_restricted';
        if (activeVideo) {
            activeVideo.embed_allowed = false;
            activeVideo.availability_status = availability;
        }
        showEmbedFallback(availability);
        if (activeVideo) {
            syncQueue.sendOrQueue({
                kind: 'classify',
                url: `/api/study/youtube/${encodeURIComponent(activeVideo.id)}`,
                method: 'PATCH',
                json: { embed_allowed: false, availability_status: availability },
            }).catch(() => {});
        }
    }

    async function mountOrLoadEmbed(v) {
        const startSec = Math.max(0, Math.floor(Number(v.last_position_sec || 0)));
        if (embedFallback) embedFallback.classList.add('hidden');
        if (openExternal) openExternal.classList.add('hidden');
        if (availabilityBadge) availabilityBadge.textContent = 'Ready';
        if (miniTitle) miniTitle.textContent = v.title || 'YouTube Lecture';

        miniDismissed = false;
        scheduleStagePosition();

        const YT = await ensureYouTubeIframeApi();
        if (!activeVideo || activeVideo.id !== v.id) return;

        if (YT && typeof YT.Player === 'function') {
            if (iframe) iframe.classList.add('hidden');
            if (ytPlayer && loadedYoutubeVideoId === v.video_id) {
                if (ytPlayerReady && typeof ytPlayer.seekTo === 'function' && startSec > 0) {
                    const cur = currentPlayerPositionSec();
                    if (Math.abs(cur - startSec) > 3) ytPlayer.seekTo(startSec, true);
                }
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
                        scheduleStagePosition();
                    },
                    onStateChange: (ev) => {
                        const state = ev.data;
                        if (state === YT.PlayerState.PLAYING) {
                            startTrackingClock();
                            startFlushHeartbeat();
                            syncCrossPagePlayerState('playing');
                        } else if (
                            state === YT.PlayerState.PAUSED ||
                            state === YT.PlayerState.BUFFERING ||
                            state === YT.PlayerState.ENDED ||
                            state === YT.PlayerState.CUED
                        ) {
                            stopTrackingClock({ isPause: state === YT.PlayerState.PAUSED });
                            flushWatchProgress({ forcePos: state === YT.PlayerState.PAUSED || state === YT.PlayerState.ENDED });
                            syncCrossPagePlayerState(state === YT.PlayerState.ENDED ? 'ended' : 'paused');
                        }
                    },
                    onError: (ev) => {
                        handlePlayerError(ev && ev.data);
                    },
                },
            });
        } else if (iframe) {
            iframe.classList.remove('hidden');
            iframe.src = `https://www.youtube.com/embed/${encodeURIComponent(v.video_id)}?enablejsapi=1&rel=0&start=${startSec}`;
        }
    }

    function seekPlayerTo(sec) {
        const s = Math.max(0, Math.floor(Number(sec || 0)));
        if (posInput) posInput.value = String(s);
        if (noteTs) noteTs.value = String(s);
        if (isPlaying) {
            samplePlayingSegment();
            if (segLastPos !== null && segStartPos !== null && segLastPos > segStartPos) {
                completedSegs.push([segStartPos, segLastPos]);
            }
            segStartPos = s;
            segLastPos = s;
            seekCount += 1;
            playSegmentStartedMs = Date.now();
        }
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

    // ------------------------------------------------------------------
    // Selectors, Materials, Notes & Analytics Loaders
    // ------------------------------------------------------------------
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
            const goalOpts = goals.map((g) => `<option value="${esc(g.id)}">${esc(g.title)}</option>`).join('');
            if (assignGoal) assignGoal.innerHTML = `<option value="">Goal (Optional)</option>${goalOpts}`;

            const nodeLists = await Promise.all(
                goals.slice(0, 8).map((g) => apiRequest(`/api/study/academic/goals/${encodeURIComponent(g.id)}/nodes`).catch(() => []))
            );
            allNodes = nodeLists.flatMap((nl) => (Array.isArray(nl) ? nl : (nl.nodes || [])));

            const fillNodeSel = (sel, types, emptyLabel) => {
                if (!sel) return;
                const matches = allNodes.filter((n) => types.includes((n.node_type || '').toLowerCase()));
                const opts = matches.map((n) => `<option value="${esc(n.id)}">${esc(n.title)}</option>`).join('');
                sel.innerHTML = `<option value="">${emptyLabel}</option>${opts}`;
            };
            fillNodeSel(assignExam, ['exam'], 'Exam Node (Optional)');
            fillNodeSel(assignCourse, ['course'], 'Course Node (Optional)');
            fillNodeSel(assignChapter, ['chapter'], 'Chapter Node');
            fillNodeSel(assignTopic, ['topic', 'concept'], 'Topic Node');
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
            videosList.innerHTML = videos.map((v) => {
                const cov = Math.round(v.coverage_pct ?? v.progress_pct ?? 0);
                const lbl = v.hierarchy_labels || {};
                const pathTip = lbl.topic_title || lbl.subject_name || v.subtopic_text || '';
                return `
                    <div class="mgmt-item" data-yt-id="${esc(v.id)}">
                        <div class="mgmt-item-main" style="cursor:pointer;" data-yt-open="${esc(v.id)}">
                            <div class="mgmt-item-title">${esc(v.title)}</div>
                            <div class="mgmt-item-meta">${esc(v.channel_title || 'YouTube')}${pathTip ? ` · ${esc(pathTip)}` : ''} · ${cov}% unique · ${esc(fmtTime(v.watched_sec || 0))} watched · ${esc(v.completion_status)}</div>
                        </div>
                        <button type="button" class="btn-secondary btn-mini" data-yt-del="${esc(v.id)}">Delete</button>
                    </div>
                `;
            }).join('');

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
                        if (onNotesChanged) onNotesChanged();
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

    async function loadVideoAnalytics(videoRecordId) {
        if (!videoAnalyticsBox || !videoRecordId) return;
        try {
            const data = await apiRequest(`/api/study/youtube/analytics?days=30&video_record_id=${encodeURIComponent(videoRecordId)}`);
            const reps = data.repeated_sections || [];
            const sess = data.recent_sessions || [];
            const repHtml = reps.length
                ? reps.map((r) => `<div class="mgmt-item"><div class="mgmt-item-main"><div class="mgmt-item-title">Rewatched ${esc(r.label)}</div><div class="mgmt-item-meta">${r.rewatch_count} sessions touched this segment</div></div></div>`).join('')
                : '<div class="mgmt-empty">No repeated segments detected yet.</div>';
            const sessHtml = sess.length
                ? sess.slice(0, 6).map((s) => `<div class="mgmt-item"><div class="mgmt-item-main"><div class="mgmt-item-title">${fmtTime(s.actual_watched_sec)} real · +${fmtTime(s.unique_covered_sec)} new (${s.playback_rate}x)</div><div class="mgmt-item-meta">Seeks: ${s.seek_count} · Pauses: ${s.pause_count}</div></div></div>`).join('')
                : '<div class="mgmt-empty">No watch sessions recorded yet.</div>';
            videoAnalyticsBox.innerHTML = `
                <div class="desk-subcard-title" style="font-size:0.8rem;">Repeated Sections (Hotspots)</div>
                ${repHtml}
                <div class="desk-subcard-title" style="font-size:0.8rem; margin-top:0.4rem;">Recent Watch Sessions</div>
                ${sessHtml}
            `;
        } catch (e) {}
    }

    async function loadVideo(id, seekSec = null, { forceReload = false } = {}) {
        const sameVideo = Boolean(activeVideo && activeVideo.id === id);
        if (activeVideo && !sameVideo) {
            stopTrackingClock();
            await flushWatchProgress({ forcePos: true });
        }
        try {
            const res = await apiRequest(`/api/study/youtube/${encodeURIComponent(id)}`);
            renderActiveVideo(res.video, { reloadPlayer: forceReload || !sameVideo });
            if (seekSec !== null && Number.isFinite(Number(seekSec))) {
                setTimeout(() => seekPlayerTo(Number(seekSec)), 350);
            }
            loadVideoAnalytics(id);
        } catch (e) {
            showToast(e.message);
        }
    }

    function renderMaterials(v) {
        if (summaryBox) {
            if (v.ai_summary) {
                summaryBox.textContent = v.ai_summary;
                summaryBox.classList.remove('hidden');
            } else {
                summaryBox.classList.add('hidden');
            }
        }
        if (conceptsList) {
            const concepts = v.concepts || [];
            conceptsList.innerHTML = concepts.length
                ? concepts.map((c) => `
                    <div class="mgmt-item">
                        <div class="mgmt-item-main">
                            <div class="mgmt-item-title">
                                ${c.timestamp_sec !== null && c.timestamp_sec !== undefined ? `<button type="button" class="preset-chip" style="padding:0.1rem 0.4rem; margin-right:0.35rem;" data-yt-seek="${Number(c.timestamp_sec)}">[${esc(fmtTime(c.timestamp_sec))}]</button>` : ''}
                                ${esc(c.title)}
                                <span class="yt-source-tag ${c.source_type === 'ai_explanation' ? 'is-ai' : 'is-source'}">${c.source_type === 'ai_explanation' ? 'AI' : 'Source'}</span>
                            </div>
                            <div class="mgmt-item-meta">${esc(c.explanation)}</div>
                        </div>
                    </div>
                `).join('')
                : '<div class="mgmt-empty">Click Auto-Prepare Materials to extract concepts from accessible chapters or transcript.</div>';
            conceptsList.querySelectorAll('[data-yt-seek]').forEach((b) => {
                b.addEventListener('click', () => seekPlayerTo(Number(b.dataset.ytSeek || 0)));
            });
        }
        if (chapterNotesList) {
            const cnotes = v.chapter_notes || [];
            chapterNotesList.innerHTML = cnotes.length
                ? cnotes.map((cn) => `
                    <div class="mgmt-item">
                        <div class="mgmt-item-main">
                            <div class="mgmt-item-title">
                                <button type="button" class="preset-chip" style="padding:0.1rem 0.4rem; margin-right:0.35rem;" data-yt-seek="${Number(cn.timestamp_sec || 0)}">[${esc(fmtTime(cn.timestamp_sec || 0))}]</button>
                                ${esc(cn.chapter_title)}
                            </div>
                            <div class="mgmt-item-meta">${esc(cn.notes)}</div>
                        </div>
                    </div>
                `).join('')
                : '';
            chapterNotesList.querySelectorAll('[data-yt-seek]').forEach((b) => {
                b.addEventListener('click', () => seekPlayerTo(Number(b.dataset.ytSeek || 0)));
            });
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

        const lbl = v.hierarchy_labels || {};
        const crumbs = [lbl.goal_title, lbl.exam_title, lbl.course_title, lbl.subject_name, lbl.chapter_title, lbl.topic_title, v.subtopic_text].filter(Boolean);
        if (hierarchyBreadcrumb) {
            hierarchyBreadcrumb.textContent = crumbs.length ? `Path: ${crumbs.join(' › ')}` : 'Unclassified — review Hierarchy tab';
        }

        updateProgressBadges(v);

        if (v.embed_allowed && (v.availability_status || 'available') === 'available') {
            if (switching) mountOrLoadEmbed(v);
        } else {
            destroyYouTubePlayer();
            showEmbedFallback(v.availability_status || 'embed_restricted');
        }

        if (transcriptBadge) {
            const avail = v.transcript_status === 'available';
            transcriptBadge.textContent = avail ? 'Available' : 'Unavailable';
            if (summarizeBtn) {
                summarizeBtn.title = avail
                    ? 'Summarize accessible transcript'
                    : 'Transcript unavailable for this video';
            }
        }
        if (assignGoal) assignGoal.value = v.goal_id || '';
        if (assignExam) assignExam.value = v.exam_node_id || '';
        if (assignCourse) assignCourse.value = v.course_node_id || '';
        if (assignSubject) assignSubject.value = v.subject_id ? String(v.subject_id) : '';
        if (assignChapter) assignChapter.value = v.chapter_node_id || '';
        if (assignTopic) assignTopic.value = v.topic_node_id || '';
        if (editSubtopic) editSubtopic.value = v.subtopic_text || '';
        if (newTopicInput) {
            newTopicInput.value = (v.classification_status === 'needs_review' && v.suggested_new_topic)
                ? v.suggested_new_topic
                : '';
        }
        if (classMsg) {
            const pct = Math.round((v.classification_confidence || 0) * 100);
            const reasonText = v.classification_reason ? ` — ${v.classification_reason}` : '';
            classMsg.textContent = v.classification_status === 'needs_review'
                ? `Auto-classification needs confirmation (${pct}%)${reasonText}`
                : `Hierarchy confirmed (${pct}% · ${v.classification_source || 'auto'})${reasonText}`;
        }
        if (classHistoryEl) {
            const hist = (v.classification_history || []).slice().reverse().slice(0, 6);
            classHistoryEl.innerHTML = hist.length
                ? hist.map((h) => `<div class="mgmt-item"><div class="mgmt-item-main"><div class="mgmt-item-meta">${esc(h.source)} · ${esc(h.reason || '')}</div></div></div>`).join('')
                : '';
        }

        renderMaterials(v);
        renderChapters(v.chapters || []);
        renderNotes(v.notes || []);
        scheduleStagePosition();
    }

    function renderChapters(chapters) {
        if (!chaptersBox) return;
        if (!chapters.length) {
            chaptersBox.innerHTML = '<div class="mgmt-empty">No chapter markers listed in video description.</div>';
            return;
        }
        chaptersBox.innerHTML = chapters.slice(0, 25).map((ch) => `
            <button type="button" class="mgmt-item" style="text-align:left; width:100%; cursor:pointer;" data-yt-chap="${Number(ch.timestamp_sec || 0)}">
                <span class="preset-chip" style="padding:0.12rem 0.45rem; margin-right:0.45rem;">${esc(fmtTime(ch.timestamp_sec))}</span>
                <span class="mgmt-item-title">${esc(ch.title)}</span>
            </button>
        `).join('');
        chaptersBox.querySelectorAll('[data-yt-chap]').forEach((btn) => {
            btn.addEventListener('click', () => seekPlayerTo(Number(btn.dataset.ytChap || 0)));
        });
    }

    function renderNotes(notes) {
        if (!notesList) return;
        if (!notes.length) {
            notesList.innerHTML = '<div class="mgmt-empty">No timestamped notes yet. Capture a live moment while watching.</div>';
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
                    if (onNotesChanged) onNotesChanged();
                } catch (e) {
                    showToast(e.message);
                }
            });
        });
    }

    // ------------------------------------------------------------------
    // Controls & Event Listeners
    // ------------------------------------------------------------------
    if (minimizeBtn) {
        minimizeBtn.addEventListener('click', () => {
            if (!activeVideo || !activeVideo.embed_allowed) {
                showToast('Mini player is available only for embeddable videos.');
                return;
            }
            manualMinimized = !manualMinimized;
            minimizeBtn.innerHTML = manualMinimized
                ? '<i class="fa-solid fa-expand"></i> Dock Inline'
                : '<i class="fa-solid fa-compress"></i> Mini Player';
            scheduleStagePosition();
            syncCrossPagePlayerState();
        });
    }
    if (miniRestoreBtn) {
        miniRestoreBtn.addEventListener('click', () => {
            manualMinimized = false;
            if (minimizeBtn) minimizeBtn.innerHTML = '<i class="fa-solid fa-compress"></i> Mini Player';
            if (switchDeskTab) switchDeskTab('videos');
            scheduleStagePosition();
        });
    }
    if (miniPlayBtn) {
        miniPlayBtn.addEventListener('click', () => {
            if (!ytPlayer || !ytPlayerReady) return;
            if (isPlaying) ytPlayer.pauseVideo();
            else ytPlayer.playVideo();
        });
    }
    if (miniBackBtn) {
        miniBackBtn.addEventListener('click', () => seekPlayerTo(Math.max(0, currentPlayerPositionSec() - 10)));
    }
    if (miniFwdBtn) {
        miniFwdBtn.addEventListener('click', () => seekPlayerTo(currentPlayerPositionSec() + 10));
    }
    if (miniCloseBtn) {
        miniCloseBtn.addEventListener('click', () => {
            stopTrackingClock({ isPause: true });
            flushWatchProgress({ forcePos: true });
            if (ytPlayer && typeof ytPlayer.pauseVideo === 'function') {
                try { ytPlayer.pauseVideo(); } catch (e) {}
            }
            miniDismissed = true;
            manualMinimized = false;
            scheduleStagePosition();
        });
    }

    if (captureTsBtn) {
        captureTsBtn.addEventListener('click', () => {
            const pos = currentPlayerPositionSec();
            if (noteTs) noteTs.value = String(pos);
            if (noteText) noteText.focus();
            showToast(`Captured ${fmtTime(pos)}`);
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
                showToast(res.already_saved ? 'Opened existing canonical video record.' : 'Video analyzed & organized!');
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
                const res = await syncQueue.sendOrQueue({
                    kind: 'progress',
                    url: `/api/study/youtube/${encodeURIComponent(activeVideo.id)}/progress`,
                    method: 'POST',
                    json: {
                        last_position_sec: pos,
                        watched_delta_sec: 0,
                        duration_sec: currentPlayerDurationSec(),
                        watch_token: `${activeVideo.id}:manual:${watchTokenSeq}:${Date.now()}`,
                        position_updated_at: Date.now() / 1000,
                        device_id: getDeviceId(),
                    },
                });
                if (!res.queued && res.data && res.data.video) renderActiveVideo(res.data.video);
                showToast(res.queued ? 'Queued resume position offline.' : `Saved resume position at ${fmtTime(pos)}.`);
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
                if (assignGoal) updates.goal_id = assignGoal.value || '';
                if (assignExam) updates.exam_node_id = assignExam.value || '';
                if (assignCourse) updates.course_node_id = assignCourse.value || '';
                if (assignSubject && assignSubject.value) updates.subject_id = Number(assignSubject.value);
                if (assignChapter) updates.chapter_node_id = assignChapter.value || '';
                const newTitle = newTopicInput ? newTopicInput.value.trim() : '';
                if (newTitle) {
                    updates.new_topic_title = newTitle;
                } else if (assignTopic) {
                    updates.topic_node_id = assignTopic.value || '';
                }
                if (editSubtopic) updates.subtopic_text = editSubtopic.value.trim();

                const res = await syncQueue.sendOrQueue({
                    kind: 'classify',
                    url: `/api/study/youtube/${encodeURIComponent(activeVideo.id)}`,
                    method: 'PATCH',
                    json: updates,
                });
                await refreshSelectors();
                if (!res.queued && res.data && res.data.video) renderActiveVideo(res.data.video);
                showToast(res.queued ? 'Queued classification update offline.' : 'Classification saved across all ULTRON views.');
                await refresh();
                if (onLibraryChanged) onLibraryChanged();
                if (onNotesChanged) onNotesChanged();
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

    if (materialsBtn) {
        materialsBtn.addEventListener('click', async () => {
            if (!activeVideo) return;
            materialsBtn.disabled = true;
            materialsBtn.textContent = 'Preparing...';
            try {
                const res = await apiRequest(`/api/study/youtube/${encodeURIComponent(activeVideo.id)}/generate-materials`, {
                    method: 'POST',
                    json: { generate_cards: false },
                });
                if (res.video) renderActiveVideo(res.video);
                showToast('Learning materials synced to Knowledge Library.');
                if (onLibraryChanged) onLibraryChanged();
            } catch (e) {
                showToast(e.message);
            } finally {
                materialsBtn.disabled = false;
                materialsBtn.textContent = 'Auto-Prepare Materials';
            }
        });
    }

    if (flashcardsBtn) {
        flashcardsBtn.addEventListener('click', async () => {
            if (!activeVideo) return;
            flashcardsBtn.disabled = true;
            flashcardsBtn.textContent = 'Creating...';
            try {
                const res = await apiRequest(`/api/study/youtube/${encodeURIComponent(activeVideo.id)}/generate-flashcards`, {
                    method: 'POST',
                    json: { count: 4 },
                });
                showToast(`Created ${res.count || 0} flashcards in Flashcards deck.`);
                if (onFlashcardsGenerated) onFlashcardsGenerated();
            } catch (e) {
                showToast(e.message);
            } finally {
                flashcardsBtn.disabled = false;
                flashcardsBtn.textContent = 'Create Flashcards';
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
                activeVideo.ai_summary = res.summary || '';
                if (res.concepts) activeVideo.concepts = res.concepts;
                if (res.chapter_notes) activeVideo.chapter_notes = res.chapter_notes;
                renderMaterials(activeVideo);
                showToast('Transcript summary synced to Library.');
                if (onLibraryChanged) onLibraryChanged();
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
            const content = noteText.value.trim();
            if (!content) return;
            const ts = Math.max(0, Math.floor(Number(noteTs ? noteTs.value : currentPlayerPositionSec()) || 0));
            const clientNoteId = `${activeVideo.id}:n:${Date.now()}:${Math.random().toString(36).slice(2, 7)}`;
            try {
                const res = await syncQueue.sendOrQueue({
                    kind: 'note_create',
                    url: `/api/study/youtube/${encodeURIComponent(activeVideo.id)}/notes`,
                    method: 'POST',
                    json: {
                        timestamp_sec: ts,
                        content,
                        client_note_id: clientNoteId,
                    },
                });
                noteText.value = '';
                if (res.queued) {
                    showToast('Note saved offline — will sync automatically.');
                } else {
                    await loadVideo(activeVideo.id);
                    if (onLibraryChanged) onLibraryChanged();
                    if (onNotesChanged) onNotesChanged();
                }
            } catch (e) {
                showToast(e.message);
            }
        });
    }

    function applyPrefs(prefs) {
        if (prefs && prefs.yt_player_layout) {
            applyLayout(prefs.yt_player_layout, { persist: false });
        }
    }

    function onTabChanged(tabId) {
        currentDeskTab = tabId || 'focus';
        scheduleStagePosition();
        if (activeVideo && activeVideo.embed_allowed) {
            syncCrossPagePlayerState();
        }
    }

    async function flushOfflineQueue() {
        return syncQueue.flushQueue();
    }

    subscribeYouTubeSync((msg) => {
        if (msg && msg.type === 'queue_flushed') {
            refresh();
            if (activeVideo) loadVideo(activeVideo.id);
        }
    });
    window.addEventListener('online', () => flushOfflineQueue());
    window.addEventListener('pagehide', () => {
        stopTrackingClock();
        flushWatchProgress({ keepalive: true, forcePos: true });
    });

    // Expose safe read-only & mini-player diagnostics hook
    window.__ultronYouTube = {
        getState: () => ({
            activeVideoId: activeVideo ? activeVideo.id : null,
            layout: activeLayout,
            currentDeskTab,
            stageMode: playerStage ? (playerStage.classList.contains('yt-stage--mini') ? 'mini' : 'inline') : 'none',
            isPlaying,
        }),
        openVideo: loadVideo,
        flushOfflineQueue,
        syncQueue,
    };

    refreshSelectors();
    refresh();
    flushOfflineQueue();

    // Auto-open specific video if navigated via ?tab=videos&video=<id>
    try {
        const sp = new URLSearchParams(window.location.search);
        const vidParam = sp.get('video');
        if (vidParam) {
            loadVideo(vidParam);
        } else {
            const localSt = loadLocalPlayerState();
            if (localSt && localSt.video_record_id && sp.get('tab') === 'videos') {
                loadVideo(localSt.video_record_id);
            }
        }
    } catch (e) {}

    return {
        refresh,
        refreshSelectors,
        applyPrefs,
        onTabChanged,
        openVideo: loadVideo,
        flushOfflineQueue,
    };
}
