import { useState } from "react";
import { api } from "../api";
import { Badge, useToast } from "../components";
import { useAction, useApi } from "../hooks";
import { ollamaLabel, ollamaHint } from "../ollama";

const AGENTS = ["planner", "designer", "validator", "reviewer", "chat", "explorer"];


const CLEAN_OPTIONS: [string, string, string][] = [
  ["runs", "All tickets: cycles, questions, answers, chat, output folders created by this app", ""],
  ["jira_cache", "Cached Jira data", ""],
  ["llm_cache", "Saved LLM results (the next run will call the LLM again)", ""],
  ["usage_audit", "Usage and audit logs (cost history is lost)", ""],
  ["app_flows", "App knowledge (login and screen flows learned by Playwright)", ""],
  ["settings", "These settings (reset to defaults)", ""],
  ["requirement_files", "Requirement folder files (Confluence downloads AND files you placed by hand)", "danger"],
];

function MasterCleanup() {
  const [opts, setOpts] = useState<Record<string, boolean>>({ runs: true, jira_cache: true, llm_cache: true });
  const [plan, setPlan] = useState<any>(null);
  const [word, setWord] = useState("");
  const [reqWord, setReqWord] = useState("");
  const toast = useToast();
  const body = (dry: boolean) => ({ options: { ...opts, confirm_requirement: reqWord }, dry_run: dry, confirm: word });
  const preview = useAction(async () => setPlan((await api("/settings/master-cleanup", { body: body(true) })).would_delete));
  const run = useAction(async () => {
    await api("/settings/master-cleanup", { body: body(false) });
    toast("ok", "Cleanup done"); setPlan(null); setWord(""); setReqWord("");
  });
  const picked = Object.values(opts).some(Boolean);
  const reqOk = !opts.requirement_files || reqWord === "DELETE REQUIREMENT";
  return (
    <div className="card" style={{ borderColor: "#cf222e" }}>
      <b>Master cleanup</b>
      <p className="muted">Cleans everything you tick, for all tickets. It refuses while a cycle or a Confluence sync is running. To remove one ticket only,
        use Delete on the Tickets page.</p>
      {CLEAN_OPTIONS.map(([k, label, kind]) => (
        <label className="opt" key={k} style={kind ? { color: "#cf222e" } : undefined}>
          <input type="checkbox" checked={!!opts[k]} onChange={(e) => { setOpts({ ...opts, [k]: e.target.checked }); setPlan(null); }} /> {label}</label>))}
      {opts.requirement_files && (
        <p>Type <b>DELETE REQUIREMENT</b> to include the Requirement folder: <input value={reqWord} onChange={(e) => setReqWord(e.target.value)} /></p>)}
      <div className="row" style={{ marginTop: 8 }}>
        <button disabled={!picked || preview.busy} onClick={() => preview.run()}>Preview what will be deleted</button>
      </div>
      {plan && (
        <div className="card">
          <b>Would delete:</b>
          <ul>{Object.entries(plan).map(([k, v]) => <li key={k}>{k.replace(/_/g, " ")}: {String(v)}</li>)}</ul>
          <div className="row">Type <b>CLEAN</b> to confirm: <input value={word} onChange={(e) => setWord(e.target.value)} style={{ width: 110 }} />
            <button className="danger" disabled={word !== "CLEAN" || !reqOk || run.busy} onClick={() => run.run()}>{run.busy ? "Cleaning…" : "Clean now"}</button></div>
        </div>)}
    </div>
  );
}
export default function Settings() {
  const st = useApi<any>("/settings");
  const health = useApi<any>("/health", 15000);
  const toast = useToast();
  const save = useAction(async (key: string, value: unknown) => { await api(`/settings/${key}`, { method: "PUT", body: { value } }); st.reload(); toast("ok", "Saved"); });
  const s = st.data;
  if (!s) return <p className="muted">Loadingâ€¦</p>;
  const h = health.data;
  return (
    <>
      <h2>Settings and health</h2>
      <div className="card">
        <b>Health</b>
        <p>API <Badge text="ok" /> &nbsp; Database <Badge text={h?.db ? "ok" : "down"} /> &nbsp;
          Ollama <Badge text={h?.ollama ? ollamaLabel(h.ollama) : "…"} /></p>
        {h?.ollama?.connected && (
          <p className="muted" style={{ marginTop: 2 }}>
            URL: {h.ollama.base_url}<br />
            Models: {h.ollama.models?.length ? h.ollama.models.join(", ") : "(none pulled)"}
          </p>)}
        {h?.ollama && !h.ollama.connected && (
          <p className="muted" style={{ marginTop: 2, color: "#cf222e" }}>{ollamaHint(h.ollama)}</p>)}
        <p>Jira configured <Badge text={h?.jira_configured ? "yes" : "no"} /> &nbsp; Confluence configured <Badge text={h?.confluence_configured ? "yes" : "no"} /> &nbsp;
          Application URL configured <Badge text={h?.app_configured ? "yes" : "no"} /></p>
      </div>
      <div className="card">
        <b>Playwright exploration</b>
        <p><label><input type="checkbox" checked={s.explore_auto} onChange={(e) => save.run("explore_auto", e.target.checked)} /> Run exploration automatically (otherwise ask for approval each cycle)</label></p>
        <p>Allowed form actions: {["login", "search"].map((k) => (
          <label key={k} style={{ marginRight: 12 }}><input type="checkbox" checked={s.allowed_submits.includes(k)}
            onChange={(e) => save.run("allowed_submits", e.target.checked ? [...s.allowed_submits, k] : s.allowed_submits.filter((x: string) => x !== k))} /> {k}</label>))}</p>
      </div>
      <div className="card">
        <b>Validation</b>
        <p><label><input type="checkbox" checked={s.quality_judge} onChange={(e) => save.run("quality_judge", e.target.checked)} /> LLM quality judge on test cases (layer 3, batched)</label></p>
      </div>
      <div className="card">
        <b>Model per agent</b>
        <p className="muted">Empty = default model (OLLAMA_MODEL_DEFAULT). "light" = OLLAMA_MODEL_LIGHT from .env. Or type any model name, e.g. qwen2.5-coder.</p>
        {AGENTS.map((a) => (
          <p key={a} className="row"><span style={{ width: 90 }}>{a}</span>
            <input defaultValue={s.models[a]} onBlur={(e) => e.target.value !== s.models[a] && save.run("models", { ...s.models, [a]: e.target.value.trim() })} /></p>))}
      </div>
      <MasterCleanup />
    </>
  );
}
