/* ==========================================================================
   ULTRON — Main Assistant Engine (Extracted & Redesigned for Editorial Modular Workspace)
   Preserves all real-time WebSocket, Voice State Machine, Audio Queue, Vision,
   Persistent Conversations + IndexedDB Outbox, KaTeX Math, and Calendar Actions.
   ========================================================================== */

let ws;
let isCameraOpen = false;
let isLiveVoiceActive = false;
let liveRecognition = null;
let singleRecognition = null;
let wakeLock = null;
let isUltronSpeaking = false;
let lastUltronReply = "";
let sphereAnimationId = null;
let sphereMode = "idle";
let activeModeState = { mode: "companion", subject: "General", preferred_study_min: 30, study_timer: {}, outside_timer: {} };

function updateLiveClockAndGreeting() {
    const now = new Date();
    const dtEl = document.getElementById('live-datetime');
    if (dtEl) {
        dtEl.textContent = now.toLocaleDateString('en-US', { weekday: 'short', day: 'numeric', month: 'short' })
            + ' · ' + now.toLocaleTimeString('en-US', { hour: 'numeric', minute: '2-digit' });
    }
    const hr = now.getHours();
    const greet = hr < 12 ? 'Good Morning' : hr < 17 ? 'Good Afternoon' : 'Good Evening';
    const gEl = document.getElementById('greeting-title');
    if (gEl) {
        gEl.innerHTML = `${greet}, <span style="color:var(--emw-accent-bright);">Sumit</span>`;
    }
}

function toggleSettingsPopover() {
    const pop = document.getElementById('settings-popover');
    const btn = document.getElementById('settings-toggle-btn');
    if (!pop) return;
    const isHidden = pop.classList.toggle('hidden');
    if (btn) btn.setAttribute('aria-expanded', String(!isHidden));
}

document.addEventListener('keydown', (ev) => {
    if (ev.key === 'Escape') {
        const pop = document.getElementById('settings-popover');
        if (pop && !pop.classList.contains('hidden')) {
            pop.classList.add('hidden');
            const btn = document.getElementById('settings-toggle-btn');
            if (btn) { btn.setAttribute('aria-expanded', 'false'); btn.focus(); }
        }
    }
});

function quickPrompt(prefix) {
    const inp = document.getElementById('user-input');
    if (!inp) return;
    inp.value = prefix;
    inp.focus();
}

function quickSend(msg) {
    const inp = document.getElementById('user-input');
    if (!inp) return;
    inp.value = msg;
    sendMessage(null);
}

// ==========================================
// WEBSOCKET REAL-TIME SYNC & RECONNECTION
// ==========================================
let wsReconnectDelay = 1500;
let wsReconnectTimer = null;

function setSocketBadge(state) {
    const el = document.getElementById('socket-status');
    if (!el) return;
    if (state === 'online') {
        el.innerHTML = '<span class="emw-dot" aria-hidden="true"></span> Online';
        el.className = 'emw-badge emw-badge-ok';
    } else if (state === 'offline') {
        el.innerHTML = '<span class="emw-dot offline" aria-hidden="true"></span> Offline';
        el.className = 'emw-badge emw-badge-danger';
    } else {
        el.innerHTML = '<span class="emw-dot reconnecting" aria-hidden="true"></span> Reconnecting...';
        el.className = 'emw-badge emw-badge-accent';
    }
}

function connectWebSocket() {
    if (wsReconnectTimer) { clearTimeout(wsReconnectTimer); wsReconnectTimer = null; }
    if (navigator && navigator.onLine === false) {
        setSocketBadge('offline');
        return;
    }
    if (ws && (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING)) {
        return;
    }
    const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
    const wsUrl = `${proto}//${window.location.host}/ws`;
    ws = new WebSocket(wsUrl);

    ws.onopen = () => {
        wsReconnectDelay = 1500;
        setSocketBadge('online');
    };
    ws.onclose = async (ev) => {
        if (ev && ev.code === 1008) {
            setSocketBadge('offline');
            window.location.reload();
            return;
        }
        if (navigator && navigator.onLine !== false) {
            try {
                const probe = await fetch('/api/status');
                if (probe.status === 401) {
                    setSocketBadge('offline');
                    window.location.reload();
                    return;
                }
            } catch (e) {}
        }
        setSocketBadge(navigator && navigator.onLine === false ? 'offline' : 'reconnecting');
        wsReconnectTimer = setTimeout(connectWebSocket, wsReconnectDelay);
        wsReconnectDelay = Math.min(15000, Math.round(wsReconnectDelay * 1.6));
    };
    ws.onerror = () => {
        try { ws.close(); } catch (e) {}
    };
    ws.onmessage = (event) => {
        const data = JSON.parse(event.data);
        if (data.type === 'state_update') {
            updateSensoryHUD(data.vision, data.activity);
        } else if (data.type === 'mode_update') {
            applyModeAndTimers(data.mode_state);
        } else if (data.type === 'intervention') {
            appendMessage('ultron', data.text, true);
            recordUltronUtterance(data.text);
            updateOrbBubble(data.text);
        } else if (data.type === 'audio_interrupt') {
            const minId = data.min_utterance_id || 0;
            if (minId > minValidUtteranceId) minValidUtteranceId = minId;
            clearLocalAudioQueue('server_interrupt');
        } else if (data.type === 'audio_playback') {
            if (data.text) recordUltronUtterance(data.text);
            enqueueBrowserAudio(data);
        } else if (data.type === 'action_execution') {
            renderVisualAction(data.action);
            if (data.action && data.action.mode_state) applyModeAndTimers(data.action.mode_state);
        } else if (data.type === 'conversation_changed' && data.surface === 'main') {
            refreshMainConversationList(document.getElementById('main-conversation-search')?.value || '').catch(() => {});
            if (data.conversation_id === activeMainConversationId && !activeChatAbortController) {
                loadMainConversation(data.conversation_id).catch(() => {});
            }
        } else if (data.surface === 'calendar') {
            refreshUnifiedHub().catch(() => {});
        }
    };
}

function updateOrbBubble(txt) {
    const b = document.getElementById('sphere-bubble');
    if (b && txt) {
        b.textContent = txt.length > 52 ? txt.slice(0, 49) + '...' : txt;
    }
}

function formatMMSS(sec) {
    sec = Math.max(0, Math.floor(sec));
    const h = Math.floor(sec / 3600);
    const m = Math.floor((sec % 3600) / 60);
    const s = sec % 60;
    const pad = n => String(n).padStart(2, '0');
    return h > 0 ? `${h}:${pad(m)}:${pad(s)}` : `${pad(m)}:${pad(s)}`;
}

function applyModeAndTimers(ms) {
    if (!ms) return;
    activeModeState = ms;
    const mode = ms.mode || "companion";
    const subj = ms.subject || "General";

    document.body.classList.remove("mode-study", "mode-coding", "mode-break");
    const pill = document.getElementById('mode-pill');
    const sub = document.getElementById('mode-subtitle');
    const inputEl = document.getElementById('user-input');

    document.querySelectorAll('[data-mode-btn]').forEach((btn) => {
        const m = btn.dataset.modeBtn;
        const active = (m === mode) || (m === 'normal' && (mode === 'companion' || mode === 'normal'));
        btn.classList.toggle('active', active);
    });

    if (mode === "study") {
        document.body.classList.add("mode-study");
        if (pill) { pill.textContent = `STUDY · ${subj.toUpperCase()}`; pill.className = "emw-badge emw-badge-ok"; }
        if (sub) sub.textContent = `Study Focus: ${subj}`;
        if (inputEl) inputEl.placeholder = `Ask about ${subj}, step-by-step math, "quiz me", or schedule study time...`;
    } else if (mode === "coding") {
        document.body.classList.add("mode-coding");
        if (pill) { pill.textContent = "CODING"; pill.className = "emw-badge emw-badge-accent"; }
        if (sub) sub.textContent = "Developer & Debugging Workspace";
        if (inputEl) inputEl.placeholder = "Ask to debug code, inspect files, or search documentation...";
    } else if (mode === "break") {
        document.body.classList.add("mode-break");
        if (pill) { pill.textContent = "BREAK"; pill.className = "emw-badge emw-badge-accent"; }
        if (sub) sub.textContent = "Rest & Recharge · Alerts Paused";
        if (inputEl) inputEl.placeholder = "Recharge — ask anytime to resume study mode...";
    } else {
        if (pill) { pill.textContent = "ASSISTANT"; pill.className = "emw-badge"; }
        if (sub) sub.textContent = "Editorial Modular Workspace";
        if (inputEl) inputEl.placeholder = "Message ULTRON, ask about your calendar, solve math, or attach an image...";
    }

    const st = ms.study_timer || {};
    const ot = ms.outside_timer || {};
    const clockEl = document.getElementById('study-timer-clock');
    const lblEl = document.getElementById('study-timer-label');
    const stStatus = document.getElementById('study-timer-status');
    const priBtn = document.getElementById('focus-primary-btn');
    const stopBtn = document.getElementById('focus-stop-btn');
    const arcEl = document.getElementById('focus-ring-arc');
    const headerBadge = document.getElementById('header-timer-badge');
    const circum = 207.35;

    if (st.active) {
        if (clockEl) clockEl.textContent = formatMMSS(st.remaining_sec);
        if (lblEl) lblEl.textContent = st.label || `Study: ${subj}`;
        if (stStatus) {
            stStatus.textContent = st.paused ? "PAUSED" : "FOCUS";
            stStatus.className = st.paused ? "emw-badge emw-badge-accent" : "emw-badge emw-badge-ok";
        }
        if (priBtn) {
            priBtn.innerHTML = st.paused
                ? '<i class="fa-solid fa-play"></i> Resume'
                : '<i class="fa-solid fa-pause"></i> Pause';
        }
        if (stopBtn) stopBtn.classList.remove('hidden');
        if (arcEl) {
            const ratio = st.total_sec > 0 ? (st.remaining_sec / st.total_sec) : 1;
            arcEl.style.strokeDashoffset = circum * (1 - Math.max(0, Math.min(1, ratio)));
        }
        if (headerBadge) {
            headerBadge.classList.remove('hidden');
            headerBadge.textContent = formatMMSS(st.remaining_sec);
        }
    } else {
        const prefMin = ms.preferred_study_min || 30;
        if (clockEl) clockEl.textContent = `${String(prefMin).padStart(2, '0')}:00`;
        if (lblEl) lblEl.textContent = "Adaptive Study Session";
        if (stStatus) {
            stStatus.textContent = "READY";
            stStatus.className = "emw-badge";
        }
        if (priBtn) priBtn.innerHTML = '<i class="fa-solid fa-play"></i> Start';
        if (stopBtn) stopBtn.classList.add('hidden');
        if (arcEl) arcEl.style.strokeDashoffset = 0;

        if (headerBadge) {
            if (ot.active) {
                headerBadge.classList.remove('hidden');
                headerBadge.textContent = formatMMSS(ot.remaining_sec);
            } else {
                headerBadge.classList.add('hidden');
            }
        }
    }

    const outCard = document.getElementById('outside-timer-card');
    if (outCard) {
        if (ot.active) {
            outCard.classList.remove('hidden');
            document.getElementById('outside-timer-label').textContent = ot.label || "Timer";
            document.getElementById('outside-timer-clock').textContent = formatMMSS(ot.remaining_sec);
            document.getElementById('outside-pause-btn').innerHTML = ot.paused
                ? '<i class="fa-solid fa-play"></i>'
                : '<i class="fa-solid fa-pause"></i>';
        } else {
            outCard.classList.add('hidden');
        }
    }
}

function handleFocusPrimaryBtn() {
    const st = activeModeState.study_timer || {};
    if (st.active) toggleTimerPause('study');
    else quickSend('start study mode');
}

function toggleTimerPause(target) {
    const t = target === 'study' ? activeModeState.study_timer : activeModeState.outside_timer;
    controlTimerApi((t && t.paused) ? "resume" : "pause", target);
}

async function controlTimerApi(action, target) {
    const resp = await fetch('/api/timer/control', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ action: action, target: target })
    });
    const data = await resp.json();
    if (data.state) applyModeAndTimers(data.state);
}

function updateProgressAndInsights(summary, insights) {
    if (!summary) return;
    const pct = Math.round(summary.avg_focus_score || 100);
    const pctEl = document.getElementById('progress-pct-text');
    if (pctEl) pctEl.textContent = `${pct}%`;
    const arc = document.getElementById('progress-ring-arc');
    if (arc) {
        const c = 163.36;
        arc.style.strokeDashoffset = c * (1 - Math.max(0, Math.min(100, pct)) / 100);
    }
    const sEl = document.getElementById('prog-sessions');
    const mEl = document.getElementById('prog-minutes');
    const cEl = document.getElementById('prog-cards');
    if (sEl) sEl.textContent = summary.total_sessions || 0;
    if (mEl) mEl.textContent = summary.recent_minutes || 0;
    if (cEl) cEl.textContent = summary.due_flashcards || 0;

    if (insights) {
        const peaks = (insights.peak_learned_hours || []).join(', ');
        const diff = (summary.difficult_topics || []).join(', ');
        let msg = `Adaptive study sprint: ${insights.preferred_study_min}m.`;
        if (peaks) msg += ` Peak focus hour: ${peaks}.`;
        if (diff) msg += ` Focus more on ${diff} for retention.`;
        else if (summary.due_flashcards > 0) msg += ` ${summary.due_flashcards} flashcards due — say "quiz me".`;
        const insEl = document.getElementById('ai-insight-text');
        if (insEl) insEl.textContent = msg;
    }
}

let pendingImageDataUrl = null;
let pendingImageName = "";

function updateSensoryHUD(v, a) {
    if (!v || !a) return;
    const elPres = document.getElementById('val-presence');
    if (elPres) {
        if (!v.camera_active) {
            elPres.textContent = 'Camera Off';
            elPres.style.color = 'var(--emw-ink-muted)';
        } else {
            elPres.textContent = v.present ? 'At Desk' : `Away (${Math.round(v.last_seen_sec_ago)}s)`;
            elPres.style.color = v.present ? 'var(--emw-success)' : 'var(--emw-ink-muted)';
        }
    }
    const elFat = document.getElementById('val-fatigue');
    if (elFat) {
        if (!v.camera_active) elFat.textContent = 'Privacy Mode';
        else elFat.textContent = v.reading_book ? 'Book Detected' : v.fatigue_level;
    }
}

function onImageFileSelected(e) {
    const file = e.target.files && e.target.files[0];
    if (file) queueImageFile(file);
    e.target.value = '';
}

function queueImageFile(file) {
    if (!file || !file.type.startsWith('image/')) return;
    const reader = new FileReader();
    reader.onload = (ev) => {
        pendingImageDataUrl = ev.target.result;
        pendingImageName = file.name || 'study_image.png';
        document.getElementById('image-preview-thumb').src = pendingImageDataUrl;
        document.getElementById('image-preview-name').textContent = pendingImageName;
        document.getElementById('image-preview-bar').classList.remove('hidden');
        document.getElementById('user-input').focus();
    };
    reader.readAsDataURL(file);
}

function clearPendingImage() {
    pendingImageDataUrl = null;
    pendingImageName = "";
    document.getElementById('image-preview-bar').classList.add('hidden');
    document.getElementById('image-preview-thumb').src = "";
}

function renderVisualAction(action) {
    const feed = document.getElementById('action-feed-container');
    const badge = document.getElementById('task-badge');
    if (badge) badge.textContent = action.type.replace(/_/g, ' ').toUpperCase();
    if (!feed) return;

    const card = document.createElement('div');
    card.className = 'emw-action-card';

    if (action.type === 'calendar_confirm' && action.pending_action) {
        const pa = action.pending_action;
        card.innerHTML = `<div style="display:flex; align-items:center; justify-content:space-between; gap:8px; margin-bottom:6px;">
                <span style="font-weight:600; color:var(--emw-accent-bright);"><i class="fa-solid fa-calendar-check" style="margin-right:6px;"></i>Calendar Confirmation</span>
                <span class="emw-badge emw-badge-accent">${escapeHtml((pa.action_type || '').toUpperCase())}</span>
            </div>
            <p style="margin:0 0 8px; font-size:12px; color:var(--emw-ink-secondary);">${escapeHtml(pa.summary || 'Confirm calendar change')}</p>
            <div style="display:flex; gap:6px;">
                <button type="button" class="emw-btn emw-btn-primary" data-gcal-ok="${escapeHtml(pa.id)}">Confirm</button>
                <button type="button" class="emw-btn" data-gcal-no="${escapeHtml(pa.id)}">Cancel</button>
            </div>`;
        card.querySelector('[data-gcal-ok]').addEventListener('click', async (ev) => {
            const btn = ev.currentTarget;
            btn.disabled = true;
            const r = await fetch(`/api/calendar/actions/${encodeURIComponent(pa.id)}/confirm`, { method: 'POST', credentials: 'same-origin' });
            btn.parentElement.innerHTML = r.ok
                ? '<span class="emw-badge emw-badge-ok">Confirmed &amp; saved</span>'
                : '<span class="emw-badge emw-badge-danger">Failed to confirm</span>';
            refreshUnifiedHub().catch(() => {});
        });
        card.querySelector('[data-gcal-no]').addEventListener('click', async (ev) => {
            const btn = ev.currentTarget;
            btn.disabled = true;
            await fetch(`/api/calendar/actions/${encodeURIComponent(pa.id)}/cancel`, { method: 'POST', credentials: 'same-origin' });
            btn.parentElement.innerHTML = '<span class="emw-badge">Cancelled</span>';
        });
        feed.prepend(card);
        return;
    }

    if (action.type === 'study_resources') {
        const det = action.details || {};
        let html = `<div style="display:flex; align-items:center; justify-content:space-between; margin-bottom:6px;">
            <strong style="color:var(--emw-ink);">${escapeHtml(det.topic || action.topic)}</strong>
            <span class="emw-badge emw-badge-accent">STUDY PACK</span>
        </div>`;
        if (det.wikipedia && det.wikipedia.extract) {
            html += `<div style="padding:8px; border-radius:6px; background:var(--emw-bg-canvas); border:1px solid var(--emw-border); margin-bottom:6px;">
                <a href="${det.wikipedia.url || '#'}" target="_blank" style="color:var(--emw-accent-bright); font-weight:600; text-decoration:none;">${escapeHtml(det.wikipedia.title)}</a>
                <p style="margin:4px 0 0; font-size:11px; color:var(--emw-ink-secondary);">${escapeHtml(det.wikipedia.extract.slice(0, 180))}...</p>
            </div>`;
        }
        if (det.github_repos && det.github_repos.length > 0) {
            det.github_repos.forEach(repo => {
                html += `<a href="${repo.url}" target="_blank" style="display:block; padding:8px; border-radius:6px; background:var(--emw-bg-canvas); border:1px solid var(--emw-border); margin-bottom:4px; text-decoration:none;">
                    <div style="display:flex; justify-content:space-between; color:var(--emw-ink); font-weight:600; font-size:12px;">
                        <span>${escapeHtml(repo.name)}</span>
                        <span style="color:var(--emw-accent);">★ ${repo.stars}</span>
                    </div>
                </a>`;
            });
        }
        card.innerHTML = html;
    } else if (action.type === 'study_analytics') {
        updateProgressAndInsights(action.summary, action.insights);
        const s = action.summary || {};
        card.innerHTML = `<div style="font-size:12px; color:var(--emw-ink);"><strong>Study Stats:</strong> ${s.recent_minutes} mins logged, ${s.avg_focus_score}% focus.</div>`;
    } else if (action.type === 'app_control' || action.type === 'in_app_action') {
        const det = action.details || {};
        const ok = det.success !== false;
        card.innerHTML = `<div style="display:flex; align-items:center; justify-content:space-between; margin-bottom:4px;">
            <strong style="font-size:12px;">${escapeHtml(action.action || 'Action')}</strong>
            <span class="emw-badge ${ok ? 'emw-badge-ok' : 'emw-badge-danger'}">${ok ? 'DONE' : 'INFO'}</span>
        </div><div style="font-size:11px; color:var(--emw-ink-secondary);">${escapeHtml(det.message || det.error || 'Executed')}</div>`;
    } else if (action.type === 'web_search') {
        const results = (action.details && action.details.results) || [];
        let links = results.map(r => `<a href="${r.url}" target="_blank" style="display:block; padding:5px 0; color:var(--emw-accent-bright); font-size:12px; text-decoration:none; border-bottom:1px solid var(--emw-border);">${escapeHtml(r.title)}</a>`).join('');
        card.innerHTML = `<div style="font-weight:600; font-size:12px; margin-bottom:4px;">${escapeHtml(action.query)}</div>${links}`;
    } else if (action.type === 'system_health') {
        const det = action.details;
        card.innerHTML = `<div style="display:grid; grid-template-columns:repeat(4,1fr); gap:6px; text-align:center; font-size:11px;">
            <div><div style="color:var(--emw-ink-muted);">CPU</div><strong>${det.cpu_percent}%</strong></div>
            <div><div style="color:var(--emw-ink-muted);">RAM</div><strong>${det.ram_percent}%</strong></div>
            <div><div style="color:var(--emw-ink-muted);">Batt</div><strong>${det.battery.percent}%</strong></div>
            <div><div style="color:var(--emw-ink-muted);">Disk</div><strong>${det.disk_free_gb}G</strong></div>
        </div>`;
    } else {
        card.innerHTML = `<div style="display:flex; justify-content:space-between; font-size:12px;"><span style="text-transform:capitalize;">${escapeHtml(action.type.replace(/_/g, ' '))}</span><span class="emw-badge emw-badge-ok">OK</span></div>`;
    }

    feed.prepend(card);
    while (feed.children.length > 6) feed.removeChild(feed.lastChild);
}

let activeChatAbortController = null;
let mainConversationClient = null;
let mainConversationModule = null;
let activeMainConversationId = null;
let mainConversationItems = [];
let mainUnsentCount = 0;
let activeMainMessages = [];
let activeMainHasMore = false;
let activeMainBeforeSeq = null;
const mainConversationReady = import('/static/js/conversation_client.js').then((mod) => {
    mainConversationClient = new mod.ConversationClient('main');
    mainConversationModule = mod;
    return mainConversationClient;
});

function setMainConversationStatus(text, isError = false) {
    const el = document.getElementById('main-conversation-status');
    if (!el) return;
    el.textContent = text || '';
    el.style.color = isError && text ? 'var(--emw-danger)' : 'var(--emw-ink-muted)';
}

async function refreshMainConversationList(query = '') {
    const client = await mainConversationReady;
    const data = await client.list({ q: query, limit: 50 });
    mainConversationItems = data.conversations || [];
    const list = document.getElementById('main-conversation-list');
    if (!list) return;
    list.innerHTML = mainConversationItems.map((item) => `
        <div class="emw-thread-row ${item.id === activeMainConversationId ? 'active' : ''}" role="listitem">
            ${item.pinned ? '<i class="fa-solid fa-thumbtack" style="font-size:10px; color:var(--emw-accent);" aria-label="Pinned"></i>' : ''}
            <button type="button" data-main-conversation-open="${escapeHtml(item.id)}" class="emw-thread-open" aria-label="Open ${escapeHtml(item.title)}">${escapeHtml(item.title)}</button>
            <div class="emw-thread-actions">
                <button type="button" data-main-conversation-rename="${escapeHtml(item.id)}" aria-label="Rename conversation" title="Rename"><i class="fa-solid fa-pen"></i></button>
                <button type="button" data-main-conversation-archive="${escapeHtml(item.id)}" aria-label="Archive conversation" title="Archive"><i class="fa-solid fa-box-archive"></i></button>
                <button type="button" data-main-conversation-delete="${escapeHtml(item.id)}" aria-label="Move conversation to trash" title="Trash"><i class="fa-solid fa-trash-can"></i></button>
            </div>
        </div>
    `).join('') || '<div style="font-size:12px; color:var(--emw-ink-muted); padding:8px;">No saved conversations yet.</div>';
}

async function loadMainConversation(conversationId) {
    if (!conversationId || conversationId.startsWith('local-')) return;
    const client = await mainConversationReady;
    activeMainConversationId = conversationId;
    setMainConversationStatus('Loading thread…');
    const result = await client.messages(conversationId, { limit: 50 });
    activeMainMessages = result.messages || [];
    activeMainHasMore = Boolean(result.has_more);
    activeMainBeforeSeq = result.before_seq;
    const container = document.getElementById('messages-container');
    container.innerHTML = '';
    renderMainConversationMessages(activeMainMessages);
    const olderButton = document.getElementById('main-load-older');
    if (olderButton) olderButton.classList.toggle('hidden', !activeMainHasMore);
    await refreshMainConversationList(document.getElementById('main-conversation-search')?.value || '');
    setMainConversationStatus(result.has_more ? 'Showing latest 50 turns' : 'Synced to account');
    if (!result.messages.length) appendMessage('ultron', 'A fresh conversation. What would you like to work on?');
}

function renderMainConversationMessages(rows) {
    const container = document.getElementById('messages-container');
    if (!container) return;
    container.innerHTML = '';
    const usersByTurn = new Map();
    (rows || []).forEach((msg) => {
        if (msg.role === 'user') {
            usersByTurn.set(msg.turn_id, msg);
            appendMessage('user', msg.content);
        } else if (msg.status === 'completed') {
            appendMessage('ultron', msg.content);
        } else {
            const user = usersByTurn.get(msg.turn_id);
            const row = document.createElement('div');
            row.className = 'emw-msg emw-msg-assistant emw-msg-intervention';
            row.innerHTML = `<div class="emw-msg-meta"><span class="emw-msg-author">ULTRON</span><span class="emw-badge emw-badge-accent">Interrupted</span></div><div class="emw-msg-body">${escapeHtml(msg.content || (msg.status === 'generating' ? 'ULTRON is still preparing this response.' : 'This response was interrupted.'))}<div style="margin-top:8px;"><button type="button" class="emw-btn" data-main-resume="${escapeHtml(msg.id)}" data-main-user="${escapeHtml(user ? user.id : '')}">Resume response</button></div></div>`;
            if (msg.status === 'generating') row.querySelector('button').disabled = true;
            container.appendChild(row);
        }
    });
}

async function loadOlderMainMessages() {
    if (!activeMainConversationId || !activeMainHasMore || !activeMainBeforeSeq) return;
    const client = await mainConversationReady;
    const container = document.getElementById('messages-container');
    const oldHeight = container.scrollHeight;
    const oldTop = container.scrollTop;
    const page = await client.messages(activeMainConversationId, { limit: 50, beforeSeq: activeMainBeforeSeq });
    activeMainMessages = [...(page.messages || []), ...activeMainMessages];
    activeMainHasMore = Boolean(page.has_more);
    activeMainBeforeSeq = page.before_seq;
    renderMainConversationMessages(activeMainMessages);
    container.scrollTop = container.scrollHeight - oldHeight + oldTop;
    const olderButton = document.getElementById('main-load-older');
    if (olderButton) olderButton.classList.toggle('hidden', !activeMainHasMore);
}

async function createMainConversation() {
    const client = await mainConversationReady;
    activeMainConversationId = null;
    activeMainMessages = [];
    activeMainHasMore = false;
    activeMainBeforeSeq = null;
    const olderButton = document.getElementById('main-load-older');
    if (olderButton) olderButton.classList.add('hidden');
    const container = document.getElementById('messages-container');
    if (container) container.innerHTML = '';
    appendMessage('ultron', 'A fresh conversation. What would you like to work on?');
    if (navigator.onLine !== false) {
        const created = await client.create();
        activeMainConversationId = created.id;
        await refreshMainConversationList(document.getElementById('main-conversation-search')?.value || '');
        const draft = await client.loadDraft(activeMainConversationId);
        const input = document.getElementById('user-input');
        if (draft && input && !input.value) input.value = draft.content;
    } else {
        setMainConversationStatus('Offline. Messages queued locally.');
    }
}

async function initializeMainConversations() {
    const client = await mainConversationReady;
    await refreshMainConversationList();
    const pending = await client.pendingTurns();
    mainUnsentCount = await client.pendingCount();
    if (pending.length) {
        activeMainConversationId = pending[0].conversationId;
        const messages = document.getElementById('messages-container');
        messages.innerHTML = '';
        pending.filter((row) => row.conversationId === activeMainConversationId).forEach((row) => {
            appendMessage('user', row.content);
        });
        setMainConversationStatus(`${pending.length} message${pending.length === 1 ? '' : 's'} queued on device.`);
    } else if (mainConversationItems.length) {
        await loadMainConversation(mainConversationItems[0].id);
    } else {
        await createMainConversation();
    }
    if (activeMainConversationId && !activeMainConversationId.startsWith('local-')) {
        const draft = await client.loadDraft(activeMainConversationId);
        const input = document.getElementById('user-input');
        if (draft && input && !input.value) input.value = draft.content;
    }
    if (navigator.onLine !== false) await flushMainOutbox();
}

async function flushMainOutbox() {
    const client = await mainConversationReady;
    await client.flushPending({
        onStatus: (_row, status, err) => setMainConversationStatus(
            status === 'syncing' ? 'Syncing queued messages…' : status === 'auth_required'
                ? 'Sign in again to sync queued messages.' : (err ? err.message : '')
        ),
        onSaved: async (row, turn) => {
            activeMainConversationId = row.conversationId;
            const user = turn.messages.find((msg) => msg.role === 'user');
            const assistant = turn.messages.find((msg) => msg.role === 'assistant');
            if (!user || !assistant || assistant.status === 'completed' || assistant.status === 'generating') {
                await loadMainConversation(row.conversationId);
                return;
            }
            await runMainAssistantTurn(row.content, row.conversationId, user.id, assistant.id);
        },
    });
    mainUnsentCount = await client.pendingCount();
}

async function runMainAssistantTurn(message, conversationId, userMessageId, assistantMessageId) {
    const resp = await fetch('/api/chat/stream', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        signal: activeChatAbortController && activeChatAbortController.signal,
        body: JSON.stringify({ message, conversation_id: conversationId, user_message_id: userMessageId, assistant_message_id: assistantMessageId }),
    });
    if (resp.status === 401) { window.location.reload(); return; }
    if (!resp.ok || !resp.body) {
        const data = await resp.json().catch(() => ({}));
        if (resp.status === 409) {
            await loadMainConversation(conversationId);
            setMainConversationStatus(data.detail || 'Response is already running.');
            return;
        }
        throw new Error(data.detail || 'Could not generate response. Message saved.');
    }
    const streamRow = createStreamingUltronBubble();
    const reader = resp.body.getReader();
    const decoder = new TextDecoder();
    let buffer = '';
    let accum = '';
    let finalDone = null;
    while (true) {
        const { value, done } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        const lines = buffer.split('\n');
        buffer = lines.pop() || '';
        for (const line of lines) {
            if (!line.trim()) continue;
            let ev; try { ev = JSON.parse(line); } catch (e) { continue; }
            if (ev.type === 'delta') { accum += ev.text || ''; updateStreamingBubble(streamRow, accum, false); }
            else if (ev.type === 'done') finalDone = ev;
        }
    }
    if (finalDone) {
        updateStreamingBubble(streamRow, finalDone.reply || accum, true);
        if (finalDone.reply) recordUltronUtterance(finalDone.reply);
        updateOrbBubble(finalDone.reply || accum);
        if (finalDone.mode_state) applyModeAndTimers(finalDone.mode_state);
        if (finalDone.action) renderVisualAction(finalDone.action);
        recoverPostResponseState(finalDone.utterance_id || 0);
        setMainConversationStatus('Saved');
        await refreshMainConversationList(document.getElementById('main-conversation-search')?.value || '');
    } else {
        await loadMainConversation(conversationId);
        setMainConversationStatus('Response stopped. Resume from thread.', true);
    }
}

function isMessagesNearBottom(container, threshold = 96) {
    if (!container) return true;
    return (container.scrollHeight - container.scrollTop - container.clientHeight) <= threshold;
}

function updateJumpLatestBtn() {
    const container = document.getElementById('messages-container');
    const jumpBtn = document.getElementById('emw-jump-latest-btn');
    if (!container || !jumpBtn) return;
    const hasScrollable = container.scrollHeight > container.clientHeight + 80;
    const show = hasScrollable && !isMessagesNearBottom(container, 110);
    jumpBtn.classList.toggle('hidden', !show);
}

function scrollMessagesToBottom(force = false, smooth = false) {
    const container = document.getElementById('messages-container');
    if (!container) return;
    if (force || isMessagesNearBottom(container)) {
        const dist = container.scrollHeight - container.scrollTop - container.clientHeight;
        if (smooth && dist <= 1800 && typeof container.scrollTo === 'function') {
            container.scrollTo({ top: container.scrollHeight, behavior: 'smooth' });
        } else {
            container.scrollTop = container.scrollHeight;
        }
    }
    updateJumpLatestBtn();
}

function createStreamingUltronBubble() {
    const container = document.getElementById('messages-container');
    const wasNearBottom = isMessagesNearBottom(container);
    const row = document.createElement('div');
    row.className = 'emw-msg emw-msg-assistant';
    row.innerHTML = `
        <div class="emw-msg-meta"><span class="emw-msg-author">ULTRON</span></div>
        <div class="emw-msg-body math-prose"><span style="color:var(--emw-ink-muted); font-style:italic;">Thinking...</span></div>
    `;
    container.appendChild(row);
    if (wasNearBottom) scrollMessagesToBottom(true);
    else updateJumpLatestBtn();
    return row;
}

function updateStreamingBubble(row, rawText, renderMath = false) {
    if (!row) return;
    const container = document.getElementById('messages-container');
    const wasNearBottom = isMessagesNearBottom(container);
    const body = row.querySelector('.emw-msg-body') || row.children[1];
    let preview = String(rawText || '').replace(/^\s*\[\[ACTION:[^\]]+\]\]\s*/, '');
    preview = preview.replace(/\[\[TEACHER_VOICE:[\s\S]*$/g, '').trim();
    body.innerHTML = formatMessageWithMath(preview || '...');
    if (renderMath && typeof renderMathInElement === 'function') {
        try {
            renderMathInElement(row, {
                delimiters: [{ left: '$$', right: '$$', display: true }, { left: '$', right: '$', display: false }],
                throwOnError: false
            });
        } catch (e) {}
    }
    if (wasNearBottom) scrollMessagesToBottom(true);
    else updateJumpLatestBtn();
}

async function sendMessage(e) {
    if (e) e.preventDefault();
    const input = document.getElementById('user-input');
    const text = input.value.trim();
    const imgData = pendingImageDataUrl;
    if (!text && !imgData) return;

    if (activeChatAbortController) {
        try { activeChatAbortController.abort(); } catch (err) {}
    }
    stopAllUltronAudio();
    activeChatAbortController = new AbortController();

    let savedTurn = null;
    let turnKey = null;
    if (!imgData) {
        const client = await mainConversationReady;
        turnKey = mainConversationModule.newIdempotencyKey();
        const turnMetadata = { surface: 'main' };
        try {
            if (navigator.onLine === false) throw new mainConversationModule.ConversationApiError('Offline', 0);
            if (activeMainConversationId && activeMainConversationId.startsWith('local-')) {
                await flushMainOutbox();
                if (activeMainConversationId.startsWith('local-')) activeMainConversationId = null;
            }
            if (!activeMainConversationId) {
                const created = await client.create(text.slice(0, 80) || 'New conversation');
                activeMainConversationId = created.id;
            }
            savedTurn = await client.beginTurn(activeMainConversationId, text, turnKey, turnMetadata);
            const assistant = savedTurn.messages.find((msg) => msg.role === 'assistant');
            if (savedTurn.duplicate && assistant && assistant.status === 'completed') {
                input.value = '';
                await loadMainConversation(activeMainConversationId);
                return;
            }
            if (savedTurn.duplicate && assistant && assistant.status === 'generating') {
                input.value = '';
                await loadMainConversation(activeMainConversationId);
                setMainConversationStatus('Response is already running in another tab.');
                return;
            }
        } catch (err) {
            if (!err.status || err.status === 0 || navigator.onLine === false) {
                try {
                    const queued = await client.queueTurn({
                        conversationId: activeMainConversationId, content: text,
                        metadata: turnMetadata, idempotencyKey: turnKey,
                    });
                    activeMainConversationId = queued.conversationId;
                    appendMessage('user', text);
                    input.value = '';
                    clearPendingImage();
                    mainUnsentCount = await client.pendingCount();
                    setMainConversationStatus('Saved offline. Will sync when online.');
                    recoverPostResponseState(0);
                    return;
                } catch (queueError) {
                    setMainConversationStatus(queueError.message || 'Offline storage unavailable.', true);
                    appendMessage('ultron', queueError.message || 'Offline storage unavailable.');
                    recoverPostResponseState(0);
                    return;
                }
            }
            setMainConversationStatus(err.message || 'Could not save message.', true);
            appendMessage('ultron', err.message || 'Could not save message.');
            recoverPostResponseState(0);
            return;
        }
        await client.saveDraft(activeMainConversationId, '');
        mainUnsentCount = await client.pendingCount();
    }

    appendMessage('user', text || 'Analyze this image for me.', false, imgData);
    input.value = '';
    clearPendingImage();
    setVoiceState('PROCESSING', 'chat_request_sent');

    try {
        if (imgData) {
            const resp = await fetch('/api/analyze_image', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                signal: activeChatAbortController.signal,
                body: JSON.stringify({
                    image_base64: imgData,
                    prompt: text || "Analyze this image clearly for study or understanding."
                })
            });
            if (resp.status === 401) { window.location.reload(); return; }
            const data = await resp.json();
            if (!resp.ok || data.error) {
                appendMessage('ultron', data.error || 'Could not analyze image.');
                recoverPostResponseState(0);
                return;
            }
            if (data.reply) recordUltronUtterance(data.reply);
            appendMessage('ultron', data.reply);
            updateOrbBubble(data.reply);
            if (data.mode_state) applyModeAndTimers(data.mode_state);
            if (data.action) renderVisualAction(data.action);
            recoverPostResponseState(data.utterance_id || 0);
            return;
        }

        const resp = await fetch('/api/chat/stream', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            signal: activeChatAbortController.signal,
            body: JSON.stringify(savedTurn ? {
                message: text,
                conversation_id: activeMainConversationId,
                user_message_id: savedTurn.messages.find((msg) => msg.role === 'user').id,
                assistant_message_id: savedTurn.messages.find((msg) => msg.role === 'assistant').id,
            } : { message: text })
        });
        if (resp.status === 401) { window.location.reload(); return; }
        if (!resp.ok || !resp.body) {
            const errData = await resp.json().catch(() => ({}));
            if (resp.status === 409 && savedTurn) {
                await loadMainConversation(activeMainConversationId);
                setMainConversationStatus(errData.detail || 'This response is already active.');
                recoverPostResponseState(0);
                return;
            }
            appendMessage('ultron', errData.error || errData.detail || 'Connection hiccup, Sumit.');
            recoverPostResponseState(0);
            return;
        }

        const streamRow = createStreamingUltronBubble();
        const reader = resp.body.getReader();
        const decoder = new TextDecoder();
        let ndjsonBuf = '';
        let accumText = '';
        let finalDone = null;
        let rafPending = false;

        const schedulePaint = () => {
            if (rafPending) return;
            rafPending = true;
            requestAnimationFrame(() => {
                rafPending = false;
                updateStreamingBubble(streamRow, accumText, false);
            });
        };

        while (true) {
            const { value, done } = await reader.read();
            if (done) break;
            ndjsonBuf += decoder.decode(value, { stream: true });
            const lines = ndjsonBuf.split('\n');
            ndjsonBuf = lines.pop() || '';
            for (const line of lines) {
                if (!line.trim()) continue;
                let ev;
                try { ev = JSON.parse(line); } catch (err) { continue; }
                if (ev.type === 'delta') {
                    accumText += ev.text || '';
                    if (ev.first_token_ms && !voiceDiag.lastFirstTokenMs) {
                        voiceDiag.lastFirstTokenMs = Math.round(ev.first_token_ms);
                        renderVoiceDiagnostics();
                    }
                    schedulePaint();
                } else if (ev.type === 'done') {
                    finalDone = ev;
                } else if (ev.type === 'error') {
                    appendMessage('ultron', ev.error || 'Voice response error.');
                }
            }
        }

        if (finalDone) {
            if (finalDone.reply) recordUltronUtterance(finalDone.reply);
            updateStreamingBubble(streamRow, finalDone.reply || accumText, true);
            updateOrbBubble(finalDone.reply || accumText);
            if (finalDone.mode_state) applyModeAndTimers(finalDone.mode_state);
            if (finalDone.action) renderVisualAction(finalDone.action);
            if (finalDone.timings && finalDone.timings.first_token_ms) {
                voiceDiag.lastFirstTokenMs = Math.round(finalDone.timings.first_token_ms);
                renderVoiceDiagnostics();
            }
            recoverPostResponseState(finalDone.utterance_id || 0);
            await refreshMainConversationList(document.getElementById('main-conversation-search')?.value || '');
            setMainConversationStatus('Saved');
        } else {
            recoverPostResponseState(0);
        }
    } catch (err) {
        if (err && err.name === 'AbortError') return;
        if (savedTurn) {
            await loadMainConversation(activeMainConversationId).catch(() => {});
            setMainConversationStatus('Message saved. Response can be resumed.', true);
        }
        appendMessage('ultron', "Connection hiccup, Sumit. Still right here.");
        recoverPostResponseState(0);
    }
}

function recoverPostResponseState(expectedUtteranceId) {
    setTimeout(() => {
        if (!isUltronSpeaking && audioQueue.length === 0 && voiceState === 'PROCESSING') {
            setVoiceState(isLiveVoiceActive ? 'LISTENING' : 'IDLE', 'response_no_audio_recovery');
            if (isLiveVoiceActive && !liveRecognition) startLiveRecognitionCycle();
        }
    }, expectedUtteranceId ? 4500 : 120);
}

function formatMessageWithMath(rawText) {
    let text = String(rawText || '').replace(/\[\[TEACHER_VOICE:[\s\S]*?\]\]/gi, '').trim();
    text = text.replace(/\n{3,}/g, '\n\n');

    const mathTokens = [];
    text = text.replace(/\$\$([\s\S]+?)\$\$|\$([^\n$]+?)\$/g, (match) => {
        const idx = mathTokens.length;
        mathTokens.push(match);
        return `@@MATH_${idx}@@`;
    });

    const codeTokens = [];
    text = text.replace(/```([\s\S]*?)```/g, (_, code) => {
        const idx = codeTokens.length;
        codeTokens.push(`<pre class="emw-code-block">${escapeHtml(code.trim())}</pre>`);
        return `@@CODE_${idx}@@`;
    });

    text = escapeHtml(text);
    text = text.replace(/\[\[SOL\]\]([\s\S]*?)\[\[\/SOL\]\]/g,
        '<span class="emw-sol-pill">$1</span>');
    text = text.replace(/\*\*(.*?)\*\*/g, '<strong>$1</strong>');
    text = text.replace(/`([^`]+)`/g, '<code class="emw-inline-code">$1</code>');
    text = text.replace(/\n/g, '<br>');

    mathTokens.forEach((tok, idx) => { text = text.replace(`@@MATH_${idx}@@`, escapeHtml(tok)); });
    codeTokens.forEach((tok, idx) => { text = text.replace(`@@CODE_${idx}@@`, tok); });
    return text;
}

function appendMessage(role, text, isIntervention = false, imageDataUrl = null, opts = {}) {
    const container = document.getElementById('messages-container');
    if (!container) return;
    const wasNearBottom = isMessagesNearBottom(container);
    const row = document.createElement('div');
    if (role === 'user') {
        row.className = 'emw-msg emw-msg-user';
        const imgHtml = imageDataUrl
            ? `<img src="${imageDataUrl}" class="emw-msg-img" alt="Uploaded image">`
            : '';
        row.innerHTML = `
            <div class="emw-msg-meta"><span class="emw-msg-author">Sumit</span></div>
            <div class="emw-msg-body">${imgHtml}<div>${escapeHtml(text)}</div></div>
        `;
    } else {
        row.className = `emw-msg emw-msg-assistant${isIntervention ? ' emw-msg-intervention' : ''}`;
        row.innerHTML = `
            <div class="emw-msg-meta"><span class="emw-msg-author">ULTRON</span>${isIntervention ? '<span class="emw-badge emw-badge-accent">Notice</span>' : ''}</div>
            <div class="emw-msg-body math-prose">${formatMessageWithMath(text)}</div>
        `;
    }

    container.appendChild(row);
    if (role !== 'user' && typeof renderMathInElement === 'function') {
        try {
            renderMathInElement(row, {
                delimiters: [{ left: '$$', right: '$$', display: true }, { left: '$', right: '$', display: false }],
                throwOnError: false
            });
        } catch (e) {}
    }
    if (opts.forceScroll || role === 'user' || wasNearBottom) {
        scrollMessagesToBottom(true);
    } else {
        updateJumpLatestBtn();
    }
}

function escapeHtml(str) {
    return String(str).replace(/[&<>'"]/g, tag => ({
        '&': '&amp;', '<': '&lt;', '>': '&gt;', "'": '&#39;', '"': '&quot;'
    }[tag] || tag));
}

async function toggleCamera() {
    const c = document.getElementById('camera-container');
    const feed = document.getElementById('live-feed');
    const btn = document.getElementById('toggle-camera-btn');
    const nextState = !isCameraOpen;

    if (!nextState) {
        isCameraOpen = false;
        if (feed) feed.src = '';
        if (c) c.classList.add('hidden');
        if (btn) {
            btn.className = 'emw-btn';
            btn.innerHTML = '<i class="fa-solid fa-video"></i> <span>Live Camera</span>';
        }
        try {
            await fetch('/api/camera/toggle', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ active: false })
            });
        } catch (e) {}
        return;
    }

    try {
        const resp = await fetch('/api/camera/toggle', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ active: true })
        });
        if (!resp.ok) return;
    } catch (e) {
        return;
    }

    isCameraOpen = true;
    if (c) c.classList.remove('hidden');
    if (feed) feed.src = '/video_feed?t=' + Date.now();
    if (btn) {
        btn.className = 'emw-btn emw-btn-primary';
        btn.innerHTML = '<i class="fa-solid fa-video"></i> <span>Live On</span>';
    }
}

async function analyzeLiveCameraFrame() {
    if (!isCameraOpen) return;
    const inp = document.getElementById('user-input');
    const userNote = inp ? inp.value.trim() : '';
    if (inp) inp.value = '';
    appendMessage('user', userNote || 'Analyze what is on my live camera right now.');
    updateSphereState("thinking");

    try {
        const resp = await fetch('/api/camera/analyze_snapshot', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ prompt: userNote })
        });
        const data = await resp.json();
        if (data.reply) {
            lastUltronReply = data.reply;
            appendMessage('ultron', data.reply);
            updateOrbBubble(data.reply);
            if (data.action) renderVisualAction(data.action);
        } else if (data.error) {
            appendMessage('ultron', data.error);
            updateSphereState(isLiveVoiceActive ? "listening" : "idle");
        }
    } catch (err) {
        appendMessage('ultron', "Couldn't analyze camera frame right now, Sumit.");
        updateSphereState(isLiveVoiceActive ? "listening" : "idle");
    }
}

async function changeVoice(voiceName) {
    await fetch('/api/settings/voice', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ voice: voiceName }) });
}
async function changeAudioTarget(target) {
    await fetch('/api/settings/audio_target', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ target: target }) });
}

// ==========================================
// VOICE STATE MACHINE, AUDIO QUEUE & DIAGNOSTICS
// ==========================================
let voiceState = 'IDLE';
let listeningSessionSeq = 0;
let activeListeningSessionId = 0;
let recognitionRestartTimer = null;
let listeningWatchdogTimer = null;
let speechStallWatchdog = null;
let echoSettleTimer = null;
let paragraphPauseTimer = null;
let noSpeechStreak = 0;
let recognitionErrorStreak = 0;
let lastSpeechActivityAt = 0;

let audioQueue = [];
let seenAudioKeys = new Set();
let minValidUtteranceId = 0;
let isAudioQueueDraining = false;
let ultronSpeechEndedAt = 0;
let dirtyEchoUtterance = false;
let recentUltronUtterances = [];
let sttLang = localStorage.getItem('ultron_stt_lang') || 'en-IN';

const voiceDiag = {
    state: 'IDLE',
    sessionId: 0,
    listeningCycles: 0,
    chunksQueued: 0,
    chunksPlayed: 0,
    chunksCompleted: 0,
    chunksFailed: 0,
    lastFirstTokenMs: 0,
    lastFirstAudioMs: 0,
    transitions: [],
};

function setVoiceState(nextState, reason = '') {
    if (voiceState === nextState && !reason) return;
    const prev = voiceState;
    voiceState = nextState;
    voiceDiag.state = nextState;
    voiceDiag.transitions.push({ ts: Date.now(), from: prev, to: nextState, reason, sid: activeListeningSessionId });
    if (voiceDiag.transitions.length > 40) voiceDiag.transitions.shift();

    const map = {
        'IDLE': isVoiceMuted ? 'muted' : 'idle',
        'ERROR': 'error',
        'LISTENING': isVoiceMuted ? 'muted' : 'listening',
        'RECOVERING': isVoiceMuted ? 'muted' : 'listening',
        'PROCESSING': 'thinking',
        'RESPONDING': isVoiceMuted ? 'muted' : 'speaking',
    };
    updateSphereState(map[nextState] || (isVoiceMuted ? 'muted' : 'idle'));
    renderVoiceDiagnostics();
}

function renderVoiceDiagnostics() {
    const p = document.getElementById('diag-state-pill');
    if (p) p.textContent = voiceState;
    const sid = document.getElementById('diag-session-id');
    if (sid) sid.textContent = String(activeListeningSessionId);
    const cyc = document.getElementById('diag-listen-cycles');
    if (cyc) cyc.textContent = String(voiceDiag.listeningCycles);
    const tms = document.getElementById('diag-token-ms');
    if (tms) tms.textContent = voiceDiag.lastFirstTokenMs ? String(voiceDiag.lastFirstTokenMs) : '--';
    const ams = document.getElementById('diag-audio-ms');
    if (ams) ams.textContent = voiceDiag.lastFirstAudioMs ? String(voiceDiag.lastFirstAudioMs) : '--';
    const chk = document.getElementById('diag-chunks');
    if (chk) chk.textContent = `${audioQueue.length}/${voiceDiag.chunksPlayed}/${voiceDiag.chunksCompleted}/${voiceDiag.chunksFailed}`;
}

async function refreshServerVoiceDiag() {
    try {
        const r = await fetch('/api/voice/diagnostics');
        if (!r.ok) return;
        const d = await r.json();
        const el = document.getElementById('diag-server-line');
        if (el) {
            el.textContent = `Server: utt ${d.utterances_completed}/${d.utterances_started} | chunks ${d.chunks_generated} (retry ${d.chunks_retried}, fail ${d.chunks_failed}) | avg1st ${d.avg_first_chunk_ms}ms`;
        }
    } catch (e) {}
}

function recordUltronUtterance(text) {
    if (!text) return;
    lastUltronReply = text;
    const norm = normalizeWords(text).join(' ');
    if (norm) {
        recentUltronUtterances.push({ text: norm, words: normalizeWords(text), at: Date.now() });
        if (recentUltronUtterances.length > 3) recentUltronUtterances.shift();
    }
}

function normalizeWords(str) {
    return String(str).toLowerCase().replace(/[^a-z0-9\s]/g, ' ').split(/\s+/).filter(w => w.length > 0);
}

function isSelfEcho(transcript) {
    const words = normalizeWords(transcript);
    if (words.length === 0) return true;
    const cleanJoin = words.join(' ');
    const now = Date.now();
    const sinceEnd = ultronSpeechEndedAt > 0 ? (now - ultronSpeechEndedAt) : 99999;

    if (!isUltronSpeaking && !dirtyEchoUtterance && sinceEnd > 2400) return false;

    for (const entry of recentUltronUtterances) {
        if ((now - entry.at) > 15000) continue;
        if (entry.text.includes(cleanJoin) && (isUltronSpeaking || sinceEnd < 2200)) return true;
        const uSet = new Set(entry.words);
        let hits = 0;
        for (const w of words) { if (uSet.has(w)) hits++; }
        if (words.length >= 2 && (hits / words.length) >= 0.55) return true;
    }
    return false;
}

function changeSttLang(lang) {
    sttLang = lang;
    localStorage.setItem('ultron_stt_lang', lang);
    if (liveRecognition) liveRecognition.lang = lang;
    if (singleRecognition) singleRecognition.lang = lang;
}

function enqueueBrowserAudio(payload) {
    const item = (typeof payload === 'object' && payload !== null)
        ? payload
        : { audio_base64: arguments[0], mime_type: arguments[1] || 'audio/mp3', text: arguments[2] || '', utterance_id: 0, chunk_index: 0, is_final: true, paragraph_end: true };

    const uid = Number(item.utterance_id || 0);
    const cidx = Number(item.chunk_index || 0);
    if (uid > 0 && uid < minValidUtteranceId) return;
    const dedupKey = uid > 0 ? `${uid}:${cidx}` : `${Date.now()}:${cidx}:${(item.text || '').slice(0, 20)}`;
    if (uid > 0 && seenAudioKeys.has(dedupKey)) return;
    if (uid > 0) seenAudioKeys.add(dedupKey);
    if (seenAudioKeys.size > 200) seenAudioKeys.clear();

    if (cidx === 0 && item.latency_ms) voiceDiag.lastFirstAudioMs = Math.round(item.latency_ms);
    voiceDiag.chunksQueued++;

    audioQueue.push({
        base64: item.audio_base64 || '',
        mimeType: item.mime_type || 'audio/mp3',
        text: item.text || '',
        utteranceId: uid,
        chunkIndex: cidx,
        isFinal: item.is_final !== false,
        paragraphEnd: Boolean(item.paragraph_end),
    });
    audioQueue.sort((a, b) => (a.utteranceId - b.utteranceId) || (a.chunkIndex - b.chunkIndex));
    renderVoiceDiagnostics();
    drainAudioQueue();
}

function finishSpeechSession() {
    if (speechStallWatchdog) { clearTimeout(speechStallWatchdog); speechStallWatchdog = null; }
    isAudioQueueDraining = false;
    isUltronSpeaking = false;
    ultronSpeechEndedAt = Date.now();
    const ind = document.getElementById('audio-indicator');
    if (ind) ind.classList.add('hidden');

    if (echoSettleTimer) clearTimeout(echoSettleTimer);
    echoSettleTimer = setTimeout(() => {
        if (!isUltronSpeaking) {
            dirtyEchoUtterance = false;
            if (isLiveVoiceActive) {
                setVoiceState('LISTENING', 'tts_finished');
                if (!liveRecognition) startLiveRecognitionCycle();
            } else {
                setVoiceState('IDLE', 'tts_finished');
            }
        }
    }, 650);
}

function drainAudioQueue() {
    if (isAudioQueueDraining || audioQueue.length === 0) return;
    if (paragraphPauseTimer) { clearTimeout(paragraphPauseTimer); paragraphPauseTimer = null; }
    if (speechStallWatchdog) { clearTimeout(speechStallWatchdog); speechStallWatchdog = null; }

    isAudioQueueDraining = true;
    isUltronSpeaking = true;
    dirtyEchoUtterance = true;
    setVoiceState('RESPONDING', 'audio_chunk_playing');
    const ind = document.getElementById('audio-indicator');
    if (ind) ind.classList.remove('hidden');

    const item = audioQueue.shift();
    voiceDiag.chunksPlayed++;
    renderVoiceDiagnostics();

    const onChunkDone = (hadError = false) => {
        if (hadError) voiceDiag.chunksFailed++;
        else voiceDiag.chunksCompleted++;
        isAudioQueueDraining = false;
        renderVoiceDiagnostics();

        if (audioQueue.length > 0) {
            const pauseMs = item.paragraphEnd ? 320 : 25;
            paragraphPauseTimer = setTimeout(() => drainAudioQueue(), pauseMs);
        } else if (item.isFinal) {
            finishSpeechSession();
        } else {
            speechStallWatchdog = setTimeout(() => {
                if (isUltronSpeaking && audioQueue.length === 0) finishSpeechSession();
            }, 12000);
        }
    };

    if (item.mimeType === 'browser-instant' && 'speechSynthesis' in window) {
        const utter = new SpeechSynthesisUtterance(item.text);
        utter.rate = 1.04;
        utter.pitch = 0.96;
        const voices = window.speechSynthesis.getVoices() || [];
        const malePref = voices.find(v => /male|david|mark|daniel|guy|prabhat|rishi|google uk english male/i.test(v.name) && /en/i.test(v.lang))
                      || voices.find(v => /en/i.test(v.lang));
        if (malePref) utter.voice = malePref;
        utter.onend = () => onChunkDone(false);
        utter.onerror = () => onChunkDone(true);
        window.speechSynthesis.speak(utter);
        return;
    }

    if (!item.base64) { onChunkDone(true); return; }
    const audio = document.getElementById('ultron-audio');
    audio.muted = Boolean(isVoiceMuted);
    ensureOutputAnalyser(audio);
    audio.src = `data:${item.mimeType};base64,${item.base64}`;
    audio.onended = () => onChunkDone(false);
    audio.onerror = () => onChunkDone(true);
    audio.play().catch(() => onChunkDone(true));
}

function clearLocalAudioQueue(reason = 'local_stop') {
    if (paragraphPauseTimer) { clearTimeout(paragraphPauseTimer); paragraphPauseTimer = null; }
    if (speechStallWatchdog) { clearTimeout(speechStallWatchdog); speechStallWatchdog = null; }
    if (echoSettleTimer) { clearTimeout(echoSettleTimer); echoSettleTimer = null; }
    audioQueue = [];
    isAudioQueueDraining = false;
    isUltronSpeaking = false;
    dirtyEchoUtterance = false;
    ultronSpeechEndedAt = Date.now();
    const audio = document.getElementById('ultron-audio');
    if (audio) {
        audio.onended = null;
        audio.onerror = null;
        try { audio.pause(); audio.removeAttribute('src'); audio.load(); } catch (e) {}
    }
    if ('speechSynthesis' in window) { try { window.speechSynthesis.cancel(); } catch (e) {} }
    const ind = document.getElementById('audio-indicator');
    if (ind) ind.classList.add('hidden');
    renderVoiceDiagnostics();
}

function stopAllUltronAudio() {
    minValidUtteranceId += 1;
    clearLocalAudioQueue('user_interrupt');
    fetch('/api/voice/interrupt', { method: 'POST' })
        .then(r => r.ok ? r.json() : null)
        .then(d => {
            if (d && d.min_utterance_id && d.min_utterance_id > minValidUtteranceId) {
                minValidUtteranceId = d.min_utterance_id;
            }
        })
        .catch(() => {});
}

function cleanupRecognition() {
    if (recognitionRestartTimer) { clearTimeout(recognitionRestartTimer); recognitionRestartTimer = null; }
    if (listeningWatchdogTimer) { clearTimeout(listeningWatchdogTimer); listeningWatchdogTimer = null; }
    if (liveRecognition) {
        const old = liveRecognition;
        liveRecognition = null;
        old.onstart = old.onaudiostart = old.onsoundstart = old.onresult = old.onerror = old.onend = null;
        try { old.abort(); } catch (e) { try { old.stop(); } catch (e2) {} }
    }
}

function resetListeningWatchdog(sid) {
    if (listeningWatchdogTimer) clearTimeout(listeningWatchdogTimer);
    lastSpeechActivityAt = Date.now();
    listeningWatchdogTimer = setTimeout(() => {
        if (!isLiveVoiceActive || sid !== activeListeningSessionId) return;
        if (voiceState !== 'LISTENING') return;
        noSpeechStreak += 1;
        if (noSpeechStreak >= 3) {
            exitLiveSphereMode("Paused after silence — tap Voice Studio anytime to resume.");
            return;
        }
        setVoiceState('RECOVERING', 'silence_watchdog_recycle');
        cleanupRecognition();
        startLiveRecognitionCycle();
    }, 22000);
}

function showVoiceNotice(msg) {
    updateOrbBubble(msg);
    const bar = document.getElementById('voice-error-banner');
    const txt = document.getElementById('voice-error-text');
    if (bar && txt) {
        txt.textContent = msg;
        bar.classList.remove('hidden');
    }
}

function clearVoiceNotice() {
    const bar = document.getElementById('voice-error-banner');
    if (bar) bar.classList.add('hidden');
}

function toggleLiveSphereFromOrb() {
    if (isLiveVoiceActive) exitLiveSphereMode();
    else enterLiveSphereMode();
}

async function enterLiveSphereMode() {
    if (!('webkitSpeechRecognition' in window) && !('SpeechRecognition' in window)) {
        setVoiceState('ERROR', 'speech_api_unsupported');
        showVoiceNotice("Live voice requires Chrome or Edge. You can keep typing below!");
        return;
    }
    clearVoiceNotice();
    isLiveVoiceActive = true;
    noSpeechStreak = 0;
    recognitionErrorStreak = 0;
    const orbBtn = document.getElementById('orb-voice-btn');
    if (orbBtn) orbBtn.setAttribute('aria-pressed', 'true');
    const textBar = document.getElementById('text-input-bar');
    const liveBar = document.getElementById('live-call-bar');
    if (textBar) textBar.classList.add('hidden');
    if (liveBar) liveBar.classList.remove('hidden');

    startLiveRecognitionCycle();
    startMicAnalyser().catch(() => {});
    setVoiceState('LISTENING', 'live_call_started');
    updateOrbBubble("I'm listening, Sumit...");

    try { if ('wakeLock' in navigator) wakeLock = await navigator.wakeLock.request('screen'); } catch (e) {}
}

function exitLiveSphereMode(statusMessage = null, isError = false) {
    isLiveVoiceActive = false;
    activeListeningSessionId = ++listeningSessionSeq;
    cleanupRecognition();
    stopMicAnalyser();
    if (activeChatAbortController) {
        try { activeChatAbortController.abort(); } catch (e) {}
        activeChatAbortController = null;
    }
    const orbBtn = document.getElementById('orb-voice-btn');
    if (orbBtn) orbBtn.setAttribute('aria-pressed', 'false');
    const liveBar = document.getElementById('live-call-bar');
    const textBar = document.getElementById('text-input-bar');
    if (liveBar) liveBar.classList.add('hidden');
    if (textBar) textBar.classList.remove('hidden');
    if (wakeLock) { try { wakeLock.release(); } catch (e) {} wakeLock = null; }
    setVoiceState(isError ? 'ERROR' : 'IDLE', isError ? 'live_call_error_exit' : 'live_call_stopped');
    updateOrbBubble(statusMessage || "Ready for voice or text");
}

function startLiveRecognitionCycle() {
    if (!isLiveVoiceActive) return;
    cleanupRecognition();
    const SpeechRec = window.SpeechRecognition || window.webkitSpeechRecognition;
    if (!SpeechRec) return;

    const mySid = ++listeningSessionSeq;
    activeListeningSessionId = mySid;
    voiceDiag.listeningCycles += 1;
    const rec = new SpeechRec();
    liveRecognition = rec;
    rec.continuous = true;
    rec.interimResults = true;
    rec.maxAlternatives = 3;
    rec.lang = sttLang;

    let fatalErrorHandled = false;

    rec.onstart = () => {
        if (mySid !== activeListeningSessionId) return;
        recognitionErrorStreak = 0;
        resetListeningWatchdog(mySid);
        if (voiceState === 'RECOVERING') setVoiceState('LISTENING', 'rec_restarted');
    };

    rec.onaudiostart = () => {
        if (mySid !== activeListeningSessionId) return;
        resetListeningWatchdog(mySid);
    };

    rec.onresult = (e) => {
        if (mySid !== activeListeningSessionId) return;
        resetListeningWatchdog(mySid);

        const lastIdx = e.results.length - 1;
        const resultObj = e.results[lastIdx];
        const picked = pickBestTranscript(resultObj);
        const transcript = picked.text;
        const sinceEnd = Date.now() - ultronSpeechEndedAt;

        if (isUltronSpeaking || sinceEnd < 850) {
            dirtyEchoUtterance = true;
            const low = transcript.toLowerCase();
            if ((low.includes("ultron stop") || low === "stop" || low.includes("stop speaking") || low.includes("quiet") || low.includes("wait")) && picked.confidence >= 0.50) {
                stopAllUltronAudio();
                dirtyEchoUtterance = false;
                setVoiceState('LISTENING', 'user_barge_in');
            }
            return;
        }

        if (voiceState === 'PROCESSING') return;

        userVoiceEnergy = 0.85;
        if (!resultObj.isFinal && transcript.length > 0) {
            noSpeechStreak = 0;
            updateOrbBubble('Heard: ' + transcript);
        }

        if (resultObj.isFinal) {
            if (picked.confidence > 0 && picked.confidence < 0.35 && normalizeWords(transcript).length <= 2) {
                dirtyEchoUtterance = false;
                return;
            }
            if (isSelfEcho(transcript)) {
                dirtyEchoUtterance = false;
                return;
            }
            dirtyEchoUtterance = false;
            noSpeechStreak = 0;
            if (transcript.length > 1) {
                document.getElementById('user-input').value = transcript;
                sendMessage(null);
            }
        }
    };

    rec.onerror = (e) => {
        if (mySid !== activeListeningSessionId) return;
        if (e.error === 'language-not-supported' && sttLang !== 'en-US') {
            sttLang = 'en-US';
            rec.lang = 'en-US';
            return;
        }
        if (e.error === 'not-allowed' || e.error === 'service-not-allowed') {
            fatalErrorHandled = true;
            const msg = window.location.protocol === 'http:'
                ? 'Mic blocked on HTTP. Switch to HTTPS (8443) or allow mic.'
                : 'Microphone permission denied. Allow mic in browser settings.';
            showVoiceNotice(msg);
            exitLiveSphereMode(msg, true);
            return;
        }
        if (e.error === 'audio-capture') {
            fatalErrorHandled = true;
            const msg = 'No microphone detected or mic is busy in another app.';
            showVoiceNotice(msg);
            exitLiveSphereMode(msg, true);
            return;
        }
        if (e.error === 'no-speech') {
            noSpeechStreak += 1;
            return;
        }
        recognitionErrorStreak += 1;
        if (recognitionErrorStreak >= 5) {
            fatalErrorHandled = true;
            const msg = 'Voice service unavailable right now. Type below or retry Live Call.';
            showVoiceNotice(msg);
            exitLiveSphereMode(msg, true);
        }
    };

    rec.onend = () => {
        if (mySid !== activeListeningSessionId || fatalErrorHandled) return;
        liveRecognition = null;
        if (listeningWatchdogTimer) { clearTimeout(listeningWatchdogTimer); listeningWatchdogTimer = null; }
        if (!isLiveVoiceActive) return;

        if (noSpeechStreak >= 3) {
            exitLiveSphereMode("Paused after silence — tap Voice Studio anytime to resume.");
            return;
        }

        const delay = recognitionErrorStreak > 0 ? Math.min(1500, 350 * recognitionErrorStreak) : 140;
        if (voiceState === 'LISTENING') setVoiceState('RECOVERING', 'rec_cycle_restart');
        recognitionRestartTimer = setTimeout(() => {
            if (isLiveVoiceActive && mySid === activeListeningSessionId) {
                startLiveRecognitionCycle();
                if (voiceState === 'RECOVERING') setVoiceState('LISTENING', 'rec_cycle_resumed');
            }
        }, delay);
    };

    try {
        rec.start();
    } catch (e) {
        recognitionErrorStreak += 1;
        cleanupRecognition();
        if (isLiveVoiceActive && recognitionErrorStreak < 5) {
            setVoiceState('RECOVERING', 'rec_start_retry');
            recognitionRestartTimer = setTimeout(() => {
                if (isLiveVoiceActive) startLiveRecognitionCycle();
            }, 350 * recognitionErrorStreak);
        } else {
            exitLiveSphereMode('Voice recognition could not start.', true);
        }
    }
}

function updateSphereState(state) {
    sphereMode = state;
    const dot = document.getElementById('sphere-status-dot');
    const txt = document.getElementById('sphere-status-text');
    const badge = document.getElementById('emw-wave-state-badge');
    if (state === "listening") {
        if (dot) dot.className = "emw-dot";
        if (txt) txt.textContent = "LISTENING TO MIC";
        if (badge) { badge.textContent = "LISTENING"; badge.className = "emw-badge emw-badge-ok"; }
    } else if (state === "speaking") {
        if (dot) dot.className = "emw-dot";
        if (txt) txt.textContent = "ULTRON SPEAKING";
        if (badge) { badge.textContent = "SPEAKING"; badge.className = "emw-badge emw-badge-accent"; }
    } else if (state === "thinking") {
        if (dot) dot.className = "emw-dot reconnecting";
        if (txt) txt.textContent = "PROCESSING";
        if (badge) { badge.textContent = "PROCESSING"; badge.className = "emw-badge emw-badge-accent"; }
    } else if (state === "muted") {
        if (dot) dot.className = "emw-dot offline";
        if (txt) txt.textContent = "AUDIO MUTED";
        if (badge) { badge.textContent = "MUTED"; badge.className = "emw-badge"; }
    } else if (state === "error") {
        if (dot) dot.className = "emw-dot offline";
        if (txt) txt.textContent = "VOICE ERROR";
        if (badge) { badge.textContent = "ERROR"; badge.className = "emw-badge emw-badge-danger"; }
    } else {
        if (dot) dot.className = "emw-dot";
        if (txt) txt.textContent = "TAP WAVE FOR LIVE VOICE";
        if (badge) { badge.textContent = "IDLE"; badge.className = "emw-badge"; }
    }
}

function pickBestTranscript(resultObj) {
    let best = resultObj[0].transcript.trim();
    let bestScore = resultObj[0].confidence || 0.7;
    const domainHint = /\b(?:ultron|study|mode|timer|chemistry|physics|math|calculus|youtube|spotify|quiz|cornell|solve|calendar)\b/i;

    for (let i = 0; i < resultObj.length; i++) {
        const cand = resultObj[i].transcript.trim();
        const conf = resultObj[i].confidence || 0.5;
        if (domainHint.test(cand) && conf >= 0.45) return { text: cand, confidence: conf };
        if (conf > bestScore) { best = cand; bestScore = conf; }
    }
    return { text: best, confidence: bestScore };
}

let spherePhase = 0;
let userVoiceEnergy = 0;
let isVoiceMuted = false;
let audioWaveCtx = null;
let micAnalyser = null;
let micSource = null;
let micStream = null;
let micFreqData = null;
let outputAnalyser = null;
let outputSourceAttached = false;
let outputFreqData = null;

function ensureAudioWaveContext() {
    if (audioWaveCtx) {
        if (audioWaveCtx.state === 'suspended') {
            audioWaveCtx.resume().catch(() => {});
        }
        return audioWaveCtx;
    }
    const AC = window.AudioContext || window.webkitAudioContext;
    if (!AC) return null;
    audioWaveCtx = new AC();
    return audioWaveCtx;
}

async function startMicAnalyser() {
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) return;
    stopMicAnalyser();
    try {
        const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
        if (!isLiveVoiceActive) {
            stream.getTracks().forEach((t) => t.stop());
            return;
        }
        const ctx = ensureAudioWaveContext();
        if (!ctx) {
            stream.getTracks().forEach((t) => t.stop());
            return;
        }
        micStream = stream;
        micSource = ctx.createMediaStreamSource(stream);
        micAnalyser = ctx.createAnalyser();
        micAnalyser.fftSize = 256;
        micAnalyser.smoothingTimeConstant = 0.75;
        micSource.connect(micAnalyser);
        micFreqData = new Uint8Array(micAnalyser.frequencyBinCount);
    } catch (e) {
        // Permission denied or unavailable; SpeechRecognition error handler handles user feedback
    }
}

function stopMicAnalyser() {
    if (micSource) {
        try { micSource.disconnect(); } catch (e) {}
        micSource = null;
    }
    if (micStream) {
        try { micStream.getTracks().forEach((t) => t.stop()); } catch (e) {}
        micStream = null;
    }
    micAnalyser = null;
    micFreqData = null;
}

function ensureOutputAnalyser(audioEl) {
    if (!audioEl || outputSourceAttached) return;
    const ctx = ensureAudioWaveContext();
    if (!ctx || ctx.state !== 'running') return;
    try {
        const src = ctx.createMediaElementSource(audioEl);
        outputAnalyser = ctx.createAnalyser();
        outputAnalyser.fftSize = 256;
        outputAnalyser.smoothingTimeConstant = 0.72;
        src.connect(outputAnalyser);
        outputAnalyser.connect(ctx.destination);
        outputFreqData = new Uint8Array(outputAnalyser.frequencyBinCount);
        outputSourceAttached = true;
    } catch (e) {}
}

function toggleVoiceMute() {
    isVoiceMuted = !isVoiceMuted;
    const btn = document.getElementById('emw-voice-mute-btn');
    const audio = document.getElementById('ultron-audio');
    if (audio) audio.muted = isVoiceMuted;
    if (isVoiceMuted && 'speechSynthesis' in window) {
        try { window.speechSynthesis.cancel(); } catch (e) {}
    }
    if (btn) {
        btn.setAttribute('aria-pressed', String(isVoiceMuted));
        btn.innerHTML = isVoiceMuted
            ? '<i class="fa-solid fa-volume-xmark"></i>'
            : '<i class="fa-solid fa-volume-high"></i>';
    }
    setVoiceState(voiceState, isVoiceMuted ? 'user_muted' : 'user_unmuted');
}

function initSphereVisualizer() {
    const canvas = document.getElementById('sphere-canvas');
    if (!canvas) return;
    const ctx = canvas.getContext('2d');
    const ribbons = 4;

    function sampleAnalyserBins(analyser, buf) {
        if (!analyser || !buf) return 0;
        analyser.getByteFrequencyData(buf);
        let sum = 0;
        const limit = Math.min(48, buf.length);
        for (let i = 0; i < limit; i++) sum += buf[i];
        return sum / (limit * 255);
    }

    function render() {
        spherePhase += 0.045;
        userVoiceEnergy *= 0.88;
        const w = canvas.width;
        const h = canvas.height;
        const cy = h / 2;
        ctx.clearRect(0, 0, w, h);

        let energy = 0.04;
        let palette = ['rgba(212, 163, 89, 0.42)', 'rgba(212, 163, 89, 0.22)'];
        let mode = isVoiceMuted ? 'muted' : sphereMode;

        if (mode === 'listening') {
            const micLevel = sampleAnalyserBins(micAnalyser, micFreqData);
            energy = Math.max(0.06, Math.min(1.0, micLevel * 2.4 + userVoiceEnergy * 0.45));
            palette = ['rgba(111, 169, 130, 0.92)', 'rgba(164, 217, 181, 0.45)'];
        } else if (mode === 'speaking') {
            const outLevel = sampleAnalyserBins(outputAnalyser, outputFreqData);
            const fallbackEnv = 0.28 + Math.abs(Math.sin(spherePhase * 1.9)) * 0.32;
            energy = outputFreqData && outLevel > 0.01 ? Math.min(1.0, outLevel * 2.2) : fallbackEnv;
            palette = ['rgba(230, 190, 125, 0.95)', 'rgba(124, 164, 196, 0.55)'];
        } else if (mode === 'thinking') {
            energy = 0.22 + Math.sin(spherePhase * 2.2) * 0.08;
            palette = ['rgba(217, 155, 67, 0.85)', 'rgba(230, 190, 125, 0.35)'];
        } else if (mode === 'muted') {
            energy = 0.015;
            palette = ['rgba(126, 120, 111, 0.45)', 'rgba(126, 120, 111, 0.20)'];
        } else if (mode === 'error') {
            energy = 0.14;
            palette = ['rgba(217, 107, 107, 0.85)', 'rgba(217, 107, 107, 0.30)'];
        }

        const activeBuf = mode === 'listening' ? micFreqData : (mode === 'speaking' ? outputFreqData : null);

        // Subtle center baseline
        ctx.strokeStyle = 'rgba(244, 240, 232, 0.08)';
        ctx.lineWidth = 1;
        ctx.beginPath();
        ctx.moveTo(10, cy);
        ctx.lineTo(w - 10, cy);
        ctx.stroke();

        for (let r = 0; r < ribbons; r++) {
            const ratio = 1 - r / ribbons;
            ctx.strokeStyle = r === 0 ? palette[0] : palette[1];
            ctx.lineWidth = r === 0 ? 2.1 : 1.25;
            if (mode === 'muted') ctx.setLineDash([4, 5]);
            else ctx.setLineDash([]);

            ctx.beginPath();
            const steps = 64;
            for (let i = 0; i <= steps; i++) {
                const t = i / steps;
                const x = 10 + t * (w - 20);
                const envelope = Math.sin(t * Math.PI); // Smooth tapered ends
                let binBoost = 1.0;
                if (activeBuf && activeBuf.length > 0) {
                    const bIdx = Math.min(activeBuf.length - 1, Math.floor(t * 32));
                    binBoost = 0.65 + (activeBuf[bIdx] / 255) * 1.6;
                }
                const freq = 2.4 + r * 0.9;
                const speed = spherePhase * (1.1 + r * 0.25);
                const amp = (h * 0.34) * energy * envelope * ratio * binBoost;
                const y = cy + Math.sin(t * Math.PI * freq + speed + r * 0.8) * amp;
                if (i === 0) ctx.moveTo(x, y);
                else ctx.lineTo(x, y);
            }
            ctx.stroke();
        }
        ctx.setLineDash([]);

        if (!(window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches)) {
            sphereAnimationId = requestAnimationFrame(render);
        }
    }
    render();
}

function toggleVoiceInputOnce() {
    if (!('webkitSpeechRecognition' in window) && !('SpeechRecognition' in window)) {
        showVoiceNotice("Voice input requires Chrome or Edge. You can type below!");
        return;
    }
    if (isLiveVoiceActive) return;
    clearVoiceNotice();
    if (!singleRecognition) {
        const SpeechRec = window.SpeechRecognition || window.webkitSpeechRecognition;
        singleRecognition = new SpeechRec();
        singleRecognition.continuous = false;
        singleRecognition.interimResults = false;
        singleRecognition.maxAlternatives = 3;
        singleRecognition.lang = sttLang;
        const micBtn = document.getElementById('mic-btn');
        singleRecognition.onstart = () => { if (micBtn) micBtn.classList.add('emw-btn-primary'); };
        singleRecognition.onresult = (e) => {
            const picked = pickBestTranscript(e.results[0]);
            document.getElementById('user-input').value = picked.text;
            sendMessage(null);
        };
        singleRecognition.onerror = (e) => {
            if (micBtn) micBtn.classList.remove('emw-btn-primary');
            if (e.error === 'not-allowed' || e.error === 'service-not-allowed') {
                showVoiceNotice(window.location.protocol === 'http:' ? 'Mic blocked on HTTP. Switch to HTTPS (8443) or allow mic.' : 'Microphone permission denied.');
            } else if (e.error === 'audio-capture') {
                showVoiceNotice('No microphone detected or mic is busy.');
            } else if (e.error === 'no-speech') {
                updateOrbBubble('No speech heard — tap mic again anytime.');
            }
        };
        singleRecognition.onend = () => { if (micBtn) micBtn.classList.remove('emw-btn-primary'); };
    }
    singleRecognition.lang = sttLang;
    try { singleRecognition.start(); } catch (e) {}
}

function clearChat() {
    createMainConversation().catch((err) => setMainConversationStatus(err.message || 'Could not start a new conversation.', true));
}

window.addEventListener('beforeunload', () => {
    cleanupRecognition();
    stopMicAnalyser();
    clearLocalAudioQueue('unload');
    if (sphereAnimationId) cancelAnimationFrame(sphereAnimationId);
});

document.addEventListener('DOMContentLoaded', async () => {
    if (window.location.protocol === 'http:') {
        const banner = document.getElementById('https-banner');
        const link = document.getElementById('https-link');
        if (banner && link) {
            link.href = `https://${window.location.hostname}:8443/`;
            banner.classList.remove('hidden');
        }
    }
    const langSel = document.getElementById('stt-lang-select');
    if (langSel) langSel.value = sttLang;
    initSphereVisualizer();
    updateLiveClockAndGreeting();
    setInterval(updateLiveClockAndGreeting, 15000);
    connectWebSocket();
    initializeMainConversations().catch((err) => setMainConversationStatus(err.message || 'Conversation history could not be loaded.', true));

    const conversationList = document.getElementById('main-conversation-list');
    if (conversationList) conversationList.addEventListener('click', async (ev) => {
        const open = ev.target.closest('[data-main-conversation-open]');
        const rename = ev.target.closest('[data-main-conversation-rename]');
        const archive = ev.target.closest('[data-main-conversation-archive]');
        const remove = ev.target.closest('[data-main-conversation-delete]');
        try {
            if (open) await loadMainConversation(open.dataset.mainConversationOpen);
            else if (rename) {
                const item = mainConversationItems.find((x) => x.id === rename.dataset.mainConversationRename);
                const title = window.prompt('Rename conversation', item ? item.title : '');
                if (title && item) {
                    await mainConversationClient.update(item.id, { title });
                    await refreshMainConversationList(document.getElementById('main-conversation-search').value);
                }
            } else if (archive) {
                const id = archive.dataset.mainConversationArchive;
                await mainConversationClient.update(id, { archived: true });
                if (activeMainConversationId === id) await createMainConversation();
                await refreshMainConversationList(document.getElementById('main-conversation-search').value);
            } else if (remove) {
                const id = remove.dataset.mainConversationDelete;
                await mainConversationClient.remove(id);
                if (activeMainConversationId === id) await createMainConversation();
                await refreshMainConversationList(document.getElementById('main-conversation-search').value);
                setMainConversationStatus('Conversation moved to recoverable trash.');
            }
        } catch (err) { setMainConversationStatus(err.message || 'Conversation update failed.', true); }
    });

    const loadOlderBtn = document.getElementById('main-load-older');
    if (loadOlderBtn) loadOlderBtn.addEventListener('click', () => {
        loadOlderMainMessages().catch((err) => setMainConversationStatus(err.message || 'Earlier messages could not be loaded.', true));
    });

    const pinConversationBtn = document.getElementById('main-pin-conversation');
    if (pinConversationBtn) pinConversationBtn.addEventListener('click', async () => {
        const item = mainConversationItems.find((x) => x.id === activeMainConversationId);
        if (!item) return;
        try {
            await mainConversationClient.update(item.id, { pinned: !item.pinned });
            await refreshMainConversationList(document.getElementById('main-conversation-search').value);
            setMainConversationStatus(item.pinned ? 'Unpinned' : 'Pinned');
        } catch (err) { setMainConversationStatus(err.message, true); }
    });

    const conversationSearch = document.getElementById('main-conversation-search');
    if (conversationSearch) {
        let searchTimer = null;
        conversationSearch.addEventListener('input', () => {
            clearTimeout(searchTimer);
            searchTimer = setTimeout(() => refreshMainConversationList(conversationSearch.value.trim()), 250);
        });
    }

    const userInput = document.getElementById('user-input');
    if (userInput) userInput.addEventListener('input', async () => {
        try {
            await mainConversationClient.saveDraft(activeMainConversationId, userInput.value);
            mainUnsentCount = await mainConversationClient.pendingCount();
        } catch (err) { setMainConversationStatus('Could not save offline draft.', true); }
    });

    const messagesContainer = document.getElementById('messages-container');
    const jumpLatestBtn = document.getElementById('emw-jump-latest-btn');
    if (messagesContainer) {
        messagesContainer.addEventListener('scroll', updateJumpLatestBtn, { passive: true });
    }
    if (jumpLatestBtn) {
        jumpLatestBtn.addEventListener('click', () => scrollMessagesToBottom(true, true));
    }
    if (messagesContainer) messagesContainer.addEventListener('click', async (ev) => {
        const resume = ev.target.closest('[data-main-resume]');
        if (!resume || !activeMainConversationId) return;
        try {
            const result = await mainConversationClient.messages(activeMainConversationId, { limit: 100 });
            const assistant = result.messages.find((x) => x.id === resume.dataset.mainResume);
            const user = result.messages.find((x) => x.id === resume.dataset.mainUser);
            if (!assistant || !user) throw new Error('The saved response could not be found.');
            await runMainAssistantTurn(user.content, activeMainConversationId, user.id, assistant.id);
        } catch (err) { setMainConversationStatus(err.message || 'Could not resume response.', true); }
    });

    // Thread drawer toggle (mobile/desktop)
    const threadsToggleBtn = document.getElementById('emw-threads-toggle');
    const threadsPane = document.getElementById('emw-threads-pane');
    if (threadsToggleBtn && threadsPane) {
        threadsToggleBtn.addEventListener('click', () => {
            threadsPane.classList.toggle('collapsed');
        });
    }

    // Mode Switcher buttons (direct API switch without polluting chat history)
    document.querySelectorAll('[data-mode-btn]').forEach((btn) => {
        btn.addEventListener('click', async () => {
            const m = btn.dataset.modeBtn || 'normal';
            try {
                const resp = await fetch('/api/mode', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    credentials: 'same-origin',
                    body: JSON.stringify({ mode: m }),
                });
                if (resp.ok) {
                    const data = await resp.json();
                    if (data.state) applyModeAndTimers(data.state);
                }
            } catch (e) {}
        });
    });

    window.addEventListener('beforeunload', (ev) => {
        if (mainUnsentCount > 0) {
            ev.preventDefault();
            ev.returnValue = '';
        }
    });

    document.addEventListener('paste', (ev) => {
        const items = (ev.clipboardData || {}).items || [];
        for (const item of items) {
            if (item.type && item.type.startsWith('image/')) {
                const file = item.getAsFile();
                if (file) queueImageFile(file);
                break;
            }
        }
    });
    if (messagesContainer) {
        messagesContainer.addEventListener('dragover', (ev) => ev.preventDefault());
        messagesContainer.addEventListener('drop', (ev) => {
            ev.preventDefault();
            const file = ev.dataTransfer && ev.dataTransfer.files && ev.dataTransfer.files[0];
            if (file && file.type.startsWith('image/')) queueImageFile(file);
        });
    }

    window.addEventListener('offline', () => {
        setSocketBadge('offline');
        if (ws) { try { ws.close(); } catch (e) {} }
    });
    window.addEventListener('online', () => {
        wsReconnectDelay = 1500;
        setSocketBadge('reconnecting');
        connectWebSocket();
        flushMainOutbox().catch((err) => setMainConversationStatus(err.message || 'Queued messages could not sync.', true));
    });

    try {
        const res = await fetch('/api/status');
        if (res.status === 401) { window.location.reload(); return; }
        const st = await res.json();
        if (st.mode_state) applyModeAndTimers(st.mode_state);
        if (st.vision) updateSensoryHUD(st.vision, st.activity);
        if (st.study_summary) updateProgressAndInsights(st.study_summary, st.learned_insights);
        if (st.network) updateNetworkStatusHUD(st.network);
    } catch (e) {}

    const drawer = document.getElementById('unified-hub-drawer');
    if (drawer) drawer.addEventListener('click', () => toggleUnifiedHub(false));
    document.addEventListener('keydown', (e) => {
        if (e.key === 'Escape' && drawer && !drawer.classList.contains('hidden')) toggleUnifiedHub(false);
    });
    refreshUnifiedHub();
});

function updateNetworkStatusHUD(net) {
    if (!net) return;
    const badge = document.getElementById('lan-status-badge');
    const addrEl = document.getElementById('lan-address-text');
    const hostActions = document.getElementById('lan-host-actions');
    const logoutBtn = document.getElementById('lan-logout-btn');
    if (net.lan_access_enabled) {
        if (badge) {
            badge.textContent = 'LAN Active (HTTPS)';
            badge.className = 'emw-badge emw-badge-ok';
        }
        const addrs = (net.lan_urls || []).concat(net.hostname_url ? [net.hostname_url] : []);
        if (addrEl && addrs.length) {
            addrEl.textContent = addrs.join(' • ');
            addrEl.classList.remove('hidden');
        }
        if (hostActions && net.is_loopback_client) hostActions.classList.remove('hidden');
        if (logoutBtn) logoutBtn.classList.remove('hidden');
    } else {
        if (badge) badge.textContent = 'Localhost Only';
        if (addrEl) addrEl.classList.add('hidden');
        if (hostActions) hostActions.classList.add('hidden');
        if (logoutBtn) logoutBtn.classList.remove('hidden');
    }
}

async function revokeRemoteSessions() {
    const resp = await fetch('/api/auth/revoke-sessions', { method: 'POST' });
    if (resp.ok) updateOrbBubble('All remote LAN sessions revoked.');
}

async function logoutSession() {
    try {
        const client = await mainConversationReady;
        const pending = await client.pendingCount();
        if (pending > 0 && !window.confirm(`${pending} unsent message or draft${pending === 1 ? '' : 's'} remain on this device. Log out anyway?`)) return;
    } catch (err) {
        if (!window.confirm('Offline message status could not be checked. Log out anyway?')) return;
    }
    await fetch('/api/auth/logout', { method: 'POST' });
    window.location.reload();
}

// === Unified Hub & Inspector Today's Brief ===
let _unifiedHubCache = null;

function _hubEscape(str) {
    return String(str ?? '')
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;')
        .replace(/'/g, '&#39;');
}

function toggleUnifiedHub(forceState) {
    const drawer = document.getElementById('unified-hub-drawer');
    const btn = document.getElementById('unified-hub-btn');
    if (!drawer) return;
    const willOpen = typeof forceState === 'boolean' ? forceState : drawer.classList.contains('hidden');
    drawer.classList.toggle('hidden', !willOpen);
    if (btn) btn.setAttribute('aria-expanded', String(willOpen));
    if (willOpen) refreshUnifiedHub();
}

async function refreshUnifiedHub() {
    const body = document.getElementById('unified-hub-body');
    const briefEl = document.getElementById('emw-brief-body');
    try {
        const resp = await fetch('/api/dashboard/unified');
        if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
        const data = await resp.json();
        _unifiedHubCache = data;
        updateUnifiedHubBadge(data);
        if (body) renderUnifiedHub(data, body);
        if (briefEl) renderInspectorBrief(data, briefEl);
    } catch (err) {
        if (body) {
            body.innerHTML = `<div class="emw-badge emw-badge-danger">Unable to load unified dashboard (${_hubEscape(err.message)}).</div>`;
        }
        if (briefEl) {
            briefEl.innerHTML = `<div style="font-size:12px; color:var(--emw-ink-muted);">Brief unavailable offline.</div>`;
        }
    }
}

function renderInspectorBrief(data, el) {
    const st = data.study || {};
    const pl = data.planner || {};
    const cal = data.calendar || {};
    const nextBlock = (pl.today_blocks || [])[0];
    const nextEv = (cal.today_events || [])[0];
    el.innerHTML = `
        <div style="display:grid; grid-template-columns:repeat(3,1fr); gap:8px; margin-bottom:10px;">
            <div style="padding:8px; border-radius:6px; background:var(--emw-bg-canvas); border:1px solid var(--emw-border);">
                <div style="font-size:10px; color:var(--emw-ink-muted); text-transform:uppercase;">Study</div>
                <div style="font-size:14px; font-weight:600; font-family:var(--emw-font-mono);">${Number(st.today_minutes || 0).toFixed(0)}m</div>
            </div>
            <div style="padding:8px; border-radius:6px; background:var(--emw-bg-canvas); border:1px solid var(--emw-border);">
                <div style="font-size:10px; color:var(--emw-ink-muted); text-transform:uppercase;">Tasks</div>
                <div style="font-size:14px; font-weight:600; font-family:var(--emw-font-mono);">${pl.pending_tasks_count || 0}</div>
            </div>
            <div style="padding:8px; border-radius:6px; background:var(--emw-bg-canvas); border:1px solid var(--emw-border);">
                <div style="font-size:10px; color:var(--emw-ink-muted); text-transform:uppercase;">Streak</div>
                <div style="font-size:14px; font-weight:600; font-family:var(--emw-font-mono); color:var(--emw-accent-bright);">${st.streak_days || 0}d</div>
            </div>
        </div>
        <div style="font-size:12px; color:var(--emw-ink-secondary); display:flex; flex-direction:column; gap:4px;">
            <div><strong style="color:var(--emw-ink);">Next Block:</strong> ${nextBlock ? _hubEscape(`${nextBlock.start_hhmm} · ${nextBlock.title}`) : 'None scheduled'}</div>
            <div><strong style="color:var(--emw-ink);">Calendar:</strong> ${nextEv ? _hubEscape(nextEv.title) : (cal.connected ? 'No events today' : 'Not connected')}</div>
        </div>
    `;
}

function updateUnifiedHubBadge(data) {
    const badge = document.getElementById('unified-hub-badge');
    if (!badge || !data) return;
    const count = Number(data.planner?.pending_tasks_count || 0) + Number(data.assessments?.unresolved_mistakes_count || 0);
    if (count > 0) {
        badge.textContent = String(count);
        badge.classList.remove('hidden');
    } else {
        badge.classList.add('hidden');
    }
}

function renderUnifiedHub(data, container) {
    const st = data.study || {};
    const ac = data.academic || {};
    const pl = data.planner || {};
    const asmt = data.assessments || {};
    const kb = data.knowledge || {};
    const mem = data.memory || {};
    const pct = Math.min(100, Number(st.goal_progress_pct || 0));

    const goalsHtml = (ac.active_goals || []).length
        ? ac.active_goals.map((g) => `
            <a href="/study?tab=academic" style="display:block; padding:8px 10px; border-radius:6px; background:var(--emw-bg-canvas); border:1px solid var(--emw-border); text-decoration:none; color:var(--emw-ink); margin-bottom:6px;">
                <div style="display:flex; justify-content:space-between; font-weight:600;">
                    <span>${_hubEscape(g.title)}</span>
                    <span style="font-family:var(--emw-font-mono); color:var(--emw-accent-bright);">${Number(g.mastery_pct || 0).toFixed(0)}%</span>
                </div>
                <div style="font-size:11px; color:var(--emw-ink-muted); display:flex; justify-content:space-between;">
                    <span>${_hubEscape(g.exam_name || 'Goal')}</span>
                    <span>${g.days_remaining != null ? `${g.days_remaining}d left` : `${g.node_count || 0} nodes`}</span>
                </div>
            </a>`).join('')
        : `<div style="color:var(--emw-ink-muted); font-size:12px;">No active goals. <a href="/study?tab=academic" style="color:var(--emw-accent-bright);">Create one →</a></div>`;

    const blocksHtml = (pl.today_blocks || []).length
        ? pl.today_blocks.map((b) => `
            <div style="display:flex; justify-content:space-between; padding:5px 0; border-bottom:1px solid var(--emw-border); font-size:12px;">
                <span>${_hubEscape(b.title)}</span>
                <span style="font-family:var(--emw-font-mono); color:var(--emw-accent);">${_hubEscape(b.start_hhmm || '')} · ${Number(b.duration_min || 25)}m</span>
            </div>`).join('')
        : `<div style="color:var(--emw-ink-muted); font-size:12px;">No study blocks scheduled today.</div>`;

    const priorityLabels = { 1: 'high', 2: 'medium', 3: 'low' };
    const tasksHtml = (pl.pending_tasks || []).length
        ? pl.pending_tasks.map((t) => `
            <div style="display:flex; justify-content:space-between; padding:5px 0; border-bottom:1px solid var(--emw-border); font-size:12px;">
                <span>${_hubEscape(t.title)}</span>
                <span class="emw-badge">${_hubEscape(priorityLabels[t.priority] || t.priority || 'medium')}</span>
            </div>`).join('')
        : `<div style="color:var(--emw-ink-muted); font-size:12px;">All tasks clear.</div>`;

    const docsHtml = (kb.recent_documents || []).length
        ? kb.recent_documents.map((d) => `
            <a href="/study?tab=library" style="display:flex; justify-content:space-between; padding:5px 0; border-bottom:1px solid var(--emw-border); font-size:12px; color:var(--emw-ink); text-decoration:none;">
                <span>${_hubEscape(d.title)}</span>
                <span style="color:var(--emw-ink-muted);">${_hubEscape(d.file_type || 'doc')} · ${d.page_count || 1}p</span>
            </a>`).join('')
        : `<div style="color:var(--emw-ink-muted); font-size:12px;">No documents uploaded yet.</div>`;

    const yt = data.youtube || {};
    const ytHtml = (yt.recent_videos || []).length
        ? yt.recent_videos.map((v) => `
            <a href="/study?tab=videos&video=${encodeURIComponent(v.id)}" style="display:flex; justify-content:space-between; padding:5px 0; border-bottom:1px solid var(--emw-border); font-size:12px; color:var(--emw-ink); text-decoration:none; gap:8px;">
                <span style="overflow:hidden; text-overflow:ellipsis; white-space:nowrap;">${_hubEscape(v.title)}</span>
                <span style="color:var(--emw-accent-bright); font-family:var(--emw-font-mono); flex-shrink:0;">${Math.round(v.coverage_pct || 0)}%</span>
            </a>`).join('')
        : `<div style="color:var(--emw-ink-muted); font-size:12px;">No YouTube lectures saved yet.</div>`;

    container.innerHTML = `
        <div style="display:grid; grid-template-columns:repeat(auto-fit,minmax(130px,1fr)); gap:10px; margin-bottom:14px;">
            <div class="emw-card"><div style="font-size:10px; color:var(--emw-ink-muted); text-transform:uppercase;">Studied Today</div><div style="font-size:16px; font-weight:700;">${Number(st.today_minutes || 0).toFixed(1)}m <span style="font-size:11px; color:var(--emw-ink-muted);">/ ${st.daily_goal_minutes || 120}m</span></div><div style="height:4px; background:var(--emw-bg-canvas); border-radius:99px; margin-top:6px; overflow:hidden;"><div style="height:100%; width:${pct}%; background:var(--emw-accent);"></div></div></div>
            <div class="emw-card"><div style="font-size:10px; color:var(--emw-ink-muted); text-transform:uppercase;">Streak &amp; XP</div><div style="font-size:16px; font-weight:700; color:var(--emw-accent-bright);">${st.streak_days || 0}d · Lv ${st.level || 1}</div><div style="font-size:11px; color:var(--emw-ink-muted);">${st.xp || 0} XP</div></div>
            <div class="emw-card"><div style="font-size:10px; color:var(--emw-ink-muted); text-transform:uppercase;">Plan &amp; Tasks</div><div style="font-size:16px; font-weight:700;">${pl.pending_tasks_count || 0} tasks</div><div style="font-size:11px; color:var(--emw-ink-muted);">${pl.pending_proposals_count || 0} proposals · ${pl.active_reminders_count || 0} reminders</div></div>
            <div class="emw-card"><div style="font-size:10px; color:var(--emw-ink-muted); text-transform:uppercase;">Lectures &amp; KB</div><div style="font-size:16px; font-weight:700;">${yt.video_count || 0} videos</div><div style="font-size:11px; color:var(--emw-ink-muted);">${yt.avg_coverage_pct || 0}% avg cov · ${kb.document_count || 0} docs</div></div>
        </div>
        <div style="display:grid; grid-template-columns:repeat(auto-fit,minmax(240px,1fr)); gap:12px;">
            <div class="emw-card"><div class="emw-card-header"><span class="emw-card-title">Active Goals</span><a href="/study?tab=academic" class="emw-btn">Manage →</a></div>${goalsHtml}</div>
            <div class="emw-card"><div class="emw-card-header"><span class="emw-card-title">Today's Schedule</span><a href="/study?tab=planner" class="emw-btn">Planner →</a></div>${blocksHtml}${(data.calendar?.today_events?.length) ? `<div style="margin-top:8px; font-size:11px; color:var(--emw-accent-bright);">Calendar: ${data.calendar.today_events.slice(0, 3).map(e => _hubEscape(e.title)).join(' · ')}</div>` : ''}</div>
            <div class="emw-card"><div class="emw-card-header"><span class="emw-card-title">YouTube Lectures</span><a href="/study?tab=videos" class="emw-btn">Library →</a></div>${ytHtml}</div>
            <div class="emw-card"><div class="emw-card-header"><span class="emw-card-title">Priority Tasks</span><a href="/study?tab=tasks" class="emw-btn">Tasks →</a></div>${tasksHtml}</div>
            <div class="emw-card"><div class="emw-card-header"><span class="emw-card-title">Knowledge Library</span><a href="/study?tab=library" class="emw-btn">Library →</a></div>${docsHtml}</div>
        </div>
    `;
}

function askUltronAboutPlan() {
    toggleUnifiedHub(false);
    quickSend('Review my current study progress, active academic goals, pending tasks, and today’s schedule, and suggest what I should focus on next.');
}
