// Academic Hierarchy & Adaptive Learning - Client-side Module
// Phase 7.4: Customizable goal/exam/node tree with evidence-based mastery

'use strict';

import { showToast } from './api.js';
import { confirmDestructive } from './ui_shared.js';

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

        nodeForm: document.getElementById('academic-node-form'),
        nodeTitle: document.getElementById('node-title-input'),
        nodeType: document.getElementById('node-type-select'),
        nodeParent: document.getElementById('node-parent-select'),
        nodeSubmitBtn: document.getElementById('node-submit-btn'),
        activeGoalBadge: document.getElementById('academic-active-goal-badge'),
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
        masteryBreakdown: document.getElementById('mastery-breakdown'),
        goalMasteryList: document.getElementById('goal-mastery-list')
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

    function flattenTree(roots, depth = 0, acc = []) {
        if (!Array.isArray(roots)) return acc;
        for (const node of roots) {
            acc.push({ ...node, _depth: depth });
            if (Array.isArray(node.children) && node.children.length > 0) {
                flattenTree(node.children, depth + 1, acc);
            }
        }
        return acc;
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
            if ((!state.currentGoalId || !state.goals.some(g => String(g.id) === String(state.currentGoalId))) && state.goals.length > 0) {
                selectGoal(state.goals[0].id);
            } else if (state.goals.length === 0) {
                state.currentGoalId = null;
                if (dom.activeGoalBadge) dom.activeGoalBadge.classList.add('hidden');
            }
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
            <div class="mgmt-item${String(state.currentGoalId) === String(g.id) ? ' is-selected' : ''}" data-goal-id="${g.id}" style="cursor:pointer;">
                <div class="mgmt-item-main">
                    <div class="mgmt-item-title-row">
                        <strong>${escapeHtml(g.title)}</strong>
                        <span class="badge-soft badge-amber">${escapeHtml(g.status)}</span>
                    </div>
                    <div class="mgmt-item-meta">
                        ${g.subject_name ? `<span><i class="fa-solid fa-book"></i> ${escapeHtml(g.subject_name)}</span>` : ''}
                        ${g.exam_date ? `<span><i class="fa-solid fa-calendar"></i> Exam: ${escapeHtml(g.exam_date)}</span>` : ''}
                        ${g.target_date ? `<span><i class="fa-solid fa-bullseye"></i> Target: ${escapeHtml(g.target_date)}</span>` : ''}
                    </div>
                </div>
                <div class="mgmt-item-actions">
                    <button type="button" class="pill-btn btn-mini goal-tree-btn" data-goal-id="${g.id}"><i class="fa-solid fa-sitemap"></i> Tree</button>
                    <button type="button" class="pill-btn btn-mini btn-danger-soft goal-delete-btn" data-goal-id="${g.id}" title="Delete Goal"><i class="fa-solid fa-trash"></i></button>
                </div>
            </div>
        `).join('');

        dom.goalsList.querySelectorAll('.mgmt-item-main').forEach(el => {
            el.addEventListener('click', () => {
                const card = el.closest('[data-goal-id]');
                if (card) selectGoal(card.dataset.goalId);
            });
        });
        dom.goalsList.querySelectorAll('.goal-tree-btn').forEach(btn => btn.addEventListener('click', (ev) => { ev.stopPropagation(); selectGoal(btn.dataset.goalId); }));
        dom.goalsList.querySelectorAll('.goal-delete-btn').forEach(btn => btn.addEventListener('click', (ev) => { ev.stopPropagation(); deleteGoal(btn.dataset.goalId); }));
    }

    async function createGoal(data) {
        const goal = await api('/api/study/academic/goals', { method: 'POST', body: JSON.stringify(data) });
        state.goals.unshift(goal);
        renderGoalsList();
        selectGoal(goal.id);
    }

    async function deleteGoal(id) {
        const g = state.goals.find(item => String(item.id) === String(id));
        const ok = await confirmDestructive({
            title: 'Delete Academic Goal',
            message: `Delete "${g ? g.title : 'this goal'}" and its knowledge tree?`,
        });
        if (!ok) return;
        await api(`/api/study/academic/goals/${id}`, { method: 'DELETE' });
        state.goals = state.goals.filter(item => String(item.id) !== String(id));
        if (String(state.currentGoalId) === String(id)) {
            state.currentGoalId = null;
            state.currentNodeId = null;
            state.treeData = null;
            state.nodes = [];
            if (dom.activeGoalBadge) dom.activeGoalBadge.classList.add('hidden');
            if (dom.treeView) dom.treeView.innerHTML = '<div class="tree-empty-state"><i class="fa-solid fa-seedling" style="font-size:2rem; color:var(--amber); margin-bottom:0.5rem;"></i><p style="color:var(--text-muted);">Select a goal to view its knowledge tree</p></div>';
            if (dom.goalMasteryList) dom.goalMasteryList.innerHTML = '';
            populateNodeSelects();
        }
        renderGoalsList();
    }

    function selectGoal(goalId) {
        state.currentGoalId = goalId;
        state.currentNodeId = null;
        const g = state.goals.find(item => String(item.id) === String(goalId));
        if (dom.activeGoalBadge) {
            if (g) {
                dom.activeGoalBadge.textContent = g.title;
                dom.activeGoalBadge.classList.remove('hidden');
            } else {
                dom.activeGoalBadge.classList.add('hidden');
            }
        }
        renderGoalsList();
        loadTree(goalId);
        loadGoalMastery(goalId);
    }

    // ===== Tree & Nodes =====
    async function loadTree(goalId) {
        try {
            state.treeData = await api(`/api/study/academic/goals/${goalId}/tree`);
            const roots = Array.isArray(state.treeData?.tree) ? state.treeData.tree : [];
            state.nodes = roots.length > 0
                ? flattenTree(roots)
                : (Array.isArray(state.treeData?.nodes) ? state.treeData.nodes.map(n => ({ ...n, _depth: 0 })) : []);
            renderTreeView();
            populateNodeSelects();
            if (state.nodes.length > 0 && !state.nodes.some(n => String(n.id) === String(state.currentNodeId))) {
                selectNode(state.nodes[0].id);
            } else if (state.nodes.length === 0) {
                state.currentNodeId = null;
                state.evidence = [];
                renderEvidenceList();
                if (dom.nodeMasterySummary) dom.nodeMasterySummary.classList.add('hidden');
            }
        } catch (e) { console.error('Failed to load tree:', e); }
    }

    function renderTreeView() {
        if (!dom.treeView) return;
        if (!state.nodes || state.nodes.length === 0) {
            dom.treeView.innerHTML = '<div class="tree-empty-state">No nodes yet. Add your first subject, unit, or topic above.</div>';
            return;
        }

        dom.treeView.innerHTML = state.nodes.map(node => {
            const indent = Math.min(4, node._depth || 0) * 18;
            const isSelected = String(state.currentNodeId) === String(node.id);
            return `
                <div class="tree-node${isSelected ? ' is-selected' : ''}" data-node-id="${node.id}" style="padding:0.45rem 0.5rem 0.45rem ${0.5 + indent / 16}rem; border-bottom:1px solid var(--border-soft); display:flex; align-items:center; justify-content:space-between; gap:0.5rem;">
                    <span>
                        <strong>${escapeHtml(node.title)}</strong>
                        <span class="badge-soft">${escapeHtml(node.node_type)}</span>
                    </span>
                    <span class="mgmt-item-actions">
                        <button type="button" class="pill-btn btn-mini select-node-btn" data-node-id="${node.id}">Select</button>
                        <button type="button" class="pill-btn btn-mini btn-danger-soft delete-node-btn" data-node-id="${node.id}" title="Delete Node"><i class="fa-solid fa-trash"></i></button>
                    </span>
                </div>
            `;
        }).join('');

        dom.treeView.querySelectorAll('.select-node-btn').forEach(btn => btn.addEventListener('click', () => selectNode(btn.dataset.nodeId)));
        dom.treeView.querySelectorAll('.delete-node-btn').forEach(btn => btn.addEventListener('click', () => deleteNode(btn.dataset.nodeId)));
    }

    async function createNode(data) {
        await api('/api/study/academic/nodes', { method: 'POST', body: JSON.stringify(data) });
        if (state.currentGoalId) {
            await loadTree(state.currentGoalId);
            await loadGoalMastery(state.currentGoalId);
        }
    }

    async function deleteNode(nodeId) {
        const node = state.nodes.find(n => String(n.id) === String(nodeId));
        const ok = await confirmDestructive({
            title: 'Delete Tree Node',
            message: `Delete "${node ? node.title : 'this node'}" from the knowledge tree?`,
        });
        if (!ok) return;
        await api(`/api/study/academic/nodes/${nodeId}`, { method: 'DELETE' });
        if (String(state.currentNodeId) === String(nodeId)) {
            state.currentNodeId = null;
        }
        if (state.currentGoalId) {
            await loadTree(state.currentGoalId);
            await loadGoalMastery(state.currentGoalId);
        }
    }

    function selectNode(nodeId) {
        state.currentNodeId = nodeId;
        if (dom.evidenceNodeId) dom.evidenceNodeId.value = nodeId;
        if (dom.evidenceNodeFilter) {
            dom.evidenceNodeFilter.disabled = false;
            dom.evidenceNodeFilter.value = nodeId;
        }
        renderTreeView();
        loadEvidence(nodeId);
        loadNodeMastery(nodeId);
        loadNodeVideos(nodeId);
    }

    async function loadNodeVideos(nodeId) {
        const box = document.getElementById('academic-linked-videos-list');
        if (!box) return;
        try {
            const res = await api(`/api/study/youtube?topic_node_id=${encodeURIComponent(nodeId)}`);
            const vids = res.videos || [];
            if (!vids.length) {
                box.innerHTML = '<div class="mgmt-empty">No YouTube lectures linked to this node yet.</div>';
                return;
            }
            box.innerHTML = vids.map((v) => `
                <div class="mgmt-item">
                    <div class="mgmt-item-main">
                        <div class="mgmt-item-title">${escapeHtml(v.title)}</div>
                        <div class="mgmt-item-meta">${Math.round(v.coverage_pct ?? v.progress_pct ?? 0)}% unique coverage · ${Math.round((v.watched_sec || 0) / 60)}m watched</div>
                    </div>
                    <button type="button" class="pill-btn btn-mini" data-acad-open-vid="${escapeHtml(v.id)}">Open Lecture</button>
                </div>
            `).join('');
            box.querySelectorAll('[data-acad-open-vid]').forEach((btn) => {
                btn.addEventListener('click', () => {
                    if (typeof window.__ultronOpenVideo === 'function') {
                        window.__ultronOpenVideo(btn.dataset.acadOpenVid, null);
                    }
                });
            });
        } catch (e) {}
    }

    function populateNodeSelects() {
        const hasNodes = state.nodes.length > 0;
        if (dom.evidenceNodeFilter) {
            dom.evidenceNodeFilter.disabled = !hasNodes;
            dom.evidenceNodeFilter.innerHTML = hasNodes
                ? state.nodes.map(n => `<option value="${n.id}">${escapeHtml(n.title)}</option>`).join('')
                : '<option value="">Select a node from the tree</option>';
            if (state.currentNodeId) dom.evidenceNodeFilter.value = state.currentNodeId;
        }
        if (dom.nodeParent) {
            dom.nodeParent.innerHTML = '<option value="">Root Level</option>' +
                state.nodes.map(n => `<option value="${n.id}">${escapeHtml(n.title)} (${escapeHtml(n.node_type)})</option>`).join('');
        }
    }

    // ===== Evidence =====
    async function loadEvidence(nodeId) {
        try {
            state.evidence = await api(`/api/study/academic/nodes/${nodeId}/evidence`);
            renderEvidenceList();
        } catch (e) { console.error('Failed to load evidence:', e); }
    }

    function renderEvidenceList() {
        if (!dom.evidenceList) return;
        if (!state.evidence.length) {
            dom.evidenceList.innerHTML = '<div class="mgmt-empty">No evidence recorded for this node yet.</div>';
            return;
        }
        dom.evidenceList.innerHTML = state.evidence.map(e => `
            <div class="mgmt-item">
                <span><strong>${escapeHtml(e.evidence_type)}</strong> (ΔConf: ${e.confidence_delta})</span>
                ${e.metadata_json ? `<span class="mgmt-item-meta">${escapeHtml(e.metadata_json)}</span>` : ''}
            </div>
        `).join('');
    }

    async function createEvidence(data) {
        await api('/api/study/academic/evidence', { method: 'POST', body: JSON.stringify(data) });
        await loadEvidence(data.node_id);
        await loadNodeMastery(data.node_id);
        if (state.currentGoalId) await loadGoalMastery(state.currentGoalId);
    }

    // ===== Mastery =====
    async function loadNodeMastery(nodeId) {
        if (!nodeId) return;
        try {
            const mastery = await api(`/api/study/academic/nodes/${nodeId}/mastery`);
            const pct = Math.max(0, Math.min(100, Math.round(Number(mastery.mastery_score ?? mastery.mastery ?? 0) * (mastery.mastery_score <= 1 ? 100 : 1))));
            if (dom.nodeMasterySummary) {
                dom.nodeMasterySummary.classList.remove('hidden');
                dom.masteryValue.textContent = `${pct}%`;
                dom.masteryBarFill.style.width = `${pct}%`;
                if (dom.masteryBreakdown) {
                    const evCount = mastery.evidence_count ?? state.evidence.length;
                    dom.masteryBreakdown.textContent = `Evidence entries: ${evCount}`;
                }
            }
        } catch (e) { console.error('Failed to load mastery:', e); }
    }

    async function loadGoalMastery(goalId) {
        if (!dom.goalMasteryList || !goalId) return;
        try {
            const summary = await api(`/api/study/academic/goals/${goalId}/mastery`);
            const items = Array.isArray(summary?.nodes) ? summary.nodes : Array.isArray(summary) ? summary : [];
            if (!items.length) {
                dom.goalMasteryList.innerHTML = '<div class="mgmt-empty">No mastery data yet. Add nodes and evidence to track mastery.</div>';
                return;
            }
            dom.goalMasteryList.innerHTML = items.map(item => {
                const rawScore = Number(item.mastery_score ?? item.mastery ?? 0);
                const pct = Math.max(0, Math.min(100, Math.round(rawScore <= 1 ? rawScore * 100 : rawScore)));
                return `
                    <div class="mgmt-item">
                        <div class="mgmt-item-main">
                            <div class="mgmt-item-title-row">
                                <strong>${escapeHtml(item.title || item.node_title || 'Node')}</strong>
                                <span class="badge-soft badge-amber">${pct}%</span>
                            </div>
                        </div>
                    </div>
                `;
            }).join('');
        } catch (e) {
            dom.goalMasteryList.innerHTML = '';
        }
    }

    // ===== Init =====
    function setupForms() {
        dom.goalFilter?.addEventListener('change', () => renderGoalsList());

        dom.evidenceNodeFilter?.addEventListener('change', () => {
            if (dom.evidenceNodeFilter.value) selectNode(dom.evidenceNodeFilter.value);
        });

        dom.goalForm?.addEventListener('submit', async (e) => {
            e.preventDefault();
            try {
                await createGoal({
                    title: dom.goalTitle.value,
                    exam_name: dom.goalExamName.value || "",
                    subject_id: dom.goalSubject.value ? parseInt(dom.goalSubject.value, 10) : null,
                    exam_date: dom.goalExamDate.value || null,
                    target_date: dom.goalTargetDate.value || null,
                    priority: parseInt(dom.goalPriority.value, 10)
                });
                dom.goalForm.reset();
            } catch (err) {
                showToast(err.message);
            }
        });

        dom.nodeForm?.addEventListener('submit', async (e) => {
            e.preventDefault();
            if (!state.currentGoalId) {
                showToast('Create or select a Goal on the left first.');
                return;
            }
            try {
                await createNode({
                    goal_id: state.currentGoalId,
                    title: dom.nodeTitle.value.trim(),
                    node_type: dom.nodeType?.value || 'topic',
                    parent_node_id: dom.nodeParent?.value || null
                });
                dom.nodeTitle.value = '';
            } catch (err) {
                showToast(err.message);
            }
        });

        dom.evidenceForm?.addEventListener('submit', async (e) => {
            e.preventDefault();
            const targetNodeId = dom.evidenceNodeId.value || dom.evidenceNodeFilter.value;
            if (!targetNodeId) {
                showToast('Select a node from the Knowledge Tree first.');
                return;
            }
            try {
                await createEvidence({
                    node_id: targetNodeId,
                    evidence_type: dom.evidenceType.value,
                    confidence_delta: parseFloat(dom.evidenceConfDelta.value || '0'),
                    demonstrated_at: new Date(dom.evidenceDate.value).getTime() / 1000,
                    metadata: dom.evidenceNotes.value ? { notes: dom.evidenceNotes.value } : {}
                });
                dom.evidenceNotes.value = '';
                dom.evidenceConfDelta.value = '0.0';
                if (dom.evidenceDate) dom.evidenceDate.valueAsDate = new Date();
            } catch (err) {
                showToast(err.message);
            }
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
    return { refresh: () => { loadSubjects(); loadGoals(); } };
}
