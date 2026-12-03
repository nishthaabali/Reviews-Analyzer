/**
 * The dashboard's API client: typed from docs/openapi.json (`npm run gen:api`), GET only,
 * dashboard routes only. It holds no token: the dashboard routes are public.
 */
import createClient, { type Middleware } from "openapi-fetch";

import { assertDashboardRequest, type OperatorPath } from "./guard";
import type { components, paths } from "./schema";

type DashboardPathKey = Exclude<keyof paths, OperatorPath>;

/** Only the GET side of each dashboard route. */
export type DashboardPaths = {
  [P in DashboardPathKey]: Pick<paths[P], "parameters" | "get">;
};

export type Schemas = components["schemas"];

export function apiBaseUrl(): string {
  const url = import.meta.env.VITE_API_BASE_URL;
  if (!url) {
    throw new Error("VITE_API_BASE_URL is not set: see frontend/.env.example.");
  }
  return url.replace(/\/+$/, "");
}

const guard: Middleware = {
  onRequest({ request }) {
    assertDashboardRequest(request.method, request.url);
    return request;
  },
};

export function createDashboardClient(baseUrl = apiBaseUrl(), fetchImpl?: typeof fetch) {
  const client = createClient<DashboardPaths>({
    baseUrl,
    // looked up per call, so test mocks of fetch apply
    fetch: fetchImpl ?? ((input: Request) => globalThis.fetch(input)),
  });
  client.use(guard);
  return { GET: client.GET };
}

export const api = createDashboardClient();
