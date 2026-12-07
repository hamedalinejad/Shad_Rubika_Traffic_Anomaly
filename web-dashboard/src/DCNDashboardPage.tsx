import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { AlertCircle, RefreshCw, Search, Waves, ChevronLeft, ChevronRight, Clock3 } from "lucide-react";
import { errorMessage, fetchBaselineCurves, fetchFormulaV3ShadowCurves, fetchDcnDashboard, fetchMciWanDashboard, fetchSourceDashboard } from "./api/client";
import "./QueryAnalytics.css";
import { FormulaV3LineChart, TelemetryLineChart } from "./FormulaV3LineChart";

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
}: {
  series: DcnSeries[];
  bands?: BandVisibility;
  thresholds?: BaselineThresholds;
}) {
  const drawable = series.filter((item) =>
    item.points.some((point) => Number.isFinite(point.timestamp_ms) && Number.isFinite(point.value)) ||
    ((bands.outer || bands.inner || bands.median || thresholds.abovePercent !== null || thresholds.belowPercent !== null) &&
      (item.baseline_points || []).length > 0)
  );
  if (!drawable.length) {
    const reasons = [...new Set(series.map((item) => item.reason || item.baseline_reason).filter(Boolean))];
    return <div className="dcn-empty-chart"><div><strong>No live samples or READY Baseline slots in this window</strong><div>{reasons[0] || "The source is registered, but neither live samples nor a usable active Baseline slot is available."}</div></div></div>;
  }
  const chartSeries = drawable.map((item, index) => ({
    key: item.series_id || item.itemid || item.label,
    label: item.label,
    color: LINE_COLORS[index % LINE_COLORS.length],
    points: item.points.filter((point) => Number.isFinite(point.timestamp_ms) && Number.isFinite(point.value)),
    baseline: (item.baseline_points || []).map((point) => ({
      timestamp_ms: point.timestamp_ms, value: point.value,
      low: point.low_value, high: point.high_value,
      innerLow: point.inner_low_value, innerHigh: point.inner_high_value,
    })),
  }));
  return <TelemetryLineChart series={chartSeries} bands={bands} thresholds={thresholds} label={itemLabelForChart(drawable)} />;
}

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

function FormulaV3ShadowChart({ series, mode = "live" }: { series: DcnSeries; mode?: "live" | "frozen" }) {
  const frozenMode = mode === "frozen";
  const frozenModelPoints = (series.formula_v3_frozen_points || [])
    .filter((point) => Number.isFinite(point.timestamp_ms))
    .sort((a, b) => a.timestamp_ms - b.timestamp_ms);
  const liveModelPoints = (series.formula_v3_points || [])
    .filter((point) => Number.isFinite(point.timestamp_ms))
    .sort((a, b) => a.timestamp_ms - b.timestamp_ms);
  const liveReadyPoints = liveModelPoints.filter((point) => point.status === "READY" && Number.isFinite(point.expected));
  const historicalModelPoints = (series.formula_v3_historical_points || [])
    .filter((point) => Number.isFinite(point.timestamp_ms))
    .sort((a, b) => a.timestamp_ms - b.timestamp_ms);
  // A stale saved artifact must never replace a usable live model curve.
  // Show its historical chart only when the current live model has no READY rows.
  const useHistoricalArtifact = !frozenMode && historicalModelPoints.length > 0 && liveReadyPoints.length === 0;
  const usingSavedArtifact = frozenMode || useHistoricalArtifact || series.formula_v3_source === "historical_artifact";
  const points = frozenMode ? frozenModelPoints : useHistoricalArtifact ? historicalModelPoints : liveModelPoints;
  const drawable = points.filter((point) =>
    (frozenMode ? point.status === "FROZEN_TEST" : point.status === "READY") &&
    typeof point.expected === "number" && Number.isFinite(point.expected)
  );
  const buildMetrics = frozenMode ? {} : useHistoricalArtifact
    ? series.formula_v3_historical_build_metrics || series.formula_v3_build_metrics || {}
    : series.formula_v3_build_metrics || {};
  const liveDiagnostics = frozenMode
    ? series.formula_v3_frozen_meta || {}
    : series.formula_v3_live_meta?.diagnostics || {};
  if (!drawable.length) {
    const matched = points.length;
    const latestStatus = matched ? points[matched - 1].status : "NO_MATCH";
    return <div className="dcn-empty-chart" style={{ minHeight: 72, display: "grid", gap: 5 }}>
      <strong>{frozenMode
        ? "Frozen historical V3 reference is not available"
        : useHistoricalArtifact
          ? Number(buildMetrics.ready_slots || 0) > 0 ? "Saved Formula v3 build has READY rows; none are in the displayed tail" : "Saved Formula v3 artifact has no READY rows"
          : buildMetrics.artifact_ready_outside_live_window ? "Saved Formula v3 build is READY; current live window is not" : "Formula v3 has no READY samples in this live window"}</strong>
      <span>{frozenMode
        ? series.formula_v3_frozen_meta?.reason || "No eligible saved V3 anchor or weekly references were found for these live timestamps."
        : useHistoricalArtifact
          ? "Latest saved artifact tail · " + matched + " rows · READY in full build " + Number(buildMetrics.ready_slots || 0).toLocaleString("en-US") + " / " + Number(buildMetrics.observed_slots || 0).toLocaleString("en-US")
          : series.formula_v3_reason || (matched ? "Matched " + matched + " samples; latest model state: " + latestStatus : "No Formula v3 Shadow artifact overlaps the current live time window.")}</span>
      {!useHistoricalArtifact && Object.keys(liveDiagnostics).length > 0 && (
        <span>
          {frozenMode
            ? "Frozen test · valid points " + Number(liveDiagnostics.available_points || 0).toLocaleString("en-US") +
              " / " + Number(liveDiagnostics.requested_points || 0).toLocaleString("en-US") +
              " · weekly reference median " + Number(liveDiagnostics.reference_count_median || 0).toFixed(1) + " / 42"
            : "Live diagnostics · READY " + Number(liveDiagnostics.rows_ready || 0).toLocaleString("en-US") +
              " / " + Number(liveDiagnostics.rows_input || 0).toLocaleString("en-US") +
              " · reference " + Number(liveDiagnostics.rows_with_reference || 0).toLocaleString("en-US") +
              " · level " + Number(liveDiagnostics.rows_with_level || 0).toLocaleString("en-US") +
              " · calibration warmup " + Number(liveDiagnostics.rows_calibration_warmup || 0).toLocaleString("en-US") +
              " · required calibration " + Number(liveDiagnostics.minimum_calibration_samples || 0).toLocaleString("en-US")}
        </span>
      )}
      {typeof buildMetrics.ready_slots === "number" && <span>Saved artifact READY rows: {Number(buildMetrics.ready_slots).toLocaleString("en-US")} / {Number(buildMetrics.observed_slots || 0).toLocaleString("en-US")} · Build window: {buildMetrics.window_start || "—"} to {buildMetrics.window_end || "—"}</span>}
    </div>;
  }
  const liveByTime = new Map(series.points.map((point) => [point.timestamp_ms, point.value]));
  const cadenceCandidates = drawable.slice(1)
    .map((point, index) => point.timestamp_ms - drawable[index].timestamp_ms)
    .filter((delta) => Number.isFinite(delta) && delta > 0);
  const sortedCadences = [...cadenceCandidates].sort((a, b) => a - b);
  const typicalCadence = sortedCadences.length
    ? sortedCadences[Math.floor(sortedCadences.length / 2)]
    : 120_000;
  // Preserve genuine telemetry outages. A gap larger than 1.5× the observed
  // cadence starts a new visual segment instead of drawing a misleading bridge.
  const maximumContinuousGap = Math.min(
    30 * 60_000,
    Math.max(120_000, typicalCadence * 1.5),
  );
  const latest = drawable.length ? drawable[drawable.length - 1] : points[points.length - 1];
  const stateLabel = latest.status || "UNKNOWN";
  // Live points are recomputed from Collector V4. Their diagnostics must
  // come from the same live computation, never from an older saved artifact.
  // Saved artifact metadata is used only when the chart is explicitly showing
  // that historical artifact instead of live READY points.
  const modelDiagnostics = frozenMode
    ? series.formula_v3_frozen_meta || {}
    : useHistoricalArtifact
      ? series.formula_v3_meta?.diagnostics || {}
      : series.formula_v3_live_meta?.diagnostics || {};
  const readyCoverage = typeof buildMetrics.ready_coverage_ratio === "number"
    ? (buildMetrics.ready_coverage_ratio * 100).toFixed(1) + "%"
    : "—";
  const validation = formulaV3ValidationMetrics(series, points, frozenMode);
  // Hour-of-day slices expose whether poor Traffic calibration is localized
  // to a specific operating period instead of hiding it in one 6h aggregate.
  const hourlyDiagnostics = (() => {
    const buckets = new Map<number, { actual: number[]; expected: number[]; absZ: number[]; m50: number[]; m80: number[]; sigma: number[]; inside50: number; count50: number; inside80: number; count80: number }>();
    const iranOffsetMs = 210 * 60_000;
    for (const point of drawable) {
      const actual = liveByTime.get(point.timestamp_ms) ?? (useHistoricalArtifact ? point.actual ?? undefined : undefined);
      if (typeof actual !== "number" || typeof point.expected !== "number") continue;
      const hour = Math.floor((point.timestamp_ms + iranOffsetMs) / 3_600_000);
      const bucket = buckets.get(hour) || { actual: [], expected: [], absZ: [], m50: [], m80: [], sigma: [], inside50: 0, count50: 0, inside80: 0, count80: 0 };
      bucket.actual.push(actual);
      bucket.expected.push(point.expected);
      if (typeof point.z === "number" && Number.isFinite(point.z)) bucket.absZ.push(Math.abs(point.z));
      if (typeof point.m50 === "number" && Number.isFinite(point.m50)) bucket.m50.push(point.m50);
      if (typeof point.m80 === "number" && Number.isFinite(point.m80)) bucket.m80.push(point.m80);
      if (typeof point.sigma === "number" && Number.isFinite(point.sigma)) bucket.sigma.push(point.sigma);
      if (typeof point.lower_50 === "number" && typeof point.upper_50 === "number") {
        bucket.count50 += 1;
        if (actual >= point.lower_50 && actual <= point.upper_50) bucket.inside50 += 1;
      }
      if (typeof point.lower_80 === "number" && typeof point.upper_80 === "number") {
        bucket.count80 += 1;
        if (actual >= point.lower_80 && actual <= point.upper_80) bucket.inside80 += 1;
      }
      buckets.set(hour, bucket);
    }
    return [...buckets.entries()].sort((a, b) => a[0] - b[0]).map(([hour, bucket]) => {
      const denominator = bucket.actual.reduce((sum, value) => sum + Math.abs(value), 0);
      const absoluteError = bucket.actual.reduce((sum, value, index) => sum + Math.abs(value - bucket.expected[index]), 0);
      const signedError = bucket.expected.reduce((sum, value, index) => sum + value - bucket.actual[index], 0);
      const hourStartUtc = hour * 3_600_000 - iranOffsetMs;
      return {
        label: new Date(hourStartUtc).toLocaleString("en-GB", { timeZone: "Asia/Tehran", day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit", hour12: false }),
        samples: bucket.actual.length,
        wape: denominator > 0 ? absoluteError / denominator * 100 : null,
        bias: denominator > 0 ? signedError / denominator * 100 : null,
        coverage50: bucket.count50 ? bucket.inside50 / bucket.count50 * 100 : null,
        coverage80: bucket.count80 ? bucket.inside80 / bucket.count80 * 100 : null,
        medianAbsZ: medianNumber(bucket.absZ),
        medianM80: medianNumber(bucket.m80),
        sigmaFloorShare: bucket.sigma.length ? bucket.sigma.filter((value) => value <= 0.0700001).length / bucket.sigma.length * 100 : null,
      };
    });
  })();
  let outside80Count = 0;
  let maxOutside80Streak = 0;
  let currentOutside80Streak = 0;
  let previousOutsideTimestamp: number | null = null;
  let previousOutsideDirection: "above" | "below" | null = null;
  for (const point of drawable) {
    const observed = liveByTime.get(point.timestamp_ms) ?? (useHistoricalArtifact ? point.actual ?? undefined : undefined);
    const direction = observed === undefined
      ? null
      : point.upper_80 !== null && observed > point.upper_80
        ? "above"
        : point.lower_80 !== null && observed < point.lower_80
          ? "below"
          : null;
    if (direction) outside80Count += 1;
    if (direction && direction === previousOutsideDirection && previousOutsideTimestamp !== null &&
        point.timestamp_ms - previousOutsideTimestamp > 0 &&
        point.timestamp_ms - previousOutsideTimestamp <= maximumContinuousGap) {
      currentOutside80Streak += 1;
    } else {
      currentOutside80Streak = direction ? 1 : 0;
    }
    maxOutside80Streak = Math.max(maxOutside80Streak, currentOutside80Streak);
    previousOutsideTimestamp = point.timestamp_ms;
    previousOutsideDirection = direction;
  }
  const latestReadyPoint = drawable[drawable.length - 1];
  const latestReadyObserved = liveByTime.get(latestReadyPoint.timestamp_ms) ?? (useHistoricalArtifact ? latestReadyPoint.actual ?? undefined : undefined);
  const latestReadyDelta = latestReadyObserved === undefined ? null : latestReadyObserved - (latestReadyPoint.expected ?? latestReadyObserved);
  const latestReadyDirection = latestReadyObserved === undefined
    ? "NO LIVE MATCH"
    : latestReadyPoint.upper_80 !== null && latestReadyObserved > latestReadyPoint.upper_80
      ? "ABOVE 80% BAND"
      : latestReadyPoint.lower_80 !== null && latestReadyObserved < latestReadyPoint.lower_80
        ? "BELOW 80% BAND"
        : "WITHIN 80% BAND";
  return (
    <div style={{ display: "grid", gap: 8 }}>
      <div style={{ display: "flex", flexWrap: "wrap", gap: 8, alignItems: "center", fontSize: 10 }}>
        <strong style={{ color: "var(--ink)" }}>{frozenMode ? "FROZEN HISTORICAL V3 · LIVE TEST OVERLAY" : useHistoricalArtifact ? "SAVED FORMULA V3 · HISTORICAL ARTIFACT" : usingSavedArtifact ? "SAVED FORMULA V3 · MATCHED TO LIVE TIMESTAMPS" : "FORMULA V3 · LIVE SHADOW"}</strong>
        <span>{points.length.toLocaleString("en-US")} matched · {drawable.length.toLocaleString("en-US")} {frozenMode ? "TEST" : "READY"}</span>
        <span>Latest Z: <b>{latest.z === null ? "—" : latest.z.toFixed(2)}</b></span>
        <span>Latest model state: <b>{stateLabel}</b></span>
        <span>Actual: <b>{typeof latest.actual === "number" ? numberLabel(latest.actual) : liveByTime.has(latest.timestamp_ms) ? numberLabel(liveByTime.get(latest.timestamp_ms)!) : "—"}</b></span>
        <span>Base (log1p): <b>{typeof latest.base === "number" ? latest.base.toFixed(4) : "—"}</b></span>
        <span>Level (log1p): <b>{typeof latest.level === "number" ? latest.level.toFixed(4) : "—"}</b></span>
        <span>Expected: <b>{typeof latest.expected === "number" ? numberLabel(latest.expected) : "—"}</b></span>
        <span>Sigma (log1p): <b>{typeof latest.sigma === "number" ? latest.sigma.toFixed(4) : "—"}</b></span>
        <span>Residual (log1p): <b>{typeof latest.residual === "number" ? latest.residual.toFixed(4) : "—"}</b></span>
        <span>Weekly references: <b>{latest.reference_count ?? "—"}/42</b></span>
        <span>Level samples: <b>{latest.level_sample_count ?? "—"}</b></span>
        <span>Calibration samples: <b>{latest.calibration_sample_count ?? "—"}{typeof modelDiagnostics.minimum_calibration_samples === "number" ? " / " + modelDiagnostics.minimum_calibration_samples.toLocaleString("en-US") : ""}</b></span>
        {typeof modelDiagnostics.rows_input === "number" && <span>Model history: <b>{modelDiagnostics.rows_input.toLocaleString("en-US")} rows</b></span>}
        <span>Outside calibrated 80% band: <b>{outside80Count}</b></span>
        <span>Longest same-side run: <b>{maxOutside80Streak} samples</b></span>
        <span>{frozenMode ? "Latest test comparison" : "Latest READY"}: <b>{latestReadyDirection}</b></span>
        {latestReadyDelta !== null && <span>Observed − Expected: <b>{latestReadyDelta > 0 ? "+" : ""}{numberLabel(latestReadyDelta)}</b></span>}
        <span>{frozenMode ? "Frozen test points" : useHistoricalArtifact ? "Saved artifact tail READY" : "Selected window READY"}: <b>{drawable.length.toLocaleString("en-US")}/{points.length.toLocaleString("en-US")}</b></span>
        {frozenMode && typeof series.formula_v3_frozen_meta?.anchor_timestamp_ms === "number" && <span>Frozen anchor: <b>{timeLabel(series.formula_v3_frozen_meta.anchor_timestamp_ms)} Iran</b></span>}
        {useHistoricalArtifact && series.formula_v3_historical_run_id && <span>Saved run: <b>{series.formula_v3_historical_run_id}</b></span>}
        {typeof buildMetrics.observed_slots === "number" && <span>Artifact READY: <b>{Number(buildMetrics.ready_slots || 0).toLocaleString("en-US")}/{Number(buildMetrics.observed_slots || 0).toLocaleString("en-US")} · {readyCoverage}</b></span>}
        {typeof buildMetrics.total_build_seconds === "number" && <span>Artifact build: <b>{buildMetrics.total_build_seconds.toFixed(1)}s</b></span>}
        <span style={{ marginLeft: "auto", color: "var(--muted)" }}>{frozenMode ? "Saved raw artifact seasonal references + exact current Collector V4 observations · frozen Level/calibration" : useHistoricalArtifact ? "Saved CSV · historical time range · not a live overlay" : series.formula_v3_source === "saved_artifact_live_continuation" ? "Saved artifact exact overlap + same V3 model continued on Collector V4 timestamps" : usingSavedArtifact ? "Saved CSV candidate · joined to exact live source timestamps" : series.formula_v3_source === "saved_artifact_warm_started" ? "Collector V4 Hot/Cold SQLite · causal recomputation" : (series.formula_v3_source === "collector_v4_sqlite_recomputed" || series.formula_v3_source === "collector_v4_sqlite") ? "Collector V4 Hot/Cold SQLite · live recomputation" : "Formula v3 source unavailable"}</span>
      </div>
      {hourlyDiagnostics.length > 1 && (
        <section className="formula-v3-hourly-diagnostics" aria-label={"Hourly Formula V3 diagnostics for " + series.label}>
          <strong>HOURLY CALIBRATION DIAGNOSTICS · IRAN TIME</strong>
          <div className="formula-v3-hourly-scroll">
            <table>
              <thead><tr><th>Hour</th><th>N</th><th>WAPE</th><th>Bias</th><th>Inside 50%</th><th>Inside 80%</th><th>Median |Z|</th><th>Median m80</th><th>Sigma floor</th></tr></thead>
              <tbody>{hourlyDiagnostics.map((row) => <tr key={row.label}>
                <td>{row.label}</td><td>{row.samples}</td><td>{percentMetric(row.wape)}</td><td>{percentMetric(row.bias)}</td>
                <td>{percentMetric(row.coverage50)}</td><td>{percentMetric(row.coverage80)}</td>
                <td>{row.medianAbsZ === null ? "—" : row.medianAbsZ.toFixed(2)}</td>
                <td>{row.medianM80 === null ? "—" : row.medianM80.toFixed(2)}</td>
                <td>{percentMetric(row.sigmaFloorShare)}</td>
              </tr>)}</tbody>
            </table>
          </div>
          <small>Each row is one Iran-time clock hour. Sigma floor is the share of READY samples whose Sigma is at the configured 0.07 minimum. This is diagnostic only; it does not alter model parameters.</small>
        </section>
      )}
      {!useHistoricalArtifact && (
      <section className="formula-v3-validation" aria-label={"Walk-forward accuracy evidence for " + series.label}>
        <div className="formula-v3-validation-heading">
          <div>
            <strong>{frozenMode ? "FROZEN REFERENCE TEST VALIDATION" : "WALK-FORWARD VALIDATION"}</strong>
            <span>{frozenMode ? "Current live observations compared with the saved V3 reference · test only, not rolling READY" : "READY predictions compared with actual samples at the same timestamps"}</span>
          </div>
          <b>{validation.evaluatedSamples.toLocaleString("en-US")} samples</b>
        </div>
        <div className="formula-v3-validation-grid">
          <div><span>MAE · ACTUAL UNITS</span><strong>{validation.mae === null ? "—" : validation.mae.toLocaleString("en-US", { maximumFractionDigits: 3 })}</strong></div>
          <div><span>RMSE · ACTUAL UNITS</span><strong>{validation.rmse === null ? "—" : validation.rmse.toLocaleString("en-US", { maximumFractionDigits: 3 })}</strong></div>
          <div><span>WAPE · RELATIVE ERROR</span><strong>{percentMetric(validation.wapePercent)}</strong></div>
          <div><span>VS LAST WEEK · ERROR CHANGE</span><strong>{percentMetric(validation.wapeImprovementPercent)}</strong><small>{validation.comparisonSamples.toLocaleString("en-US")} paired samples · Formula WAPE {percentMetric(validation.formulaWapeOnBenchmarkPercent)} vs prior-week WAPE {percentMetric(validation.benchmarkWapePercent)}</small></div>
          <div><span>BIAS · EXPECTED − ACTUAL</span><strong>{percentMetric(validation.biasPercent)}</strong></div>
          <div><span>INSIDE 50% BAND</span><strong>{percentMetric(validation.coverage50Percent)}</strong><small>{validation.coverage50Samples.toLocaleString("en-US")} valid intervals · target 50%</small></div>
          <div><span>INSIDE 80% BAND</span><strong>{percentMetric(validation.coverage80Percent)}</strong><small>{validation.coverage80Samples.toLocaleString("en-US")} valid intervals · target 80%</small></div>
        </div>
        <small className="formula-v3-validation-note">
          {validation.fromTimestamp !== null && validation.toTimestamp !== null
            ? "Measured window · " + timeLabel(validation.fromTimestamp) + " to " + timeLabel(validation.toTimestamp) + " Iran · "
            : ""}
          {frozenMode
            ? "Frozen-reference WAPE and coverage are descriptive only. Level and calibration quantiles are held at the last historical READY point; these figures are not a rolling walk-forward acceptance result."
            : "WAPE = sum of absolute errors ÷ sum of absolute actual values. Comparison uses the same paired samples against the exact same-slot value one week earlier. Positive reduction means Formula v3 has lower error; missing pairs are excluded."}
        </small>
      </section>
      )}
      {useHistoricalArtifact && <small className="formula-v3-validation-note">This is the saved historical CSV artifact, not a live timestamp overlay. Live accuracy metrics are intentionally not calculated across different time ranges.</small>}
      <FormulaV3LineChart points={points.map((point) => {
        const ready = frozenMode ? point.status === "FROZEN_TEST" : point.status === "READY";
        return {
          timestamp_ms: point.timestamp_ms,
          actual: liveByTime.get(point.timestamp_ms) ?? (useHistoricalArtifact ? point.actual ?? null : null),
          expected: ready ? point.expected : null,
          lower_50: ready ? point.lower_50 : null, upper_50: ready ? point.upper_50 : null,
          lower_80: ready ? point.lower_80 : null, upper_80: ready ? point.upper_80 : null,
          z: ready ? point.z : null,
        };
      })} label={series.label} />
      <div style={{ border: "1px solid var(--line)", borderRadius: 8, padding: "9px 11px", display: "grid", gap: 5, fontSize: 10 }}>
        <strong>{frozenMode ? "HOW THE FROZEN V3 TEST OVERLAY IS BUILT" : "HOW FORMULA V3 BUILDS THIS POINT"}</strong>
        {frozenMode ? (
          <>
            <span>History source: <b>the saved Formula v3 artifact raw observations only</b>. New live points are not added to the historical training reference.</span>
            <span>1 · Weekly Base and Sigma are recalculated per live timestamp from up to 42 exact references in the artifact (six prior weeks × seven nearby 2-minute slots).</span>
            <span>2 · Level, m50 and m80 are frozen from the latest earlier READY row in the saved artifact.</span>
            <span>3 · Current live Actual is compared with Expected = Base + frozen Level; Z and the calibrated 50% / 80% bands are calculated in log1p space.</span>
            <span>4 · This is an immediate visual test only. It is not rolling live READY, does not update calibration, and cannot activate Core or alerts.</span>
          </>
        ) : (
          <>
            <span>History source: <b>{series.formula_v3_source === "saved_artifact_warm_started" ? "Collector V4 Hot/Cold SQLite observations" : series.formula_v3_source || "not available"}</b>. Saved Expected values are not copied onto current timestamps.</span>
            <span>1 · Weekly Base = median of up to 42 exact historical references (six prior weeks × seven nearby 2-minute slots).</span>
            <span>2 · Sigma = max(1.4826 × MAD of those references, 0.07). It scales the deviation in log1p space.</span>
            <span>3 · Adaptive Level = median of clean past residuals in [t−26h, t−2h]; Expected = Base + Level.</span>
            <span>4 · Z = (log1p(Actual) − Expected in log1p space) ÷ Sigma. Calibration bands use only prior 14-day |Z| values.</span>
            <span>5 · READY requires at least 95% of the expected calibration samples. Missing/gapped points are not filled.</span>
          </>
        )}
      </div>
      <small style={{ color: "var(--muted)", fontSize: 9 }}>The ±3σ lines are visual reference guides only. Same-side runs and 80% band excursions are diagnostics, not automatic alerts or confirmed incidents.</small>
    </div>
  );
}

function statusText(series: DcnSeries): string {
  if (series.status === "ready") return "data available";
  if (series.status === "no_data") return "waiting for data";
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
                <strong style={{ display: "block", marginTop: 8, fontSize: 23, color: selected ? "var(--ink)" : "var(--muted)", fontVariantNumeric: "tabular-nums" }}>{selected ? numberLabel(selected.value) : "—"}</strong>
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

type QueryAnalyticsProps = { panels: DcnPanel[]; search: string; historical?: boolean; chartRangeKey?: string };

/** One independent live chart per unique collected series; repeated panel references are deduplicated. */
function QueryAnalytics({ panels, search, historical = false, chartRangeKey = "default" }: QueryAnalyticsProps) {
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
        <div><i className="query-dot query-dot-ready" /><strong>{formulaV3MatchedCount}</strong><span>Formula v3 Shadow matched</span></div>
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
                  <div><span>{historical ? "WINDOW END VALUE" : "LATEST VALUE"}</span><strong>{latest ? numberLabel(latest.value) : "—"}</strong></div>
                  <div><span>COLLECTED POINTS</span><strong>{ordered.length.toLocaleString("en-US")}</strong></div>
                  <div><span>CHANGE IN WINDOW</span><strong className={delta === null ? "" : delta > 0 ? "query-positive" : delta < 0 ? "query-negative" : ""}>{delta === null ? "—" : (delta > 0 ? "+" : "") + numberLabel(delta)}</strong></div>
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
                  <Chart key={key + ":" + chartRangeKey} series={[displaySeries]} bands={bandVisibilityBySeries[key] || DEFAULT_BANDS} thresholds={thresholdValues} />
                </div>
                <section aria-label={"Formula v3 shadow analysis for " + series.label} style={{ borderTop: "1px solid var(--line)", paddingTop: 12, marginTop: 12, display: "grid", gap: 8 }}>
                  <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                    <strong style={{ fontSize: 11, letterSpacing: ".06em" }}>EXPERIMENTAL MODEL · FORMULA V3</strong>
                    <span className={"query-status " + (baselineSource === "formula_v3_frozen_reference" ? "query-status-waiting" : series.formula_v3_status === "shadow_ready" ? "query-status-ready" : "query-status-waiting")}>
                      {baselineSource === "formula_v3_frozen_reference"
                        ? "FROZEN TEST · NOT OPERATIONAL"
                        : series.formula_v3_source === "collector_v4_sqlite_recomputed" || series.formula_v3_source === "collector_v4_sqlite" || series.formula_v3_source === "saved_artifact_warm_started" || series.formula_v3_source === "saved_artifact_live_continuation"
                        ? series.formula_v3_status === "shadow_ready"
                          ? historical ? "HISTORICAL READY" : (series.formula_v3_historical_points || []).some((point) => point.status === "READY") ? "LIVE READY · SAVED BUILD AVAILABLE" : "LIVE READY"
                          : historical ? "HISTORICAL WARMUP" : (series.formula_v3_historical_points || []).some((point) => point.status === "READY") ? "LIVE WARMUP · SAVED BUILD READY" : "LIVE WARMUP"
                        : series.formula_v3_status === "shadow_ready" ? "ARTIFACT READY"
                          : series.formula_v3_status === "shadow_warmup"
                            ? (series.formula_v3_historical_points || []).some((point) => point.status === "READY") ? "ARTIFACT READY · OUTSIDE LIVE WINDOW" : "ARTIFACT WARMUP"
                            : series.formula_v3_status === "shadow_no_overlap"
                              ? (series.formula_v3_historical_points || []).some((point) => point.status === "READY") ? "SAVED ARTIFACT READY · NO LIVE OVERLAP" : "NO TIME OVERLAP"
                              : "PREVIEW NOT AVAILABLE"}
                    </span>
                  </div>
                  <FormulaV3ShadowChart series={series} mode={baselineSource === "formula_v3_frozen_reference" ? "frozen" : "live"} />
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
                    ? `FORMULA V3 · ${series.formula_v3_source === "historical_artifact" ? "SAVED CANDIDATE" : "LIVE RECOMPUTED"} · ${series.formula_v3_run_id || "NO BUILD ID"}`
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
                    V4 DATA AUDIT · {Number(series.source_audit.rows_included || 0).toLocaleString("en-US")} eligible raw rows · {Number(series.source_audit.observed_two_minute_slots || 0).toLocaleString("en-US")} unique 2-min slots / {Number(series.source_audit.expected_two_minute_slots || 0).toLocaleString("en-US")} expected · {Number(series.source_audit.dashboard_same_slot_rows_collapsed || 0).toLocaleString("en-US")} same-slot duplicates collapsed for chart/model parity · {typeof series.source_audit.slot_coverage_ratio === "number" ? (series.source_audit.slot_coverage_ratio * 100).toFixed(2) + "% slot coverage" : "coverage unavailable"} · offset P95 {typeof series.source_audit.timestamp_offset_ms?.p95 === "number" ? series.source_audit.timestamp_offset_ms.p95.toLocaleString("en-US") + " ms" : "—"}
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


export function DCNDashboardPage({ dashboardType = "dcn" }: { dashboardType?: "dcn" | "mci-wan" | "keyhan-users" | "shad-rubika" }) {
  const [data, setData] = useState<DcnPayload | null>(null);
  const [limit, setLimit] = useState("180");
  const [rangeHours, setRangeHours] = useState("6");
  const [rangeEndMs, setRangeEndMs] = useState<number | null>(null);
  const [search, setSearch] = useState("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [lastUpdatedAt, setLastUpdatedAt] = useState<number | null>(null);
  const requestSequence = useRef(0);

  const refresh = useCallback(async () => {
    const requestId = ++requestSequence.current;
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
              isShadRubika ? rangeFromMs : undefined,
              isShadRubika ? rangeToMs : undefined,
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
      let formulaV3Items: Record<string, any> = {};
      if (Object.keys(seriesTimestamps).length) {
        const shadowEntries = Object.entries(seriesTimestamps).map(([seriesId, timestamps]) => [
          seriesId,
          timestamps,
        ] as const);
        const [baselineResult, shadowItems] = await Promise.all([
          fetchBaselineCurves(seriesTimestamps).catch(() => null),
          (async () => {
            const combined: Record<string, any> = {};
            // The API intentionally limits each request to 250 Series / 50,000
            // timestamps. Process every dashboard Series in bounded batches,
            // sequentially, so large dashboards are complete without a burst
            // of expensive concurrent model rebuilds.
            for (let start = 0; start < shadowEntries.length; start += 250) {
              const batch = Object.fromEntries(shadowEntries.slice(start, start + 250));
              try {
                const result = await fetchFormulaV3ShadowCurves(batch);
                Object.assign(combined, result?.items || {});
              } catch (reason) {
                for (const [seriesId] of shadowEntries.slice(start, start + 250)) {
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
      }
      if (requestId !== requestSequence.current) return;
      const panelsWithBaselines = (result.panels || []).map((panel: DcnPanel) => ({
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
            formula_v3_historical_build_metrics: formulaV3?.historical_build_metrics || null,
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
      setData({ ...result, panels: panelsWithBaselines } as DcnPayload);
      setLastUpdatedAt(Date.now());
      setError("");
    } catch (reason) {
      if (requestId === requestSequence.current) setError(errorMessage(reason));
    } finally {
      if (requestId === requestSequence.current) setLoading(false);
    }
  }, [limit, dashboardType, rangeHours, rangeEndMs]);

  useEffect(() => {
    void refresh();
    // Freeze historical windows: do not repeatedly rebuild the same 84-day
    // causal model every 30 seconds while the user is browsing the past.
    const timer = dashboardType === "shad-rubika" && rangeEndMs !== null
      ? null
      : window.setInterval(() => void refresh(), 30000);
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
                <option value="1">Last 1 hour</option>
                <option value="6">Last 6 hours</option>
                <option value="24">Last 24 hours</option>
                <option value="168">Last 7 days</option>
              </select>
              <button type="button" onClick={() => setRangeEndMs((value) => (value ?? Date.now()) - Number(rangeHours) * 3600000)} title="Move to the previous time window" aria-label="Previous time window"><ChevronLeft size={16} /> Earlier</button>
              <button type="button" onClick={() => setRangeEndMs((value) => { const next = (value ?? Date.now()) + Number(rangeHours) * 3600000; return next >= Date.now() - 30000 ? null : next; })} disabled={rangeEndMs === null} title="Move to the next time window" aria-label="Next time window">Later <ChevronRight size={16} /></button>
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
          <button type="button" onClick={() => void refresh()} disabled={loading}><RefreshCw size={14} /> {loading ? "Refreshing…" : "Refresh"}</button>
        </div>
        {dashboardType === "shad-rubika" && (
          <p className="dcn-source-note">Historical source: Collector V4 Hot + Cold SQLite · {rangeEndMs === null ? "Latest" : "Historical"} {rangeHours === "168" ? "7-day" : rangeHours + "-hour"} window · {timeLabel((rangeEndMs ?? Date.now()) - Number(rangeHours) * 3600000)} — {timeLabel(rangeEndMs ?? Date.now())} Iran · use Earlier / Later to navigate retained history.</p>
        )}
        {dashboardType === "shad-rubika" && shadSlotAlignment && (
          <p className="dcn-source-note">SERIES SLOT ALIGNMENT · Sessions {shadSlotAlignment.sessions.toLocaleString("en-US")} slots · Traffic {shadSlotAlignment.traffic.toLocaleString("en-US")} slots · shared {shadSlotAlignment.common.toLocaleString("en-US")} · Sessions-only {shadSlotAlignment.sessionsOnly.toLocaleString("en-US")} · Traffic-only {shadSlotAlignment.trafficOnly.toLocaleString("en-US")}. Formula V3 matches observations by canonical 2-minute slot.</p>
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
      </div>
      {data && data.panels.length > 0 ? (
        <div className="dcn-panel-grid">
          {filteredPanels.map((panel) => <PanelCard key={panel.panel_id} panel={panel} search={search} />)}
          {filteredPanels.length === 0 && <div className="dcn-empty-chart">No panels or signals match this filter.</div>}
        </div>
      ) : loading ? (
        <div className="dcn-empty-chart" role="status">Loading source dashboard panels and stored telemetry…</div>
      ) : error ? (
        <div className="dcn-empty-chart" role="alert">The source dashboard could not be loaded. Check the API and source dashboard assets, then refresh.</div>
      ) : (
        <div className="dcn-empty-chart">The source dashboard contains no panels to display.</div>
      )}
      <QueryAnalytics panels={filteredPanels} search={search} historical={dashboardType === "shad-rubika" && rangeEndMs !== null} chartRangeKey={dashboardType === "shad-rubika" ? rangeHours + ":" + (rangeEndMs ?? "latest") : "live"} />
    </div>
  );
}


export function MciWanDashboardPage() {
  return <DCNDashboardPage dashboardType="mci-wan" />;
}
