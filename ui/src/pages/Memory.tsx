import { useState } from "react";
import { Badge, Table, when } from "../components";
import { useApi } from "../hooks";

export default function Memory() {
  const [ticket, setTicket] = useState("");
  const [q, setQ] = useState("");
  const cache = useApi<any>("/memory/cache", 20000);
  const versions = useApi<any[]>(q ? `/memory/versions?ticket_id=${q}` : null, 0, [q]);
  const decisions = useApi<any[]>(q ? `/memory/decisions?ticket_id=${q}` : null, 0, [q]);
  const c = cache.data;
  return (
    <>
      <h2>Memory</h2>
      {c && (
        <div className="card">
          <b>Cache</b> (cleanup by n8n after {c.ttl_days} days; artifacts, decisions and answers are never cleaned)
          <Table cols={["Store", "Entries", "Oldest"]} rows={[
            ["Jira ticket bundles", c.ticket_bundles.entries, when(c.ticket_bundles.oldest)],
            ["LLM results", c.llm_results.entries, when(c.llm_results.oldest)]]} />
        </div>)}
      <div className="row"><input placeholder="Ticket ID" value={ticket} onChange={(e) => setTicket(e.target.value)} />
        <button onClick={() => setQ(ticket.trim().toUpperCase())}>Show stored versions</button></div>
      {q && (
        <>
          <h3>Versions of {q}</h3>
          <Table cols={["Cycle", "Revision", "Stages stored", "Requirements", "Cases", "Validation"]}
            rows={(versions.data ?? []).map((v) => [v.cycle_id, v.revision, v.stages.join(", "), v.requirements, v.cases,
              v.validation ? <span>{v.validation.passed}/{v.validation.total} <Badge text={v.validation.failed ? "fail" : "pass"} /></span> : ""])} />
          <h3>Decisions</h3>
          <Table cols={["Topic", "Answer", "Source"]} rows={(decisions.data ?? []).map((d) => [d.topic, d.answer, d.source])} />
        </>)}
    </>
  );
}
