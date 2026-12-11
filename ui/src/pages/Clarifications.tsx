import { useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../api";
import { Badge, useToast } from "../components";
import { useAction, useApi } from "../hooks";

export function QuestionCard({ q, onDone }: { q: any; onDone: () => void }) {
  const [text, setText] = useState("");
  const toast = useToast();
  const send = useAction(async (answer: string) => {
    await api(`/questions/${q.id}/answer`, { body: { answer } });
    toast("ok", `${q.key} answered`);
    onDone();
  });
  return (
    <div className="card q">
      <div className="row"><b>{q.key}</b><Badge text={q.status} /><span className="muted">stage {q.stage}, raised by {q.raised_by},
        suggested answerer: {q.role}{q.kind !== "clarify" ? `, ${q.kind}` : ""}</span></div>
      <p>{q.text}</p>
      {q.why && <p className="muted">Why: {q.why}</p>}
      {q.status === "OPEN" ? (
        <>
          {q.options.map((o: string) => (
            <label className="opt" key={o}><input type="radio" name={`o${q.id}`} onChange={() => setText(o)} checked={text === o} /> {o}
              {o === q.default && <span className="muted"> (proposed default)</span>}</label>))}
          <div className="row" style={{ marginTop: 6 }}>
            <input className="grow" placeholder="Or write an answer" value={text} onChange={(e) => setText(e.target.value)} />
            <button disabled={send.busy || !text.trim()} className="primary" onClick={() => send.run(text)}>Answer</button>
            {q.default && <button disabled={send.busy} onClick={() => send.run(q.default)}>Accept default</button>}
          </div>
        </>
      ) : <p><b>Answer:</b> {q.answer} <span className="muted">by {q.answered_by}</span></p>}
    </div>
  );
}

export default function Clarifications() {
  const [status, setStatus] = useState("OPEN");
  const qs = useApi<any[]>(`/questions?status=${status}`, 6000, [status]);
  return (
    <>
      <h2>Clarifications</h2>
      <p className="muted">Cycles hold at the stage that asked until every question below is answered. Answers are saved as
        decisions and never asked again for the same ticket. Files are also written to <code>clarifications/</code> in the output folder.</p>
      <div className="row" style={{ marginBottom: 10 }}>
        <select value={status} onChange={(e) => setStatus(e.target.value)}><option>OPEN</option><option>ANSWERED</option></select>
      </div>
      {(qs.data ?? []).map((q) => (
        <div key={q.id}><div className="muted">Cycle <Link to={`/cycles/${q.cycle_id}`}>{q.ticket_id}</Link></div>
          <QuestionCard q={q} onDone={qs.reload} /></div>))}
      {qs.data?.length === 0 && <p className="muted">No {status.toLowerCase()} questions.</p>}
    </>
  );
}
