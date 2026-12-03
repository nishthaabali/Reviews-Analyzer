# Design → API map (F0)

Every visible data element of the Stitch export ([design/](design/), copied from
`stitch_pulsator_review_intelligence_dashboard/`), where its data comes from, how it is
formatted, and what is shown when the value is missing. It also lists the controls that were
removed (§3.3 of [implementation-plan.md](../implementation-plan.md)) and the gaps between the
design and the API, each with the decision taken.

**Rules applied everywhere** (plan §3.1)

- All endpoints are public `GET`s under `/api/v1`. `{w}` is the run week, e.g. `2026-W48`.
- Formatting only: counts `9,283`; shares `0.1604 → 16.0%`; changes `0.0515 → +5.2 pts`;
  averages to 2 dp (`2.90`, `4.42 ★`); review ratings `5.0 ★`; instants in IST
  (`2 Dec 2026, 16:31 IST`); calendar dates as given (`14 Sep – 22 Nov 2026`).
- A `null` is shown with its `availability` reason through `<Unavailable>` ("Not applicable to
  this filter", "Not enough data", "No reviews this week", "Reviews purged after 12 weeks"),
  never as `0` and never hidden.
- Where the API gives a count but no share, the dashboard shows the count. It doesn't divide.
- Colours: sentiment tokens. Ratings 4–5 ★ positive, 3 ★ neutral, 1–2 ★ negative. A theme's
  colour comes from its `neg_share` (≥ 50% negative, ≥ 25% mixed, else positive). A
  week-over-week change is coloured only when the API marks it `significant`.

## Shell (every screen)

| Element                                                 | Source                                                                                 | Notes / missing case                                                                         |
| ------------------------------------------------------- | -------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------- |
| Product name, package                                   | `GET /analyses/{w}` → `product.name`, `product.package`                                | "Unnamed product" if null                                                                    |
| Window chip                                             | `window.start/end`, `run_week`                                                         | Also the **analysis selector** (added): `GET /analyses`                                      |
| "Updated …"                                             | `finalized_at` (IST)                                                                   |                                                                                              |
| ~~Run Analysis~~                                        | **Removed**                                                                            | Replaced by the status: `GET /status` (below)                                                |
| Status                                                  | `/status` → `current.state`, `stage`, `progress`, `resumes_at`, `schedule.next_run_at` | All 7 states worded as in api.md; display only                                               |
| **Copy link / Share** (added)                           | —                                                                                      | Current URL pinned to `/analyses/{w}/…`, filters included; `navigator.share` where available |
| **New analysis banner** (added)                         | `/status` → `latest.run_week`                                                          | Only on a pinned, older analysis                                                             |
| ~~Sidebar "Illustrative Dataset"~~                      | **Removed**                                                                            | Replaced by the schedule: `schedule.weekday`, `time`                                         |
| ~~Sidebar "Action Plan" nav item~~ (design-system file) | **Not built**                                                                          | Actions live on Overview (and in the note); no separate page                                 |

## Overview

| Element                                   | Source                                                                      | Notes / missing case                                          |
| ----------------------------------------- | --------------------------------------------------------------------------- | ------------------------------------------------------------- |
| Subtitle                                  | `product.name`, `window.weeks`                                              |                                                               |
| "View Latest Report"                      | link → `/analyses/{w}/reports`                                              |                                                               |
| Analysis Period card                      | `window.weeks`, `window.start/end`, first/last `weeks[].week_id`            |                                                               |
| Reviews Collected                         | `/overview` → `analysis.key_metrics.collected`                              | `availability.collected`                                      |
| ~~"Raw Play Store fetch"~~                | **Changed** to "Every review in the window"                                 | No source field (gap G1)                                      |
| Reviews Processed                         | `key_metrics.processed`                                                     |                                                               |
| ~~"86.8% normalised"~~                    | **Changed** to "English, 9+ words, PII-scrubbed" (the metric contract)      | No share in the API (G2)                                      |
| Avg Processed Rating                      | `key_metrics.avg_rating`, `rated_count`                                     | `availability.avg_rating`                                     |
| **All collected ratings** (added, D6)     | `key_metrics.collected_avg_rating`                                          | Both averages, each labelled                                  |
| Reviews Excluded                          | `key_metrics.excluded`                                                      |                                                               |
| ~~"13.2% spam or empty"~~                 | **Changed** to the top reasons: `metrics.exclusion_reasons`                 | All reasons in the tooltip                                    |
| Top 5 Themes                              | `/overview` → `themes[]` (`name`, `summary`, `count`, `share`, `neg_share`) | Ranked by count, as the API orders them                       |
| Theme "+14% WoW"                          | `weekly.wow.changes[].share_change`, `significant`, `reason`                | `+0.4 pts WoW`; "Not enough data" when `share_change` is null |
| Theme "Negative / Mixed / Positive" badge | **Changed** to "99% negative" from `neg_share`                              | The API has no label (G3)                                     |
| **Other** (added, D10)                    | `themes[is_other]`, `metrics.other_breakdown`                               | "221 specific issues · 353 general praise or complaints"      |
| Weekly snapshot chart                     | `weekly.weeks[]` → `collected`, `processed`, `avg_rating`                   | Each week links to its reviews; data table                    |
| Sentiment summary                         | `metrics.sentiment_distribution`                                            | **Counts**, not "67% Pos" (G2)                                |
| Best / Worst reviews                      | `featured.best[]`, `featured.worst[]` → `review`                            | Verbatim; 2 shown + "Show 3 more"; "View in explorer"         |
| ~~"Google Play Review"~~                  | `review.source`                                                             | "Google Play review" / "App Store review"                     |
| Key Recommendations                       | `actions[]` → `title`, `description`, `owner_team`, `evidence`              | Evidence: count, share, neg share, avg, the note's quote      |
| ~~High / Medium / Low Priority~~          | **Changed** to "#1 · Platform" (`position`, `owner_team`)                   | No priority in the API (G4)                                   |
| **Weekly note** (added)                   | `report.note`, `report.doc`                                                 | "Open Google Doc" only when `doc.status = generated`          |
| **Analysis status panel** (added, F5)     | `GET /status`                                                               | Latest, next, current state, progress, schedule; no controls  |

## Themes & Insights · theme detail

| Element                                           | Source                                                                      | Notes / missing case                                                                      |
| ------------------------------------------------- | --------------------------------------------------------------------------- | ----------------------------------------------------------------------------------------- |
| Distribution & sentiment mix                      | `GET …/themes`, `GET …/themes/{id}` → `sentiment`                           | Each sentiment segment links to `analytics?theme=&sentiment=`                             |
| ~~"7,375 theme-tagged; remaining 3,475 general"~~ | **Changed** to "Other holds 574"                                            | No subtraction in the frontend (G2)                                                       |
| Theme card header                                 | `ThemeInfo` → `name`, `neg_share`, `summary`, `count`, `share`, `note_rank` | "#1 in the note" chip (added)                                                             |
| WoW                                               | `GET …/weeks` → `wow.changes`                                               | As on Overview                                                                            |
| Sentiment breakdown                               | `ThemeDetail.sentiment`                                                     | Counts                                                                                    |
| 12-week volume sparkline                          | `ThemeDetail.weekly[]` → `count`, `share`                                   | Data table                                                                                |
| ~~Sparkline caption "Peaked in W5 …"~~            | **Removed**                                                                 | Narrative with no source (G5)                                                             |
| Negative / positive example                       | `negative_examples[0]`, `positive_examples[0]`                              | "No positive review in this theme."                                                       |
| **Theme detail page** (added)                     | `GET …/themes/{id}`                                                         | Includes, excludes, keywords, rating distribution, weekly bars, all examples, all reviews |
| All reviews of the theme                          | `GET …/reviews?theme={id}`                                                  | Review explorer, paginated                                                                |

## Review Analytics

| Element                                              | Source                                                                                                                                | Notes / missing case                                                           |
| ---------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------ |
| Filters (week, rating, theme)                        | URL ↔ `/analytics`, `/reviews` query                                                                                                  | Added: date range, sentiment                                                   |
| Star rating distribution                             | `/analytics` → `rating_distribution`, `rated_count`                                                                                   | Rows link to the rating filter; counts only (G2)                               |
| "3.8 / 5.0 avg"                                      | `avg_rating`                                                                                                                          | Plus **all collected** `collected_avg_rating` (D6)                             |
| Sentiment donut                                      | `sentiment_distribution`, `processed`                                                                                                 | Centre shows the review count, not "67%" (G2)                                  |
| ~~"Positive sentiment up +4.2 pts vs prior window"~~ | **Removed**                                                                                                                           | No source (G5)                                                                 |
| Normalisation funnel                                 | `collected`, `processed`, `excluded`                                                                                                  | Theme or sentiment filter → "Not applicable to this filter"                    |
| ~~"(86.8%)" in the funnel~~                          | **Removed**                                                                                                                           | (G2)                                                                           |
| Excluded reasons line                                | `exclusion_reasons`                                                                                                                   | Filtered → "Not applicable to this filter (given for the whole analysis only)" |
| **Theme distribution** (added)                       | `theme_distribution`, `other_breakdown`                                                                                               | Rows link to the theme filter                                                  |
| **Weekly volume** (added)                            | `weekly_volume[]`                                                                                                                     | Bars link to the week filter                                                   |
| Reviews table                                        | `GET …/reviews` → `date`, `week_id`, `rating`, `theme_name`, `sentiment`, `text`, `title`, `app_version`, `thumbs_up`, `pii_redacted` | Sort and pagination in the URL; "Show more" for long text                      |
| ~~"illustrative verbatim reviews"~~                  | **Changed** to the API's `meta.total`                                                                                                 |                                                                                |
| Reset Filters                                        | Filter bar                                                                                                                            |                                                                                |

## Weekly Trends · week detail

| Element                                       | Source                                                                                                        | Notes / missing case                                                             |
| --------------------------------------------- | ------------------------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------- |
| Rating trajectory                             | `GET …/weeks` → `weeks[].avg_rating`                                                                          | Plus all-collected average dashed (D6); lowest/highest marked                    |
| ~~"W5 dip → W12 recovery" / release markers~~ | **Changed** to "Lowest W45 (2.66★) · Highest W42 (3.12★)"                                                     | Release markers have no source (G5)                                              |
| Week inspector                                | the selected `WeekRow`                                                                                        | Selected week in the URL: `/trends/{week_id}`                                    |
| ~~Inspector narrative note~~                  | **Changed** to the week's significant changes                                                                 | From `themes[].significant`                                                      |
| Table columns                                 | `collected`, `processed`, `excluded`, `avg_rating`, `collected_avg_rating`, `sentiment`, `top_theme`, `other` | Excluded, All ratings and Other added                                            |
| ~~"Notable Pattern"~~                         | **Changed** to "Significant Changes"                                                                          | `significant: true` themes, or "No previous week to compare" / "Not enough data" |
| **Week detail** (added)                       | `GET …/weeks/{id}`                                                                                            | Theme changes table with the verdicts; rating and sentiment of the week          |

## Reports & Exports

| Element                                                                                                    | Source                                                | Notes / missing case                                                                                                                                                                                                                                          |
| ---------------------------------------------------------------------------------------------------------- | ----------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Subtitle                                                                                                   | —                                                     | "Deliver to Google Docs and Gmail, or download the note."                                                                                                                                                                                                     |
| Google Docs card                                                                                           | `GET …/report` → `note`, `doc`                        | Status chip by `doc.status`                                                                                                                                                                                                                                   |
| ~~"Generated At … UTC"~~                                                                                   | `note.created_at`, `doc.appended_at` in IST           |                                                                                                                                                                                                                                                               |
| ~~"Included Contents" (KPI list)~~                                                                         | **Changed** to the note's `summary_line` and `themes` |                                                                                                                                                                                                                                                               |
| Open Google Doc                                                                                            | `doc.url` when `generated`                            | Otherwise "Doc not available yet"                                                                                                                                                                                                                             |
| ~~Regenerate Doc~~                                                                                         | **Removed**                                           | Operator action                                                                                                                                                                                                                                               |
| **Export** (added)                                                                                         | `GET …/report/export?format=md`                       | One small bar: "Download note (.md)", word for word. No `.txt`, no print/PDF                                                                                                                                                                                  |
| ~~Stakeholder Email Delivery: status, Configured Recipients, Draft Email Digest, "Awaiting confirmation"~~ | **Replaced** by **Google Doc & Gmail** (MCP)          | Locked until the operator enters the admin token. Then `GET …/report/delivery` (status, polled while pending), "Append to Google Doc" (`POST …/report/doc`), a **To** field and "Create Gmail draft" (`POST …/report/draft`, never sent), "Open Gmail drafts" |
| ~~Recent Report Runs (Email Delivery, Recipients, "SMTP timeout")~~                                        | **Replaced** by **Past analyses**                     | `GET /analyses` + `GET …/report` per row: period, finalised, processed · avg, Doc, View                                                                                                                                                                       |

## Removed controls (must not come back)

Run Analysis · Refresh · Regenerate Doc · Draft Email Digest / Send / Resend · recipient
lists · delivery statuses · the Action Plan page. The client exposes only `GET` on dashboard
routes, a runtime guard and an ESLint rule block operator paths, and the unit and e2e tests
assert that every request is a credential-free `GET`.

## Gap list and decisions

**Design shows data the API doesn't have**

| #   | Gap                                                                                                                  | Decision taken                                                                                                                                  |
| --- | -------------------------------------------------------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------- |
| G1  | "Raw Play Store fetch" (source of the collected count)                                                               | Neutral wording ("Every review in the window"). The API has `review.source` per review but no source for the totals.                            |
| G2  | Percentages the API doesn't compute: processed / collected, sentiment shares, rating shares, theme-tagged vs general | **Dropped**: counts are shown. The plan forbids business maths in the frontend. _Option:_ add the shares to `/analytics` in the backend.        |
| G3  | Theme sentiment label (Negative / Mixed / Positive)                                                                  | Shown as "99% negative" from `neg_share`, coloured by thresholds.                                                                               |
| G4  | Action priority (High / Medium / Low)                                                                                | Replaced by position and owner team. _Option:_ add a priority to the note's actions.                                                            |
| G5  | Narrative captions ("Peaked in W5…", "release markers", "+4.2 pts vs prior window")                                  | **Dropped**; replaced by data-backed text where possible (lowest/highest week, significant changes).                                            |
| G6  | Recipients, email delivery status, report-run history                                                                | **Dropped** (D13: not served to the dashboard).                                                                                                 |
| G7  | Action evidence `example_review_ids`: api.md says to pass them to `/reviews`, but `/reviews` has no ID filter        | Shown as "View the N reviews" (the theme, most helpful first). _Option:_ add `review_id` to the `/reviews` filters.                             |
| G8  | "Open a featured review in the explorer": no single-review endpoint                                                  | The link filters the explorer to the review's week, rating, theme and sentiment, sorted by helpfulness, and highlights the review (`?review=`). |

**API features the design has no place for**

| #   | Feature                                                                      | Placement                                                                                             |
| --- | ---------------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------- |
| A1  | Other bucket (D10)                                                           | Overview theme list, Themes page (its own card), Analytics theme distribution, Trends ("Other 57.7%") |
| A2  | Both averages (D6)                                                           | Overview rating card, Analytics header, Trends chart (dashed) and table, week inspector               |
| A3  | Availability reasons ("Not enough data", "Not applicable to this filter", …) | Wherever a value can be `null`                                                                        |
| A4  | Significance of weekly changes                                               | Trends "Significant Changes" column and the week detail verdicts                                      |
| A5  | Date-range and sentiment filters                                             | Filter bar                                                                                            |
| A6  | Pinned share links (`/share/{token}`)                                        | Not used (F6): sharing is copying the page URL                                                        |
