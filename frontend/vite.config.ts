/// <reference types="vitest/config" />
import { readFileSync } from "node:fs";

import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig, loadEnv } from "vite";

interface VercelConfig {
  headers: { source: string; headers: { key: string; value: string }[] }[];
}

/**
 * `vite preview` serves the production headers from vercel.json (CSP included), with the CSP's
 * API origin pointed at VITE_API_BASE_URL, so the built site is checked against the same
 * policy locally as on Vercel.
 */
function productionHeaders(apiBase: string): Record<string, string> {
  const vercel = JSON.parse(
    readFileSync(new URL("./vercel.json", import.meta.url), "utf-8"),
  ) as VercelConfig;
  const all = vercel.headers.find((h) => h.source === "/(.*)")?.headers ?? [];
  return Object.fromEntries(
    all.map(({ key, value }) => [
      key,
      key === "Content-Security-Policy"
        ? value.replace("https://*.up.railway.app", new URL(apiBase).origin)
        : value,
    ]),
  );
}

export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, import.meta.dirname, "VITE_");
  const apiBase = process.env.VITE_API_BASE_URL ?? env.VITE_API_BASE_URL ?? "http://localhost:8000";
  return {
    plugins: [react(), tailwindcss()],
    server: { port: 5173, strictPort: true }, // the backend's CORS allowlist has :5173
    preview: { port: 5173, strictPort: true, headers: productionHeaders(apiBase) },
    test: {
      environment: "jsdom",
      globals: true,
      setupFiles: ["./src/test/setup.ts"],
      include: ["src/**/*.test.{ts,tsx}"],
      env: { VITE_API_BASE_URL: "http://api.test" },
    },
  };
});
