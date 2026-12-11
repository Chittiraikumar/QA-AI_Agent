import { useState } from "react";
import { api } from "../api";
import { Badge, Table, useToast } from "../components";
import { useAction, useApi } from "../hooks";

function Inspector() {
  const tools = useApi<any>("/mcp/tools?server=tools-mcp", 0, [], true);
  const [name, setName] = useState("");
  const [args, setArgs] = useState("{}");
  const [result, setResult] = useState("");
  const list: any[] = tools.data?.tools ?? [];
  const cur = list.find((t) => t.name === name);
  const pick = (n: string) => {
    setName(n); setResult("");
    const props = list.find((t) => t.name === n)?.schema?.properties ?? {};
    const sample: Record<string, unknown> = {};
    for (const [k, v] of Object.entries<any>(props)) sample[k] = v.default ?? (v.type === "integer" ? 0 : v.type === "boolean" ? false : v.type === "array" ? [] : v.type === "object" ? {} : "");
    setArgs(JSON.stringify(sample, null, 2));
  };
  const call = useAction(async () => {
    let parsed: any;
    try { parsed = JSON.parse(args || "{}"); } catch { setResult("Arguments are not valid JSON"); return; }
    setResult(JSON.stringify(await api("/mcp/call", { body: { tool: name, args: parsed } }), null, 2));
  });
  return (
    <div className="card">
      <h3 style={{ marginTop: 0 }}>Inspector: custom MCP (mcp-tools)</h3>
      <p className="muted">These tools run the UI logic (outputs, delete, cleanup, Jira download, Requirement folder, Confluence sync). Tools that delete or sync refuse while a cycle is running.</p>
      {tools.error && <p className="muted">Not reachable: {tools.error}</p>}
      <div className="row" style={{ alignItems: "flex-start" }}>
        <div style={{ width: 280 }}>
          {list.map((t) => (
            <div key={t.name} className={`ob-ticket ${t.name === name ? "on" : ""}`} onClick={() => pick(t.name)}>
              <div><b>{t.name}</b><div className="muted" style={{ fontSize: 11 }}>{t.description.slice(0, 90)}</div></div>
            </div>))}
        </div>
        <div className="grow">
          {cur ? (
            <>
              <p>{cur.description}</p>
              <textarea value={args} onChange={(e) => setArgs(e.target.value)} style={{ fontFamily: "Consolas, monospace", minHeight: 110 }} />
              <button className="primary" disabled={call.busy} onClick={() => call.run()}>{call.busy ? "Calling…" : "Call tool"}</button>
              {result && <pre>{result}</pre>}
            </>) : <p className="muted">Select a tool.</p>}
        </div>
      </div>
    </div>
  );
}

export default function Mcp() {
  const st = useApi<any[]>("/mcp/status", 15000);
  const toast = useToast();
  const restart = useAction(async (name: string) => {
    const r = await api(`/mcp/${name}/restart`, { method: "POST" });
    toast(r.connected ? "ok" : "error", `${name}: ${r.connected ? "connected" : "still not connected"}${r.note ? ". " + r.note : ""}`);
    st.reload();
  });
  return (
    <>
      <h2>MCP and integration status</h2>
      <p className="muted">Status only. If something is not connected, Restart tries a reconnect. A container restart works only when
        <code> ALLOW_DOCKER_RESTART=true</code> and the Docker socket is mounted. Restart is refused while a cycle or a sync is running, so it cannot disturb them.</p>
      <Table cols={["Name", "Type", "State", "Read-only", "Detail", "Tools", ""]}
        rows={(st.data ?? []).map((m) => [m.name, m.kind, <Badge text={m.connected ? "connected" : "not connected"} />,
          m.read_only, m.detail, m.tools.length > 6 ? `${m.tools.length} tools` : m.tools.join(", "),
          !m.connected && <button disabled={restart.busy} onClick={() => restart.run(m.name)}>Restart</button>])} />
      <button onClick={() => st.reload()}>Check now</button>
      <div style={{ height: 16 }} />
      <Inspector />
    </>
  );
}
