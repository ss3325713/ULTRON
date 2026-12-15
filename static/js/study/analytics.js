/* Phase 5: Analytics, Streaks, Daily Goal & Achievements Controller (Zero External Libraries) */

import { apiRequest, showToast } from './api.js';
import { addDaysYmd, escapeHtml, formatShortDate, renderEmptyState, todayYmd } from './ui_shared.js';

function sanitizeHexColor(raw) {
    const val = String(raw || '').trim();
    return /^#[0-9a-fA-F]{3,8}$/.test(val) ? val : '#d99b43';
}

function formatMinutesCompact(mins) {
    const val = Math.max(0, Number(mins) || 0);
    if (val >= 60) {
        const h = Math.floor(val / 60);
        const m = Math.round(val % 60);
        return m > 0 ? `${h}h ${m}m` : `${h}h`;
    }
    return `${val.toFixed(val >= 10 || val % 1 === 0 ? 0 : 1)}m`;
}

function formatNumberTrim(val) {
    const n = Number(val) || 0;
    return Number.isInteger(n) ? String(n) : n.toFixed(1);
}

export function initAnalyticsController({ onGoalUpdated, getSubjects } = {}) {
    let activeDays = 30;
    let currentOverview = null;

    const rangeBtns = Array.from(document.querySelectorAll('[data-analytics-days]'));
    const goalForm = document.getElementById('goal-update-form');
    const goalInputEl = document.getElementById('goal-target-input');
    const goalSaveBtn = document.getElementById('goal-save-btn');
    const kpiGridEl = document.getElementById('analytics-kpi-grid');
    const dailyChartEl = document.getElementById('analytics-daily-chart');
    const chartMetaEl = document.getElementById('analytics-chart-meta');
    const consistencyGridEl = document.getElementById('analytics-consistency-grid');
    const subjectsListEl = document.getElementById('analytics-subjects-list');
    const achievementsListEl = document.getElementById('analytics-achievements-list');
    const achievementsBadgeEl = document.getElementById('analytics-achievements-badge');

    function syncRangeButtons() {
        rangeBtns.forEach((btn) => {
            const d = parseInt(btn.dataset.analyticsDays || '30', 10);
            const isActive = d === activeDays;
            btn.classList.toggle('active', isActive);
            btn.setAttribute('aria-pressed', String(isActive));
        });
    }

    function buildDaySeries(overview) {
        const endDay = overview.today_day_key || todayYmd();
        if (Array.isArray(overview.calendar_days) && overview.calendar_days.length > 0) {
            return overview.calendar_days.map((row) => {
                const dk = String(row.day_key || '');
                return {
                    dayKey: dk,
                    label: formatShortDate(dk),
                    merged: Number(row.merged_active_minutes || 0),
                    countdown: Number(row.countdown_minutes || 0),
                    stopwatch: Number(row.stopwatch_minutes || 0),
                    sessions: Number(row.sessions_count || 0),
                    pomodoros: Number(row.pomodoros_count || 0),
                    goalMet: Boolean(row.goal_met),
                    isToday: dk === endDay,
                };
            });
        }

        // Offline cache fallback if calendar_days is absent
        const rangeDays = Number(overview.range_days || activeDays || 30);
        const rollupMap = new Map();
        (overview.rollups || []).forEach((r) => {
            if (r && r.day_key) rollupMap.set(String(r.day_key), r);
        });

        const series = [];
        for (let i = -(rangeDays - 1); i <= 0; i += 1) {
            const dk = addDaysYmd(endDay, i);
            const row = rollupMap.get(dk);
            series.push({
                dayKey: dk,
                label: formatShortDate(dk),
                merged: row ? Number(row.merged_active_minutes || 0) : 0,
                countdown: row ? Number(row.countdown_minutes || 0) : 0,
                stopwatch: row ? Number(row.stopwatch_minutes || 0) : 0,
                sessions: row ? Number(row.sessions_count || 0) : 0,
                pomodoros: row ? Number(row.pomodoros_count || 0) : 0,
                goalMet: row ? Boolean(row.goal_met) : false,
                isToday: dk === endDay,
            });
        }
        return series;
    }

    function computeWeeklyMomentum(overview) {
        const ws = overview.weekly_summary || {};
        const curr7 = Number(ws.current_7d_minutes || 0);
        const prev7 = Number(ws.previous_7d_minutes || 0);
        const delta = Number(ws.delta_minutes ?? (curr7 - prev7));

        let deltaLabel = '0m';
        let toneClass = delta > 0 ? 'is-positive' : delta < 0 ? 'is-negative' : 'is-neutral';
        let subText = (curr7 === 0 && prev7 === 0)
            ? 'Complete sessions to build 7d trend'
            : `7d: ${curr7.toFixed(0)}m vs prior ${prev7.toFixed(0)}m`;

        if (delta === 0) {
            deltaLabel = '0m';
            toneClass = 'is-neutral';
        } else if (prev7 > 0) {
            const pct = Math.round((delta / prev7) * 100);
            deltaLabel = pct === 0
                ? `${delta > 0 ? '+' : ''}${delta.toFixed(0)}m`
                : `${delta > 0 ? '+' : ''}${pct}%`;
        } else {
            deltaLabel = `${delta > 0 ? '+' : ''}${delta.toFixed(0)}m`;
        }

        return { deltaLabel, toneClass, subText };
    }

    function renderKpis(overview) {
        if (!kpiGridEl) return;
        const totals = overview.totals || {};
        const streak = overview.streak || {};
        const rangeDays = Number(overview.range_days || activeDays || 30);
        const merged = Number(totals.merged_active_minutes || 0);
        const countdown = Number(totals.countdown_minutes || 0);
        const stopwatch = Number(totals.stopwatch_minutes || 0);
        const splitTotal = countdown + stopwatch;
        const cdPct = splitTotal > 0 ? Math.round((countdown / splitTotal) * 100) : 0;
        const swPct = splitTotal > 0 ? Math.max(0, 100 - cdPct) : 0;
        const sessionsCount = Number(totals.sessions_count || 0);
        const pomodorosCount = Number(totals.pomodoros_count || 0);
        const curStreak = Number(streak.current_streak_days || 0);
        const bestStreak = Number(streak.best_streak_days || 0);
        const todayMerged = Number(overview.today_merged_minutes || 0);
        const dailyGoal = Number(overview.daily_goal_minutes || 120);
        const momentum = computeWeeklyMomentum(overview);

        kpiGridEl.innerHTML = `
            <div class="kpi-card">
                <div class="kpi-label">Merged Active (${rangeDays}d)</div>
                <div class="kpi-value">${escapeHtml(formatMinutesCompact(merged))}</div>
                <div class="kpi-sub">Today: ${todayMerged.toFixed(1)} / ${dailyGoal}m</div>
            </div>
            <div class="kpi-card">
                <div class="kpi-label">Countdown vs Stopwatch</div>
                <div class="kpi-value">${countdown.toFixed(0)}m <span class="kpi-sep">/</span> ${stopwatch.toFixed(0)}m</div>
                <div class="kpi-split-track" aria-hidden="true">
                    <span class="kpi-split-cd" style="width:${cdPct}%"></span>
                    <span class="kpi-split-sw" style="width:${swPct}%"></span>
                </div>
                <div class="kpi-sub">${splitTotal > 0 ? `${cdPct}% Countdown · ${swPct}% Stopwatch` : 'No timed blocks yet'}</div>
            </div>
            <div class="kpi-card">
                <div class="kpi-label">Completed Blocks</div>
                <div class="kpi-value">${sessionsCount} <span class="kpi-unit">sessions</span></div>
                <div class="kpi-sub">${pomodorosCount} Pomodoro work cycles</div>
            </div>
            <div class="kpi-card">
                <div class="kpi-label">Consistency Streak</div>
                <div class="kpi-value"><i class="fa-solid fa-fire kpi-fire" aria-hidden="true"></i> ${curStreak}d</div>
                <div class="kpi-sub">Best: ${bestStreak}d · ${overview.today_goal_met ? 'Today met' : 'In progress'}</div>
            </div>
            <div class="kpi-card">
                <div class="kpi-label">7d Momentum Delta</div>
                <div class="kpi-value kpi-delta ${escapeHtml(momentum.toneClass)}">${escapeHtml(momentum.deltaLabel)}</div>
                <div class="kpi-sub">${escapeHtml(momentum.subText)}</div>
            </div>
        `;
    }

    function renderDailyChart(overview) {
        if (!dailyChartEl) return;
        const series = buildDaySeries(overview);
        const dailyGoal = Math.max(10, Number(overview.daily_goal_minutes || 120));
        const hasStudyData = series.some((d) => d.merged > 0);
        const goalMetDays = overview.weekly_summary && overview.weekly_summary.goals_met_count !== undefined
            ? Number(overview.weekly_summary.goals_met_count)
            : series.filter((d) => d.goalMet).length;

        if (chartMetaEl) {
            chartMetaEl.textContent = `${goalMetDays}/${series.length} days met ${dailyGoal}m goal`;
        }

        if (!hasStudyData) {
            dailyChartEl.innerHTML = renderEmptyState(
                'fa-solid fa-chart-column',
                `No study activity logged in the last ${series.length} days`,
                'Complete a Focus Room timer or record a study session to illuminate your daily progress bars.'
            );
            return;
        }

        const vw = 540;
        const vh = 220;
        const padLeft = 44;
        const padRight = 14;
        const padTop = 20;
        const padBottom = 34;
        const plotW = vw - padLeft - padRight;
        const plotH = vh - padTop - padBottom;

        const maxObserved = series.reduce((mx, d) => Math.max(mx, d.merged), 0);
        const rawMax = Math.max(dailyGoal * 1.15, maxObserved * 1.12, 30);
        const maxY = Math.ceil(rawMax / 30) * 30;
        const yGoal = padTop + plotH - (dailyGoal / maxY) * plotH;

        const ticks = [0, Math.round(maxY / 2), maxY];
        const gridSvg = ticks.map((tick) => {
            const y = (padTop + plotH - (tick / maxY) * plotH).toFixed(1);
            return `
                <line x1="${padLeft}" y1="${y}" x2="${vw - padRight}" y2="${y}" stroke="rgba(239,230,213,0.1)" stroke-width="1" />
                <text x="${padLeft - 6}" y="${Number(y) + 4}" text-anchor="end" class="svg-axis-label">${tick}m</text>
            `;
        }).join('');

        const slotW = plotW / series.length;
        const barW = Math.max(6, Math.min(34, slotW * 0.64));
        const labelEvery = series.length <= 7 ? 1 : series.length <= 14 ? 2 : 5;

        const barsSvg = series.map((d, idx) => {
            const cx = padLeft + idx * slotW + slotW / 2;
            const bx = (cx - barW / 2).toFixed(2);
            const rawH = d.merged > 0 ? (d.merged / maxY) * plotH : 0;
            const bh = d.merged > 0 ? Math.max(3, rawH) : 0;
            const by = (padTop + plotH - bh).toFixed(2);
            const barClass = d.goalMet ? 'svg-bar-met' : 'svg-bar-brass';
            const statusTxt = d.goalMet ? 'Goal Met' : (d.merged > 0 ? 'Partial' : 'No study');
            const tooltip = `${d.label} (${d.dayKey}): ${d.merged.toFixed(1)}m merged · ${d.countdown.toFixed(0)}m Countdown, ${d.stopwatch.toFixed(0)}m Stopwatch · ${d.sessions} sessions · ${statusTxt}`;

            const showXLabel = idx === series.length - 1 || (idx % labelEvery === 0 && (series.length - 1 - idx) >= labelEvery);
            const xLabelSvg = showXLabel
                ? `<text x="${cx.toFixed(2)}" y="${vh - 10}" text-anchor="middle" class="svg-axis-label">${escapeHtml(d.label)}</text>`
                : '';

            const rectSvg = bh > 0
                ? `<rect x="${bx}" y="${by}" width="${barW.toFixed(2)}" height="${bh.toFixed(2)}" rx="3" class="${barClass}" />`
                : `<line x1="${bx}" y1="${padTop + plotH}" x2="${(Number(bx) + barW).toFixed(2)}" y2="${padTop + plotH}" stroke="rgba(239,230,213,0.18)" stroke-width="1.5" />`;

            return `
                <g class="svg-bar-group" tabindex="0" aria-label="${escapeHtml(tooltip)}">
                    <title>${escapeHtml(tooltip)}</title>
                    <rect x="${(padLeft + idx * slotW).toFixed(2)}" y="${padTop}" width="${slotW.toFixed(2)}" height="${plotH}" fill="transparent" />
                    ${rectSvg}
                    ${xLabelSvg}
                </g>
            `;
        }).join('');

        const goalLabelY = Math.max(padTop + 11, yGoal - 5).toFixed(1);
        const goalLineSvg = `
            <line x1="${padLeft}" y1="${yGoal.toFixed(1)}" x2="${vw - padRight}" y2="${yGoal.toFixed(1)}" class="svg-goal-line" />
            <text x="${vw - padRight}" y="${goalLabelY}" text-anchor="end" class="svg-goal-label">Goal ${dailyGoal}m</text>
        `;

        dailyChartEl.innerHTML = `
            <svg class="analytics-svg" viewBox="0 0 ${vw} ${vh}" role="img" aria-label="${escapeHtml(`Daily study minutes bar chart over ${series.length} days with ${dailyGoal} minute goal threshold`)}">
                ${gridSvg}
                ${barsSvg}
                ${goalLineSvg}
            </svg>
        `;
    }

    function renderConsistencyGrid(overview) {
        if (!consistencyGridEl) return;
        const series = buildDaySeries(overview);
        const dailyGoal = Math.max(10, Number(overview.daily_goal_minutes || 120));

        consistencyGridEl.innerHTML = series.map((d) => {
            const ratio = d.merged / dailyGoal;
            let lvl = 'level-0';
            if (d.goalMet || ratio >= 1) lvl = 'level-3';
            else if (ratio >= 0.5) lvl = 'level-2';
            else if (d.merged > 0) lvl = 'level-1';

            const dayNum = d.dayKey.slice(8, 10);
            const titleText = `${d.label}: ${d.merged.toFixed(1)} / ${dailyGoal}m (${d.goalMet ? 'Goal met' : d.merged > 0 ? 'Partial' : 'Rest / 0m'})`;
            return `
                <div class="consistency-tile ${lvl}${d.isToday ? ' is-today' : ''}" title="${escapeHtml(titleText)}" aria-label="${escapeHtml(titleText)}">
                    <span>${escapeHtml(dayNum)}</span>
                </div>
            `;
        }).join('');
    }

    function renderSubjectBreakdown(overview) {
        if (!subjectsListEl) return;
        const breakdown = Array.isArray(overview.subject_breakdown) ? overview.subject_breakdown : [];
        if (!breakdown.length) {
            subjectsListEl.innerHTML = renderEmptyState(
                'fa-solid fa-layer-group',
                'No subject study data in this window',
                'Select or type a subject in the Focus Room to track subject-wise focus and weekly progress.'
            );
            return;
        }

        const catalog = typeof getSubjects === 'function' ? (getSubjects() || []) : [];
        const rangeDays = Math.max(1, Number(overview.range_days || activeDays || 30));

        subjectsListEl.innerHTML = breakdown.map((row) => {
            const subjName = String(row.subject || 'Core Learning');
            const matched = catalog.find((s) => String(s.name || '').toLowerCase() === subjName.toLowerCase());
            const swatch = sanitizeHexColor(matched?.color_hex || row.color_hex || '#d99b43');
            const weeklyTarget = Math.max(15, Number(matched?.target_weekly_min || row.target_weekly_min || 300));
            const scaledTarget = Math.max(15, Math.round(weeklyTarget * (rangeDays / 7)));
            const cd = Number(row.countdown_minutes || 0);
            const sw = Number(row.stopwatch_minutes || 0);
            const totalMin = cd + sw;
            const sessionsCount = Number(row.sessions_count || 0);
            const focusScore = Number(row.avg_focus_score ?? 100);
            const targetPct = Math.min(100, Math.round((totalMin / scaledTarget) * 100));

            return `
                <div class="analytics-subject-card">
                    <div class="analytics-subject-top">
                        <div class="mgmt-item-title-row">
                            <span class="color-swatch-dot" style="background:${escapeHtml(swatch)}"></span>
                            <strong>${escapeHtml(subjName)}</strong>
                            <span class="badge-soft badge-amber">${totalMin.toFixed(1)} min</span>
                        </div>
                        <div class="mgmt-item-meta">
                            ${sessionsCount} ${sessionsCount === 1 ? 'session' : 'sessions'} &bull; Focus ${focusScore.toFixed(0)}%
                        </div>
                    </div>
                    <div class="analytics-progress-track" aria-hidden="true">
                        <div class="analytics-progress-fill" style="width:${targetPct}%; background:${escapeHtml(swatch)};"></div>
                    </div>
                    <div class="analytics-subject-foot">
                        <span>Countdown ${cd.toFixed(0)}m &bull; Stopwatch ${sw.toFixed(0)}m</span>
                        <span>${targetPct}% of ${scaledTarget}m (${weeklyTarget}m/wk)</span>
                    </div>
                </div>
            `;
        }).join('');
    }

    function renderAchievements(overview) {
        if (!achievementsListEl) return;
        const items = Array.isArray(overview.achievements) ? overview.achievements : [];
        const unlockedTotal = items.filter((a) => a.unlocked_at !== null && a.unlocked_at !== undefined).length;
        if (achievementsBadgeEl) {
            achievementsBadgeEl.textContent = `${unlockedTotal} / ${items.length} Unlocked`;
        }

        if (!items.length) {
            achievementsListEl.innerHTML = renderEmptyState(
                'fa-solid fa-award',
                'No milestones configured yet',
                'Milestones unlock automatically as you complete sessions, streaks, and journal reflections.'
            );
            return;
        }

        achievementsListEl.innerHTML = items.map((a) => {
            const unlocked = a.unlocked_at !== null && a.unlocked_at !== undefined;
            const threshold = Math.max(1, Number(a.threshold || 1));
            const rawProgress = Math.max(0, Number(a.progress_value || 0));
            const shownProgress = unlocked ? Math.max(rawProgress, threshold) : Math.min(rawProgress, threshold);
            const pct = unlocked ? 100 : Math.min(99, Math.floor((rawProgress / threshold) * 100));
            const statusText = unlocked
                ? `Unlocked ${formatShortDate(Number(a.unlocked_at))}`
                : 'Locked';

            return `
                <div class="achievement-card ${unlocked ? 'is-unlocked' : 'is-locked'}">
                    <div class="achievement-head">
                        <div class="achievement-title-wrap">
                            <span class="achievement-icon" aria-hidden="true">
                                <i class="fa-solid ${unlocked ? 'fa-award' : 'fa-lock'}"></i>
                            </span>
                            <div>
                                <div class="achievement-title">${escapeHtml(a.title)}</div>
                                <div class="achievement-desc">${escapeHtml(a.description)}</div>
                            </div>
                        </div>
                        <span class="badge-soft ${unlocked ? 'badge-amber' : ''}">${escapeHtml(statusText)}</span>
                    </div>
                    <div class="analytics-progress-track" aria-hidden="true">
                        <div class="analytics-progress-fill ${unlocked ? 'is-unlocked' : ''}" style="width:${pct}%"></div>
                    </div>
                    <div class="analytics-subject-foot">
                        <span>${escapeHtml(a.category || 'milestone')}</span>
                        <span>${escapeHtml(formatNumberTrim(shownProgress))} / ${escapeHtml(formatNumberTrim(threshold))} (${pct}%)</span>
                    </div>
                </div>
            `;
        }).join('');
    }

    async function applyOverview(overview, { preserveRange = false } = {}) {
        if (!overview) return;
        const incomingDays = Number(overview.range_days || 30);
        if (preserveRange && activeDays !== incomingDays) {
            syncRangeButtons();
            const refreshed = await refresh(activeDays);
            if (refreshed) return;
        }

        currentOverview = overview;
        if (overview.range_days) {
            activeDays = incomingDays;
            syncRangeButtons();
        }
        if (goalInputEl && document.activeElement !== goalInputEl && overview.daily_goal_minutes) {
            goalInputEl.value = String(overview.daily_goal_minutes);
        }
        renderKpis(overview);
        renderDailyChart(overview);
        renderConsistencyGrid(overview);
        renderSubjectBreakdown(overview);
        renderAchievements(overview);
    }

    async function refreshYouTubeAnalytics(days) {
        const box = document.getElementById('analytics-youtube-body');
        if (!box) return;
        try {
            const yt = await apiRequest(`/api/study/youtube/analytics?days=${days}`);
            const actualMin = Math.round((yt.total_actual_watched_sec || 0) / 60 * 10) / 10;
            const uniqueMin = Math.round((yt.total_unique_watched_sec || 0) / 60 * 10) / 10;
            const topicRows = (yt.topic_activity || []).slice(0, 5).map((t) =>
                `<div class="mgmt-item"><div class="mgmt-item-main"><div class="mgmt-item-title">${escapeHtml(t.topic)}</div><div class="mgmt-item-meta">${t.videos_count} lecture(s) · ${Math.round((t.actual_watched_sec || 0) / 60 * 10) / 10}m watched · ${t.avg_coverage_pct}% unique coverage</div></div></div>`
            ).join('');
            const repRows = (yt.repeated_sections || []).slice(0, 4).map((r) =>
                `<div class="mgmt-item"><div class="mgmt-item-main"><div class="mgmt-item-title">Rewatched: ${escapeHtml(r.video_title)} [${escapeHtml(r.label)}]</div><div class="mgmt-item-meta">${r.rewatch_count} sessions</div></div></div>`
            ).join('');
            box.innerHTML = `
                <div class="mgmt-item">
                    <div class="mgmt-item-main">
                        <div class="mgmt-item-title">${yt.total_videos || 0} Lectures · ${actualMin}m Real Watch Time · ${uniqueMin}m Unique Video Watched (${yt.avg_coverage_pct || 0}% avg coverage)</div>
                        <div class="mgmt-item-meta">Sessions: ${yt.total_sessions || 0} · Completed: ${yt.completed_videos || 0} · Seeks: ${yt.total_seeks || 0} · Pauses: ${yt.total_pauses || 0}</div>
                    </div>
                </div>
                ${topicRows || '<div class="mgmt-empty">Add &amp; watch lectures to view topic-level video analytics.</div>'}
                ${repRows}
            `;
        } catch (e) {}
    }

    async function refresh(days = activeDays) {
        const cleanDays = [7, 14, 30].includes(Number(days)) ? Number(days) : 30;
        activeDays = cleanDays;
        syncRangeButtons();
        try {
            const data = await apiRequest(`/api/study/analytics?days=${cleanDays}`);
            await applyOverview(data);
            refreshYouTubeAnalytics(cleanDays);
            return data;
        } catch (err) {
            showToast(err.message || 'Unable to load analytics.');
            return null;
        }
    }

    rangeBtns.forEach((btn) => {
        btn.addEventListener('click', () => {
            const d = parseInt(btn.dataset.analyticsDays || '30', 10);
            refresh(d);
        });
    });

    if (goalForm) {
        goalForm.addEventListener('submit', async (ev) => {
            ev.preventDefault();
            const rawVal = goalInputEl ? parseInt(goalInputEl.value, 10) : NaN;
            if (!Number.isFinite(rawVal) || rawVal < 10 || rawVal > 720) {
                showToast('Daily goal must be between 10 and 720 minutes.');
                return;
            }
            if (goalSaveBtn) goalSaveBtn.disabled = true;
            try {
                const res = await apiRequest('/api/study/goals', {
                    method: 'PUT',
                    json: { daily_target_minutes: rawVal },
                });
                if (res && res.overview) {
                    if (typeof onGoalUpdated === 'function') {
                        onGoalUpdated(res.overview);
                    }
                    await applyOverview(res.overview, { preserveRange: true });
                }
                showToast(`Daily study goal set to ${rawVal} min.`);
            } catch (err) {
                showToast(err.message || 'Failed to update daily goal.');
            } finally {
                if (goalSaveBtn) goalSaveBtn.disabled = false;
            }
        });
    }

    syncRangeButtons();

    return {
        applyOverview,
        refresh,
        rerenderSubjects() {
            if (currentOverview) renderSubjectBreakdown(currentOverview);
        },
    };
}
