# ULTRON Render Deployment Preparation

Status: preparation only. No Render service or database has been created, no data has been uploaded, and no deploy has been run.

ULTRON is a single-user application. Cloud mode keeps the existing login gate, session protection, Host and Origin checks, private study APIs, and authenticated WebSocket. The Render web service still has a public network address so the owner can reach it while the laptop is off; the login gate protects the application data. Do not deploy or share its URL until the owner approves that exposure.

## Current checkpoint and roadmap

The checked-out branch is `master` at `d7690c5` (`CLOUD-002`). It is 12 commits ahead of `origin/master`. Phase 6 AI Study Mentor is complete in `ca87b0d` (`STUDY-006`). CLOUD-001 and CLOUD-002 are committed. CLOUD-003 packaging, migration tooling, and its end-to-end test exist as uncommitted work in this checkout.

| Phase | Scope | Acceptance criteria | Current state |
|---|---|---|---|
| 0. Repository audit | Git state, local runtime, app entry points, dependencies, docs, security and data paths | Record the active commit, worktree changes, Python version, and deployment gaps without reading secrets or changing the live database | Complete; worktree already contained cloud preparation changes |
| 1. Runtime and access boundary | Cloud config, login, sessions, CSRF, Host/Origin, TLS proxy, WebSockets, disabled laptop hardware integrations | Cloud login required; invalid/missing secrets fail closed; unauthenticated API and WebSocket access is denied; local mode continues to use SQLite | Implemented in CLOUD-001; regression run still required |
| 2. Durable data | SQLite locally, PostgreSQL in Render, database-backed uploaded backgrounds, timer recovery | PostgreSQL CRUD, uploads, timer recovery and repeatable schema setup work; local SQLite behavior remains intact | Implemented in CLOUD-002; regression run still required |
| 3. Packaging and migration | Render Blueprint, documented settings, additive SQLite-to-PostgreSQL migration, synthetic-data checks | Blueprint settings checked; migration is idempotent against synthetic data; sequences and uploaded images verify; no test reads or writes live study records | Implemented; packaging and synthetic migration/mobile checks pass |
| 4. Release verification | Sequential regression, one-worker startup, browser/mobile, WebSocket, uploads, AI error handling and local regression | Relevant isolated tests pass; actual Render behavior is separately labeled and checked only after approval | Partial: cloud auth, PostgreSQL persistence/timer recovery, migration, mobile, timer/upload validation, and voice fallback pass; some in-process `TestClient` suites stall during lifespan startup; live Gemini and Render checks remain |
| 5. Deployment | Create resources, migrate approved data, deploy, verify and monitor | Owner approves public endpoint and any paid service; health, login, data, AI, uploads and rollback are verified | Not authorized or started |

## Deployment prerequisites

- A Render account and a repository branch containing the reviewed deployment files.
- A Gemini API key with access to the configured model. Ollama is local to the laptop and is disabled in cloud mode.
- A strong private login passphrase for `ULTRON_API_TOKEN` and a separate random session secret. Store both in Render's private environment settings; never commit them.
- A Render PostgreSQL database in the same region as the web service. The Blueprint currently selects Singapore for both.
- An owner-approved decision about service visibility, database plan, backup retention, and any cost. The web service's `onrender.com` address is internet reachable; single-user login is the current application access boundary.
- Before transferring local records, an explicit decision to copy the selected study history and uploaded backgrounds to the cloud.

The laptop's `.env`, TLS certificates, SQLite database, and `data/study_backgrounds/` are ignored by Git. Do not add them to the repository or a build artifact.

## Render Blueprint

The repository-root [render.yaml](../render.yaml) defines one Python web service and one PostgreSQL database. It uses:

- `uvicorn server:app` with one worker, `0.0.0.0`, Render's `$PORT`, proxy headers, and no development reload.
- `/healthz` as the Render health check.
- PostgreSQL for all memory and Study Space records and database-backed storage for uploaded backgrounds.
- Cloud mode with Ollama, webcam, desktop controls, direct SSL, and LAN access disabled.
- Render-generated `ULTRON_SESSION_SECRET`; Render prompts for `ULTRON_API_TOKEN` and `GEMINI_API_KEY`.

Render requires a web service to bind to `0.0.0.0` and its `PORT` value, and supports WebSockets. The selected start command follows those requirements. [Render web services](https://render.com/docs/web-services)

The current Blueprint uses free plans as a preview configuration, not a durable production choice. A free web service can sleep when idle. Free Render Postgres expires 30 days after creation, has no backups, and can be upgraded only during the 14-day recovery window after expiry; after that, Render deletes the database and its data. Pick and approve an appropriate durable database plan before relying on cloud study records. Review the current [Render free plan limits](https://render.com/docs/free) and the cost shown in the Render dashboard before creating or upgrading resources.

Render's current native Python runtime accepts a fully qualified `PYTHON_VERSION`; `render.yaml` pins `3.13.3`. Check the [Python version policy](https://render.com/docs/python-version) if changing it. Render documents `pip install -r requirements.txt` as the dependency installation pattern and `PORT` as the service port setting. [Render environment variables](https://render.com/docs/environment-variables)

## Environment variables

| Variable | Required | Purpose / value |
|---|---:|---|
| `ULTRON_DEPLOYMENT_MODE` | Blueprint sets it | Render is detected from its `RENDER` / `RENDER_EXTERNAL_HOSTNAME` environment markers and uses cloud mode automatically. The Blueprint also sets `cloud`; laptop runs still default to `local`. |
| `ULTRON_API_TOKEN` | Yes | Private login passphrase, at least 16 characters. Use a long, unique value. |
| `ULTRON_SESSION_SECRET` | Yes | Session signing secret. The Blueprint generates it. Keep stable across deploys so sessions remain verifiable. |
| `GEMINI_API_KEY` | Yes for AI | Gemini credential, stored as a private secret. Never put it in source or logs. |
| `DATABASE_URL` | Yes | Render PostgreSQL connection string, injected by the Blueprint. Do not point production at SQLite or the laptop. |
| `APP_TIMEZONE` | Yes | `Asia/Kolkata`, so daily streak and analytics boundaries match the user's timezone. |
| `TRUST_PROXY_HEADERS` | Yes | `true`; Render terminates HTTPS and forwards the request to the service over HTTP. |
| `BG_STORAGE_BACKEND` | Yes | `database`; uploaded backgrounds are stored in PostgreSQL rather than an ephemeral web-service filesystem. |
| `ENABLE_OLLAMA` | Yes | `false`; a cloud instance cannot use the laptop's Ollama service. |
| `ENABLE_DESKTOP_CONTROL` | Yes | `false`; cloud has no laptop desktop, camera or speakers. |
| `VISION_ENABLED` | Yes | `false`; cloud does not start laptop camera perception. |
| `SSL_ENABLED` | Yes | `false`; Render handles public TLS. |
| `ALLOW_LAN_ACCESS` | Yes | `false`; cloud uses the Render proxy, not the laptop LAN boundary. |
| `SPEAKER_OUTPUT_TARGET` | Yes | `browser`; audio can only be played by a connected browser, not the laptop. |
| `ULTRON_SESSION_TTL_SEC` | Optional | Defaults to `43200` (12 hours). The Blueprint sets this value. |
| `PORT` | Render supplies | Do not hard-code it in Render settings; the start command reads Render's value. |
| `PUBLIC_HOSTNAME` | Optional | Add only for an approved custom domain. Render's `RENDER_EXTERNAL_HOSTNAME` is trusted automatically. |
| `ALLOWED_HOSTS` | Optional | Comma-separated extra hostnames only when specifically needed. |
| `ULTRON_DATA_DIR` | Optional | Local data directory override for isolated test runs; do not use ephemeral service storage for production records. |
| `GEMINI_MODEL` | Optional | Defaults to `gemini-3.5-flash-lite`; change only to a model supported by the installed Gemini SDK and account. |
| `USER_NAME`, `DEVICE_NAME` | Optional | Display/prompt identity values; defaults are not secrets. |

The laptop-only variables (`OLLAMA_BASE_URL`, `OLLAMA_MODEL`, `CAMERA_INDEX`, `VISION_FPS`, `HOST`, and local certificate paths) are not needed on Render. Do not set `ULTRON_API_TOKEN` or `ULTRON_SESSION_SECRET` to example placeholders.

## Build and start commands

The Blueprint sets these commands:

```sh
pip install --upgrade pip && pip install -r requirements.txt
uvicorn server:app --host 0.0.0.0 --port $PORT --workers 1 --proxy-headers --forwarded-allow-ips='*'
```

There is no reload mode. One worker is intentional because the current server keeps WebSocket clients, timers, and background loops in process memory. PostgreSQL persists application records across process restarts.

## Local preparation checks

Run tests one at a time to fit the laptop's memory. Use the project virtual environment. Tests that need PostgreSQL should use the temporary local PostgreSQL cluster described in the cloud tests; skip those clearly if its binaries are not installed. Synthetic `--apply` migration tests must target only their temporary PostgreSQL database; never point a test at the live local database or a production database.

The tests should use synthetic rows and temporary data directories. They must not copy the user's live database or backgrounds into browser screenshots or write screenshots to personal directories. Temporary test files should stay under `/tmp` and be cleaned up.

| Check | Pass condition |
|---|---|
| Startup | Local `main.py` behavior remains intact; cloud `server:app` starts as one Uvicorn worker and `/healthz` responds. |
| Authentication | Cloud login, session cookie, session revocation, rate limit, Host/Origin checks, and HTTPS proxy checks pass; missing/weak secrets cannot access protected routes. |
| Database | SQLite regression passes locally; PostgreSQL schema, CRUD, transaction behavior, and serial sequences pass in an isolated temporary database. |
| Timer recovery | Countdown and stopwatch state survive an app restart in PostgreSQL; overdue completion and clock-jump protections pass. |
| WebSocket | Authenticated cloud WebSocket connects over proxy TLS and receives initial state; missing auth and query-string tokens are rejected. |
| Uploads | Synthetic image upload validation, limits, metadata stripping, retrieval, and PostgreSQL blob persistence pass. |
| AI and voice | Gemini success and provider failure paths are exercised with no real user content; cloud Ollama fallback is not assumed. Browser audio paths do not rely on laptop hardware. |
| Frontend | Login and Study Space load, protected assets stay protected, and mobile-width browser check has no horizontal overflow. |
| Local preservation | Local mode still uses SQLite and existing local hardware integrations; live user data is never used as a destructive test fixture. |
| Actual Render | Only after deployment approval: verify Render health, login, database persistence, uploads, WebSocket, and Gemini calls using synthetic content. |

## Data migration

The migration helper is additive and idempotent. It snapshots SQLite through SQLite's online backup API, inserts rows with conflict handling, copies uploaded backgrounds, resets sequences, and verifies counts. A dry run does not write to PostgreSQL; `--apply` sends the selected local study data and background images to the configured target.

1. Before migration, make a separate verified SQLite backup and retain it on the laptop.
2. Obtain the target database URL from Render's private dashboard. Never paste it into chat or a committed file.
3. Review the source path and counts locally. Keep the target URL out of terminal history where possible.
4. Run `tools/migrate_sqlite_to_postgres.py --dry-run --target ...` and check the counts and wallpaper count.
5. Get owner approval before running `--apply`; that step transfers private records to the cloud database.
6. Run `--apply` once, check `verified: true`, then verify a small set of expected counts and a background retrieval through the authenticated app.
7. Keep the local SQLite database unchanged as a fallback until the cloud copy has been checked and backed up.

The exact safe test fixture is synthetic. The migration command must not be used to test against the live local database or a production database.

## Backups and recovery

- Keep an encrypted, access-restricted backup of the laptop SQLite file and uploaded backgrounds before any migration.
- For a durable Render PostgreSQL plan, schedule and verify database backups or `pg_dump` exports. Free PostgreSQL does not provide backups, so do not trust it with the sole copy of study records. Confirm the selected paid plan's backup retention in Render before relying on it.
- Store exports outside the repository and protect them like the original study data. Test restoration into a separate temporary database before using a backup for recovery.
- If the cloud database is lost, restore the latest verified export into a new database, update the service's `DATABASE_URL`, deploy/restart, then verify health, login, record counts, and uploaded images.
- If a deploy breaks the app, use Render's rollback to the last known-good code version. A code rollback does not reverse database writes or schema changes; restore the database only from a verified backup and only with owner approval.
- Keep the local app available as a separate fallback. Do not point it at the Render database or migrate cloud-only changes back into SQLite without a reviewed plan.

## Deployment checklist

- [ ] Review all cloud commits and worktree changes; confirm no secrets, local database files, certificates, or user uploads are tracked.
- [ ] Run the sequential local regression checks above on temporary/synthetic data and record results.
- [ ] Confirm Python 3.13 dependencies install from `requirements.txt` on a clean environment.
- [ ] Confirm `render.yaml` values, database region, database plan, and currently displayed cost.
- [ ] Choose a durable PostgreSQL plan with approved backups; the current free database setting is only for preview.
- [ ] Approve public reachability of the Render login URL and keep the private login passphrase strong.
- [ ] Set private `ULTRON_API_TOKEN` and `GEMINI_API_KEY`; retain the generated session secret.
- [ ] Create the Render service and database only after the above decisions are approved.
- [ ] Verify the health route, login, protected APIs, mobile layout, WebSocket, database persistence, uploads, and Gemini error/success handling.
- [ ] Back up the cloud database and document rollback details before relying on it.

## Exact manual deployment steps (after approval)

1. Push or select a reviewed branch that contains `render.yaml`, the requirements, application changes, migration tool, and this guide. The current local `master` is ahead of its remote; those local commits have not been pushed by this preparation work.
2. In Render, choose **New → Blueprint**, connect the approved repository and branch, and review the service and database resources shown by the Blueprint.
3. Before creating resources, choose the database plan and check current pricing and backup retention. Replace the free plan with an approved durable plan if this will store real study history.
4. Enter `ULTRON_API_TOKEN` and `GEMINI_API_KEY` as private values when prompted. Keep the generated `ULTRON_SESSION_SECRET`; confirm all cloud settings in the environment list.
5. Create the resources and wait for the build and deploy to finish. Confirm `/healthz` succeeds and `cloud_configured` is true.
6. Open the Render URL, log in, then check protected dashboard and Study Space data. Test one timer, one synthetic background upload, a WebSocket update, and a Gemini request.
7. If local study data should be copied, take and verify the local backup, run the migration dry run, and get separate approval before `--apply`.
8. Confirm backups and recovery access. Record the deployed commit, database plan, and rollback target.

Do not deploy until the acceptance criteria pass and the owner approves the public endpoint, resource creation, any paid plan, and any transfer of local study records.
