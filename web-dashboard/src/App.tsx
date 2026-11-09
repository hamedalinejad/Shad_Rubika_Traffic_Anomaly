import { useState } from "react";
import {
  Activity,
  Database,
  Search,
  Server,
  Settings2,
  Gauge,
  Radio,
  History,
  Layers,
  BrainCircuit,
  Sparkles,
  ShieldCheck,
  Waves,
} from "lucide-react";
import {
  BaselinePage,
  EvaluationsPage,
  RulesConfigPage,
  SeriesPage,
  SystemStatusPage,
} from "./PhaseDPages";
import { HistoryCollectorPage } from "./HistoryCollectorPage";
import { BaselineStudioPage } from "./BaselineStudioPage";
import { CollectorConfigPage, LiveCollectorPage } from "./LiveCollectorPage";
import { DCNDashboardPage, MciWanDashboardPage } from "./DCNDashboardPage";
import "./App.css";

type NavId = "series" | "live-collector" | "dcn-dashboard" | "mci-wan-dashboard" | "keyhan-dashboard" | "shad-dashboard" | "rubika-dashboard" | "collector-config" | "baseline" | "rules" | "evaluations" | "system-status" | "history-collector" | "baseline-studio";

const NAV: { id: NavId; label: string; description: string; icon: typeof Activity }[] = [
  { id: "series", label: "Traffic series", description: "Live measurements and raw telemetry", icon: Activity },
  { id: "live-collector", label: "Live Collector", description: "Process heartbeat, enabled series and Bus telemetry", icon: Radio },
  { id: "collector-config", label: "Collector Configuration", description: "Enable or disable individual collection series", icon: Settings2 },
  { id: "dcn-dashboard", label: "DCN Dashboard", description: "All source Grafana DCN panels and live metric graphs", icon: Waves },
  { id: "mci-wan-dashboard", label: "MCI-WAN Dashboard", description: "All source Grafana MCI-WAN panels, DDoS and WAF metrics", icon: Waves },
  { id: "keyhan-dashboard", label: "Keyhan Dashboard", description: "Keyhan user metrics and all source panels", icon: Waves },
  { id: "shad-dashboard", label: "Shad Dashboard", description: "Shad traffic and session source panels", icon: Waves },
  { id: "rubika-dashboard", label: "Rubika Dashboard", description: "Complete Rubika source dashboard and metrics", icon: Waves },
  { id: "baseline", label: "Baselines", description: "Reference versions and coverage", icon: Database },
  { id: "rules", label: "Rule studio", description: "Canonical detection configuration", icon: Settings2 },
  { id: "evaluations", label: "Evaluations", description: "Decision history and evidence", icon: Search },
  { id: "system-status", label: "System health", description: "Collector and series diagnostics", icon: Server },
  { id: "history-collector", label: "History collector", description: "Historical downloads, progress and run reports", icon: History },
  { id: "baseline-studio", label: "Baseline Studio", description: "Manual and automated Baseline creation", icon: Layers },
];

export default function App() {
  const [nav, setNav] = useState<NavId>("series");
  const active = NAV.find((item) => item.id === nav) ?? NAV[0];
  const ActiveIcon = active.icon;

  return (
    <div className="app-shell phase-d-shell">
      <aside className="sidebar">
        <div className="sidebar-brand">
          <div className="brand-mark"><Activity size={22} strokeWidth={2.4} /></div>
          <div className="sidebar-brand-copy">
            <strong>TRAFFIC<span>WATCH</span></strong>
            <small>NETWORK OPERATIONS CENTER</small>
          </div>
        </div>

        <div className="sidebar-section-label">WORKSPACE</div>
        <nav className="sidebar-nav" aria-label="Dashboard sections">
          {NAV.map((item, index) => {
            const Icon = item.icon;
            const selected = nav === item.id;
            return (
              <button
                key={item.id}
                type="button"
                className={selected ? "nav-item active" : "nav-item"}
                onClick={() => setNav(item.id)}
                aria-current={selected ? "page" : undefined}
              >
                <span className="nav-icon"><Icon size={18} strokeWidth={1.9} /></span>
                <span className="nav-copy">
                  <strong>{item.label}</strong>
                  <small>{item.description}</small>
                </span>
                <span className="nav-index">0{index + 1}</span>
              </button>
            );
          })}
        </nav>

        <div className="sidebar-spacer" />
        <div className="sidebar-system-card">
          <div className="system-card-icon"><Radio size={17} /></div>
          <div>
            <strong>Operations workspace</strong>
            <span>SHAD + RUBIKA traffic</span>
          </div>
          <span className="system-card-indicator" aria-hidden="true" />
        </div>
        <div className="sidebar-foot">
          <span>TRAFFICWATCH</span>
          <span>PHASE D · CONTROL PLANE</span>
        </div>
      </aside>

      <main className="main-panel">
        <header className="topbar">
          <div className="breadcrumb">
            <span>CONTROL ROOM</span>
            <span className="breadcrumb-separator">/</span>
            <strong>{active.label.toUpperCase()}</strong>
          </div>
          <div className="topbar-right">
            <span className="topbar-product"><Gauge size={15} /> NETWORK INTELLIGENCE</span>
            <span className="topbar-divider" />
            <span className="topbar-mark">TW</span>
          </div>
        </header>

        <div className="page-content">
          <section className="intelligence-hero" aria-label="Network intelligence overview">
            <div className="intelligence-grid" aria-hidden="true" />
            <div className="intelligence-copy">
              <div className="intelligence-kicker"><Sparkles size={13} /> NETWORK INTELLIGENCE · SHAD / RUBIKA</div>
              <h2>See the network.<br /><span>Understand the signal.</span></h2>
              <p>A unified operations intelligence workspace for live telemetry, rule evaluations, historical evidence and baseline context.</p>
              <div className="intelligence-tags"><span><Waves size={13} /> TELEMETRY AWARE</span><span><ShieldCheck size={13} /> RULE-DRIVEN ANALYSIS</span><span><BrainCircuit size={13} /> INTELLIGENCE CONSOLE</span></div>
            </div>
            <div className="intelligence-orbit" aria-hidden="true"><span /><span /><span /><div className="orbit-core"><BrainCircuit size={30} /></div></div>
            <div className="intelligence-side">
              <div className="intelligence-side-label">ACTIVE WORKSPACE</div>
              <strong>{active.label}</strong>
              <span>{active.description}</span>
              <div className="intelligence-side-line"><i /> CONTROL PLANE · PHASE D</div>
            </div>
          </section>
          <section className="page-heading">
            <div className="page-heading-icon"><ActiveIcon size={22} /></div>
            <div className="page-heading-copy">
              <div className="eyebrow">SHAD / RUBIKA · TRAFFIC OPERATIONS</div>
              <h1>{active.label}</h1>
              <p>{active.description}</p>
            </div>
            <div className="page-heading-meta">
              <span className="meta-label">CONSOLE</span>
              <strong>PHASE D</strong>
            </div>
          </section>

          <div className="page-view" key={nav}>
            {nav === "series" && <SeriesPage />}
            {nav === "live-collector" && <LiveCollectorPage />}
            {nav === "collector-config" && <CollectorConfigPage />}
            {nav === "dcn-dashboard" && <DCNDashboardPage />}
            {nav === "mci-wan-dashboard" && <MciWanDashboardPage />}
            {nav === "keyhan-dashboard" && <DCNDashboardPage dashboardType="keyhan-users" />}
            {nav === "shad-dashboard" && <DCNDashboardPage dashboardType="shad" />}
            {nav === "rubika-dashboard" && <DCNDashboardPage dashboardType="rubika" />}
            {nav === "baseline" && <BaselinePage />}
            {nav === "rules" && <RulesConfigPage />}
            {nav === "evaluations" && <EvaluationsPage />}
            {nav === "system-status" && <SystemStatusPage />}
            {nav === "history-collector" && <HistoryCollectorPage />}
            {nav === "baseline-studio" && <BaselineStudioPage />}
          </div>

          <footer className="page-footer">
            <span>TRAFFICWATCH <i /> SHAD + RUBIKA</span>
            <span>OPERATIONAL INTERFACE · PHASE D</span>
          </footer>
        </div>
      </main>
    </div>
  );
}
