/**
 * The e2e `test`: every test records the browser's API requests and, when it ends, asserts
 * that each was a credential-free GET to a dashboard route (implementation-plan.md F7).
 */
import { expect, test as base } from "@playwright/test";

export const OPERATOR =
  /analysis-jobs|share-links|report\/(delivery|doc|draft)$|\/api\/v1\/reports$|\/api\/v1\/share\//;

export interface ApiCall {
  method: string;
  path: string;
  auth: string | undefined;
}

export const test = base.extend<{ apiCalls: ApiCall[] }>({
  apiCalls: [
    async ({ page }, use) => {
      const calls: ApiCall[] = [];
      page.on("request", (r) => {
        const url = new URL(r.url());
        if (url.pathname.startsWith("/api/")) {
          calls.push({
            method: r.method(),
            path: url.pathname,
            auth: r.headers()["authorization"],
          });
        }
      });
      await use(calls);
      for (const c of calls) {
        expect(c.method, `${c.path} must be a GET`).toBe("GET");
        expect(c.auth, `${c.path} must carry no credentials`).toBeUndefined();
        expect(c.path, "operator routes are never called").not.toMatch(OPERATOR);
      }
    },
    { auto: true },
  ],
});

export { expect };
