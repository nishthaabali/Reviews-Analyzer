# Acceptance: success checklist (problemStatement.md §9)

Each item from the success checklist, with two kinds of evidence:
- **live** evidence from the real `2026-W48` run (see [demo-2026-W48.md](demo-2026-W48.md));
- the **automated** test that guards it on every change.

The tests run offline, on fixtures and fakes (`scripts\check.cmd`). The live figures were checked on 2026-12-02 against `data/pulse.db`, `out/2026-W48.md` and the master Google Doc.

| ✓ | Checklist item | Live evidence (W48) | Automated guard |
|---|----------------|---------------------|-----------------|
| ✅ | Reviews from the last 8–12 weeks, from a public, ToS-compliant source | 10-week window, 14 Sep – 22 Nov 2026. 9,283 in-window reviews from the public Play Store listing (`google-play-scraper`, no login), 51 pages with polite delays, stopped once past the window start. Coverage: complete, not partial. | `tests/test_requirements.py::test_1_…`; `test_resilience.py` (429 backoff, fallbacks) |
| ✅ | PII removed from all data and outputs | Identity fields: none in the raw cache. PII-scan hits across all 1,147 stored reviews: **0**. 7 reviews redacted, and none of them quoted. PII-scan hits in the published note: **0**. | `test_requirements.py::test_2_…` (scans `data/`, `out/`, every table, the Doc, the draft and every LLM request); `test_clean_pii.py` |
| ✅ | Reviews clustered into ≤ 5 themes | **5** themes, with all 1,147 reviews labelled (a theme, `OTHER` or `GENERIC`) | `test_requirements.py::test_3_…`; `test_analysis_themes.py` |
| ✅ | Note has the top 3 themes, 3 verbatim quotes and 3 action ideas | 3 / 3 / 3. Each quote passes the verbatim check against its source review, comes from an unredacted review, and carries its source's star rating. All 3 actions target the top-3 themes. | `test_requirements.py::test_4_…`; `test_report.py` (verbatim checker, tampered quote rejected) |
| ✅ | Note ≤ 250 words and easy to scan | **214** words; three sections of 3 short items each | `test_requirements.py::test_5_…`; golden snapshot in `test_report.py` |
| ✅ | Note published to Google Docs **through MCP** | `create_doc` once, then `append_to_doc`, both via the `gmail-docs` MCP server. The Doc was read back on 2026-12-02 and has exactly one W48 section, identical to the note. | `test_requirements.py::test_6_…`; `test_delivery.py` (create once, append target, idempotency, pending state) |
| ✅ | Gmail draft created **through MCP**, with the note or a link to it | `create_draft` returned draft `r-2931549841764654638` to the configured self address. The body is the note plus the master-Doc link. *Visual check in Gmail pending.* | `test_requirements.py::test_7_…` (one draft, to `draft_to` only, `send_email` never reaches the server) |
| ✅ | No direct Google API / OAuth / REST code as the main integration path | Google credentials exist only on the MCP server. The agent was offered only `create_doc`, `append_to_doc` and `create_draft`. | `test_requirements.py::test_8_…`: grep gate over `src/` and `scripts/`, an AST import check, and no Google client library loaded after a full run |

## Phase 10 exit criteria (Milestone M4)

| Criterion | Status |
|-----------|--------|
| A scheduled run delivers without manual steps | **Mechanism built and tested; a live scheduled delivery is still to come.** <ul><li>`pulse scheduled-run` runs or resumes a week, skips a delivered one and stops on one that needs a person (`tests/test_observability.py`).</li><li>The Task Scheduler wrapper was exercised for real on 2026-12-02: a temporary task ran `run_week.cmd` for W48 (already delivered, so a no-op), returned 0, and was removed.</li><li>**Superseded 2026-12-03 (D14):** GitHub Actions is now the only scheduler. `scheduled-run` and the Task Scheduler scripts were removed before the task was ever installed. The first unattended delivery comes on the first Monday after the hosted cutover ([deployment-plan.md](deployment-plan.md) §8).</li></ul> |
| The README lets a new person set it up from scratch | [README.md](../README.md): setup, secrets, configuration, MCP server, running, schedule, logs and cost, troubleshooting, privacy and ToS |
