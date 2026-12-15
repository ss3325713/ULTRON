/* Main ULTRON Persistent Mini Player Bar (cross-page state handoff & honest autoplay notice) */

import {
    YouTubeSyncQueue,
    broadcastYouTubeSync,
    getDeviceId,
    loadLocalPlayerState,
    saveLocalPlayerState,
    subscribeYouTubeSync,
} from './youtube_sync.js';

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
        : `${String(m).padStart(2, '0')}:${String(r).padStart(2, '0')}`;
}

let ytApiPromise = null;
function ensureYouTubeIframeApi() {
    if (window.YT && typeof window.YT.Player === 'function') {
        return Promise.resolve(window.YT);
    }
    if (ytApiPromise) return ytApiPromise;
    ytApiPromise = new Promise((resolve) => {
        const prev = window.onYouTubeIframeAPIReady;
        let done = false;
        const finish = (yt) => {
            if (done) return;
            done = true;
            resolve(yt || null);
        };
        window.onYouTubeIframeAPIReady = () => {
            if (typeof prev === 'function') { try { prev(); } catch (e) {} }
            finish(window.YT);
        };
        if (!document.querySelector('script[src*="youtube.com/iframe_api"]')) {
            const tag = document.createElement('script');
            tag.src = 'https://www.youtube.com/iframe_api';
            tag.async = true;
            tag.onerror = () => finish(null);
            document.head.appendChild(tag);
        }
        setTimeout(() => finish(window.YT && typeof window.YT.Player === 'function' ? window.YT : null), 4000);
    });
    return ytApiPromise;
}

export function initMainMiniPlayer() {
    const dock = document.getElementById('emw-yt-mini-dock');
    if (!dock) return;

    const titleEl = document.getElementById('emw-yt-mini-title');
    const statusEl = document.getElementById('emw-yt-mini-status');
    const hostWrap = document.getElementById('emw-yt-mini-video');
    const playBtn = document.getElementById('emw-yt-mini-play');
    const backBtn = document.getElementById('emw-yt-mini-back10');
    const fwdBtn = document.getElementById('emw-yt-mini-fwd10');
    const collapseBtn = document.getElementById('emw-yt-mini-collapse');
    const restoreLink = document.getElementById('emw-yt-mini-restore');
    const closeBtn = document.getElementById('emw-yt-mini-close');

    const syncQueue = new YouTubeSyncQueue();
    let currentState = null;
    let ytPlayer = null;
    let ready = false;
    let loadedVid = '';
    let collapsed = false;

    // Genuine wall-clock + segment tracking when active inside Main ULTRON mini-player
    let isPlaying = false;
    let playStartedMs = 0;
    let pendingWatchMs = 0;
    let segStartPos = null;
    let segLastPos = null;
    let completedSegs = [];
    let flushTimer = null;
    let tokenSeq = 0;

    function getCurrentSec() {
        if (ytPlayer && ready && typeof ytPlayer.getCurrentTime === 'function') {
            try {
                const t = Number(ytPlayer.getCurrentTime());
                if (Number.isFinite(t) && t >= 0) return Math.floor(t);
            } catch (e) {}
        }
        return Math.max(0, Math.floor(Number((currentState && currentState.position_sec) || 0)));
    }

    function stopClock() {
        if (isPlaying && playStartedMs > 0) {
            pendingWatchMs += Math.max(0, Date.now() - playStartedMs);
        }
        isPlaying = false;
        playStartedMs = 0;
        if (segStartPos !== null && segLastPos !== null && segLastPos > segStartPos) {
            completedSegs.push([segStartPos, segLastPos]);
        }
        segStartPos = null;
        segLastPos = null;
    }

    function samplePlayingSegment() {
        if (!isPlaying) return;
        const pos = getCurrentSec();
        if (segStartPos === null) {
            segStartPos = pos;
            segLastPos = pos;
            return;
        }
        if (Math.abs(pos - segLastPos) > 6) {
            if (segLastPos > segStartPos) completedSegs.push([segStartPos, segLastPos]);
            segStartPos = pos;
        }
        segLastPos = pos;
    }

    async function flushProgress() {
        if (!currentState || !currentState.video_record_id) return;
        samplePlayingSegment();
        if (isPlaying && playStartedMs > 0) {
            const now = Date.now();
            pendingWatchMs += Math.max(0, now - playStartedMs);
            playStartedMs = now;
        }
        const delta = Math.floor(pendingWatchMs / 1000);
        const segs = completedSegs.slice();
        if (segStartPos !== null && segLastPos !== null && segLastPos > segStartPos) {
            segs.push([segStartPos, segLastPos]);
            segStartPos = segLastPos;
        }
        completedSegs = [];
        if (delta <= 0 && !segs.length) return;
        pendingWatchMs = Math.max(0, pendingWatchMs - delta * 1000);

        tokenSeq += 1;
        const pos = getCurrentSec();
        let rate = 1.0;
        try { if (ytPlayer && ytPlayer.getPlaybackRate) rate = Number(ytPlayer.getPlaybackRate() || 1.0); } catch (e) {}
        const dur = ytPlayer && ytPlayer.getDuration ? Math.floor(Number(ytPlayer.getDuration() || 0)) : 0;

        await syncQueue.sendOrQueue({
            kind: 'progress',
            url: `/api/study/youtube/${encodeURIComponent(currentState.video_record_id)}/progress`,
            method: 'POST',
            json: {
                last_position_sec: pos,
                watched_delta_sec: delta,
                duration_sec: dur || undefined,
                watch_token: `mainmini:${currentState.video_record_id}:${tokenSeq}:${Date.now()}`,
                playback_rate: rate,
                segments: segs,
                position_updated_at: Date.now() / 1000,
                device_id: getDeviceId(),
            },
        }).catch(() => {});

        const updatedState = saveLocalPlayerState({
            ...currentState,
            position_sec: pos,
            playback_state: isPlaying ? 'playing' : 'paused',
        });
        currentState = updatedState;
        fetch('/api/study/youtube/player-state', {
            method: 'PUT',
            credentials: 'same-origin',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(updatedState),
        }).catch(() => {});
    }

    async function renderPlayer(state) {
        if (!state || !state.video_record_id || !state.video_id) {
            dock.classList.add('hidden');
            return;
        }
        currentState = state;
        dock.classList.remove('hidden');
        if (titleEl) titleEl.textContent = state.title || 'Lecture Mini Player';
        if (restoreLink) {
            restoreLink.href = `/study?tab=videos&video=${encodeURIComponent(state.video_record_id)}`;
        }
        const pos = Math.max(0, Math.floor(Number(state.position_sec || 0)));
        if (statusEl) {
            // Honest browser restriction handling across page loads
            statusEl.textContent = state.playback_state === 'playing'
                ? `Resumed state at ${fmtTime(pos)} — click Play if browser paused cross-page autoplay`
                : `Paused at ${fmtTime(pos)}`;
        }
        if (playBtn) {
            playBtn.innerHTML = isPlaying ? '<i class="fa-solid fa-pause"></i>' : '<i class="fa-solid fa-play"></i>';
        }

        const YT = await ensureYouTubeIframeApi();
        if (!YT || typeof YT.Player !== 'function') return;
        if (ytPlayer && ready && loadedVid === state.video_id) return;

        loadedVid = state.video_id;
        if (ytPlayer && typeof ytPlayer.destroy === 'function') {
            try { ytPlayer.destroy(); } catch (e) {}
        }
        hostWrap.innerHTML = '<div id="emw-yt-mini-iframe"></div>';
        ytPlayer = new YT.Player('emw-yt-mini-iframe', {
            videoId: state.video_id,
            playerVars: {
                enablejsapi: 1,
                rel: 0,
                modestbranding: 1,
                start: pos,
                origin: window.location.origin,
            },
            events: {
                onReady: (ev) => {
                    ready = true;
                    if (pos > 0 && ev.target.seekTo) {
                        try { ev.target.seekTo(pos, true); } catch (e) {}
                    }
                },
                onStateChange: (ev) => {
                    if (ev.data === YT.PlayerState.PLAYING) {
                        if (!isPlaying) {
                            isPlaying = true;
                            playStartedMs = Date.now();
                            samplePlayingSegment();
                        }
                        if (playBtn) playBtn.innerHTML = '<i class="fa-solid fa-pause"></i>';
                        if (statusEl) statusEl.textContent = `Playing · ${fmtTime(getCurrentSec())}`;
                        if (!flushTimer) flushTimer = setInterval(flushProgress, 10000);
                    } else {
                        stopClock();
                        if (playBtn) playBtn.innerHTML = '<i class="fa-solid fa-play"></i>';
                        if (statusEl) statusEl.textContent = `Paused at ${fmtTime(getCurrentSec())}`;
                        flushProgress();
                    }
                },
                onError: () => {
                    stopClock();
                    if (statusEl) statusEl.textContent = 'Playback unavailable or embedding restricted by video owner.';
                },
            },
        });
    }

    if (playBtn) {
        playBtn.addEventListener('click', () => {
            if (!ytPlayer || !ready) return;
            if (isPlaying) ytPlayer.pauseVideo();
            else ytPlayer.playVideo();
        });
    }
    if (backBtn) {
        backBtn.addEventListener('click', () => {
            if (!ytPlayer || !ready) return;
            const target = Math.max(0, getCurrentSec() - 10);
            samplePlayingSegment();
            segStartPos = target;
            segLastPos = target;
            ytPlayer.seekTo(target, true);
            if (statusEl) statusEl.textContent = `Seeked to ${fmtTime(target)}`;
        });
    }
    if (fwdBtn) {
        fwdBtn.addEventListener('click', () => {
            if (!ytPlayer || !ready) return;
            const target = Math.max(0, getCurrentSec() + 10);
            samplePlayingSegment();
            segStartPos = target;
            segLastPos = target;
            ytPlayer.seekTo(target, true);
            if (statusEl) statusEl.textContent = `Seeked to ${fmtTime(target)}`;
        });
    }
    if (collapseBtn) {
        collapseBtn.addEventListener('click', () => {
            collapsed = !collapsed;
            dock.classList.toggle('is-collapsed', collapsed);
            collapseBtn.title = collapsed ? 'Expand Mini Player' : 'Minimize Player';
        });
    }
    if (closeBtn) {
        closeBtn.addEventListener('click', () => {
            stopClock();
            flushProgress();
            if (ytPlayer && typeof ytPlayer.pauseVideo === 'function') {
                try { ytPlayer.pauseVideo(); } catch (e) {}
            }
            saveLocalPlayerState({ video_record_id: '', video_id: '', updated_at: Date.now() / 1000 });
            fetch('/api/study/youtube/player-state', {
                method: 'PUT',
                credentials: 'same-origin',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ video_record_id: '', video_id: '', position_sec: 0, playback_state: 'stopped', updated_at: Date.now() / 1000 }),
            }).catch(() => {});
            dock.classList.add('hidden');
        });
    }

    async function hydrateFromBackendOrLocal() {
        let local = loadLocalPlayerState();
        try {
            const resp = await fetch('/api/study/youtube/player-state', { credentials: 'same-origin' });
            if (resp.ok) {
                const body = await resp.json();
                const remote = body.player_state;
                if (remote && remote.video_record_id) {
                    if (!local || Number(remote.updated_at || 0) >= Number(local.updated_at || 0)) {
                        local = saveLocalPlayerState(remote);
                    }
                }
            }
        } catch (e) {}
        if (local && local.video_record_id && local.video_id) {
            renderPlayer(local);
        }
    }

    subscribeYouTubeSync((msg) => {
        if (msg && msg.type === 'player_state' && msg.state) {
            renderPlayer(msg.state);
        }
    });
    window.addEventListener('online', () => syncQueue.flushQueue());
    window.addEventListener('pagehide', () => {
        stopClock();
        flushProgress();
    });

    hydrateFromBackendOrLocal();
    syncQueue.flushQueue();
}
