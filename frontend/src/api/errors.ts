/** Errors from the API, carrying the server's `request_id` so a reader can quote it. */

export interface ApiErrorInit {
  status: number;
  code: string;
  message: string;
  requestId?: string | null;
  details?: unknown;
}

export class ApiError extends Error {
  readonly status: number;
  readonly code: string;
  readonly requestId: string | null;
  readonly details: unknown;

  constructor(init: ApiErrorInit) {
    super(init.message);
    this.name = "ApiError";
    this.status = init.status;
    this.code = init.code;
    this.requestId = init.requestId ?? null;
    this.details = init.details;
  }
}

interface ErrorEnvelope {
  error?: { code?: string; message?: string; request_id?: string; details?: unknown };
}

interface FetchResult<T> {
  data?: T;
  error?: unknown;
  response: Response;
}

/**
 * Run an openapi-fetch call and return its body, or throw an {@link ApiError}: the API's
 * error envelope when there is one, `network_error` when the API can't be reached.
 */
export async function request<T>(call: () => Promise<FetchResult<T>>): Promise<T> {
  let result: FetchResult<T>;
  try {
    result = await call();
  } catch (cause) {
    if (cause instanceof Error && cause.name === "ForbiddenRequestError") throw cause;
    throw new ApiError({
      status: 0,
      code: "network_error",
      message: "The Pulsator API can't be reached. Check your connection, then try again.",
    });
  }
  const { data, error, response } = result;
  if (response.ok && data !== undefined) return data;
  const body = (error ?? {}) as ErrorEnvelope;
  throw new ApiError({
    status: response.status,
    code: body.error?.code ?? "http_error",
    message: body.error?.message ?? `The request failed (HTTP ${response.status}).`,
    requestId: body.error?.request_id ?? response.headers.get("X-Request-ID"),
    details: body.error?.details,
  });
}

/** A heading for an error, by its code. */
export function errorTitle(error: unknown): string {
  if (!(error instanceof ApiError)) return "Something went wrong";
  switch (error.code) {
    case "network_error":
      return "Can't reach the Pulsator API";
    case "not_found":
      return "Not found";
    case "bad_filter":
    case "validation_error":
      return "These filters can't be applied";
    case "rate_limited":
      return "Too many requests";
    case "database_unavailable":
      return "The analysis data is temporarily unavailable";
    case "reviews_purged":
      return "Reviews purged after 12 weeks";
    default:
      return error.status >= 500 ? "The server had a problem" : "Something went wrong";
  }
}
