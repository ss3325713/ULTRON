/* Synchronized Dual-Mode Study Timer (Countdown/Pomodoro + Stopwatch) UI Controller */

import { apiRequest, showToast } from './api.js';
import { escapeHtml } from './ui_shared.js';

const TAB_STORAGE_KEY = 'ultron_study_active_tab';

function formatClock(sec) {
    const whole = Math.max(0, Math.floor(sec));
    const h = Math.floor(whole / 3600);
    const m = Math.floor((whole % 3600) / 60);
    const s = whole % 60;
    const p = (n) => String(n).padStart(2, '0');
    return h > 0 ? `${h}:${p(m)}:${p(s)}` : `${p(m)}:${p(s)}`;
}

export function initTimersController({ onSessionCommitted } = {}) {
    let activeTab = localStorage.getItem(TAB_STORAGE_KEY) === 'stopwatch' ? 'stopwatch' : 'countdown';
    let clockOffsetMs = 0;
    let wakeLock = null;
    let selectedPreset = 'pomodoro_25_5';
    let hasHydratedTimers = false;
    let slotContexts = {
        countdown: { subject_id: null, topic_text: '', task_id: null },
        stopwatch: { subject_id: null, topic_text: '', task_id: null },
    };

    let state = {
        countdown: {
            slot: 'countdown',
            status: 'idle',
            preset_key: 'pomodoro_25_5',
            phase: 'work',
            cycle_index: 1,
            target_cycles: 4,
            work_sec: 1500,
            short_break_sec: 300,
            long_break_sec: 900,
            duration_sec: 1500,
            elapsed_sec: 0,
            remaining_sec: 1500,
            accumulated_sec: 0,
            last_resumed_epoch: 0,
            clock_valid: true,
            subject: 'Core Learning',
        },
        stopwatch: {
            slot: 'stopwatch',
            status: 'idle',
            elapsed_sec: 0,
            accumulated_sec: 0,
            last_resumed_epoch: 0,
            clock_valid: true,
            subject: 'Core Learning',
            laps: [],
        },
    };

    const tabCountdown = document.getElementById('tab-countdown');
    const tabStopwatch = document.getElementById('tab-stopwatch');
    const secondaryPill = document.getElementById('secondary-timer-pill');
    const activeSlotBadge = document.getElementById('active-slot-badge');
    const phaseHeading = document.getElementById('timer-phase-heading');
    const clockDisplay = document.getElementById('study-clock-display');
    const subjectInput = document.getElementById('session-subject-input');
    const presetsWrap = document.getElementById('countdown-presets-wrap');
    const customPanel = document.getElementById('custom-cycle-panel');
    const presetChips = Array.from(document.querySelectorAll('.preset-chip'));

    const cfgWork = document.getElementById('cfg-work-min');
    const cfgShort = document.getElementById('cfg-short-min');
    const cfgLong = document.getElementById('cfg-long-min');
    const cfgCycles = document.getElementById('cfg-cycles');

    const btnPrimary = document.getElementById('btn-timer-primary');
    const btnPrimaryLbl = document.getElementById('btn-primary-label');
    const btnLap = document.getElementById('btn-timer-lap');
    const btnSkip = document.getElementById('btn-timer-skip');
    const btnCommit = document.getElementById('btn-timer-commit');
    const btnReset = document.getElementById('btn-timer-reset');
    const lapsList = document.getElementById('stopwatch-laps-list');
    const wakeBadge = document.getElementById('wakelock-badge');
    const clockWarn = document.getElementById('clock-warning-text');
    const contextPill = document.getElementById('active-context-pill');

    function computeSlotLive(slotObj) {
        const acc = Math.max(0, Number(slotObj.accumulated_sec || 0));
        let elapsed = acc;
        if (slotObj.status === 'running' && Number(slotObj.last_resumed_epoch || 0) > 0) {
            const serverNowSec = (Date.now() + clockOffsetMs) / 1000.0;
            elapsed = acc + Math.max(0, serverNowSec - Number(slotObj.last_resumed_epoch));
        } else if (slotObj.status !== 'running' && typeof slotObj.elapsed_sec === 'number' && acc === 0) {
            elapsed = slotObj.elapsed_sec;
        }
        if (slotObj.slot === 'countdown') {
            if (slotObj.status === 'idle') elapsed = 0;
            const dur = Math.max(0, Number(slotObj.duration_sec || 0));
            return { elapsed, remaining: Math.max(0, dur - elapsed) };
        }
        return { elapsed, remaining: 0 };
    }

    async function syncWakeLock() {
        const anyRunning = state.countdown.status === 'running' || state.stopwatch.status === 'running';
        if (anyRunning && !wakeLock && 'wakeLock' in navigator) {
            try {
                wakeLock = await navigator.wakeLock.request('screen');
                wakeLock.addEventListener('release', () => { wakeLock = null; syncWakeLockBadge(); });
            } catch (e) {}
        } else if (!anyRunning && wakeLock) {
            try { await wakeLock.release(); } catch (e) {}
            wakeLock = null;
        }
        syncWakeLockBadge();
    }

    function syncWakeLockBadge() {
        if (wakeBadge) wakeBadge.classList.toggle('hidden', !wakeLock);
    }

    function render() {
        const cdLive = computeSlotLive(state.countdown);
        const swLive = computeSlotLive(state.stopwatch);
        const isCd = activeTab === 'countdown';
        const curSlot = isCd ? state.countdown : state.stopwatch;
        const otherSlot = isCd ? state.stopwatch : state.countdown;
        const otherLive = isCd ? swLive : cdLive;

        if (tabCountdown) tabCountdown.setAttribute('aria-selected', String(isCd));
        if (tabStopwatch) tabStopwatch.setAttribute('aria-selected', String(!isCd));

        // Secondary running indicator (proves non-destructive background timer continuity!)
        if (secondaryPill) {
            if (otherSlot.status === 'running' || otherSlot.status === 'paused') {
                const timeTxt = isCd ? formatClock(otherLive.elapsed) : formatClock(otherLive.remaining);
                const name = isCd ? 'Stopwatch' : 'Pomodoro';
                secondaryPill.textContent = `${name} (${otherSlot.status}): ${timeTxt}`;
                secondaryPill.classList.remove('hidden');
            } else {
                secondaryPill.classList.add('hidden');
            }
        }

        if (activeSlotBadge) {
            activeSlotBadge.textContent = `${isCd ? 'COUNTDOWN' : 'STOPWATCH'} • ${curSlot.status.toUpperCase()}`;
        }

        if (clockWarn) {
            clockWarn.classList.toggle('hidden', state.countdown.clock_valid !== false && state.stopwatch.clock_valid !== false);
        }

        const curCtx = slotContexts[activeTab] || { subject_id: null, topic_text: '', task_id: null };
        if (contextPill) {
            const topicLbl = curSlot.topic_text !== undefined ? curSlot.topic_text : curCtx.topic_text;
            const tId = curSlot.task_id !== undefined ? curSlot.task_id : curCtx.task_id;
            if (topicLbl || tId) {
                const parts = [];
                if (topicLbl) parts.push(`Topic: ${topicLbl}`);
                if (tId) parts.push(`Task #${tId}`);
                contextPill.textContent = parts.join(' • ');
                contextPill.classList.remove('hidden');
            } else {
                contextPill.classList.add('hidden');
            }
        }

        if (isCd) {
            const pMap = {
                work: `Pomodoro Work • Cycle ${state.countdown.cycle_index} / ${state.countdown.target_cycles}`,
                short_break: `Short Break • Cycle ${state.countdown.cycle_index} / ${state.countdown.target_cycles}`,
                long_break: `Long Break • Complete`,
                custom: 'Custom Focus Countdown',
            };
            if (phaseHeading) phaseHeading.textContent = pMap[state.countdown.phase] || 'Study Countdown';
            if (clockDisplay) clockDisplay.textContent = formatClock(cdLive.remaining);
            if (presetsWrap) presetsWrap.classList.toggle('hidden', state.countdown.status === 'running');
            if (btnLap) btnLap.classList.add('hidden');
            if (btnSkip) btnSkip.classList.remove('hidden');
            if (lapsList) lapsList.classList.add('hidden');

            const canCommit = cdLive.elapsed >= 5 && (state.countdown.phase === 'work' || state.countdown.phase === 'custom');
            if (btnCommit) btnCommit.classList.toggle('hidden', !canCommit);

            if (btnPrimary && btnPrimaryLbl) {
                if (state.countdown.status === 'running') {
                    btnPrimaryLbl.textContent = 'Pause';
                    btnPrimary.querySelector('i').className = 'fa-solid fa-pause';
                } else if (state.countdown.status === 'paused') {
                    btnPrimaryLbl.textContent = 'Resume';
                    btnPrimary.querySelector('i').className = 'fa-solid fa-play';
                } else {
                    btnPrimaryLbl.textContent = 'Start';
                    btnPrimary.querySelector('i').className = 'fa-solid fa-play';
                }
            }
        } else {
            if (phaseHeading) phaseHeading.textContent = 'Open Study Stopwatch';
            if (clockDisplay) clockDisplay.textContent = formatClock(swLive.elapsed);
            if (presetsWrap) presetsWrap.classList.add('hidden');
            if (btnSkip) btnSkip.classList.add('hidden');
            if (btnLap) btnLap.classList.toggle('hidden', state.stopwatch.status !== 'running');
            if (btnCommit) btnCommit.classList.toggle('hidden', swLive.elapsed < 5);

            if (btnPrimary && btnPrimaryLbl) {
                if (state.stopwatch.status === 'running') {
                    btnPrimaryLbl.textContent = 'Pause';
                    btnPrimary.querySelector('i').className = 'fa-solid fa-pause';
                } else if (state.stopwatch.status === 'paused') {
                    btnPrimaryLbl.textContent = 'Resume';
                    btnPrimary.querySelector('i').className = 'fa-solid fa-play';
                } else {
                    btnPrimaryLbl.textContent = 'Start Stopwatch';
                    btnPrimary.querySelector('i').className = 'fa-solid fa-play';
                }
            }

            if (lapsList) {
                const laps = state.stopwatch.laps || [];
                if (laps.length === 0) {
                    lapsList.classList.add('hidden');
                } else {
                    lapsList.classList.remove('hidden');
                    lapsList.innerHTML = [...laps].reverse().map((l) => (
                        `<div class="lap-row"><span>${escapeHtml(l.label || ('Lap ' + l.index))}</span><span>+${formatClock(l.split_sec)} &nbsp;|&nbsp; ${formatClock(l.total_sec)}</span></div>`
                    )).join('');
                }
            }
        }
    }

    function applyServerTimers(timersPayload) {
        if (!timersPayload) return;
        if (typeof timersPayload.server_epoch === 'number') {
            clockOffsetMs = (timersPayload.server_epoch * 1000.0) - Date.now();
        }
        ['countdown', 'stopwatch'].forEach((slotName) => {
            const s = timersPayload[slotName];
            if (!s) return;
            state[slotName] = s;
            if (!hasHydratedTimers || s.status !== 'idle' || 'task_id' in s || 'topic_text' in s || 'subject_id' in s) {
                slotContexts[slotName] = {
                    subject_id: s.subject_id ?? null,
                    topic_text: s.topic_text || '',
                    task_id: s.task_id ?? null,
                };
            }
        });
        if (state.countdown.preset_key && (state.countdown.status !== 'idle' || !hasHydratedTimers)) {
            selectedPreset = state.countdown.preset_key;
            presetChips.forEach((c) => c.classList.toggle('active', c.dataset.preset === selectedPreset));
            if (customPanel) customPanel.classList.toggle('hidden', selectedPreset !== 'custom');
        }
        const curSlot = activeTab === 'countdown' ? state.countdown : state.stopwatch;
        if (subjectInput && document.activeElement !== subjectInput && curSlot && curSlot.subject) {
            subjectInput.value = curSlot.subject;
        }
        hasHydratedTimers = true;
        render();
        syncWakeLock();
    }

    function switchTab(nextTab) {
        activeTab = nextTab === 'stopwatch' ? 'stopwatch' : 'countdown';
        try { localStorage.setItem(TAB_STORAGE_KEY, activeTab); } catch (e) {}
        const curSlot = activeTab === 'countdown' ? state.countdown : state.stopwatch;
        if (subjectInput && curSlot) {
            subjectInput.value = curSlot.subject || 'Core Learning';
        }
        render();
    }

    async function handlePrimaryAction() {
        const subj = (subjectInput && subjectInput.value.trim()) || 'Core Learning';
        try {
            if (activeTab === 'countdown') {
                if (state.countdown.status === 'running') {
                    const res = await apiRequest('/api/study/timers/countdown/control', { method: 'POST', json: { action: 'pause' } });
                    applyServerTimers(res.timers);
                } else if (state.countdown.status === 'paused') {
                    const res = await apiRequest('/api/study/timers/countdown/control', { method: 'POST', json: { action: 'resume' } });
                    applyServerTimers(res.timers);
                } else {
                    const ctx = slotContexts.countdown;
                    const body = {
                        preset_key: selectedPreset,
                        subject: subj,
                        subject_id: ctx.subject_id ?? null,
                        topic_text: ctx.topic_text || '',
                        task_id: ctx.task_id ?? null,
                    };
                    if (selectedPreset === 'custom') {
                        body.work_minutes = Math.max(1, parseInt(cfgWork.value || '25', 10));
                        body.short_break_minutes = Math.max(1, parseInt(cfgShort.value || '5', 10));
                        body.long_break_minutes = Math.max(1, parseInt(cfgLong.value || '15', 10));
                        body.target_cycles = Math.max(1, parseInt(cfgCycles.value || '4', 10));
                    }
                    const snap = await apiRequest('/api/study/timers/countdown/start', { method: 'POST', json: body });
                    applyServerTimers(snap);
                }
            } else {
                if (state.stopwatch.status === 'running') {
                    const res = await apiRequest('/api/study/timers/stopwatch/control', { method: 'POST', json: { action: 'pause' } });
                    applyServerTimers(res.timers);
                } else if (state.stopwatch.status === 'paused') {
                    const res = await apiRequest('/api/study/timers/stopwatch/control', { method: 'POST', json: { action: 'resume' } });
                    applyServerTimers(res.timers);
                } else {
                    const ctx = slotContexts.stopwatch;
                    const snap = await apiRequest('/api/study/timers/stopwatch/start', {
                        method: 'POST',
                        json: {
                            subject: subj,
                            subject_id: ctx.subject_id ?? null,
                            topic_text: ctx.topic_text || '',
                            task_id: ctx.task_id ?? null,
                        },
                    });
                    applyServerTimers(snap);
                }
            }
        } catch (err) {
            showToast(err.message);
        }
    }

    async function handleReset() {
        try {
            const url = activeTab === 'countdown' ? '/api/study/timers/countdown/control' : '/api/study/timers/stopwatch/control';
            const res = await apiRequest(url, { method: 'POST', json: { action: 'reset' } });
            applyServerTimers(res.timers);
        } catch (err) { showToast(err.message); }
    }

    async function handleSkipPhase() {
        if (activeTab !== 'countdown') return;
        try {
            const res = await apiRequest('/api/study/timers/countdown/control', { method: 'POST', json: { action: 'skip_phase' } });
            applyServerTimers(res.timers);
        } catch (err) { showToast(err.message); }
    }

    async function handleLap() {
        if (activeTab !== 'stopwatch') return;
        try {
            const res = await apiRequest('/api/study/timers/stopwatch/control', { method: 'POST', json: { action: 'lap' } });
            applyServerTimers(res.timers);
        } catch (err) { showToast(err.message); }
    }

    async function handleCommit() {
        try {
            const slot = activeTab;
            const res = await apiRequest('/api/study/timers/commit', {
                method: 'POST',
                json: { slot, reset_after: true },
            });
            applyServerTimers(res.timers);
            if (res.committed) {
                showToast(res.duplicate ? 'Session already logged.' : 'Study session logged to analytics.');
                if (onSessionCommitted) onSessionCommitted();
            } else if (res.reason) {
                showToast(res.reason);
            }
        } catch (err) { showToast(err.message); }
    }

    function playGentleChime() {
        try {
            const AudioCtx = window.AudioContext || window.webkitAudioContext;
            if (!AudioCtx) return;
            const c = new AudioCtx();
            const o = c.createOscillator();
            const g = c.createGain();
            o.type = 'sine';
            o.frequency.setValueAtTime(528, c.currentTime);
            o.frequency.exponentialRampToValueAtTime(660, c.currentTime + 0.35);
            g.gain.setValueAtTime(0.001, c.currentTime);
            g.gain.exponentialRampToValueAtTime(0.08, c.currentTime + 0.04);
            g.gain.exponentialRampToValueAtTime(0.0001, c.currentTime + 0.8);
            o.connect(g);
            g.connect(c.destination);
            o.start();
            o.stop(c.currentTime + 0.85);
        } catch (e) {}
    }

    if (tabCountdown) tabCountdown.addEventListener('click', () => switchTab('countdown'));
    if (tabStopwatch) tabStopwatch.addEventListener('click', () => switchTab('stopwatch'));
    if (secondaryPill) secondaryPill.addEventListener('click', () => switchTab(activeTab === 'countdown' ? 'stopwatch' : 'countdown'));

    presetChips.forEach((chip) => {
        chip.addEventListener('click', () => {
            selectedPreset = chip.dataset.preset || 'pomodoro_25_5';
            presetChips.forEach((c) => c.classList.toggle('active', c.dataset.preset === selectedPreset));
            if (customPanel) customPanel.classList.toggle('hidden', selectedPreset !== 'custom');
            if (state.countdown.status === 'idle') {
                const mins = selectedPreset === 'deep_50_10'
                    ? 50
                    : selectedPreset === 'custom'
                        ? Math.max(1, parseInt((cfgWork && cfgWork.value) || '25', 10))
                        : 25;
                state.countdown.preset_key = selectedPreset;
                state.countdown.phase = selectedPreset === 'custom' ? 'custom' : 'work';
                state.countdown.duration_sec = mins * 60;
                state.countdown.remaining_sec = mins * 60;
                state.countdown.elapsed_sec = 0;
                render();
            }
        });
    });

    if (btnPrimary) btnPrimary.addEventListener('click', handlePrimaryAction);
    if (btnReset) btnReset.addEventListener('click', handleReset);
    if (btnSkip) btnSkip.addEventListener('click', handleSkipPhase);
    if (btnLap) btnLap.addEventListener('click', handleLap);
    if (btnCommit) btnCommit.addEventListener('click', handleCommit);

    if (subjectInput) {
        subjectInput.addEventListener('change', () => {
            const subj = subjectInput.value.trim() || 'Core Learning';
            const targetTab = activeTab;
            const clearedCtx = { subject_id: null, topic_text: '', task_id: null };
            slotContexts[targetTab] = clearedCtx;
            if (state[targetTab]) {
                state[targetTab].subject = subj;
                state[targetTab].subject_id = null;
                state[targetTab].topic_text = '';
                state[targetTab].task_id = null;
            }
            const url = targetTab === 'countdown' ? '/api/study/timers/countdown/control' : '/api/study/timers/stopwatch/control';
            apiRequest(url, { method: 'POST', json: { action: 'update_context', subject: subj, ...clearedCtx } })
                .then((res) => { if (res && res.timers) applyServerTimers(res.timers); })
                .catch(() => {});
        });
    }

    // Smooth drift-free UI clock anchored to server epoch (resyncs on tab visibility resume)
    setInterval(render, 250);
    document.addEventListener('visibilitychange', () => {
        if (!document.hidden) {
            apiRequest('/api/study/timers').then(applyServerTimers).catch(() => {});
            syncWakeLock();
        }
    });

    async function setTimerContext(ctx = {}) {
        const targetTab = activeTab;
        const otherTab = targetTab === 'countdown' ? 'stopwatch' : 'countdown';
        const cleanSubj = (ctx.subject && String(ctx.subject).trim()) || (subjectInput && subjectInput.value.trim()) || 'Core Learning';
        const nextCtx = {
            subject_id: ctx.subject_id ?? null,
            topic_text: ctx.topic_text || '',
            task_id: ctx.task_id ?? null,
        };
        const tabsToSync = [targetTab];
        if (state[otherTab] && state[otherTab].status === 'idle') {
            tabsToSync.push(otherTab);
        }
        tabsToSync.forEach((tName) => {
            slotContexts[tName] = { ...nextCtx };
            if (state[tName]) {
                state[tName].subject = cleanSubj;
                state[tName].subject_id = nextCtx.subject_id;
                state[tName].topic_text = nextCtx.topic_text;
                state[tName].task_id = nextCtx.task_id;
            }
        });
        if (subjectInput && ctx.subject) subjectInput.value = cleanSubj;
        render();
        try {
            let latestTimers = null;
            for (const tName of tabsToSync) {
                const url = tName === 'countdown' ? '/api/study/timers/countdown/control' : '/api/study/timers/stopwatch/control';
                const res = await apiRequest(url, {
                    method: 'POST',
                    json: {
                        action: 'update_context',
                        subject: cleanSubj,
                        subject_id: nextCtx.subject_id,
                        topic_text: nextCtx.topic_text,
                        task_id: nextCtx.task_id,
                    },
                });
                if (res && res.timers) latestTimers = res.timers;
            }
            if (latestTimers) applyServerTimers(latestTimers);
            showToast(`Focus linked: ${cleanSubj}${nextCtx.topic_text ? ' • ' + nextCtx.topic_text : ''}`);
        } catch (err) {
            showToast(err.message);
        }
    }

    return {
        applyServerTimers,
        handlePrimaryAction,
        switchTab,
        setTimerContext,
        getTimerContext: () => ({
            ...slotContexts[activeTab],
            subject: (subjectInput && subjectInput.value.trim()) || 'Core Learning',
        }),
        onPhaseComplete(ev) {
            playGentleChime();
            if (ev && ev.finished_phase) {
                showToast(`${ev.finished_phase.replace('_', ' ')} finished — ready for ${ev.next_phase.replace('_', ' ')}`);
            }
            if (onSessionCommitted) onSessionCommitted();
        },
        getActiveTab: () => activeTab,
    };
}
