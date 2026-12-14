/* Phase 8.0: Google Calendar Smart Assistant & Two-Way Sync Controller */

import { apiRequest, showToast } from './api.js';

function esc(val) {
    return String(val ?? '')
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;');
}

function fmtRange(startIso, endIso) {
    const s = String(startIso || '');
    const e = String(endIso || '');
    if (s.length >= 16 && e.length >= 16) {
        return `${s.slice(0, 10)} ${s.slice(11, 16)}–${e.slice(11, 16)}`;
    }
    return `${s} – ${e}`;
}

function localTodayStr() {
    const d = new Date();
    const y = d.getFullYear();
    const m = String(d.getMonth() + 1).padStart(2, '0');
    const day = String(d.getDate()).padStart(2, '0');
    return `${y}-${m}-${day}`;
}

function addDaysStr(baseStr, days) {
    const d = new Date(`${baseStr}T00:00:00`);
    d.setDate(d.getDate() + days);
    const y = d.getFullYear();
    const m = String(d.getMonth() + 1).padStart(2, '0');
    const day = String(d.getDate()).padStart(2, '0');
    return `${y}-${m}-${day}`;
}

function addMinutesHhmm(hhmm, mins) {
    const [h, m] = (hhmm || '09:00').split(':').map(Number);
    const total = Math.min(23 * 60 + 59, (h || 0) * 60 + (m || 0) + mins);
    return `${String(Math.floor(total / 60)).padStart(2, '0')}:${String(total % 60).padStart(2, '0')}`;
}

export function initCalendarController({ onCalendarChanged } = {}) {
    const statusBadge = document.getElementById('gcal-status-badge');
    const connectBtn = document.getElementById('gcal-connect-btn');
    const syncBtn = document.getElementById('gcal-sync-btn');
    const disconnectBtn = document.getElementById('gcal-disconnect-btn');
    const proposeForm = document.getElementById('gcal-propose-form');
    const proposeBtn = document.getElementById('gcal-propose-btn');
    const titleInput = document.getElementById('gcal-title-input');
    const startInput = document.getElementById('gcal-start-input');
    const endInput = document.getElementById('gcal-end-input');
    const availDate = document.getElementById('gcal-avail-date');
    const availDur = document.getElementById('gcal-avail-dur');
    const availBtn = document.getElementById('gcal-avail-btn');
    const availSlots = document.getElementById('gcal-avail-slots');
    const rangeFilter = document.getElementById('gcal-range-filter');
    const pendingList = document.getElementById('gcal-pending-list');
    const eventsList = document.getElementById('gcal-events-list');

    if (availDate && !availDate.value) {
        availDate.value = localTodayStr();
    }

    function buildEventsQuery() {
        const mode = rangeFilter ? rangeFilter.value : 'week';
        const today = localTodayStr();
        if (mode === 'today') {
            return `?start_date=${encodeURIComponent(today)}&end_date=${encodeURIComponent(today)}`;
        }
        if (mode === 'week') {
            return `?start_date=${encodeURIComponent(today)}&end_date=${encodeURIComponent(addDaysStr(today, 6))}`;
        }
        return '';
    }

    async function refresh() {
        if (!statusBadge) return;
        try {
            const [st, evRes, pendRes] = await Promise.all([
                apiRequest('/api/calendar/status'),
                apiRequest(`/api/calendar/events${buildEventsQuery()}`),
                apiRequest('/api/calendar/actions/pending'),
            ]);
            const connected = Boolean(st.connected);
            statusBadge.textContent = connected
                ? `Connected${st.account_email ? ` (${st.account_email})` : ''}`
                : (st.oauth_configured ? 'Disconnected' : 'OAuth Not Configured');
            statusBadge.classList.toggle('badge-amber', connected);
            if (connectBtn) connectBtn.classList.toggle('hidden', connected);
            if (syncBtn) syncBtn.classList.toggle('hidden', !connected);
            if (disconnectBtn) disconnectBtn.classList.toggle('hidden', !connected);

            renderPending(pendRes.actions || []);
            renderEvents(evRes.events || []);
        } catch (err) {
            if (eventsList) {
                eventsList.innerHTML = `<div class="mgmt-empty">${esc(err.message)}</div>`;
            }
        }
    }

    function renderPending(actions) {
        if (!pendingList) return;
        if (!actions.length) {
            pendingList.innerHTML = '';
            return;
        }
        pendingList.innerHTML = actions.map((a) => `
            <div class="mgmt-item" data-pending-id="${esc(a.id)}">
                <div class="mgmt-item-main">
                    <div class="mgmt-item-title">Confirm: ${esc(a.summary)}</div>
                    <div class="mgmt-item-meta">Action: ${esc(a.action_type)} (awaiting approval)</div>
                </div>
                <div class="form-actions-inline">
                    <button type="button" class="btn-primary-amber btn-mini-primary" data-cal-confirm="${esc(a.id)}">Confirm</button>
                    <button type="button" class="btn-secondary btn-mini" data-cal-cancel="${esc(a.id)}">Cancel</button>
                </div>
            </div>
        `).join('');

        pendingList.querySelectorAll('[data-cal-confirm]').forEach((btn) => {
            btn.addEventListener('click', async () => {
                btn.disabled = true;
                try {
                    await apiRequest(`/api/calendar/actions/${encodeURIComponent(btn.dataset.calConfirm)}/confirm`, { method: 'POST' });
                    showToast('Calendar action confirmed.');
                    await refresh();
                    if (onCalendarChanged) onCalendarChanged();
                } catch (e) {
                    btn.disabled = false;
                    showToast(e.message);
                }
            });
        });
        pendingList.querySelectorAll('[data-cal-cancel]').forEach((btn) => {
            btn.addEventListener('click', async () => {
                btn.disabled = true;
                try {
                    await apiRequest(`/api/calendar/actions/${encodeURIComponent(btn.dataset.calCancel)}/cancel`, { method: 'POST' });
                    showToast('Calendar action cancelled.');
                    await refresh();
                } catch (e) {
                    btn.disabled = false;
                    showToast(e.message);
                }
            });
        });
    }

    function renderEvents(events) {
        if (!eventsList) return;
        if (!events.length) {
            eventsList.innerHTML = '<div class="mgmt-empty">No calendar events in selected range.</div>';
            return;
        }
        eventsList.innerHTML = events.slice(0, 15).map((ev) => {
            const isConflict = ev.sync_state === 'conflict';
            return `
                <div class="mgmt-item" data-event-id="${esc(ev.id)}">
                    <div class="mgmt-item-main">
                        <div class="mgmt-item-title">${esc(ev.title)}</div>
                        <div class="mgmt-item-meta">${esc(fmtRange(ev.start_iso, ev.end_iso))} · ${esc(ev.source)} · ${esc(ev.sync_state)}</div>
                    </div>
                    <div class="form-actions-inline">
                        ${isConflict ? `
                            <button type="button" class="pill-btn btn-mini" data-cal-resolve="${esc(ev.id)}" data-res="keep_local">Keep Local</button>
                            <button type="button" class="pill-btn btn-mini" data-cal-resolve="${esc(ev.id)}" data-res="keep_google">Keep Google</button>
                        ` : ''}
                        <button type="button" class="btn-secondary btn-mini" data-cal-del="${esc(ev.id)}">Delete</button>
                    </div>
                </div>
            `;
        }).join('');

        eventsList.querySelectorAll('[data-cal-resolve]').forEach((btn) => {
            btn.addEventListener('click', async () => {
                btn.disabled = true;
                try {
                    await apiRequest(`/api/calendar/events/${encodeURIComponent(btn.dataset.calResolve)}/resolve-conflict`, {
                        method: 'POST',
                        json: { resolution: btn.dataset.res },
                    });
                    showToast('Conflict resolved.');
                    await refresh();
                } catch (e) {
                    btn.disabled = false;
                    showToast(e.message);
                }
            });
        });
        eventsList.querySelectorAll('[data-cal-del]').forEach((btn) => {
            btn.addEventListener('click', async () => {
                btn.disabled = true;
                try {
                    await apiRequest('/api/calendar/actions/propose', {
                        method: 'POST',
                        json: { action_type: 'delete', event_id: btn.dataset.calDel },
                    });
                    showToast('Deletion proposed — please confirm above.');
                    await refresh();
                } catch (e) {
                    btn.disabled = false;
                    showToast(e.message);
                }
            });
        });
    }

    if (availBtn) {
        availBtn.addEventListener('click', async () => {
            const target = (availDate && availDate.value) || localTodayStr();
            const dur = Number((availDur && availDur.value) || 60);
            availBtn.disabled = true;
            availBtn.textContent = 'Checking...';
            try {
                const res = await apiRequest(`/api/calendar/availability?target_date=${encodeURIComponent(target)}&duration_min=${dur}`);
                const slots = res.free_slots || [];
                if (availSlots) {
                    availSlots.classList.remove('hidden');
                    if (!slots.length) {
                        availSlots.innerHTML = `<span class="mgmt-item-meta">No ${dur}m free slots on ${esc(target)}.</span>`;
                    } else {
                        availSlots.innerHTML = slots.slice(0, 6).map((s) => `
                            <button type="button" class="preset-chip" style="padding:0.2rem 0.55rem;" data-slot-start="${esc(s.start_hhmm)}" data-slot-date="${esc(target)}" data-slot-dur="${dur}">
                                ${esc(s.start_hhmm)}–${esc(s.end_hhmm)}
                            </button>
                        `).join('');
                        availSlots.querySelectorAll('[data-slot-start]').forEach((chip) => {
                            chip.addEventListener('click', () => {
                                const d = chip.dataset.slotDate;
                                const st = chip.dataset.slotStart;
                                const endHhmm = addMinutesHhmm(st, Number(chip.dataset.slotDur || 60));
                                if (startInput) startInput.value = `${d}T${st}`;
                                if (endInput) endInput.value = `${d}T${endHhmm}`;
                                showToast(`Selected ${d} ${st}–${endHhmm}.`);
                            });
                        });
                    }
                }
            } catch (e) {
                showToast(e.message);
            } finally {
                availBtn.disabled = false;
                availBtn.textContent = 'Find Free Slots';
            }
        });
    }

    if (rangeFilter) {
        rangeFilter.addEventListener('change', refresh);
    }

    if (connectBtn) {
        connectBtn.addEventListener('click', async () => {
            connectBtn.disabled = true;
            try {
                const res = await apiRequest('/api/calendar/oauth/url');
                if (res.auth_url) {
                    window.open(res.auth_url, 'ultron_gcal_oauth', 'width=540,height=680');
                }
            } catch (e) {
                showToast(e.message);
            } finally {
                connectBtn.disabled = false;
            }
        });
    }

    window.addEventListener('message', (ev) => {
        if (ev.origin === window.location.origin && ev.data && ev.data.type === 'ultron_calendar_oauth') {
            refresh();
        }
    });

    if (syncBtn) {
        syncBtn.addEventListener('click', async () => {
            syncBtn.disabled = true;
            syncBtn.textContent = 'Syncing...';
            try {
                const res = await apiRequest('/api/calendar/sync', { method: 'POST' });
                showToast(`Synced: ${res.pulled || 0} pulled, ${res.pushed || 0} pushed.`);
                await refresh();
            } catch (e) {
                showToast(e.message);
            } finally {
                syncBtn.disabled = false;
                syncBtn.textContent = 'Sync Now';
            }
        });
    }

    if (disconnectBtn) {
        disconnectBtn.addEventListener('click', async () => {
            disconnectBtn.disabled = true;
            try {
                await apiRequest('/api/calendar/disconnect', { method: 'POST' });
                showToast('Google Calendar disconnected.');
                await refresh();
            } catch (e) {
                showToast(e.message);
            } finally {
                disconnectBtn.disabled = false;
            }
        });
    }

    if (proposeForm) {
        proposeForm.addEventListener('submit', async (ev) => {
            ev.preventDefault();
            if (proposeBtn) {
                proposeBtn.disabled = true;
                proposeBtn.textContent = 'Proposing...';
            }
            try {
                await apiRequest('/api/calendar/actions/propose', {
                    method: 'POST',
                    json: {
                        action_type: 'create',
                        title: titleInput.value.trim(),
                        start_iso: startInput.value,
                        end_iso: endInput.value,
                    },
                });
                titleInput.value = '';
                showToast('Event proposed — confirm below to add to calendar.');
                await refresh();
            } catch (e) {
                showToast(e.message);
            } finally {
                if (proposeBtn) {
                    proposeBtn.disabled = false;
                    proposeBtn.textContent = 'Propose Calendar Event';
                }
            }
        });
    }

    refresh();
    return { refresh };
}
