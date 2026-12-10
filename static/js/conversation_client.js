/* Shared persistent conversation API and IndexedDB outbox. */

const DB_NAME = 'ultron_conversation_queue_v1';
const DB_VERSION = 1;

function uuid() {
    if (globalThis.crypto && typeof globalThis.crypto.randomUUID === 'function') return globalThis.crypto.randomUUID();
    return `local-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 12)}`;
}

function openQueueDb() {
    return new Promise((resolve, reject) => {
        if (typeof indexedDB === 'undefined') {
            reject(new Error('This browser cannot safely store an offline message queue.'));
            return;
        }
        const request = indexedDB.open(DB_NAME, DB_VERSION);
        request.onupgradeneeded = () => {
            const db = request.result;
            if (!db.objectStoreNames.contains('outbox')) db.createObjectStore('outbox', { keyPath: 'id' });
            if (!db.objectStoreNames.contains('drafts')) db.createObjectStore('drafts', { keyPath: 'id' });
        };
        request.onsuccess = () => resolve(request.result);
        request.onerror = () => reject(request.error || new Error('Could not open the offline message queue.'));
        request.onblocked = () => reject(new Error('Close another ULTRON tab to initialize offline message storage.'));
    });
}

async function queueOperation(storeName, mode, operation) {
    const db = await openQueueDb();
    return new Promise((resolve, reject) => {
        const tx = db.transaction(storeName, mode);
        const store = tx.objectStore(storeName);
        let result;
        try { result = operation(store); } catch (err) { db.close(); reject(err); return; }
        tx.oncomplete = () => { db.close(); resolve(result && result.result); };
        tx.onerror = () => { db.close(); reject(tx.error || new Error('Offline storage operation failed.')); };
        tx.onabort = () => { db.close(); reject(tx.error || new Error('Offline storage operation was canceled.')); };
    });
}

async function readAll(storeName) {
    const db = await openQueueDb();
    return new Promise((resolve, reject) => {
        const tx = db.transaction(storeName, 'readonly');
        const req = tx.objectStore(storeName).getAll();
        req.onsuccess = () => resolve(req.result || []);
        req.onerror = () => reject(req.error || new Error('Could not read offline storage.'));
        tx.oncomplete = () => db.close();
        tx.onerror = () => { db.close(); reject(tx.error || new Error('Could not read offline storage.')); };
    });
}

export class ConversationApiError extends Error {
    constructor(message, status = 0) {
        super(message);
        this.name = 'ConversationApiError';
        this.status = status;
    }
}

async function request(url, options = {}) {
    let response;
    try {
        response = await fetch(url, {
            method: options.method || 'GET',
            credentials: 'same-origin',
            cache: 'no-store',
            headers: options.json === undefined ? (options.headers || {}) : {
                'Content-Type': 'application/json', ...(options.headers || {}),
            },
            body: options.json === undefined ? options.body : JSON.stringify(options.json),
            signal: options.signal,
        });
    } catch (err) {
        throw new ConversationApiError(err && err.message ? err.message : 'Network connection failed.');
    }
    const body = await response.json().catch(() => ({}));
    if (!response.ok) {
        throw new ConversationApiError(body.detail || body.error || `Request failed (${response.status}).`, response.status);
    }
    return body;
}

export class ConversationClient {
    constructor(surface) {
        if (surface !== 'main' && surface !== 'study') throw new Error('Unknown conversation surface.');
        this.surface = surface;
        this.flushing = false;
    }

    create(title = 'New conversation') {
        return request('/api/conversations', { method: 'POST', json: { surface: this.surface, title } });
    }

    list(options = {}) {
        const params = new URLSearchParams({ surface: this.surface, limit: String(options.limit || 50) });
        if (options.q) params.set('q', options.q);
        if (options.includeArchived) params.set('include_archived', 'true');
        if (options.cursor) {
            params.set('before_updated_at', String(options.cursor.before_updated_at));
            params.set('before_id', options.cursor.before_id);
            params.set('before_pinned', String(Boolean(options.cursor.before_pinned)));
        }
        return request(`/api/conversations?${params.toString()}`);
    }

    messages(conversationId, options = {}) {
        const params = new URLSearchParams({ limit: String(options.limit || 50) });
        if (options.beforeSeq) params.set('before_seq', String(options.beforeSeq));
        return request(`/api/conversations/${encodeURIComponent(conversationId)}/messages?${params.toString()}`);
    }

    beginTurn(conversationId, content, idempotencyKey, metadata = {}) {
        return request(`/api/conversations/${encodeURIComponent(conversationId)}/turns`, {
            method: 'POST', json: { content, idempotency_key: idempotencyKey, metadata },
        });
    }

    update(conversationId, updates) {
        return request(`/api/conversations/${encodeURIComponent(conversationId)}`, { method: 'PATCH', json: updates });
    }

    remove(conversationId) {
        return request(`/api/conversations/${encodeURIComponent(conversationId)}`, { method: 'DELETE' });
    }

    restore(conversationId) {
        return request(`/api/conversations/${encodeURIComponent(conversationId)}/restore`, { method: 'POST' });
    }

    saveDraft(conversationId, content) {
        const id = `${this.surface}:${conversationId || 'new'}`;
        const text = String(content || '');
        return queueOperation('drafts', 'readwrite', (store) => {
            if (!text.trim()) return store.delete(id);
            return store.put({ id, surface: this.surface, conversationId: conversationId || null, content: text, updatedAt: Date.now() });
        });
    }

    async loadDraft(conversationId) {
        const id = `${this.surface}:${conversationId || 'new'}`;
        const db = await openQueueDb();
        return new Promise((resolve, reject) => {
            const tx = db.transaction('drafts', 'readonly');
            const req = tx.objectStore('drafts').get(id);
            req.onsuccess = () => resolve(req.result || null);
            req.onerror = () => reject(req.error || new Error('Could not restore the message draft.'));
            tx.oncomplete = () => db.close();
            tx.onerror = () => { db.close(); reject(tx.error || new Error('Could not restore the message draft.')); };
        });
    }

    async queueTurn({ conversationId, content, metadata = {}, idempotencyKey = uuid() }) {
        const clean = String(content || '').trim();
        if (!clean) throw new Error('Message content is required.');
        const row = {
            id: idempotencyKey, surface: this.surface, conversationId: conversationId || `local-${uuid()}`,
            content: clean, metadata, createdAt: Date.now(), status: 'queued', attempts: 0,
        };
        await queueOperation('outbox', 'readwrite', (store) => store.put(row));
        return row;
    }

    async pendingTurns() {
        return (await readAll('outbox')).filter((row) => row.surface === this.surface)
            .sort((a, b) => a.createdAt - b.createdAt || a.id.localeCompare(b.id));
    }

    async pendingCount() {
        const drafts = (await readAll('drafts')).filter((row) => row.surface === this.surface && row.content.trim());
        return (await this.pendingTurns()).length + drafts.length;
    }

    async flushPending({ onStatus = () => {}, onSaved = async () => {} } = {}) {
        if (this.flushing || (typeof navigator !== 'undefined' && navigator.onLine === false)) return;
        this.flushing = true;
        try {
            let queue = await this.pendingTurns();
            while (queue.length && !(typeof navigator !== 'undefined' && navigator.onLine === false)) {
                let row = queue[0];
                onStatus(row, 'syncing');
                let persisted = false;
                try {
                    if (row.conversationId.startsWith('local-')) {
                        const created = await this.create(row.content.slice(0, 80) || 'New conversation');
                        const oldId = row.conversationId;
                        const db = await openQueueDb();
                        await new Promise((resolve, reject) => {
                            const tx = db.transaction('outbox', 'readwrite');
                            const store = tx.objectStore('outbox');
                            const req = store.getAll();
                            req.onsuccess = () => {
                                (req.result || []).filter((item) => item.conversationId === oldId).forEach((item) => {
                                    item.conversationId = created.id;
                                    store.put(item);
                                });
                            };
                            tx.oncomplete = () => { db.close(); resolve(); };
                            tx.onerror = () => { db.close(); reject(tx.error || new Error('Could not update queued conversation.')); };
                        });
                        row = { ...row, conversationId: created.id };
                    }
                    const turn = await this.beginTurn(row.conversationId, row.content, row.id, row.metadata);
                    await queueOperation('outbox', 'readwrite', (store) => store.delete(row.id));
                    persisted = true;
                    await this.saveDraft(row.conversationId, '');
                    onStatus(row, 'synced');
                    await onSaved(row, turn);
                    queue = await this.pendingTurns();
                } catch (err) {
                    if (persisted) {
                        onStatus(row, 'saved_generation_failed', err);
                        queue = await this.pendingTurns();
                        continue;
                    }
                    const status = err && err.status === 401 ? 'auth_required' : 'failed';
                    onStatus(row, status, err);
                    await queueOperation('outbox', 'readwrite', (store) => store.put({ ...row, status, attempts: (row.attempts || 0) + 1 }));
                    break;
                }
            }
        } finally {
            this.flushing = false;
        }
    }
}

export function newIdempotencyKey() { return uuid(); }
