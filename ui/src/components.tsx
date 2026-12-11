import React, { createContext, useContext, useState, ReactNode } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";

// ---- toast ----------------------------------------------------------------
type Toast = { id: number; kind: "error" | "ok"; text: string };
const ToastCtx = createContext<(kind: Toast["kind"], text: string) => void>(() => {});
export const useToast = () => useContext(ToastCtx);

export function ToastProvider({ children }: { children: ReactNode }) {
  const [items, setItems] = useState<Toast[]>([]);
  const push = (kind: Toast["kind"], text: string) => {
    const id = Date.now() + Math.random();
    setItems((i) => [...i, { id, kind, text }]);
    setTimeout(() => setItems((i) => i.filter((t) => t.id !== id)), kind === "error" ? 9000 : 3500);
  };
  return (
    <ToastCtx.Provider value={push}>
      {children}
      <div className="toasts">
        {items.map((t) => <div key={t.id} className={`toast ${t.kind}`}>{t.text}</div>)}
      </div>
    </ToastCtx.Provider>
  );
}

// ---- error boundary ---------------------------------------------------------------
export class ErrorBoundary extends React.Component<{ children: ReactNode; resetKey?: string }, { err: Error | null }> {
  state = { err: null as Error | null };
  componentDidUpdate(prev: { resetKey?: string }) {
    if (this.state.err && prev.resetKey !== this.props.resetKey) this.setState({ err: null });
  }
  static getDerivedStateFromError(err: Error) { return { err }; }
  render() {
    if (!this.state.err) return this.props.children;
    return (
      <div className="card error">
        <h3>Something went wrong in this view</h3>
        <p>{this.state.err.message}</p>
        <button onClick={() => this.setState({ err: null })}>Try again</button>
      </div>
    );
  }
}

// ---- small shared pieces ---------------------------------------------------------
export const Badge = ({ text }: { text: string }) => <span className={`badge b-${text.toLowerCase().replace(/[^a-z]/g, "")}`}>{text}</span>;

export const Md = ({ text }: { text: string }) => (
  <div className="md"><ReactMarkdown remarkPlugins={[remarkGfm]}>{text}</ReactMarkdown></div>
);

export const Loading = ({ on }: { on: boolean }) => (on ? <span className="muted"> loading…</span> : null);

export function Table({ cols, rows }: { cols: string[]; rows: (string | number | boolean | null | ReactNode)[][] }) {
  if (!rows.length) return <p className="muted">Nothing here yet.</p>;
  return (
    <table>
      <thead><tr>{cols.map((c) => <th key={c}>{c}</th>)}</tr></thead>
      <tbody>{rows.map((r, i) => <tr key={i}>{r.map((c, j) => <td key={j}>{typeof c === "boolean" ? (c ? "yes" : "no") : c}</td>)}</tr>)}</tbody>
    </table>
  );
}

export const when = (iso?: string | null) => (iso ? new Date(iso).toLocaleString() : "");
