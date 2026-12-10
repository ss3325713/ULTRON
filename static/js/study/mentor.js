/* Phase 6: AI Study Mentor & Voice Companion Controller (Zero External Libraries) */

import { apiRequest, showToast } from './api.js';
import { escapeHtml, renderEmptyState } from './ui_shared.js';

const MODE_LABELS = {
    explain: 'Explain',
    doubt: 'Solve Doubt',
    revision: 'Revision Plan',
    quiz: 'Active Quiz',
};

function getSpeechRecognitionCtor() {
    if (typeof window === 'undefined') return null;
    return window.SpeechRecognition || window.webkitSpeechRecognition || null;
}

function normalizeContextEngine(rawEngine, payload = {}) {
    const raw = String(rawEngine || payload.ai_mode || payload.provider || '').trim().toLowerCase();
    const st = (payload && typeof payload.engine_status === 'object' && payload.engine_status) ? payload.engine_status : {};
    const geminiConfigured = Boolean(st.gemini_configured || payload.gemini_available === true || (raw.includes('gemini') && !raw.includes('offline')));
    const ollamaModel = String(st.ollama_model || '').trim();
    const ollamaConfigured = Boolean(ollamaModel || payload.ollama_available === true || (raw.includes('ollama') && !raw.includes('offline')));

    if (geminiConfigured) {
        return {
            label: ollamaConfigured ? 'Gemini + Ollama Ready' : 'Gemini Ready',
            badgeClass: 'badge-soft badge-sage',
        };
    }
    if (ollamaConfigured) {
        return {
            label: ollamaModel ? `Ollama (${ollamaModel})` : 'Ollama Local',
            badgeClass: 'badge-soft badge-amber',
        };
    }
    return { label: 'Offline Ready', badgeClass: 'badge-soft' };
}

function normalizeResponseEngine(rawEngine, res = {}) {
    const raw = String(rawEngine || res.ai_mode || res.provider || res.source || '').trim().toLowerCase();
    if (raw.includes('timer') || raw === 'command' || (!raw && res.timers && res.timer_action)) {
        return 'Timer Command';
    }
    if (raw.includes('gemini')) return 'Gemini';
    if (raw.includes('ollama')) return 'Ollama';
    if (res.timers && !raw) return 'Timer Command';
    return 'Offline Brief';
}

function formatInlineEscaped(escapedChunk) {
    const codeTokens = [];
    const withCodeTokens = escapedChunk.replace(/`([^`\n]+)`/g, (_, inner) => {
        const idx = codeTokens.length;
        codeTokens.push(`<code class="mentor-inline-code">${inner}</code>`);
        return `\u0000CODE_${idx}\u0000`;
    });

    const withBold = withCodeTokens.replace(/\*\*([^*\n]+)\*\*/g, '<strong>$1</strong>');
    const withBreaks = withBold.replace(/\n/g, '<br>');

    return withBreaks.replace(/\u0000CODE_(\d+)\u0000/g, (_, idxStr) => codeTokens[Number(idxStr)] || '');
}

function formatMentorMessageHtml(rawText) {
    const cleaned = String(rawText ?? '').replace(/\u0000/g, '').replace(/\r\n/g, '\n').trim();
    if (!cleaned) return '';

    const escaped = escapeHtml(cleaned);
    const solTokens = [];
    const withSolTokens = escaped.replace(/\[\[SOL\]\]([\s\S]*?)\[\[\/SOL\]\]/g, (_, inner) => {
        const idx = solTokens.length;
        const innerHtml = formatInlineEscaped(inner.trim().replace(/\n{2,}/g, '\n'));
        solTokens.push(
            `<span class="mentor-sol-pill"><i class="fa-solid fa-check-double" aria-hidden="true"></i> <span>${innerHtml}</span></span>`,
        );
        return `\u0000SOL_${idx}\u0000`;
    });

    const paragraphs = withSolTokens.split(/\n{2,}/).filter((p) => p.trim().length > 0);
    if (paragraphs.length === 0) {
        return '';
    }

    return paragraphs
        .map((para) => {
            const formatted = formatInlineEscaped(para.trim()).replace(
                /\u0000SOL_(\d+)\u0000/g,
                (_, idxStr) => solTokens[Number(idxStr)] || '',
            );
            return `<p class="mentor-msg-para">${formatted}</p>`;
        })
        .join('');
}

function stripTextForSpeech(rawText) {
    return String(rawText || '')
        .replace(/\[\[SOL\]\]|\[\[\/SOL\]\]/g, ' ')
        .replace(/\$\$[\s\S]*?\$\$|\$[^$\n]+\$/g, ' ')
        .replace(/[`*_#]/g, '')
        .replace(/\s+/g, ' ')
        .trim();
}

export function initMentorController({ getTimerContext, applyTimers, onFocusSelect, onNavigateTab } = {}) {
    let activeMode = 'explain';
    let isAsking = false;
    let isRefreshing = false;
    let serverContext = { subject: 'Core Learning', subject_id: null, topic: '' };
    let recommendations = [];
    let messages = [];
    let msgSeq = 0;
    let activeSpeechMessageId = null;
    let speechActive = false;
    let speechPaused = false;
    let speechRunId = 0;

    // Single-instance SpeechRecognition guard
    let recognition = null;
    let isListening = false;

    const contextBannerEl = document.getElementById('mentor-context-banner');
    const engineBadgeEl = document.getElementById('mentor-engine-badge');
    const refreshBtn = document.getElementById('mentor-refresh-btn');
    const recListEl = document.getElementById('mentor-recommendations-list');
    const modeBtns = Array.from(document.querySelectorAll('[data-mentor-mode]'));
    const promptBtns = Array.from(document.querySelectorAll('[data-mentor-prompt]'));
    const chatThreadEl = document.getElementById('mentor-chat-thread');
    const formEl = document.getElementById('mentor-form');
    const inputEl = document.getElementById('mentor-input');
    const micBtn = document.getElementById('mentor-mic-btn');
    const speakToggleEl = document.getElementById('mentor-speak-toggle');
    const sendBtn = document.getElementById('mentor-send-btn');
    const voiceStatusEl = document.getElementById('mentor-voice-status');

    function setVoiceStatus(text, isError = false) {
        if (!voiceStatusEl) return;
        voiceStatusEl.textContent = text || '';
        voiceStatusEl.classList.toggle('is-error', Boolean(isError && text));
    }

    function readEffectiveContext() {
        const timerCtx = typeof getTimerContext === 'function' ? (getTimerContext() || {}) : {};
        const subject = String(timerCtx.subject || serverContext.subject || 'Core Learning').trim() || 'Core Learning';
        const subjectId = timerCtx.subject_id ?? serverContext.subject_id ?? null;
        const topic = String(timerCtx.topic_text || timerCtx.topic || serverContext.topic || '').trim();
        return { subject, subject_id: subjectId, topic };
    }

    function syncContextBanner() {
        if (!contextBannerEl) return;
        const ctx = readEffectiveContext();
        const topicPart = ctx.topic
            ? ` &bull; <span class="mentor-context-topic">${escapeHtml(ctx.topic)}</span>`
            : '';
        contextBannerEl.innerHTML = `
            <i class="fa-solid fa-bookmark" style="color:var(--amber);" aria-hidden="true"></i>
            <span>Active Focus: <strong>${escapeHtml(ctx.subject)}</strong>${topicPart}</span>
        `;
    }

    function setEngineBadge(label, badgeClass = 'badge-soft badge-amber') {
        if (!engineBadgeEl) return;
        engineBadgeEl.textContent = label;
        engineBadgeEl.className = badgeClass;
    }

    function syncModeButtons() {
        modeBtns.forEach((btn) => {
            const on = btn.dataset.mentorMode === activeMode;
            btn.classList.toggle('active', on);
            btn.setAttribute('aria-pressed', String(on));
        });
    }

    function renderRecommendations() {
        if (!recListEl) return;
        if (!Array.isArray(recommendations) || recommendations.length === 0) {
            recListEl.innerHTML = renderEmptyState(
                'fa-solid fa-compass',
                'No Urgent Gaps Detected',
                'Add subjects, overdue tasks, flashcards, or low-confidence journal entries to receive tailored revision priorities.',
            );
            return;
        }

        recListEl.innerHTML = recommendations
            .map((rec, idx) => {
                const title = String(rec.title || rec.topic || rec.label || 'Revision Item').trim();
                const subject = String(rec.subject || rec.subject_name || '').trim();
                const reason = String(rec.reason || rec.detail || rec.summary || rec.subtitle || '').trim();
                const badgeText = String(rec.priority_label || rec.urgency || rec.tag || (rec.priority ? `P${rec.priority}` : '')).trim();
                const actType = String(rec.action_type || 'focus').toLowerCase();
                const actLabelMap = {
                    flashcards: { icon: 'fa-clone', label: 'Open Cards' },
                    planner: { icon: 'fa-calendar-day', label: 'Open Planner' },
                    journal: { icon: 'fa-feather-pointed', label: 'Open Journal' },
                    focus: { icon: 'fa-crosshairs', label: 'Focus' },
                };
                const actMeta = actLabelMap[actType] || actLabelMap.focus;
                return `
                    <div class="mgmt-item-card mentor-rec-card">
                        <div class="mgmt-item-main">
                            <div class="mgmt-item-title-row">
                                <strong>${escapeHtml(title)}</strong>
                                ${subject ? `<span class="badge-soft badge-amber">${escapeHtml(subject)}</span>` : ''}
                                ${badgeText ? `<span class="badge-soft">${escapeHtml(badgeText)}</span>` : ''}
                            </div>
                            ${reason ? `<div class="mgmt-item-meta">${escapeHtml(reason)}</div>` : ''}
                        </div>
                        <div class="mgmt-item-actions">
                            <button type="button" class="btn-primary-amber btn-mini" data-rec-action="revise" data-rec-idx="${idx}">
                                <i class="fa-solid fa-wand-magic-sparkles" aria-hidden="true"></i> Revise
                            </button>
                            <button type="button" class="btn-secondary btn-mini" data-rec-action="navigate" data-rec-idx="${idx}">
                                <i class="fa-solid ${escapeHtml(actMeta.icon)}" aria-hidden="true"></i> ${escapeHtml(actMeta.label)}
                            </button>
                        </div>
                    </div>
                `;
            })
            .join('');
    }

    function renderChatThread() {
        if (!chatThreadEl) return;
        if (messages.length === 0 && !isAsking) {
            chatThreadEl.innerHTML = `
                <div class="study-empty-state mentor-empty-state">
                    <i class="fa-solid fa-graduation-cap" aria-hidden="true"></i>
                    <div class="study-empty-title">Your Quiet Study Mentor Is Ready</div>
                    <div class="study-empty-sub">
                        Ask for intuitive explanations, step-by-step doubt solving, spaced revision priorities, or active quizzes.
                        Works offline with local brief fallbacks and can control Focus Room timers directly (e.g. &ldquo;Start Pomodoro&rdquo;, &ldquo;Pause timer&rdquo;).
                    </div>
                </div>
            `;
            return;
        }

        const bubblesHtml = messages
            .map((msg) => {
                if (msg.role === 'user') {
                    return `
                        <article class="mentor-msg mentor-msg-user">
                            <div class="mentor-msg-head">
                                <span class="mentor-msg-author">You</span>
                                <span class="badge-soft">${escapeHtml(MODE_LABELS[msg.mode] || 'Explain')}</span>
                            </div>
                            <div class="mentor-msg-body">${formatMentorMessageHtml(msg.text)}</div>
                        </article>
                    `;
                }
                if (msg.role === 'error') {
                    return `
                        <article class="mentor-msg mentor-msg-error" role="alert">
                            <div class="mentor-msg-head">
                                <span class="mentor-msg-author">Connection Interrupted</span>
                                <span class="badge-soft badge-crimson">Retryable</span>
                            </div>
                            <div class="mentor-msg-body">
                                <p class="mentor-msg-para">${escapeHtml(msg.text)}</p>
                            </div>
                            <div class="mentor-msg-actions">
                                <button type="button" class="btn-secondary btn-mini" data-mentor-retry="${escapeHtml(msg.id)}">
                                    <i class="fa-solid fa-rotate-right" aria-hidden="true"></i> Retry
                                </button>
                            </div>
                        </article>
                    `;
                }
                return `
                    <article class="mentor-msg mentor-msg-assistant">
                        <div class="mentor-msg-head">
                            <span class="mentor-msg-author">ULTRON Mentor</span>
                            <span class="badge-soft badge-amber mentor-msg-engine">${escapeHtml(msg.engine || 'Offline Brief')}</span>
                        </div>
                        <div class="mentor-msg-body">${formatMentorMessageHtml(msg.text)}</div>
                        <div class="mentor-msg-actions mentor-speech-actions" aria-label="Response audio controls">
                            <button type="button" class="btn-secondary btn-mini" data-mentor-speak="${escapeHtml(msg.id)}" aria-label="Speak this response">
                                <i class="fa-solid fa-volume-high" aria-hidden="true"></i> Speak
                            </button>
                            <button type="button" class="btn-secondary btn-mini" data-mentor-pause="${escapeHtml(msg.id)}" aria-label="Pause response speech" disabled>
                                <i class="fa-solid fa-pause" aria-hidden="true"></i> Pause
                            </button>
                        </div>
                    </article>
                `;
            })
            .join('');

        const loadingHtml = isAsking
            ? `
                <article class="mentor-msg mentor-msg-assistant mentor-msg-loading" aria-busy="true">
                    <div class="mentor-msg-head">
                        <span class="mentor-msg-author">ULTRON Mentor</span>
                        <span class="badge-soft">Thinking...</span>
                    </div>
                    <div class="study-loading-row">
                        <i class="fa-solid fa-spinner fa-spin" aria-hidden="true"></i>
                        <span>Synthesizing guidance...</span>
                    </div>
                </article>
            `
            : '';

        chatThreadEl.innerHTML = bubblesHtml + loadingHtml;
        syncSpeechControls();
        chatThreadEl.scrollTop = chatThreadEl.scrollHeight;
    }

    function syncSpeechControls() {
        if (!chatThreadEl) return;
        const speakButtons = chatThreadEl.querySelectorAll('[data-mentor-speak]');
        const pauseButtons = chatThreadEl.querySelectorAll('[data-mentor-pause]');
        speakButtons.forEach((button) => {
            button.disabled = speechActive && button.dataset.mentorSpeak === activeSpeechMessageId;
        });
        pauseButtons.forEach((button) => {
            const isActive = speechActive && button.dataset.mentorPause === activeSpeechMessageId;
            button.disabled = !isActive;
            button.innerHTML = speechPaused
                ? '<i class="fa-solid fa-play" aria-hidden="true"></i> Resume'
                : '<i class="fa-solid fa-pause" aria-hidden="true"></i> Pause';
            button.setAttribute('aria-label', speechPaused ? 'Resume response speech' : 'Pause response speech');
        });
    }

    function splitSpeechText(text, maxChars = 900) {
        const chunks = [];
        let rest = text.trim();
        while (rest.length > maxChars) {
            let splitAt = rest.lastIndexOf(' ', maxChars);
            if (splitAt < Math.floor(maxChars * 0.55)) splitAt = maxChars;
            chunks.push(rest.slice(0, splitAt).trim());
            rest = rest.slice(splitAt).trim();
        }
        if (rest) chunks.push(rest);
        return chunks;
    }

    function speakResponse(message) {
        if (!message || typeof window === 'undefined' || !('speechSynthesis' in window) || typeof SpeechSynthesisUtterance === 'undefined') {
            setVoiceStatus('Speech playback is not supported in this browser.', true);
            return;
        }
        const plain = stripTextForSpeech(message.text);
        const chunks = splitSpeechText(plain);
        if (!chunks.length) return;

        const runId = ++speechRunId;
        try {
            window.speechSynthesis.cancel();
            activeSpeechMessageId = message.id;
            speechActive = true;
            speechPaused = false;
            setVoiceStatus('Speaking response...');
            syncSpeechControls();
            chunks.forEach((chunk, index) => {
                const utterance = new SpeechSynthesisUtterance(chunk);
                utterance.rate = 1.0;
                if (index === chunks.length - 1) {
                    utterance.onend = () => {
                        if (runId !== speechRunId) return;
                        activeSpeechMessageId = null;
                        speechActive = false;
                        speechPaused = false;
                        setVoiceStatus('Response finished.');
                        syncSpeechControls();
                    };
                    utterance.onerror = () => {
                        if (runId !== speechRunId) return;
                        activeSpeechMessageId = null;
                        speechActive = false;
                        speechPaused = false;
                        setVoiceStatus('Could not play this response.', true);
                        syncSpeechControls();
                    };
                }
                window.speechSynthesis.speak(utterance);
            });
        } catch (err) {
            activeSpeechMessageId = null;
            speechActive = false;
            speechPaused = false;
            setVoiceStatus('Could not start speech playback.', true);
            syncSpeechControls();
        }
    }

    function toggleResponseSpeechPause() {
        if (!speechActive || typeof window === 'undefined' || !('speechSynthesis' in window)) return;
        try {
            if (speechPaused) {
                window.speechSynthesis.resume();
                speechPaused = false;
                setVoiceStatus('Speaking response...');
            } else {
                window.speechSynthesis.pause();
                speechPaused = true;
                setVoiceStatus('Speech paused.');
            }
            syncSpeechControls();
        } catch (err) {
            setVoiceStatus('Could not change speech playback.', true);
        }
    }

    function speakTextIfEnabled(rawText, res) {
        if (!speakToggleEl || !speakToggleEl.checked) return;
        if (res && (res.spoken_on_server || res.audio_played)) return;
        if (typeof window === 'undefined' || !('speechSynthesis' in window) || typeof SpeechSynthesisUtterance === 'undefined') {
            return;
        }
        const plain = stripTextForSpeech(rawText);
        if (!plain) return;
        try {
            window.speechSynthesis.cancel();
            const utter = new SpeechSynthesisUtterance(plain.slice(0, 1200));
            utter.rate = 1.0;
            window.speechSynthesis.speak(utter);
        } catch (e) {}
    }

    async function refreshContext() {
        if (isRefreshing) return;
        isRefreshing = true;
        if (refreshBtn) refreshBtn.disabled = true;
        syncContextBanner();

        try {
            if (typeof navigator !== 'undefined' && navigator.onLine === false) {
                setEngineBadge('Offline Ready', 'badge-soft');
                renderRecommendations();
                return;
            }
            const data = await apiRequest('/api/study/mentor/context');
            if (data && typeof data === 'object') {
                const ctx = data.active_context || data.context || {};
                serverContext = {
                    subject: ctx.subject || data.subject || serverContext.subject || 'Core Learning',
                    subject_id: ctx.subject_id ?? data.subject_id ?? serverContext.subject_id ?? null,
                    topic: ctx.topic || ctx.topic_text || data.topic || '',
                };
                const engineInfo = normalizeContextEngine(data.engine, data);
                setEngineBadge(engineInfo.label, engineInfo.badgeClass);

                const recs = data.recommendations || data.priority_recommendations || data.revision_recommendations || data.items;
                if (Array.isArray(recs)) {
                    recommendations = recs;
                }
            }
        } catch (err) {
            setEngineBadge('Offline Ready', 'badge-soft');
        } finally {
            syncContextBanner();
            renderRecommendations();
            isRefreshing = false;
            if (refreshBtn) refreshBtn.disabled = false;
        }
    }

    async function askMentor(rawMessage, { modeOverride = null } = {}) {
        const cleanMessage = String(rawMessage || '').trim();
        if (!cleanMessage || isAsking) return;

        const useMode = modeOverride || activeMode;
        if (modeOverride && MODE_LABELS[modeOverride]) {
            activeMode = modeOverride;
            syncModeButtons();
        }

        const ctx = readEffectiveContext();
        const speak = Boolean(speakToggleEl && speakToggleEl.checked);

        messages.push({
            id: `m-${++msgSeq}`,
            role: 'user',
            text: cleanMessage,
            mode: useMode,
        });

        isAsking = true;
        if (sendBtn) sendBtn.disabled = true;
        if (inputEl) inputEl.value = '';
        renderChatThread();

        try {
            if (typeof navigator !== 'undefined' && navigator.onLine === false) {
                throw new Error('Browser is offline. Reconnect or retry to reach the study mentor.');
            }
            const res = await apiRequest('/api/study/mentor/ask', {
                method: 'POST',
                json: {
                    message: cleanMessage,
                    mode: useMode,
                    subject: ctx.subject,
                    subject_id: ctx.subject_id,
                    topic: ctx.topic,
                    speak,
                },
            });

            if (res && res.timers && typeof applyTimers === 'function') {
                applyTimers(res.timers);
            }
            if (res && Array.isArray(res.recommendations)) {
                recommendations = res.recommendations;
                renderRecommendations();
            }
            if (res && (res.context || res.active_context)) {
                const nextCtx = res.context || res.active_context;
                serverContext = {
                    subject: nextCtx.subject || serverContext.subject,
                    subject_id: nextCtx.subject_id ?? serverContext.subject_id,
                    topic: nextCtx.topic || nextCtx.topic_text || serverContext.topic,
                };
                syncContextBanner();
            }

            const replyText = String(
                (res && (res.reply ?? res.answer ?? res.response ?? res.message ?? res.content)) ||
                'Action completed.',
            );
            const engineLabel = normalizeResponseEngine(res && res.engine, res || {});

            messages.push({
                id: `m-${++msgSeq}`,
                role: 'mentor',
                text: replyText,
                engine: engineLabel,
            });
            speakTextIfEnabled((res && res.spoken) || replyText, res);
        } catch (err) {
            const offlineMsg = (typeof navigator !== 'undefined' && navigator.onLine === false)
                ? 'You are currently offline. Check your connection and tap Retry.'
                : (err && err.message ? err.message : 'Unable to reach AI Study Mentor.');

            messages.push({
                id: `m-${++msgSeq}`,
                role: 'error',
                text: offlineMsg,
                failedMessage: cleanMessage,
                mode: useMode,
            });
            showToast(offlineMsg, 3800);
        } finally {
            isAsking = false;
            if (sendBtn) sendBtn.disabled = false;
            renderChatThread();
        }
    }

    function teardownRecognition({ abort = false } = {}) {
        const active = recognition;
        recognition = null;
        isListening = false;

        if (active) {
            active.onstart = null;
            active.onresult = null;
            active.onerror = null;
            active.onend = null;
            try {
                if (abort && typeof active.abort === 'function') {
                    active.abort();
                } else if (typeof active.stop === 'function') {
                    active.stop();
                }
            } catch (e) {}
        }

        if (micBtn) {
            micBtn.classList.remove('mentor-mic-active');
            micBtn.setAttribute('aria-pressed', 'false');
            if (getSpeechRecognitionCtor()) {
                micBtn.disabled = false;
            }
        }
    }

    function startVoiceRecognition() {
        if (isListening || recognition) {
            teardownRecognition({ abort: false });
            setVoiceStatus('Voice listening stopped.');
            return;
        }

        const SpeechCtor = getSpeechRecognitionCtor();
        if (!SpeechCtor) {
            setVoiceStatus('Voice recognition is not supported in this browser. Type your question below.', true);
            if (micBtn) micBtn.disabled = true;
            return;
        }

        let rec;
        try {
            rec = new SpeechCtor();
        } catch (err) {
            setVoiceStatus('Unable to initialize microphone recognition.', true);
            return;
        }

        recognition = rec;
        isListening = true;
        rec.lang = 'en-US';
        rec.interimResults = false;
        rec.maxAlternatives = 1;
        rec.continuous = false;

        if (micBtn) {
            micBtn.classList.add('mentor-mic-active');
            micBtn.setAttribute('aria-pressed', 'true');
        }
        setVoiceStatus('Listening... speak your study question or timer command.');

        rec.onresult = (event) => {
            let transcript = '';
            try {
                if (event && event.results && event.results[0] && event.results[0][0]) {
                    transcript = String(event.results[0][0].transcript || '').trim();
                }
            } catch (e) {}

            teardownRecognition({ abort: false });
            if (transcript) {
                if (inputEl) inputEl.value = transcript;
                setVoiceStatus(`Heard: "${transcript}"`);
                askMentor(transcript);
            } else {
                setVoiceStatus('No speech detected. Try again or type below.');
            }
        };

        rec.onerror = (event) => {
            const errCode = event && event.error ? String(event.error) : 'unknown';
            teardownRecognition({ abort: true });
            if (errCode === 'not-allowed' || errCode === 'service-not-allowed') {
                setVoiceStatus('Microphone permission denied. Allow mic access in browser settings or type below.', true);
            } else if (errCode === 'no-speech') {
                setVoiceStatus('No speech detected. Tap Voice to try again.');
            } else if (errCode === 'audio-capture') {
                setVoiceStatus('No microphone detected on this device.', true);
            } else if (errCode === 'network') {
                setVoiceStatus('Voice recognition requires speech service connectivity.', true);
            } else if (errCode === 'aborted') {
                setVoiceStatus('Voice listening stopped.');
            } else {
                setVoiceStatus(`Voice input failed (${errCode}). Please type your question.`, true);
            }
        };

        rec.onend = () => {
            if (recognition === rec) {
                teardownRecognition({ abort: false });
            }
        };

        try {
            rec.start();
        } catch (err) {
            teardownRecognition({ abort: true });
            setVoiceStatus('Could not start voice recognition. Please try again.', true);
        }
    }

    // Bind UI interactions
    modeBtns.forEach((btn) => {
        btn.addEventListener('click', () => {
            const nextMode = btn.dataset.mentorMode || 'explain';
            if (!MODE_LABELS[nextMode]) return;
            activeMode = nextMode;
            syncModeButtons();
        });
    });

    promptBtns.forEach((btn) => {
        btn.addEventListener('click', () => {
            const promptText = btn.dataset.mentorPrompt || btn.textContent || '';
            if (inputEl) inputEl.value = promptText;
            askMentor(promptText);
        });
    });

    if (refreshBtn) {
        refreshBtn.addEventListener('click', () => {
            refreshContext();
        });
    }

    if (formEl) {
        formEl.addEventListener('submit', (ev) => {
            ev.preventDefault();
            askMentor(inputEl ? inputEl.value : '');
        });
    }

    if (micBtn) {
        micBtn.addEventListener('click', () => {
            startVoiceRecognition();
        });
    }

    if (speakToggleEl) {
        speakToggleEl.checked = false;
        speakToggleEl.addEventListener('change', () => {
            if (!speakToggleEl.checked && typeof window !== 'undefined' && 'speechSynthesis' in window) {
                try { window.speechSynthesis.cancel(); } catch (e) {}
            }
        });
    }

    if (recListEl) {
        recListEl.addEventListener('click', (ev) => {
            const btn = ev.target && ev.target.closest ? ev.target.closest('[data-rec-action]') : null;
            if (!btn) return;
            const idx = Number(btn.dataset.recIdx);
            const rec = recommendations[idx];
            if (!rec) return;

            const action = btn.dataset.recAction;
            const subj = String(rec.subject || rec.subject_name || 'Core Learning').trim() || 'Core Learning';
            const subjId = rec.subject_id ?? null;
            const topic = String(rec.topic || rec.title || '').trim();
            const taskId = rec.task_id ?? null;

            if (action === 'navigate' || action === 'focus') {
                const actType = String(rec.action_type || 'focus').toLowerCase();
                if (['flashcards', 'planner', 'journal'].includes(actType) && typeof onNavigateTab === 'function') {
                    onNavigateTab(actType);
                } else if (typeof onFocusSelect === 'function') {
                    onFocusSelect({
                        subject: subj,
                        subject_id: subjId,
                        topic_text: topic,
                        task_id: taskId,
                    });
                }
                syncContextBanner();
            } else if (action === 'revise') {
                const promptText = String(
                    rec.action_prompt ||
                    `Help me revise ${topic || 'this topic'}${subj ? ` in ${subj}` : ''} with key takeaways and a quick check.`,
                );
                askMentor(promptText, { modeOverride: rec.mode || 'revision' });
            }
        });
    }

    if (chatThreadEl) {
        chatThreadEl.addEventListener('click', (ev) => {
            const speakBtn = ev.target && ev.target.closest ? ev.target.closest('[data-mentor-speak]') : null;
            if (speakBtn) {
                const message = messages.find((m) => m.id === speakBtn.dataset.mentorSpeak && m.role === 'mentor');
                if (message) speakResponse(message);
                return;
            }
            const pauseBtn = ev.target && ev.target.closest ? ev.target.closest('[data-mentor-pause]') : null;
            if (pauseBtn && !pauseBtn.disabled && pauseBtn.dataset.mentorPause === activeSpeechMessageId) {
                toggleResponseSpeechPause();
                return;
            }
            const retryBtn = ev.target && ev.target.closest ? ev.target.closest('[data-mentor-retry]') : null;
            if (!retryBtn || isAsking) return;
            const msgId = retryBtn.dataset.mentorRetry;
            const failedEntry = messages.find((m) => m.id === msgId && m.role === 'error');
            if (!failedEntry || !failedEntry.failedMessage) return;

            messages = messages.filter((m) => m.id !== msgId);
            askMentor(failedEntry.failedMessage, { modeOverride: failedEntry.mode || activeMode });
        });
    }

    const onPageExit = () => {
        teardownRecognition({ abort: true });
        if (typeof window !== 'undefined' && 'speechSynthesis' in window) {
            try { window.speechSynthesis.cancel(); } catch (e) {}
        }
        speechRunId += 1;
        activeSpeechMessageId = null;
        speechActive = false;
        speechPaused = false;
    };
    window.addEventListener('pagehide', onPageExit);
    window.addEventListener('beforeunload', onPageExit);

    syncModeButtons();
    syncContextBanner();
    renderRecommendations();
    renderChatThread();

    return {
        refreshContext,
        syncContextBanner,
        askMentor,
        stopVoice: () => teardownRecognition({ abort: true }),
    };
}
