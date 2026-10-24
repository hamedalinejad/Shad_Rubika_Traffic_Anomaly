import { useEffect, useMemo, useState } from "react";
import {
  Activity,
  AlertOctagon,
  AlertTriangle,
  Bell,
  CheckCircle2,
  ChevronDown,
  Clock3,
  Database,
  Download,
  Gauge,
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

interface HistoricalPoint {
  live_timestamp_ms: number;
  live_label_iran: string;
  live_datetime_iran: string;
  live_slot_index: number;
  value: number;
  reference_timestamp_ms: number;
  reference_date: string;
  reference_time: string;
  reference_datetime_iran: string;
}

interface HistoricalComparison {
  available: boolean;
  path: string;
  rows: number;
  coverage_start: string | null;
  coverage_end: string | null;
  reference_date: string | null;
  reference_weekday: string | null;
  reference_dates: string[];
  matching_points: number;
  points: HistoricalPoint[];
  message: string | null;
  error: string | null;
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
  source?: {
    database?: string;
    table?: string;
    series_id?: string;
    match_mode?: string;
    rows_raw?: number;
    rows_prepared?: number;
    status?: string;
  };
  latest: LivePoint | null;
  recent_alarms: LivePoint[];
  persisted_core_alerts: StoredAlert[];
  core_alerts_available: boolean;
  collector_events: OperationalEvent[];
  collector_events_available: boolean;
  collector_events_error: string | null;
  core_alert_error: string | null;
  historical_comparison: HistoricalComparison;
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
const EMPTY_POINTS: LivePoint[] = [];

// Keeps a real chart canvas mounted before the source has returned its first sample.
// Null measurements are intentional: this is an empty plotting scaffold, not fake traffic.
const EMPTY_CHART_DATA = Array.from({ length: 5 }, (_, index) => ({
  time: "",
  fullTime: "",
  timestamp: index,
  traffic: null as number | null,
  weekdayReference: null as number | null,
  referenceTime: null as string | null,
  median: null as number | null,
  high: null as number | null,
  low: null as number | null,
  bandBase: null as number | null,
  bandSpan: null as number | null,
  alert: false,
  alarmTraffic: null as number | null,
  slotIndex: 0,
  direction: "",
  label: "NO_DATA",
}));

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
  return (value > 0 ? "+" : "") + rawNumber(value);
}

function formatWhen(value: string | null | undefined): string {
  if (!value) return "—";
  // Backend Iran-local display timestamps intentionally have no offset suffix.
  if (/^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}/.test(value) && !/(Z|[+-]\d{2}:?\d{2})$/i.test(value)) {
    return value.replace("T", " ").slice(0, 19);
  }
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

function formatAge(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined || !Number.isFinite(seconds)) return "—";
  if (seconds < 60) return Math.round(seconds) + " sec";
  const minutes = seconds / 60;
  return minutes < 60 ? minutes.toFixed(1) + " min" : (minutes / 60).toFixed(1) + " hr";
}

function assessmentText(point: LivePoint | null): string {
  if (!point) return "NO DATA";
  if (point.detection.label === "NO_BASELINE") return "BASELINE MISSING";
  if (point.detection.label === "DISABLED") return "POLICY DISABLED";
  if (point.detection.alert && point.detection.severity === "critical") return "CRITICAL";
  if (point.detection.alert) return "WARNING";
  return "NORMAL";
}

function assessmentClass(point: LivePoint | null): string {
  if (!point || point.detection.label === "NO_BASELINE" || point.detection.label === "DISABLED") return "sr-status-unknown";
  if (point.detection.alert && point.detection.severity === "critical") return "sr-status-critical";
  if (point.detection.alert) return "sr-status-warning";
  return "sr-status-normal";
}

function statusBadge(status: string): string {
  if (["HIGH", "LOW", "ANOMALY_HIGH", "ANOMALY_LOW", "ANOMALY_MIXED"].includes(status)) return "sr-badge sr-badge-alarm";
  if (["SKIP", "NO_BASELINE", "BASELINE_INSUFFICIENT"].includes(status)) return "sr-badge sr-badge-unknown";
  return "sr-badge sr-badge-normal";
}

function referenceDelta(actual: number | null | undefined, reference: number | null | undefined): number | null {
  if (actual === null || actual === undefined || reference === null || reference === undefined || reference === 0) return null;
  return ((actual - reference) / Math.abs(reference)) * 100;
}

function exportRows(rows: LivePoint[], historyByLiveTimestamp: Map<number, HistoricalPoint>): void {
  if (!rows.length) return;
  const header = [
    "timestamp_iran", "timestamp_ms", "value_raw", "previous_same_weekday_value",
    "previous_same_weekday_timestamp_iran", "weekday_reference_delta_pct",
    "baseline_median", "baseline_count", "baseline_delta", "baseline_deviation_pct",
    "robust_z", "l1_status", "l2_status", "l3_status", "assessment", "severity", "reasons",
  ];
  const cells = (row: LivePoint): unknown[] => {
    const reference = historyByLiveTimestamp.get(row.timestamp_ms);
    return [
      row.datetime_iran, row.timestamp_ms, row.value, reference?.value ?? "",
      reference?.reference_datetime_iran ?? "",
      referenceDelta(row.value, reference?.value) ?? "",
      row.baseline?.median ?? "", row.baseline?.count ?? "",
      row.detection.delta_from_median ?? "", row.detection.deviation_pct ?? "",
      row.detection.robust_z_display, row.detection.detectors.l1_pct?.status ?? "",
      row.detection.detectors.l2_robust_z?.status ?? "", row.detection.detectors.l3_quantile?.status ?? "",
      row.detection.label, row.detection.severity, row.detection.reasons.join(" | "),
    ];
  };
  const escape = (value: unknown) => '"' + String(value ?? "").replace(/"/g, '""') + '"';
  const csv = [
    header.map(escape).join(","),
    ...rows.map((row) => cells(row).map(escape).join(",")),
  ].join("\r\n");
  const blob = new Blob(["\uFEFF", csv], { type: "text/csv;charset=utf-8;" });
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = "shad-rubika-weekday-comparison.csv";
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
  const [showMedian, setShowMedian] = useState(false);
  const [showWeekdayTwin, setShowWeekdayTwin] = useState(false);
  const [showEnvelope, setShowEnvelope] = useState(true);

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
          "/api/shad-rubika/dashboard?limit=180",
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

  const points = data?.points ?? EMPTY_POINTS;
  const latest = data?.latest ?? null;
  const historical = data?.historical_comparison;
  const historicalByLiveTimestamp = useMemo(
    () => new Map((historical?.points ?? []).map((point) => [point.live_timestamp_ms, point])),
    [historical?.points],
  );
  const chartData = useMemo(
    () => [...points].sort((a, b) => a.timestamp_ms - b.timestamp_ms).map((point) => {
      const reference = historicalByLiveTimestamp.get(point.timestamp_ms);
      const bl = point.baseline;
      const low = bl?.p10 ?? bl?.min ?? null;
      const high = bl?.p90 ?? bl?.max ?? null;
      // Recharts band trick: base = low, span = high-low for stacked areas
      const bandBase = low !== null && Number.isFinite(low) ? low : null;
      const bandSpan =
        low !== null && high !== null && Number.isFinite(low) && Number.isFinite(high)
          ? Math.max(0, high - low)
          : null;
      return {
        time: point.label_iran,
        fullTime: point.datetime_iran,
        timestamp: point.timestamp_ms,
        traffic: point.value,
        weekdayReference: reference?.value ?? null,
        referenceTime: reference?.reference_datetime_iran ?? null,
        median: bl?.median ?? null,
        high,
        low,
        bandBase,
        bandSpan,
        alert: point.detection.alert,
        alarmTraffic: point.detection.alert ? point.value : null,
        slotIndex: point.slot_index,
        direction: point.detection.direction,
        label: point.detection.label,
      };
    }),
    [points, historicalByLiveTimestamp],
  );
  // Render grid/axes even when the live query returns no rows; null scaffold values are never shown as measurements.
  const chartPlotData = chartData.length ? chartData : EMPTY_CHART_DATA;

  const windowStats = useMemo(() => {
    const vals = points.map((p) => p.value).filter((v) => Number.isFinite(v));
    if (!vals.length) return { high: null as number | null, low: null as number | null, avg: null as number | null };
    const high = Math.max(...vals);
    const low = Math.min(...vals);
    const avg = vals.reduce((a, b) => a + b, 0) / vals.length;
    return { high, low, avg };
  }, [points]);

  const yDomain = useMemo(() => {
    const nums: number[] = [];
    for (const row of chartData) {
      for (const key of ["traffic", "high", "low", "median", "weekdayReference"] as const) {
        const v = row[key];
        if (typeof v === "number" && Number.isFinite(v)) nums.push(v);
      }
    }
    if (!nums.length) return ["auto", "auto"] as const;
    const min = Math.min(...nums);
    const max = Math.max(...nums);
    if (min === max) {
      const pad = Math.max(Math.abs(min) * 0.05, 1);
      return [min - pad, max + pad] as const;
    }
    const pad = (max - min) * 0.08;
    return [Math.max(0, min - pad), max + pad] as const;
  }, [chartData]);

  const hasEnvelopeData = useMemo(
    () => chartData.some((row) => typeof row.high === "number" && typeof row.low === "number"),
    [chartData],
  );
  const tableRows = useMemo(() => {
    const rows = filter === "alarms" ? points.filter((point) => point.detection.alert) : points;
    return [...rows].reverse();
  }, [points, filter]);

  const latestReference = latest ? historicalByLiveTimestamp.get(latest.timestamp_ms) : undefined;
  const priorWeekDelta = referenceDelta(latest?.value, latestReference?.value);
  const age = latest?.age_seconds ?? data?.summary.latest_age_seconds ?? null;
  const thresholdAge = data?.freshness_threshold_seconds ?? 360;
  const stale = age !== null && age > thresholdAge;
  const alarmCount = data?.summary.alarms ?? 0;
  const baselineReady = Boolean(latest?.baseline_ready && latest?.baseline);
  const detectorHits = latest ? Object.values(latest.detection.detectors).filter((hit) => hit.status === "HIGH" || hit.status === "LOW").length : 0;

  return (
    <section className="sr-dashboard">
      <header className="sr-page-heading">
        <div className="sr-heading-copy">
          <span className="sr-eyebrow"><Activity size={14} /> LIVE OPERATIONS <span className="sr-eyebrow-divider" /> WEEKDAY TWIN · BASELINE</span>
          <h2>SHAD + RUBIKA traffic</h2>
          <p>Live traffic in blue against the learned P10–P90 envelope. The previous-weekday overlay is optional, keeping the main signal readable while each point is still scored against baseline and history.</p>
        </div>
        <div className="sr-heading-actions">
          <span className="sr-updated"><Clock3 size={14} /> Updated {formatWhen(data?.generated_at_utc)}</span>
          <button className="sr-button" type="button" onClick={() => setRefreshToken((value) => value + 1)}>
            <RefreshCw size={15} className={refreshing ? "sr-spin" : ""} /> Refresh
          </button>
          <button className="sr-button sr-button-primary" type="button" disabled={!points.length} onClick={() => exportRows(points, historicalByLiveTimestamp)}>
            <Download size={15} /> Export comparison
          </button>
        </div>
      </header>

      {error && (
        <div className="sr-error" role="alert">
          <AlertOctagon size={18} />
          <div><strong>Dashboard data could not refresh.</strong><span>{error}</span></div>
          <button type="button" onClick={() => setRefreshToken((value) => value + 1)}>Retry</button>
        </div>
      )}

      <div className="sr-intel-hero">
        <div className="sr-intel-orb" aria-hidden="true">
          <span className={"sr-orb-core " + (latest?.detection.alert ? "is-alert" : stale ? "is-stale" : "is-ok")} />
          <span className="sr-orb-ring" />
          <span className="sr-orb-ring sr-orb-ring-2" />
        </div>
        <div className="sr-intel-copy">
          <span className="sr-intel-kicker">AUTONOMOUS TRAFFIC INTELLIGENCE</span>
          <strong>
            {latest?.detection.alert
              ? (latest.detection.direction === "HIGH" || latest.detection.label.includes("HIGH")
                  ? "Anomaly vector · elevated traffic"
                  : latest.detection.direction === "LOW" || latest.detection.label.includes("LOW")
                    ? "Anomaly vector · depressed traffic"
                    : "Anomaly vector · detector consensus")
              : stale
                ? "Sensing degraded · source lag above threshold"
                : baselineReady
                  ? "Nominal · live path inside learned envelope"
                  : "Warming models · baseline not ready for this slot"}
          </strong>
          <p>
            Continuous scoring against weekday twins and slot baseline ·
            methods L1% · L2 robust-z · L3 quantile · agree {latest?.detection.agree ?? 0}/{latest?.detection.min_methods_agree ?? data?.thresholds.min_methods_agree ?? 2}
          </p>
        </div>
        <div className="sr-intel-meters">
          <div className="sr-meter">
            <small>SOURCE AGE</small>
            <strong className={stale ? "is-warn" : ""}>{formatAge(age)}</strong>
          </div>
          <div className="sr-meter">
            <small>DETECTOR HITS</small>
            <strong>{detectorHits}</strong>
          </div>
          <div className="sr-meter">
            <small>BASELINE</small>
            <strong className={data?.baseline.available ? "is-ok" : "is-warn"}>
              {data?.baseline.available ? "READY" : "MISSING"}
            </strong>
          </div>
          <div className="sr-meter sr-meter-window" title={`Minimum and maximum across ${points.length} loaded source points. These are observed values, not baseline P10/P90.`}>
            <small>LOADED RANGE · MAX / MIN</small>
            <strong>{compactNumber(windowStats.high)} <span aria-hidden="true">/</span> {compactNumber(windowStats.low)}</strong>
            <em>{points.length} points · observed range</em>
          </div>
        </div>
      </div>

      <div className="sr-kpi-grid">
        <article className="sr-kpi sr-kpi-state">
          <div className="sr-kpi-label">Latest assessment <span className={"sr-status " + assessmentClass(latest)}>{assessmentText(latest)}</span></div>
          <strong className="sr-kpi-value sr-kpi-status-value">{latest?.detection.label ?? (loading ? "Loading…" : "NO DATA")}</strong>
          <span className="sr-kpi-hint">{latest?.detection.alert ? latest.detection.agree + " detection methods agree" : latest?.detection.label === "NO_BASELINE" ? "No READY baseline for this time slot" : "Assessment from the configured detector policy"}</span>
        </article>
        <article className="sr-kpi">
          <div className="sr-kpi-label">Latest raw traffic <Activity size={16} /></div>
          <strong className="sr-kpi-value">{rawNumber(latest?.value)}</strong>
          <span className="sr-kpi-hint">Source value · no scaling or unit conversion</span>
        </article>
        <article className="sr-kpi sr-kpi-history">
          <div className="sr-kpi-label">Previous same-weekday sample <Clock3 size={16} /></div>
          <strong className="sr-kpi-value">{rawNumber(latestReference?.value)}</strong>
          <span className="sr-kpi-hint">{latestReference ? formatWhen(latestReference.reference_datetime_iran) : "No historical match for this time slot"}</span>
        </article>
        <article className={"sr-kpi " + (priorWeekDelta !== null && Math.abs(priorWeekDelta) >= 20 ? "sr-kpi-attention" : "")}>
          <div className="sr-kpi-label">Change vs weekday reference {priorWeekDelta !== null && priorWeekDelta >= 0 ? <TrendingUp size={16} /> : <TrendingDown size={16} />}</div>
          <strong className="sr-kpi-value">{signedPct(priorWeekDelta)}</strong>
          <span className="sr-kpi-hint">Absolute delta: {signedRaw(latest && latestReference ? (latest?.value ?? 0) - latestReference.value : null)}</span>
        </article>
        <article className="sr-kpi sr-kpi-high">
          <div className="sr-kpi-label">Observed high · loaded points <TrendingUp size={16} /></div>
          <strong className="sr-kpi-value" title={rawNumber(windowStats.high)}>{compactNumber(windowStats.high)}</strong>
          <span className="sr-kpi-hint">Maximum actual value among the {points.length} loaded points. Baseline P90: {compactNumber(latest?.baseline?.p90)}.</span>
        </article>
        <article className="sr-kpi sr-kpi-low">
          <div className="sr-kpi-label">Observed low · loaded points <TrendingDown size={16} /></div>
          <strong className="sr-kpi-value" title={rawNumber(windowStats.low)}>{compactNumber(windowStats.low)}</strong>
          <span className="sr-kpi-hint">Minimum actual value among the {points.length} loaded points—not baseline P10. Baseline P10: {compactNumber(latest?.baseline?.p10)}.</span>
        </article>
      </div>

      <div className="sr-primary-grid">
        <section className="sr-panel sr-chart-panel">
          <div className="sr-panel-heading sr-chart-heading">
            <div>
              <span className="sr-panel-kicker">TRAFFIC PROFILE</span>
              <h3>Live path · high/low envelope · weekday twin</h3>
              <p>{points.length} recent source samples · {historical?.matching_points ?? 0} historical matches · latest reference date {historical?.reference_date ?? "not available"} · Asia/Tehran</p>
            </div>
            <span className={"sr-chart-refresh " + (refreshing ? "is-refreshing" : "")}><span /> {refreshing ? "Updating" : "Auto-updates"}</span>
          </div>
          <div className="sr-chart-legend" aria-label="Chart series visibility">
            <span><i className="sr-legend-traffic" /> Live traffic</span>
            <button
              type="button"
              className={"sr-legend-toggle " + (showEnvelope ? "is-active" : "")}
              aria-pressed={showEnvelope}
              onClick={() => setShowEnvelope((value) => !value)}
              title="Show or hide the learned P10–P90 band and its bounds"
            >
              <i className="sr-legend-band" /> Envelope {showEnvelope ? "on" : "off"}
            </button>
            <button
              type="button"
              className={"sr-legend-toggle " + (showWeekdayTwin ? "is-active" : "")}
              aria-pressed={showWeekdayTwin}
              onClick={() => setShowWeekdayTwin((value) => !value)}
              title="Overlay the previous matching weekday and time; hidden by default to reduce clutter"
            >
              <i className="sr-legend-weekday" /> Weekday twin {showWeekdayTwin ? "on" : "off"}
            </button>
            <button
              type="button"
              className={"sr-legend-toggle " + (showMedian ? "is-active" : "")}
              aria-pressed={showMedian}
              onClick={() => setShowMedian((value) => !value)}
              title="Overlay the baseline median for the current time slot"
            >
              <i className="sr-legend-median" /> Median {showMedian ? "on" : "off"}
            </button>
            <span className="sr-chart-legend-note"><i className="sr-legend-alarm" /> Flagged points</span>
          </div>
          <div className="sr-chart" style={{ width: "100%", height: 380, minHeight: 380 }}>
            <div className="sr-chart-canvas" style={{ width: "100%", height: 360 }}>
              <ResponsiveContainer width="100%" height="100%" minWidth={280} minHeight={300}>
                <ComposedChart
                  key={"traffic-" + (chartData.length ? chartData[chartData.length - 1]?.timestamp ?? 0 : "empty")}
                  data={chartPlotData}
                  margin={{ top: 18, right: 20, left: 8, bottom: 10 }}
                >
                  <defs>
                    <linearGradient id="srTrafficFill" x1="0" y1="0" x2="0" y2="1">
                      <stop offset="0%" stopColor="#2563eb" stopOpacity={0.22} />
                      <stop offset="100%" stopColor="#2563eb" stopOpacity={0.02} />
                    </linearGradient>
                  </defs>
                  <CartesianGrid stroke="#e2e8f0" strokeDasharray="3 4" vertical={false} />
                  <XAxis
                    dataKey="time"
                    tick={chartData.length ? { fill: "#64748b", fontSize: 11 } : false}
                    axisLine={{ stroke: "#cbd5e1" }}
                    tickLine={false}
                    minTickGap={36}
                    tickMargin={10}
                  />
                  <YAxis
                    domain={chartData.length ? [yDomain[0], yDomain[1]] : [0, 1]}
                    tick={chartData.length ? { fill: "#64748b", fontSize: 11 } : false}
                    tickCount={5}
                    axisLine={false}
                    tickLine={false}
                    width={88}
                    tickFormatter={(value: number) => compactNumber(Number(value))}
                    tickMargin={8}
                    allowDataOverflow={false}
                  />
                  {chartData.length > 0 && (
                    <Tooltip
                      contentStyle={{ background: "#fff", border: "1px solid #dce4ef", borderRadius: 12, boxShadow: "0 12px 32px rgba(15,23,42,0.12)", padding: "12px 14px" }}
                      itemStyle={{ fontSize: 12, padding: "2px 0" }}
                      labelStyle={{ color: "#334155", fontSize: 11, marginBottom: 6, fontWeight: 700 }}
                      formatter={(value, name) => [typeof value === "number" ? rawNumber(value) : String(value ?? "—"), String(name)]}
                      labelFormatter={(_, payload) => {
                        const row = payload?.[0]?.payload;
                        return row ? String(row.fullTime || row.time || "") : "";
                      }}
                    />
                  )}
                  {chartData.length > 0 && showEnvelope && hasEnvelopeData && (
                    <>
                      <Line type="monotone" dataKey="high" name="High (P90)" stroke="#d97706" strokeOpacity={0.75} strokeWidth={1.2} strokeDasharray="4 4" dot={false} isAnimationActive={false} connectNulls />
                      <Line type="monotone" dataKey="low" name="Low (P10)" stroke="#0891b2" strokeOpacity={0.75} strokeWidth={1.2} strokeDasharray="4 4" dot={false} isAnimationActive={false} connectNulls />
                    </>
                  )}
                  {chartData.length > 0 && showWeekdayTwin && (
                    <Line type="monotone" dataKey="weekdayReference" name="Weekday twin" stroke="#7c3aed" strokeOpacity={0.85} strokeWidth={1.4} strokeDasharray="5 4" dot={false} isAnimationActive={false} connectNulls />
                  )}
                  {chartData.length > 0 && showMedian && (
                    <Line type="monotone" dataKey="median" name="Slot median" stroke="#0d9488" strokeOpacity={0.85} strokeWidth={1.3} strokeDasharray="3 3" dot={false} isAnimationActive={false} connectNulls />
                  )}
                  {chartData.length > 0 && (
                    <>
                      <Area
                        type="monotone"
                        dataKey="traffic"
                        name="Live traffic"
                        stroke="#2563eb"
                        strokeWidth={2.4}
                        fill="url(#srTrafficFill)"
                        dot={false}
                        activeDot={{ r: 4, strokeWidth: 1.5, stroke: "#fff", fill: "#2563eb" }}
                        isAnimationActive={false}
                        connectNulls
                      />
                      <Line
                        type="monotone"
                        dataKey="alarmTraffic"
                        name="Flagged"
                        stroke="transparent"
                        strokeWidth={0}
                        dot={{ r: 3.5, fill: "#e11d48", stroke: "#fff", strokeWidth: 1.2 }}
                        activeDot={{ r: 4.5, fill: "#e11d48", stroke: "#fff", strokeWidth: 1.5 }}
                        isAnimationActive={false}
                        connectNulls={false}
                      />
                    </>
                  )}
                </ComposedChart>
              </ResponsiveContainer>
            </div>
            {chartData.length === 0 && (
              <div className="sr-chart-empty-overlay" role="status" aria-live="polite">
                <div className="sr-chart-empty-card">
                  <span className="sr-chart-empty-icon"><Activity size={24} /></span>
                  <strong>{loading ? "Loading live traffic" : error ? "Live chart unavailable" : "No live samples to plot yet"}</strong>
                  <p>
                    {loading
                      ? "Querying the source database. The chart grid is ready and will populate when samples arrive."
                      : error
                        ? error
                        : "The API returned no SHAD/RUBIKA source points. The axes remain visible while the source is checked."}
                  </p>
                  {!loading && data?.source && (
                    <small>
                      DB: {data.source.database || "—"} · table: {data.source.table || "—"} ·
                      series: {data.source.series_id || "—"} · match: {data.source.match_mode || "—"} ·
                      returned/prepared: {data.source.rows_raw ?? 0}/{data.source.rows_prepared ?? 0} · state: {data.source.status || "—"}
                    </small>
                  )}
                </div>
              </div>
            )}
          </div>
          <div className="sr-chart-summary">
            <div><span className="sr-summary-line sr-summary-live" /><span><small>Current</small><strong>{rawNumber(latest?.value)}</strong></span></div>
            <div><span className="sr-summary-line sr-summary-weekday" /><span><small>Weekday reference</small><strong>{rawNumber(latestReference?.value)}</strong></span></div>
            <div><span className="sr-summary-line sr-summary-median" /><span><small>Slot median</small><strong>{rawNumber(latest?.baseline?.median)}</strong></span></div>
            <div className="sr-chart-summary-end"><span>{latestReference ? "Matched slot " + latestReference.live_slot_index : "No matching historical slot"}</span></div>
          </div>
          <div className="sr-chart-footnote">
            <Database size={13} />
            <span>
              {historical?.available
                ? "History: " + historical.path + " · " + (historical.rows ?? 0).toLocaleString() + " valid rows · " + formatWhen(historical.coverage_start) + " → " + formatWhen(historical.coverage_end)
                : historical?.error ?? "Historical comparison is waiting for the Parquet dataset."}
            </span>
          </div>
        </section>

        <aside className="sr-panel sr-assessment-panel">
          <div className="sr-panel-heading">
            <div><span className="sr-panel-kicker">LATEST POINT</span><h3>Signal assessment</h3><p>Only the most relevant decision context.</p></div>
            <span className={"sr-status " + assessmentClass(latest)}>{assessmentText(latest)}</span>
          </div>
          <div className="sr-assessment-body">
            <div className="sr-assessment-number"><span>Observed traffic</span><strong>{rawNumber(latest?.value)}</strong><small>{formatWhen(latest?.datetime_iran)}</small></div>
            <div className="sr-delta-callout">
              <div className="sr-delta-icon">{priorWeekDelta !== null && priorWeekDelta < 0 ? <TrendingDown size={18} /> : <TrendingUp size={18} />}</div>
              <div><span>vs last matching weekday</span><strong>{signedPct(priorWeekDelta)}</strong><small>{latest && latestReference ? rawNumber(latest.value - latestReference.value) + " raw units" : "Historical reference unavailable"}</small></div>
            </div>
            <div className="sr-assessment-divider" />
            <div className="sr-assessment-facts">
              <div><span><Clock3 size={13} /> Source data age</span><strong className={stale ? "sr-text-warning" : ""}>{formatAge(age)}</strong></div>
              <div><span><ShieldCheck size={13} /> Baseline sample count</span><strong>{latest?.baseline?.count ?? "—"}</strong></div>
              <div><span><Gauge size={13} /> Detector methods flagged</span><strong>{latest ? detectorHits + " / " + Object.keys(latest.detection.detectors).length : "—"}</strong></div>
              <div><span><Database size={13} /> Current slot median</span><strong>{rawNumber(latest?.baseline?.median)}</strong></div>
            </div>
            {latest?.detection.alert ? (
              <div className={"sr-decision-note sr-decision-" + latest.detection.severity}>
                <AlertTriangle size={16} /><div><strong>{latest.detection.severity === "critical" ? "Critical deviation" : "Deviation detected"}</strong><p>{latest?.detection.agree ?? 0} detector methods crossed thresholds; the configured policy requires {latest?.detection.min_methods_agree ?? 2}.</p></div>
              </div>
            ) : (
              <div className={"sr-decision-note " + (baselineReady ? "sr-decision-good" : "sr-decision-neutral")}>
                {baselineReady ? <CheckCircle2 size={16} /> : <AlertTriangle size={16} />}
                <div><strong>{baselineReady ? "No persisted alert implied" : "Baseline qualification needed"}</strong><p>{latest?.detection.reasons?.[0] ?? (loading ? "Loading the latest source point." : "Waiting for a source point.")}</p></div>
              </div>
            )}
            <div className="sr-assessment-foot"><Wifi size={14} /><span>Live values refresh every {data?.poll_seconds ?? 5}s. The UI does not create or resolve persisted Core alerts.</span></div>
          </div>
        </aside>
      </div>

      <details className="sr-details-panel">
        <summary><span className="sr-details-icon"><Activity size={17} /></span><span><strong>Point-by-point diagnostics</strong><small>Review values, matching weekday samples, baseline statistics and decision details.</small></span><ChevronDown size={17} className="sr-details-chevron" /></summary>
        <div className="sr-table-tools">
          <div className="sr-filter-tabs">
            <button type="button" className={filter === "all" ? "active" : ""} onClick={() => setFilter("all")}>All points ({points.length})</button>
            <button type="button" className={filter === "alarms" ? "active" : ""} onClick={() => setFilter("alarms")}>Flagged points ({alarmCount})</button>
          </div>
          <span className="sr-table-help">Newest observations first · exact source values retained</span>
        </div>
        <div className="sr-table-wrap">
          <table className="sr-table">
            <thead><tr><th>Time (Iran)</th><th>Actual</th><th>Weekday reference</th><th>Δ weekday %</th><th>Slot median</th><th>Δ median</th><th>L1</th><th>L2</th><th>L3</th><th>Decision</th><th>Reason</th></tr></thead>
            <tbody>
              {tableRows.length === 0 ? (
                <tr><td colSpan={11} className="sr-table-empty">{loading ? "Loading comparison…" : filter === "alarms" ? "No flagged points in the loaded window." : "No points are available."}</td></tr>
              ) : tableRows.map((point) => {
                const ref = historicalByLiveTimestamp.get(point.timestamp_ms);
                return (
                  <tr key={point.id} className={point.detection.alert ? "sr-row-alarm" : ""}>
                    <td><strong>{formatWhen(point.datetime_iran)}</strong><small>slot {point.slot_index} · weekday index {point.weekday_index}</small></td>
                    <td className="sr-number">{rawNumber(point.value)}</td>
                    <td className="sr-number">{rawNumber(ref?.value)}<small>{ref ? formatWhen(ref.reference_datetime_iran) : "No match"}</small></td>
                    <td className={"sr-number " + ((referenceDelta(point.value, ref?.value) ?? 0) > 0 ? "sr-positive" : (referenceDelta(point.value, ref?.value) ?? 0) < 0 ? "sr-negative" : "")}>{signedPct(referenceDelta(point.value, ref?.value))}</td>
                    <td className="sr-number">{rawNumber(point.baseline?.median)}</td>
                    <td className="sr-number">{signedRaw(point.detection.delta_from_median)}</td>
                    <td><span className={statusBadge(point.detection.detectors.l1_pct?.status ?? "SKIP")}>{point.detection.detectors.l1_pct?.status ?? "SKIP"}</span></td>
                    <td><span className={statusBadge(point.detection.detectors.l2_robust_z?.status ?? "SKIP")}>{point.detection.detectors.l2_robust_z?.status ?? "SKIP"}</span><small>Z={point.detection.robust_z_display}</small></td>
                    <td><span className={statusBadge(point.detection.detectors.l3_quantile?.status ?? "SKIP")}>{point.detection.detectors.l3_quantile?.status ?? "SKIP"}</span></td>
                    <td><span className={point.detection.alert ? "sr-badge sr-badge-alarm" : point.detection.label === "NO_BASELINE" ? "sr-badge sr-badge-unknown" : "sr-badge sr-badge-normal"}>{point.detection.alert ? point.detection.severity.toUpperCase() : point.detection.label === "NO_BASELINE" ? "NO BASELINE" : point.detection.label}</span></td>
                    <td className="sr-reason-cell">{point.detection.reasons.join(" · ")}{point.neighbor_alarm_count > 0 ? " · " + point.neighbor_alarm_count + " nearby flagged point(s)" : ""}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </details>

      <details className="sr-details-panel">
        <summary><span className="sr-details-icon"><Bell size={17} /></span><span><strong>Operational events & persisted alerts</strong><small>Secondary event streams are tucked away so the main view stays focused.</small></span><ChevronDown size={17} className="sr-details-chevron" /></summary>
        <div className="sr-operations-grid">
          <section className="sr-operation-section">
            <div className="sr-operation-heading"><div><h4>Persisted Core alerts</h4><p>Actual records from the Core alert database.</p></div><span className="sr-count-tag">{data?.persisted_core_alerts.length ?? 0} open</span></div>
            {!data?.core_alerts_available ? (
              <div className="sr-empty sr-empty-small"><Bell size={20} /><p>Core alert store is unavailable.</p><small>{data?.core_alert_error}</small></div>
            ) : (data.persisted_core_alerts.length === 0) ? (
              <div className="sr-empty sr-empty-small"><CheckCircle2 size={20} /><p>No open persisted SHAD/RUBIKA alerts.</p></div>
            ) : data.persisted_core_alerts.map((alert) => (
              <article key={alert.id} className="sr-operation-row">
                <span className="sr-badge sr-badge-alarm">{alert.severity}</span>
                <div><strong>{alert.title}</strong><p>{alert.direction} · last seen {formatWhen(alert.last_seen_utc)}</p></div>
                <span className="sr-open-label">{alert.status}</span>
              </article>
            ))}
          </section>
          <section className="sr-operation-section">
            <div className="sr-operation-heading"><div><h4>Collector events</h4><p>Service-specific warnings and processing signals.</p></div><span className="sr-count-tag">{data?.collector_events.length ?? 0} events</span></div>
            {!data?.collector_events_available ? (
              <div className="sr-empty sr-empty-small"><WifiOff size={20} /><p>Event store is not readable.</p><small>{data?.collector_events_error}</small></div>
            ) : !data.collector_events.length ? (
              <div className="sr-empty sr-empty-small"><CheckCircle2 size={20} /><p>No recent events matched SHAD/RUBIKA.</p></div>
            ) : data.collector_events.slice(0, 12).map((event) => (
              <article key={event.id} className="sr-operation-row">
                <span className={"sr-op-mark " + (event.status === "Critical" ? "is-critical" : event.status === "Warning" ? "is-warning" : "")}>{event.status === "Critical" ? <AlertOctagon size={15} /> : event.status === "Warning" ? <AlertTriangle size={15} /> : <Activity size={15} />}</span>
                <div><strong>{event.title}</strong><p>{event.description || "No detail"} · {formatWhen(event.time)}</p><small>{event.source} · {event.id}</small></div>
                <span className="sr-op-level">{event.status}</span>
              </article>
            ))}
          </section>
        </div>
      </details>
      <footer className="sr-footer-note"><ShieldCheck size={15} /><p>Read-only view. The weekday overlay comes from the historical Parquet file; baseline statistics and alarm policy are evaluated separately. A historical comparison is a reference line, not itself an alarm.</p></footer>
    </section>
  );
}
