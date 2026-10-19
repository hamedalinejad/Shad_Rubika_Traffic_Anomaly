import { useEffect, useMemo, useState } from "react";
import {
  Activity,
  AlertOctagon,
  AlertTriangle,
  Bell,
  CheckCircle2,
  Clock3,
  Download,
  RefreshCw,
  ShieldCheck,
  TrendingDown,
  TrendingUp,
  Wifi,
  WifiOff,
} from "lucide-react";
import {
  Area,
  CartesianGrid,
  ComposedChart,
  Line,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import { errorMessage, fetchJson, isAbortError } from "./api/client";
import "./ShadRubikaDashboard.css";

type DetectorStatus = "HIGH" | "LOW" | "OK" | "SKIP" | string;

interface DetectorHit {
  status: DetectorStatus;
  metric: number | null;
  display_metric?: string;
  reason: string;
}

interface BaselineStats {
  count: number;
  median: number | null;
  mad: number | null;
  mean: number | null;
  std: number | null;
  p10: number | null;
  p25: number | null;
  p75: number | null;
  p90: number | null;
  iqr: number | null;
  min: number | null;
  max: number | null;
  status: string;
}

interface LiveDetection {
  alert: boolean;
  label: string;
  severity: string;
  direction: string;
  agree: number;
  min_methods_agree: number;
  detectors: Record<string, DetectorHit>;
  reasons: string[];
  deviation_pct: number | null;
  robust_z: number | null;
  robust_z_display: string;
  baseline_median: number | null;
  delta_from_median: number | null;
}

interface LivePoint {
  id: number;
  series_id: string;
  timestamp_ms: number;
  value: number;
  source: string;
  processed: boolean;
  collected_at_utc: string;
  datetime_iran: string;
  label_iran: string;
  weekday_index: number;
  slot_index: number;
  age_seconds: number;
  baseline_ready: boolean;
  baseline: BaselineStats | null;
  detection: LiveDetection;
  neighbor_alarm_count: number;
}

interface OperationalEvent {
  id: string;
  title: string;
  source: string;
  time: string;
  status: string;
  description: string;
  value: string;
}

interface StoredAlert {
  id: number;
  series_id: string;
  direction: string;
  severity: string;
  status: string;
  title: string;
  first_seen_utc: string;
  last_seen_utc: string;
  resolved_at_utc: string;
}

interface DashboardResponse {
  generated_at_utc: string;
  series_id: string;
  poll_seconds: number;
  freshness_threshold_seconds: number;
  points: LivePoint[];
  latest: LivePoint | null;
  recent_alarms: LivePoint[];
  persisted_core_alerts: StoredAlert[];
  core_alerts_available: boolean;
  collector_events: OperationalEvent[];
  collector_events_available: boolean;
  collector_events_error: string | null;
  core_alert_error: string | null;
  baseline: {
    available: boolean;
    path: string;
    rows: number;
    error: string | null;
    min_samples_ready: number;
  };
  thresholds: {
    high_pct: number;
    low_pct: number;
    robust_z: number;
    min_methods_agree: number;
  };
  summary: {
    points: number;
    alarms: number;
    critical: number;
    warning: number;
    latest_alert: boolean;
    latest_status: string;
    latest_age_seconds: number | null;
  };
}

type TableFilter = "all" | "alarms";

const REFRESH_MS = 5_000;

function rawNumber(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return "—";
  return Math.round(value).toLocaleString("en-US");
}

function compactNumber(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return "—";
  const abs = Math.abs(value);
  if (abs >= 1e12) return (value / 1e12).toFixed(2) + "T";
  if (abs >= 1e9) return (value / 1e9).toFixed(2) + "B";
  if (abs >= 1e6) return (value / 1e6).toFixed(2) + "M";
  if (abs >= 1e3) return (value / 1e3).toFixed(1) + "K";
  return Math.round(value).toLocaleString("en-US");
}

function signedPct(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return "—";
  return (value > 0 ? "+" : "") + value.toFixed(2) + "%";
}

function signedRaw(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return "—";
  const sign = value > 0 ? "+" : "";
  return sign + rawNumber(value);
}

function formatWhen(value: string): string {
  if (!value) return "—";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return new Intl.DateTimeFormat("en-GB", {
    timeZone: "Asia/Tehran",
    day: "2-digit",
    month: "short",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hour12: false,
  }).format(date);
}

function formatAge(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined || !Number.isFinite(seconds)) return "—";
  if (seconds < 60) return Math.round(seconds) + " sec";
  const minutes = seconds / 60;
  return minutes < 60 ? minutes.toFixed(1) + " min" : (minutes / 60).toFixed(1) + " hr";
}

function statusText(point: LivePoint | null): string {
  if (!point) return "NO DATA";
  if (point.detection.label === "NO_BASELINE") return "BASELINE MISSING";
  if (point.detection.label === "DISABLED") return "POLICY DISABLED";
  if (point.detection.alert && point.detection.severity === "critical") return "CRITICAL ALARM";
  if (point.detection.alert) return "WARNING ALARM";
  return "NORMAL";
}

function statusClass(point: LivePoint | null): string {
  if (!point || point.detection.label === "NO_BASELINE") return "sr-status sr-status-unknown";
  if (point.detection.label === "DISABLED") return "sr-status sr-status-unknown";
  if (point.detection.alert && point.detection.severity === "critical") return "sr-status sr-status-critical";
  if (point.detection.alert) return "sr-status sr-status-warning";
  return "sr-status sr-status-normal";
}

function detectorName(key: string): string {
  const names: Record<string, string> = {
    l1_pct: "L1 · Percent deviation",
    l2_robust_z: "L2 · Robust Z (MAD)",
    l3_quantile: "L3 · P10–P90 band",
  };
  return names[key] ?? key;
}

function detectorThreshold(key: string, thresholds: DashboardResponse["thresholds"]): string {
  if (key === "l1_pct") {
    return "HIGH ≥ +" + thresholds.high_pct + "% · LOW ≤ " + thresholds.low_pct + "%";
  }
  if (key === "l2_robust_z") return "Robust Z ≥ " + thresholds.robust_z;
  if (key === "l3_quantile") return "Outside P10–P90";
  return "—";
}

function statusBadge(status: string): string {
  if (status === "HIGH" || status === "LOW" || status === "ANOMALY_HIGH" || status === "ANOMALY_LOW" || status === "ANOMALY_MIXED") {
    return "sr-badge sr-badge-alarm";
  }
  if (status === "SKIP" || status === "NO_BASELINE" || status === "BASELINE_INSUFFICIENT") {
    return "sr-badge sr-badge-unknown";
  }
  return "sr-badge sr-badge-normal";
}

function exportRows(rows: LivePoint[]): void {
  if (!rows.length) return;
  const header = [
    "timestamp_iran", "timestamp_ms", "value_raw", "baseline_status", "baseline_count",
    "baseline_median", "delta_from_median", "deviation_pct", "robust_z", "l1_status",
    "l2_status", "l3_status", "alert", "severity", "label", "agreement",
    "neighbor_alarm_count", "reasons",
  ];
  const cells = (row: LivePoint): unknown[] => [
    row.datetime_iran,
    row.timestamp_ms,
    row.value,
    row.baseline?.status ?? "MISSING",
    row.baseline?.count ?? "",
    row.baseline?.median ?? "",
    row.detection.delta_from_median ?? "",
    row.detection.deviation_pct ?? "",
    row.detection.robust_z_display,
    row.detection.detectors.l1_pct?.status ?? "",
    row.detection.detectors.l2_robust_z?.status ?? "",
    row.detection.detectors.l3_quantile?.status ?? "",
    row.detection.alert,
    row.detection.severity,
    row.detection.label,
    row.detection.agree,
    row.neighbor_alarm_count,
    row.detection.reasons.join(" | "),
  ];
  const escape = (value: unknown) => '"' + String(value ?? "").replace(/"/g, '""') + '"';
  const csv = [
    header.map(escape).join(","),
    ...rows.map((row) => cells(row).map(escape).join(",")),
  ].join("\r\n");
  const blob = new Blob(["\uFEFF", csv], { type: "text/csv;charset=utf-8;" });
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = "shad-rubika-live-baseline-comparison.csv";
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  URL.revokeObjectURL(url);
}

export default function ShadRubikaDashboard() {
  const [data, setData] = useState<DashboardResponse | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [refreshToken, setRefreshToken] = useState(0);
  const [filter, setFilter] = useState<TableFilter>("all");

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
        const result = await fetchJson<DashboardResponse>(
          "/api/shad-rubika/dashboard?limit=120",
          controller.signal,
        );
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

  const latest = data?.latest ?? null;
  const points = data?.points ?? [];
  const chartData = useMemo(
    () => points.map((point) => ({
      time: point.label_iran,
      fullTime: point.datetime_iran,
      traffic: point.value,
      median: point.baseline?.median ?? null,
      p10: point.baseline?.p10 ?? null,
      p90: point.baseline?.p90 ?? null,
      alert: point.detection.alert,
    })),
    [points],
  );
  const tableRows = useMemo(() => {
    const rows = filter === "alarms" ? points.filter((point) => point.detection.alert) : points;
    return [...rows].reverse();
  }, [points, filter]);
  const alarmCount = data?.summary.alarms ?? 0;
  const age = latest?.age_seconds ?? null;
  const thresholdAge = data?.freshness_threshold_seconds ?? 360;
  const stale = age !== null && age > thresholdAge;
  const lastValue = latest?.value ?? null;
  const median = latest?.baseline?.median ?? null;
  const deviation = latest?.detection.deviation_pct ?? null;
  const isAlarm = Boolean(latest?.detection.alert);
  const statusKnown = Boolean(latest && latest.detection.label !== "NO_BASELINE" && latest.detection.label !== "DISABLED");
  const activeCoreAlerts = data?.persisted_core_alerts ?? [];

  return (
    <section className="sr-dashboard">
      <div className="sr-page-heading">
        <div className="sr-heading-copy">
          <span className="sr-eyebrow"><Activity size={14} /> LIVE SERVICE MONITOR</span>
          <h2>SHAD + RUBIKA · Traffic baseline</h2>
          <p>Live traffic compared with its matching weekday and 2-minute baseline slot. All displayed traffic values remain in the source's raw unit.</p>
        </div>
        <div className="sr-heading-actions">
          <span className="sr-updated"><Clock3 size={14} /> Updated {formatWhen(data?.generated_at_utc ?? "")}</span>
          <button className="sr-button" type="button" onClick={() => setRefreshToken((value) => value + 1)}>
            <RefreshCw size={15} className={refreshing ? "sr-spin" : ""} /> Refresh
          </button>
          <button className="sr-button sr-button-primary" type="button" disabled={!points.length} onClick={() => exportRows(points)}>
            <Download size={15} /> Export comparison
          </button>
        </div>
      </div>

      {error && (
        <div className="sr-error">
          <AlertOctagon size={18} />
          <div><strong>Dashboard API could not load.</strong><span>{error}</span></div>
          <button type="button" onClick={() => setRefreshToken((value) => value + 1)}>Retry</button>
        </div>
      )}

      <div className="sr-service-strip">
        <span className="sr-service-dot" />
        <span><strong>Series:</strong> {data?.series_id ?? "SHAD_RUBIKA_TRAFFIC"}</span>
        <span><strong>Refresh:</strong> every {data?.poll_seconds ?? 5}s</span>
        <span><strong>Baseline rows:</strong> {data?.baseline.rows.toLocaleString() ?? "—"}</span>
        <span className={data?.baseline.available ? "sr-inline-ok" : "sr-inline-bad"}>
          {data?.baseline.available ? <ShieldCheck size={14} /> : <AlertTriangle size={14} />}
          {data?.baseline.available ? "Baseline loaded" : "Baseline unavailable"}
        </span>
      </div>

      {!data?.baseline.available && (
        <div className="sr-notice sr-notice-warning">
          <AlertTriangle size={18} />
          <div>
            <strong>Baseline comparison is not available yet</strong>
            <p>{data?.baseline.error ?? "Waiting for the dashboard API."} The page will not invent baseline values or silently mark points as normal.</p>
            <code>{data?.baseline.path ?? "data/baseline/baseline_current.csv"}</code>
          </div>
        </div>
      )}

      <div className="sr-kpi-grid">
        <article className="sr-kpi sr-kpi-status">
          <div className="sr-kpi-label">Latest assessment <span className={statusClass(latest)}>{statusText(latest)}</span></div>
          <strong className="sr-kpi-value sr-kpi-status-value">{latest?.detection.label ?? (loading ? "Loading…" : "NO DATA")}</strong>
          <span className="sr-kpi-hint">{latest?.datetime_iran ?? "Waiting for a SHAD/RUBIKA point"}</span>
        </article>
        <article className="sr-kpi">
          <div className="sr-kpi-label">Latest raw traffic <Activity size={15} /></div>
          <strong className="sr-kpi-value">{lastValue === null ? "—" : rawNumber(lastValue)}</strong>
          <span className="sr-kpi-hint">Source value · no unit conversion</span>
        </article>
        <article className="sr-kpi">
          <div className="sr-kpi-label">Matching baseline median <ShieldCheck size={15} /></div>
          <strong className="sr-kpi-value">{median === null ? "—" : rawNumber(median)}</strong>
          <span className="sr-kpi-hint">{latest?.baseline ? "N=" + latest.baseline.count + " historical samples" : "No matching READY slot"}</span>
        </article>
        <article className={"sr-kpi " + (deviation !== null && (deviation >= (data?.thresholds.high_pct ?? 15) || deviation <= (data?.thresholds.low_pct ?? -20)) ? "sr-kpi-attention" : "")}>
          <div className="sr-kpi-label">Deviation from median {deviation !== null && deviation >= 0 ? <TrendingUp size={15} /> : <TrendingDown size={15} />}</div>
          <strong className="sr-kpi-value">{signedPct(deviation)}</strong>
          <span className="sr-kpi-hint">Absolute delta: {signedRaw(latest?.detection.delta_from_median)}</span>
        </article>
        <article className={"sr-kpi " + (stale ? "sr-kpi-attention" : "")}>
          <div className="sr-kpi-label">Source-point age {stale ? <WifiOff size={15} /> : <Wifi size={15} />}</div>
          <strong className="sr-kpi-value">{formatAge(age)}</strong>
          <span className="sr-kpi-hint">{stale ? "Older than the " + formatAge(thresholdAge) + " freshness threshold" : "Freshness threshold: " + formatAge(thresholdAge) + " (expected lag + retry tolerance)"}</span>
        </article>
        <article className={"sr-kpi " + (alarmCount ? "sr-kpi-attention" : "")}>
          <div className="sr-kpi-label">Alarm points in loaded window <Bell size={15} /></div>
          <strong className="sr-kpi-value">{alarmCount.toLocaleString()}</strong>
          <span className="sr-kpi-hint">{data?.summary.critical ?? 0} critical · {data?.summary.warning ?? 0} warning, among {points.length} points</span>
        </article>
      </div>

      <div className="sr-main-grid">
        <section className="sr-panel sr-chart-panel">
          <div className="sr-panel-heading">
            <div><h3>Live traffic vs baseline</h3><p>Latest {points.length} observations · Iran local time · refreshes every 5 seconds</p></div>
            <span className={isAlarm ? "sr-live-tag sr-live-alarm" : statusKnown ? "sr-live-tag" : "sr-live-tag sr-live-unknown"}><span /> {isAlarm ? "ALARM ON CURRENT POINT" : statusKnown ? "CURRENT POINT NOT IN ALARM" : "ALARM STATUS UNKNOWN"}</span>
          </div>
          <div className="sr-chart-legend">
            <span><i className="sr-legend-traffic" /> Actual traffic</span>
            <span><i className="sr-legend-median" /> Slot median</span>
            <span><i className="sr-legend-band" /> P10 / P90 reference band</span>
          </div>
          <div className="sr-chart">
            {chartData.length === 0 ? (
              <div className="sr-empty"><Activity size={28} /><p>{loading ? "Loading live points…" : "No SHAD/RUBIKA points in the configured points database."}</p></div>
            ) : (
              <ResponsiveContainer width="100%" height="100%">
                <ComposedChart data={chartData} margin={{ top: 12, right: 18, left: 4, bottom: 6 }}>
                  <CartesianGrid stroke="#e5eaf2" vertical={false} />
                  <XAxis dataKey="time" tick={{ fill: "#64748b", fontSize: 10 }} axisLine={false} tickLine={false} minTickGap={28} />
                  <YAxis tick={{ fill: "#64748b", fontSize: 10 }} axisLine={false} tickLine={false} width={74} tickFormatter={(value: number) => compactNumber(value)} />
                  <Tooltip
                    contentStyle={{ background: "#fff", border: "1px solid #e2e8f0", borderRadius: 10, boxShadow: "0 8px 24px rgba(15,23,42,0.08)" }}
                    formatter={(value, name) => [typeof value === "number" ? rawNumber(value) : String(value ?? "—"), String(name)]}
                    labelFormatter={(_, payload) => payload?.[0]?.payload?.fullTime ?? ""}
                  />
                  <Area type="monotone" dataKey="traffic" name="Actual traffic" stroke="#2563eb" strokeWidth={2.4} fill="#93c5fd" fillOpacity={0.14} isAnimationActive={false} connectNulls={false} />
                  <Line type="monotone" dataKey="median" name="Baseline median" stroke="#0f766e" strokeWidth={2} dot={false} connectNulls={false} isAnimationActive={false} />
                  <Line type="monotone" dataKey="p90" name="P90 upper band" stroke="#d97706" strokeWidth={1.2} strokeDasharray="5 4" dot={false} connectNulls={false} isAnimationActive={false} />
                  <Line type="monotone" dataKey="p10" name="P10 lower band" stroke="#d97706" strokeWidth={1.2} strokeDasharray="5 4" dot={false} connectNulls={false} isAnimationActive={false} />
                </ComposedChart>
              </ResponsiveContainer>
            )}
          </div>
          <div className="sr-chart-footnote">The median and P10/P90 are looked up separately for each point's Saturday-based weekday and 2-minute slot. Missing or insufficient baseline slots remain unclassified.</div>
        </section>

        <section className="sr-panel sr-current-panel">
          <div className="sr-panel-heading"><div><h3>Why is this point alarming?</h3><p>Detector-by-detector explanation for the latest sample</p></div></div>
          {latest ? (
            <>
              <div className={statusClass(latest) + " sr-current-state"}>{latest.detection.alert ? <AlertTriangle size={17} /> : latest.detection.label === "NORMAL" ? <CheckCircle2 size={17} /> : <Activity size={17} />}{statusText(latest)}</div>
              <div className="sr-current-metrics">
                <div><span>Detector agreement</span><strong>{latest.detection.agree} / {latest.detection.min_methods_agree} required</strong></div>
                <div><span>Neighbor alarms (±3 samples)</span><strong>{latest.neighbor_alarm_count}</strong></div>
                <div><span>Baseline sample count</span><strong>{latest.baseline?.count ?? "—"}</strong></div>
              </div>
              <div className="sr-detector-list">
                {Object.entries(latest.detection.detectors).map(([key, hit]) => (
                  <article className="sr-detector-row" key={key}>
                    <div className="sr-detector-top"><strong>{detectorName(key)}</strong><span className={statusBadge(hit.status)}>{hit.status}</span></div>
                    <span className="sr-detector-threshold">{detectorThreshold(key, data?.thresholds ?? { high_pct: 15, low_pct: -20, robust_z: 2.5, min_methods_agree: 2 })}</span>
                    <p>{hit.reason}</p>
                  </article>
                ))}
              </div>
              <div className="sr-reason-box">
                <strong>{latest.detection.alert ? "Alarm decision" : "Assessment explanation"}</strong>
                {latest.detection.reasons.map((reason, index) => <p key={"reason-" + index}>{reason}</p>)}
                {latest.detection.alert && <p className="sr-policy-note">Policy: {latest.detection.agree} detector(s) agree; the configured minimum is {latest.detection.min_methods_agree}. Severity is {latest.detection.severity}.</p>}
              </div>
            </>
          ) : (
            <div className="sr-empty"><Activity size={28} /><p>Waiting for a live point.</p></div>
          )}
        </section>
      </div>

      <section className="sr-panel sr-table-panel">
        <div className="sr-panel-heading sr-table-heading">
          <div><h3>Numeric point-by-point comparison</h3><p>Every row shows the actual point, exact matching baseline and why the policy did or did not alarm.</p></div>
          <div className="sr-table-actions">
            <div className="sr-filter-tabs">
              <button type="button" className={filter === "all" ? "active" : ""} onClick={() => setFilter("all")}>All points ({points.length})</button>
              <button type="button" className={filter === "alarms" ? "active" : ""} onClick={() => setFilter("alarms")}>Alarm points ({alarmCount})</button>
            </div>
            <button className="sr-button" type="button" disabled={!points.length} onClick={() => exportRows(points)}><Download size={14} /> CSV</button>
          </div>
        </div>
        <div className="sr-table-wrap">
          <table className="sr-table">
            <thead><tr>
              <th>Time (Iran)</th><th>Actual value</th><th>Baseline median</th><th>Δ value</th><th>Δ %</th>
              <th>L1 %</th><th>L2 robust Z</th><th>L3 band</th><th>Agreement</th><th>Alarm</th><th>Reason / context</th>
            </tr></thead>
            <tbody>
              {tableRows.length === 0 ? (
                <tr><td colSpan={11} className="sr-table-empty">{loading ? "Loading comparison…" : filter === "alarms" ? "No derived alarm points in the loaded window." : "No points are available."}</td></tr>
              ) : tableRows.map((point) => (
                <tr key={point.id} className={point.detection.alert ? "sr-row-alarm" : ""}>
                  <td><strong>{point.datetime_iran}</strong><small>slot {point.slot_index} · weekday {point.weekday_index}</small></td>
                  <td className="sr-number">{rawNumber(point.value)}</td>
                  <td className="sr-number">{rawNumber(point.baseline?.median)}</td>
                  <td className={"sr-number " + ((point.detection.delta_from_median ?? 0) > 0 ? "sr-positive" : (point.detection.delta_from_median ?? 0) < 0 ? "sr-negative" : "")}>{signedRaw(point.detection.delta_from_median)}</td>
                  <td className={"sr-number " + ((point.detection.deviation_pct ?? 0) >= 0 ? "sr-positive" : "sr-negative")}>{signedPct(point.detection.deviation_pct)}</td>
                  <td><span className={statusBadge(point.detection.detectors.l1_pct?.status ?? "SKIP")}>{point.detection.detectors.l1_pct?.status ?? "SKIP"}</span></td>
                  <td><span className={statusBadge(point.detection.detectors.l2_robust_z?.status ?? "SKIP")}>{point.detection.detectors.l2_robust_z?.status ?? "SKIP"}</span><small>Z={point.detection.robust_z_display}</small></td>
                  <td><span className={statusBadge(point.detection.detectors.l3_quantile?.status ?? "SKIP")}>{point.detection.detectors.l3_quantile?.status ?? "SKIP"}</span></td>
                  <td>{point.detection.agree}/{point.detection.min_methods_agree}</td>
                  <td><span className={point.detection.alert ? "sr-badge sr-badge-alarm" : point.detection.label === "NO_BASELINE" ? "sr-badge sr-badge-unknown" : "sr-badge sr-badge-normal"}>{point.detection.alert ? point.detection.severity.toUpperCase() : point.detection.label === "NO_BASELINE" ? "NO BASELINE" : "NO"}</span></td>
                  <td className="sr-reason-cell">{point.detection.reasons.join(" · ")}{point.neighbor_alarm_count > 0 ? " · " + point.neighbor_alarm_count + " adjacent alarm(s)" : ""}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>

      <div className="sr-alert-grid">
        <section className="sr-panel">
          <div className="sr-panel-heading"><div><h3>Recent derived alarm events</h3><p>Recomputed for the loaded traffic points using Core thresholds.</p></div><span className="sr-count-tag">{data?.recent_alarms.length ?? 0}</span></div>
          <div className="sr-event-list">
            {(data?.recent_alarms ?? []).length === 0 ? (
              <div className="sr-empty sr-empty-small"><CheckCircle2 size={24} /><p>No detector-policy alarms in the currently loaded window.</p></div>
            ) : data?.recent_alarms.map((point) => (
              <article key={point.id} className="sr-event">
                <span className={point.detection.severity === "critical" ? "sr-event-icon sr-event-critical" : "sr-event-icon sr-event-warning"}>{point.detection.severity === "critical" ? <AlertOctagon size={17} /> : <AlertTriangle size={17} />}</span>
                <div><div className="sr-event-title"><strong>{point.detection.label}</strong><span>{point.datetime_iran}</span></div><p>Actual {rawNumber(point.value)} vs median {rawNumber(point.baseline?.median)} ({signedPct(point.detection.deviation_pct)}); {point.detection.agree} detectors agreed.</p><small>{point.detection.reasons.join(" · ")}</small></div>
              </article>
            ))}
          </div>
        </section>

        <section className="sr-panel">
          <div className="sr-panel-heading"><div><h3>Persisted Core alerts</h3><p>Real alert records from the Core alert store, distinct from this page's live calculation.</p></div><span className="sr-count-tag">{activeCoreAlerts.length} open</span></div>
          {!data?.core_alerts_available ? (
            <div className="sr-empty sr-empty-small"><Bell size={24} /><p>Core alert store is not available yet. Live baseline checks on this page are display assessments; they do not create or resolve Core alerts.</p>{data?.core_alert_error && <small>{data.core_alert_error}</small>}</div>
          ) : activeCoreAlerts.length === 0 ? (
            <div className="sr-empty sr-empty-small"><CheckCircle2 size={24} /><p>Core alert store is readable; no open persisted SHAD/RUBIKA alerts were returned.</p></div>
          ) : (
            <div className="sr-stored-alert-list">
              {activeCoreAlerts.map((alert) => (
                <article key={alert.id} className="sr-stored-alert">
                  <span className="sr-badge sr-badge-alarm">{alert.severity}</span>
                  <div><strong>{alert.title}</strong><p>{alert.direction} · first seen {formatWhen(alert.first_seen_utc)} · last seen {formatWhen(alert.last_seen_utc)}</p></div>
                  <span className="sr-open-label">{alert.status}</span>
                </article>
              ))}
            </div>
          )}
        </section>
      </div>



      <section className="sr-panel sr-collector-event-panel">
        <div className="sr-panel-heading">
          <div><h3>SHAD / RUBIKA collector events</h3><p>Operational events filtered to this service (query errors, extraction issues, stale points and collection status).</p></div>
          <span className="sr-count-tag">{data?.collector_events.length ?? 0} events</span>
        </div>
        {!data?.collector_events_available ? (
          <div className="sr-empty sr-empty-small"><WifiOff size={23} /><p>Collector event store is not readable, so service operations cannot be confirmed from its logs.</p>{data?.collector_events_error && <small>{data.collector_events_error}</small>}</div>
        ) : (data?.collector_events.length ?? 0) === 0 ? (
          <div className="sr-empty sr-empty-small"><CheckCircle2 size={23} /><p>No recent collector events explicitly matched SHAD/RUBIKA. This does not prove the collector process is healthy; check freshness and store diagnostics too.</p></div>
        ) : (
          <div className="sr-collector-event-list">
            {(data?.collector_events ?? []).map((event) => (
              <article className="sr-collector-event" key={event.id}>
                <span className={event.status === "Critical" ? "sr-event-icon sr-event-critical" : event.status === "Warning" ? "sr-event-icon sr-event-warning" : "sr-event-icon sr-event-info"}>
                  {event.status === "Critical" ? <AlertOctagon size={16} /> : event.status === "Warning" ? <AlertTriangle size={16} /> : <Activity size={16} />}
                </span>
                <div>
                  <div className="sr-event-title"><strong>{event.title}</strong><time>{formatWhen(event.time)}</time></div>
                  <p>{event.description || "No event message supplied."}</p>
                  <small>{event.source} · {event.id}</small>
                </div>
                <span className={event.status === "Critical" ? "sr-badge sr-badge-alarm" : event.status === "Warning" ? "sr-badge sr-badge-warning" : "sr-badge sr-badge-normal"}>{event.status}</span>
              </article>
            ))}
          </div>
        )}
      </section>

      <div className="sr-footer-note">
        <ShieldCheck size={16} />
        <p>Read-only dashboard. Detector thresholds and the 2-of-N alert policy are loaded from config/core.json. The displayed live assessment does not write to the alert database. For operational acknowledgement and lifecycle status, use the persisted Core alert store.</p>
      </div>
    </section>
  );
}
