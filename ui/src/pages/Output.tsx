import { useState } from "react";
import { api } from "../api";
import { Loading, useToast, when } from "../components";
import OutputBrowser from "../OutputBrowser";
import { useAction, useApi } from "../hooks";

export const DELETE_TEXT = (t: string) =>
  `Delete ${t}?\n\nThis removes its cycles, answers, Jira cache and the output folder.\n` +
  `Requirement files, other tickets and usage/audit logs are not touched.`;

/** Output page like the test-dashboard: ticket list with checkboxes and delete on the left, files on the right. */
export default function Output() {
  const list = useApi<any[]>("/output", 8000);
  const [active, setActive] = useState("");
  const [sel, setSel] = useState<string[]>([]);
  const toast = useToast();
  const del = useAction(async (tickets: string[]) => {
    for (const t of tickets) await api(`/tickets/${encodeURIComponent(t)}`, { method: "DELETE" });
    toast("ok", `Deleted ${tickets.join(", ")}`);
    setSel([]);
    if (tickets.includes(active)) setActive("");
    list.reload();
  });
  const items = list.data ?? [];
  const managed = items.filter((i) => i.managed).map((i) => i.ticket);
  const toggle = (t: string) => setSel(sel.includes(t) ? sel.filter((x) => x !== t) : [...sel, t]);
  return (
    <>
      <h2>Output <Loading on={list.loading} /></h2>
      <div className="row" style={{ alignItems: "flex-start", gap: 14 }}>
        <div className="card" style={{ width: 270, flex: "none" }}>
          <div className="row" style={{ marginBottom: 6 }}>
            <input type="checkbox" checked={managed.length > 0 && sel.length === managed.length}
              onChange={(e) => setSel(e.target.checked ? managed : [])} title="Select all" />
            <b className="grow">Tickets {items.length ? `(${items.length})` : ""}</b>
            {sel.length > 0 && (
              <button className="danger" disabled={del.busy}
                onClick={() => window.confirm(DELETE_TEXT(`${sel.length} ticket(s)`)) && del.run(sel)}>Delete ({sel.length})</button>)}
          </div>
          {!items.length && <p className="muted">No output yet.</p>}
          {items.map((i) => (
            <div key={i.ticket} className={`ob-ticket ${active === i.ticket ? "on" : ""}`} onClick={() => setActive(i.ticket)}>
              <input type="checkbox" disabled={!i.managed} checked={sel.includes(i.ticket)}
                onClick={(e) => e.stopPropagation()} onChange={() => toggle(i.ticket)} />
              <div className="grow">
                <div>{i.ticket}</div>
                <div className="muted" style={{ fontSize: 11 }}>{i.files} files{i.revisions.length ? `, ${i.revisions.length} older rev` : ""}, {when(i.mtime)}
                  {!i.managed && " (not created by this app)"}</div>
              </div>
              {i.managed && <button className="danger" title="Delete ticket data" disabled={del.busy}
                onClick={(e) => { e.stopPropagation(); window.confirm(DELETE_TEXT(i.ticket)) && del.run([i.ticket]); }}>🗑</button>}
            </div>))}
        </div>
        <div className="grow" style={{ minWidth: 0 }}>
          {active ? <OutputBrowser ticket={active} /> : <p className="muted">← Select a ticket</p>}
        </div>
      </div>
    </>
  );
}
