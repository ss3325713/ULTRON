// Academic Hierarchy & Adaptive Learning - Client-side Module
// Phase 7.4: Customizable goal/exam/node tree with evidence-based mastery

'use strict';

export function initAcademicController(opts = {}) {

    // ===== State =====
    let state = {
        goals: [],
        nodes: [],
        evidence: [],
        subjects: [],
        currentGoalId: null,
        currentNodeId: null,
        treeData: null
    };

    // ===== DOM References =====
    const dom = {
        goalFilter: document.getElementById('academic-goal-filter'),
        goalForm: document.getElementById('academic-goal-form'),
        goalTitle: document.getElementById('goal-title-input'),
        goalExamName: document.getElementById('goal-exam-name-input'),
        goalSubject: document.getElementById('goal-subject-select'),
        goalExamDate: document.getElementById('goal-exam-date-input'),
        goalTargetDate: document.getElementById('goal-target-date-input'),
        goalPriority: document.getElementById('goal-priority-select'),
        goalSubmitBtn: document.getElementById('goal-submit-btn'),
        goalCancelBtn: document.getElementById('goal-cancel-btn'),
        goalsList: document.getElementById('academic-goals-list'),

        treeView: document.getElementById('academic-tree-view'),

        evidenceNodeFilter: document.getElementById('evidence-node-filter'),
        evidenceForm: document.getElementById('academic-evidence-form'),
        evidenceNodeId: document.getElementById('evidence-node-id-input'),
        evidenceType: document.getElementById('evidence-type-select'),
        evidenceConfDelta: document.getElementById('evidence-confidence-delta-input'),
        evidenceDate: document.getElementById('evidence-date-input'),
        evidenceNotes: document.getElementById('evidence-notes-input'),
        evidenceSubmitBtn: document.getElementById('evidence-submit-btn'),
        evidenceCancelBtn: document.getElementById('evidence-cancel-btn'),
        evidenceList: document.getElementById('evidence-list'),
        nodeMasterySummary: document.getElementById('node-mastery-summary'),
        masteryValue: document.getElementById('mastery-value'),
        masteryBarFill: document.getElementById('mastery-bar-fill'),
        masteryBreakdown: document.getElementById('mastery-breakdown')
    };

    // ===== API =====
    async function api(path, options = {}) {
        const res = await fetch(path, {
            headers: { 'Content-Type': 'application/json', ...(options.headers || {}) },
            ...options
        });
        if (!res.ok) {
            const err = await res.json().catch(() => ({ detail: 'Request failed' }));
            throw new Error(err.detail || `HTTP ${res.status}`);
        }
        return res.json();
    }

    // ===== Subject Loading =====
    async function loadSubjects() {
        try {
            const res = await api('/api/study/subjects');
            state.subjects = Array.isArray(res.subjects) ? res.subjects : Array.isArray(res) ? res : [];
            populateSubjectSelects();
        } catch (e) { console.error('Failed to load subjects:', e); }
    }

    function populateSubjectSelects() {
        const options = state.subjects.map(s => `<option value="${s.id}">${escapeHtml(s.name)}</option>`).join('');
        if (dom.goalSubject) dom.goalSubject.innerHTML = '<option value="">Subject (optional)</option>' + options;
    }

    // ===== Goals =====
    async function loadGoals() {
        try {
            state.goals = await api('/api/study/academic/goals');
            renderGoalsList();
        } catch (e) { console.error('Failed to load goals:', e); }
    }

    function renderGoalsList() {
        if (!dom.goalsList) return;
        const filter = dom.goalFilter?.value || '';
        let goals = state.goals;
        if (filter) {
            goals = goals.filter(g => g.status === filter);
        }

        if (goals.length === 0) {
            dom.goalsList.innerHTML = '<div class="mgmt-empty">No goals yet.</div>';
            return;
        }

        dom.goalsList.innerHTML = goals.map(g => `
            <div class="mgmt-item" data-goal-id="${g.id}">
                <div class="mgmt-item-main">
                    <div class="mgmt-item-title-row">
                        <strong>${escapeHtml(g.title)}</strong>
                        <span class="badge-soft badge-amber">${g.status}</span>
                    </div>
                    <div class="mgmt-item-meta">
                        ${g.subject_name ? `<span><i class="fa-solid fa-book"></i> ${escapeHtml(g.subject_name)}</span>` : ''}
                        ${g.exam_date ? `<span><i class="fa-solid fa-calendar"></i> Exam: ${g.exam_date}</span>` : ''}
                        ${g.target_date ? `<span><i class="fa-solid fa-bullseye"></i> Target: ${g.target_date}</span>` : ''}
                    </div>
                </div>
                <div class="mgmt-item-actions">
                    <button type="button" class="pill-btn btn-mini goal-tree-btn" data-goal-id="${g.id}"><i class="fa-solid fa-sitemap"></i> Tree</button>
                    <button type="button" class="pill-btn btn-mini goal-delete-btn" data-goal-id="${g.id}"><i class="fa-solid fa-trash"></i></button>
                </div>
            </div>
        `).join('');

        dom.goalsList.querySelectorAll('.goal-tree-btn').forEach(btn => btn.addEventListener('click', () => selectGoal(btn.dataset.goalId)));
        dom.goalsList.querySelectorAll('.goal-delete-btn').forEach(btn => btn.addEventListener('click', () => deleteGoal(btn.dataset.goalId)));
    }

    async function createGoal(data) {
        const goal = await api('/api/study/academic/goals', { method: 'POST', body: JSON.stringify(data) });
        state.goals.unshift(goal);
        renderGoalsList();
    }

    async function deleteGoal(id) {
        if (!confirm('Delete goal?')) return;
        await api(`/api/study/academic/goals/${id}`, { method: 'DELETE' });
        state.goals = state.goals.filter(g => g.id !== id);
        renderGoalsList();
    }

    function selectGoal(goalId) {
        state.currentGoalId = goalId;
        loadTree(goalId);
    }

    // ===== Tree =====
    async function loadTree(goalId) {
        try {
            state.treeData = await api(`/api/study/academic/goals/${goalId}/tree`);
            renderTreeView();
            populateEvidenceNodeFilter();
        } catch (e) { console.error('Failed to load tree:', e); }
    }

    function renderTreeView() {
        if (!dom.treeView) return;
        if (!state.treeData || state.treeData.nodes.length === 0) {
            dom.treeView.innerHTML = '<div class="tree-empty-state">No nodes.</div>';
            return;
        }

        // Simplistic flat render for now, or build nested structure
        dom.treeView.innerHTML = state.treeData.nodes.map(node => `
            <div class="tree-node" data-node-id="${node.id}" style="padding:0.4rem; border-bottom:1px solid var(--border-soft);">
                ${escapeHtml(node.title)} (${node.node_type})
                <button class="pill-btn btn-mini select-node-btn" data-node-id="${node.id}">Select</button>
            </div>
        `).join('');

        dom.treeView.querySelectorAll('.select-node-btn').forEach(btn => btn.addEventListener('click', () => selectNode(btn.dataset.nodeId)));
    }

    function selectNode(nodeId) {
        state.currentNodeId = nodeId;
        if (dom.evidenceNodeFilter) {
            dom.evidenceNodeFilter.disabled = false;
            dom.evidenceNodeFilter.value = nodeId;
        }
        loadEvidence(nodeId);
        loadNodeMastery(nodeId);
    }

    // ===== Evidence =====
    async function loadEvidence(nodeId) {
        try {
            state.evidence = await api(`/api/study/academic/nodes/${nodeId}/evidence`);
            renderEvidenceList();
        } catch (e) { console.error('Failed to load evidence:', e); }
    }

    function populateEvidenceNodeFilter() {
        if (!dom.evidenceNodeFilter || !state.treeData) return;
        dom.evidenceNodeFilter.innerHTML = state.treeData.nodes.map(n => `<option value="${n.id}">${escapeHtml(n.title)}</option>`).join('');
    }

    function renderEvidenceList() {
        if (!dom.evidenceList) return;
        dom.evidenceList.innerHTML = state.evidence.map(e => `
            <div class="mgmt-item">
                ${e.evidence_type} (ΔConf: ${e.confidence_delta})
            </div>
        `).join('');
    }

    async function createEvidence(data) {
        await api('/api/study/academic/evidence', { method: 'POST', body: JSON.stringify(data) });
        loadEvidence(data.node_id);
        loadNodeMastery(data.node_id);
    }

    // ===== Mastery =====
    async function loadNodeMastery(nodeId) {
        if (!nodeId) return;
        try {
            const mastery = await api(`/api/study/academic/nodes/${nodeId}/mastery`);
            if (dom.nodeMasterySummary) {
                dom.nodeMasterySummary.classList.remove('hidden');
                dom.masteryValue.textContent = `${Math.round(mastery.mastery)}%`;
                dom.masteryBarFill.style.width = `${mastery.mastery}%`;
            }
        } catch (e) { console.error('Failed to load mastery:', e); }
    }

    // ===== Init =====
    function setupForms() {
        dom.goalForm?.addEventListener('submit', async (e) => {
            e.preventDefault();
            await createGoal({
                title: dom.goalTitle.value,
                exam_name: dom.goalExamName.value || "",
                subject_id: dom.goalSubject.value ? parseInt(dom.goalSubject.value) : null,
                exam_date: dom.goalExamDate.value || null,
                target_date: dom.goalTargetDate.value || null,
                priority: parseInt(dom.goalPriority.value)
            });
            dom.goalForm.reset();
        });

        dom.evidenceForm?.addEventListener('submit', async (e) => {
            e.preventDefault();
            await createEvidence({
                node_id: dom.evidenceNodeId.value || dom.evidenceNodeFilter.value,
                evidence_type: dom.evidenceType.value,
                confidence_delta: parseFloat(dom.evidenceConfDelta.value),
                demonstrated_at: new Date(dom.evidenceDate.value).getTime() / 1000,
                notes: dom.evidenceNotes.value || null
            });
            dom.evidenceForm.reset();
        });
    }

    function init() {
        if (dom.evidenceDate) dom.evidenceDate.valueAsDate = new Date();
        setupForms();
        loadSubjects();
        loadGoals();
    }

    function escapeHtml(str) {
        if (!str) return '';
        return String(str).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
    }

    init();
    return { refresh: () => { loadGoals(); } };
}
