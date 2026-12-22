import { useEffect, useMemo, useRef, useState, type PointerEvent as ReactPointerEvent } from "react";
import {
  createChart,
  CrosshairMode,
  LineSeries,
  LineStyle,
  PriceScaleMode,
  type AutoscaleInfo,
  type IChartApi,
  type IPrimitivePaneRenderer,
  type IPrimitivePaneView,
  type ISeriesApi,
  type ISeriesPrimitive,
  type Logical,
  type MouseEventParams,
  type SeriesAttachedParameter,
  type SeriesType,
  type Time,
  type UTCTimestamp,
} from "lightweight-charts";
import type { CanvasRenderingTarget2D } from "fancy-canvas";
import "./FormulaV3AnalysisChart.css";

type ActualPoint = { timestamp_ms: number; value: number };
type ModelPoint = {
  timestamp_ms: number;
  baseline_slot_timestamp_ms?: number | null;
  expected: number | null;
  lower_50: number | null;
  upper_50: number | null;
  lower_80: number | null;
  upper_80: number | null;
  lower_95?: number | null;
  upper_95?: number | null;
  s95?: number | null;
  base?: number | null;
  level?: number | null;
  level_applied?: number | null;
  sigma?: number | null;
  reference_sigma?: number | null;
  adaptation_scale?: number | null;
  short_volatility_scale?: number | null;
  band_volatility_reference_scale?: number | null;
  band_volatility_multiplier?: number | null;
  level_absolute_cap_log?: number | null;
  level_rate_limited?: boolean | null;
  residual?: number | null;
  forecast_error?: number | null;
  expected_log1p?: number | null;
  value_log1p?: number | null;
  calibration_q025?: number | null;
  calibration_q10?: number | null;
  calibration_q25?: number | null;
  calibration_q75?: number | null;
  calibration_q90?: number | null;
  calibration_q975?: number | null;
  calibration_source?: string | null;
  calibration_effective_n?: number | null;
  calibration_coverage95_14d?: number | null;
  calibration_coverage_sample_count_14d?: number | null;
  level_rate_limited_fraction_24h?: number | null;
  confidence_score?: number | null;
  confidence?: string | null;
  data_quality_score?: number | null;
  calibration_quality_score?: number | null;
  band_efficiency_score?: number | null;
  model_stability_score?: number | null;
  anomaly_status?: string | null;
  anomaly_direction?: string | null;
  data_quality_status?: string | null;
  timestamp_gap_ms?: number | null;
  flatline_duration_ms?: number | null;
  seasonal_reference_score?: number | null;
  seasonal_reference_break?: boolean | null;
  level_winsorized?: boolean | null;
  excursion_count?: number | null;
  excursion_duration_ms?: number | null;
  warning_start_ms?: number | null;
  actual?: number | null;
  reference_count?: number | null;
  reference_week_count?: number | null;
  level_sample_count?: number | null;
  last_level_update_timestamp_ms?: number | null;
  level_staleness_ms?: number | null;
  calibration_sample_count?: number | null;
  calibration_primary_count?: number | null;
  calibration_secondary_count?: number | null;
  benchmark_last_week?: number | null;
  status: string;
};

type SeriesInput = {
  label: string;
  series_id?: string | null;
  unit?: string;
  semantic?: string;
  points: ActualPoint[];
  formula_v3_points?: ModelPoint[];
  formula_v3_historical_points?: ModelPoint[];
  formula_v3_historical_run_id?: string | null;
  formula_v3_historical_build_metrics?: BuildMeta | null;
  formula_v3_historical_compatibility?: {
    compatible?: boolean;
    display_overlay_allowed?: boolean;
    reason?: string | null;
  } | null;
  formula_v3_build_metrics?: BuildMeta | null;
  formula_v3_frozen_points?: ModelPoint[];
  formula_v3_frozen_meta?: Record<string, unknown> | null;
  formula_v3_status?: string;
  formula_v3_source?: string | null;
  formula_v3_reason?: string | null;
  formula_v3_run_id?: string | null;
  formula_v3_meta?: Record<string, unknown> | null;
  formula_v3_live_meta?: Record<string, unknown> | null;
};
type BuildMeta = {
  window_start?: string | null;
  window_end?: string | null;
  ready_slots?: number;
  observed_slots?: number;
  ready_coverage_ratio?: number | null;
  observed_ready_ratio?: number | null;
  source_coverage_ratio?: number | null;
  slot_coverage_ratio?: number | null;
  total_build_seconds?: number | null;
};
type Props = {
  series: SeriesInput;
  mode?: "live" | "frozen";
  onNeedOlderHistory?: (seriesId: string, beforeTimestampMs: number) => void;
};
type BandPoint = {
  time: UTCTimestamp;
  timestamp_ms: number;
  baseline_slot_timestamp_ms?: number;
  lower50: number | null;
  upper50: number | null;
  lower80: number | null;
  upper80: number | null;
  lower95: number | null;
  upper95: number | null;
};
type RenderPoint = { x: number; lower50: number; upper50: number; lower80: number; upper80: number; lower95: number; upper95: number };
type SegmentStats = {
  label: string;
  from: number;
  to: number;
  count: number;
  coverage50: number | null;
  coverage80: number | null;
  coverage95: number | null;
  bias: number | null;
  medianScore: number | null;
};

const numberFormat = new Intl.NumberFormat("en-US", { maximumFractionDigits: 2 });
const compactFormat = new Intl.NumberFormat("en-US", { notation: "compact", maximumFractionDigits: 2 });

function formatNumber(value: number | null | undefined): string {
  return typeof value === "number" && Number.isFinite(value) ? numberFormat.format(value) : "—";
}
function formatMetric(value: number | null | undefined, unit?: string): string {
  if (typeof value !== "number" || !Number.isFinite(value)) return "—";
  const magnitude = Math.abs(value);
  if (unit === "bps") {
    const divisor = magnitude >= 1e12 ? 1e12 : magnitude >= 1e9 ? 1e9 : magnitude >= 1e6 ? 1e6 : magnitude >= 1e3 ? 1e3 : 1;
    const suffix = divisor === 1e12 ? "Tb/s" : divisor === 1e9 ? "Gb/s" : divisor === 1e6 ? "Mb/s" : divisor === 1e3 ? "kb/s" : "b/s";
    return numberFormat.format(value / divisor) + " " + suffix;
  }
  if (unit === "count") {
    const divisor = magnitude >= 1e6 ? 1e6 : magnitude >= 1e3 ? 1e3 : 1;
    const suffix = divisor === 1e6 ? "M sessions" : divisor === 1e3 ? "K sessions" : "sessions";
    return numberFormat.format(value / divisor) + " " + suffix;
  }
  return compactFormat.format(value);
}
function formatPercent(value: number | null): string {
  return value === null || !Number.isFinite(value) ? "—" : value.toFixed(1) + "%";
}
function formatLevelPercent(value: number | null | undefined): string {
  if (!finite(value)) return "—";
  const percent = Math.expm1(value) * 100;
  return `${percent >= 0 ? "+" : ""}${percent.toFixed(2)}%`;
}
function nonNegativeAutoscaleInfo(
  original: () => AutoscaleInfo | null,
  preservePositiveMinimum: boolean,
): AutoscaleInfo | null {
  const info = original();
  if (!info?.priceRange) return info;
  return {
    ...info,
    priceRange: {
      ...info.priceRange,
      // Linear scale starts at zero; logarithmic scale must retain a
      // strictly positive lower bound to remain mathematically defined.
      minValue: preservePositiveMinimum
        ? Math.max(Number.MIN_VALUE, info.priceRange.minValue)
        : 0,
      maxValue: Math.max(0, info.priceRange.maxValue),
    },
  };
}
function formatTime(timestamp: number): string {
  if (!Number.isFinite(timestamp)) return "—";
  return new Intl.DateTimeFormat("en-GB", {
    timeZone: "Asia/Tehran",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hourCycle: "h23",
  }).format(new Date(timestamp));
}
function toChartTime(timestampMs: number): UTCTimestamp {
  return Math.floor(timestampMs / 1000) as UTCTimestamp;
}
const CANONICAL_GRID_MS = 120_000;
const CANONICAL_GRID_PHASE_MS = 60_000;
function canonicalGridSlot(timestampMs: number): number {
  const remainder = ((timestampMs - CANONICAL_GRID_PHASE_MS) % CANONICAL_GRID_MS + CANONICAL_GRID_MS) % CANONICAL_GRID_MS;
  const signedOffset = remainder <= CANONICAL_GRID_MS / 2
    ? remainder
    : remainder - CANONICAL_GRID_MS;
  return timestampMs - signedOffset;
}
type GapAwareLinePoint =
  | { time: UTCTimestamp; value: number }
  | { time: UTCTimestamp };

function withCanonicalGaps(
  rows: Array<{ timestamp_ms: number; time: UTCTimestamp; value: number }>,
): GapAwareLinePoint[] {
  const output: GapAwareLinePoint[] = [];
  rows.forEach((point, index) => {
    if (index > 0) {
      const previousSlot = canonicalGridSlot(rows[index - 1].timestamp_ms);
      const currentSlot = canonicalGridSlot(point.timestamp_ms);
      if (currentSlot - previousSlot > CANONICAL_GRID_MS) {
        output.push({ time: toChartTime(previousSlot + CANONICAL_GRID_MS) });
      }
    }
    output.push({ time: point.time, value: point.value });
  });
  return output;
}
function finite(value: unknown): value is number {
  return typeof value === "number" && Number.isFinite(value);
}

// Gap markers intentionally contain only `time`; exclude them from Y-range
// calculations while keeping them in the chart series to preserve line breaks.
function isFiniteGapAwarePoint(
  point: GapAwareLinePoint,
): point is Extract<GapAwareLinePoint, { value: number }> {
  return "value" in point && finite(point.value);
}
function formatDurationHours(value: number): string {
  const minutes = Math.round(value * 60);
  return minutes >= 60 && minutes % 60 === 0 ? `${minutes / 60}h` : `${minutes}m`;
}
function median(values: number[]): number | null {
  const sorted = values.filter(Number.isFinite).sort((a, b) => a - b);
  if (!sorted.length) return null;
  const middle = Math.floor(sorted.length / 2);
  return sorted.length % 2 ? sorted[middle] : (sorted[middle - 1] + sorted[middle]) / 2;
}
function quantile(values: number[], q: number): number | null {
  const sorted = values.filter(Number.isFinite).sort((a, b) => a - b);
  if (!sorted.length) return null;
  const position = (sorted.length - 1) * q;
  const lower = Math.floor(position);
  const fraction = position - lower;
  return lower + 1 < sorted.length
    ? sorted[lower] + (sorted[lower + 1] - sorted[lower]) * fraction
    : sorted[lower];
}
function visibleTimeFormatter(time: Time): string {
  if (typeof time !== "number") return String(time);
  return new Intl.DateTimeFormat("en-GB", {
    timeZone: "Asia/Tehran",
    day: "2-digit",
    month: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hourCycle: "h23",
  }).format(new Date(Number(time) * 1000));
}

// The two charts share one exact time-domain series. Convert timestamps to
// logical coordinates instead of passing interpolated visible timestamps to
// setVisibleRange(), which can fail when a boundary is not an exact data item.
function timestampToLogical(timestamp: number, timeline: readonly UTCTimestamp[]): number | null {
  if (!Number.isFinite(timestamp) || timeline.length < 2) return null;
  const first = Number(timeline[0]);
  const lastIndex = timeline.length - 1;
  const last = Number(timeline[lastIndex]);
  if (timestamp <= first) {
    const step = Number(timeline[1]) - first;
    return step > 0 ? (timestamp - first) / step : 0;
  }
  if (timestamp >= last) {
    const step = last - Number(timeline[lastIndex - 1]);
    return step > 0 ? lastIndex + (timestamp - last) / step : lastIndex;
  }
  let low = 0;
  let high = lastIndex;
  while (low < high) {
    const mid = Math.floor((low + high) / 2);
    if (Number(timeline[mid]) < timestamp) low = mid + 1;
    else high = mid;
  }
  const right = low;
  const left = right - 1;
  const leftTime = Number(timeline[left]);
  const width = Number(timeline[right]) - leftTime;
  return width > 0 ? left + (timestamp - leftTime) / width : left;
}

function logicalToTimestamp(logical: number, timeline: readonly UTCTimestamp[]): number | null {
  if (!Number.isFinite(logical) || timeline.length < 2) return null;
  const lastIndex = timeline.length - 1;
  if (logical <= 0) {
    const step = Number(timeline[1]) - Number(timeline[0]);
    return Number(timeline[0]) + logical * step;
  }
  if (logical >= lastIndex) {
    const step = Number(timeline[lastIndex]) - Number(timeline[lastIndex - 1]);
    return Number(timeline[lastIndex]) + (logical - lastIndex) * step;
  }
  const left = Math.floor(logical);
  const fraction = logical - left;
  const from = Number(timeline[left]);
  const to = Number(timeline[left + 1]);
  return from + (to - from) * fraction;
}

function getChartTimestampRange(
  chart: IChartApi,
  timeline: readonly UTCTimestamp[],
): { from: UTCTimestamp; to: UTCTimestamp } | null {
  const logical = chart.timeScale().getVisibleLogicalRange();
  if (!logical) return null;
  const from = logicalToTimestamp(Number(logical.from), timeline);
  const to = logicalToTimestamp(Number(logical.to), timeline);
  if (from === null || to === null || !(to > from)) return null;
  return { from: from as UTCTimestamp, to: to as UTCTimestamp };
}

function setChartTimestampRange(
  chart: IChartApi,
  range: { from: Time; to: Time },
  timeline: readonly UTCTimestamp[],
): boolean {
  const from = timestampToLogical(Number(range.from), timeline);
  const to = timestampToLogical(Number(range.to), timeline);
  if (from === null || to === null || !Number.isFinite(from) || !Number.isFinite(to) || !(to > from)) return false;
  chart.timeScale().setVisibleLogicalRange({ from: from as Logical, to: to as Logical });
  return true;
}

class PredictionBandRenderer implements IPrimitivePaneRenderer {
  private readonly segments: RenderPoint[][];
  private readonly show50: boolean;
  private readonly show80: boolean;
  private readonly show95: boolean;

  constructor(segments: RenderPoint[][], show50: boolean, show80: boolean, show95: boolean) {
    this.segments = segments;
    this.show50 = show50;
    this.show80 = show80;
    this.show95 = show95;
  }

  draw(): void {}

  drawBackground(target: CanvasRenderingTarget2D): void {
    target.useBitmapCoordinateSpace((scope) => {
      const context = scope.context;
      context.save();
      context.scale(scope.horizontalPixelRatio, scope.verticalPixelRatio);
      for (const segment of this.segments) {
        if (segment.length < 2) continue;
        if (this.show95) {
          const outer95 = new Path2D();
          outer95.moveTo(segment[0].x, segment[0].upper95);
          for (let index = 1; index < segment.length; index += 1) {
            outer95.lineTo(segment[index].x, segment[index].upper95);
          }
          for (let index = segment.length - 1; index >= 0; index -= 1) {
            outer95.lineTo(segment[index].x, segment[index].lower95);
          }
          outer95.closePath();
          context.fillStyle = "rgba(148, 163, 184, 0.12)";
          context.fill(outer95);
        }
        if (this.show80) {
          const outer80 = new Path2D();
          outer80.moveTo(segment[0].x, segment[0].upper80);
          for (let index = 1; index < segment.length; index += 1) {
            outer80.lineTo(segment[index].x, segment[index].upper80);
          }
          for (let index = segment.length - 1; index >= 0; index -= 1) {
            outer80.lineTo(segment[index].x, segment[index].lower80);
          }
          outer80.closePath();
          context.fillStyle = "rgba(59, 130, 246, 0.11)";
          context.fill(outer80);
        }
        if (this.show50) {
          const inner50 = new Path2D();
          inner50.moveTo(segment[0].x, segment[0].upper50);
          for (let index = 1; index < segment.length; index += 1) {
            inner50.lineTo(segment[index].x, segment[index].upper50);
          }
          for (let index = segment.length - 1; index >= 0; index -= 1) {
            inner50.lineTo(segment[index].x, segment[index].lower50);
          }
          inner50.closePath();
          context.fillStyle = "rgba(13, 148, 136, 0.18)";
          context.fill(inner50);
        }
      }
      context.restore();
    });
  }
}

class PredictionBandPaneView implements IPrimitivePaneView {
  private readonly source: PredictionBandPrimitive;
  private segments: RenderPoint[][] = [];
  private currentRenderer: PredictionBandRenderer | null = null;
  private show50 = true;
  private show80 = true;
  private show95 = true;

  constructor(source: PredictionBandPrimitive) {
    this.source = source;
  }

  get isShowing50(): boolean { return this.show50; }
  get isShowing80(): boolean { return this.show80; }
  get isShowing95(): boolean { return this.show95; }

  setVisibility(show50: boolean, show80: boolean, show95: boolean): void {
    this.show50 = show50;
    this.show80 = show80;
    this.show95 = show95;
    this.currentRenderer = this.segments.length
      ? new PredictionBandRenderer(this.segments, show50, show80, show95)
      : null;
  }

  update(): void {
    const chart = this.source.chart;
    const series = this.source.series;
    if (!chart || !series) {
      this.segments = [];
      this.currentRenderer = null;
      return;
    }
    const scale = chart.timeScale();
    const points = this.source.data;
    const segments: RenderPoint[][] = [];
    let current: RenderPoint[] = [];
    let previousSlot: number | null = null;
    const flush = () => {
      if (current.length > 1) segments.push(current);
      current = [];
    };

    for (const point of points) {
      const valid50 = finite(point.lower50) && finite(point.upper50) && point.lower50 <= point.upper50;
      const valid80 = finite(point.lower80) && finite(point.upper80) && point.lower80 <= point.upper80;
      const valid95 = finite(point.lower95) && finite(point.upper95) && point.lower95 <= point.upper95;
      const valid = (!this.show50 || valid50) && (!this.show80 || valid80) &&
        (!this.show95 || valid95) && (this.show50 || this.show80 || this.show95);
      if (!valid) {
        flush();
        previousSlot = point.baseline_slot_timestamp_ms ?? canonicalGridSlot(point.timestamp_ms);
        continue;
      }
      const currentSlot = point.baseline_slot_timestamp_ms ?? canonicalGridSlot(point.timestamp_ms);
      if (previousSlot !== null && currentSlot - previousSlot > CANONICAL_GRID_MS) flush();
      const x = scale.timeToCoordinate(point.time);
      const lower50 = finite(point.lower50) ? series.priceToCoordinate(point.lower50) : null;
      const upper50 = finite(point.upper50) ? series.priceToCoordinate(point.upper50) : null;
      const lower80 = finite(point.lower80) ? series.priceToCoordinate(point.lower80) : null;
      const upper80 = finite(point.upper80) ? series.priceToCoordinate(point.upper80) : null;
      const lower95 = finite(point.lower95) ? series.priceToCoordinate(point.lower95) : null;
      const upper95 = finite(point.upper95) ? series.priceToCoordinate(point.upper95) : null;
      const coordinatesReady = x !== null &&
        (!this.show50 || (lower50 !== null && upper50 !== null)) &&
        (!this.show80 || (lower80 !== null && upper80 !== null)) &&
        (!this.show95 || (lower95 !== null && upper95 !== null));
      if (!coordinatesReady) {
        flush();
      } else {
        current.push({
          x,
          lower50: lower50 ?? 0,
          upper50: upper50 ?? 0,
          lower80: lower80 ?? 0,
          upper80: upper80 ?? 0,
          lower95: lower95 ?? 0,
          upper95: upper95 ?? 0,
        });
      }
      previousSlot = currentSlot;
    }
    flush();
    this.segments = segments;
    this.currentRenderer = segments.length
      ? new PredictionBandRenderer(segments, this.show50, this.show80, this.show95)
      : null;
  }

  zOrder(): "bottom" {
    return "bottom";
  }

  renderer(): IPrimitivePaneRenderer | null {
    return this.currentRenderer;
  }
}

class PredictionBandPrimitive implements ISeriesPrimitive<Time> {
  private readonly paneView: PredictionBandPaneView;
  private sourceData: BandPoint[];
  private requestUpdate: (() => void) | null = null;
  chart: IChartApi | null = null;
  series: ISeriesApi<SeriesType> | null = null;

  constructor(data: BandPoint[]) {
    this.sourceData = data;
    this.paneView = new PredictionBandPaneView(this);
  }

  get data(): BandPoint[] {
    return this.sourceData;
  }

  setData(data: BandPoint[]): void {
    this.sourceData = data;
    this.updateAllViews();
  }

  setVisibility(show50: boolean, show80: boolean, show95: boolean): void {
    this.paneView.setVisibility(show50, show80, show95);
    this.paneView.update();
    this.requestUpdate?.();
  }

  attached(param: SeriesAttachedParameter<Time>): void {
    this.chart = param.chart as IChartApi;
    this.series = param.series as ISeriesApi<SeriesType>;
    this.requestUpdate = param.requestUpdate;
    this.updateAllViews();
  }

  detached(): void {
    this.chart = null;
    this.series = null;
    this.requestUpdate = null;
  }

  updateAllViews(): void {
    this.paneView.update();
    this.requestUpdate?.();
  }

  paneViews(): readonly IPrimitivePaneView[] {
    return [this.paneView];
  }

  autoscaleInfo(startTimePoint: Logical, endTimePoint: Logical): AutoscaleInfo | null {
    const rawStart = Number(startTimePoint);
    const rawEnd = Number(endTimePoint);
    if (!Number.isFinite(rawStart) || !Number.isFinite(rawEnd) || !this.sourceData.length) return null;
    const start = Math.max(0, Math.floor(rawStart));
    const end = Math.min(this.sourceData.length - 1, Math.ceil(rawEnd));
    if (end < start) return null;
    let minValue = Number.POSITIVE_INFINITY;
    let maxValue = Number.NEGATIVE_INFINITY;
    for (let index = start; index <= end; index += 1) {
      const point = this.sourceData[index];
      // Logical ranges may briefly extend beyond the current data while a
      // historical chunk is being prepended. Ignore out-of-range entries.
      if (!point) continue;
      if (this.paneView.isShowing95 && finite(point.lower95)) minValue = Math.min(minValue, point.lower95);
      if (this.paneView.isShowing95 && finite(point.upper95)) maxValue = Math.max(maxValue, point.upper95);
      if (this.paneView.isShowing80 && finite(point.lower80)) minValue = Math.min(minValue, point.lower80);
      if (this.paneView.isShowing80 && finite(point.upper80)) maxValue = Math.max(maxValue, point.upper80);
      if (this.paneView.isShowing50 && finite(point.lower50)) minValue = Math.min(minValue, point.lower50);
      if (this.paneView.isShowing50 && finite(point.upper50)) maxValue = Math.max(maxValue, point.upper50);
    }
    return Number.isFinite(minValue) && Number.isFinite(maxValue)
      ? { priceRange: { minValue, maxValue } }
      : null;
  }
}

function buildSegmentStats(points: ModelPoint[], actualByTime: Map<number, number>): SegmentStats[] {
  const matched: Array<{ point: ModelPoint; actual: number }> = [];
  for (const point of points) {
    if (!point || !Number.isFinite(point.timestamp_ms)) continue;
    const actual = actualByTime.get(point.timestamp_ms) ?? (finite(point.actual) ? point.actual : null);
    if (point.status === "READY" && finite(point.expected) && finite(actual)) {
      matched.push({ point, actual });
    }
  }

  if (!matched.length) return [];

  // Do not create empty segments when the chart is still receiving its first
  // READY points. With 1 or 2 matched samples, the old fixed 3-way split
  // produced empty rows and dereferenced rows[0].point during render.
  const segmentCount = Math.min(3, matched.length);
  const segments: SegmentStats[] = [];
  for (let index = 0; index < segmentCount; index += 1) {
    const startIndex = Math.floor(index * matched.length / segmentCount);
    const endIndex = Math.floor((index + 1) * matched.length / segmentCount);
    const rows = matched.slice(startIndex, endIndex);
    if (!rows.length) continue;

    let absoluteActual = 0;
    let signedError = 0;
    let hits50 = 0;
    let valid50 = 0;
    let hits80 = 0;
    let valid80 = 0;
    let hits95 = 0;
    let valid95 = 0;
    const scoreValues: number[] = [];
    for (const row of rows) {
      const point = row.point;
      absoluteActual += Math.abs(row.actual);
      signedError += (point.expected as number) - row.actual;
      if (finite(point.lower_50) && finite(point.upper_50) && point.lower_50 <= point.upper_50) {
        valid50 += 1;
        if (row.actual >= point.lower_50 && row.actual <= point.upper_50) hits50 += 1;
      }
      if (finite(point.lower_80) && finite(point.upper_80) && point.lower_80 <= point.upper_80) {
        valid80 += 1;
        if (row.actual >= point.lower_80 && row.actual <= point.upper_80) hits80 += 1;
      }
      if (finite(point.lower_95) && finite(point.upper_95) && point.lower_95 <= point.upper_95) {
        valid95 += 1;
        if (row.actual >= point.lower_95 && row.actual <= point.upper_95) hits95 += 1;
      }
      if (finite(point.s95)) scoreValues.push(point.s95);
    }

    segments.push({
      label: "Window " + (index + 1),
      from: rows[0].point.timestamp_ms,
      to: rows[rows.length - 1].point.timestamp_ms,
      count: rows.length,
      coverage50: valid50 ? hits50 / valid50 * 100 : null,
      coverage80: valid80 ? hits80 / valid80 * 100 : null,
      coverage95: valid95 ? hits95 / valid95 * 100 : null,
      bias: absoluteActual > 1e-12 ? signedError / absoluteActual * 100 : null,
      medianScore: median(scoreValues),
    });
  }
  return segments;
}

export function FormulaV3AnalysisChart({ series, mode = "live", onNeedOlderHistory }: Props) {
  const frozenMode = mode === "frozen";
  const frozenPoints = (series.formula_v3_frozen_points || [])
    .filter((point) => Number.isFinite(point.timestamp_ms))
    .sort((a, b) => a.timestamp_ms - b.timestamp_ms);
  const livePoints = (series.formula_v3_points || [])
    .filter((point) => Number.isFinite(point.timestamp_ms))
    .sort((a, b) => a.timestamp_ms - b.timestamp_ms);
  // The published historical artifact is the durable reference for the same
  // model/config. Show it immediately while Live advances from its checkpoint.
  // When the backend confirms that the artifact was the verified checkpoint
  // seed, use it only to fill missing visual fields/slots; never promote those
  // rows to Live READY or include them in S95/alert metrics.
  const actualTimes = (series.points || [])
    .map((point) => Number(point.timestamp_ms))
    .filter((timestamp) => Number.isFinite(timestamp) && timestamp > 0);
  const visibleStart = actualTimes.length ? actualTimes.reduce((minimum, time) => Math.min(minimum, time), Number.POSITIVE_INFINITY) - 120_000 : 0;
  const visibleEnd = actualTimes.length ? actualTimes.reduce((maximum, time) => Math.max(maximum, time), Number.NEGATIVE_INFINITY) + 120_000 : Number.POSITIVE_INFINITY;
  const historicalInView = !frozenMode
    ? (series.formula_v3_historical_points || []).filter((point) =>
        Number.isFinite(point.timestamp_ms)
        && point.timestamp_ms >= visibleStart
        && point.timestamp_ms <= visibleEnd
        && finite(point.expected),
      )
    : [];
  const historicalPreviewPoints = historicalInView.map((point) => ({
    ...point,
    status: "HISTORICAL_PREVIEW",
    anomaly_status: "NO_ALERT",
    visual_source: "published_historical_artifact",
  }));
  const artifactOverlayAllowed = Boolean(
    series.formula_v3_historical_compatibility?.display_overlay_allowed
    ?? series.formula_v3_historical_compatibility?.compatible,
  );
  const liveBySlotForDisplay = new Map<number, ModelPoint>();
  for (const point of livePoints) {
    const slot = Number(point.baseline_slot_timestamp_ms || point.timestamp_ms);
    if (Number.isFinite(slot) && slot > 0) liveBySlotForDisplay.set(slot, point);
  }
  const historicalBySlotForDisplay = new Map<number, ModelPoint>();
  for (const point of historicalPreviewPoints) {
    const slot = Number(point.baseline_slot_timestamp_ms || point.timestamp_ms);
    if (Number.isFinite(slot) && slot > 0) historicalBySlotForDisplay.set(slot, point);
  }
  const mergedVisualPoints = artifactOverlayAllowed && livePoints.length
    ? [...new Set([...historicalBySlotForDisplay.keys(), ...liveBySlotForDisplay.keys()])]
        .sort((a, b) => a - b)
        .map((slot) => {
          const historical = historicalBySlotForDisplay.get(slot);
          const live = liveBySlotForDisplay.get(slot);
          if (!live) return historical as ModelPoint;
          if (!historical) return live;
          const merged = { ...historical, ...live } as ModelPoint & { visual_source?: string };
          const visualFields: Array<keyof ModelPoint> = [
            "base", "expected", "lower_50", "upper_50", "lower_80", "upper_80",
            "lower_95", "upper_95", "s95", "expected_log1p", "calibration_q025",
            "calibration_q10", "calibration_q25", "calibration_q75", "calibration_q90",
            "calibration_q975",
          ];
          for (const field of visualFields) {
            if (!finite(live[field]) && finite(historical[field])) {
              (merged as any)[field] = historical[field];
              merged.visual_source = "historical_artifact_fallback";
            }
          }
          return merged;
        })
    : [];
  const isHistoricalPreview = !frozenMode && livePoints.length === 0 && historicalPreviewPoints.length > 0;
  const points = frozenMode ? frozenPoints : livePoints;
  const chartPoints = frozenMode
    ? frozenPoints
    : livePoints.length
      ? (artifactOverlayAllowed ? mergedVisualPoints : livePoints)
      : historicalPreviewPoints;
  const drawable = chartPoints.filter((point) =>
    (frozenMode ? point.status === "FROZEN_TEST" : finite(point.expected)) && finite(point.expected));
  const historicalOverlayCount = chartPoints.filter((point) =>
    point.status === "HISTORICAL_PREVIEW"
    || (point as ModelPoint & { visual_source?: string }).visual_source === "historical_artifact_fallback",
  ).length;
  const readyPoints = points.filter((point) => point.status === "READY" && finite(point.expected));
  const diagnostics = frozenMode
    ? series.formula_v3_frozen_meta || {}
    : (series.formula_v3_live_meta?.diagnostics as Record<string, unknown> | undefined)
      || (series.formula_v3_meta?.diagnostics as Record<string, unknown> | undefined)
      || {};
  const levelParameters = diagnostics.effective_level_parameters as Record<string, unknown> | undefined;
  const levelProfileText = levelParameters &&
    finite(levelParameters.window_hours) &&
    finite(levelParameters.exclusion_hours) &&
    finite(levelParameters.minimum_samples)
    ? `${formatDurationHours(levelParameters.window_hours)} lookback / ${formatDurationHours(levelParameters.exclusion_hours)} excluded / ${Math.round(levelParameters.minimum_samples)} accepted samples minimum`
    : "series profile metadata unavailable in this artifact";


  const liveByTime = useMemo(() => new Map(
    (series.points || []).filter((point) => Number.isFinite(point.timestamp_ms) && Number.isFinite(point.value))
      .map((point) => [point.timestamp_ms, point.value] as const),
  ), [series.points]);
  const chartRows = useMemo(() => {
    const latestBySlot = new Map<number, ModelPoint>();
    for (const point of drawable) {
      const slot = point.baseline_slot_timestamp_ms ?? canonicalGridSlot(point.timestamp_ms);
      const previous = latestBySlot.get(slot);
      if (!previous || point.timestamp_ms >= previous.timestamp_ms) latestBySlot.set(slot, point);
    }
    return [...latestBySlot.values()]
      .sort((left, right) => left.timestamp_ms - right.timestamp_ms)
      .map((point) => ({
        point,
        actual: liveByTime.get(point.timestamp_ms) ?? (finite(point.actual) ? point.actual : null),
        time: toChartTime(point.timestamp_ms),
      }));
  }, [drawable, liveByTime]);
  const observedRows = useMemo(() => {
    const latestBySlot = new Map<number, ActualPoint>();
    for (const point of series.points || []) {
      if (!Number.isFinite(point.timestamp_ms) || !Number.isFinite(point.value)) continue;
      const slot = canonicalGridSlot(point.timestamp_ms);
      const previous = latestBySlot.get(slot);
      if (!previous || point.timestamp_ms >= previous.timestamp_ms) latestBySlot.set(slot, point);
    }
    return [...latestBySlot.values()]
      .sort((left, right) => left.timestamp_ms - right.timestamp_ms)
      .map((point) => {
        // Observed and Formula V4 must share the exact same canonical 2-minute
        // x-coordinate. Keeping the raw source timestamp here shifted live
        // observations by up to one minute relative to Base/Expected/Bands.
        const timestamp_ms = canonicalGridSlot(point.timestamp_ms);
        return { timestamp_ms, time: toChartTime(timestamp_ms), value: point.value };
      });
  }, [series.points]);
  const latestObserved = observedRows[observedRows.length - 1] ?? null;
  const latest = chartPoints.length ? chartPoints[chartPoints.length - 1] : null;
  const latestTimestamp = latest?.timestamp_ms ?? latestObserved?.timestamp_ms ?? 0;
  const chartInput = useMemo(() => {
    const bands = chartRows.map(({ point, time }) => ({
      time,
      timestamp_ms: point.timestamp_ms,
      baseline_slot_timestamp_ms: point.baseline_slot_timestamp_ms ?? canonicalGridSlot(point.timestamp_ms),
      lower50: point.lower_50,
      upper50: point.upper_50,
      lower80: point.lower_80,
      upper80: point.upper_80,
      lower95: point.lower_95 ?? null,
      upper95: point.upper_95 ?? null,
    }));
    const expected = withCanonicalGaps(chartRows.map(({ point, time }) => ({
      timestamp_ms: point.timestamp_ms, time, value: point.expected as number,
    })));
    // `base` is stored in log1p space by the model; convert it back to the
    // metric's native unit so operators can compare it directly with Observed.
    const base = withCanonicalGaps(chartRows
      .filter(({ point }) => finite(point.base))
      .map(({ point, time }) => ({
        timestamp_ms: point.timestamp_ms,
        time,
        value: Math.max(0, Math.expm1(point.base as number)),
      }))
      .filter((point) => Number.isFinite(point.value)));
    // Observed telemetry is independent of model readiness and is always drawn
    // from Collector V4, even while the Formula V4 calculation is pending.
    const observed = withCanonicalGaps(observedRows);
    const score = withCanonicalGaps(chartRows
      .filter((row) => (row.point.status === "READY" || row.point.status === "HISTORICAL_PREVIEW") && finite(row.point.s95))
      .map(({ point, time }) => ({
        timestamp_ms: point.timestamp_ms,
        time,
        value: Math.max(-8, Math.min(8, point.s95 as number)),
      })));
    // Include every actual series timestamp, including explicit gap markers.
    // Both charts receive a whitespace anchor series over this exact domain.
    const timeline = [...new Set<number>([
      ...expected.map((point) => Number(point.time)),
      ...base.map((point) => Number(point.time)),
      ...observed.map((point) => Number(point.time)),
      ...score.map((point) => Number(point.time)),
      ...bands.map((point) => Number(point.time)),
    ])].filter(Number.isFinite).sort((left, right) => left - right) as UTCTimestamp[];
    return {
      bands,
      expected,
      base,
      observed,
      score,
      scoreBandUpperData: chartRows.filter((row) => (row.point.status === "READY" || row.point.status === "HISTORICAL_PREVIEW") && finite(row.point.s95))
        .map(({ time }) => ({ time, value: 1 })),
      scoreBandLowerData: chartRows.filter((row) => (row.point.status === "READY" || row.point.status === "HISTORICAL_PREVIEW") && finite(row.point.s95))
        .map(({ time }) => ({ time, value: -1 })),
      scoreCriticalUpperData: chartRows.filter((row) => (row.point.status === "READY" || row.point.status === "HISTORICAL_PREVIEW") && finite(row.point.s95))
        .map(({ time }) => ({ time, value: 1.5 })),
      scoreCriticalLowerData: chartRows.filter((row) => (row.point.status === "READY" || row.point.status === "HISTORICAL_PREVIEW") && finite(row.point.s95))
        .map(({ time }) => ({ time, value: -1.5 })),
      timeline,
      firstTime: timeline[0] ?? null,
      lastTime: timeline[timeline.length - 1] ?? null,
    };
  }, [chartRows, observedRows]);

  const chartYValues = [
    ...chartInput.base.filter(isFiniteGapAwarePoint).map(point => point.value),
    ...chartInput.expected.filter(isFiniteGapAwarePoint).map(point => point.value),
    ...chartInput.observed.filter(isFiniteGapAwarePoint).map(point => point.value),
    ...chartInput.bands.flatMap(point => [point.lower50, point.upper50, point.lower80, point.upper80, point.lower95, point.upper95].filter(finite)),
  ];
  const canUseLogScale = chartYValues.length > 0 && chartYValues.every(value => value > 0);

  const mainContainerRef = useRef<HTMLDivElement | null>(null);
  const zContainerRef = useRef<HTMLDivElement | null>(null);
  const mainChartRef = useRef<IChartApi | null>(null);
  const zChartRef = useRef<IChartApi | null>(null);
  const mainTimeDomainRef = useRef<ISeriesApi<"Line"> | null>(null);
  const zTimeDomainRef = useRef<ISeriesApi<"Line"> | null>(null);
  const timeDomainRef = useRef<UTCTimestamp[]>([]);
  const suppressTimeSyncRef = useRef(false);
  const onNeedOlderHistoryRef = useRef(onNeedOlderHistory);
  const userPointerActiveRef = useRef(false);
  const lastOlderRequestBoundaryRef = useRef<number | null>(null);
  const baseSeriesRef = useRef<ISeriesApi<"Line"> | null>(null);
  const expectedSeriesRef = useRef<ISeriesApi<"Line"> | null>(null);
  const observedSeriesRef = useRef<ISeriesApi<"Line"> | null>(null);
  const zSeriesRef = useRef<ISeriesApi<"Line"> | null>(null);
  const zUpperGuideRef = useRef<ISeriesApi<"Line"> | null>(null);
  const zLowerGuideRef = useRef<ISeriesApi<"Line"> | null>(null);
  const zZeroGuideRef = useRef<ISeriesApi<"Line"> | null>(null);
  const scoreBandUpperRef = useRef<ISeriesApi<"Line"> | null>(null);
  const scoreBandLowerRef = useRef<ISeriesApi<"Line"> | null>(null);
  const scoreCriticalUpperRef = useRef<ISeriesApi<"Line"> | null>(null);
  const scoreCriticalLowerRef = useRef<ISeriesApi<"Line"> | null>(null);
  const bandPrimitiveRef = useRef<PredictionBandPrimitive | null>(null);
  const dataByTimeRef = useRef<Map<number, ModelPoint>>(new Map());
  const latestPointRef = useRef<ModelPoint | null>(latest ?? null);
  const latestTimestampRef = useRef<number>(latestTimestamp);
  const selectedChartTimeRef = useRef<number | null>(
    latestTimestamp > 0 ? Number(toChartTime(latestTimestamp)) : null,
  );
  const fitModeRef = useRef(true);
  const [selectedPoint, setSelectedPoint] = useState<ModelPoint | null>(latest ?? null);
  const [selectedTimestampMs, setSelectedTimestampMs] = useState<number | null>(latestTimestamp > 0 ? latestTimestamp : null);
  const [showObserved, setShowObserved] = useState(true);
  const [showBase, setShowBase] = useState(true);
  const [showExpected, setShowExpected] = useState(true);
  const [show50, setShow50] = useState(true);
  const [show80, setShow80] = useState(true);
  const [showScore, setShowScore] = useState(true);
  const [show95, setShow95] = useState(true);
  const [logScale, setLogScale] = useState(false);
  const logScaleRef = useRef(false);
  const [rangePreset, setRangePreset] = useState("fit");
  const [expanded, setExpanded] = useState(false);
  const [selectRangeMode, setSelectRangeMode] = useState(false);
  const [brush, setBrush] = useState<{ startX: number; currentX: number } | null>(null);
  const [hasPreviousRange, setHasPreviousRange] = useState(false);
  const dragStartRef = useRef<{ time: UTCTimestamp; x: number } | null>(null);
  const previousRangeRef = useRef<{ from: UTCTimestamp; to: UTCTimestamp } | null>(null);

  useEffect(() => {
    logScaleRef.current = logScale;
  }, [logScale]);

  useEffect(() => {
    onNeedOlderHistoryRef.current = onNeedOlderHistory;
  }, [onNeedOlderHistory]);

  useEffect(() => {
    dataByTimeRef.current = new Map(chartPoints.map((point) => [Number(toChartTime(point.timestamp_ms)), point]));
    latestPointRef.current = latest ?? null;
    latestTimestampRef.current = latestTimestamp;
    const selectedTime = selectedChartTimeRef.current;
    const stillSelected = selectedTime === null ? null : dataByTimeRef.current.get(selectedTime) ?? null;
    if (stillSelected) {
      // Preserve the operator's crosshair selection while new live points arrive.
      setSelectedPoint(stillSelected);
      setSelectedTimestampMs(stillSelected.timestamp_ms);
    } else {
      const nextTime = latestTimestamp > 0 ? Number(toChartTime(latestTimestamp)) : null;
      selectedChartTimeRef.current = nextTime;
      setSelectedPoint(latest ?? null);
      setSelectedTimestampMs(latestTimestamp > 0 ? latestTimestamp : null);
    }
  }, [chartPoints, latest, latestTimestamp]);

  useEffect(() => {
    const firstTimestampMs = chartInput.firstTime === null ? null : Number(chartInput.firstTime) * 1000;
    if (firstTimestampMs !== null && Number.isSafeInteger(firstTimestampMs)) {
      const lastRequested = lastOlderRequestBoundaryRef.current;
      if (lastRequested !== null && firstTimestampMs < lastRequested - 1_000) {
        // A successful prepend extended the domain; the next drag may request
        // the page immediately preceding this new boundary.
        lastOlderRequestBoundaryRef.current = null;
      }
    }
  }, [chartInput.firstTime]);

  useEffect(() => {
    const mainNode = mainContainerRef.current;
    const zNode = zContainerRef.current;
    if (!mainNode || !zNode) return;

    const chartOptions = {
      autoSize: true,
      // Keep the chart canvas clean; the required library credit remains in
      // the application footer rather than over the plot itself.
      layout: { background: { color: "transparent" }, textColor: "#64748b", fontSize: 11, attributionLogo: false },
      grid: {
        vertLines: { color: "rgba(148, 163, 184, 0.12)" },
        horzLines: { color: "rgba(148, 163, 184, 0.16)" },
      },
      crosshair: {
        mode: CrosshairMode.Normal,
        vertLine: { color: "#64748b", width: 1 as const, style: LineStyle.Dashed, labelBackgroundColor: "#334155" },
        horzLine: { color: "#64748b", width: 1 as const, style: LineStyle.Dashed, labelBackgroundColor: "#334155" },
      },
      rightPriceScale: {
        borderColor: "rgba(148, 163, 184, 0.25)",
        scaleMargins: { top: 0.12, bottom: 0 },
      },
      timeScale: {
        borderColor: "rgba(148, 163, 184, 0.25)",
        timeVisible: true,
        secondsVisible: false,
        rightOffset: 2,
        barSpacing: 7,
        minBarSpacing: 0.5,
        fixLeftEdge: false,
        fixRightEdge: false,
        lockVisibleTimeRangeOnResize: true,
        tickMarkFormatter: visibleTimeFormatter,
      },
      localization: { locale: "en-GB", timeFormatter: visibleTimeFormatter },
      handleScale: {
        mouseWheel: true,
        pinch: true,
        axisPressedMouseMove: { time: true, price: true },
        axisDoubleClickReset: { time: true, price: true },
      },
      handleScroll: {
        // Keep the wheel gesture unambiguous: wheel zooms; drag pans.
        mouseWheel: false,
        pressedMouseMove: true,
        horzTouchDrag: true,
        vertTouchDrag: false,
      },
    } as const;

    const main = createChart(mainNode, { ...chartOptions, height: 330 });
    const zChart = createChart(zNode, { ...chartOptions, height: 160 });
    // Whitespace-only anchor series ensure both charts have identical time
    // points without adding synthetic values or affecting either Y scale.
    const mainTimeDomain = main.addSeries(LineSeries, {
      color: "rgba(0,0,0,0)", lineWidth: 1, lastValueVisible: false,
      priceLineVisible: false, crosshairMarkerVisible: false,
    });
    const zTimeDomain = zChart.addSeries(LineSeries, {
      color: "rgba(0,0,0,0)", lineWidth: 1, lastValueVisible: false,
      priceLineVisible: false, crosshairMarkerVisible: false,
    });
    const base = main.addSeries(LineSeries, {
      color: "#0d9488",
      lineWidth: 1,
      lineStyle: LineStyle.Dotted,
      lastValueVisible: false,
      priceLineVisible: false,
      crosshairMarkerVisible: false,
      priceFormat: { type: "custom", minMove: 0.000001, formatter: (price: number) => formatMetric(price, series.unit) },
      autoscaleInfoProvider: (original: () => AutoscaleInfo | null) =>
        nonNegativeAutoscaleInfo(original, logScaleRef.current),
      title: "Seasonal Base",
    });
    const expected = main.addSeries(LineSeries, {
      color: "#7c3aed",
      lineWidth: 2,
      lineStyle: LineStyle.Dashed,
      lastValueVisible: true,
      priceLineVisible: false,
      crosshairMarkerVisible: true,
      priceFormat: { type: "custom", minMove: 0.000001, formatter: (price: number) => formatMetric(price, series.unit) },
      autoscaleInfoProvider: (original: () => AutoscaleInfo | null) =>
        nonNegativeAutoscaleInfo(original, logScaleRef.current),
      title: "Adaptive Expected",
    });
    const observed = main.addSeries(LineSeries, {
      color: "#2563eb",
      lineWidth: 2,
      lastValueVisible: true,
      priceLineVisible: true,
      crosshairMarkerVisible: true,
      priceFormat: { type: "custom", minMove: 0.000001, formatter: (price: number) => formatMetric(price, series.unit) },
      autoscaleInfoProvider: (original: () => AutoscaleInfo | null) =>
        nonNegativeAutoscaleInfo(original, logScaleRef.current),
      title: "Observed",
    });
    const z = zChart.addSeries(LineSeries, {
      color: "#7c3aed",
      lineWidth: 2,
      lastValueVisible: true,
      priceLineVisible: false,
      crosshairMarkerVisible: true,
      title: "Normalized 95% Band Score",
      autoscaleInfoProvider: (original: () => AutoscaleInfo | null): AutoscaleInfo | null => {
        const info = original();
        if (!info?.priceRange) return { priceRange: { minValue: -1.6, maxValue: 1.6 } };
        return {
          ...info,
          priceRange: {
            minValue: Math.min(info.priceRange.minValue, -1.6),
            maxValue: Math.max(info.priceRange.maxValue, 1.6),
          },
        };
      },
    });
    const upperGuide = zChart.addSeries(LineSeries, {
      color: "#d97706",
      lineWidth: 1,
      lineStyle: LineStyle.Dashed,
      lastValueVisible: false,
      priceLineVisible: false,
      crosshairMarkerVisible: false,
    });
    const lowerGuide = zChart.addSeries(LineSeries, {
      color: "#d97706",
      lineWidth: 1,
      lineStyle: LineStyle.Dashed,
      lastValueVisible: false,
      priceLineVisible: false,
      crosshairMarkerVisible: false,
    });
    const zeroGuide = zChart.addSeries(LineSeries, {
      color: "rgba(100, 116, 139, 0.7)",
      lineWidth: 1,
      lastValueVisible: false,
      priceLineVisible: false,
      crosshairMarkerVisible: false,
    });
    const scoreBandUpper = zChart.addSeries(LineSeries, {
      color: "#0d9488",
      lineWidth: 1,
      lineStyle: LineStyle.Dotted,
      lastValueVisible: false,
      priceLineVisible: false,
      crosshairMarkerVisible: false,
    });
    const scoreBandLower = zChart.addSeries(LineSeries, {
      color: "#0d9488",
      lineWidth: 1,
      lineStyle: LineStyle.Dotted,
      lastValueVisible: false,
      priceLineVisible: false,
      crosshairMarkerVisible: false,
    });
    const scoreCriticalUpper = zChart.addSeries(LineSeries, {
      color: "#3b82f6",
      lineWidth: 1,
      lineStyle: LineStyle.Dashed,
      lastValueVisible: false,
      priceLineVisible: false,
      crosshairMarkerVisible: false,
    });
    const scoreCriticalLower = zChart.addSeries(LineSeries, {
      color: "#3b82f6",
      lineWidth: 1,
      lineStyle: LineStyle.Dashed,
      lastValueVisible: false,
      priceLineVisible: false,
      crosshairMarkerVisible: false,
    });
    const bandPrimitive = new PredictionBandPrimitive([]);
    expected.attachPrimitive(bandPrimitive);

    baseSeriesRef.current = base;
    expectedSeriesRef.current = expected;
    observedSeriesRef.current = observed;
    zSeriesRef.current = z;
    zUpperGuideRef.current = upperGuide;
    zLowerGuideRef.current = lowerGuide;
    zZeroGuideRef.current = zeroGuide;
    scoreBandUpperRef.current = scoreBandUpper;
    scoreBandLowerRef.current = scoreBandLower;
    scoreCriticalUpperRef.current = scoreCriticalUpper;
    scoreCriticalLowerRef.current = scoreCriticalLower;
    mainChartRef.current = main;
    zChartRef.current = zChart;
    mainTimeDomainRef.current = mainTimeDomain;
    zTimeDomainRef.current = zTimeDomain;
    bandPrimitiveRef.current = bandPrimitive;

    let syncingTimeRange = false;
    const maybeRequestOlderHistory = (source: IChartApi) => {
      if (!userPointerActiveRef.current || suppressTimeSyncRef.current) return;
      const range = source.timeScale().getVisibleLogicalRange();
      const timeline = timeDomainRef.current;
      if (!range || timeline.length < 2) return;
      // Prefetch before the user reaches the hard left edge. This gives the
      // SQLite page request time to finish while preserving native chart drag.
      const prefetchThreshold = Math.min(40, Math.max(8, timeline.length * 0.05));
      if (Number(range.from) > prefetchThreshold) return;
      const firstTimestampMs = Number(timeline[0]) * 1000;
      if (!Number.isSafeInteger(firstTimestampMs) || firstTimestampMs <= 0) return;
      const lastRequested = lastOlderRequestBoundaryRef.current;
      if (lastRequested !== null && firstTimestampMs >= lastRequested - 1_000) return;
      lastOlderRequestBoundaryRef.current = firstTimestampMs;
      const seriesId = String(series.series_id || "").trim();
      if (seriesId) onNeedOlderHistoryRef.current?.(seriesId, firstTimestampMs);
    };
    const syncRange = (source: IChartApi, target: IChartApi) => {
      if (syncingTimeRange || suppressTimeSyncRef.current) return;
      const range = source.timeScale().getVisibleLogicalRange();
      const current = target.timeScale().getVisibleLogicalRange();
      if (!range) return;
      if (current && Math.abs(Number(current.from) - Number(range.from)) < 0.001 &&
          Math.abs(Number(current.to) - Number(range.to)) < 0.001) {
        maybeRequestOlderHistory(source);
        return;
      }
      syncingTimeRange = true;
      try {
        // Both charts are anchored to the same complete timestamp domain, so
        // logical coordinates are now identical and safe to synchronize.
        target.timeScale().setVisibleLogicalRange(range);
      } finally {
        syncingTimeRange = false;
      }
      maybeRequestOlderHistory(source);
    };
    const syncMainRange = () => syncRange(main, zChart);
    const syncZRange = () => syncRange(zChart, main);
    main.timeScale().subscribeVisibleLogicalRangeChange(syncMainRange);
    zChart.timeScale().subscribeVisibleLogicalRangeChange(syncZRange);

    // Detect native mouse/touch drags on either Lightweight Charts canvas.
    // The range-change callback may run before a bubbled pointermove reaches
    // this container, so we also check the boundary immediately after movement.
    const pointerStarts = new Map<number, { x: number; y: number }>();
    let mouseDragStart: { x: number; y: number } | null = null;
    const markManualRange = () => {
      fitModeRef.current = false;
      setRangePreset("custom");
    };
    const onWheel = () => markManualRange();
    const onPointerDown = (event: PointerEvent) => {
      if (event.button !== 0 && event.pointerType !== "touch") return;
      userPointerActiveRef.current = true;
      pointerStarts.set(event.pointerId, { x: event.clientX, y: event.clientY });
    };
    const onPointerMove = (source: IChartApi) => (event: PointerEvent) => {
      const start = pointerStarts.get(event.pointerId);
      if (!start) return;
      if (Math.hypot(event.clientX - start.x, event.clientY - start.y) >= 3) {
        pointerStarts.delete(event.pointerId);
        markManualRange();
        maybeRequestOlderHistory(source);
      }
    };
    const onPointerEnd = (event: PointerEvent) => {
      pointerStarts.delete(event.pointerId);
      if (!pointerStarts.size && !mouseDragStart) {
        userPointerActiveRef.current = false;
        // Allow another drag to retry if a page was empty or a request failed.
        lastOlderRequestBoundaryRef.current = null;
      }
    };
    const onMouseDown = (event: MouseEvent) => {
      if (event.button !== 0) return;
      userPointerActiveRef.current = true;
      mouseDragStart = { x: event.clientX, y: event.clientY };
    };
    const onMouseMove = (source: IChartApi) => (event: MouseEvent) => {
      if (!mouseDragStart) return;
      if (Math.hypot(event.clientX - mouseDragStart.x, event.clientY - mouseDragStart.y) >= 3) {
        mouseDragStart = null;
        markManualRange();
        maybeRequestOlderHistory(source);
      }
    };
    const onMouseUp = () => {
      mouseDragStart = null;
      if (!pointerStarts.size) {
        userPointerActiveRef.current = false;
        lastOlderRequestBoundaryRef.current = null;
      }
    };
    const mainPointerMove = onPointerMove(main);
    const zPointerMove = onPointerMove(zChart);
    const mainMouseMove = onMouseMove(main);
    const zMouseMove = onMouseMove(zChart);
    for (const [node, pointerMove, mouseMove] of [
      [mainNode, mainPointerMove, mainMouseMove],
      [zNode, zPointerMove, zMouseMove],
    ] as const) {
      node.addEventListener("wheel", onWheel, { passive: true });
      node.addEventListener("pointerdown", onPointerDown, { passive: true });
      node.addEventListener("pointermove", pointerMove, { passive: true });
      node.addEventListener("pointerup", onPointerEnd, { passive: true });
      node.addEventListener("pointercancel", onPointerEnd, { passive: true });
      node.addEventListener("mousedown", onMouseDown, { passive: true });
      node.addEventListener("mousemove", mouseMove, { passive: true });
      node.addEventListener("mouseup", onMouseUp, { passive: true });
    }
    window.addEventListener("mouseup", onMouseUp, true);
    window.addEventListener("pointerup", onPointerEnd, true);

    let crosshairSync = false;
    const mainCrosshair = (param: MouseEventParams<Time>) => {
      if (crosshairSync) return;
      if (typeof param.time !== "number") {
        selectedChartTimeRef.current = latestTimestampRef.current > 0
          ? Number(toChartTime(latestTimestampRef.current)) : null;
        setSelectedPoint(latestPointRef.current);
        setSelectedTimestampMs(latestTimestampRef.current > 0 ? latestTimestampRef.current : null);
        zChart.clearCrosshairPosition();
        return;
      }
      selectedChartTimeRef.current = Number(param.time);
      const point = dataByTimeRef.current.get(Number(param.time));
      if (!point) {
        setSelectedTimestampMs(Math.round(Number(param.time) * 1000));
        setSelectedPoint(null);
        zChart.clearCrosshairPosition();
        return;
      }
      setSelectedTimestampMs(point.timestamp_ms);
      setSelectedPoint(point);
      if (finite(point.s95)) {
        crosshairSync = true;
        zChart.setCrosshairPosition(Math.max(-8, Math.min(8, point.s95)), param.time as UTCTimestamp, z);
        crosshairSync = false;
      } else {
        zChart.clearCrosshairPosition();
      }
    };
    const zCrosshair = (param: MouseEventParams<Time>) => {
      if (crosshairSync) return;
      if (typeof param.time !== "number") {
        selectedChartTimeRef.current = latestTimestampRef.current > 0
          ? Number(toChartTime(latestTimestampRef.current)) : null;
        setSelectedPoint(latestPointRef.current);
        setSelectedTimestampMs(latestTimestampRef.current > 0 ? latestTimestampRef.current : null);
        main.clearCrosshairPosition();
        return;
      }
      selectedChartTimeRef.current = Number(param.time);
      const point = dataByTimeRef.current.get(Number(param.time));
      if (!point) {
        setSelectedTimestampMs(Math.round(Number(param.time) * 1000));
        setSelectedPoint(null);
        main.clearCrosshairPosition();
        return;
      }
      setSelectedTimestampMs(point.timestamp_ms);
      setSelectedPoint(point);
      if (finite(point.expected)) {
        crosshairSync = true;
        main.setCrosshairPosition(point.expected, param.time as UTCTimestamp, expected);
        crosshairSync = false;
      } else {
        main.clearCrosshairPosition();
      }
    };
    main.subscribeCrosshairMove(mainCrosshair);
    zChart.subscribeCrosshairMove(zCrosshair);

    return () => {
      main.unsubscribeCrosshairMove(mainCrosshair);
      zChart.unsubscribeCrosshairMove(zCrosshair);
      main.timeScale().unsubscribeVisibleLogicalRangeChange(syncMainRange);
      zChart.timeScale().unsubscribeVisibleLogicalRangeChange(syncZRange);
      for (const [node, pointerMove, mouseMove] of [
        [mainNode, mainPointerMove, mainMouseMove],
        [zNode, zPointerMove, zMouseMove],
      ] as const) {
        node.removeEventListener("wheel", onWheel);
        node.removeEventListener("pointerdown", onPointerDown);
        node.removeEventListener("pointermove", pointerMove);
        node.removeEventListener("pointerup", onPointerEnd);
        node.removeEventListener("pointercancel", onPointerEnd);
        node.removeEventListener("mousedown", onMouseDown);
        node.removeEventListener("mousemove", mouseMove);
        node.removeEventListener("mouseup", onMouseUp);
      }
      window.removeEventListener("mouseup", onMouseUp, true);
      window.removeEventListener("pointerup", onPointerEnd, true);
      pointerStarts.clear();
      mouseDragStart = null;
      userPointerActiveRef.current = false;
      expected.detachPrimitive(bandPrimitive);
      main.remove();
      zChart.remove();
      mainChartRef.current = null;
      zChartRef.current = null;
      mainTimeDomainRef.current = null;
      zTimeDomainRef.current = null;
      timeDomainRef.current = [];
      suppressTimeSyncRef.current = false;
      baseSeriesRef.current = null;
      expectedSeriesRef.current = null;
      observedSeriesRef.current = null;
      zSeriesRef.current = null;
      zUpperGuideRef.current = null;
      zLowerGuideRef.current = null;
      zZeroGuideRef.current = null;
      scoreBandUpperRef.current = null;
      scoreBandLowerRef.current = null;
      scoreCriticalUpperRef.current = null;
      scoreCriticalLowerRef.current = null;
      bandPrimitiveRef.current = null;
    };
  }, []);

  useEffect(() => {
    const main = mainChartRef.current;
    const zChart = zChartRef.current;
    const base = baseSeriesRef.current;
    const expected = expectedSeriesRef.current;
    const observed = observedSeriesRef.current;
    const z = zSeriesRef.current;
    const zUpper = zUpperGuideRef.current;
    const zLower = zLowerGuideRef.current;
    const zZero = zZeroGuideRef.current;
    const scoreBandUpperData = scoreBandUpperRef.current;
    const scoreBandLowerData = scoreBandLowerRef.current;
    const scoreCriticalUpperData = scoreCriticalUpperRef.current;
    const scoreCriticalLowerData = scoreCriticalLowerRef.current;
    const band = bandPrimitiveRef.current;
    if (!main || !zChart || !base || !expected || !observed || !z || !zUpper || !zLower || !zZero ||
        !scoreBandUpperData || !scoreBandLowerData || !scoreCriticalUpperData || !scoreCriticalLowerData || !band) return;

    const previousRange = timeDomainRef.current.length > 1
      ? getChartTimestampRange(main, timeDomainRef.current)
      : null;
    suppressTimeSyncRef.current = true;
    try {
      base.setData(chartInput.base);
      expected.setData(chartInput.expected);
      observed.setData(chartInput.observed);
      band.setData(chartInput.bands);
      z.setData(chartInput.score);

      // Whitespace anchors give both charts exactly the same ordered time
      // domain, including timestamps where S95 is legitimately unavailable.
      const anchorData = chartInput.timeline.map((time) => ({ time }));
      mainTimeDomainRef.current?.setData(anchorData as any);
      zTimeDomainRef.current?.setData(anchorData as any);

      const guideData = chartInput.timeline.map((time) => ({ time, value: 1.5 }));
      zUpper.setData(guideData);
      zLower.setData(guideData.map((item) => ({ time: item.time, value: -1.5 })));
      zZero.setData(guideData.map((item) => ({ time: item.time, value: 0 })));
      scoreBandUpperData.setData(chartInput.scoreBandUpperData);
      scoreBandLowerData.setData(chartInput.scoreBandLowerData);
      scoreCriticalUpperData.setData(chartInput.scoreCriticalUpperData);
      scoreCriticalLowerData.setData(chartInput.scoreCriticalLowerData);
      timeDomainRef.current = chartInput.timeline;
    } finally {
      suppressTimeSyncRef.current = false;
    }

    if (fitModeRef.current || !previousRange) {
      main.timeScale().fitContent();
      const logicalRange = main.timeScale().getVisibleLogicalRange();
      if (logicalRange) zChart.timeScale().setVisibleLogicalRange(logicalRange);
      else zChart.timeScale().fitContent();
    } else {
      const restored = setChartTimestampRange(main, previousRange, chartInput.timeline);
      if (restored) {
        const logicalRange = main.timeScale().getVisibleLogicalRange();
        if (logicalRange) zChart.timeScale().setVisibleLogicalRange(logicalRange);
      } else {
        main.timeScale().fitContent();
        const logicalRange = main.timeScale().getVisibleLogicalRange();
        if (logicalRange) zChart.timeScale().setVisibleLogicalRange(logicalRange);
      }
    }
  }, [chartInput]);

  useEffect(() => {
    if (!canUseLogScale && logScale) {
      mainChartRef.current?.priceScale("right").applyOptions({ mode: PriceScaleMode.Normal, autoScale: true });
      setLogScale(false);
    }
  }, [canUseLogScale, logScale]);

  useEffect(() => {
    baseSeriesRef.current?.applyOptions({ visible: showBase });
    expectedSeriesRef.current?.applyOptions({ visible: showExpected });
    observedSeriesRef.current?.applyOptions({ visible: showObserved });
    bandPrimitiveRef.current?.setVisibility(show50, show80, show95);
  }, [showObserved, showBase, showExpected, show50, show80, show95]);

  const selected = selectedPoint || latest || null;
  const selectedTimestamp = selectedTimestampMs ?? selected?.timestamp_ms ?? latestObserved?.timestamp_ms ?? null;
  const selectedActual = selectedTimestamp !== null
    ? liveByTime.get(selectedTimestamp) ?? (selected?.timestamp_ms === selectedTimestamp && finite(selected.actual) ? selected.actual : null)
    : null;
  const matched = chartRows.filter((row) => row.actual !== null && (row.point.status === "READY" || row.point.status === "FROZEN_TEST"));
  let absoluteErrorSum = 0;
  let squaredErrorSum = 0;
  let errorSum = 0;
  let actualSum = 0;
  let benchmarkErrorSum = 0;
  let benchmarkFormulaErrorSum = 0;
  let benchmarkActualSum = 0;
  let benchmarkSamples = 0;
  const scoreValues: number[] = [];
  const referenceSigmaValues: number[] = [];
  const adaptationScaleValues: number[] = [];
  const calibrationEffectiveValues: number[] = [];
  let outsideAbove = 0;
  let outsideBelow = 0;
  let hits50 = 0;
  let samples50 = 0;
  let hits80 = 0;
  let samples80 = 0;
  let hits95 = 0;
  let samples95 = 0;
  let scoreRecomputeChecked = 0;
  let scoreRecomputeMismatches = 0;
  let score95ParityChecked = 0;
  let score95ParityMismatches = 0;
  let warningPoints = 0;
  let criticalPoints = 0;
  let seasonalBreakPoints = 0;
  let seasonalBreakAlertPoints = 0;
  let bandExitAlertPoints = 0;
  const alertEpisodeStarts = new Set<number>();
  const relative95BandWidths: number[] = [];
  const upperLower95TailRatios: number[] = [];
  const pastCoverage95Values: number[] = [];
  for (const row of matched) {
    const point = row.point;
    const actual = row.actual as number;
    const error = (point.expected as number) - actual;
    absoluteErrorSum += Math.abs(error);
    squaredErrorSum += error * error;
    errorSum += error;
    actualSum += Math.abs(actual);
    if (finite(point.benchmark_last_week)) {
      benchmarkErrorSum += Math.abs(point.benchmark_last_week - actual);
      benchmarkFormulaErrorSum += Math.abs(error);
      benchmarkActualSum += Math.abs(actual);
      benchmarkSamples += 1;
    }
    if (finite(point.s95)) scoreValues.push(point.s95);
    if (finite(point.sigma)) referenceSigmaValues.push(point.sigma);
    if (finite(point.adaptation_scale)) adaptationScaleValues.push(point.adaptation_scale);
    if (finite(point.calibration_effective_n)) calibrationEffectiveValues.push(point.calibration_effective_n);
    const isWarning = point.anomaly_status === "WARNING";
    const isCritical = point.anomaly_status === "CRITICAL";
    const isOperationalAlert = isWarning || isCritical;
    const isOutside95 = finite(point.lower_95) && finite(point.upper_95)
      && (actual < point.lower_95 || actual > point.upper_95);
    if (isWarning) warningPoints += 1;
    if (isCritical) criticalPoints += 1;
    if (point.seasonal_reference_break === true) seasonalBreakPoints += 1;
    if (isOperationalAlert) {
      if (finite(point.warning_start_ms) && point.warning_start_ms > 0) {
        alertEpisodeStarts.add(point.warning_start_ms);
      }
      if (point.seasonal_reference_break === true) seasonalBreakAlertPoints += 1;
      if (isOutside95) bandExitAlertPoints += 1;
    }
    if (
      finite(point.expected) && point.expected > 0
      && finite(point.lower_95) && finite(point.upper_95)
      && point.lower_95 <= point.expected && point.expected <= point.upper_95
    ) {
      relative95BandWidths.push((point.upper_95 - point.lower_95) / point.expected * 100);
      const lowerTail = point.expected - point.lower_95;
      const upperTail = point.upper_95 - point.expected;
      if (lowerTail > 1e-9 && upperTail >= 0) {
        upperLower95TailRatios.push(upperTail / lowerTail);
      }
    }
    if (finite(point.calibration_coverage95_14d)) {
      pastCoverage95Values.push(point.calibration_coverage95_14d * 100);
    }

    if (finite(point.lower_50) && finite(point.upper_50) && point.lower_50 <= point.upper_50) {
      samples50 += 1;
      if (actual >= point.lower_50 && actual <= point.upper_50) hits50 += 1;
    }
    if (finite(point.lower_80) && finite(point.upper_80) && point.lower_80 <= point.upper_80) {
      samples80 += 1;
      if (actual >= point.lower_80 && actual <= point.upper_80) hits80 += 1;
    }
    if (finite(point.lower_95) && finite(point.upper_95) && point.lower_95 <= point.upper_95) {
      samples95 += 1;
      if (actual >= point.lower_95 && actual <= point.upper_95) hits95 += 1;
      else if (actual > point.upper_95) outsideAbove += 1;
      else outsideBelow += 1;
    }

    // Recompute the signed score from the actual point and exact asymmetric
    // calibration quantiles that were available when the prediction was made.
    if (
      actual >= 0
      && finite(point.expected_log1p)
      && finite(point.calibration_q025)
      && finite(point.calibration_q975)
      && finite(point.s95)
    ) {
      const logError = Math.log1p(actual) - point.expected_log1p;
      const width = logError >= 0 ? Math.abs(point.calibration_q975) : Math.abs(point.calibration_q025);
      if (Math.abs(width) > 1e-9) {
        const recomputedScore = logError / width;
        const tolerance = 1e-8 * Math.max(1, Math.abs(point.s95), Math.abs(recomputedScore));
        scoreRecomputeChecked += 1;
        if (Math.abs(recomputedScore - point.s95) > tolerance) scoreRecomputeMismatches += 1;
      }
    }

    if (
      finite(point.s95)
      && finite(point.lower_95)
      && finite(point.upper_95)
      && point.lower_95 > 0
    ) {
      const rawWithin95 = actual >= point.lower_95 && actual <= point.upper_95;
      const scoreWithin95 = point.s95 >= -1 - 1e-10 && point.s95 <= 1 + 1e-10;
      score95ParityChecked += 1;
      if (rawWithin95 !== scoreWithin95) score95ParityMismatches += 1;
    }
  }
  const coverage50 = samples50 ? hits50 / samples50 * 100 : null;
  const coverage80 = samples80 ? hits80 / samples80 * 100 : null;
  const coverage95 = samples95 ? hits95 / samples95 * 100 : null;
  const bias = actualSum > 1e-12 ? errorSum / actualSum * 100 : null;
  const mae = matched.length ? absoluteErrorSum / matched.length : null;
  const rmse = matched.length ? Math.sqrt(squaredErrorSum / matched.length) : null;
  const wape = actualSum > 1e-12 ? absoluteErrorSum / actualSum * 100 : null;
  const benchmarkWape = benchmarkActualSum > 1e-12 ? benchmarkErrorSum / benchmarkActualSum * 100 : null;
  const formulaBenchmarkWape = benchmarkActualSum > 1e-12 ? benchmarkFormulaErrorSum / benchmarkActualSum * 100 : null;
  const benchmarkImprovement = benchmarkWape !== null && benchmarkWape > 1e-12 && formulaBenchmarkWape !== null
    ? (benchmarkWape - formulaBenchmarkWape) / benchmarkWape * 100
    : null;
  const scoreRecomputeLabel = scoreRecomputeChecked
    ? (scoreRecomputeChecked - scoreRecomputeMismatches) + "/" + scoreRecomputeChecked + " MATCH"
    : "—";
  const score95ParityLabel = score95ParityChecked
    ? (score95ParityChecked - score95ParityMismatches) + "/" + score95ParityChecked + " MATCH"
    : "—";
  const medianScore = median(matched.map((row) => row.point.s95).filter(finite));
  const absScore95 = quantile(scoreValues.map(Math.abs), 0.95);
  const medianCalibrationEffectiveN = median(calibrationEffectiveValues);
  const medianPastCoverage95Pct = median(pastCoverage95Values);
  const medianRelative95BandWidthPct = median(relative95BandWidths);
  const medianUpperLower95TailRatio = median(upperLower95TailRatios);
  const estimatedEffectiveSamplesPer95Tail = medianCalibrationEffectiveN === null
    ? null
    : medianCalibrationEffectiveN * 0.025;
  const bandCoverageAssessment = matched.length < 30 || medianCalibrationEffectiveN === null || medianCalibrationEffectiveN < 30
    ? "INSUFFICIENT INDEPENDENT EVIDENCE"
    : medianPastCoverage95Pct === null
      ? "NO ROLLING COVERAGE EVIDENCE"
      : medianPastCoverage95Pct > 98
        ? "OVER-COVERED · WIDTH REVIEW CANDIDATE"
        : medianPastCoverage95Pct < 92
          ? "UNDER-COVERED · COVERAGE REVIEW"
          : "NEAR 95% TARGET";
  const tailResolutionAssessment = estimatedEffectiveSamplesPer95Tail === null
    ? "UNAVAILABLE"
    : estimatedEffectiveSamplesPer95Tail < 10
      ? "THIN TAIL EVIDENCE · HEURISTIC"
      : "TAIL EVIDENCE DEPTH · HEURISTIC";
  const segments = buildSegmentStats(drawable, liveByTime);
  const selectedHasCalibrated95 = Boolean(
    selected
    && selected.status === "READY"
    && finite(selected.s95)
    && finite(selected.lower_95)
    && finite(selected.upper_95)
    && selected.lower_95 <= selected.upper_95,
  );
  const latestDirection = selectedActual === null
    ? "NO LIVE MATCH"
    : !selectedHasCalibrated95
      ? "CALIBRATION UNAVAILABLE"
      : selectedActual > (selected?.upper_95 as number)
        ? "ABOVE 95% BAND"
        : selectedActual < (selected?.lower_95 as number)
          ? "BELOW 95% BAND"
          : "WITHIN 95% BAND";
  const selectedBandStatus = selectedHasCalibrated95 && selected && finite(selected.s95)
    ? selected.s95 > 1.5
      ? "ABOVE CRITICAL THRESHOLD"
      : selected.s95 < -1.5
        ? "BELOW CRITICAL THRESHOLD"
        : selected.s95 > 1 || selected.s95 < -1
          ? "OUTSIDE EMPIRICAL 95% BAND"
          : "WITHIN EMPIRICAL 95% BAND"
    : "CALIBRATION UNAVAILABLE";
  const selectedDeviationPct = selected && selectedActual !== null && finite(selected.expected) && selected.expected > 0
    ? (selectedActual - selected.expected) / selected.expected * 100
    : null;
  const selectedExcursionDuration = selected && finite(selected.excursion_duration_ms)
    ? formatDurationHours(selected.excursion_duration_ms / 3_600_000)
    : "—";
  const selectedConfidence = selected?.confidence || "LOW";

  const beginRangeSelection = (event: ReactPointerEvent<HTMLDivElement>) => {
    if (event.button !== 0) return;
    const chart = mainChartRef.current;
    if (!chart) return;
    const rect = event.currentTarget.getBoundingClientRect();
    const plotWidth = chart.timeScale().width();
    const x = Math.max(0, Math.min(plotWidth, event.clientX - rect.left));
    const time = chart.timeScale().coordinateToTime(x);
    if (typeof time !== "number") return;
    dragStartRef.current = { time: time as UTCTimestamp, x };
    setBrush({ startX: x, currentX: x });
    event.currentTarget.setPointerCapture(event.pointerId);
  };

  const updateRangeSelection = (event: ReactPointerEvent<HTMLDivElement>) => {
    const start = dragStartRef.current;
    if (!start) return;
    const rect = event.currentTarget.getBoundingClientRect();
    const plotWidth = mainChartRef.current?.timeScale().width() ?? rect.width;
    const currentX = Math.max(0, Math.min(plotWidth, event.clientX - rect.left));
    setBrush({ startX: start.x, currentX });
  };

  const finishRangeSelection = (event: ReactPointerEvent<HTMLDivElement>) => {
    const start = dragStartRef.current;
    const chart = mainChartRef.current;
    if (!start || !chart) {
      dragStartRef.current = null;
      setBrush(null);
      return;
    }
    const rect = event.currentTarget.getBoundingClientRect();
    const plotWidth = chart.timeScale().width();
    const x = Math.max(0, Math.min(plotWidth, event.clientX - rect.left));
    const endTime = chart.timeScale().coordinateToTime(x);
    if (typeof endTime === "number" && Math.abs(endTime - start.time) >= 120) {
      const current = getChartTimestampRange(chart, chartInput.timeline);
      if (current) {
        previousRangeRef.current = current;
        setHasPreviousRange(true);
      }
      const from = Math.min(start.time, endTime) as UTCTimestamp;
      const to = Math.max(start.time, endTime) as UTCTimestamp;
      if (to > from) {
        setChartTimestampRange(chart, { from, to }, chartInput.timeline);
        const logicalRange = chart.timeScale().getVisibleLogicalRange();
        if (logicalRange) zChartRef.current?.timeScale().setVisibleLogicalRange(logicalRange);
        setRangePreset("custom");
        fitModeRef.current = false;
      }
    }
    dragStartRef.current = null;
    setBrush(null);
    setSelectRangeMode(false);
  };

  const cancelRangeSelection = () => {
    dragStartRef.current = null;
    setBrush(null);
  };

  const toggleLogScale = () => {
    if (!canUseLogScale) return;
    const next = !logScale;
    mainChartRef.current?.priceScale("right").applyOptions({
      mode: next ? PriceScaleMode.Logarithmic : PriceScaleMode.Normal,
      autoScale: true,
    });
    setLogScale(next);
  };

  const restorePreviousRange = () => {
    const chart = mainChartRef.current;
    const previous = previousRangeRef.current;
    if (!chart || !previous) return;
    const current = getChartTimestampRange(chart, chartInput.timeline);
    if (!setChartTimestampRange(chart, previous, chartInput.timeline)) return;
    const logicalRange = chart.timeScale().getVisibleLogicalRange();
    if (logicalRange) zChartRef.current?.timeScale().setVisibleLogicalRange(logicalRange);
    previousRangeRef.current = current;
    setHasPreviousRange(Boolean(current));
    setRangePreset("custom");
    fitModeRef.current = false;
  };

  const applyDuration = (durationMs: number | null) => {
    const main = mainChartRef.current;
    const zChart = zChartRef.current;
    if (!main || !zChart) return;
    const currentRange = getChartTimestampRange(main, chartInput.timeline);
    if (currentRange) {
      previousRangeRef.current = currentRange;
      setHasPreviousRange(true);
    }
    setRangePreset(durationMs === null ? "fit" : String(durationMs));
    fitModeRef.current = durationMs === null;
    if (durationMs === null || chartInput.firstTime === null || chartInput.lastTime === null) {
      main.timeScale().fitContent();
      const logicalRange = main.timeScale().getVisibleLogicalRange();
      if (logicalRange) zChart.timeScale().setVisibleLogicalRange(logicalRange);
      else zChart.timeScale().fitContent();
      return;
    }
    const last = Number(chartInput.lastTime) as UTCTimestamp;
    const first = Number(chartInput.firstTime) as UTCTimestamp;
    const from = Math.max(Number(first), Number(last) - durationMs / 1000) as UTCTimestamp;
    const range = { from, to: last };
    if (setChartTimestampRange(main, range, chartInput.timeline)) {
      const logicalRange = main.timeScale().getVisibleLogicalRange();
      if (logicalRange) zChart.timeScale().setVisibleLogicalRange(logicalRange);
    }
  };

  const zoomTime = (factor: number) => {
    const main = mainChartRef.current;
    const zChart = zChartRef.current;
    const range = main ? getChartTimestampRange(main, chartInput.timeline) : null;
    if (!main || !zChart || !range || chartInput.firstTime === null || chartInput.lastTime === null) return;
    const minTime = Number(chartInput.firstTime);
    const maxTime = Number(chartInput.lastTime);
    const start = Number(range.from);
    const end = Number(range.to);
    const center = (start + end) / 2;
    const totalSpan = Math.max(1, maxTime - minTime);
    const nextSpan = Math.min(totalSpan, Math.max(120, (end - start) * factor));
    let from = center - nextSpan / 2;
    let to = center + nextSpan / 2;
    if (from < minTime) { to += minTime - from; from = minTime; }
    if (to > maxTime) { from -= to - maxTime; to = maxTime; }
    from = Math.max(minTime, from);
    const nextRange = { from: from as UTCTimestamp, to: to as UTCTimestamp };
    previousRangeRef.current = range;
    setHasPreviousRange(true);
    fitModeRef.current = false;
    setRangePreset("custom");
    if (setChartTimestampRange(main, nextRange, chartInput.timeline)) {
      const logicalRange = main.timeScale().getVisibleLogicalRange();
      if (logicalRange) zChart.timeScale().setVisibleLogicalRange(logicalRange);
    }
  };

  const zoomPrice = (chart: IChartApi | null, factor: number) => {
    if (!chart || !Number.isFinite(factor) || factor <= 0) return;
    const scale = chart.priceScale("right");
    const range = scale.getVisibleRange();
    if (!range || !finite(range.from) || !finite(range.to) || !(range.to > range.from)) {
      scale.setAutoScale(true);
      return;
    }
    const center = (range.from + range.to) / 2;
    const half = Math.max(1e-9, (range.to - range.from) * factor / 2);
    const minValue = chart === mainChartRef.current
      ? (logScaleRef.current ? Number.MIN_VALUE : 0)
      : -Infinity;
    const from = Math.max(minValue, center - half);
    const to = center + half;
    if (!Number.isFinite(from) || !Number.isFinite(to) || !(to > from)) {
      scale.setAutoScale(true);
      return;
    }
    scale.setAutoScale(false);
    scale.setVisibleRange({ from, to });
  };

  const fitPrice = (chart: IChartApi | null) => {
    chart?.priceScale("right").setAutoScale(true);
  };

  const modelRows = points.length;
  const readyCount = frozenMode ? drawable.length : readyPoints.length;
  const plottedCount = drawable.length;
  const historicalBuild = series.formula_v3_historical_build_metrics || null;
  const historicalCoverageText = [
    typeof historicalBuild?.source_coverage_ratio === "number"
      ? `source coverage ${(historicalBuild.source_coverage_ratio * 100).toFixed(1)}%`
      : null,
    typeof historicalBuild?.ready_coverage_ratio === "number"
      ? `READY coverage ${(historicalBuild.ready_coverage_ratio * 100).toFixed(1)}% of expected slots`
      : null,
    typeof historicalBuild?.observed_ready_ratio === "number"
      ? `${(historicalBuild.observed_ready_ratio * 100).toFixed(1)}% of observed rows READY`
      : null,
  ].filter(Boolean).join(" · ");
  const historyDays = typeof diagnostics.history_context_days === "number" ? Number(diagnostics.history_context_days) : 91;
  const historyRows = typeof diagnostics.historical_context_rows === "number"
    ? Number(diagnostics.historical_context_rows)
    : typeof diagnostics.rows_input === "number" ? Number(diagnostics.rows_input) : null;
  const cacheHit = diagnostics.cache_hit === true;
  const offlineBuild = series.formula_v3_build_metrics || null;

  return (
    <div className={"formula-v3-analysis" + (expanded ? " is-expanded" : "")} data-monitor-series={JSON.stringify({actual: series.points, model: frozenMode ? [] : livePoints})}>
      <div className="formula-v3-analysis-heading">
        <div>
          <strong>{frozenMode ? "FROZEN HISTORICAL V4 · LIVE TEST" : "FORMULA V4 · LIVE WALK-FORWARD"}</strong>
          <span>{modelRows.toLocaleString("en-US")} live matched · {readyCount.toLocaleString("en-US")} live READY · {plottedCount.toLocaleString("en-US")} {isHistoricalPreview ? "saved historical points" : "Expected points"}</span>
          {!frozenMode && historyRows !== null && (
            <small className="formula-v3-history-context">MODEL INPUT HISTORY: {historyDays} days · {historyRows.toLocaleString("en-US")} source rows{cacheHit ? " · checkpoint reused" : " · live walk-forward"}</small>
          )}
        </div>
        <div className={"formula-v3-analysis-status " + (readyCount ? "is-ready" : "is-empty")}>
          {isHistoricalPreview ? "SAVED HISTORICAL BASELINE · LIVE EXTENSION SEPARATE" : frozenMode ? (plottedCount ? "FROZEN TEST CURVE" : "NO FROZEN TEST POINTS") : readyCount ? "MODEL POINTS READY" : plottedCount ? "PROVISIONAL CURVE · NOT READY" : series.formula_v3_status === "shadow_processing" ? "MODEL CALCULATION RUNNING" : series.formula_v3_status === "shadow_error" ? "MODEL CALCULATION FAILED" : "NO MODEL CURVE"}
        </div>
      </div>

      {(readyCount === 0 || isHistoricalPreview) && (
        <div className="formula-v3-analysis-empty">
          <strong>{isHistoricalPreview
            ? "The saved 91-day historical Baseline is displayed immediately while the Live extension advances separately."
            : plottedCount ? "Live Expected curve is provisional; calibrated decisions remain unavailable" : "Observed telemetry is shown independently; Formula V4 model points are not available yet"}</strong>
          <span>{isHistoricalPreview
            ? `Saved artifact ${series.formula_v3_historical_run_id || "from the latest completed Baseline build"}. ${historicalCoverageText ? historicalCoverageText + ". " : ""}It uses actual historical observations and is displayed as the reference curve; it does not claim Live READY or alert readiness.`
            : series.formula_v3_reason || (series.formula_v3_status === "shadow_processing" ? "Formula V4 is calculating in the background from Collector V4 history." : series.formula_v3_status === "shadow_error" ? "Formula V4 calculation failed; see the server log for the exact cause." : "No live Formula V4 point with a finite Expected value is available for this window.")}</span>
          {historyRows !== null && <small>Live history context: {historyRows.toLocaleString("en-US")} rows · {historyDays} days</small>}
          {historicalOverlayCount > 0 && livePoints.length > 0 && (
            <small>Published historical artifact supplies {historicalOverlayCount.toLocaleString("en-US")} visual fallback point(s); these are excluded from Live READY and alert calculations.</small>
          )}
        </div>
      )}

      <div className="formula-v3-analysis-controls" role="group" aria-label="Formula V4 chart time range">
        <span>CHART VIEW</span>
        <button type="button" className={rangePreset === "900000" ? "is-active" : ""} onClick={() => applyDuration(15 * 60_000)}>15m</button>
        <button type="button" className={rangePreset === "3600000" ? "is-active" : ""} onClick={() => applyDuration(60 * 60_000)}>1h</button>
        <button type="button" className={rangePreset === "21600000" ? "is-active" : ""} onClick={() => applyDuration(6 * 60 * 60_000)}>6h</button>
        <button type="button" className={rangePreset === "43200000" ? "is-active" : ""} onClick={() => applyDuration(12 * 60 * 60_000)}>12h</button>
        <button type="button" className={rangePreset === "86400000" ? "is-active" : ""} onClick={() => applyDuration(24 * 60 * 60_000)}>24h</button>
        <button type="button" className={rangePreset === "604800000" ? "is-active" : ""} onClick={() => applyDuration(7 * 24 * 60 * 60_000)}>7d</button>
        <button type="button" className={rangePreset === "fit" ? "is-active" : ""} onClick={() => applyDuration(null)}>Fit</button>
        <button type="button" className={logScale ? "is-active" : ""} aria-pressed={logScale} disabled={!canUseLogScale} title={canUseLogScale ? "Logarithmic Y scale · equal percentage changes use equal vertical distance" : "Log scale requires positive plotted values"} onClick={toggleLogScale}>Log Y</button>
        <button type="button" className={selectRangeMode ? "is-active" : ""} onClick={() => { setSelectRangeMode((value) => !value); cancelRangeSelection(); }}>
          {selectRangeMode ? "Cancel selection" : "Select range"}
        </button>
        {hasPreviousRange && <button type="button" onClick={restorePreviousRange}>Previous range</button>}
        <div className="formula-v3-chart-actions" role="group" aria-label="Chart axis controls">
          <span>VIEW</span>
          <button type="button" title="Zoom time axis in" aria-label="Zoom time axis in" onClick={() => zoomTime(0.7)}>X +</button>
          <button type="button" title="Zoom time axis out" aria-label="Zoom time axis out" onClick={() => zoomTime(1.4)}>X −</button>
          <button type="button" title="Zoom main value axis in" aria-label="Zoom main value axis in" onClick={() => zoomPrice(mainChartRef.current, 0.72)}>Y +</button>
          <button type="button" title="Zoom main value axis out" aria-label="Zoom main value axis out" onClick={() => zoomPrice(mainChartRef.current, 1.38)}>Y −</button>
          <button type="button" title="Fit horizontal axis" onClick={() => applyDuration(null)}>Fit X</button>
          <button type="button" title="Fit main vertical axis" onClick={() => fitPrice(mainChartRef.current)}>Fit Y</button>
          <button type="button" className={expanded ? "is-active" : ""} title="Toggle expanded chart height" aria-pressed={expanded} onClick={() => setExpanded((value) => !value)}>{expanded ? "Compact" : "Expand"}</button>
        </div>
        <span className="formula-v3-analysis-hint">Wheel: zoom X · Drag plot: pan X · Drag value axis: pan/scale Y · Both charts share exact timestamps</span>
      </div>

      <div className="formula-v3-chart-legend">
        <button type="button" aria-pressed={showObserved} onClick={() => setShowObserved((value) => !value)}><i className="observed" />Observed</button>
        <button type="button" aria-pressed={showBase} onClick={() => setShowBase((value) => !value)}><i className="base" />Seasonal Base</button>
        <button type="button" aria-pressed={showExpected} onClick={() => setShowExpected((value) => !value)}><i className="expected" />Adaptive Expected</button>
        <button type="button" aria-pressed={show50} onClick={() => setShow50((value) => !value)}><i className="band50" />50% band</button>
        <button type="button" aria-pressed={show80} onClick={() => setShow80((value) => !value)}><i className="band80" />80% band</button>
        <button type="button" aria-pressed={show95} onClick={() => setShow95((value) => !value)}><i className="band95" />95% band</button>
        <button type="button" aria-pressed={showScore} onClick={() => setShowScore((value) => !value)}><i className="zscore" />S95 score</button>
      </div>

      <div className="formula-v3-main-wrapper">
        <div className="formula-v3-chart-main" ref={mainContainerRef} aria-label="Formula V4 observed, adaptive expected and asymmetric empirical 50, 80 and 95 percent bands" />
        {selectRangeMode && (
          <div
            className="formula-v3-range-select-layer"
            role="application"
            aria-label="Drag to select a time range on the Formula V4 chart"
            onPointerDown={beginRangeSelection}
            onPointerMove={updateRangeSelection}
            onPointerUp={finishRangeSelection}
            onPointerCancel={cancelRangeSelection}
          >
            {brush && (
              <div
                className="formula-v3-range-select-rect"
                style={{
                  left: Math.min(brush.startX, brush.currentX),
                  width: Math.max(1, Math.abs(brush.currentX - brush.startX)),
                }}
              />
            )}
            <span>Drag across the plot to zoom into the selected time range</span>
          </div>
        )}
      </div>
      {showScore && (
        <>
          <div className="formula-v3-z-heading">
            <div className="formula-v3-z-heading-copy">
              <strong>NORMALIZED 95% BAND SCORE · S95</strong>
              <span>Signed forecast error divided by its matching one-sided empirical 95% width · zero is Expected</span>
            </div>
            <div className="formula-v3-score-actions" role="group" aria-label="S95 vertical axis controls">
              <button type="button" title="Zoom S95 value axis in" onClick={() => zoomPrice(zChartRef.current, 0.72)}>Y +</button>
              <button type="button" title="Zoom S95 value axis out" onClick={() => zoomPrice(zChartRef.current, 1.38)}>Y −</button>
              <button type="button" title="Fit S95 value axis" onClick={() => fitPrice(zChartRef.current)}>Fit Y</button>
            </div>
          </div>
          <div className="formula-v3-z-legend" aria-label="Normalized 95 percent band score limits">
            <span><i className="score-band-edge" /> ±1 · empirical 95% band edge</span>
            <span><i className="score-critical-edge" /> ±1.5 · Critical review threshold</span>
            <span><i className="z-center" /> 0 · Expected level</span>
          </div>
        </>
      )}
      <div className="formula-v3-chart-z" ref={zContainerRef} style={{ display: showScore ? "block" : "none" }} aria-label="Normalized 95 percent empirical band score" />

      <section className="formula-v3-crosshair-tooltip" aria-live="polite">
        <div className="formula-v3-crosshair-time">
          <strong>{selectedTimestamp !== null ? formatTime(selectedTimestamp) + " IRAN" : "Move the crosshair over either chart"}</strong>
          <span>{selected?.status || (latestObserved ? "LIVE TELEMETRY ONLY" : "UNKNOWN")} · {selected?.anomaly_status || "NO ALERT"} · {latestDirection}</span>
        </div>
        <div><span>OBSERVED</span><strong>{formatMetric(selectedActual, series.unit)}</strong></div>
        <div><span>EXPECTED</span><strong>{formatMetric(selected?.expected, series.unit)}</strong></div>
        <div><span>DEVIATION FROM EXPECTED</span><strong>{formatPercent(selectedDeviationPct)}</strong></div>
        <div><span>50% EMPIRICAL BAND</span><strong>{formatMetric(selected?.lower_50, series.unit)} — {formatMetric(selected?.upper_50, series.unit)}</strong></div>
        <div><span>80% EMPIRICAL BAND</span><strong>{formatMetric(selected?.lower_80, series.unit)} — {formatMetric(selected?.upper_80, series.unit)}</strong></div>
        <div><span>95% EMPIRICAL BAND</span><strong>{formatMetric(selected?.lower_95, series.unit)} — {formatMetric(selected?.upper_95, series.unit)}</strong></div>
        <div><span>NORMALIZED 95% SCORE</span><strong>{formatNumber(selected?.s95)}</strong></div>
        <div><span>95% BAND DECISION</span><strong>{selectedBandStatus}</strong></div>
        <div><span>EXCURSION DIRECTION / DURATION</span><strong>{selected?.anomaly_direction || "NONE"} · {selectedExcursionDuration}</strong></div>
        <div><span>CONFIDENCE / DATA QUALITY</span><strong>{selectedConfidence} · {selected?.data_quality_status || "UNKNOWN"} · {finite(selected?.confidence_score) ? ((selected?.confidence_score as number) * 100).toFixed(0) + "%" : "—"}</strong></div>
        <div><span>SEASONAL BASE</span><strong>{formatMetric(finite(selected?.base) ? Math.max(0, Math.expm1(selected.base)) : null, series.unit)}</strong></div>
        <div><span>ADAPTIVE LEVEL VS SEASONAL BASE</span><strong>{formatLevelPercent(selected?.level_applied ?? selected?.level)}</strong></div>
        <div><span>ACTIVE ABSOLUTE LEVEL CAP · LOG1P</span><strong>{formatNumber(selected?.level_absolute_cap_log)}</strong></div>
        <div><span>REFERENCE SIGMA · LOG1P</span><strong>{formatNumber(selected?.reference_sigma ?? selected?.sigma)}</strong></div>
        <div><span>ADAPTATION SCALE · LOG1P</span><strong>{formatNumber(selected?.adaptation_scale)}</strong></div>
        <div><span>LOCAL BAND VOLATILITY MULTIPLIER</span><strong>{finite(selected?.band_volatility_multiplier) ? selected.band_volatility_multiplier.toFixed(2) + "×" : "1.00× · WARMUP"}</strong></div>
        <div><span>SHORT / 14D VOLATILITY · LOG1P</span><strong>{formatNumber(selected?.short_volatility_scale)} / {formatNumber(selected?.band_volatility_reference_scale)}</strong></div>
        <div><span>RESIDUAL TO SEASONAL BASE · LOG1P</span><strong>{formatNumber(selected?.residual)}</strong></div>
        <div><span>SEASONAL REFERENCE EVIDENCE</span><strong>{selected?.seasonal_reference_break ? "BREAK" : "WITHIN"} · {formatNumber(selected?.seasonal_reference_score)}</strong></div>
        <div><span>FEED INTEGRITY</span><strong>{selected?.data_quality_status || "UNKNOWN"}{finite(selected?.timestamp_gap_ms) && selected.timestamp_gap_ms > 0 ? " · gap " + Math.round(selected.timestamp_gap_ms / 1000) + "s" : ""}{finite(selected?.flatline_duration_ms) && selected.flatline_duration_ms > 0 ? " · flatline " + formatDurationHours(selected.flatline_duration_ms / 3_600_000) : ""}</strong></div>
        <div><span>CALIBRATION SOURCE</span><strong>{selected?.calibration_source || "—"}</strong></div>
        <div><span>CALIBRATION EFFECTIVE N</span><strong>{finite(selected?.calibration_effective_n) ? formatNumber(selected.calibration_effective_n) : "—"}</strong></div>
        <div><span>PAST 14D EMPIRICAL 95% COVERAGE</span><strong>{finite(selected?.calibration_coverage95_14d) ? (selected.calibration_coverage95_14d * 100).toFixed(1) + "%" : "INSUFFICIENT HISTORY"} · {selected?.calibration_coverage_sample_count_14d ?? 0} prior points</strong></div>
        <div><span>LEVEL RATE-LIMITED SHARE · 24H</span><strong>{finite(selected?.level_rate_limited_fraction_24h) ? (selected.level_rate_limited_fraction_24h * 100).toFixed(1) + "%" : "—"}</strong></div>
        <div><span>ERROR QUANTILES · LOG1P</span><strong>{formatNumber(selected?.calibration_q025)} / {formatNumber(selected?.calibration_q10)} / {formatNumber(selected?.calibration_q25)} · {formatNumber(selected?.calibration_q75)} / {formatNumber(selected?.calibration_q90)} / {formatNumber(selected?.calibration_q975)}</strong></div>
        <div><span>REFERENCES / WEEKS</span><strong>{selected?.reference_count ?? "—"}/42 · {selected?.reference_week_count ?? "—"}/6</strong></div>
        <div><span>LEVEL SAMPLES · CURRENT WINDOW</span><strong>{selected?.level_sample_count ?? "—"}</strong></div>
        <div><span>LEVEL LAST UPDATE</span><strong>{finite(selected?.last_level_update_timestamp_ms) ? formatTime(selected.last_level_update_timestamp_ms) : "NO VALID UPDATE"}</strong></div>
        <div><span>LEVEL STALENESS</span><strong>{finite(selected?.level_staleness_ms) ? formatDurationHours(selected.level_staleness_ms / 3_600_000) : "NO VALID LEVEL"}</strong></div>
        <div><span>LAST-WEEK ACTUAL</span><strong>{formatMetric(selected?.benchmark_last_week, series.unit)}</strong></div>
      </section>

      <>
          <section className="formula-v3-validation" aria-label={"Formula V4 walk-forward evidence for " + series.label}>
            <div className="formula-v3-validation-heading">
              <div><strong>WALK-FORWARD VALIDATION</strong><span>READY predictions compared with actual samples at the same timestamps</span></div>
              <b>{matched.length.toLocaleString("en-US")} samples</b>
            </div>
            <div className="formula-v3-validation-grid">
              <div><span>MAE · ACTUAL UNITS</span><strong>{formatMetric(mae, series.unit)}</strong></div>
              <div><span>RMSE · ACTUAL UNITS</span><strong>{formatMetric(rmse, series.unit)}</strong></div>
              <div><span>WAPE · RELATIVE ERROR</span><strong>{formatPercent(wape)}</strong></div>
              <div><span>WAPE IMPROVEMENT VS LAST WEEK</span><strong>{formatPercent(benchmarkImprovement)}</strong><small>Positive = lower error; negative = higher error · {benchmarkSamples.toLocaleString("en-US")} paired samples · Formula {formatPercent(formulaBenchmarkWape)} vs prior week {formatPercent(benchmarkWape)}</small></div>
              <div><span>BIAS · EXPECTED − ACTUAL</span><strong>{formatPercent(bias)}</strong></div>
              <div><span>INSIDE 50% BAND</span><strong>{formatPercent(coverage50)}</strong><small>{samples50.toLocaleString("en-US")} valid intervals · target 50%</small></div>
              <div><span>INSIDE 80% BAND</span><strong>{formatPercent(coverage80)}</strong><small>{samples80.toLocaleString("en-US")} valid intervals · target 80%</small></div>
              <div><span>INSIDE 95% BAND</span><strong>{formatPercent(coverage95)}</strong><small>{samples95.toLocaleString("en-US")} valid intervals · target 95%</small></div>
              <div><span>S95 RECOMPUTATION</span><strong>{scoreRecomputeLabel}</strong><small>{scoreRecomputeMismatches.toLocaleString("en-US")} mismatch(es) · exact point-in-time signed quantiles</small></div>
              <div><span>RAW ↔ S95 95% PARITY</span><strong>{score95ParityLabel}</strong><small>{score95ParityMismatches.toLocaleString("en-US")} mismatch(es) · raw interval versus −1 ≤ S95 ≤ 1</small></div>
              <div><span>MEDIAN S95</span><strong>{formatNumber(medianScore)}</strong></div>
              <div><span>P95 ABSOLUTE S95</span><strong>{formatNumber(absScore95)}</strong></div>
              <div><span>OUTSIDE 95% · ABOVE / BELOW</span><strong>{outsideAbove} / {outsideBelow}</strong></div>
              <div><span>OPERATIONAL WARNING / CRITICAL POINTS</span><strong>{warningPoints} / {criticalPoints}</strong><small>Point counts; include independent seasonal-reference evidence</small></div>
              <div><span>UNIQUE ALERT EPISODES</span><strong>{alertEpisodeStarts.size}</strong><small>Grouped by the model's warning-start timestamp</small></div>
              <div><span>SEASONAL-BREAK ALERT POINTS</span><strong>{seasonalBreakAlertPoints}</strong><small>Can trigger while Observed remains inside the 95% band · {seasonalBreakPoints} seasonal-break points total</small></div>
              <div><span>95% BAND-EXIT ALERT POINTS</span><strong>{bandExitAlertPoints}</strong><small>Operational alerts caused by an actual 95% interval exit</small></div>
            </div>
          </section>

          <section className="formula-v3-calibration-diagnostics">
            <div className="formula-v3-calibration-heading">
              <div><strong>SEASONAL CALIBRATION & MODEL QUALITY</strong><span>Calibration tiers, uncertainty, band efficiency, and Level stability</span></div>
              <small>Read-only diagnostics · no automatic band adjustment</small>
            </div>
            <div className="formula-v3-calibration-grid">
              <div><span>MEDIAN REFERENCE SIGMA</span><strong>{formatNumber(median(referenceSigmaValues))}</strong><small>Six-week reference dispersion</small></div>
              <div><span>MEDIAN ADAPTATION SCALE</span><strong>{formatNumber(median(adaptationScaleValues))}</strong><small>Detrended local residual scale</small></div>
              <div><span>MEDIAN EFFECTIVE N</span><strong>{formatNumber(medianCalibrationEffectiveN)}</strong><small>Block-adjusted evidence estimate</small></div>
              <div><span>PAST 14D · MEDIAN 95% COVERAGE</span><strong>{formatPercent(medianPastCoverage95Pct)}</strong><small>{bandCoverageAssessment} · nominal target 95%</small></div>
              <div><span>MEDIAN 95% BAND WIDTH / EXPECTED</span><strong>{formatPercent(medianRelative95BandWidthPct)}</strong><small>Full interval width in raw units relative to Expected</small></div>
              <div><span>MEDIAN UPPER / LOWER TAIL WIDTH</span><strong>{formatNumber(medianUpperLower95TailRatio)}</strong><small>Asymmetry ratio · 1.0 means balanced tails</small></div>
              <div><span>ESTIMATED EFFECTIVE SAMPLES PER 95% TAIL</span><strong>{formatNumber(estimatedEffectiveSamplesPer95Tail)}</strong><small>{tailResolutionAssessment} · effective N × 2.5%; not a formal guarantee</small></div>
            </div>
            <div className="formula-v3-slice-table">
              <div className="formula-v3-slice-row is-header"><span>TIME SLICE</span><span>READY</span><span>50% COVERAGE</span><span>80% COVERAGE</span><span>95% COVERAGE</span><span>MEDIAN S95</span></div>
              {segments.map((segment) => (
                <div className="formula-v3-slice-row" key={segment.label}>
                  <span>{segment.label}<small>{formatTime(segment.from)} — {formatTime(segment.to)}</small></span>
                  <span>{segment.count}</span>
                  <span>{formatPercent(segment.coverage50)}</span>
                  <span>{formatPercent(segment.coverage80)}</span>
                  <span>{formatPercent(segment.coverage95)}</span>
                  <span>{formatNumber(segment.medianScore)}</span>
                </div>
              ))}
            </div>
            <small className="formula-v3-calibration-note">The 50%, 80%, and 95% intervals use separate lower/upper empirical forecast-error quantiles. ReferenceSigma does not determine interval width. Over-coverage and thin-tail indicators are diagnostics only: bands are not automatically narrowed. Any width change must pass a separate chronological holdout and block-aware interval-score comparison. Effective sample count is a block-based estimate, not a formal independence guarantee.</small>
          </section>
      </>
      <div className="formula-v3-history-meta">
        <span>History source: <b>Collector V4 Hot/Cold SQLite</b></span>
        <span>Level profile: <b>{levelProfileText}</b></span>
        <span>Source feed: <b>{String(diagnostics.source_feed_status || "UNKNOWN")} · {String(diagnostics.requested_view_feed_scope || "UNKNOWN")}</b></span>
        {finite(diagnostics.source_feed_age_seconds as number) && <span>Feed age: <b>{formatDurationHours(Number(diagnostics.source_feed_age_seconds) / 3600)}</b> · Limit: <b>{finite(diagnostics.source_feed_limit_seconds as number) ? formatDurationHours(Number(diagnostics.source_feed_limit_seconds) / 3600) : "—"}</b></span>}
        <span>Live causal context: <b>{historyDays} days</b></span>
        <span>Live history rows: <b>{historyRows === null ? "—" : historyRows.toLocaleString("en-US")}</b></span>
        <span>Cache: <b>{series.formula_v3_status === "shadow_processing" ? "BACKGROUND RUNNING" : cacheHit ? "HIT · diagnostics restored" : "RECOMPUTED"}</b></span>
        {offlineBuild?.window_start && offlineBuild?.window_end && (
          <span>Offline build window: <b>{offlineBuild.window_start} — {offlineBuild.window_end}</b></span>
        )}
        {typeof offlineBuild?.observed_slots === "number" && (
          <span>Offline READY: <b>{Number(offlineBuild.ready_slots || 0).toLocaleString("en-US")}/{offlineBuild.observed_slots.toLocaleString("en-US")}</b></span>
        )}
        {typeof diagnostics.reference_count_median === "number" && <span>Reference median: <b>{Number(diagnostics.reference_count_median).toFixed(1)}/42</b></span>}
        {typeof diagnostics.level_sample_count_current_median === "number" && <span>Current Level samples median: <b>{Number(diagnostics.level_sample_count_current_median).toFixed(1)}</b></span>}
        {typeof diagnostics.level_staleness_ms_max === "number" && <span>Max Level staleness: <b>{formatDurationHours(Number(diagnostics.level_staleness_ms_max) / 3_600_000)}</b></span>}
        {typeof diagnostics.calibration_sample_count_median === "number" && <span>Calibration median: <b>{Number(diagnostics.calibration_sample_count_median).toFixed(1)}</b></span>}
        {typeof diagnostics.reference_compute_seconds === "number" && <span>Reference compute: <b>{Number(diagnostics.reference_compute_seconds).toFixed(2)}s</b></span>}
      </div>

      <div className="formula-v3-how-it-works">
        <strong>HOW FORMULA V4 BUILDS EACH POINT</strong>
        <span>1 · Seasonal Reference = median of up to 42 strictly past samples from six prior weeks. It is never shifted by Adaptive Level.</span>
        <span>2 · ReferenceSigma = 1.4826 × MAD of those references; it describes seasonal dispersion and does not size the prediction bands.</span>
        <span>3 · Adaptive Expected = Seasonal Base + causal winsorized Level. AdaptationScale comes from detrended residual variation; Level has absolute and per-sample rate limits.</span>
        <span>4 · Seasonal Calibration uses signed log1p forecast errors: same weekday/30-minute bin over 56 days, same time bin over 14 days, then global 14-day fallback. Quantiles are strictly past-only.</span>
        <span>5 · READY requires sufficient reference evidence, enough samples in the current Level window, a fresh Level update, finite 50/80/95 empirical intervals, and block-adjusted calibration evidence. Missing samples are never filled.</span>
      </div>
      <small className="formula-v3-analysis-foot">S95 is a normalized empirical 95% band score, not a Z-score. The score uses the matching upper or lower tail width. Warning/Critical can be triggered by either a persistent 95% band excursion or an independent Seasonal Reference break; therefore operational alerts may exist while the outside-95 count is zero. Persistence uses actual timestamps; thresholds remain replay-calibratable and are not mathematical coverage guarantees.</small>

    </div>
  );
}
