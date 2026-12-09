/* Phase 4F: Flashcards Creation, Editing, Due Queue & FSRS v6 / SM-2 Review Controller */

import { apiRequest, showToast } from './api.js';
import { confirmDestructive, escapeHtml, formatDateTimeCompact, renderEmptyState } from './ui_shared.js';

export function initFlashcardsController() {
    let cards = [];
    let dueCount = 0;
    let reviewedInSession = 0;
    let topicFilter = '';
    let showDueOnly = false;
    let answerRevealed = false;
    let editingCardId = null;

    const dueBadgeEl = document.getElementById('fc-due-badge');
    const progressEl = document.getElementById('fc-progress-text');
    const topicFilterEl = document.getElementById('fc-topic-filter');
    const dueToggleEl = document.getElementById('fc-due-only-btn');

    const reviewStageEl = document.getElementById('fc-review-stage');
    const deckListEl = document.getElementById('fc-deck-list');

    const fcForm = document.getElementById('flashcard-form');
    const fcTopicEl = document.getElementById('fc-topic-input');
    const fcQuestionEl = document.getElementById('fc-question-input');
    const fcAnswerEl = document.getElementById('fc-answer-input');
    const fcSubmitBtn = document.getElementById('fc-submit-btn');
    const fcCancelBtn = document.getElementById('fc-cancel-btn');

    function isDueCard(card) {
        return Number(card.next_review_at || 0) <= (Date.now() / 1000.0);
    }

    function filteredCards() {
        return cards.filter((c) => {
            if (showDueOnly && !isDueCard(c)) return false;
            if (topicFilter && !(c.topic || '').toLowerCase().includes(topicFilter.toLowerCase())) return false;
            return true;
        });
    }

    function nextReviewCard() {
        const list = filteredCards();
        const dueFirst = list.filter((c) => isDueCard(c));
        return dueFirst[0] || null;
    }

    function resetCardForm() {
        editingCardId = null;
        if (fcTopicEl) fcTopicEl.value = '';
        if (fcQuestionEl) fcQuestionEl.value = '';
        if (fcAnswerEl) fcAnswerEl.value = '';
        if (fcSubmitBtn) fcSubmitBtn.textContent = 'Create Flashcard';
        if (fcCancelBtn) fcCancelBtn.classList.add('hidden');
    }

    function renderHeaderMetrics() {
        if (dueBadgeEl) {
            dueBadgeEl.textContent = `${dueCount} due`;
            dueBadgeEl.className = `badge-soft ${dueCount > 0 ? 'badge-amber' : 'status-completed'}`;
        }
        if (progressEl) {
            progressEl.textContent = `Reviewed this sitting: ${reviewedInSession} • Total deck: ${cards.length}`;
        }
        if (dueToggleEl) {
            dueToggleEl.classList.toggle('active', showDueOnly);
        }
    }

    function renderReviewStage() {
        if (!reviewStageEl) return;
        const card = nextReviewCard();
        if (!card) {
            reviewStageEl.innerHTML = renderEmptyState(
                'fa-solid fa-layer-group',
                cards.length ? 'All due flashcards caught up!' : 'No flashcards in this deck yet',
                cards.length
                    ? 'Switch off "Due Only" below to browse or edit cards, or create new active-recall cards.'
                    : 'Create your first active-recall card below to begin FSRS v6 / SM-2 spaced repetition.'
            );
            return;
        }

        const engineMode = card.fsrs_json ? 'FSRS v6' : 'SM-2 / Ready';
        reviewStageEl.innerHTML = `
            <div class="flashcard-active-box">
                <div class="flashcard-meta-bar">
                    <span class="badge-soft badge-amber">${escapeHtml(card.topic)}</span>
                    <span class="badge-soft">${escapeHtml(engineMode)} &bull; Reviews: ${Number(card.repetitions || 0)}</span>
                </div>
                <div class="flashcard-prompt">${escapeHtml(card.question)}</div>
                ${answerRevealed ? `
                    <div class="flashcard-answer-box">
                        <div class="cornell-label">Answer</div>
                        <div>${escapeHtml(card.answer)}</div>
                    </div>
                    <div class="flashcard-ratings-row">
                        <button type="button" class="pill-btn btn-danger-soft" data-rate="1">1 Again</button>
                        <button type="button" class="pill-btn" data-rate="2">2 Hard</button>
                        <button type="button" class="btn-primary-amber" style="padding:0.45rem 1rem;" data-rate="3">3 Good</button>
                        <button type="button" class="pill-btn active" data-rate="4">4 Easy</button>
                    </div>
                ` : `
                    <div style="display:flex; justify-content:center; margin-top:0.75rem;">
                        <button id="fc-reveal-btn" type="button" class="btn-primary-amber">
                            <i class="fa-solid fa-eye" aria-hidden="true"></i> Reveal Answer
                        </button>
                    </div>
                `}
            </div>
        `;
    }

    function renderDeck() {
        if (!deckListEl) return;
        const visible = filteredCards();
        if (!visible.length) {
            deckListEl.innerHTML = renderEmptyState(
                'fa-solid fa-clone',
                'No matching flashcards',
                'Adjust the topic/due filter or create a new flashcard.'
            );
            return;
        }

        deckListEl.innerHTML = visible.map((c) => {
            const due = isDueCard(c);
            return `
                <div class="mgmt-item-card" data-card-id="${c.id}">
                    <div class="mgmt-item-main">
                        <div class="mgmt-item-title-row">
                            <span class="badge-soft">${escapeHtml(c.topic)}</span>
                            <span class="badge-soft ${due ? 'badge-amber' : 'status-completed'}">${due ? 'Due Now' : 'Scheduled'}</span>
                            <span class="badge-soft">Reviews: ${Number(c.repetitions || 0)}</span>
                        </div>
                        <div class="mgmt-item-meta"><strong>Q:</strong> ${escapeHtml(c.question)}</div>
                        <div class="mgmt-item-meta"><strong>A:</strong> ${escapeHtml(c.answer)}</div>
                        <div class="mgmt-item-meta">Next review: ${escapeHtml(formatDateTimeCompact(c.next_review_at))}</div>
                    </div>
                    <div class="mgmt-item-actions">
                        <button type="button" class="pill-btn btn-mini" data-action="edit-fc" data-id="${c.id}">
                            <i class="fa-solid fa-pen" aria-hidden="true"></i>
                        </button>
                        <button type="button" class="pill-btn btn-mini btn-danger-soft" data-action="del-fc" data-id="${c.id}">
                            <i class="fa-solid fa-trash" aria-hidden="true"></i>
                        </button>
                    </div>
                </div>
            `;
        }).join('');
    }

    function renderAll() {
        renderHeaderMetrics();
        renderReviewStage();
        renderDeck();
    }

    async function refreshFlashcards() {
        try {
            const res = await apiRequest('/api/study/flashcards');
            cards = res.cards || [];
            dueCount = Number(res.due_count ?? cards.filter(isDueCard).length);
            renderAll();
        } catch (err) {
            showToast(err.message);
        }
    }

    if (topicFilterEl) {
        topicFilterEl.addEventListener('input', () => {
            topicFilter = topicFilterEl.value.trim();
            answerRevealed = false;
            renderAll();
        });
    }

    if (dueToggleEl) {
        dueToggleEl.addEventListener('click', () => {
            showDueOnly = !showDueOnly;
            renderAll();
        });
    }

    if (reviewStageEl) {
        reviewStageEl.addEventListener('click', async (ev) => {
            const revealBtn = ev.target.closest('#fc-reveal-btn');
            if (revealBtn) {
                answerRevealed = true;
                renderReviewStage();
                return;
            }
            const rateBtn = ev.target.closest('button[data-rate]');
            if (!rateBtn) return;
            const active = nextReviewCard();
            if (!active) return;
            const quality = parseInt(rateBtn.dataset.rate || '3', 10);
            try {
                const res = await apiRequest(`/api/study/flashcards/${active.id}/review`, {
                    method: 'POST',
                    json: { quality },
                });
                reviewedInSession += 1;
                answerRevealed = false;
                if (res.card) {
                    cards = cards.map((c) => (c.id === active.id ? res.card : c));
                }
                dueCount = Number(res.due_count ?? cards.filter(isDueCard).length);
                showToast(`Scheduled via ${String(res.scheduler || 'fsrs').toUpperCase()} — next: ${formatDateTimeCompact(res.next_review_at)}`);
                renderAll();
            } catch (err) {
                showToast(err.message);
            }
        });
    }

    if (fcForm) {
        fcForm.addEventListener('submit', async (ev) => {
            ev.preventDefault();
            const topic = (fcTopicEl && fcTopicEl.value.trim()) || '';
            const question = (fcQuestionEl && fcQuestionEl.value.trim()) || '';
            const answer = (fcAnswerEl && fcAnswerEl.value.trim()) || '';
            if (!topic || !question || !answer) {
                showToast('Topic, question, and answer are all required.');
                return;
            }
            try {
                if (editingCardId) {
                    const res = await apiRequest(`/api/study/flashcards/${editingCardId}`, {
                        method: 'PATCH',
                        json: { topic, question, answer },
                    });
                    if (res.card) cards = cards.map((c) => (c.id === editingCardId ? res.card : c));
                    dueCount = Number(res.due_count ?? dueCount);
                    showToast('Flashcard updated (review history preserved).');
                } else {
                    const res = await apiRequest('/api/study/flashcards', {
                        method: 'POST',
                        json: { topic, question, answer },
                    });
                    if (res.card) cards.unshift(res.card);
                    dueCount = Number(res.due_count ?? (dueCount + 1));
                    showToast('Flashcard created.');
                }
                resetCardForm();
                answerRevealed = false;
                renderAll();
            } catch (err) {
                showToast(err.message);
            }
        });
    }

    if (fcCancelBtn) fcCancelBtn.addEventListener('click', resetCardForm);

    if (deckListEl) {
        deckListEl.addEventListener('click', async (ev) => {
            const btn = ev.target.closest('button[data-action]');
            if (!btn) return;
            const act = btn.dataset.action;
            const id = parseInt(btn.dataset.id || '0', 10);
            const card = cards.find((c) => c.id === id);
            if (!card) return;

            if (act === 'edit-fc') {
                editingCardId = id;
                if (fcTopicEl) fcTopicEl.value = card.topic || '';
                if (fcQuestionEl) fcQuestionEl.value = card.question || '';
                if (fcAnswerEl) fcAnswerEl.value = card.answer || '';
                if (fcSubmitBtn) fcSubmitBtn.textContent = 'Save Card';
                if (fcCancelBtn) fcCancelBtn.classList.remove('hidden');
                if (fcQuestionEl) fcQuestionEl.focus();
            } else if (act === 'del-fc') {
                const ok = await confirmDestructive({
                    title: 'Delete Flashcard',
                    message: `Remove flashcard "${card.question.slice(0, 60)}"?`,
                    confirmLabel: 'Delete Card',
                });
                if (!ok) return;
                try {
                    const res = await apiRequest(`/api/study/flashcards/${id}`, { method: 'DELETE' });
                    cards = cards.filter((c) => c.id !== id);
                    dueCount = Number(res.due_count ?? cards.filter(isDueCard).length);
                    if (editingCardId === id) resetCardForm();
                    showToast('Flashcard deleted.');
                    renderAll();
                } catch (err) {
                    showToast(err.message);
                }
            }
        });
    }

    return {
        refreshFlashcards,
        updateDueBadge(cnt) {
            if (typeof cnt === 'number') {
                dueCount = cnt;
                renderHeaderMetrics();
            }
        },
    };
}
