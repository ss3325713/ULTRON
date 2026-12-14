/* Phase 4B & 4C: Tasks/Backlog + Daily/Weekly Study Planner Controller */

import { apiRequest, showToast } from './api.js';
import { addDaysYmd, confirmDestructive, escapeHtml, formatShortDate, priorityInfo, renderEmptyState, todayYmd } from './ui_shared.js';

const TASK_STATUS_LABEL = {
    backlog: 'Backlog',
    planned: 'Planned',
    in_progress: 'In Progress',
    done: 'Completed',
};

export function initTasksPlannerController({ getSubjects, onFocusSelect } = {}) {
    let tasks = [];
    let planBlocks = [];
    let taskFilter = 'all';
    let plannerMode = 'week'; // 'day' | 'week'
    let anchorDate = todayYmd();
    let editingTaskId = null;
    let editingBlockId = null;

    // Task DOM
    const taskFilterBtns = Array.from(document.querySelectorAll('[data-task-filter]'));
    const tasksListEl = document.getElementById('tasks-list');
    const overdueCountEl = document.getElementById('tasks-overdue-badge');
    const taskForm = document.getElementById('task-form');
    const taskTitleEl = document.getElementById('task-title-input');
    const taskSubjEl = document.getElementById('task-subject-select');
    const taskTopicEl = document.getElementById('task-topic-input');
    const taskPrioEl = document.getElementById('task-priority-select');
    const taskStatusEl = document.getElementById('task-status-select');
    const taskEstEl = document.getElementById('task-est-input');
    const taskDueEl = document.getElementById('task-due-input');
    const taskSchedEl = document.getElementById('task-sched-input');
    const taskDescEl = document.getElementById('task-desc-input');
    const taskSubmitBtn = document.getElementById('task-submit-btn');
    const taskCancelBtn = document.getElementById('task-cancel-btn');

    // Planner DOM
    const plannerModeBtns = Array.from(document.querySelectorAll('[data-planner-view]'));
    const plannerPrevBtn = document.getElementById('planner-prev-btn');
    const plannerTodayBtn = document.getElementById('planner-today-btn');
    const plannerNextBtn = document.getElementById('planner-next-btn');
    const plannerRangeLbl = document.getElementById('planner-range-label');
    const plannerScheduleEl = document.getElementById('planner-schedule-list');
    const plannerAlertsEl = document.getElementById('planner-deadlines-list');

    const blockForm = document.getElementById('planner-block-form');
    const blockTitleEl = document.getElementById('plan-title-input');
    const blockDateEl = document.getElementById('plan-date-input');
    const blockStartEl = document.getElementById('plan-start-input');
    const blockDurEl = document.getElementById('plan-dur-input');
    const blockSubjEl = document.getElementById('plan-subject-select');
    const blockTaskEl = document.getElementById('plan-task-select');
    const blockSubmitBtn = document.getElementById('plan-submit-btn');
    const blockCancelBtn = document.getElementById('plan-cancel-btn');

    // Phase 7.7: Smart Schedule Proposals & Reminders DOM
    let proposals = [];
    let reminders = [];
    const proposeBtn = document.getElementById('planner-propose-btn');
    const proposalsListEl = document.getElementById('planner-proposals-list');
    const reminderForm = document.getElementById('reminder-form');
    const reminderTitleEl = document.getElementById('reminder-title-input');
    const reminderDtEl = document.getElementById('reminder-datetime-input');
    const reminderRepeatEl = document.getElementById('reminder-repeat-select');
    const remindersListEl = document.getElementById('reminders-list');

    if (blockDateEl && !blockDateEl.value) blockDateEl.value = anchorDate;

    function subjName(sid) {
        if (!sid || !getSubjects) return '';
        const found = getSubjects().find((s) => Number(s.id) === Number(sid));
        return found ? found.name : '';
    }

    function taskTitleById(tid) {
        if (!tid) return '';
        const found = tasks.find((t) => Number(t.id) === Number(tid));
        return found ? found.title : '';
    }

    function syncSelectors() {
        const subjs = getSubjects ? getSubjects() : [];
        const subjOpts = ['<option value="">General / No Subject</option>'].concat(
            subjs.map((s) => `<option value="${s.id}">${escapeHtml(s.name)}</option>`)
        ).join('');
        [taskSubjEl, blockSubjEl].forEach((sel) => {
            if (!sel) return;
            const prev = sel.value;
            sel.innerHTML = subjOpts;
            sel.value = subjs.some((s) => String(s.id) === String(prev)) ? prev : '';
        });

        if (blockTaskEl) {
            const prev = blockTaskEl.value;
            const openTasks = tasks.filter((t) => t.status !== 'done');
            blockTaskEl.innerHTML = ['<option value="">Optional: Link Task</option>'].concat(
                openTasks.map((t) => `<option value="${t.id}">${escapeHtml(t.title)}</option>`)
            ).join('');
            blockTaskEl.value = openTasks.some((t) => String(t.id) === String(prev)) ? prev : '';
        }
    }

    function isOverdueTask(task) {
        if (!task.due_date || task.status === 'done') return false;
        return String(task.due_date) < todayYmd();
    }

    function resetTaskForm() {
        editingTaskId = null;
        if (taskTitleEl) taskTitleEl.value = '';
        if (taskTopicEl) taskTopicEl.value = '';
        if (taskDescEl) taskDescEl.value = '';
        if (taskPrioEl) taskPrioEl.value = '2';
        if (taskStatusEl) taskStatusEl.value = 'backlog';
        if (taskEstEl) taskEstEl.value = '1';
        if (taskDueEl) taskDueEl.value = '';
        if (taskSchedEl) taskSchedEl.value = '';
        if (taskSubmitBtn) taskSubmitBtn.textContent = 'Add Task';
        if (taskCancelBtn) taskCancelBtn.classList.add('hidden');
    }

    function resetBlockForm() {
        editingBlockId = null;
        if (blockTitleEl) blockTitleEl.value = '';
        if (blockDateEl) blockDateEl.value = anchorDate;
        if (blockStartEl) blockStartEl.value = '09:00';
        if (blockDurEl) blockDurEl.value = '50';
        if (blockSubjEl) blockSubjEl.value = '';
        if (blockTaskEl) blockTaskEl.value = '';
        if (blockSubmitBtn) blockSubmitBtn.textContent = 'Schedule Block';
        if (blockCancelBtn) blockCancelBtn.classList.add('hidden');
    }

    function renderTasks() {
        const today = todayYmd();
        const overdueTasks = tasks.filter((t) => isOverdueTask(t));
        if (overdueCountEl) {
            overdueCountEl.textContent = overdueTasks.length ? `${overdueTasks.length} overdue` : 'On Track';
            overdueCountEl.className = `badge-soft ${overdueTasks.length ? 'badge-crimson' : 'badge-amber'}`;
        }

        taskFilterBtns.forEach((btn) => {
            btn.classList.toggle('active', btn.dataset.taskFilter === taskFilter);
        });

        if (!tasksListEl) return;
        const filtered = tasks.filter((t) => (taskFilter === 'all' ? true : t.status === taskFilter));
        if (!filtered.length) {
            tasksListEl.innerHTML = renderEmptyState(
                'fa-solid fa-list-check',
                taskFilter === 'all' ? 'Your backlog is clear' : `No ${TASK_STATUS_LABEL[taskFilter] || taskFilter} tasks`,
                'Add assignments, chapter goals, or problem sets and link them straight into your Focus timer.'
            );
            return;
        }

        tasksListEl.innerHTML = filtered.map((t) => {
            const overdue = isOverdueTask(t);
            const pInfo = priorityInfo(t.priority);
            const sName = subjName(t.subject_id);
            const st = t.status || 'backlog';
            return `
                <div class="mgmt-item-card${overdue ? ' is-overdue' : ''}${st === 'done' ? ' is-done' : ''}" data-task-id="${t.id}">
                    <div class="mgmt-item-main">
                        <div class="mgmt-item-title-row">
                            <strong>${escapeHtml(t.title)}</strong>
                            ${overdue ? '<span class="badge-soft badge-crimson">OVERDUE</span>' : ''}
                            <span class="badge-soft ${pInfo.cls}">${escapeHtml(pInfo.label)}</span>
                            <span class="badge-soft status-${escapeHtml(st)}">${escapeHtml(TASK_STATUS_LABEL[st] || st)}</span>
                            ${sName ? `<span class="badge-soft">${escapeHtml(sName)}</span>` : ''}
                        </div>
                        <div class="mgmt-item-meta">
                            ${t.topic_text ? `Topic: ${escapeHtml(t.topic_text)} &bull; ` : ''}
                            Est: ${Number(t.completed_pomodoros || 0)}/${Number(t.estimated_pomodoros || 1)} blocks
                            ${t.due_date ? ` &bull; Due: <strong>${escapeHtml(formatShortDate(t.due_date))}</strong>` : ''}
                            ${t.scheduled_date ? ` &bull; Planned: ${escapeHtml(formatShortDate(t.scheduled_date))}` : ''}
                            ${t.due_date === today && st !== 'done' ? ' (Due Today)' : ''}
                            ${t.description ? `<div class="mgmt-sub-copy">${escapeHtml(t.description)}</div>` : ''}
                        </div>
                    </div>
                    <div class="mgmt-item-actions">
                        <button type="button" class="pill-btn btn-mini" data-action="focus-task" data-id="${t.id}" title="Focus on this Task">
                            <i class="fa-solid fa-play" aria-hidden="true"></i> Focus
                        </button>
                        <button type="button" class="pill-btn btn-mini" data-action="step-status" data-id="${t.id}" title="Move to Next State">
                            ${st === 'done' ? 'Reopen' : st === 'in_progress' ? 'Complete' : 'Start'}
                        </button>
                        <button type="button" class="pill-btn btn-mini" data-action="plan-today" data-id="${t.id}" title="Quick Schedule Block for Today">
                            +Plan
                        </button>
                        <button type="button" class="pill-btn btn-mini" data-action="edit-task" data-id="${t.id}">
                            <i class="fa-solid fa-pen" aria-hidden="true"></i>
                        </button>
                        <button type="button" class="pill-btn btn-mini btn-danger-soft" data-action="del-task" data-id="${t.id}">
                            <i class="fa-solid fa-trash" aria-hidden="true"></i>
                        </button>
                    </div>
                </div>
            `;
        }).join('');
    }

    function renderDeadlinesAlertStrip() {
        if (!plannerAlertsEl) return;
        const today = todayYmd();
        const horizon = addDaysYmd(today, 7);
        const notable = tasks
            .filter((t) => t.status !== 'done' && (t.due_date || t.scheduled_date))
            .filter((t) => {
                const ref = t.due_date || t.scheduled_date;
                return ref <= horizon;
            })
            .sort((a, b) => String(a.due_date || a.scheduled_date).localeCompare(String(b.due_date || b.scheduled_date)));

        if (!notable.length) {
            plannerAlertsEl.innerHTML = `<div class="mgmt-item-meta">No overdue or upcoming deadlines within the next 7 days.</div>`;
            return;
        }

        plannerAlertsEl.innerHTML = notable.map((t) => {
            const overdue = isOverdueTask(t);
            const dueLbl = t.due_date ? `Due ${formatShortDate(t.due_date)}` : `Planned ${formatShortDate(t.scheduled_date)}`;
            return `
                <div class="deadline-chip${overdue ? ' is-overdue' : ''}">
                    <span>${overdue ? 'Overdue' : 'Upcoming'} &bull; <strong>${escapeHtml(t.title)}</strong></span>
                    <span>${escapeHtml(dueLbl)}</span>
                </div>
            `;
        }).join('');
    }

    async function refreshPlannerRange() {
        const start = anchorDate;
        const end = plannerMode === 'week' ? addDaysYmd(anchorDate, 6) : anchorDate;
        try {
            const res = await apiRequest(`/api/study/planner?start_date=${encodeURIComponent(start)}&end_date=${encodeURIComponent(end)}`);
            planBlocks = res.blocks || [];
            renderPlanner();
        } catch (err) {
            showToast(err.message);
        }
    }

    function renderPlanner() {
        plannerModeBtns.forEach((b) => b.classList.toggle('active', b.dataset.plannerView === plannerMode));
        const endDate = plannerMode === 'week' ? addDaysYmd(anchorDate, 6) : anchorDate;
        if (plannerRangeLbl) {
            plannerRangeLbl.textContent = plannerMode === 'week'
                ? `${formatShortDate(anchorDate)} – ${formatShortDate(endDate)}`
                : `${formatShortDate(anchorDate)} (Day View)`;
        }
        renderDeadlinesAlertStrip();

        if (!plannerScheduleEl) return;
        const dayDates = plannerMode === 'week'
            ? Array.from({ length: 7 }, (_, i) => addDaysYmd(anchorDate, i))
            : [anchorDate];

        const visibleBlocks = planBlocks.filter((b) => b.plan_date >= dayDates[0] && b.plan_date <= dayDates[dayDates.length - 1]);
        if (!visibleBlocks.length) {
            plannerScheduleEl.innerHTML = renderEmptyState(
                'fa-solid fa-calendar-day',
                plannerMode === 'week' ? 'No study blocks scheduled this week' : 'No blocks planned for this day',
                'Schedule time-blocked study sessions below and connect them to subjects or tasks.'
            );
            return;
        }

        const today = todayYmd();
        plannerScheduleEl.innerHTML = dayDates.map((dk) => {
            const blocksForDay = visibleBlocks.filter((b) => b.plan_date === dk);
            if (!blocksForDay.length && plannerMode === 'week') return '';
            const isPastOpen = dk < today;
            return `
                <div class="planner-day-group">
                    <div class="planner-day-header">
                        <span>${escapeHtml(formatShortDate(dk))}${dk === today ? ' (Today)' : ''}</span>
                        <span>${blocksForDay.reduce((a, b) => a + Number(b.duration_min || 0), 0)} min</span>
                    </div>
                    ${blocksForDay.map((b) => {
                        const done = b.status === 'completed';
                        const overdueBlk = isPastOpen && !done;
                        const sName = subjName(b.subject_id);
                        const tName = taskTitleById(b.task_id);
                        return `
                            <div class="mgmt-item-card${done ? ' is-done' : ''}${overdueBlk ? ' is-overdue' : ''}">
                                <div class="mgmt-item-main">
                                    <div class="mgmt-item-title-row">
                                        <span class="badge-soft badge-amber">${escapeHtml(b.start_hhmm || '09:00')} &bull; ${Number(b.duration_min || 25)}m</span>
                                        <strong>${escapeHtml(b.title)}</strong>
                                        ${overdueBlk ? '<span class="badge-soft badge-crimson">Missed</span>' : ''}
                                        ${done ? '<span class="badge-soft status-completed">Done</span>' : ''}
                                    </div>
                                    <div class="mgmt-item-meta">
                                        ${sName ? `Subject: ${escapeHtml(sName)}` : 'General Block'}
                                        ${tName ? ` &bull; Task: ${escapeHtml(tName)}` : ''}
                                    </div>
                                </div>
                                <div class="mgmt-item-actions">
                                    <button type="button" class="pill-btn btn-mini" data-action="start-block" data-id="${b.id}">
                                        <i class="fa-solid fa-play" aria-hidden="true"></i> Start
                                    </button>
                                    <button type="button" class="pill-btn btn-mini" data-action="toggle-block" data-id="${b.id}">
                                        ${done ? 'Reopen' : 'Done'}
                                    </button>
                                    <button type="button" class="pill-btn btn-mini" data-action="edit-block" data-id="${b.id}">
                                        <i class="fa-solid fa-pen" aria-hidden="true"></i>
                                    </button>
                                    <button type="button" class="pill-btn btn-mini btn-danger-soft" data-action="del-block" data-id="${b.id}">
                                        <i class="fa-solid fa-trash" aria-hidden="true"></i>
                                    </button>
                                </div>
                            </div>
                        `;
                    }).join('')}
                </div>
            `;
        }).join('');
    }

    taskFilterBtns.forEach((btn) => {
        btn.addEventListener('click', () => {
            taskFilter = btn.dataset.taskFilter || 'all';
            renderTasks();
        });
    });

    if (taskForm) {
        taskForm.addEventListener('submit', async (ev) => {
            ev.preventDefault();
            const title = (taskTitleEl && taskTitleEl.value.trim()) || '';
            if (!title) {
                showToast('Task title is required.');
                return;
            }
            const payload = {
                title,
                subject_id: taskSubjEl && taskSubjEl.value ? parseInt(taskSubjEl.value, 10) : null,
                topic_text: (taskTopicEl && taskTopicEl.value.trim()) || '',
                description: (taskDescEl && taskDescEl.value.trim()) || '',
                status: (taskStatusEl && taskStatusEl.value) || 'backlog',
                priority: parseInt((taskPrioEl && taskPrioEl.value) || '2', 10) || 2,
                estimated_pomodoros: Math.max(1, parseInt((taskEstEl && taskEstEl.value) || '1', 10) || 1),
                due_date: (taskDueEl && taskDueEl.value) || '',
                scheduled_date: (taskSchedEl && taskSchedEl.value) || '',
            };
            try {
                if (editingTaskId) {
                    const res = await apiRequest(`/api/study/tasks/${editingTaskId}`, { method: 'PATCH', json: payload });
                    tasks = tasks.map((t) => (t.id === editingTaskId ? res.task : t));
                    showToast('Task updated.');
                } else {
                    const res = await apiRequest('/api/study/tasks', { method: 'POST', json: payload });
                    tasks.unshift(res.task);
                    showToast('Task added.');
                }
                resetTaskForm();
                syncSelectors();
                renderTasks();
                renderDeadlinesAlertStrip();
            } catch (err) {
                showToast(err.message);
            }
        });
    }

    if (taskCancelBtn) taskCancelBtn.addEventListener('click', resetTaskForm);

    if (tasksListEl) {
        tasksListEl.addEventListener('click', async (ev) => {
            const btn = ev.target.closest('button[data-action]');
            if (!btn) return;
            const act = btn.dataset.action;
            const id = parseInt(btn.dataset.id || '0', 10);
            const task = tasks.find((t) => t.id === id);
            if (!task) return;

            if (act === 'focus-task') {
                if (onFocusSelect) {
                    onFocusSelect({
                        subject: subjName(task.subject_id) || 'Core Learning',
                        subject_id: task.subject_id ?? null,
                        topic_text: task.topic_text || task.title,
                        task_id: task.id,
                    });
                }
            } else if (act === 'step-status') {
                const nextMap = { backlog: 'in_progress', planned: 'in_progress', in_progress: 'done', done: 'backlog' };
                const nextStatus = nextMap[task.status] || 'in_progress';
                try {
                    const res = await apiRequest(`/api/study/tasks/${id}`, { method: 'PATCH', json: { status: nextStatus } });
                    tasks = tasks.map((t) => (t.id === id ? res.task : t));
                    showToast(`Task marked ${TASK_STATUS_LABEL[nextStatus]}.`);
                    syncSelectors();
                    renderTasks();
                    renderDeadlinesAlertStrip();
                } catch (err) {
                    showToast(err.message);
                }
            } else if (act === 'plan-today') {
                try {
                    const blkRes = await apiRequest('/api/study/planner', {
                        method: 'POST',
                        json: {
                            plan_date: todayYmd(),
                            title: task.title,
                            start_hhmm: '09:00',
                            duration_min: Math.min(180, Math.max(25, Number(task.estimated_pomodoros || 1) * 25)),
                            subject_id: task.subject_id ?? null,
                            task_id: task.id,
                        },
                    });
                    planBlocks.push(blkRes.block);
                    showToast('Scheduled block for today in Study Planner.');
                    renderPlanner();
                } catch (err) {
                    showToast(err.message);
                }
            } else if (act === 'edit-task') {
                editingTaskId = id;
                if (taskTitleEl) taskTitleEl.value = task.title || '';
                if (taskSubjEl) taskSubjEl.value = task.subject_id ? String(task.subject_id) : '';
                if (taskTopicEl) taskTopicEl.value = task.topic_text || '';
                if (taskDescEl) taskDescEl.value = task.description || '';
                if (taskPrioEl) taskPrioEl.value = String(task.priority || 2);
                if (taskStatusEl) taskStatusEl.value = task.status || 'backlog';
                if (taskEstEl) taskEstEl.value = String(task.estimated_pomodoros || 1);
                if (taskDueEl) taskDueEl.value = task.due_date || '';
                if (taskSchedEl) taskSchedEl.value = task.scheduled_date || '';
                if (taskSubmitBtn) taskSubmitBtn.textContent = 'Save Task';
                if (taskCancelBtn) taskCancelBtn.classList.remove('hidden');
                if (taskTitleEl) taskTitleEl.focus();
            } else if (act === 'del-task') {
                const ok = await confirmDestructive({
                    title: 'Delete Study Task',
                    message: `Delete "${task.title}" permanently?`,
                    confirmLabel: 'Delete Task',
                });
                if (!ok) return;
                try {
                    await apiRequest(`/api/study/tasks/${id}`, { method: 'DELETE' });
                    tasks = tasks.filter((t) => t.id !== id);
                    planBlocks = planBlocks.filter((b) => Number(b.task_id) !== id);
                    if (editingTaskId === id) resetTaskForm();
                    if (editingBlockId && !planBlocks.some((b) => b.id === editingBlockId)) resetBlockForm();
                    showToast('Task removed.');
                    syncSelectors();
                    renderTasks();
                    renderDeadlinesAlertStrip();
                    await refreshPlannerRange();
                } catch (err) {
                    showToast(err.message);
                }
            }
        });
    }

    plannerModeBtns.forEach((btn) => {
        btn.addEventListener('click', () => {
            plannerMode = btn.dataset.plannerView === 'day' ? 'day' : 'week';
            refreshPlannerRange();
        });
    });

    if (plannerPrevBtn) {
        plannerPrevBtn.addEventListener('click', () => {
            anchorDate = addDaysYmd(anchorDate, plannerMode === 'week' ? -7 : -1);
            if (blockDateEl && !editingBlockId) blockDateEl.value = anchorDate;
            refreshPlannerRange();
        });
    }
    if (plannerTodayBtn) {
        plannerTodayBtn.addEventListener('click', () => {
            anchorDate = todayYmd();
            if (blockDateEl && !editingBlockId) blockDateEl.value = anchorDate;
            refreshPlannerRange();
        });
    }
    if (plannerNextBtn) {
        plannerNextBtn.addEventListener('click', () => {
            anchorDate = addDaysYmd(anchorDate, plannerMode === 'week' ? 7 : 1);
            if (blockDateEl && !editingBlockId) blockDateEl.value = anchorDate;
            refreshPlannerRange();
        });
    }

    if (blockForm) {
        blockForm.addEventListener('submit', async (ev) => {
            ev.preventDefault();
            const title = (blockTitleEl && blockTitleEl.value.trim()) || '';
            const planDate = (blockDateEl && blockDateEl.value) || todayYmd();
            if (!title) {
                showToast('Study block title is required.');
                return;
            }
            const payload = {
                plan_date: planDate,
                title,
                start_hhmm: (blockStartEl && blockStartEl.value) || '09:00',
                duration_min: Math.max(5, Math.min(360, parseInt((blockDurEl && blockDurEl.value) || '50', 10) || 50)),
                subject_id: blockSubjEl && blockSubjEl.value ? parseInt(blockSubjEl.value, 10) : null,
                task_id: blockTaskEl && blockTaskEl.value ? parseInt(blockTaskEl.value, 10) : null,
            };
            try {
                if (editingBlockId) {
                    const res = await apiRequest(`/api/study/planner/${editingBlockId}`, { method: 'PATCH', json: payload });
                    planBlocks = planBlocks.map((b) => (b.id === editingBlockId ? res.block : b));
                    showToast('Planner block updated.');
                } else {
                    const res = await apiRequest('/api/study/planner', { method: 'POST', json: payload });
                    planBlocks.push(res.block);
                    showToast('Study block scheduled.');
                }
                resetBlockForm();
                refreshPlannerRange();
            } catch (err) {
                showToast(err.message);
            }
        });
    }

    if (blockCancelBtn) blockCancelBtn.addEventListener('click', resetBlockForm);

    if (plannerScheduleEl) {
        plannerScheduleEl.addEventListener('click', async (ev) => {
            const btn = ev.target.closest('button[data-action]');
            if (!btn) return;
            const act = btn.dataset.action;
            const id = parseInt(btn.dataset.id || '0', 10);
            const blk = planBlocks.find((b) => b.id === id);
            if (!blk) return;

            if (act === 'start-block') {
                if (onFocusSelect) {
                    onFocusSelect({
                        subject: subjName(blk.subject_id) || 'Core Learning',
                        subject_id: blk.subject_id ?? null,
                        topic_text: blk.title,
                        task_id: blk.task_id ?? null,
                    });
                }
            } else if (act === 'toggle-block') {
                const nextStatus = blk.status === 'completed' ? 'scheduled' : 'completed';
                try {
                    const res = await apiRequest(`/api/study/planner/${id}`, { method: 'PATCH', json: { status: nextStatus } });
                    planBlocks = planBlocks.map((b) => (b.id === id ? res.block : b));
                    renderPlanner();
                } catch (err) {
                    showToast(err.message);
                }
            } else if (act === 'edit-block') {
                editingBlockId = id;
                if (blockTitleEl) blockTitleEl.value = blk.title || '';
                if (blockDateEl) blockDateEl.value = blk.plan_date || todayYmd();
                if (blockStartEl) blockStartEl.value = blk.start_hhmm || '09:00';
                if (blockDurEl) blockDurEl.value = String(blk.duration_min || 50);
                if (blockSubjEl) blockSubjEl.value = blk.subject_id ? String(blk.subject_id) : '';
                if (blockTaskEl) blockTaskEl.value = blk.task_id ? String(blk.task_id) : '';
                if (blockSubmitBtn) blockSubmitBtn.textContent = 'Save Block';
                if (blockCancelBtn) blockCancelBtn.classList.remove('hidden');
                if (blockTitleEl) blockTitleEl.focus();
            } else if (act === 'del-block') {
                const ok = await confirmDestructive({
                    title: 'Delete Planned Block',
                    message: `Remove "${blk.title}" from ${formatShortDate(blk.plan_date)}?`,
                    confirmLabel: 'Remove Block',
                });
                if (!ok) return;
                try {
                    await apiRequest(`/api/study/planner/${id}`, { method: 'DELETE' });
                    planBlocks = planBlocks.filter((b) => b.id !== id);
                    if (editingBlockId === id) resetBlockForm();
                    showToast('Planner block removed.');
                    renderPlanner();
                } catch (err) {
                    showToast(err.message);
                }
            }
        });
    }

    // ==================== Phase 7.7: Proposals & Reminders ====================
    function renderProposals() {
        if (!proposalsListEl) return;
        const visible = proposals.filter((p) => p.status !== 'dismissed').slice(0, 5);
        if (!visible.length) {
            proposalsListEl.innerHTML = '<div class="mgmt-item-meta">Click "Propose Schedule" to generate non-overlapping study blocks for your tasks &amp; due reviews.</div>';
            return;
        }
        proposalsListEl.innerHTML = visible.map((p) => {
            const diffHtml = (p.diff || []).map((d) =>
                `<div class="mgmt-item-meta">+ ${escapeHtml(d.start_hhmm)} (${d.duration_min}m): <strong>${escapeHtml(d.title)}</strong> — ${escapeHtml(d.reason || '')}</div>`
            ).join('');
            const actionsHtml = p.status === 'proposed'
                ? `<button type="button" class="pill-btn btn-mini" data-prop-act="apply" data-id="${escapeHtml(p.id)}">Apply Diff</button>
                   <button type="button" class="pill-btn btn-mini" data-prop-act="dismiss" data-id="${escapeHtml(p.id)}">Dismiss</button>`
                : (p.status === 'applied'
                    ? `<button type="button" class="pill-btn btn-mini" data-prop-act="undo" data-id="${escapeHtml(p.id)}">Undo</button>`
                    : `<span class="badge-soft">${escapeHtml(p.status)}</span>`);
            return `
                <div class="mgmt-item-card">
                    <div class="mgmt-item-main">
                        <div class="mgmt-item-title-row">
                            <strong>${escapeHtml(p.title)}</strong>
                            <span class="badge-soft badge-amber">${escapeHtml(p.status)}</span>
                        </div>
                        <div class="mgmt-item-meta">${escapeHtml(p.rationale)}</div>
                        ${diffHtml}
                    </div>
                    <div class="mgmt-item-actions">${actionsHtml}</div>
                </div>
            `;
        }).join('');
    }

    function renderReminders() {
        if (!remindersListEl) return;
        if (!reminders.length) {
            remindersListEl.innerHTML = '<div class="mgmt-item-meta">No reminders scheduled.</div>';
            return;
        }
        remindersListEl.innerHTML = reminders.map((r) => `
            <div class="mgmt-item-card">
                <div class="mgmt-item-main">
                    <div class="mgmt-item-title-row">
                        <strong>${escapeHtml(r.title)}</strong>
                        <span class="badge-soft ${r.enabled ? 'badge-sage' : ''}">${r.enabled ? escapeHtml(r.status) : 'paused'}</span>
                        ${r.repeat_rule && r.repeat_rule !== 'none' ? `<span class="badge-soft">${escapeHtml(r.repeat_rule)}</span>` : ''}
                    </div>
                    <div class="mgmt-item-meta">${escapeHtml(r.remind_at)}</div>
                </div>
                <div class="mgmt-item-actions">
                    <button type="button" class="pill-btn btn-mini" data-rem-act="toggle" data-id="${escapeHtml(r.id)}">${r.enabled ? 'Pause' : 'Enable'}</button>
                    <button type="button" class="pill-btn btn-mini btn-danger-soft" data-rem-act="del" data-id="${escapeHtml(r.id)}" title="Delete Reminder">
                        <i class="fa-solid fa-trash" aria-hidden="true"></i>
                    </button>
                </div>
            </div>
        `).join('');
    }

    async function refreshAutomation() {
        try {
            const [pRes, rRes] = await Promise.all([
                apiRequest('/api/study/automation/proposals'),
                apiRequest('/api/study/automation/reminders'),
            ]);
            proposals = pRes.proposals || [];
            reminders = rRes.reminders || [];
            renderProposals();
            renderReminders();
        } catch (err) {}
    }

    async function checkDueReminders() {
        try {
            const res = await apiRequest('/api/study/automation/reminders/check', { method: 'POST' });
            const due = res.due || [];
            if (due.length) {
                due.forEach((d) => showToast(`Reminder: ${d.title}`));
                await refreshAutomation();
            }
        } catch (e) {}
    }

    proposeBtn?.addEventListener('click', async () => {
        proposeBtn.disabled = true;
        try {
            const targetDate = (blockDateEl && blockDateEl.value) || anchorDate || todayYmd();
            await apiRequest('/api/study/automation/proposals/generate', {
                method: 'POST',
                json: { plan_date: targetDate, available_minutes: 150, start_hhmm: '09:00' },
            });
            showToast('Schedule proposal ready.');
            await refreshAutomation();
        } catch (err) {
            showToast(err.message);
        } finally {
            proposeBtn.disabled = false;
        }
    });

    proposalsListEl?.addEventListener('click', async (ev) => {
        const btn = ev.target.closest('button[data-prop-act]');
        if (!btn) return;
        const act = btn.dataset.propAct;
        const id = btn.dataset.id;
        try {
            await apiRequest(`/api/study/automation/proposals/${encodeURIComponent(id)}/${act}`, { method: 'POST' });
            showToast(act === 'apply' ? 'Proposed blocks added to planner.' : (act === 'undo' ? 'Proposed blocks undone.' : 'Proposal dismissed.'));
            await refreshAutomation();
            await refreshPlannerRange();
        } catch (err) {
            showToast(err.message);
        }
    });

    reminderForm?.addEventListener('submit', async (ev) => {
        ev.preventDefault();
        try {
            await apiRequest('/api/study/automation/reminders', {
                method: 'POST',
                json: {
                    title: reminderTitleEl.value.trim(),
                    remind_at: reminderDtEl.value,
                    repeat_rule: reminderRepeatEl?.value || 'none',
                },
            });
            reminderForm.reset();
            showToast('Reminder scheduled.');
            await refreshAutomation();
        } catch (err) {
            showToast(err.message);
        }
    });

    remindersListEl?.addEventListener('click', async (ev) => {
        const btn = ev.target.closest('button[data-rem-act]');
        if (!btn) return;
        const act = btn.dataset.remAct;
        const id = btn.dataset.id;
        const item = reminders.find((r) => String(r.id) === String(id));
        try {
            if (act === 'toggle' && item) {
                await apiRequest(`/api/study/automation/reminders/${encodeURIComponent(id)}`, {
                    method: 'PATCH',
                    json: { enabled: !item.enabled },
                });
            } else if (act === 'del') {
                await apiRequest(`/api/study/automation/reminders/${encodeURIComponent(id)}`, { method: 'DELETE' });
            }
            await refreshAutomation();
        } catch (err) {
            showToast(err.message);
        }
    });

    refreshAutomation();
    checkDueReminders();
    setInterval(checkDueReminders, 60000);

    return {
        loadData(taskList, initialBlocks) {
            tasks = Array.isArray(taskList) ? taskList : [];
            if (Array.isArray(initialBlocks)) planBlocks = initialBlocks;
            syncSelectors();
            renderTasks();
            renderPlanner();
        },
        refreshSelectors: syncSelectors,
        refreshPlanner: refreshPlannerRange,
        refreshAutomation,
    };
}
