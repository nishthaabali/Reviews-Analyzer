# Problem Statement — Groww Weekly Review Pulse (AI Agent + MCP)

## 1. Overview

Build an AI agent for the **Groww** platform (*Groww Stocks, Mutual Fund, IPO* on Google Play) that takes raw app-store reviews and produces a **weekly pulse** the team can read in a few minutes. The pulse answers three things:

- **What users care about** (themes)
- **What they actually said** (verbatim quotes)
- **What to do next** (action ideas)

The reviews are already public. The agent's job is to **aggregate, theme, summarize and deliver** that insight in tools the team already uses:

- **Google Docs**: the written one-page pulse
- **Gmail**: a draft email to yourself (or an alias) that contains the pulse or links to it

Both integrations go through **MCP (Model Context Protocol) servers**. There is no hand-written OAuth or REST code.

**Product source:** https://play.google.com/store/apps/details?id=com.nextbillion.groww&hl=en_IN

---

## 2. End-to-End Flow (Definition of Done)

1. **Ingest:** Pull recent Play Store (and App Store, if available) reviews for Groww, within the constraints in section 6.
2. **Cluster:** Group the reviews into a small set of themes (at most 5).
3. **Summarize:** Write a one-page weekly note from those themes.
4. **Publish:** Create or update the note in **Google Docs** through MCP.
5. **Deliver:** Create a **Gmail draft** to yourself or an alias through MCP. The draft contains the note or a clear link to it.

```
Public reviews ──► Ingest & clean (strip PII) ──► Theme clustering (≤5)
      ──► Weekly note (top 3 themes, 3 quotes, 3 actions, ≤250 words)
      ──► Google Docs (MCP) ──► Gmail draft (MCP)
```

---

## 3. What Must Be Built

| # | Component | Requirement |
|---|-----------|-------------|
| 1 | **Review import** | Reviews from roughly the **last 8–12 weeks**. Fields: rating, title, text, date (whatever the export provides). |
| 2 | **Theme clustering** | Group reviews into **at most 5 themes**. Examples: onboarding, KYC, payments, statements, withdrawals. Pick what fits Groww. |
| 3 | **Weekly note generation** | One-page note with the **top 3 themes**, **3 user quotes** and **3 action ideas**. |
| 4 | **Google Docs publishing** | Create or update the pulse document through the Google Docs MCP server. |
| 5 | **Gmail draft** | Draft an email containing the note, or a link to it, to yourself or an alias, through the Gmail MCP server. |

---

## 4. Deliverables

The **weekly one-page pulse** must include:

- **Top themes:** what people talk about most
- **Real user quotes:** verbatim snippets from reviews, with **no invented wording**
- **Three action ideas:** concrete next steps grounded in the themes

**Final step:** a **draft email to yourself** that contains the weekly note or a clear pointer to the Google Doc.

---

## 5. Who This Helps

| Audience | Why |
|----------|-----|
| **Product / Growth** | Prioritize fixes and improvements from real user signals |
| **Support** | Align messaging with what users are actually saying |
| **Leadership** | A one-page health check without reading raw reviews |

---

## 6. Key Constraints

| Area | Constraint |
|------|------------|
| **Reviews** | Use **public review exports only**. No scraping behind store logins and no automation that violates the store's Terms of Service. |
| **Themes** | At most **5 themes** for clustering. The written pulse highlights the **top 3**. |
| **Length** | Keep the note scannable and **≤ 250 words** where applicable. |
| **Privacy** | **No PII** in any artifact: no usernames, emails, device IDs or other data that identifies a reviewer. Quotes must be anonymous, with identifying details stripped as needed. |
| **Quotes** | Must be **verbatim** from real reviews. Never paraphrase or fabricate. |

---

## 7. Integrations: Google Docs & Gmail via MCP

- Use **MCP servers** for Google Docs and Gmail, for example to create or update the pulse document and to create the draft message.
- **Do not** integrate Google APIs directly. A custom OAuth client plus REST client code must not be the main integration path.
- MCP servers expose **tools** that the agent or app calls. This keeps Docs and Gmail consistent with the course tooling and avoids duplicating auth and HTTP code.
- Use whichever MCP servers or connectors your environment provides for Docs and Gmail. The requirement is **MCP-first**, not "call Google APIs manually."

---

## 8. Weekly Pulse: Suggested Template

```
Groww — Weekly Review Pulse (Week of <date>)
Period covered: <start> – <end> | Reviews analyzed: <n> | Avg rating: <x.x>

Top Themes
1. <Theme A> — <one-line summary> (<share>% of reviews)
2. <Theme B> — <one-line summary>
3. <Theme C> — <one-line summary>

What Users Said
• "<verbatim quote 1>" — ★<rating>
• "<verbatim quote 2>" — ★<rating>
• "<verbatim quote 3>" — ★<rating>

Action Ideas
1. <Concrete next step tied to Theme A>
2. <Concrete next step tied to Theme B>
3. <Concrete next step tied to Theme C>
```
*(≤ 250 words, no PII)*

---

## 9. Success Checklist

- [ ] Reviews from the last 8–12 weeks imported from a public, ToS-compliant source
- [ ] PII removed from all data and outputs
- [ ] Reviews clustered into ≤ 5 themes
- [ ] Note has the top 3 themes, 3 verbatim quotes and 3 action ideas
- [ ] Note is ≤ 250 words and easy to scan
- [ ] Note published to Google Docs **through MCP**
- [ ] Gmail draft created **through MCP** with the note or a link to it
- [ ] No direct Google API / OAuth / REST code as the main integration path
