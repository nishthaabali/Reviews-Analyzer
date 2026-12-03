/**
 * The dashboard is view-only (implementation-plan.md D13). It may send only GET requests,
 * and only to the public dashboard routes. This guard enforces that at runtime, on every
 * request the API client makes. The type in client.ts enforces it at compile time, and an
 * ESLint rule enforces it in the source.
 */

/** Operator routes (admin token) and pinned share-link routes: never called by the dashboard. */
export const OPERATOR_PATH_PATTERNS: readonly RegExp[] = [
  /\/analysis-jobs(\/|$)/,
  /\/report\/(delivery|doc|draft)$/,
  /\/api\/v1\/reports$/,
  /\/share-links(\/|$)/,
  /\/api\/v1\/share\//,
];

/** The same routes as a type: removed from the API client's type (client.ts). */
export type OperatorPath =
  | `${string}/analysis-jobs${string}`
  | `${string}/report/delivery`
  | `${string}/report/doc`
  | `${string}/report/draft`
  | "/api/v1/reports"
  | `${string}/share-links${string}`
  | `/api/v1/share/${string}`;

export class ForbiddenRequestError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "ForbiddenRequestError";
  }
}

export function isOperatorPath(pathname: string): boolean {
  return OPERATOR_PATH_PATTERNS.some((p) => p.test(pathname));
}

/** Throws unless this is a GET to a dashboard route. */
export function assertDashboardRequest(method: string, url: string): void {
  if (method.toUpperCase() !== "GET") {
    throw new ForbiddenRequestError(`The dashboard is read-only: ${method} requests are not sent.`);
  }
  const { pathname } = new URL(url, "http://localhost");
  if (isOperatorPath(pathname)) {
    throw new ForbiddenRequestError(
      `${pathname} is an operator route; the dashboard never calls it.`,
    );
  }
}
