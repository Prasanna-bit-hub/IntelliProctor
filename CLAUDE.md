# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

IntelliProctor is online exam proctoring: detection runs in the candidate's browser, and a Flask server receives only events, single JPEG snapshots and face embeddings, scores the session and shows reviewers a live dashboard. README.md is the user-facing documentation (settings, deploy, privacy, limitations); CHANGELOG.md has a section per version.

## Commands

The owner works on Windows, so give commands for PowerShell and run Python from the venv. Python 3.11; Node 22 only for the browser engine's tests.

```powershell
.\venv\Scripts\python.exe -m pip install -r requirements-dev.txt   # app + pytest, ruff, pypdf, numpy
.\venv\Scripts\python.exe app.py                                   # http://127.0.0.1:5000, admin at /admin
.\venv\Scripts\python.exe -m pytest                                # all Python tests, plus tests/js via Node
.\venv\Scripts\python.exe -m pytest tests/test_scoring.py -k verdict   # one file / matching tests
node --test tests/js/rules-engine.test.mjs                         # one JS test file
.\venv\Scripts\python.exe -m ruff check .                          # lint (CI fails on it)
.\venv\Scripts\python.exe scripts\db_revision.py "what changed"    # new migration after editing models.py
.\venv\Scripts\python.exe scripts\seed_demo.py                     # demo sessions; --remove deletes them
.\venv\Scripts\python.exe scripts\smoke_test.py http://127.0.0.1:5000   # whole exam over HTTP + WebSocket
.\venv\Scripts\python.exe -m flask --app app cleanup-snapshots --dry-run
.\venv\Scripts\python.exe -m flask --app app import-questions CODE file.csv --dry-run   # question bank files, with a report
```

- `.env` (copied from `.env.example`) is loaded only when `create_app()` gets no test config. Locally the app uses SQLite in `instance/` and the `uploads/` folder.
- Setting `TEST_DATABASE_URL` runs the suite on Postgres, as CI does. It drops and recreates the `public` schema for each app, so conftest accepts only a localhost database.
- `tests/test_js_engine.py` runs `node --test tests/js/*.test.mjs` inside pytest and is skipped when Node isn't installed.
- In development, `/dev/exam` is the real candidate page with a simulated camera, microphone and fullscreen. `/dev/detectors` runs the detectors on sample photos, which come from the `ultralytics` package (`requirements-ml.txt`). The `/dev` pages aren't registered when `APP_ENV=production`.
- CI (`.github/workflows/ci.yml`) runs ruff and pytest on SQLite. A second job runs pytest on Postgres 17, then starts Gunicorn with `--preload` and runs `smoke_test.py` against it.

## Architecture

### One rule set, one score, server decides

- `intelliproctor/rules.json` is the only place thresholds, persistence windows, cooldowns, point values and identity timings are defined. `rules.py` validates it. The server serves it at `/api/rules`, and the browser's rule engine raises events from it. Rules marked `server_only` (the identity mismatches) are never accepted from the browser. Rules marked `flags_session` force a FLAGGED verdict, `needs_review` holds a pass for a person, and `locks_exam` are the reasons an exam can lock (sent to `/lock`, never to `/events`). `forgivable` ones can be a brief exit. `rules.public_rules()` is what the browser gets: `answers`, `ai_browsers`, `grace` and `outage` stay on the server.
- Each derived number has exactly one function, which every surface calls: `scoring.compute_score()` (Decimal arithmetic, rounded half-up) for score and verdict, `outcome.compute_outcome()` for Eligible / Needs review / Not eligible, and `ladder.apply_ladder()` for warnings and the automatic end. Dashboard, live updates, session page, PDF (`report.py`) and CSV (`export.py`) must never compute these numbers another way.
- The candidate's page only shows what the server tells it. Never send the browser the integrity score, the verdict, the answer key, the limits in `answers`, the identity threshold or any embedding. Embeddings must also stay out of logs and URLs; SQLAlchemy runs with `hide_parameters=True` for this reason.

### Server (Flask, `intelliproctor/`)

- `create_app(test_config)` in `__init__.py` builds config from the environment (`config.py`), registers the blueprints `api` (candidate JSON at `/api`), `admin` and `exam_admin` (pages and `/admin/api/`), `pages` (the candidate page) and `devtools`, sets the CSP and other security headers, and then brings the database up to date and seeds the admin and exams.
- Candidate API calls carry a signed per-session bearer token (`services.make_session_token`). They use no cookies, so the blueprint is CSRF-exempt. Views that can move the warning ladder are wrapped in `@one_at_a_time`, a per-session lock, so requests that arrive together can't both issue a warning.
- Admin uses Flask-Login cookies and CSRF. Admin JS sends the token from `<meta name="csrf-token">` as `X-CSRFToken` (`static/js/admin/http.js`). Candidates never open a socket. Admins get live updates on the Socket.IO namespace `/admin`, as `session:update` events from `services.notify_admins()`.
- The server is a single process by design: `gunicorn -w 1 --threads 32`. Rate limits and Socket.IO state live in memory. Background jobs start in `start_background_jobs()`, which `app.py` calls directly and `gunicorn.conf.py` calls in `post_worker_init`. Never start them inside `create_app()`, because threads don't survive the `--preload` fork.
- `storage.py` keeps snapshots and identity photos either in the local `uploads/` folder or in a private Supabase bucket with short-lived signed URLs. Retention cleanup (`services.cleanup_snapshots`, `identity.purge_identity`) deletes photos and embeddings after `RETENTION_DAYS` and keeps the similarity scores.
- `access.py` is the only place that decides who may check in: attempts, blocks, unflagging and retakes, per candidate ID (`candidate_key`) and drive. A refused candidate gets a neutral message and a reference code, never a reason. Reviewers' decisions are session log entries (`access.HISTORY`), shown across the attempts as the access history.
- `exam_lock.py` locks an exam, by the drive's `lock_mode`: `strict`, `grace` or `flag_only`. The mode is read from the drive when an exam locks and stored on the lock, never copied into `policy`. In `grace`, `come_back()` is the one place that forgives a brief exit; it uses the server's clock and `session.start_view`, never a duration from the page. `grace_until` is set while a lock can still be forgiven, and reviewers aren't asked until it's cleared. A lock that waits is lifted only by a reviewer (`admin._unlock`). A locked session has `lock_id` set and `paused_since` stops its clock; `authed_session` refuses it with `exam_locked` unless a view passes `allow_locked=True`. Don't add another candidate endpoint that unlocks, or one that sends or saves anything while locked. `heartbeats.py` locks a page that goes quiet, and `outages()` groups those for unlocking together.
- Questions are sent one at a time by `POST …/questions/<id>/open`; `/paper` is an outline without any text. `question_clock.py` keeps `session.question_log`: each question's time limit, and the time spent on it. Its times are exam seconds, which stop while the exam is stopped.
- `event_text.detail()` is the only place an event's details are put into words; the session page, the live updates and the PDF all show it. Event meta comes from the candidate's page, so treat it as untrusted.
- Domain modules: `exams.py` and `grading.py` (papers, answers, marking), `draws.py` (how a section's draw is spread across topics and difficulties), `question_bank.py` (import by external ID, export), `identity.py` (liveness, the enrolled reference, periodic checks, roster photos), `resume.py` (emergency resume requests), `text_version.py` (questions as text for a screen reader), `ai_browsers.py` and `answer_patterns.py` (signals that cost no points), `audit.py` (the warnings-and-decisions log).

### Database migrations

- Alembic migrations in `intelliproctor/migrations/versions/` run on every app start (`database.prepare_database`). They run in one transaction under a Postgres advisory lock, because Render's free plan has no pre-deploy step. A database from version 2 has no `alembic_version` table; it is stamped `0001_v2` and then upgraded. On Postgres, start-up also enables row-level security on every table.
- Migrations may only add. `tests/test_migrations.py` fails on any drop, alter or rename, on an `add_column` that is neither nullable nor has a server default, on a revision id longer than 32 characters, and on any difference between the models and the migrated schema. Generate revisions with `scripts/db_revision.py`, which diffs against a scratch database built from the existing migrations, and read the result before committing.

### Browser (`intelliproctor/static/js/`, plain ES modules, no build step)

- `templates/candidate/privacy.html` (`/privacy`, public) says the README's Privacy section to candidates. Change both when what's kept or deleted changes.
- The candidate flow is one page (`templates/candidate/index.html`). `candidate/main.js` steps through details → setup check → identity → calibrate → exam, so the camera stream and the loaded models carry through every step.
- `proctor.js` wires everything together. The detectors (`detectors/`: MediaPipe face landmarks on the main thread; YOLOv8n and SFace in `vision-worker.js` via ONNX Runtime Web; Web Audio; browser events) produce per-frame conditions in `engine/signals.js`. `engine/rules-engine.js` turns those into start, end and instant events. `uploader.js` delivers them in order with retry, and sends a snapshot only after its event exists on the server. Open events are re-sent with their duration so far on a 15 s heartbeat.
- `engine/leave-watch.js` decides when the exam locks, from what `detectors/browser-events.js` and `detectors/overlays.js` measure. The candidate page has only `.skip-link`, `.topbar` and `#main` in its body, and no frames, custom elements or shadow roots: anything else counts as added by an extension, so extend `OURS` in `overlays.js` if you add a top-level part.
- Question text goes on canvases (`candidate/question-canvas.js`), never into the DOM, an `aria-label` or a `data-` attribute, except in the text version. Never log it either.
- `engine/` must stay free of DOM and network code; its tests in `tests/js/` run it under Node.
- Third-party code: Chart.js, Socket.IO client and fonts are vendored under `static/vendor/<name>@<version>/`. The MediaPipe and ONNX Runtime WASM bundles load from jsDelivr at versions pinned in `lib/config.js`, the only external origin the CSP allows. The models are in `static/models/`. Files under `/static/models/` and `/static/vendor/` are served with a one-year `immutable` cache, so a changed file needs a new name or a new versioned folder.
- The CSP has no `'unsafe-inline'`, so templates can't use inline `<script>`, `<style>` or `style=` attributes. Put that code in `static/js` and `static/css`.
- The YOLO model is exported from `models/yolov8n.pt` with `scripts/export_yolo.py` (needs `requirements-ml.txt`). The ML toolchain is never installed on the server.

## Working in this repo

- The owner pushes, deploys (Render + Supabase) and handles every account and secret. Don't push, create accounts or enter credentials; give the steps instead.
- Work is planned in phase briefs, the untracked `CLAUDE_CODE_PROMPT*.md` files at the root: commit after each phase and stop at the checkpoints the brief marks. Stage explicit paths, and keep the briefs, `venv/`, `.env`, `models/*.onnx` and `reports/*.pdf` out of commits.
- User-facing text (UI, README, error messages) is plain and short, in the second person, with typographic apostrophes (’). Candidates never see a score; flags are worded as prompts for a reviewer, not as accusations.
