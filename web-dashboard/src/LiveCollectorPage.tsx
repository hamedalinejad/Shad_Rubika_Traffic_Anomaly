import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Activity, AlertTriangle, Check, CheckCircle2, Clock3, Database, RefreshCw, Save, Search, Server } from "lucide-react";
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
  const tokens = value.split(/[\\s:_-]+/).filter(Boolean);
  if (["active", "running", "fresh", "success"].includes(value)) return "#07875f";
  if (["delayed", "starting", "degraded", "warning", "warn"].includes(value) || tokens.some((token) => ["delayed", "warning", "warn", "degraded"].includes(token))) return "#b45309";
  if (["stale", "stale error", "stale_error", "error", "critical", "unavailable", "stopped", "failed", "future", "unknown"].includes(value) || tokens.some((token) => ["stale", "error", "critical", "unavailable", "stopped", "failed", "future", "unknown"].includes(token))) return "#dc2626";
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
  const inFlight = useRef(false);

  const refresh = useCallback(async () => {
    if (inFlight.current) return;
    inFlight.current = true;
    try {
      const next = await fetchCollectorStatus();
      setData(next);
      setError("");
    } catch (reason) {
      setError(errorMessage(reason));
    } finally {
      inFlight.current = false;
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
        String(item.table || "").toLowerCase().includes(query)) &&
      (item.enabled || query)
    );
  }, [data?.series, filter]);
  const lastUpdate = data?.generated_at_utc
    ? new Intl.DateTimeFormat("en-GB", { dateStyle: "medium", timeStyle: "medium" }).format(new Date(data.generated_at_utc))
    : "—";

  return (
    <>
      <section className="phase-d-panel">
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-start", flexWrap: "wrap", gap: 14 }}>
          <div>
            <div className="eyebrow">COLLECTOR PROCESS · LIVE TELEMETRY · POINT BUS</div>
            <h2 style={{ margin: "5px 0", fontSize: 20 }}>Live Collector Operations</h2>
            <p style={{ margin: 0, fontSize: 11 }}>{data?.state_explanation || "Waiting for live Collector process telemetry."}</p>
          </div>
          <div style={{ display: "flex", alignItems: "center", gap: 9, padding: "8px 11px", border: "1px solid var(--line)", borderRadius: 10, background: "var(--surface-soft)" }}>
            <span style={{ width: 8, height: 8, borderRadius: 8, background: tone(data?.overall_state), boxShadow: "0 0 0 3px rgba(40,105,216,.08)" }} />
            <strong style={{ color: tone(data?.overall_state), fontSize: 11 }}>{data?.overall_state || "unknown"}</strong>
          </div>
        </div>
        {error && <p role="alert" style={{ marginTop: 12, color: "#b42335" }}>{error}</p>}
        <div style={{ marginTop: 10, color: "var(--subtle)", fontSize: 9 }}>Last dashboard refresh: {lastUpdate} · Refresh interval: 15 seconds</div>
      </section>

      <section style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit,minmax(145px,1fr))", gap: 10, marginBottom: 18 }}>
        <LiveMetric label="ENABLED SERIES" value={summary.enabled_series ?? "—"} hint="Registry entries actively polled" icon={Activity} />
        <LiveMetric label="FRESH" value={summary.fresh_series ?? "—"} hint="Within expected source freshness" icon={CheckCircle2} />
        <LiveMetric label="DELAYED" value={summary.delayed_series ?? "—"} hint="Past the warning window" icon={Clock3} />
        <LiveMetric label="FUTURE TIMESTAMPS" value={summary.future_timestamp_series ?? "—"} hint="Samples dated ahead of collector time" icon={Clock3} />
        <LiveMetric label="SOURCE ERRORS" value={summary.error_series ?? "—"} hint="Source age exceeded its configured error threshold" icon={AlertTriangle} />
        <LiveMetric label="ERRORS · 15 MIN" value={summary.events_errors_15m ?? "—"} hint="Persisted Collector error events" icon={AlertTriangle} />
        <LiveMetric label="NEVER SEEN" value={summary.never_seen_series ?? "—"} hint="Enabled series with no Bus samples yet" icon={Clock3} />
        <LiveMetric label="BUS PENDING" value={Number(summary.points_pending || 0).toLocaleString("en-GB")} hint="Awaiting Core acknowledgment" icon={Database} />
        <LiveMetric label="POINTS STORED" value={Number(summary.points_total || 0).toLocaleString("en-GB")} hint="Across configured Bus tables" icon={Server} />
      </section>

      <section className="phase-d-panel">
        <h2>Collector process heartbeat</h2>
        <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit,minmax(170px,1fr))", gap: 10 }}>
          <div className="core-runtime-card"><span>Process state</span><strong style={{ color: tone(heartbeat.status) }}>{heartbeat.status || "unknown"}</strong><small>PID {heartbeat.pid ?? "—"} · {heartbeat.process_alive === true ? "process confirmed" : heartbeat.process_alive === false ? "process not found" : "PID not verified"} · {heartbeat.hostname || "host unknown"}</small></div>
          <div className="core-runtime-card"><span>Current phase</span><strong>{heartbeat.phase || "—"}</strong><small>Cycle #{heartbeat.cycle_count ?? "—"}</small></div>
          <div className="core-runtime-card"><span>Heartbeat age</span><strong>{heartbeat.age_seconds != null ? Number(heartbeat.age_seconds).toFixed(1) + " s" : "—"}</strong><small>Stale after {heartbeat.stale_after_seconds ?? "—"} seconds</small></div>
          <div className="core-runtime-card"><span>Last cycle</span><strong>{heartbeat.last_cycle_result || "—"}</strong><small>{heartbeat.last_cycle_finished_utc || "No completed cycle reported"}</small></div>
        </div>
        {heartbeat.last_error && <div className="core-runtime-warning" style={{ marginTop: 12 }}><strong>Last collector error:</strong> {heartbeat.last_error}</div>}
        <p style={{ margin: "12px 0 0", fontSize: 10 }}>
          Process heartbeat confirms the live loop. Per-series freshness below measures source data and is intentionally reported separately.
        </p>
      </section>

      <section className="phase-d-panel">
        <h2>SQLite stores</h2>
        <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit,minmax(220px,1fr))", gap: 10 }}>
          {[
            { key: "points", item: points },
            { key: "events", item: events },
          ].map(({ key, item }) => (
            <div className="core-runtime-card" key={key}>
              <span>{key} store · {item.readable ? "readable" : "unavailable"}</span>
              <strong>{item.path || "—"}</strong>
              <small>{key === "points"
                ? `Total ${Number(item.total || 0).toLocaleString("en-GB")} · pending ${Number(item.pending || 0).toLocaleString("en-GB")} · processed ${Number(item.processed || 0).toLocaleString("en-GB")}`
                : `Recent events ${item.recent?.length ?? 0} · issues in 15 min ${Number(data?.summary?.events_issues_15m || 0)}`}</small>
              {item.error && <small style={{ color: "#b42335" }}>{item.error}</small>}
            </div>
          ))}
        </div>
      </section>

      <section className="phase-d-panel">
        <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", flexWrap: "wrap", gap: 10 }}>
          <h2 style={{ margin: 0 }}>Enabled series · {series.length}</h2>
          <input value={filter} onChange={(event) => setFilter(event.target.value)} placeholder="Filter by series or Bus table…" aria-label="Filter collector series" style={{ minWidth: 240 }} />
        </div>
        <div style={{ maxHeight: 560, overflow: "auto", marginTop: 12 }}>
          <table style={{ width: "100%", borderCollapse: "collapse", fontSize: 11 }}>
            <thead><tr>
              <th align="left">Series ID</th><th align="left">State</th><th align="left">Source age</th>
              <th align="left">Expected lag / freshness</th><th align="left">Points</th><th align="left">Pending</th><th align="left">Bus table</th>
            </tr></thead>
            <tbody>
              {series.map((item: any) => (
                <tr key={item.series_id}>
                  <td><strong>{item.series_id}</strong><br /><span style={{ color: "var(--muted)", fontSize: 9 }}>{item.endpoint}</span></td>
                  <td><strong style={{ color: tone(item.status) }}>{item.status}</strong>{item.error && <><br /><small style={{ color: "#b42335" }}>{item.error}</small></>}</td>
                  <td>{item.age_seconds != null ? Number(item.age_seconds).toFixed(1) + " s" : "—"}</td>
                  <td>{item.expected_source_lag_seconds ?? item.expected_lag_seconds ?? "—"} s<br /><small style={{ color: "var(--muted)", fontSize: 9 }}>poll {item.poll_interval_seconds ?? "—"}s · source {item.source_interval_seconds ?? "—"}s</small><br /><small style={{ color: "var(--muted)", fontSize: 9 }}>fresh &lt; {item.warn_age_seconds ?? "—"}s · delayed ≥ {item.warn_age_seconds ?? "—"}s · error ≥ {item.error_age_seconds ?? "—"}s</small></td>
                  <td>{Number(item.total || 0).toLocaleString("en-GB")}</td>
                  <td>{Number(item.pending || 0).toLocaleString("en-GB")}</td>
                  <td>{item.table}</td>
                </tr>
              ))}
              {!series.length && <tr><td colSpan={7} style={{ padding: 16, textAlign: "center", color: "var(--muted)" }}>No enabled series match this filter.</td></tr>}
            </tbody>
          </table>
        </div>
      </section>

      <section className="phase-d-panel">
        <h2>Recent Collector events</h2>
        {Array.isArray(data?.recent_events) && data.recent_events.length ? (
          <div style={{ display: "grid", gap: 8 }}>
            {data.recent_events.map((event: any) => (
              <div key={event.id} className="live-event-row" style={{ padding: 10, border: "1px solid var(--line)", borderRadius: 9, background: "var(--surface-soft)" }}>
                <span style={{ color: "var(--muted)", font: "10px var(--font-mono)" }}>{event.created_at_utc}</span>
                <strong style={{ color: tone(event.level) }}>{event.event_type} · {event.level}</strong>
                <span style={{ color: "var(--ink-secondary)", fontSize: 10 }}>{event.series_id ? event.series_id + " · " : ""}{event.message}</span>
              </div>
            ))}
          </div>
        ) : <p style={{ fontSize: 11 }}>No recent collector events were recorded.</p>}
      </section>
    </>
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
