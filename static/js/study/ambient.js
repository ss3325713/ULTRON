/* Offline Procedural Web Audio Ambient Study Soundscape (Strict User-Gesture Safe) */

import { apiRequest, showToast } from './api.js';

export function initAmbientController(initialPrefs = {}) {
    let ctx = null;
    let masterGain = null;
    let activeStopFn = null;
    let currentSound = initialPrefs.ambient_sound || 'none';
    let currentVol = typeof initialPrefs.ambient_volume === 'number' ? initialPrefs.ambient_volume : 0.35;
    let isPlaying = false;

    const statusLabel = document.getElementById('ambient-status-label');
    const volSlider = document.getElementById('ctrl-ambient-volume');
    const volVal = document.getElementById('val-ambient-vol');
    const buttons = Array.from(document.querySelectorAll('.sound-btn'));

    function ensureAudioContext() {
        if (!ctx) {
            const AudioCtx = window.AudioContext || window.webkitAudioContext;
            if (!AudioCtx) return null;
            ctx = new AudioCtx();
            masterGain = ctx.createGain();
            masterGain.gain.value = currentVol;
            masterGain.connect(ctx.destination);
        }
        if (ctx.state === 'suspended') {
            ctx.resume().catch(() => {});
        }
        return ctx;
    }

    function stopNodes() {
        if (activeStopFn) {
            try { activeStopFn(); } catch (e) {}
            activeStopFn = null;
        }
        isPlaying = false;
    }

    function createNoiseBuffer(audioCtx, seconds = 3, brown = false) {
        const len = Math.floor(audioCtx.sampleRate * seconds);
        const buf = audioCtx.createBuffer(1, len, audioCtx.sampleRate);
        const out = buf.getChannelData(0);
        let lastOut = 0.0;
        for (let i = 0; i < len; i++) {
            const white = Math.random() * 2 - 1;
            if (brown) {
                lastOut = (lastOut + 0.02 * white) / 1.02;
                out[i] = lastOut * 3.2;
            } else {
                out[i] = white * 0.45;
            }
        }
        return buf;
    }

    function startSound(kind) {
        stopNodes();
        currentSound = kind;
        updateUI();

        if (kind === 'none') {
            return;
        }

        const audioCtx = ensureAudioContext();
        if (!audioCtx) {
            showToast('Web Audio is not supported in this browser.');
            return;
        }

        const src = audioCtx.createBufferSource();
        src.buffer = createNoiseBuffer(audioCtx, 4, kind === 'brown' || kind === 'fireplace');
        src.loop = true;

        const filter = audioCtx.createBiquadFilter();
        if (kind === 'rain') {
            filter.type = 'bandpass';
            filter.frequency.value = 1100;
            filter.Q.value = 0.7;
        } else if (kind === 'fireplace') {
            filter.type = 'lowpass';
            filter.frequency.value = 420;
        } else {
            filter.type = 'lowpass';
            filter.frequency.value = 260;
        }

        src.connect(filter);
        filter.connect(masterGain);
        src.start();

        let crackleTimer = null;
        if (kind === 'fireplace') {
            crackleTimer = setInterval(() => {
                if (!ctx || ctx.state !== 'running' || !isPlaying) return;
                if (Math.random() < 0.45) {
                    const osc = audioCtx.createOscillator();
                    const g = audioCtx.createGain();
                    osc.type = 'triangle';
                    osc.frequency.value = 800 + Math.random() * 2400;
                    g.gain.setValueAtTime(0.001, audioCtx.currentTime);
                    g.gain.exponentialRampToValueAtTime(0.08 * Math.max(0.1, currentVol), audioCtx.currentTime + 0.01);
                    g.gain.exponentialRampToValueAtTime(0.0001, audioCtx.currentTime + 0.06);
                    osc.connect(g);
                    g.connect(masterGain);
                    osc.start();
                    osc.stop(audioCtx.currentTime + 0.065);
                }
            }, 340);
        }

        isPlaying = true;
        activeStopFn = () => {
            if (crackleTimer) clearInterval(crackleTimer);
            try { src.stop(); src.disconnect(); filter.disconnect(); } catch (e) {}
        };
        updateUI();
    }

    function updateUI() {
        buttons.forEach((b) => {
            b.classList.toggle('active', b.dataset.sound === currentSound);
        });
        if (volSlider) volSlider.value = String(Math.round(currentVol * 100));
        if (volVal) volVal.textContent = `${Math.round(currentVol * 100)}%`;
        if (statusLabel) {
            if (currentSound === 'none') {
                statusLabel.textContent = 'Muted';
            } else {
                statusLabel.textContent = isPlaying ? `Playing: ${currentSound}` : `Selected: ${currentSound} (click to play)`;
            }
        }
    }

    function persistPrefs() {
        apiRequest('/api/study/preferences', {
            method: 'PUT',
            json: { ambient_sound: currentSound, ambient_volume: Number(currentVol.toFixed(2)) },
        }).catch(() => {});
    }

    buttons.forEach((btn) => {
        btn.addEventListener('click', () => {
            const kind = btn.dataset.sound || 'none';
            startSound(kind);
            persistPrefs();
        });
    });

    if (volSlider) {
        volSlider.addEventListener('input', () => {
            currentVol = Math.max(0, Math.min(1, Number(volSlider.value) / 100));
            if (masterGain && ctx) {
                masterGain.gain.setValueAtTime(currentVol, ctx.currentTime);
            }
            if (volVal) volVal.textContent = `${Math.round(currentVol * 100)}%`;
        });
        volSlider.addEventListener('change', persistPrefs);
    }

    function applySavedState(prefs) {
        if (!prefs) return;
        if (typeof prefs.ambient_volume === 'number') currentVol = prefs.ambient_volume;
        if (prefs.ambient_sound) currentSound = prefs.ambient_sound;
        updateUI(); // Never auto-starts AudioContext on page load!
    }

    updateUI();
    return { applySavedState, stopNodes };
}
