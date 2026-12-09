/* Authenticated API wrapper & offline snapshot cache for ULTRON Study Space */

const CACHE_KEY = 'ultron_study_cache_v1';

export function showToast(msg, durationMs = 3200) {
    const el = document.getElementById('study-toast');
    if (!el || !msg) return;
    el.textContent = msg;
    el.classList.remove('hidden');
    clearTimeout(el._hideTimer);
    el._hideTimer = setTimeout(() => el.classList.add('hidden'), durationMs);
}

export function saveCachedDashboard(data) {
    try {
        localStorage.setItem(CACHE_KEY, JSON.stringify({ savedAt: Date.now(), data }));
    } catch (e) {}
}

export function loadCachedDashboard() {
    try {
        const raw = localStorage.getItem(CACHE_KEY);
        if (!raw) return null;
        return JSON.parse(raw).data || null;
    } catch (e) {
        return null;
    }
}

export async function apiRequest(url, options = {}) {
    const headers = Object.assign({}, options.headers || {});
    if (options.json !== undefined) {
        headers['Content-Type'] = 'application/json';
    }
    const resp = await fetch(url, {
        method: options.method || 'GET',
        headers,
        body: options.json !== undefined ? JSON.stringify(options.json) : options.body,
        credentials: 'same-origin',
    });

    if (resp.status === 401 || resp.status === 403) {
        const errBody = await resp.json().catch(() => ({}));
        throw new Error(errBody.detail || `Access restricted (${resp.status}).`);
    }
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) {
        throw new Error(data.detail || data.message || `Request failed (${resp.status})`);
    }
    return data;
}

export async function uploadBackgroundBinary(file, label) {
    const resp = await fetch('/api/study/backgrounds/upload', {
        method: 'POST',
        headers: {
            'Content-Type': file.type || 'application/octet-stream',
            'X-Background-Label': (label || file.name || 'Custom Background').replace(/[\r\n]/g, '').slice(0, 60),
        },
        body: file,
        credentials: 'same-origin',
    });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) {
        throw new Error(data.detail || `Upload failed (${resp.status})`);
    }
    return data;
}
