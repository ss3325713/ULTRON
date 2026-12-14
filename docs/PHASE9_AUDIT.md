# ULTRON — Phase 9.0: Existing UI/UX Audit

**Date:** 2026-12-14  
**Phase:** 9.0 (Non-destructive audit)  
**Target Redesign:** Editorial Modular Workspace

---

## 1. Existing UI Inventory

ULTRON currently serves 3 HTML entrypoints from `server.py`:

| Route | File | Size / Lines | Styling & JS Architecture | Visual Theme |
|---|---|---|---|---|
| `/` | `static/index.html` | 173 KB / 2,885 lines | Single-file monolith: inline `<style>`, `tailwind-compiled.css`, inline `<script>`, `conversation_client.js` | Cosmic indigo/purple/cyan glassmorphism (`cosmos-bg`, glowing accents) |
| `/study` | `static/study.html` | 84 KB / 1,105 lines | External `static/css/study_space.css` (2,003 lines) + 17 ES modules in `static/js/study/` + `conversation_client.js` | Dark Academia walnut/amber/parchment (`#110d0a`, `#d99b43`, Georgia serif) |
| `/login` | `static/login.html` | 9.8 KB / 266 lines | Inline `<style>` + inline `<script>` | Dark walnut/amber card (`#110d0a`, `#d99b43`) |

**Shared Vendor Assets (`static/vendor/`):**
- `tailwind-compiled.css` (30.6 KB)
- `fa/` (Font Awesome local)
- `katex/` (KaTeX local CSS + JS + auto-render)

---

## 2. UX Problem Report

1. **Visual & Brand Fragmentation:**
   - Main ULTRON (`/`) uses a cosmic blue/purple/cyan glassmorphism theme, while Study Space (`/study`) and Login (`/login`) use a warm walnut/gold editorial theme. Switching between `/` and `/study` feels like entering two unrelated applications.
2. **Monolithic Frontend in `static/index.html`:**
   - `static/index.html` is 2,885 lines mixing HTML, CSS, and 2,000+ lines of inline JavaScript. Any layout, theme, or shell improvement is brittle and hard to maintain or test.
3. **Disconnected Navigation & Context Switching:**
   - Moving between Main ULTRON and Study Space requires a full page reload (`<a href="/study">` / `<a href="/">`).
   - Study Space has 12 tabs (`Subjects`, `Tasks`, `Planner`, `Notes & Journal`, `Flashcards`, `Analytics`, `AI Mentor`, `Goals & Tree`, `Assessments`, `Library`, `Videos`) arranged in a single horizontal tab strip, which wraps/crowds on laptop and mobile screens.
4. **No Modular Workspace / Customization on Main ULTRON:**
   - Study Space has backdrop/ambient/fullscreen customization, whereas Main ULTRON has a fixed `lg:grid-cols-12` layout with no panel visibility toggles, no resizable panels, no workspace presets, and no persistent layout preferences.
5. **Inconsistent Component Patterns:**
   - Buttons, inputs, modals, drawers, empty states, and status badges are styled differently between `index.html` (Tailwind utility classes) and `study_space.css` (`.pill-btn`, `.academia-field`, `.mgmt-item`).
6. **Responsive & Mobile Friction:**
   - `index.html` relies on a single `max-width: 639px` media query and `max-h-36` conversation sidebar on mobile.
   - `study_space.css` uses 5 separate breakpoints (`1020px`, `920px`, `840px`, `680px`, `600px`) with dense multi-column grids and horizontal tab rows.

---

## 3. Component Inventory & Backend API Mapping

### Main ULTRON (`/`)
- **Top Header & Status Bar:** Connection status, Mode badge (`Normal`/`Study`/`Coding`/`Break`), Active Subject, Unified Hub button (`#unified-hub-btn`), Study Space link, Security/Revoke/Logout controls → `GET /api/status`, `POST /api/auth/revoke-sessions`, `POST /api/auth/logout`.
- **Unified Hub Drawer (`#unified-hub-drawer`):** Live summary of study minutes, active goals, today's schedule + calendar events, priority tasks, mistakes, and library docs → `GET /api/dashboard/unified`.
- **Conversation Sidebar & Main Chat:** Multi-conversation list, search, pin/archive, soft delete/restore, IndexedDB offline outbox, streaming chat, file/image attachment, KaTeX rendering, `calendar_confirm` action cards → `/api/conversations/*`, `POST /api/chat/stream`, `POST /api/analyze_image`, `/api/calendar/actions/{id}/*`.
- **Right/Context Panel:** Vision/Live Camera feed + snapshot analysis, Voice controls & diagnostics, Study/Outside timers, Action Feed → `GET /video_feed`, `POST /api/camera/*`, `POST /api/settings/voice`, `POST /api/settings/audio_target`, `GET /api/voice/diagnostics`, `POST /api/timer/control`, `/ws`.

### Study Space (`/study`)
- **Focus Room Stage (`timers.js`):** Countdown/Pomodoro & Stopwatch synced across devices → `/api/study/timer/*`, `POST /api/study/sessions`.
- **Subjects & Topics (`subjects_topics.js`):** CRUD + archive + focus selection → `/api/study/subjects/*`, `/api/study/topics/*`.
- **Tasks & Planner (`tasks_planner.js`):** Task board, day schedule blocks, deadlines, AI schedule proposals, reminders → `/api/study/tasks/*`, `/api/study/planner/*`, `/api/study/automation/*`.
- **Google Calendar (`calendar.js`):** OAuth connect/disconnect, two-way sync, conflict resolution, free-slot finder, pending confirmations → `/api/calendar/*`.
- **Notes & Journal (`journal_notes.js`):** Cornell notes & revision journal → `/api/study/notes/*`, `/api/study/journal/*`.
- **Flashcards (`flashcards.js`):** FSRS spaced-repetition review & deck CRUD → `/api/study/flashcards/*`.
- **Analytics (`analytics.js`):** Study rollups, streaks, XP/achievements, daily goal → `/api/study/analytics`, `/api/study/goals`.
- **AI Mentor (`mentor.js`):** Persistent study conversations, explain/doubt/revision/quiz modes, learning memory review → `/api/study/mentor/*`, `/api/conversations/*`, `/api/learning-memories/*`.
- **Academic Hierarchy (`academic.js`):** Goals, `Subject → Chapter → Topic` tree, mastery & evidence → `/api/study/academic/*`.
- **Assessments (`assessments.js`):** Timed/practice quizzes, deterministic & AI grading, mistake bank → `/api/study/assessments/*`.
- **Knowledge Library (`knowledge.js`):** PDF/TXT/MD/CSV/JSON upload, slide/PDF preview, citation search → `/api/knowledge/*`.
- **YouTube Learning (`youtube.js`):** URL add, official embed + fallback, confidence-aware classification, progress/resume, chapters, timestamped notes, transcript-honest summary & quiz → `/api/study/youtube/*`.
- **Atmosphere (`backgrounds.js`, `ambient.js`, `fullscreen.js`):** Custom backdrops, ambient audio mixer, full-screen focus mode → `/api/study/backgrounds/*`, `/api/study/preferences`.

---

## 4. Functionality Preservation Checklist

Every item below **must** remain 100% functional throughout Phase 9:
- [ ] Cookie/Bearer authentication, LAN/HTTPS boundary, session revocation, logout (`/login`, `/api/auth/*`).
- [ ] Persistent conversations + IndexedDB offline outbox (`conversation_client.js`, `/api/conversations/*`).
- [ ] Streaming AI chat, KaTeX math rendering, `[[SOL]]` / `[[TEACHER_VOICE]]` parsing, WebSocket TTS audio & interrupts.
- [ ] Vision camera feed & snapshot analysis (`ENABLE_VISION` / local mode).
- [ ] Unified Hub live summary (`GET /api/dashboard/unified`).
- [ ] All 12 Study Space modules + Focus Timer + WebSocket cross-device sync.
- [ ] Google Calendar OAuth, two-way sync, confirmation workflow, and availability finder.
- [ ] YouTube embed, unavailable-embed fallback, transcript honesty, chapters, notes, and quiz generation.

---

## 5. Recommended Redesign Architecture

1. **Shared Design System (`static/css/ultron_tokens.css` + `static/css/ultron_ui.css`):**
   - Unify `/`, `/study`, and `/login` under the **Editorial Modular Workspace** aesthetic: deep charcoal/obsidian surfaces (`#0e0f12`, `#15171c`, `#1c1f26`), warm gold/muted bronze accents (`#d4a359`, `#e5be7d`), crisp editorial serif display + clean sans UI + monospace data typography, 1px hairline borders, restrained elevation.
   - Single reusable component vocabulary: `.u-btn`, `.u-input`, `.u-select`, `.u-badge`, `.u-panel`, `.u-drawer`, `.u-modal`, `.u-empty`, `.u-toast`.
2. **Modular Shell & Workspace Layout Engine (`static/js/workspace_shell.js`):**
   - Consistent left navigation rail (collapses to bottom/drawer on mobile) + compact top command bar (`Ctrl+K` / `Cmd+K` quick-jump command palette across Main ULTRON, Study Space modules, and Calendar/Videos).
   - **Real Modular Panel System** for Main ULTRON & Study Space:
     - Show/hide panels, reorder panels (real drag-and-drop / keyboard move controls), resizable split-pane handle (real pointer-drag width persistence), density (`compact` / `comfortable`), and accent/theme preferences.
     - Persisted to `localStorage` (and synced to `/api/study/preferences` where applicable) with a working **Reset Default Layout** action.
3. **Decompose `static/index.html`:**
   - Extract inline CSS/JS from `static/index.html` into clean ES modules (`static/js/main_app.js`, `static/js/workspace_shell.js`, `static/js/command_palette.js`) while preserving all existing DOM IDs/contracts tested by E2E suites where needed.
4. **Phased Rollout:**
   - **9.1** Design tokens & shared component CSS (`ultron_tokens.css`, `ultron_ui.css`) + Login page alignment.
   - **9.2** Application Shell + Modular Panel Engine + Command Palette (`workspace_shell.js`).
   - **9.3** Main ULTRON (`/`) editorial redesign + modular context/vision/voice/calendar panels.
   - **9.4–9.6** Study Space (`/study`) unified editorial layout, grouped navigation, and workspace customization.
   - **9.7–9.9** Responsive mobile/tablet pass, interaction verification, and QA report.
