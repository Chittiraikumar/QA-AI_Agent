import { useEffect, useRef, useState } from "react";
import { useParams } from "react-router-dom";
import { api } from "../api";
import { Badge, Md, useToast, when } from "../components";
import { useAction, useApi } from "../hooks";
import OutputBrowser from "../OutputBrowser";
import { QuestionCard } from "./Clarifications";

const LLM_STAGES = ["understand", "design", "validate", "review"];
const AGENTS: Record<string, string> = {
  fetch: "Jira Analyst + Confluence Reader (code, no LLM)", understand: "Planner", discover: "App Explorer (Playwright MCP)",
  design: "Test Designer", validate: "Test Validator", review: "Reviewer", publish: "Orchestrator (render, deliver)",
};

function Preview({ cid, stage }: { cid: string; stage: string }) {
  const [p, setP] = useState<any>(null);
  const go = useAction(async () => setP(await api(`/cycles/${cid}/preview`, { body: { stage, message: "" } })));
  return (
    <>
      <button disabled={go.busy} onClick={() => go.run()}>Preview prompt (no credits)</button>
      {p && (
        <div className="card" style={{ marginTop: 8 }}>
          <div className="row"><b>{p.agent}</b> model {p.model}, about {p.tokens_in_est} input tokens (weighted {p.credit_weighted_est}),
            masked values: {p.masked_count}, {p.cache_hit_expected ? "result cache hit expected: no credits" : "will call the LLM"}
            <button onClick={() => setP(null)}>Close</button></div>
          <pre>{p.prompt}</pre>
        </div>
      )}
    </>
  );
}

function Chat({ cid, stage, rev }: { cid: string; stage: string; rev: number }) {
  const [msg, setMsg] = useState("");
  const [preview, setPreview] = useState<any>(null);
  const [change, setChange] = useState<{ reason: string; q: string } | null>(null);
  const hist = useApi<any[]>(`/cycles/${cid}/chat?stage=${stage}`, 0, [stage]);
  const toast = useToast();
  const send = useAction(async () => {
    const r = await api(`/cycles/${cid}/chat`, { body: { stage, message: msg } });
    setChange(r.suggests_change ? { reason: r.reason, q: msg } : null);
    setMsg(""); setPreview(null); hist.reload();
  });
  const prev = useAction(async () => setPreview(await api(`/cycles/${cid}/chat/preview`, { body: { stage, message: msg || "(question)" } })));
  const reopen = useAction(async () => {
    await api(`/cycles/${cid}/reopen`, { body: { stage, query: change!.q } });
    toast("ok", `Reopened from ${stage} as a new revision`); setChange(null);
  });
  return (
    <>
      <p className="muted">Ask the {AGENTS[stage]} about this stage. Answers use only this stage's data, its sources and your decisions. Asking never changes anything.</p>
      <div>{(hist.data ?? []).map((m, i) => <div key={i} className={`bubble ${m.role}`}>{m.content}</div>)}</div>
      {change && (
        <div className="card q">The agent suggests a change: {change.reason}
          <div className="row"><button className="primary" disabled={reopen.busy} onClick={() => reopen.run()}>Apply as change (reopen from {stage})</button>
            <button onClick={() => setChange(null)}>Dismiss</button></div></div>)}
      <textarea value={msg} placeholder={`Question about ${stage}â€¦`} onChange={(e) => setMsg(e.target.value)} />
      <div className="row">
        <button className="primary" disabled={send.busy || !msg.trim()} onClick={() => send.run()}>{send.busy ? "Askingâ€¦" : "Ask"}</button>
        <button disabled={prev.busy || !msg.trim()} onClick={() => prev.run()}>Preview prompt</button>
      </div>
      {preview && <div className="card"><div className="muted">~{preview.tokens_in_est} input tokens, masked {preview.masked_count}</div><pre>{preview.prompt}</pre></div>}
      <span className="muted">revision {rev}</span>
    </>
  );
}

function Revisions({ cid, current, files }: { cid: string; current: number; files: string[] }) {
  const [a, setA] = useState(Math.max(1, current - 1));
  const [b, setB] = useState(current);
  const [name, setName] = useState(files.find((f) => f.endsWith("-test-cases.md")) ?? files[0] ?? "");
  const [diff, setDiff] = useState("");
  const go = useAction(async () => setDiff(await api(`/cycles/${cid}/diff?name=${encodeURIComponent(name)}&a=${a}&b=${b}`)));
  const revs = Array.from({ length: current }, (_, i) => i + 1);
  return (
    <>
      <div className="row">
        <select value={a} onChange={(e) => setA(+e.target.value)}>{revs.map((r) => <option key={r}>{r}</option>)}</select> to
        <select value={b} onChange={(e) => setB(+e.target.value)}>{revs.map((r) => <option key={r}>{r}</option>)}</select>
        <select value={name} onChange={(e) => setName(e.target.value)}>
          {files.map((f) => <option key={f}>{f}</option>)}</select>
        <button onClick={() => go.run()} disabled={go.busy}>Compare</button>
      </div>
      {diff && <pre>{diff}</pre>}
    </>
  );
}

export default function CyclePage() {
  const { id = "" } = useParams();
  const cycle = useApi<any>(`/cycles/${id}`, 3000);
  const c = cycle.data;
  const [stage, setStage] = useState<string>("");
  const [tab, setTab] = useState("output");
  const [view, setView] = useState<number | null>(null);
  const [events, setEvents] = useState<any[]>([]);
  const lastId = useRef(0);
  const toast = useToast();
  const rev = view ?? c?.revision ?? 1;
  const stageFiles: Record<string, string[]> = c?.stage_files ?? {};
  const allFiles = [...new Set(Object.values(stageFiles).flat())];

  useEffect(() => {
    setEvents([]); lastId.current = 0;
    const es = new EventSource(`/api/cycles/${id}/events/stream`);
    es.onmessage = (m) => {
      const e = JSON.parse(m.data);
      if (e.id <= lastId.current) return;
      lastId.current = e.id;
      setEvents((x) => [...x.slice(-400), e]);
      if (["stage_end", "hold", "completed", "error", "resume", "reopen", "stage_start"].includes(e.type)) cycle.reload();
    };
    return () => es.close();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [id]);

  const stop = useAction(async () => { await api(`/cycles/${id}/stop`, { method: "POST" }); toast("ok", "Stop requested. The current step finishes first."); cycle.reload(); });
  const resume = useAction(async () => { await api(`/cycles/${id}/resume`, { method: "POST" }); toast("ok", "Resumed"); cycle.reload(); });
  const [query, setQuery] = useState("");
  const reopen = useAction(async () => {
    await api(`/cycles/${id}/reopen`, { body: { stage: sel, query } });
    toast("ok", `Reopened from ${sel}`); setQuery(""); setView(null); cycle.reload();
  });
  const [rateCase, setRateCase] = useState("");
  const rate = useAction(async (r: number) => { await api("/ratings", { body: { cycle_id: id, revision: rev, case_id: rateCase.trim().toUpperCase(), rating: r } }); toast("ok", "Saved"); });

  if (!c) return <p className="muted">{cycle.error ?? "Loadingâ€¦"}</p>;
  const sel = stage || c.stage;
  return (
    <>
      <div className="row">
        <h2 style={{ margin: 0 }}>{c.ticket_id}</h2><Badge text={c.status} />
        <span className="muted">cycle {c.id}, revision {c.revision}, updated {when(c.updated_at)}</span>
        <span className="grow" />
        {(c.status === "RUNNING" || c.status === "WAITING_HUMAN") && (
          <button disabled={stop.busy || c.cancel_requested} onClick={() => stop.run()}>{c.cancel_requested ? "Stopping…" : "Stop"}</button>)}
        {(c.status === "FAILED" || c.status === "CANCELLED") && <button className="primary" disabled={resume.busy} onClick={() => resume.run()}>Resume from {c.stage}</button>}
        <a href={`/api/cycles/${id}/export?revision=${rev}`}><button>Download all (zip)</button></a>
      </div>
      {c.revision > 1 && (
        <div className="row" style={{ margin: "6px 0" }}>View revision:
          {Array.from({ length: c.revision }, (_, i) => i + 1).map((r) => (
            <button key={r} className={r === rev ? "primary" : ""} onClick={() => setView(r === c.revision ? null : r)}>{r}</button>))}</div>)}
      {c.error && (
        <div className="card error"><b>{c.error.code}</b>: {c.error.message} {c.error.retryable && <span className="muted">(retryable)</span>}</div>)}
      {c.status === "WAITING_HUMAN" && <h3>The cycle is on hold. Answer to continue.</h3>}
      {c.open_questions.map((q: any) => <QuestionCard key={q.id} q={q} onDone={cycle.reload} />)}

      <div className="stages">
        {c.stages.map((s: any) => (
          <div key={s.stage} className={`stage ${s.stage === sel ? "sel" : ""}`} onClick={() => setStage(s.stage)}>
            {s.stage}<Badge text={s.state} /></div>))}
      </div>
      <div className="card">
        <div className="row"><b>{sel}</b><span className="muted">{AGENTS[sel]}</span><span className="grow" />
          {LLM_STAGES.includes(sel) && <Preview cid={id} stage={sel} />}</div>
        <div className="tabs">
          {[["output", "Output"], ["ask", "Ask agent"], ["reopen", "Reopen"], ["events", "Events"], ["rev", "Revisions"]].map(([k, l]) => (
            <button key={k} className={tab === k ? "on" : ""} onClick={() => setTab(k)}>{l}</button>))}
        </div>
        {tab === "output" && (
          <>
            <OutputBrowser ticket={c.ticket_id} revision={rev === c.revision ? 0 : rev} focus={stageFiles[sel]} />
            {sel === "design" && (
              <div className="row" style={{ marginTop: 8 }}>Rate a case: <input placeholder="TC-001" value={rateCase} onChange={(e) => setRateCase(e.target.value)} style={{ width: 90 }} />
                <button disabled={!rateCase || rate.busy} onClick={() => rate.run(1)}>Good</button>
                <button disabled={!rateCase || rate.busy} onClick={() => rate.run(-1)}>Poor</button></div>)}
          </>)}
        {tab === "ask" && <Chat cid={id} stage={sel} rev={rev} />}
        {tab === "reopen" && (
          <>
            <p className="muted">Creates a new revision. Stages before <b>{sel}</b> are reused, <b>{sel}</b> and later run again with your
              request as a human decision. Earlier revisions stay available.</p>
            <textarea value={query} placeholder="What should change?" onChange={(e) => setQuery(e.target.value)} />
            <button className="primary" disabled={reopen.busy || !query.trim() || c.status === "RUNNING"} onClick={() => reopen.run()}>Reopen from {sel}</button>
          </>)}
        {tab === "events" && (
          <div className="log">{events.map((e) => (
            <div key={e.id} className={`e-${e.type}`}>{new Date(e.ts).toLocaleTimeString()} [{e.stage || "-"}{e.agent ? "/" + e.agent : ""}] {e.type}: {e.message}</div>))}
            {!events.length && <span className="muted">No events yet.</span>}</div>)}
        {tab === "rev" && (c.revision > 1 ? <Revisions cid={id} current={c.revision} files={allFiles} /> : <p className="muted">Only one revision so far.</p>)}
      </div>
    </>
  );
}
