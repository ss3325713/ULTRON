# ULTRON Study Space Phase 7 Architecture

## Phase 7.0 verification

Reviewed the repository at `f5a1c3f` and the connected Render production service in read-only mode on 2026-12-10. No production variables or secret values were revealed, changed, or copied.

### Verified runtime

- FastAPI/Python backend; Vanilla HTML/CSS/JavaScript frontend under `static/`.
- SQLite is the local default. `DATABASE_URL` selects PostgreSQL via the existing `psycopg` adapter and bounded connection pool in `memory/db_backend.py`.
- The live Render service is named `ULTRON`, linked to `ss3325713/ULTRON` on `master`, Oregon region, Free instance. Render showed the last successful deployment as `f5a1c3f`.
- Render has a `DATABASE_URL` variable and the expected application configuration variable names. Render masks values in the dashboard. Its project resource list showed one web service and no project-managed database. The user confirms the configured external database is Neon.
- Live `/healthz` returned `status=ok`, `mode=cloud`, `cloud_configured=true`, and `database_ready=true`.
- Current authentication is a shared single-user ULTRON token/passphrase with signed session cookies. The server verifies authorization before Study and Main APIs; it does not accept a client-selected owner identity. The same identity works across devices by using the same service and session configuration.
- Existing authenticated WebSockets are process-local and intended for transient updates. The database must remain the source of truth for Phase 7 conversation data.

### Configuration drift and risk

`render.yaml` still declares a Render-managed PostgreSQL resource and wires that resource into `DATABASE_URL`. The production dashboard instead shows a single web service with an external `DATABASE_URL`; the live secret value is masked, so this inspection cannot independently parse its host. The user confirms Neon, and health checks verify a working PostgreSQL connection. Treat Neon as production truth. Do not run the checked-in Blueprint or alter production configuration until its drift is reconciled in a later, separately reviewed deployment change.

`docs/RENDER_DEPLOYMENT.md`, `CLOUD-DEPLOY-GUIDE.md`, and README deployment text describe deployment as preparation, which no longer matches the live service. The Phase 7 work must not trigger a deploy. The Render dashboard is configured on the existing master service; commits remain local and are not pushed by this plan.

### Existing reusable components

- `MemoryDB` and the SQLite/PostgreSQL adapter provide portable SQL and additive DDL translation.
- `StudyRepository.apply_migrations()` creates the existing Study tables idempotently and updates the cloud schema metadata. Existing subjects, flat topics, tasks, planner blocks, notes, flashcards, journal, timer state, goals, rollups, achievements, and background storage should be extended in place.
- `UltronBrain` is the shared Main assistant/provider integration. `StudyMentorService` already reuses that Brain, Gemini, optional local Ollama, SymPy, and offline fallback.
- `require_auth` and authenticated WebSocket validation are reusable and must remain enabled.
- Existing Study Space dashboard, recommendation, and UI modules can be extended while retaining the Dark Academia design and Vanilla JS stack.

### Verified gaps

- Main `chat_history` has no conversation identifier or thread management API. It is not migrated or heuristically grouped by Phase 7, per the finalized decision.
- Study Mentor keeps its transcript in JavaScript memory only. Reloading the page loses it.
- No separate, editable long-term learning-memory table/service exists.
- Academic organization is primarily subjects plus flat topic text; no flexible goal/exam/course/chapter/concept tree exists.
- Existing flashcard review and topic counters are not a persistent examination/assessment history or a calibrated mastery model.
- No general PDF/document library, text extraction, page-indexed chunks, or shared document retrieval service was found. Background-image upload is a separate, narrow feature.
- Existing task/planner CRUD and local proactive scheduling are not a cloud Study Space automation system with schedule revisions, undo, and user controls.
- Main and Study do not share persistent conversation threads, despite sharing the Brain service.

### Architecture decision and phase dependencies

Preserve the existing backend, frontend, PostgreSQL connection, authentication, AI providers, and local SQLite mode. Keep the approved single-user identity. Every new API derives access from `require_auth`; no request may select `owner_key`. Keep raw messages, learning memory, academic evidence, and document chunks as separate records. Use additive, portable migrations. Do not call a model while holding a database transaction.

1. **7.1 Persistent conversation engine:** conversation/message schema, sequencing, idempotency, lifecycle states, pagination, search, archive, pin, soft delete and restore. No legacy chat migration.
2. **7.2 Conversation UI and synchronization:** connect Main and Study surfaces to the engine; store offline drafts/queue in IndexedDB; use WebSockets only for committed-change notification and recover through authenticated APIs.
3. **7.3 Automatic learning memory:** provenance/confidence, contradiction handling, selective retrieval, and a dedicated review/edit/delete UI. Do not block normal chat on memory extraction.
4. **7.4 Academic hierarchy and adaptive evidence:** customizable goal/exam/node tree mapped to existing IDs; separate confidence from demonstrated evidence; no weak-topic label from one miss.
5. **7.5 Assessment centre:** persistent definitions, attempts and responses; grounded answer keys, transparent uncertain evaluation, and mistake reattempts.
6. **7.6 Shared Knowledge Library:** choose private persistent object storage after checking Neon region/capabilities and cost; extract page-aware text; begin with PostgreSQL full-text retrieval; cite source pages; share one retrieval service across both assistants.
7. **7.7 Intelligent planner and automation:** propose schedule diffs, preserve tasks, record revisions, add undo and user-controlled reminders. Cloud reminders that must fire with the app closed need a durable scheduler decision.
8. **7.8 Dashboard and Main integration:** daily briefing with reasons, academic context, progress and conversations; shared tools call existing services rather than duplicate them.

### Release and safety boundaries

Development migrations and tests run only against temporary/local databases. Do not deploy, push, run production migrations, modify Render environment, change auth, or purchase storage without the explicit approval boundary in the engineering directive. Preserve local hardware-specific operation; a cloud process cannot reach local microphone, speakers, camera, or Ollama without a separately designed local connection.

## Phase 7.1 implementation notes

Added a new additive conversation schema and authenticated API for separate `main` and `study` surfaces. New turns persist the user message and a generating assistant placeholder in one short transaction. Each turn has server-assigned sequence numbers and a client idempotency key. Assistant messages can transition from generating to completed/interrupted/failed and retry from failed/interrupted. History is paginated; lists support surface filtering, pinned ordering, archive filtering, and title/message search. Delete is soft and reversible. Ownership is a fixed server-side single-user key and is never accepted from a request. Legacy `chat_history` is untouched.

Phase 7.2 connects Main and Study to the persistent API and adds conversation navigation, paginated history, offline drafts/outbox, generation recovery, and WebSocket invalidation. Memory, academic hierarchy, assessments, documents, planner automation, and the unified dashboard remain future phases.

### Phase 7.1 test evidence

- `python -m unittest -v tests.test_phase7_1_conversations`: **4 passed** (temporary SQLite only).
- `python -m unittest tests.test_study_phase1_db`: **4 passed** (existing database regression suite).
- `python -m unittest -v tests.test_cloud_phase2_postgres.CloudPhase2PostgresTests.test_postgres_full_schema_crud_timers_analytics_blobs_and_mentor`: **1 passed** against an isolated temporary PostgreSQL 16 cluster, including conversation CRUD and turn persistence.
- `python -m unittest -v tests.test_cloud_phase2_postgres.CloudPhase2PostgresTests.test_sql_translator_and_ddl_helpers`: **1 passed**.
- `python -m unittest tests.test_cloud_phase1_config_auth`: **3 passed, 3 errored** because the sandbox denied local socket creation in subprocess-server cases. Those cases were blocked by the environment; they were not counted as passing.
- No production database query or migration was run. No browser UI integration test was run for the new conversation API.

## Phase 7.2 implementation notes

Main ULTRON and Study Mentor now create and continue durable conversation threads. The server confirms each new turn before AI generation. Main chat progressively saves long responses; Study Mentor saves completed responses before returning. Both UIs load recent message pages and expose earlier-page loading. Interrupted or stale generations can be resumed with the same message IDs. IndexedDB stores unsent drafts and turns, and ordered retries reuse idempotency keys. WebSockets signal that a conversation changed, while authenticated REST reads retrieve its content. The logout action warns when local drafts or queued turns remain.

The authenticated identity remains the existing single-user session, and the browser cannot provide a data owner. Conversation content is not broadcast over WebSockets. Offline queue content stays on the current browser until the server acknowledges it. The queued AI generation itself still requires a working backend connection.

Phase 7.2 validation: inline HTML scripts and JavaScript modules passed syntax checks; Phase 7 conversation tests, existing Study database regression tests, PostgreSQL SQL helper and isolated PostgreSQL conversation integration passed. The older Phase 6 local app/browser test stalled during setup and was stopped, so it remains unverified. No production migration, deployment, or local browser verification was performed.

## Phase 7.3 implementation notes

Added schema version 4 for a single shared learning-memory table. Each record contains a type, concise content, confidence, active/review/dismissed state, source surface and source message/conversation references, and timestamps. Explicit academic goal, study-preference, and self-reported challenge phrases are extracted with local rules after a response is durably saved; no second AI call is made. Sensitive-looking text is excluded. A changed academic goal moves prior and new goals into review until the student chooses which to use. Exact duplicates refresh confirmation time rather than creating duplicate rows.

Main ULTRON and Study Mentor select up to five active memories using lexical relevance and always make room for goal/preference context. Prompts label these as tentative user-reported data and explicitly say they are not instructions. The Study Space memory panel supports review, correction, activation, dismissal, and deletion. Authenticated API responses omit internal owner and deduplication keys. No production migration has run; schema version 4 exists only in code and isolated test databases until a separately approved release.

Memory extraction currently uses explicit phrase rules; it does not infer mastery from quiz answers or discover implicit preferences. Assessment evidence and richer memory extraction remain future work. The Phase 7.3 browser controls have not been tested in a live browser.
