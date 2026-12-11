import { useState } from "react";
import { api } from "../api";
import { Table, useToast, when } from "../components";
import { useAction, useApi } from "../hooks";

export default function Jira() {
  const bundles = useApi<any[]>("/jira/bundles");
  const [sel, setSel] = useState("");
  const detail = useApi<any>(sel ? `/jira/bundles/${sel}` : null, 0, [sel]);
  const toast = useToast();
  const refresh = useAction(async (t: string) => { const r = await api("/jira/refresh", { body: { ticket_id: t } }); toast("ok", `${t}: ${r.cache}`); bundles.reload(); detail.reload(); });
  const del = useAction(async (t: string) => { await api(`/jira/bundles/${t}`, { method: "DELETE" }); toast("ok", `Cache of ${t} deleted`); if (sel === t) setSel(""); bundles.reload(); });
  const d = detail.data;
  return (
    <>
      <h2>Jira cache (read-only)</h2>
      <p className="muted">One bundle per ticket: the ticket, its linked <b>Story</b> issues in full (primary source), the parent as context only. It is refreshed when
        the ticket or a story changes. Deleting the cache does not delete cycles or output files.</p>
      <Table cols={["Ticket", "Summary", "Stories", "Jira updated", "Fetched", "Attachments", "Pages", ""]}
        rows={(bundles.data ?? []).map((b) => [<a href="#" onClick={(e) => { e.preventDefault(); setSel(b.ticket_id); }}>{b.ticket_id}</a>,
          b.summary, b.stories.join(", ") || "none", b.jira_updated, when(b.fetched_at), b.attachments, b.pages,
          <span className="row"><button disabled={refresh.busy} onClick={() => refresh.run(b.ticket_id)}>Refresh</button>
            <button className="danger" disabled={del.busy} onClick={() => window.confirm(`Delete the cached Jira data of ${b.ticket_id}?`) && del.run(b.ticket_id)}>Delete cache</button></span>])} />
      {d && (
        <div className="card">
          <h3>{d.ticket.key}: {d.ticket.summary}</h3>
          <p><b>Parent (context only):</b> {d.parent ? `${d.parent.key} ${d.parent.summary}` : "none"} &nbsp;
            <b>Other tickets under the parent:</b> {d.siblings.length} (not used)</p>
          <b>Linked stories</b>
          {d.stories.length ? d.stories.map((s: any) => (
            <div className="card" key={s.key}>
              <b>{s.key}</b> {s.summary} <span className="muted">[{s.status}] link: {s.link_type}</span>
              <p>{s.description || <i>No description</i>}</p>
              {s.acceptance_criteria && <p><b>Acceptance criteria:</b> {s.acceptance_criteria}</p>}
              <p className="muted">{s.comments.length} comments · {s.attachments.length} attachments
                ({s.attachments.map((a: any) => `${a.filename}: ${a.text_status}`).join(", ")})</p>
            </div>)) : <p className="muted">No linked story. The ticket itself is the source.</p>}
          <b>Other linked issues</b>
          <Table cols={["Key", "Type", "Link", "Summary"]} rows={d.other_links.map((l: any) => [l.key, l.type, l.link_type, l.summary])} />
          <b>Ticket comments ({d.ticket.comments.length})</b>
          {d.ticket.comments.map((c: any, i: number) => <p key={i}><span className="muted">{c.author} {c.created.slice(0, 10)}</span> {c.body}</p>)}
        </div>)}
    </>
  );
}
