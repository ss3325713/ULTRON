/* Custom Background Upload, Live Preview, Authenticated Retrieval & Offline Cache */

import { apiRequest, showToast, uploadBackgroundBinary } from './api.js';

const MAX_UPLOAD_BYTES = 5 * 1024 * 1024;
const ALLOWED_MIME = new Set(['image/jpeg', 'image/png', 'image/webp']);
const IDB_NAME = 'ultron_study_bg_cache';
const IDB_STORE = 'blobs';

function idbOpen() {
    return new Promise((resolve, reject) => {
        if (!window.indexedDB) return reject(new Error('No IndexedDB'));
        const req = indexedDB.open(IDB_NAME, 1);
        req.onupgradeneeded = () => {
            if (!req.result.objectStoreNames.contains(IDB_STORE)) {
                req.result.createObjectStore(IDB_STORE);
            }
        };
        req.onsuccess = () => resolve(req.result);
        req.onerror = () => reject(req.error);
    });
}

async function idbPutBlob(key, blob) {
    try {
        const db = await idbOpen();
        const tx = db.transaction(IDB_STORE, 'readwrite');
        tx.objectStore(IDB_STORE).put(blob, key);
    } catch (e) {}
}

async function idbGetBlob(key) {
    try {
        const db = await idbOpen();
        return await new Promise((resolve) => {
            const tx = db.transaction(IDB_STORE, 'readonly');
            const req = tx.objectStore(IDB_STORE).get(key);
            req.onsuccess = () => resolve(req.result || null);
            req.onerror = () => resolve(null);
        });
    } catch (e) {
        return null;
    }
}

export function initBackgroundController() {
    let backgrounds = [];
    let prefs = {
        active_background_id: 'builtin_library_lamp',
        bg_fit: 'cover',
        bg_pos_x: 50,
        bg_pos_y: 50,
        bg_brightness: 0.75,
        bg_overlay_opacity: 0.55,
    };
    let pendingFile = null;
    let pendingPreviewUrl = null;
    let activeObjectUrl = null;

    const bgLayer = document.getElementById('bg-image-layer');
    const overlayLayer = document.getElementById('bg-overlay-layer');
    const previewBadge = document.getElementById('preview-mode-badge');
    const previewBar = document.getElementById('bg-preview-bar');
    const previewName = document.getElementById('bg-preview-filename');
    const thumbsGrid = document.getElementById('bg-thumbs-grid');

    const fileInput = document.getElementById('bg-file-input');
    const chooseBtn = document.getElementById('bg-upload-choose-btn');
    const resetBtn = document.getElementById('bg-reset-btn');
    const applyPreviewBtn = document.getElementById('bg-preview-apply-btn');
    const cancelPreviewBtn = document.getElementById('bg-preview-cancel-btn');

    const brightInput = document.getElementById('ctrl-bg-brightness');
    const overlayInput = document.getElementById('ctrl-bg-overlay');
    const posXInput = document.getElementById('ctrl-bg-posx');
    const posYInput = document.getElementById('ctrl-bg-posy');
    const fitSelect = document.getElementById('ctrl-bg-fit');

    const brightVal = document.getElementById('val-bg-bright');
    const overlayVal = document.getElementById('val-bg-overlay');
    const posXVal = document.getElementById('val-bg-posx');
    const posYVal = document.getElementById('val-bg-posy');

    function bgSrcUrl(bg) {
        if (!bg) return '/static/study/presets/builtin_library_lamp.svg';
        if (bg.kind === 'builtin') {
            return `/static/study/presets/${bg.stored_filename}`;
        }
        return `/api/study/backgrounds/file/${bg.id}`;
    }

    function applyVisualStyles(customUrl = null) {
        const activeBg = backgrounds.find((b) => b.id === prefs.active_background_id) || backgrounds[0];
        const targetUrl = customUrl || bgSrcUrl(activeBg);

        if (bgLayer) {
            if (!customUrl && activeBg && activeBg.kind === 'uploaded') {
                // Fetch authenticated image or fallback cleanly to offline IndexedDB copy
                loadAuthenticatedOrCached(activeBg.id, targetUrl);
            } else {
                bgLayer.style.backgroundImage = `url("${targetUrl}")`;
            }
            bgLayer.style.backgroundSize = prefs.bg_fit === 'contain' ? 'contain' : 'cover';
            bgLayer.style.backgroundPosition = `${prefs.bg_pos_x}% ${prefs.bg_pos_y}%`;
            bgLayer.style.filter = `brightness(${prefs.bg_brightness})`;
        }
        if (overlayLayer) {
            overlayLayer.style.opacity = String(prefs.bg_overlay_opacity);
        }

        if (brightInput) brightInput.value = String(Math.round(prefs.bg_brightness * 100));
        if (overlayInput) overlayInput.value = String(Math.round(prefs.bg_overlay_opacity * 100));
        if (posXInput) posXInput.value = String(prefs.bg_pos_x);
        if (posYInput) posYInput.value = String(prefs.bg_pos_y);
        if (fitSelect) fitSelect.value = prefs.bg_fit;

        if (brightVal) brightVal.textContent = `${Math.round(prefs.bg_brightness * 100)}%`;
        if (overlayVal) overlayVal.textContent = `${Math.round(prefs.bg_overlay_opacity * 100)}%`;
        if (posXVal) posXVal.textContent = `${prefs.bg_pos_x}%`;
        if (posYVal) posYVal.textContent = `${prefs.bg_pos_y}%`;
    }

    async function loadAuthenticatedOrCached(bgId, url) {
        try {
            const resp = await fetch(url, { credentials: 'same-origin' });
            if (!resp.ok) throw new Error('HTTP ' + resp.status);
            const blob = await resp.blob();
            await idbPutBlob(bgId, blob);
            if (activeObjectUrl) URL.revokeObjectURL(activeObjectUrl);
            activeObjectUrl = URL.createObjectURL(blob);
            if (!pendingPreviewUrl && bgLayer && prefs.active_background_id === bgId) {
                bgLayer.style.backgroundImage = `url("${activeObjectUrl}")`;
            }
        } catch (err) {
            const cached = await idbGetBlob(bgId);
            if (cached && bgLayer && !pendingPreviewUrl) {
                if (activeObjectUrl) URL.revokeObjectURL(activeObjectUrl);
                activeObjectUrl = URL.createObjectURL(cached);
                bgLayer.style.backgroundImage = `url("${activeObjectUrl}")`;
            }
        }
    }

    function renderThumbs() {
        if (!thumbsGrid) return;
        thumbsGrid.innerHTML = '';
        for (const bg of backgrounds) {
            const card = document.createElement('div');
            card.className = `bg-thumb-card${bg.id === prefs.active_background_id ? ' active' : ''}`;
            card.tabIndex = 0;
            card.setAttribute('role', 'button');
            card.setAttribute('aria-label', `Select background ${bg.label}`);

            const img = document.createElement('img');
            img.className = 'bg-thumb-img';
            img.alt = bg.label;
            img.src = bgSrcUrl(bg);

            const lbl = document.createElement('div');
            lbl.className = 'bg-thumb-label';
            lbl.textContent = bg.label;

            card.appendChild(img);
            card.appendChild(lbl);

            if (bg.kind === 'uploaded') {
                const delBtn = document.createElement('button');
                delBtn.type = 'button';
                delBtn.className = 'bg-delete-btn';
                delBtn.title = 'Delete custom background';
                delBtn.setAttribute('aria-label', `Delete ${bg.label}`);
                delBtn.innerHTML = '<i class="fa-solid fa-xmark" aria-hidden="true"></i>';
                delBtn.addEventListener('click', async (ev) => {
                    ev.stopPropagation();
                    try {
                        const res = await apiRequest(`/api/study/backgrounds/${bg.id}`, { method: 'DELETE' });
                        backgrounds = backgrounds.filter((x) => x.id !== bg.id);
                        if (res.preferences) Object.assign(prefs, res.preferences);
                        renderThumbs();
                        applyVisualStyles();
                        showToast('Custom background removed.');
                    } catch (e) {
                        showToast(e.message);
                    }
                });
                card.appendChild(delBtn);
            }

            const pick = async () => {
                clearPendingPreview();
                prefs.active_background_id = bg.id;
                renderThumbs();
                applyVisualStyles();
                await savePrefs({ active_background_id: bg.id });
            };
            card.addEventListener('click', pick);
            card.addEventListener('keydown', (e) => {
                if (e.key === 'Enter' || e.key === ' ') {
                    e.preventDefault();
                    pick();
                }
            });

            thumbsGrid.appendChild(card);
        }
    }

    async function savePrefs(partial) {
        try {
            const res = await apiRequest('/api/study/backgrounds/preferences', {
                method: 'PUT',
                json: partial,
            });
            if (res.preferences) Object.assign(prefs, res.preferences);
        } catch (err) {
            showToast(err.message);
        }
    }

    function clearPendingPreview() {
        pendingFile = null;
        if (pendingPreviewUrl) {
            URL.revokeObjectURL(pendingPreviewUrl);
            pendingPreviewUrl = null;
        }
        if (fileInput) fileInput.value = '';
        if (previewBar) previewBar.classList.add('hidden');
        if (previewBadge) previewBadge.classList.add('hidden');
    }

    if (chooseBtn && fileInput) {
        chooseBtn.addEventListener('click', () => fileInput.click());
        fileInput.addEventListener('change', () => {
            const file = fileInput.files && fileInput.files[0];
            if (!file) return;
            if (file.size > MAX_UPLOAD_BYTES) {
                showToast('Image exceeds 5 MB limit.');
                fileInput.value = '';
                return;
            }
            const extOk = /\.(jpe?g|png|webp)$/i.test(file.name);
            if (!ALLOWED_MIME.has(file.type) && !extOk) {
                showToast('Only JPG, PNG, and WebP images are supported.');
                fileInput.value = '';
                return;
            }
            clearPendingPreview();
            pendingFile = file;
            pendingPreviewUrl = URL.createObjectURL(file);
            if (previewName) previewName.textContent = `Preview: ${file.name}`;
            if (previewBar) previewBar.classList.remove('hidden');
            if (previewBadge) previewBadge.classList.remove('hidden');
            applyVisualStyles(pendingPreviewUrl);
        });
    }

    if (applyPreviewBtn) {
        applyPreviewBtn.addEventListener('click', async () => {
            if (!pendingFile) return;
            applyPreviewBtn.disabled = true;
            try {
                const upRes = await uploadBackgroundBinary(pendingFile, pendingFile.name.replace(/\.[^.]+$/, ''));
                const newBg = upRes.background;
                backgrounds = backgrounds.filter((b) => b.id !== newBg.id);
                backgrounds.unshift(newBg);
                prefs.active_background_id = newBg.id;
                await idbPutBlob(newBg.id, pendingFile);
                clearPendingPreview();
                await savePrefs({
                    active_background_id: newBg.id,
                    bg_fit: prefs.bg_fit,
                    bg_pos_x: prefs.bg_pos_x,
                    bg_pos_y: prefs.bg_pos_y,
                    bg_brightness: prefs.bg_brightness,
                    bg_overlay_opacity: prefs.bg_overlay_opacity,
                });
                renderThumbs();
                applyVisualStyles();
                showToast('Custom background saved.');
            } catch (err) {
                showToast(err.message);
            } finally {
                applyPreviewBtn.disabled = false;
            }
        });
    }

    if (cancelPreviewBtn) {
        cancelPreviewBtn.addEventListener('click', () => {
            clearPendingPreview();
            applyVisualStyles();
        });
    }

    if (resetBtn) {
        resetBtn.addEventListener('click', async () => {
            clearPendingPreview();
            try {
                const res = await apiRequest('/api/study/backgrounds/reset', { method: 'POST' });
                if (res.preferences) Object.assign(prefs, res.preferences);
                renderThumbs();
                applyVisualStyles();
                showToast('Background reset to default.');
            } catch (err) {
                showToast(err.message);
            }
        });
    }

    function wireControl(el, key, parser, commitKey) {
        if (!el) return;
        const sync = () => {
            prefs[key] = parser(el.value);
            applyVisualStyles(pendingPreviewUrl);
        };
        el.addEventListener('input', sync);
        el.addEventListener('change', () => {
            sync();
            if (!pendingPreviewUrl) {
                savePrefs({ [commitKey || key]: prefs[key] });
            }
        });
    }

    wireControl(brightInput, 'bg_brightness', (v) => Number((Number(v) / 100).toFixed(2)));
    wireControl(overlayInput, 'bg_overlay_opacity', (v) => Number((Number(v) / 100).toFixed(2)));
    wireControl(posXInput, 'bg_pos_x', (v) => parseInt(v, 10));
    wireControl(posYInput, 'bg_pos_y', (v) => parseInt(v, 10));
    wireControl(fitSelect, 'bg_fit', (v) => (v === 'contain' ? 'contain' : 'cover'));

    function loadData(bgList, prefData) {
        if (Array.isArray(bgList)) backgrounds = bgList;
        if (prefData) Object.assign(prefs, prefData);
        renderThumbs();
        applyVisualStyles(pendingPreviewUrl);
    }

    return { loadData };
}
