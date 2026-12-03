/**
 * The operator client: the only part of the dashboard that writes. It reaches exactly three
 * routes, the report delivery through the gmail-docs MCP server, and always sends the admin
 * token the operator typed on the Reports page:
 *
 * - `GET  /analyses/{week}/report/delivery`: the Doc and Gmail draft status;
 * - `POST /analyses/{week}/report/doc`: create the master Google Doc if needed, then append
 *   the week;
 * - `POST /analyses/{week}/report/draft`: a Gmail draft (never sent), to the typed recipients.
 *
 * Without the token none of this runs: the dashboard client (client.ts) stays GET-only and
 * still refuses every operator route. The token lives in sessionStorage (this tab only).
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useSyncExternalStore } from "react";

import { apiBaseUrl, type Schemas } from "./client";
import { ApiError } from "./errors";

export type DeliveryStatus = Schemas["ReportStatus"];
export type DeliveryJob = Schemas["JobOut"];

/** How often the panel checks a queued Doc append or draft. */
export const DELIVERY_POLL_MS = 2_000;

// ------------------------------------------------------------------ the token

const TOKEN_KEY = "pulsator.operatorToken";

interface TokenState {
  token: string | null;
  /** Why the token was dropped, shown on the unlock form. */
  notice: string | null;
}

let state: TokenState = { token: readStored(), notice: null };
const listeners = new Set<() => void>();

function readStored(): string | null {
  try {
    return globalThis.sessionStorage?.getItem(TOKEN_KEY) ?? null;
  } catch {
    return null;
  }
}

/** Keep the token for this tab (`null` forgets it, with an optional notice). */
export function setOperatorToken(token: string | null, notice: string | null = null): void {
  try {
    if (token) sessionStorage.setItem(TOKEN_KEY, token);
    else sessionStorage.removeItem(TOKEN_KEY);
  } catch {
    // storage blocked: the token still lasts until the page is reloaded
  }
  state = { token, notice };
  listeners.forEach((l) => l());
}

function subscribe(listener: () => void) {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

export function useOperatorToken(): TokenState {
  return useSyncExternalStore(
    subscribe,
    () => state,
    () => state,
  );
}

// ------------------------------------------------------------------ requests

const WEEK_RE = /^\d{4}-W\d{2}$/;

const ROUTES = {
  status: { method: "GET", path: (w: string) => `/api/v1/analyses/${w}/report/delivery` },
  doc: { method: "POST", path: (w: string) => `/api/v1/analyses/${w}/report/doc` },
  draft: { method: "POST", path: (w: string) => `/api/v1/analyses/${w}/report/draft` },
} as const;

type RouteName = keyof typeof ROUTES;

interface Envelope<T> {
  data?: T;
  error?: { code?: string; message?: string; request_id?: string; details?: unknown };
}

async function call<T>(token: string, route: RouteName, week: string, body?: unknown): Promise<T> {
  if (!WEEK_RE.test(week)) throw new Error(`Not a run week: ${week}`);
  const { method, path } = ROUTES[route];
  let response: Response;
  try {
    response = await globalThis.fetch(`${apiBaseUrl()}${path(week)}`, {
      method,
      headers: {
        Authorization: `Bearer ${token}`,
        ...(body === undefined ? {} : { "Content-Type": "application/json" }),
      },
      body: body === undefined ? undefined : JSON.stringify(body),
      credentials: "omit",
      cache: "no-store",
      referrerPolicy: "no-referrer",
    });
  } catch {
    throw new ApiError({
      status: 0,
      code: "network_error",
      message: "The Pulsator API can't be reached. Check your connection, then try again.",
    });
  }
  const json = (await response.json().catch(() => ({}))) as Envelope<T>;
  if (response.ok && json.data !== undefined) return json.data;
  if (response.status === 401) {
    setOperatorToken(null, "The API refused the operator token. Enter it again.");
  }
  throw new ApiError({
    status: response.status,
    code: json.error?.code ?? "http_error",
    message: json.error?.message ?? `The request failed (HTTP ${response.status}).`,
    requestId: json.error?.request_id ?? response.headers.get("X-Request-ID"),
    details: json.error?.details,
  });
}

/** Check a token against the API before keeping it. */
export function checkToken(token: string, week: string): Promise<DeliveryStatus> {
  return call<DeliveryStatus>(token, "status", week);
}

export const operatorKeys = {
  delivery: (week: string) => ["operator", week, "delivery"] as const,
};

const isPending = (d: DeliveryStatus | undefined) =>
  d !== undefined && (d.doc.status === "pending" || d.email.status === "pending");

/** The Doc and draft status, polled while a delivery job is queued or running. */
export function useDeliveryStatus(week: string, token: string | null) {
  return useQuery({
    queryKey: operatorKeys.delivery(week),
    queryFn: () => call<DeliveryStatus>(token as string, "status", week),
    enabled: Boolean(token),
    retry: false,
    refetchInterval: (q) => (isPending(q.state.data) ? DELIVERY_POLL_MS : false),
  });
}

export type DeliveryRequest = { step: "doc" } | { step: "draft"; to: string };

/** Queue the Doc append or the Gmail draft. */
export function useDeliver(week: string, token: string | null) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (req: DeliveryRequest) =>
      req.step === "doc"
        ? call<DeliveryJob>(token as string, "doc", week)
        : call<DeliveryJob>(token as string, "draft", week, { to: req.to }),
    onSettled: () => qc.invalidateQueries({ queryKey: operatorKeys.delivery(week) }),
  });
}

// ------------------------------------------------------------------ recipients

/** The same rule as the API's `parse_recipients`: up to 10 addresses. */
export const MAX_RECIPIENTS = 10;
const EMAIL_RE = /^[A-Za-z0-9._%+'-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}$/;

/** `null` when the list is fine (or empty: the API uses `delivery.draft_to`), else why not. */
export function recipientsProblem(value: string): string | null {
  const parts = value.split(/[,;\s]+/).filter(Boolean);
  const bad = parts.find((p) => !EMAIL_RE.test(p));
  if (bad) return `"${bad}" isn't an email address.`;
  if (new Set(parts.map((p) => p.toLowerCase())).size > MAX_RECIPIENTS) {
    return `At most ${MAX_RECIPIENTS} addresses per draft.`;
  }
  return null;
}
