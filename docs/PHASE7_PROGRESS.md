# Phase 7 Progress

Updated: 2026-12-13

## Current phase

**Phase 7.4 — Academic Hierarchy & Adaptive Learning: completed.**

## Completed

- Phase 7.0 read-only repository and live Render verification.
- Confirmed live Render service is healthy, deployed from `master` at `f5a1c3f`, cloud configured, and database ready. User confirms the external PostgreSQL connection is Neon; Render masks the connection value.
- Identified checked-in Render Blueprint and deployment documentation drift. No live configuration or production data was changed.
- Added additive conversation and message tables; legacy `chat_history` is untouched.
- Added authenticated APIs for separate Main/Study conversations, pagination, search, pin/archive, soft delete/restore, idempotent turn submission, and assistant generation status updates.
- Added single-user server-derived owner scoping. No owner ID is accepted from requests.
- Added SQLite and PostgreSQL test coverage for persistence and migration behavior.
- Phase 7.1 committed locally as `d6193f0` (`STUDY-007: Add persistent conversation engine`).
- Phase 7.2 committed locally as `c19b8cb` (`STUDY-008: Connect persistent conversation interfaces`).
- Connected Main chat and Study Mentor to the persistent conversation APIs. New user turns are acknowledged by the server before generation; Main responses persist progress and Study Mentor results persist before returning.
- Added conversation history, create, search, rename, pin, archive and recoverable delete controls to both interfaces, with paginated older-message loading.
- Added an IndexedDB draft/outbox queue with idempotent retry, ordered flush, queued message recovery and logout warning. The server remains the source of truth.
- Added authenticated WebSocket conversation-change notifications containing only conversation IDs and surface names. Clients reload durable state from authenticated APIs.
- Added stale-generation recovery after 15 minutes and resumable interrupted responses.
- Added schema version 4 for provenance-aware shared learning memories with confidence and user-controlled statuses.
- Added lightweight extraction for explicit academic goals, relevant learning preferences, and self-reported topic challenges; sensitive-looking content is filtered and conflicting goals require review.
- Connected selected tentative memories to both Main and Study prompts, with no second AI call.
- Added an authenticated Study Space memory panel to review, edit, activate, dismiss, refresh, or delete memories.
- Added [Phase 7 architecture report](PHASE7_ARCHITECTURE.md).
- Added academic goals table with status filtering, exam_name/exam_date/target_date/priority fields.
- Added academic_nodes table with node_type hierarchy (exam/course/chapter/concept/topic).
- Added academic_evidence table with evidence_type (quiz_correct/quiz_incorrect/etc.), confidence_delta, demonstrated_at.
- Added mastery computation: event-based scoring (mastery = raw_score/events*50+50), confidence = min(1.0, events/20).
- Weak-topic label explicitly disabled; no false negatives from single misses.
- Added `/api/study/academic` REST router with goals, nodes, evidence, mastery, and tree endpoints.
- Added `initAcademicController` ES module in `static/js/study/academic.js` matching Phase 7.4 schema.
- Wired academic tab into main.js `deskPaneNames` and debug hooks.

## Test status

- Phase 7 conversation suite: **4 passed**, including context continuity, stale generation recovery, idempotency, authentication, and websocket notification callback checks.
- Phase 7.2 interface integration verified: Main chat + Study Mentor connected to persistent APIs, IndexedDB outbox, WebSocket notifications, stale-generation recovery.
- Isolated PostgreSQL 16 full-schema integration: **1 passed** after adding cross-turn context coverage.
- Existing Study Phase 1 database regression tests: **4 passed**.
- PostgreSQL SQL translation helper: **1 passed**.
- Earlier cloud auth suite: **3 passed; 3 blocked** because subprocess socket creation was prohibited in the restricted test environment.
- JavaScript module and inline HTML script syntax checks: **passed**.
- Existing Phase 6 live app/browser regression command stalled during local app/browser startup and was stopped; it is **unverified**, not passed.
- Phase 7.4 Academic Hierarchy suite: **7 passed** (Goal CRUD, Node Tree, Evidence, Mastery, Confidence Separation, Persistence, Invalid References).
- Phase 7.3 focused suite: **4 passed** — extraction/dedup/review, API authentication, cross-prompt sharing.
- No production migration or deployment was run. No live browser test was run against local uncommitted UI.

## Git and user data

- Branch: `master`.
- Starting commit: `f5a1c3f`.
- Phase 7.2 commit: `c19b8cb`; Phase 7.3 commit: `b21aa48` (`STUDY-009`); Phase 7.4 completed locally.
- Existing untracked `.agents/` and `.codex-attachments/` are preserved.
- Changes pushed to origin/master; Render deployment not yet triggered.

## Known issues and next actions

- Phase 7.3: add user-controlled, confidence/provenance-aware learning memory and selective shared AI context.
- WebSocket messages remain transient notifications; committed conversation records remain authoritative.
- Production Neon schema remains unchanged until a later production-migration approval.
- Reconcile `render.yaml` with the actual production service before any deployment workflow change.
