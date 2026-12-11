import { useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { api } from "../api";
import { Badge, Loading, useToast, when } from "../components";
import { useAction, useApi } from "../hooks";
import { DELETE_TEXT } from "./Output";

const LIVE = ["RUNNING", "WAITING_HUMAN"];

export default function Tickets() {
  const [ticket, setTicket] = useState("");
  const [preview, setPreview] = useState<any>(null);
  const [sel, setSel] = useState<string[]>([]);
  const nav = useNavigate();
  const toast = useToast();
  const cycles = useApi<any[]>("/cycles", 4000);
  const valid = /^[A-Za-z][A-Za-z0-9_]+-\d+$/.test(ticket.trim());

  const check = useAction(async () => setPreview(await api(`/jira/preview/${encodeURIComponent(ticket.trim())}`)));
  const start = useAction(async () => {
    const c = await api("/cycles", { body: { ticket_id: preview.key } });
    setPreview(null); setTicket("");
    nav(`/cycles/${c.id}`);
  });
  const stop = useAction(async (id: string) => { await api(`/cycles/${id}/stop`, { method: "POST" }); toast("ok", "Stop requested"); cycles.reload(); });
  const del = useAction(async (tickets: string[]) => {
    for (const t of tickets) await api(`/tickets/${encodeURIComponent(t)}`, { method: "DELETE" });
    toast("ok", `Deleted ${tickets.join(", ")}`); setSel([]); cycles.reload();
  });

  const rows = cycles.data ?? [];
  const busy = (t: string) => rows.some((c) => c.ticket_id === t && c.status === "RUNNING");
  const tickets = [...new Set(rows.map((c) => c.ticket_id as string))];
  const toggle = (t: string) => setSel(sel.includes(t) ? sel.filter((x) => x !== t) : [...sel, t]);

  return (
    <>
      <h2>Tickets</h2>
      <div className="card">
        <div className="row">
          <input placeholder="Ticket ID, e.g. IC-6782" value={ticket} onChange={(e) => { setTicket(e.target.value); setPreview(null); }}
                 onKeyDown={(e) => e.key === "Enter" && valid && check.run()} style={{ width: 260 }} />
          <button className="primary" disabled={!valid || check.busy} onClick={() => check.run()}>{check.busy ? "Checking…" : "Check ticket"}</button>
          {ticket && !valid && <span className="muted">Format: PROJ-123</span>}
        </div>
        <p className="muted">Checking reads one Jira record and shows what will be used. Nothing starts until you confirm.</p>
        {preview && (
          <div className="card q">
            <b>{preview.key}</b> [{preview.type}, {preview.status}]: {preview.summary}
            <div className="muted">Parent (context only): {preview.parent ? `${preview.parent.key} ${preview.parent.summary}` : "none"}</div>
            <div>Linked stories (primary source): {preview.stories.length ? preview.stories.map((s: any) => `${s.key} ${s.summary}`).join("; ") : <b>none found</b>}</div>
            <div className="muted">Other linked issues (titles only): {preview.other_links.length}</div>
            <div className="row" style={{ marginTop: 8 }}>
              <button className="primary" disabled={start.busy} onClick={() => start.run()}>Confirm and start cycle</button>
              <button onClick={() => setPreview(null)}>This is not the right ticket</button>
            </div>
          </div>)}
      </div>

      <div className="row" style={{ margin: "14px 0 6px" }}>
        <h3 style={{ margin: 0 }}>Cycles <Loading on={cycles.loading} /></h3><span className="grow" />
        {sel.length > 0 && <button className="danger" disabled={del.busy}
          onClick={() => window.confirm(DELETE_TEXT(sel.join(", "))) && del.run(sel)}>Delete selected ({sel.length})</button>}
      </div>
      {!rows.length && <p className="muted">No cycles yet.</p>}
      {rows.length > 0 && (
        <table>
          <thead><tr><th style={{ width: 28 }}>
            <input type="checkbox" checked={tickets.length > 0 && sel.length === tickets.length}
              onChange={(e) => setSel(e.target.checked ? tickets.filter((t) => !busy(t)) : [])} /></th>
            <th>Ticket</th><th>Cycle</th><th>Status</th><th>Stage</th><th>Rev</th><th>Updated</th><th /></tr></thead>
          <tbody>{rows.map((c) => (
            <tr key={c.id}>
              <td><input type="checkbox" disabled={busy(c.ticket_id)} checked={sel.includes(c.ticket_id)} onChange={() => toggle(c.ticket_id)} /></td>
              <td><Link to={`/cycles/${c.id}`}>{c.ticket_id}</Link></td><td>{c.id}</td><td><Badge text={c.status} /></td>
              <td>{c.stage}</td><td>{c.revision}</td><td>{when(c.updated_at)}</td>
              <td className="row">
                {LIVE.includes(c.status) && <button disabled={stop.busy} onClick={() => stop.run(c.id)}>Stop</button>}
                <button className="danger" disabled={c.status === "RUNNING" || del.busy} title={c.status === "RUNNING" ? "Stop it first" : "Delete this ticket's data"}
                  onClick={() => window.confirm(DELETE_TEXT(c.ticket_id)) && del.run([c.ticket_id])}>Delete</button>
              </td>
            </tr>))}</tbody>
        </table>)}
      <p className="muted">Delete removes only that ticket's cycles, answers, Jira cache and output folder. For a full reset use Settings, Master cleanup.</p>
    </>
  );
}
