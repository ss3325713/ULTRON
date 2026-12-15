/* ULTRON Study Space Bootstrap, WebSocket Sync & Keyboard Coordinator */

import { apiRequest, loadCachedDashboard, saveCachedDashboard } from './api.js';
import { initWorkspaceShell } from '../workspace_shell.js';
import { initFullscreenController } from './fullscreen.js';
import { initBackgroundController } from './backgrounds.js';
import { initAmbientController } from './ambient.js';
import { initTimersController } from './timers.js';
import { initSubjectsTopicsController } from './subjects_topics.js';
import { initTasksPlannerController } from './tasks_planner.js';
import { initJournalNotesController } from './journal_notes.js';
import { initFlashcardsController } from './flashcards.js';
import { initAnalyticsController } from './analytics.js';
import { initMentorController } from './mentor.js';
import { initAcademicController } from './academic.js';
import { initAssessmentsController } from './assessments.js';
import { initKnowledgeController } from './knowledge.js';
import { initCalendarController } from './calendar.js';
import { initYouTubeController } from './youtube.js';

const DESK_TAB_KEY = 'ultron_study_desk_tab';

let ws = null;
let wsReconnectDelay = 1500;
let wsReconnectTimer = null;

function setSocketStatus(mode) {
    const dot = document.getElementById('study-ws-dot');
    const lbl = document.getElementById('study-ws-label');
    if (dot) {
        dot.className = 'status-dot' + (mode === 'offline' ? ' offline' : mode === 'reconnecting' ? ' reconnecting' : '');
    }
    if (lbl) {
        lbl.textContent = mode === 'online' ? 'Online' : mode === 'offline' ? 'Offline' : 'Reconnecting...';
    }
}

function updateOverviewHUD(overview) {
    if (!overview) return;
    const mergedEl = document.getElementById('today-merged-text');
    const goalEl = document.getElementById('today-goal-text');
    const fillEl = document.getElementById('today-goal-fill');
    const streakEl = document.getElementById('streak-days-text');

    if (mergedEl) mergedEl.textContent = Number(overview.today_merged_minutes || 0).toFixed(1);
    if (goalEl) goalEl.textContent = String(overview.daily_goal_minutes || 120);
    if (fillEl) fillEl.style.width = `${Math.min(100, Number(overview.today_goal_progress_pct || 0))}%`;
    if (streakEl && overview.streak) {
        streakEl.textContent = `${overview.streak.current_streak_days || 0}d streak`;
    }
}

document.addEventListener('DOMContentLoaded', async () => {
    const fullscreenCtrl = initFullscreenController();
    const bgCtrl = initBackgroundController();
    const ambientCtrl = initAmbientController();
    const deskTabBtns = Array.from(document.querySelectorAll('[data-desk-tab]'));
    const deskPaneNames = ['focus', 'subjects', 'tasks', 'planner', 'journal', 'notes', 'flashcards', 'analytics', 'mentor', 'academic', 'assessments', 'library', 'videos'];
    const tabLabels = {
        focus: 'Focus Sanctuary',
        subjects: 'Subjects & Syllabus',
        tasks: 'Tasks Board',
        planner: 'Planner & Google Calendar',
        notes: 'Notes & Revision Journal',
        flashcards: 'Flashcards (FSRS)',
        analytics: 'Analytics & Streaks',
        mentor: 'AI Study Mentor',
        academic: 'Goals & Academic Tree',
        assessments: 'Assessments & Exams',
        library: 'Knowledge Library',
        videos: 'YouTube Learning',
    };
    const urlTab = new URLSearchParams(window.location.search).get('tab') || (window.location.hash ? window.location.hash.replace(/^#/, '') : '');
    let activeDeskTab = (urlTab && deskPaneNames.includes(urlTab)) ? urlTab : (localStorage.getItem(DESK_TAB_KEY) || 'focus');
    if (!deskPaneNames.includes(activeDeskTab)) activeDeskTab = 'focus';
    let shellCtrl = null;

    let subjectsCtrl = null;
    let tasksPlannerCtrl = null;
    let journalNotesCtrl = null;
    let flashcardsCtrl = null;
    let analyticsCtrl = null;
    let mentorCtrl = null;
    let academicCtrl = null;
    let assessmentsCtrl = null;
    let knowledgeCtrl = null;
    let calendarCtrl = null;
    let youtubeCtrl = null;

    function switchNotesSubtab(sub) {
        const target = sub === 'journal' ? 'journal' : 'cornell';
        document.querySelectorAll('[data-notes-subtab]').forEach((b) => {
            b.classList.toggle('active', b.dataset.notesSubtab === target);
        });
        const cornellPane = document.getElementById('subpane-cornell');
        const journalPane = document.getElementById('subpane-journal');
        if (cornellPane) cornellPane.classList.toggle('hidden', target !== 'cornell');
        if (journalPane) journalPane.classList.toggle('hidden', target !== 'journal');
    }

    document.querySelectorAll('[data-notes-subtab]').forEach((btn) => {
        btn.addEventListener('click', () => switchNotesSubtab(btn.dataset.notesSubtab));
    });

    function switchDeskTab(name) {
        let targetName = name;
        if (name === 'journal') {
            targetName = 'notes';
            switchNotesSubtab('journal');
        } else if (name === 'notes') {
            switchNotesSubtab('cornell');
        }
        if (!deskPaneNames.includes(targetName)) return;
        activeDeskTab = targetName;
        try { localStorage.setItem(DESK_TAB_KEY, activeDeskTab); } catch (e) {}
        deskTabBtns.forEach((b) => {
            const on = b.dataset.deskTab === activeDeskTab;
            b.classList.toggle('active', on);
            b.setAttribute('aria-selected', String(on));
        });
        deskPaneNames.forEach((p) => {
            const pane = document.getElementById(`desk-pane-${p}`);
            if (pane) pane.classList.toggle('hidden', p !== activeDeskTab);
        });
        const pageTitleEl = document.getElementById('emw-study-page-title');
        if (pageTitleEl) pageTitleEl.textContent = tabLabels[activeDeskTab] || 'Study Sanctuary';
        if (shellCtrl) shellCtrl.setMobileRail(false);
        if (activeDeskTab === 'mentor' && mentorCtrl) {
            mentorCtrl.syncContextBanner();
        }
        if (activeDeskTab === 'academic' && academicCtrl) {
            academicCtrl.refresh();
        }
        if (activeDeskTab === 'assessments' && assessmentsCtrl) {
            assessmentsCtrl.refresh();
            assessmentsCtrl.refreshNodeOptions();
        }
        if (activeDeskTab === 'library' && knowledgeCtrl) {
            knowledgeCtrl.refresh();
        }
        if (activeDeskTab === 'planner' && calendarCtrl) {
            calendarCtrl.refresh();
        }
        if (activeDeskTab === 'notes' && journalNotesCtrl && journalNotesCtrl.refresh) {
            journalNotesCtrl.refresh();
        }
        if (activeDeskTab === 'analytics' && analyticsCtrl) {
            analyticsCtrl.refresh();
        }
        if (youtubeCtrl) {
            youtubeCtrl.onTabChanged(activeDeskTab);
            if (activeDeskTab === 'videos') {
                youtubeCtrl.refresh();
                youtubeCtrl.refreshSelectors();
            }
        }
    }
    deskTabBtns.forEach((btn) => btn.addEventListener('click', () => switchDeskTab(btn.dataset.deskTab)));
    shellCtrl = initWorkspaceShell({ pageKey: 'study', onNavigateStudyTab: switchDeskTab });
    switchDeskTab(activeDeskTab);

    const clockSrc = document.getElementById('study-clock-display');
    const miniClock = document.getElementById('emw-mini-clock');
    if (clockSrc && miniClock) {
        const syncMiniClock = () => { miniClock.textContent = clockSrc.textContent; };
        syncMiniClock();
        new MutationObserver(syncMiniClock).observe(clockSrc, { childList: true, characterData: true, subtree: true });
        miniClock.addEventListener('click', () => switchDeskTab('focus'));
    }

    const timerCtrl = initTimersController({
        onSessionCommitted: () => refreshDashboard(),
    });

    const handleFocusSelect = (ctx) => {
        timerCtrl.setTimerContext(ctx);
        if (mentorCtrl) mentorCtrl.syncContextBanner();
        switchDeskTab('focus');
        const stage = document.getElementById('focus-room-stage');
        if (stage) stage.scrollIntoView({ behavior: 'smooth', block: 'start' });
    };

    subjectsCtrl = initSubjectsTopicsController({
        onFocusSelect: handleFocusSelect,
        onCatalogChanged: () => {
            if (tasksPlannerCtrl) tasksPlannerCtrl.refreshSelectors();
            if (journalNotesCtrl) journalNotesCtrl.refreshSelectors();
            if (analyticsCtrl) analyticsCtrl.rerenderSubjects();
            if (knowledgeCtrl) knowledgeCtrl.refreshSelectors();
            if (youtubeCtrl) youtubeCtrl.refreshSelectors();
        },
    });
    tasksPlannerCtrl = initTasksPlannerController({
        getSubjects: () => (subjectsCtrl ? subjectsCtrl.getSubjects() : []),
        onFocusSelect: handleFocusSelect,
    });
    journalNotesCtrl = initJournalNotesController({
        getSubjects: () => (subjectsCtrl ? subjectsCtrl.getSubjects() : []),
        onSessionLogged: () => refreshDashboard(),
        onJournalChanged: () => {
            if (analyticsCtrl) analyticsCtrl.refresh();
        },
        switchDeskTab,
    });
    flashcardsCtrl = initFlashcardsController();
    analyticsCtrl = initAnalyticsController({
        onGoalUpdated: (ov) => updateOverviewHUD(ov),
        getSubjects: () => (subjectsCtrl ? subjectsCtrl.getSubjects() : []),
    });
    mentorCtrl = initMentorController({
        getTimerContext: () => timerCtrl.getTimerContext(),
        applyTimers: (t) => timerCtrl.applyServerTimers(t),
        onFocusSelect: handleFocusSelect,
        onNavigateTab: switchDeskTab,
    });
    academicCtrl = initAcademicController();
    assessmentsCtrl = initAssessmentsController();
    knowledgeCtrl = initKnowledgeController({
        getSubjects: () => (subjectsCtrl ? subjectsCtrl.getSubjects() : []),
        getTopics: () => (subjectsCtrl ? subjectsCtrl.getTopics() : []),
    });
    calendarCtrl = initCalendarController({
        onCalendarChanged: () => {
            if (tasksPlannerCtrl) tasksPlannerCtrl.refreshPlanner();
        },
    });
    youtubeCtrl = initYouTubeController({
        onQuizGenerated: () => {
            if (assessmentsCtrl) assessmentsCtrl.refresh();
        },
        onFlashcardsGenerated: () => {
            if (flashcardsCtrl) flashcardsCtrl.refreshFlashcards();
        },
        onLibraryChanged: () => {
            if (knowledgeCtrl) knowledgeCtrl.refresh();
            if (academicCtrl) academicCtrl.refresh();
        },
        onNotesChanged: () => {
            if (journalNotesCtrl && journalNotesCtrl.refresh) journalNotesCtrl.refresh();
        },
        switchDeskTab,
    });
    youtubeCtrl.onTabChanged(activeDeskTab);
    window.__ultronOpenVideo = (id, ts = null) => {
        switchDeskTab('videos');
        if (youtubeCtrl && youtubeCtrl.openVideo) youtubeCtrl.openVideo(id, ts);
    };

    async function refreshDashboard() {
        try {
            const dash = await apiRequest('/api/study/dashboard');
            saveCachedDashboard(dash);
            timerCtrl.applyServerTimers(dash.timers);
            bgCtrl.loadData(dash.backgrounds, dash.preferences);
            ambientCtrl.applySavedState(dash.preferences);
            if (youtubeCtrl && youtubeCtrl.applyPrefs) youtubeCtrl.applyPrefs(dash.preferences);
            updateOverviewHUD(dash.overview);
            if (subjectsCtrl) subjectsCtrl.loadData(dash.subjects, dash.topics);
            if (knowledgeCtrl) knowledgeCtrl.refreshSelectors();
            if (tasksPlannerCtrl) {
                tasksPlannerCtrl.loadData(dash.tasks, dash.planner_today);
                await tasksPlannerCtrl.refreshPlanner();
            }
            if (journalNotesCtrl) {
                await journalNotesCtrl.loadData(dash.recent_sessions, dash.journal_recent);
            }
            if (flashcardsCtrl) {
                flashcardsCtrl.updateDueBadge(dash.due_flashcards_count);
                await flashcardsCtrl.refreshFlashcards();
            }
            if (analyticsCtrl) await analyticsCtrl.applyOverview(dash.overview, { preserveRange: true });
            if (mentorCtrl) mentorCtrl.refreshContext().catch(() => {});
        } catch (err) {
            const cached = loadCachedDashboard();
            if (cached) {
                bgCtrl.loadData(cached.backgrounds, cached.preferences);
                ambientCtrl.applySavedState(cached.preferences);
                updateOverviewHUD(cached.overview);
                if (subjectsCtrl) subjectsCtrl.loadData(cached.subjects, cached.topics);
                if (tasksPlannerCtrl) tasksPlannerCtrl.loadData(cached.tasks, cached.planner_today);
                if (analyticsCtrl && cached.overview) analyticsCtrl.applyOverview(cached.overview);
            }
            if (mentorCtrl) mentorCtrl.refreshContext().catch(() => {});
        }
    }

    function connectWebSocket() {
        if (wsReconnectTimer) { clearTimeout(wsReconnectTimer); wsReconnectTimer = null; }
        if (navigator && navigator.onLine === false) {
            setSocketStatus('offline');
            return;
        }
        if (ws && (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING)) return;

        const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
        ws = new WebSocket(`${proto}//${window.location.host}/ws`);

        ws.onopen = () => {
            wsReconnectDelay = 1500;
            setSocketStatus('online');
            apiRequest('/api/study/timers').then(timerCtrl.applyServerTimers).catch(() => {});
        };
        ws.onclose = (ev) => {
            if (ev && ev.code === 1008) {
                setSocketStatus('offline');
                return;
            }
            setSocketStatus(navigator && navigator.onLine === false ? 'offline' : 'reconnecting');
            wsReconnectTimer = setTimeout(connectWebSocket, wsReconnectDelay);
            wsReconnectDelay = Math.min(15000, Math.round(wsReconnectDelay * 1.6));
        };
        ws.onerror = () => { try { ws.close(); } catch (e) {} };
        ws.onmessage = (event) => {
            try {
                const msg = JSON.parse(event.data);
                if (msg.type === 'study_timer_update' && msg.timers) {
                    timerCtrl.applyServerTimers(msg.timers);
                } else if (msg.type === 'study_phase_complete') {
                    if (msg.timers) timerCtrl.applyServerTimers(msg.timers);
                    timerCtrl.onPhaseComplete(msg.event);
                } else if (msg.type === 'conversation_changed' && msg.surface === 'study' && mentorCtrl) {
                    mentorCtrl.refreshConversationEvent(msg.conversation_id).catch(() => {});
                } else if (msg.surface === 'calendar' && calendarCtrl) {
                    calendarCtrl.refresh();
                } else if (msg.surface === 'youtube' && youtubeCtrl) {
                    youtubeCtrl.refresh();
                    if (journalNotesCtrl && journalNotesCtrl.refresh) journalNotesCtrl.refresh();
                    if (analyticsCtrl && activeDeskTab === 'analytics') analyticsCtrl.refresh();
                } else if (msg.type === 'flashcards_updated' && flashcardsCtrl) {
                    flashcardsCtrl.refreshFlashcards();
                }
            } catch (e) {}
        };
    }

    const scrollDeskBtn = document.getElementById('scroll-desk-btn');
    if (scrollDeskBtn) {
        scrollDeskBtn.addEventListener('click', () => {
            const target = document.getElementById('study-desk-section');
            if (target) target.scrollIntoView({ behavior: 'smooth' });
        });
    }

    const scrollBtn = document.getElementById('scroll-custom-btn');
    if (scrollBtn) {
        scrollBtn.addEventListener('click', () => {
            const target = document.getElementById('atmosphere-panels');
            if (target) target.scrollIntoView({ behavior: 'smooth' });
        });
    }

    document.addEventListener('keydown', (ev) => {
        const confirmOpen = document.getElementById('study-confirm-modal') && !document.getElementById('study-confirm-modal').classList.contains('hidden');
        if (confirmOpen) return;
        const tag = (ev.target && ev.target.tagName) ? ev.target.tagName.toLowerCase() : '';
        const isTyping = tag === 'input' || tag === 'textarea' || tag === 'select' || (ev.target && ev.target.isContentEditable);
        const isFocusedControl = tag === 'button' || tag === 'a';
        if (!isTyping && !isFocusedControl && (ev.code === 'Space' || ev.key === ' ') && !ev.ctrlKey && !ev.metaKey && !ev.altKey) {
            ev.preventDefault();
            timerCtrl.handlePrimaryAction();
        }
    });

    window.addEventListener('online', () => {
        connectWebSocket();
        refreshDashboard();
    });
    window.addEventListener('offline', () => setSocketStatus('offline'));

    // Expose safe read-only debug hooks for automated E2E inspection without globals clutter
    window.__ultronStudy = { fullscreenCtrl, timerCtrl, bgCtrl, analyticsCtrl, mentorCtrl, academicCtrl, assessmentsCtrl, knowledgeCtrl, switchDeskTab };

    await refreshDashboard();
    connectWebSocket();
});
