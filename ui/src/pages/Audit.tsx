import { useState } from "react";
import { Badge, Table, when } from "../components";
import { useApi } from "../hooks";

export default function Audit() {
  const [status, setStatus] = useState("");
  const [cycle, setCycle] = useState("");
  const q = `/audit?limit=300${status ? `&status=${status}` : ""}${cycle ? `&cycle_id=${cycle}` : ""}`;
  const rows = useApi<any[]>(q, 8000, [status, cycle]);
  return (
    <>
      <h2>Audit log</h2>
      <p className="muted">Every tool and LLM call, including denied ones (blocked pages, disallowed browser actions, bad tokens).</p>
      <div className="row" style={{ marginBottom: 8 }}>
        <select value={status} onChange={(e) => setStatus(e.target.value)}><option value="">all</option><option>ok</option><option>denied</option><option>error</option></select>
        <input placeholder="cycle id" value={cycle} onChange={(e) => setCycle(e.target.value.trim())} />
      </div>
      <Table cols={["Time", "Cycle", "Actor", "Action", "Target", "Status", "ms", "Detail"]}
        rows={(rows.data ?? []).map((a) => [when(a.ts), a.cycle_id, a.actor, a.action, a.target, <Badge text={a.status} />, a.duration_ms, JSON.stringify(a.detail)])} />
    </>
  );
}
