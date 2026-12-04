import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { AlertCircle, RefreshCw, Search, Waves } from "lucide-react";
import { errorMessage, fetchBaselineCurves, fetchBaselineV4Info, fetchBaselineV4Live, fetchBaselineV4Raw, fetchDcnDashboard, fetchMciWanDashboard, fetchSourceDashboard } from "./api/client";
import "./QueryAnalytics.css";

type DcnPoint = {
  timestamp_ms: number;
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
  slot_timestamp_ms: number;
  slot_offset_ms: number;
};

type V4Point = {
  [key: string]: any;
  timestamp_ms: number;
  source_timestamp_ms?: number;
  receive_timestamp_utc?: string | null;
  source_lag_seconds?: number | null;
  transform?: string;
  seasonal_source?: string;
  seasonal_calibration_eligible?: boolean;
  seasonal_level_days?: number;
  actual_raw?: number | null;
  actual_raw_exact?: string | null;
  seasonal_base?: number | null;
  seasonal_sigma_mad?: number | null;
  seasonal_slot_count?: number;
  seasonal_neighbor_count?: number;
  seasonal_outer_low?: number | null;
  seasonal_outer_high?: number | null;
  seasonal_inner_low?: number | null;
  seasonal_inner_high?: number | null;
  near_expected?: number | null;
  middle_expected?: number | null;
  reference_expected?: number | null;
  near_error?: number | null;
  middle_error?: number | null;
  reference_error?: number | null;
  near_bias?: number | null;
  middle_bias?: number | null;
  reference_bias?: number | null;
  near_sigma?: number | null;
  middle_sigma?: number | null;
  reference_sigma?: number | null;
  near_z?: number | null;
  middle_z?: number | null;
  reference_z?: number | null;
  near_inner_lower?: number | null;
  near_inner_upper?: number | null;
  near_warning_lower?: number | null;
  near_warning_upper?: number | null;
  near_critical_lower?: number | null;
  near_critical_upper?: number | null;
  middle_inner_lower?: number | null;
  middle_inner_upper?: number | null;
  middle_warning_lower?: number | null;
  middle_warning_upper?: number | null;
  middle_critical_lower?: number | null;
  middle_critical_upper?: number | null;
  reference_inner_lower?: number | null;
  reference_inner_upper?: number | null;
  reference_warning_lower?: number | null;
  reference_warning_upper?: number | null;
  reference_critical_lower?: number | null;
  reference_critical_upper?: number | null;
  near_calibration_coverage?: number;
  middle_calibration_coverage?: number;
  reference_calibration_coverage?: number;
  near_calibration_reason?: string[];
  middle_calibration_reason?: string[];
  reference_calibration_reason?: string[];
  sigma_floor_applied?: boolean;
  near_calibration_status?: string;
  middle_calibration_status?: string;
  reference_calibration_status?: string;
  near_calibration_count?: number;
  middle_calibration_count?: number;
  reference_calibration_count?: number;
  near_calibration_days?: number;
  middle_calibration_days?: number;
  reference_calibration_days?: number;
  near_effective_sample_size?: number | null;
  near_calibration_ess_lags_used?: number | null;
  middle_effective_sample_size?: number | null;
  middle_calibration_ess_lags_used?: number | null;
  reference_effective_sample_size?: number | null;
  reference_calibration_ess_lags_used?: number | null;
  reference_count?: number;
  effective_sample_size?: number | null;
  quality?: string;
  status?: string;
  unit?: string;
  semantic?: string;
  transform?: string;
};
type V4LayerVisibility = { actual: boolean; seasonal: boolean; near: boolean; middle: boolean; reference: boolean; reference8: boolean; referenceEwma: boolean };
type V4BandVisibility = { near: boolean; middle: boolean; reference: boolean; reference8: boolean; referenceEwma: boolean };
const V4_DEFAULT_BANDS: V4BandVisibility = { near: true, middle: false, reference: false, reference8: false, referenceEwma: false };
const V4_DEFAULT_LAYERS: V4LayerVisibility = { actual: true, seasonal: true, near: true, middle: false, reference: false, reference8: false, referenceEwma: false };
const V4_HIDDEN_LAYERS: V4LayerVisibility = { actual: false, seasonal: false, near: false, middle: false, reference: false, reference8: false, referenceEwma: false };
const V4_LINE_CONFIG = [
  { key: "actual_raw", layer: "actual", label: "V4 Actual", color: "#2563eb", dash: "none" },
  { key: "seasonal_base", layer: "seasonal", label: "Seasonal Base", color: "#0f766e", dash: "2 5" },
  { key: "near_expected", layer: "near", label: "Near Expected", color: "#9333ea", dash: "8 3" },
  { key: "middle_expected", layer: "middle", label: "Middle Expected", color: "#d97706", dash: "5 4" },
  { key: "reference_expected", layer: "reference", label: "Reference 24h", color: "#334155", dash: "2 3" },
  { key: "reference8_expected", layer: "reference8", label: "Reference 8h", color: "#0e7490", dash: "7 3" },
  { key: "reference_ewma_expected", layer: "referenceEwma", label: "Reference EWMA 4h", color: "#be123c", dash: "3 3" },
] as const;

type DcnSeries = {
  series_id: string | null;
  itemid: string | null;
  label: string;
  enabled: boolean;
  status: string;
  reason?: string | null;
  display_mode?: string;
  points: DcnPoint[];
  baseline_points?: BaselinePoint[];
  baseline_status?: string;
  baseline_id?: string | null;
  baseline_reason?: string | null;
  v4_points?: V4Point[];
  v4_status?: string;
  v4_reason?: string | null;
  v4_artifact_id?: string | null;
  v4_matched_points?: number;
  v4_exact_timestamp_matches?: number;
  v4_time_alignment?: string;
  v4_requested_window_start_ms?: number | null;
  v4_requested_window_end_ms?: number | null;
  v4_available_window_start_ms?: number | null;
  v4_available_window_end_ms?: number | null;
  v4_diagnostics?: Record<string, any>;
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

function fmtV4(value: unknown): string {
  const number = Number(value);
  return Number.isFinite(number) ? number.toFixed(2) : "—";
}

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

/** Split rendered lines at real collection gaps; never draw an invented bridge. */
function splitTimedSegments<T extends { timestamp_ms: number }>(points: T[]): T[][] {
  const ordered = [...points].sort((a, b) => a.timestamp_ms - b.timestamp_ms);
  if (!ordered.length) return [];
  const intervals = ordered.slice(1)
    .map((point, index) => point.timestamp_ms - ordered[index].timestamp_ms)
    .filter((interval) => Number.isFinite(interval) && interval > 0)
    .sort((a, b) => a - b);
  const typicalInterval = intervals.length
    ? intervals[Math.floor((intervals.length - 1) / 2)]
    : null;
  const maxContinuousGap = typicalInterval === null ? null : typicalInterval * 2.5;
  const segments: T[][] = [];
  let current: T[] = [];
  for (const point of ordered) {
    const previous = current[current.length - 1];
    if (previous && maxContinuousGap !== null
      && point.timestamp_ms - previous.timestamp_ms > maxContinuousGap) {
      if (current.length) segments.push(current);
      current = [];
    }
    current.push(point);
  }
  if (current.length) segments.push(current);
  return segments;
}

function Chart({
  series,
  bands = { outer: false, inner: false, median: false },
  thresholds = { abovePercent: null, belowPercent: null },
  v4Layers = V4_HIDDEN_LAYERS,
  v4Bands = V4_DEFAULT_BANDS,
  hideRawActual = false,
  showExperimentalMarkers = false,
}: {
  series: DcnSeries[];
  bands?: BandVisibility;
  thresholds?: BaselineThresholds;
  v4Layers?: V4LayerVisibility;
  v4Bands?: V4BandVisibility;
  hideRawActual?: boolean;
  showExperimentalMarkers?: boolean;
}) {
  const thresholdsEnabled = thresholds.abovePercent !== null || thresholds.belowPercent !== null;
  const baselineVisible = bands.outer || bands.inner || bands.median || thresholdsEnabled;
  const v4Visible = Object.values(v4Layers).some(Boolean);
  const v4BandVisible = Object.values(v4Bands).some(Boolean);
  const visibleV4Lines = V4_LINE_CONFIG.filter((line) => v4Layers[line.layer]);
  const visibleV4Bands = (["near", "middle", "reference", "reference8", "referenceEwma"] as const).filter((path) => v4Bands[path]);
  const v4BandDataPath = (path: typeof visibleV4Bands[number]) => path === "referenceEwma" ? "reference_ewma" : path;
  const safeSeries = series.map((item) => ({
    ...item,
    points: item.points.filter((point) => Number.isFinite(point.timestamp_ms) && Number.isFinite(point.value)),
    baseline_points: (item.baseline_points || []).filter((point) => Number.isFinite(point.timestamp_ms) && Number.isFinite(point.value)),
    v4_points: (item.v4_points || []).filter((point) => Number.isFinite(point.timestamp_ms)),
  }));
  const makeThresholdPoints = (item: DcnSeries, percentage: number | null, direction: "above" | "below") => {
    if (percentage === null || !Number.isFinite(percentage)) return [];
    return [...(item.baseline_points || [])]
      .sort((a, b) => a.timestamp_ms - b.timestamp_ms)
      .map((point) => ({
        timestamp_ms: point.timestamp_ms,
        value: point.value + (direction === "above" ? 1 : -1) * Math.abs(point.value) * percentage / 100,
      }))
      .filter((point) => Number.isFinite(point.value));
  };
  const thresholdSeries = safeSeries.map((item) => ({
    key: item.series_id || item.itemid || item.label,
    above: makeThresholdPoints(item, thresholds.abovePercent, "above"),
    below: makeThresholdPoints(item, thresholds.belowPercent, "below"),
  }));
  const drawable = safeSeries.filter((item) =>
    (item.points.length > 0 && (!hideRawActual || (v4Layers.actual && !(item.v4_points || []).some((point) => point.actual_raw != null && Number.isFinite(Number(point.actual_raw)))))) ||
    (baselineVisible && (item.baseline_points?.length || 0) > 0) ||
    ((v4Visible || v4BandVisible) && (item.v4_points || []).some((point) =>
      (v4Visible && visibleV4Lines.some((line) => Number.isFinite(point[line.key]))) ||
      (v4BandVisible && visibleV4Bands.some((path) => {
        const row = point as V4Point & Record<string, unknown>;
        return ["inner_lower", "inner_upper", "warning_lower", "warning_upper", "critical_lower", "critical_upper"]
          .some((suffix) => {
            const value = row[v4BandDataPath(path) + "_" + suffix];
            return value !== null && value !== undefined && Number.isFinite(Number(value));
          });
      }))
    ))
  );
  if (!drawable.length) {
    const reasons = [...new Set(series.map((item) => item.reason || item.baseline_reason).filter(Boolean))];
    return (
      <div className="dcn-empty-chart">
        <div>
          <strong>No live samples, enabled Formula V4 lines or available Baseline bands in this window</strong>
          <div>{reasons[0] || "The source is registered, but neither live samples nor a usable active Baseline slot is available."}</div>
        </div>
      </div>
    );
  }

  const all = drawable.flatMap((item) => [
    ...((!hideRawActual || (v4Layers.actual && !(item.v4_points || []).some((point) => point.actual_raw != null && Number.isFinite(Number(point.actual_raw))))) ? item.points : []),
    ...(baselineVisible ? item.baseline_points || [] : []),
    ...((v4Visible || v4BandVisible || (baselineVisible && !(item.baseline_points || []).length)) ? item.v4_points || [] : []),
  ]);
  if (!all.length) {
    return (
      <div className="dcn-empty-chart">
        <div>
          <strong>No finite samples are available to plot</strong>
          <div>All received points were empty or contained invalid numeric values.</div>
        </div>
      </div>
    );
  }
  const timeRange = all.reduce(
    (range, point) => ({
      min: Math.min(range.min, point.timestamp_ms),
      max: Math.max(range.max, point.timestamp_ms),
    }),
    { min: Number.POSITIVE_INFINITY, max: Number.NEGATIVE_INFINITY },
  );
  const minTime = timeRange.min;
  const maxTime = timeRange.max;
  const plottedValues = [
    ...drawable.flatMap((item) => [
      ...((!hideRawActual || (v4Layers.actual && !(item.v4_points || []).some((point) => point.actual_raw != null && Number.isFinite(Number(point.actual_raw))))) ? item.points.map((point) => point.value) : []),
      ...(bands.median ? (item.baseline_points || []).map((point) => point.value) : []),
      ...(bands.outer ? (item.baseline_points || []).flatMap((point) => [
        ...(Number.isFinite(point.low_value) ? [Number(point.low_value)] : []),
        ...(Number.isFinite(point.high_value) ? [Number(point.high_value)] : []),
      ]) : []),
      ...(bands.inner ? (item.baseline_points || []).flatMap((point) => [
        ...(Number.isFinite(point.inner_low_value) ? [Number(point.inner_low_value)] : []),
        ...(Number.isFinite(point.inner_high_value) ? [Number(point.inner_high_value)] : []),
      ]) : []),
      ...(v4Visible ? (item.v4_points || []).flatMap((point) =>
        visibleV4Lines.flatMap((line) => Number.isFinite(point[line.key]) ? [Number(point[line.key])] : [])
      ) : []),
      ...(v4BandVisible ? (item.v4_points || []).flatMap((point) => {
        const row = point as V4Point & Record<string, unknown>;
        return visibleV4Bands.flatMap((path) =>
          ["inner_lower", "inner_upper", "warning_lower", "warning_upper", "critical_lower", "critical_upper"]
            .map((suffix) => row[v4BandDataPath(path) + "_" + suffix])
            .filter((value) => value !== null && value !== undefined && Number.isFinite(Number(value)))
            .map(Number)
        );
      }) : []),
      ...(baselineVisible && !(item.baseline_points || []).length ? (item.v4_points || []).flatMap((point) => [
        ...(bands.median && Number.isFinite(point.seasonal_base) ? [Number(point.seasonal_base)] : []),
        ...(bands.outer ? [point.seasonal_outer_low, point.seasonal_outer_high].filter(Number.isFinite).map(Number) : []),
        ...(bands.inner ? [point.seasonal_inner_low, point.seasonal_inner_high].filter(Number.isFinite).map(Number) : []),
      ]) : []),
    ]),
    ...thresholdSeries.flatMap((line) => [
      ...line.above.map((point) => point.value),
      ...line.below.map((point) => point.value),
    ]),
  ];
  if (!plottedValues.length) {
    return (
      <div className="dcn-empty-chart">
        <div>
          <strong>No visible values are available to plot</strong>
          <div>Enable an available V4 / Baseline layer or wait for finite live samples.</div>
        </div>
      </div>
    );
  }
  const valueRange = plottedValues.reduce(
    (range, value) => ({
      min: Math.min(range.min, value),
      max: Math.max(range.max, value),
    }),
    { min: Number.POSITIVE_INFINITY, max: Number.NEGATIVE_INFINITY },
  );
  const rawMin = valueRange.min;
  const rawMax = valueRange.max;
  const span = rawMax - rawMin;
  const pad = span > 0 ? span * 0.08 : Math.max(Math.abs(rawMax) * 0.08, 1);
  const minValue = rawMin - pad;
  const maxValue = rawMax + pad;
  const yTicks = Array.from({ length: 5 }, (_, index) => minValue + ((maxValue - minValue) * index) / 4);
  const widestYAxisLabel = Math.max(...yTicks.map((value) => numberLabel(value).length));
  const left = Math.max(76, Math.min(126, 16 + widestYAxisLabel * 7.1));
  const top = 20;
  const width = 932 - left;
  const height = 240;
  const xAt = (timestamp: number) =>
    left + (maxTime === minTime ? width : ((timestamp - minTime) / (maxTime - minTime)) * width);
  const yAt = (value: number) => top + height - ((value - minValue) / (maxValue - minValue)) * height;
  const xTicks = [minTime, minTime + (maxTime - minTime) / 2, maxTime];

  const bandPath = (points: BaselinePoint[], lowKey: "low_value" | "inner_low_value", highKey: "high_value" | "inner_high_value") => {
    const ordered = [...points].sort((a, b) => a.timestamp_ms - b.timestamp_ms);
    // Keep invalid/missing quantiles as breaks instead of silently joining
    // separated valid points into a misleading continuous filled envelope.
    const segments: BaselinePoint[][] = [];
    let current: BaselinePoint[] = [];
    const positiveIntervals = ordered.slice(1).map((point, index) => point.timestamp_ms - ordered[index].timestamp_ms)
      .filter((interval) => Number.isFinite(interval) && interval > 0)
      .sort((a, b) => a - b);
    // Use the lower median for even-sized samples so occasional long gaps
    // do not inflate the inferred normal cadence and get bridged by the fill.
    const typicalInterval = positiveIntervals.length
      ? positiveIntervals[Math.floor((positiveIntervals.length - 1) / 2)]
      : null;
    const maxContinuousGap = typicalInterval !== null ? typicalInterval * 2.5 : null;
    for (const point of ordered) {
      const low = point[lowKey];
      const high = point[highKey];
      const valid = Number.isFinite(low) && Number.isFinite(high) && Number(low) <= Number(high);
      const previous = current[current.length - 1];
      const hasLargeGap = previous && maxContinuousGap !== null
        && point.timestamp_ms - previous.timestamp_ms > maxContinuousGap;
      if (!valid || hasLargeGap) {
        if (current.length >= 2) segments.push(current);
        current = [];
      }
      if (valid) current.push(point);
    }
    if (current.length >= 2) segments.push(current);
    return segments.map((segment) => {
      const lower = segment.map((point) => `L${xAt(point.timestamp_ms).toFixed(2)},${yAt(Number(point[lowKey])).toFixed(2)}`);
      const upper = [...segment].reverse().map((point) => `L${xAt(point.timestamp_ms).toFixed(2)},${yAt(Number(point[highKey])).toFixed(2)}`);
      return `M${xAt(segment[0].timestamp_ms).toFixed(2)},${yAt(Number(segment[0][lowKey])).toFixed(2)} ${lower.slice(1).join(" ")} ${upper.join(" ")} Z`;
    }).join(" ");
  };

  const linePath = (points: Array<{ timestamp_ms: number; value: number }>) =>
    [...points].sort((a, b) => a.timestamp_ms - b.timestamp_ms)
      .map((point, pointIndex) =>
        (pointIndex === 0 ? "M" : "L") + xAt(point.timestamp_ms).toFixed(2) + "," + yAt(point.value).toFixed(2)
      ).join(" ");
  const segmentedLinePath = (points: Array<{ timestamp_ms: number; value: number }>) =>
    splitTimedSegments(points).filter((segment) => segment.length > 1).map(linePath).join(" ");

  return (
    <svg className="dcn-chart" viewBox="0 0 960 320" role="img" aria-label="Live raw telemetry with Formula V4 expected lines, seasonal spread and calibrated uncertainty bands">
      {yTicks.map((value, index) => {
        const y = yAt(value);
        return (
          <g key={index}>
            <line className="dcn-chart-grid" x1={left} x2={left + width} y1={y} y2={y} />
            <text className="dcn-chart-axis" x={left - 8} y={y + 3} textAnchor="end">{numberLabel(value)}</text>
          </g>
        );
      })}
      <line className="dcn-chart-grid" x1={left} x2={left + width} y1={top + height} y2={top + height} />
      {xTicks.map((value, index) => (
        <text className="dcn-chart-axis" key={index} x={xAt(value)} y={top + height + 27} textAnchor={index === 0 ? "start" : index === 2 ? "end" : "middle"}>
          {timeLabel(value)}
        </text>
      ))}
      {drawable.map((item, index) => {
        const hasLegacyPoints = (item.baseline_points || []).length > 0;
        const points: BaselinePoint[] = hasLegacyPoints ? (item.baseline_points || []) : (item.v4_points || [])
          .filter((point) => Number.isFinite(point.seasonal_base))
          .map((point) => ({ timestamp_ms: point.timestamp_ms, value: Number(point.seasonal_base), low_value: point.seasonal_outer_low, high_value: point.seasonal_outer_high, inner_low_value: point.seasonal_inner_low, inner_high_value: point.seasonal_inner_high, slot_timestamp_ms: point.timestamp_ms, slot_offset_ms: 0 }));
        if (!points.length) return null;
        const key = item.series_id || item.itemid || item.label;
        const outerPath = bands.outer ? bandPath(points, "low_value", "high_value") : "";
        const innerPath = bands.inner ? bandPath(points, "inner_low_value", "inner_high_value") : "";
        const centerLabel = hasLegacyPoints ? "Active Baseline median" : "V4 Seasonal center";
        const spreadLabel = hasLegacyPoints ? "Baseline quantile band" : "MAD-derived seasonal spread (normal approximation)";
        return (
          <g key={key + "-baseline-" + index}>
            {outerPath && <path d={outerPath} fill="#60a5fa" fillOpacity="0.18" stroke="none"><title>{spreadLabel} · outer P10–P90 approximation</title></path>}
            {innerPath && <path d={innerPath} fill="#0d9488" fillOpacity="0.24" stroke="none"><title>{spreadLabel} · inner P25–P75 approximation</title></path>}
            {bands.median && <path d={segmentedLinePath(points)} fill="none" stroke={hasLegacyPoints ? "#c026d3" : "#0f766e"} strokeWidth="2.7" strokeDasharray={hasLegacyPoints ? "7 4" : "none"} strokeLinecap="round" strokeLinejoin="round" opacity="0.98">
              <title>{centerLabel} · {hasLegacyPoints ? (item.baseline_id || "active version") : (item.v4_artifact_id || "artifact profile")} · {points.length} points</title>
            </path>}
          </g>
        );
      })}
      {v4BandVisible && drawable.map((item, index) => {
        const v4Points = item.v4_points || [];
        if (!v4Points.length) return null;
        const key = item.series_id || item.itemid || item.label;
        const configs = [
          { path: "near", visibility: "near", color: "#9333ea", label: "Near" },
          { path: "middle", visibility: "middle", color: "#d97706", label: "Middle" },
          { path: "reference", visibility: "reference", color: "#334155", label: "Reference 24h" },
          { path: "reference8", visibility: "reference8", color: "#0e7490", label: "Reference 8h" },
          { path: "reference_ewma", visibility: "referenceEwma", color: "#be123c", label: "Reference EWMA 4h" },
        ] as const;
        return (
          <g key={key + "-v4-calibrated-bands-" + index}>
            {configs.filter((config) => v4Bands[config.visibility]).map((config) => {
              const points: BaselinePoint[] = v4Points.map((point) => {
                const row = point as V4Point & Record<string, unknown>;
                return {
                  timestamp_ms: point.timestamp_ms,
                  value: Number(point[config.path + "_expected" as keyof V4Point] ?? 0),
                  low_value: row[config.path + "_warning_lower"] as number | null,
                  high_value: row[config.path + "_warning_upper"] as number | null,
                  inner_low_value: row[config.path + "_inner_lower"] as number | null,
                  inner_high_value: row[config.path + "_inner_upper"] as number | null,
                  slot_timestamp_ms: point.timestamp_ms,
                  slot_offset_ms: 0,
                };
              });
              const warning = bandPath(points, "low_value", "high_value");
              const inner = bandPath(points, "inner_low_value", "inner_high_value");
              const criticalLower = v4Points
                .filter((point) => {
                  const value = (point as any)[config.path + "_critical_lower"];
                  return value !== null && value !== undefined && Number.isFinite(Number(value));
                })
                .map((point) => ({ timestamp_ms: point.timestamp_ms, value: Number((point as any)[config.path + "_critical_lower"]) }));
              const criticalUpper = v4Points
                .filter((point) => {
                  const value = (point as any)[config.path + "_critical_upper"];
                  return value !== null && value !== undefined && Number.isFinite(Number(value));
                })
                .map((point) => ({ timestamp_ms: point.timestamp_ms, value: Number((point as any)[config.path + "_critical_upper"]) }));
              return (
                <g key={config.path}>
                  {warning && <path d={warning} fill={config.color} fillOpacity="0.10" stroke="none"><title>{config.label} empirical warning envelope · 5th–95th percentiles of matured causal errors</title></path>}
                  {inner && <path d={inner} fill={config.color} fillOpacity="0.19" stroke="none"><title>{config.label} inner descriptive range · 25th–75th percentiles of matured causal errors</title></path>}
                  {criticalLower.length > 1 && <path d={segmentedLinePath(criticalLower)} fill="none" stroke={config.color} strokeWidth="1.1" strokeDasharray="2 4" opacity="0.82"><title>{config.label} critical lower empirical bound · 1st percentile</title></path>}
                  {criticalUpper.length > 1 && <path d={segmentedLinePath(criticalUpper)} fill="none" stroke={config.color} strokeWidth="1.1" strokeDasharray="2 4" opacity="0.82"><title>{config.label} critical upper empirical bound · 99th percentile</title></path>}
                </g>
              );
            })}
          </g>
        );
      })}
      {v4Visible && drawable.map((item, index) => {
        const v4Points = item.v4_points || [];
        if (!v4Points.length) return null;
        const key = item.series_id || item.itemid || item.label;
        return (
          <g key={key + "-formula-v4-" + index}>
            {visibleV4Lines.map((line) => {
              const points = v4Points
                .filter((point) => Number.isFinite(point[line.key]))
                .map((point) => ({ timestamp_ms: point.timestamp_ms, value: Number(point[line.key]), source: point }));
              if (!points.length) return null;
              const segments = splitTimedSegments(points);
              return (
                <g key={line.key}>
                  {segments.filter((segment) => segment.length > 1).map((segment, segmentIndex) => (
                    <path key={line.key + "-segment-" + segmentIndex} d={linePath(segment)} fill="none" stroke={line.color} strokeWidth="2.2" strokeDasharray={line.dash} strokeLinecap="round" strokeLinejoin="round">
                      <title>Formula V4 · {line.label} · {segment.length} contiguous causal points · artifact {item.v4_artifact_id || "not identified"}</title>
                    </path>
                  ))}
                  {points.map((point) => {
                    const source = point.source;
                    const pathName = line.layer === "middle" ? "middle" : line.layer === "reference" ? "reference" : line.layer === "reference8" ? "reference8" : line.layer === "referenceEwma" ? "reference_ewma" : "near";
                    const errorValue = source[pathName + "_error" as keyof V4Point];
                    const biasValue = source[pathName + "_bias" as keyof V4Point];
                    const sigmaValue = source[pathName + "_sigma" as keyof V4Point];
                    const zValue = source[pathName + "_z" as keyof V4Point];
                    const essValue = source[pathName + "_effective_sample_size" as keyof V4Point];
                    const calibrationStatus = source[pathName + "_calibration_status" as keyof V4Point];
                    const seasonalDetails = line.layer === "actual"
                      ? ` · Exact raw value ${source.actual_raw_exact ?? String(source.actual_raw ?? "—")}`
                      : line.layer === "seasonal"
                        ? ` · Seasonal MAD σ ${source.seasonal_sigma_mad == null ? "—" : numberLabel(source.seasonal_sigma_mad)} · Slot support ${source.seasonal_slot_count ?? "—"} · Neighbor references ${source.seasonal_neighbor_count ?? "—"}`
                        : ` · Error ${errorValue == null ? "—" : numberLabel(Number(errorValue))} · Bias ${biasValue == null ? "—" : numberLabel(Number(biasValue))} · Sigma ${sigmaValue == null ? "—" : numberLabel(Number(sigmaValue))} · Z ${zValue == null ? "—" : Number(zValue).toFixed(3)} · ESS ${essValue == null ? "—" : numberLabel(Number(essValue))} · Calibration ${calibrationStatus || "WARMUP"}`;
                    return <circle key={line.key + "-" + point.timestamp_ms} cx={xAt(point.timestamp_ms)} cy={yAt(point.value)} r="2.5" fill={line.color} fillOpacity="0.62" stroke="#fff" strokeWidth="0.6">
                      <title>{line.label} · {line.layer === "actual" ? (source.actual_raw_exact ?? String(source.actual_raw ?? "—")) : numberLabel(point.value)} · Source {timeLabel(source.source_timestamp_ms || point.timestamp_ms)} IRAN · Received {source.receive_timestamp_utc || "—"} · Source age {source.source_lag_seconds == null ? "—" : Number(source.source_lag_seconds).toFixed(1) + "s"} · Transform {source.transform || "none"} · Seasonal source {source.seasonal_source || "CAUSAL_REPLAY"}{seasonalDetails} · Quality {source.quality || "unknown"} · Model {source.status || "WARMUP"}</title>
                    </circle>;
                  })}
                </g>
              );
            })}
          </g>
        );
      })}
      {showExperimentalMarkers && v4Visible && drawable.map((item, index) => {
        const key = item.series_id || item.itemid || item.label;
        return <g key={key + "-v4-experimental-events-" + index}>
          {(item.v4_points || []).filter((point) => point.detector_event && Number.isFinite(point.actual_raw)).map((point) => (
            <circle key={"detector-" + point.timestamp_ms} cx={xAt(point.timestamp_ms)} cy={yAt(Number(point.actual_raw))}
              r="5" fill="#ea580c" fillOpacity="0.9" stroke="#fff" strokeWidth="1.5">
              <title>Experimental V4 marker · {Array.isArray(point.detector_reason_codes) ? point.detector_reason_codes.join(", ") : "detector event"} · {timeLabel(point.timestamp_ms)} · NOT AN OPERATIONAL ALARM</title>
            </circle>
          ))}
        </g>;
      })}
      {(!hideRawActual || v4Layers.actual) && drawable.map((item, index) => {
        const hasV4Actual = hideRawActual && (item.v4_points || []).some((point) => point.actual_raw != null && Number.isFinite(Number(point.actual_raw)));
        if (hasV4Actual) return null;
        const points = item.points;
        if (!points.length) return null;
        const v4ByTimestamp = new Map((item.v4_points || []).map((point) => [point.timestamp_ms, point]));
        const color = LINE_COLORS[index % LINE_COLORS.length];
        return (
          <g key={(item.series_id || item.itemid || item.label) + "-live-" + index}>
            {splitTimedSegments(points).filter((segment) => segment.length > 1).map((segment, segmentIndex) => (
              <path key={"live-segment-" + segmentIndex} className="dcn-chart-line"
                d={linePath(segment)} stroke={color} strokeWidth="2.1" fill="none">
                <title>{item.label}: {segment.length} contiguous live points</title>
              </path>
            ))}
            {points.map((point) => {
              const v4 = v4ByTimestamp.get(point.timestamp_ms);
              return <circle key={"actual-" + point.timestamp_ms} cx={xAt(point.timestamp_ms)} cy={yAt(point.value)}
                r="1.75" fill={color} fillOpacity="0.78" stroke="#fff" strokeWidth="0.45">
                <title>ACTUAL RAW · {item.label} · {numberLabel(point.value)} · Source {v4 ? timeLabel(v4.source_timestamp_ms || point.timestamp_ms) + " IRAN" : timeLabel(point.timestamp_ms) + " IRAN"} · Received {v4?.receive_timestamp_utc || "—"} · Lag {v4?.source_lag_seconds == null ? "—" : Number(v4.source_lag_seconds).toFixed(1) + "s"} · Quality {v4?.quality || point.grid_status || "unknown"} · V4 {v4?.status || "not matched"}</title>
              </circle>;
            })}
          </g>
        );
      })}
      {thresholdsEnabled && thresholdSeries.map((line, index) => {
        const abovePath = line.above.length ? segmentedLinePath(line.above) : "";
        const belowPath = line.below.length ? segmentedLinePath(line.below) : "";
        const lastAbove = line.above[line.above.length - 1];
        const lastBelow = line.below[line.below.length - 1];
        const key = String(line.key || index);
        return (
          <g key={key + "-baseline-thresholds"}>
            {abovePath && (
              <>
                <path d={abovePath} fill="none" stroke="#f97316" strokeWidth="6" opacity="0.15" strokeLinecap="round" />
                <path d={abovePath} fill="none" stroke="#ea580c" strokeWidth="2.8" strokeDasharray="10 4 2 4" strokeLinecap="round" strokeLinejoin="round">
                  <title>Upper Baseline threshold · +{percentLabel(thresholds.abovePercent!)} · Baseline median plus {percentLabel(thresholds.abovePercent!)}</title>
                </path>
                {lastAbove && <circle cx={xAt(lastAbove.timestamp_ms)} cy={yAt(lastAbove.value)} r="3.6" fill="#ea580c" stroke="#fff" strokeWidth="1.5"><title>Upper threshold · {numberLabel(lastAbove.value)}</title></circle>}
                {lastAbove && <text className="dcn-chart-threshold-label dcn-chart-threshold-upper" x={xAt(lastAbove.timestamp_ms) - 7} y={yAt(lastAbove.value) - 8} textAnchor="end">+{percentLabel(thresholds.abovePercent!)}</text>}
              </>
            )}
            {belowPath && (
              <>
                <path d={belowPath} fill="none" stroke="#0891b2" strokeWidth="6" opacity="0.15" strokeLinecap="round" />
                <path d={belowPath} fill="none" stroke="#0e7490" strokeWidth="2.8" strokeDasharray="4 4" strokeLinecap="round" strokeLinejoin="round">
                  <title>Lower Baseline threshold · −{percentLabel(thresholds.belowPercent!)} · Baseline median minus {percentLabel(thresholds.belowPercent!)}</title>
                </path>
                {lastBelow && <circle cx={xAt(lastBelow.timestamp_ms)} cy={yAt(lastBelow.value)} r="3.6" fill="#0e7490" stroke="#fff" strokeWidth="1.5"><title>Lower threshold · {numberLabel(lastBelow.value)}</title></circle>}
                {lastBelow && <text className="dcn-chart-threshold-label dcn-chart-threshold-lower" x={xAt(lastBelow.timestamp_ms) - 7} y={yAt(lastBelow.value) + 14} textAnchor="end">−{percentLabel(thresholds.belowPercent!)}</text>}
              </>
            )}
          </g>
        );
      })}
    </svg>
  );
}

function statusText(series: DcnSeries): string {
  if (series.status === "ready") return "data available";
  if (series.status === "no_data") return "waiting for data";
  if (series.status === "unregistered") return "not registered";
  if (series.status === "disabled") return "disabled";
  return series.status.replace(/_/g, " ");
}


type V4DiagnosticLine = {
  key: string;
  label: string;
  color: string;
  points: Array<{ timestamp_ms: number; value: number }>;
};

function V4DiagnosticChart({ title, lines, zeroLine = false, note }: {
  title: string;
  lines: V4DiagnosticLine[];
  zeroLine?: boolean;
  note: string;
}) {
  const available = lines.filter((line) => line.points.length > 0);
  const all = available.flatMap((line) => line.points);
  if (!all.length) {
    return <section style={{ border: "1px solid var(--line)", borderRadius: 10, padding: 12, minWidth: 0 }}>
      <strong>{title}</strong><p className="dcn-source-note">No calibrated values are available yet. The chart will populate when the corresponding model path is ready.</p>
    </section>;
  }
  const minTime = Math.min(...all.map((point) => point.timestamp_ms));
  const maxTime = Math.max(...all.map((point) => point.timestamp_ms));
  const values = all.map((point) => point.value);
  if (zeroLine) values.push(0);
  const low = Math.min(...values);
  const high = Math.max(...values);
  const padding = high > low ? (high - low) * 0.12 : Math.max(Math.abs(high) * 0.12, 1);
  const minValue = low - padding;
  const maxValue = high + padding;
  const left = 54, right = 12, top = 14, bottom = 26, width = 560, height = 150;
  const xAt = (time: number) => left + (maxTime === minTime ? (width - left - right) / 2 : (time - minTime) / (maxTime - minTime) * (width - left - right));
  const yAt = (value: number) => top + (maxValue - value) / (maxValue - minValue) * (height - top - bottom);
  return <section style={{ border: "1px solid var(--line)", borderRadius: 10, padding: 12, minWidth: 0 }}>
    <div style={{ display: "flex", justifyContent: "space-between", gap: 8, flexWrap: "wrap", alignItems: "baseline" }}>
      <strong>{title}</strong><small style={{ color: "var(--muted)" }}>{note}</small>
    </div>
    <svg viewBox="0 0 560 150" role="img" aria-label={title} style={{ display: "block", width: "100%", height: "auto", marginTop: 8 }}>
      {[0, 1, 2, 3].map((index) => {
        const value = minValue + (maxValue - minValue) * index / 3;
        return <g key={index}>
          <line x1={left} x2={width - right} y1={yAt(value)} y2={yAt(value)} stroke="var(--line)" strokeDasharray="3 4" />
          <text x={left - 7} y={yAt(value) + 3} textAnchor="end" fill="var(--muted)" fontSize="9">{numberLabel(value)}</text>
        </g>;
      })}
      {zeroLine && minValue <= 0 && maxValue >= 0 && <line x1={left} x2={width - right} y1={yAt(0)} y2={yAt(0)} stroke="var(--muted)" strokeWidth="1.2" />}
      {available.map((line) => {
        const path = splitTimedSegments(line.points).filter((segment) => segment.length > 1)
          .map((segment) => segment.map((point, index) => (index ? "L" : "M") + xAt(point.timestamp_ms).toFixed(2) + "," + yAt(point.value).toFixed(2)).join(" "))
          .join(" ");
        return <path key={line.key} d={path} fill="none" stroke={line.color} strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" />;
      })}
      <text x={left} y={height - 5} fill="var(--muted)" fontSize="9">{timeLabel(minTime)}</text>
      <text x={width - right} y={height - 5} textAnchor="end" fill="var(--muted)" fontSize="9">{timeLabel(maxTime)}</text>
    </svg>
    <div style={{ display: "flex", gap: 12, flexWrap: "wrap", fontSize: 10, color: "var(--muted)" }}>
      {available.map((line) => <span key={line.key}><i style={{ display: "inline-block", width: 14, height: 3, background: line.color, verticalAlign: "middle", marginRight: 5 }} />{line.label}</span>)}
    </div>
  </section>;
}

function V4ForecastPreview({ points }: { points: V4Point[] }) {
  const latest = [...points].reverse().find((point) =>
    point.actual_raw != null && Number.isFinite(Number(point.actual_raw)) && [1, 3, 5].some((lead) =>
      Number.isFinite((point as any)["forecast_persistence_" + lead]) &&
      Number.isFinite((point as any)["forecast_reversion_" + lead])
    )
  );
  if (!latest) return null;
  const leads = [1, 3, 5];
  const rows = leads.map((lead) => ({
    lead,
    persistence: Number((latest as any)["forecast_persistence_" + lead]),
    reversion: Number((latest as any)["forecast_reversion_" + lead]),
  }));
  const current = Number(latest.actual_raw);
  const values = [current, ...rows.flatMap((row) => [row.persistence, row.reversion])];
  const low = Math.min(...values), high = Math.max(...values);
  const padding = high > low ? (high - low) * 0.18 : Math.max(Math.abs(high) * 0.02, 1);
  const minValue = low - padding, maxValue = high + padding;
  const xAt = (step: number) => 38 + step / 5 * 390;
  const yAt = (value: number) => 100 - (value - minValue) / (maxValue - minValue) * 78;
  const persistencePath = [0, ...rows.map((row) => row.lead)].map((step, index) => {
    const value = index === 0 ? current : rows[index - 1].persistence;
    return (index ? "L" : "M") + xAt(step) + "," + yAt(value);
  }).join(" ");
  const reversionPath = [0, ...rows.map((row) => row.lead)].map((step, index) => {
    const value = index === 0 ? current : rows[index - 1].reversion;
    return (index ? "L" : "M") + xAt(step) + "," + yAt(value);
  }).join(" ");
  return <section style={{ border: "1px solid var(--line)", borderRadius: 10, padding: 12, marginTop: 10 }}>
    <div style={{ display: "flex", justifyContent: "space-between", gap: 8, flexWrap: "wrap" }}>
      <strong>Short-horizon forecast candidates</strong>
      <small style={{ color: "var(--muted)" }}>Review only · {latest.forecast_status || "CANDIDATE_NOT_VALIDATED"}</small>
    </div>
    <svg viewBox="0 0 450 122" role="img" aria-label="Persistence and reversion forecast candidates" style={{ display: "block", width: "100%", height: "auto", marginTop: 8 }}>
      <line x1="38" x2="428" y1="100" y2="100" stroke="var(--line)" />
      <path d={persistencePath} fill="none" stroke="#2563eb" strokeWidth="2.4" strokeDasharray="6 3" />
      <path d={reversionPath} fill="none" stroke="#d97706" strokeWidth="2.4" />
      <circle cx={xAt(0)} cy={yAt(current)} r="3.5" fill="#0f766e" />
      {[0, 1, 3, 5].map((step) => <g key={step}>
        <line x1={xAt(step)} x2={xAt(step)} y1="100" y2="104" stroke="var(--muted)" />
        <text x={xAt(step)} y="117" textAnchor="middle" fill="var(--muted)" fontSize="9">{step === 0 ? "Now" : String(step * 2) + "m"}</text>
      </g>)}
    </svg>
    <div style={{ display: "flex", gap: 14, flexWrap: "wrap", fontSize: 10, color: "var(--muted)" }}>
      <span><i style={{ display: "inline-block", width: 14, height: 3, background: "#2563eb", verticalAlign: "middle", marginRight: 5 }} />Persistence (assumes current value continues)</span>
      <span><i style={{ display: "inline-block", width: 14, height: 3, background: "#d97706", verticalAlign: "middle", marginRight: 5 }} />Reversion (assumes gradual return toward expected)</span>
    </div>
    <small style={{ display: "block", color: "var(--muted)", marginTop: 6 }}>These are comparison scenarios, not a validated prediction or an alert. Leads are 2, 6 and 10 minutes from the latest point.</small>
  </section>;
}

function V4DiagnosticPanels({ series }: { series: DcnSeries }) {
  const points = series.v4_points || [];
  if (!points.length) return null;
  const makeLine = (key: string, label: string, color: string): V4DiagnosticLine => ({
    key, label, color,
    points: points.filter((point) => Number.isFinite((point as any)[key]))
      .map((point) => ({ timestamp_ms: point.timestamp_ms, value: Number((point as any)[key]) })),
  });
  return <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit,minmax(min(100%,360px),1fr))", gap: 10, marginTop: 12 }}>
    <V4DiagnosticChart title="Z-score · deviation in model-scale units" zeroLine
      note="0 = expected center · inspect size and persistence of deviations; not an alarm limit"
      lines={[
        makeLine("near_z", "Near Z", "#9333ea"),
        makeLine("middle_z", "Middle Z", "#d97706"),
        makeLine("reference_z", "Reference 24h Z", "#334155"),
        makeLine("reference8_z", "Reference 8h Z", "#0e7490"),
        makeLine("reference_ewma_z", "Reference EWMA Z", "#be123c"),
      ]} />
    <V4DiagnosticChart title="Residual · actual minus expected" zeroLine
      note="Positive = above expected · negative = below expected · metric unit unverified"
      lines={[
        makeLine("near_error", "Near residual", "#9333ea"),
        makeLine("middle_error", "Middle residual", "#d97706"),
        makeLine("reference_error", "Reference 24h residual", "#334155"),
        makeLine("reference8_error", "Reference 8h residual", "#0e7490"),
        makeLine("reference_ewma_error", "Reference EWMA residual", "#be123c"),
      ]} />
    <div style={{ gridColumn: "1 / -1" }}><V4ForecastPreview points={points} /></div>
  </div>;
}

function PanelCard({ panel, search, v4Layers = V4_HIDDEN_LAYERS, v4Bands = V4_DEFAULT_BANDS, hideRawActual = false, showExperimentalMarkers = false }: { panel: DcnPanel; search: string; v4Layers?: V4LayerVisibility; v4Bands?: V4BandVisibility; hideRawActual?: boolean; showExperimentalMarkers?: boolean }) {
  const visible = panel.series.filter((item) => {
    const q = search.trim().toLowerCase();
    return !q || [item.label, item.series_id, item.itemid].some((value) => String(value || "").toLowerCase().includes(q));
  });
  if (!visible.length) return null;
  const ready = visible.filter((item) => item.status === "ready").length;
  const v4DiagnosticSeries = visible.filter((item) => Boolean(item.v4_status));
  return (
    <section className="dcn-panel-card">
      <div className="dcn-panel-heading">
        <div>
          <h2>{panel.title}</h2>
          <p>GRAFANA PANEL {panel.panel_id} · {panel.viz_type || "TIMESERIES"}</p>
          {hideRawActual && <p className="dcn-source-note">Metric metadata · unit: {visible[0]?.unit || "unknown"} · semantic: {visible[0]?.semantic || "unknown"} · transform: {visible[0]?.transform || "none"}. Unknown means the source definition has not yet been verified; values are shown unchanged.</p>}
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
      ) : <Chart series={visible} bands={hideRawActual ? { outer: v4Layers.seasonal, inner: v4Layers.seasonal, median: false } : { outer: true, inner: true, median: true }} v4Layers={v4Layers} v4Bands={v4Bands} hideRawActual={hideRawActual} showExperimentalMarkers={showExperimentalMarkers} />}
      {visible.map((item) => <V4DiagnosticPanels key={(item.series_id || item.label) + "-diagnostics"} series={item} />)}
      <div className="dcn-legend">
        {visible.map((item, index) => (
          <div className="dcn-legend-item" key={(item.series_id || "unregistered") + "-" + item.itemid + "-" + index} title={item.reason || item.series_id || ""}>
            <i className="dcn-legend-dot" style={{ background: item.status === "ready" ? LINE_COLORS[index % LINE_COLORS.length] : "#94a3b8" }} />
            <span>{item.label}</span>
            <span style={{ color: item.status === "ready" ? "var(--green)" : "var(--muted)" }}>· {statusText(item)}</span>
          </div>
        ))}
        {(["near", "middle", "reference", "reference8", "referenceEwma"] as const).map((path) => {
          const dataPath = path === "referenceEwma" ? "reference_ewma" : path;
          const label = path === "reference8" ? "REFERENCE 8H" : path === "referenceEwma" ? "REFERENCE EWMA" : path.toUpperCase();
          const innerAvailable = visible.some((item) => (item.v4_points || []).some((point) =>
            Number.isFinite((point as any)[dataPath + "_inner_lower"]) &&
            Number.isFinite((point as any)[dataPath + "_inner_upper"])
          ));
          const warningAvailable = visible.some((item) => (item.v4_points || []).some((point) =>
            Number.isFinite((point as any)[dataPath + "_warning_lower"]) &&
            Number.isFinite((point as any)[dataPath + "_warning_upper"])
          ));
          const criticalAvailable = visible.some((item) => (item.v4_points || []).some((point) =>
            Number.isFinite((point as any)[dataPath + "_critical_lower"]) &&
            Number.isFinite((point as any)[dataPath + "_critical_upper"])
          ));
          if (!v4Bands[path]) return null;
          return <div key={"v4-legend-" + path} style={{ display: "contents" }}>
            {warningAvailable && <div className="dcn-legend-item" key={"v4-warning-" + path}><i className={"dcn-legend-dot v4-panel-band-dot-" + path} /><span>V4 {label} · 5–95% WARNING</span></div>}
            {innerAvailable && <div className="dcn-legend-item" key={"v4-inner-" + path}><i className={"dcn-legend-dot v4-panel-inner-dot-" + path} /><span>V4 {label} · 25–75% INNER</span></div>}
            {criticalAvailable && <div className="dcn-legend-item" key={"v4-critical-" + path}><i className={"dcn-legend-dot v4-panel-critical-dot-" + path} /><span>V4 {label} · 1–99% CRITICAL</span></div>}
          </div>;
        })}
      </div>
      {v4DiagnosticSeries.map((item) => {
        const latest = (item.v4_points || []).reduce((best, point) =>
          !best || Number(point.source_timestamp_ms ?? point.timestamp_ms) > Number(best.source_timestamp_ms ?? best.timestamp_ms) ? point : best
        , null as V4Point | null);
        const audit = item.v4_diagnostics?.timestamp_audit || {};
        const missingRanges = Array.isArray(audit.missing_grid_ranges) ? audit.missing_grid_ranges.slice(0, 3) : [];
        const missingModelRanges = Array.isArray(audit.missing_model_grid_ranges) ? audit.missing_model_grid_ranges.slice(0, 3) : [];
        return (
          <div className="v4-live-diagnostics" key={(item.series_id || item.label) + "-v4-diagnostics"}>
            <span className={"v4-live-status v4-live-status-" + String(item.v4_status).toLowerCase()}><i /> FORMULA V4 · {item.v4_status}</span>
            <span>Raw source · new collector SQLite Hot / Cold</span>
            <span>Raw points · {item.points.length.toLocaleString("en-US")} · Model points · {item.v4_diagnostics?.raw_only ? "NOT COMPUTED" : (item.v4_points || []).length.toLocaleString("en-US")}</span>
            <span>Artifact · {item.v4_artifact_id || "Not built / unavailable"}</span>
            <span>Artifact quality · {item.v4_diagnostics?.artifact_quality_status || (item.v4_status === "BASELINE_NOT_BUILT" ? "MISSING" : "CHECKING")}</span>
            <span>Model readiness · {item.v4_diagnostics?.model_readiness || item.v4_status}</span>
            <span>Model refresh · {item.v4_diagnostics?.replay_refresh_status || (item.v4_status === "MODEL_REPLAYING" ? "RUNNING" : "—")}</span>
            {item.v4_diagnostics?.replay_refresh_note && <span>{item.v4_diagnostics.replay_refresh_note}</span>}
            {item.v4_diagnostics?.replay_error && <span>Replay error · {item.v4_diagnostics.replay_error}</span>}
            <span>Data health · {item.v4_diagnostics?.data_health || "UNKNOWN"}</span>
            <span>Latest source sample · {latest ? timeLabel(Number(latest.source_timestamp_ms ?? latest.timestamp_ms)) + " IRAN" : "—"} · Lag {latest?.source_lag_seconds == null ? "—" : fmtV4(latest.source_lag_seconds) + "s"}</span>
            <span>Cadence · {fmtV4(audit.median_interval_seconds)}s · Phase conformity · {audit.phase_conformity_ratio == null ? "—" : fmtV4(Number(audit.phase_conformity_ratio) * 100) + "%" } · Gaps · {fmtV4(audit.gap_count)}</span>
            <span>Storage grid coverage · {audit.storage_grid_coverage_ratio == null ? "—" : fmtV4(Number(audit.storage_grid_coverage_ratio) * 100) + "%"} · Model-usable coverage · {audit.model_usable_coverage_ratio == null ? "—" : fmtV4(Number(audit.model_usable_coverage_ratio) * 100) + "%"}</span>
            <span>Missing stored samples · {fmtV4(audit.missing_grid_points)} · Missing model-usable samples · {fmtV4(audit.missing_model_grid_points)}</span>
            {missingRanges.length > 0 && <span>Missing stored ranges · {missingRanges.map((range: number[]) => timeLabel(Number(range[0])) + " – " + timeLabel(Number(range[1]))).join(" · ")}</span>}
            {missingModelRanges.length > 0 && <span>Unusable model ranges · {missingModelRanges.map((range: number[]) => timeLabel(Number(range[0])) + " – " + timeLabel(Number(range[1]))).join(" · ")}</span>}
            <span>Calibration · {latest?.near_calibration_status || "WARMUP"} · Near Z · {latest?.near_z == null ? "—" : Number(latest.near_z).toFixed(3)} · ESS · {latest?.near_effective_sample_size == null ? "—" : numberLabel(Number(latest.near_effective_sample_size))}</span>
            {item.v4_reason && <span>Model note · {item.v4_reason}</span>}
          </div>
        );
      })}
      {visible.some((item) => item.status !== "ready") && (
        <div className="dcn-panel-alert">
          {visible.filter((item) => item.status !== "ready").length} signal(s) have no plotted samples or need attention. They are still listed above.
        </div>
      )}
    </section>
  );
}

type QueryAnalyticsProps = { panels: DcnPanel[]; search: string; pointLimit: string; v4Layers?: V4LayerVisibility; v4BandDefaults?: V4BandVisibility };

/** One independent live chart per unique collected series; repeated panel references are deduplicated. */
function QueryAnalytics({ panels, search, pointLimit, v4Layers = V4_HIDDEN_LAYERS, v4BandDefaults = V4_DEFAULT_BANDS }: QueryAnalyticsProps) {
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
  const [v4BandVisibilityBySeries, setV4BandVisibilityBySeries] = useState<Record<string, V4BandVisibility>>({});
  const [thresholdInputBySeries, setThresholdInputBySeries] = useState<Record<string, ThresholdInput>>({});
  const activeBaselineCount = new Set(queryCards
    .filter(({ series }) => series.series_id && String(series.baseline_status || "").startsWith("active"))
    .map(({ series }) => series.series_id)).size;
  const v4ArtifactCount = new Set(queryCards
    .filter(({ series }) => series.series_id && series.v4_artifact_id)
    .map(({ series }) => series.series_id)).size;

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
      <div className="query-analytics-summary">
        <div><i className="query-dot query-dot-ready" /><strong>{ready}</strong><span>With data</span></div>
        <div><i className="query-dot query-dot-empty" /><strong>{withNoData}</strong><span>Waiting for data</span></div>
        <div><i className="query-dot query-dot-muted" /><strong>{unavailable}</strong><span>Disabled / Needs attention</span></div>
        <div><i className="query-dot query-dot-baseline" /><strong>{activeBaselineCount}</strong><span>Series with active legacy Baseline</span></div>
        <div><i className="query-dot query-dot-v4" /><strong>{v4ArtifactCount}</strong><span>Series with V4 artifact</span></div>
        <small>Last {pointLimit} points per series · Auto-refresh every 30 seconds</small>
      </div>
      {queryCards.length ? (
        <div className="query-analytics-grid">
          {queryCards.map(({ key, panel, series, queryIndex }) => {
            const ordered = series.points
              .filter((point) => Number.isFinite(point.timestamp_ms) && Number.isFinite(point.value))
              .sort((a, b) => a.timestamp_ms - b.timestamp_ms);
            const latest = ordered.length ? ordered[ordered.length - 1] : null;
            const v4Points = series.v4_points || [];
            const latestV4 = v4Points.length ? v4Points[v4Points.length - 1] : null;
            const v4BandState = v4BandVisibilityBySeries[key] || v4BandDefaults;
            const v4InnerAvailability = {
              near: v4Points.some((point) => Number.isFinite(point.near_inner_lower) && Number.isFinite(point.near_inner_upper)),
              middle: v4Points.some((point) => Number.isFinite(point.middle_inner_lower) && Number.isFinite(point.middle_inner_upper)),
              reference: v4Points.some((point) => Number.isFinite(point.reference_inner_lower) && Number.isFinite(point.reference_inner_upper)),
              reference8: v4Points.some((point) => Number.isFinite(point.reference8_inner_lower) && Number.isFinite(point.reference8_inner_upper)),
              referenceEwma: v4Points.some((point) => Number.isFinite(point.reference_ewma_inner_lower) && Number.isFinite(point.reference_ewma_inner_upper)),
            };
            const v4WarningAvailability = {
              near: v4Points.some((point) => Number.isFinite(point.near_warning_lower) && Number.isFinite(point.near_warning_upper)),
              middle: v4Points.some((point) => Number.isFinite(point.middle_warning_lower) && Number.isFinite(point.middle_warning_upper)),
              reference: v4Points.some((point) => Number.isFinite(point.reference_warning_lower) && Number.isFinite(point.reference_warning_upper)),
              reference8: v4Points.some((point) => Number.isFinite(point.reference8_warning_lower) && Number.isFinite(point.reference8_warning_upper)),
              referenceEwma: v4Points.some((point) => Number.isFinite(point.reference_ewma_warning_lower) && Number.isFinite(point.reference_ewma_warning_upper)),
            };
            const v4CriticalAvailability = {
              near: v4Points.some((point) => Number.isFinite(point.near_critical_lower) && Number.isFinite(point.near_critical_upper)),
              middle: v4Points.some((point) => Number.isFinite(point.middle_critical_lower) && Number.isFinite(point.middle_critical_upper)),
              reference: v4Points.some((point) => Number.isFinite(point.reference_critical_lower) && Number.isFinite(point.reference_critical_upper)),
              reference8: v4Points.some((point) => Number.isFinite(point.reference8_critical_lower) && Number.isFinite(point.reference8_critical_upper)),
              referenceEwma: v4Points.some((point) => Number.isFinite(point.reference_ewma_critical_lower) && Number.isFinite(point.reference_ewma_critical_upper)),
            };
            const v4BandAvailability = {
              near: v4InnerAvailability.near || v4WarningAvailability.near || v4CriticalAvailability.near,
              middle: v4InnerAvailability.middle || v4WarningAvailability.middle || v4CriticalAvailability.middle,
              reference: v4InnerAvailability.reference || v4WarningAvailability.reference || v4CriticalAvailability.reference,
              reference8: v4InnerAvailability.reference8 || v4WarningAvailability.reference8 || v4CriticalAvailability.reference8,
              referenceEwma: v4InnerAvailability.referenceEwma || v4WarningAvailability.referenceEwma || v4CriticalAvailability.referenceEwma,
            };
            const first = ordered.length ? ordered[0] : null;
            const delta = latest && first ? latest.value - first.value : null;
            const status = series.status === "ready" ? "ready" : series.status === "no_data" ? "waiting" : "attention";
            const hasInnerQuantiles = (series.baseline_points || []).some(
              (point) => Number.isFinite(point.inner_low_value) && Number.isFinite(point.inner_high_value),
            );
            const thresholdInput = thresholdInputBySeries[key] || EMPTY_THRESHOLD_INPUT;
            const thresholdValues: BaselineThresholds = {
              abovePercent: parseThresholdPercent(thresholdInput.above),
              belowPercent: parseThresholdPercent(thresholdInput.below),
            };
            const hasThresholdInput = thresholdValues.abovePercent !== null || thresholdValues.belowPercent !== null;
            const hasBaselineMedian = (series.baseline_points || []).some(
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
                  <span className={`query-status query-status-${status}`}>{status === "ready" ? "LIVE DATA" : status === "waiting" ? "NO SAMPLES" : statusText(series).toUpperCase()}</span>
                </div>
                <div className="query-chart-metrics">
                  <div><span>LATEST VALUE</span><strong>{latest ? numberLabel(latest.value) : "—"}</strong></div>
                  <div><span>COLLECTED POINTS</span><strong>{ordered.length.toLocaleString("en-US")}</strong></div>
                  <div><span>CHANGE IN WINDOW</span><strong className={delta === null ? "" : delta > 0 ? "query-positive" : delta < 0 ? "query-negative" : ""}>{delta === null ? "—" : (delta > 0 ? "+" : "") + numberLabel(delta)}</strong></div>
                </div>
                <div className="query-band-controls query-band-controls-card" role="group" aria-label={"Baseline visibility controls for " + series.label}>
                  <span className="query-band-controls-label">
                    {(series.baseline_points || []).length > 0
                      ? "Baseline"
                      : (series.v4_points || []).some((point) => Number.isFinite(point.seasonal_base))
                        ? "V4 Seasonal spread"
                        : "Baseline"}
                  </span>
                  {(["outer", "inner", "median"] as const).map((layer) => {
                    const current = bandVisibilityBySeries[key] || DEFAULT_BANDS;
                    const hasLegacyBaseline = (series.baseline_points || []).length > 0;
                    const hasV4SeasonalProfile = (series.v4_points || []).some((point) => Number.isFinite(point.seasonal_base));
                    const labels = hasLegacyBaseline
                      ? { outer: "P10–P90", inner: "P25–P75", median: "Median" }
                      : hasV4SeasonalProfile
                        ? { outer: "V4 outer · MAD", inner: "V4 inner · MAD", median: "Seasonal" }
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
                {v4Points.length > 0 && (
                  <div className="query-band-controls query-band-controls-card v4-calibrated-band-controls" role="group" aria-label={"Formula V4 empirical band visibility for " + series.label}>
                    <span className="query-band-controls-label">V4 empirical bands</span>
                    {(["near", "middle", "reference", "reference8", "referenceEwma"] as const).map((path) => (
                      <button key={path} type="button" className={v4BandState[path] ? "is-active" : ""}
                        aria-pressed={v4BandState[path]} disabled={!v4BandAvailability[path]}
                        title={v4BandAvailability[path] ? path.toUpperCase() + " empirical bands · Inner " + (v4InnerAvailability[path] ? "ready" : "pending ESS") + " · Warning " + (v4WarningAvailability[path] ? "ready" : "pending ESS") + " · Critical " + (v4CriticalAvailability[path] ? "ready" : "pending ESS") : "Waiting for causal calibration, coverage and ESS"}
                        onClick={() => setV4BandVisibilityBySeries((state) => ({
                          ...state,
                          [key]: { ...(state[key] || V4_DEFAULT_BANDS), [path]: !(state[key] || V4_DEFAULT_BANDS)[path] },
                        }))}>
                        <i className={"query-band-swatch v4-band-swatch-" + path} /> {path === "reference8" ? "REF 8H" : path === "referenceEwma" ? "REF EWMA" : path.toUpperCase()} {v4WarningAvailability[path] ? "BANDS" : v4InnerAvailability[path] ? "INNER" : v4CriticalAvailability[path] ? "CRITICAL" : "WARMUP"}
                      </button>
                    ))}
                    <small className="v4-band-note">Each level has its own effective-sample gate: inner ≥30, warning ≥100, critical ≥1,000 ESS, plus 28-day history and coverage. Review bands are not operational alerts.</small>
                  </div>
                )}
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
                  <small className="query-threshold-help">Enter a percentage; leave a field empty to hide its line. Both limits follow the active Baseline median at every timestamp.</small>
                </div>
                <div className="query-chart-plot">
                  <Chart series={[series]} bands={bandVisibilityBySeries[key] || DEFAULT_BANDS} thresholds={thresholdValues} v4Layers={v4Layers} v4Bands={v4BandState} />
                </div>
                {series.v4_status && (
                  <div className="v4-live-diagnostics">
                    <span className={"v4-live-status v4-live-status-" + String(series.v4_status).toLowerCase()}><i /> FORMULA V4 · {series.v4_status}</span>
                    <span>Artifact · {series.v4_artifact_id || "—"}</span>
                    <span>Model readiness · {series.v4_diagnostics?.model_readiness || series.v4_status}</span>
                    <span>Data health · {series.v4_diagnostics?.data_health || "UNKNOWN"}</span>
                    <span>Timestamp audit · cadence {fmtV4(series.v4_diagnostics?.timestamp_audit?.median_interval_seconds)}s · phase {fmtV4(series.v4_diagnostics?.timestamp_audit?.observed_phase_ms)} / expected {fmtV4(series.v4_diagnostics?.timestamp_audit?.expected_phase_ms)}ms · conformity {series.v4_diagnostics?.timestamp_audit?.phase_conformity_ratio == null ? "—" : fmtV4(Number(series.v4_diagnostics.timestamp_audit.phase_conformity_ratio) * 100) + "%" } · gaps {fmtV4(series.v4_diagnostics?.timestamp_audit?.gap_count)} · off-phase {fmtV4(series.v4_diagnostics?.timestamp_audit?.off_phase_count)}</span>
                    <span>Source lag · P50 {fmtV4(series.v4_diagnostics?.timestamp_audit?.source_lag_p50_seconds)}s · P95 {fmtV4(series.v4_diagnostics?.timestamp_audit?.source_lag_p95_seconds)}s</span>
                    <span>Replay · {fmtV4(series.v4_diagnostics?.compute_seconds)}s</span>
                    <span>Calibration · {latestV4?.near_calibration_status || "—"}</span>
                    <span>Calibration window · {latestV4?.near_calibration_days == null ? "—" : fmtV4(latestV4.near_calibration_days) + " / 28 days"}</span>
                    <span>Calibration source · {series.v4_diagnostics?.initial_artifact_applied_to_live_points ? "INDEPENDENT POST-CUTOFF HOLDOUT" : "CAUSAL REPLAY"}</span>
                    <span>Seasonal calibration eligibility · {latestV4?.seasonal_calibration_eligible ? "ELIGIBLE" : "PROVISIONAL / EXCLUDED"} · {fmtV4(latestV4?.seasonal_level_days)} completed days</span>
                    <span>Near · σ {latestV4?.near_sigma == null ? "—" : numberLabel(latestV4.near_sigma)} · ESS {latestV4?.near_effective_sample_size == null ? "—" : numberLabel(latestV4.near_effective_sample_size)} (lags {fmtV4(latestV4?.near_calibration_ess_lags_used)}) · Z {latestV4?.near_z == null ? "—" : Number(latestV4.near_z).toFixed(3)}</span>
                    <span>Middle · σ {latestV4?.middle_sigma == null ? "—" : numberLabel(latestV4.middle_sigma)} · ESS {latestV4?.middle_effective_sample_size == null ? "—" : numberLabel(latestV4.middle_effective_sample_size)} (lags {fmtV4(latestV4?.middle_calibration_ess_lags_used)}) · Z {latestV4?.middle_z == null ? "—" : Number(latestV4.middle_z).toFixed(3)}</span>
                    <span>Reference 24h · σ {latestV4?.reference_sigma == null ? "—" : numberLabel(latestV4.reference_sigma)} · ESS {latestV4?.reference_effective_sample_size == null ? "—" : numberLabel(latestV4.reference_effective_sample_size)} (lags {fmtV4(latestV4?.reference_calibration_ess_lags_used)}) · Z {latestV4?.reference_z == null ? "—" : Number(latestV4.reference_z).toFixed(3)}</span>
                    <span>Reference 8h · Expected {latestV4?.reference8_expected == null ? "WARMUP" : numberLabel(latestV4.reference8_expected)} · Z {latestV4?.reference8_z == null ? "—" : Number(latestV4.reference8_z).toFixed(3)} · ESS {latestV4?.reference8_effective_sample_size == null ? "—" : numberLabel(latestV4.reference8_effective_sample_size)} · {latestV4?.reference8_calibration_days == null ? "—" : fmtV4(latestV4.reference8_calibration_days) + "d"} · {latestV4?.reference8_calibration_status || "WARMUP"}</span>
                    <span>Reference EWMA · Expected {latestV4?.reference_ewma_expected == null ? "WARMUP" : numberLabel(latestV4.reference_ewma_expected)} · Z {latestV4?.reference_ewma_z == null ? "—" : Number(latestV4.reference_ewma_z).toFixed(3)} · ESS {latestV4?.reference_ewma_effective_sample_size == null ? "—" : numberLabel(latestV4.reference_ewma_effective_sample_size)} · {latestV4?.reference_ewma_calibration_days == null ? "—" : fmtV4(latestV4.reference_ewma_calibration_days) + "d"} · {latestV4?.reference_ewma_calibration_status || "WARMUP"}</span>
                    <span>Experimental detector · {latestV4?.detector_status || "PENDING"} · {Array.isArray(latestV4?.detector_reason_codes) ? latestV4.detector_reason_codes.join(" · ") || "No marker" : "No marker"}</span>
                    <span>Forecast · {latestV4?.forecast_status || "PENDING"} · Persistence / Reversion candidates only; not validated</span>
                    <span>Calibration coverage · N {latestV4?.near_calibration_coverage == null ? "—" : fmtV4(latestV4.near_calibration_coverage * 100) + "%"} · M {latestV4?.middle_calibration_coverage == null ? "—" : fmtV4(latestV4.middle_calibration_coverage * 100) + "%"} · R24 {latestV4?.reference_calibration_coverage == null ? "—" : fmtV4(latestV4.reference_calibration_coverage * 100) + "%"} · R8 {latestV4?.reference8_calibration_coverage == null ? "—" : fmtV4(latestV4.reference8_calibration_coverage * 100) + "%"} · EWMA {latestV4?.reference_ewma_calibration_coverage == null ? "—" : fmtV4(latestV4.reference_ewma_calibration_coverage * 100) + "%"}</span>
                    <span>Path status · N {latestV4?.near_calibration_status || "—"} · M {latestV4?.middle_calibration_status || "—"} · R24 {latestV4?.reference_calibration_status || "—"} · R8 {latestV4?.reference8_calibration_status || "—"} · EWMA {latestV4?.reference_ewma_calibration_status || "—"}</span>
                    {(["near", "middle", "reference", "reference8", "reference_ewma"] as const).map((path) => {
                      const reasons = latestV4?.[path + "_calibration_reason" as keyof V4Point];
                      if (!Array.isArray(reasons) || reasons.length === 0) return null;
                      const bandReasons = reasons.filter((reason: string) => String(reason).startsWith("INSUFFICIENT_ESS_FOR_"));
                      const modelReasons = reasons.filter((reason: string) => !String(reason).startsWith("INSUFFICIENT_ESS_FOR_"));
                      return <div key={path}>
                        {modelReasons.length > 0 && <small>{path.toUpperCase()} WARMUP · {modelReasons.join(" · ").replace(/_/g, " ")}</small>}
                        {bandReasons.length > 0 && <small>{path === "reference8" ? "REF 8H" : path === "reference_ewma" ? "REF EWMA" : path.toUpperCase()} BAND SUPPORT · {bandReasons.join(" · ").replace(/_/g, " ")}</small>}
                      </div>;
                    })}
                    <span>Latest source age · {latestV4?.source_lag_seconds == null ? "—" : numberLabel(latestV4.source_lag_seconds) + "s"}</span>
                    <span>Sigma floor · {series.v4_diagnostics?.sigma_floor_applied ? "APPLIED" : "NOT APPLIED · awaiting metric validation"}</span>
                    <span>V4 points · {series.v4_matched_points ?? v4Points.length} in chart window · {series.v4_exact_timestamp_matches ?? 0} exact timestamp pairs</span>
                    <span>Alignment · {series.v4_time_alignment === "independent_source_timestamps" ? "independent collector timestamps · no snapping" : "legacy exact match"}</span>
                    <span>V4 raw range · {series.v4_diagnostics?.raw_window_first_timestamp_ms ? timeLabel(Number(series.v4_diagnostics.raw_window_first_timestamp_ms)) + " → " + timeLabel(Number(series.v4_diagnostics.raw_window_last_timestamp_ms)) + " IRAN" : "unavailable"}</span>
                    <span>V4 latest valid point age · {series.v4_diagnostics?.model_latest_age_seconds == null ? "—" : numberLabel(Number(series.v4_diagnostics.model_latest_age_seconds)) + "s"}</span>
                    <span>V4 latest stored point age · {series.v4_diagnostics?.database_latest_age_seconds == null ? "—" : numberLabel(Number(series.v4_diagnostics.database_latest_age_seconds)) + "s"}</span>
                    <span>Requested chart range · {series.v4_requested_window_start_ms ? timeLabel(Number(series.v4_requested_window_start_ms)) + " → " + timeLabel(Number(series.v4_requested_window_end_ms)) + " IRAN" : "—"}</span>
                    <span>V4 model range · {series.v4_available_window_start_ms ? timeLabel(Number(series.v4_available_window_start_ms)) + " → " + timeLabel(Number(series.v4_available_window_end_ms)) + " IRAN" : "—"}</span>
                    <span>Artifact profile · {series.v4_diagnostics?.initial_artifact_applied_to_live_points ? "APPLIED" : "NOT APPLIED"}</span>
                    <span>Seasonal slots · {fmtV4(series.v4_diagnostics?.initial_artifact_slot_count)} / 720</span>
                    <span>Artifact coverage · {series.v4_diagnostics?.initial_artifact_slot_coverage == null ? "—" : fmtV4(Number(series.v4_diagnostics.initial_artifact_slot_coverage) * 100) + "%"}</span>
                    {series.v4_reason && <small>{series.v4_reason}</small>}
                    {series.v4_diagnostics?.note && <small>{series.v4_diagnostics.note}</small>}
                  </div>
                )}
                {!(series.baseline_points || []).length && (
                  <p className="query-baseline-notice">
                    {series.baseline_status === "active_no_ready_slots"
                      ? "An active Baseline version is loaded, but no READY slot matched the plotted timestamps."
                      : `Baseline ${String(series.baseline_status || "unavailable").replace(/_/g, " ")} · ${series.baseline_reason || "No validated active Baseline was returned."}`}
                  </p>
                )}
                {hasThresholdInput && !hasBaselineMedian && (
                  <p className="query-threshold-notice">Threshold values are saved for this query, but no active READY Baseline median points are available to draw the lines.</p>
                )}
                {series.baseline_points?.length && !hasInnerQuantiles && (
                  <p className="query-baseline-notice">
                    P25–P75 values are not stored in this active Baseline version. Rebuild the Baseline to generate the inner range.
                  </p>
                )}
                <div className="query-baseline-legend">
                  <span><i className="query-legend-live" /> LIVE TELEMETRY</span>
                  {(series.baseline_points || []).length > 0 ? (
                    <>
                      <span><i className="query-legend-baseline" /> BASELINE MEDIAN</span>
                      <span><i className="query-legend-outer-band" /> OUTER BAND · P10–P90</span>
                      <span><i className="query-legend-inner-band" /> INNER BAND · P25–P75</span>
                    </>
                  ) : (series.v4_points || []).some((point) => Number.isFinite(point.seasonal_base)) ? (
                    <>
                      <span><i className="v4-legend-seasonal" /> V4 SEASONAL CENTER</span>
                      <span><i className="query-legend-outer-band" /> SEASONAL SPREAD · MAD OUTER APPROX.</span>
                      <span><i className="query-legend-inner-band" /> SEASONAL SPREAD · MAD INNER APPROX.</span>
                    </>
                  ) : null}
                  {thresholdValues.abovePercent !== null && <span><i className="query-legend-threshold-upper" /> +{percentLabel(thresholdValues.abovePercent)} ABOVE</span>}
                  {thresholdValues.belowPercent !== null && <span><i className="query-legend-threshold-lower" /> −{percentLabel(thresholdValues.belowPercent)} BELOW</span>}
                  {v4Layers.seasonal && <span><i className="v4-legend-seasonal" /> V4 SEASONAL BASE</span>}
                  {v4Layers.near && <span><i className="v4-legend-near" /> V4 NEAR</span>}
                  {v4Layers.middle && <span><i className="v4-legend-middle" /> V4 MIDDLE</span>}
                  {v4Layers.reference && <span><i className="v4-legend-reference" /> V4 REFERENCE 24h</span>}
                   {v4Layers.reference8 && <span><i className="v4-legend-reference8" /> V4 REFERENCE 8h</span>}
                   {v4Layers.referenceEwma && <span><i className="v4-legend-referenceEwma" /> V4 REFERENCE EWMA 4h</span>}
                  {v4BandState.near && v4WarningAvailability.near && <span><i className="v4-band-legend-near" /> NEAR · 5–95% WARNING</span>}
                  {v4BandState.middle && v4WarningAvailability.middle && <span><i className="v4-band-legend-middle" /> MIDDLE · 5–95% WARNING</span>}
                  {v4BandState.reference && v4WarningAvailability.reference && <span><i className="v4-band-legend-reference" /> REFERENCE 24h · 5–95% WARNING</span>}
                  {v4BandState.reference8 && v4WarningAvailability.reference8 && <span><i className="v4-band-legend-reference8" /> REFERENCE 8h · 5–95% WARNING</span>}
                  {v4BandState.referenceEwma && v4WarningAvailability.referenceEwma && <span><i className="v4-band-legend-referenceEwma" /> REFERENCE EWMA · 5–95% WARNING</span>}
                  {v4BandState.near && v4InnerAvailability.near && <span><i className="v4-band-legend-near" /> NEAR · 25–75% INNER</span>}
                  {v4BandState.middle && v4InnerAvailability.middle && <span><i className="v4-band-legend-middle" /> MIDDLE · 25–75% INNER</span>}
                  {v4BandState.reference && v4InnerAvailability.reference && <span><i className="v4-band-legend-reference" /> REFERENCE 24h · 25–75% INNER</span>}
                  {v4BandState.reference8 && v4InnerAvailability.reference8 && <span><i className="v4-band-legend-reference8" /> REFERENCE 8h · 25–75% INNER</span>}
                  {v4BandState.referenceEwma && v4InnerAvailability.referenceEwma && <span><i className="v4-band-legend-referenceEwma" /> REFERENCE EWMA · 25–75% INNER</span>}
                  {v4BandState.near && v4CriticalAvailability.near && <span><i className="v4-band-critical-near" /> NEAR · 1–99% CRITICAL LIMITS</span>}
                  {v4BandState.middle && v4CriticalAvailability.middle && <span><i className="v4-band-critical-middle" /> MIDDLE · 1–99% CRITICAL LIMITS</span>}
                  {v4BandState.reference && v4CriticalAvailability.reference && <span><i className="v4-band-critical-reference" /> REFERENCE 24h · 1–99% CRITICAL LIMITS</span>}
                  {v4BandState.reference8 && v4CriticalAvailability.reference8 && <span><i className="v4-band-critical-reference8" /> REFERENCE 8h · 1–99% CRITICAL LIMITS</span>}
                  {v4BandState.referenceEwma && v4CriticalAvailability.referenceEwma && <span><i className="v4-band-critical-referenceEwma" /> REFERENCE EWMA · 1–99% CRITICAL LIMITS</span>}
                  <small>{(series.baseline_points || []).length > 0
                    ? "BASELINE VERSION · " + (series.baseline_id || "ACTIVE")
                    : (series.v4_points || []).some((point) => Number.isFinite(point.seasonal_base))
                      ? "V4 ARTIFACT · " + (series.v4_artifact_id || "APPLIED") + " · SEASONAL SPREAD IS PROVISIONAL"
                      : "NO BASELINE PROFILE AVAILABLE"}</small>
                </div>
                <div className="query-chart-foot">
                  <span>{series.series_id ? `SERIES · ${series.series_id}` : series.itemid ? `ITEM · ${series.itemid}` : "UNMAPPED SOURCE QUERY"}</span>
                  <span>{latest ? `LATEST · ${timeLabel(latest.timestamp_ms)} IRAN` : series.reason || statusText(series)}</span>
                </div>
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
  const [search, setSearch] = useState("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [lastUpdatedAt, setLastUpdatedAt] = useState<number | null>(null);
  const [v4Layers, setV4Layers] = useState<V4LayerVisibility>(V4_DEFAULT_LAYERS);
  const [showExperimentalMarkers, setShowExperimentalMarkers] = useState(false);
  const [sourceNotice, setSourceNotice] = useState("");
  const [v4BandLayers, setV4BandLayers] = useState<V4BandVisibility>(V4_DEFAULT_BANDS);
  const requestSequence = useRef(0);
  const refreshInFlightRef = useRef<number | null>(null);
  const v4RegistryCacheRef = useRef<any>(null);
  const v4RegistryRequestRef = useRef<Promise<any> | null>(null);
  const loadV4Registry = useCallback(() => {
    if (v4RegistryCacheRef.current) return Promise.resolve(v4RegistryCacheRef.current);
    if (v4RegistryRequestRef.current) return v4RegistryRequestRef.current;
    const request = fetchBaselineV4Info().then((info) => {
      v4RegistryCacheRef.current = info;
      return info;
    }).finally(() => {
      if (v4RegistryRequestRef.current === request) v4RegistryRequestRef.current = null;
    });
    v4RegistryRequestRef.current = request;
    return request;
  }, []);
  // Share a single expensive V4 replay request across overlapping 30s refreshes.
  const v4LiveRequestRef = useRef<Promise<any> | null>(null);

  const refresh = useCallback(async () => {
    if (refreshInFlightRef.current !== null) return;
    const requestId = ++requestSequence.current;
    refreshInFlightRef.current = requestId;
    setLoading(true);
    try {
      if (String(dashboardType) === "shad-rubika") {
        // Read raw values through a fast SQLite-only endpoint first. The
        // expensive causal replay is an optional overlay and must never block
        // the first visible chart frame.
        const info = await loadV4Registry();
        const registryGraphs = Array.isArray(info.graphs) ? info.graphs : [];
        const graphs = registryGraphs.filter((graph: any) =>
          graph && String(graph.series_id || "").trim() && String(graph.graph_id || "").trim()
        );
        const graphOrder: string[] = graphs.map((graph: any) => String(graph.series_id));
        if (!graphOrder.length || graphOrder.length > 200) {
          throw new Error("Formula V4 registry must contain between 1 and 200 graph definitions.");
        }

        const pointCount = Math.max(1, Math.min(720, Math.floor(Number(limit) || 180)));
        const rawResult = await fetchBaselineV4Raw(graphOrder, pointCount);
        if (requestId !== requestSequence.current) return;

        const rawItems: Record<string, any> = rawResult?.items || {};
        const panels: DcnPanel[] = graphs.map((graph: any, index: number) => {
          const seriesId = String(graph.series_id);
          const item = rawItems[seriesId] || {};
          const rawV4Points = Array.isArray(item.points) ? item.points : [];
          const rawPoints: DcnPoint[] = rawV4Points
            .filter((point: any) => Number.isFinite(Number(point.actual_raw))
              && Number.isFinite(Number(point.source_timestamp_ms ?? point.timestamp_ms)))
            .map((point: any) => ({
              timestamp_ms: Number(point.source_timestamp_ms ?? point.timestamp_ms),
              value: Number(point.actual_raw),
              grid_status: String(point.quality || "unknown"),
              source_lag_seconds: point.source_lag_seconds == null ? null : Number(point.source_lag_seconds),
            }));
          const series: DcnSeries = {
            series_id: seriesId,
            itemid: String(graph.itemid || ""),
            label: String(graph.display_name || seriesId),
            unit: String(graph.unit || "unknown"),
            semantic: String(graph.semantic || "unknown"),
            transform: String(graph.transform || "none"),
            enabled: true,
            status: rawPoints.length ? "ready" : "no_data",
            reason: item.reason || (rawPoints.length ? null : "No raw points are available in the Formula V4 SQLite store."),
            points: rawPoints,
            v4_points: rawV4Points,
            v4_status: rawPoints.length ? "RAW_LOADING" : String(item.status || "NO_DATA"),
            v4_reason: rawPoints.length ? "Raw telemetry is visible; Formula V4 analytical layers are loading in the background." : item.reason || null,
            v4_artifact_id: null,
            v4_matched_points: rawPoints.length,
            v4_exact_timestamp_matches: 0,
            v4_time_alignment: "independent_source_timestamps",
            v4_requested_window_start_ms: rawPoints[0]?.timestamp_ms ?? null,
            v4_requested_window_end_ms: rawPoints[rawPoints.length - 1]?.timestamp_ms ?? null,
            v4_available_window_start_ms: null,
            v4_available_window_end_ms: item.latest_valid_timestamp_ms ?? item.latest_timestamp_ms ?? null,
            v4_diagnostics: item.diagnostics || {},
          };
          return {
            panel_id: index + 1,
            title: String(graph.display_name || seriesId),
            viz_type: "timeseries",
            series: [series],
          };
        });

        const readyCount = panels.filter((panel) => panel.series[0]?.points.length > 0).length;
        setData({
          status: "ok",
          dashboard_title: "Shad / Rubika · Formula V4 collector database",
          panel_count: panels.length,
          raw_query_count: graphs.length,
          unique_series_count: new Set(graphOrder).size,
          registry_series_count: graphs.length,
          ready_series_count: readyCount,
          point_limit_per_series: pointCount,
          panels,
        });
        setSourceNotice("Raw Shad/Rubika telemetry is loaded directly from the Formula V4 SQLite stores. Causal model and uncertainty layers are calculated separately.");
        setLastUpdatedAt(Date.now());
        setError("");

        // Use the timestamps actually stored for each graph. Share one replay
        // across refreshes so a replay longer than 30 seconds cannot starve the
        // page by repeatedly invalidating its own previous request.
        const timestampsBySeries = Object.fromEntries(graphOrder.map((seriesId) => {
          const timestamps = (Array.isArray(rawItems[seriesId]?.points) ? rawItems[seriesId].points : [])
            .map((point: any) => Number(point.source_timestamp_ms ?? point.timestamp_ms))
            .filter((timestamp: number) => Number.isSafeInteger(timestamp) && timestamp > 0);
          return [seriesId, timestamps.length ? timestamps : [Date.now()]];
        }));
        const v4Request = v4LiveRequestRef.current || (() => {
          const pending = fetchBaselineV4Live(timestampsBySeries).catch((reason) => ({
            items: Object.fromEntries(graphOrder.map((seriesId) => [
              seriesId,
              { status: "API_UNAVAILABLE", reason: errorMessage(reason), points: [] },
            ])),
          }));
          const shared = pending.finally(() => {
            if (v4LiveRequestRef.current === shared) v4LiveRequestRef.current = null;
          });
          v4LiveRequestRef.current = shared;
          return shared;
        })();

        void v4Request.then((v4Result) => {
          if (requestId !== requestSequence.current) return;
          const v4Items: Record<string, any> = v4Result?.items || {};
          setData((current) => {
            if (!current || current.dashboard_title !== "Shad / Rubika · Formula V4 collector database") return current;
            const updatedPanels = current.panels.map((panel) => ({
              ...panel,
              series: panel.series.map((series) => {
                const item = series.series_id ? v4Items[series.series_id] : null;
                if (!item) return series;
                const calculatedPoints = Array.isArray(item.points) ? item.points : [];
                return {
                  ...series,
                  status: series.points.length ? "ready" : calculatedPoints.length ? "ready" : series.status,
                  v4_points: calculatedPoints.length ? calculatedPoints : (series.v4_points || []),
                  v4_status: String(item.status || "UNAVAILABLE"),
                  v4_reason: item.reason || (calculatedPoints.length ? null : series.v4_reason),
                  v4_artifact_id: item.artifact_id || null,
                  v4_matched_points: Number(item.matched_points ?? calculatedPoints.length),
                  v4_exact_timestamp_matches: Number(item.exact_timestamp_matches || 0),
                  v4_time_alignment: item.time_alignment || "independent_source_timestamps",
                  v4_requested_window_start_ms: item.requested_window_start_ms ?? series.v4_requested_window_start_ms,
                  v4_requested_window_end_ms: item.requested_window_end_ms ?? series.v4_requested_window_end_ms,
                  v4_available_window_start_ms: item.available_window_start_ms ?? series.v4_available_window_start_ms,
                  v4_available_window_end_ms: item.available_window_end_ms ?? series.v4_available_window_end_ms,
                  v4_diagnostics: item.diagnostics || series.v4_diagnostics || {},
                };
              }),
            }));
            const nextReadyCount = updatedPanels.filter((panel) => panel.series[0]?.points.length > 0).length;
            return { ...current, ready_series_count: nextReadyCount, panels: updatedPanels };
          });
          const unavailable = graphOrder.some((seriesId) =>
            ["API_UNAVAILABLE", "FORMULA_ERROR"].includes(String(v4Items[seriesId]?.status || ""))
          );
          if (requestId === requestSequence.current && unavailable) {
            setSourceNotice("Raw charts are live. Formula V4 replay is temporarily unavailable; the raw lines remain visible.");
          }
        });
        return;
      }

      let result: DcnPayload;
      let sourceFailure = "";
      let v4Graphs: Array<{ series_id: string; display_name?: string }> = [];

      try {
        const sourceResult = dashboardType === "mci-wan"
          ? await fetchMciWanDashboard(Number(limit))
          : dashboardType === "dcn"
            ? await fetchDcnDashboard(Number(limit))
            : await fetchSourceDashboard(dashboardType, Number(limit));
        if (sourceResult.status !== "ok") {
          throw new Error(sourceResult.error || "Source dashboard data is unavailable.");
        }
        result = sourceResult as DcnPayload;

        // A successful HTTP/JSON response with no panels is not a usable
        // dashboard. Keep Shad/Rubika visible from the independent V4 registry.
        if (
          dashboardType === "shad-rubika" &&
          (!Array.isArray(result.panels) || result.panels.length === 0)
        ) {
          sourceFailure = "The legacy Shad/Rubika source returned no panels.";
          const info = await loadV4Registry();
          v4Graphs = Array.isArray(info.graphs) ? info.graphs : [];
          if (!v4Graphs.length) {
            throw new Error(sourceFailure + " Formula V4 registry is also empty.");
          }
          result = {
            status: "ok",
            dashboard_title: "Shad + Rubika · Formula V4 independent telemetry",
            panel_count: 1,
            raw_query_count: 0,
            unique_series_count: v4Graphs.length,
            registry_series_count: v4Graphs.length,
            ready_series_count: 0,
            point_limit_per_series: Number(limit),
            panels: [{
              panel_id: 0,
              title: "Formula V4 · Independent Raw / Expected",
              viz_type: "timeseries",
              series: v4Graphs.map((graph) => ({
                series_id: graph.series_id,
                itemid: null,
                label: graph.display_name || graph.series_id,
                enabled: true,
                status: "v4_only",
                reason: sourceFailure,
                points: [],
              })),
            }],
          };
        }
      } catch (reason) {
        if (dashboardType !== "shad-rubika") throw reason;
        sourceFailure = sourceFailure || errorMessage(reason);
        if (!v4Graphs.length) {
          const info = await fetchBaselineV4Info();
          v4Graphs = Array.isArray(info.graphs) ? info.graphs : [];
        }
        if (!v4Graphs.length) {
          throw new Error("Legacy Shad/Rubika dashboard and Formula V4 registry are unavailable: " + sourceFailure);
        }
        result = {
          status: "ok",
          dashboard_title: "Shad + Rubika · Formula V4 independent telemetry",
          panel_count: 1,
          raw_query_count: 0,
          unique_series_count: v4Graphs.length,
          registry_series_count: v4Graphs.length,
          ready_series_count: 0,
          point_limit_per_series: Number(limit),
          panels: [{
            panel_id: 0,
            title: "Formula V4 · Independent Raw / Expected",
            viz_type: "timeseries",
            series: v4Graphs.map((graph) => ({
              series_id: graph.series_id,
              itemid: null,
              label: graph.display_name || graph.series_id,
              enabled: true,
              status: "v4_only",
              reason: "Legacy Shad/Rubika source is unavailable; showing independent V4 SQLite data.",
              points: [],
            })),
          }],
        };
      }

      if (requestId !== requestSequence.current) return;
      setSourceNotice(sourceFailure
        ? "Legacy Shad/Rubika source is unavailable or empty. Showing the independent Formula V4 registry while its data loads."
        : "");

      // Keep actual timestamps separate from Baseline targets. Baseline is a
      // time-of-week profile, so it must also be queried across collection gaps
      // and for registered series that currently have no live samples.
      const liveSeriesTimestamps: Record<string, number[]> = {};
      const registeredSeries = new Set<string>();
      const allLiveTimestamps: number[] = [];
      for (const panel of (result.panels || []) as DcnPanel[]) {
        for (const series of panel.series || []) {
          const sid = String(series.series_id || "").trim();
          if (!sid) continue;
          registeredSeries.add(sid);
          const timestamps = [...new Set((series.points || [])
            .map((point) => Number(point.timestamp_ms))
            .filter((timestamp) => Number.isSafeInteger(timestamp) && timestamp > 0))]
            .sort((a, b) => a - b);
          if (timestamps.length) {
            liveSeriesTimestamps[sid] = timestamps;
            allLiveTimestamps.push(...timestamps);
          }
        }
      }

      const orderedLiveTimestamps = [...new Set(allLiveTimestamps)].sort((a, b) => a - b);
      const baselineSlotMs = 120_000;
      const requestedBaselinePoints = Math.max(1, Math.min(1000, Math.floor(Number(limit) || 180)));
      const baselineWindowEnd = orderedLiveTimestamps.length
        ? orderedLiveTimestamps[orderedLiveTimestamps.length - 1]
        : Date.now();
      const baselineWindowStart = orderedLiveTimestamps.length
        ? orderedLiveTimestamps[0]
        : baselineWindowEnd - (requestedBaselinePoints - 1) * baselineSlotMs;
      const baselineWindowSpan = Math.max(0, baselineWindowEnd - baselineWindowStart);
      const availableGridPoints = Math.floor(baselineWindowSpan / baselineSlotMs) + 1;
      const baselinePointCount = Math.max(1, Math.min(1000, requestedBaselinePoints, availableGridPoints));
      const baselineStepMs = baselinePointCount > 1
        ? baselineWindowSpan / (baselinePointCount - 1)
        : baselineSlotMs;
      const baselineWindowTimestamps = Array.from(
        { length: baselinePointCount },
        (_, index) => Math.round(baselineWindowStart + index * baselineStepMs),
      );
      const seriesTimestamps: Record<string, number[]> = Object.fromEntries(
        [...registeredSeries].map((seriesId) => [seriesId, baselineWindowTimestamps]),
      );

      // Render source/RAW panels immediately. The optional Baseline and Formula
      // V4 requests must never hold the whole dashboard behind their latency.
      setData({
        ...result,
        panels: result.panels || [],
      } as DcnPayload);
      setLastUpdatedAt(Date.now());
      setError("");

      // Add analytical layers after the raw dashboard is already on screen.
      // Legacy Baseline and independent Formula V4 are requested concurrently.
      void (async () => {
        let baselineApiError = "";
        const baselineRequest = Object.keys(seriesTimestamps).length
          ? fetchBaselineCurves(seriesTimestamps).catch((reason) => {
              baselineApiError = errorMessage(reason);
              return { items: {} };
            })
          : Promise.resolve({ items: {} });

        let v4SeriesTimestamps: Record<string, number[]> = {};
        if (dashboardType === "shad-rubika") {
          if (!v4Graphs.length) {
            try {
              const info = await fetchBaselineV4Info();
              v4Graphs = Array.isArray(info.graphs) ? info.graphs : [];
            } catch {
              // Existing source series still receive a V4 lookup attempt below.
            }
          }
          const registeredSeries = new Set([
            ...v4Graphs.map((graph) => graph.series_id),
            ...(result.panels || []).flatMap((panel) =>
              panel.series.map((series) => String(series.series_id || "")).filter(Boolean)
            ),
          ]);
          const now = Date.now();
          // Match V4 to the actual visible live-series time range. The previous
          // 44-day pair of endpoints was interpreted as two timestamp targets,
          // selecting only points near each endpoint and stretching the chart.
          v4SeriesTimestamps = Object.fromEntries(
            [...registeredSeries].map((seriesId) => [
              seriesId,
              liveSeriesTimestamps[seriesId]?.length ? liveSeriesTimestamps[seriesId] : [now],
            ])
          );
        }

        const v4Request = dashboardType === "shad-rubika" && Object.keys(v4SeriesTimestamps).length
          ? (v4LiveRequestRef.current || (() => {
              const pending = fetchBaselineV4Live(v4SeriesTimestamps);
              const shared = pending.finally(() => {
                if (v4LiveRequestRef.current === shared) v4LiveRequestRef.current = null;
              });
              v4LiveRequestRef.current = shared;
              return shared;
            })()).catch((reason) => ({
              items: Object.fromEntries(Object.keys(v4SeriesTimestamps).map((sid) => [
                sid,
                { status: "API_UNAVAILABLE", reason: errorMessage(reason), points: [] },
              ])),
            }))
          : Promise.resolve({ items: {} });

        const [baselineResult, v4Result] = await Promise.all([baselineRequest, v4Request]);
        if (requestId !== requestSequence.current) return;

        const baselineItems: Record<string, any> = baselineResult?.items || {};
        const v4Items: Record<string, any> = v4Result?.items || {};
        const panelsWithBaselines = (result.panels || []).map((panel: DcnPanel) => ({
          ...panel,
          series: (panel.series || []).map((series) => {
            const baseline = series.series_id ? baselineItems[series.series_id] : null;
            const v4 = dashboardType === "shad-rubika" && series.series_id ? v4Items[series.series_id] : null;
            return {
              ...series,
              status: v4?.points?.length ? "ready" : series.status,
              baseline_points: baseline?.points || [],
              baseline_status: baseline?.status || (baselineApiError ? "api_error" : "unavailable"),
              baseline_id: baseline?.baseline_id || null,
              baseline_reason: baseline?.reason || baselineApiError || (baseline ? null : "No validated active Baseline was returned."),
              v4_points: v4?.points || [],
              v4_status: dashboardType === "shad-rubika" ? v4?.status : undefined,
              v4_reason: v4?.reason || null,
              v4_artifact_id: v4?.artifact_id || null,
              v4_matched_points: v4?.matched_points ?? 0,
              v4_exact_timestamp_matches: v4?.exact_timestamp_matches ?? 0,
              v4_time_alignment: v4?.time_alignment || null,
              v4_requested_window_start_ms: v4?.requested_window_start_ms ?? null,
              v4_requested_window_end_ms: v4?.requested_window_end_ms ?? null,
              v4_available_window_start_ms: v4?.available_window_start_ms ?? null,
              v4_available_window_end_ms: v4?.available_window_end_ms ?? null,
              v4_diagnostics: v4?.diagnostics || {},
            };
          }),
        }));
        const v4ReadySeriesCount = new Set(
          panelsWithBaselines.flatMap((panel) => panel.series
            .filter((series) => (series.v4_points || []).length > 0)
            .map((series) => series.series_id)
            .filter((seriesId): seriesId is string => Boolean(seriesId)))
        ).size;
        setData({
          ...result,
          ready_series_count: dashboardType === "shad-rubika" ? v4ReadySeriesCount : result.ready_series_count,
          panels: panelsWithBaselines,
        } as DcnPayload);
      })().catch((reason) => {
        // Analytical overlays are optional, but do not hide their failure reason.
        if (requestId === requestSequence.current) {
          setSourceNotice((previous) => [previous, "Formula V4/Baseline overlay failed: " + errorMessage(reason)]
            .filter(Boolean).join(" · "));
        }
      });
    } catch (reason) {
      if (requestId === requestSequence.current) setError(errorMessage(reason));
    } finally {
      if (refreshInFlightRef.current === requestId) refreshInFlightRef.current = null;
      if (requestId === requestSequence.current) setLoading(false);
    }
  }, [limit, dashboardType, loadV4Registry]);

  useEffect(() => {
    void refresh();
    const timer = window.setInterval(() => void refresh(), 30000);
    return () => {
      window.clearInterval(timer);
      requestSequence.current += 1;
      refreshInFlightRef.current = null;
    };
  }, [refresh]);

  const filteredPanels = useMemo(() => (data?.panels || []).filter((panel) =>
    !search.trim() || panel.title.toLowerCase().includes(search.trim().toLowerCase()) ||
    panel.series.some((item) => [item.label, item.series_id, item.itemid].some((value) => String(value || "").toLowerCase().includes(search.trim().toLowerCase())))
  ), [data?.panels, search]);

  const readySignals = data?.ready_series_count || 0;
  const totalSignals = data?.unique_series_count || 0;

  return (
    <div className="dcn-dashboard">
      <div className="phase-d-panel">
        <div className="dcn-panel-heading">
          <div>
            <div className="eyebrow">{dashboardType === "shad-rubika" ? "SHAD / RUBIKA · FORMULA V4 SQLITE TELEMETRY" : dashboardType === "mci-wan" ? "MCI WAN · SOURCE DASHBOARD REPLICA" : dashboardType === "dcn" ? "MCI DATA CENTER · SOURCE DASHBOARD REPLICA" : "KEYHAN USERS · SOURCE DASHBOARD REPLICA"}</div>
            <h2 style={{ margin: "5px 0 4px" }}>{data?.dashboard_title || (dashboardType === "mci-wan" ? "MCI-WAN Dashboard" : dashboardType === "dcn" ? "DCN Dashboard" : dashboardType === "keyhan-users" ? "Keyhan Users Dashboard" : "Shad + Rubika Dashboard")}</h2>
            <p className="dcn-source-note">{dashboardType === "shad-rubika" ? "Exactly two charts · raw points and Formula V4 layers are read from the new collector SQLite databases." : <>Panel layout and signal definitions are read from {dashboardType === "mci-wan" ? "Other-Data/grafana-mci-wan.json" : dashboardType === "dcn" ? "Other-Data/grafana-mci-dcn.json" : "Other-Data/grafana-keyhan-users.json"}. Bus data is refreshed every 30 seconds.</>}</p>
          </div>
          <Waves size={25} color="var(--blue)" />
        </div>
        {sourceNotice && <p className="dcn-source-note" role="status">{sourceNotice}</p>}
        <div className="dcn-toolbar">
          <div style={{ display: "flex", gap: 8, alignItems: "center", flex: 1 }}>
            <Search size={16} color="var(--muted)" />
            <input aria-label="Filter DCN panels and signals" placeholder="Filter by panel, signal, or series ID…" value={search} onChange={(event) => setSearch(event.target.value)} />
          </div>
          <select aria-label="Points per signal" value={limit} onChange={(event) => setLimit(event.target.value)}>
            <option value="60">Last 60 points</option>
            <option value="180">Last 180 points</option>
            <option value="360">Last 360 points</option>
            <option value="720">Last 720 points</option>
          </select>
          <button type="button" onClick={() => void refresh()} disabled={loading}><RefreshCw size={14} /> {loading ? "Refreshing…" : "Refresh"}</button>
        </div>
        {dashboardType === "shad-rubika" && (
          <div className="v4-live-toolbar">
            <div><strong>FORMULA V4 · RAW + CAUSAL MODEL</strong><small>Raw telemetry and model layers from the new collector SQLite stores · refreshes every 30 seconds</small></div>
            {V4_LINE_CONFIG.map((line) => (
              <button key={line.layer} type="button" className={v4Layers[line.layer] ? "active" : ""}
                aria-pressed={v4Layers[line.layer]}
                onClick={() => setV4Layers(current => ({ ...current, [line.layer]: !current[line.layer] }))}>
                <i className={"v4-toggle-swatch v4-swatch-" + line.layer} /> {line.label}
              </button>
            ))}
            <button type="button" className={showExperimentalMarkers ? "active" : ""} aria-pressed={showExperimentalMarkers}
              title="Review-only markers. These detector rules have not passed operational validation."
              onClick={() => setShowExperimentalMarkers((value) => !value)}>
              <i className="v4-toggle-swatch" /> EXPERIMENTAL MARKERS · NOT VALIDATED
            </button>
            {(["near", "middle", "reference", "reference8", "referenceEwma"] as const).map((path) => (
              <button key={"band-" + path} type="button" className={v4BandLayers[path] ? "active" : ""}
                aria-pressed={v4BandLayers[path]}
                onClick={() => setV4BandLayers(current => ({ ...current, [path]: !current[path] }))}>
                <i className={"v4-toggle-swatch v4-swatch-" + path} /> {path.toUpperCase()} BAND
              </button>
            ))}
          </div>
        )}
        {error && <p role="alert" aria-live="polite" style={{ color: "var(--red)", fontSize: 12 }}>
          <AlertCircle size={14} /> {data ? "Refresh failed. Showing the last successful snapshot. " : ""}{error}
        </p>}
        <p className="dcn-source-note" aria-live="polite">
          {lastUpdatedAt ? "Last successful refresh · " + timeLabel(lastUpdatedAt) + " IRAN" : loading ? "Loading the first source snapshot…" : "No successful source snapshot yet"}
          {loading && data ? " · Refreshing in background" : ""}
        </p>
        <div className="dcn-summary">
          <div className="dcn-summary-card"><span>{dashboardType === "shad-rubika" ? "V4 GRAPHS" : "GRAFANA PANELS"}</span><strong>{data?.panel_count ?? "—"}</strong><small>{dashboardType === "shad-rubika" ? "Only the two new collector graphs" : "Source panel layout"}</small></div>
          <div className="dcn-summary-card"><span>{dashboardType === "shad-rubika" ? "RAW STORE" : "QUERY REFERENCES"}</span><strong>{data?.raw_query_count ?? "—"}</strong><small>{dashboardType === "shad-rubika" ? "Independent Hot / Cold SQLite" : "Includes repeated panel references"}</small></div>
          <div className="dcn-summary-card"><span>UNIQUE SIGNALS</span><strong>{totalSignals || "—"}</strong><small>Deduplicated source metrics</small></div>
          <div className="dcn-summary-card"><span>WITH STORED DATA</span><strong>{readySignals}/{totalSignals || "—"}</strong><small>{dashboardType === "shad-rubika" ? "Series with V4 SQLite raw points" : "Series with Bus samples"}</small></div>
        </div>
        <p className="dcn-source-note">
          {dashboardType === "shad-rubika" ? "V4 registry: " + (data?.registry_series_count ?? "—") + " graph records · visible graphs: " + filteredPanels.length + "/2 · legacy source panels are disabled." : "Registry: " + (data?.registry_series_count ?? "—") + " DCN records · visible panels: " + filteredPanels.length + "/" + (data?.panel_count ?? "—") + " · each repeated source signal is queried once and can appear in more than one original panel."}
        </p>
      </div>
      {data && data.panels.length > 0 ? (
        <div className="dcn-panel-grid">
          {filteredPanels.map((panel) => <PanelCard key={panel.panel_id} panel={panel} search={search} v4Layers={dashboardType === "shad-rubika" ? v4Layers : V4_HIDDEN_LAYERS} v4Bands={dashboardType === "shad-rubika" ? v4BandLayers : V4_DEFAULT_BANDS} hideRawActual={dashboardType === "shad-rubika"} showExperimentalMarkers={dashboardType === "shad-rubika" && showExperimentalMarkers} />)}
          {filteredPanels.length === 0 && <div className="dcn-empty-chart">No panels or signals match this filter.</div>}
        </div>
      ) : loading ? (
        <div className="dcn-empty-chart" role="status">Loading source dashboard panels and stored telemetry…</div>
      ) : error ? (
        <div className="dcn-empty-chart" role="alert">The source dashboard could not be loaded. Check the API and source dashboard assets, then refresh.</div>
      ) : (
        <div className="dcn-empty-chart">The source dashboard contains no panels to display.</div>
      )}
      {dashboardType !== "shad-rubika" && <QueryAnalytics panels={filteredPanels} search={search} pointLimit={limit} v4Layers={V4_HIDDEN_LAYERS} v4BandDefaults={V4_DEFAULT_BANDS} />}
    </div>
  );
}


export function MciWanDashboardPage() {
  return <DCNDashboardPage dashboardType="mci-wan" />;
}
