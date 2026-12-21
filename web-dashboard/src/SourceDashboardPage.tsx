import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { AlertCircle, RefreshCw, Search, Waves, ChevronLeft, ChevronRight, Clock3 } from "lucide-react";
import { errorMessage, fetchBaselineCurves, fetchFormulaV3ShadowCurves, fetchFormulaV3HistoricalPreview, fetchFormulaV3ShadowCurvesStatus, fetchDcnDashboard, fetchMciWanDashboard, fetchSourceDashboard, fetchSourceDashboardOverview } from "./api/client";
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
  lower_95?: number | null;
  upper_95?: number | null;
  s95?: number | null;
  z?: number | null;
  base?: number | null;
  level?: number | null;
  sigma?: number | null;
  short_volatility_scale?: number | null;
  band_volatility_reference_scale?: number | null;
  band_volatility_multiplier?: number | null;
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
  observed_ready_ratio?: number | null;
  source_coverage_ratio?: number | null;
  slot_coverage_ratio?: number | null;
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
  formula_v3_historical_state?: string | null;
  formula_v3_historical_build_metrics?: FormulaV3BuildMetrics | null;
  formula_v3_historical_compatibility?: Record<string, any> | null;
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
  panels: DcnPanel[];
};

const SHAD_RUBIKA_LIVE_REFRESH_MS = 120_000;
const SHAD_RUBIKA_TAIL_OVERLAP_MS = 15 * 60_000;
const SHAD_RUBIKA_STALE_AFTER_MS = 7 * 60_000;
const SHAD_RUBIKA_FORMULA_SERIES_IDS = new Set([
  "SHAD_RUBIKA_TRAFFIC",
  "SHAD_RUBIKA_SESSIONS",
]);

type PendingFormulaTimestamps = { current: Record<string, Set<number>> };

function applyShadRubikaFreshness(payload: DcnPayload, nowMs: number): DcnPayload {
  return {
    ...payload,
    panels: (payload.panels || []).map((panel) => ({
      ...panel,
      series: (panel.series || []).map((series) => {
        const seriesId = String(series.series_id || "");
        const currentStatus = String(series.status || "").toLowerCase();
        if (
          !SHAD_RUBIKA_FORMULA_SERIES_IDS.has(seriesId)
          || !series.enabled
          || (currentStatus !== "ready" && currentStatus !== "stale")
        ) return series;
        const latestTimestamp = (series.points || []).reduce((maximum, point) => {
          const timestamp = Number(point.timestamp_ms);
          return Number.isFinite(timestamp) && timestamp > 0
            ? Math.max(maximum, timestamp)
            : maximum;
        }, 0);
        if (latestTimestamp <= 0) return series;
        const stale = nowMs - latestTimestamp > SHAD_RUBIKA_STALE_AFTER_MS;
        const previousReason = String(series.reason || "");
        const wasFreshnessReason = previousReason.startsWith("Latest Collector V4 observation is older than the");
        return {
          ...series,
          status: stale ? "stale" : "ready",
          reason: stale
            ? `Latest Collector V4 observation is older than the ${Math.round(SHAD_RUBIKA_STALE_AFTER_MS / 60_000)}-minute freshness window.`
            : wasFreshnessReason ? null : series.reason ?? null,
        };
      }),
    })),
  };
}

function shadRubikaSlot(timestampMs: number): number {
  const remainder = ((timestampMs - 60_000) % 120_000 + 120_000) % 120_000;
  const signedOffset = remainder <= 60_000 ? remainder : remainder - 120_000;
  return timestampMs - signedOffset;
}

function mergeTimestampRows<T extends { timestamp_ms: number }>(
  current: T[] | undefined,
  incoming: T[] | undefined,
  canonicalTwoMinuteSlots = false,
): T[] {
  const byTimestamp = new Map<number, T>();
  for (const point of [...(current || []), ...(incoming || [])]) {
    const timestamp = Number(point.timestamp_ms);
    if (!Number.isSafeInteger(timestamp) || timestamp <= 0) continue;
    const key = canonicalTwoMinuteSlots ? shadRubikaSlot(timestamp) : timestamp;
    const previous = byTimestamp.get(key);
    // Formula V4 uses the latest source observation mapped to each canonical
    // slot. Equal timestamps from the incoming tail replace the prior row.
    if (!previous || timestamp >= Number(previous.timestamp_ms)) byTimestamp.set(key, point);
  }
  return [...byTimestamp.values()].sort((left, right) => left.timestamp_ms - right.timestamp_ms);
}

function mergeSeriesTimestampRows<T extends { timestamp_ms: number }>(
  seriesId: string,
  current: T[] | undefined,
  incoming: T[] | undefined,
): T[] {
  return mergeTimestampRows(
    current,
    incoming,
    SHAD_RUBIKA_FORMULA_SERIES_IDS.has(seriesId),
  );
}

function historicalArtifactStateUpdate(
  series: DcnSeries,
  incoming: Record<string, any>,
): Pick<DcnSeries,
  | "formula_v3_historical_points"
  | "formula_v3_historical_source"
  | "formula_v3_historical_run_id"
  | "formula_v3_historical_state"
  | "formula_v3_historical_build_metrics"
  | "formula_v3_historical_compatibility"
> {
  const incomingRunId = typeof incoming.historical_artifact_id === "string"
    ? incoming.historical_artifact_id
    : null;
  const currentRunId = series.formula_v3_historical_run_id ?? null;
  const reset = incoming.historical_artifact_reset === true;
  const artifactChanged = reset || (incomingRunId !== null && incomingRunId !== currentRunId);
  const incomingPoints = Array.isArray(incoming.historical_artifact_points)
    ? incoming.historical_artifact_points as FormulaV3Point[]
    : [];
  return {
    // A different immutable artifact replaces the previous model's historical
    // rows. Only polling the same artifact may append/merge visible timestamps.
    formula_v3_historical_points: artifactChanged
      ? incomingPoints
      : mergeSeriesTimestampRows(
          String(series.series_id || ""),
          series.formula_v3_historical_points || [],
          incomingPoints,
        ),
    formula_v3_historical_source: artifactChanged
      ? incoming.historical_artifact_source ?? null
      : incoming.historical_artifact_source ?? series.formula_v3_historical_source ?? null,
    formula_v3_historical_run_id: artifactChanged
      ? incomingRunId
      : incomingRunId ?? currentRunId,
    formula_v3_historical_state: artifactChanged
      ? incoming.historical_artifact_state ?? (incomingRunId ? "current" : "unavailable")
      : incoming.historical_artifact_state ?? series.formula_v3_historical_state ?? null,
    formula_v3_historical_build_metrics: artifactChanged
      ? incoming.historical_build_metrics ?? null
      : incoming.historical_build_metrics ?? series.formula_v3_historical_build_metrics ?? null,
    formula_v3_historical_compatibility: artifactChanged
      ? incoming.historical_artifact_compatibility ?? null
      : incoming.historical_artifact_compatibility ?? series.formula_v3_historical_compatibility ?? null,
  };
}

function sourceRevisionSignature(audit: Record<string, any> | null | undefined): string {
  const revisions = audit?.db_revisions;
  if (!revisions || typeof revisions !== "object" || Array.isArray(revisions)) return "";
  return Object.entries(revisions)
    .map(([key, value]) => [String(key), String(value)] as const)
    .sort(([left], [right]) => left.localeCompare(right))
    .map(([key, value]) => `${key}:${value}`)
    .join("|");
}

function sourceRevisionDelta(
  previous: Record<string, any> | null | undefined,
  incoming: Record<string, any> | null | undefined,
): number | null {
  const oldRevisions = previous?.db_revisions;
  const newRevisions = incoming?.db_revisions;
  if (!oldRevisions || !newRevisions || typeof oldRevisions !== "object" ||
      typeof newRevisions !== "object" || Array.isArray(oldRevisions) || Array.isArray(newRevisions)) {
    return null;
  }
  const keys = new Set([...Object.keys(oldRevisions), ...Object.keys(newRevisions)]);
  let delta = 0;
  for (const key of keys) {
    const oldValue = Number(oldRevisions[key]);
    const newValue = Number(newRevisions[key]);
    if (!Number.isSafeInteger(oldValue) || !Number.isSafeInteger(newValue) || newValue < oldValue) return null;
    delta += newValue - oldValue;
  }
  return delta;
}

function queueFormulaTimestamps(
  target: PendingFormulaTimestamps,
  incoming: Record<string, number[]>,
): void {
  for (const [seriesId, timestamps] of Object.entries(incoming)) {
    if (!timestamps.length) continue;
    const pending = target.current[seriesId] || new Set<number>();
    for (const timestamp of timestamps) {
      if (Number.isSafeInteger(timestamp) && timestamp > 0) pending.add(timestamp);
    }
    if (pending.size) target.current[seriesId] = pending;
  }
}

function snapshotFormulaTimestamps(target: PendingFormulaTimestamps): Record<string, number[]> {
  return Object.fromEntries(
    Object.entries(target.current)
      .map(([seriesId, timestamps]) => [seriesId, [...timestamps].sort((left, right) => left - right)] as const)
      .filter(([, timestamps]) => timestamps.length > 0),
  );
}

function clearCompletedFormulaTimestamps(
  target: PendingFormulaTimestamps,
  requested: Record<string, number[]>,
  items: Record<string, any>,
): void {
  for (const [seriesId, timestamps] of Object.entries(requested)) {
    const item = items?.[seriesId];
    if (!item || String(item.status || "") === "shadow_processing") continue;
    const pending = target.current[seriesId];
    if (!pending) continue;
    for (const timestamp of timestamps) pending.delete(timestamp);
    if (!pending.size) delete target.current[seriesId];
  }
}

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

function retainedHistoryStart(overview: HistoryOverview | null): number | null {
  if (!overview) return null;
  const starts = overview.series
    .map((item) => Number(item.source_audit?.source_timestamp_min_ms))
    .filter((value) => Number.isFinite(value) && value > 0);
  return Math.max(
    overview.window_start_ms,
    starts.length ? Math.min(...starts) : overview.window_start_ms,
  );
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
  const frozen = series.some((item) => item.baseline_id === "Frozen Formula v4 test reference");
  if (frozen) return "Live telemetry with frozen Formula V4 test reference overlay";
  const candidate = series.some((item) => item.baseline_display_source === "formula_v3_candidate");
  return candidate
    ? "Live telemetry with Formula V4 Expected overlay"
    : "Live telemetry with Core active Baseline overlay";
}

function Chart({
  series,
  bands = { outer: false, inner: false, median: false },
  thresholds = { abovePercent: null, belowPercent: null },
}: {
  series: DcnSeries[];
  bands?: BandVisibility;
  thresholds?: BaselineThresholds;
}) {
  const drawable = series.filter((item) =>
    item.points.some((point) => Number.isFinite(point.timestamp_ms) && Number.isFinite(point.value)) ||
    ((bands.outer || bands.inner || bands.median || thresholds.abovePercent !== null || thresholds.belowPercent !== null) &&
      (item.baseline_points || []).some((point) => Number.isFinite(point.timestamp_ms) && Number.isFinite(point.value))),
  );
  if (!drawable.length) {
    const reasons = [...new Set(series.map((item) => item.reason || item.baseline_reason).filter(Boolean))];
    return <div className="dcn-empty-chart"><div><strong>No live samples or visual Baseline values in this window</strong><div>{reasons[0] || "The source is registered, but neither live samples nor a usable historical Baseline value is available."}</div></div></div>;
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
  if (series.status === "stale") return "collector data is stale";
  if (series.status === "unregistered") return "not registered";
  if (series.status === "disabled") return "disabled";
  return series.status.replace(/_/g, " ");
}

function PanelCard({ panel, search }: { panel: DcnPanel; search: string }) {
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
      ) : <Chart series={visible} bands={{ outer: false, inner: false, median: false }} />}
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
  refreshIntervalSeconds?: number;
  formulaOnly?: boolean;
  onNeedOlderHistory?: (seriesId: string, beforeTimestampMs: number) => void;
};

/** One independent chart per unique collected series; repeated panel references are deduplicated. */
function QueryAnalytics({
  panels,
  search,
  historical = false,
  chartRangeKey = "default",
  refreshIntervalSeconds = 30,
  formulaOnly = false,
  onNeedOlderHistory,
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
    const hasStrictReady = strictPoints.some((point) =>
      point.status === "READY" && typeof point.expected === "number" && Number.isFinite(point.expected)
    );
    const hasFrozenTest = frozenPoints.some((point) =>
      point.status === "FROZEN_TEST" && typeof point.expected === "number" && Number.isFinite(point.expected)
    );
    const selectedSource = baselineSourceBySeries[key] ||
      (hasStrictReady ? "formula_v3_candidate" : hasFrozenTest ? "formula_v3_frozen_reference" : "core_active");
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
          <h2>{formulaOnly ? "Shad/Rubika Live Baseline" : "Query-Level Live Analytics"}</h2>
          <p>{formulaOnly
            ? "Live observations, historical Seasonal Base, Adaptive Expected and the normal range for each primary signal."
            : "Each collected signal has an independent chart. Repeated references to the same series across panels are displayed only once."}</p>
        </div>
        <div className="query-analytics-total"><strong>{queryCards.length}</strong><span>UNIQUE LIVE SERIES</span></div>
      </div>
      {!formulaOnly && <section className="formula-v3-executive" aria-label="Formula V4 executive validation summary">
        <div className="formula-v3-executive-heading">
          <div>
            <span>MANAGEMENT VIEW · MODEL EVIDENCE</span>
            <h3>Formula V4 · Live Baseline Diagnostics</h3>
            <p>Per-Series comparison of current observations with the live Expected curve or a clearly labelled frozen test reference. These diagnostics do not replace Core's active Baseline.</p>
          </div>
          <div className="formula-v3-executive-source">FORMULA V4 · READ ONLY</div>
        </div>
        <div className="formula-v3-executive-grid">
          <div><span>FORMULA V4 · MEDIAN WAPE</span><strong>{percentMetric(medianSeriesWape)}</strong><small>Lower is better · {wapeSeries.length} signals with valid denominator</small></div>
          <div><span>WAPE REDUCTION VS LAST WEEK</span><strong>{percentMetric(medianWapeImprovement)}</strong><small>Positive is better · median across {comparisonSeriesCount} comparable signals</small></div>
          <div><span>OBSERVED INSIDE 80% BAND</span><strong>{percentMetric(coverage80Overall)}</strong><small>Target 80% · {pooledCoverage80Samples.toLocaleString("en-US")} valid intervals</small></div>
          <div><span>OBSERVED INSIDE 50% BAND</span><strong>{percentMetric(coverage50Overall)}</strong><small>Target 50% · {pooledCoverage50Samples.toLocaleString("en-US")} valid intervals</small></div>
          <div><span>VALIDATED SAMPLES</span><strong>{totalValidationSamples.toLocaleString("en-US")}</strong><small>Across {validatedSeries.length} of {queryCards.length} visible signals</small></div>
        </div>
        <div className="formula-v3-executive-foot">
          Current dashboard window · every timestamp in the selected historical range is evaluated against the same Collector V4 Hot/Cold history.
          Comparator · same signal and same 2-minute slot one week earlier; only exact prior-week pairs are scored.
          Positive reduction means lower error than this reference; negative means higher error. Frozen reference metrics are test-only, not rolling operational acceptance. This snapshot does not prove a global minimum error.
        </div>
      </section>}
      {!formulaOnly && <div className="query-analytics-summary">
        <div><i className="query-dot query-dot-ready" /><strong>{ready}</strong><span>With data</span></div>
        <div><i className="query-dot query-dot-empty" /><strong>{withNoData}</strong><span>Waiting for data</span></div>
        <div><i className="query-dot query-dot-muted" /><strong>{unavailable}</strong><span>Disabled / Needs attention</span></div>
        <div><i className="query-dot query-dot-baseline" /><strong>{activeBaselineCount}</strong><span>Series with active Baseline</span></div>
        <div><i className="query-dot query-dot-ready" /><strong>{formulaV3MatchedCount}</strong><span>Formula V4 fully READY</span></div>
        <div><i className="query-dot query-dot-empty" /><strong>{formulaV3PartialCount}</strong><span>Formula V4 partially READY</span></div>
        <small>
          {historical
            ? "Historical window is fixed · Live tail polling is paused while browsing history"
            : refreshIntervalSeconds === 120
              ? "Latest data refreshes every 2 minutes; the full visible Formula V4 curve is reconciled when the Collector revision changes · Historical windows stay fixed"
              : "Latest data refreshes every 2 minutes; the full visible Formula V4 curve is reconciled when the Collector revision changes · Historical windows stay fixed"}
        </small>
      </div>}
      {queryCards.length ? (
        <div className="query-analytics-grid">
          {queryCards.map(({ key, panel, series, queryIndex }) => {
            const ordered = series.points
              .filter((point) => Number.isFinite(point.timestamp_ms) && Number.isFinite(point.value))
              .sort((a, b) => a.timestamp_ms - b.timestamp_ms);
            const latest = ordered.length ? ordered[ordered.length - 1] : null;
            const hasSavedHistoricalPreview = (series.formula_v3_historical_points || []).some(
              (point) => Number.isFinite(point.timestamp_ms) && typeof point.expected === "number" && Number.isFinite(point.expected),
            );
            const first = ordered.length ? ordered[0] : null;
            const delta = latest && first ? latest.value - first.value : null;
            const status = series.status === "ready" ? "ready" : series.status === "no_data" ? "waiting" : "attention";
            const formulaCandidatePoints = (series.formula_v3_points || [])
              // READY is a decision-state gate, not a requirement for drawing
              // a finite historical Expected curve. Keep the visual Baseline
              // visible while optional calibration is warming.
              .filter((point) => Number.isFinite(point.timestamp_ms) && Number.isFinite(point.expected))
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
              ? { ...series, baseline_points: formulaCandidatePoints, baseline_display_source: "formula_v3_candidate", baseline_id: series.formula_v3_run_id || "Formula V4 Live" }
              : baselineSource === "formula_v3_frozen_reference"
                ? { ...series, baseline_points: formulaV3FrozenPoints, baseline_display_source: "formula_v3_candidate", baseline_id: "Frozen Formula v4 test reference" }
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
                {!formulaOnly && (
                <div className="query-band-controls query-band-controls-card" role="group" aria-label={"Baseline source and visibility controls for " + series.label}>
                  <span className="query-band-controls-label">Source</span>
                  <button type="button" className={baselineSource === "formula_v3_candidate" ? "is-active" : ""} aria-pressed={baselineSource === "formula_v3_candidate"} disabled={!formulaCandidateAvailable}
                    title={formulaCandidateAvailable ? "Select the current causal Formula V4 Expected curve; empirical bands are shown wherever calibrated values are available." : "No finite Formula V4 Expected curve is available for this window."}
                    onClick={() => setBaselineSourceBySeries((state) => ({ ...state, [key]: "formula_v3_candidate" }))}>{series.formula_v3_source === "historical_artifact" ? "Saved Formula V4" : "Formula V4 Live"}</button>
                  <button type="button" className={baselineSource === "formula_v3_frozen_reference" ? "is-active" : ""} aria-pressed={baselineSource === "formula_v3_frozen_reference"} disabled={!formulaV3FrozenAvailable}
                    title={formulaV3FrozenAvailable ? "Test the saved historical Formula V4 reference against current live telemetry; test-only, not an operational curve." : (series.formula_v3_frozen_meta?.reason || "No saved Formula V4 test reference is available for this Series")}
                    onClick={() => setBaselineSourceBySeries((state) => ({ ...state, [key]: "formula_v3_frozen_reference" }))}>Frozen V4 test</button>
                  <button type="button" className={baselineSource === "core_active" ? "is-active" : ""} aria-pressed={baselineSource === "core_active"}
                    onClick={() => setBaselineSourceBySeries((state) => ({ ...state, [key]: "core_active" }))}>Core Active</button>
                  {!formulaV3FrozenAvailable && (
                    <small className="query-threshold-help" style={{ flexBasis: "100%" }}>
                      Frozen V4 test unavailable · {series.formula_v3_frozen_meta?.reason || "No saved Formula V4 test reference is available. The live model is computed directly from Collector V4."}
                    </small>
                  )}
                  {baselineSource === "formula_v3_candidate" && !formulaCandidateAvailable && (series.formula_v3_points || []).length > 0 && (
                    <small className="query-threshold-help" style={{ flexBasis: "100%" }}>
                      Formula V4 Live is selected, but no finite Expected values are available yet. The observed telemetry remains visible independently.
                    </small>
                  )}
                  {baselineSource === "formula_v3_frozen_reference" && (
                    <small className="query-threshold-help" style={{ flexBasis: "100%" }}>
                      TEST ONLY · This saved reference is fixed and is not used to change Core or the live Baseline.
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
                )}
                {!formulaOnly && (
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
                )}
                {!formulaOnly && (
                <div className="query-chart-plot">
                  <Chart key={key + ":" + chartRangeKey} series={[displaySeries]} bands={bandVisibilityBySeries[key] || DEFAULT_BANDS} thresholds={thresholdValues} />
                </div>
                )}
                <section aria-label={"Formula V4 analysis for " + series.label} style={{ borderTop: "1px solid var(--line)", paddingTop: 12, marginTop: 12, display: "grid", gap: 8 }}>
                  <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                    <strong style={{ fontSize: 11, letterSpacing: ".06em" }}>{formulaOnly
                      ? hasSavedHistoricalPreview && !(series.formula_v3_points || []).length
                        ? "PUBLISHED HISTORICAL BASELINE · LIVE V4 SEPARATE"
                        : "LIVE BASELINE VIEW · FORMULA V4 SHADOW"
                      : "EXPERIMENTAL MODEL · FORMULA V4"}</strong>
                    <span className={"query-status " + (
                      formulaOnly
                        ? series.formula_v3_status === "shadow_ready" ? "query-status-ready" : "query-status-waiting"
                        : baselineSource === "formula_v3_frozen_reference" ? "query-status-waiting"
                          : series.formula_v3_status === "shadow_ready" ? "query-status-ready" : "query-status-waiting"
                    )}>
                      {formulaOnly
                        ? hasSavedHistoricalPreview && !(series.formula_v3_points || []).length && series.formula_v3_status === "shadow_processing"
                          ? "SAVED BASELINE VISIBLE · LIVE CALCULATING SEPARATELY"
                          : series.formula_v3_status === "shadow_processing" ? "LIVE · MODEL CALCULATING"
                          : series.formula_v3_status === "shadow_warmup" && series.formula_v3_source === "collector_v4_initial_backfill_gate" ? "LIVE · WAITING FOR HISTORY"
                          : series.formula_v3_status === "shadow_error" ? "LIVE · CALCULATION FAILED"
                          : series.formula_v3_status === "shadow_ready" ? "LIVE · FULLY READY"
                            : series.formula_v3_status === "shadow_partial_ready" ? "LIVE · PARTIAL READY"
                              : "LIVE · WARMUP"
                        : baselineSource === "formula_v3_frozen_reference"
                          ? "FROZEN TEST · NOT OPERATIONAL"
                          : series.formula_v3_status === "shadow_processing"
                          ? "LIVE · MODEL CALCULATING"
                          : series.formula_v3_status === "shadow_error"
                            ? "LIVE · CALCULATION FAILED"
                        : series.formula_v3_source === "collector_v4_sqlite_recomputed" || series.formula_v3_source === "collector_v4_sqlite" || series.formula_v3_source === "saved_artifact_warm_started" || series.formula_v3_source === "saved_artifact_live_continuation"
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
                    mode={!formulaOnly && baselineSource === "formula_v3_frozen_reference" ? "frozen" : "live"}
                    onNeedOlderHistory={formulaOnly ? onNeedOlderHistory : undefined}
                  />
                  {formulaOnly && series.formula_v3_source === "collector_v4_initial_backfill_gate" && series.formula_v3_reason && (
                    <small className="query-threshold-help">{series.formula_v3_reason}</small>
                  )}
                  {series.formula_v3_historical_run_id && series.formula_v3_historical_compatibility && (
                    <small className="query-threshold-help">
                      STUDIO CANDIDATE · {series.formula_v3_historical_compatibility.compatible
                        ? series.formula_v3_historical_compatibility.used_for_live_gap_fill
                          ? `provenance matched · ${Number(series.formula_v3_historical_compatibility.gap_fill_rows || 0)} missing timestamps filled`
                          : "provenance matched · Live points retained"
                        : "kept separate from Live"} · {String(series.formula_v3_historical_compatibility.reason || "")}
                    </small>
                  )}
                  {(!series.formula_v3_historical_run_id
                    && ["stale", "stale_or_unavailable", "unavailable"].includes(String(series.formula_v3_historical_state || ""))
                    && series.formula_v3_historical_compatibility?.reason) && (
                    <small className="query-threshold-help">
                      PREVIOUS BASELINE NOT SHOWN AS CURRENT · {String(series.formula_v3_historical_compatibility.reason)}
                    </small>
                  )}
                  <small style={{ color: "var(--muted)", fontSize: 9 }}>Read-only comparison · Live Formula V4 uses the validated Core Baseline or its own causal six-week reference. Studio CSV remains a separate candidate unless its source and configuration signatures match exactly.</small>
                </section>
                {!formulaOnly && hasThresholdInput && !hasBaselineMedian && (
                  <p className="query-threshold-notice">Threshold values are saved for this query, but no active READY Baseline median points are available to draw the lines.</p>
                )}
                {!formulaOnly && displaySeries.baseline_points?.length && !hasInnerQuantiles && baselineSource === "core_active" && (
                  <p className="query-baseline-notice">
                    P25–P75 values are not stored in this Core active Baseline version.
                  </p>
                )}
                {!formulaOnly && (
                <div className="query-baseline-legend">
                  <span><i className="query-legend-live" /> OBSERVED TELEMETRY</span>
                  <span><i className="query-legend-baseline" /> {baselineSource === "formula_v3_candidate" ? "FORMULA V4 EXPECTED" : "CORE BASELINE MEDIAN"}</span>
                  <span><i className="query-legend-outer-band" /> {baselineSource === "formula_v3_candidate" ? "CALIBRATED 80% BAND" : "ROBUST ENVELOPE · ±3σ / P10–P90"}</span>
                  <span><i className="query-legend-inner-band" /> {baselineSource === "formula_v3_candidate" ? "CALIBRATED 50% BAND" : "INNER BAND · P25–P75"}</span>
                  {thresholdValues.abovePercent !== null && <span><i className="query-legend-threshold-upper" /> +{percentLabel(thresholdValues.abovePercent)} ABOVE</span>}
                  {thresholdValues.belowPercent !== null && <span><i className="query-legend-threshold-lower" /> −{percentLabel(thresholdValues.belowPercent)} BELOW</span>}
                  <small>{baselineSource === "formula_v3_candidate"
                    ? `FORMULA V4 · ${series.formula_v3_source === "historical_artifact" ? "SAVED CANDIDATE" : "LIVE RECOMPUTED"} · ${series.formula_v3_run_id || "NO BUILD ID"}`
                    : series.baseline_status === "active"
                    ? `CORE BASELINE · VERSION ${series.baseline_id || "ACTIVE"}`
                    : series.baseline_status === "active_no_ready_slots"
                      ? "CORE BASELINE · NO READY SLOTS IN THIS WINDOW"
                      : series.baseline_status === "unavailable"
                        ? "CORE BASELINE · NOT ACTIVATED"
                        : "CORE BASELINE · " + String(series.baseline_status || "UNKNOWN").replace(/_/g, " ").toUpperCase()}</small>
                </div>
                )}
                <div className="query-chart-foot">
                  <span>{series.source === "collector_v4_hot_cold_sqlite" ? "SOURCE · COLLECTOR V4 HOT/COLD SQLITE" : series.source === "collector_bus" ? "SOURCE · COLLECTOR BUS" : series.series_id ? `SERIES · ${series.series_id}` : series.itemid ? `ITEM · ${series.itemid}` : "UNMAPPED SOURCE QUERY"}</span>
                  <span>{latest ? `${historical ? "WINDOW END" : "LATEST"} · ${timeLabel(latest.timestamp_ms)} IRAN` : series.reason || statusText(series)}</span>
                </div>
                {series.source_audit && (
                  <small className="query-source-audit">
                    {series.source_audit.source_type === "legacy_collector_bus" ? "LEGACY COLLECTOR BUS RANGE AUDIT" : "COLLECTOR V4 HOT/COLD RANGE AUDIT"} · {Number(series.source_audit.rows_included || 0).toLocaleString("en-US")} usable rows · {Number(series.source_audit.observed_two_minute_slots || 0).toLocaleString("en-US")} unique 2-min slots / {Number(series.source_audit.expected_two_minute_slots || 0).toLocaleString("en-US")} expected · {Number(series.source_audit.dashboard_same_slot_rows_collapsed || 0).toLocaleString("en-US")} same-slot duplicates collapsed · {typeof series.source_audit.slot_coverage_ratio === "number" ? (series.source_audit.slot_coverage_ratio * 100).toFixed(2) + "% coverage between first/last rows" : "coverage unavailable"}
                    {typeof series.source_audit.requested_window_slot_coverage_ratio === "number" && (
                      <>
                        {" "}· selected-window coverage {(series.source_audit.requested_window_slot_coverage_ratio * 100).toFixed(2)}% ({Number(series.source_audit.requested_window_observed_two_minute_slots || 0).toLocaleString("en-US")}/{Number(series.source_audit.requested_window_expected_two_minute_slots || 0).toLocaleString("en-US")} slots) · missing {Number(series.source_audit.requested_window_missing_two_minute_slots || 0).toLocaleString("en-US")}
                        {series.source_audit.requested_window_slot_coverage_ratio < 0.9 && " · BELOW 90% SOURCE-COVERAGE TARGET"}
                      </>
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
                    {series.source_audit.collection_health?.initial_collection_status && (
                      <>
                        {" "}· initial backfill {String(series.source_audit.collection_health.initial_collection_status).toUpperCase()} · {Number(series.source_audit.collection_health.initial_chunk_status_counts?.success || 0).toLocaleString("en-US")}/{Number(series.source_audit.collection_health.expected_initial_chunks || 0).toLocaleString("en-US")} historical chunks successful
                        {Number(series.source_audit.collection_health.unresolved_initial_chunk_count || 0) > 0 && (
                          <> · unresolved {Number(series.source_audit.collection_health.unresolved_initial_chunk_count).toLocaleString("en-US")} ({Object.entries((series.source_audit.collection_health.initial_chunk_status_counts || {}) as Record<string, unknown>).filter(([status, count]) => status !== "success" && Number(count) > 0).map(([status, count]) => `${status} ${Number(count).toLocaleString("en-US")}`).join(", ") || "status unavailable"})</>
                        )}
                      </>
                    )}
                    {series.source_audit.collection_health?.legacy_bus_history_import && (
                      <> · legacy history import {String(series.source_audit.collection_health.legacy_bus_history_import.status || "unknown").toUpperCase()} · {Number(series.source_audit.collection_health.legacy_bus_history_import.inserted || 0).toLocaleString("en-US")} imported into V4 · {Number(series.source_audit.collection_health.legacy_bus_history_import.conflicts || 0).toLocaleString("en-US")} conflicts</>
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
  const [historyOverviewLoading, setHistoryOverviewLoading] = useState(false);
  const [historyLoading, setHistoryLoading] = useState(false);
  const [search, setSearch] = useState("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [lastUpdatedAt, setLastUpdatedAt] = useState<number | null>(null);
  const requestSequence = useRef(0);
  const refreshInFlight = useRef(false);
  const refreshPending = useRef(false);
  const liveTailRefreshInFlight = useRef(false);
  const formulaPollInFlight = useRef(false);
  const pendingFormulaTimestamps = useRef<Record<string, Set<number>>>({});
  const activeFormulaCalculationId = useRef<string | null>(null);
  const activeFormulaTimestamps = useRef<Record<string, number[]>>({});
  const dataRef = useRef<DcnPayload | null>(null);
  const historyPageInFlightRef = useRef(false);
  const historyPageKeysRef = useRef<Set<string>>(new Set());
  const historyQueuedRequestsRef = useRef<Map<string, number>>(new Map());
  const loadOlderHistoryRef = useRef<((seriesId: string, beforeTimestampMs: number) => Promise<void>) | null>(null);
  const refreshCallback = useRef<(() => Promise<void>) | null>(null);
  const componentMounted = useRef(true);
  const loadHistoryOverview = useCallback(async () => {
    if (dashboardType !== "shad-rubika" || historyOverview || historyOverviewLoading) return;
    setHistoryOverviewLoading(true);
    setHistoryOverviewError("");
    try {
      const payload = await fetchSourceDashboardOverview(90);
      if (payload?.status === "ok" && Array.isArray(payload.series)) {
        setHistoryOverview(payload as HistoryOverview);
      } else {
        setHistoryOverviewError(String(payload?.error || "The 90-day history overview is unavailable."));
      }
    } catch (reason) {
      setHistoryOverviewError(errorMessage(reason));
    } finally {
      setHistoryOverviewLoading(false);
    }
  }, [dashboardType, historyOverview, historyOverviewLoading]);

  // Native chart drag loads exact older SQLite observations at the left edge.
  // Pages are appended to the in-memory chart series; the database and model
  // formulas are never modified by this display-only operation.
  const loadOlderHistory = useCallback(async (requestedSeriesId: string, beforeTimestampMs: number) => {
    if (dashboardType !== "shad-rubika") return;
    if (historyPageInFlightRef.current) {
      historyQueuedRequestsRef.current.set(String(requestedSeriesId || ""), beforeTimestampMs);
      return;
    }
    const requestVersion = requestSequence.current;
    const snapshot = dataRef.current;
    if (!snapshot?.panels?.length) return;
    const seriesId = String(requestedSeriesId || "").trim();
    if (!SHAD_RUBIKA_FORMULA_SERIES_IDS.has(seriesId)) return;
    const currentSeries = snapshot.panels
      .flatMap((panel) => panel.series || [])
      .find((item) => String(item.series_id || "") === seriesId);
    if (!currentSeries) return;
    const currentTimes = (currentSeries.points || [])
      .map((point) => Number(point.timestamp_ms))
      .filter((timestamp) => Number.isSafeInteger(timestamp) && timestamp > 0);
    if (!currentTimes.length) return;
    const currentOldest = currentTimes.reduce((minimum, time) => Math.min(minimum, time), Number.POSITIVE_INFINITY);
    const chartBoundaryHintMs = Number.isFinite(beforeTimestampMs)
      ? Math.floor(beforeTimestampMs)
      : currentOldest;
    // Use the oldest actual SQLite observation as the page boundary. The
    // chart's shared domain can start a slot earlier because of model anchors.
    let cursorToMs = currentOldest - 1;
    const overviewSeries = historyOverview?.series.find((item) => item.series_id === seriesId);
    const overviewMin = Number(overviewSeries?.source_audit?.source_timestamp_min_ms);
    const retainedStart = Number.isSafeInteger(overviewMin) && overviewMin > 0
      ? Math.max(historyOverview?.window_start_ms || overviewMin, overviewMin)
      : historyOverview?.window_start_ms || (Date.now() - 90 * 86_400_000);
    if (cursorToMs <= retainedStart + 1_000) return;

    historyPageInFlightRef.current = true;
    setHistoryLoading(true);
    try {
      const collectedPointsById = new Map<string, DcnPoint[]>();
      let requestedSeriesFound = false;
      let pagesFetched = 0;
      const maxPagesPerGesture = 7;

      // Normally the first 24-hour page contains data. If a signal has a real
      // retention gap, continue across empty pages (bounded to seven) rather
      // than leaving the chart permanently stuck at the same left boundary.
      while (cursorToMs > retainedStart + 1_000 && pagesFetched < maxPagesPerGesture && !requestedSeriesFound) {
        const pageFromMs = Math.max(retainedStart, cursorToMs - 24 * 60 * 60 * 1000);
        if (cursorToMs <= pageFromMs + 120_000) break;
        const pageKey = `${pageFromMs}:${cursorToMs}`;
        if (historyPageKeysRef.current.has(pageKey)) {
          pagesFetched += 1;
          cursorToMs = pageFromMs - 1;
          continue;
        }
        historyPageKeysRef.current.add(pageKey);
        let olderResult: any;
        try {
          olderResult = await fetchSourceDashboard("shad-rubika", 1000, pageFromMs, cursorToMs);
        } catch (reason) {
          historyPageKeysRef.current.delete(pageKey);
          throw reason;
        }
        if (!componentMounted.current || requestVersion !== requestSequence.current) return;
        if (olderResult?.status !== "ok") {
          historyPageKeysRef.current.delete(pageKey);
          throw new Error(olderResult?.error || "Older stored chart history could not be loaded.");
        }

        const incomingById = new Map<string, DcnSeries>();
        for (const panel of (olderResult.panels || []) as DcnPanel[]) {
          for (const item of panel.series || []) {
            const id = String(item.series_id || "").trim();
            if (id && !incomingById.has(id)) incomingById.set(id, item);
          }
        }
        for (const id of SHAD_RUBIKA_FORMULA_SERIES_IDS) {
          const incoming = incomingById.get(id);
          if (!incoming?.points?.length) continue;
          collectedPointsById.set(
            id,
            mergeSeriesTimestampRows(id, collectedPointsById.get(id) || [], incoming.points),
          );
        }
        requestedSeriesFound = (incomingById.get(seriesId)?.points || []).length > 0;
        pagesFetched += 1;
        cursorToMs = pageFromMs - 1;
      }

      const formulaRequests: Record<string, number[]> = {};
      for (const [id, points] of collectedPointsById.entries()) {
        const timestamps = [...new Set(points
          .map((point) => Number(point.timestamp_ms))
          .filter((timestamp) => Number.isSafeInteger(timestamp) && timestamp > 0))]
          .sort((left, right) => left - right);
        if (timestamps.length) formulaRequests[id] = timestamps;
      }
      if (!Object.keys(formulaRequests).length) return;

      // Historical chart navigation is deliberately read-only for Formula V4.
      // Fetch the already-published walk-forward artifact for these timestamps;
      // do not enqueue old timestamps into the Live evaluator or its checkpoint.
      let historicalPreviewItems: Record<string, any> = {};
      let historicalPreviewError = "";
      try {
        const previewResponse = await fetchFormulaV3HistoricalPreview(formulaRequests);
        if (!componentMounted.current || requestVersion !== requestSequence.current) return;
        historicalPreviewItems = previewResponse?.items || {};
      } catch (reason) {
        historicalPreviewError = `Historical Baseline preview: ${errorMessage(reason)}`;
      }

      const latestSnapshot = dataRef.current || snapshot;
      const updated: DcnPayload = {
        ...latestSnapshot,
        panels: latestSnapshot.panels.map((panel) => ({
          ...panel,
          series: (panel.series || []).map((item) => {
            const id = String(item.series_id || "").trim();
            const incomingPoints = collectedPointsById.get(id);
            if (!incomingPoints?.length || !SHAD_RUBIKA_FORMULA_SERIES_IDS.has(id)) return item;
            const mergedPoints = mergeSeriesTimestampRows(id, item.points || [], incomingPoints);
            const addedRows = mergedPoints.length - (item.points || []).length;
            const preview = historicalPreviewItems[id];
            const historicalState = preview
              ? historicalArtifactStateUpdate(item, preview)
              : {};
            return {
              ...item,
              points: mergedPoints,
              ...historicalState,
              source_audit: {
                ...(item.source_audit || {}),
                chart_history_page: {
                  requested_boundary_ms: chartBoundaryHintMs,
                  pages_fetched: pagesFetched,
                  fetched_rows: incomingPoints.length,
                  added_rows: Math.max(0, addedRows),
                  historical_baseline_rows: Array.isArray(preview?.historical_artifact_points)
                    ? preview.historical_artifact_points.length : 0,
                  historical_baseline_state: preview?.historical_artifact_state || "not_requested",
                },
              },
            };
          }),
        })),
      };
      dataRef.current = updated;
      setData(updated);
      setError(historicalPreviewError);
    } catch (reason) {
      if (componentMounted.current) setError(`Older chart history: ${errorMessage(reason)}`);
    } finally {
      historyPageInFlightRef.current = false;
      if (componentMounted.current) {
        setHistoryLoading(false);
        const queued = historyQueuedRequestsRef.current.entries().next();
        if (!queued.done) {
          const [queuedSeriesId, queuedBoundary] = queued.value;
          historyQueuedRequestsRef.current.delete(queuedSeriesId);
          Promise.resolve().then(() => {
            void loadOlderHistoryRef.current?.(queuedSeriesId, queuedBoundary);
          });
        }
      }
    }
  }, [dashboardType, historyOverview]);

  useEffect(() => {
    loadOlderHistoryRef.current = loadOlderHistory;
  }, [loadOlderHistory]);

  const formulaV4Pending = dashboardType === "shad-rubika" && (data?.panels || []).some(
    (panel) => (panel.series || []).some((series) =>
      series.formula_v3_status === "shadow_processing"
      || (
        series.formula_v3_status === "shadow_warmup"
        && series.formula_v3_source === "collector_v4_initial_backfill_gate"
      )
    ),
  );

  useEffect(() => {
    componentMounted.current = true;
    return () => {
      componentMounted.current = false;
      refreshPending.current = false;
      requestSequence.current += 1;
    };
  }, []);

  useEffect(() => {
    dataRef.current = data;
  }, [data]);

  useEffect(() => {
    if (dashboardType !== "shad-rubika") {
      setHistoryOverview(null);
      setHistoryOverviewError("");
      setHistoryOverviewLoading(false);
    }
  }, [dashboardType]);

  // Load the compact 90-day index automatically. It contains only downsampled
  // navigation points; exact observations and Formula V4 values are still read
  // for the selected window from the authoritative Hot/Cold SQLite stores.
  // Keeping this visible by default prevents the 24-hour chart window from
  // looking like the full extent of retained history.
  useEffect(() => {
    if (dashboardType === "shad-rubika" && !historyOverview && !historyOverviewLoading && !historyOverviewError) {
      void loadHistoryOverview();
    }
  }, [dashboardType, historyOverview, historyOverviewLoading, historyOverviewError, loadHistoryOverview]);
  const refresh = useCallback(async () => {
    // A manual or range-change refresh takes precedence over the lightweight
    // tail poll. The tail poll will hand off once its bounded read completes.
    if (liveTailRefreshInFlight.current) {
      refreshPending.current = true;
      return;
    }
    if (refreshInFlight.current) {
      refreshPending.current = true;
      return;
    }
    refreshInFlight.current = true;
    const requestId = ++requestSequence.current;
    if (dashboardType === "shad-rubika") historyPageKeysRef.current.clear();
    const isShadRubika = dashboardType === "shad-rubika";
    if (isShadRubika) {
      pendingFormulaTimestamps.current = {};
      activeFormulaCalculationId.current = null;
      activeFormulaTimestamps.current = {};
    }
    setLoading(true);
    try {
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
              isShadRubika ? rangeFromMs : undefined,
              isShadRubika ? rangeToMs : undefined,
            );
      if (requestId !== requestSequence.current) return;
      if (result.status !== "ok") throw new Error(result.error || "Source dashboard data is unavailable.");

      // The first source snapshot is published immediately. Baseline and
      // Formula V4 enrichments remain separate requests and cannot delay the
      // Observed chart from appearing.
      const snapshotAt = Date.now();
      const rawSourceSnapshot = { ...result, panels: (result.panels || []) as DcnPanel[] } as DcnPayload;
      const sourceSnapshot = isShadRubika
        ? applyShadRubikaFreshness(rawSourceSnapshot, snapshotAt)
        : rawSourceSnapshot;
      dataRef.current = sourceSnapshot;
      setData(sourceSnapshot);
      setLastUpdatedAt(snapshotAt);
      setError("");

      const seriesTimestamps: Record<string, number[]> = {};
      for (const panel of sourceSnapshot.panels) {
        for (const series of panel.series || []) {
          const sid = String(series.series_id || "").trim();
          if (!sid || !series.points?.length || seriesTimestamps[sid]) continue;
          seriesTimestamps[sid] = [...new Set(series.points
            .map((point) => Number(point.timestamp_ms))
            .filter((timestamp) => Number.isSafeInteger(timestamp) && timestamp > 0))]
            .sort((a, b) => a - b);
        }
      }

      const formulaRequestTimestamps = isShadRubika
        ? Object.fromEntries(Object.entries(seriesTimestamps).filter(([seriesId]) =>
            SHAD_RUBIKA_FORMULA_SERIES_IDS.has(seriesId),
          ))
        : seriesTimestamps;

      let baselineItems: Record<string, any> = {};
      let formulaV3Items: Record<string, any> = {};
      if (Object.keys(seriesTimestamps).length) {
        if (isShadRubika) {
          queueFormulaTimestamps(pendingFormulaTimestamps, formulaRequestTimestamps);
        }
        const formulaEntries = Object.entries(formulaRequestTimestamps);
        const [baselineResult, shadowItems] = await Promise.all([
          isShadRubika ? Promise.resolve(null) : fetchBaselineCurves(seriesTimestamps).catch(() => null),
          (async () => {
            const combined: Record<string, any> = {};
            for (let start = 0; start < formulaEntries.length; start += 250) {
              const batchEntries = formulaEntries.slice(start, start + 250);
              const batch = Object.fromEntries(batchEntries);
              try {
                const response = await fetchFormulaV3ShadowCurves(batch);
                Object.assign(combined, response?.items || {});
                if (
                  isShadRubika
                  && response?.calculation_id
                  && ["shadow_processing", "waiting_for_initial_backfill"].includes(
                    String(response.calculation_status || "")
                  )
                ) {
                  activeFormulaCalculationId.current = String(response.calculation_id);
                  activeFormulaTimestamps.current = batch;
                } else if (isShadRubika) {
                  clearCompletedFormulaTimestamps(
                    pendingFormulaTimestamps,
                    batch,
                    response?.items || {},
                  );
                }
              } catch (reason) {
                for (const [seriesId] of batchEntries) {
                  combined[seriesId] = {
                    status: "shadow_unavailable",
                    reason: errorMessage(reason),
                    points: [],
                  };
                }
              }
            }
            return combined;
          })(),
        ]);
        baselineItems = baselineResult?.items || {};
        formulaV3Items = shadowItems;
        if (isShadRubika) {
          clearCompletedFormulaTimestamps(
            pendingFormulaTimestamps,
            formulaRequestTimestamps,
            formulaV3Items,
          );
        }
      }

      if (requestId !== requestSequence.current) return;
      const panelsWithBaselines = sourceSnapshot.panels.map((panel: DcnPanel) => ({
        ...panel,
        series: (panel.series || []).map((series) => {
          const baseline = series.series_id ? baselineItems[series.series_id] : null;
          const formulaV3 = series.series_id ? formulaV3Items[series.series_id] : null;
          return {
            ...series,
            baseline_points: baseline?.points || [],
            baseline_status: baseline?.status || "unavailable",
            baseline_id: baseline?.baseline_id || null,
            baseline_reason: baseline?.reason || (baseline ? null : "active Baseline data could not be loaded"),
            formula_v3_points: formulaV3?.points || [],
            formula_v3_historical_points: formulaV3?.historical_artifact_points || [],
            formula_v3_historical_source: formulaV3?.historical_artifact_source || null,
            formula_v3_historical_run_id: formulaV3?.historical_artifact_id || null,
            formula_v3_historical_state: formulaV3?.historical_artifact_state || null,
            formula_v3_historical_build_metrics: formulaV3?.historical_build_metrics || null,
            formula_v3_historical_compatibility: formulaV3?.historical_artifact_compatibility || null,
            formula_v3_frozen_points: formulaV3?.frozen_reference_points || [],
            formula_v3_frozen_meta: formulaV3?.frozen_reference_meta || null,
            formula_v3_status: formulaV3?.status || "shadow_unavailable",
            formula_v3_source: formulaV3?.source || null,
            formula_v3_reason: formulaV3?.reason || null,
            formula_v3_run_id: formulaV3?.baseline_id || null,
            formula_v3_meta: formulaV3?.formula_v3 || null,
            formula_v3_live_meta: formulaV3?.live_formula_v3 || formulaV3?.formula_v3 || null,
            formula_v3_build_metrics: formulaV3?.build_metrics || null,
          };
        }),
      }));
      const rawEnrichedSnapshot = { ...sourceSnapshot, panels: panelsWithBaselines };
      const enrichedSnapshot = isShadRubika
        ? applyShadRubikaFreshness(rawEnrichedSnapshot, Date.now())
        : rawEnrichedSnapshot;
      dataRef.current = enrichedSnapshot;
      setData(enrichedSnapshot);
      setLastUpdatedAt(Date.now());
      setError("");
    } catch (reason) {
      if (requestId === requestSequence.current) setError(errorMessage(reason));
    } finally {
      refreshInFlight.current = false;
      if (requestId === requestSequence.current) setLoading(false);
      if (refreshPending.current) {
        refreshPending.current = false;
        if (componentMounted.current && refreshCallback.current) {
          void refreshCallback.current();
        }
      }
    }
  }, [limit, dashboardType, rangeHours, rangeEndMs]);

  const refreshLiveTail = useCallback(async () => {
    if (dashboardType !== "shad-rubika" || rangeEndMs !== null) return;
    if (refreshInFlight.current || liveTailRefreshInFlight.current) return;

    const initial = dataRef.current;
    if (!initial?.panels?.length) return;
    liveTailRefreshInFlight.current = true;
    const nowMs = Date.now();
    const rangeFromMs = nowMs - Number(rangeHours) * 60 * 60 * 1000;

    try {
      // Use the slower of the two primary graph tails as the catch-up anchor.
      // The overlap mirrors Collector V4's 900-second incremental overlap so
      // delayed and corrected source rows are reconciled without rereading the
      // full selected display window.
      const primaryLatest: number[] = [];
      for (const panel of initial.panels) {
        for (const series of panel.series || []) {
          if (!SHAD_RUBIKA_FORMULA_SERIES_IDS.has(String(series.series_id || ""))) continue;
          const latest = (series.points || []).reduce(
            (maximum, point) => Math.max(maximum, Number(point.timestamp_ms) || 0),
            0,
          );
          if (latest > 0) primaryLatest.push(latest);
        }
      }
      const tailAnchor = primaryLatest.length ? Math.min(...primaryLatest) : nowMs;
      const tailFromMs = Math.max(rangeFromMs, tailAnchor - SHAD_RUBIKA_TAIL_OVERLAP_MS);
      const tailResult = await fetchSourceDashboard(
        "shad-rubika",
        Number(limit),
        tailFromMs,
        nowMs,
      );
      if (tailResult.status !== "ok") {
        throw new Error(tailResult.error || "Shad/Rubika source tail is unavailable.");
      }

      const latestData = dataRef.current || initial;
      const collectSeriesById = (payload: DcnPayload) => {
        const result = new Map<string, DcnSeries>();
        for (const panel of (payload.panels || []) as DcnPanel[]) {
          for (const series of panel.series || []) {
            const seriesId = String(series.series_id || "").trim();
            if (seriesId && !result.has(seriesId)) result.set(seriesId, series);
          }
        }
        return result;
      };
      let tailSeriesById = collectSeriesById(tailResult);
      let fullVisibleRefresh = false;

      // If the database Revision changed by more than the new tail rows explain,
      // an older row may have been corrected/deleted outside the 15-minute
      // overlap. Re-read the visible source window before merging so deleted
      // observations cannot remain in the browser's old state.
      for (const [seriesId, incoming] of tailSeriesById.entries()) {
        if (!SHAD_RUBIKA_FORMULA_SERIES_IDS.has(seriesId)) continue;
        const currentSeries = latestData.panels
          .flatMap((panel) => panel.series || [])
          .find((series) => series.series_id === seriesId);
        if (!currentSeries) continue;
        const oldRevision = sourceRevisionSignature(currentSeries.source_audit);
        const newRevision = sourceRevisionSignature(incoming.source_audit);
        if (oldRevision === newRevision) continue;
        if (!oldRevision || !newRevision) {
          fullVisibleRefresh = true;
          break;
        }
        const existingByTimestamp = new Map(
          (currentSeries.points || []).map((point) => [point.timestamp_ms, point]),
        );
        const changedCount = (incoming.points || []).filter((point) => {
          const timestamp = Number(point.timestamp_ms);
          if (!Number.isSafeInteger(timestamp) || timestamp <= 0) return false;
          const previous = existingByTimestamp.get(timestamp);
          return !previous || Number(previous.value) !== Number(point.value);
        }).length;
        const revisionDelta = sourceRevisionDelta(currentSeries.source_audit, incoming.source_audit);
        if (revisionDelta === null || revisionDelta !== changedCount) {
          fullVisibleRefresh = true;
          break;
        }
      }

      if (fullVisibleRefresh) {
        const fullResult = await fetchSourceDashboard(
          "shad-rubika",
          Number(limit),
          rangeFromMs,
          nowMs,
        );
        if (fullResult.status !== "ok") {
          throw new Error(
            fullResult.error || "Historical source revision changed, but the full visible source refresh failed."
          );
        }
        tailSeriesById = collectSeriesById(fullResult);
      }

      const formulaUpdates: Record<string, number[]> = {};
      for (const [seriesId, incoming] of tailSeriesById.entries()) {
        if (!SHAD_RUBIKA_FORMULA_SERIES_IDS.has(seriesId)) continue;
        const currentSeries = latestData.panels
          .flatMap((panel) => panel.series || [])
          .find((series) => series.series_id === seriesId);
        if (!currentSeries) continue;
        const previousLatestTimestamp = (currentSeries.points || []).reduce(
          (maximum, point) => Math.max(maximum, Number(point.timestamp_ms) || 0),
          0,
        );
        const existingByTimestamp = new Map(
          (currentSeries.points || []).map((point) => [point.timestamp_ms, point]),
        );
        const changedTimestamps = (incoming.points || [])
          .filter((point) => {
            const timestamp = Number(point.timestamp_ms);
            if (!Number.isSafeInteger(timestamp) || timestamp <= 0) return false;
            const previous = existingByTimestamp.get(timestamp);
            return !previous || Number(previous.value) !== Number(point.value);
          })
          .map((point) => Number(point.timestamp_ms));
        const oldRevision = sourceRevisionSignature(currentSeries.source_audit);
        const newRevision = sourceRevisionSignature(incoming.source_audit);
        const sourceRevisionChanged = Boolean(oldRevision && newRevision && oldRevision !== newRevision);
        if (changedTimestamps.length || sourceRevisionChanged || fullVisibleRefresh) {
          const revisionDelta = sourceRevisionDelta(currentSeries.source_audit, incoming.source_audit);
          const revisionIsAppendOnly = sourceRevisionChanged
            && changedTimestamps.length > 0
            && revisionDelta === changedTimestamps.length;
          // A revision increase that cannot be fully explained by new tail
          // observations may include an old-row correction/deletion. In that
          // case re-evaluate the visible window rather than risk stale output.
          const isHistoricalOrSameSlotChange = changedTimestamps.some((timestamp) =>
            SHAD_RUBIKA_FORMULA_SERIES_IDS.has(seriesId)
              ? shadRubikaSlot(timestamp) <= shadRubikaSlot(previousLatestTimestamp)
              : timestamp <= previousLatestTimestamp
          );
          if (
            fullVisibleRefresh
            || isHistoricalOrSameSlotChange
            || (sourceRevisionChanged && !revisionIsAppendOnly)
          ) {
            const existingForMerge = fullVisibleRefresh
              ? (currentSeries.points || []).filter(
                  (point) => point.timestamp_ms < rangeFromMs || point.timestamp_ms > nowMs
                )
              : currentSeries.points || [];
            const visiblePoints = mergeSeriesTimestampRows(
              seriesId, existingForMerge, incoming.points || []
            ).filter((point) => point.timestamp_ms >= rangeFromMs && point.timestamp_ms <= nowMs);
            formulaUpdates[seriesId] = visiblePoints
              .map((point) => Number(point.timestamp_ms))
              .filter((timestamp) => Number.isSafeInteger(timestamp) && timestamp > 0);
          } else if (changedTimestamps.length) {
            // Pure forward append: only new timestamps are sent to the
            // incremental evaluator. Historical corrections still replay the
            // complete visible window above.
            formulaUpdates[seriesId] = changedTimestamps;
          } else {
            // Revision changed without a visible append: the mutation may be
            // outside the 15-minute tail, so verify the whole visible window.
            const visiblePoints = mergeSeriesTimestampRows(
              seriesId, currentSeries.points || [], incoming.points || []
            ).filter((point) => point.timestamp_ms >= rangeFromMs && point.timestamp_ms <= nowMs);
            formulaUpdates[seriesId] = visiblePoints
              .map((point) => Number(point.timestamp_ms))
              .filter((timestamp) => Number.isSafeInteger(timestamp) && timestamp > 0);
          }
        }
      }

      const updatedPayload: DcnPayload = {
        ...latestData,
        panels: latestData.panels.map((panel) => ({
          ...panel,
          series: (panel.series || []).map((series) => {
            const seriesId = String(series.series_id || "").trim();
            const incoming = seriesId ? tailSeriesById.get(seriesId) : undefined;
            if (!incoming) return series;
            const incomingPoints = incoming.points || [];
            const sourceFailed = [
              "source_unavailable",
              "bus_unavailable",
              "invalid_registry",
              "invalid_bus_schema",
              "table_missing",
            ].includes(String(incoming.status || ""));
            const changedFormulaTail = Boolean(formulaUpdates[seriesId]?.length);
            const existingPointsForMerge = fullVisibleRefresh
              ? (series.points || []).filter(
                  (point) => point.timestamp_ms < rangeFromMs || point.timestamp_ms > nowMs
                )
              : series.points || [];
            // Keep every already-loaded historical page. Only the incoming
            // tail is bounded; filtering the merged result here used to erase
            // all points older than the latest 24-hour window on each poll.
            const mergedPoints = mergeSeriesTimestampRows(seriesId, existingPointsForMerge, incomingPoints);
            const latestVisibleTimestamp = mergedPoints.reduce(
              (maximum, point) => Math.max(maximum, Number(point.timestamp_ms) || 0),
              0,
            );
            const feedIsStale = latestVisibleTimestamp <= 0
              || nowMs - latestVisibleTimestamp > SHAD_RUBIKA_STALE_AFTER_MS;
            const feedIsFresh = latestVisibleTimestamp > 0 && !feedIsStale;
            return {
              ...series,
              points: mergedPoints,
              formula_v3_points: fullVisibleRefresh && Boolean(formulaUpdates[seriesId])
                ? (series.formula_v3_points || []).filter(
                    (point) => point.timestamp_ms < rangeFromMs || point.timestamp_ms > nowMs
                  )
                : series.formula_v3_points || [],
              status: sourceFailed
                ? incoming.status
                : feedIsFresh
                  ? "ready"
                  : feedIsStale
                    ? "stale"
                    : series.status,
              reason: sourceFailed
                ? incoming.reason || "Collector source tail could not be read."
                : feedIsStale
                  ? latestVisibleTimestamp > 0
                    ? `Latest Collector V4 observation is older than the expected ${Math.round(SHAD_RUBIKA_STALE_AFTER_MS / 60_000)}-minute freshness window.`
                    : "No valid Collector V4 observations are available in the visible time window."
                  : feedIsFresh
                    ? null
                    : series.reason,
              source: incoming.source || series.source,
              source_audit: incoming.source_audit || series.source_audit,
              semantic: incoming.semantic || series.semantic,
              unit: incoming.unit || series.unit,
              formula_v3_status: changedFormulaTail ? "shadow_processing" : series.formula_v3_status,
              formula_v3_reason: changedFormulaTail
                ? "New Collector V4 observations are queued for incremental Formula V4 evaluation."
                : series.formula_v3_reason,
            };
          }),
        })),
      };

      if (Object.keys(formulaUpdates).length) {
        queueFormulaTimestamps(pendingFormulaTimestamps, formulaUpdates);
      }
      const freshnessPayload = applyShadRubikaFreshness(updatedPayload, nowMs);
      dataRef.current = freshnessPayload;
      setData(freshnessPayload);
      setLastUpdatedAt(nowMs);
      setError("");
    } catch (reason) {
      // A failed tail read must not leave an old "ready" state on the operator
      // view. Preserve observations but recompute their age so the page can
      // visibly transition to STALE while the source is unavailable.
      const current = dataRef.current;
      if (current) {
        const freshnessUpdated = applyShadRubikaFreshness(current, Date.now());
        dataRef.current = freshnessUpdated;
        setData(freshnessUpdated);
      }
      setError(errorMessage(reason));
    } finally {
      liveTailRefreshInFlight.current = false;
      if (refreshPending.current) {
        refreshPending.current = false;
        if (componentMounted.current && refreshCallback.current) {
          void refreshCallback.current();
        }
      }
    }
  }, [dashboardType, limit, rangeHours, rangeEndMs]);

  useEffect(() => {
    refreshCallback.current = refresh;
  }, [refresh]);

  const pollFormulaV4 = useCallback(async () => {
    if (dashboardType !== "shad-rubika") return;
    if (refreshInFlight.current || liveTailRefreshInFlight.current || formulaPollInFlight.current) return;

    const requestVersion = requestSequence.current;
    formulaPollInFlight.current = true;
    try {
      const calculationId = activeFormulaCalculationId.current;
      if (calculationId) {
        const activeTimestamps = activeFormulaTimestamps.current;
        const seriesIds = Object.keys(activeTimestamps);
        const status = await fetchFormulaV3ShadowCurvesStatus(seriesIds, calculationId);
        if (!componentMounted.current || requestVersion !== requestSequence.current) return;
        if (activeFormulaCalculationId.current !== calculationId) return;

        if (String(status.calculation_status || "") === "shadow_processing") {
          const processingItems = status.items || {};
          const current = dataRef.current;
          if (current) {
            const updated: DcnPayload = {
              ...current,
              panels: current.panels.map((panel) => ({
                ...panel,
                series: (panel.series || []).map((series) => {
                  const item = processingItems[String(series.series_id || "")];
                  if (!item) return series;
                  return {
                    ...series,
                    formula_v3_status: item.status || "shadow_processing",
                    formula_v3_source: item.source || "collector_v4_background",
                    formula_v3_reason: item.reason || "Formula V4 is calculating in the background.",
                    formula_v3_meta: item.formula_v3 || series.formula_v3_meta || null,
                    formula_v3_live_meta: item.live_formula_v3 || item.formula_v3 || series.formula_v3_live_meta || null,
                  };
                }),
              })),
            };
            dataRef.current = updated;
            setData(updated);
          }
          return;
        }
        if (String(status.calculation_status || "") === "waiting_for_initial_backfill") {
          const waitingItems = status.items || {};
          const current = dataRef.current;
          if (current) {
            const updated: DcnPayload = {
              ...current,
              panels: current.panels.map((panel) => ({
                ...panel,
                series: (panel.series || []).map((series) => {
                  const item = waitingItems[String(series.series_id || "")];
                  if (!item) return series;
                  return {
                    ...series,
                    formula_v3_status: item.status || "shadow_warmup",
                    formula_v3_source: item.source || "collector_v4_initial_backfill_gate",
                    formula_v3_reason: item.reason || "Waiting for Collector V4 source history.",
                    formula_v3_meta: item.formula_v3 || series.formula_v3_meta || null,
                    formula_v3_live_meta: item.live_formula_v3 || item.formula_v3 || series.formula_v3_live_meta || null,
                  };
                }),
              })),
            };
            dataRef.current = updated;
            setData(updated);
          }
          // Keep the calculation ID: the next status poll rechecks source
          // readiness and starts Formula V4 automatically once both graphs pass.
          return;
        }
        if (String(status.calculation_status || "") === "failed") {
          const failureReason = String(
            status.error || "Formula V4 background calculation failed. Check the dashboard server log."
          );
          // A failed job is terminal for this exact timestamp batch. Remove
          // those timestamps from the queue and show the failure instead of
          // silently resubmitting the same failing calculation every 30s.
          for (const [seriesId, timestamps] of Object.entries(activeTimestamps)) {
            const pending = pendingFormulaTimestamps.current[seriesId];
            if (pending) {
              for (const timestamp of timestamps) pending.delete(timestamp);
              if (!pending.size) delete pendingFormulaTimestamps.current[seriesId];
            }
          }
          const current = dataRef.current;
          if (current) {
            const failedSeries = new Set(seriesIds);
            const updated: DcnPayload = {
              ...current,
              panels: current.panels.map((panel) => ({
                ...panel,
                series: (panel.series || []).map((series) =>
                  failedSeries.has(String(series.series_id || ""))
                    ? {
                        ...series,
                        formula_v3_status: "shadow_error",
                        formula_v3_reason: failureReason,
                      }
                    : series
                ),
              })),
            };
            dataRef.current = updated;
            setData(updated);
          }
          activeFormulaCalculationId.current = null;
          activeFormulaTimestamps.current = {};
        } else if (String(status.calculation_status || "") === "completed") {
          const items = status.items || {};
          clearCompletedFormulaTimestamps(
            pendingFormulaTimestamps,
            activeTimestamps,
            items,
          );
          const current = dataRef.current;
          if (current) {
            const updated: DcnPayload = {
              ...current,
              panels: current.panels.map((panel) => ({
                ...panel,
                series: (panel.series || []).map((series) => {
                  const seriesId = String(series.series_id || "").trim();
                  const formulaV4 = seriesId ? items[seriesId] : null;
                  if (!formulaV4) return series;
                  return {
                    ...series,
                    formula_v3_points: mergeSeriesTimestampRows(
                      seriesId, series.formula_v3_points || [], formulaV4.points || [],
                    ),
                    ...historicalArtifactStateUpdate(series, formulaV4),
                    formula_v3_frozen_points: mergeSeriesTimestampRows(
                      seriesId, series.formula_v3_frozen_points || [], formulaV4.frozen_reference_points || [],
                    ),
                    formula_v3_frozen_meta: formulaV4.frozen_reference_meta ?? series.formula_v3_frozen_meta ?? null,
                    formula_v3_status: formulaV4.status || "shadow_unavailable",
                    formula_v3_source: formulaV4.source ?? series.formula_v3_source ?? null,
                    formula_v3_reason: formulaV4.reason ?? null,
                    formula_v3_run_id: formulaV4.baseline_id ?? series.formula_v3_run_id ?? null,
                    formula_v3_meta: formulaV4.formula_v3 ?? series.formula_v3_meta ?? null,
                    formula_v3_live_meta: formulaV4.live_formula_v3 || formulaV4.formula_v3 || series.formula_v3_live_meta || null,
                    formula_v3_build_metrics: formulaV4.build_metrics ?? series.formula_v3_build_metrics ?? null,
                  };
                }),
              })),
            };
            dataRef.current = updated;
            setData(updated);
          }
          activeFormulaCalculationId.current = null;
          activeFormulaTimestamps.current = {};
        } else if (String(status.calculation_status || "") === "superseded") {
          const currentId = String(status.current_calculation_id || "");
          if (/^[a-f0-9]{64}$/i.test(currentId)) {
            activeFormulaCalculationId.current = currentId;
          } else {
            queueFormulaTimestamps(pendingFormulaTimestamps, activeTimestamps);
            activeFormulaCalculationId.current = null;
            activeFormulaTimestamps.current = {};
          }
        } else {
          // A server restart can discard process-local wait/job state. Restore
          // the exact batch so the next request can register it again safely.
          queueFormulaTimestamps(pendingFormulaTimestamps, activeTimestamps);
          activeFormulaCalculationId.current = null;
          activeFormulaTimestamps.current = {};
        }
      }

      // A tail may arrive while a larger calculation is running. Hold those
      // new timestamps locally and start them only after the previous job ends.
      if (!activeFormulaCalculationId.current) {
        const requestedTimestamps = snapshotFormulaTimestamps(pendingFormulaTimestamps);
        const entries = Object.entries(requestedTimestamps);
        if (entries.length) {
          const combined: Record<string, any> = {};
          for (let start = 0; start < entries.length; start += 250) {
            const batchEntries = entries.slice(start, start + 250);
            const batch = Object.fromEntries(batchEntries);
            const response = await fetchFormulaV3ShadowCurves(batch);
            if (!componentMounted.current || requestVersion !== requestSequence.current) return;
            Object.assign(combined, response?.items || {});
            if (
              response?.calculation_id
              && ["shadow_processing", "waiting_for_initial_backfill"].includes(
                String(response.calculation_status || "")
              )
            ) {
              activeFormulaCalculationId.current = String(response.calculation_id);
              activeFormulaTimestamps.current = batch;
            } else {
              clearCompletedFormulaTimestamps(
                pendingFormulaTimestamps,
                batch,
                response?.items || {},
              );
            }
          }

          if (Object.keys(combined).length && componentMounted.current) {
            const current = dataRef.current;
            if (current) {
              const updated: DcnPayload = {
                ...current,
                panels: current.panels.map((panel) => ({
                  ...panel,
                  series: (panel.series || []).map((series) => {
                    const seriesId = String(series.series_id || "").trim();
                    const formulaV4 = seriesId ? combined[seriesId] : null;
                    if (!formulaV4) return series;
                    return {
                      ...series,
                      formula_v3_points: mergeSeriesTimestampRows(seriesId, series.formula_v3_points || [], formulaV4.points || []),
                      ...historicalArtifactStateUpdate(series, formulaV4),
                      formula_v3_frozen_points: mergeSeriesTimestampRows(seriesId, series.formula_v3_frozen_points || [], formulaV4.frozen_reference_points || []),
                      formula_v3_frozen_meta: formulaV4.frozen_reference_meta ?? series.formula_v3_frozen_meta ?? null,
                      formula_v3_status: formulaV4.status || "shadow_unavailable",
                      formula_v3_source: formulaV4.source ?? series.formula_v3_source ?? null,
                      formula_v3_reason: formulaV4.reason ?? null,
                      formula_v3_run_id: formulaV4.baseline_id ?? series.formula_v3_run_id ?? null,
                      formula_v3_meta: formulaV4.formula_v3 ?? series.formula_v3_meta ?? null,
                      formula_v3_live_meta: formulaV4.live_formula_v3 || formulaV4.formula_v3 || series.formula_v3_live_meta || null,
                      formula_v3_build_metrics: formulaV4.build_metrics ?? series.formula_v3_build_metrics ?? null,
                    };
                  }),
                })),
              };
              dataRef.current = updated;
              setData(updated);
            }
          }
        }
      }
    } catch (reason) {
      if (componentMounted.current) setError(errorMessage(reason));
    } finally {
      formulaPollInFlight.current = false;
    }
  }, [dashboardType]);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  useEffect(() => {
    // Shad/Rubika follows the Collector V4 two-minute cadence. Only a bounded
    // source tail is fetched; Core Baseline curves and historical Formula V4
    // windows are not requested again during automatic live updates.
    if (dashboardType === "shad-rubika") {
      if (rangeEndMs !== null) return;
      const timer = window.setInterval(
        () => void refreshLiveTail(),
        SHAD_RUBIKA_LIVE_REFRESH_MS,
      );
      return () => window.clearInterval(timer);
    }

    const timer = window.setInterval(() => void refresh(), 30000);
    return () => window.clearInterval(timer);
  }, [refresh, refreshLiveTail, dashboardType, rangeEndMs]);

  useEffect(() => {
    if (!formulaV4Pending || dashboardType !== "shad-rubika") return;
    const timer = window.setInterval(() => void pollFormulaV4(), 5000);
    return () => window.clearInterval(timer);
  }, [formulaV4Pending, dashboardType, pollFormulaV4]);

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
              <select aria-label="Historical time window" value={rangeHours} onChange={(event) => { setRangeHours(event.target.value); setRangeEndMs(null); }}>
                <option value="0.25">Last 15 minutes</option>
                <option value="1">Last 1 hour</option>
                <option value="6">Last 6 hours</option>
                <option value="12">Last 12 hours</option>
                <option value="24">Last 24 hours</option>
                <option value="168">Last 7 days</option>
              </select>
              <button
                type="button"
                onClick={() => setRangeEndMs((value) => {
                  const duration = Number(rangeHours) * 3600000;
                  const currentEnd = value ?? Date.now();
                  const oldestStored = retainedHistoryStart(historyOverview);
                  const earliestEnd = oldestStored !== null
                    ? oldestStored + duration
                    : currentEnd - duration;
                  const previousEnd = currentEnd - duration;
                  return Math.max(earliestEnd, previousEnd);
                })}
                disabled={Boolean(
                  retainedHistoryStart(historyOverview) !== null
                  && (rangeEndMs ?? Date.now()) - Number(rangeHours) * 3600000 <= Number(retainedHistoryStart(historyOverview))
                )}
                title="Load the immediately preceding time window from stored history"
                aria-label="Previous time window"
              ><ChevronLeft size={16} /> Earlier</button>
              <button
                type="button"
                onClick={() => setRangeEndMs((value) => {
                  const next = (value ?? Date.now()) + Number(rangeHours) * 3600000;
                  return next >= Date.now() - 30000 ? null : next;
                })}
                disabled={rangeEndMs === null}
                title="Move to the next time window"
                aria-label="Next time window"
              >Later <ChevronRight size={16} /></button>
              <button type="button" onClick={() => setRangeEndMs(null)} disabled={rangeEndMs === null} title="Return to the latest data">Latest</button>
              {!historyOverview && historyOverviewError && (
                <button type="button" onClick={() => void loadHistoryOverview()} disabled={historyOverviewLoading} title="Retry loading the 90-day history index">
                  <Clock3 size={14} /> {historyOverviewLoading ? "Loading history…" : "Retry 90-day history"}
                </button>
              )}
              {!historyOverview && !historyOverviewError && historyOverviewLoading && (
                <span className="dcn-source-note" role="status">Loading 90-day history index…</span>
              )}
            </div>
          ) : (
            <select aria-label="Points per signal" value={limit} onChange={(event) => setLimit(event.target.value)}>
              <option value="60">Last 60 points</option>
              <option value="180">Last 180 points</option>
              <option value="360">Last 360 points</option>
              <option value="720">Last 720 points</option>
            </select>
          )}
          <button type="button" onClick={() => void refresh()} disabled={loading}><RefreshCw size={14} /> {loading ? "Refreshing…" : "Refresh"}</button>
        </div>
        {dashboardType === "shad-rubika" && (
          <p className="dcn-source-note">Detailed chart · {rangeEndMs === null ? "latest" : "historical"} {rangeHours === "168" ? "7-day" : rangeHours === "24" ? "24-hour" : rangeHours === "12" ? "12-hour" : rangeHours === "6" ? "6-hour" : rangeHours === "1" ? "1-hour" : rangeHours === "0.25" ? "15-minute" : rangeHours + "-hour"} initial window from Collector V4 Hot + Cold SQLite · {timeLabel((rangeEndMs ?? Date.now()) - Number(rangeHours) * 3600000)} — {timeLabel(rangeEndMs ?? Date.now())} Iran. Drag any chart left to load older exact observations automatically; all main and S95 time axes remain synchronized.{historyLoading ? " Loading older stored points…" : ""}</p>
        )}
        {dashboardType === "shad-rubika" && shadSlotAlignment && (
          <p className="dcn-source-note">SERIES SLOT ALIGNMENT · Sessions {shadSlotAlignment.sessions.toLocaleString("en-US")} slots · Traffic {shadSlotAlignment.traffic.toLocaleString("en-US")} slots · shared {shadSlotAlignment.common.toLocaleString("en-US")} · Sessions-only {shadSlotAlignment.sessionsOnly.toLocaleString("en-US")} · Traffic-only {shadSlotAlignment.trafficOnly.toLocaleString("en-US")}. Formula V4 matches observations by canonical 2-minute slot.</p>
        )}
        {error && <p role="alert" aria-live="polite" style={{ color: "var(--red)", fontSize: 12 }}>
          <AlertCircle size={14} /> {data ? "Refresh failed. Showing the last successful snapshot. " : ""}{error}
        </p>}
        <p className="dcn-source-note" aria-live="polite">
          {lastUpdatedAt ? "Last successful refresh · " + timeLabel(lastUpdatedAt) + " IRAN" : loading ? "Loading the first source snapshot…" : "No successful source snapshot yet"}
          {loading && data ? " · Refreshing in background" : ""}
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
            selectedFromMs={(rangeEndMs ?? historyOverview.window_end_ms) - Number(rangeHours) * 60 * 60 * 1000}
            selectedToMs={rangeEndMs ?? historyOverview.window_end_ms}
            onSelectWindowEnd={(timestamp) => setRangeEndMs(timestamp >= Date.now() - 30000 ? null : timestamp)}
          />
        )}
        {dashboardType === "shad-rubika" && historyOverviewError && (
          <p className="dcn-source-note" role="status">90-day navigator unavailable · {historyOverviewError}</p>
        )}
      </div>
      {dashboardType !== "shad-rubika" && data && data.panels.length > 0 ? (
        <div className="dcn-panel-grid">
          {filteredPanels.map((panel) => <PanelCard key={panel.panel_id} panel={panel} search={search} />)}
          {filteredPanels.length === 0 && <div className="dcn-empty-chart">No panels or signals match this filter.</div>}
        </div>
      ) : dashboardType === "shad-rubika" ? null : loading ? (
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
        chartRangeKey={dashboardType === "shad-rubika" ? rangeHours + ":" + (rangeEndMs ?? "latest") : "live"}
        refreshIntervalSeconds={dashboardType === "shad-rubika" ? SHAD_RUBIKA_LIVE_REFRESH_MS / 1000 : 30}
        formulaOnly={dashboardType === "shad-rubika"}
        onNeedOlderHistory={dashboardType === "shad-rubika" ? loadOlderHistory : undefined}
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
