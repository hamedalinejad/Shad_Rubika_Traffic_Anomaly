import { useEffect, useState } from "react";
import { fetchCollectorStatus, postShutdown } from "./api/client";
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
import { GraphHistoryImportPage } from "./GraphHistoryImportPage";
import { BaselineV4Page } from "./BaselineV4Page";
import { CollectorConfigPage, LiveCollectorPage } from "./LiveCollectorPage";
import { DCNDashboardPage, MciWanDashboardPage } from "./DCNDashboardPage";
import "./App.css";

type NavId = "series" | "live-collector" | "dcn-dashboard" | "mci-wan-dashboard" | "keyhan-dashboard" | "shad-rubika-dashboard" | "collector-config" | "baseline" | "rules" | "evaluations" | "system-status" | "history-collector" | "baseline-studio" | "graph-history-import" | "baseline-v4";

const NAV: { id: NavId; label: string; description: string; icon: typeof Activity }[] = [
  { id: "series", label: "Traffic series", description: "Live measurements and raw telemetry", icon: Activity },
  { id: "live-collector", label: "Live Collector", description: "Process heartbeat, enabled series and Bus telemetry", icon: Radio },
  { id: "collector-config", label: "Collector Configuration", description: "Enable or disable individual collection series", icon: Settings2 },
  { id: "dcn-dashboard", label: "DCN Dashboard", description: "All source Grafana DCN panels and live metric graphs", icon: Waves },
  { id: "mci-wan-dashboard", label: "MCI-WAN Dashboard", description: "All source Grafana MCI-WAN panels, DDoS and WAF metrics", icon: Waves },
  { id: "keyhan-dashboard", label: "Keyhan Dashboard", description: "Keyhan user metrics and all source panels", icon: Waves },
  { id: "shad-rubika-dashboard", label: "Shad Rubika Dashboard", description: "Unified Shad Rubika traffic, sessions and regional metrics", icon: Waves },
  { id: "baseline", label: "Baselines", description: "Reference versions and coverage", icon: Database },
  { id: "rules", label: "Rule studio", description: "Canonical detection configuration", icon: Settings2 },
  { id: "evaluations", label: "Evaluations", description: "Decision history and evidence", icon: Search },
  { id: "system-status", label: "System health", description: "Collector and series diagnostics", icon: Server },
  { id: "history-collector", label: "History collector", description: "Historical downloads, progress and run reports", icon: History },
  { id: "baseline-studio", label: "Baseline Studio", description: "Manual and automated Baseline creation", icon: Layers },
  { id: "graph-history-import", label: "Import History Data", description: "Fill missing graph history from CSV into V4 Hot/Cold storage", icon: Database },
  { id: "baseline-v4", label: "Build Baseline V4", description: "Initial Formula V4 baseline construction and versioned artifacts", icon: BrainCircuit },
];

const HERO_COPY: Record<NavId, { kicker: string; headline: string; accent: string; description: string; tags: string[]; mode: "wide" | "compact" | "immersive" }> = {
  series: { kicker: "SIGNAL EXPLORER · LIVE TELEMETRY", headline: "Every signal.", accent: "One clear picture.", description: "Inspect raw measurements, source timestamps and the exact two-minute collection grid.", tags: ["LIVE MEASUREMENTS", "SOURCE EVIDENCE", "TIME-GRID AWARE"], mode: "wide" },
  "live-collector": { kicker: "LIVE OPERATIONS · COLLECTOR INTELLIGENCE", headline: "Observe the pulse.", accent: "Detect the anomaly.", description: "A live view of collection workers, source freshness, storage health and operational events.", tags: ["LIVE HEARTBEAT", "SOURCE FRESHNESS", "FAULT AWARE"], mode: "immersive" },
  "collector-config": { kicker: "SIGNAL REGISTRY · CONTROL PLANE", headline: "Shape the signal.", accent: "Protect the pipeline.", description: "Control registered series and their collection behavior from one canonical registry.", tags: ["CANONICAL REGISTRY", "REVISION CONTROL", "PIPELINE CONFIG"], mode: "compact" },
  "dcn-dashboard": { kicker: "DCN · NETWORK OBSERVABILITY", headline: "Read the network.", accent: "Follow every movement.", description: "Explore DCN traffic, service activity and panel-level telemetry in one operational view.", tags: ["DCN TELEMETRY", "PANEL INTELLIGENCE", "LIVE SIGNALS"], mode: "wide" },
  "mci-wan-dashboard": { kicker: "MCI-WAN · EDGE OBSERVABILITY", headline: "See beyond the edge.", accent: "Understand the flow.", description: "Correlate WAN traffic, security signals and service behavior across the source panels.", tags: ["WAN TELEMETRY", "EDGE SIGNALS", "SECURITY CONTEXT"], mode: "wide" },
  "keyhan-dashboard": { kicker: "KEYHAN · USER INTELLIGENCE", headline: "Map the activity.", accent: "Understand the pattern.", description: "Track Keyhan user populations and regional activity from the original Grafana panels.", tags: ["USER SIGNALS", "REGIONAL VIEW", "SOURCE ALIGNED"], mode: "wide" },
  "shad-rubika-dashboard": { kicker: "SHAD / RUBIKA · TRAFFIC INTELLIGENCE", headline: "Connect the signals.", accent: "Reveal the pattern.", description: "A unified view of Shad and Rubika sessions, traffic and regional network behavior.", tags: ["SESSION INTELLIGENCE", "TRAFFIC SIGNALS", "UNIFIED VIEW"], mode: "immersive" },
  baseline: { kicker: "BASELINE INTELLIGENCE · REFERENCE MODEL", headline: "Know the normal.", accent: "Recognize the unusual.", description: "Inspect active reference versions, coverage and the evidence behind expected behavior.", tags: ["REFERENCE CONTEXT", "COVERAGE AWARE", "VERSIONED DATA"], mode: "compact" },
  rules: { kicker: "DETECTION ENGINE · RULE CONTROL", headline: "Define the boundary.", accent: "Detect the deviation.", description: "Tune detection logic, per-series policies and source availability alert thresholds.", tags: ["RULE-DRIVEN ANALYSIS", "PER-SERIES POLICY", "ALERT CONTROL"], mode: "immersive" },
  evaluations: { kicker: "DECISION INTELLIGENCE · EVIDENCE", headline: "From signal to decision.", accent: "Every result has evidence.", description: "Review evaluations alongside live source health, rule outcomes and traceable context.", tags: ["LIVE SOURCE HEALTH", "DECISION HISTORY", "TRACEABLE EVIDENCE"], mode: "wide" },
  "system-status": { kicker: "SYSTEM INTELLIGENCE · HEALTH", headline: "Know the system.", accent: "Before it goes silent.", description: "Inspect collector processes, storage dependencies and operational readiness.", tags: ["PROCESS HEALTH", "STORAGE HEALTH", "EARLY WARNING"], mode: "compact" },
  "history-collector": { kicker: "HISTORICAL INTELLIGENCE · DATA ACQUISITION", headline: "Recover the past.", accent: "Build the evidence.", description: "Select registered signals, define a historical window and preserve every collection with provenance.", tags: ["CUSTOM SERIES DOWNLOAD", "IMMUTABLE RUNS", "MANIFEST TRACKING"], mode: "wide" },
  "baseline-studio": { kicker: "BASELINE STUDIO · MODEL GENERATION", headline: "Learn the normal.", accent: "Version every baseline.", description: "Build validated baselines from a selected immutable history version or prepared history data.", tags: ["VERSION-SELECTED", "VALIDATION FIRST", "PROVENANCE LINKED"], mode: "immersive" },
  "graph-history-import": { kicker: "FORMULA V4 · HISTORY REPAIR", headline: "Fill the gaps.", accent: "Keep the raw truth.", description: "Import graph CSV data without overwriting existing timestamps and route it to Hot or Cold storage.", tags: ["GAP-FILL ONLY", "HOT / COLD ROUTING", "METADATA REFRESH"], mode: "wide" },
  "baseline-v4": { kicker: "FORMULA ENGINE · V4 WORKSPACE", headline: "Build a baseline.", accent: "That follows the signal.", description: "Build the initial slot-aligned Formula V4 baseline from stored raw history and save a versioned artifact.", tags: ["RAW HISTORY", "SLOT-ALIGNED", "VERSIONED ARTIFACT"], mode: "immersive" },
};

export default function App() {
  const [nav, setNav] = useState<NavId>("series");
  const [collectorSnapshot, setCollectorSnapshot] = useState<any>(null);
  const [booting, setBooting] = useState(true);
  const [collectorSnapshotError, setCollectorSnapshotError] = useState(false);
  const [shutdownPending, setShutdownPending] = useState(false);
  const [shutdownError, setShutdownError] = useState("");
  useEffect(() => {
    // Keep a single, deliberate startup sequence visible for at least ten seconds.
    const timer = window.setTimeout(() => setBooting(false), 10000);
    return () => window.clearTimeout(timer);
  }, []);
  useEffect(() => {
    let cancelled = false;
    let inFlight = false;
    const refresh = async () => {
      if (inFlight) return;
      inFlight = true;
      try {
        const snapshot = await fetchCollectorStatus();
        if (!cancelled) {
          setCollectorSnapshot(snapshot);
          setCollectorSnapshotError(false);
        }
      } catch {
        // Preserve the last known-good snapshot. The UI marks it stale rather
        // than replacing valid telemetry with empty counters during a blip.
        if (!cancelled) setCollectorSnapshotError(true);
      } finally { inFlight = false; }
    };
    void refresh();
    const timer = window.setInterval(() => void refresh(), 15000);
    return () => { cancelled = true; window.clearInterval(timer); };
  }, []);
  const active = NAV.find((item) => item.id === nav) ?? NAV[0];
  const requestShutdown = async () => {
    if (shutdownPending) return;
    const confirmed = window.confirm("Shut down TrafficWatch? Core, Collector and this Dashboard will be stopped. Run launch_all.bat to start them again.");
    if (!confirmed) return;
    setShutdownPending(true);
    setShutdownError("");
    try {
      await postShutdown();
      setShutdownError("Shutdown accepted. Services are stopping; this page will become unavailable.");
    } catch (reason) {
      setShutdownPending(false);
      setShutdownError(reason instanceof Error ? reason.message : "Shutdown request failed.");
    }
  };
  const ActiveIcon = active.icon;
  useEffect(() => {
    document.title = active.label + " | TrafficWatch";
  }, [active.label]);
  const collectorState = String(collectorSnapshot?.process_heartbeat?.status || "checking").toUpperCase();
  const collectorIndicatorState = collectorSnapshotError
    ? (collectorSnapshot ? "stale" : "unavailable")
    : !collectorSnapshot
      ? "checking"
      : collectorState === "RUNNING"
        ? "running"
        : ["DEGRADED", "STARTING", "STALE"].includes(collectorState)
          ? "degraded"
          : ["MISSING", "INVALID", "UNKNOWN"].includes(collectorState)
            ? "unavailable"
            : "stopped";
  const healthySeriesCount = collectorSnapshot
    ? (collectorSnapshot.series || []).filter((row: any) => row.enabled && row.status === "fresh").length
    : null;
  const attentionSeriesCount = collectorSnapshot
    ? (collectorSnapshot.series || []).filter((row: any) => row.enabled && ["error", "delayed", "never_seen", "unknown"].includes(String(row.status || "").toLowerCase())).length
    : null;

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
                aria-label={item.label}
                title={item.label}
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
            <span>SHAD / RUBIKA traffic</span>
          </div>
          <span className={"system-card-indicator system-card-indicator-" + collectorIndicatorState} role="img" aria-label={"Collector " + collectorIndicatorState} />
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
            <button type="button" className="topbar-shutdown" onClick={() => void requestShutdown()} disabled={shutdownPending} title="Stop Core, Collector and Dashboard"><span className="topbar-shutdown-icon">Ⅱ</span>{shutdownPending ? "STOPPING…" : "SHUT DOWN"}</button>
            <span className="topbar-divider" />
            <span className="topbar-mark">TW</span>
          </div>
        </header>

        <div className="page-content">
          {shutdownError && <div className="shutdown-feedback" role="status">{shutdownError}</div>}
          {nav !== "live-collector" && <section className={"intelligence-hero intelligence-hero-" + HERO_COPY[nav].mode + " intelligence-page-" + nav} aria-label="Network intelligence overview">
            <div className="intelligence-grid" aria-hidden="true" />
            <div className="intelligence-copy">
              <div className="intelligence-kicker"><Sparkles size={13} /> {HERO_COPY[nav].kicker}</div>
              <h2>{HERO_COPY[nav].headline}<br /><span>{HERO_COPY[nav].accent}</span></h2>
              <p>{HERO_COPY[nav].description}</p>
              <div className="intelligence-tags">{HERO_COPY[nav].tags.map((tag) => <span key={tag}><Waves size={13} /> {tag}</span>)}</div>
            </div>
            <div className="intelligence-orbit" aria-hidden="true"><span /><span /><span /><div className="orbit-core"><BrainCircuit size={30} /></div><i className="orbit-scan" /></div>
            <div className="intelligence-side">
              <div className="intelligence-side-label">ACTIVE WORKSPACE</div>
              <strong>{active.label}</strong>
              <span>{active.description}</span>
              <div className="intelligence-live-stats">
                <div><small>REGISTERED</small><b>{collectorSnapshot?.series?.length ?? "—"}</b></div>
                <div><small>HEALTHY</small><b>{healthySeriesCount ?? "—"}</b></div>
                <div><small>ATTENTION</small><b>{attentionSeriesCount ?? "—"}</b></div>
              </div>
              <div className="intelligence-side-line">
                <i className={collectorIndicatorState === "running" ? "is-connected" : collectorIndicatorState === "degraded" || collectorIndicatorState === "stale" ? "is-degraded" : "is-disconnected"} />
                {collectorIndicatorState === "stale"
                  ? "COLLECTOR · DATA STALE"
                  : collectorIndicatorState === "unavailable"
                    ? "COLLECTOR · UNAVAILABLE"
                    : collectorSnapshot
                      ? "COLLECTOR · " + collectorState
                      : "COLLECTOR · CHECKING"}
              </div>
            </div>
          </section>}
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
            {nav === "shad-rubika-dashboard" && <DCNDashboardPage dashboardType="shad-rubika" />}
            {nav === "baseline" && <BaselinePage />}
            {nav === "rules" && <RulesConfigPage />}
            {nav === "evaluations" && <EvaluationsPage />}
            {nav === "system-status" && <SystemStatusPage />}
            {nav === "history-collector" && <HistoryCollectorPage />}
            {nav === "baseline-studio" && <BaselineStudioPage />}
            {nav === "graph-history-import" && <GraphHistoryImportPage />}
            {nav === "baseline-v4" && <BaselineV4Page />}
          </div>

          <footer className="page-footer">
            <span>TRAFFICWATCH <i /> SHAD / RUBIKA</span>
            <span>OPERATIONAL INTERFACE · PHASE D</span>
          </footer>
        </div>
      </main>
      {booting && <div className="network-boot-screen" role="status" aria-live="polite">
        <div className="boot-grid" />
        <div className="boot-brand"><span className="boot-brand-mark"><BrainCircuit size={28} /></span><div><strong>NETWORK<span>INTELLIGENCE</span></strong><small>SHAD / RUBIKA OPERATIONS CORE</small></div></div>
        <div className="boot-visual"><div className="boot-orbit boot-orbit-a" /><div className="boot-orbit boot-orbit-b" /><div className="boot-orbit boot-orbit-c" /><div className="boot-core"><BrainCircuit size={42} /></div><div className="boot-crosshair" /></div>
        <div className="boot-copy"><span className="boot-kicker"><i /> INITIALIZING INTELLIGENCE WORKSPACE</span><h1>Reading the network.<br /><em>Preparing the signal.</em></h1><p>Synchronizing telemetry interfaces, operational context and detection surfaces.</p></div>
        <div className="boot-progress"><div className="boot-progress-track"><i /></div><div className="boot-progress-meta"><span>SECURE CONSOLE INITIALIZATION</span><strong>ESTABLISHING LIVE CONTEXT</strong></div></div>
        <div className="boot-footer"><span>SHAD / RUBIKA</span><span>LIVE TELEMETRY · RULE ENGINE · HISTORICAL CONTEXT</span></div>
      </div>}
    </div>
  );
}
