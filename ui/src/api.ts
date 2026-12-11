export class ApiError extends Error {
  constructor(public code: string, message: string, public status: number, public retryable = false) {
    super(message);
  }
}

let onError: (e: ApiError) => void = () => {};
export const setErrorHandler = (f: (e: ApiError) => void) => { onError = f; };

type Opts = { method?: string; body?: unknown; silent?: boolean };

/** One API client for the whole UI. Every failure arrives as ApiError {code, message, retryable}. */
export async function api<T = any>(path: string, opts: Opts = {}): Promise<T> {
  let res: Response;
  try {
    res = await fetch("/api" + path, {
      method: opts.method ?? (opts.body !== undefined ? "POST" : "GET"),
      headers: opts.body !== undefined ? { "Content-Type": "application/json" } : undefined,
      body: opts.body !== undefined ? JSON.stringify(opts.body) : undefined,
    });
  } catch {
    const err = new ApiError("NETWORK", "API is not reachable. Is the api container running?", 0, true);
    if (!opts.silent) onError(err);
    throw err;
  }
  if (!res.ok) {
    let d: any = {};
    try { d = await res.json(); } catch { /* not json */ }
    const err = new ApiError(d.code ?? `HTTP_${res.status}`, d.message ?? d.detail ?? res.statusText, res.status, !!d.retryable);
    if (!opts.silent) onError(err);
    throw err;
  }
  const ct = res.headers.get("content-type") ?? "";
  return (ct.includes("application/json") ? res.json() : res.text()) as Promise<T>;
}
