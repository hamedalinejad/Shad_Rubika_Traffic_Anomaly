import { useState } from "react";
import {
  Activity,
  Database,
  Search,
  Server,
  Settings2,
} from "lucide-react";
import {
  BaselinePage,
  EvaluationsPage,
  RulesConfigPage,
  SeriesPage,
  SystemStatusPage,
} from "./PhaseDPages";
import "./App.css";

type NavId = "series" | "baseline" | "rules" | "evaluations" | "system-status";

const NAV: { id: NavId; label: string; icon: typeof Activity }[] = [
  { id: "series", label: "Series", icon: Activity },
  { id: "baseline", label: "Baseline", icon: Database },
  { id: "rules", label: "Rules", icon: Settings2 },
  { id: "evaluations", label: "Evaluations", icon: Search },
  { id: "system-status", label: "System Status", icon: Server },
];

export default function App() {
  const [nav, setNav] = useState<NavId>("series");

  return (
    <div className="app-shell phase-d-shell">
      <aside className="sidebar">
        <div className="sidebar-brand">
          <div className="sidebar-brand-copy">
            <strong>NOC Monitor</strong>
            <span>Series · Baseline · Rules · Eval · Status</span>
          </div>
        </div>
        <nav className="sidebar-nav">
          {NAV.map((item) => {
            const Icon = item.icon;
            const active = nav === item.id;
            return (
              <button
                key={item.id}
                type="button"
                className={active ? "nav-item active" : "nav-item"}
                onClick={() => setNav(item.id)}
              >
                <Icon size={16} />
                <span>{item.label}</span>
              </button>
            );
          })}
        </nav>
        <div className="sidebar-foot">
          <small>5 destinations · PHASE D</small>
        </div>
      </aside>
      <main className="main-panel" style={{ padding: 20, overflow: "auto" }}>
        {nav === "series" && <SeriesPage />}
        {nav === "baseline" && <BaselinePage />}
        {nav === "rules" && <RulesConfigPage />}
        {nav === "evaluations" && <EvaluationsPage />}
        {nav === "system-status" && <SystemStatusPage />}
      </main>
    </div>
  );
}
