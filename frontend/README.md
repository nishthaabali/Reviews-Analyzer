# Pulsator dashboard (frontend)

A **view-and-review website** for the weekly review analyses. Anyone with the link sees the
same read-only dashboard: no sign-in, no roles. Analyses run only on the backend's schedule.
The dashboard shows their results and status, and has no way to start, change or stop one
(implementation-plan.md, decision D13 and Part 3).

Stack: React 19, TypeScript, Vite, Tailwind CSS 4 (the Stitch export's design tokens),
TanStack Query, React Router, `openapi-fetch` typed from `../docs/openapi.json`.

## Run it

```powershell
# 1. the API, from the repository root (any token of 32+ characters: only operator routes use it)
$env:PULSE_ADMIN_TOKEN = python -c "import secrets; print(secrets.token_urlsafe(32))"
.venv\Scripts\pulse serve                       # http://localhost:8000

# 2. the dashboard
cd frontend
npm install
npm run dev                                     # http://localhost:5173
```

`VITE_API_BASE_URL` (in `.env.development`; see `.env.example`) is the API's address. It is
the only setting, and it isn't a secret. Port 5173 is the one in the API's CORS allowlist
(`config.yaml` → `api.cors_origins`).

## Scripts

| Script                                  | Does                                                                                                                                                                                                        |
| --------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `npm run dev` / `build` / `preview`     | Develop, build (`dist/`), preview the build                                                                                                                                                                 |
| `npm test`                              | Unit and component tests (Vitest, Testing Library, MSW)                                                                                                                                                     |
| `npm run e2e`                           | Playwright against the real API and data, and an empty database (starts the servers it needs). Needs a browser: `npx playwright install chromium`, or an installed one with `PW_CHANNEL=msedge npm run e2e` |
| `npm run lint` / `format` / `typecheck` | ESLint, Prettier, `tsc`                                                                                                                                                                                     |
| `npm run gen:api`                       | Regenerate `src/api/schema.d.ts` from `../docs/openapi.json` after an API change                                                                                                                            |
| `npm run check`                         | Everything CI runs: types, lint, format, unit tests                                                                                                                                                         |

Test fixtures in `src/test/fixtures/` are recorded from the real W48 API, with review text
replaced by placeholders. After an API change:
`.venv\Scripts\python.exe frontend\scripts\record_fixtures.py` from the repository root.

### End-to-end tests

`npm run e2e` runs two Playwright projects, each with its own API and dashboard:

| Project     | API                                        | Dashboard | Covers                                                                                                                                                     |
| ----------- | ------------------------------------------ | --------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `dashboard` | `:8000`, the real database (W48)           | `:5173`   | Every tab, filters surviving a reload, chart drill-down, a copied link in a fresh browser, export and email, axe (WCAG 2.1 AA) on every page, keyboard use |
| `empty`     | `:8001`, an empty database in the temp dir | `:5174`   | "No analysis yet" before the first run                                                                                                                     |

Every test also checks that each API request the browser sent was a credential-free `GET` to a
dashboard route (`e2e/fixtures.ts`).

### The production build, locally

`npm run preview` serves `dist/` with the same headers as Vercel (`vercel.json`, CSP included),
with the CSP's API origin set to `VITE_API_BASE_URL`. A production build doesn't read
`.env.development`, so give it the API's address:

```powershell
$env:VITE_API_BASE_URL = "http://localhost:8000"; npm run build; npm run preview
npx playwright test --project=dashboard   # the e2e suite against the built site
```

## Read-only, enforced (except the operator's MCP delivery)

For viewers, the dashboard sends only `GET` requests, to the public dashboard routes. It never
calls an operator route (jobs, delivery history, share links). This is enforced at four levels:

- **Types:** the API client's type has no operator routes, and the client exposes only `GET`.
- **Runtime:** a guard on every request refuses other methods and operator paths (`src/api/guard.ts`).
- **Source:** an ESLint rule and a unit test fail on any operator path in `src/`, outside
  `src/api/operator.ts`.
- **Browser:** the end-to-end tests record every API request and check it.

**The one exception** is the Reports page's **Google Doc & Gmail** card (`src/api/operator.ts`).
After the operator enters the admin token (`PULSE_ADMIN_TOKEN`, kept in `sessionStorage` for
the tab), it calls three routes with that token, and only these (a unit test pins them):
`GET …/report/delivery`, `POST …/report/doc` (create the master Google Doc once, append the
week) and `POST …/report/draft` (a Gmail draft to the typed recipients, never sent). Both POSTs
go through the gmail-docs MCP server via the backend's job worker. Without the token the card
is a locked form and the page stays read-only.

The backend's CORS rules allow `GET`, and `POST` with an `Authorization` header, from the
configured origins only. Every write route still checks the token.

## Layout

| Path                     | Contents                                                                                                                                                      |
| ------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `src/api/`               | Typed client, request guard, errors with the `request_id`, query hooks                                                                                        |
| `src/lib/`               | Formatters (IST dates, %, ratings), URL-bound filters, sort and page, drill-down links, email and download helpers, tone colours                              |
| `src/components/`        | `Icon`, `Loading`, `Empty`, `ErrorPanel`, `Unavailable`, `Pagination`, `FilterBar`, `ReviewExplorer`, `ReviewCard`, `ReviewText`, panels and chips (`ui.tsx`) |
| `src/components/charts/` | SVG charts drawn like the export's, each with a "Show data table" equivalent                                                                                  |
| `src/shell/`             | Sidebar, top bar, analysis picker, status (in place of Run Analysis), status panel, Copy link                                                                 |
| `src/pages/`             | Overview, Themes & Insights (+ theme detail), Review Analytics, Weekly Trends (+ week detail), Reports & Exports                                              |
| `e2e/`                   | Playwright tests                                                                                                                                              |
| `design/`                | The Stitch export, for reference (not built); how it maps to the API: `DESIGN_MAP.md`                                                                         |
| `vercel.json`            | Vercel: SPA rewrites, CSP and security headers                                                                                                                |

Icons are Material Symbols (the export's set) as inline SVG: import a new one in
`src/components/Icon.tsx`.

## Deploying to Vercel (F7)

- Root directory `frontend/`. Vercel reads `vercel.json`: build `npm run build`, output `dist`,
  and every route rewritten to `index.html`, so `/analyses/…` links open directly.
- Set `VITE_API_BASE_URL` to the Railway URL in the Vercel project settings.
- The CSP allows API calls to `https://*.up.railway.app`. Once the Railway URL is known, narrow
  `connect-src` in `vercel.json` to it (or to a custom domain).
- Add the Vercel domain to the backend's `api.cors_origins` (`config.yaml`).
