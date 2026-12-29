// Calls to the API: session cookie, CSRF token, problem details, If-Match and Idempotency-Key.

export class ApiError extends Error {
  status: number;
  code: string;
  reference: string;
  field: string;
  extra: Record<string, unknown>;

  constructor(status: number, body: Record<string, unknown>) {
    super(String(body.detail ?? "Something went wrong. Quote this reference when you contact support."));
    this.status = status;
    this.code = String(body.code ?? "unexpected");
    this.reference = String(body.correlation_id ?? "");
    this.field = String(body.field ?? "");
    this.extra = body;
  }
}

export const session = { csrf: "", lastTouch: Date.now(), onSignedOut: () => {} };

export interface CallOptions {
  body?: unknown;
  version?: number;
  /** Background calls do not keep an idle session open. */
  background?: boolean;
  signal?: AbortSignal;
}

export async function send(method: string, path: string, options: CallOptions = {}): Promise<Response> {
  const headers: Record<string, string> = {};
  const { body } = options;
  if (body !== undefined && !(body instanceof FormData)) headers["Content-Type"] = "application/json";
  if (method !== "GET") headers["X-CSRF-Token"] = session.csrf;
  if (method === "POST") headers["Idempotency-Key"] = crypto.randomUUID();
  if (options.version !== undefined) headers["If-Match"] = String(options.version);
  if (options.background) headers["X-Background"] = "1";
  else session.lastTouch = Date.now();
  let reply: Response;
  try {
    reply = await fetch(`/api/v1${path}`, {
      method, headers, signal: options.signal, credentials: "same-origin",
      body: body === undefined ? undefined : body instanceof FormData ? body : JSON.stringify(body),
    });
  } catch (error) {
    if ((error as Error).name === "AbortError") throw error;
    throw new ApiError(0, { detail: "BIHive could not be reached. Check your network and try again.", code: "offline" });
  }
  if (!reply.ok) {
    const problem = await reply.json().catch(() => ({}));
    if (reply.status === 401 && !path.startsWith("/auth/")) session.onSignedOut();
    throw new ApiError(reply.status, problem);
  }
  return reply;
}

async function json<T>(method: string, path: string, options?: CallOptions): Promise<T> {
  const reply = await send(method, path, options);
  return (reply.status === 204 ? undefined : await reply.json()) as T;
}

export const api = {
  get: <T>(path: string, options?: CallOptions) => json<T>("GET", path, options),
  post: <T>(path: string, body: unknown = {}, options?: CallOptions) => json<T>("POST", path, { ...options, body }),
  put: <T>(path: string, body: unknown = {}, version?: number) => json<T>("PUT", path, { body, version }),
  patch: <T>(path: string, body: unknown) => json<T>("PATCH", path, { body }),
  remove: (path: string) => json<void>("DELETE", path),
};

export function query(values: Record<string, string | number | boolean | undefined | null>): string {
  const params = new URLSearchParams();
  for (const [name, value] of Object.entries(values)) if (value !== undefined && value !== null && value !== "") params.set(name, String(value));
  const text = params.toString();
  return text ? `?${text}` : "";
}

export function message(error: unknown): string {
  if (error instanceof ApiError) return error.code === "unexpected" && error.reference ? `${error.message} Reference: ${error.reference}` : error.message;
  return error instanceof Error ? error.message : "Something went wrong.";
}
