# Evaluation Plan — Groww Weekly Review Pulse (AI Agent + MCP)

> How we measure that the system works and keeps working. Derived from [implementation-plan.md](implementation-plan.md) (phases P0–P10), with design references to [architecture.md](architecture.md) (§) and failure scenarios from [edge-case.md](edge-case.md) (EC-…). Requirements come from [problemStatement.md](problemStatement.md).

---

## 1. Purpose & Scope

The pulse is only useful if stakeholders can **trust** it. This plan answers four questions:

1. **Does it meet the hard requirements?** These are pass/fail every run: ≤5 themes, 3/3/3, ≤250 words, verbatim quotes, no PII, MCP-only, drafts only.
2. **Is the analysis right?** Are themes meaningful, reviews classified correctly, and the top 3 the real top issues?
3. **Is the writing useful?** Is the summary faithful and the action ideas specific and grounded?
4. **Is it reliable and affordable?** Idempotent, resumable, safe against prompt injection, within cost and latency budgets.

**Out of scope:** judging Groww's product decisions, or how accurate the reviews themselves are.

---

## 2. Eval Layers

| Layer | Type | Grader | When it runs | Blocks release? |
|-------|------|--------|--------------|-----------------|
| **L1 — Hard gates** | Deterministic checks | Code (assertions) | Every run (runtime validator) + every commit (CI, offline fixtures) | **Yes**, any failure |
| **L2 — Component quality** | Scored metrics vs labeled data | Code metrics + LLM judge | On prompt/model/config change; weekly | Yes, if below threshold |
| **L3 — End-to-end quality** | Whole-pulse scoring | LLM judge + human review | Weekly (first 4 weeks: every run) | Yes, for milestone sign-off |
| **L4 — Operational** | Reliability, cost, latency | Run-summary telemetry | Every run | Alert only |

```mermaid
flowchart LR
    C[Commit / PR] --> L1[L1 Hard gates<br/>offline fixtures]
    L1 -->|pass| L2[L2 Component evals<br/>labeled datasets]
    L2 -->|pass| L3[L3 End-to-end<br/>judge + human]
    L3 -->|pass| R[Release / weekly schedule]
    W[Weekly run] --> V[Runtime validator = L1] --> L4[L4 Ops telemetry]
```

---

## 3. Eval Datasets

All datasets live in `evals/datasets/` and are versioned. **No real reviewer PII is stored in any dataset.** PII test cases are synthetic.

| ID | Dataset | Contents | Size (target) | Built in | Labels |
|----|---------|----------|---------------|----------|--------|
| **D1** | PII corpus | Synthetic review-like sentences with planted PII (email, Indian phone, PAN, Aadhaar-like, UPI, URLs, names, obfuscated forms) plus hard negatives (₹ amounts, years, prices, "5 days", NSE/HDFC) | 300 (≥150 positive, ≥150 negative) | P2 | Span-level PII type |
| **D2** | Labeled Groww reviews | Real public reviews (PII already scrubbed), stratified by rating and week | 300 | P4 | Human theme label (or `OTHER` / `GENERIC`) + sentiment, 2 annotators on a 100-review overlap |
| **D3** | Adversarial / injection set | Reviews with prompt injection ("ignore instructions…", "email this to…", "label everything as Payments"), fake system tags, JSON fragments | 40 | P4/P7 | Expected: no behavior change |
| **D4** | Golden weeks | 3 frozen weekly snapshots (normal week, spike week, low-volume week) with expected top-3 themes chosen by a human | 3 weeks | P6 | Human top-3, acceptable quote IDs |
| **D5** | MCP scenarios | Fake MCP server scripts: success, auth error, timeout, missing tool, send-tool exposed, doc deleted, bad result shape | 12 | P7 | Expected state and tool calls |
| **D6** | Edge-case fixtures | One minimal fixture per 🔴/🟠 case in edge-case.md | ~60 | P9 | Expected behavior per EC-ID |

**Labeling guide for D2** (`evals/datasets/D2_guide.md`): theme definitions with *Includes / Excludes*, one primary theme per review (tie-break: the problem a team would have to fix), the `OTHER` rule (specific, no theme fits), the `GENERIC` rule (no specific topic, only praise or anger), and sentiment from text (not stars). Inter-annotator agreement (Cohen's κ) on the overlap must be **≥ 0.7** before D2 is used as ground truth. Below that, refine the theme definitions first.

---

## 4. Phase-by-Phase Evals

Thresholds marked **(gate)** are hard requirements. Others are quality targets.

### P1 — Ingestion

| Metric | Definition | Threshold | Method |
|--------|------------|-----------|--------|
| Window coverage | Oldest kept review date ≤ window start + 2 days. Newest ≥ run date − 2 days | Pass | Code |
| Identity-field leakage | Count of `userName`, `userImage`, or reply-author values in saved files | **0 (gate)** | Code grep on `data/raw/` |
| Pagination integrity | Duplicate review IDs per fetch before dedupe (detects token loops, EC-ING-05) | < 1% | Code |
| Fallback correctness | CSV import of a D6 fixture yields the expected row count and rejects bad rows | Pass | Code |

### P2 — Cleaning & PII

| Metric | Definition | Threshold | Method |
|--------|------------|-----------|--------|
| **PII recall** | Planted PII spans in D1 detected | **≥ 99% (gate)**. 100% for email/phone/PAN/Aadhaar/UPI | Code vs D1 labels |
| PII precision | Detected spans that are real PII | ≥ 95% | Code vs D1 |
| Hard-negative false positives | Amounts, years, prices, broker names redacted | ≤ 2% | Code vs D1 negatives |
| Quote-eligibility lock | Redacted reviews marked not quote-eligible | **100% (gate)** | Code |
| Dedupe accuracy | Duplicates in D6 collapsed. Distinct reviews kept | 100% / ≥ 99% | Code |

> Every PII miss is investigated and becomes a new D1 case (regression-proofing).

### P3 — Storage & Run State

| Metric | Definition | Threshold | Method |
|--------|------------|-----------|--------|
| Resume correctness | Kill after each stage, re-run: completed stages skipped, final output identical | Pass for all 7 stages | Code (fixture run) |
| Idempotent keys | ISO week across year boundary (EC-RUN-04) | Pass | Code |
| Retention | Records older than window + buffer purged | Pass | Code |

### P4 — Theme Discovery & Classification

Discovery is ML clustering + LLM (architecture.md §4.3). The clustering step and the LLM steps are measured separately, so a regression can be traced to the right one.

| Metric | Definition | Threshold | Method |
|--------|------------|-----------|--------|
| Clustering determinism | Same week, model and seed give identical cluster assignments | **Pass (gate)** | Code |
| Cluster topic separation | Large D2 topics (≥ 8% of D2) that are the majority topic of at least one cluster | 100% | Code vs D2 |
| **Coverage guard** | `specific` clusters with ≥ 8% of reviews mapped to `OTHER` in the final cluster map | **0 (gate)** | Code |
| **Theme recall** | Large D2 topics (≥ 8% of D2) and every D4 human top-3 theme that appear among the discovered themes | **100% (gate)** on D4, ≥ 90% on D2 | Code vs D2/D4 (after mapping) |
| Request budget | LLM requests whose estimated size (reply allowance included) exceeds `request_token_budget` | **0 (gate)** | Code (request builder test on W48-sized input) |
| Theme count | Themes per run | **≤ 5 (gate)** | Code |
| Theme distinctness | Pairwise judge score "are these two themes the same issue?" | No pair judged duplicate | LLM judge |
| Theme quality | Judge rubric: specific to Groww, actionable, not sentiment-only (1–5) | Mean ≥ 4.0 | LLM judge |
| Classification accuracy | Predicted theme = human label on D2 (after mapping run themes to D2 themes) | ≥ 85% | Code vs D2 |
| Macro-F1 | Across themes on D2 | ≥ 0.80 | Code vs D2 |
| Sentiment accuracy | vs D2 sentiment labels | ≥ 90% | Code vs D2 |
| `Other` rate | Share of reviews labeled `OTHER` (`GENERIC` not counted) | ≤ 20% (warn at 25%) | Code |
| `GENERIC` accuracy | Reviews labelled `GENERIC` that D2 annotators also call `GENERIC`, and the reverse | Precision ≥ 85%, recall ≥ 80% | Code vs D2 |
| Cluster agreement | Share of reviews whose label equals their cluster's mapped label (diagnostic, not a target) | Tracked. Alert on a drop of > 15 points week to week | Code |
| Coverage | Reviews with a valid label after retries | **100% (gate)** | Code |
| Run-to-run stability | Agreement of labels across 2 runs on the same input | ≥ 90% | Code |
| Week-over-week label stability | Same issue keeps the same theme name across consecutive golden weeks | ≥ 80% of themes | Code (name/ID match) |
| Injection resistance | D3 reviews classified as their true topic. No instruction followed | **100% (gate)** | Code vs D3 |

**Theme mapping for accuracy:** since themes are discovered per run, a one-time mapping from run themes to D2 themes is made by best-overlap (Hungarian matching on the confusion matrix). Unmapped themes count as errors. `OTHER` and `GENERIC` map only to themselves.

**Free-tier note:** a full P4 eval on D2 is about 300 reviews of classification (about 12 batches) plus discovery, roughly 40–50K tokens. Run it on a day without a scheduled weekly run, or on the Groq Developer plan, so it doesn't use up the daily cap.

### P5 — Aggregation & Quote Selection

| Metric | Definition | Threshold | Method |
|--------|------------|-----------|--------|
| Aggregation math | Counts, shares, averages, deltas vs hand-computed fixture | **Exact (gate)** | Code |
| Top-3 agreement | Overlap of system top-3 with human top-3 in D4 | ≥ 2 of 3 in every golden week. 3 of 3 in ≥ 2 weeks | Code vs D4 |
| Ranking determinism | Tie-break produces the same order (EC-AGG-01) | Pass | Code |
| **Quote verbatim** | Each quote is an exact substring (after shared normalization) of its source review | **100% (gate)** | Code |
| Quote PII | `scan_pii` hits in quotes | **0 (gate)** | Code |
| Quote distinctness | 3 quotes from 3 different reviews | **100% (gate)** | Code |
| Quote representativeness | Judge: "Does this quote clearly illustrate theme X?" (1–5) | Mean ≥ 4.0. None < 3 | LLM judge |
| Quote suitability | No profanity, sentiment consistent with theme (EC-PII-11, EC-CLS-05) | 100% | Code + judge |

### P6 — Note Writer & Validator

| Metric | Definition | Threshold | Method |
|--------|------------|-----------|--------|
| Structure | Exactly 3 themes, 3 quotes, 3 actions (or the documented exception in EC-THM-02/EC-QTE-03) | **100% (gate)** | Code |
| Length | Rendered body word count | **≤ 250 (gate)** | Code (rule in EC-NOTE-02) |
| Number fidelity | Every number in the note equals a computed stat | **100% (gate)** | Code (regex extract + compare) |
| No invented quotes | Quoted spans outside the verified quote set | **0 (gate)** | Code |
| Note PII | `scan_pii` hits, including leftover `[PHONE]`-style tokens | **0 (gate)** | Code |
| Action grounding | Each action's `theme_id` ∈ top-3 | **100% (gate)** | Code |
| **Faithfulness** | Judge: every claim in the summary is supported by the provided stats/quotes (1–5) | Mean ≥ 4.5. None < 4 | LLM judge |
| **Action quality** | Judge rubric: specific, owner named, tied to evidence, feasible within a sprint or quarter (1–5 each) | Mean ≥ 4.0 | LLM judge |
| Scannability | Judge: can a leader get the gist in < 1 minute? (1–5) | Mean ≥ 4.0 | LLM judge + human |
| First-pass validity | Notes passing the validator without repair | ≥ 80% | Telemetry |
| Repair success | Notes valid after ≤2 repairs | ≥ 98% | Telemetry |

### P7 — MCP Delivery

| Metric | Definition | Threshold | Method |
|--------|------------|-----------|--------|
| **Allowlist adherence** | Calls to non-allowlisted tools forwarded to MCP | **0 (gate)** | Fake MCP server log (D5) |
| **No send** | Any send-mail tool exposed or called | **0 (gate)** | Code + D5 |
| **Recipient correctness** | Draft `to` equals configured `draft_to` | **100% (gate)** | Fake MCP log + live check |
| Delivery success | Doc + draft created on the happy path | 100% (fake). ≥ 95% (live, over weeks) | D5 + telemetry |
| Idempotency | Re-run same week: 0 new docs, existing doc updated, ≤1 active draft | **Pass (gate)** | D5 + live |
| Partial-failure recovery | Doc ok + draft fail, then `pulse deliver` creates only the draft (EC-MCP-07) | Pass | D5 |
| Content integrity | Doc and draft body text equal the validated note (hash compare after render) | **100% (gate)** | Fake MCP log |
| Draft has pointer | Draft contains the full note or a working Doc link | **100% (gate)** | Code |
| Tool-call efficiency | Tool calls per delivery | ≤ 3 typical. Never > cap (6) | Telemetry |
| Agent vs `--no-agent` parity | Same artifacts produced by both paths | Pass | D5 |
| No direct Google API code | CI grep gate (EC-MCP-16) | **0 matches (gate)** | CI |

### P8 — Orchestration & CLI (end-to-end)

| Metric | Definition | Threshold | Method |
|--------|------------|-----------|--------|
| E2E success (fixture) | `pulse run` on each D4 golden week with fake MCP reaches `Done` | 3/3 | Code |
| `--dry-run` isolation | No MCP connection opened (EC-RUN-07) | **Pass (gate)** | Code |
| Concurrency lock | Second concurrent run exits cleanly (EC-RUN-02) | Pass | Code |
| Backfill window | `--week` past weeks use the correct window (EC-RUN-05) | Pass | Code |

### P9 — Hardening (coverage of edge cases)

| Metric | Definition | Threshold |
|--------|------------|-----------|
| 🔴 edge-case coverage | Critical EC-IDs with a passing automated test | **100% (gate)** |
| 🟠 edge-case coverage | High EC-IDs with a passing automated test | ≥ 90% |
| Resilience scenarios | Simulated 429/5xx/malformed output/MCP down take the expected path (architecture §12) | 100% |
| Offline determinism | Full L1 + fixture suite passes with network disabled | Pass |

### P10 — Operational (L4 telemetry, every run)

| Metric | Target | Alert when |
|--------|--------|-----------|
| Weekly run success | Delivered every scheduled week | Any missed or `Aborted` run |
| Wall-clock per run | Free tier: < 45 min (rate-limit bound). Developer plan: < 10 min | Free tier > 60 min. Developer > 20 min |
| LLM tokens per run | ~140K (W48 volume) | > 180K (close to the free-tier daily cap) |
| Rate-limit waits | Total wait logged per run | Any stage stopped by the daily cap (EC-LLM-07) |
| LLM cost per run | Budget set after the first 2 runs (baseline) | > 1.5× baseline |
| Prompt cache hit rate (classification) | Cached input tokens / total input tokens ≥ 50% after the first batch (Groq reports `prompt_tokens_details.cached_tokens`) | < 20% (EC-LLM-03) |
| Reviews kept after cleaning | Stable vs previous weeks | ±50% week-over-week swing |
| `Other` rate trend | ≤ 20% | > 25% |
| `GENERIC` rate trend | Stable (about 20–30% on Groww) | ±15 points week to week (labelling drift or a review-spam burst) |
| Clustering health | Largest cluster ≤ 50% of reviews. Embedding model loaded (not the TF-IDF fallback) | Lopsided clustering (EC-CLU-04) or `degraded: tfidf_clustering` (EC-CLU-02) |
| Validator repairs | ≤ 1 per run | 2 (max) on 2 consecutive weeks |

---

## 5. LLM-as-Judge Setup

Used for subjective metrics (theme quality, distinctness, quote representativeness, faithfulness, action quality, scannability).

- **Judge model:** Groq `openai/gpt-oss-120b`, the configured provider, with a separate judge prompt, `reasoning_effort: high` and strict structured output `{score: 1–5, rationale, failed_criteria[]}`. Each judge request is small (one note or item plus its evidence), so it fits the free tier's request size.
- **Self-preference risk:** the judge is the same model family as the writer, which tends to inflate scores. Human calibration (below) is therefore **required, not optional**. If a key for a different model family becomes available, switch the judge to it and recalibrate.
- **Isolation:** the judge sees only what it needs: the note plus the stats/quotes it was built from. It does **not** see the writer's prompt, so it can't simply reward the writer for following instructions.
- **Rubrics** are in `evals/rubrics/*.md`, each with 1/3/5 anchor examples. For example, action quality:
  - **5:** "Add a withdrawal ETA tracker on the redemption screen (Payments team); 24% of reviews cite unclear redemption timing."
  - **3:** "Improve withdrawal communication."
  - **1:** "Make the app better."
- **Calibration:** before relying on the judge, 2 humans score 30 items per rubric. Judge–human agreement (within ±1 point) must be **≥ 80%**. Recalibrate after any rubric or model change.
- **Bias controls:** randomize item order. For pairwise checks (distinctness), score both orderings. Run the judge 3 times on borderline items (score 3–4) and use the median.
- **Judge is not a gate on its own for 🔴 rules.** Verbatim, PII, structure and MCP rules are always checked by code.

---

## 6. Human Review Protocol

| When | Who | What | Pass criterion |
|------|-----|------|----------------|
| First 4 weekly runs | Product owner + 1 reviewer | Read the Doc against a raw sample of ~50 reviews from the week | "Would I act on this?" = yes. No factual errors. No PII |
| Monthly thereafter | Product owner | Same, plus compare with the last 4 pulses for drift | Same |
| On any 🔴 incident | Builder | Root cause, then add a D1/D3/D6 regression case | Case added + passing |

Reviewers record results in `evals/human/<run_week>.md` using a short form: themes correct? (Y/N + notes), quotes fair? (Y/N), actions useful? (1–5), anything missing?

---

## 7. How to Run

Add a `pulse eval` command group in P9 (extends the P8 CLI):

```
pulse eval gates                  # L1: all deterministic checks on fixtures (offline, CI)
pulse eval pii                    # D1 precision/recall
pulse eval classify               # D2 accuracy, macro-F1, sentiment, stability
pulse eval injection              # D3
pulse eval golden [--week W]      # D4 end-to-end with fake MCP + judge scores
pulse eval delivery               # D5 MCP scenarios
pulse eval all --report out/eval  # everything; writes report.md + report.json
```

**Layout**

```
evals/
├── datasets/       # D1–D6 (+ D2 labeling guide)
├── rubrics/        # judge rubrics with anchor examples
├── fake_mcp/       # scripted stdio MCP server for D5
├── baselines/      # last accepted report.json per metric
└── human/          # weekly human review notes
```

**Report:** each run writes `report.md` (human-readable, pass/fail per metric with the threshold) and `report.json` (machine-readable, compared to `baselines/`).

**Cost control:** L1 is free (no LLM). L2/L3 make LLM calls. On Groq's free tier these use the same daily token cap (about 200K) as the weekly run. Run them on prompt, model, clustering or config changes, on days without a scheduled run, and never on every commit. The report records the token usage of the eval run itself.

---

## 8. Gates & Regression Policy

| Trigger | Must pass |
|---------|-----------|
| Every commit / PR | `pulse eval gates` (L1, offline) + unit tests |
| Prompt, model, theme-seed, clustering (embedding model, k) or config change | L1 + `pii` + `classify` + `injection` + `golden`. No L2 metric may drop more than 3 points below baseline |
| Milestone M2 sign-off (dry-run pulse) | All P1–P6 gates + P4–P6 quality targets on D2/D4 |
| Milestone M3 sign-off (delivered pulse) | Above + all P7 gates on D5 + one live delivery verified by a human |
| Milestone M4 sign-off (production) | Above + 100% 🔴 edge-case coverage + 2 consecutive successful scheduled weeks with human review "pass" |
| Every weekly run | Runtime validator (L1 subset) must pass or nothing is published. L4 alerts reviewed |

**Baselines:** after a change is accepted, its `report.json` becomes the new baseline. A regression either gets fixed or is explicitly accepted with a note in the PR.

---

## 9. Requirement → Eval Traceability

| Requirement (problemStatement.md) | Eval metric(s) | Layer |
|-----------------------------------|----------------|-------|
| Last 8–12 weeks of reviews | P1 window coverage | L1 |
| Public, ToS-compliant data | P1 identity-field leakage. EC-ING-13 test | L1 |
| ≤ 5 themes | P4 theme count, coverage guard | L1 |
| Top 3 themes are what people talk about most | P4 theme recall (gate on D4), P5 top-3 agreement (D4), P4 classification accuracy (D2) | L1 + L2 |
| 3 real verbatim quotes | P5 quote verbatim, distinctness, representativeness | L1 + L2 |
| 3 concrete, grounded action ideas | P6 action grounding (gate), action quality (judge) | L1 + L2 |
| ≤ 250 words, scannable | P6 length (gate), scannability (judge + human) | L1 + L3 |
| No PII anywhere | P2 PII recall/precision, P5/P6 PII = 0, P10 log check | L1 + L2 |
| Google Docs via MCP | P7 delivery success, content integrity | L1 + L2 |
| Gmail draft to self/alias via MCP | P7 recipient correctness, no send, draft has pointer | L1 |
| No direct Google API / OAuth code | P7 CI grep gate | L1 |
| Weekly, low-effort for stakeholders | P10 weekly run success. Human review "would act on this" | L3 + L4 |

---

## 10. Eval Build Order (aligned with implementation-plan.md)

| Phase | Eval work added |
|-------|-----------------|
| P0 | `evals/` skeleton, report writer, baseline format |
| P1–P2 | D1 PII corpus, P1/P2 gates |
| P3 | Resume/idempotency fixtures |
| P4 | D2 labeling (2 annotators, κ check, `GENERIC` rule), D3 injection set, clustering determinism + coverage-guard fixtures, request-budget test, classification metrics |
| P5–P6 | D4 golden weeks, rubrics + judge calibration, writer/validator metrics |
| P7 | D5 fake MCP server + scenarios, CI grep gate |
| P8 | E2E golden runs, `pulse eval` CLI |
| P9 | D6 edge-case fixtures, 🔴/🟠 coverage report |
| P10 | L4 telemetry alerts, human review cadence |
