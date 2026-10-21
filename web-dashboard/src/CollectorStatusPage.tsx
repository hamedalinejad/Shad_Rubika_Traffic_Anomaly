import { useCallback, useEffect, useMemo, useState } from "react";
import {
  Activity,
  AlertOctagon,
  AlertTriangle,
  CheckCircle2,
  Clock3,
  Database,
  Gauge,
  Radio,
  RefreshCw,
  Search,
  Server,
  ShieldCheck,
  Wifi,
  WifiOff,
  Zap,
} from "lucide-react";
import { errorMessage, fetchJson, isAbortError } from "./api/client";
import "./CollectorStatusPage.css";

type CollectorState = "active" | "delayed" | "degraded" | "idle" | "unknown" | string;
type SeriesState = "fresh" | "delayed" | "stale" | "never_seen" | "disabled" | "unknown" | string;

interface CollectorSeries {
  series_id: string;
  enabled: boolean;
  endpoint?: string;
  table: string;
  status: SeriesState;
  timestamp_ms: number | null;
  last_point_iran: string | null;
  last_collected_at_utc?: string | null;
  age_seconds: number | null;
  total: number;
  pending: number;
  processed: number;
  expected_lag_seconds: number | null;
  warn_age_seconds?: number;
  stale_age_seconds?: number;
  error?: string | null;
}

interface CollectorEvent {
  id: number;
  level: string;
  event_type: string;
  series_id: string;
  message: string;
  created_at_utc: string;
}

interface CoreAlertLive {
  id: number;
  fingerprint?: string;
  series_id: string;
  direction: string;
  severity: string;
  status: string;
  title: string;
  first_seen_utc?: string;
  last_seen_utc?: string;
}

interface CoreAlertsSlice {
  available: boolean;
  error?: string | null;
  open_count: number;
  critical_count: number;
  alerts: CoreAlertLive[];
  critical_alerts: CoreAlertLive[];
}

interface StoreStatus {
  exists: boolean;
  readable: boolean;
  path: string;
  total?: number;
  pending?: number;
  processed?: number;
  error_count_15m?: number;
  latest_event_utc?: string | null;
  error?: string | null;
}

interface ProcessHeartbeat {
  available: boolean;
  status: string;
  recorded_status?: string;
  path?: string;
  age_seconds?: number | null;
  pid?: number | null;
  hostname?: string | null;
  phase?: string | null;
  cycle_count?: number;
  enabled_series_count?: number;
  schedule_interval_seconds?: number;
  consecutive_failures?: number;
  last_heartbeat_utc?: string | null;
  started_at_utc?: string | null;
  stopped_at_utc?: string | null;
  last_cycle_started_utc?: string | null;
  last_cycle_finished_utc?: string | null;
  last_cycle_result?: string | null;
  last_cycle_counts?: {
    total: number;
    collected: number;
    failed: number;
    new_points: number;
    duplicates: number;
    warnings: number;
    duration_seconds: number;
  } | null;
  last_error?: string | null;
  heartbeat_interval_seconds?: number;
  stale_after_seconds?: number;
  error?: string | null;
}

interface CollectorStatusResponse {
  generated_at_utc: string;
  poll_seconds: number;
  overall_state: CollectorState;
  state_explanation: string;
  process_heartbeat: ProcessHeartbeat;
  poll_interval_seconds: number;
  summary: {
    enabled_series: number;
    fresh_series: number;
    delayed_series: number;
    stale_series: number;
    never_seen_series: number;
    disabled_series: number;
    points_total: number;
    points_pending: number;
    points_processed: number;
    latest_point_timestamp_ms: number | null;
    latest_point_iran: string | null;
    latest_point_age_seconds: number | null;
    events_errors_15m: number;
  };
  stores: { points: StoreStatus; events: StoreStatus };
  series: CollectorSeries[];
  recent_events: CollectorEvent[];
  core_alerts?: CoreAlertsSlice | null;
}

type SeriesFilter = "all" | "fresh" | "delayed" | "stale" | "never_seen";

const REFRESH_MS = 3_000;

function formatAge(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined || !Number.isFinite(seconds)) return "No points yet";
  if (seconds < 60) return Math.round(seconds) + " sec";
  if (seconds < 3600) return (seconds / 60).toFixed(1) + " min";
  if (seconds < 86400) return (seconds / 3600).toFixed(1) + " hr";
  return (seconds / 86400).toFixed(1) + " days";
}

function formatTime(value: string | null | undefined): string {
  if (!value) return "—";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return new Intl.DateTimeFormat("en-GB", {
    timeZone: "Asia/Tehran",
    year: "numeric",
    month: "short",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hour12: false,
  }).format(date);
}

function formatNumber(value: number | null | undefined): string {
  return value === null || value === undefined || !Number.isFinite(value)
    ? "—"
    : Math.round(value).toLocaleString("en-US");
}

function stateLabel(state: string): string {
  const labels: Record<string, string> = {
    active: "DATA HEALTHY",
    delayed: "DATA DELAYED",
    degraded: "DEGRADED",
    idle: "IDLE",
    unknown: "UNKNOWN",
    running: "RUNNING",
    starting: "STARTING",
    stopped: "STOPPED",
    missing: "NO HEARTBEAT",
    invalid: "HEARTBEAT INVALID",
    fresh: "Fresh",
    stale: "Stale",
    never_seen: "No point yet",
    disabled: "Disabled",
  };
  return labels[state] ?? state.replaceAll("_", " ").toUpperCase();
}

function stateClass(state: string): string {
  if (state === "active" || state === "fresh" || state === "running") return "collector-status-good";
  if (state === "delayed" || state === "starting") return "collector-status-warn";
  if (state === "degraded" || state === "stale" || state === "stopped") return "collector-status-bad";
  return "collector-status-unknown";
}

function eventClass(level: string): string {
  const normalized = level.toLowerCase();
  if (["error", "critical", "fatal"].includes(normalized)) return "collector-event-critical";
  if (["warn", "warning"].includes(normalized)) return "collector-event-warning";
  return "collector-event-info";
}

export default function CollectorStatusPage() {
  const [data, setData] = useState<CollectorStatusResponse | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [refreshToken, setRefreshToken] = useState(0);
  const [search, setSearch] = useState("");
  const [filter, setFilter] = useState<SeriesFilter>("all");
  const [liveSecond, setLiveSecond] = useState(() => new Date().toLocaleTimeString("en-GB", { hour12: false }));
  const [tick, setTick] = useState(0);

  const refresh = useCallback(() => setRefreshToken((value) => value + 1), []);

  useEffect(() => {
    const id = window.setInterval(() => {
      setLiveSecond(new Date().toLocaleTimeString("en-GB", { hour12: false }));
      setTick((value) => value + 1);
    }, 1000);
    return () => window.clearInterval(id);
  }, []);

  useEffect(() => {
    let disposed = false;
    let inFlight = false;
    let controller: AbortController | null = null;

    const load = async () => {
      if (disposed || inFlight) return;
      inFlight = true;
      controller = new AbortController();
      if (!disposed) setRefreshing(true);
      try {
        const result = await fetchJson<CollectorStatusResponse>("/api/collector/status", controller.signal);
        if (!disposed) {
          setData(result);
          setError("");
        }
      } catch (reason) {
        if (!disposed && !isAbortError(reason)) setError(errorMessage(reason));
      } finally {
        inFlight = false;
        if (!disposed) {
          setLoading(false);
          setRefreshing(false);
        }
      }
    };

    void load();
    const timer = window.setInterval(() => void load(), REFRESH_MS);
    return () => {
      disposed = true;
      window.clearInterval(timer);
      controller?.abort();
    };
  }, [refreshToken]);

  const summary = data?.summary;
  const filteredSeries = useMemo(() => {
    const needle = search.trim().toLowerCase();
    return (data?.series ?? []).filter((series) => {
      const stateOk = filter === "all" || series.status === filter;
      const text = [series.series_id, series.endpoint, series.table, series.status]
        .join(" ")
        .toLowerCase();
      return stateOk && text.includes(needle);
    });
  }, [data?.series, filter, search]);

  const confirmedActivity = Boolean(summary?.latest_point_age_seconds !== null && summary?.latest_point_age_seconds !== undefined);
  const heartbeat = data?.process_heartbeat;
  const heartbeatStatus = heartbeat?.status ?? "missing";
  const processAlive = Boolean(heartbeat?.available && ["running", "degraded"].includes(heartbeatStatus));
  const telemetryHealthy = Boolean(processAlive && heartbeatStatus === "running");
  const seriesList = data?.series ?? [];
  const freshN = seriesList.filter((s) => s.status === "fresh").length;
  const delayedN = seriesList.filter((s) => s.status === "delayed").length;
  const staleN = seriesList.filter((s) => s.status === "stale" || s.status === "never_seen").length;
  const pendingN = seriesList.reduce((acc, s) => acc + (s.pending || 0), 0);
  const liveFeed = [...seriesList]
    .filter((s) => s.last_point_iran || s.age_seconds !== null)
    .sort((a, b) => (a.age_seconds ?? 9e9) - (b.age_seconds ?? 9e9))
    .slice(0, 8);
  const attentionSeries = seriesList.filter((s) => s.status === "stale" || s.status === "never_seen");
  const delayedSeries = seriesList.filter((s) => s.status === "delayed");
  const topCriticalAlert = data?.core_alerts?.critical_alerts?.[0];
  const diagnosticInsight = !data
    ? {
        level: "neutral",
        title: "Synchronizing live operational evidence",
        detail: "The first collector status frame has not arrived yet. No health conclusion is being inferred from an empty response.",
        action: "Wait for the first API response, then verify the Collector heartbeat and point-store status.",
        evidence: "No telemetry frame loaded",
      }
    : !data.stores.points.readable
      ? {
          level: "critical",
          title: "Point-store evidence is unavailable",
          detail: data.stores.points.error || "Core cannot reliably assess source freshness while the points database is unreadable.",
          action: "Check the points SQLite path, file permissions, database locks, and configured table names before adjusting freshness thresholds.",
          evidence: "Points database is not readable",
        }
      : !processAlive
        ? {
            level: "critical",
            title: "Collector process liveness is not confirmed",
            detail: heartbeat?.status === "stale"
              ? `Last process heartbeat is ${formatAge(heartbeat.age_seconds)} old.`
              : heartbeat?.status === "stopped"
                ? "The collector recorded a clean stop."
                : "A current process heartbeat is missing or invalid; stored points alone do not prove the collector loop is alive.",
            action: "Verify the collector loop and its heartbeat file first, then re-check point freshness.",
            evidence: `Heartbeat state: ${stateLabel(heartbeatStatus)}`,
          }
        : heartbeatStatus === "degraded"
          ? {
              level: "warning",
              title: "Collection is alive but recent cycles are degraded",
              detail: heartbeat?.last_error || `${heartbeat?.consecutive_failures ?? 0} consecutive collection failures are recorded.`,
              action: "Review failed-panel counts and the latest Collector event before treating the source as healthy.",
              evidence: `${heartbeat?.last_cycle_counts?.failed ?? 0} failed panel(s) in the latest cycle`,
            }
          : (data.core_alerts?.critical_count ?? 0) > 0
            ? {
                level: "critical",
                title: `${data.core_alerts?.critical_count ?? 0} critical Core alert(s) need triage`,
                detail: topCriticalAlert?.title || "Core has persisted active critical alerts.",
                action: "Open the Core Monitoring page and investigate the highest-severity alert before changing thresholds.",
                evidence: topCriticalAlert ? `${topCriticalAlert.series_id} · ${topCriticalAlert.direction}` : "Critical alert count reported by Core",
              }
            : data.core_alerts && !data.core_alerts.available
              ? {
                  level: "warning",
                  title: "Core alert evidence is unavailable",
                  detail: data.core_alerts.error || "The alert store could not be confirmed, so the absence of alerts cannot be treated as a clean state.",
                  action: "Check that Core is running and the configured alert database can be read.",
                  evidence: "Core alert feed unverified",
                }
              : (data.core_alerts?.open_count ?? 0) > 0
                ? {
                    level: "warning",
                    title: `${data.core_alerts?.open_count ?? 0} open Core alert(s) need review`,
                    detail: data.core_alerts?.alerts?.[0]?.title || "Core reports open alerts that are not critical but still require follow-up.",
                    action: "Review the active alert list and confirm the relevant source panels have recovered before closing incidents.",
                    evidence: `${data.core_alerts?.critical_count ?? 0} critical · ${data.core_alerts?.open_count ?? 0} total open`,
                  }
              : attentionSeries.length > 0
                ? {
                    level: "warning",
                    title: `${attentionSeries.length} series are stale or have never produced a point`,
                    detail: attentionSeries.slice(0, 3).map((item) => item.series_id).join(" · "),
                    action: "Inspect the affected series' endpoint, query binding, and last source timestamp. Compare source lag before tuning alert thresholds.",
                    evidence: `${freshN}/${seriesList.length} series currently fresh`,
                  }
                : delayedSeries.length > 0
                  ? {
                      level: "warning",
                      title: `${delayedSeries.length} series are delayed`,
                      detail: delayedSeries.slice(0, 3).map((item) => item.series_id).join(" · "),
                      action: "Check source publication delay and cycle timings; confirm whether the lag is expected before escalating.",
                      evidence: `${freshN} fresh · ${delayedN} delayed · ${staleN} stale/no data`,
                    }
                  : (data.summary.events_errors_15m ?? 0) > 0
                    ? {
                        level: "warning",
                        title: "Recent Collector warnings or errors were recorded",
                        detail: `${data.summary.events_errors_15m} warning/error event(s) in the last 15 minutes.`,
                        action: "Review the Collector event stream for repeated query, extraction, or persistence errors.",
                        evidence: "Event telemetry · last 15 minutes",
                      }
                    : seriesList.length > 0 && freshN === seriesList.length
                      ? {
                          level: "healthy",
                          title: "All monitored series are currently fresh",
                          detail: "The Collector heartbeat is current, the points store is readable, and no active critical Core alerts were reported.",
                          action: "Continue observing the feed. Keep source freshness and Core alert checks independent.",
                          evidence: `${freshN}/${seriesList.length} fresh · ${pendingN.toLocaleString()} pending point(s)`,
                        }
                      : {
                          level: "neutral",
                          title: "Monitoring is active; evidence is still incomplete",
                          detail: data.state_explanation || "At least one required status has not reached a conclusive state.",
                          action: "Review the heartbeat, series table, and database health panels before classifying the system.",
                          evidence: `${freshN} fresh · ${delayedN} delayed · ${staleN} stale/no data`,
                        };

  return (
    <section className="collector-page">
      <header className="collector-hero">
        <div className="collector-scanline" aria-hidden="true" />
        <div className="collector-hero-ai">
          <div className="collector-ai-top">
            <div className={"collector-ai-orb " + (telemetryHealthy ? "is-live" : processAlive ? "is-warn" : "is-off")}>
              <span /><span /><span />
              <Zap size={22} />
            </div>
            <div>
              <div className="collector-eyebrow"><span className={"collector-eyebrow-dot " + (telemetryHealthy ? "is-live" : processAlive ? "is-warning" : "")} /> AUTONOMOUS OPS <span className="collector-divider">/</span> INTELLIGENCE LAYER</div>
              <h2>Collector + Core live brain</h2>
              <p>Continuous intake, freshness scoring, and Core anomaly correlation — spikes, drops, and outages stream here the moment they open.</p>
            </div>
          </div>
          <div className="collector-ai-chips">
            <span className={telemetryHealthy ? "is-live" : ""}><Radio size={12} /> {telemetryHealthy ? "Intake online" : processAlive ? "Intake degraded" : "Intake offline"}</span>
            <span><Activity size={12} /> Grid {data?.poll_interval_seconds ?? 120}s</span>
            <span><Clock3 size={12} /> Poll {data?.poll_seconds ?? 3}s</span>
            <span className={(data?.core_alerts?.critical_count ?? 0) > 0 ? "is-crit" : ""}>
              <AlertOctagon size={12} /> Core critical {data?.core_alerts?.critical_count ?? 0}
            </span>
            <span><ShieldCheck size={12} /> Open alerts {data?.core_alerts?.open_count ?? 0}</span>
          </div>
          <div className="collector-ai-metrics">
            <div><small>FRESH SERIES</small><strong>{freshN}/{seriesList.length || 0}</strong></div>
            <div><small>QUEUE</small><strong>{pendingN.toLocaleString()}</strong></div>
            <div><small>CYCLES</small><strong>{heartbeat?.cycle_count ?? "—"}</strong></div>
            <div><small>CLOCK</small><strong className="collector-ai-clock">{liveSecond}</strong></div>
          </div>
        </div>
        <div className={"collector-state-card " + stateClass(heartbeatStatus)}>
          <div className="collector-state-orbit"><div className="collector-state-orbit-inner"><Activity size={27} /></div></div>
          <span className="collector-state-label">COLLECTOR PROCESS</span>
          <strong>{loading && !data ? "Connecting…" : stateLabel(heartbeatStatus)}</strong>
          <span className="collector-state-subtitle">
            {heartbeatStatus === "running" ? "A recent heartbeat confirms the collection loop is alive." :
              heartbeatStatus === "degraded" ? "The loop is alive, but consecutive collection cycles have failed." :
                heartbeatStatus === "stopped" ? "The collector recorded a clean stop. Start its loop to resume live collection." :
                  heartbeatStatus === "stale" ? "The last heartbeat is overdue; the loop may have stopped or become unresponsive." :
                    heartbeatStatus === "missing" ? "No process heartbeat yet. Start the collector loop to enable direct liveness monitoring." :
                      "Process liveness could not be verified from a valid heartbeat."}
          </span>
          <div className="collector-process-facts">
            <span><small>PID</small><strong>{heartbeat?.pid ?? "—"}</strong></span>
            <span><small>PHASE</small><strong>{heartbeat?.phase ?? "—"}</strong></span>
            <span><small>LAST PULSE</small><strong>{formatAge(heartbeat?.age_seconds)}</strong></span>
            <span><small>CYCLES</small><strong>{formatNumber(heartbeat?.cycle_count)}</strong></span>
          </div>
          {heartbeat?.last_cycle_counts && (
            <div className="collector-process-cycle-grid" aria-label="Latest collection cycle results">
              <span><small>PANELS RESPONDED</small><strong>{formatNumber(heartbeat.last_cycle_counts.collected)} / {formatNumber(heartbeat.last_cycle_counts.total)}</strong></span>
              <span><small>NEW POINTS</small><strong>{formatNumber(heartbeat.last_cycle_counts.new_points)}</strong></span>
              <span className={heartbeat.last_cycle_counts.failed > 0 ? "is-failed" : ""}><small>FAILED PANELS</small><strong>{formatNumber(heartbeat.last_cycle_counts.failed)}</strong></span>
              <span><small>DUPLICATES</small><strong>{formatNumber(heartbeat.last_cycle_counts.duplicates)}</strong></span>
              <span><small>WARNINGS</small><strong>{formatNumber(heartbeat.last_cycle_counts.warnings)}</strong></span>
              <span><small>CYCLE TIME</small><strong>{Number.isFinite(heartbeat.last_cycle_counts.duration_seconds) ? heartbeat.last_cycle_counts.duration_seconds.toFixed(1) + "s" : "—"}</strong></span>
            </div>
          )}
          {heartbeat?.last_error && <p className="collector-process-error">{heartbeat.last_error}</p>}
          <button className="collector-ghost-button" type="button" onClick={refresh}>
            <RefreshCw size={14} className={refreshing ? "collector-spin" : ""} /> Refresh now
          </button>
        </div>
      </header>

      {error && (
        <div className="collector-page-error" role="alert">
          <AlertOctagon size={18} /><div><strong>Collector status could not be refreshed</strong><p>{error}</p></div>
          <button type="button" onClick={refresh}>Retry</button>
        </div>
      )}


      <section className="collector-core-live" aria-label="Live Core critical alerts">
        <div className="collector-core-live-head">
          <div>
            <span className="collector-section-index">01</span>
            <h3>Core critical alerts</h3>
            <p>Live from Core worker — SPIKE_UP, SPIKE_DOWN, MISSING, and other OPEN anomalies.</p>
          </div>
          <div className="collector-core-live-badges">
            <span className={"collector-core-badge " + ((data?.core_alerts?.critical_count ?? 0) > 0 ? "is-crit" : "is-ok")}>
              Critical {data?.core_alerts?.critical_count ?? 0}
            </span>
            <span className="collector-core-badge">Open {data?.core_alerts?.open_count ?? 0}</span>
          </div>
        </div>
        {!data?.core_alerts?.available ? (
          <div className="collector-core-empty">
            <ShieldCheck size={18} />
            <p>{data?.core_alerts?.error || "Core alert store not available yet. Start Core loop to stream alerts here."}</p>
          </div>
        ) : (data.core_alerts.critical_alerts?.length ?? 0) === 0 && (data.core_alerts.alerts?.length ?? 0) === 0 ? (
          <div className="collector-core-empty is-ok">
            <CheckCircle2 size={18} />
            <p>No open Core alerts. Intelligence layer is watching every enabled series.</p>
          </div>
        ) : (
          <div className="collector-core-live-list">
            {(data.core_alerts.critical_alerts.length
              ? data.core_alerts.critical_alerts
              : data.core_alerts.alerts
            ).slice(0, 12).map((alert) => (
              <article
                key={alert.id}
                className={"collector-core-alert-card " + (String(alert.severity).toLowerCase() === "critical" ? "is-crit" : "is-warn")}
              >
                <div className="collector-core-alert-icon">
                  {String(alert.direction).includes("SPIKE") || String(alert.direction) === "MISSING"
                    ? <AlertOctagon size={16} />
                    : <AlertTriangle size={16} />}
                </div>
                <div className="collector-core-alert-body">
                  <div className="collector-core-alert-title">
                    <strong>{alert.title || alert.series_id}</strong>
                    <span>{alert.direction}</span>
                  </div>
                  <div className="collector-core-alert-meta">
                    <em>{alert.series_id}</em>
                    <span>{String(alert.severity).toUpperCase()}</span>
                    <time>{formatTime(alert.last_seen_utc)}</time>
                  </div>
                </div>
              </article>
            ))}
          </div>
        )}
      </section>

      <div className="collector-live-ribbon">
        <div className={"collector-ribbon-pulse " + (telemetryHealthy ? "is-live" : processAlive ? "is-degraded" : "")}><span /><span /><span /></div>
        <div><strong>Data pulse</strong><span>{processAlive ? "Collector heartbeat is current; persisted source-data freshness is measured independently." : confirmedActivity ? "A source point exists, but the collector process has no fresh heartbeat." : "Waiting for the first recorded point and a fresh process heartbeat."}</span></div>
        <div className="collector-ribbon-latest"><small>LATEST SOURCE POINT</small><strong>{formatTime(summary?.latest_point_iran)}</strong><span>{formatAge(summary?.latest_point_age_seconds)} old</span></div>
      </div>


      <div className="collector-intel-console" aria-label="Live collector intelligence">
        <div className="collector-intel-left">
          <div className="collector-intel-clock">
            <span className="collector-intel-kicker">NEURAL INTAKE CLOCK</span>
            <strong>{liveSecond}</strong>
            <small>Local browser time · pulse #{tick}</small>
          </div>
          <div className="collector-intel-bars">
            <div className="collector-intel-bar">
              <span>Fresh</span>
              <div><i style={{ width: seriesList.length ? (freshN / seriesList.length) * 100 + "%" : "0%" }} /></div>
              <em>{freshN}</em>
            </div>
            <div className="collector-intel-bar is-warn">
              <span>Delayed</span>
              <div><i style={{ width: seriesList.length ? (delayedN / seriesList.length) * 100 + "%" : "0%" }} /></div>
              <em>{delayedN}</em>
            </div>
            <div className="collector-intel-bar is-bad">
              <span>Stale / never</span>
              <div><i style={{ width: seriesList.length ? (staleN / seriesList.length) * 100 + "%" : "0%" }} /></div>
              <em>{staleN}</em>
            </div>
          </div>
          <div className="collector-intel-metrics">
            <div><small>QUEUE</small><strong>{pendingN.toLocaleString()}</strong></div>
            <div><small>CYCLES</small><strong>{heartbeat?.cycle_count ?? "—"}</strong></div>
            <div><small>PHASE</small><strong>{heartbeat?.phase ?? "—"}</strong></div>
            <div><small>PID</small><strong>{heartbeat?.pid ?? "—"}</strong></div>
          </div>
        </div>
        <div className="collector-intel-right">
          <div className="collector-intel-right-head">
            <span className="collector-intel-kicker">SERIES INTELLIGENCE FEED</span>
            <span className={"collector-intel-status " + (telemetryHealthy ? "is-live" : processAlive ? "is-warn" : "is-bad")}>
              {telemetryHealthy ? "AUTONOMOUS" : processAlive ? "DEGRADED" : "NO HEARTBEAT"}
            </span>
          </div>
          <div className="collector-intel-feed">
            {liveFeed.length === 0 ? (
              <div className="collector-intel-feed-empty">
                <Zap size={18} />
                <p>Waiting for series telemetry… Start collector loop to stream intake states here.</p>
              </div>
            ) : (
              liveFeed.map((series) => (
                <div className="collector-intel-feed-row" key={series.series_id}>
                  <span className={"collector-intel-dot " + series.status} />
                  <strong title={series.series_id}>{series.series_id}</strong>
                  <em>{series.last_point_iran || "—"}</em>
                  <span>{formatAge(series.age_seconds)}</span>
                  <b className={series.status}>{series.status}</b>
                </div>
              ))
            )}
          </div>
        </div>
      </div>

      <section className={`collector-diagnostic-insight is-${diagnosticInsight.level}`} aria-live="polite" aria-label="Live operational diagnostic insight">
        <div className="collector-insight-icon">
          {diagnosticInsight.level === "critical" ? <AlertOctagon size={19} /> :
            diagnosticInsight.level === "warning" ? <AlertTriangle size={19} /> :
              diagnosticInsight.level === "healthy" ? <CheckCircle2 size={19} /> : <Activity size={19} />}
        </div>
        <div className="collector-insight-copy">
          <div className="collector-insight-topline">
            <span>LIVE DIAGNOSTIC INSIGHT</span>
            <small>{refreshing ? "Evaluating latest frame…" : `Updated ${formatTime(data?.generated_at_utc)}`}</small>
          </div>
          <h3>{diagnosticInsight.title}</h3>
          <p>{diagnosticInsight.detail}</p>
          <div className="collector-insight-action"><Zap size={14} /><span><strong>Suggested next step:</strong> {diagnosticInsight.action}</span></div>
        </div>
        <div className="collector-insight-evidence">
          <small>SUPPORTING EVIDENCE</small>
          <strong>{diagnosticInsight.evidence}</strong>
          <span>Derived from current heartbeat, data freshness, store health and Core alert telemetry.</span>
        </div>
      </section>

      <div className="collector-kpi-grid">
        <article className="collector-kpi collector-kpi-blue">
          <div className="collector-kpi-icon"><Gauge size={18} /></div><span className="collector-kpi-label">Fresh series</span>
          <strong>{formatNumber(summary?.fresh_series)} <small>/ {formatNumber(summary?.enabled_series)}</small></strong>
          <div className="collector-progress"><span style={{ width: summary?.enabled_series ? Math.min(100, (summary.fresh_series / summary.enabled_series) * 100) + "%" : "0%" }} /></div>
          <span className="collector-kpi-hint">Within configured freshness budget</span>
        </article>
        <article className="collector-kpi collector-kpi-teal">
          <div className="collector-kpi-icon"><Database size={18} /></div><span className="collector-kpi-label">Points stored</span>
          <strong>{formatNumber(summary?.points_total)}</strong><span className="collector-kpi-hint">{formatNumber(summary?.points_processed)} processed · {formatNumber(summary?.points_pending)} pending</span>
        </article>
        <article className="collector-kpi collector-kpi-amber">
          <div className="collector-kpi-icon"><Clock3 size={18} /></div><span className="collector-kpi-label">Delayed / stale</span>
          <strong>{formatNumber((summary?.delayed_series ?? 0) + (summary?.stale_series ?? 0))}</strong><span className="collector-kpi-hint">{summary?.delayed_series ?? 0} delayed · {summary?.stale_series ?? 0} stale</span>
        </article>
        <article className={"collector-kpi " + ((summary?.events_errors_15m ?? 0) > 0 ? "collector-kpi-danger" : "collector-kpi-neutral")}>
          <div className="collector-kpi-icon"><AlertTriangle size={18} /></div><span className="collector-kpi-label">Warnings / errors · 15m</span>
          <strong>{formatNumber(summary?.events_errors_15m)}</strong><span className="collector-kpi-hint">{(summary?.events_errors_15m ?? 0) > 0 ? "Review the event stream below" : "No warning/error event recorded in this window"}</span>
        </article>
      </div>

      <div className="collector-workflow-panel">
        <div className="collector-section-heading"><div><span className="collector-section-index">01</span><div><h3>Collection pipeline</h3><p>Visibility into each stage, with real data-store checks.</p></div></div><span className="collector-auto-tag"><span /> AUTO-REFRESH</span></div>
        <div className="collector-pipeline">
          <article className="collector-pipeline-step">
            <div className="collector-step-icon"><Server size={19} /></div><span className="collector-step-num">STEP 01</span><strong>Grafana source</strong><p>Configured endpoints and query schedules</p><span className="collector-step-status"><CheckCircle2 size={13} /> {formatNumber(summary?.enabled_series)} enabled series</span>
          </article>
          <div className="collector-pipeline-connector"><span /><span /><span /></div>
          <article className="collector-pipeline-step">
            <div className="collector-step-icon"><Zap size={19} /></div><span className="collector-step-num">STEP 02</span><strong>Point collection</strong><p>Freshness inferred from latest persisted source timestamps</p><span className={"collector-step-status " + ((summary?.stale_series ?? 0) > 0 ? "is-warn" : "")}><Activity size={13} /> {formatNumber(summary?.fresh_series)} fresh now</span>
          </article>
          <div className="collector-pipeline-connector"><span /><span /><span /></div>
          <article className="collector-pipeline-step">
            <div className="collector-step-icon"><Database size={19} /></div><span className="collector-step-num">STEP 03</span><strong>SQLite point bus</strong><p>{data?.stores.points.readable ? "Store opens successfully in read-only mode" : "Store health is not confirmed"}</p><span className={"collector-step-status " + (data?.stores.points.readable ? "" : "is-bad")}>{data?.stores.points.readable ? <CheckCircle2 size={13} /> : <WifiOff size={13} />} {data?.stores.points.readable ? "Readable" : "Unavailable"}</span>
          </article>
          <div className="collector-pipeline-connector"><span /><span /><span /></div>
          <article className="collector-pipeline-step">
            <div className="collector-step-icon"><ShieldCheck size={19} /></div><span className="collector-step-num">STEP 04</span><strong>Event telemetry</strong><p>Collection lifecycle, warnings, errors, and extraction issues</p><span className={"collector-step-status " + (data?.stores.events.readable ? "" : "is-bad")}>{data?.stores.events.readable ? <CheckCircle2 size={13} /> : <WifiOff size={13} />} {data?.stores.events.readable ? "Readable" : "Unavailable"}</span>
          </article>
        </div>
        <div className="collector-truth-note"><Wifi size={15} /><p><strong>Operational honesty:</strong> {data?.state_explanation ?? "Collector state is inferred from persisted telemetry."}</p></div>
      </div>

      <div className="collector-detail-grid">
        <section className="collector-panel collector-series-panel">
          <div className="collector-panel-head"><div><span className="collector-section-index">02</span><div><h3>Series freshness</h3><p>Per-series status, last data time, and queue counts.</p></div></div><span className="collector-count-pill">{filteredSeries.length} / {data?.series.length ?? 0}</span></div>
          <div className="collector-series-tools">
            <label className="collector-search"><Search size={15} /><input value={search} onChange={(event) => setSearch(event.target.value)} placeholder="Find a series or endpoint…" aria-label="Search collector series" /></label>
            <div className="collector-filter-row">
              {(["all", "fresh", "delayed", "stale", "never_seen"] as SeriesFilter[]).map((item) => (
                <button key={item} type="button" className={filter === item ? "active" : ""} onClick={() => setFilter(item)} aria-pressed={filter === item}>{item === "all" ? "All" : item === "never_seen" ? "No data" : stateLabel(item)}</button>
              ))}
            </div>
          </div>
          <div className="collector-series-table-wrap">
            <table className="collector-series-table">
              <thead><tr><th>Series / endpoint</th><th>Freshness</th><th>Last source point</th><th>Age</th><th>Points</th><th>Pending</th></tr></thead>
              <tbody>
                {filteredSeries.length === 0 ? (
                  <tr><td colSpan={6} className="collector-empty-cell">{loading ? "Loading configured series…" : "No series match this filter."}</td></tr>
                ) : filteredSeries.map((series) => (
                  <tr key={series.series_id}>
                    <td><strong>{series.series_id}</strong><small>{series.endpoint ?? "main"} · table {series.table}</small>{series.error && <small className="collector-row-error">{series.error}</small>}</td>
                    <td><span className={"collector-series-status " + stateClass(series.status)}><i />{stateLabel(series.status)}</span></td>
                    <td>{formatTime(series.last_point_iran)}</td>
                    <td className="collector-tabular">{formatAge(series.age_seconds)}</td>
                    <td className="collector-tabular">{formatNumber(series.total)}</td>
                    <td className={"collector-tabular " + (series.pending > 0 ? "collector-pending" : "")}>{formatNumber(series.pending)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>

        <section className="collector-panel collector-events-panel">
          <div className="collector-panel-head"><div><span className="collector-section-index">03</span><div><h3>Collector event stream</h3><p>Latest persisted operational signals.</p></div></div><span className="collector-count-pill">{data?.recent_events.length ?? 0}</span></div>
          {!data?.stores.events.readable ? (
            <div className="collector-events-empty"><WifiOff size={22} /><strong>Event store unavailable</strong><p>{data?.stores.events.error ?? "No event database is available to read."}</p></div>
          ) : (data?.recent_events.length ?? 0) === 0 ? (
            <div className="collector-events-empty"><Activity size={22} /><strong>No events recorded yet</strong><p>The point timestamp and freshness metrics remain available independently.</p></div>
          ) : (
            <div className="collector-event-stream">
              {data?.recent_events.map((event) => (
                <article key={event.id} className="collector-event-row">
                  <span className={"collector-event-mark " + eventClass(event.level)}>{["error", "critical", "fatal"].includes(event.level.toLowerCase()) ? <AlertOctagon size={15} /> : ["warn", "warning"].includes(event.level.toLowerCase()) ? <AlertTriangle size={15} /> : <Activity size={15} />}</span>
                  <div className="collector-event-copy"><div className="collector-event-title"><strong>{event.event_type.replaceAll("_", " ")}</strong><time>{formatTime(event.created_at_utc)}</time></div><p>{event.message || "No message supplied."}</p><small>{event.series_id || "COLLECTOR"} · #{event.id}</small></div>
                  <span className={"collector-event-level " + eventClass(event.level)}>{event.level.toUpperCase()}</span>
                </article>
              ))}
            </div>
          )}
        </section>
      </div>
    </section>
  );
}
