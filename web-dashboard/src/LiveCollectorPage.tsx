import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Activity, AlertTriangle, CheckCircle2, Clock3, Database, Server } from "lucide-react";
import { errorMessage, fetchCollectorStatus } from "./api/client";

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
  const value = String(status || "").toLowerCase();
  if (["active", "running", "fresh", "success"].includes(value)) return "#07875f";
  if (["delayed", "starting", "degraded", "never_seen", "no_data", "no data"].includes(value)) return "#b7791f";
  if (["stale", "stopped", "failed", "future", "unknown", "invalid"].includes(value)) return "#c03d4e";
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
        String(item.itemid || "").toLowerCase().includes(query) ||
        String(item.query_file || "").toLowerCase().includes(query) ||
        String(item.source_table || "").toLowerCase().includes(query) ||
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
        <LiveMetric label="STALE / FUTURE" value={Number(summary.stale_series || 0) + Number(summary.future_timestamp_series || 0)} hint="Old or future-dated samples" icon={AlertTriangle} />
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
              <th align="left">Series ID</th><th align="left">Zabbix Item / Query</th><th align="left">State</th><th align="left">Source age</th>
              <th align="left">Expected lag</th><th align="left">Points</th><th align="left">Pending</th><th align="left">Bus table</th>
            </tr></thead>
            <tbody>
              {series.map((item: any) => (
                <tr key={item.series_id}>
                  <td><strong>{item.series_id}</strong><br /><span style={{ color: "var(--muted)", fontSize: 9 }}>{item.endpoint}</span></td>
                  <td><strong>{item.itemid || "—"}</strong><br /><span style={{ color: "var(--muted)", fontSize: 9 }}>{item.source_table || "source table unknown"}</span><br /><span style={{ color: "var(--muted)", fontSize: 9 }}>{item.query_file || "query file unknown"}</span></td>
                  <td><strong style={{ color: tone(item.status) }}>{item.status}</strong>{item.error && <><br /><small style={{ color: "#b42335" }}>{item.error}</small></>}</td>
                  <td>{item.age_seconds != null ? Number(item.age_seconds).toFixed(1) + " s" : "—"}</td>
                  <td>{item.expected_lag_seconds ?? "—"} s</td>
                  <td>{Number(item.total || 0).toLocaleString("en-GB")}</td>
                  <td>{Number(item.pending || 0).toLocaleString("en-GB")}</td>
                  <td>{item.table}</td>
                </tr>
              ))}
              {!series.length && <tr><td colSpan={8} style={{ padding: 16, textAlign: "center", color: "var(--muted)" }}>No enabled series match this filter.</td></tr>}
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
                {event.detail && Object.keys(event.detail).length > 0 && (
                  <div style={{ display: "flex", flexWrap: "wrap", gap: "5px 12px", paddingTop: 5, borderTop: "1px solid var(--line)", color: "var(--muted)", fontSize: 9 }}>
                    {(["itemid", "source_table", "datasource_uid", "query_ref_id", "query_file", "endpoint", "diagnosis"] as const).map((key) =>
                      event.detail[key] ? <span key={key}><strong>{key}:</strong> {String(event.detail[key])}</span> : null
                    )}
                    {event.detail.next_action && <span style={{ flexBasis: "100%", color: "var(--ink-secondary)" }}><strong>Next action:</strong> {String(event.detail.next_action)}</span>}
                  </div>
                )}
              </div>
            ))}
          </div>
        ) : <p style={{ fontSize: 11 }}>No recent collector events were recorded.</p>}
      </section>
    </>
  );
}
