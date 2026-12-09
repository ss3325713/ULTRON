/* Dual-layer Browser Fullscreen API + CSS Immersive Fallback controller */

import { showToast } from './api.js';

export function initFullscreenController() {
    const stage = document.getElementById('focus-room-stage');
    const enterBtn = document.getElementById('enter-fullscreen-btn');
    const exitBtn = document.getElementById('exit-fullscreen-btn');
    let fallbackActive = false;

    function isNativeFullscreen() {
        return Boolean(document.fullscreenElement || document.webkitFullscreenElement);
    }

    function syncVisualState() {
        const active = isNativeFullscreen() || fallbackActive;
        stage.classList.toggle('is-fullscreen', active);
        stage.classList.toggle('immersive-fallback', fallbackActive && !isNativeFullscreen());
        if (enterBtn) {
            enterBtn.setAttribute('aria-pressed', String(active));
        }
    }

    async function enterFullscreen() {
        if (isNativeFullscreen() || fallbackActive) return;

        const reqFn = stage.requestFullscreen || stage.webkitRequestFullscreen;
        if (document.fullscreenEnabled !== false && typeof reqFn === 'function') {
            try {
                await reqFn.call(stage, { navigationUI: 'hide' });
                fallbackActive = false;
                syncVisualState();
                return;
            } catch (err) {
                // Browser denied or blocked native fullscreen -> engage seamless CSS fallback
            }
        }
        fallbackActive = true;
        syncVisualState();
        showToast('Immersive full-screen view active (Esc to exit)');
    }

    async function exitFullscreen() {
        if (isNativeFullscreen()) {
            const exitFn = document.exitFullscreen || document.webkitExitFullscreen;
            if (typeof exitFn === 'function') {
                try {
                    await exitFn.call(document);
                } catch (e) {}
            }
        }
        fallbackActive = false;
        syncVisualState();
    }

    async function toggleFullscreen() {
        if (isNativeFullscreen() || fallbackActive) {
            await exitFullscreen();
        } else {
            await enterFullscreen();
        }
    }

    document.addEventListener('fullscreenchange', () => {
        if (!isNativeFullscreen()) {
            fallbackActive = false;
        }
        syncVisualState();
    });
    document.addEventListener('webkitfullscreenchange', syncVisualState);

    if (enterBtn) enterBtn.addEventListener('click', toggleFullscreen);
    if (exitBtn) exitBtn.addEventListener('click', exitFullscreen);

    document.addEventListener('keydown', (ev) => {
        const tag = (ev.target && ev.target.tagName) ? ev.target.tagName.toLowerCase() : '';
        const isTyping = tag === 'input' || tag === 'textarea' || tag === 'select' || (ev.target && ev.target.isContentEditable);

        if (ev.key === 'Escape') {
            if (fallbackActive || isNativeFullscreen()) {
                exitFullscreen();
            }
            return;
        }
        if (!isTyping && (ev.key === 'f' || ev.key === 'F') && !ev.ctrlKey && !ev.metaKey && !ev.altKey) {
            ev.preventDefault();
            toggleFullscreen();
        }
    });

    return { enterFullscreen, exitFullscreen, toggleFullscreen, isActive: () => isNativeFullscreen() || fallbackActive };
}
