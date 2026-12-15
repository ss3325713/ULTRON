/* Offline Queue, Cross-Tab BroadcastChannel & Shared Sync Engine for YouTube Learning */

const DB_NAME = 'ultron_yt_sync_v1';
const DB_VERSION = 1;
const STORE_OUTBOX = 'outbox';
const PLAYER_STATE_KEY = 'ultron_yt_player_state_v1';
const DEVICE_ID_KEY = 'ultron_yt_device_id_v1';
const SYNC_CHANNEL_NAME = 'ultron_yt_sync';

let _channel = null;

export function getDeviceId() {
    try {
        let id = localStorage.getItem(DEVICE_ID_KEY);
        if (!id) {
            id = (globalThis.crypto && crypto.randomUUID)
                ? crypto.randomUUID().slice(0, 16)
                : `dev-${Math.random().toString(36).slice(2, 10)}`;
            localStorage.setItem(DEVICE_ID_KEY, id);
        }
        return id;
    } catch (e) {
        return 'browser-dev';
    }
}

function getChannel() {
    if (_channel) return _channel;
    if (typeof BroadcastChannel !== 'undefined') {
        try {
            _channel = new BroadcastChannel(SYNC_CHANNEL_NAME);
        } catch (e) {
            _channel = null;
        }
    }
    return _channel;
}

export function broadcastYouTubeSync(event) {
    const msg = Object.assign({}, event, { ts: Date.now(), device_id: getDeviceId() });
    const ch = getChannel();
    if (ch) {
        try { ch.postMessage(msg); } catch (e) {}
    }
    try {
        localStorage.setItem('ultron_yt_sync_signal', JSON.stringify(msg));
    } catch (e) {}
}

export function subscribeYouTubeSync(handler) {
    const ch = getChannel();
    const onMsg = (ev) => {
        if (ev && ev.data) handler(ev.data);
    };
    if (ch) ch.addEventListener('message', onMsg);
    const onStorage = (ev) => {
        if (ev.key === 'ultron_yt_sync_signal' && ev.newValue) {
            try { handler(JSON.parse(ev.newValue)); } catch (e) {}
        }
    };
    window.addEventListener('storage', onStorage);
    return () => {
        if (ch) ch.removeEventListener('message', onMsg);
        window.removeEventListener('storage', onStorage);
    };
}

export function saveLocalPlayerState(state) {
    try {
        const next = Object.assign({}, state, {
            device_id: getDeviceId(),
            updated_at: Number(state.updated_at || Date.now() / 1000),
        });
        localStorage.setItem(PLAYER_STATE_KEY, JSON.stringify(next));
        return next;
    } catch (e) {
        return state;
    }
}

export function loadLocalPlayerState() {
    try {
        const raw = localStorage.getItem(PLAYER_STATE_KEY);
        return raw ? JSON.parse(raw) : null;
    } catch (e) {
        return null;
    }
}

function openSyncDb() {
    return new Promise((resolve, reject) => {
        if (typeof indexedDB === 'undefined') {
            reject(new Error('IndexedDB unavailable'));
            return;
        }
        const req = indexedDB.open(DB_NAME, DB_VERSION);
        req.onupgradeneeded = () => {
            const db = req.result;
            if (!db.objectStoreNames.contains(STORE_OUTBOX)) {
                db.createObjectStore(STORE_OUTBOX, { keyPath: 'id' });
            }
        };
        req.onsuccess = () => resolve(req.result);
        req.onerror = () => reject(req.error || new Error('Failed to open offline sync store'));
    });
}

async function readAllOutbox() {
    try {
        const db = await openSyncDb();
        return await new Promise((resolve, reject) => {
            const tx = db.transaction(STORE_OUTBOX, 'readonly');
            const req = tx.objectStore(STORE_OUTBOX).getAll();
            req.onsuccess = () => {
                const items = (req.result || []).sort((a, b) => (a.createdAt || 0) - (b.createdAt || 0));
                resolve(items);
            };
            req.onerror = () => reject(req.error);
            tx.oncomplete = () => db.close();
            tx.onerror = () => db.close();
        });
    } catch (e) {
        // localStorage fallback for restricted environments without IndexedDB
        try {
            return JSON.parse(localStorage.getItem('ultron_yt_outbox_fallback') || '[]');
        } catch (err) {
            return [];
        }
    }
}

async function putOutboxItem(item) {
    try {
        const db = await openSyncDb();
        await new Promise((resolve, reject) => {
            const tx = db.transaction(STORE_OUTBOX, 'readwrite');
            tx.objectStore(STORE_OUTBOX).put(item);
            tx.oncomplete = () => { db.close(); resolve(); };
            tx.onerror = () => { db.close(); reject(tx.error); };
        });
    } catch (e) {
        try {
            const list = JSON.parse(localStorage.getItem('ultron_yt_outbox_fallback') || '[]');
            list.push(item);
            localStorage.setItem('ultron_yt_outbox_fallback', JSON.stringify(list));
        } catch (err) {}
    }
}

async function deleteOutboxItem(id) {
    try {
        const db = await openSyncDb();
        await new Promise((resolve, reject) => {
            const tx = db.transaction(STORE_OUTBOX, 'readwrite');
            tx.objectStore(STORE_OUTBOX).delete(id);
            tx.oncomplete = () => { db.close(); resolve(); };
            tx.onerror = () => { db.close(); reject(tx.error); };
        });
    } catch (e) {
        try {
            const list = JSON.parse(localStorage.getItem('ultron_yt_outbox_fallback') || '[]');
            localStorage.setItem('ultron_yt_outbox_fallback', JSON.stringify(list.filter((x) => x.id !== id)));
        } catch (err) {}
    }
}

export class YouTubeSyncQueue {
    constructor({ onStatusChange, onSyncedItem } = {}) {
        this.onStatusChange = onStatusChange || (() => {});
        this.onSyncedItem = onSyncedItem || (() => {});
        this.flushing = false;
    }

    async pendingCount() {
        const items = await readAllOutbox();
        return items.length;
    }

    async enqueue(kind, url, method, jsonPayload) {
        const id = `${Date.now()}-${Math.random().toString(36).slice(2, 10)}`;
        const item = {
            id,
            kind,
            url,
            method: method || 'POST',
            jsonPayload: jsonPayload ?? null,
            createdAt: Date.now(),
        };
        await putOutboxItem(item);
        const count = await this.pendingCount();
        this.onStatusChange({ pendingCount: count, state: 'queued' });
        return item;
    }

    async sendOrQueue({ kind, url, method = 'POST', json }) {
        if (typeof navigator !== 'undefined' && navigator.onLine === false) {
            await this.enqueue(kind, url, method, json);
            return { queued: true };
        }
        try {
            const resp = await fetch(url, {
                method,
                credentials: 'same-origin',
                headers: json !== undefined ? { 'Content-Type': 'application/json' } : {},
                body: json !== undefined ? JSON.stringify(json) : undefined,
            });
            if (resp.status === 401 || resp.status === 403) {
                const err = await resp.json().catch(() => ({}));
                throw new Error(err.detail || `Authentication required (${resp.status}).`);
            }
            if (resp.status >= 500) {
                await this.enqueue(kind, url, method, json);
                return { queued: true };
            }
            const data = await resp.json().catch(() => ({}));
            if (!resp.ok) {
                throw new Error(data.detail || data.message || `Request failed (${resp.status})`);
            }
            return { queued: false, data };
        } catch (err) {
            // Queue network/offline errors; surface explicit validation/auth errors
            if (err && (err.name === 'TypeError' || /network|fetch|offline/i.test(err.message || ''))) {
                await this.enqueue(kind, url, method, json);
                return { queued: true };
            }
            throw err;
        }
    }

    async flushQueue() {
        if (this.flushing) return { flushed: 0 };
        if (typeof navigator !== 'undefined' && navigator.onLine === false) return { flushed: 0 };
        this.flushing = true;
        let flushed = 0;
        try {
            const items = await readAllOutbox();
            if (!items.length) {
                this.onStatusChange({ pendingCount: 0, state: 'synced' });
                return { flushed: 0 };
            }
            this.onStatusChange({ pendingCount: items.length, state: 'syncing' });
            for (const item of items) {
                try {
                    const resp = await fetch(item.url, {
                        method: item.method || 'POST',
                        credentials: 'same-origin',
                        headers: item.jsonPayload !== null ? { 'Content-Type': 'application/json' } : {},
                        body: item.jsonPayload !== null ? JSON.stringify(item.jsonPayload) : undefined,
                    });
                    if (resp.status === 401 || resp.status === 403) {
                        this.onStatusChange({ pendingCount: items.length - flushed, state: 'auth_required' });
                        break;
                    }
                    if (resp.status >= 500) {
                        this.onStatusChange({ pendingCount: items.length - flushed, state: 'queued' });
                        break;
                    }
                    const data = await resp.json().catch(() => ({}));
                    // Drop 2xx or terminal 400/404/422 so invalid/deleted entries don't block queue
                    await deleteOutboxItem(item.id);
                    flushed += 1;
                    if (resp.ok) {
                        this.onSyncedItem(item, data);
                    }
                } catch (err) {
                    this.onStatusChange({ pendingCount: items.length - flushed, state: 'queued' });
                    break;
                }
            }
            const remaining = await this.pendingCount();
            this.onStatusChange({ pendingCount: remaining, state: remaining > 0 ? 'queued' : 'synced' });
            if (flushed > 0) {
                broadcastYouTubeSync({ type: 'queue_flushed', flushed });
            }
            return { flushed, remaining };
        } finally {
            this.flushing = false;
        }
    }
}
