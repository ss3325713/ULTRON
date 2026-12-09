/* ULTRON Study Space Bootstrap, WebSocket Sync & Keyboard Coordinator */

import { apiRequest, loadCachedDashboard, saveCachedDashboard } from './api.js';
import { initFullscreenController } from './fullscreen.js';
import { initBackgroundController } from './backgrounds.js';
import { initAmbientController } from './ambient.js';
import { initTimersController } from './timers.js';

let ws = null;
let wsReconnectDelay = 1500;
let wsReconnectTimer = null;

function setSocketStatus(mode) {
    const dot = document.getElementById('study-ws-dot');
    const lbl = document.getElementById('study-ws-label');
    if (dot) {
        dot.className = 'status-dot' + (mode === 'offline' ? ' offline' : mode === 'reconnecting' ? ' reconnecting' : '');
    }
    if (lbl) {
        lbl.textContent = mode === 'online' ? 'Online' : mode === 'offline' ? 'Offline' : 'Reconnecting...';
    }
}

function updateOverviewHUD(overview) {
    if (!overview) return;
    const mergedEl = document.getElementById('today-merged-text');
    const goalEl = document.getElementById('today-goal-text');
    const fillEl = document.getElementById('today-goal-fill');
    const streakEl = document.getElementById('streak-days-text');

    if (mergedEl) mergedEl.textContent = Number(overview.today_merged_minutes || 0).toFixed(1);
    if (goalEl) goalEl.textContent = String(overview.daily_goal_minutes || 120);
    if (fillEl) fillEl.style.width = `${Math.min(100, Number(overview.today_goal_progress_pct || 0))}%`;
    if (streakEl && overview.streak) {
        streakEl.textContent = `${overview.streak.current_streak_days || 0}d streak`;
    }
}

document.addEventListener('DOMContentLoaded', async () => {
    const fullscreenCtrl = initFullscreenController();
    const bgCtrl = initBackgroundController();
    const ambientCtrl = initAmbientController();
    const timerCtrl = initTimersController({
        onSessionCommitted: () => refreshDashboard(),
    });

    async function refreshDashboard() {
        try {
            const dash = await apiRequest('/api/study/dashboard');
            saveCachedDashboard(dash);
            timerCtrl.applyServerTimers(dash.timers);
            bgCtrl.loadData(dash.backgrounds, dash.preferences);
            ambientCtrl.applySavedState(dash.preferences);
            updateOverviewHUD(dash.overview);
        } catch (err) {
            const cached = loadCachedDashboard();
            if (cached) {
                bgCtrl.loadData(cached.backgrounds, cached.preferences);
                ambientCtrl.applySavedState(cached.preferences);
                updateOverviewHUD(cached.overview);
            }
        }
    }

    function connectWebSocket() {
        if (wsReconnectTimer) { clearTimeout(wsReconnectTimer); wsReconnectTimer = null; }
        if (navigator && navigator.onLine === false) {
            setSocketStatus('offline');
            return;
        }
        if (ws && (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING)) return;

        const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
        ws = new WebSocket(`${proto}//${window.location.host}/ws`);

        ws.onopen = () => {
            wsReconnectDelay = 1500;
            setSocketStatus('online');
            apiRequest('/api/study/timers').then(timerCtrl.applyServerTimers).catch(() => {});
        };
        ws.onclose = (ev) => {
            if (ev && ev.code === 1008) {
                setSocketStatus('offline');
                return;
            }
            setSocketStatus(navigator && navigator.onLine === false ? 'offline' : 'reconnecting');
            wsReconnectTimer = setTimeout(connectWebSocket, wsReconnectDelay);
            wsReconnectDelay = Math.min(15000, Math.round(wsReconnectDelay * 1.6));
        };
        ws.onerror = () => { try { ws.close(); } catch (e) {} };
        ws.onmessage = (event) => {
            try {
                const msg = JSON.parse(event.data);
                if (msg.type === 'study_timer_update' && msg.timers) {
                    timerCtrl.applyServerTimers(msg.timers);
                } else if (msg.type === 'study_phase_complete') {
                    if (msg.timers) timerCtrl.applyServerTimers(msg.timers);
                    timerCtrl.onPhaseComplete(msg.event);
                }
            } catch (e) {}
        };
    }

    const scrollBtn = document.getElementById('scroll-custom-btn');
    if (scrollBtn) {
        scrollBtn.addEventListener('click', () => {
            const target = document.getElementById('atmosphere-panels');
            if (target) target.scrollIntoView({ behavior: 'smooth' });
        });
    }

    document.addEventListener('keydown', (ev) => {
        const tag = (ev.target && ev.target.tagName) ? ev.target.tagName.toLowerCase() : '';
        const isTyping = tag === 'input' || tag === 'textarea' || tag === 'select' || (ev.target && ev.target.isContentEditable);
        const isFocusedControl = tag === 'button' || tag === 'a';
        if (!isTyping && !isFocusedControl && (ev.code === 'Space' || ev.key === ' ') && !ev.ctrlKey && !ev.metaKey && !ev.altKey) {
            ev.preventDefault();
            timerCtrl.handlePrimaryAction();
        }
    });

    window.addEventListener('online', () => {
        connectWebSocket();
        refreshDashboard();
    });
    window.addEventListener('offline', () => setSocketStatus('offline'));

    // Expose safe read-only debug hooks for automated E2E inspection without globals clutter
    window.__ultronStudy = { fullscreenCtrl, timerCtrl, bgCtrl };

    await refreshDashboard();
    connectWebSocket();
});
