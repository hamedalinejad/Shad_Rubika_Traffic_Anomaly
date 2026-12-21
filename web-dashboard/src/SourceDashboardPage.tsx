import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { AlertCircle, RefreshCw, Search, Waves, ChevronLeft, ChevronRight, Clock3 } from "lucide-react";
import { errorMessage, fetchBaselineCurves, fetchFormulaV3ShadowCurves, fetchDcnDashboard, fetchMciWanDashboard, fetchSourceDashboard, fetchSourceDashboardOverview } from "./api/client";
import { FormulaV3AnalysisChart } from "./FormulaV3AnalysisChart";
import { TelemetryLineChart } from "./TelemetryLineChart";
import { HistoryNavigator, type HistoryOverview } from "./HistoryNavigator";
import "./QueryAnalytics.css";

type DcnPoint = {
  timestamp_ms: number;
  baseline_slot_timestamp_ms?: number;
  baseline_slot_offset_ms?: number;
  value: number;
  grid_status?: string;
  source_lag_seconds?: number | null;
};

type BaselinePoint = {
  timestamp_ms: number;
  value: number;
  low_value?: number | null;
  high_value?: number | null;
  inner_low_value?: number | null;
  inner_high_value?: number | null;
  sigma?: number | null;
  cycle_count?: number | null;
  band_type?: "robust_3sigma" | "legacy_p10_p90";
  slot_timestamp_ms: number;
  slot_offset_ms: number;
};

type FormulaV3Point = {
  timestamp_ms: number;
  baseline_slot_timestamp_ms?: number;
  expected: number | null;
  lower_50: number | null;
  upper_50: number | null;
  lower_80: number | null;
  upper_80: number | null;
  z: number | null;
  spike_score?: number | null;
  spike_detected?: boolean;
  spike_direction?: string;
  spike_step_log1p?: number | null;
  spike_reference_step_log1p?: number | null;
  spike_deviation_log1p?: number | null;
  spike_scale_log1p?: number | null;
  base?: number | null;
  level?: number | null;
  sigma?: number | null;
  residual?: number | null;
  clean_residual?: number | null;
  expected_log1p?: number | null;
  value_log1p?: number | null;
  m50?: number | null;
  m80?: number | null;
  benchmark_last_week?: number | null;
  actual?: number | null;
  anchor_timestamp_ms?: number | null;
  reference_count?: number | null;
  level_sample_count?: number | null;
  calibration_sample_count?: number | null;
  status: string;
};

type FormulaV3BuildMetrics = {
  ready_slots?: number;
  observed_slots?: number;
  ready_coverage_ratio?: number | null;
  compute_seconds?: number | null;
  total_build_seconds?: number | null;
  window_start?: string | null;
  window_end?: string | null;
  artifact_ready_outside_live_window?: boolean;
};

type DcnSeries = {
  series_id: string | null;
  itemid: string | null;
  label: string;
  enabled: boolean;
  status: string;
  reason?: string | null;
  source?: string;
  source_audit?: Record<string, any> | null;
  display_mode?: string;
  unit?: string;
  semantic?: string;
  points: DcnPoint[];
  baseline_points?: BaselinePoint[];
  baseline_status?: string;
  baseline_id?: string | null;
  baseline_reason?: string | null;
  baseline_display_source?: "core_active" | "formula_v3_candidate";
  formula_v3_points?: FormulaV3Point[];
  formula_v3_historical_points?: FormulaV3Point[];
  formula_v3_historical_source?: string | null;
  formula_v3_historical_run_id?: string | null;
  formula_v3_historical_build_metrics?: FormulaV3BuildMetrics | null;
  formula_v3_frozen_points?: FormulaV3Point[];
  formula_v3_frozen_meta?: Record<string, any> | null;
  formula_v3_status?: string;
  formula_v3_source?: string | null;
  formula_v3_reason?: string | null;
  formula_v3_run_id?: string | null;
  formula_v3_meta?: Record<string, any> | null;
  formula_v3_live_meta?: Record<string, any> | null;
  formula_v3_build_metrics?: FormulaV3BuildMetrics | null;
};

type DcnPanel = {
  panel_id: number;
  title: string;
  viz_type?: string;
  series: DcnSeries[];
};

type DcnPayload = {
  status: string;
  error?: string;
  dashboard_title?: string;
  dashboard_name?: string;
  panel_count: number;
  raw_query_count: number;
  unique_series_count: number;
  registry_series_count: number;
  ready_series_count: number;
  point_limit_per_series: number;
  time_window?: {
    from_ms?: number;
    to_ms?: number;
    duration_ms?: number;
    follow_latest?: boolean;
    anchor_timestamp_ms?: number | null;
    latest_data_timestamp_ms?: number | null;
    latest_data_by_series?: Record<string, number | null>;
    latest_data_errors?: Record<string, string>;
    latest_raw_data_timestamp_ms?: number | null;
    latest_raw_by_series?: Record<string, number | null>;
    latest_raw_quality_by_series?: Record<string, string | null>;
    latest_data_age_seconds?: number | null;
    previous_data_timestamp_ms?: number | null;
    previous_data_by_series?: Record<string, number | null>;
    previous_data_errors?: Record<string, string>;
  } | null;
  panels: DcnPanel[];
};

const LINE_COLORS = [
  "#2563eb", "#0891b2", "#059669", "#d97706", "#7c3aed", "#db2777",
  "#0f766e", "#ea580c", "#4f46e5", "#65a30d", "#0284c7", "#c026d3",
  "#a16207", "#475569", "#dc2626", "#0d9488",
];

function numberLabel(value: number): string {
  return Number(value).toLocaleString("en-US", { maximumFractionDigits: 1 });
}

function metricLabel(value: number, unit?: string): string {
  const magnitude = Math.abs(value);
  if (unit === "bps") {
    const divisor = magnitude >= 1e12 ? 1e12 : magnitude >= 1e9 ? 1e9 : magnitude >= 1e6 ? 1e6 : magnitude >= 1e3 ? 1e3 : 1;
    const suffix = divisor === 1e12 ? "Tb/s" : divisor === 1e9 ? "Gb/s" : divisor === 1e6 ? "Mb/s" : divisor === 1e3 ? "kb/s" : "b/s";
    return Number(value / divisor).toLocaleString("en-US", { maximumFractionDigits: 2 }) + " " + suffix;
  }
  if (unit === "count") {
    const divisor = magnitude >= 1e6 ? 1e6 : magnitude >= 1e3 ? 1e3 : 1;
    const suffix = divisor === 1e6 ? "M sessions" : divisor === 1e3 ? "K sessions" : "sessions";
    return Number(value / divisor).toLocaleString("en-US", { maximumFractionDigits: 2 }) + " " + suffix;
  }
  if (unit === "short") {
    return new Intl.NumberFormat("en-US", { notation: "compact", maximumFractionDigits: 2 }).format(value);
  }
  return numberLabel(value);
}

function timeLabel(value: number): string {
  const date = new Date(value);
  if (!Number.isFinite(date.getTime())) return "—";
  return new Intl.DateTimeFormat("en-GB", {
    timeZone: "Asia/Tehran",
    day: "2-digit",
    month: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hourCycle: "h23",
  }).format(date);
}

function positiveTimestamp(value: unknown): number | null {
  const timestamp = Number(value);
  return Number.isSafeInteger(timestamp) && timestamp > 0 ? timestamp : null;
}

type BandVisibility = { outer: boolean; inner: boolean; median: boolean };
type BaselineThresholds = { abovePercent: number | null; belowPercent: number | null };
type ThresholdInput = { above: string; below: string };

const DEFAULT_BANDS: BandVisibility = { outer: true, inner: true, median: true };
const EMPTY_THRESHOLD_INPUT: ThresholdInput = { above: "", below: "" };

function parseThresholdPercent(value: string): number | null {
  if (!value.trim()) return null;
  const parsed = Number(value);
  return Number.isFinite(parsed) && parsed >= 0 ? parsed : null;
}

function percentLabel(value: number): string {
  return Number(value.toFixed(2)).toLocaleString("en-US", { maximumFractionDigits: 2 }) + "%";
}

function itemLabelForChart(series: DcnSeries[]): string {
  const frozen = series.some((item) => item.baseline_id === "Frozen Formula v3 test reference");
  if (frozen) return "Live telemetry with Frozen Formula v3 test reference overlay";
  const candidate = series.some((item) => item.baseline_display_source === "formula_v3_candidate");
  return candidate
    ? "Live telemetry with Formula v3 Expected candidate overlay"
    : "Live telemetry with Core active Baseline overlay";
}

function Chart({
  series,
  bands = { outer: false, inner: false, median: false },
  thresholds = { abovePercent: null, belowPercent: null },
  onNavigateWindow,
  canNavigateLater = false,
  windowFromMs,
  windowToMs,
}: {
  series: DcnSeries[];
  bands?: BandVisibility;
  thresholds?: BaselineThresholds;
  onNavigateWindow?: (direction: -1 | 1) => void;
  canNavigateLater?: boolean;
  windowFromMs?: number | null;
  windowToMs?: number | null;
}) {
  const drawable = series.filter((item) =>
    item.points.some((point) => Number.isFinite(point.timestamp_ms) && Number.isFinite(point.value)) ||
    ((bands.outer || bands.inner || bands.median || thresholds.abovePercent !== null || thresholds.belowPercent !== null) &&
      (item.baseline_points || []).some((point) => Number.isFinite(point.timestamp_ms) && Number.isFinite(point.value))),
  );
  if (!drawable.length) {
    const reasons = [...new Set(series.map((item) => item.reason || item.baseline_reason).filter(Boolean))];
    return <div className="dcn-empty-chart"><div><strong>No live samples or READY Baseline slots in this window</strong><div>{reasons[0] || "The source is registered, but neither live samples nor a usable active Baseline slot is available."}</div></div></div>;
  }
  const chartSeries = drawable.map((item, index) => ({
    key: item.series_id || item.itemid || item.label,
    label: item.label,
    color: LINE_COLORS[index % LINE_COLORS.length],
    unit: item.unit,
    semantic: item.semantic,
    points: item.points
      .filter((point) => Number.isFinite(point.timestamp_ms) && Number.isFinite(point.value))
      .map((point) => ({ timestamp_ms: point.timestamp_ms, value: point.value })),
    baseline: (item.baseline_points || [])
      .filter((point) => Number.isFinite(point.timestamp_ms) && Number.isFinite(point.value))
      .map((point) => ({
        timestamp_ms: point.timestamp_ms,
        value: point.value,
        low: point.low_value,
        high: point.high_value,
        innerLow: point.inner_low_value,
        innerHigh: point.inner_high_value,
      })),
  }));
  return <TelemetryLineChart
    series={chartSeries}
    bands={bands}
    thresholds={thresholds}
    label={itemLabelForChart(drawable)}
    onNavigateWindow={onNavigateWindow}
    canNavigateLater={canNavigateLater}
    windowFromMs={windowFromMs}
    windowToMs={windowToMs}
  />;
}

type FormulaV3ValidationMetrics = {
  evaluatedSamples: number;
  mae: number | null;
  rmse: number | null;
  wapePercent: number | null;
  biasPercent: number | null;
  coverage50Percent: number | null;
  coverage80Percent: number | null;
  coverage50Samples: number;
  coverage80Samples: number;
  coverage50Hits: number;
  coverage80Hits: number;
  comparisonSamples: number;
  benchmarkWapePercent: number | null;
  formulaWapeOnBenchmarkPercent: number | null;
  wapeImprovementPercent: number | null;
  fromTimestamp: number | null;
  toTimestamp: number | null;
};

function formulaV3ValidationMetrics(
  series: DcnSeries,
  modelPoints: FormulaV3Point[] = series.formula_v3_points || [],
  includeFrozenTest = false,
): FormulaV3ValidationMetrics {
  const liveByTime = new Map<number, number>();
  for (const point of series.points || []) {
    if (Number.isFinite(point.timestamp_ms) && Number.isFinite(point.value)) {
      liveByTime.set(point.timestamp_ms, point.value);
    }
  }

  const matched = modelPoints
    .filter((point) =>
      (point.status === "READY" || (includeFrozenTest && point.status === "FROZEN_TEST")) &&
      Number.isFinite(point.timestamp_ms) &&
      typeof point.expected === "number" &&
      Number.isFinite(point.expected) &&
      liveByTime.has(point.timestamp_ms)
    )
    .map((point) => ({
      timestamp: point.timestamp_ms,
      actual: liveByTime.get(point.timestamp_ms)!,
      expected: point.expected as number,
      lower50: point.lower_50,
      upper50: point.upper_50,
      lower80: point.lower_80,
      upper80: point.upper_80,
      benchmarkLastWeek: point.benchmark_last_week,
    }))
    .sort((a, b) => a.timestamp - b.timestamp);

  let absoluteErrorSum = 0;
  let squaredErrorSum = 0;
  let signedErrorSum = 0;
  let actualMagnitudeSum = 0;
  let coverage50Hits = 0;
  let coverage80Hits = 0;
  let coverage50Samples = 0;
  let coverage80Samples = 0;
  let benchmarkErrorSum = 0;
  let formulaErrorOnBenchmarkSum = 0;
  let benchmarkActualMagnitudeSum = 0;
  let comparisonSamples = 0;

  for (const point of matched) {
    const error = point.expected - point.actual;
    absoluteErrorSum += Math.abs(error);
    squaredErrorSum += error * error;
    signedErrorSum += error;
    actualMagnitudeSum += Math.abs(point.actual);
    if (typeof point.benchmarkLastWeek === "number" && Number.isFinite(point.benchmarkLastWeek)) {
      benchmarkErrorSum += Math.abs(point.benchmarkLastWeek - point.actual);
      formulaErrorOnBenchmarkSum += Math.abs(point.expected - point.actual);
      benchmarkActualMagnitudeSum += Math.abs(point.actual);
      comparisonSamples += 1;
    }

    if (
      typeof point.lower50 === "number" && Number.isFinite(point.lower50) &&
      typeof point.upper50 === "number" && Number.isFinite(point.upper50) &&
      point.lower50 <= point.upper50
    ) {
      coverage50Samples += 1;
      if (point.actual >= point.lower50 && point.actual <= point.upper50) coverage50Hits += 1;
    }
    if (
      typeof point.lower80 === "number" && Number.isFinite(point.lower80) &&
      typeof point.upper80 === "number" && Number.isFinite(point.upper80) &&
      point.lower80 <= point.upper80
    ) {
      coverage80Samples += 1;
      if (point.actual >= point.lower80 && point.actual <= point.upper80) coverage80Hits += 1;
    }
  }

  const evaluatedSamples = matched.length;
  const denominatorAvailable = actualMagnitudeSum > 1e-12;
  const benchmarkDenominatorAvailable = benchmarkActualMagnitudeSum > 1e-12;
  const benchmarkWapePercent = benchmarkDenominatorAvailable
    ? benchmarkErrorSum / benchmarkActualMagnitudeSum * 100
    : null;
  const formulaWapeOnBenchmarkPercent = benchmarkDenominatorAvailable
    ? formulaErrorOnBenchmarkSum / benchmarkActualMagnitudeSum * 100
    : null;
  const wapeImprovementPercent = benchmarkWapePercent !== null && benchmarkWapePercent > 1e-12
    && formulaWapeOnBenchmarkPercent !== null
    ? (benchmarkWapePercent - formulaWapeOnBenchmarkPercent) / benchmarkWapePercent * 100
    : null;
  return {
    evaluatedSamples,
    mae: evaluatedSamples ? absoluteErrorSum / evaluatedSamples : null,
    rmse: evaluatedSamples ? Math.sqrt(squaredErrorSum / evaluatedSamples) : null,
    wapePercent: denominatorAvailable ? absoluteErrorSum / actualMagnitudeSum * 100 : null,
    biasPercent: denominatorAvailable ? signedErrorSum / actualMagnitudeSum * 100 : null,
    coverage50Percent: coverage50Samples ? coverage50Hits / coverage50Samples * 100 : null,
    coverage80Percent: coverage80Samples ? coverage80Hits / coverage80Samples * 100 : null,
    coverage50Samples,
    coverage80Samples,
    coverage50Hits,
    coverage80Hits,
    comparisonSamples,
    benchmarkWapePercent,
    formulaWapeOnBenchmarkPercent,
    wapeImprovementPercent,
    fromTimestamp: evaluatedSamples ? matched[0].timestamp : null,
    toTimestamp: evaluatedSamples ? matched[evaluatedSamples - 1].timestamp : null,
  };
}

function percentMetric(value: number | null): string {
  return value === null || !Number.isFinite(value) ? "—" : value.toFixed(1) + "%";
}

function medianNumber(values: number[]): number | null {
  const sorted = values.filter(Number.isFinite).sort((a, b) => a - b);
  if (!sorted.length) return null;
  const middle = Math.floor(sorted.length / 2);
  return sorted.length % 2 ? sorted[middle] : (sorted[middle - 1] + sorted[middle]) / 2;
}

function statusText(series: DcnSeries): string {
  if (series.status === "ready") return "data available";
  if (series.status === "no_data") return "waiting for data";
  if (series.status === "unregistered") return "not registered";
  if (series.status === "disabled") return "disabled";
  return series.status.replace(/_/g, " ");
}

function PanelCard({
  panel,
  search,
  onNavigateWindow,
  canNavigateLater,
  windowFromMs,
  windowToMs,
}: {
  panel: DcnPanel;
  search: string;
  onNavigateWindow?: (direction: -1 | 1) => void;
  canNavigateLater?: boolean;
  windowFromMs?: number | null;
  windowToMs?: number | null;
}) {
  const visible = panel.series.filter((item) => {
    const q = search.trim().toLowerCase();
    return !q || [item.label, item.series_id, item.itemid].some((value) => String(value || "").toLowerCase().includes(q));
  });
  if (!visible.length) return null;
  const ready = visible.filter((item) => item.status === "ready").length;
  return (
    <section className="dcn-panel-card">
      <div className="dcn-panel-heading">
        <div>
          <h2>{panel.title}</h2>
          <p>GRAFANA PANEL {panel.panel_id} · {panel.viz_type || "TIMESERIES"}</p>
        </div>
        <span className="dcn-panel-count">{ready}/{visible.length} with data</span>
      </div>
      {["stat", "gauge"].includes(String(panel.viz_type || "").toLowerCase()) ? (
        <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit,minmax(150px,1fr))", gap: 10, padding: "12px 0" }}>
          {visible.map((item, index) => {
            const ordered = item.points
              .filter((point) => Number.isFinite(point.timestamp_ms) && Number.isFinite(point.value))
              .sort((a, b) => a.timestamp_ms - b.timestamp_ms);
            const latest = ordered.length ? ordered[ordered.length - 1] : null;
            const maximum = ordered.length ? ordered.reduce((best, point) => point.value > best.value ? point : best, ordered[0]) : null;
            const selected = item.display_mode === "max" ? maximum : latest;
            return (
              <div key={(item.series_id || item.itemid || item.label) + "-" + index} style={{ border: "1px solid var(--line)", borderRadius: 10, padding: 12, minWidth: 0, background: "var(--surface-soft)" }}>
                <span style={{ display: "block", color: "var(--muted)", fontSize: 9, fontWeight: 800, overflowWrap: "anywhere" }}>{item.label}</span>
                <strong style={{ display: "block", marginTop: 8, fontSize: 23, color: selected ? "var(--ink)" : "var(--muted)", fontVariantNumeric: "tabular-nums" }}>{selected ? metricLabel(selected.value, item.unit) : "—"}</strong>
                <small style={{ display: "block", marginTop: 5, color: "var(--muted)", fontSize: 9 }}>{selected ? (item.display_mode === "max" ? "Maximum of loaded samples · " : "Latest stored · ") + timeLabel(selected.timestamp_ms) : statusText(item)}</small>
              </div>
            );
          })}
        </div>
      ) : <Chart
        series={visible}
        bands={{ outer: false, inner: false, median: false }}
        onNavigateWindow={onNavigateWindow}
        canNavigateLater={canNavigateLater}
        windowFromMs={windowFromMs}
        windowToMs={windowToMs}
      />}
      <div className="dcn-legend">
        {visible.map((item, index) => (
          <div className="dcn-legend-item" key={(item.series_id || "unregistered") + "-" + item.itemid + "-" + index} title={item.reason || item.series_id || ""}>
            <i className="dcn-legend-dot" style={{ background: item.status === "ready" ? LINE_COLORS[index % LINE_COLORS.length] : "#94a3b8" }} />
            <span>{item.label}</span>
            <span style={{ color: item.status === "ready" ? "var(--green)" : "var(--muted)" }}>· {statusText(item)}</span>
          </div>
        ))}
      </div>
      {visible.some((item) => item.status !== "ready") && (
        <div className="dcn-panel-alert">
          {visible.filter((item) => item.status !== "ready").length} signal(s) have no plotted samples or need attention. They are still listed above.
        </div>
      )}
    </section>
  );
}

type QueryAnalyticsProps = {
  panels: DcnPanel[];
  search: string;
  historical?: boolean;
  chartRangeKey?: string;
  requestedWindowHours?: number;
  onRequestWindowHours?: (hours: number) => void;
  onNavigateWindow?: (direction: -1 | 1) => void;
  windowFromMs?: number | null;
  windowToMs?: number | null;
};

/** One independent live chart per unique collected series; repeated panel references are deduplicated. */
function QueryAnalytics({
  panels,
  search,
  historical = false,
  chartRangeKey = "default",
  requestedWindowHours,
  onRequestWindowHours,
  onNavigateWindow,
  windowFromMs,
  windowToMs,
}: QueryAnalyticsProps) {
  const uniqueCards = new Map<string, { key: string; panel: DcnPanel; series: DcnSeries; panelTitles: string[] }>();
  for (const panel of panels) {
    panel.series.forEach((series, index) => {
      const identity = series.series_id
        ? `series:${series.series_id}`
        : series.itemid
          ? `item:${series.itemid}`
          : `query:${panel.panel_id}:${index}:${series.label}`;
      const existing = uniqueCards.get(identity);
      if (existing) {
        if (!existing.panelTitles.includes(panel.title)) existing.panelTitles.push(panel.title);
        return;
      }
      uniqueCards.set(identity, {
        key: identity,
        panel,
        series,
        panelTitles: [panel.title],
      });
    });
  }
  const queryCards = [...uniqueCards.values()]
    .filter(({ panelTitles, series }) => {
      const term = search.trim().toLowerCase();
      return !term || [...panelTitles, series.label, series.series_id, series.itemid]
        .some((value) => String(value || "").toLowerCase().includes(term));
    })
    .map((card, index) => ({ ...card, queryIndex: index + 1 }));
  const ready = queryCards.filter(({ series }) => series.status === "ready").length;
  const withNoData = queryCards.filter(({ series }) => series.status === "no_data").length;
  const unavailable = queryCards.length - ready - withNoData;
  const [bandVisibilityBySeries, setBandVisibilityBySeries] = useState<Record<string, BandVisibility>>({});
  const [baselineSourceBySeries, setBaselineSourceBySeries] = useState<Record<string, "core_active" | "formula_v3_candidate" | "formula_v3_frozen_reference">>({});
  const [thresholdInputBySeries, setThresholdInputBySeries] = useState<Record<string, ThresholdInput>>({});
  const activeBaselineCount = new Set(queryCards
    .filter(({ series }) => series.series_id && String(series.baseline_status || "").startsWith("active"))
    .map(({ series }) => series.series_id)).size;
  const formulaV3MatchedCount = queryCards.filter(({ series }) => series.formula_v3_status === "shadow_ready").length;
  const formulaV3PartialCount = queryCards.filter(({ series }) => series.formula_v3_status === "shadow_partial_ready").length;
  const validationBySeries = queryCards.map(({ key, series }) => {
    const strictPoints = series.formula_v3_points || [];
    const frozenPoints = series.formula_v3_frozen_points || [];
    // Never auto-select a frozen/saved reference when the current live model
    // is warming up. If current Formula V3 points exist, keep the operational
    // source selected even when none are READY; the readiness state must remain
    // visible instead of silently substituting an older calculation.
    const hasCurrentLivePoints = strictPoints.length > 0;
    const selectedSource = baselineSourceBySeries[key] ||
      (hasCurrentLivePoints ? "formula_v3_candidate" : "core_active");
    const frozenSelected = selectedSource === "formula_v3_frozen_reference";
    return {
      series,
      metrics: formulaV3ValidationMetrics(
        series,
        frozenSelected ? frozenPoints : strictPoints,
        frozenSelected,
      ),
    };
  });
  const validatedSeries = validationBySeries.filter(({ metrics }) => metrics.evaluatedSamples > 0);
  const wapeSeries = validatedSeries
    .map(({ metrics }) => metrics.wapePercent)
    .filter((value): value is number => value !== null);
  const medianSeriesWape = medianNumber(wapeSeries);
  const medianWapeImprovement = medianNumber(
    validatedSeries
      .map(({ metrics }) => metrics.wapeImprovementPercent)
      .filter((value): value is number => value !== null),
  );
  const comparisonSeriesCount = validatedSeries.filter(({ metrics }) => metrics.wapeImprovementPercent !== null).length;
  const pooledCoverage80Samples = validatedSeries.reduce((sum, item) => sum + item.metrics.coverage80Samples, 0);
  const pooledCoverage80Hits = validatedSeries.reduce((sum, item) => sum + item.metrics.coverage80Hits, 0);
  const pooledCoverage50Samples = validatedSeries.reduce((sum, item) => sum + item.metrics.coverage50Samples, 0);
  const pooledCoverage50Hits = validatedSeries.reduce((sum, item) => sum + item.metrics.coverage50Hits, 0);
  const totalValidationSamples = validatedSeries.reduce((sum, item) => sum + item.metrics.evaluatedSamples, 0);
  const coverage80Overall = pooledCoverage80Samples
    ? pooledCoverage80Hits / pooledCoverage80Samples * 100
    : null;
  const coverage50Overall = pooledCoverage50Samples
    ? pooledCoverage50Hits / pooledCoverage50Samples * 100
    : null;

  return (
    <section className="query-analytics" aria-label="Individual live query analytics">
      <div className="query-analytics-heading">
        <div>
          <span className="query-analytics-kicker">SIGNAL-LEVEL OBSERVABILITY</span>
          <h2>Query-Level Live Analytics</h2>
          <p>Each collected signal has an independent chart. Repeated references to the same series across panels are displayed only once.</p>
        </div>
        <div className="query-analytics-total"><strong>{queryCards.length}</strong><span>UNIQUE LIVE SERIES</span></div>
      </div>
      <section className="formula-v3-executive" aria-label="Formula v3 executive validation summary">
        <div className="formula-v3-executive-heading">
          <div>
            <span>MANAGEMENT VIEW · MODEL EVIDENCE</span>
            <h3>Formula v3 · Live Accuracy &amp; Validation</h3>
            <p>Per-Series comparison of current observations with the selected rolling READY model or the clearly labelled Frozen V3 test reference. Both are read-only and do not replace Core's active Baseline.</p>
          </div>
          <div className="formula-v3-executive-source">FORMULA V3 · READ ONLY</div>
        </div>
        <div className="formula-v3-executive-grid">
          <div><span>FORMULA V3 · MEDIAN WAPE</span><strong>{percentMetric(medianSeriesWape)}</strong><small>Lower is better · {wapeSeries.length} signals with valid denominator</small></div>
          <div><span>WAPE REDUCTION VS LAST WEEK</span><strong>{percentMetric(medianWapeImprovement)}</strong><small>Positive is better · median across {comparisonSeriesCount} comparable signals</small></div>
          <div><span>OBSERVED INSIDE 80% BAND</span><strong>{percentMetric(coverage80Overall)}</strong><small>Target 80% · {pooledCoverage80Samples.toLocaleString("en-US")} valid intervals</small></div>
          <div><span>OBSERVED INSIDE 50% BAND</span><strong>{percentMetric(coverage50Overall)}</strong><small>Target 50% · {pooledCoverage50Samples.toLocaleString("en-US")} valid intervals</small></div>
          <div><span>VALIDATED SAMPLES</span><strong>{totalValidationSamples.toLocaleString("en-US")}</strong><small>Across {validatedSeries.length} of {queryCards.length} visible signals</small></div>
        </div>
        <div className="formula-v3-executive-foot">
          Current dashboard window · every timestamp in the selected historical range is evaluated against the same Collector V4 Hot/Cold history.
          Comparator · same signal and same 2-minute slot one week earlier; only exact prior-week pairs are scored.
          Positive reduction means lower error than this reference; negative means higher error. Frozen V3 metrics use a fixed historical Level/calibration anchor and are test-only, not rolling operational acceptance. This snapshot does not prove a global minimum error.
        </div>
      </section>
      <div className="query-analytics-summary">
        <div><i className="query-dot query-dot-ready" /><strong>{ready}</strong><span>With data</span></div>
        <div><i className="query-dot query-dot-empty" /><strong>{withNoData}</strong><span>Waiting for data</span></div>
        <div><i className="query-dot query-dot-muted" /><strong>{unavailable}</strong><span>Disabled / Needs attention</span></div>
        <div><i className="query-dot query-dot-baseline" /><strong>{activeBaselineCount}</strong><span>Series with active Baseline</span></div>
        <div><i className="query-dot query-dot-ready" /><strong>{formulaV3MatchedCount}</strong><span>Formula V3 fully READY</span></div>
        <div><i className="query-dot query-dot-empty" /><strong>{formulaV3PartialCount}</strong><span>Formula V3 partially READY</span></div>
        <small>Latest data auto-refreshes every 30 seconds; historical windows stay fixed · Formula V3 evaluates all selected timestamps (up to 10,000 per series)</small>
      </div>
      {queryCards.length ? (
        <div className="query-analytics-grid">
          {queryCards.map(({ key, panel, series, queryIndex }) => {
            const ordered = series.points
              .filter((point) => Number.isFinite(point.timestamp_ms) && Number.isFinite(point.value))
              .sort((a, b) => a.timestamp_ms - b.timestamp_ms);
            const latest = ordered.length ? ordered[ordered.length - 1] : null;
            const first = ordered.length ? ordered[0] : null;
            const delta = latest && first ? latest.value - first.value : null;
            const status = series.status === "ready" ? "ready" : series.status === "no_data" ? "waiting" : "attention";
            const formulaCandidatePoints = (series.formula_v3_points || [])
              .filter((point) => point.status === "READY" && Number.isFinite(point.timestamp_ms) && Number.isFinite(point.expected))
              .map((point): BaselinePoint => ({
                timestamp_ms: point.timestamp_ms,
                slot_timestamp_ms: point.timestamp_ms,
                slot_offset_ms: 0,
                value: Number(point.expected),
                low_value: point.lower_80,
                high_value: point.upper_80,
                inner_low_value: point.lower_50,
                inner_high_value: point.upper_50,
                band_type: "robust_3sigma",
              }));
            const formulaCandidateAvailable = formulaCandidatePoints.length > 0;
            const formulaV3FrozenPoints = (series.formula_v3_frozen_points || [])
              .filter((point) => point.status === "FROZEN_TEST" && Number.isFinite(point.timestamp_ms) && Number.isFinite(point.expected))
              .map((point): BaselinePoint => ({
                timestamp_ms: point.timestamp_ms,
                slot_timestamp_ms: point.baseline_slot_timestamp_ms ?? point.timestamp_ms,
                slot_offset_ms: 0,
                value: Number(point.expected),
                low_value: point.lower_80,
                high_value: point.upper_80,
                inner_low_value: point.lower_50,
                inner_high_value: point.upper_50,
                band_type: "robust_3sigma",
              }));
            const formulaV3FrozenAvailable = formulaV3FrozenPoints.length > 0;
            const defaultBaselineSource = formulaCandidateAvailable
              ? "formula_v3_candidate"
              : formulaV3FrozenAvailable ? "formula_v3_frozen_reference" : "core_active";
            const baselineSource = baselineSourceBySeries[key] || defaultBaselineSource;
            const displaySeries: DcnSeries = baselineSource === "formula_v3_candidate"
              ? { ...series, baseline_points: formulaCandidatePoints, baseline_display_source: "formula_v3_candidate", baseline_id: series.formula_v3_run_id || "Formula v3 candidate" }
              : baselineSource === "formula_v3_frozen_reference"
                ? { ...series, baseline_points: formulaV3FrozenPoints, baseline_display_source: "formula_v3_candidate", baseline_id: "Frozen Formula v3 test reference" }
                : { ...series, baseline_display_source: "core_active" };
            const hasInnerQuantiles = (displaySeries.baseline_points || []).some(
              (point) => Number.isFinite(point.inner_low_value) && Number.isFinite(point.inner_high_value),
            );
            const thresholdInput = thresholdInputBySeries[key] || EMPTY_THRESHOLD_INPUT;
            const thresholdValues: BaselineThresholds = {
              abovePercent: parseThresholdPercent(thresholdInput.above),
              belowPercent: parseThresholdPercent(thresholdInput.below),
            };
            const hasThresholdInput = thresholdValues.abovePercent !== null || thresholdValues.belowPercent !== null;
            const hasBaselineMedian = (displaySeries.baseline_points || []).some(
              (point) => Number.isFinite(point.timestamp_ms) && Number.isFinite(point.value),
            );
            const updateThresholdInput = (field: keyof ThresholdInput, value: string) => {
              setThresholdInputBySeries((state) => ({
                ...state,
                [key]: { ...(state[key] || EMPTY_THRESHOLD_INPUT), [field]: value },
              }));
            };
            return (
              <article className="query-chart-card" key={key}>
                <div className="query-chart-card-head">
                  <div className="query-chart-title-wrap">
                    <span className="query-chart-index">QUERY {String(queryIndex).padStart(2, "0")} · PANEL {panel.panel_id}</span>
                    <h3>{series.label || "Unnamed query"}</h3>
                    <p>{panel.title}</p>
                  </div>
                  <span className={`query-status query-status-${status}`}>{status === "ready" ? (historical ? "HISTORICAL DATA" : "LIVE DATA") : status === "waiting" ? "NO SAMPLES" : statusText(series).toUpperCase()}</span>
                </div>
                <div className="query-chart-metrics">
                  <div><span>{historical ? "WINDOW END VALUE" : "LATEST VALUE"}</span><strong>{latest ? metricLabel(latest.value, series.unit) : "—"}</strong></div>
                  <div><span>COLLECTED POINTS</span><strong>{ordered.length.toLocaleString("en-US")}</strong></div>
                  <div><span>CHANGE IN WINDOW</span><strong className={delta === null ? "" : delta > 0 ? "query-positive" : delta < 0 ? "query-negative" : ""}>{delta === null ? "—" : (delta > 0 ? "+" : "") + metricLabel(delta, series.unit)}</strong></div>
                </div>
                <div className="query-band-controls query-band-controls-card" role="group" aria-label={"Baseline source and visibility controls for " + series.label}>
                  <span className="query-band-controls-label">Source</span>
                  <button type="button" className={baselineSource === "formula_v3_candidate" ? "is-active" : ""} aria-pressed={baselineSource === "formula_v3_candidate"} disabled={!formulaCandidateAvailable && !(series.formula_v3_points || []).length}
                    title={formulaCandidateAvailable ? "Select strict rolling live Formula v3 READY expected values and calibrated bands" : (series.formula_v3_points || []).length ? "Live model points exist but none are READY; selecting this source will show the readiness reason, not an expected curve" : "No live Formula v3 points are available"}
                    onClick={() => setBaselineSourceBySeries((state) => ({ ...state, [key]: "formula_v3_candidate" }))}>{series.formula_v3_source === "historical_artifact" ? "Saved Formula v3" : "Formula v3 Live"}</button>
                  <button type="button" className={baselineSource === "formula_v3_frozen_reference" ? "is-active" : ""} aria-pressed={baselineSource === "formula_v3_frozen_reference"} disabled={!formulaV3FrozenAvailable}
                    title={formulaV3FrozenAvailable ? "Test the saved historical V3 reference against current live telemetry; frozen Level and calibration, not operational READY" : (series.formula_v3_frozen_meta?.reason || "No saved READY V3 anchor is available for this Series")}
                    onClick={() => setBaselineSourceBySeries((state) => ({ ...state, [key]: "formula_v3_frozen_reference" }))}>Frozen V3 test</button>
                  <button type="button" className={baselineSource === "core_active" ? "is-active" : ""} aria-pressed={baselineSource === "core_active"}
                    onClick={() => setBaselineSourceBySeries((state) => ({ ...state, [key]: "core_active" }))}>Core Active</button>
                  {!formulaV3FrozenAvailable && (
                    <small className="query-threshold-help" style={{ flexBasis: "100%" }}>
                      Frozen V3 test unavailable · {series.formula_v3_frozen_meta?.reason || "No saved READY V3 anchor is available. The live model is recomputed directly from Collector V4."}
                    </small>
                  )}
                  {baselineSource === "formula_v3_candidate" && !formulaCandidateAvailable && (series.formula_v3_points || []).length > 0 && (
                    <small className="query-threshold-help" style={{ flexBasis: "100%" }}>
                      Formula v3 Live is selected, but the live window has no READY samples yet. Select Frozen V3 test to compare current telemetry against a clearly labelled, fixed historical reference.
                    </small>
                  )}
                  {baselineSource === "formula_v3_frozen_reference" && (
                    <small className="query-threshold-help" style={{ flexBasis: "100%" }}>
                      TEST ONLY · Weekly Base/Sigma come from the saved artifact; Level and m50/m80 are frozen at its last READY row. This does not change Core, active baselines or alerts.
                    </small>
                  )}
                  <span className="query-band-controls-label">Layers</span>
                  {(["outer", "inner", "median"] as const).map((layer) => {
                    const current = bandVisibilityBySeries[key] || DEFAULT_BANDS;
                    const labels = baselineSource === "formula_v3_candidate" || baselineSource === "formula_v3_frozen_reference"
                      ? { outer: "80% band", inner: "50% band", median: "Expected" }
                      : { outer: "P10–P90", inner: "P25–P75", median: "Median" };
                    const swatches = { outer: "query-band-outer", inner: "query-band-inner", median: "query-band-median" };
                    return (
                      <button key={layer} type="button" className={current[layer] ? "is-active" : ""} aria-pressed={current[layer]}
                        onClick={() => setBandVisibilityBySeries((state) => ({
                          ...state,
                          [key]: { ...(state[key] || DEFAULT_BANDS), [layer]: !(state[key] || DEFAULT_BANDS)[layer] },
                        }))}>
                        <i className={"query-band-swatch " + swatches[layer]} /> {labels[layer]}
                      </button>
                    );
                  })}
                  <button type="button" className="query-band-reset" onClick={() => setBandVisibilityBySeries((state) => ({ ...state, [key]: DEFAULT_BANDS }))}>Reset</button>
                </div>
                <div className="query-threshold-controls" role="group" aria-label={"Dynamic Baseline threshold controls for " + series.label}>
                  <label className="query-threshold-field query-threshold-above">
                    <span><i /> + ABOVE BASELINE</span>
                    <div>
                      <input type="number" min="0" step="any" inputMode="decimal" value={thresholdInput.above}
                        aria-label={"Percent above Baseline for " + series.label}
                        placeholder="Off"
                        onChange={(event) => updateThresholdInput("above", event.target.value)} />
                      <small>%</small>
                    </div>
                  </label>
                  <label className="query-threshold-field query-threshold-below">
                    <span><i /> − BELOW BASELINE</span>
                    <div>
                      <input type="number" min="0" step="any" inputMode="decimal" value={thresholdInput.below}
                        aria-label={"Percent below Baseline for " + series.label}
                        placeholder="Off"
                        onChange={(event) => updateThresholdInput("below", event.target.value)} />
                      <small>%</small>
                    </div>
                  </label>
                  <small className="query-threshold-help">Enter a percentage; leave a field empty to hide its line. Limits follow the selected Baseline source at each timestamp.</small>
                </div>
                <div className="query-chart-plot">
                  <Chart
                    key={key + ":" + chartRangeKey}
                    series={[displaySeries]}
                    bands={bandVisibilityBySeries[key] || DEFAULT_BANDS}
                    thresholds={thresholdValues}
                    onNavigateWindow={onNavigateWindow}
                    canNavigateLater={historical}
                    windowFromMs={windowFromMs}
                    windowToMs={windowToMs}
                  />
                </div>
                <section aria-label={"Formula v3 shadow analysis for " + series.label} style={{ borderTop: "1px solid var(--line)", paddingTop: 12, marginTop: 12, display: "grid", gap: 8 }}>
                  <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                    <strong style={{ fontSize: 11, letterSpacing: ".06em" }}>EXPERIMENTAL MODEL · FORMULA V3</strong>
                    <span className={"query-status " + (baselineSource === "formula_v3_frozen_reference" ? "query-status-waiting" : series.formula_v3_status === "shadow_ready" ? "query-status-ready" : "query-status-waiting")}>
                      {baselineSource === "formula_v3_frozen_reference"
                        ? "FROZEN TEST · NOT OPERATIONAL"
                        : series.formula_v3_source === "collector_v4_sqlite_recomputed" || series.formula_v3_source === "collector_v4_sqlite" || series.formula_v3_source === "collector_v4_revision_cache"
                        ? series.formula_v3_status === "shadow_ready"
                          ? historical ? "HISTORICAL · FULLY READY" : (series.formula_v3_historical_points || []).some((point) => point.status === "READY") ? "LIVE FULLY READY · SAVED BUILD AVAILABLE" : "LIVE FULLY READY"
                          : series.formula_v3_status === "shadow_partial_ready"
                            ? historical ? "HISTORICAL · PARTIAL READY" : "LIVE · PARTIAL READY"
                            : historical ? "HISTORICAL WARMUP" : (series.formula_v3_historical_points || []).some((point) => point.status === "READY") ? "LIVE WARMUP · SAVED BUILD READY" : "LIVE WARMUP"
                        : series.formula_v3_status === "shadow_ready" ? "ARTIFACT · FULLY READY"
                          : series.formula_v3_status === "shadow_partial_ready" ? "ARTIFACT · PARTIAL READY"
                          : series.formula_v3_status === "shadow_warmup"
                            ? (series.formula_v3_historical_points || []).some((point) => point.status === "READY") ? "ARTIFACT READY · OUTSIDE LIVE WINDOW" : "ARTIFACT WARMUP"
                            : series.formula_v3_status === "shadow_no_overlap"
                              ? (series.formula_v3_historical_points || []).some((point) => point.status === "READY") ? "SAVED ARTIFACT READY · NO LIVE OVERLAP" : "NO TIME OVERLAP"
                              : "PREVIEW NOT AVAILABLE"}
                    </span>
                  </div>
                  <FormulaV3AnalysisChart
                    series={series}
                    mode={baselineSource === "formula_v3_frozen_reference" ? "frozen" : "live"}
                    requestedWindowHours={requestedWindowHours}
                    chartRangeKey={chartRangeKey}
                    onRequestWindowHours={onRequestWindowHours}
                    onNavigateWindow={onNavigateWindow}
                    windowFromMs={windowFromMs}
                    windowToMs={windowToMs}
                  />
                  <small style={{ color: "var(--muted)", fontSize: 9 }}>Read-only comparison · model points are calculated for the selected historical window from Collector V4. Formula v3 does not change active Baseline, alerts, Core decisions or Collector behavior.</small>
                </section>
                {hasThresholdInput && !hasBaselineMedian && (
                  <p className="query-threshold-notice">Threshold values are saved for this query, but no active READY Baseline median points are available to draw the lines.</p>
                )}
                {displaySeries.baseline_points?.length && !hasInnerQuantiles && baselineSource === "core_active" && (
                  <p className="query-baseline-notice">
                    P25–P75 values are not stored in this Core active Baseline version.
                  </p>
                )}
                <div className="query-baseline-legend">
                  <span><i className="query-legend-live" /> OBSERVED TELEMETRY</span>
                  <span><i className="query-legend-baseline" /> {baselineSource === "formula_v3_candidate" ? "FORMULA V3 EXPECTED" : "CORE BASELINE MEDIAN"}</span>
                  <span><i className="query-legend-outer-band" /> {baselineSource === "formula_v3_candidate" ? "CALIBRATED 80% BAND" : "ROBUST ENVELOPE · ±3σ / P10–P90"}</span>
                  <span><i className="query-legend-inner-band" /> {baselineSource === "formula_v3_candidate" ? "CALIBRATED 50% BAND" : "INNER BAND · P25–P75"}</span>
                  {thresholdValues.abovePercent !== null && <span><i className="query-legend-threshold-upper" /> +{percentLabel(thresholdValues.abovePercent)} ABOVE</span>}
                  {thresholdValues.belowPercent !== null && <span><i className="query-legend-threshold-lower" /> −{percentLabel(thresholdValues.belowPercent)} BELOW</span>}
                  <small>{baselineSource === "formula_v3_candidate"
                    ? `FORMULA V3 · LIVE COLLECTOR RECOMPUTE · MODEL r${String(series.formula_v3_live_meta?.diagnostics?.cache_model_revision ?? "—")}`
                    : series.baseline_status === "active"
                    ? `CORE BASELINE · VERSION ${series.baseline_id || "ACTIVE"}`
                    : series.baseline_status === "active_no_ready_slots"
                      ? "CORE BASELINE · NO READY SLOTS IN THIS WINDOW"
                      : series.baseline_status === "unavailable"
                        ? "CORE BASELINE · NOT ACTIVATED"
                        : "CORE BASELINE · " + String(series.baseline_status || "UNKNOWN").replace(/_/g, " ").toUpperCase()}</small>
                </div>
                <div className="query-chart-foot">
                  <span>{series.source === "collector_v4_hot_cold_sqlite" ? "SOURCE · COLLECTOR V4 HOT/COLD SQLITE" : series.source === "collector_bus" ? "SOURCE · COLLECTOR BUS" : series.series_id ? `SERIES · ${series.series_id}` : series.itemid ? `ITEM · ${series.itemid}` : "UNMAPPED SOURCE QUERY"}</span>
                  <span>{latest ? `${historical ? "WINDOW END" : "LATEST"} · ${timeLabel(latest.timestamp_ms)} IRAN` : series.reason || statusText(series)}</span>
                </div>
                {series.source_audit && (
                  <small className="query-source-audit">
                    {series.source_audit.source_type === "legacy_collector_bus" ? "LEGACY COLLECTOR BUS RANGE AUDIT" : "COLLECTOR V4 HOT/COLD RANGE AUDIT"} · {Number(series.source_audit.rows_included || 0).toLocaleString("en-US")} usable rows · {Number(series.source_audit.observed_two_minute_slots || 0).toLocaleString("en-US")} unique 2-min slots / {Number(series.source_audit.expected_two_minute_slots || 0).toLocaleString("en-US")} expected · {Number(series.source_audit.dashboard_same_slot_rows_collapsed || 0).toLocaleString("en-US")} same-slot duplicates collapsed · {typeof series.source_audit.slot_coverage_ratio === "number" ? (series.source_audit.slot_coverage_ratio * 100).toFixed(2) + "% coverage between first/last rows" : "coverage unavailable"}
                    {typeof series.source_audit.requested_window_slot_coverage_ratio === "number" && (
                      <> · selected-window coverage {(series.source_audit.requested_window_slot_coverage_ratio * 100).toFixed(2)}% ({Number(series.source_audit.requested_window_observed_two_minute_slots || 0).toLocaleString("en-US")}/{Number(series.source_audit.requested_window_expected_two_minute_slots || 0).toLocaleString("en-US")} slots) · missing {Number(series.source_audit.requested_window_missing_two_minute_slots || 0).toLocaleString("en-US")}</>
                    )}
                    · grid offset P95 {typeof series.source_audit.timestamp_offset_ms?.p95 === "number" ? series.source_audit.timestamp_offset_ms.p95.toLocaleString("en-US") + " ms" : "—"}
                    {typeof series.source_audit.source_cadence?.median_seconds === "number" && (
                      <> · canonical cadence P50/P95 {Number(series.source_audit.source_cadence.median_seconds).toFixed(1)}/{Number(series.source_audit.source_cadence.p95 ?? 0).toFixed(1)} s</>
                    )}
                    {typeof series.source_audit.ingest_lag_seconds_at_collection?.p95 === "number" && (
                      <> · ingest lag at collection P95 {Number(series.source_audit.ingest_lag_seconds_at_collection.p95).toFixed(1)} s</>
                    )}
                    · source epoch timestamps displayed in Asia/Tehran (no epoch timezone rewrite)
                    {Number.isSafeInteger(series.source_audit.source_timestamp_min_ms) && Number.isSafeInteger(series.source_audit.source_timestamp_max_ms) && (
                      <> · eligible timestamp span {timeLabel(Number(series.source_audit.source_timestamp_min_ms))} — {timeLabel(Number(series.source_audit.source_timestamp_max_ms))} IRAN</>
                    )}
                    {series.source_audit.rows_excluded_by_reason && Object.entries(series.source_audit.rows_excluded_by_reason as Record<string, unknown>).some(([, count]) => Number(count) > 0) && (
                      <> · excluded {Object.entries(series.source_audit.rows_excluded_by_reason as Record<string, unknown>)
                        .filter(([, count]) => Number(count) > 0)
                        .map(([reason, count]) => reason + " " + Number(count).toLocaleString("en-US"))
                        .join(", ")}</>
                    )}
                  </small>
                )}
              </article>
            );
          })}
        </div>
      ) : (
        <div className="query-analytics-empty">No queries match the current filter.</div>
      )}
    </section>
  );
}


export function SourceDashboardPage({ dashboardType }: { dashboardType: "dcn" | "mci-wan" | "keyhan-users" | "shad-rubika" }) {
  const [data, setData] = useState<DcnPayload | null>(null);
  const [limit, setLimit] = useState("180");
  const [rangeHours, setRangeHours] = useState("24");
  const [rangeEndMs, setRangeEndMs] = useState<number | null>(null);
  const [historyOverview, setHistoryOverview] = useState<HistoryOverview | null>(null);
  const [historyOverviewError, setHistoryOverviewError] = useState("");
  const [search, setSearch] = useState("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [lastUpdatedAt, setLastUpdatedAt] = useState<number | null>(null);
  const requestSequence = useRef(0);
  const refreshInFlight = useRef(false);
  const refreshPending = useRef(false);
  const refreshPendingIncludeShadow = useRef(false);
  const refreshCallback = useRef<((options?: { includeShadow?: boolean }) => Promise<void>) | null>(null);
  const formulaV3ItemsRef = useRef<Record<string, any>>({});
  const componentMounted = useRef(true);

  const latestAvailableEndMs =
    positiveTimestamp(data?.time_window?.latest_data_timestamp_ms) ??
    positiveTimestamp(historyOverview?.latest_data_timestamp_ms) ??
    positiveTimestamp(historyOverview?.window_end_ms) ??
    Date.now();
  const effectiveRangeEndMs = rangeEndMs ??
    positiveTimestamp(data?.time_window?.to_ms) ??
    latestAvailableEndMs;

  const requestShadWindowHours = useCallback((hours: number) => {
    if (!Number.isFinite(hours)) return;
    const boundedHours = Math.max(0.25, Math.min(168, hours));
    setRangeHours(String(boundedHours));
  }, []);

  const navigateShadWindow = useCallback((direction: -1 | 1) => {
    const durationMs = Number(rangeHours) * 60 * 60 * 1000;
    if (!Number.isFinite(durationMs) || durationMs <= 0) return;
    const currentEnd = rangeEndMs ?? effectiveRangeEndMs;
    const currentStart = currentEnd - durationMs;
    let nextEnd: number;

    if (direction < 0) {
      const overviewPreviousTimestamp = (historyOverview?.series || [])
        .flatMap((item) => item.points || [])
        .reduce<number | null>((best, point) => {
          const timestamp = Number(point.timestamp_ms);
          return Number.isSafeInteger(timestamp) && timestamp > 0 && timestamp < currentStart &&
            (best === null || timestamp > best) ? timestamp : best;
        }, null);
      const previousDataTimestamp =
        positiveTimestamp(data?.time_window?.previous_data_timestamp_ms) ?? overviewPreviousTimestamp;
      const previousWindowStart = currentStart - durationMs;
      // If the immediately preceding full window contains any eligible data,
      // end exactly at currentStart. Do not anchor to its last 2-minute sample:
      // doing so would make two nominal 6-hour windows overlap almost entirely.
      // If the whole adjacent window is empty, jump to the last real sample
      // before it so the selected window lands on retained history.
      nextEnd = previousDataTimestamp !== null && previousDataTimestamp >= previousWindowStart
        ? currentStart
        : previousDataTimestamp ?? currentStart;
      if (historyOverview) {
        nextEnd = Math.max(nextEnd, historyOverview.window_start_ms + durationMs);
      }
      setRangeEndMs(nextEnd);
      return;
    }

    nextEnd = currentEnd + durationMs;
    if (nextEnd >= latestAvailableEndMs - 30_000) {
      setRangeEndMs(null);
    } else {
      setRangeEndMs(nextEnd);
    }
  }, [rangeHours, rangeEndMs, effectiveRangeEndMs, latestAvailableEndMs, historyOverview, data]);

  const chartRangeKey = dashboardType === "shad-rubika"
    ? `${rangeHours}:${rangeEndMs ?? "latest"}`
    : "live";
  const rangeWindowLabel = (() => {
    const hours = Number(rangeHours);
    if (!Number.isFinite(hours) || hours <= 0) return "SELECTED";
    if (hours < 1) return `${Math.round(hours * 60)}-MINUTE`;
    if (hours >= 24) return `${hours / 24}-DAY`;
    return `${hours}-HOUR`;
  })();

  useEffect(() => {
    if (dashboardType === "shad-rubika") {
      setRangeHours("24");
      setRangeEndMs(null);
    }
  }, [dashboardType]);

  useEffect(() => {
    componentMounted.current = true;
    return () => {
      componentMounted.current = false;
      refreshPending.current = false;
      refreshPendingIncludeShadow.current = false;
    };
  }, []);

  useEffect(() => {
    if (dashboardType !== "shad-rubika") {
      setHistoryOverview(null);
      setHistoryOverviewError("");
      return;
    }
    let active = true;
    fetchSourceDashboardOverview(90).then((payload) => {
      if (!active) return;
      if (payload?.status === "ok" && Array.isArray(payload.series)) {
        setHistoryOverview(payload as HistoryOverview);
        setHistoryOverviewError("");
      } else {
        setHistoryOverviewError(String(payload?.error || "The 90-day history overview is unavailable."));
      }
    }).catch((reason) => {
      if (active) setHistoryOverviewError(errorMessage(reason));
    });
    return () => { active = false; };
  }, [dashboardType]);
  const refresh = useCallback(async (options: { includeShadow?: boolean } = {}) => {
    const includeShadow = options.includeShadow !== false;
    // Coalesce overlapping refreshes without invalidating the in-flight request.
    // Previously requestSequence was incremented before this guard, so every
    // background poll marked the active request stale. A slow Formula V3 build
    // could therefore be cancelled and re-queued repeatedly, delaying the first
    // complete graph/model update until polling happened to stop.
    if (refreshInFlight.current) {
      // A periodic poll during a slow shadow rebuild must not create an
      // endless chain of complete 84-day rebuilds. The in-flight refresh
      // already fetches the latest consistent Collector V4 snapshot.
      return;
    }
    const requestId = ++requestSequence.current;
    refreshInFlight.current = true;
    setLoading(true);
    try {
      const isShadRubika = dashboardType === "shad-rubika";
      const rangeDurationMs = Number(rangeHours) * 60 * 60 * 1000;
      const rangeToMs = rangeEndMs ?? Date.now();
      const rangeFromMs = rangeToMs - rangeDurationMs;
      const result = dashboardType === "mci-wan"
        ? await fetchMciWanDashboard(Number(limit))
        : dashboardType === "dcn"
          ? await fetchDcnDashboard(Number(limit))
          : await fetchSourceDashboard(
              dashboardType,
              Number(limit),
              isShadRubika && rangeEndMs !== null ? rangeFromMs : undefined,
              isShadRubika && rangeEndMs !== null ? rangeToMs : undefined,
              isShadRubika && rangeEndMs === null
                ? { followLatest: true, windowHours: Number(rangeHours) }
                : {},
            );
      if (requestId !== requestSequence.current) return;
      if (result.status !== "ok") throw new Error(result.error || "Source dashboard data is unavailable.");

      const seriesTimestamps: Record<string, number[]> = {};
      for (const panel of (result.panels || []) as DcnPanel[]) {
        for (const series of panel.series || []) {
          const sid = String(series.series_id || "").trim();
          if (!sid || !series.points?.length || seriesTimestamps[sid]) continue;
          seriesTimestamps[sid] = [...new Set(series.points
            .map((point) => Number(point.timestamp_ms))
            .filter((timestamp) => Number.isSafeInteger(timestamp) && timestamp > 0))]
            .sort((a, b) => a - b);
        }
      }

      let baselineItems: Record<string, any> = {};
      let formulaV3Items: Record<string, any> = includeShadow ? {} : formulaV3ItemsRef.current;
      // Keep the last successfully completed prediction while the next
      // causal evaluation runs. A refresh is not a model reset.


      // Publish raw telemetry immediately. The operator should not wait for
      // the historical model or the legacy baseline endpoint before seeing
      // the actual Collector V4 points on the main chart.
      if (isShadRubika && requestId === requestSequence.current) {
        setData((previous) => {
          const previousBySeries = new Map<string, any>();
          for (const previousPanel of previous?.panels || []) {
            for (const previousSeries of previousPanel.series || []) {
              if (previousSeries.series_id) previousBySeries.set(previousSeries.series_id, previousSeries);
            }
          }
          const rawFirstPanels = (result.panels || []).map((panel: DcnPanel) => ({
            ...panel,
            series: (panel.series || []).map((series) => {
              const old = previousBySeries.get(series.series_id || "");
              const validTimestamps = new Set((series.points || []).map((point) => Number(point.timestamp_ms)));
              const oldPredictions = (old?.formula_v3_points || []).filter(
                (point: any) => validTimestamps.has(Number(point.timestamp_ms)),
              );
              const oldBaseline = (old?.baseline_points || []).filter(
                (point: any) => validTimestamps.has(Number(point.timestamp_ms)),
              );
              return {
                ...series,
                baseline_points: oldBaseline,
                baseline_status: oldBaseline.length ? old?.baseline_status : "loading",
                baseline_reason: oldBaseline.length ? old?.baseline_reason : null,
                formula_v3_points: oldPredictions,
                formula_v3_status: oldPredictions.length ? "shadow_partial_ready" : "loading_history",
                formula_v3_reason: oldPredictions.length
                  ? "Refreshing Formula V3 from Collector V4. Existing predictions are retained only at their original timestamps; newly collected points await calculation."
                  : "Raw data is visible. Formula V3 is calculating from the existing Collector V4 history.",
                formula_v3_meta: oldPredictions.length ? old?.formula_v3_meta : null,
                formula_v3_live_meta: oldPredictions.length ? old?.formula_v3_live_meta : null,
                formula_v3_frozen_points: oldPredictions.length ? old?.formula_v3_frozen_points : [],
                formula_v3_frozen_meta: oldPredictions.length ? old?.formula_v3_frozen_meta : null,
              };
            }),
          }));
          return { ...result, panels: rawFirstPanels } as DcnPayload;
        });
        setLastUpdatedAt(Date.now());
        setError("");
      }

      const shadowSeriesIds = new Set(["SHAD_RUBIKA_TRAFFIC", "SHAD_RUBIKA_SESSIONS"]);
      const shadowEntries = Object.entries(seriesTimestamps).filter(([seriesId]) =>
        shadowSeriesIds.has(seriesId),
      );
      const baselinePromise = Object.keys(seriesTimestamps).length
        ? fetchBaselineCurves(seriesTimestamps).catch(() => null)
        : Promise.resolve(null);
      const shadowPromise = includeShadow && shadowEntries.length
        ? fetchFormulaV3ShadowCurves(Object.fromEntries(shadowEntries)).catch((reason) => ({
            items: Object.fromEntries(shadowEntries.map(([seriesId]) => [
              seriesId,
              { status: "shadow_unavailable", reason: errorMessage(reason), points: [] },
            ])),
          }))
        : Promise.resolve(null);
      const [baselineResult, shadowResult] = await Promise.all([baselinePromise, shadowPromise]);
      baselineItems = baselineResult?.items || {};
      if (includeShadow) {
        const nextItems = shadowResult?.items || {};
        const retainedItems: Record<string, any> = {};
        for (const [seriesId, next] of Object.entries(nextItems) as [string, any][]) {
          const previous = formulaV3ItemsRef.current[seriesId];
          const oldPoints = Array.isArray(previous?.points) ? previous.points : [];
          const newPoints = Array.isArray(next?.points) ? next.points : [];
          const requested = new Set(seriesTimestamps[seriesId] || []);
          const retainedOld = oldPoints.filter((point: any) =>
            requested.has(Number(point.timestamp_ms)) &&
            !newPoints.some((current: any) => Number(current.timestamp_ms) === Number(point.timestamp_ms))
          );
          // Never substitute an old revision when a new one has actually
          // returned evaluated points. A temporary failure is explicitly shown.
          if (newPoints.length === 0 && retainedOld.length > 0) {
            retainedItems[seriesId] = {
              ...previous,
              points: retainedOld,
              status: "shadow_partial_ready",
              reason: `Live refresh incomplete (${String(next?.status || "unavailable")}: ${String(next?.reason || "no model response")}). Displaying only previously evaluated timestamps.`,
            };
          } else {
            retainedItems[seriesId] = next;
          }
        }
        formulaV3Items = retainedItems;
        formulaV3ItemsRef.current = retainedItems;
      }
      if (requestId !== requestSequence.current) return;
      const panelsWithBaselines = (result.panels || []).map((panel: DcnPanel) => ({
        ...panel,
        series: (panel.series || []).map((series) => {
          const baseline = series.series_id ? baselineItems[series.series_id] : null;
          const formulaV3 = series.series_id ? formulaV3Items[series.series_id] : null;
          const currentTimestamps = new Set((series.points || []).map((point) => Number(point.timestamp_ms)));
          const isFormulaV3Series = series.series_id === "SHAD_RUBIKA_TRAFFIC" || series.series_id === "SHAD_RUBIKA_SESSIONS";
          const formulaV3Points = includeShadow
            ? formulaV3?.points || []
            : (formulaV3?.points || []).filter((point: any) => currentTimestamps.has(Number(point.timestamp_ms)));
          const hasPreviousShadowPoints = Array.isArray(formulaV3?.points) && formulaV3.points.length > 0;
          const shadowWindowIncomplete = !includeShadow && isFormulaV3Series &&
            hasPreviousShadowPoints && formulaV3Points.length < currentTimestamps.size;
          return {
            ...series,
            baseline_points: baseline?.points || [],
            baseline_status: baseline?.status || "unavailable",
            baseline_id: baseline?.baseline_id || null,
            baseline_reason: baseline?.reason || (baseline ? null : "active Baseline data could not be loaded"),
            formula_v3_points: formulaV3Points,
            formula_v3_historical_points: formulaV3?.historical_artifact_points || [],
            formula_v3_historical_source: formulaV3?.historical_artifact_source || null,
            formula_v3_historical_run_id: formulaV3?.historical_artifact_id || null,
            formula_v3_historical_build_metrics: formulaV3?.historical_build_metrics || null,
            formula_v3_frozen_points: formulaV3?.frozen_reference_points || [],
            formula_v3_frozen_meta: formulaV3?.frozen_reference_meta || null,
            formula_v3_status: shadowWindowIncomplete
              ? (formulaV3Points.length ? "shadow_partial_ready" : "shadow_warmup")
              : formulaV3?.status || "shadow_unavailable",
            formula_v3_source: formulaV3?.source || null,
            formula_v3_reason: shadowWindowIncomplete
              ? "Background polling kept the last completed Formula V3 snapshot. Click Refresh to calculate predictions for the newest raw samples."
              : formulaV3?.reason || null,
            formula_v3_run_id: formulaV3?.baseline_id || formulaV3?.historical_artifact_id || null,
            formula_v3_meta: formulaV3?.formula_v3 || null,
            formula_v3_live_meta: formulaV3?.live_formula_v3 || formulaV3?.formula_v3 || null,
            formula_v3_build_metrics: formulaV3?.build_metrics || null,
          };
        }),
      }));
      setData({ ...result, panels: panelsWithBaselines } as DcnPayload);
      const responseLatestTimestamp = Number(result.time_window?.latest_data_timestamp_ms);
      if (Number.isSafeInteger(responseLatestTimestamp) && responseLatestTimestamp > 0) {
        setHistoryOverview((previous) => previous
          ? { ...previous, latest_data_timestamp_ms: responseLatestTimestamp }
          : previous);
      }
      setLastUpdatedAt(Date.now());
      setError("");
    } catch (reason) {
      if (requestId === requestSequence.current) setError(errorMessage(reason));
    } finally {
      refreshInFlight.current = false;
      if (requestId === requestSequence.current) setLoading(false);
      if (refreshPending.current) {
        const pendingIncludeShadow = refreshPendingIncludeShadow.current;
        refreshPending.current = false;
        refreshPendingIncludeShadow.current = false;
        if (componentMounted.current && refreshCallback.current) {
          void refreshCallback.current({ includeShadow: pendingIncludeShadow });
        }
      }
    }
  }, [limit, dashboardType, rangeHours, rangeEndMs]);

  useEffect(() => {
    refreshCallback.current = refresh;
  }, [refresh]);

  const hasTransientV4ReadIssue = useMemo(() => {
    if (dashboardType !== "shad-rubika") return false;
    return (data?.panels || []).some((panel) => (panel.series || []).some((series) =>
      (series.series_id === "SHAD_RUBIKA_SESSIONS" || series.series_id === "SHAD_RUBIKA_TRAFFIC") &&
      series.status === "source_unavailable" &&
      /PermissionError|access is denied|sharing violation|unable to open database file/i.test(String(series.reason || ""))
    ));
  }, [dashboardType, data?.panels]);

  useEffect(() => {
    if (!hasTransientV4ReadIssue) return;
    // Startup-time Windows/SQLite sharing contention should not leave the
    // operator staring at an empty Sessions panel until the normal 2-minute poll.
    const timer = window.setTimeout(() => {
      void refresh({ includeShadow: true });
    }, 8_000);
    return () => window.clearTimeout(timer);
  }, [hasTransientV4ReadIssue, lastUpdatedAt, refresh]);

  useEffect(() => {
    void refresh({ includeShadow: true });
    // Poll Shad/Rubika every 30s so a newly committed Collector V4 sample is
    // reflected promptly. Formula V3 uses the server-side raw-revision cache
    // preflight, so unchanged SQLite revisions do not trigger a full rebuild.
    const timer = dashboardType === "shad-rubika" && rangeEndMs !== null
      ? null
      : window.setInterval(
          () => void refresh({ includeShadow: dashboardType === "shad-rubika" }),
          dashboardType === "shad-rubika" ? 30000 : 30000,
        );
    return () => {
      if (timer !== null) window.clearInterval(timer);
      requestSequence.current += 1;
    };
  }, [refresh, dashboardType, rangeEndMs]);

  const filteredPanels = useMemo(() => (data?.panels || []).filter((panel) =>
    !search.trim() || panel.title.toLowerCase().includes(search.trim().toLowerCase()) ||
    panel.series.some((item) => [item.label, item.series_id, item.itemid].some((value) => String(value || "").toLowerCase().includes(search.trim().toLowerCase())))
  ), [data?.panels, search]);

  const readySignals = data?.ready_series_count || 0;
  const totalSignals = data?.unique_series_count || 0;
  const shadSlotAlignment = useMemo(() => {
    const allSeries = (data?.panels || []).flatMap((panel) => panel.series || []);
    const sessions = allSeries.find((item) => item.series_id === "SHAD_RUBIKA_SESSIONS");
    const traffic = allSeries.find((item) => item.series_id === "SHAD_RUBIKA_TRAFFIC");
    if (!sessions || !traffic) return null;
    const slots = (item: DcnSeries) => new Set((item.points || [])
      .map((point) => point.baseline_slot_timestamp_ms ?? point.timestamp_ms)
      .filter((timestamp) => Number.isSafeInteger(timestamp) && timestamp > 0));
    const sessionSlots = slots(sessions);
    const trafficSlots = slots(traffic);
    let common = 0;
    for (const slot of sessionSlots) if (trafficSlots.has(slot)) common += 1;
    return {
      sessions: sessionSlots.size,
      traffic: trafficSlots.size,
      common,
      sessionsOnly: sessionSlots.size - common,
      trafficOnly: trafficSlots.size - common,
    };
  }, [data?.panels]);
  const shadWindowCoverage = useMemo(() => {
    const allSeries = (data?.panels || []).flatMap((panel) => panel.series || []);
    const summarize = (seriesId: string) => {
      const item = allSeries.find((candidate) => candidate.series_id === seriesId);
      if (!item) return null;
      const audit = item.source_audit || {};
      const formulaMeta = item.formula_v3_live_meta || item.formula_v3_meta || {};
      const diagnostics = formulaMeta.diagnostics || {};
      const numeric = (value: unknown) =>
        value === null || value === undefined || value === "" || !Number.isFinite(Number(value))
          ? null
          : Number(value);
      return {
        rawPoints: (item.points || []).length,
        expectedSlots: numeric(audit.requested_window_expected_two_minute_slots),
        observedSlots: numeric(audit.requested_window_observed_two_minute_slots),
        missingSlots: numeric(audit.requested_window_missing_two_minute_slots),
        readyPoints: numeric(diagnostics.ready_points),
        requestedPoints: numeric(diagnostics.requested_points),
        firstTimestamp: item.points?.length ? item.points[0].timestamp_ms : null,
        lastTimestamp: item.points?.length ? item.points[item.points.length - 1].timestamp_ms : null,
      };
    };
    return {
      sessions: summarize("SHAD_RUBIKA_SESSIONS"),
      traffic: summarize("SHAD_RUBIKA_TRAFFIC"),
    };
  }, [data?.panels]);
  const latestEligibleMs = positiveTimestamp(data?.time_window?.latest_data_timestamp_ms);
  const latestRawMs = positiveTimestamp(data?.time_window?.latest_raw_data_timestamp_ms);
  const latestRawQuality = data?.time_window?.latest_raw_quality_by_series
    ? Object.entries(data.time_window.latest_raw_by_series || {})
        .filter(([, timestamp]) => positiveTimestamp(timestamp) !== null)
        .sort((left, right) => Number(right[1]) - Number(left[1]))[0]?.[0]
    : undefined;
  const latestRawQualityLabel = latestRawQuality
    ? data?.time_window?.latest_raw_quality_by_series?.[latestRawQuality] || "unknown"
    : null;
  const latestEligibleAgeMinutes = latestEligibleMs === null
    ? null
    : Math.max(0, (Date.now() - latestEligibleMs) / 60_000);
  const latestRawIsNewerThanEligible = latestRawMs !== null &&
    (latestEligibleMs === null || latestRawMs > latestEligibleMs);

  return (
    <div className={"dcn-dashboard" + (dashboardType === "shad-rubika" ? " dcn-dashboard-shad-rubika" : "")}>
      <div className="phase-d-panel">
        <div className="dcn-panel-heading">
          <div>
            <div className="eyebrow">{dashboardType === "mci-wan" ? "MCI WAN · SOURCE DASHBOARD REPLICA" : dashboardType === "dcn" ? "MCI DATA CENTER · SOURCE DASHBOARD REPLICA" : dashboardType === "keyhan-users" ? "KEYHAN USERS · SOURCE DASHBOARD REPLICA" : "SHAD + RUBIKA · SOURCE DASHBOARD REPLICA"}</div>
            <h2 style={{ margin: "5px 0 4px" }}>{data?.dashboard_title || (dashboardType === "mci-wan" ? "MCI-WAN Dashboard" : dashboardType === "dcn" ? "DCN Dashboard" : dashboardType === "keyhan-users" ? "Keyhan Users Dashboard" : "Shad + Rubika Dashboard")}</h2>
            <p className="dcn-source-note">Panel layout and signal definitions are read from {dashboardType === "mci-wan" ? "Other-Data/grafana-mci-wan.json" : dashboardType === "dcn" ? "Other-Data/grafana-mci-dcn.json" : dashboardType === "keyhan-users" ? "Other-Data/grafana-keyhan-users.json" : "Other-Data/grafana-rubika.json"}. {dashboardType === "shad-rubika" ? "Shad/Rubika Traffic and Sessions are read from authoritative Collector V4 Hot + Cold SQLite; other registered signals retain their configured source." : "Telemetry is read from the configured collector source."}</p>
          </div>
          <Waves size={25} color="var(--blue)" />
        </div>
        <div className="dcn-toolbar">
          <div style={{ display: "flex", gap: 8, alignItems: "center", flex: 1, minWidth: 180 }}>
            <Search size={16} color="var(--muted)" />
            <input aria-label="Filter dashboard panels and signals" placeholder="Filter by panel, signal, or series ID…" value={search} onChange={(event) => setSearch(event.target.value)} />
          </div>
          {dashboardType === "shad-rubika" ? (
            <div className="shad-history-toolbar" role="group" aria-label="Historical chart navigation">
              <Clock3 size={15} />
              <select aria-label="Historical time window" value={rangeHours} onChange={(event) => setRangeHours(event.target.value)}>
                <option value="0.25">Last 15 minutes</option>
                <option value="1">Last 1 hour</option>
                <option value="6">Last 6 hours</option>
                <option value="12">Last 12 hours</option>
                <option value="24">Last 24 hours</option>
                <option value="48">Last 2 days</option>
                <option value="72">Last 3 days</option>
                <option value="168">Last 7 days</option>
              </select>
              <button type="button" onClick={() => navigateShadWindow(-1)} title="Move to the previous time window" aria-label="Previous time window"><ChevronLeft size={16} /> Earlier</button>
              <button type="button" onClick={() => navigateShadWindow(1)} disabled={rangeEndMs === null} title="Move to the next time window" aria-label="Next time window">Later <ChevronRight size={16} /></button>
              <button type="button" onClick={() => setRangeEndMs(null)} disabled={rangeEndMs === null} title="Return to the latest data">Latest</button>
            </div>
          ) : (
            <select aria-label="Points per signal" value={limit} onChange={(event) => setLimit(event.target.value)}>
              <option value="60">Last 60 points</option>
              <option value="180">Last 180 points</option>
              <option value="360">Last 360 points</option>
              <option value="720">Last 720 points</option>
            </select>
          )}
          <button type="button" onClick={() => void refresh({ includeShadow: true })} disabled={loading}><RefreshCw size={14} /> {loading ? "Refreshing…" : "Refresh"}</button>
        </div>
        {dashboardType === "shad-rubika" && (
          <p className="dcn-source-note">Historical source: Collector V4 Hot + Cold SQLite · {rangeEndMs === null ? "Following latest stored data" : "Historical"} {rangeWindowLabel.toLowerCase()} window · {timeLabel(effectiveRangeEndMs - Number(rangeHours) * 3600000)} — {timeLabel(effectiveRangeEndMs)} Iran · earlier navigation skips empty data gaps and opens the previous available history window.</p>
        )}
        {dashboardType === "shad-rubika" && data?.time_window && (
          <p className="dcn-source-note" role="status" aria-live="polite">
            {latestEligibleMs === null
              ? "No eligible Collector V4 timestamp is available. The dashboard will not invent or extrapolate live samples."
              : `Latest eligible source sample · ${timeLabel(latestEligibleMs)} Iran · ${latestEligibleAgeMinutes !== null && latestEligibleAgeMinutes >= 1 ? `${latestEligibleAgeMinutes.toFixed(1)} min behind current time` : "current"}.`}
            {latestRawIsNewerThanEligible && latestRawMs !== null
              ? ` Newer raw record exists at ${timeLabel(latestRawMs)} (${latestRawQualityLabel}); it is excluded from plotted/model input by source-quality rules.`
              : ""}
            {latestEligibleAgeMinutes !== null && latestEligibleAgeMinutes > 5
              ? " Collector V4 has not committed a fresh eligible sample recently; check the Collector run status rather than waiting for the dashboard model."
              : ""}
          </p>
        )}
        {dashboardType === "shad-rubika" && shadSlotAlignment && (
          <p className="dcn-source-note">SERIES SLOT ALIGNMENT · Sessions {shadSlotAlignment.sessions.toLocaleString("en-US")} slots · Traffic {shadSlotAlignment.traffic.toLocaleString("en-US")} slots · shared {shadSlotAlignment.common.toLocaleString("en-US")} · Sessions-only {shadSlotAlignment.sessionsOnly.toLocaleString("en-US")} · Traffic-only {shadSlotAlignment.trafficOnly.toLocaleString("en-US")}. Formula V3 matches observations by canonical 2-minute slot.</p>
        )}
        {dashboardType === "shad-rubika" && shadWindowCoverage && (
          <p className="dcn-source-note">
            {rangeWindowLabel} SOURCE WINDOW · Sessions {shadWindowCoverage.sessions?.observedSlots ?? "—"}/{shadWindowCoverage.sessions?.expectedSlots ?? "—"} source slots · {shadWindowCoverage.sessions?.readyPoints ?? "—"}/{shadWindowCoverage.sessions?.requestedPoints ?? "—"} Formula READY · Traffic {shadWindowCoverage.traffic?.observedSlots ?? "—"}/{shadWindowCoverage.traffic?.expectedSlots ?? "—"} source slots · {shadWindowCoverage.traffic?.readyPoints ?? "—"}/{shadWindowCoverage.traffic?.requestedPoints ?? "—"} Formula READY. The raw observed line remains visible even when an individual model point is not READY.
          </p>
        )}
        {error && <p role="alert" aria-live="polite" style={{ color: "var(--red)", fontSize: 12 }}>
          <AlertCircle size={14} /> {data ? "Refresh failed. Showing the last successful snapshot. " : ""}{error}
        </p>}
        <p className="dcn-source-note" aria-live="polite">
          {lastUpdatedAt ? "Last successful refresh · " + timeLabel(lastUpdatedAt) + " IRAN" : loading ? "Loading the first source snapshot…" : "No successful source snapshot yet"}
          {loading && data ? " · Refreshing in background" : ""}
          {hasTransientV4ReadIssue ? " · Temporary Collector V4 file-access contention · retrying automatically" : ""}
        </p>
        <div className="dcn-summary">
          <div className="dcn-summary-card"><span>GRAFANA PANELS</span><strong>{data?.panel_count ?? "—"}</strong><small>Source panel layout</small></div>
          <div className="dcn-summary-card"><span>QUERY REFERENCES</span><strong>{data?.raw_query_count ?? "—"}</strong><small>Includes repeated panel references</small></div>
          <div className="dcn-summary-card"><span>UNIQUE SIGNALS</span><strong>{totalSignals || "—"}</strong><small>Deduplicated source metrics</small></div>
          <div className="dcn-summary-card"><span>WITH STORED DATA</span><strong>{readySignals}/{totalSignals || "—"}</strong><small>Signals with stored telemetry</small></div>
        </div>
        <p className="dcn-source-note">
          Registry: {data?.registry_series_count ?? "—"} DCN records · visible panels: {filteredPanels.length}/{data?.panel_count ?? "—"} · each repeated source signal is queried once and can appear in more than one original panel.
        </p>
        {dashboardType === "shad-rubika" && historyOverview && (
          <HistoryNavigator
            overview={historyOverview}
            selectedFromMs={effectiveRangeEndMs - Number(rangeHours) * 60 * 60 * 1000}
            selectedToMs={effectiveRangeEndMs}
            onSelectWindowEnd={(timestamp) => setRangeEndMs(timestamp >= latestAvailableEndMs - 30_000 ? null : timestamp)}
          />
        )}
        {dashboardType === "shad-rubika" && historyOverviewError && (
          <p className="dcn-source-note" role="status">90-day navigator unavailable · {historyOverviewError}</p>
        )}
      </div>
      {data && data.panels.length > 0 ? (
        <div className="dcn-panel-grid">
          {filteredPanels.map((panel) => (
            <PanelCard
              key={panel.panel_id + ":" + chartRangeKey}
              panel={panel}
              search={search}
              onNavigateWindow={dashboardType === "shad-rubika" ? navigateShadWindow : undefined}
              canNavigateLater={rangeEndMs !== null}
              windowFromMs={dashboardType === "shad-rubika" ? positiveTimestamp(data?.time_window?.from_ms) : null}
              windowToMs={dashboardType === "shad-rubika" ? positiveTimestamp(data?.time_window?.to_ms) : null}
            />
          ))}
          {filteredPanels.length === 0 && <div className="dcn-empty-chart">No panels or signals match this filter.</div>}
        </div>
      ) : loading ? (
        <div className="dcn-empty-chart" role="status">Loading source dashboard panels and stored telemetry…</div>
      ) : error ? (
        <div className="dcn-empty-chart" role="alert">The source dashboard could not be loaded. Check the API and source dashboard assets, then refresh.</div>
      ) : (
        <div className="dcn-empty-chart">The source dashboard contains no panels to display.</div>
      )}
      <QueryAnalytics
        panels={filteredPanels}
        search={search}
        historical={dashboardType === "shad-rubika" && rangeEndMs !== null}
        chartRangeKey={chartRangeKey}
        requestedWindowHours={dashboardType === "shad-rubika" ? Number(rangeHours) : undefined}
        onRequestWindowHours={dashboardType === "shad-rubika" ? requestShadWindowHours : undefined}
        onNavigateWindow={dashboardType === "shad-rubika" ? navigateShadWindow : undefined}
        windowFromMs={dashboardType === "shad-rubika" ? positiveTimestamp(data?.time_window?.from_ms) : null}
        windowToMs={dashboardType === "shad-rubika" ? positiveTimestamp(data?.time_window?.to_ms) : null}
      />
    </div>
  );
}


export function DCNDashboardPage() {
  return <SourceDashboardPage dashboardType="dcn" />;
}

export function MciWanDashboardPage() {
  return <SourceDashboardPage dashboardType="mci-wan" />;
}

export function KeyhanDashboardPage() {
  return <SourceDashboardPage dashboardType="keyhan-users" />;
}
