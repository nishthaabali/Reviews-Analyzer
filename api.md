# Pulsator API (v1)

The API behind the Pulsator dashboard: finalised weekly analyses of Groww's public Play Store reviews. It is built in [src/pulse/api/](src/pulse/api/), and [docs/openapi.json](docs/openapi.json) is its machine-readable schema.

**The dashboard is a view-and-review website.** Anyone with its link gets the same read-only view: the latest and past analyses, their charts and reviews, the analysis status and next scheduled run, report export and email drafting. Nobody can start, restart, change or stop an analysis from it. Analyses run **only on the weekly schedule**, which GitHub Actions fires (see [README §4](README.md#4-weekly-schedule-github-actions)), and the dashboard shows the results once a run is finalised.

- **Base URL:**
  - local: `http://localhost:8000/api/v1`;
  - deployed: the Railway domain, from P17.
- **Interactive docs:** `/api/v1/docs`.
- **Two kinds of route:**
  - **Dashboard routes** (public, `GET` only): everything the website uses. They read finalised analyses and change nothing.
  - **Operator routes** (admin token): for the person running the backend, never the dashboard. They watch and cancel background jobs, re-deliver a week's Doc or draft, show the delivery history, and manage pinned share links.
- **No route starts an analysis for a week of the caller's choosing**, not even with the admin token. The one operator route that queues a run, `POST /schedule/trigger`, is what the GitHub Actions schedule calls: it takes no input, and the backend decides whether the current week runs ([Schedule](#schedule-operator)).

## Running it

```powershell
# 1. Put an admin token (at least 32 characters) in .env (for the operator routes only):
#    PULSE_ADMIN_TOKEN=<python -c "import secrets; print(secrets.token_urlsafe(32))">
# 2. Start the server (one process, one worker):
.venv\Scripts\pulse serve                 # http://127.0.0.1:8000
.venv\Scripts\pulse serve --port 8001     # another port; Railway passes --host 0.0.0.0 --port $PORT
```

- The server refuses to start without a token of at least 32 characters.
- `pulse serve` also starts the **job worker**: one background thread that runs queued jobs one at a time, each as a `pulse` subprocess (see [Jobs](#jobs-operator)).
- Data routes only read `data/pulse.db`, so the API stays responsive while a job or a manual `pulse run` is analysing a week.

**TypeScript types:**

```bash
npx openapi-typescript docs/openapi.json -o src/api/schema.d.ts
```

To refresh the committed schema after a code change, run `pulse openapi --out docs/openapi.json`. A test fails if the committed file is stale.

## Access

**Dashboard routes need no credentials.** They are every `GET` route below except those marked *operator*: `/health`, `/ready`, `/status`, every `/analyses/…` read (including the report, its export and email text), and the pinned `/share/{token}/…` reads. Nothing a visitor can reach writes anything; a test scans every route to keep it that way.

**Operator routes** need the admin token:

```
Authorization: Bearer <PULSE_ADMIN_TOKEN>
```

- A missing or wrong token gets `401 unauthorized` with `WWW-Authenticate: Bearer`.
- The frontend never holds this token. Use it from a terminal (`curl`) or the interactive docs. Never put it in a `VITE_*` or `NEXT_PUBLIC_*` variable: those are bundled into the site.

**What is public.** On a public deployment, anyone with the dashboard's link can read every finalised analysis, including the PII-scrubbed text of the processed reviews and the master Google Doc's link. That Doc's own Google sharing settings decide who can open it. The draft, its recipient, job logs and errors, and configuration are never served on a dashboard route.

**CORS:**
- Only the origins in `config.yaml` → `api.cors_origins` are allowed. The defaults are `http://localhost:5173` and `http://127.0.0.1:5173`.
- Only `GET`, and no `Authorization` header: a browser page can't call an operator route, even from the dashboard's own origin.
- `*` is rejected.

## Conventions

**Success**

```json
{
  "data": { "…": "…" },
  "meta": {
    "request_id": "c897c42de49f404f8e56f90bfe62ec29",
    "generated_at": "2026-12-02T11:20:38.908191Z",
    "timezone": "Asia/Kolkata",
    "api_version": "v1",
    "run_week": "2026-W48"
  }
}
```

**Lists** (`/analyses`, `/reviews`) add pagination to `meta`:
- `page` (from 1), `page_size` (default 25, maximum 100), `total` and `total_pages`;
- `/reviews` also returns `sort` and the `filter` it applied.

A page past the end returns `"data": []` with the real `total`.

**Errors**

```json
{
  "error": {
    "code": "bad_filter",
    "message": "Use either week or from/to, not both.",
    "details": null,
    "request_id": "96b87789bc9d429d9fc52088d6fdeb66"
  }
}
```

**Values**
- **Numbers** are JSON numbers, never formatted strings.
- **Shares** are fractions from 0 to 1 (`0.1604` = 16.04%), rounded to 4 decimals. Average ratings are rounded to 2 decimals.
- **Instants** are ISO 8601 in UTC (`2026-09-21T12:06:35Z`). **Calendar dates** are `YYYY-MM-DD`.
- **Weeks** are ISO weeks with **IST** boundaries: Monday 00:00 to Sunday 24:00, Asia/Kolkata.
- **Nothing is interpolated.** Counts are `0` when there is no data. Averages, shares and changes that can't be computed are `null`, and the object's `availability` map gives the reason, e.g. `{"avg_rating": "no_reviews"}`.

**Request IDs:** every response has an `X-Request-ID` header, with the same value in `meta.request_id` or `error.request_id`. Send your own `X-Request-ID` (up to 64 characters from `A-Z a-z 0-9 . _ -`) to have it echoed back.

**Security headers on every response:**
- `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY` and `Referrer-Policy: no-referrer`;
- `Cache-Control: no-store` and `Content-Security-Policy: default-src 'none'`;
- `Strict-Transport-Security` as well, when served over HTTPS.

## Metric contract

One definition for every number, the same on every page, in the note and in the API.

| Term | Definition | W48 |
|------|------------|-----|
| `collected` | In-window reviews returned by the sources, deduped by review ID. Star-only and short reviews are included. | 9,283 |
| `processed` | Reviews that passed cleaning: English, at least 9 words, deduped and PII-scrubbed. These are the only reviews analysed. | 1,147 |
| `excluded` | `collected − processed`. Exclusion reasons are totals for the whole run only (`exclusion_reasons`). | 8,136 |
| `avg_rating` | Mean star rating of **processed** reviews. `rated_count` is the number of reviews behind it. | 2.90 |
| `collected_avg_rating` | Mean over **all collected** reviews. Always label it; it reads much higher. | 4.42 |
| `sentiment` | The model's label for the review text: `positive`, `neutral` or `negative`. Processed reviews only. | 354 / 127 / 666 |
| theme `share` | `count / processed` under the same filters (`denominator: "processed_reviews"`). | T2: 0.1604 |
| "Other" | Specific issues no theme covers (`OTHER`) plus general praise or anger with no topic (`GENERIC`). `theme=OTHER` matches both, and `other_breakdown` splits them. | 574 = 221 + 353 |
| Window | Run `2026-W48` covers the 10 complete weeks before it, `2026-W38 … 2026-W47` (14 Sep – 22 Nov 2026). | |

**Invariants (tested):**
- `processed + excluded = collected`.
- The weekly counts add up to the run totals.
- The named themes plus Other add up to `processed`.
- Theme counts, shares and averages equal the numbers in the note.

**Analysed once:**
- Each week is analysed once and then **finalised** (read-only).
- The API only shows finalised analyses. An unfinished run is `404`.
- The analysis ID is the run week.

## Filters

`/analytics` and `/reviews` take the same filters. A review must match every filter given; values within one filter are alternatives.

| Parameter | Example | Notes |
|-----------|---------|-------|
| `week` | `week=2026-W45&week=2026-W46` or `week=2026-W45,2026-W46` | Weeks of this analysis's window only |
| `from`, `to` | `from=2026-10-01&to=2026-10-31` | IST calendar days, inclusive. Can't be combined with `week`. |
| `rating` | `rating=1,2` | 1–5 |
| `theme` | `theme=T1,OTHER` | Theme IDs of this analysis, or `OTHER` |
| `sentiment` | `sentiment=negative` | `positive`, `neutral`, `negative` |

**Collected and excluded figures** come from weekly totals, not from review rows. So they follow only the `week`, `from`/`to` and `rating` filters:
- With `theme` or `sentiment`, they are `null` with `availability: "not_applicable_to_filter"`.
- With a date range that cuts through a week, they are `null` with `availability: "date_range_splits_a_week"`.
- `exclusion_reasons` appear only with no filter at all.

## Error codes

| Status | `code` | When |
|--------|--------|------|
| 400 | `bad_filter` | `week` together with `from`/`to`; `from` after `to`; a week or theme that isn't part of this analysis |
| 401 | `unauthorized` | An operator route without the right admin token |
| 404 | `not_found` | Unknown or not-yet-finalised analysis; unknown theme, week, job, share link or route; an unknown share token |
| 405 | `method_not_allowed` | Wrong HTTP method, e.g. `POST` on a dashboard or `/share` route, or `POST /analysis-jobs` (analyses run only on the schedule) |
| 409 | `job_active` | A report job of that kind is already queued, running or paused for the week (`details.job_id`) |
| 409 | `job_finished` | Cancelling a job that has already finished |
| 409 | `already_generated` | `POST …/report/doc` when the week is already in the master Doc |
| 409 | `needs_check` | `POST …/report/doc` after an append that never confirmed, or `POST …/report/draft` after a draft that never confirmed; check the Doc or Gmail Drafts, then use the CLI (the message says how) |
| 409 | `doc_required` | `POST …/report/draft` before the week is in the master Doc |
| 410 | `link_expired`, `link_revoked` | A share link past its expiry, or revoked |
| 410 | `reviews_purged` | Creating a share link for an analysis whose reviews are past retention |
| 422 | `validation_error` | A malformed value: week format, `rating=9`, `theme=GENERIC`, `page=0`, `page_size=101`, an unknown `sort`, `kind` or export `format`, a bad date, `expires_in_days` over the maximum. `details` lists each field. |
| 429 | `rate_limited` | Too many `/share` requests from one IP (`Retry-After` header) |
| 500 | `internal_error` | Unexpected failure. No internals are returned; quote the `request_id`. |
| 503 | `database_unavailable` | The database file can't be opened |
| 503 | `worker_unavailable` | A report re-delivery route or the schedule trigger, but the job worker isn't running |
| 503 | `mcp_unavailable` | A report route, but the MCP server, its token or `delivery.draft_to` isn't configured |

## Routes

Examples are real W48 responses. Long lists are cut to two items, review text is replaced with `"<review text>"`, and `meta` is left out after the first example.

### `GET /health` (public)

Liveness only.

```json
{"data": {"status": "ok", "version": "0.1.0"}, "meta": {"request_id": "e931c4e9…", "generated_at": "2026-12-02T11:20:08.597715Z", "timezone": "Asia/Kolkata", "api_version": "v1", "run_week": null}}
```

### `GET /ready`

Reports whether the database opens and has the expected schema, and how many analyses it holds. Always `200`; check `data.status`.

```json
{"data": {"status": "ready", "database": "ok", "schema_version": 6, "finalized_runs": 1, "latest": "2026-W48"}}
```

`database` is `ok`, `unavailable` or `outdated`.

### `GET /status`

What the dashboard shows about the automated analysis: the newest finalised analysis, the current week's run and when the schedule runs next. It only reports; there is no route that starts, restarts or stops a run. Poll it (once a minute is plenty) and refetch `/analyses/latest` when `latest.run_week` changes.

```json
{
  "data": {
    "latest": {"run_week": "2026-W48", "finalized_at": "2026-12-02T11:01:45.893745Z"},
    "current": {
      "run_week": "2026-W49", "state": "waiting", "stage": "classifying",
      "progress": {"labelled": 412, "total": 1103},
      "started_at": "2026-11-30T03:30:04Z", "updated_at": "2026-11-30T09:12:40Z",
      "resumes_at": "2026-11-30T12:30:00Z"
    },
    "schedule": {
      "weekday": "monday", "time": "09:00", "timezone": "Asia/Kolkata",
      "retry_every_hours": 3, "retry_for_days": 3,
      "next_run_at": "2026-11-30T12:30:00Z", "next_run_week": "2026-W49"
    }
  },
  "meta": {"…": "…", "run_week": "2026-W49"}
}
```

- **`latest`** is `null` until the first analysis is finalised: show the empty state.
- **`current.state`** for the current week (IST):

  | State | Meaning | Show |
  |-------|---------|------|
  | `scheduled` | Not started yet; the next trigger starts it | "Next analysis: `next_run_at`" |
  | `running` | Being analysed now (`stage`, and `progress` while classifying) | Progress, no controls |
  | `waiting` | Started, stopped (e.g. Groq's daily cap), resumes by itself at `resumes_at` | "Paused, resumes at …" |
  | `completed` | Finalised and on the dashboard | The results |
  | `needs_attention` | Stopped and needs the operator (note failed validation, or numbers didn't add up) | "Delayed; the team has been alerted" |
  | `missed` | Never started, and this week's triggers are over (the workflow was disabled, or GitHub skipped every run) | "This week's analysis didn't run" |
  | `stalled` | Started but didn't finish before this week's triggers ran out | "This week's analysis didn't finish" |

- **`schedule.next_run_at`** is when the schedule next runs an analysis: the current week's next retry while it is unfinished, otherwise the next week's first trigger. The times come from `config.yaml` → `schedule:`, the same values the GitHub Actions workflow's cron lines follow.
- Errors and log text are never included.

### `GET /analyses?page=&page_size=`

Finalised analyses, newest first. Each item has the same shape as `GET /analyses/{week}`; `meta` carries the pagination.

### `GET /analyses/latest`

The newest finalised analysis, or `404` if there is none yet.

### `GET /analyses/{week}`

Shows the product, the window and its weeks, `finalized_at`, the pipeline status and the key metrics.

```json
{
  "data": {
    "run_week": "2026-W48",
    "status": "done",
    "finalized_at": "2026-12-02T11:01:45.893745Z",
    "product": {"name": "Groww", "package": "com.nextbillion.groww", "country": "in"},
    "window": {"start": "2026-09-14", "end": "2026-11-22", "weeks": 10},
    "weeks": [
      {"week_id": "2026-W38", "start_date": "2026-09-14", "end_date": "2026-09-20"},
      {"week_id": "2026-W39", "start_date": "2026-09-21", "end_date": "2026-09-27"}
    ],
    "key_metrics": {
      "collected": 9283, "processed": 1147, "excluded": 8136, "rated_count": 1147,
      "avg_rating": 2.9, "collected_avg_rating": 4.42, "other_share": 0.5004, "availability": {}
    }
  }
}
```

### `GET /analyses/{week}/overview`

Everything the Overview page needs in one call. It is built from the same functions as the individual routes, so the numbers always agree with them.

```json
{
  "data": {
    "analysis": {"…": "as GET /analyses/{week}"},
    "metrics": {"…": "as GET /analyses/{week}/analytics (no filters)"},
    "themes": ["…as GET /analyses/{week}/themes"],
    "weekly": {"…": "as GET /analyses/{week}/weeks"},
    "featured": {"best": ["…5 featured reviews"], "worst": ["…5 featured reviews"]},
    "actions": ["…as GET /analyses/{week}/actions"],
    "report": {"…": "as GET /analyses/{week}/report"}
  }
}
```

### `GET /analyses/{week}/themes`

The named themes (most reviews first), then **Other**. The counts add up to `processed`.
- `note_rank` is the theme's position in the note (1–3), or `null` if the note doesn't feature it.
- `summary`, `includes` and `excludes` come from the theme's description.

```json
{
  "data": [
    {
      "theme_id": "T2", "name": "App Performance & Execution", "is_other": false,
      "summary": "Issues with app lag, freezes, crashes, slow loading and incorrect order handling causing missed trades.",
      "includes": ["crashes", "lag", "freezes", "wrong order execution"],
      "excludes": ["chart tool requests", "withdrawal delays", "brokerage fees", "onboarding", "support"],
      "keywords": ["crash", "lag", "freeze", "order execution", "performance", "bug"],
      "count": 184, "share": 0.1604, "avg_rating": 1.73, "neg_share": 0.9891, "note_rank": 1,
      "availability": {}
    },
    {
      "theme_id": "OTHER", "name": "Other", "is_other": true,
      "summary": "Specific issues no theme covers (OTHER) and general praise or anger with no topic (GENERIC).",
      "includes": [], "excludes": [], "keywords": [],
      "count": 574, "share": 0.5004, "avg_rating": 3.81, "neg_share": 0.2857, "note_rank": null,
      "availability": {}
    }
  ]
}
```

### `GET /analyses/{week}/themes/{theme_id}`

Details of one theme. `theme_id` is a theme ID or `OTHER`. The response has:
- the sentiment split and rating distribution;
- weekly volume (`share` is of that week's processed reviews);
- `other_breakdown`, for `OTHER` only;
- up to 3 positive and 3 negative example reviews. PII-free and non-profane reviews come first, then the most helpful, then the newest.

```json
{
  "data": {
    "theme": {"theme_id": "T2", "name": "App Performance & Execution", "count": 184, "share": 0.1604, "…": "…"},
    "sentiment": {"positive": 0, "neutral": 2, "negative": 182},
    "rating_distribution": {"1": 125, "2": 18, "3": 17, "4": 13, "5": 11},
    "weekly": [{"week_id": "2026-W38", "count": 26, "share": 0.1818}, {"week_id": "2026-W39", "count": 28, "share": 0.1958}],
    "other_breakdown": null,
    "positive_examples": [],
    "negative_examples": [
      {
        "review_id": "e7b77197…", "source": "play_store", "rating": 3, "title": null,
        "text": "<review text>", "date": "2026-09-18T09:17:06Z", "week_id": "2026-W38",
        "app_version": "18.17.3", "thumbs_up": 1436, "theme_id": "T2",
        "theme_name": "App Performance & Execution", "sentiment": "negative", "pii_redacted": false
      }
    ]
  }
}
```

### `GET /analyses/{week}/analytics?week=&from=&to=&rating=&theme=&sentiment=`

The Review Analytics page under any filters:
- the star distribution, both averages and the sentiment split;
- the theme distribution (themes plus Other) and `other_breakdown`;
- weekly volume, and processed vs collected vs excluded.

With no filters this is the Overview's metric block. Example `?week=2026-W45&rating=1,2`:

```json
{
  "data": {
    "run_week": "2026-W48",
    "filter": {"weeks": ["2026-W45"], "ratings": [1, 2]},
    "denominator": "processed_reviews",
    "processed": 50, "rated_count": 50, "avg_rating": 1.08,
    "collected": 103, "excluded": 53, "collected_avg_rating": 1.12,
    "rating_distribution": {"1": 46, "2": 4, "3": 0, "4": 0, "5": 0},
    "sentiment_distribution": {"positive": 1, "neutral": 1, "negative": 48},
    "theme_distribution": [
      {"theme_id": "T2", "name": "App Performance & Execution", "count": 9, "share": 0.18, "is_other": false, "note_rank": 1},
      {"theme_id": "T3", "name": "Withdrawals & Payments", "count": 9, "share": 0.18, "is_other": false, "note_rank": null}
    ],
    "other_breakdown": {"OTHER": 9, "GENERIC": 4},
    "weekly_volume": [
      {"week_id": "2026-W45", "start_date": "2026-11-02", "end_date": "2026-11-08", "processed": 50, "collected": 103, "excluded": 53}
    ],
    "exclusion_reasons": null,
    "availability": {"exclusion_reasons": "not_applicable_to_filter"}
  }
}
```

With `?theme=T2`, the collected figures can't be computed:

```json
{"data": {"processed": 184, "avg_rating": 1.73, "collected": null, "excluded": null, "collected_avg_rating": null,
  "availability": {"collected": "not_applicable_to_filter", "excluded": "not_applicable_to_filter",
    "collected_avg_rating": "not_applicable_to_filter", "weekly_volume.collected": "not_applicable_to_filter",
    "exclusion_reasons": "not_applicable_to_filter"}, "…": "…"}}
```

Unfiltered, `exclusion_reasons` is `{"too_short": 7670, "emoji_only": 243, "hinglish": 158, "non_latin_script": 51, "not_english": 12, "empty": 2, "duplicate": 0}`.

### `GET /analyses/{week}/reviews?…filters&sort=&page=&page_size=`

The processed reviews behind any chart segment or theme.
- **Sorts:** `newest` (default), `oldest`, `rating_asc`, `rating_desc` and `helpful`.
- **`pii_redacted: true`** means part of the text was replaced, e.g. `[PHONE]`.

Example `?theme=T5&sort=helpful&page_size=2`:

```json
{
  "data": [
    {
      "review_id": "05e8d66e…", "source": "play_store", "rating": 1, "title": null,
      "text": "<review text>", "date": "2026-09-21T12:06:35Z", "week_id": "2026-W39",
      "app_version": "18.17.3", "thumbs_up": 374, "theme_id": "T5",
      "theme_name": "Onboarding & Support", "sentiment": "negative", "pii_redacted": false
    }
  ],
  "meta": {"…": "…", "page": 1, "page_size": 2, "total": 128, "total_pages": 64, "sort": "helpful", "filter": {"themes": ["T5"]}}
}
```

### `GET /analyses/{week}/weeks`

The Weekly Trends table: one row per week of the window, oldest first, plus week-over-week figures.

**Each row has:**
- `collected`, `processed` and `excluded` (no reasons per week);
- both averages and the sentiment split;
- `top_theme`, the named theme with the most reviews, and `other` beside it (Other is the largest bucket every week);
- `themes`, each theme's change in share against the week before.

**When a change counts as significant.** `significant` is `true` or `false` only when all three guards pass:
- both weeks have at least 30 processed reviews;
- the theme has at least 10 reviews in one of the two weeks;
- the change is measured against a 5-point threshold (`share_change` of at least 0.05) to decide `true` or `false`.

If a guard fails, `significant` is `null` with `reason: "insufficient_sample"`. The first week has `reason: "no_previous_week"`.

**`wow`** is the latest week against the one before it (D12).

```json
{
  "data": {
    "run_week": "2026-W48",
    "weeks": [
      {
        "week_id": "2026-W43", "start_date": "2026-10-19", "end_date": "2026-10-25",
        "collected": 889, "processed": 101, "excluded": 788, "rated_count": 101,
        "avg_rating": 2.7, "collected_avg_rating": 4.42,
        "sentiment": {"positive": 22, "neutral": 14, "negative": 65},
        "top_theme": {"theme_id": "T5", "name": "Onboarding & Support", "count": 17, "share": 0.1683, "is_other": false, "note_rank": null},
        "other": {"theme_id": "OTHER", "name": "Other", "count": 41, "share": 0.4059, "is_other": true, "note_rank": null},
        "themes": [
          {"theme_id": "T1", "name": "Chart & Trading Tools", "is_other": false, "count": 12, "share": 0.1188,
           "previous_count": 7, "previous_share": 0.0673, "share_change": 0.0515, "significant": true, "reason": null},
          {"theme_id": "T2", "name": "App Performance & Execution", "is_other": false, "count": 15, "share": 0.1485,
           "previous_count": 16, "previous_share": 0.1538, "share_change": -0.0053, "significant": false, "reason": null}
        ],
        "availability": {}
      }
    ],
    "wow": {"week_id": "2026-W47", "previous_week_id": "2026-W46", "changes": ["…same shape as themes"]},
    "thresholds": {"min_week_sample": 30, "min_theme_week_count": 10, "significant_change_pts": 0.05}
  }
}
```

An empty week has `processed: 0`, `avg_rating: null` and `availability: {"avg_rating": "no_reviews"}`, `top_theme: null`, and theme shares of `null`.

### `GET /analyses/{week}/weeks/{week_id}`

One week in detail: its trends row plus the full analytics block for that week. This is the same as `/analytics?week={week_id}`.

```json
{"data": {"week": {"week_id": "2026-W43", "…": "as one row of /weeks"}, "analytics": {"filter": {"weeks": ["2026-W43"]}, "processed": 101, "collected": 889, "…": "…"}}}
```

For the week's reviews, use `/reviews?week={week_id}`.

### `GET /analyses/{week}/featured-reviews?kind=best|worst`

Chosen by code, once, when the analysis was finalised, so they never change.

**Which reviews qualify:**
- **Best:** positive reviews with 5★, then 4★. **Worst:** negative reviews with 1★, then 2★.
- Only PII-free, non-profane reviews of 12–150 words.

**Order:** the most helpful first, then a named theme ahead of Other, then the newest. At most 2 come from any one theme.

**Text:** each review's `text` is exactly the stored text.

```json
{
  "data": [
    {
      "kind": "worst", "position": 1,
      "selection_reason": "1★ negative review about Onboarding & Support; 374 people found it helpful",
      "review": {"review_id": "05e8d66e…", "rating": 1, "text": "<review text>", "theme_id": "T5", "theme_name": "Onboarding & Support", "thumbs_up": 374, "…": "…"}
    }
  ]
}
```

### `GET /analyses/{week}/actions`

The note's three actions. `title` is the action and `description` is its rationale. The evidence is computed in code:
- the theme's count, share, negative share and average rating, which are the note's numbers;
- the note's quote for the theme;
- up to 3 example review IDs from the theme, negative first.

Pass those IDs to `/reviews` to show them.

```json
{
  "data": [
    {
      "position": 1, "theme_id": "T2", "owner_team": "Platform",
      "title": "Add crash monitoring and optimise order engine.",
      "description": "Stops missed trades and freezes.",
      "evidence": {
        "theme_id": "T2", "theme_name": "App Performance & Execution",
        "count": 184, "share": 0.1604, "neg_share": 0.9891, "avg_rating": 1.73,
        "quote": {"text": "<review text>", "rating": 1},
        "example_review_ids": ["e7b77197…", "d9a782d3…", "781c052f…"]
      }
    }
  ]
}
```

### `GET /analyses/{week}/report`

The note's details and the master Google Doc. No draft and no recipient: the scheduled run delivers the week by itself, and viewers draft their own emails (`/report/email`).

```json
{
  "data": {
    "run_week": "2026-W48",
    "note": {
      "title": "Groww — Weekly Review Pulse (Week of 23 Nov 2026)",
      "period": "Period: 14 Sep – 22 Nov 2026 · 1,147 reviews analysed · Avg ★2.9 · All 9,283 ratings: ★4.4",
      "summary_line": "Overall health is weak: 1,147 reviews, average rating 2.9, and three major negative themes dominate.",
      "word_count": 214, "created_at": "2026-12-01T18:50:47.403759Z",
      "themes": ["App Performance & Execution", "Onboarding & Support", "Brokerage Fees & Pricing"]
    },
    "doc": {"status": "generated", "url": "https://docs.google.com/document/d/<doc-id>/edit", "appended_at": "2026-12-01T20:45:03.642946Z"}
  }
}
```

| `doc.status` | Meaning | Frontend |
|--------------|---------|----------|
| `generated` | The week's section is in the master Doc; `url` opens it | "Open Google Doc" |
| `pending` | Being delivered now | Pending |
| `failed`, `unknown` | Delivery didn't complete; the operator retries it | "Doc not available yet" |
| `not_requested` | Not delivered yet | "Doc not available yet" |

`url` is `null` unless the status is `generated`.

### `GET /analyses/{week}/report/export?format=md|txt`

Downloads the week's validated note: `md` (default, `text/markdown`) or `txt` (`text/plain`), with `Content-Disposition: attachment; filename="review-pulse-2026-W48.md"`. It is word for word the text delivered to the master Doc. The response is the file, not the JSON envelope. The dashboard's Export bar downloads `md`.

### `GET /analyses/{week}/report/email`

Subject and plain-text body for an email about the week, for a client to send from its own mail app. The dashboard no longer uses it: its Reports page drafts through the MCP server (`POST …/report/draft`). The server sends nothing, stores nothing and returns no recipient. The text is built and privacy-checked exactly like the Gmail draft delivery writes.

```json
{
  "data": {
    "run_week": "2026-W48",
    "subject": "Groww Review Pulse — Week of 23 Nov",
    "body": "Groww — Weekly Review Pulse (Week of 23 Nov 2026)\nPeriod: …\n\nTop Themes\n1. …\n\nFull history, all weeks: https://docs.google.com/document/d/<doc-id>/edit\n",
    "doc_url": "https://docs.google.com/document/d/<doc-id>/edit"
  }
}
```

The Doc line appears only once the week is in the master Doc (`doc_url` is otherwise `null`). The frontend can add a link to the dashboard page.

## Jobs (operator)

*Admin token. The dashboard never calls these routes; it shows the analysis through `GET /status`. (Its Reports page queues `report_doc` / `report_draft` jobs through the report routes below, once the operator enters the token.)*

`pulse serve` runs one worker thread. It runs queued jobs one at a time, each as a CLI subprocess with its own log at `data/logs/jobs/<job_id>.log`:

| Job `kind` | Command | Queued by |
|------------|---------|-----------|
| `analysis` with `deliver: true` | `pulse --log-file <data_dir>/logs/W.jsonl run --week W --result-json …`: analyses, then delivers | `POST /schedule/trigger` (the weekly schedule, D14). The worker first takes a `pre-W` backup of the database. |
| `analysis` (no `deliver`) | `pulse run --week W --dry-run --result-json …` | Nothing today: no route queues one for a chosen week |
| `report_doc` | `pulse deliver --week W --only doc --result-json …` | `POST /analyses/{week}/report/doc` (operator) |
| `report_draft` | `pulse deliver --week W --only draft [--to <emails>] --result-json …` | `POST /analyses/{week}/report/draft` (operator) |

An analysis job stops once the note is validated and the week **finalised**, unless it was queued by the weekly schedule with `deliver: true`: then it also delivers the week (Doc append, then Gmail draft). GitHub Actions is the only scheduler; it calls [`POST /schedule/trigger`](#schedule-operator).

**Job statuses:**

| Status | Meaning |
|--------|---------|
| `queued` | Waiting for the worker. `next_attempt_at` may delay it, e.g. while a manual CLI run holds the week. |
| `running` | The subprocess is working. `stage` is the run's stage, and `progress.labelled / progress.total` count reviews while classifying. |
| `paused` | Stopped by Groq's daily cap. It resumes on its own at `next_attempt_at`, carrying on from where it stopped. |
| `succeeded`, `failed`, `cancelled` | Finished. `error` says why a job failed. |
| `interrupted` | The process died a second time. The next scheduled trigger resumes the run. |

**What happens when something goes wrong:**
- **Server restart:** if the server dies mid-job, the next start resumes that job once (`progress.resumes`). Completed stages are never re-run.
- **Cancel:** cancelling stops the subprocess; the next scheduled trigger resumes the run.
- **One run at a time:** a week is locked by a lease while any `pulse` command or job works on it.
- **Subprocess exit codes:** `0` ok, `75` paused, `1` failed, `130` interrupted.

**A job:**

```json
{
  "data": {
    "job_id": "3f9c1a7be2d04c55", "kind": "analysis", "run_week": "2026-W49", "status": "running",
    "stage": "classifying", "progress": {"labelled": 412, "total": 1103, "resumes": 0},
    "attempt": 1, "cancel_requested": false, "next_attempt_at": null,
    "requested_at": "2026-12-07T03:30:00Z", "started_at": "2026-12-07T03:30:01Z",
    "heartbeat_at": "2026-12-07T04:02:16Z", "finished_at": null, "error": null
  }
}
```

A paused job looks the same, with `"status": "paused"`, `"next_attempt_at": "2026-12-08T00:00:12Z"` and `"error": "[classify] Groq rate limit: next window in …"`.

### `GET /analysis-jobs?kind=&run_week=&page=&page_size=`

All jobs, newest first: analysis and report jobs alike. `kind` and `run_week` filter them.

### `GET /analysis-jobs/{job_id}`

One job, in the shape above. Poll it every few seconds for live progress.

`POST /analysis-jobs` (starting an analysis) does not exist: it answers `405`, with or without the token.

### `POST /analysis-jobs/{job_id}/cancel` → `202`

- A queued or paused job is cancelled at once.
- A running job gets `cancel_requested: true`, and the worker stops it within seconds.
- `409 job_finished` if the job has already ended.

## Schedule (operator)

*Admin token. Called by GitHub Actions (`.github/workflows/weekly-analysis.yml`), never by the dashboard. CORS never allows it: it gets no CORS headers, preflight included, so no browser can call it.*

### `POST /schedule/trigger` → `202` or `200`

Runs the weekly schedule's decision for the **current** week (IST). No body and no query parameters: the caller can't pick a week or force a re-run. The window is the one `GET /status` reports: from Monday 09:00 IST (`schedule.weekday` / `time`) for `retry_for_days` days. The first matching row wins:

| # | Condition | Response |
|---|-----------|----------|
| 1 | Outside the week's window | `200`, `reason: outside_window` |
| 2 | The week's run is `done` (delivered; "finalised" is not enough) | `200`, `reason: delivered` |
| 3 | Needs a person: the run is `aborted`, an append was left `pending`, or the last draft call never confirmed. Automation never retries these. | `200`, `reason: needs_attention`, `message` says what to check |
| 4 | A job for the week is queued, running or paused (also the answer when two triggers race) | `200`, `reason: active`, `job_id` |
| 5 | Someone holds the week's lease | `200`, `reason: busy` |
| 6 | 3 scheduled runs of the week ended `failed` (`paused`, `cancelled`, `interrupted` don't count) | `200`, `reason: too_many_failures` (logged at error level) |
| 7 | Otherwise | `202`, `action: queued`: an `analysis` job with `deliver: true`; `Location` names it |

```json
{"data": {"action": "queued", "run_week": "2026-W50", "reason": null, "job_id": "3f9c1a7be2d04c55", "message": null},
 "meta": {"…": "…", "run_week": "2026-W50"}}
```

- `401` without the admin token (a share token is refused too); `503 worker_unavailable` without the job worker.
- Every call is logged as a `schedule.trigger` event (`run_week`, `action`, `reason`; never the token). When a run is queued (or row 6 applies) while the previous week isn't delivered, `schedule.previous_unfinished` is logged too.
- Try it locally: `curl -X POST -H "Authorization: Bearer <token>" http://localhost:8000/api/v1/schedule/trigger`. Outside the window it answers `outside_window`.

## Reports (operator)

*Admin token. The scheduled run delivers each week by itself (master Doc append, then a Gmail draft to `delivery.draft_to`). These routes are for the operator to check delivery and retry a step that failed. The dashboard shows the report through the public `/analyses/{week}/report` routes.*

### `GET /analyses/{week}/report/delivery`

The public report plus the Gmail draft status and ID. Email is drafts only (D5): nothing is ever sent.

```json
{"data": {"run_week": "2026-W48", "note": {"…": "as /report"}, "doc": {"…": "as /report"},
  "email": {"status": "drafted", "draft_id": "<draft-id>"}, "updated_at": "2026-12-01T20:45:04.988939Z"}}
```

| Channel | Status | Meaning |
|---------|--------|---------|
| `doc` | `pending` | A Doc job is queued or running |
| | `generated` | The week's section is in the master Doc (confirmed by the server) |
| | `unknown` | An append or Doc creation never confirmed (transport failure or crash); check the Doc by hand |
| | `failed` | The server refused the last attempt (its error is in `/reports`); retrying is safe |
| | `not_requested` | Not delivered yet |
| `email` | `pending` | A draft job is queued or running |
| | `drafted` | A Gmail draft exists (`draft_id`) |
| | `unknown` | The last draft call never confirmed (transport failure, unreadable reply, or a crash mid-call). It may be in Gmail Drafts: check, then `pulse deliver --confirm-draft` or `--retry-draft`. Until then nothing drafts again. |
| | `failed` | The server refused the last attempt |
| | `not_requested` | Not drafted yet |

The status is worked out in this order:
1. a queued or running job for that channel;
2. what exists: the section in the Doc, or a draft ID (unless the last draft call never confirmed: `unknown`);
3. the channel's last delivery event;
4. for weeks delivered before events were recorded (W48), the run's delivery record.

Both `POST` routes below queue a job (`202`, the job in the body). The analysis must be finalised, or the response is `404`.

### `POST /analyses/{week}/report/doc` → `202`

Creates the master Doc once if there is none, then appends the week's section to it.

**Refusals:**
- `409 already_generated` if the section is already there;
- `409 needs_check` after an append that never confirmed;
- `409 job_active` if a Doc job is already active;
- `503` without the worker or the MCP configuration.

### `POST /analyses/{week}/report/draft` → `202`

Creates a Gmail draft linking to the Doc. The draft is **never sent**: `send_email` is on no allowlist.

Optional JSON body: `{"to": "pm@example.com, lead@example.com"}`, up to 10 addresses separated by commas, semicolons or spaces. Duplicates are dropped. Without `to` (or with an empty one), the draft goes to `delivery.draft_to`. The dashboard's Reports page sends the addresses typed in its **To** field.
- `422 validation_error` for a malformed address or more than 10;
- `503 mcp_unavailable` without `to` while `delivery.draft_to` is still the placeholder;
- `409 doc_required` until the Doc status is `generated`;
- `409 needs_check` while the email status is `unknown` (the last draft may already be in Gmail Drafts).
- A new draft replaces the stored draft ID; the old draft stays in Gmail.

### `GET /reports?run_week=&page=&page_size=`

The delivery history: one event per MCP call, newest first.

```json
{
  "data": [
    {"event_id": 7, "run_week": "2026-W49", "channel": "email", "action": "draft", "status": "succeeded",
     "doc_url": null, "external_id": "r-2931549841764654638", "error": null,
     "requested_at": "2026-12-07T05:10:02Z", "completed_at": "2026-12-07T05:10:04Z"},
    {"event_id": 6, "run_week": "2026-W49", "channel": "doc", "action": "append", "status": "failed",
     "doc_url": "https://docs.google.com/document/d/<doc-id>/edit", "external_id": null,
     "error": "Google API rate limit or quota hit. Wait a minute and retry.",
     "requested_at": "2026-12-07T05:01:40Z", "completed_at": "2026-12-07T05:01:41Z"}
  ],
  "meta": {"…": "…", "page": 1, "page_size": 25, "total": 7, "total_pages": 1}
}
```

**Event fields:**
- `action` is `create_doc`, `append` or `draft`.
- `status` is:
  - `pending` while the call is in flight, or if it never confirmed;
  - `succeeded`, with the Doc or Draft ID;
  - `failed`, with the server's error;
  - `unknown` when the transport failed and the call may have landed.

## Share links (operator)

The dashboard is public and read-only, so **the normal way to share is the dashboard page's own URL**; the frontend doesn't create or manage share links. A pinned share link is an operator tool for the rare case that needs one: it shows **one** finalised analysis, stays pinned to it after later weeks are analysed, expires, and can be revoked.

**Expiry and storage:**
- A link expires after 30 days by default (`share.default_days`), 90 at most (`share.max_days`).
- It never outlives the run's review retention. For W48 that is 22 Feb 2027.
- Only the token's sha256 is stored; the raw token appears in the create response and nowhere else.

### Managing links (admin token)

| Route | Result |
|-------|--------|
| `POST /analyses/{week}/share-links` | `201` with the token and URL, shown once. Body (all optional): `{"label": "Exec review", "expires_in_days": 14, "include_report_link": false}` |
| `GET /analyses/{week}/share-links` | The week's links: `state` (`active` / `expired` / `revoked`), `expires_at`, `last_accessed_at`, `access_count`. Never the token. |
| `DELETE /share-links/{link_id}` | `204`. Revoked at once; revoking twice is fine. |

```json
{
  "data": {
    "link_id": "a1b2c3d4e5f60718", "run_week": "2026-W48", "label": "Exec review",
    "include_report_link": false, "state": "active",
    "created_at": "2026-12-02T11:51:34Z", "expires_at": "2027-01-01T11:51:34Z",
    "revoked_at": null, "last_accessed_at": null, "access_count": 0,
    "token": "<43-character token>", "url": "http://localhost:5173/share/<token>"
  }
}
```

The URL points at the frontend (`share.frontend_base_url`); the frontend then calls the API's `/share/{token}` routes.

### Opening a link (no token, `GET` only)

| Route | Same data as |
|-------|--------------|
| `GET /share/{token}` | `/analyses/{week}/overview`; its report hides the Doc link as below |
| `GET /share/{token}/themes`, `/themes/{theme_id}` | `/analyses/{week}/themes…` |
| `GET /share/{token}/analytics?…filters`, `/reviews?…` | `/analyses/{week}/analytics`, `/reviews` |
| `GET /share/{token}/weeks`, `/weeks/{week_id}` | `/analyses/{week}/weeks…` |
| `GET /share/{token}/featured-reviews`, `/actions` | `/analyses/{week}/featured-reviews`, `/actions` |
| `GET /share/{token}/report` | `/analyses/{week}/report` |

The Doc `url` is `null` unless the link was created with `include_report_link: true`.

**Never exposed through a share link:**
- jobs and delivery triggers;
- the draft, its ID and its recipient;
- share-link management;
- configuration and internal errors.

**Behaviour:**
- **Errors:** an unknown token is `404`; an expired one is `410 link_expired`; a revoked one is `410 link_revoked`.
- **Rate limit:** each IP may make `share.rate_limit_per_minute` requests a minute (60 by default). Beyond that the response is `429` with `Retry-After`. Failed guesses count too.
- **Audit:** each successful request updates the link's `last_accessed_at` and `access_count`.
- **Logs:** the server writes the path as `/share/***`, so the token never appears in a log line.
