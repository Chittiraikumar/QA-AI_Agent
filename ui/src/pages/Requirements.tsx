import { useEffect, useRef, useState } from "react";
import { api } from "../api";
import { Badge, Md, Table, useToast, when } from "../components";
import { useAction, useApi } from "../hooks";

/** Requirement folder and the manual Confluence sync (same panel idea as the test-dashboard: progress bar, counters, live log). */
export default function Requirements() {
  const st = useApi<any>("/requirements/status", 10000);
  const [q, setQ] = useState("");
  const [hits, setHits] = useState<any[] | null>(null);
  const [doc, setDoc] = useState<any>(null);
  const [chosen, setChosen] = useState<string[]>([]);
  const [sync, setSync] = useState<any>(null);
  const [log, setLog] = useState<any[]>([]);
  const next = useRef(0);
  const [elapsed, setElapsed] = useState(0);
  const toast = useToast();
  const running = !!sync?.running;

  // poll sync progress: fast while running, once on load
  useEffect(() => {
    let alive = true;
    const tick = async () => {
      try {
        const s = await api<any>(`/requirements/sync/status?since=${next.current}`, { silent: true });
        if (!alive) return;
        if (s.log.length) setLog((l) => [...l, ...s.log].slice(-400));
        next.current = s.next;
        setSync(s);
        if (s.running && s.started_at) setElapsed(Math.max(0, Math.round((Date.now() - new Date(s.started_at).getTime()) / 1000)));
      } catch { /* MCP down: the status card shows it */ }
    };
    tick();
    const t = setInterval(tick, running ? 1000 : 5000);
    return () => { alive = false; clearInterval(t); };
  }, [running]);
  useEffect(() => { if (!running && sync) st.reload(); /* eslint-disable-next-line */ }, [running]);

  const start = useAction(async () => {
    setLog([]); next.current = 0;
    await api("/requirements/sync/start", { body: { only: chosen } });
    toast("ok", "Sync started");
  });
  const stop = useAction(async () => { await api("/requirements/sync/stop", { method: "POST" }); });
  const prune = useAction(async () => {
    const r = await api("/requirements/sync/prune", { method: "POST" });
    toast("ok", `Removed ${r.deleted_files} file(s)`); st.reload();
  });
  const search = useAction(async () => setHits((await api(`/requirements/search?q=${encodeURIComponent(q)}&k=8`)).items));
  const open = useAction(async (path: string) => setDoc(await api(`/requirements/file?path=${encodeURIComponent(path)}`)));

  const d = st.data;
  const f = d?.freshness;
  const pct = sync?.total ? Math.min(100, Math.round((sync.current / sync.total) * 100)) : 0;
  const mins = Math.floor(elapsed / 60);
  const orphans: string[] = sync?.orphans ?? [];
  return (
    <>
      <h2>Requirements and Confluence sync</h2>
      <p className="muted">Agents read the <code>Requirement</code> folder. It is filled by the sync below or by files you place there yourself.
        The sync is manual and optional. Before a cycle uses files older than {f?.max_age_hours ?? 24} hours, it asks you first.</p>
      {d && (
        <div className="card">
          <div className="row">
            <b>{f.file_count} files</b>
            <Badge text={f.empty ? "empty" : f.stale ? "stale" : "fresh"} />
            <span className="muted">newest file or sync {f.age_hours ?? "?"} h ago · last sync {f.last_sync_at ? when(f.last_sync_at) : "never"}</span>
            <span className="grow" />
            <span className="muted">{d.requirement_dir}</span>
          </div>
          <div className="row" style={{ marginTop: 6 }}>{d.folders.map((x: any) => <span key={x.folder} className="badge">{x.folder}: {x.files}</span>)}</div>
        </div>)}

      <div className="card">
        <div className="row">
          <b>Sync from Confluence</b><span className="grow" />
          <button className="primary" disabled={running || start.busy || !d?.sync_configured} onClick={() => start.run()}>
            {running ? "Syncing…" : chosen.length ? `Sync ${chosen.length} root(s)` : "Sync now"}</button>
          {running && <button disabled={stop.busy} onClick={() => stop.run()}>Stop</button>}
        </div>
        {!d?.sync_configured && <p className="muted">Sync is not configured: set SYNC_ROOTS and the Confluence credentials in .env.</p>}
        <Table cols={["", "Folder", "Root page ID", "Skip titles"]}
          rows={(d?.roots ?? []).map((r: any) => [
            <input type="checkbox" disabled={running} checked={chosen.includes(r.folder)}
              onChange={(e) => setChosen(e.target.checked ? [...chosen, r.folder] : chosen.filter((x) => x !== r.folder))} />,
            r.folder, r.id, (r.skip ?? []).join(", ") || "-"])} />
        <p className="muted">Pages whose title contains "credential" are never downloaded. Leave all boxes empty to sync every root.</p>
        {(running || (sync && sync.phase !== "idle" && sync.total > 0)) && (
          <div style={{ marginTop: 8 }}>
            <div className="bar"><div className="bar-fill" style={{ width: `${pct}%` }} /></div>
            <div className="row">
              <b>{running ? (sync.phase === "discovering" ? "Discovering…" : "Syncing") : sync?.last_result?.result === "ok" ? "Sync complete" : "Finished"}</b>
              <span>{pct}%</span>
              <span>{sync.current}/{sync.total}</span>
              <span>NEW:{sync.new} UPD:{sync.upd} SKIP:{sync.skip}{sync.err ? ` ERR:${sync.err}` : ""}</span>
              {running && <span className="muted">{mins > 0 ? `${mins}m ` : ""}{elapsed % 60}s</span>}
              {sync.root && running && <span className="muted">{sync.root}</span>}
            </div>
          </div>)}
        {log.length > 0 && (
          <div className="log" style={{ marginTop: 8 }}>
            {log.map((l, i) => <div key={i} className={l.type === "stderr" ? "e-error" : ""}>{l.text}</div>)}
          </div>)}
        {orphans.length > 0 && !running && (
          <div className="card q" style={{ marginTop: 8 }}>
            <b>{orphans.length} synced file(s) no longer exist in Confluence</b>
            <ul>{orphans.slice(0, 10).map((o) => <li key={o}>{o}</li>)}</ul>
            <button className="danger" disabled={prune.busy}
              onClick={() => window.confirm(`Delete ${orphans.length} file(s) that were synced from Confluence and no longer exist there?\nFiles you placed by hand are never touched.`) && prune.run()}>
              Prune these files</button>
          </div>)}
      </div>

      <div className="card">
        <b>Search the Requirement folder</b>
        <div className="row" style={{ margin: "6px 0" }}>
          <input className="grow" placeholder="Words to look for" value={q} onChange={(e) => setQ(e.target.value)}
                 onKeyDown={(e) => e.key === "Enter" && q.trim() && search.run()} />
          <button disabled={!q.trim() || search.busy} onClick={() => search.run()}>Search</button>
        </div>
        {hits && <Table cols={["Title", "File", "Version", "Score", ""]}
          rows={hits.map((h) => [h.title, h.path, h.version, h.score, <button onClick={() => open.run(h.path)}>View</button>])} />}
        {doc && <><h3>{doc.title} <span className="muted">{doc.path}</span></h3><Md text={doc.text} /></>}
      </div>
    </>
  );
}
