// The single fetch wrapper (mirrors app/llm.py's "one entrypoint" pattern, but for
// outbound HTTP): every API call goes through here. Session cookie only -- this never
// sends the API key header or the legacy client-supplied actor-id header that Phase A
// removed (FR-35, SEC-21). The CSRF token is passed in per-call from AuthProvider's
// in-memory state, never read from browser storage (SEC-22).

export class ApiError extends Error {
  readonly status: number;
  readonly detail: string;
  // Present only on the RequestValidationError 400 shape ({detail, fields}) -- see
  // app/routes.py's install_error_handlers. Absent on every other error body.
  readonly fields?: string[];

  constructor(status: number, detail: string, fields?: string[]) {
    super(detail);
    this.name = "ApiError";
    this.status = status;
    this.detail = detail;
    this.fields = fields;
  }
}

interface ApiFetchOptions {
  method?: "GET" | "POST";
  body?: unknown;
  csrfToken?: string;
}

async function parseBody(response: Response): Promise<unknown> {
  const text = await response.text();
  if (!text) return null;
  try {
    return JSON.parse(text);
  } catch {
    return null;
  }
}

function detailFrom(body: unknown, status: number): string {
  if (body && typeof body === "object" && "detail" in body) {
    const detail = (body as { detail?: unknown }).detail;
    if (typeof detail === "string" && detail) return detail;
  }
  return `Request failed (status ${status}).`;
}

function fieldsFrom(body: unknown): string[] | undefined {
  if (body && typeof body === "object" && "fields" in body) {
    const fields = (body as { fields?: unknown }).fields;
    if (Array.isArray(fields) && fields.every((f) => typeof f === "string")) return fields as string[];
  }
  return undefined;
}

export async function apiFetch<T>(path: string, options: ApiFetchOptions = {}): Promise<T> {
  const method = options.method ?? "GET";
  const headers: Record<string, string> = { "Content-Type": "application/json" };
  if (method !== "GET" && options.csrfToken) {
    headers["X-CSRF-Token"] = options.csrfToken;
  }

  const response = await fetch(`/api${path}`, {
    method,
    headers,
    credentials: "same-origin",
    body: options.body !== undefined ? JSON.stringify(options.body) : undefined,
  });

  const body = await parseBody(response);
  if (!response.ok) {
    throw new ApiError(response.status, detailFrom(body, response.status), fieldsFrom(body));
  }
  return body as T;
}
