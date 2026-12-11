import { useEffect, useMemo, useState } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { useToast } from "./components";
import { useApi } from "./hooks";

const IMG = /\.(png|jpg|jpeg|gif|webp)$/i;

/** Resolve a path written in a Markdown file (relative to that file) to a path inside the ticket folder. */
function resolvePath(current: string, rel: string): string {
  const parts = [...current.split("/").slice(0, -1), ...rel.replace(/\\/g, "/").split("/")];
  const out: string[] = [];
  for (const p of parts) { if (p === "..") out.pop(); else if (p && p !== ".") out.push(p); }
  return out.join("/");
}

function plain(md: string) {
  return md.replace(/^#{1,6}\s+/gm, "").replace(/\*\*\*([^*]+)\*\*\*/g, "$1").replace(/\*\*([^*]+)\*\*/g, "$1").replace(/\*([^*]+)\*/g, "$1")
    .replace(/`([^`]+)`/g, "$1").replace(/!\[[^\]]*\]\([^)]+\)/g, "").replace(/\[([^\]]+)\]\([^)]+\)/g, "$1");
}

type Group = { label: string; icon: string; files: string[] };

function groupFiles(files: string[]): Group[] {
  const root = files.filter((f) => !f.includes("/"));
  const groups: Group[] = [];
  const docs = root.filter((f) => !IMG.test(f));
  const imgs = root.filter((f) => IMG.test(f));
  if (docs.length) groups.push({ label: "Documents", icon: "📄", files: docs });
  if (imgs.length) groups.push({ label: "Images", icon: "🖼", files: imgs });
  const dirs = [...new Set(files.filter((f) => f.includes("/")).map((f) => f.split("/")[0]))].sort();
  for (const d of dirs) {
    const inDir = files.filter((f) => f.startsWith(d + "/"));
    const docsIn = inDir.filter((f) => !IMG.test(f));
    const imgsIn = inDir.filter((f) => IMG.test(f));
    if (docsIn.length) groups.push({ label: d, icon: "📁", files: docsIn });
    if (imgsIn.length) groups.push({ label: `${d} / Images`, icon: "🖼", files: imgsIn });
  }
  return groups;
}

/** Same layout as the test-dashboard Output page: collapsible file tree, Markdown viewer, copy buttons. */
export default function OutputBrowser({ ticket, revision, focus }: { ticket: string; revision?: number; focus?: string[] }) {
  const [rev, setRev] = useState(0);
  const [file, setFile] = useState("");
  const [collapsed, setCollapsed] = useState(false);
  const [open, setOpen] = useState<Record<string, boolean>>({ Documents: true });
  const toast = useToast();
  const list = useApi<{ files: string[]; revisions: number[] }>(`/output/${ticket}/files?revision=${rev}`, 5000, [ticket, rev], true);
  const files = list.data?.files ?? [];
  const groups = useMemo(() => groupFiles(files), [files.join("|")]);
  const isImg = IMG.test(file);
  const text = useApi<string>(file && !isImg ? `/output/${ticket}/file?file=${encodeURIComponent(file)}&revision=${rev}` : null, 0, [file, rev, ticket], true);
  const raw = (text.data ?? "").replace(/^---[\s\S]*?---\n/, "");

  useEffect(() => { setFile(""); setRev(0); }, [ticket]);
  useEffect(() => {
    if (!files.length) return;
    const wanted = (focus ?? []).find((f) => files.includes(f));
    if (wanted) setFile(wanted);
    else if (!file || !files.includes(file)) setFile(files.find((f) => f.endsWith(".md")) ?? files[0]);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [files.join("|"), (focus ?? []).join("|")]);

  const url = (rel: string) => `/api/output-file?ticket=${encodeURIComponent(ticket)}&file=${encodeURIComponent(rel)}&revision=${rev}`;
  const copy = (value: string) => navigator.clipboard.writeText(value).then(() => toast("ok", "Copied"), () => toast("error", "Copy failed"));
  const copySel = () => { const s = window.getSelection()?.toString() ?? ""; s ? copy(s) : toast("error", "Select some text first"); };

  if (list.error && !files.length) return <p className="muted">No files yet for {ticket}.</p>;
  return (
    <div className="ob">
      {!collapsed && (
        <div className="ob-tree">
          <div className="row" style={{ justifyContent: "space-between" }}>
            <b>Files</b>
            <button title="Collapse" onClick={() => setCollapsed(true)}>‹</button>
          </div>
          {(list.data?.revisions.length ?? 0) > 0 && (
            <select value={rev} onChange={(e) => { setRev(+e.target.value); setFile(""); }} style={{ width: "100%", margin: "6px 0" }}>
              <option value={0}>Current</option>
              {list.data!.revisions.map((r) => <option key={r} value={r}>Revision {r}</option>)}
            </select>)}
          {groups.map((g) => (
            <div key={g.label}>
              <div className="ob-hdr" onClick={() => setOpen({ ...open, [g.label]: !open[g.label] })}>
                {open[g.label] ? "▾" : "▸"} {g.icon} {g.label} <span className="muted">{g.files.length}</span>
              </div>
              {open[g.label] && g.files.map((f) => (
                <button key={f} className={`ob-file ${f === file ? "on" : ""}`} title={f} onClick={() => setFile(f)}>
                  {f.split("/").pop()}
                </button>))}
            </div>))}
          {!groups.length && <p className="muted">(empty)</p>}
        </div>)}
      {collapsed && <button className="ob-expand" onClick={() => setCollapsed(false)} title="Expand file tree">›</button>}
      <div className="ob-view">
        {file && !isImg && (
          <div className="row" style={{ marginBottom: 6 }}>
            <span className="muted">Copy:</span>
            <button onClick={() => copy(raw)}>Entire file (MD)</button>
            <button onClick={() => copy(plain(raw))}>Entire file (text)</button>
            <button onClick={copySel}>Selection only</button>
            <a href={url(file)} target="_blank" rel="noreferrer"><button>Open raw</button></a>
          </div>)}
        {isImg && <img src={url(file)} alt={file} style={{ maxWidth: "100%", maxHeight: "75vh", objectFit: "contain" }} />}
        {!isImg && file && (
          <div className="md">
            <ReactMarkdown remarkPlugins={[remarkGfm]} components={{
              img: ({ src = "", alt }) => <img src={/^https?:/.test(src) ? src : url(resolvePath(file, decodeURIComponent(src)))} alt={alt}
                style={{ maxWidth: "100%", maxHeight: 400, objectFit: "contain" }} />,
              a: ({ href = "", children }) => /^(https?:|mailto:|#)/.test(href)
                ? <a href={href} target="_blank" rel="noopener noreferrer">{children}</a>
                : <a href={url(resolvePath(file, decodeURIComponent(href)))} target="_blank" rel="noreferrer">{children}</a>,
            }}>{raw}</ReactMarkdown>
          </div>)}
        {!file && <p className="muted">Select a file to view its contents.</p>}
      </div>
    </div>
  );
}
