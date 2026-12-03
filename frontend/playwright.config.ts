/**
 * End-to-end tests against the real backend, in a real browser (implementation-plan.md F7).
 *
 * Two projects, each with its own API and dashboard, started unless already running:
 * - `dashboard`: the real database (W48) — API on :8000, dashboard on :5173.
 * - `empty`: a freshly created, empty database — API on :8001, dashboard on :5174 — for the
 *   "no analysis yet" state.
 * Each API is given a throwaway admin token, which only operator routes need; the dashboard
 * never uses it.
 *
 * Browser: Playwright's bundled Chromium (`npx playwright install chromium`), or an installed
 * one with PW_CHANNEL, e.g. `PW_CHANNEL=msedge npm run e2e`.
 */
import { execFileSync } from "node:child_process";
import { randomBytes } from "node:crypto";
import { existsSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";

import { defineConfig } from "@playwright/test";

const repo = resolve(import.meta.dirname, "..");
const bin = process.platform === "win32" ? "Scripts" : "bin";
const pulse = resolve(repo, ".venv", bin, process.platform === "win32" ? "pulse.exe" : "pulse");
const python = resolve(repo, ".venv", bin, process.platform === "win32" ? "python.exe" : "python");
if (!existsSync(pulse)) throw new Error(`No ${pulse}: set up the backend first (README.md).`);

// An empty database with the current schema (creating it again is harmless).
const emptyDb = join(tmpdir(), "pulsator-e2e-empty.db");
execFileSync(python, [
  "-c",
  "import sys; from pulse.store.db import PulseStore; PulseStore(sys.argv[1]).close()",
  emptyDb,
]);

const token = () => randomBytes(32).toString("base64url");

export default defineConfig({
  testDir: "./e2e",
  timeout: 30_000,
  expect: { timeout: 10_000 }, // the first page load also compiles the dev bundle
  fullyParallel: true,
  reporter: [["list"]],
  use: {
    channel: process.env.PW_CHANNEL || undefined,
    trace: "retain-on-failure",
  },
  projects: [
    {
      name: "dashboard",
      testIgnore: /empty\.spec\.ts/,
      use: { baseURL: "http://localhost:5173" },
    },
    {
      name: "empty",
      testMatch: /empty\.spec\.ts/,
      use: { baseURL: "http://localhost:5174" },
    },
  ],
  webServer: [
    {
      command: `"${pulse}" serve --port 8000`,
      cwd: repo,
      url: "http://localhost:8000/api/v1/health",
      reuseExistingServer: true,
      timeout: 60_000,
      env: { PULSE_ADMIN_TOKEN: token() },
    },
    {
      command: "npx vite --port 5173 --strictPort",
      url: "http://localhost:5173",
      reuseExistingServer: true,
      timeout: 60_000,
      env: { VITE_API_BASE_URL: "http://localhost:8000" },
    },
    {
      command: `"${pulse}" serve --port 8001`,
      cwd: repo,
      url: "http://localhost:8001/api/v1/health",
      reuseExistingServer: true,
      timeout: 60_000,
      env: {
        PULSE_ADMIN_TOKEN: token(),
        PULSE_STORAGE__DB_PATH: emptyDb,
        PULSE_API__CORS_ORIGINS: '["http://localhost:5174"]',
      },
    },
    {
      command: "npx vite --port 5174 --strictPort --bypass-lock", // a second dev server of this project
      url: "http://localhost:5174",
      reuseExistingServer: true,
      timeout: 60_000,
      env: { VITE_API_BASE_URL: "http://localhost:8001" },
    },
  ],
});
