# Pulsator Dashboard — Backend Functionality Audit

> Point-in-time audit (2026-12-02) of the existing pipeline against the dashboard requirements (Overview, Themes & Insights, Review Analytics, Weekly Trends, Reports & Exports, stakeholder sharing). No code was changed. The plan that closes these gaps is **Part 2** of [implementation-plan.md](implementation-plan.md).
>
> **Decisions taken after this audit (2026-12-02):**
> - keep the 10-week window;
> - analyse each week once and make it read-only when done;
> - no per-review exclusion reasons (totals only);
> - general praise and anger shown inside "Other";
> - email stays draft-only;
> - show both average ratings.
>
> The findings below are unchanged as a record. Part 2 of the plan reflects these decisions.
>
> **How this was verified:** I read every module in `src/pulse/`, ran the test suite (**450 passed, 1 skipped**), and queried the real store `data/pulse.db` and the run files for the only completed run, `2026-W48`. Figures marked *(W48)* come from that data, not from the docs.

---

## 1. Headline findings

1. **There is no backend API.** The product is a Typer CLI ([src/pulse/main.py](src/pulse/main.py)) over SQLite. The only deployed service is the separate `gmail-docs` MCP server on Vercel. So under a strict reading of "Implemented (usable by the frontend)", **no dashboard feature is implemented yet**. What exists is a solid, well-tested pipeline whose stored data covers about 60% of what the dashboard needs.
2. **Per-week analytics don't exist.** One run (`run_week`, e.g. `2026-W48`) analyses a single rolling window. That window is **10 weeks, not 12** (`window.weeks: 10`). Nothing breaks results down by calendar week. The existing `wow_delta` is a *run-over-run* change between two overlapping 10-week windows, not week-over-week, and it is `null` for W48 because no earlier run exists.
3. **Raw and excluded reviews are not in the database.** Raw reviews live only in `data/raw/<week>.jsonl`, which is unscrubbed and may contain PII. Exclusions are stored only as totals per reason. Per-review outcomes, and therefore excluded counts per week, are not recorded.
4. **The processed-only average rating will look alarming.** *(W48)* Of 9,283 collected reviews, 8,136 were excluded (87.6%), and 7,670 of those were too short (fewer than 9 words). Most short reviews are 5★, so the processed-only average is **2.90★**, while the average across all collected reviews is **4.42★**. The requirement asks for the processed-only figure. It is computed correctly, but stakeholders will compare it with the Play Store rating.
5. **Half of the processed reviews fall outside the five themes.** *(W48)* `GENERIC` (topic-less praise or anger) is 30.8% and `OTHER` is 19.3%. Each review gets exactly one label, so the five theme shares add up to only about 50%. Shares are correct, but the dashboard must show the two extra buckets or the numbers will look wrong.
6. **Results are not immutable.** Re-running a week (`--force`, or any change to the review window) deletes and rewrites that week's reviews, themes and note in place ([store/db.py](src/pulse/store/db.py) `save_reviews`, `save_themes`, `save_pulse`). Retention ([store/retention.py](src/pulse/store/retention.py)) also deletes review text after 12 weeks. A share link pinned to `run_week` could therefore change or lose its data.
7. **Email is draft-only by design.** `send_email` exists on the MCP server, but it is deliberately excluded from the allowlist, and the client fails closed if it is ever named ([delivery/mcp_client.py](src/pulse/delivery/mcp_client.py)). As a result, "Sent" and "sent timestamp" can't be supported without a policy change. The server's `send_email` returns a Gmail `Message ID`, so a confirmed send is technically possible.
8. **Runs are long and block.** *(W48)* The run started at 07:42 UTC and was delivered at 20:45 UTC: about 13 hours of wall time, mostly waiting on the Groq free tier (8K tokens/min, 200K tokens/day). There is no job runner and no lock, so two concurrent `pulse run` commands for the same week would race.
9. **Strong foundations to reuse:**
   - verbatim-quote guarantees;
   - the PII scrub;
   - honest delivery confirmation (the Doc ID, draft ID and append result are parsed from the server's replies, and a reply that can't be parsed counts as a failure);
   - resumable stages;
   - a single aggregation module ([analysis/aggregate.py](src/pulse/analysis/aggregate.py));
   - per-review `sentiment`, `theme_id`, `rating`, `date` and `thumbs_up` already stored.

---

## 2. Data flow as implemented (verified)

| # | Step | Code | Persisted where | W48 figures |
|---|------|------|-----------------|-------------|
| 1 | Fetch Play Store reviews newest-first until the window start; backoff; fallbacks (cached raw, then CSV); abort below 10 | [ingest/service.py](src/pulse/ingest/service.py), [ingest/play_store.py](src/pulse/ingest/play_store.py) | `data/raw/<week>.jsonl` (+ `.meta.json`); `stage.details` (ingested) | 10,200 fetched, 917 outside the window, **9,283 collected** |
| 2 | Normalise, then drop empty, emoji-only, under 9 words and non-English reviews; redact PII; dedupe | [clean/service.py](src/pulse/clean/service.py) `clean_reviews` | `data/clean/<week>.jsonl`; `review` table (kept only); exclusion totals by reason in `stage.details` (cleaned) | **1,147 processed**, 8,136 excluded (too_short 7,670, emoji_only 243, hinglish 158, non_latin 51, not_english 12, empty 2, duplicate 0); 7 redacted |
| 3 | Embed (bge-small) + k-means k=12 | [analysis/cluster.py](src/pulse/analysis/cluster.py) | `review.cluster_id`, `data/embeddings/` | — |
| 4 | LLM: profile clusters, merge into ≤5 themes | [analysis/themes.py](src/pulse/analysis/themes.py), [analysis/service.py](src/pulse/analysis/service.py) | `theme` table (name, description with Includes/Excludes, keywords) | 5 themes, T1–T5 |
| 5 | LLM: one label + sentiment + confidence per review | [analysis/classify.py](src/pulse/analysis/classify.py) | `review.theme_id/sentiment/confidence` | all 1,147 labelled; cluster agreement 0.54 |
| 6 | Aggregate: count, share, avg rating, negative share, rank | [analysis/aggregate.py](src/pulse/analysis/aggregate.py) | `theme` stats columns; `stage.details` (written) | avg 2.90 (processed), 4.42 (all collected) |
| 7 | LLM picks 3 quotes (by ID, code extracts the text, verbatim guard) | [analysis/quotes.py](src/pulse/analysis/quotes.py) | `quote` table | 3 quotes, all from negative-leaning themes |
| 8 | LLM writes the note: 3 insights + 3 actions; validator gate | [report/writer.py](src/pulse/report/writer.py), [report/validator.py](src/pulse/report/validator.py) | `pulse.note` (JSON), `out/<week>.md` | 3 actions: `{theme_id, owner_team, action, rationale}` |
| 9 | MCP: append to the master Doc + Gmail draft | [delivery/service.py](src/pulse/delivery/service.py), [delivery/executor.py](src/pulse/delivery/executor.py) | `artifact`, `delivery_target` | Doc appended and draft created on 2026-12-01 (live) |

Run lifecycle: `run.status` (`pending`, a stage-in-progress status, `done`, `aborted` or `delivery_failed`) plus one `stage` marker per completed stage ([store/stages.py](src/pulse/store/stages.py)).

---

## 3. Audit matrix

**Status key:** Implemented = working and usable by the frontend. Partially Implemented = some logic or data exists; more work needed. Missing = not supported. Needs Verification = exists, but correctness couldn't be established. Because no HTTP API exists, any feature whose data and logic are ready is still rated **Partially Implemented (API only)**.

### A. Overview dashboard

| Functionality | Current Status | Existing Implementation | Gap Identified | Required Backend Changes |
|---|---|---|---|---|
| Product name, package name | Partially Implemented | `product.name`, `product.play_store_app_id` in [config.yaml](config.yaml) / [config.py](src/pulse/config.py) `ProductConfig` | Config only; not recorded on the run, so editing the config relabels past runs. No product table. | `product` record; copy the product onto each published analysis |
| Analysis start / end dates | Partially Implemented (API only) | `run.window_start/window_end` ([weeks.py](src/pulse/weeks.py) `review_window`, IST boundaries) | Not exposed | Return in the analysis resource as ISO dates + timezone |
| Exact 12 weeks in the analysis | Missing | Window is 10 weeks (`window.weeks: 10`, 8–12 allowed); no list of weeks | Wrong length; no enumeration | `window.weeks: 12`; `analysis_weeks()` helper returning 12 contiguous IST weeks |
| Last execution date | Partially Implemented | `run.started_at`, `updated_at`, `stage.completed_at` | `started_at` is set when the run row is first created and never moves on resume; no "finished/published at" | `published_at` on the analysis; `finished_at` on the job |
| Analysis status | Partially Implemented | `run.status` ([models.py](src/pulse/models.py) `RunStatus`) | `pending` means "idle between stages". A killed process keeps a "running" status forever, so "running" and "crashed" look the same. No queued state. | Job table with liveness (heartbeat/pid) + mapping to `queued / running / paused / succeeded / failed` |
| Total collected | Partially Implemented | Ingest `reviews` in `stage.details` + raw meta *(W48: 9,283)* | In a JSON blob only; no per-week figure; "fetched" (10,200) vs "in window" (9,283) undefined for the UI | Define collected = in-window, deduped by ID; store as a column on the analysis |
| Total processed | Partially Implemented (API only) | `kept` in cleaned details = `COUNT(review)` *(1,147)* | Not exposed | Analysis column + shared analytics service |
| Total excluded + reasons | Partially Implemented | `dropped` by reason, `dropped_total` *(8,136)* | Totals only; no per-review outcome, so no per-week or per-rating exclusion figures | `review_outcome` table (ID, date, rating, outcome, reason — **no text**) written by the clean stage |
| Average rating (processed only) | Partially Implemented | `aggregate.PeriodMetrics.avg_rating` from labelled processed reviews *(2.90)*; also `all_avg_rating` *(4.42)* | Stored only inside the written-stage JSON; strongly biased by the short-review filter (finding 4) | Computed by the shared analytics service from processed rows; return `rated_count`. Decision D6 on also showing the collected average |
| Reviews with ratings | Partially Implemented | `analysed`; `RawReview.rating` is mandatory (1–5) | Always equals processed; undocumented | Return `rated_count`, and document that a rating is mandatory at ingestion |
| Frontend never computes core metrics | Missing | — | No API | Shared analytics service + API |
| Top themes: name, description | Partially Implemented (API only) | `theme` table; description ends "Includes: … Excludes: …" | Not exposed; Includes/Excludes not split out | Parse into `summary`, `includes`, `excludes` |
| Theme count, % of processed | Partially Implemented (API only) | `theme.count/share`; denominator = all processed, `GENERIC` included | Denominator not documented; `OTHER`/`GENERIC` not presented as buckets | Explicit `denominator: "processed_reviews"`; return the `OTHER` and `GENERIC` buckets beside the themes |
| Theme sentiment distribution | Partially Implemented | `theme.neg_share` only; per-review `review.sentiment` exists | No positive/neutral split per theme | Aggregate by theme × sentiment |
| Theme week-over-week movement | Needs Verification | `theme.wow_delta` (run-over-run share change of overlapping 10-week windows); `null` on the first run *(W48)* | Not calendar week-over-week; smoothed by the overlap; never non-null yet | Compute the latest week vs the week before, with a minimum-sample guard; keep run-over-run as a separately named field |
| Weekly: collected / processed per week | Missing | Review dates stored (UTC) | No weekly bucketing; raw reviews not in the DB | Weekly aggregation over `review_outcome` |
| Weekly: average rating, sentiment, volume trend | Missing | — | — | Same weekly aggregation |
| Featured best positive reviews | Missing | Quote selection serves only the top-3 themes and leans negative | No positive selection | Deterministic code-only selector (no LLM) |
| Featured worst negative reviews | Partially Implemented | `quote` table: 3 one-sentence excerpts with rating, theme, review_id | Excerpts rather than full reviews; picked for representativeness, not as "worst"; no date | Same selector; return full stored text, date, theme and ID |
| Original text, never fabricated | Implemented (logic) / Partially Implemented (API) | Verbatim guard (`quotes.is_verbatim`), validator, PII-redacted reviews never quoted | Stored text is *normalised* (emoji stripped, whitespace collapsed, PII tokens), not byte-identical to the Play Store | Serve the stored cleaned text from non-redacted reviews; document the normalisation |
| Action points (3) | Partially Implemented | `PulseNote.actions` in `pulse.note` JSON: `theme_id, owner_team, action, rationale` | JSON blob; no title/description split; "evidence" is one line of LLM prose | `analysis_action` rows: title=`action`, description=`rationale`, plus code-computed evidence (theme stats, quote, example review IDs) |

### B. Themes & insights

| Functionality | Current Status | Existing Implementation | Gap Identified | Required Backend Changes |
|---|---|---|---|---|
| Theme ID, name, description, count, % | Partially Implemented (API only) | `theme` table | Not exposed | Theme list + detail endpoints |
| Sentiment distribution per theme | Partially Implemented | per-review sentiment | No aggregate | Shared aggregation |
| Weekly volume per theme | Missing | — | — | Theme × week aggregation |
| Review examples (positive and negative) | Partially Implemented | Cluster representatives (by cluster, not theme) in themed details; spot-check CSV | Not per theme; no positive/negative split | Per-theme example selector (same rules as featured) |
| All reviews of a theme, paginated | Missing | `review.theme_id` (no index) | No query, pagination or index | `/reviews?theme=` + indexes |

### C. Review analytics

| Functionality | Current Status | Existing Implementation | Gap Identified | Required Backend Changes |
|---|---|---|---|---|
| Star distribution 1–5 | Partially Implemented | `period.rating_distribution` (processed), cleaned `by_rating`, `raw_by_rating` | JSON only; not filterable | Analytics endpoint |
| Overall average | Partially Implemented | as in A | — | Shared service |
| Sentiment distribution | Partially Implemented | per-review labels; not in the classify diagnostics | No aggregate | Shared service |
| Weekly volume | Missing | — | — | Weekly aggregation |
| Processed vs excluded | Partially Implemented | totals | Not by week or rating | `review_outcome` |
| Theme distribution | Partially Implemented | `diagnostics.distribution` in classified details | JSON only | Shared service |
| Filters: week/date, rating, theme, sentiment (any combination) | Missing | — | No query layer | One filter object → SQL, used by every analytics and review query |
| Drill-down from a chart segment to its reviews | Missing | — | — | `/reviews` with the same filters as `/analytics` |

### D. Weekly trends

| Functionality | Current Status | Existing Implementation | Gap Identified | Required Backend Changes |
|---|---|---|---|---|
| All 12 weeks with ID, start and end | Missing | Whole-window IST bounds ([weeks.py](src/pulse/weeks.py) `window_bounds_utc`) | No per-week partition; 10 weeks today | Week enumeration + 12-week window |
| Per week: collected, processed, excluded, average, sentiment | Missing | — | — | Weekly aggregation |
| Most prominent theme per week | Missing | — | — | Per-week theme ranking by count |
| Significant theme-frequency changes | Missing | — | — | Rule-based flag with a sample guard (configurable) |
| Single-week detail | Missing | — | — | `/weeks/{week_id}` |
| Consistent boundaries, no gaps or overlap | Partially Implemented | Window is `[start, end)` at IST midnights; ingestion filters on the same instants | No per-week partition to test | Partition helper + tests (sum of weeks = totals) |
| No artificial values | Partially Implemented | Aggregation returns `None` for empty averages | Not yet applied to weeks | Empty week → counts 0, averages `null` + `availability` reason |

### E. Reports & exports

| Functionality | Current Status | Existing Implementation | Gap Identified | Required Backend Changes |
|---|---|---|---|---|
| Report generation timestamp, period | Partially Implemented | `pulse.created_at`; `note.period` is a formatted string | Formatted string, not ISO | ISO fields on the report resource |
| Google Docs URL | Partially Implemented (API only) | `artifact.doc_url` / `delivery_target` (one master Doc, every week appended) | Same URL for every week (no link to the week's section) | Expose; document the master-Doc model |
| Google Docs status | Partially Implemented | `artifact.doc_append_state`: `none / pending / appended` | No `failed` state (failure only in `run.error`); `pending` after a crash means "unknown" | Delivery event log → `not_requested / pending / generated / failed / unknown` |
| Email status / recipient | Partially Implemented | Draft only; `artifact.draft_id`; recipient only in delivered-stage details | No "sent"; recipient not on the artifact | Event log with recipient; draft/send modes |
| Email sent timestamp | Missing | `send_email` blocked by the allowlist | Policy | Decision D5 |
| Failure reasons | Partially Implemented | `run.error` (string, overwritten on the next attempt) | No history | Event log keeps each attempt's error |
| Generated / Pending / Sent / Failed | Partially Implemented | as above | — | Status mapping |
| Endpoints: generate, send, history, status | Missing | CLI `pulse deliver` | — | Report endpoints → background jobs |
| Success only when confirmed by the service | Implemented (logic) | Executor parses `Appended…`, Doc ID and `Draft ID:`; anything that can't be parsed fails; a transport failure leaves `pending` | Keep the same rule for send (`Message ID:`) | Reuse |
| No secrets reach the frontend | Implemented (logic) | Google credentials stay on the MCP server; `PULSE_MCP_TOKEN` and the Groq key in `.env` | Must survive API serialisation | Never serialise `Settings`; tests |
| W48 append fingerprint (`note_hash`) | Needs Verification | `artifact.note_hash` is NULL for W48 although the week is appended; current code sets it ([executor.py:184](src/pulse/delivery/executor.py#L184)) | Probably appended before schema v4; unconfirmed | Check on the next live delivery |

### API, security, data architecture, reliability

| Functionality | Current Status | Existing Implementation | Gap Identified | Required Backend Changes |
|---|---|---|---|---|
| HTTP API (methods, validation, envelope, status codes, pagination, docs) | Missing | Typer CLI only | — | FastAPI app in `src/pulse/api/` |
| Authentication / authorisation | Missing | — | — | Admin bearer token; hashed share tokens; read-only share router |
| Stakeholder share links (create, expire, revoke) | Missing | — | — | `share_link` table + endpoints |
| Analysis runs with unique ID, immutable | Partially Implemented | `run` keyed by `run_week` | A re-run overwrites in place; no revision | Immutable analysis snapshot with `analysis_id` (Part 2, D3) |
| Raw vs processed reviews | Partially Implemented | Raw in JSONL (unscrubbed), processed in `review` | Raw not queryable; raw text can't be served (PII) | `review_outcome` without text; raw text never exposed |
| Historical results preserved | Partially Implemented | Each week keeps its rows; the Doc is append-only; aggregates survive retention | `--force` overwrites; review text purged after 12 weeks | Snapshots + retention decision D8 |
| One shared metrics implementation | Partially Implemented | `aggregate.py` for the note | The dashboard would otherwise add a second implementation | One analytics service; a test checks the note's numbers equal the dashboard's |
| Long-running runs without blocking | Missing | CLI blocks (about 13 h for W48 on the free tier) | — | Job table + subprocess worker in the API process |
| Play Store failures, retries | Implemented | Backoff, fallbacks, abort threshold; resilience tests | — | Surface the `partial` and `fallbacks_used` flags in the API |
| Duplicate-job prevention | Missing | — | Concurrent runs race on SQLite and double the LLM spend | Unique active job + a run lease used by both the CLI and the API |
| SQLite concurrency (API reads during a run) | Missing | Default rollback journal; no busy timeout | "database is locked" under concurrent read/write | WAL mode + `busy_timeout`; one connection per request |
| Logging / error tracking | Partially Implemented | Text logs, `data/runs/<week>.json`, `run.error` | No structured logs or request IDs (P10 open) | JSON logs, request IDs, a log file per job |
| Deployment | Missing (for the backend) | None; only the MCP server is on Vercel | SQLite + local ONNX model + hours-long jobs can't run on serverless | Persistent host (decision D2) |

---

## 4. Not verified

- **The Stitch design itself.** No Pulsator export is in the workspace; the two Stitch zips next to this folder belong to other projects. The requirements in the request were used as the source of truth. A field-by-field pass against the design is still worth doing once it is shared.
- **Sentiment accuracy.** Sentiment is an LLM label from the review text, with no ground truth. Only the label spot-check (`data/runs/<week>.spotcheck.csv`) exists.
- **Live integrations after the change.** The Play Store, Groq and the MCP Doc/draft paths worked live once (W48). `send_email` has never been called by this project.
