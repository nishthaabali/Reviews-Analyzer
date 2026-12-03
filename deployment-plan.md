# Deployment plan: API on Railway, dashboard on Vercel, weekly trigger from GitHub Actions

> **Status (2026-12-03): Build 1 and Build 2 code done (§3–§4, §12); nothing is deployed.** Everything from §5 on is manual setup. This puts implementation-plan.md P17 into practice (decision **D14**), together with F7 items 4–5. It follows the hosting rules in implementation-plan.md §2.8 and Railway's current docs (checked 2026-12-03). The `gmail-docs` MCP server is already on Vercel and doesn't change.
>
> **Revised 2026-12-03:**
> - The weekly schedule comes from a **GitHub Actions workflow**, every Monday at 09:00 IST. The action only **triggers** the run; the analysis itself runs on Railway (§3.1, §4).
> - **Code-trace review:** the fixes C1–C3, R1–R6 and O1–O3 are folded in below. Each is tagged where it applies, e.g. *(C1)*. §11 has the status definitions both plans share.
> - **Single scheduler (later the same day):** GitHub Actions is the **only** scheduler, for local use too. Windows Task Scheduler, `pulse scheduled-run`, `scripts/run_week.cmd` and `scripts/schedule_weekly.ps1` are removed (§3.0). The hosted backend handles execution, window validation, idempotency and delivery.

## 1. Target setup

```
 GitHub Actions: weekly-analysis.yml
   cron Mon 03:30 UTC (= 09:00 IST), retries every 3 h until Thu 09:00 IST
   Thu 09:30 IST: completion check (finalised + Doc generated + draft drafted)
   │  POST /api/v1/schedule/trigger              (Authorization: Bearer PULSE_ADMIN_TOKEN)
   │  GET  /api/v1/status, /analyses/{w}/report/delivery   (completion check)
   │
   │            stakeholder's browser
   │              │ static site               │ GET /api/v1/... (no credentials, CORS)
   │              ▼                           ▼
   │   Vercel: frontend/ (Vite build)   Railway: one service, built from the Dockerfile
   │   https://<app>.vercel.app         https://<api>.up.railway.app
   └─────────────────────────────────►    pulse serve
                                            ├─ FastAPI: dashboard routes (public, GET)
                                            │           operator routes (admin token)
                                            │           + schedule trigger (new, operator)
                                            └─ job worker: runs `pulse run` as a subprocess
                                               (an `analysis` job with deliver: true),
                                               pauses on the Groq cap and resumes by itself
                                          volume mounted at /data
                                            pulse.db, backups/, runs/, raw/, clean/,
                                            embeddings/, models/, logs/, out/
                                                 │
                     ┌───────────────────────────┼─────────────────────────┐
                     ▼                           ▼                         ▼
               Google Play (public)     Groq (LLM, scrubbed text)   gmail-docs MCP (Vercel)
                                                                    Doc append + Gmail draft
```

**Each part's job:**
- **GitHub Actions** is the clock. It sends one authenticated request and finishes in seconds. It never sees review text, the database or the Groq key.
- **Railway** runs one always-on process: the API and the job worker. Its only persistent storage is one volume at `/data`.
- **Vercel** serves only static files. The browser calls the Railway API directly, and the site holds no token.
- **One scheduler, one executor.** GitHub Actions is the only thing that starts a run on a clock, and Railway is the only place a scheduled run executes. There's no Windows task, no cron and no clock inside the server (§3.0).

## 2. What's ready and what's missing

"Ready" means checked in the code on 2026-12-03, with the file named.

| Item | State | Needed for deploy |
|------|-------|-------------------|
| `pulse run` without `--dry-run`: ingest → clean → themes → classify → write → validate (finalises the week) → deliver, under the week's lease; finished stages are skipped, and a finalised week skips straight to delivery | Ready ([main.py `run`](src/pulse/main.py), [report/service.py `finalize_validated`](src/pulse/report/service.py), [store/stages.py](src/pulse/store/stages.py)) | Run it as the scheduled job (§3.2) |
| Delivery record: append marked `pending` before the MCP call and `appended` after; master Doc saved the moment it's created; draft only after the append | Ready ([delivery/executor.py](src/pulse/delivery/executor.py)) | Nothing |
| Job queue and worker: one active job per week and kind; exit 75 → `paused` → resumes at `retry_after`; a graceful stop re-queues; an orphan is resumed once, then `interrupted` | Ready ([jobs/queue.py](src/pulse/jobs/queue.py), [jobs/worker.py](src/pulse/jobs/worker.py)) | Reused by the scheduled run |
| Week lease: 120 s, renewed while working; the CLI and the worker both take it | Ready ([store/lease.py](src/pulse/store/lease.py)) | Nothing |
| Dashboard serves only finalised weeks; "latest" = newest finalised; finalising is one transaction | Ready ([analytics/base.py](src/pulse/analytics/base.py), [store/db.py `finalize`](src/pulse/store/db.py)) | Nothing |
| Operator route `GET /analyses/{week}/report/delivery`: Doc and draft status (`generated`, `drafted`, `failed`, `unknown`, `pending`, `not_requested`) | Ready ([api/routes/reports.py](src/pulse/api/routes/reports.py), [api/service.py `report_status`](src/pulse/api/service.py)) | Used by the completion check (§4) |
| `pulse serve` honours `$PORT` and `--host`; `PULSE_<SECTION>__<KEY>` env overrides beat `config.yaml`; `GET /api/v1/health` | Ready ([main.py `serve`](src/pulse/main.py), [config.py](src/pulse/config.py)) | Nothing |
| `frontend/vercel.json`: SPA rewrites, CSP, security headers | Ready | Tighten the CSP to the real Railway host (§7) |
| **Schedule trigger route** | **Done 2026-12-03** ([api/routes/schedule.py](src/pulse/api/routes/schedule.py), [trigger.py](src/pulse/trigger.py)) | §3.1 *(C3, R1, O1, O2)* |
| **Delivering `analysis` job** (`deliver: true`) | **Done 2026-12-03** in the worker ([jobs/worker.py `default_command`](src/pulse/jobs/worker.py)). Nothing queues it until the trigger route exists. | §3.2 *(C1)* |
| **Draft de-duplication and unknown-draft handling** | **Done 2026-12-03** ([delivery/service.py](src/pulse/delivery/service.py)) | §3.3 *(R2)* |
| **Volume guard, `pulse backup`, `pulse restore`** | **Done 2026-12-03** ([store/volume.py](src/pulse/store/volume.py), [store/backup.py](src/pulse/store/backup.py)) | §3.4 *(R5, R6)* |
| `Dockerfile`, `.dockerignore`, `railway.toml` | **Done 2026-12-03** (the Docker build itself is untested: no Docker on this PC) | §3.5 *(R3)* |
| **GitHub Actions workflow** `weekly-analysis.yml` | **Done 2026-12-03** | §4 *(C2, O3)* |
| **Local scheduler removed:** `pulse scheduled-run`, `scripts/run_week.cmd`, `scripts/schedule_weekly.ps1` | **Done 2026-12-03.** "Needs a person" now lives in [trigger.py](src/pulse/trigger.py). The task was never installed. | §3.0 |
| Git repository + GitHub remote | Missing: this folder isn't a Git repo | §5 |
| Real client IP behind Railway's proxy (share-link rate limit) | Missing as config | Set `FORWARDED_ALLOW_IPS=*` (uvicorn reads it). No code change. |

### Why the schedule is split this way

**A Railway cron service can't run it.**
- Railway's docs say each service can have only one volume, and they don't say a volume can be shared between services. A cron service would have its own empty disk and couldn't see `pulse.db`.
- Railway cron expects the process to exit, but a run can take hours on Groq's free tier.

**A GitHub Actions job can't run the analysis itself.**
- A GitHub-hosted job stops after 6 hours, and W48 took about 13 hours on the Groq free tier.
- The runner has no access to the Railway volume, so it can't see the database or the master Doc ID.
- The runner would also hold the review text and the Groq key, which this project keeps on one machine.

**So the action only triggers, and Railway does the work.** The trigger is idempotent (§3.1), so GitHub's late or skipped runs are covered by the 3-hourly repeats.

## 3. Build 1: server changes (local, before any deploy)

### 3.0 One scheduler: remove the local one *(D14, revised 2026-12-03)*

**The rule:** a run starts on a clock only when GitHub Actions calls `POST /api/v1/schedule/trigger`. The hosted backend decides everything else: the week, the window, idempotency and delivery. Nothing else has a clock, on your PC or on Railway.

| How a run can start | Kind | Allowed |
|---------------------|------|---------|
| `weekly-analysis.yml` cron → trigger route | Automatic | **Yes: the only automatic path** |
| `gh workflow run weekly-analysis.yml` (or the Actions tab) → trigger route | Manual, same rules | Yes |
| `curl -X POST …/schedule/trigger` with the admin token, against Railway or a local `pulse serve` | Manual, same rules | Yes, for testing |
| `pulse run --week W` (`--dry-run` skips delivery) | Manual, direct, no window check | Yes, for development and repairs (see "Local delivery after cutover") |
| Windows Task Scheduler, cron, a Railway cron service, a timer inside `pulse serve` | Automatic | **No** |

**Not a second scheduler:** the job worker resumes a *paused* job at its `retry_after`, and on start-up resumes an orphaned job once. Both continue a job the trigger already queued; neither creates one. Only the next trigger re-queues a *failed* job.

**Code changes** (Build 1, step 1 in §13):

| Where | Change |
|-------|--------|
| [src/pulse/main.py](src/pulse/main.py) | Delete the `scheduled-run` command and `EXIT_NEEDS_ATTENTION`. Move `_needs_attention` into the trigger's decision module (§3.1). Update the module docstring and the `schedule` command's docstring, which name Task Scheduler. |
| [scripts/run_week.cmd](scripts/run_week.cmd), [scripts/schedule_weekly.ps1](scripts/schedule_weekly.ps1) | Delete both |
| [src/pulse/schedule.py](src/pulse/schedule.py), [config.py](src/pulse/config.py) `ScheduleConfig`, [api/app.py](src/pulse/api/app.py), `config.yaml` → `schedule:` comments | Docstrings and comments only: the trigger route enforces these times, GitHub Actions fires them, the dashboard displays them. No logic change. |
| [tests/test_observability.py](tests/test_observability.py) | Delete the four `scheduled-run` tests (13 → 9). Each case moves to the trigger tests (§12): delivered week → row 2; needs a person → row 3; paused week → row 4 (`active`) plus the worker's resume; unfinished previous week → the `schedule.previous_unfinished` log. |
| New test: workflow vs config | Parse `.github/workflows/weekly-analysis.yml` and check that its trigger cron lines give exactly the times from `schedule.first_trigger` to `retry_window_end`. This turns "change both in one commit" into a CI check. |
| [.github/workflows/ci.yml](.github/workflows/ci.yml) | Comment only. Keep the Windows leg (development happens on Windows), and drop "the weekly run is scheduled on Windows". |
| README §3–§6 | §4 becomes "Weekly schedule (GitHub Actions)": the workflow, the trigger's answers, manual dispatch, disabling it. Remove `scheduled-run` from the command table, the `data/logs/scheduled.log` row and the "exit 3" troubleshooting row. That row becomes the trigger's `needs_attention`. |
| api.md | The intro and `/status` → `next_run_at` name the workflow, not Task Scheduler. The "Today the weekly schedule is Windows Task Scheduler…" paragraph gives way to the trigger route's entry. |
| architecture.md (Scheduling row), edge-case.md (EC-RUN-02, EC-RUN-03), docs/acceptance.md (`scheduled-run` evidence) | Point to the workflow. EC-RUN-03 ("machine asleep") becomes "GitHub delays or skips a scheduled run". |

**What stays:**
- `pulse run` and `pulse deliver`;
- `pulse schedule`, which prints the window as JSON and is useful for checking the cron lines;
- the time functions in `schedule.py`, which the route and `GET /status` use.

**Local development:** nothing is scheduled on your PC, before or after cutover.
- To test the trigger, run `pulse serve`, then `curl -X POST -H "Authorization: Bearer <token>" http://localhost:8000/api/v1/schedule/trigger`. Outside the window it answers `outside_window`. Tests with a frozen clock cover every decision row.
- To test the pipeline, run `pulse run --week W --dry-run`.

**Local delivery after cutover:** the record that a week was delivered lives in each database, so your local `data/pulse.db` can't see what Railway delivered. A local `pulse run` without `--dry-run` could append a week that Railway already appended. After cutover, run local analyses with `--dry-run` only, and deliver or repair inside `railway ssh` (§9). **Guard (open decision 7, decided 2026-12-03):** at cutover, `PULSE_MCP_TOKEN` is removed from your PC's `.env` (§8 step 1). Without it, local delivery stops before any MCP call ("no MCP token"), so a forgotten `--dry-run` can't duplicate a Doc section or a draft.

**Between now and cutover there's no automatic schedule at all.** The workflow stays disabled (§5) and no Windows task exists (checked 2026-12-03). A week before cutover runs only if you start it with `pulse run --week W`.

### 3.1 Schedule trigger route `POST /api/v1/schedule/trigger` *(D14; C3, R1, O1, O2)*

**This narrows D13.** D13 says "the API has no route that starts an analysis". D14 adds one operator-only exception so an external clock can fire the schedule. The dashboard is unchanged: it stays `GET`-only and holds no token.

**What the route is:**
- an operator route: it requires `PULSE_ADMIN_TOKEN` (`401` without it, and with a share token);
- CORS doesn't allow it, so no browser can call it;
- `503` if the job worker isn't running;
- no body and no query parameters. The week is always `W = schedule.run_week_at(now)` (IST), computed on the server. The caller can't choose a week or force a re-run.
- The window is the one `GET /status` reports, from `config.yaml` → `schedule:`. It runs from `first_trigger(W)` (Monday 09:00 IST) up to `retry_window_end(W)` (3 days later).

**Decision order.** The first matching row wins:

| # | Condition | Response | Effect |
|---|-----------|----------|--------|
| 1 | `now` is outside W's window | `200 {"action": "skipped", "reason": "outside_window"}` | None |
| 2 | `run.status` of W is `done` (the `delivered` stage completed) | `200 … "reason": "delivered"` | None |
| 3 | **Needs a person** (§11): the run is `aborted`, **or** an append is left `pending`, **or** the last draft outcome is `unknown` (§3.3) | `200 … "reason": "needs_attention"` | None. It is **not** `/status`'s `needs_attention` state *(C3)*. |
| 4 | Any job for W is `queued`, `running` or `paused` (any kind) | `200 … "reason": "active", "job_id": …` | None |
| 5 | W's lease is held by another process | `200 … "reason": "busy"` | None |
| 6 | W already has **3** delivering `analysis` jobs that ended `failed` | `200 … "reason": "too_many_failures"`, logged at error level | None. The completion check (§4) then fails, and you look at it *(R1)*. |
| 7 | Otherwise | `202 {"action": "queued", "run_week": W, "job_id": …}` | One `analysis` job with `deliver: true` (§3.2) |

- **Two triggers at once** (cron plus a manual run): the queue's unique index rejects the second enqueue (`JobConflict`). The route answers row 4 (`200 active`), never `409` or `500` *(O2)*.
- **"Delivered"** means `run.status = done`, never "finalised". A week is finalised at validation, before delivery *(C3)*.
- **Where the logic lives:** the decision order is a plain function in a new module, `src/pulse/trigger.py`. It takes the store, the queue and the clock and returns the decision; the route only calls it and turns the result into HTTP. This makes every row testable with a frozen clock.
- **Needs a person** is one function in that module: `_needs_attention`, moved out of `main.py`, plus the draft rule from §3.3 *(C3)*. With `scheduled-run` deleted (§3.0), the trigger is its only caller.
- **Failure count** (row 6): only jobs that ended `failed` count. `paused`, `cancelled` and `interrupted` don't: a pause is the Groq cap, and an interruption is the platform.
- **Logs:**
  - every call is logged as a `schedule.trigger` event with `run_week`, `action` and `reason`, never the token;
  - on rows 6 and 7, if the previous week isn't `done`, it also logs `schedule.previous_unfinished`. This warning used to come from `scheduled-run` *(O1)*.

### 3.2 The delivering job: `analysis` with `deliver: true` *(C1)*

**No new job kind.** The `job` table only accepts `analysis`, `report_doc` and `report_draft` (a database CHECK constraint), and "one active job" is enforced per kind. So the scheduled run is an **`analysis` job with a `deliver: true` parameter**, stored the way report-draft jobs store `draft_to`.

1. **The worker's command** for an `analysis` job ([jobs/worker.py `default_command`](src/pulse/jobs/worker.py)):

   | Job | Command |
   |-----|---------|
   | `deliver` not set (P14, unchanged) | `pulse run --week W --result-json <path> --dry-run` |
   | `deliver: true` (D14) | `pulse --log-file <data_dir>/logs/W.jsonl run --week W --result-json <path>` |

   - Without `--dry-run`, `pulse run` finishes the pipeline and delivers.
   - `--log-file` writes the per-week JSON log, `<data_dir>/logs/W.jsonl`, which `scheduled-run` used to write *(O1)*.
2. **Exit codes:** the existing P14 contract, unchanged:
   - `0` → `succeeded`;
   - `75` → `paused`, then it resumes at `retry_after`;
   - `1` → `failed`, and the next trigger re-queues it, up to the row-6 cap;
   - `130` → re-queued (one resume).

   "Needs a person" isn't an exit code here. The route decides it before queueing (§3.1 row 3).
3. **Nothing else enqueues `analysis` jobs** (`POST /analysis-jobs` was removed by D13). So `GET /status` already counts the scheduled job: its `current_run` reads `kind = 'analysis'`. No `/status` change is needed.
4. **The delivery driver:** `pulse run`'s default, the LLM delivery agent with the direct-call fallback (unchanged). The agent spends a few LLM calls on each delivery attempt; this is kept on purpose (O4 in the review).

### 3.3 Gmail drafts: no blind duplicates *(R2)*

**The two ways a duplicate can happen today:**
- The draft ID is saved only after MCP replies. If the process is killed between Gmail saving the draft and the `delivered` stage completing, the retry starts with no draft ID (`DeliveryExecutor.draft_id = None`) and creates a second draft.
- If `create_draft` times out (for example a Vercel cold start), the draft may exist with no ID recorded. The `delivery_event` is marked `unknown` and the run fails. The next run then creates another draft.

**Changes** (smallest set; no schema change):
1. **Reuse a recorded draft.** In `_deliver` ([delivery/service.py](src/pulse/delivery/service.py)), on the full-delivery path (`pulse run`, and `pulse deliver` without `--only`), start the executor with `draft_id = artifact.draft_id` when:
   - the week needs no new append: its section is `appended` and the note hash is unchanged;
   - and `--force` isn't set.

   A recorded draft is then never re-created. A revised section (`--force`, or a changed note) still gets a new draft, as today. The operator's `--only draft` path and `POST …/report/draft` keep making a new draft on purpose. A new draft replaces the stored ID; the old one stays in Gmail, as documented in api.md.
2. **An unknown draft outcome stops delivery instead of retrying.** Before any MCP call, `_deliver` checks the week's last `email` `delivery_event`. If it is `unknown`, or still `pending` (a call that never confirmed), and no draft ID was recorded after it:
   - it raises `DeliveryError`: "the last draft of W did not confirm; check Gmail Drafts, then `--confirm-draft` or `--retry-draft`";
   - the run goes `delivery_failed`;
   - the report status shows email `unknown` (already the case: [api/service.py `report_status`](src/pulse/api/service.py));
   - the trigger skips the week as needs a person (§3.1 row 3), and the completion check fails (§4).

   This mirrors how an unknown append is handled today.
3. **The operator resolves it with two new `pulse deliver` flags:**

   | Flag | When | Effect |
   |------|------|--------|
   | `--confirm-draft` | The draft **is** in Gmail Drafts | Records the draft as present with the marker ID `confirmed-by-operator`, adds a `succeeded` email `delivery_event`, and completes `delivered` if the section is appended. Email status becomes `drafted`. |
   | `--retry-draft` | The draft **is not** there | Clears the block and creates one new draft |

   Neither can be combined with `--only`, `--force`, `--confirm-append` or `--reset-master-doc`.
4. **`POST /analyses/{week}/report/draft`** answers `409 needs_check` while email status is `unknown`, like the Doc route already does for an unknown append.

**What remains:** if a draft call times out *and* Gmail did save it, there is no automatic way to know. The MCP server has no tool to list drafts, and the allowlist stays at three tools. The week waits for a person, who looks in Gmail Drafts once. That's the trade-off: one manual check instead of a possible duplicate.

### 3.4 Data safety in code *(R5, R6)*

1. **Volume guard** *(R5)*: a new setting `storage.require_mount`, default `null`. On Railway, `PULSE_STORAGE__REQUIRE_MOUNT=/data`. When it's set:
   - `pulse serve` refuses to start, and `pulse doctor` reports an error, unless the path is a mount point (`os.path.ismount`) and `storage.db_path`, `data_dir` and `out_dir` all lie under it;
   - without the volume, the service fails its deploy instead of quietly writing `pulse.db` to a disk that is wiped on the next deploy.
2. **`pulse backup [--label L]`** *(R6)*: a consistent copy that works with WAL.
   - **How:** it opens the live database read-only and copies it with SQLite's online backup API (`sqlite3.Connection.backup`) into `<data_dir>/backups/pulse-<UTC timestamp>-<label>.db.tmp`.
     - The backup API reads a consistent snapshot through SQLite's own locking, including transactions still in the WAL file. It's safe while the API and a run are using the database.
     - The live `.db` file is **never** copied directly: on its own it can miss recent writes, which are still in `-wal`.
   - **Then, on the copy:**
     1. set `PRAGMA journal_mode = DELETE`, so it's one self-contained file;
     2. run `PRAGMA integrity_check`, which must return `ok`;
     3. record the row counts of `run`, `review`, `pulse` and `delivery_event`;
     4. rename it atomically to `.db`.
     - A failed check deletes the copy, and the command exits `1`.
   - **When it runs:**
     - **automatically**, by the job worker, before the **first** attempt of every `deliver: true` job, with label `pre-W`. Resumes and retries don't back up again.
     - **by hand**, before risky operations and for the monthly off-platform copy (label `manual` or `offsite`).
   - **Retention:** after each successful backup, keep the newest **4** `pre-*` and the newest **3** of every other label; delete the rest.
     - 4 weekly backups cover a month.
     - Backups contain review text, so this keeps text at most about 4 weeks past `storage.retention_weeks` (12). See §13, open decision 4.
3. **`pulse restore --from FILE`** *(R6)*:
   1. It refuses if any job is `running` or the week lease is held.
   2. It checks `FILE` with `PRAGMA integrity_check`.
   3. It takes a `pre-restore` backup of the current database.
   4. It copies `FILE` into the live database with the same backup API, so connections stay valid.
   5. It prints the row counts before and after.

   Restart the service afterwards, so the worker and queue start from the restored state.

### 3.5 Container and Railway config (new files at the repository root) *(R3)*

**`Dockerfile`**: Python 3.12, which is what CI runs.

```dockerfile
FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /app
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install .
COPY config.yaml ./
# /data is the Railway volume (storage paths are set by PULSE_STORAGE__* variables).
CMD ["pulse", "serve", "--host", "0.0.0.0"]
```

- `pyproject.toml` names `README.md` as its readme, so the build needs that file.
- The port comes from `$PORT`, through the `--port` option's env var.
- The exec-form `CMD` makes `pulse` the process that receives Railway's `SIGTERM`, so the graceful stop below works.

**`.dockerignore`**: keeps secrets, review text and local tooling out of the image.

```
.env
.env.*
data/
out/
.venv/
.github/
frontend/
evals/
tests/
stitch_pulsator_review_intelligence_dashboard/
**/__pycache__/
.pytest_cache/
.ruff_cache/
```

**`railway.toml`**: config as code.

```toml
[build]
builder = "DOCKERFILE"
dockerfilePath = "Dockerfile"
watchPatterns = ["src/**", "config.yaml", "pyproject.toml", "Dockerfile", "railway.toml"]

[deploy]
healthcheckPath = "/api/v1/health"
healthcheckTimeout = 120
restartPolicyType = "ON_FAILURE"
restartPolicyMaxRetries = 5
drainingSeconds = 60        # time between SIGTERM and SIGKILL (R3)
# overlapSeconds is deliberately not set: two containers must never share the SQLite volume.
```

- **Why `drainingSeconds = 60`** *(R3)*:
  - On `SIGTERM` the server stops the job worker, waiting up to 30 s. The worker sends the running `pulse` subprocess `SIGINT`, and after 10 s `SIGTERM`. The subprocess saves its result and releases the lease.
  - The job is re-queued **without** using its single automatic resume (`MAX_RESUMES = 1`).
  - If Railway killed the container sooner, the job would count as an orphan. A second such kill makes it `interrupted`, and an append in flight would be left `pending`.
  - Railway's default draining time wasn't stated in the docs read, so it's set explicitly.
- **Deprecation:** Railway marks config-as-code files as deprecated in favour of "Infrastructure as Code", and says they keep working until 2027-01-01. Before then, move these settings to their replacement or set them in the dashboard.
- **Dashboard-only settings:** volumes, replicas and Serverless can't be declared in this file (§6.1).
- **What doesn't redeploy the API:** `watchPatterns` leaves out `.github/**` and `frontend/**`, so editing the workflow or the dashboard doesn't redeploy it.

### 3.6 Small config changes *(R4)*

1. **Pin the master Doc** *(R4)*: on Railway, set `PULSE_DELIVERY__MASTER_DOC=<the master Doc ID>`.
   - Find the ID with `pulse status --week 2026-W48`.
   - The configured value always wins over the stored one ([delivery/service.py `resolve_master`](src/pulse/delivery/service.py)).
   - If the database is ever recreated, the next delivery still appends to the same Doc instead of creating a new one. Recreation could come from:
     - a missing volume;
     - automatic recovery from a corrupt file ([store/db.py `_move_aside`](src/pulse/store/db.py));
     - a restore from an old backup.
2. **`config.yaml` → `delivery.draft_to`** holds your personal email address. A public GitHub repo would publish it. Either:
   - keep the repository **private** (recommended); or
   - replace the address with a placeholder and set `PULSE_DELIVERY__DRAFT_TO` on Railway and in your local `.env`.
3. **Leave `api.cors_origins` and `share.frontend_base_url` in `config.yaml` at their localhost values.** On Railway they're overridden by variables (§6.1).
4. **`config.yaml` → `schedule:` stays the source of truth** for the window the server enforces and the "next run" the dashboard shows. The workflow's cron lines (§4) must match it. If you change `schedule:`, change the cron lines in the same commit; a CI test fails if they drift apart (§3.0).

### 3.7 Exit check for Build 1

- `scripts\check.cmd` passes: ruff and the full offline suite, including the new tests in §12 ("Tests required before deployment").
- `pulse openapi --out docs/openapi.json` and `npm run gen:api` are re-run. The frontend doesn't use the new route; this keeps CI's "API types match" check green.
- `npm run check` passes in `frontend/`.
- api.md (trigger route, `409 needs_check` on the draft route), README §3 to §6 (new flags and commands, the GitHub Actions schedule, no Task Scheduler), and implementation-plan P14, P15 and P17 status lines are updated.
- `pulse --help` no longer lists `scheduled-run`, and `scripts/` holds only `check.cmd`.
- **Local Docker smoke test** (optional, needs Docker Desktop):

  ```powershell
  docker build -t pulse-api .
  docker run --rm -p 8000:8000 -e PORT=8000 -e PULSE_ADMIN_TOKEN=<32+ chars> -e PULSE_STORAGE__DATA_DIR=/data -e PULSE_STORAGE__DB_PATH=/data/pulse.db -e PULSE_STORAGE__OUT_DIR=/data/out pulse-api
  curl http://localhost:8000/api/v1/health
  curl -X POST -H "Authorization: Bearer <32+ chars>" http://localhost:8000/api/v1/schedule/trigger
  ```

  The trigger answers `outside_window` unless it's Monday–Thursday morning IST.

## 4. Build 2: GitHub Actions weekly scheduler *(C2, O3)*

**New file `.github/workflows/weekly-analysis.yml`.**
- GitHub cron is always **UTC**, so Monday 09:00 IST is `30 3 * * 1`.
- The retry triggers repeat every 3 hours until Thursday 09:00 IST (03:30 UTC), matching `retry_every_hours: 3` and `retry_for_days: 3`. The window excludes its end, so the last trigger is Thursday 00:30 UTC (24 in all, the same as `schedule.triggers()`).
- **As built:** the completion check is an inline Python step (`shell: python`, standard library only) instead of `curl` + `jq`, with the same rules and messages, so `tests/test_trigger.py` runs it offline against a fake API. The file in the repository is the source of truth; the YAML below is the original sketch.
- The half-hour minute also avoids GitHub's busiest time, the top of the hour.

```yaml
# Weekly review analysis: the schedule's clock (implementation-plan D14). It only asks the
# Railway API to start the current week's run; the analysis runs on Railway.
# Keep the cron lines in step with config.yaml -> schedule: (Monday 09:00 IST, every 3 h for 3 days).
name: weekly-analysis

on:
  schedule:
    - cron: "30 3,6,9,12,15,18,21 * * 1"     # Mon 09:00 IST, then every 3 h
    - cron: "30 0,3,6,9,12,15,18,21 * * 2,3" # Tue-Wed, every 3 h
    - cron: "30 0 * * 4"                     # Thu, the last retry (the window ends 09:00 IST)
    - cron: "0 4 * * 4"                      # Thu 09:30 IST: completion check
  workflow_dispatch:                         # manual trigger (same rules: the server decides)

permissions: {}                              # the jobs need no GitHub token scopes

concurrency:
  group: weekly-analysis
  cancel-in-progress: false

jobs:
  trigger:
    if: github.event.schedule != '0 4 * * 4'
    runs-on: ubuntu-latest
    timeout-minutes: 10
    environment: production
    steps:
      - name: Ask the API to start this week's analysis
        env:
          API: ${{ vars.PULSE_API_URL }}
          TOKEN: ${{ secrets.PULSE_ADMIN_TOKEN }}
        run: |
          # Retries cover a Railway redeploy (connection refused, 502/503/504) but not a bad
          # token or URL (4xx), which fail at once (O3).
          body=$(curl -sS --fail-with-body --retry 6 --retry-delay 30 --retry-connrefused \
            --max-time 30 -X POST -H "Authorization: Bearer $TOKEN" \
            "$API/api/v1/schedule/trigger")
          echo "$body"
          { echo "### Schedule trigger"; echo '```json'; echo "$body"; echo '```'; } >> "$GITHUB_STEP_SUMMARY"

  completion-check:
    if: github.event.schedule == '0 4 * * 4'
    runs-on: ubuntu-latest
    timeout-minutes: 5
    environment: production
    steps:
      - name: Fail (and notify) unless this week is finalised AND delivered
        env:
          API: ${{ vars.PULSE_API_URL }}
          TOKEN: ${{ secrets.PULSE_ADMIN_TOKEN }}
        run: |
          get() { curl -sS --retry 6 --retry-delay 30 --retry-connrefused --max-time 30 "$@"; }
          status=$(get --fail-with-body "$API/api/v1/status")
          week=$(echo "$status" | jq -r '.data.current.run_week')
          state=$(echo "$status" | jq -r '.data.current.state')
          code=$(get -o delivery.json -w '%{http_code}' -H "Authorization: Bearer $TOKEN" \
            "$API/api/v1/analyses/$week/report/delivery")
          if [ "$code" = "404" ]; then
            echo "::error::$week is not finalised (dashboard state '$state'). Run 'pulse status --week $week' (README section 6)."
            exit 1
          fi
          [ "$code" = "200" ] || { echo "::error::delivery status returned HTTP $code"; exit 1; }
          doc=$(jq -r '.data.doc.status' delivery.json)
          email=$(jq -r '.data.email.status' delivery.json)
          echo "$week: state=$state doc=$doc email=$email"
          { echo "### $week"; echo "state=$state, doc=$doc, email=$email"; } >> "$GITHUB_STEP_SUMMARY"
          if [ "$doc" != "generated" ] || [ "$email" != "drafted" ]; then
            echo "::error::$week is finalised but not delivered (doc=$doc, email=$email). unknown: check the Doc or Gmail Drafts, then --confirm-append / --confirm-draft; failed: pulse deliver --week $week; pending: still delivering."
            exit 1
          fi
```

**Setup in GitHub** (repo → Settings):

| Where | Name | Value |
|-------|------|-------|
| Environments | `production` | Optional protection, e.g. only the default branch can deploy to it |
| Environment secret | `PULSE_ADMIN_TOKEN` | The **same** value as the Railway variable (§6.1). Never in the workflow file or logs. |
| Environment variable | `PULSE_API_URL` | `https://<api>.up.railway.app`, with no trailing slash |

**How it behaves:**
- **Monday 09:00 IST:** the first call queues the week (`202 queued`).
- **Later calls:** they answer `active` while it runs or waits out the Groq cap, then `delivered`. Each costs a few seconds of Actions time.
- **A failed run** (exit `1`, e.g. the MCP server was down): the next call ≤ 3 hours later re-queues it; finished stages aren't redone. After 3 failed jobs the trigger stops with `too_many_failures` (§3.1).
- **Completion check, Thursday 09:30 IST** *(C2)*: it passes only when all three hold:
  1. W is finalised (the delivery route answers `200`, not `404`);
  2. the Doc status is `generated`;
  3. the email status is `drafted`.

  Anything else fails the job, and GitHub emails whoever last edited the workflow's schedule. The message names the state and the next step. `GET /status`'s `completed` alone isn't enough, because it means "finalised", and finalising happens before delivery.
- **Manual run (`workflow_dispatch`):** from the Actions tab or `gh workflow run weekly-analysis.yml`.
  - It runs the trigger job only, with the same rules, so it can't start a week outside its window or re-run a delivered one.
  - Outside the window it answers `outside_window`, which proves the URL and token work.
- **Turning it off:** Actions tab → weekly-analysis → *Disable workflow*, or `gh workflow disable weekly-analysis.yml`. The dashboard keeps working.
  - There's no fallback scheduler. While the workflow is disabled, no week starts by itself; the dashboard shows `missed` once the window has passed.

**GitHub's limits:**

| Limit | Effect | Handling |
|-------|--------|----------|
| Scheduled runs can start late when GitHub is busy, and occasionally don't run | Monday's start may slip | The 3-hourly retries; the server's window decides, not the exact minute |
| Schedules run only from the **default branch** | A workflow on another branch never fires | Merge the workflow to `main` |
| In a **public** repo, schedules are disabled after 60 days without repository activity | The weekly run silently stops | Private repo (recommended); the dashboard shows `missed` |
| A private repo uses the account's Actions minutes | About 25 short runs a week | Well inside the free monthly allowance |

**Exit check for Build 2:**
- the workflow passes `actionlint` (or GitHub's own syntax check on push);
- a manual `workflow_dispatch` against the deployed API returns `outside_window`, or `queued` on a Monday;
- the completion-check script, run by hand against the deployed API with W48's week, passes on W48 (finalised, `generated`, `drafted`).

## 5. Phase 1: Git repository and GitHub

The repository-root `.gitignore` already excludes `.env`, `data/`, `out/` and `.venv/`. `frontend/.gitignore` excludes `node_modules`, `dist` and test output.

1. Initialise and check before the first commit that nothing private is staged:

   ```powershell
   git init
   git add .
   git status --short --ignored        # data/, out/, .env must show as ignored (!!)
   git ls-files | Select-String -Pattern '^(data|out)/|(^|/)\.env$'    # must print nothing
   ```

2. Create a **private** GitHub repository with `main` as the default branch. Push, and check that CI (`.github/workflows/ci.yml`) passes.
3. **Disable the weekly workflow right after the first push:** Actions tab → weekly-analysis → *Disable workflow*. It stays off until cutover (§8). Before its secrets exist it can only fail, but it must not fire against a half-seeded Railway.

## 6. Phase 2: Railway backend

### 6.1 Service setup

| Step | Setting | Value |
|------|---------|-------|
| 1 | Plan | **Hobby** ($5/month, including $5 of usage). The Free plan's 0.5 GB of RAM is below the ~2 GB a run needs (embedding model + k-means). |
| 2 | New project | Deploy from GitHub repo, repository root, Dockerfile builder (from `railway.toml`) |
| 3 | Volume | Add a volume to the service, **mount path `/data`**. 5 GB on Hobby; today's data is about 80 MB. |
| 4 | Replicas | **1**. Railway: "Replicas cannot be used with volumes". SQLite and the single worker need exactly one. |
| 5 | Serverless (formerly App Sleeping) | **Off**. A sleeping service would kill multi-hour runs, and a paused job could never resume. |
| 6 | Networking | Settings → Networking → **Generate Domain** → `https://<api>.up.railway.app` |
| 7 | Backups | Service → **Backups**: turn on **Daily** (kept 6 days) and **Weekly** (kept 27 days). **First confirm the tab exists on Hobby**; the docs read didn't say which plans have it. If it doesn't, §3.4's backups plus the monthly off-platform copy are the only copies. |

**Variables** (Service → Variables). Secrets are never written into the repo.

| Variable | Value | Notes |
|----------|-------|-------|
| `GROQ_API_KEY` | Groq key | Secret |
| `PULSE_MCP_TOKEN` | Bearer token of the `gmail-docs` server | Secret. Same value as your local `.env`. |
| `PULSE_ADMIN_TOKEN` | New 32+ character token: `python -c "import secrets; print(secrets.token_urlsafe(32))"` | Secret. Don't reuse the local one. The same value goes into GitHub (§4). |
| `PULSE_STORAGE__DATA_DIR` | `/data` | On the volume |
| `PULSE_STORAGE__DB_PATH` | `/data/pulse.db` | On the volume |
| `PULSE_STORAGE__OUT_DIR` | `/data/out` | On the volume; otherwise notes are lost on redeploy |
| `PULSE_STORAGE__REQUIRE_MOUNT` | `/data` | The volume guard *(R5, §3.4)* |
| `PULSE_DELIVERY__MASTER_DOC` | The W48 master Doc ID | Pins the Doc *(R4, §3.6)* |
| `PULSE_API__CORS_ORIGINS` | `["https://<app>.vercel.app"]` | JSON list. Set it after §7, once the Vercel URL exists. |
| `PULSE_SHARE__FRONTEND_BASE_URL` | `https://<app>.vercel.app` | Share links point at the dashboard |
| `FORWARDED_ALLOW_IPS` | `*` | uvicorn trusts Railway's `X-Forwarded-For`, so the share rate limit is per visitor |
| `PULSE_LOG_FORMAT` | `json` | One JSON object per line in Railway's log view |
| `PORT` | Only if Railway doesn't inject it: `8000`, plus target port 8000 on the domain | `pulse serve` reads `PORT` |

**Model cache:** the embedding model downloads on the first analysis to `/data/models` (about 65 MB) and stays on the volume across deploys.

### 6.2 First deploy and smoke test

```powershell
curl https://<api>.up.railway.app/api/v1/health          # 200
curl https://<api>.up.railway.app/api/v1/status          # 200; "latest": null until data is moved (§6.3)
curl -i -X POST https://<api>.up.railway.app/api/v1/schedule/trigger   # 401 (no token)
railway ssh                                              # shell inside the running service
  pulse doctor                                           # config, keys, window, paths under /data, mount OK
  pulse doctor --mcp                                     # offered_to_delivery: [create_doc, append_to_doc, create_draft]
  pulse doctor --llm                                     # one small Groq request (uses a little of the daily cap)
```

**Check the volume guard once:** remove `PULSE_STORAGE__DB_PATH` temporarily. The deploy must fail its healthcheck with the guard's message. Then put the variable back.

### 6.3 Move the existing data (W48) to the volume

The hosted dashboard should open on the finalised W48 analysis and keep its history. Do this while the weekly workflow is still disabled.

1. **Locally:** stop `pulse serve` and any `pulse` command. Then make a consistent copy with `pulse backup` (§3.4, built in Build 1, so it exists by this step). Never copy `pulse.db` directly: it runs in WAL mode.

   ```powershell
   .venv\Scripts\pulse backup --label seed      # writes data\backups\pulse-<stamp>-seed.db
   tar -czf seed.tar.gz -C data backups/pulse-<stamp>-seed.db runs raw clean embeddings -C .. out
   ```

   - `models/` is left out because it downloads on its own.
   - `evals/` stays local.
   - `seed.tar.gz` contains review text. Delete it after the upload, and never commit it.

2. **Upload** to the volume with the Railway CLI:

   ```powershell
   railway volume files upload ./seed.tar.gz /seed/seed.tar.gz
   ```

3. **Restore inside the service**, with no job running:

   ```sh
   railway ssh
   cd /data && mkdir -p seed && tar -xzf seed/seed.tar.gz -C seed
   cp -r seed/runs seed/raw seed/clean seed/embeddings /data/ && mkdir -p /data/out && cp seed/out/* /data/out/
   pulse restore --from /data/seed/backups/pulse-<stamp>-seed.db
   rm -rf /data/seed
   ```

   Then restart the service from the dashboard.

4. **Check:**
   - `curl .../api/v1/status` shows `"latest": {"run_week": "2026-W48", …}`;
   - `pulse status --week 2026-W48` (inside `railway ssh`) shows the Doc URL and the draft ID;
   - the Doc ID matches `PULSE_DELIVERY__MASTER_DOC`.

**Known cosmetic issue:** W48's stage records keep the Windows paths they were written with (`raw_path`, `clean_path`, `out_path`). The code rebuilds file paths from `storage.*`, so this affects only what `pulse status` prints. W48 is finalised and isn't re-run.

### 6.4 Restore test (required before cutover) *(R6)*

Both restores must pass before §8.

1. **In place, on Railway:**

   ```sh
   railway ssh
   curl -s localhost:$PORT/api/v1/analyses/2026-W48/overview | jq -S .data | sha256sum   # note the hash
   pulse backup --label test
   ```

   Then make a harmless change: create a share link for W48 with the admin token (api.md → share links). Then:

   ```sh
   pulse restore --from /data/backups/pulse-<stamp>-test.db
   ```

   Restart the service, then check:
   - the share link is gone (`GET …/share-links` is empty);
   - the overview hash is unchanged;
   - `/status` → `latest` is W48.
2. **Off-platform:**
   - Copy the `test` backup to your PC with `scp` through Railway SSH.
   - Run a local `pulse serve` with `PULSE_STORAGE__DB_PATH` pointing at it.
   - Check that the same overview hash comes back.
3. **If Railway Backups exist on your plan,** restore one into a staged volume once and confirm that the service starts on it. Then discard the staged change.

## 7. Phase 3: Vercel frontend

1. **Import** the GitHub repository into Vercel:
   - **Root Directory `frontend`**;
   - framework Vite (also set in `frontend/vercel.json`): build `npm run build`, output `dist`;
   - **Node.js 24.x**, because `package.json` requires `node >= 24`.
2. **Environment variable** (Production, and Preview if you use it):
   - `VITE_API_BASE_URL = https://<api>.up.railway.app`, with no trailing slash.
   - It's read at **build time**, so changing it needs a redeploy.
   - It isn't a secret. Never put `PULSE_ADMIN_TOKEN` in any `VITE_*` variable, because those values are bundled into the site.
3. **Tighten the CSP** in `frontend/vercel.json`: change `connect-src 'self' https://*.up.railway.app` to `connect-src 'self' https://<api>.up.railway.app`. Commit and push.
4. **Deploy** and note the production URL, e.g. `https://<app>.vercel.app`. A custom domain can be added later, but it must then go into both Railway variables below.
5. **Back on Railway:** set `PULSE_API__CORS_ORIGINS` and `PULSE_SHARE__FRONTEND_BASE_URL` to that URL (§6.1). Railway redeploys on a variable change.
6. **Preview deployments:**
   - their random URLs aren't in the CORS list, so their pages load but API calls fail;
   - that's acceptable;
   - if you need working previews, assign a fixed preview domain and add it to `PULSE_API__CORS_ORIGINS`.

### Checks against the deployed site

These match the F7 exit criteria.

- [ ] The dashboard URL opens in a private window with no sign-in. Every tab loads: Overview, Themes & Insights, Review Analytics, Weekly Trends, Reports & Exports.
- [ ] A deep link such as `https://<app>.vercel.app/trends/2026-W48` opens directly (SPA rewrite).
- [ ] The browser console shows no CSP or CORS errors. Every API request is a credential-free `GET` to `<api>.up.railway.app`.
- [ ] Response headers match `vercel.json`, including the CSP and `Referrer-Policy: no-referrer`.
- [ ] Export, email (mailto) and copy-link work.
- [ ] Operator routes are refused without the admin token: `curl -i https://<api>.up.railway.app/api/v1/analysis-jobs` returns `401`, and so does `POST …/schedule/trigger`.
- [ ] A share link: create it with the admin token (api.md → share links), and check that it opens `https://<app>.vercel.app/share/<token>`. Revoke it and check for `410`.

## 8. Phase 4: cutover (GitHub Actions starts triggering Railway)

There's no other scheduler to turn off: the local one is gone (§3.0). Two things still matter: the restore tests come first, and after cutover your PC never delivers (§3.0, "Local delivery after cutover").

0. **Gate:** the §6.4 restore tests have passed, and Railway Backups are on (or confirmed unavailable).
1. **Locally: confirm nothing else is scheduled, and take delivery off this PC** (open decision 7).

   ```powershell
   schtasks /query /tn "Pulse weekly review run"   # must say the task doesn't exist (true on 2026-12-03)
   pulse --help                                     # must not list scheduled-run
   ```

   - Delete the `PULSE_MCP_TOKEN=` line from the project's `.env` on this PC. Railway keeps its own copy of the token, so the hosted service is unaffected.
   - Check: `.venv\Scripts\pulse doctor` shows `"mcp_token_in_env_or_dotenv": false`, and `pulse deliver --week 2026-W48` fails with "no MCP token" without contacting the server.
   - From now on the MCP server is used only by Railway. `pulse doctor --mcp` works only inside `railway ssh`.

2. **GitHub:** add the `production` environment, the `PULSE_ADMIN_TOKEN` secret and the `PULSE_API_URL` variable (§4). Then **enable** the weekly-analysis workflow.
3. **Wiring test:** run it by hand (`gh workflow run weekly-analysis.yml`).
   - The run summary should show `{"action": "skipped", "reason": "outside_window"}`, or `queued` on Monday to Thursday morning.
   - Railway's logs should show the matching `schedule.trigger` event.
4. **Check the dashboard's "next run":** `GET /api/v1/status` → `schedule.next_run_at` is the coming Monday 03:30 UTC (09:00 IST). That's also the workflow's first cron line.
5. **The missed week (W49):**
   - Leave it alone and let the next Monday's schedule produce W50. Or run W49 once by hand inside `railway ssh`: `pulse run --week 2026-W49`.
   - On Groq's free tier a run takes many hours. Start it from a detached process so it doesn't depend on your SSH session staying open.
   - W49's window is over, so the trigger route won't start it.
6. **The first scheduled Monday:**
   - The 09:00 IST Actions run shows `queued`.
   - A `pre-W` backup appears in `/data/backups`.
   - Later runs show `active`, then `delivered`.
   - Railway's logs show `stage.*` events.
   - Check the new Doc section and **exactly one** new Gmail draft.
   - The dashboard switches to the new week once it's finalised.
   - Thursday's completion check is green.
7. **Redeploy-during-a-run smoke test** (P17): while a run is in a classify or write stage, redeploy. Check that:
   - the job is re-queued (job `error`: "the server stopped; the job resumes when it starts again") with its resume count unchanged;
   - the run resumes without redoing finished stages;
   - there is no second Doc section.

From here on, your local `data/` is a stale copy. Railway's volume is the source of truth. Local runs use `--dry-run`, and this PC has no MCP token, so it can't deliver.

## 9. Phase 5: operations

| Task | How | When |
|------|-----|------|
| Watch the weekly run | Actions tab (trigger answers and Thursday's check); GitHub emails you when a workflow run fails | Weekly, or when emailed |
| Automatic backups | `pre-W` before every scheduled run (§3.4), newest 4 kept; Railway Daily and Weekly backups if your plan has them | Automatic |
| Off-platform copy | `railway ssh` → `pulse backup --label offsite`, then `scp` it to your PC's `data/backups/` (git-ignored; keep the newest 3) | Monthly, and before risky changes |
| Restore | Disable the workflow → `railway ssh` → `pulse restore --from <file>` (it refuses while a job runs, and backs up first) → restart the service → check `/status` and the latest overview | When needed |
| Restore drill | Repeat §6.4 | Every quarter |
| Retention purge | `railway ssh` → `pulse purge --dry-run`, then `pulse purge` (it isn't automatic) | Monthly |
| Logs | Railway's log view (JSON lines). Per-week events are also in `/data/logs/<week>.jsonl`. | When something fails |
| Completion check failed | `pulse status --week W`, then README §6 inside `railway ssh`. `unknown` Doc → check the Doc, then `--confirm-append` or `--force`. `unknown` email → check Gmail Drafts, then `--confirm-draft` or `--retry-draft`. `failed` → `pulse deliver --week W`. `too_many_failures` → read the job logs (`GET /analysis-jobs`), fix, then `pulse run --week W`. | When it fails |
| Rotating the admin token | Set the new value on Railway (it redeploys) **and** in the GitHub environment secret, in the same sitting | As needed |
| Other secrets | Change the Railway variable; it redeploys. For a new MCP token, change it on the MCP server's Vercel project first. | As needed |
| Cost | Railway bills actual RAM, CPU and storage use. An idle API is a few hundred MB, mostly covered by Hobby's included $5; a run adds a spike. Set a usage limit in Railway's billing settings. | Check after the first month |

**Rollback:**
- **API:** in Railway → Deployments, redeploy the previous deployment. The volume is untouched.
- **Data:** `pulse restore` from a `pre-W` or `offsite` backup, or a Railway volume backup.
- **Dashboard:** in Vercel, promote the previous deployment (Instant Rollback).
- **A bad schedule:** `gh workflow disable weekly-analysis.yml` stops new triggers at once. Cancel a queued job with `POST /analysis-jobs/{id}/cancel`; a running job stays resumable.

## 10. Risks

| Risk | Effect | Mitigation |
|------|--------|------------|
| A second scheduler is added later (a Windows task, cron, a Railway cron service, a timer in the server) | Two executors with two databases: the same week is appended twice | No local scheduler code exists any more (§3.0); GitHub Actions is the only clock. Any new automatic trigger must go through the trigger route. |
| A local `pulse run` without `--dry-run` after cutover | Appends a week Railway already delivered; the local database can't see Railway's record | `--dry-run` locally; deliver and repair in `railway ssh` (§3.0); open decision 7 |
| GitHub delays or skips a scheduled run | The week starts late | 3-hourly retries; the trigger is idempotent; the completion check catches a week that never finished |
| A stage keeps failing | LLM tokens re-spent on every retry | The 3-failed-jobs cap (§3.1 row 6); finished stages and checkpoints are never redone |
| A draft call times out after Gmail saved the draft | Possible duplicate draft | An unknown outcome blocks automatic retries until a person checks (§3.3) |
| Admin token leaked from GitHub | Someone can trigger the current week inside its window, and use other operator routes | The trigger can't pick a week or re-run a delivered one. Keep the token in an environment secret; rotate it on Railway and GitHub together. |
| Workflow silently disabled (public repo idle for 60 days, or disabled by hand) | No new analyses | Private repo; the dashboard shows `missed` after the window |
| Cron lines and `config.yaml` → `schedule:` drift apart | Triggers land outside the server's window | A CI test compares them (§3.0). The server's window decides, so drift only skips triggers, never starts extra runs. |
| Redeploy while a run is going: Railway says services with a volume have "a small amount of downtime" on every deploy | Dashboard errors for a few seconds; the running stage is interrupted | `drainingSeconds = 60` for a graceful re-queue (§3.5); stages resume; `curl --retry` on triggers; avoid backend pushes Monday to Thursday morning IST |
| Redeploy exactly during an MCP append or draft call | Week left `pending` or `unknown` | No duplicate is possible; a person confirms once (§3.3, README §6) |
| Volume not mounted or misconfigured | Data written to a disk wiped on redeploy | Volume guard refuses to start (§3.4) |
| Database corrupted or recreated | History lost; a new master Doc would be created | `PULSE_DELIVERY__MASTER_DOC` pin (§3.6); `pre-W` and off-platform backups; tested restore (§6.4) |
| Backups hold review text past the 12-week purge | Privacy retention is longer than D8 says | Keep 4 `pre-W` and 3 off-platform backups (§3.4); see §13, decision 4 |
| Groq daily cap (200K TPD, refilling about 8.3K/hour) | A run pauses for hours | The job pauses and resumes by itself. Don't run ad-hoc `doctor --llm` or evals on the same key on run days. |
| Play Store throttles Railway's IP range | `Aborted: insufficient data` (exit 1) | Retried by the next triggers up to the cap; or `pulse ingest --csv` after uploading a CSV |
| MCP server cold start on Vercel | A slow first delivery call | The existing 60 s timeout and one retry; the next trigger re-queues a failed delivery |
| A public repo exposes `config.yaml` → `delivery.draft_to` | Personal email published | Private repo, or `PULSE_DELIVERY__DRAFT_TO` (§3.6) |
| Railway config-as-code deprecated (works until 2027-01-01) | `railway.toml` settings ignored after that date | Move them to Railway's replacement before then, or set them in the dashboard |

## 11. Status definitions (shared with implementation-plan §2.4 and P17)

Several status words exist at different layers. Automation must use the right one *(C3)*.

| Name | Where | Values and meaning |
|------|-------|--------------------|
| **Run status** | `run.status` in the database | One status per stage (`pending` … `delivering`), then `done` (the `delivered` stage completed), `aborted` (note failed validation after every repair), or `delivery_failed` (the last delivery attempt failed) |
| **Finalised** | `run.finalized_at` | Set at validation, **before** delivery. The dashboard shows only finalised weeks. |
| **Dashboard state** | `GET /status` → `current.state` (public; unchanged) | `scheduled`, `running`, `waiting` (paused), `stalled`, `missed`, `completed` (**= finalised**; says nothing about delivery), `needs_attention` (not in progress and not finalised: aborted, or delivered but finalisation failed) |
| **Report status** | `GET /analyses/{w}/report/delivery` (operator; unchanged values) | Doc: `not_requested`, `pending`, `generated`, `failed`, `unknown`. Email: `not_requested`, `pending`, `drafted`, `failed`, `unknown`. |
| **Needs a person** | One function in `src/pulse/trigger.py`, used by the trigger (reason `needs_attention`) | `aborted`, **or** an append left `pending`, **or** the last draft outcome `unknown` (§3.3). Automation never retries these. |
| **Delivered** (trigger row 2) | Trigger route | `run.status = done` |
| **Complete** (Thursday check) | Workflow | Finalised **and** Doc `generated` **and** email `drafted` |
| **Job status** | `job.status` (P14; unchanged) | `queued`, `running`, `paused`, `succeeded`, `failed`, `cancelled`, `interrupted` |

**Retry behaviour, by cause:**

| Cause | Job result | What happens next | Repeated LLM calls |
|-------|-----------|-------------------|--------------------|
| Groq cap (exit 75) | `paused` | The worker resumes it at `retry_after` | Only the request in flight |
| Graceful redeploy | Re-queued (no resume used) | Resumes when the server is back | Only the stage in flight, from its checkpoint |
| Hard kill (no drain) | Orphan → resumed once; a second kill → `interrupted` | The next trigger queues a new job | Same as above |
| Ingest, LLM, MCP refusal or other error (exit 1) | `failed` | The next trigger (≤ 3 h) re-queues it, up to 3 failed jobs, then `too_many_failures` | The failing stage, at most 3 times |
| Append transport failure | `failed`; append `pending` | Needs a person: `--confirm-append` or `--force` | None |
| Draft transport failure or unknown reply | `failed`; email `unknown` | Needs a person: `--confirm-draft` or `--retry-draft` | None |
| Note fails validation after repairs | `failed`; run `aborted` | Needs a person: README §6 | None |
| Finalisation fails (numbers don't add up) | `succeeded`; run `done`, not finalised | Trigger skips (`delivered`); the completion check fails (`404`) → `pulse finalize --week W` | None |

## 12. Deployment readiness checklist

**Already implemented and verified in the code (2026-12-03):**
- [x] Full resumable pipeline in one command, finalising at validation, then delivering (`pulse run`; [main.py](src/pulse/main.py), [report/service.py](src/pulse/report/service.py))
- [x] A finalised week skips its analysis stages and goes straight to delivery ([store/stages.py](src/pulse/store/stages.py))
- [x] Week lease, one active job per week and kind, pause and resume on Groq caps, graceful-stop re-queue, one orphan resume ([jobs/](src/pulse/jobs/), [store/lease.py](src/pulse/store/lease.py))
- [x] Append record `pending` → `appended` with note hash; master Doc saved immediately; draft only after the append ([delivery/executor.py](src/pulse/delivery/executor.py))
- [x] Configured master Doc wins over the stored one ([delivery/service.py](src/pulse/delivery/service.py))
- [x] Dashboard serves only finalised weeks; finalising is one transaction ([analytics/base.py](src/pulse/analytics/base.py), [store/db.py](src/pulse/store/db.py))
- [x] Operator delivery-status route with `generated`, `drafted`, `failed`, `unknown`, `pending` ([api/service.py](src/pulse/api/service.py))
- [x] `serve` reads `$PORT` and `--host`; `PULSE_*` env overrides; `/api/v1/health`; configurable CORS

**Still requiring code changes (Build 1 and Build 2):**
- [x] Local scheduler removed: `scheduled-run`, `run_week.cmd`, `schedule_weekly.ps1`, their tests and the docs that name them (§3.0)
- [x] Trigger route, with decision rows 1–7 in `src/pulse/trigger.py`, conflict → `active`, the needs-a-person function and the previous-week log (§3.1)
- [x] `deliver: true` on `analysis` jobs: argv without `--dry-run`, with the per-week `--log-file` (§3.2)
- [x] Draft de-duplication, the unknown-draft block, `--confirm-draft` and `--retry-draft`, and `409 needs_check` on the draft route (§3.3)
- [x] `storage.require_mount` guard in `serve` and `doctor` (§3.4)
- [x] `pulse backup` (WAL-safe, verified, retention) and the automatic `pre-W` backup in the worker; `pulse restore` (§3.4)
- [x] `Dockerfile`, `.dockerignore`, `railway.toml` with `drainingSeconds` (§3.5)
- [x] `.github/workflows/weekly-analysis.yml` with the trigger and the completion check (§4)
- [x] OpenAPI and frontend types regenerated; api.md, README and implementation-plan status lines updated (§3.7)

**Manual configuration required from you:**
- [ ] `git init`, private GitHub repo, CI green, weekly workflow disabled (§5)
- [ ] Railway: Hobby plan, volume at `/data`, 1 replica, Serverless off, domain, all §6.1 variables (including `REQUIRE_MOUNT` and `MASTER_DOC`), Backups on (if available)
- [ ] Move W48 to the volume (§6.3), then the restore tests (§6.4)
- [ ] Vercel: root `frontend`, Node 24, `VITE_API_BASE_URL`, exact CSP; then CORS and share URL on Railway (§7)
- [ ] GitHub: `production` environment, `PULSE_ADMIN_TOKEN` secret, `PULSE_API_URL` variable (§4)
- [ ] Cutover: no local task (check), workflow enabled, manual dispatch answers `outside_window` (§8)

**Tests required before deployment** (offline, fake MCP and stub commands; listed in implementation-plan §2.7 items 17–25):
- [x] Trigger: every decision row, in order; `401` without a token and with a share token; not reachable by a CORS preflight; two calls → one job; a concurrent enqueue → `active`; the failure cap ignores `paused`, `cancelled` and `interrupted`
- [x] Delivering job: argv has no `--dry-run` and has the per-week log file; `/status` shows it running; exit 75 pauses and resumes; exit 1 is re-queued by the next trigger
- [x] Idempotency: a kill after a draft was saved → the rerun creates no second draft; a draft transport failure → email `unknown`, no MCP call on retry, trigger `needs_attention`; `--confirm-draft` → `drafted` and `done`; `--retry-draft` → exactly one new draft; an append transport failure → no second append
- [x] Completion check logic: finalised + `generated` + `drafted` passes; `404`, `failed`, `unknown` and `pending` each fail
- [x] One schedule: the workflow's trigger cron lines give exactly the times `config.yaml` → `schedule:` defines
- [x] Dashboard isolation: while a new week runs or fails, `/analyses/latest` and every page stay on the last finalised week (validation item 16, extended; [tests/test_trigger.py](tests/test_trigger.py) `test_status_follows_the_scheduled_job_and_the_dashboard_stays_on_the_last_week`)
- [x] Backup and restore: a backup taken during an open write transaction in WAL mode restores to the committed state; `integrity_check` failure → no file; retention keeps 4 `pre-*`; restore refuses while a job runs; restore keeps the API's connections working
- [x] Volume guard: refuses when the path isn't a mount point or a storage path is outside it
- [ ] Graceful stop: `SIGTERM` to `pulse serve` with a running job → the job is re-queued with its resume count unchanged (exists in P14's tests; re-run in the Docker image — needs Docker, so it's done with the §3.7 smoke test or on Railway in §8 step 7)

**Last full check (2026-12-03):** `scripts\check.cmd` green (ruff; 909 passed, 1 skipped) and `npm run check` green (119 tests). `test_python_dash_m_pulse_runs_the_cli` now decodes `--help` as UTF-8: from PowerShell, rich draws its panels with box characters that the Windows codepage (cp1252) can't decode.

## 13. Build order and open decisions

| Order | Work | Where |
|-------|------|-------|
| 1 | Remove the local scheduler; the needs-a-person function; the delivering `analysis` job | §3.0–§3.2 |
| 2 | Draft safety | §3.3 |
| 3 | Trigger route | §3.1 |
| 4 | Volume guard, `pulse backup`, `pulse restore`, automatic `pre-W` backup | §3.4 |
| 5 | Docs, OpenAPI, full test suite green | §3.7 |
| 6 | `Dockerfile`, `.dockerignore`, `railway.toml`; local Docker smoke test | §3.5 |
| 7 | Workflow file (Build 2) | §4 |
| 8 | Git repo + private GitHub repository; workflow disabled | §5 |
| 9 | Railway service, variables, W48 data, restore tests | §6 |
| 10 | Vercel project; CORS and share URL on Railway | §7 |
| 11 | Cutover | §8 |

**Open decisions:**
1. **Railway plan:** Hobby is the minimum. Free doesn't have enough RAM.
2. **GitHub repository:** private (recommended) or public. Public needs §3.6 item 2, and its schedules stop after 60 idle days.
3. ~~**D14:** approve the operator-only trigger route as the one exception to D13.~~ **Approved 2026-12-03**, then revised the same day: GitHub Actions is the only scheduler (§3.0).
4. **Backup retention vs the review-text purge (D8):** 4 weekly on-volume backups and 3 monthly off-platform copies keep review text up to about 3 months past the 12-week purge in the off-platform copies. Choose one:
   - accept it;
   - keep fewer copies;
   - have `pulse purge` also delete backups older than `retention_weeks`.
5. **Domains:** default `*.up.railway.app` and `*.vercel.app` URLs, or custom domains. Custom domains change the CORS, share-URL, CSP and `PULSE_API_URL` values.
6. **W49:** run it by hand after cutover, or skip it and let the schedule start with W50.
7. ~~**Guard against local delivery after cutover (§3.0).**~~ **Decided 2026-12-03:** this PC never delivers after cutover; the MCP server is used only by the Railway service. The guard needs no code: `PULSE_MCP_TOKEN` is removed from the local `.env` at cutover (§8 step 1), so any local delivery stops before an MCP call. (Rejected: a `delivery.enabled` setting, not needed when the PC has no token; a `--dry-run` rule alone, which one forgotten flag breaks.)
