import { useEffect } from "react";
import { NavLink, Route, Routes, useLocation } from "react-router-dom";
import { setErrorHandler } from "./api";
import { Badge, ErrorBoundary, useToast } from "./components";
import { useApi } from "./hooks";
import { kiroHint, kiroLabel } from "./kiro";
import Tickets from "./pages/Tickets";
import CyclePage from "./pages/Cycle";
import Clarifications from "./pages/Clarifications";
import Output from "./pages/Output";
import Requirements from "./pages/Requirements";
import Jira from "./pages/Jira";
import Mcp from "./pages/Mcp";
import Memory from "./pages/Memory";
import AppKnowledge from "./pages/AppKnowledge";
import Usage from "./pages/Usage";
import Audit from "./pages/Audit";
import Settings from "./pages/Settings";

const links: [string, string][] = [
  ["/", "Tickets"], ["/output", "Output"], ["/clarifications", "Clarifications"],
  ["/requirements", "Requirements and sync"], ["/jira", "Jira cache"],
  ["/mcp", "MCP status"], ["/memory", "Memory"], ["/app-knowledge", "App knowledge"],
  ["/usage", "Usage"], ["/audit", "Audit log"], ["/settings", "Settings"],
];

export default function App() {
  const loc = useLocation();
  const toast = useToast();
  useEffect(() => { setErrorHandler((e) => toast("error", `${e.code}: ${e.message}`)); }, [toast]);
  const health = useApi<any>("/health", 15000);
  const kiro = health.data?.kiro;
  const open = useApi<any[]>("/questions?status=OPEN", 8000);
  return (
    <div className="layout">
      <nav>
        <h1>Test Design Agents</h1>
        {links.map(([to, label]) => (
          <NavLink key={to} to={to} end={to === "/"} className={({ isActive }) => (isActive ? "active" : "")}>
            {label}{to === "/clarifications" && open.data?.length ? ` (${open.data.length})` : ""}
          </NavLink>
        ))}
        <div className="sub">Status</div>
        <div style={{ padding: "4px 14px", fontSize: 12 }}>
          Kiro: {kiro ? <Badge text={kiroLabel(kiro)} /> : "â€¦"}<br />
          DB: {health.data ? <Badge text={health.data.db ? "ok" : "down"} /> : "â€¦"}
          {kiro && !kiro.logged_in && <div className="muted" style={{ marginTop: 4 }}>{kiroHint(kiro)}</div>}
        </div>
      </nav>
      <main>
        <ErrorBoundary resetKey={loc.pathname}>
          <Routes>
            <Route path="/" element={<Tickets />} />
            <Route path="/cycles/:id" element={<CyclePage />} />
            <Route path="/clarifications" element={<Clarifications />} />
            <Route path="/output" element={<Output />} />
            <Route path="/requirements" element={<Requirements />} />
            <Route path="/jira" element={<Jira />} />
            <Route path="/mcp" element={<Mcp />} />
            <Route path="/memory" element={<Memory />} />
            <Route path="/app-knowledge" element={<AppKnowledge />} />
            <Route path="/usage" element={<Usage />} />
            <Route path="/audit" element={<Audit />} />
            <Route path="/settings" element={<Settings />} />
          </Routes>
        </ErrorBoundary>
      </main>
    </div>
  );
}
