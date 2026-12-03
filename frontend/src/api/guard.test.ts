/**
 * The dashboard is view-only (D13): GET requests to dashboard routes only. Checked at
 * runtime (the guard on every request), at compile time (the client's type) and in the
 * source (an ESLint rule, and the scan below).
 */
import { readdirSync, readFileSync, statSync } from "node:fs";
import { join } from "node:path";

import { http, HttpResponse } from "msw";
import { describe, expect, it } from "vitest";

import { server } from "../test/server";
import { createDashboardClient } from "./client";
import { ApiError, request } from "./errors";
import { assertDashboardRequest, ForbiddenRequestError, isOperatorPath } from "./guard";

const OPERATOR = [
  "/api/v1/analysis-jobs",
  "/api/v1/analysis-jobs/0123456789abcdef",
  "/api/v1/analysis-jobs/0123456789abcdef/cancel",
  "/api/v1/analyses/2026-W48/report/delivery",
  "/api/v1/analyses/2026-W48/report/doc",
  "/api/v1/analyses/2026-W48/report/draft",
  "/api/v1/reports",
  "/api/v1/analyses/2026-W48/share-links",
  "/api/v1/share-links/0123456789abcdef",
  "/api/v1/share/sometoken/themes",
];
const DASHBOARD = [
  "/api/v1/health",
  "/api/v1/status",
  "/api/v1/analyses",
  "/api/v1/analyses/2026-W48/overview",
  "/api/v1/analyses/2026-W48/report",
  "/api/v1/analyses/2026-W48/report/export?format=md",
  "/api/v1/analyses/2026-W48/report/email",
];

describe("the request guard", () => {
  it.each(OPERATOR)("refuses the operator route %s", (path) => {
    expect(isOperatorPath(path)).toBe(true);
    expect(() => assertDashboardRequest("GET", `http://api.test${path}`)).toThrow(
      ForbiddenRequestError,
    );
  });

  it.each(DASHBOARD)("allows the dashboard route %s", (path) => {
    expect(() => assertDashboardRequest("GET", `http://api.test${path}`)).not.toThrow();
  });

  it.each(["POST", "PUT", "PATCH", "DELETE"])("refuses %s anywhere", (method) => {
    expect(() => assertDashboardRequest(method, "http://api.test/api/v1/status")).toThrow(
      /read-only/,
    );
  });
});

describe("the client", () => {
  it("exposes GET only", () => {
    expect(Object.keys(createDashboardClient("http://api.test"))).toEqual(["GET"]);
  });

  it("has no operator route in its type", () => {
    const client = createDashboardClient("http://api.test");
    // @ts-expect-error: operator routes are not part of the dashboard client
    void (() => client.GET("/api/v1/analysis-jobs"));
    // @ts-expect-error: nor are pinned share links
    void (() => client.GET("/api/v1/share/{token}", { params: { path: { token: "t" } } }));
  });

  it("sends no credentials and no content type", async () => {
    let headers: Headers | undefined;
    server.use(
      http.get("http://api.test/api/v1/health", ({ request: r }) => {
        headers = r.headers;
        return HttpResponse.json({ data: { status: "ok", version: "x" }, meta: {} });
      }),
    );
    await createDashboardClient("http://api.test").GET("/api/v1/health");
    expect(headers?.get("authorization")).toBeNull();
    expect(headers?.get("content-type")).toBeNull(); // no CORS preflight for a plain GET
  });

  it("turns the error envelope into an ApiError with the request ID", async () => {
    const client = createDashboardClient("http://api.test");
    const error = await request(() =>
      client.GET("/api/v1/analyses/{week}", { params: { path: { week: "2026-W40" } } }),
    ).catch((e: unknown) => e);
    expect(error).toBeInstanceOf(ApiError);
    expect(error).toMatchObject({ status: 404, code: "not_found", requestId: "req-not_found" });
  });

  it("reports an unreachable API as network_error", async () => {
    server.use(http.get("http://api.test/api/v1/status", () => HttpResponse.error()));
    const error = await request(() =>
      createDashboardClient("http://api.test").GET("/api/v1/status"),
    ).catch((e: unknown) => e);
    expect(error).toMatchObject({ status: 0, code: "network_error" });
  });
});

describe("the source", () => {
  function files(dir: string): string[] {
    return readdirSync(dir).flatMap((name) => {
      const path = join(dir, name);
      return statSync(path).isDirectory() ? files(path) : [path];
    });
  }

  it("names no operator route outside the guard, the operator client and the tests", () => {
    const src = join(process.cwd(), "src");
    const offenders = files(src)
      .filter(
        (f) =>
          /\.(ts|tsx)$/.test(f) && !/(\.test\.tsx?|guard\.ts|operator\.ts|schema\.d\.ts)$/.test(f),
      )
      .filter((f) => {
        const text = readFileSync(f, "utf8");
        return /analysis-jobs|share-links|report\/(delivery|doc|draft)|\/api\/v1\/reports|\/api\/v1\/share\//.test(
          text,
        );
      });
    expect(offenders).toEqual([]);
  });

  it("lets the operator client reach only the three report-delivery routes", () => {
    const text = readFileSync(join(process.cwd(), "src", "api", "operator.ts"), "utf8");
    expect(text).not.toMatch(/analysis-jobs|share-links|\/api\/v1\/reports|\/api\/v1\/share\//);
    const paths = [...text.matchAll(/`(\/api\/v1\/[^`]+)`/g)].map((m) => m[1]);
    expect(paths).toEqual([
      "/api/v1/analyses/${w}/report/delivery",
      "/api/v1/analyses/${w}/report/doc",
      "/api/v1/analyses/${w}/report/draft",
    ]);
  });
});
