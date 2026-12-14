/* Phase 7.5: Assessment & Examination Centre Controller */

import { apiRequest, showToast } from './api.js';
import { confirmDestructive, escapeHtml, renderEmptyState } from './ui_shared.js';

export function initAssessmentsController() {
    let assessments = [];
    let mistakes = [];
    let activeAttempt = null;
    let activeAssessment = null;
    let countdownTimerId = null;
    let remainingSec = 0;

    const genForm = document.getElementById('assessment-gen-form');
    const topicEl = document.getElementById('assess-topic-input');
    const titleEl = document.getElementById('assess-title-input');
    const typeEl = document.getElementById('assess-type-select');
    const diffEl = document.getElementById('assess-difficulty-select');
    const formatEl = document.getElementById('assess-format-select');
    const countEl = document.getElementById('assess-count-input');
    const timeEl = document.getElementById('assess-time-input');
    const nodeSelectEl = document.getElementById('assess-node-select');
    const genBtn = document.getElementById('assess-generate-btn');

    const listEl = document.getElementById('assessments-list');
    const mistakesListEl = document.getElementById('assessment-mistakes-list');
    const reattemptBtn = document.getElementById('assess-reattempt-btn');

    const runnerCard = document.getElementById('assessment-runner-card');
    const runnerTitle = document.getElementById('assessment-runner-title');
    const runnerMeta = document.getElementById('assessment-runner-meta');
    const runnerTimer = document.getElementById('assessment-runner-timer');
    const cancelRunBtn = document.getElementById('assessment-cancel-run-btn');
    const submitForm = document.getElementById('assessment-submit-form');
    const questionsWrap = document.getElementById('assessment-runner-questions');
    const submitBtn = document.getElementById('assessment-submit-btn');
    const resultBox = document.getElementById('assessment-result-box');

    function renderMath(el) {
        if (!el || typeof window.renderMathInElement !== 'function') return;
        try {
            window.renderMathInElement(el, {
                delimiters: [
                    { left: '$$', right: '$$', display: true },
                    { left: '$', right: '$', display: false },
                ],
                throwOnError: false,
            });
        } catch (e) {}
    }

    function stopTimer() {
        if (countdownTimerId) {
            clearInterval(countdownTimerId);
            countdownTimerId = null;
        }
    }

    function formatTime(sec) {
        const s = Math.max(0, Math.floor(sec));
        const m = Math.floor(s / 60);
        const r = s % 60;
        return `${String(m).padStart(2, '0')}:${String(r).padStart(2, '0')}`;
    }

    async function refreshNodeOptions() {
        if (!nodeSelectEl) return;
        try {
            const goals = await apiRequest('/api/study/academic/goals');
            const options = ['<option value="">Link Academic Node (optional)</option>'];
            for (const g of (Array.isArray(goals) ? goals : [])) {
                try {
                    const nodes = await apiRequest(`/api/study/academic/goals/${encodeURIComponent(g.id)}/nodes`);
                    for (const n of (Array.isArray(nodes) ? nodes : [])) {
                        options.push(`<option value="${escapeHtml(n.id)}">${escapeHtml(g.title)} › ${escapeHtml(n.title)} (${escapeHtml(n.node_type)})</option>`);
                    }
                } catch (e) {}
            }
            nodeSelectEl.innerHTML = options.join('');
        } catch (e) {}
    }

    function renderAssessments() {
        if (!listEl) return;
        if (!assessments.length) {
            listEl.innerHTML = renderEmptyState(
                'fa-solid fa-clipboard-check',
                'No assessments yet',
                'Generate a quiz, timed test, or mock exam above to practice and log mastery evidence.'
            );
            return;
        }
        listEl.innerHTML = assessments.map((a) => {
            const qCount = Array.isArray(a.questions) ? a.questions.length : 0;
            return `
                <div class="mgmt-item-card" data-assessment-id="${escapeHtml(a.id)}">
                    <div class="mgmt-item-main">
                        <div class="mgmt-item-title-row">
                            <strong>${escapeHtml(a.title)}</strong>
                            <span class="badge-soft badge-amber">${escapeHtml(a.assessment_type)}</span>
                            <span class="badge-soft">${qCount} Qs</span>
                            <span class="badge-soft">${escapeHtml(a.difficulty)}</span>
                            ${a.time_limit_min ? `<span class="badge-soft">${a.time_limit_min}m</span>` : ''}
                        </div>
                        <div class="mgmt-item-meta">${escapeHtml(a.topic || 'General')} • ${escapeHtml(a.source)}</div>
                    </div>
                    <div class="mgmt-item-actions">
                        <button type="button" class="pill-btn btn-mini" data-action="start-assess" data-id="${escapeHtml(a.id)}">
                            <i class="fa-solid fa-play" aria-hidden="true"></i> Start
                        </button>
                        <button type="button" class="pill-btn btn-mini btn-danger-soft" data-action="del-assess" data-id="${escapeHtml(a.id)}" title="Delete Assessment">
                            <i class="fa-solid fa-trash" aria-hidden="true"></i>
                        </button>
                    </div>
                </div>
            `;
        }).join('');
    }

    function renderMistakes() {
        if (reattemptBtn) {
            reattemptBtn.disabled = mistakes.length === 0;
            reattemptBtn.title = mistakes.length === 0
                ? 'Complete an assessment with missed or uncertain answers first'
                : 'Generate a practice quiz from your missed questions';
        }
        if (!mistakesListEl) return;
        if (!mistakes.length) {
            mistakesListEl.innerHTML = renderEmptyState(
                'fa-solid fa-check-double',
                'No mistakes queued',
                'Incorrect or uncertain answers from submitted attempts appear here for targeted reattempts.'
            );
            return;
        }
        mistakesListEl.innerHTML = mistakes.map((m) => {
            const qPrompt = m.question ? m.question.prompt : `Question ${m.question_id}`;
            return `
                <div class="mgmt-item-card">
                    <div class="mgmt-item-main">
                        <div class="mgmt-item-title-row">
                            <strong>${escapeHtml(m.assessment_title || 'Assessment')}</strong>
                            <span class="badge-soft ${m.evaluation_status === 'uncertain' ? 'badge-amber' : 'badge-crimson'}">${escapeHtml(m.evaluation_status)}</span>
                        </div>
                        <div class="mgmt-item-meta">${escapeHtml(qPrompt)}</div>
                        <div class="mgmt-item-meta">Your answer: ${escapeHtml(m.user_answer || '(blank)')}</div>
                    </div>
                </div>
            `;
        }).join('');
        renderMath(mistakesListEl);
    }

    function renderRunner(assessment, attempt) {
        if (!runnerCard || !questionsWrap) return;
        activeAssessment = assessment;
        activeAttempt = attempt;
        stopTimer();

        runnerTitle.textContent = assessment.title;
        runnerMeta.textContent = `${assessment.assessment_type} • ${assessment.difficulty} • ${(assessment.questions || []).length} questions`;
        if (resultBox) {
            resultBox.classList.add('hidden');
            resultBox.innerHTML = '';
        }
        if (submitForm) submitForm.classList.remove('hidden');

        if (assessment.time_limit_min && runnerTimer) {
            remainingSec = Number(assessment.time_limit_min) * 60;
            runnerTimer.textContent = formatTime(remainingSec);
            runnerTimer.classList.remove('hidden');
            countdownTimerId = setInterval(() => {
                remainingSec -= 1;
                runnerTimer.textContent = formatTime(remainingSec);
                if (remainingSec <= 0) {
                    stopTimer();
                    showToast('Time expired — submitting assessment.');
                    submitActiveAttempt();
                }
            }, 1000);
        } else if (runnerTimer) {
            runnerTimer.classList.add('hidden');
        }

        const qs = assessment.questions || [];
        questionsWrap.innerHTML = qs.map((q, idx) => {
            const qid = escapeHtml(q.id);
            let inputHtml = '';
            if (q.question_type === 'mcq' && Array.isArray(q.options) && q.options.length) {
                inputHtml = `<div style="display:flex; flex-direction:column; gap:0.35rem; margin-top:0.45rem;">` +
                    q.options.map((opt) => `
                        <label style="display:flex; align-items:center; gap:0.45rem; font-size:0.84rem; cursor:pointer;">
                            <input type="radio" name="ans_${qid}" value="${escapeHtml(opt)}">
                            <span>${escapeHtml(opt)}</span>
                        </label>
                    `).join('') +
                    `</div>`;
            } else {
                inputHtml = `<textarea class="academia-textarea" rows="2" name="ans_${qid}" placeholder="Write your answer..." style="margin-top:0.45rem;"></textarea>`;
            }
            return `
                <div class="mgmt-item-card" data-qid="${qid}">
                    <div class="mgmt-item-main" style="width:100%;">
                        <div class="mgmt-item-title-row">
                            <strong>Q${idx + 1}. ${escapeHtml(q.prompt)}</strong>
                            <span class="badge-soft">${escapeHtml(q.question_type)} • ${q.max_marks || 1}m</span>
                        </div>
                        ${inputHtml}
                    </div>
                </div>
            `;
        }).join('');

        runnerCard.classList.remove('hidden');
        renderMath(questionsWrap);
        runnerCard.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
    }

    async function submitActiveAttempt() {
        if (!activeAttempt || !activeAssessment || !submitForm) return;
        stopTimer();
        const answers = {};
        for (const q of (activeAssessment.questions || [])) {
            const qid = q.id;
            if (q.question_type === 'mcq') {
                const checked = submitForm.querySelector(`input[name="ans_${CSS.escape(qid)}"]:checked`);
                answers[qid] = checked ? checked.value : '';
            } else {
                const ta = submitForm.querySelector(`textarea[name="ans_${CSS.escape(qid)}"]`);
                answers[qid] = ta ? ta.value : '';
            }
        }

        if (submitBtn) {
            submitBtn.disabled = true;
            submitBtn.textContent = 'Grading...';
        }
        try {
            const res = await apiRequest(`/api/study/assessments/attempts/${encodeURIComponent(activeAttempt.id)}/submit`, {
                method: 'POST',
                json: { answers },
            });
            if (submitForm) submitForm.classList.add('hidden');
            if (resultBox) {
                const att = res.attempt || {};
                const resps = res.responses || [];
                const qMap = new Map((activeAssessment.questions || []).map((q) => [q.id, q]));
                resultBox.innerHTML = `
                    <div class="mgmt-item-card" style="margin-bottom:0.65rem;">
                        <div class="mgmt-item-main">
                            <div class="mgmt-item-title-row">
                                <strong>Score: ${att.total_score ?? 0} / ${att.max_score ?? 0} (${att.percentage ?? 0}%)</strong>
                                <span class="badge-soft badge-sage">${att.correct_count ?? 0} / ${att.total_questions ?? 0} correct</span>
                                ${res.evidence_emitted ? `<span class="badge-soft badge-amber">+${res.evidence_emitted} academic evidence logged</span>` : ''}
                            </div>
                        </div>
                    </div>
                    <div class="mgmt-list">
                        ${resps.map((r, i) => {
                            const q = qMap.get(r.question_id) || {};
                            const badgeCls = r.evaluation_status === 'uncertain'
                                ? 'badge-amber'
                                : (r.is_correct === 1 ? 'badge-sage' : 'badge-crimson');
                            const statusTxt = r.evaluation_status === 'uncertain'
                                ? 'Uncertain'
                                : (r.is_correct === 1 ? 'Correct' : 'Incorrect');
                            return `
                                <div class="mgmt-item-card">
                                    <div class="mgmt-item-main">
                                        <div class="mgmt-item-title-row">
                                            <strong>Q${i + 1}: ${escapeHtml(q.prompt || r.question_id)}</strong>
                                            <span class="badge-soft ${badgeCls}">${statusTxt} (${r.score}/${r.max_score})</span>
                                            <span class="badge-soft">${escapeHtml(r.evaluation_status)}</span>
                                        </div>
                                        <div class="mgmt-item-meta">Your answer: ${escapeHtml(r.user_answer || '(blank)')}</div>
                                        <div class="mgmt-item-meta">${escapeHtml(r.feedback || '')}</div>
                                    </div>
                                </div>
                            `;
                        }).join('')}
                    </div>
                `;
                resultBox.classList.remove('hidden');
                renderMath(resultBox);
            }
            await refresh();
        } catch (err) {
            showToast(err.message);
        } finally {
            if (submitBtn) {
                submitBtn.disabled = false;
                submitBtn.textContent = 'Submit & Grade';
            }
        }
    }

    async function refresh() {
        try {
            const [aRes, mRes] = await Promise.all([
                apiRequest('/api/study/assessments'),
                apiRequest('/api/study/assessments/mistakes'),
            ]);
            assessments = aRes.assessments || [];
            mistakes = mRes.mistakes || [];
            renderAssessments();
            renderMistakes();
        } catch (err) {
            showToast(err.message);
        }
    }

    genForm?.addEventListener('submit', async (ev) => {
        ev.preventDefault();
        if (genBtn) {
            genBtn.disabled = true;
            genBtn.innerHTML = '<i class="fa-solid fa-spinner fa-spin" aria-hidden="true"></i> Generating...';
        }
        try {
            const res = await apiRequest('/api/study/assessments/generate', {
                method: 'POST',
                json: {
                    topic: topicEl.value.trim(),
                    title: titleEl.value.trim() || null,
                    assessment_type: typeEl.value,
                    difficulty: diffEl.value,
                    question_format: formatEl.value,
                    question_count: parseInt(countEl.value || '5', 10),
                    time_limit_min: timeEl.value ? parseInt(timeEl.value, 10) : null,
                    node_id: nodeSelectEl.value || null,
                },
            });
            genForm.reset();
            if (countEl) countEl.value = '5';
            showToast('Assessment ready.');
            await refresh();
            if (res.assessment) {
                const startRes = await apiRequest(`/api/study/assessments/${encodeURIComponent(res.assessment.id)}/attempts`, { method: 'POST' });
                renderRunner(startRes.assessment, startRes.attempt);
            }
        } catch (err) {
            showToast(err.message);
        } finally {
            if (genBtn) {
                genBtn.disabled = false;
                genBtn.textContent = 'Generate Assessment';
            }
        }
    });

    listEl?.addEventListener('click', async (ev) => {
        const btn = ev.target.closest('button[data-action]');
        if (!btn) return;
        const id = btn.dataset.id;
        if (btn.dataset.action === 'start-assess') {
            try {
                const res = await apiRequest(`/api/study/assessments/${encodeURIComponent(id)}/attempts`, { method: 'POST' });
                renderRunner(res.assessment, res.attempt);
            } catch (err) {
                showToast(err.message);
            }
        } else if (btn.dataset.action === 'del-assess') {
            const item = assessments.find((a) => String(a.id) === String(id));
            const ok = await confirmDestructive({
                title: 'Delete Assessment',
                message: `Delete "${item ? item.title : 'this assessment'}" and its attempt history?`,
            });
            if (!ok) return;
            try {
                await apiRequest(`/api/study/assessments/${encodeURIComponent(id)}`, { method: 'DELETE' });
                if (activeAssessment && String(activeAssessment.id) === String(id)) {
                    stopTimer();
                    runnerCard?.classList.add('hidden');
                }
                await refresh();
            } catch (err) {
                showToast(err.message);
            }
        }
    });

    reattemptBtn?.addEventListener('click', async () => {
        try {
            const res = await apiRequest('/api/study/assessments/reattempt-mistakes', { method: 'POST', json: { limit: 10 } });
            await refresh();
            if (res.assessment) {
                const startRes = await apiRequest(`/api/study/assessments/${encodeURIComponent(res.assessment.id)}/attempts`, { method: 'POST' });
                renderRunner(startRes.assessment, startRes.attempt);
            }
        } catch (err) {
            showToast(err.message);
        }
    });

    submitForm?.addEventListener('submit', (ev) => {
        ev.preventDefault();
        submitActiveAttempt();
    });

    cancelRunBtn?.addEventListener('click', () => {
        stopTimer();
        activeAttempt = null;
        activeAssessment = null;
        runnerCard?.classList.add('hidden');
    });

    refresh();
    refreshNodeOptions();
    return { refresh, refreshNodeOptions };
}
