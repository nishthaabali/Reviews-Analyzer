# Groww Weekly Review Pulse

Turns the last 10 weeks of public Google Play reviews of the Groww app into a one-page weekly pulse:
- the top 3 themes;
- 3 verbatim user quotes;
- 3 action ideas.

It appends the pulse to one master Google Doc and saves a Gmail draft. Both go through an MCP server; this project never calls Google APIs directly.

```
Play Store reviews ─► clean + PII scrub ─► embed & cluster (local) ─► ≤5 themes (LLM)
  ─► label every review (LLM) ─► rank, pick verified quotes, write ≤250-word note (LLM)
  ─► validate ─► master Google Doc + Gmail draft (MCP)
```

Design: [architecture.md](architecture.md). Build plan and status: [implementation-plan.md](implementation-plan.md). Requirements: [problemStatement.md](problemStatement.md). Acceptance evidence: [docs/acceptance.md](docs/acceptance.md). A recorded live run: [docs/demo-2026-W48.md](docs/demo-2026-W48.md).

---

## 1. Setup

**Requirements:**
- Windows 10/11 or Linux/macOS (the weekly schedule below is for Windows);
- Python 3.11+ (3.12 is what CI runs);
- about 1 GB of free disk;
- internet access.

```powershell
cd "M3 - AI Agent"
python -m venv .venv
.venv\Scripts\python -m pip install -e ".[dev]"      # Linux/macOS: .venv/bin/python
copy .env.example .env                               # then fill it in (below)
```

On first use, the embedding model (`BAAI/bge-small-en-v1.5`, about 130 MB) downloads once to `data/models/`.

### Secrets: `.env` (git-ignored, never committed)

| Variable | What it is | Where to get it |
|----------|------------|-----------------|
| `GROQ_API_KEY` | LLM key (default provider: Groq `openai/gpt-oss-120b`) | https://console.groq.com/keys |
| `PULSE_MCP_TOKEN` | Bearer token of the `gmail-docs` MCP server | The API key set on that server's Vercel deployment (see §2) |
| `ANTHROPIC_API_KEY` | Only if `llm.provider: anthropic` | https://console.anthropic.com |

Google credentials are **not** here. They live only on the MCP server.

### Settings: `config.yaml`

The keys you are most likely to change. Every key can also be overridden with `PULSE_<SECTION>__<KEY>`.

| Key | Meaning |
|-----|---------|
| `product.play_store_app_id` | App to analyse (`com.nextbillion.groww`) |
| `product.country`, `product.lang` | Store locale (`in`, `en`) |
| `window.weeks` | Review window, 8–12 weeks (10) |
| `delivery.draft_to` | **Your own address or an alias.** Drafts go here and nowhere else. |
| `delivery.master_doc` | Existing Doc ID/URL to append to; `null` = create it on the first delivery |
| `mcp.server.url` | The MCP server's Streamable HTTP endpoint |
| `llm.pricing` | List prices used for the cost estimate |
| `storage.retention_weeks` | How long review text is kept (12) |

### Check the setup

```powershell
.venv\Scripts\pulse doctor              # config, keys present, window, paths
.venv\Scripts\pulse doctor --llm        # + one tiny LLM request
.venv\Scripts\pulse doctor --mcp        # + connect to the MCP server and list its tools (calls none)
```

`doctor --mcp` must show `offered_to_delivery: [create_doc, append_to_doc, create_draft]`, with `send_email` and `replace_doc_content` hidden.

## 2. The MCP server

Delivery uses the project's own **`gmail-docs`** MCP server, a separate project in `../M3 - MCP Server`, deployed on Vercel and reached over Streamable HTTP with `Authorization: Bearer $PULSE_MCP_TOKEN`. It holds the Google OAuth token (`GOOGLE_TOKEN_JSON` on Vercel) and does the Google API calls. Its own README covers sign-in and deployment.

| Tool | Used by this project |
|------|----------------------|
| `create_doc` | Once ever: creates the master Doc on the first delivery |
| `append_to_doc` | Every week: appends that week's section |
| `create_draft` | Every week: saves the email as a Gmail draft |
| `send_email`, `replace_doc_content` | **Never.** They are not on `mcp.tool_allowlist`, and the client refuses to start if the allowlist ever names them. |

## 3. Running it

```powershell
.venv\Scripts\pulse run                          # current ISO week, end to end, delivered
.venv\Scripts\pulse run --week 2026-W48          # a specific week
.venv\Scripts\pulse run --dry-run                # stop after validation: writes out\<week>.md only
.venv\Scripts\pulse status --week 2026-W48       # stages, errors, Doc URL, draft ID
```

- **Rolling window:** a run for week N analyses the 10 complete weeks before it. For example, `2026-W48` covers 14 Sep to 22 Nov 2026.
- **Resumable:** every stage is saved as it completes. Re-running the same command continues where it stopped, and a finished stage is never redone unless you pass `--force`.
- **Analysed once:** when a week's note passes validation, the week is **finalised**: its featured reviews and action evidence are stored for the dashboard and it becomes read-only. After that, `ingest`, `clean`, `themes`, `classify` and `write` refuse to run for that week, even with `--force` ("run W is finalised; it is analysed once"). Delivery (`pulse deliver`) still works.
- **Delivery:** the delivery step appends one section to the master Doc and saves one Gmail draft. Nothing is ever sent. A week that already has its section and a recorded draft is never drafted again; a draft call whose outcome is unknown stops delivery until you check Gmail Drafts (`--confirm-draft` / `--retry-draft`).
- **One process per week:** each command that changes a week holds that week's lease while it works. A second `pulse` command, or a background job, on the same week waits or stops with "W is being processed by …".

| Command | Does |
|---------|------|
| `pulse ingest` / `clean` / `themes` / `classify` / `write` | One stage at a time (each runs the earlier stages first if needed) |
| `pulse deliver --week W` | Retry delivery only (after an MCP error) |
| `pulse deliver --week W --confirm-append` | After a failed append: you checked, and the week's section **is** in the Doc |
| `pulse deliver --week W --confirm-draft` | After a draft call that didn't confirm: you checked, and the draft **is** in Gmail Drafts. Records it and completes delivery, with no MCP call. |
| `pulse deliver --week W --retry-draft` | After a draft call that didn't confirm: you checked, and the draft is **not** in Gmail Drafts. Creates exactly one new draft. |
| `pulse deliver --week W --reset-master-doc` | Forget the stored master Doc; the next delivery creates a new one |
| `pulse ingest --csv file.csv` | Import a review export instead of the live Play Store (column mapping: `ingest.csv`) |
| `pulse purge [--dry-run]` | Delete review text and caches older than `storage.retention_weeks`. **Not automatic:** run it now and then. |
| `pulse serve [--port 8000]` | Run the API on `http://127.0.0.1:8000/api/v1` (docs at `/api/v1/docs`). The **dashboard routes are public and read-only**: the dashboard is a view-and-review website and can't start, change or stop an analysis. **Operator routes** (job monitoring, Doc/draft re-delivery, pinned share links) need `PULSE_ADMIN_TOKEN` (at least 32 characters) in `.env`; the dashboard never uses it. Also runs the job worker for those re-deliveries. Routes and examples: [api.md](api.md). |
| `pulse schedule` | Print the weekly schedule from `config.yaml` (`schedule:`) as JSON. The GitHub Actions schedule (§4) and the dashboard's "next run" both come from it. Starts nothing. |
| `pulse deliver --week W --only doc` / `--only draft` | Only append the week to the master Doc, or only create the Gmail draft (direct MCP calls). What the operator's re-delivery routes run. |
| `pulse openapi --out docs/openapi.json` | Regenerate the committed API schema after changing the API |
| `pulse finalize --week W` | Finalise a validated week by hand (it normally happens automatically after validation). Needed for W48, or after fixing whatever stopped automatic finalisation (the warning names it). Checks that the run's numbers add up first. |
| `pulse backup [--label L]` | A consistent, verified copy of `pulse.db` in `<data_dir>/backups/pulse-<UTC stamp>-<label>.db` (default label `manual`). Safe while `serve` or a run is using the database. Keeps the newest 4 weekly `pre-<week>` backups (the server takes one before each scheduled run) and the newest 3 of every other label. Backups hold review text: keep them private. |
| `pulse restore --from FILE` | Replace the database's content with a backup. Refuses while a job runs or a week's lease is held; takes a `pre-restore` backup first; prints row counts before and after. Restart `pulse serve` afterwards. |
| `pulse backfill-weeks --week W` | Rebuild a run's collected-reviews-per-week counts (for the dashboard) from `data/raw/W.jsonl`. Only needed for runs cleaned before these counts existed (W48); writes nothing unless the weekly sum matches the run's collected total. |

**Outputs:**

| File | Contents |
|------|----------|
| `out/<week>.md` | The validated note |
| `data/runs/<week>.json` | Run summary: counts, themes, validation, LLM calls and cost, Doc and draft |
| `data/logs/` | Logs (§5) |
| `data/pulse.db` | The run state (SQLite) |

`data/` and `out/` are git-ignored, because they hold review text.

**How long and how much:** a run uses about 60 LLM calls and roughly 140K tokens. On Groq's free tier (8K tokens/minute, about 200K tokens/day), it takes 30+ minutes of rate-limit waits. If the daily cap is hit, the run stops with "Progress is saved"; run it again later, or let the schedule do it. The Developer plan makes a run take a few minutes for a few cents.

## 4. Weekly schedule (GitHub Actions)

**The schedule is the only way an analysis runs, and GitHub Actions is the only scheduler.** Nothing on this PC is scheduled: no Windows task, no cron. The dashboard is view-only: it shows the latest analysis, the current week's status and the next scheduled run (`GET /api/v1/status`), and has no button that starts, restarts or stops a run.

> **Status (2026-12-03): built, not live yet.** The trigger route and the workflow exist; the backend isn't deployed and the workflow stays disabled until the cutover ([deployment-plan.md](deployment-plan.md) §5–§8). Until then **no week runs automatically**: run it by hand with `pulse run --week W` (§3).

**How it works** (deployment-plan.md §3.0):
- A workflow, `.github/workflows/weekly-analysis.yml`, calls `POST /api/v1/schedule/trigger` on the hosted backend every **Monday at 09:00 IST**, then **every 3 hours for 3 days**.
- The backend decides the rest: which week, whether it's inside the window, whether the week is already delivered or needs a person, and whether a run is already going. Then it queues the week, which runs and delivers on the server.
- A run paused by Groq's daily cap resumes by itself. Once the week is delivered, later triggers do nothing.
- The times come from `config.yaml` → `schedule:` (`weekday`, `time` in IST, `retry_every_hours`, `retry_for_days`). The workflow's cron lines must match them; change both in the same commit (`tests/test_trigger.py` fails if they drift apart).
- Before the first attempt of each scheduled run the server takes a `pre-<week>` backup of the database.
- **Thursday 09:30 IST, completion check:** the workflow fails (and GitHub emails you) unless the week is finalised, its Doc status is `generated` and its email status is `drafted`.

**What the trigger answers** (`POST /api/v1/schedule/trigger`, admin token; first match wins):

| Answer | Meaning | What to do |
|--------|---------|------------|
| `202 queued` | The week's run was queued: it analyses, then delivers | Nothing |
| `outside_window` | Not between Monday 09:00 and Thursday 09:00 IST | Nothing (a manual dispatch outside the window proves the URL and token work) |
| `delivered` | The week's run is `done` | Nothing |
| `needs_attention` | Aborted note, an append left `pending`, or a draft whose outcome is unknown. Never retried automatically. | The `message` says what to check; see §6 |
| `active` | A job for the week is queued, running or paused (e.g. waiting for Groq's cap) | Nothing |
| `busy` | Someone holds the week's lease (a manual command) | Nothing; the next trigger retries |
| `too_many_failures` | 3 scheduled runs of the week failed | Read the job logs (`GET /analysis-jobs`), fix, then `pulse run --week W` |

**Turning it off:** `gh workflow disable weekly-analysis.yml`. There is no fallback scheduler.

**Manual runs:**
- `pulse run --week W` runs a week directly, with no schedule check. Add `--dry-run` to skip delivery. After the cutover this PC never delivers: its `.env` has no `PULSE_MCP_TOKEN` (deployment-plan.md §8), so use `--dry-run` here, and deliver or repair inside `railway ssh`. The hosted database is the one that records what was delivered.
- `gh workflow run weekly-analysis.yml`, or `curl` against the trigger route with the admin token, asks the backend with the same rules as the schedule.

## 5. Logs and cost

| Where | What |
|-------|------|
| Console | Text logs by default. `--log-format json` (or `PULSE_LOG_FORMAT=json`) switches to one JSON object per line. |
| `--log-file PATH` (or `PULSE_LOG_FILE`) | Also appends JSON lines to a file |
| `data/logs/<week>.jsonl` | Written by the scheduled job on the server: structured events for the week |
| `data/logs/jobs/<job_id>.log` | Console output of each background job (`pulse serve`'s worker) |

**Events:**

| Event | Contents |
|-------|----------|
| `stage.start`, `stage.done`, `stage.skip`, `stage.fail`, `stage.interrupted` | `run_week`, `stage`, `duration_s`; `stage.done` also has `metrics` (counts and LLM tokens/cost) |
| `llm.call` | One per LLM request: call stage, model, tokens, cost |
| `run.cost` | The end-of-run cost line |
| `schedule.trigger` | Every trigger call: `run_week`, `action`, `reason` (`too_many_failures` at error level). Never the token. |
| `schedule.previous_unfinished` | A run is queued while the previous week isn't delivered |
| `jobs.backup`, `jobs.backup_failed` | The `pre-<week>` backup before a scheduled run (a failure fails the job) |

Logs carry counts and IDs, **never review text**.

**Cost:**
- Every LLM call is recorded in the `llm_call` table, so the cost of a run that was paused and resumed over several sessions is still complete.
- Each `run` and `deliver` ends with a line like:
  `LLM cost 2026-W49: $0.0412 this run (52 calls, 140,233 tokens); $0.0530 for the week so far (61 calls)`
- The same totals are in `data/runs/<week>.json` under `llm`.
- These are estimates at the list prices in `llm.pricing`.
- Weeks run before Phase 10 (W48) have no ledger. Their figure comes from stage summaries, is marked as such, and undercounts.

## 6. Troubleshooting

| Symptom | Cause | Fix |
|---------|-------|-----|
| `Progress is saved. Re-run the same command later` | Groq rate limit or daily token cap | Run the same command later (the schedule does this). A new day's cap refills gradually. Ad-hoc tests on the same key use the same budget. |
| `Aborted: insufficient data … (need >= 10)` | Play Store throttled or unreachable, and no fallback | Try later, or export reviews and run `pulse ingest --csv file.csv`, or set `ingest.csv.path` |
| `the last draft of W did not confirm` (email status `unknown`; trigger `needs_attention`) | Crash or timeout during `create_draft`; the draft may or may not exist | Open Gmail Drafts. If the week's draft is there: `pulse deliver --week W --confirm-draft`. If not: `pulse deliver --week W --retry-draft`. |
| `volume guard: … is not a mount point` (serve exits 2, doctor exits 1) | `storage.require_mount` is set but the volume isn't attached, or a storage path is outside it | Attach the volume at that path, or point `PULSE_STORAGE__DB_PATH` / `DATA_DIR` / `OUT_DIR` at it |
| Trigger answers `too_many_failures` | 3 scheduled runs of the week ended `failed` | Read the job logs (`GET /api/v1/analysis-jobs?run_week=W`), fix the cause, then `pulse run --week W` |
| `the last append of W did not finish cleanly` | Crash or timeout during `append_to_doc`; the outcome is unknown | Open the master Doc. If the week's section is there: `pulse deliver --week W --confirm-append`. If not: `--force`. |
| `Document not found` / `403` on append | The master Doc was deleted, or access was lost | Restore access, or `pulse deliver --week W --reset-master-doc` to start a new Doc (on purpose, never silently) |
| MCP connect fails / 401 | Vercel cold start, server down, or a wrong `PULSE_MCP_TOKEN` | `pulse doctor --mcp`, fix the token, then `pulse deliver --week W` (the note is already in `out/`) |
| `set delivery.draft_to …` | Placeholder recipient | Put your own address or alias in `config.yaml` |
| Run status `aborted` (the schedule won't retry it) | The note failed validation after 2 repairs | `pulse status --week W`, then `pulse write --force --week W` and `pulse run --week W` |
| `PII still present after scrub` | A PII pattern slipped through. The stage stops on purpose. | Report it with the review ID prefix shown. Add the pattern to `src/pulse/clean/pii.py` with a test. |
| `request too large (413)` | Batch or reply budget too big for the plan | Lower `analysis.classify_batch_size` or the `analysis.max_tokens` values |
| `store: … unreadable; moved to … .corrupt-…` | `data/pulse.db` was damaged | Done automatically; in-flight weeks re-run their stages. Inspect or delete the `.corrupt-*` file. |

## 7. Privacy, security and ToS

**Public data only.** Reviews come from the Play Store's public, unauthenticated listing (via `google-play-scraper`), with no login and polite delays and backoff between pages. A CSV export is the fallback.

**No reviewer identity is stored.**
- `userName`, `userImage` and reply authors are never read.
- Review IDs are stored only as sha256 hashes.

**PII is removed before any LLM call or storage.**
- Emails, phone numbers, PAN, Aadhaar-like numbers, UPI IDs, long account or order numbers, URLs, @handles and self-identified names are replaced with tokens.
- Every kept review is re-scanned, and the run stops if anything is left.
- Redacted reviews are never quoted, and the final note is scanned again before delivery.
- The raw fetch cache (`data/raw/`) keeps review text as published, so it can contain PII a reviewer typed. It is local, git-ignored and removed by `pulse purge`.

**Quotes are verbatim.** The LLM picks a quote by candidate and sentence number. Code cuts the sentence from the real review and checks it against the source.

**What is sent outside this machine:**
- **To Groq:** only PII-scrubbed review text. Embeddings are computed locally.
- **To the MCP server:** only the finished note.

**No Google credentials here.** Google OAuth lives on the MCP server. This repo holds only the Groq key and the MCP bearer token, both in `.env`, which is git-ignored.

**Nothing is sent or overwritten.** There are drafts only, to `delivery.draft_to`. The Doc is append-only, and the agent can't reach `send_email` or `replace_doc_content`.

## 8. Development

```powershell
scripts\check.cmd          # ruff check + ruff format --check + the full offline test suite
```

**Offline by design:**
- Tests use fixtures and in-process fakes: Play Store pages, Groq responses and an MCP server.
- A guard blocks any real network access during tests.
- `PULSE_LIVE_TESTS=1` enables the one live LLM smoke test.

CI (`.github/workflows/ci.yml`) runs the same checks on Ubuntu and Windows.

```
src/pulse/
  ingest/    Play Store, App Store (optional), CSV, raw cache
  clean/     normalisation, language filter, PII scrub
  analysis/  embeddings + k-means, theme discovery, classification, aggregation, quotes
  report/    note writer, validator, Markdown/Doc rendering
  delivery/  MCP client, delivery agent, guarded executor
  llm/       provider-neutral LLM client + versioned prompts
  store/     SQLite run state, resumable stages, retention
  obs.py     structured logs, log context, LLM usage hook
  main.py    the `pulse` CLI
```
