import { Badge, Table, when } from "../components";
import { useApi } from "../hooks";

export default function AppKnowledge() {
  const flows = useApi<any[]>("/app-knowledge", 20000);
  const rows = flows.data ?? [];
  const map = rows.find((f) => f.name === "_map");
  return (
    <>
      <h2>App knowledge</h2>
      <p className="muted">Flows the App Explorer learned (login, search…). Stored steps replay without the LLM. A flow that fails is marked STALE and rediscovered.
        Credentials are never stored, only the placeholders APP_USERNAME and APP_PASSWORD.</p>
      <Table cols={["App", "Flow", "Status", "Steps", "Revision", "Last verified"]}
        rows={rows.filter((f) => f.name !== "_map").map((f) => [f.app, `FLOW-${f.name}`, <Badge text={f.status} />, f.steps, f.revision, when(f.last_verified)])} />
      <h3>Known screens</h3>
      {map?.screens.length ? map.screens.map((s: any) => (
        <div className="card" key={s.name}><b>{s.name}</b> <span className="muted">{s.target}</span>
          <ul>{s.elements.slice(0, 40).map((e: string, i: number) => <li key={i}>{e}</li>)}</ul></div>)) : <p className="muted">No screens observed yet.</p>}
    </>
  );
}
