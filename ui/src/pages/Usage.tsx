import { Badge, Table, when } from "../components";
import { useApi } from "../hooks";

export default function Usage() {
  const sum = useApi<any>("/usage/summary?days=30", 10000);
  const rows = useApi<any[]>("/usage?limit=100", 10000);
  const s = sum.data;
  const fmt = (n: number) => Math.round(n).toLocaleString();
  return (
    <>
      <h2>Usage (tokens and credits)</h2>
      <p className="muted">{s?.note} The Kiro CLI does not report tokens, so numbers are estimates. No limit is enforced yet; this page is for tracking.</p>
      {s && (
        <div className="row">
          <div className="card">Calls (30 days)<br /><b>{s.calls}</b></div>
          <div className="card">Result-cache hit rate<br /><b>{Math.round(s.cache_hit_rate * 100)}%</b></div>
        </div>)}
      <h3>By agent</h3>
      <Table cols={["Agent", "Calls", "Cache hits", "Tokens (est)", "Weighted tokens (est)", "Seconds"]}
        rows={Object.entries(s?.by_agent ?? {}).map(([k, v]: any) => [k, v.calls, v.cache_hits, fmt(v.tokens_est), fmt(v.weighted_tokens_est), v.seconds.toFixed(1)])} />
      <h3>By day</h3>
      <Table cols={["Day", "Calls", "Cache hits", "Tokens (est)", "Weighted tokens (est)"]}
        rows={Object.entries(s?.by_day ?? {}).sort().reverse().map(([k, v]: any) => [k, v.calls, v.cache_hits, fmt(v.tokens_est), fmt(v.weighted_tokens_est)])} />
      <h3>Recent calls</h3>
      <Table cols={["Time", "Cycle", "Agent", "Stage", "Purpose", "Model", "In", "Out", "Seconds", "Cache", "OK"]}
        rows={(rows.data ?? []).map((u) => [when(u.ts), u.cycle_id, u.agent, u.stage, u.purpose, u.model, u.tokens_in_est, u.tokens_out_est,
          (u.duration_ms / 1000).toFixed(1), u.cache_hit ? <Badge text="hit" /> : "", u.ok ? "" : <Badge text={u.error_code ?? "error"} />])} />
    </>
  );
}
