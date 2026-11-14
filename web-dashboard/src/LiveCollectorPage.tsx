import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Activity, AlertTriangle, Check, CheckCircle2, Clock3, Database, RefreshCw, Save, Search, Server, Sparkles, Radio, Zap, Wifi, CircleDot, ArrowUpRight } from "lucide-react";
import { errorMessage, fetchCollectorStatus, fetchCollectorConfig, postCollectorConfig } from "./api/client";

type StatusPayload = {
  overall_state?: string;
  generated_at_utc?: string;
  state_explanation?: string;
  process_heartbeat?: any;
  summary?: Record<string, any>;
  stores?: Record<string, any>;
  series?: any[];
  recent_events?: any[];
};

function tone(status: unknown): string {
  const value = String(status || "").toLowerCase().trim();
  const tokens = value.split(/[\s:_-]+/).filter(Boolean);
  if (["active", "running", "fresh", "success"].includes(value)) return "#07875f";
  if (["delayed", "starting", "degraded", "warning", "warn"].includes(value) || tokens.some((token) => ["delayed", "warning", "warn", "degraded"].includes(token))) return "#b45309";
  if (["stale", "stale error", "stale_error", "error", "critical", "unavailable", "stopped", "failed", "future", "unknown", "missing", "invalid"].includes(value) || tokens.some((token) => ["stale", "error", "critical", "unavailable", "stopped", "failed", "future", "unknown", "missing", "invalid"].includes(token))) return "#dc2626";
  return "#6b8298";
}

function LiveMetric({ label, value, hint, icon: Icon }: { label: string; value: string | number; hint?: string; icon: typeof Activity }) {
  return (
    <div className="phase-d-panel" style={{ margin: 0, padding: 14, minWidth: 0 }}>
      <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", color: "var(--muted)" }}>
        <span style={{ fontSize: 9, fontWeight: 800, letterSpacing: ".08em" }}>{label}</span>
        <Icon size={16} />
      </div>
      <strong style={{ display: "block", marginTop: 10, color: "var(--ink)", fontSize: 22, overflowWrap: "anywhere" }}>{value}</strong>
      {hint && <small style={{ display: "block", marginTop: 5, color: "var(--muted)", fontSize: 9 }}>{hint}</small>}
    </div>
  );
}

export function LiveCollectorPage() {
  const [data, setData] = useState<StatusPayload | null>(null);
  const [error, setError] = useState("");
  const [filter, setFilter] = useState("");
  const [refreshing, setRefreshing] = useState(false);
  const inFlight = useRef(false);

  const refresh = useCallback(async () => {
    if (inFlight.current) return;
    inFlight.current = true;
    setRefreshing(true);
    try {
      const next = await fetchCollectorStatus();
      setData(next);
      setError("");
    } catch (reason) {
      setError(errorMessage(reason));
    } finally {
      inFlight.current = false;
      setRefreshing(false);
    }
  }, []);

  useEffect(() => {
    void refresh();
    const timer = window.setInterval(() => void refresh(), 15000);
    return () => window.clearInterval(timer);
  }, [refresh]);

  const summary = data?.summary || {};
  const heartbeat = data?.process_heartbeat || {};
  const points = data?.stores?.points || {};
  const events = data?.stores?.events || {};
  const series = useMemo(() => {
    const items = Array.isArray(data?.series) ? data.series : [];
    const query = filter.trim().toLowerCase();
    return items.filter((item: any) =>
      (!query || String(item.series_id || "").toLowerCase().includes(query) ||
        String(item.table || "").toLowerCase().includes(query) ||
        String(item.status || "").toLowerCase().includes(query)) &&
      (item.enabled || query)
    );
  }, [data?.series, filter]);
  const allSeries = Array.isArray(data?.series) ? data.series : [];
  const errorCount = allSeries.filter((item: any) => item.enabled && ["error", "stale_error", "future", "unknown", "missing", "invalid"].includes(String(item.status || "").toLowerCase())).length;
  const warningCount = allSeries.filter((item: any) => item.enabled && ["delayed", "stale", "never_seen", "degraded"].includes(String(item.status || "").toLowerCase())).length;
  const staleSnapshot = Boolean(error && data);
  const isHealthy = !staleSnapshot && ["active", "running", "fresh", "success", "healthy"].includes(String(data?.overall_state || "").toLowerCase());
  const overallLabel = staleSnapshot
    ? "DATA STALE"
    : String(data?.overall_state || "CONNECTING").replace(/[_-]+/g, " ").toUpperCase();
  const lastUpdate = data?.generated_at_utc
    ? new Intl.DateTimeFormat("en-GB", { dateStyle: "medium", timeStyle: "medium", timeZone: "Asia/Tehran" }).format(new Date(data.generated_at_utc)) + " IRAN"
    : "Waiting for first telemetry packet";
  const intelligenceInsight = staleSnapshot
    ? "Telemetry link is interrupted. The last verified snapshot is preserved while the system waits for a fresh heartbeat."
    : errorCount
      ? `Anomaly triage is active: ${errorCount} source(s) require investigation. Healthy signals remain isolated and under continuous observation.`
      : warningCount
        ? `Adaptive monitoring detected ${warningCount} source(s) outside their expected freshness window. Healthy streams remain under continuous observation.`
        : data
          ? "Signal matrix is stable. Source freshness, process heartbeat and Bus persistence are being correlated continuously."
          : "Intelligence engine is establishing the first telemetry snapshot and mapping the live signal network.";


  return (
    <div className="live-ops">
      <section className={`live-hero ${errorCount ? "has-errors" : staleSnapshot || warningCount ? "has-warnings" : "is-calm"}`}>
        <div className="live-hero-grid" aria-hidden="true" />
        <div className="live-hero-topline">
          <span className="live-system-tag"><Sparkles size={13} /> INTELLIGENT TELEMETRY CENTER</span>
          <span className="live-auto-tag"><span className="live-pulse-dot" /> LIVE MONITORING · 15 SEC CYCLE</span>
        </div>
        <div className="live-hero-main">
          <div className="live-hero-copy">
            <div className="live-hero-kicker"><Radio size={13} /> COLLECTOR PROCESS · POINT BUS · REAL-TIME HEALTH</div>
            <h1>Live Collector <span>Operations</span></h1>
            <p>{data?.state_explanation || "Connecting to the collector telemetry stream. System health and source freshness will appear here."}</p>
            <div className="live-intelligence-insight"><span className="live-insight-icon"><Sparkles size={15} /></span><span><strong>INTELLIGENCE ENGINE · CONTEXTUAL ANALYSIS</strong>{intelligenceInsight}</span></div>
            <div className="live-hero-actions">
              <button type="button" className="live-refresh-button" onClick={() => void refresh()} disabled={refreshing}>
                <RefreshCw size={14} className={refreshing ? "live-spin" : ""} /> {refreshing ? "Synchronizing…" : "Refresh telemetry"}
              </button>
              <span className="live-updated-label"><Clock3 size={12} /> {lastUpdate}</span>
            </div>
          </div>
          <div className="live-orb-wrap" aria-label={`Collector status: ${overallLabel}`}>
            <div className="live-orb-ring live-orb-ring-a" />
            <div className="live-orb-ring live-orb-ring-b" />
            <div className="live-orb-core">
              <div className="live-orb-icon"><Activity size={27} /></div>
              <strong>{overallLabel}</strong>
              <small>SYSTEM STATE</small>
            </div>
            <span className="live-orb-satellite live-orb-satellite-one"><Zap size={12} /></span>
            <span className="live-orb-satellite live-orb-satellite-two"><Wifi size={12} /></span>
          </div>
        </div>
        {error && <div className="live-global-error" role="alert"><AlertTriangle size={15} /><span><strong>Telemetry request failed{staleSnapshot ? " · showing last successful snapshot" : ""}</strong>{error}</span></div>}
        <div className="live-hero-foot">
          <span><span className="live-foot-dot" /> AUTO REFRESH ENABLED</span>
          <span>LAST UPDATE · {lastUpdate}</span>
          <span>HOST · {heartbeat.hostname || "NOT REPORTED"}</span>
        </div>
      </section>

      <section className="live-section-heading">
        <div><span>01 / SYSTEM OVERVIEW</span><h2>Telemetry at a glance</h2><p>Live signal health across the collector registry and storage bus</p></div>
        <div className="live-health-summary">
          <span className="live-health-indicator" style={{ background: tone(staleSnapshot ? "stale" : data?.overall_state) }} />
          <strong>{staleSnapshot ? "Snapshot is stale" : isHealthy ? "All systems operational" : errorCount ? "Attention required" : warningCount ? "Some sources delayed" : overallLabel}</strong>
        </div>
      </section>

      <section className="live-metrics-grid">
        <LiveMetric label="ENABLED SERIES" value={summary.enabled_series ?? "—"} hint="Active registry entries" icon={Activity} />
        <LiveMetric label="FRESH SOURCES" value={summary.fresh_series ?? "—"} hint="Within freshness window" icon={CheckCircle2} />
        <LiveMetric label="WARNINGS" value={summary.delayed_series ?? (data ? warningCount : "—")} hint="Past warning threshold" icon={Clock3} />
        <LiveMetric label="SOURCE ERRORS" value={summary.error_series ?? (data ? errorCount : "—")} hint="Past configured error threshold" icon={AlertTriangle} />
        <LiveMetric label="ERROR EVENTS · 15M" value={summary.events_errors_15m ?? "—"} hint="Persisted collector errors" icon={Radio} />
        <LiveMetric label="NEVER SEEN" value={summary.never_seen_series ?? "—"} hint="No sample received yet" icon={CircleDot} />
        <LiveMetric label="BUS PENDING" value={data ? Number(summary.points_pending || 0).toLocaleString("en-GB") : "—"} hint="Awaiting Core acknowledgment" icon={Database} />
        <LiveMetric label="POINTS STORED" value={data ? Number(summary.points_total || 0).toLocaleString("en-GB") : "—"} hint="Across configured stores" icon={Server} />
      </section>

      <section className="live-runtime-panel">
        <div className="live-panel-heading"><div><span>02 / PROCESS INTELLIGENCE</span><h2>Collector heartbeat</h2><p>Runtime liveness, execution phase and cycle continuity</p></div><span className={`live-status-chip ${String(heartbeat.status || "").toLowerCase()}`}><span /> {heartbeat.status || "UNKNOWN"}</span></div>
        <div className="live-runtime-grid">
          <div className="live-runtime-card live-runtime-feature"><div className="live-runtime-icon"><Activity size={17} /></div><span>PROCESS IDENTITY</span><strong>{heartbeat.pid ?? "—"}</strong><small>{heartbeat.process_alive === true ? "Process confirmed alive" : heartbeat.process_alive === false ? "Process not found" : "PID not verified"} · {heartbeat.hostname || "Host unknown"}</small></div>
          <div className="live-runtime-card"><div className="live-runtime-icon"><Zap size={17} /></div><span>CURRENT PHASE</span><strong>{heartbeat.phase || "—"}</strong><small>Cycle #{heartbeat.cycle_count ?? "—"}</small></div>
          <div className="live-runtime-card"><div className="live-runtime-icon"><Clock3 size={17} /></div><span>HEARTBEAT AGE</span><strong>{heartbeat.age_seconds != null ? Number(heartbeat.age_seconds).toFixed(1) + "s" : "—"}</strong><small>Stale after {heartbeat.stale_after_seconds ?? "—"} seconds</small></div>
          <div className="live-runtime-card"><div className="live-runtime-icon"><CheckCircle2 size={17} /></div><span>LAST CYCLE</span><strong>{heartbeat.last_cycle_result || "—"}</strong><small>{heartbeat.last_cycle_finished_utc || "No completed cycle reported"}</small></div>
        </div>
        {heartbeat.last_error && <div className="live-inline-error"><AlertTriangle size={15} /><span><strong>Last collector error</strong>{heartbeat.last_error}</span></div>}
        <p className="live-runtime-note"><Sparkles size={13} /> Process heartbeat measures the collector loop itself. Source freshness below independently measures the age of each incoming data stream.</p>
      </section>

      <section className="live-source-panel">
        <div className="live-panel-heading live-source-heading"><div><span>03 / SOURCE OBSERVABILITY</span><h2>Signal health map</h2><p>Every enabled series, its source age and configured freshness boundaries</p></div><div className="live-source-counters"><span className="live-count-error">{data ? errorCount + " errors" : "— errors"}</span><span className="live-count-warning">{data ? warningCount + " warnings" : "— warnings"}</span><span className="live-count-ok">{data ? Math.max(0, allSeries.filter((item: any) => item.enabled).length - errorCount - warningCount) + " healthy" : "— healthy"}</span></div></div>
        <div className="live-source-toolbar"><label className="live-search"><Search size={15} /><input value={filter} onChange={(event) => setFilter(event.target.value)} placeholder="Search series, status or Bus table…" aria-label="Filter collector series" /><kbd>FILTER</kbd></label><span>{series.length} / {allSeries.filter((item: any) => item.enabled).length} SERIES</span></div>
        <div className="live-table-wrap"><table className="live-source-table"><thead><tr><th>SERIES / ENDPOINT</th><th>HEALTH</th><th>SOURCE AGE</th><th>FRESHNESS WINDOWS</th><th>POINTS</th><th>PENDING</th><th>BUS TABLE</th></tr></thead><tbody>
          {series.map((item: any) => {
            const state = String(item.status || "unknown").toLowerCase();
            const severity = ["error", "stale_error", "future", "unknown", "missing", "invalid"].includes(state) ? "error" : ["delayed", "stale", "never_seen", "degraded"].includes(state) ? "warning" : "ok";
            return <tr key={item.series_id} className={`live-series-row is-${severity}`}>
              <td><strong>{item.series_id}</strong><small>{item.endpoint || "Endpoint not reported"}</small></td>
              <td><span className={`live-series-state ${severity}`}><i />{state.replace(/[_-]+/g, " ")}</span>{item.error && <small className="live-series-error">{item.error}</small>}</td>
              <td><strong className="live-age-value">{item.age_seconds != null ? Number(item.age_seconds).toLocaleString("en-GB", { maximumFractionDigits: 1 }) + "s" : "—"}</strong><small>Expected lag {item.expected_source_lag_seconds ?? item.expected_lag_seconds ?? "—"}s</small></td>
              <td><div className="live-thresholds"><span>Poll <b>{item.poll_interval_seconds ?? "—"}s</b></span><span>Warn <b>{item.warn_age_seconds ?? "—"}s</b></span><span>Error <b>{item.error_age_seconds ?? "—"}s</b></span></div></td>
              <td>{Number(item.total || 0).toLocaleString("en-GB")}</td><td>{Number(item.pending || 0).toLocaleString("en-GB")}</td><td><code>{item.table || "—"}</code></td>
            </tr>;
          })}
          {!series.length && <tr><td colSpan={7} className="live-table-empty">{data ? "No enabled series match this filter." : "Waiting for the first Collector status snapshot…"}</td></tr>}
        </tbody></table></div>
        <div className="live-table-foot"><span><span className="live-foot-dot" /> LIVE REGISTRY SNAPSHOT</span><span>Freshness boundaries include configured source lag</span></div>
      </section>

      <section className="live-bottom-grid">
        <div className="live-storage-panel"><div className="live-panel-heading"><div><span>04 / PERSISTENCE LAYER</span><h2>SQLite stores</h2><p>Collector point and event persistence</p></div><Database size={18} /></div>
          {[{ key: "points", item: points }, { key: "events", item: events }].map(({ key, item }) => <div className="live-store-card" key={key}><div className="live-store-top"><span className={item.readable ? "is-readable" : "is-unreadable"}><i /> {key} store · {item.readable ? "readable" : "unavailable"}</span><ArrowUpRight size={14} /></div><strong>{item.path || "Path not reported"}</strong><small>{key === "points" ? `Total ${Number(item.total || 0).toLocaleString("en-GB")} · pending ${Number(item.pending || 0).toLocaleString("en-GB")} · processed ${Number(item.processed || 0).toLocaleString("en-GB")}` : `Recent events ${item.recent?.length ?? 0} · issues in 15 min ${Number(data?.summary?.events_issues_15m || 0)}`}</small>{item.error && <small className="live-series-error">{item.error}</small>}</div>)}
        </div>
        <div className="live-events-panel"><div className="live-panel-heading"><div><span>05 / EVENT STREAM</span><h2>Recent activity</h2><p>Latest persisted collector events</p></div><span className="live-event-live"><i /> STREAM</span></div>
          {Array.isArray(data?.recent_events) && data.recent_events.length ? <div className="live-event-list">{data.recent_events.map((event: any) => <div key={event.id} className="live-event-item"><span className="live-event-time">{event.created_at_utc}</span><span className={`live-event-level ${String(event.level || "").toLowerCase()}`}>{event.event_type} · {event.level}</span><strong>{event.series_id || "Collector"} </strong><p>{event.message}</p></div>)}</div> : <div className="live-events-empty"><Radio size={21} /><strong>No recent events</strong><span>New collector activity will appear here automatically.</span></div>}
        </div>
      </section>
    </div>
  );
}

type RegistryItem = {
  series_id: string; display_name: string; panel_title: string; axis_name: string;
  dashboard_source: string; endpoint: string; enabled: boolean; bus_table: string;
};

const REGISTRY_SOURCE_LABELS: Record<string, string> = {
  "mci-dc": "MCI Data Center / DCN", "mci-wan": "MCI WAN",
  "rubika": "Rubika", "keyhan-users": "Keyhan Users", "other": "Other sources",
};

export function CollectorConfigPage() {
  const [items, setItems] = useState<RegistryItem[]>([]);
  const [draft, setDraft] = useState<Record<string, boolean>>({});
  const [revision, setRevision] = useState("");
  const [filter, setFilter] = useState("");
  const [source, setSource] = useState("all");
  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");

  const refresh = useCallback(async () => {
    setLoading(true);
    try {
      const result = await fetchCollectorConfig();
      const next = Array.isArray(result.items) ? result.items as RegistryItem[] : [];
      setItems(next);
      setDraft(Object.fromEntries(next.map((item) => [item.series_id, item.enabled])));
      setRevision(String(result.revision || ""));
      setError("");
    } catch (reason) { setError(errorMessage(reason)); }
    finally { setLoading(false); }
  }, []);

  useEffect(() => { void refresh(); }, [refresh]);

  const pending = useMemo(() => items
    .filter((item) => draft[item.series_id] !== item.enabled)
    .map((item) => ({ series_id: item.series_id, enabled: draft[item.series_id] })),
  [items, draft]);

  const visible = useMemo(() => {
    const q = filter.trim().toLowerCase();
    return items.filter((item) =>
      (source === "all" || item.dashboard_source === source) &&
      (!q || [item.series_id, item.display_name, item.panel_title, item.axis_name, item.bus_table]
        .some((value) => String(value || "").toLowerCase().includes(q))),
    );
  }, [items, filter, source]);

  const enabledCount = items.filter((item) => draft[item.series_id] === true).length;

  useEffect(() => {
    const timer = window.setInterval(() => {
      // Keep the registry view live, but never overwrite unsaved user toggles.
      if (pending.length === 0 && !saving && !loading) void refresh();
    }, 15000);
    return () => window.clearInterval(timer);
  }, [pending.length, saving, loading, refresh]);

  const groups = useMemo(() => {
    const map = new Map<string, RegistryItem[]>();
    for (const item of visible) {
      const key = item.dashboard_source || "other";
      if (!map.has(key)) map.set(key, []);
      map.get(key)!.push(item);
    }
    return Array.from(map.entries());
  }, [visible]);

  function setVisible(enabled: boolean) {
    setDraft((current) => {
      const next = { ...current };
      for (const item of visible) next[item.series_id] = enabled;
      return next;
    });
  }

  async function save() {
    if (!pending.length || !revision) return;
    setSaving(true); setError(""); setMessage("");
    try {
      const result = await postCollectorConfig(revision, pending);
      await refresh();
      setMessage(`Saved ${result.changed_count} setting(s). Restart Live Collector, History Collector, and Core Engine to apply.`);
    } catch (reason) {
      setError(errorMessage(reason));
      if (errorMessage(reason).includes("revision_mismatch")) await refresh();
    } finally { setSaving(false); }
  }

  return (
    <div className="phase-d-panel">
      <div style={{ display: "flex", justifyContent: "space-between", gap: 14, flexWrap: "wrap", alignItems: "flex-start" }}>
        <div>
          <div className="eyebrow">COLLECTOR CONTROL PLANE · REGISTRY</div>
          <h2 style={{ margin: "5px 0" }}>Collector Configuration</h2>
          <p style={{ margin: 0, fontSize: 11, color: "var(--muted)" }}>Manage individual source series in config/collector.json.</p>
        </div>
        <div style={{ display: "flex", gap: 8 }}>
          <button type="button" onClick={() => void refresh()} disabled={loading || saving}><RefreshCw size={14} /> Refresh</button>
          <button type="button" onClick={() => void save()} disabled={!pending.length || saving || loading}><Save size={14} /> {saving ? "Saving…" : `Save ${pending.length} change(s)`}</button>
        </div>
      </div>
      {error && <p role="alert" style={{ color: "#b42335", fontSize: 12 }}>{error}</p>}
      {message && <p role="status" style={{ color: "var(--green)", fontSize: 12 }}><Check size={14} /> {message}</p>}
      <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit,minmax(145px,1fr))", gap: 10, marginTop: 16 }}>
        <div className="core-runtime-card"><span>TOTAL SERIES</span><strong>{items.length}</strong><small>Registry entries</small></div>
        <div className="core-runtime-card"><span>ENABLED</span><strong>{enabledCount}</strong><small>Selected to collect</small></div>
        <div className="core-runtime-card"><span>DISABLED</span><strong>{items.length - enabledCount}</strong><small>Excluded from collection</small></div>
        <div className="core-runtime-card"><span>UNSAVED CHANGES</span><strong>{pending.length}</strong><small>Pending registry updates</small></div>
      </div>
      <div style={{ display: "flex", gap: 9, alignItems: "center", flexWrap: "wrap", marginTop: 16 }}>
        <div style={{ display: "flex", gap: 8, alignItems: "center", flex: 1, minWidth: 220 }}>
          <Search size={15} color="var(--muted)" />
          <input value={filter} onChange={(event) => setFilter(event.target.value)} placeholder="Search series, panel, item…" aria-label="Search collector series" />
        </div>
        <select value={source} onChange={(event) => setSource(event.target.value)} aria-label="Filter dashboard source">
          <option value="all">All dashboard sources</option>
          {Array.from(new Set(items.map((item) => item.dashboard_source))).sort().map((key) =>
            <option key={key} value={key}>{REGISTRY_SOURCE_LABELS[key] || key}</option>
          )}
        </select>
        <button type="button" onClick={() => setVisible(true)} disabled={!visible.length || loading || saving}>Enable visible</button>
        <button type="button" onClick={() => setVisible(false)} disabled={!visible.length || loading || saving}>Disable visible</button>
        <button type="button" onClick={() => setDraft(Object.fromEntries(items.map((item) => [item.series_id, item.enabled])))} disabled={!pending.length || loading || saving}>Discard</button>
      </div>
      <div style={{ marginTop: 16 }}>
        {groups.map(([key, groupItems]) => (
          <section key={key} style={{ marginBottom: 18, border: "1px solid var(--line)", borderRadius: 12, overflow: "hidden" }}>
            <div style={{ display: "flex", justifyContent: "space-between", gap: 10, padding: "11px 13px", background: "var(--surface-soft)" }}>
              <strong>{REGISTRY_SOURCE_LABELS[key] || key}</strong>
              <span style={{ color: "var(--muted)", fontSize: 10 }}>{groupItems.filter((item) => draft[item.series_id]).length}/{groupItems.length} enabled</span>
            </div>
            {groupItems.map((item) => {
              const enabled = draft[item.series_id] === true;
              const changed = enabled !== item.enabled;
              return (
                <label key={item.series_id} style={{ display: "flex", justifyContent: "space-between", gap: 14, alignItems: "center", padding: "10px 13px", borderTop: "1px solid var(--line)", cursor: "pointer" }}>
                  <span style={{ minWidth: 0 }}>
                    <strong style={{ display: "block", fontSize: 11, overflowWrap: "anywhere" }}>{item.display_name || item.series_id}</strong>
                    <small style={{ display: "block", color: "var(--muted)", marginTop: 3, fontSize: 9 }}>{item.series_id} · {item.bus_table || "no Bus table"}{item.axis_name ? ` · ${item.axis_name}` : ""}</small>
                  </span>
                  <span style={{ display: "flex", alignItems: "center", gap: 8, flexShrink: 0 }}>
                    {changed && <small style={{ color: "#b7791f" }}>Modified</small>}
                    <input type="checkbox" checked={enabled} disabled={loading || saving} onChange={(event) => setDraft((current) => ({ ...current, [item.series_id]: event.target.checked }))} aria-label={`Enable ${item.series_id}`} />
                    <small style={{ minWidth: 48, color: enabled ? "var(--green)" : "var(--muted)" }}>{enabled ? "Enabled" : "Disabled"}</small>
                  </span>
                </label>
              );
            })}
          </section>
        ))}
        {!visible.length && <p style={{ textAlign: "center", color: "var(--muted)", padding: 24 }}>No collector series match this filter.</p>}
      </div>
      <div style={{ display: "flex", gap: 8, alignItems: "flex-start", padding: 12, borderRadius: 10, background: "var(--surface-soft)", color: "var(--muted)", fontSize: 10 }}>
        <AlertTriangle size={16} style={{ flexShrink: 0 }} />
        <span>Settings are saved safely and existing historical data is not deleted. Restart Live Collector, History Collector, and Core Engine after saving; they load Registry settings at startup.</span>
      </div>
    </div>
  );
}
