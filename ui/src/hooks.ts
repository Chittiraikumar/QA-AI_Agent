import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "./api";

/** Load data from the API. Optional polling. Errors go to the global toast through the api client. */
export function useApi<T = any>(path: string | null, intervalMs = 0, deps: unknown[] = [], silent = false) {
  const [data, setData] = useState<T | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const alive = useRef(true);
  const load = useCallback(async (quiet = false) => {
    if (!path) return;
    if (!quiet) setLoading(true);
    try { const d = await api<T>(path, { silent: quiet || silent }); if (alive.current) { setData(d); setError(null); } }
    catch (e: any) { if (alive.current) setError(e.message); }
    finally { if (alive.current) setLoading(false); }
  }, [path]);
  useEffect(() => {
    alive.current = true;
    load();
    const t = intervalMs ? setInterval(() => load(true), intervalMs) : undefined;
    return () => { alive.current = false; if (t) clearInterval(t); };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [load, intervalMs, ...deps]);
  return { data, loading, error, reload: () => load() };
}

/** Run an action with a busy flag. Errors are already shown by the api client. */
export function useAction<A extends unknown[], R>(fn: (...a: A) => Promise<R>) {
  const [busy, setBusy] = useState(false);
  const run = async (...a: A): Promise<R | undefined> => {
    setBusy(true);
    try { return await fn(...a); } catch { return undefined; } finally { setBusy(false); }
  };
  return { busy, run };
}
