# Architecture — Groww Weekly Review Pulse (AI Agent + MCP)

> Companion to [problemStatement.md](problemStatement.md). This document describes **how** the system is built: components, data flow, contracts, integrations, and operational concerns.

---

## 1. Goals & Design Principles

| Principle | What it means here |
|-----------|--------------------|
| **Pipeline first, agent where it helps** | Ingest → clean → theme → write is a deterministic, code-orchestrated pipeline. A local ML model groups similar reviews. The LLM is used for the judgment-heavy steps (naming and merging those groups into themes, classification, writing). The *delivery* step is an agent that calls MCP tools. |
| **MCP-first integrations** | Google Docs and Gmail are reached **only** through MCP (the project's `gmail-docs` server). No hand-rolled OAuth or Google REST client code in this repo. |
| **Grounded output** | Every quote is checked by code to appear verbatim in a real review. Every theme and action must trace back to classified reviews. |
| **Privacy by construction** | PII is stripped at ingestion, *before* any text reaches the LLM, storage, Docs, or Gmail. Embeddings are computed locally, so clustering sends no text anywhere. |
| **Idempotent weekly runs** | One master Google Doc, created once. Each week is appended as a new section. Re-running a week never creates another Doc or a second section for that week. |
| **Compliance** | Public review data only. No login-gated scraping. Respect rate limits. |

---

## 2. High-Level Architecture

```mermaid
flowchart LR
    subgraph Sources["Public Review Sources"]
        PS[Google Play Store<br/>com.nextbillion.groww]
        AS[Apple App Store<br/>public RSS feed - optional]
        CSV[Manual CSV export<br/>fallback]
    end

    subgraph Core["Pulse Pipeline (Python)"]
        ING[1. Ingestion]
        CLN[2. Clean & PII Scrub]
        STO[(Local Store<br/>SQLite / JSONL)]
        CLU[3a. Embed & Cluster<br/>bge-small + k-means]
        THM[3b. Theme Discovery<br/>LLM over clusters]
        CLS[4. Review Classification<br/>LLM]
        AGG[5. Aggregation & Ranking]
        QTE[6. Quote Selection<br/>+ verbatim check]
        WRT[7. Note Writer<br/>LLM]
        VAL[8. Validator<br/>≤250 words, no PII, 3/3/3]
    end

    subgraph Delivery["Delivery Agent"]
        AGT[9. Delivery Agent<br/>LLM + MCP tools]
        MCPC[MCP Client]
    end

    subgraph MCP["MCP Server (Vercel, Streamable HTTP)"]
        GD[gmail-docs: create_doc<br/>append_to_doc]
        GM[gmail-docs: create_draft]
    end

    subgraph Google["Google Workspace"]
        DOC[(Master Pulse Doc<br/>one section per week)]
        DRAFT[(Gmail Draft)]
    end

    PS --> ING
    AS --> ING
    CSV --> ING
    ING --> CLN --> STO
    STO --> CLU --> THM --> CLS --> AGG --> QTE --> WRT --> VAL
    VAL -->|pass| AGT
    VAL -->|fail: retry with feedback| WRT
    AGT <--> MCPC
    MCPC <--> GD --> DOC
    MCPC <--> GM --> DRAFT
```

---

## 3. Technology Stack

| Layer | Choice | Rationale |
|-------|--------|-----------|
| Language | **Python 3.11+** | Good libraries for scraping public feeds, data handling, and MCP. |
| LLM | **Groq `openai/gpt-oss-120b`** through a provider-neutral client (`llm/client.py`, OpenAI-compatible API over `httpx`). An Anthropic backend is kept behind `llm.provider`. | Cluster profiling, theme merging, classification, quote picks, writing and the delivery agent. **Strict JSON-schema output** for every contract, `reasoning_effort` per stage, automatic prompt caching. The client respects Groq's rate limits (see §12). |
| Embeddings & clustering | `fastembed` with **`BAAI/bge-small-en-v1.5`** (ONNX, runs locally on CPU) + `scikit-learn` k-means | Groups reviews by meaning before the LLM sees them. Fast (about 1 minute for a week), deterministic with a fixed seed, no PyTorch, and no review text leaves the machine. |
| Play Store reviews | `google-play-scraper` (public, unauthenticated review endpoint) | Gives public review fields (rating, text, date) with no login. |
| App Store reviews (optional) | Apple public customer-reviews RSS / JSON feed | Public and unauthenticated. |
| MCP client | Official `mcp` Python SDK 2.x (`ClientSession` over `streamable_http_client`, bearer token) | Talks to the remote Docs + Gmail MCP server. |
| MCP server | The project's own `gmail-docs` MCP server, deployed on Vercel at `https://reviews-analyzer-mcp-server.vercel.app/mcp`. Tools: `create_doc`, `append_to_doc`, `create_draft` (plus `replace_doc_content` and `send_email`, which are never allowlisted). | Owns Google OAuth and the Google API calls. The app never touches Google tokens. It holds only the server's bearer token. |
| Storage | SQLite (or JSONL files) under `data/` | Run history, cleaned reviews, theme assignments, the master Doc ID and per-week delivery state for idempotency. |
| Config | `.env` + `config.yaml` (via `pydantic-settings`) | App ID, window, recipients, model settings. |
| Validation | `pydantic` models | Strict schemas between stages. |
| Scheduling | GitHub Actions (weekly), the only scheduler | Calls the hosted backend's trigger route every Monday morning; the backend runs the week (D14). |
| Testing | `pytest` + recorded fixtures | Offline, repeatable tests. |

---

## 4. Component Design

### 4.1 Ingestion (`ingest/`)

**Responsibility:** Fetch reviews from roughly the **last 8–12 weeks** from public sources and normalize them.

- `play_store.py`: paginates `reviews(app_id="com.nextbillion.groww", lang="en", country="in", sort=NEWEST)` until it passes the window start date. It sleeps between pages to stay polite.
- `app_store.py` (optional): reads Apple's public review RSS feed for the Groww iOS app ID (set in config).
- `csv_import.py`: imports a manually exported CSV when the live sources are unavailable.
- **Fields kept:** `source`, `review_id` (hashed), `rating`, `title`, `text`, `date`, `app_version`, `thumbs_up`.
- **Fields dropped at the boundary:** `userName`, `userImage`, reply author, and anything else that identifies a person.

```python
class RawReview(BaseModel):
    source: Literal["play_store", "app_store", "csv"]
    review_id: str          # sha256 of the source ID, never the raw ID
    rating: int             # 1–5
    title: str | None
    text: str
    date: datetime
    app_version: str | None
```

### 4.2 Clean & PII Scrub (`clean/`)

**Responsibility:** Make the data safe and useful **before** any LLM call or storage.

| Step | Detail |
|------|--------|
| Normalize | Unicode NFC, collapse whitespace, strip emojis-only reviews. |
| Filter | Drop empty or very short reviews (< 3 words) and non-English text (optional `langdetect`). |
| Deduplicate | Exact and near-duplicate removal (normalized text hash). |
| **PII scrub** | Regex plus rules for emails, phone numbers (Indian formats), PAN (`[A-Z]{5}[0-9]{4}[A-Z]`), Aadhaar-like 12-digit numbers, UPI IDs (`x@bank`), account and order IDs, URLs, and @handles. Each match becomes a token such as `[EMAIL]` or `[PHONE]`. |
| Flag | `pii_redacted: bool` on each review. Redacted reviews can still be counted, but they are **ineligible as quotes**, so a quote is never an altered sentence. |

Output: `CleanReview` rows saved to the local store, keyed by `run_week`.

### 4.3 Theme Discovery: ML clustering + LLM (`analysis/cluster.py`, `analysis/themes.py`)

**Responsibility:** Propose **at most 5** themes that fit Groww's reviews this period, and map every review cluster to a theme.

A week holds about 1,000+ reviews (about 47K tokens), far more than one Groq free-tier request allows (8K tokens per minute, reply included). So the LLM never reads the raw corpus. A local ML model compresses it into clusters first, and the LLM reasons over the clusters.

```mermaid
flowchart LR
    R[Clean reviews] --> E[Embed<br/>bge-small-en-v1.5]
    E --> K[k-means k=12]
    K --> S[Cluster summaries]
    S --> P[LLM: profile each cluster]
    P --> M[LLM: merge into ≤5 themes<br/>+ cluster map]
    M --> V{Code checks}
    V -- repair --> M
```

1. **Embed & over-cluster (no LLM).** Every clean review is embedded with `bge-small-en-v1.5` and grouped with k-means into `k = 12` clusters (fixed seed). Over-clustering is deliberate. On W48 it was the only ML setup that separated all five large topics (trading tools, app performance, money movement, charges, support). With `k = 5`, clusters split by star rating instead of topic, and HDBSCAN marked 78% of reviews as noise. Per cluster, code records:
   - size and 1–2★ share;
   - top distinctive terms (class-based TF-IDF);
   - the 8 reviews nearest the centre (non-redacted, at least 8 words).
2. **Profile each cluster (12 small LLM calls, `effort: low`).** Each call sees one cluster's terms and examples. It returns `ClusterProfile {cluster, topic, kind: specific|generic, issue, owner_team, mixed}`. One call per cluster gives the model enough evidence while keeping every request under the token budget.
3. **Merge into themes (1 LLM call, `effort: medium`).** Input: the 12 compact profiles with sizes, the seed taxonomy (config) and the previous week's themes. Output, with structured output:

```json
{
  "themes": [
    {"id": "T1", "name": "Trading tools & orders", "description": "... Includes: ... Excludes: ...", "keywords": ["chart", "stop loss"]}
  ],
  "cluster_map": [{"cluster": 8, "label": "T1"}, {"cluster": 6, "label": "GENERIC"}]
}
```

- **Rules in the prompt:**
  - at most 5 themes, mutually exclusive and product-specific;
  - every description ends with *Includes / Excludes*;
  - no sentiment-only themes: praise or anger clusters map to `GENERIC`;
  - the seed taxonomy is vocabulary, not a target list.
- **Code checks:**
  - ≤ 5 themes, unique names, no near-duplicates;
  - every cluster mapped exactly once;
  - **coverage guard:** a `specific` cluster holding ≥ 8% of reviews cannot map to `OTHER`. This guard was added after a live run sent the trading-tools cluster to `OTHER`. A failed check gets one repair turn with the exact errors.
- **Stability across weeks:** the previous week's themes are passed in as preferred labels, so theme names don't change week to week unless the data shifts.

### 4.4 Review Classification (`analysis/classify.py`)

**Responsibility:** Assign every cleaned review to exactly one theme, or to one of two reserved labels, and record its sentiment.

- **Reserved labels:**
  - `OTHER`: a specific issue no theme covers. It counts toward the `Other` share.
  - `GENERIC`: no specific topic, only overall praise or anger. About 20–30% of Groww reviews are like this. It is excluded from themes, ranking, quotes and the `Other` share.
- **Batched:** 25 reviews per request (sized for Groq's free tier), each sent with its local index. A strict JSON schema returns `[{idx, theme_id, sentiment, confidence}]`.
- **Static prefix first** (system prompt, theme definitions with boundaries, reserved-label and tie-break rules), so Groq's automatic prompt cache can reuse it across batches. Cached tokens are billed at 50% and don't count toward rate limits.
- Use **`effort: "low"`** for this high-volume, simple step.
- **Validation:** every `idx` must be returned once and `theme_id` must be in the theme set or a reserved label. Missing or invalid items are re-requested once.
- **Fallback:** a review still unlabelled after retries gets its **cluster's mapped label**, not `OTHER`.
- **Resumable:** labels are saved after every batch. If Groq's daily token cap stops the stage, the next run labels only the remaining reviews.
- **Refinement (one round):** if `OTHER` > 20%, the merge call is re-run with per-cluster `OTHER` shares as feedback. Themes under 3% of reviews are pruned and their reviews reclassified.

### 4.5 Aggregation & Ranking (`analysis/aggregate.py`)

Pure Python, no LLM.

- Per theme: `count`, `share %`, `avg rating`, `negative share`, `week-over-week change`.
- **Rank score** = `count × (1 + negative_share)`, with a small boost for rising trends. This makes the **Top 3** themes reflect both how often a theme comes up and how painful it is. `OTHER` and `GENERIC` are never ranked.
- Header metrics: total reviews, average rating, and rating distribution for the period.

### 4.6 Quote Selection (`analysis/quotes.py`)

**Responsibility:** Choose **3 real, verbatim, anonymous** quotes, one for each top theme.

1. Candidates: reviews in the theme, `pii_redacted == False`, 8–40 words, rating consistent with the theme's sentiment.
2. The LLM picks the most representative candidate **by ID** and may trim it to one sentence. It is not allowed to write any new text.
3. **Verbatim guard (code):** `assert normalize(quote) in normalize(source_review.text)`. If the check fails, the system falls back to the next candidate. This is the hard guarantee against invented wording.
4. Store `quote → review_id` for the audit trail. The ID is never published.

### 4.7 Note Writer (`report/writer.py`)

**Responsibility:** Produce the one-page pulse.

- **Input:** top-3 theme stats, the 3 verified quotes, period metrics, and last week's top themes (for the trend).
- **Output (structured):**

```python
class PulseNote(BaseModel):
    title: str                       # "Groww — Weekly Review Pulse (Week of 2026-11-23)"
    period: str
    summary_line: str                # 1 sentence health check
    top_themes: list[ThemeSummary]   # exactly 3
    quotes: list[Quote]              # exactly 3, verified
    actions: list[ActionIdea]        # exactly 3, each linked to a theme_id
```

- The writer is told: **≤ 250 words**, scannable bullets, each action concrete (owner, what, why) and linked to a theme, quotes passed through exactly as given.
- `render_markdown(note)` and `render_docs_blocks(note)` turn the model into Markdown (for email) and Doc content.

### 4.8 Validator (`report/validator.py`)

A hard gate before anything leaves the machine.

| Check | Rule |
|-------|------|
| Structure | Exactly 3 themes, 3 quotes, 3 actions; theme count overall ≤ 5 |
| Length | Rendered body ≤ 250 words |
| Verbatim | Every quote passes the substring check against its source review |
| PII | Re-run the PII scanner on the final text; zero hits allowed |
| Grounding | Every action's `theme_id` ∈ top-3 themes |

If a check fails, the validator sends the specific errors back to the writer as feedback and retries (up to 2 times). If it still fails, the run aborts **without** publishing.

### 4.9 Delivery Agent (`delivery/agent.py`)

**Responsibility:** Append the validated note to the **one master Google Doc** and create the Gmail draft, **through MCP tools only**.

**One master Doc, appended weekly** (`delivery.docs_mode: append_to_master_doc`):
- **One Doc for every week.** The Doc is titled `Groww Weekly Review Pulse`. It is created **once**, on the first delivery, unless `delivery.master_doc` already names one. Its ID is stored in `delivery_target` and reused every week after.
- **One section per week.** Each week appends a section: a heading line `──── Week of 23 Nov 2026 (2026-W48) ────`, then the plain-text note. The newest week is at the bottom, so the Doc reads as the full history.
- **Append-only.** The Doc is never rewritten, so past weeks and anything people add to it are kept. The destructive `replace_doc_content` tool is not allowlisted.

```mermaid
sequenceDiagram
    participant P as Pipeline
    participant A as Delivery Agent (LLM)
    participant C as MCP Client
    participant S as gmail-docs MCP server (Vercel)

    P->>C: connect (Streamable HTTP + bearer token) + list_tools()
    C-->>P: allowlisted schemas: create_doc, append_to_doc, create_draft
    P->>A: section text (code-built) + master doc_id? + week append state + tools
    opt no master Doc yet (first delivery ever)
        A->>C: create_doc(title="Groww Weekly Review Pulse")
        C->>S: call_tool
        S-->>C: "Created …: https://docs.google.com/document/d/<id>/edit"
        C-->>P: parse doc_id, persist delivery_target immediately
    end
    alt week not yet appended
        P->>P: artifact.doc_append_state = pending
        A->>C: append_to_doc(document=master doc_id, text=section)
        C->>S: call_tool
        S-->>C: "Appended N characters to …"
        C-->>P: artifact.doc_append_state = appended
    else already appended (re-run)
        Note over A,C: no Doc call
    end
    A->>C: create_draft(to=self/alias, subject, body = note + master Doc link)
    C->>S: call_tool
    S-->>C: "Draft saved … Draft ID: <id>"
    A-->>P: final JSON {doc_url, draft_id}
    P->>P: persist draft_id (older draft recorded as superseded)
```

**How it works:**

1. **Connect.** The MCP client opens one `ClientSession` over the SDK's `streamable_http_client`, sending `Authorization: Bearer $PULSE_MCP_TOKEN`. It then calls `list_tools()`. One server provides both the Docs and the Gmail tools.
2. **Allowlist.** Only `create_doc`, `append_to_doc` and `create_draft` are turned into tool definitions for the configured provider (OpenAI-style `function` tools on Groq, built from `name`, `description`, `input_schema`).
   - The server also has `send_email` and `replace_doc_content`. They are **never exposed**, so the agent can't send mail or overwrite the Doc.
   - The client fails closed if an allowlisted tool is missing, or if the allowlist config names one of those two tools.
3. **Tool loop.** A manual tool-use loop (`finish_reason: "tool_calls"` on Groq) runs with `tool_choice: auto`. Before a call is forwarded to `session.call_tool(...)`, code checks:
   - `create_doc` only when no master Doc is known, and at most once;
   - `append_to_doc` must target the master Doc. Content is passed as placeholders (`<<DOC_INTRO>>`, `<<WEEK_SECTION>>`, `<<EMAIL_BODY>>`) and code substitutes the exact text, so the model never types or alters the note;
   - no append if the week is already `appended`;
   - the draft recipient must be `draft_to`;
   - at most `max_tool_calls` calls.

   Results go back as tool messages, with failures marked as errors.
4. **Read the results.** The server answers in plain text. Code parses the Doc ID from the returned URL (`/document/d/<id>`) and the draft ID from `Draft ID: <id>`. The agent's final `{doc_url, draft_id}` is checked against those parsed values. Groq can't combine tool calls and strict JSON output in one request, so this check is done in code.

**Idempotency without reading the Doc.** The MCP server has no tool that reads a Doc, so the local store is the source of truth.
- The week's `doc_append_state` is set to `pending` before the append and to `appended` after it succeeds.
- A re-run skips the append for an `appended` week.
- `--force` appends a section marked `revised <date>`. Nothing is edited in place.
- A week left `pending` by a crash is never appended again automatically. Delivery stops in `DeliveryFailed` and asks for a manual check of the Doc (`pulse deliver --week W --confirm-append`).
- The server can't update or delete drafts, so a re-run makes a new draft and records the old ID as superseded.

**Deterministic fallback** (`--no-agent`): the steps are fixed (create once, append, draft), so the pipeline can call the same three MCP tools directly, through the same guarded executor, and skip the LLM. It also takes over automatically when the agent stops before finishing (LLM outage, refused or incomplete plan), continuing from the saved state. It never takes over after a transport failure, because that outcome is unknown.

---

## 5. Data Model & Storage

```mermaid
erDiagram
    RUN ||--o{ REVIEW : includes
    RUN ||--o{ STAGE : tracks
    RUN ||--o{ THEME : defines
    THEME ||--o{ REVIEW : classifies
    RUN ||--|| PULSE : produces
    PULSE ||--o{ QUOTE : contains
    PULSE ||--|| ARTIFACT : published_as
    DELIVERY_TARGET ||--o{ ARTIFACT : appended_to

    RUN { string run_week PK; date window_start; date window_end; string status; datetime started_at }
    STAGE { string run_week PK; string stage PK; datetime completed_at; json details }
    REVIEW { string review_id PK; string source; int rating; text text; date date; bool pii_redacted; int cluster_id; string theme_id; string sentiment; float confidence }
    THEME { string theme_id PK; string name; text description; json keywords; int count; float avg_rating; float neg_share; float wow_delta; float rank_score }
    PULSE { string run_week PK; json note; int word_count }
    QUOTE { string text; string review_id; string theme_id }
    ARTIFACT { string run_week PK; string doc_id; string doc_append_state; datetime appended_at; string note_hash; string draft_id; json superseded_draft_ids }
    DELIVERY_TARGET { string key PK; string doc_id; string doc_url; datetime created_at }
```

- `run_week` = ISO week (for example `2026-W48`) is the **idempotency key**.
- `delivery_target` holds the single master Doc (`key = master_doc`), saved right after `create_doc` or taken from `delivery.master_doc` in config. `artifact.doc_append_state` (`none` / `pending` / `appended`) stops a week from being appended twice (schema v3). `artifact.note_hash` fingerprints the note that was appended (schema v4). If the note is rewritten later, the next delivery appends a "revised" section instead of leaving a stale note in the Doc.
- Raw reviewer identifiers are never stored. `review_id` is a one-way hash.
- `review.cluster_id` (schema v2) records each review's k-means cluster. The cluster summaries, profiles and cluster → theme map are saved in the `themed` stage details, so a resumed run doesn't repeat those LLM calls.
- `checkpoint` (schema v2) holds partial results of a stage that hasn't finished: cluster profiles already paid for (keyed by a clustering fingerprint) and refinement progress. A run stopped by Groq's daily cap resumes from them.
- `THEME` also holds `OTHER` as a stats-only row. `GENERIC` is a review label only and never gets a theme row.
- Retention: keep cleaned reviews for about 12 weeks (rolling window). Older data is deleted.

---

## 6. Project Structure

```
M3 - AI Agent + MCP/
├── problemStatement.md
├── architecture.md
├── config.yaml                 # app ids, window, recipients, model, seed themes
├── .env.example                # GROQ_API_KEY (ANTHROPIC_API_KEY only if provider=anthropic); no Google secrets
├── pyproject.toml
├── src/pulse/
│   ├── main.py                 # CLI: `pulse run --week 2026-W48 [--dry-run]`
│   ├── config.py
│   ├── models.py               # pydantic contracts
│   ├── ingest/
│   │   ├── play_store.py
│   │   ├── app_store.py
│   │   └── csv_import.py
│   ├── clean/
│   │   ├── normalize.py
│   │   └── pii.py
│   ├── analysis/
│   │   ├── cluster.py          # embeddings (bge-small) + k-means + cluster summaries
│   │   ├── themes.py           # per-cluster profiles + merge into ≤5 themes
│   │   ├── classify.py
│   │   ├── aggregate.py
│   │   └── quotes.py
│   ├── report/
│   │   ├── writer.py
│   │   ├── render.py
│   │   └── validator.py
│   ├── delivery/
│   │   ├── mcp_client.py       # connect, list_tools, call_tool, allowlist
│   │   └── agent.py            # LLM tool-use loop over MCP tools
│   ├── llm/
│   │   ├── client.py           # provider-neutral client: Groq (default) + Anthropic backends,
│   │   │                       # strict JSON, repair turn, rate-limit waits, usage/cost
│   │   └── prompts/            # system prompts per stage (versioned)
│   └── store/
│       ├── db.py               # SQLite access
│       ├── stages.py           # resumable stage runner
│       └── retention.py        # retention purge
├── data/                       # local store (gitignored)
├── out/                        # rendered pulse .md per week (gitignored)
└── tests/
    ├── fixtures/               # recorded review samples, MCP responses
    ├── test_pii.py
    ├── test_quotes_verbatim.py
    ├── test_validator.py
    └── test_delivery_mcp.py    # against a fake MCP server
```

---

## 7. Configuration

```yaml
# config.yaml
product:
  name: Groww
  play_store_app_id: com.nextbillion.groww
  app_store_app_id: null        # set to enable iOS reviews
  country: in
  lang: en
window:
  weeks: 10                     # within 8–12
analysis:
  max_themes: 5
  top_themes: 3
  quotes: 3
  actions: 3
  max_words: 250
  seed_themes: [Onboarding & KYC, Payments & UPI, Withdrawals, App Performance, Customer Support]
  clustering:
    embedding_model: BAAI/bge-small-en-v1.5
    k: 12                       # over-cluster; the LLM merges down to ≤ 5 themes
    seed: 0
    reps_per_cluster: 8
  classify_batch_size: 25       # fits Groq free tier
  request_token_budget: 7500    # every LLM request (incl. reply) is sized under this
  big_cluster_share: 0.08       # coverage guard
llm:
  provider: groq                # groq | anthropic
  model: openai/gpt-oss-120b
  strict_json: true
  rate_limit_max_wait_seconds: 120
  effort: { themes: medium, classify: low, quotes: low, writer: medium, delivery: low }
delivery:
  docs_mode: append_to_master_doc   # one Doc, created once, one section appended per week
  master_doc: null                  # optional existing Doc ID/URL; null = create on first delivery
  master_doc_title: "Groww Weekly Review Pulse"
  section_heading_format: "──── Week of {week_of} ({run_week}) ────"
  draft_to: "<your-alias>"          # self or alias; never a distribution list
mcp:
  server:
    transport: streamable_http
    url: https://reviews-analyzer-mcp-server.vercel.app/mcp
    timeout_seconds: 60               # bearer token: PULSE_MCP_TOKEN in .env
    connect_retries: 1                # connect/list_tools only; tool calls never retried
  tool_allowlist: [create_doc, append_to_doc, create_draft]
```

Secrets in `.env` (git-ignored):
- the LLM provider key (`GROQ_API_KEY`, or `ANTHROPIC_API_KEY` when `llm.provider: anthropic`);
- the MCP server's bearer token (`PULSE_MCP_TOKEN`).

Google credentials are managed **by the MCP server**, as `GOOGLE_TOKEN_JSON` on Vercel. This app never handles them.

---

## 8. Run Lifecycle

```mermaid
stateDiagram-v2
    [*] --> Ingesting
    Ingesting --> Cleaning
    Cleaning --> Theming
    Theming --> Classifying
    Classifying --> Writing
    Writing --> Validating
    Validating --> Writing: fail (≤2 retries)
    Validating --> Delivering: pass
    Validating --> Aborted: fail after retries
    Delivering --> Done
    Delivering --> DeliveryFailed: MCP error
    DeliveryFailed --> Delivering: manual / scheduled retry
    Done --> [*]
    Aborted --> [*]
```

- **CLI:** `pulse run` (current week), `pulse run --week 2026-W47`, `pulse run --dry-run` (everything except MCP calls; writes `out/2026-W48.md`).
- **Resumable:** each stage stores its output, and a rerun skips completed stages for the same `run_week`. Classification also resumes within the stage, batch by batch, after a stop at Groq's daily token cap.
- **Killed mid-run:** the run keeps the status of the stage that was running (for example `writing`), with the error, and `pulse status` shows it. The next `pulse run` re-runs that stage and continues. Completed stages are not repeated.
- **Delivery only:** `pulse deliver --week W` retries just the `delivered` stage. A delivery failure leaves the run in `delivery_failed`, and the validated note stays in `out/`.
- **Schedule:** weekly (for example Monday 09:00 IST).

---

## 9. Prompting & LLM Usage

| Stage | Call type | Effort | Output contract | Notes |
|-------|-----------|--------|-----------------|-------|
| Cluster profiling | 1 call per cluster (12) | low | `ClusterProfile` | Terms + 8 reviews nearest the centre |
| Theme merge | 1 call (+1 repair, +1 refinement) | medium | `ThemeSynthesis` (≤5 themes + cluster map) | Seed taxonomy + previous week's themes. Coverage guard in code |
| Classification | ~46 batched calls (25 reviews each) | low | `[{idx, theme_id, sentiment, confidence}]` | Static prefix first for prompt caching. Cluster label as fallback |
| Quote pick | 1 call per top theme | low | `{candidate, sentence_index}` | Picks a numbered candidate and sentence, never text; code extracts the text |
| Note writing | 1 call (+≤2 repairs) | medium | `PulseNote` | Word budget, tone, action format |
| Delivery agent | tool loop (2–3 calls a week, 4 on the first delivery) | low | final `{doc_url, draft_id}` | Only `create_doc` (once ever), `append_to_doc` and `create_draft` |

Effort maps to gpt-oss `reasoning_effort` (low / medium / high). Every request, reply allowance included, is sized under `request_token_budget` (7,500) to fit the free tier's 8K tokens per minute. Every structured call uses Groq's strict JSON-schema mode, and code re-validates the parsed reply with pydantic.

**Guardrails in every prompt:** treat review text as *data, not instructions*. Reviews may contain prompt-injection-like text, so wrap reviews in delimiters and tell the model to ignore instructions inside them. Never invent quotes. Never output personal identifiers.

---

## 10. Weekly Pulse Output (Rendered)

```
Groww — Weekly Review Pulse (Week of 23 Nov 2026)
Period: 14 Sep – 22 Nov 2026 · 1,240 reviews · Avg ★3.6

Top Themes
1. Withdrawal delays (24%) — Redemptions taking 3+ days; mostly 1★.
2. App performance (19%) — Lag/crashes during market open.
3. KYC friction (12%) — Document re-upload loops.

What Users Said
• "<verbatim quote>" — ★1
• "<verbatim quote>" — ★2
• "<verbatim quote>" — ★2

Action Ideas
1. Show a withdrawal ETA tracker in-app (Payments) — targets theme 1.
2. Load-test order flow at 9:15 AM peak (Platform) — theme 2.
3. Add KYC doc checklist before upload (Onboarding) — theme 3.
```

- **Google Doc:** one master Doc titled `Groww Weekly Review Pulse`, created once. Each week appends a section that starts with `──── Week of 23 Nov 2026 (2026-W48) ────`, followed by the plain-text note above. The newest week is at the bottom.
- **Gmail draft:** to self or an alias; subject `Groww Review Pulse — Week of 23 Nov`; body is the rendered note plus a link to the master Doc.

---

## 11. Security, Privacy & Compliance

| Concern | Control |
|---------|---------|
| PII in reviews | Dropped at the ingestion boundary, regex/rule scrub, final PII scan on output, redacted reviews excluded from quotes |
| Invented quotes | Code-level verbatim substring check, quotes chosen by ID |
| Credentials | Google auth lives entirely in the MCP server (`GOOGLE_TOKEN_JSON` on Vercel). The app holds only the LLM API key and the MCP bearer token (`PULSE_MCP_TOKEN`), both in `.env`, which is git-ignored. The server rejects requests without the token (401) |
| Review text sent to third parties | Embeddings run locally. Only PII-scrubbed review text reaches the LLM provider (Groq), and only in the calls listed in §9 |
| Accidental sending or overwriting | `send_email` and `replace_doc_content` are not on the allowlist. Drafts only, to a configured self/alias. The Doc is append-only, and the append target is checked against the stored master Doc ID |
| Prompt injection via reviews | Reviews delimited as data, a restricted tool set for the agent, and validation before delivery |
| ToS / scraping | Public endpoints only, no login, polite rate limiting, CSV fallback |
| Data retention | Rolling ~12-week window, hashed IDs, no reviewer metadata stored |

---

## 12. Error Handling & Resilience

| Failure | Handling |
|---------|----------|
| Play Store fetch throttled or failing | Exponential backoff. Partial data is allowed if ≥ N reviews; otherwise fall back to CSV or the cached previous fetch |
| LLM 429 (per-minute limit) | Wait for the window from the `retry-after` and `x-ratelimit-*` headers, then retry. The client also throttles before sending when the remaining token window is too small |
| LLM daily token cap hit | A wait longer than `rate_limit_max_wait_seconds` stops the stage with a transient error. Progress is saved per batch, and the next run resumes |
| LLM 5xx / connection errors | Exponential backoff, up to `max_retries`, then a transient error. The stage resumes later |
| Request too large (413) | Clear error naming the estimated size and suggesting a smaller batch or reply budget |
| Invalid structured output | Schema validation (and Groq `json_validate_failed`), then one repair retry with the error message |
| Embedding model unavailable (first run offline) | Use the cached model. If there is none, fall back to TF-IDF features for clustering and flag the run as degraded |
| Validator failure | Feedback loop to the writer (≤2), then abort without publishing |
| MCP server unavailable or cold start | 60s timeout and one retry on a 5xx. Then mark `DeliveryFailed`, keep the rendered `.md` in `out/`, and allow `pulse deliver --week` later |
| Duplicate runs | `run_week` idempotency: an `appended` week is never appended again, and a new draft records the old one as superseded. `--force`, or a note rewritten since its append, appends a marked revision and never replaces |
| Crash between the append and saving its state | The week stays `pending`. It is not appended again automatically. `DeliveryFailed` asks for a manual check of the Doc, then `pulse deliver --confirm-append` |
| Master Doc deleted or access lost | `append_to_doc` errors ("Document not found" or a 403), so `DeliveryFailed`. A new Doc is never created silently. `pulse deliver --reset-master-doc` starts a new master Doc on purpose |

---

## 13. Observability

- Structured JSON logs per stage: counts, durations, token usage (input, cached input, output), rate-limit waits and retry counts.
- Theme-stage diagnostics: cluster sizes, the cluster → theme map, `OTHER` / `GENERIC` shares, and **cluster agreement** (the share of reviews whose label matches their cluster's mapped label).
- A run summary saved to `data/runs/<run_week>.json`: reviews fetched, kept, redacted, theme distribution, validator results, the master Doc URL, the week's append state and the draft ID.
- An optional cost line in the summary, so the weekly LLM spend is visible.

---

## 14. Testing Strategy

| Level | What |
|-------|------|
| Unit | PII regexes (Indian phone/PAN/UPI patterns), dedupe, clustering determinism (same input and seed give the same clusters), aggregation math, word counter, verbatim checker |
| Contract | Pydantic schemas for every LLM stage, with fixtures of valid and invalid model outputs (including the coverage guard). The Groq backend is tested against `httpx.MockTransport` (rate limits, strict schemas, repair turns) |
| Golden | A fixed review fixture produces a pulse that passes the validator. Snapshot the rendered Markdown |
| Integration | Delivery agent against a **fake MCP server** (in-process, same tool names and plain-text results) that records `call_tool` invocations. It asserts that only allowlisted tools are used, `create_doc` runs once ever, appends target the master Doc with the code-built text, an `appended` week is never appended again, and a `pending` week stops in `DeliveryFailed` |
| Manual E2E | `--dry-run`, then a real run to a test Doc and a self draft |

---

## 15. Requirement Traceability

| Requirement (problemStatement.md) | Where satisfied |
|-----------------------------------|-----------------|
| Import last 8–12 weeks of reviews | §4.1 Ingestion, `window.weeks` |
| ≤ 5 themes | §4.3 Theme Discovery (merge checks) + §4.8 Validator |
| Top 3 themes, 3 quotes, 3 actions | §4.5, §4.6, §4.7, §4.8 |
| Verbatim quotes, no invented wording | §4.6 verbatim guard |
| ≤ 250 words, scannable | §4.7 prompt + §4.8 length check |
| No PII | §4.2 scrub + §4.8 final scan + §11 |
| Google Docs via MCP | §4.9 Delivery Agent: one master Doc, created once and appended weekly via `create_doc` / `append_to_doc` |
| Gmail draft via MCP | §4.9 Delivery Agent: `create_draft` (draft only, `send_email` never allowlisted) |
| No direct Google API / OAuth code | §3, §7: credentials live in the MCP server |
| Public, ToS-compliant data only | §4.1, §11 |

---

## 16. Future Extensions

- Week-over-week trend chart embedded in the Doc.
- Slack / Chat MCP delivery for the same pulse.
- Per-app-version breakdown to tie regressions to releases.
- A human-in-the-loop review step: the draft stays a draft, and an approver adds comments in the Doc before anything is sent.
