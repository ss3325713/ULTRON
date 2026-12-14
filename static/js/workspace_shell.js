/* ==========================================================================
   ULTRON — Editorial Modular Workspace Shell, Panel Engine & Command Palette
   Shared across Main ULTRON (/) and Study Space (/study).
   ========================================================================== */

const ACCENT_KEY = 'emw_accent';
const DENSITY_KEY = 'emw_density';
const RAIL_COLLAPSED_KEY = 'emw_rail_collapsed';
const INSPECTOR_WIDTH_KEY = 'emw_inspector_width';
const INSPECTOR_OPEN_KEY = 'emw_inspector_open';

export function applySavedTheme() {
    try {
        const accent = localStorage.getItem(ACCENT_KEY) || 'gold';
        const density = localStorage.getItem(DENSITY_KEY) || 'comfortable';
        document.documentElement.setAttribute('data-emw-accent', accent);
        document.documentElement.setAttribute('data-emw-density', density);
    } catch (e) {}
}

export function initWorkspaceShell({ pageKey = 'main', onNavigateStudyTab = null } = {}) {
    applySavedTheme();

    const shell = document.querySelector('.emw-shell');
    const workspace = document.querySelector('.emw-workspace');
    const railToggleBtn = document.getElementById('emw-rail-toggle');
    const mobileMenuBtn = document.getElementById('emw-mobile-menu-btn');
    const railBackdrop = document.getElementById('emw-rail-backdrop');
    const inspectorToggleBtn = document.getElementById('emw-inspector-toggle');
    const resizer = document.getElementById('emw-resizer');

    // 1. Rail Collapse Persistence
    function applyRailState() {
        if (!shell) return;
        let collapsed = false;
        try { collapsed = localStorage.getItem(RAIL_COLLAPSED_KEY) === '1'; } catch (e) {}
        shell.classList.toggle('rail-collapsed', collapsed);
    }
    applyRailState();

    if (railToggleBtn && shell) {
        railToggleBtn.addEventListener('click', () => {
            const next = !shell.classList.contains('rail-collapsed');
            shell.classList.toggle('rail-collapsed', next);
            try { localStorage.setItem(RAIL_COLLAPSED_KEY, next ? '1' : '0'); } catch (e) {}
        });
    }

    function setMobileRail(open) {
        if (!shell) return;
        shell.classList.toggle('mobile-rail-open', open);
        if (railBackdrop) railBackdrop.classList.toggle('hidden', !open);
    }
    if (mobileMenuBtn) mobileMenuBtn.addEventListener('click', () => setMobileRail(true));
    if (railBackdrop) railBackdrop.addEventListener('click', () => setMobileRail(false));

    // 2. Inspector Toggle & Real Pointer-Drag Resizer
    function applyInspectorWidth(px) {
        const clamped = Math.max(280, Math.min(540, Math.round(px)));
        document.documentElement.style.setProperty('--emw-inspector-width', `${clamped}px`);
        return clamped;
    }

    try {
        const savedW = Number(localStorage.getItem(INSPECTOR_WIDTH_KEY));
        if (savedW >= 280 && savedW <= 540) applyInspectorWidth(savedW);
        const savedOpen = localStorage.getItem(`${INSPECTOR_OPEN_KEY}_${pageKey}`);
        if (workspace && savedOpen === '0') {
            workspace.classList.add('inspector-hidden');
        }
    } catch (e) {}

    function updateInspectorBtnLabel() {
        if (!inspectorToggleBtn || !workspace) return;
        const hidden = workspace.classList.contains('inspector-hidden');
        inspectorToggleBtn.setAttribute('aria-pressed', String(!hidden));
        inspectorToggleBtn.title = hidden ? 'Show Inspector Panel' : 'Hide Inspector Panel';
    }
    updateInspectorBtnLabel();

    if (inspectorToggleBtn && workspace) {
        inspectorToggleBtn.addEventListener('click', () => {
            const hidden = workspace.classList.toggle('inspector-hidden');
            try { localStorage.setItem(`${INSPECTOR_OPEN_KEY}_${pageKey}`, hidden ? '0' : '1'); } catch (e) {}
            updateInspectorBtnLabel();
        });
    }

    if (resizer && workspace) {
        let dragging = false;
        let startX = 0;
        let startWidth = 360;

        resizer.addEventListener('pointerdown', (ev) => {
            if (window.innerWidth <= 1080) return;
            dragging = true;
            startX = ev.clientX;
            const insp = workspace.querySelector('.emw-inspector');
            startWidth = insp ? insp.getBoundingClientRect().width : 360;
            resizer.classList.add('dragging');
            resizer.setPointerCapture(ev.pointerId);
            ev.preventDefault();
        });

        resizer.addEventListener('pointermove', (ev) => {
            if (!dragging) return;
            const delta = startX - ev.clientX;
            applyInspectorWidth(startWidth + delta);
        });

        const stopDrag = () => {
            if (!dragging) return;
            dragging = false;
            resizer.classList.remove('dragging');
            const insp = workspace.querySelector('.emw-inspector');
            if (insp) {
                const finalW = applyInspectorWidth(insp.getBoundingClientRect().width);
                try { localStorage.setItem(INSPECTOR_WIDTH_KEY, String(finalW)); } catch (e) {}
            }
        };
        resizer.addEventListener('pointerup', stopDrag);
        resizer.addEventListener('pointercancel', stopDrag);
    }

    // 3. Real Modular Panel Manager (Show/Hide, Reorder, Drag-and-Drop, Reset)
    const layoutStorageKey = `emw_layout_${pageKey}`;
    const container = document.querySelector('[data-emw-panel-container]');
    const defaultOrder = container
        ? Array.from(container.querySelectorAll('[data-emw-module]')).map((el) => el.dataset.emwModule)
        : [];

    function readLayoutPrefs() {
        try {
            const raw = localStorage.getItem(layoutStorageKey);
            if (raw) {
                const parsed = JSON.parse(raw);
                if (parsed && Array.isArray(parsed.order)) return parsed;
            }
        } catch (e) {}
        return { order: [...defaultOrder], hidden: [] };
    }

    function saveLayoutPrefs(prefs) {
        try { localStorage.setItem(layoutStorageKey, JSON.stringify(prefs)); } catch (e) {}
    }

    function applyPanelLayout() {
        if (!container) return;
        const prefs = readLayoutPrefs();
        const hiddenSet = new Set(prefs.hidden || []);
        const modules = new Map();
        Array.from(container.querySelectorAll('[data-emw-module]')).forEach((el) => {
            modules.set(el.dataset.emwModule, el);
        });
        const orderedKeys = [...prefs.order.filter((k) => modules.has(k))];
        defaultOrder.forEach((k) => {
            if (!orderedKeys.includes(k)) orderedKeys.push(k);
        });
        orderedKeys.forEach((k) => {
            const el = modules.get(k);
            if (!el) return;
            el.classList.toggle('emw-module-hidden', hiddenSet.has(k));
            el.style.display = hiddenSet.has(k) ? 'none' : '';
            container.appendChild(el);
        });
    }
    applyPanelLayout();

    // 4. Customize Workspace Drawer
    const customOpenBtn = document.getElementById('emw-customize-btn');
    const customDrawer = document.getElementById('emw-customize-drawer');
    const customCloseBtn = document.getElementById('emw-customize-close');
    const accentSelect = document.getElementById('emw-accent-select');
    const densitySelect = document.getElementById('emw-density-select');
    const moduleListEl = document.getElementById('emw-module-config-list');
    const resetLayoutBtn = document.getElementById('emw-reset-layout-btn');

    function renderModuleConfigList() {
        if (!moduleListEl || !container) return;
        const prefs = readLayoutPrefs();
        const hiddenSet = new Set(prefs.hidden || []);
        const ordered = [
            ...prefs.order.filter((k) => defaultOrder.includes(k)),
            ...defaultOrder.filter((k) => !prefs.order.includes(k)),
        ];
        moduleListEl.innerHTML = '';
        ordered.forEach((key, idx) => {
            const el = container.querySelector(`[data-emw-module="${key}"]`);
            if (!el) return;
            const label = el.dataset.emwLabel || key;
            const row = document.createElement('div');
            row.className = 'emw-mod-row';
            row.draggable = true;
            row.dataset.modKey = key;

            const checked = !hiddenSet.has(key);
            row.innerHTML = `
                <label style="display:flex; align-items:center; gap:8px; cursor:pointer; font-size:12px;">
                    <i class="fa-solid fa-grip-vertical" style="color:var(--emw-ink-muted); cursor:grab;" aria-hidden="true"></i>
                    <input type="checkbox" ${checked ? 'checked' : ''} data-mod-vis="${key}">
                    <span>${label}</span>
                </label>
                <div style="display:flex; gap:4px;">
                    <button type="button" class="emw-btn emw-btn-icon" data-mod-up="${key}" ${idx === 0 ? 'disabled' : ''} title="Move Up"><i class="fa-solid fa-chevron-up"></i></button>
                    <button type="button" class="emw-btn emw-btn-icon" data-mod-down="${key}" ${idx === ordered.length - 1 ? 'disabled' : ''} title="Move Down"><i class="fa-solid fa-chevron-down"></i></button>
                </div>
            `;

            row.querySelector('[data-mod-vis]').addEventListener('change', (ev) => {
                const p = readLayoutPrefs();
                const set = new Set(p.hidden || []);
                if (ev.target.checked) set.delete(key);
                else set.add(key);
                p.hidden = Array.from(set);
                saveLayoutPrefs(p);
                applyPanelLayout();
            });

            row.querySelector('[data-mod-up]').addEventListener('click', () => {
                if (idx <= 0) return;
                const p = readLayoutPrefs();
                const arr = [...ordered];
                [arr[idx - 1], arr[idx]] = [arr[idx], arr[idx - 1]];
                p.order = arr;
                saveLayoutPrefs(p);
                applyPanelLayout();
                renderModuleConfigList();
            });

            row.querySelector('[data-mod-down]').addEventListener('click', () => {
                if (idx >= ordered.length - 1) return;
                const p = readLayoutPrefs();
                const arr = [...ordered];
                [arr[idx], arr[idx + 1]] = [arr[idx + 1], arr[idx]];
                p.order = arr;
                saveLayoutPrefs(p);
                applyPanelLayout();
                renderModuleConfigList();
            });

            row.addEventListener('dragstart', (ev) => {
                row.classList.add('dragging');
                ev.dataTransfer.setData('text/plain', key);
            });
            row.addEventListener('dragend', () => row.classList.remove('dragging'));
            row.addEventListener('dragover', (ev) => ev.preventDefault());
            row.addEventListener('drop', (ev) => {
                ev.preventDefault();
                const fromKey = ev.dataTransfer.getData('text/plain');
                if (!fromKey || fromKey === key) return;
                const arr = [...ordered];
                const fromIdx = arr.indexOf(fromKey);
                const toIdx = arr.indexOf(key);
                if (fromIdx === -1 || toIdx === -1) return;
                arr.splice(fromIdx, 1);
                arr.splice(toIdx, 0, fromKey);
                const p = readLayoutPrefs();
                p.order = arr;
                saveLayoutPrefs(p);
                applyPanelLayout();
                renderModuleConfigList();
            });

            moduleListEl.appendChild(row);
        });
    }

    function openCustomizeDrawer() {
        if (!customDrawer) return;
        if (accentSelect) accentSelect.value = document.documentElement.getAttribute('data-emw-accent') || 'gold';
        if (densitySelect) densitySelect.value = document.documentElement.getAttribute('data-emw-density') || 'comfortable';
        renderModuleConfigList();
        customDrawer.classList.remove('hidden');
    }

    function closeCustomizeDrawer() {
        if (customDrawer) customDrawer.classList.add('hidden');
    }

    if (customOpenBtn) customOpenBtn.addEventListener('click', openCustomizeDrawer);
    if (customCloseBtn) customCloseBtn.addEventListener('click', closeCustomizeDrawer);
    if (customDrawer) {
        customDrawer.addEventListener('click', (ev) => {
            if (ev.target === customDrawer) closeCustomizeDrawer();
        });
    }

    if (accentSelect) {
        accentSelect.addEventListener('change', () => {
            const val = accentSelect.value || 'gold';
            document.documentElement.setAttribute('data-emw-accent', val);
            try { localStorage.setItem(ACCENT_KEY, val); } catch (e) {}
        });
    }
    if (densitySelect) {
        densitySelect.addEventListener('change', () => {
            const val = densitySelect.value || 'comfortable';
            document.documentElement.setAttribute('data-emw-density', val);
            try { localStorage.setItem(DENSITY_KEY, val); } catch (e) {}
        });
    }
    if (resetLayoutBtn) {
        resetLayoutBtn.addEventListener('click', () => {
            try {
                localStorage.removeItem(layoutStorageKey);
                localStorage.removeItem(INSPECTOR_WIDTH_KEY);
                localStorage.removeItem(`${INSPECTOR_OPEN_KEY}_${pageKey}`);
                localStorage.setItem(ACCENT_KEY, 'gold');
                localStorage.setItem(DENSITY_KEY, 'comfortable');
                localStorage.setItem(RAIL_COLLAPSED_KEY, '0');
            } catch (e) {}
            document.documentElement.setAttribute('data-emw-accent', 'gold');
            document.documentElement.setAttribute('data-emw-density', 'comfortable');
            document.documentElement.style.setProperty('--emw-inspector-width', '360px');
            if (workspace) workspace.classList.remove('inspector-hidden');
            if (shell) shell.classList.remove('rail-collapsed');
            if (accentSelect) accentSelect.value = 'gold';
            if (densitySelect) densitySelect.value = 'comfortable';
            applyPanelLayout();
            renderModuleConfigList();
            updateInspectorBtnLabel();
        });
    }

    // 5. Real Command Palette (Ctrl+K / Cmd+K)
    const cmdkBtn = document.getElementById('emw-cmdk-btn');
    const cmdkModal = document.getElementById('emw-cmdk-modal');
    const cmdkInput = document.getElementById('emw-cmdk-input');
    const cmdkList = document.getElementById('emw-cmdk-list');

    const staticCommands = [
        { title: 'Assistant Workspace', group: 'Navigate', icon: 'fa-sparkles', run: () => { window.location.href = '/'; } },
        { title: 'Study Room & Focus Timer', group: 'Study Space', icon: 'fa-stopwatch', run: () => navStudy('focus') },
        { title: 'Subjects & Syllabus', group: 'Study Space', icon: 'fa-book', run: () => navStudy('subjects') },
        { title: 'Goals & Academic Tree', group: 'Study Space', icon: 'fa-sitemap', run: () => navStudy('academic') },
        { title: 'Tasks Board', group: 'Study Space', icon: 'fa-list-check', run: () => navStudy('tasks') },
        { title: 'Planner & Google Calendar', group: 'Study Space', icon: 'fa-calendar-days', run: () => navStudy('planner') },
        { title: 'Notes & Revision Journal', group: 'Study Space', icon: 'fa-pen-nib', run: () => navStudy('notes') },
        { title: 'Flashcards (FSRS)', group: 'Study Space', icon: 'fa-layer-group', run: () => navStudy('flashcards') },
        { title: 'Assessments & Mock Tests', group: 'Study Space', icon: 'fa-file-circle-check', run: () => navStudy('assessments') },
        { title: 'Knowledge Library', group: 'Study Space', icon: 'fa-folder-open', run: () => navStudy('library') },
        { title: 'YouTube Learning Videos', group: 'Study Space', icon: 'fa-brands fa-youtube', run: () => navStudy('videos') },
        { title: 'AI Study Mentor', group: 'Study Space', icon: 'fa-graduation-cap', run: () => navStudy('mentor') },
        { title: 'Study Analytics & Streaks', group: 'Study Space', icon: 'fa-chart-line', run: () => navStudy('analytics') },
        { title: 'Customize Workspace & Theme', group: 'Workspace', icon: 'fa-sliders', run: () => openCustomizeDrawer() },
    ];

    function navStudy(tab) {
        if (typeof onNavigateStudyTab === 'function') {
            onNavigateStudyTab(tab);
        } else {
            window.location.href = `/study?tab=${encodeURIComponent(tab)}`;
        }
    }

    let dynamicCommands = [];
    async function loadDynamicCommands() {
        try {
            const [dashResp, ytResp] = await Promise.all([
                fetch('/api/dashboard/unified', { credentials: 'same-origin' }),
                fetch('/api/study/youtube', { credentials: 'same-origin' }),
            ]);
            const items = [];
            if (dashResp.ok) {
                const dash = await dashResp.json();
                (dash.academic?.active_goals || []).forEach((g) => {
                    items.push({ title: `Goal: ${g.title}`, group: 'Goals', icon: 'fa-bullseye', run: () => navStudy('academic') });
                });
                (dash.planner?.pending_tasks || []).forEach((t) => {
                    items.push({ title: `Task: ${t.title}`, group: 'Tasks', icon: 'fa-check', run: () => navStudy('tasks') });
                });
                (dash.knowledge?.recent_documents || []).forEach((d) => {
                    items.push({ title: `Doc: ${d.title}`, group: 'Library', icon: 'fa-file-lines', run: () => navStudy('library') });
                });
                (dash.calendar?.today_events || []).forEach((ev) => {
                    items.push({ title: `Event: ${ev.title}`, group: 'Calendar', icon: 'fa-calendar-check', run: () => navStudy('planner') });
                });
            }
            if (ytResp.ok) {
                const yt = await ytResp.json();
                (yt.videos || []).slice(0, 8).forEach((v) => {
                    items.push({ title: `Video: ${v.title}`, group: 'YouTube', icon: 'fa-play', run: () => navStudy('videos') });
                });
            }
            dynamicCommands = items;
            renderCmdkList();
        } catch (e) {}
    }

    let cmdkSelectedIdx = 0;

    function renderCmdkList() {
        if (!cmdkList) return;
        const q = (cmdkInput ? cmdkInput.value : '').trim().toLowerCase();
        const all = [...staticCommands, ...dynamicCommands].filter(
            (c) => !q || c.title.toLowerCase().includes(q) || c.group.toLowerCase().includes(q)
        ).slice(0, 14);
        if (cmdkSelectedIdx >= all.length) cmdkSelectedIdx = 0;
        cmdkList.innerHTML = '';
        if (!all.length) {
            cmdkList.innerHTML = '<div style="padding:18px; text-align:center; color:var(--emw-ink-muted); font-size:12px;">No matching commands or items.</div>';
            return;
        }
        all.forEach((cmd, idx) => {
            const btn = document.createElement('button');
            btn.type = 'button';
            btn.className = 'emw-cmdk-item' + (idx === cmdkSelectedIdx ? ' selected' : '');
            btn.innerHTML = `
                <span style="display:flex; align-items:center; gap:9px; min-width:0;">
                    <i class="fa-solid ${cmd.icon}" style="color:var(--emw-accent); width:16px; text-align:center;"></i>
                    <span style="overflow:hidden; text-overflow:ellipsis; white-space:nowrap;">${cmd.title}</span>
                </span>
                <span class="emw-badge">${cmd.group}</span>
            `;
            btn.addEventListener('click', () => {
                closeCmdk();
                cmd.run();
            });
            cmdkList.appendChild(btn);
        });
    }

    function openCmdk() {
        if (!cmdkModal) return;
        cmdkSelectedIdx = 0;
        cmdkModal.classList.remove('hidden');
        if (cmdkInput) {
            cmdkInput.value = '';
            cmdkInput.focus();
        }
        renderCmdkList();
        loadDynamicCommands();
    }

    function closeCmdk() {
        if (cmdkModal) cmdkModal.classList.add('hidden');
    }

    if (cmdkBtn) cmdkBtn.addEventListener('click', openCmdk);
    if (cmdkInput) {
        cmdkInput.addEventListener('input', () => {
            cmdkSelectedIdx = 0;
            renderCmdkList();
        });
        cmdkInput.addEventListener('keydown', (ev) => {
            const items = cmdkList ? Array.from(cmdkList.querySelectorAll('.emw-cmdk-item')) : [];
            if (!items.length) return;
            if (ev.key === 'ArrowDown') {
                ev.preventDefault();
                cmdkSelectedIdx = (cmdkSelectedIdx + 1) % items.length;
                renderCmdkList();
            } else if (ev.key === 'ArrowUp') {
                ev.preventDefault();
                cmdkSelectedIdx = (cmdkSelectedIdx - 1 + items.length) % items.length;
                renderCmdkList();
            } else if (ev.key === 'Enter') {
                ev.preventDefault();
                const sel = items[cmdkSelectedIdx] || items[0];
                if (sel) sel.click();
            }
        });
    }
    if (cmdkModal) {
        cmdkModal.addEventListener('click', (ev) => {
            if (ev.target === cmdkModal) closeCmdk();
        });
    }

    document.addEventListener('keydown', (ev) => {
        if ((ev.ctrlKey || ev.metaKey) && ev.key.toLowerCase() === 'k') {
            ev.preventDefault();
            if (cmdkModal && cmdkModal.classList.contains('hidden')) openCmdk();
            else closeCmdk();
        } else if (ev.key === 'Escape') {
            closeCmdk();
            closeCustomizeDrawer();
            setMobileRail(false);
        }
    });

    return {
        openCustomizeDrawer,
        openCmdk,
        setMobileRail,
        applyPanelLayout,
    };
}
