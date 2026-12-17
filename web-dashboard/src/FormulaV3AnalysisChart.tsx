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
  abs_z?: number | null;
  base?: number | null;
  level?: number | null;
  sigma?: number | null;
  residual?: number | null;
  expected_log1p?: number | null;
  value_log1p?: number | null;
  m50?: number | null;
  m80?: number | null;
  outer_band_multiplier?: number | null;
  actual?: number | null;
  reference_count?: number | null;
  reference_week_count?: number | null;
  level_sample_count?: number | null;
  calibration_sample_count?: number | null;
  benchmark_last_week?: number | null;
  status: string;
};
type SeriesInput = {
  series_id?: string | null;
  label: string;
  unit?: string;
  semantic?: string;
  points: ActualPoint[];
  formula_v3_points?: ModelPoint[];
  formula_v3_historical_points?: ModelPoint[];
  formula_v3_historical_run_id?: string | null;
  formula_v3_historical_build_metrics?: BuildMeta | null;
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
  total_build_seconds?: number | null;
};
function withWindowWhitespace<T extends { time: UTCTimestamp }>(
  points: T[],
  fromTime: UTCTimestamp | null,
  toTime: UTCTimestamp | null,
): Array<T | { time: UTCTimestamp }> {
  const result: Array<T | { time: UTCTimestamp }> = [...points];
  const present = new Set(points.map((point) => Number(point.time)));
  if (fromTime !== null && !present.has(Number(fromTime))) result.push({ time: fromTime });
  if (toTime !== null && !present.has(Number(toTime))) result.push({ time: toTime });
  return result.sort((left, right) => Number(left.time) - Number(right.time));
}

type Props = {
  series: SeriesInput;
  mode?: "live" | "frozen";
  requestedWindowHours?: number;
  chartRangeKey?: string;
  onRequestWindowHours?: (hours: number) => void;
  onNavigateWindow?: (direction: -1 | 1) => void;
  windowFromMs?: number | null;
  windowToMs?: number | null;
};
type BandPoint = {
  time: UTCTimestamp;
  timestamp_ms: number;
  lower50: number | null;
  upper50: number | null;
  lower80: number | null;
  upper80: number | null;
};
type RenderPoint = { x: number; lower50: number; upper50: number; lower80: number; upper80: number };
type SegmentStats = {
  label: string;
  from: number;
  to: number;
  count: number;
  coverage50: number | null;
  coverage80: number | null;
  bias: number | null;
  medianZ: number | null;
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
function finite(value: unknown): value is number {
  return typeof value === "number" && Number.isFinite(value);
}

const IMPULSE_DISPLAY_ALPHA = 0.45;
const IMPULSE_DISPLAY_PEAK_THRESHOLD = 5;
const IMPULSE_DISPLAY_MAX_GAP_MS = 180_000;

/**
 * Display-only smoothing for the Shad/Rubika short-term impulse line.
 * Raw model scores and detector event flags remain available for tooltips
 * and audit; the original up/down event flags drive visible event markers.
 */
type ImpulseDisplayPoint =
  | { time: UTCTimestamp; value: number }
  | { time: UTCTimestamp };

function smoothImpulseForDisplay(
  rows: Array<{ point: ModelPoint; time: UTCTimestamp }>,
): ImpulseDisplayPoint[] {
  const output: ImpulseDisplayPoint[] = [];
  let previousSmoothed: number | null = null;
  let previousTimestamp: number | null = null;

  for (const row of rows) {
    const raw = row.point.spike_score;
    if (!finite(raw)) {
      previousSmoothed = null;
      previousTimestamp = null;
      // Preserve a visual break rather than drawing a continuous line across
      // missing model timestamps or source gaps.
      output.push({ time: row.time });
      continue;
    }

    const timestamp = row.point.timestamp_ms;
    const preservePeak = row.point.spike_detected === true ||
      Math.abs(raw) >= IMPULSE_DISPLAY_PEAK_THRESHOLD;
    const continuous = previousTimestamp !== null &&
      timestamp > previousTimestamp &&
      timestamp - previousTimestamp <= IMPULSE_DISPLAY_MAX_GAP_MS;

    let displayed = raw;
    if (preservePeak) {
      // Keep every detector-confirmed event / strong score exact. Reset the
      // smoother so the peak cannot smear into following normal samples.
      previousSmoothed = null;
      previousTimestamp = timestamp;
    } else if (previousSmoothed === null || !continuous) {
      displayed = raw;
      previousSmoothed = raw;
      previousTimestamp = timestamp;
    } else {
      displayed = IMPULSE_DISPLAY_ALPHA * raw +
        (1 - IMPULSE_DISPLAY_ALPHA) * previousSmoothed;
      previousSmoothed = displayed;
      previousTimestamp = timestamp;
    }

    output.push({
      time: row.time,
      value: Math.max(-8, Math.min(8, displayed)),
    });
  }

  return output;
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

class PredictionBandRenderer implements IPrimitivePaneRenderer {
  private readonly segments: RenderPoint[][];
  private readonly show50: boolean;
  private readonly show80: boolean;

  constructor(segments: RenderPoint[][], show50: boolean, show80: boolean) {
    this.segments = segments;
    this.show50 = show50;
    this.show80 = show80;
  }

  draw(): void {}

  drawBackground(target: CanvasRenderingTarget2D): void {
    target.useBitmapCoordinateSpace((scope) => {
      const context = scope.context;
      context.save();
      context.scale(scope.horizontalPixelRatio, scope.verticalPixelRatio);
      for (const segment of this.segments) {
        if (segment.length < 2) continue;
        if (this.show80) {
          const outer = new Path2D();
          outer.moveTo(segment[0].x, segment[0].upper80);
          for (let index = 1; index < segment.length; index += 1) {
            outer.lineTo(segment[index].x, segment[index].upper80);
          }
          for (let index = segment.length - 1; index >= 0; index -= 1) {
            outer.lineTo(segment[index].x, segment[index].lower80);
          }
          outer.closePath();
          context.fillStyle = "rgba(59, 130, 246, 0.13)";
          context.fill(outer);
        }
        if (this.show50) {
          const inner = new Path2D();
          inner.moveTo(segment[0].x, segment[0].upper50);
          for (let index = 1; index < segment.length; index += 1) {
            inner.lineTo(segment[index].x, segment[index].upper50);
          }
          for (let index = segment.length - 1; index >= 0; index -= 1) {
            inner.lineTo(segment[index].x, segment[index].lower50);
          }
          inner.closePath();
          context.fillStyle = "rgba(13, 148, 136, 0.20)";
          context.fill(inner);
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

  constructor(source: PredictionBandPrimitive) {
    this.source = source;
  }

  get isShowing50(): boolean { return this.show50; }
  get isShowing80(): boolean { return this.show80; }

  setVisibility(show50: boolean, show80: boolean): void {
    this.show50 = show50;
    this.show80 = show80;
    this.currentRenderer = this.segments.length
      ? new PredictionBandRenderer(this.segments, show50, show80)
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
    const deltas = points.slice(1)
      .map((point, index) => point.timestamp_ms - points[index].timestamp_ms)
      .filter((value) => value > 0);
    const cadence = median(deltas) ?? 120_000;
    const maxGap = Math.max(120_000, cadence * 1.5);
    const segments: RenderPoint[][] = [];
    let current: RenderPoint[] = [];
    let previousTimestamp: number | null = null;
    const flush = () => {
      if (current.length > 1) segments.push(current);
      current = [];
    };

    for (const point of points) {
      const valid50 = finite(point.lower50) && finite(point.upper50) && point.lower50 <= point.upper50;
      const valid80 = finite(point.lower80) && finite(point.upper80) && point.lower80 <= point.upper80;
      const valid = (!this.show50 || valid50) && (!this.show80 || valid80) && (this.show50 || this.show80);
      if (!valid) {
        flush();
        previousTimestamp = point.timestamp_ms;
        continue;
      }
      if (previousTimestamp !== null && point.timestamp_ms - previousTimestamp > maxGap) flush();
      const x = scale.timeToCoordinate(point.time);
      const lower50 = finite(point.lower50) ? series.priceToCoordinate(point.lower50) : null;
      const upper50 = finite(point.upper50) ? series.priceToCoordinate(point.upper50) : null;
      const lower80 = finite(point.lower80) ? series.priceToCoordinate(point.lower80) : null;
      const upper80 = finite(point.upper80) ? series.priceToCoordinate(point.upper80) : null;
      const coordinatesReady = x !== null &&
        (!this.show50 || (lower50 !== null && upper50 !== null)) &&
        (!this.show80 || (lower80 !== null && upper80 !== null));
      if (!coordinatesReady) {
        flush();
      } else {
        current.push({
          x,
          lower50: lower50 ?? 0,
          upper50: upper50 ?? 0,
          lower80: lower80 ?? 0,
          upper80: upper80 ?? 0,
        });
      }
      previousTimestamp = point.timestamp_ms;
    }
    flush();
    this.segments = segments;
    this.currentRenderer = segments.length
      ? new PredictionBandRenderer(segments, this.show50, this.show80)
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

  setVisibility(show50: boolean, show80: boolean): void {
    this.paneView.setVisibility(show50, show80);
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
    const start = Math.max(0, Math.floor(Number(startTimePoint)));
    const end = Math.min(this.sourceData.length - 1, Math.ceil(Number(endTimePoint)));
    if (end < start) return null;
    let minValue = Number.POSITIVE_INFINITY;
    let maxValue = Number.NEGATIVE_INFINITY;
    for (let index = start; index <= end; index += 1) {
      const point = this.sourceData[index];
      if (this.paneView.isShowing80 && finite(point.lower80)) minValue = Math.min(minValue, point.lower80);
      if (this.paneView.isShowing80 && finite(point.upper80)) maxValue = Math.max(maxValue, point.upper80);
      if (this.paneView.isShowing50 && finite(point.lower50)) minValue = Math.min(minValue, point.lower50);
      if (this.paneView.isShowing50 && finite(point.upper50)) maxValue = Math.max(maxValue, point.upper50);
    }
    return Number.isFinite(minValue) && Number.isFinite(maxValue)
      ? { priceRange: { minValue: Math.max(0, minValue), maxValue } }
      : null;
  }
}

function buildSegmentStats(points: ModelPoint[], actualByTime: Map<number, number>): SegmentStats[] {
  const matched = points.map((point) => ({
    point,
    actual: actualByTime.get(point.timestamp_ms) ?? (finite(point.actual) ? point.actual : null),
  })).filter((item): item is { point: ModelPoint; actual: number } =>
    item.point.status === "READY" && finite(item.point.expected) && finite(item.actual));

  if (!matched.length) return [];
  return Array.from({ length: 3 }, (_, index) => {
    const startIndex = Math.floor(index * matched.length / 3);
    const endIndex = Math.floor((index + 1) * matched.length / 3);
    const rows = matched.slice(startIndex, endIndex);
    let absoluteActual = 0;
    let signedError = 0;
    let hits50 = 0;
    let valid50 = 0;
    let hits80 = 0;
    let valid80 = 0;
    const zValues: number[] = [];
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
      if (finite(point.z)) zValues.push(point.z);
    }
    return {
      label: "Window " + (index + 1),
      from: rows[0].point.timestamp_ms,
      to: rows[rows.length - 1].point.timestamp_ms,
      count: rows.length,
      coverage50: valid50 ? hits50 / valid50 * 100 : null,
      coverage80: valid80 ? hits80 / valid80 * 100 : null,
      bias: absoluteActual > 1e-12 ? signedError / absoluteActual * 100 : null,
      medianZ: median(zValues),
    };
  }).filter((segment) => segment.count > 0);
}

export function FormulaV3AnalysisChart({
  series,
  mode = "live",
  requestedWindowHours,
  chartRangeKey,
  onRequestWindowHours,
  onNavigateWindow,
  windowFromMs,
  windowToMs,
}: Props) {
  const frozenMode = mode === "frozen";
  // Keep the chart's input arrays stable during crosshair/selection state updates.
  // Without memoization, every pointer move recreated chartInput and resetData() ran
  // again, needlessly redrawing both charts and risking a jump in the user's viewport.
  const frozenPoints = useMemo(() => (series.formula_v3_frozen_points || [])
    .filter((point) => Number.isFinite(point.timestamp_ms))
    .sort((a, b) => a.timestamp_ms - b.timestamp_ms), [series.formula_v3_frozen_points]);
  const livePoints = useMemo(() => (series.formula_v3_points || [])
    .filter((point) => Number.isFinite(point.timestamp_ms))
    .sort((a, b) => a.timestamp_ms - b.timestamp_ms), [series.formula_v3_points]);
  // Operational dashboard curves always come from the current live walk-forward
  // evaluation. Immutable Baseline Studio CSV artifacts are never substituted
  // into this chart after a model/configuration change.
  const points = useMemo(
    () => frozenMode ? frozenPoints : livePoints,
    [frozenMode, frozenPoints, livePoints],
  );
  const drawable = useMemo(() => points.filter((point) =>
    (frozenMode ? point.status === "FROZEN_TEST" : point.status === "READY") && finite(point.expected)),
    [points, frozenMode],
  );
  const diagnostics = frozenMode
    ? series.formula_v3_frozen_meta || {}
    : (series.formula_v3_live_meta?.diagnostics as Record<string, unknown> | undefined) || {};
  const hasImpulseSeries = series.series_id === "SHAD_RUBIKA_SESSIONS" ||
    series.series_id === "SHAD_RUBIKA_TRAFFIC";
  const isShadRubikaSeries = hasImpulseSeries;
  const levelParameters = diagnostics.effective_level_parameters as Record<string, unknown> | undefined;
  const levelProfileText = levelParameters &&
    finite(levelParameters.window_hours) &&
    finite(levelParameters.exclusion_hours) &&
    finite(levelParameters.minimum_samples)
    ? `${formatDurationHours(levelParameters.window_hours)} lookback / ${formatDurationHours(levelParameters.exclusion_hours)} excluded / ${Math.round(levelParameters.minimum_samples)} accepted samples minimum`
    : "series profile metadata unavailable";


  const liveByTime = useMemo(() => new Map(
    (series.points || []).filter((point) => Number.isFinite(point.timestamp_ms) && Number.isFinite(point.value))
      .map((point) => [point.timestamp_ms, point.value] as const),
  ), [series.points]);
  const chartRows = useMemo(() => {
    const modelByTime = new Map<number, ModelPoint>();
    for (const point of points) modelByTime.set(point.timestamp_ms, point);
    const allTimes = new Set<number>(frozenMode
      ? points.map((point) => point.timestamp_ms)
      : [...liveByTime.keys(), ...points.map((point) => point.timestamp_ms)]
    );
    return [...allTimes].sort((a, b) => a - b).map((timestamp) => {
      const point: ModelPoint = modelByTime.get(timestamp) || {
        timestamp_ms: timestamp,
        expected: null,
        lower_50: null,
        upper_50: null,
        lower_80: null,
        upper_80: null,
        z: null,
        status: "MODEL_UNAVAILABLE",
      };
      return {
        point,
        actual: liveByTime.get(timestamp) ?? (finite(point.actual) ? point.actual : null),
        time: toChartTime(timestamp),
      };
    });
  }, [points, liveByTime, frozenMode]);
  const latest = frozenMode
    ? (drawable.length ? drawable[drawable.length - 1] : chartRows[chartRows.length - 1]?.point)
    : (chartRows.length ? chartRows[chartRows.length - 1].point : points[points.length - 1]);
  const latestTimestamp = latest?.timestamp_ms ?? 0;
  const pointBandMultiplier = latest?.outer_band_multiplier;
  const diagnosticBandMultiplier = diagnostics.outer_band_multiplier;
  const outerBandMultiplier = finite(pointBandMultiplier)
    ? pointBandMultiplier
    : finite(diagnosticBandMultiplier) ? diagnosticBandMultiplier : 1;
  const chartInput = useMemo(() => {
    const fromTime = typeof windowFromMs === "number" && Number.isFinite(windowFromMs)
      ? toChartTime(windowFromMs) : null;
    const toTime = typeof windowToMs === "number" && Number.isFinite(windowToMs)
      ? toChartTime(windowToMs) : null;
    const dataFirstTime = chartRows[0]?.time ?? null;
    const dataLastTime = chartRows[chartRows.length - 1]?.time ?? null;
    const firstTime = fromTime ?? dataFirstTime;
    const lastTime = toTime ?? dataLastTime;
    return {
      bands: chartRows.filter(({ point }) =>
        finite(point.lower_50) && finite(point.upper_50) &&
        finite(point.lower_80) && finite(point.upper_80)
      ).map(({ point, time }) => ({
        time,
        timestamp_ms: point.timestamp_ms,
        lower50: point.lower_50,
        upper50: point.upper_50,
        lower80: point.lower_80,
        upper80: point.upper_80,
      })),
      expected: withWindowWhitespace(chartRows.filter(({ point }) => finite(point.expected))
        .map(({ point, time }) => ({ time, value: point.expected as number })), fromTime, toTime),
      observed: withWindowWhitespace(chartRows.filter((row) => finite(row.actual))
        .map((row) => ({ time: row.time, value: row.actual as number })), fromTime, toTime),
      z: withWindowWhitespace(chartRows.filter((row) => finite(row.point.z)).map(({ point, time }) => ({
        time,
        value: Math.max(-8, Math.min(8, point.z as number)),
      })), fromTime, toTime),
      spikeScore: hasImpulseSeries
        ? withWindowWhitespace(smoothImpulseForDisplay(chartRows), fromTime, toTime)
        : withWindowWhitespace([], fromTime, toTime),
      spikeUp: withWindowWhitespace(hasImpulseSeries ? chartRows.filter((row) =>
        row.point.spike_detected === true && row.point.spike_direction === "UP" && finite(row.actual)
      ).map(({ actual, time }) => ({ time, value: actual as number })) : [], fromTime, toTime),
      spikeDown: withWindowWhitespace(hasImpulseSeries ? chartRows.filter((row) =>
        row.point.spike_detected === true && row.point.spike_direction === "DOWN" && finite(row.actual)
      ).map(({ actual, time }) => ({ time, value: actual as number })) : [], fromTime, toTime),
      zM50Upper: withWindowWhitespace(chartRows.filter((row) => finite(row.point.m50))
        .map(({ point, time }) => ({ time, value: point.m50 as number })), fromTime, toTime),
      zM50Lower: withWindowWhitespace(chartRows.filter((row) => finite(row.point.m50))
        .map(({ point, time }) => ({ time, value: -(point.m50 as number) })), fromTime, toTime),
      zM80Upper: withWindowWhitespace(chartRows.filter((row) => finite(row.point.m80))
        .map(({ point, time }) => ({ time, value: point.m80 as number })), fromTime, toTime),
      zM80Lower: withWindowWhitespace(chartRows.filter((row) => finite(row.point.m80))
        .map(({ point, time }) => ({ time, value: -(point.m80 as number) })), fromTime, toTime),
      firstTime,
      lastTime,
    };
  }, [chartRows, hasImpulseSeries, windowFromMs, windowToMs]);
  const canUseLogScale = useMemo(() => {
    const chartYValues = [
      // withWindowWhitespace intentionally adds time-only points at the
      // requested window edges. Keep those points in chart series data, but
      // exclude them from Y-scale calculations because they have no value.
      ...chartInput.expected.flatMap((point) => "value" in point ? [point.value] : []),
      ...chartInput.observed.flatMap((point) => "value" in point ? [point.value] : []),
      ...chartInput.bands.flatMap(point => [point.lower50, point.upper50, point.lower80, point.upper80].filter(finite)),
    ];
    return chartYValues.length > 0 && chartYValues.every(value => value > 0);
  }, [chartInput]);

  const mainContainerRef = useRef<HTMLDivElement | null>(null);
  const zContainerRef = useRef<HTMLDivElement | null>(null);
  const mainChartRef = useRef<IChartApi | null>(null);
  const zChartRef = useRef<IChartApi | null>(null);
  const expectedSeriesRef = useRef<ISeriesApi<"Line"> | null>(null);
  const observedSeriesRef = useRef<ISeriesApi<"Line"> | null>(null);
  const spikeUpSeriesRef = useRef<ISeriesApi<"Line"> | null>(null);
  const spikeDownSeriesRef = useRef<ISeriesApi<"Line"> | null>(null);
  const zSeriesRef = useRef<ISeriesApi<"Line"> | null>(null);
  const zSpikeSeriesRef = useRef<ISeriesApi<"Line"> | null>(null);
  const zUpperGuideRef = useRef<ISeriesApi<"Line"> | null>(null);
  const zLowerGuideRef = useRef<ISeriesApi<"Line"> | null>(null);
  const zZeroGuideRef = useRef<ISeriesApi<"Line"> | null>(null);
  const zM50UpperRef = useRef<ISeriesApi<"Line"> | null>(null);
  const zM50LowerRef = useRef<ISeriesApi<"Line"> | null>(null);
  const zM80UpperRef = useRef<ISeriesApi<"Line"> | null>(null);
  const zM80LowerRef = useRef<ISeriesApi<"Line"> | null>(null);
  const bandPrimitiveRef = useRef<PredictionBandPrimitive | null>(null);
  const dataByTimeRef = useRef<Map<number, ModelPoint>>(new Map());
  const latestPointRef = useRef<ModelPoint | null>(latest ?? null);
  const fitModeRef = useRef(true);
  const [selectedPoint, setSelectedPoint] = useState<ModelPoint | null>(latest ?? null);
  const [showObserved, setShowObserved] = useState(true);
  const [showExpected, setShowExpected] = useState(true);
  const [show50, setShow50] = useState(false);
  const [show80, setShow80] = useState(true);
  const [showZ, setShowZ] = useState(true);
  const [logScale, setLogScale] = useState(false);
  const [rangePreset, setRangePreset] = useState("fit");
  const [selectRangeMode, setSelectRangeMode] = useState(false);
  const [brush, setBrush] = useState<{ startX: number; currentX: number } | null>(null);
  const [hasPreviousRange, setHasPreviousRange] = useState(false);
  const dragStartRef = useRef<{ time: UTCTimestamp; x: number } | null>(null);
  const previousRangeRef = useRef<{ from: Time; to: Time } | null>(null);

  useEffect(() => {
    if (typeof requestedWindowHours === "number" && Number.isFinite(requestedWindowHours) && requestedWindowHours > 0) {
      setRangePreset(String(requestedWindowHours * 60 * 60 * 1000));
    }
    // A changed source-window key means new timestamps are about to arrive.
    // Fit the complete newly fetched interval instead of restoring an older
    // viewport over a wider or historical data request.
    if (chartRangeKey) {
      fitModeRef.current = true;
      previousRangeRef.current = null;
      setHasPreviousRange(false);
    }
  }, [requestedWindowHours, chartRangeKey]);

  useEffect(() => {
    dataByTimeRef.current = new Map(chartRows.map(({ point }) => [Number(toChartTime(point.timestamp_ms)), point]));
    latestPointRef.current = latest ?? null;
    if (latest) setSelectedPoint(latest);
  }, [chartRows, latest, latestTimestamp]);

  useEffect(() => {
    const mainNode = mainContainerRef.current;
    const zNode = zContainerRef.current;
    if (!mainNode || !zNode) return;

    const chartOptions = {
      autoSize: true,
      layout: { background: { color: "transparent" }, textColor: "#64748b", fontSize: 11 },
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
        scaleMargins: { top: 0.12, bottom: 0.12 },
      },
      timeScale: {
        borderColor: "rgba(148, 163, 184, 0.25)",
        timeVisible: true,
        secondsVisible: false,
        rightOffset: 2,
        barSpacing: 7,
        fixLeftEdge: false,
        fixRightEdge: false,
        // Lightweight Charts formats axis ticks in the browser's local timezone
        // unless a tick formatter is supplied. Keep axis labels aligned with
        // the Tehran-local crosshair/diagnostic timestamps.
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
        mouseWheel: true,
        pressedMouseMove: true,
        horzTouchDrag: true,
        vertTouchDrag: false,
      },
    } as const;

    const main = createChart(mainNode, {
      ...chartOptions,
      height: 306,
      rightPriceScale: {
        ...chartOptions.rightPriceScale,
        scaleMargins: { top: 0.12, bottom: 0 },
      },
    });
    const zChart = createChart(zNode, { ...chartOptions, height: 180 });
    const expected = main.addSeries(LineSeries, {
      color: "#7c3aed",
      lineWidth: 2,
      lineStyle: LineStyle.Dashed,
      lastValueVisible: true,
      priceLineVisible: false,
      crosshairMarkerVisible: true,
      autoscaleInfoProvider: (original: () => AutoscaleInfo | null) => {
        const info = original();
        if (!info) return null;
        if (!info.priceRange) return info;
        return {
          ...info,
          priceRange: {
            ...info.priceRange,
            minValue: Math.max(0, info.priceRange.minValue),
          },
        };
      },
      priceFormat: { type: "custom", minMove: 0.000001, formatter: (price: number) => formatMetric(price, series.unit) },
    });
    const observed = main.addSeries(LineSeries, {
      color: "#2563eb",
      lineWidth: 2,
      lastValueVisible: true,
      priceLineVisible: true,
      crosshairMarkerVisible: true,
      autoscaleInfoProvider: (original: () => AutoscaleInfo | null) => {
        const info = original();
        if (!info) return null;
        if (!info.priceRange) return info;
        return {
          ...info,
          priceRange: {
            ...info.priceRange,
            minValue: Math.max(0, info.priceRange.minValue),
          },
        };
      },
      priceFormat: { type: "custom", minMove: 0.000001, formatter: (price: number) => formatMetric(price, series.unit) },
    });
    const spikeUp = main.addSeries(LineSeries, {
      color: "#dc2626",
      lineWidth: 1,
      lineVisible: false,
      pointMarkersVisible: true,
      pointMarkersRadius: 5,
      lastValueVisible: false,
      priceLineVisible: false,
      crosshairMarkerVisible: false,
    });
    const spikeDown = main.addSeries(LineSeries, {
      color: "#2563eb",
      lineWidth: 1,
      lineVisible: false,
      pointMarkersVisible: true,
      pointMarkersRadius: 5,
      lastValueVisible: false,
      priceLineVisible: false,
      crosshairMarkerVisible: false,
    });
    const z = zChart.addSeries(LineSeries, {
      color: "#7c3aed",
      lineWidth: 2,
      lastValueVisible: true,
      priceLineVisible: false,
      crosshairMarkerVisible: true,
      title: "Baseline Z-Score",
    });
    const zSpike = zChart.addSeries(LineSeries, {
      color: "#f59e0b",
      lineWidth: 2,
      lineStyle: LineStyle.Dotted,
      lastValueVisible: false,
      priceLineVisible: false,
      crosshairMarkerVisible: false,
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
    const m50Upper = zChart.addSeries(LineSeries, {
      color: "#0d9488",
      lineWidth: 1,
      lineStyle: LineStyle.Dotted,
      lastValueVisible: false,
      priceLineVisible: false,
      crosshairMarkerVisible: false,
    });
    const m50Lower = zChart.addSeries(LineSeries, {
      color: "#0d9488",
      lineWidth: 1,
      lineStyle: LineStyle.Dotted,
      lastValueVisible: false,
      priceLineVisible: false,
      crosshairMarkerVisible: false,
    });
    const m80Upper = zChart.addSeries(LineSeries, {
      color: "#3b82f6",
      lineWidth: 1,
      lineStyle: LineStyle.Dashed,
      lastValueVisible: false,
      priceLineVisible: false,
      crosshairMarkerVisible: false,
    });
    const m80Lower = zChart.addSeries(LineSeries, {
      color: "#3b82f6",
      lineWidth: 1,
      lineStyle: LineStyle.Dashed,
      lastValueVisible: false,
      priceLineVisible: false,
      crosshairMarkerVisible: false,
    });
    const bandPrimitive = new PredictionBandPrimitive([]);
    expected.attachPrimitive(bandPrimitive);

    expectedSeriesRef.current = expected;
    observedSeriesRef.current = observed;
    spikeUpSeriesRef.current = spikeUp;
    spikeDownSeriesRef.current = spikeDown;
    zSeriesRef.current = z;
    zSpikeSeriesRef.current = zSpike;
    zUpperGuideRef.current = upperGuide;
    zLowerGuideRef.current = lowerGuide;
    zZeroGuideRef.current = zeroGuide;
    zM50UpperRef.current = m50Upper;
    zM50LowerRef.current = m50Lower;
    zM80UpperRef.current = m80Upper;
    zM80LowerRef.current = m80Lower;
    mainChartRef.current = main;
    zChartRef.current = zChart;
    bandPrimitiveRef.current = bandPrimitive;

    const syncRange = (source: IChartApi, target: IChartApi) => {
      const range = source.timeScale().getVisibleLogicalRange();
      const current = target.timeScale().getVisibleLogicalRange();
      if (!range) return;
      if (current && Math.abs(current.from - range.from) < 0.05 && Math.abs(current.to - range.to) < 0.05) return;
      target.timeScale().setVisibleLogicalRange(range);
    };
    const syncMainRange = () => syncRange(main, zChart);
    const syncZRange = () => syncRange(zChart, main);
    main.timeScale().subscribeVisibleLogicalRangeChange(syncMainRange);
    zChart.timeScale().subscribeVisibleLogicalRangeChange(syncZRange);

    let crosshairSync = false;
    const mainCrosshair = (param: MouseEventParams<Time>) => {
      if (crosshairSync) return;
      if (typeof param.time !== "number") {
        setSelectedPoint(latestPointRef.current);
        zChart.clearCrosshairPosition();
        return;
      }
      const point = dataByTimeRef.current.get(Number(param.time));
      if (!point) return;
      setSelectedPoint(point);
      if (finite(point.z)) {
        crosshairSync = true;
        zChart.setCrosshairPosition(Math.max(-8, Math.min(8, point.z)), param.time as UTCTimestamp, z);
        crosshairSync = false;
      } else if (finite(point.spike_score) && zSpikeSeriesRef.current) {
        crosshairSync = true;
        zChart.setCrosshairPosition(
          Math.max(-8, Math.min(8, point.spike_score)),
          param.time as UTCTimestamp,
          zSpikeSeriesRef.current,
        );
        crosshairSync = false;
      } else {
        zChart.clearCrosshairPosition();
      }
    };
    const zCrosshair = (param: MouseEventParams<Time>) => {
      if (crosshairSync) return;
      if (typeof param.time !== "number") {
        setSelectedPoint(latestPointRef.current);
        main.clearCrosshairPosition();
        return;
      }
      const point = dataByTimeRef.current.get(Number(param.time));
      if (!point) return;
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
      expected.detachPrimitive(bandPrimitive);
      main.remove();
      zChart.remove();
      mainChartRef.current = null;
      zChartRef.current = null;
      expectedSeriesRef.current = null;
      observedSeriesRef.current = null;
      spikeUpSeriesRef.current = null;
      spikeDownSeriesRef.current = null;
      zSeriesRef.current = null;
      zSpikeSeriesRef.current = null;
      zUpperGuideRef.current = null;
      zLowerGuideRef.current = null;
      zZeroGuideRef.current = null;
      zM50UpperRef.current = null;
      zM50LowerRef.current = null;
      zM80UpperRef.current = null;
      zM80LowerRef.current = null;
      bandPrimitiveRef.current = null;
    };
  }, []);

  useEffect(() => {
    const main = mainChartRef.current;
    const zChart = zChartRef.current;
    const expected = expectedSeriesRef.current;
    const observed = observedSeriesRef.current;
    const spikeUp = spikeUpSeriesRef.current;
    const spikeDown = spikeDownSeriesRef.current;
    const z = zSeriesRef.current;
    const zSpike = zSpikeSeriesRef.current;
    const zUpper = zUpperGuideRef.current;
    const zLower = zLowerGuideRef.current;
    const zZero = zZeroGuideRef.current;
    const zM50Upper = zM50UpperRef.current;
    const zM50Lower = zM50LowerRef.current;
    const zM80Upper = zM80UpperRef.current;
    const zM80Lower = zM80LowerRef.current;
    const band = bandPrimitiveRef.current;
    if (!main || !zChart || !expected || !observed || !spikeUp || !spikeDown || !z || !zSpike ||
        !zUpper || !zLower || !zZero || !zM50Upper || !zM50Lower || !zM80Upper || !zM80Lower || !band) return;

    const previousRange = main.timeScale().getVisibleRange();
    expected.setData(chartInput.expected);
    observed.setData(chartInput.observed);
    spikeUp.setData(chartInput.spikeUp);
    spikeDown.setData(chartInput.spikeDown);
    band.setData(chartInput.bands);
    z.setData(chartInput.z);
    zSpike.setData(chartInput.spikeScore);

    const guideData = chartInput.firstTime !== null && chartInput.lastTime !== null
      ? chartInput.firstTime === chartInput.lastTime
        ? [{ time: chartInput.firstTime, value: 3 }]
        : [
            { time: chartInput.firstTime, value: 3 },
            { time: chartInput.lastTime, value: 3 },
          ]
      : [];
    zUpper.setData(guideData);
    zLower.setData(guideData.map((item) => ({ time: item.time, value: -3 })));
    zZero.setData(guideData.map((item) => ({ time: item.time, value: 0 })));
    zM50Upper.setData(chartInput.zM50Upper);
    zM50Lower.setData(chartInput.zM50Lower);
    zM80Upper.setData(chartInput.zM80Upper);
    zM80Lower.setData(chartInput.zM80Lower);

    if (fitModeRef.current || !previousRange) {
      main.timeScale().fitContent();
      const range = main.timeScale().getVisibleLogicalRange();
      if (range) zChart.timeScale().setVisibleLogicalRange(range);
      // Fit only on the initial load (or explicit user reset). Subsequent
      // polling updates must not keep snapping the user's viewport to all data.
      fitModeRef.current = false;
    } else {
      try {
        main.timeScale().setVisibleRange(previousRange);
      } catch {
        main.timeScale().fitContent();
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
    expectedSeriesRef.current?.applyOptions({ visible: showExpected });
    observedSeriesRef.current?.applyOptions({ visible: showObserved });
    spikeUpSeriesRef.current?.applyOptions({ visible: showObserved });
    spikeDownSeriesRef.current?.applyOptions({ visible: showObserved });
    zM50UpperRef.current?.applyOptions({ visible: show50 });
    zM50LowerRef.current?.applyOptions({ visible: show50 });
    zM80UpperRef.current?.applyOptions({ visible: show80 });
    zM80LowerRef.current?.applyOptions({ visible: show80 });
    bandPrimitiveRef.current?.setVisibility(show50, show80);
  }, [showObserved, showExpected, show50, show80]);

  const selected = selectedPoint || latest || null;
  const selectedActual = selected
    ? liveByTime.get(selected.timestamp_ms) ?? (finite(selected.actual) ? selected.actual : null)
    : null;
  // Validation and coverage diagnostics are independent of the selected crosshair
  // point. Calculate them only when the underlying chart data changes, not on
  // every pointer move / local UI state update.
  const validation = useMemo(() => {
    const matched = chartRows.filter((row) =>
      row.actual !== null &&
      (frozenMode ? row.point.status === "FROZEN_TEST" : row.point.status === "READY") &&
      finite(row.point.expected)
    );
    let absoluteErrorSum = 0;
    let squaredErrorSum = 0;
    let errorSum = 0;
    let actualSum = 0;
    let benchmarkErrorSum = 0;
    let benchmarkFormulaErrorSum = 0;
    let benchmarkActualSum = 0;
    let benchmarkSamples = 0;
    const absZValues: number[] = [];
    const m50Values: number[] = [];
    const m80Values: number[] = [];
    const sigmaValues: number[] = [];
    let outsideAbove = 0;
    let outsideBelow = 0;
    let hits50 = 0;
    let samples50 = 0;
    let hits80 = 0;
    let samples80 = 0;
    let zRecomputeChecked = 0;
    let zRecomputeMismatches = 0;
    let zBand80ParityChecked = 0;
    let zBand80ParityMismatches = 0;
    const spikeRows = chartRows.filter((row) => row.point.spike_detected === true);
    const spikeUpCount = spikeRows.filter((row) => row.point.spike_direction === "UP").length;
    const spikeDownCount = spikeRows.filter((row) => row.point.spike_direction === "DOWN").length;
    const spikeScoreMagnitudes = chartRows.map((row) => row.point.spike_score)
      .filter(finite).map((value) => Math.abs(value));
    const maxAbsSpikeScore = spikeScoreMagnitudes.length ? Math.max(...spikeScoreMagnitudes) : null;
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
      if (finite(point.z)) absZValues.push(Math.abs(point.z));
      if (finite(point.m50)) m50Values.push(point.m50);
      if (finite(point.m80)) m80Values.push(point.m80);
      if (finite(point.sigma)) sigmaValues.push(point.sigma);
      if (finite(point.lower_50) && finite(point.upper_50) && point.lower_50 <= point.upper_50) {
        samples50 += 1;
        if (actual >= point.lower_50 && actual <= point.upper_50) hits50 += 1;
      }
      if (finite(point.lower_80) && finite(point.upper_80) && point.lower_80 <= point.upper_80) {
        samples80 += 1;
        if (actual >= point.lower_80 && actual <= point.upper_80) hits80 += 1;
        else if (actual > point.upper_80) outsideAbove += 1;
        else outsideBelow += 1;
      }
      if (actual >= 0 && finite(point.expected_log1p) && finite(point.sigma) &&
          point.sigma > 0 && finite(point.z)) {
        const recomputedZ = (Math.log1p(actual) - point.expected_log1p) / point.sigma;
        const tolerance = 1e-8 * Math.max(1, Math.abs(point.z), Math.abs(recomputedZ));
        zRecomputeChecked += 1;
        if (Math.abs(recomputedZ - point.z) > tolerance) zRecomputeMismatches += 1;
      }
      if (finite(point.z) && finite(point.m80) &&
          finite(point.lower_80) && finite(point.upper_80) && point.lower_80 > 0) {
        const rawWithin80 = actual >= point.lower_80 && actual <= point.upper_80;
        const zWithin80 = Math.abs(point.z) <= point.m80 + 1e-10;
        zBand80ParityChecked += 1;
        if (rawWithin80 !== zWithin80) zBand80ParityMismatches += 1;
      }
    }
    const coverage50 = samples50 ? hits50 / samples50 * 100 : null;
    const coverage80 = samples80 ? hits80 / samples80 * 100 : null;
    const bias = actualSum > 1e-12 ? errorSum / actualSum * 100 : null;
    const mae = matched.length ? absoluteErrorSum / matched.length : null;
    const rmse = matched.length ? Math.sqrt(squaredErrorSum / matched.length) : null;
    const wape = actualSum > 1e-12 ? absoluteErrorSum / actualSum * 100 : null;
    const benchmarkWape = benchmarkActualSum > 1e-12 ? benchmarkErrorSum / benchmarkActualSum * 100 : null;
    const formulaBenchmarkWape = benchmarkActualSum > 1e-12 ? benchmarkFormulaErrorSum / benchmarkActualSum * 100 : null;
    const benchmarkImprovement = benchmarkWape !== null && benchmarkWape > 1e-12 && formulaBenchmarkWape !== null
      ? (benchmarkWape - formulaBenchmarkWape) / benchmarkWape * 100
      : null;
    return {
      matchedCount: matched.length,
      coverage50,
      coverage80,
      bias,
      mae,
      rmse,
      wape,
      benchmarkWape,
      formulaBenchmarkWape,
      benchmarkImprovement,
      benchmarkSamples,
      zRecomputeChecked,
      zRecomputeMismatches,
      zBand80ParityChecked,
      zBand80ParityMismatches,
      spikeDetectedCount: spikeRows.length,
      spikeUpCount,
      spikeDownCount,
      maxAbsSpikeScore,
      zRecomputeLabel: zRecomputeChecked ? `${zRecomputeChecked - zRecomputeMismatches}/${zRecomputeChecked} MATCH` : "—",
      zBand80ParityLabel: zBand80ParityChecked ? `${zBand80ParityChecked - zBand80ParityMismatches}/${zBand80ParityChecked} MATCH` : "—",
      zMedian: median(matched.map((row) => row.point.z).filter(finite)),
      absZ95: quantile(absZValues, 0.95),
      outsideAbove,
      outsideBelow,
      samples50,
      samples80,
      medianM50: median(m50Values),
      medianM80: median(m80Values),
      medianSigma: median(sigmaValues),
      medianAbsZ: median(absZValues),
    };
  }, [chartRows, frozenMode]);
  const {
    matchedCount, coverage50, coverage80, bias, mae, rmse, wape,
    benchmarkWape, formulaBenchmarkWape, benchmarkImprovement, benchmarkSamples,
    zRecomputeLabel, zBand80ParityLabel, zRecomputeMismatches, zBand80ParityMismatches,
    spikeDetectedCount, spikeUpCount, spikeDownCount, maxAbsSpikeScore,
    zMedian, absZ95,
    outsideAbove, outsideBelow, samples50, samples80,
    medianM50, medianM80, medianSigma, medianAbsZ,
  } = validation;
  const segments = useMemo(() => buildSegmentStats(drawable, liveByTime), [drawable, liveByTime]);
  const latestDirection = selectedActual === null || !selected
    ? "NO LIVE MATCH"
    : selected.status !== "READY" && !finite(selected.upper_80)
      ? selected.status.replace(/_/g, " ")
      : finite(selected.upper_80) && selectedActual > selected.upper_80
        ? "ABOVE OUTER BAND"
        : finite(selected.lower_80) && selectedActual < selected.lower_80
          ? "BELOW OUTER BAND"
          : finite(selected.upper_80) && finite(selected.lower_80)
            ? "WITHIN OUTER BAND"
            : "BANDS NOT READY";
  const selectedZBandStatus = selected && finite(selected.z) && finite(selected.m50) && finite(selected.m80)
    ? Math.abs(selected.z) > 3
      ? Math.abs(selected.z) <= selected.m80
        ? "BEYOND ±3σ · WITHIN OUTER BAND"
        : "BEYOND ±3σ · OUTSIDE OUTER BAND"
      : Math.abs(selected.z) <= selected.m50
        ? "WITHIN 50% CALIBRATED BAND"
        : Math.abs(selected.z) <= selected.m80
          ? "WITHIN OUTER BAND · OUTSIDE 50%"
          : "OUTSIDE OUTER BAND · INSIDE ±3σ GUARDRAIL"
    : selected && finite(selected.z)
      ? "Z AVAILABLE · CALIBRATION WARMUP"
      : "CALIBRATION UNAVAILABLE";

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
      const current = chart.timeScale().getVisibleRange();
      if (current) {
        previousRangeRef.current = current;
        setHasPreviousRange(true);
      }
      const from = Math.min(start.time, endTime) as UTCTimestamp;
      const to = Math.max(start.time, endTime) as UTCTimestamp;
      if (to > from) {
        chart.timeScale().setVisibleRange({ from, to });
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

  // Zoom the shared time axis around the current viewport center. Main and Z
  // charts stay synchronized through their visible-logical-range subscriptions.
  const zoomTime = (direction: 1 | -1) => {
    const main = mainChartRef.current;
    const dataLength = chartRows.length;
    if (!main || dataLength < 2) return;
    const timeScale = main.timeScale();
    const range = timeScale.getVisibleLogicalRange();
    if (!range) return;
    const previous = timeScale.getVisibleRange();
    if (previous) {
      previousRangeRef.current = previous;
      setHasPreviousRange(true);
    }
    const maxIndex = dataLength - 1;
    const currentSpan = Math.max(1, range.to - range.from);
    const nextSpan = Math.min(maxIndex, Math.max(1, currentSpan * (direction > 0 ? 0.75 : 1.33)));
    const center = (range.from + range.to) / 2;
    const from = Math.max(0, Math.min(maxIndex - nextSpan, center - nextSpan / 2));
    timeScale.setVisibleLogicalRange({ from, to: from + nextSpan });
    setRangePreset("custom");
    fitModeRef.current = false;
  };

  const panTime = (direction: -1 | 1) => {
    const main = mainChartRef.current;
    const dataLength = chartRows.length;
    if (!main || dataLength < 2) return;
    const timeScale = main.timeScale();
    const range = timeScale.getVisibleLogicalRange();
    if (!range) return;
    const maxIndex = dataLength - 1;
    const span = Math.min(maxIndex, Math.max(1, range.to - range.from));
    const atEarlierEdge = direction < 0 && range.from <= 1;
    const atLaterEdge = direction > 0 && range.to >= maxIndex - 1;
    if ((atEarlierEdge || atLaterEdge) && onNavigateWindow && isShadRubikaSeries) {
      fitModeRef.current = true;
      onNavigateWindow(direction);
      return;
    }
    const shift = Math.max(1, span * 0.25) * direction;
    const nextFrom = Math.max(0, Math.min(maxIndex - span, range.from + shift));
    const nextTo = nextFrom + span;
    const previous = timeScale.getVisibleRange();
    if (previous) {
      previousRangeRef.current = previous;
      setHasPreviousRange(true);
    }
    timeScale.setVisibleLogicalRange({ from: nextFrom, to: nextTo });
    setRangePreset("custom");
    fitModeRef.current = false;
  };

  const fitVerticalScale = () => {
    mainChartRef.current?.priceScale("right").applyOptions({
      mode: logScale ? PriceScaleMode.Logarithmic : PriceScaleMode.Normal,
      autoScale: true,
    });
    zChartRef.current?.priceScale("right").applyOptions({ autoScale: true });
  };

  const restorePreviousRange = () => {
    const chart = mainChartRef.current;
    const previous = previousRangeRef.current;
    if (!chart || !previous) return;
    const current = chart.timeScale().getVisibleRange();
    chart.timeScale().setVisibleRange(previous);
    previousRangeRef.current = current;
    setHasPreviousRange(Boolean(current));
    setRangePreset("custom");
    fitModeRef.current = false;
  };

  const applyDuration = (durationMs: number | null) => {
    const main = mainChartRef.current;
    const zChart = zChartRef.current;
    if (!main || !zChart) return;
    const currentRange = main.timeScale().getVisibleRange();
    if (currentRange) {
      previousRangeRef.current = currentRange;
      setHasPreviousRange(true);
    }
    setRangePreset(durationMs === null ? "fit" : String(durationMs));
    fitModeRef.current = durationMs === null;
    if (durationMs === null || chartInput.firstTime === null || chartInput.lastTime === null) {
      main.timeScale().fitContent();
      const range = main.timeScale().getVisibleLogicalRange();
      if (range) zChart.timeScale().setVisibleLogicalRange(range);
      return;
    }
    const last = Number(chartInput.lastTime) as UTCTimestamp;
    const first = Number(chartInput.firstTime) as UTCTimestamp;
    const from = Math.max(Number(first), Number(last) - durationMs / 1000) as UTCTimestamp;
    main.timeScale().setVisibleRange({ from, to: last });
  };

  const requestOrApplyDuration = (durationMs: number | null) => {
    if (
      durationMs !== null &&
      isShadRubikaSeries &&
      onRequestWindowHours
    ) {
      const requestedHours = durationMs / (60 * 60 * 1000);
      if (requestedWindowHours === requestedHours) {
        // The source window is already loaded: this click should refit the
        // existing points, not issue a redundant request.
        applyDuration(durationMs);
        return;
      }
      setRangePreset(String(durationMs));
      fitModeRef.current = true;
      onRequestWindowHours(requestedHours);
      return;
    }
    applyDuration(durationMs);
  };

  const modelRows = points.length;
  const historyDays = typeof diagnostics.history_context_days === "number" ? Number(diagnostics.history_context_days) : 84;
  const historyRows = typeof diagnostics.historical_context_rows === "number"
    ? Number(diagnostics.historical_context_rows)
    : typeof diagnostics.rows_input === "number" ? Number(diagnostics.rows_input) : null;
  const cacheHit = diagnostics.cache_hit === true;
  const offlineBuild = series.formula_v3_build_metrics || null;

  return (
    <div className="formula-v3-analysis">
      <div className="formula-v3-analysis-heading">
        <div>
          <strong>{frozenMode ? "FROZEN HISTORICAL V3 · LIVE TEST" : "FORMULA V3 · LIVE WALK-FORWARD"}</strong>
          <span>{modelRows.toLocaleString("en-US")} matched · {drawable.length.toLocaleString("en-US")} {frozenMode ? "test points" : "READY predictions"}</span>
        </div>
        <div className={"formula-v3-analysis-status " + (drawable.length ? "is-ready" : "is-empty")}>{drawable.length ? "MODEL POINTS READY" : "NO READY POINTS"}</div>
      </div>

      {!drawable.length && (
        <div className="formula-v3-analysis-empty">
          <strong>Formula V3 has no READY predictions in this window</strong>
          <span>{series.formula_v3_reason || "The selected source window does not contain enough causal reference, level, or calibration history."}</span>
          {historyRows !== null && <small>Live history context: {historyRows.toLocaleString("en-US")} rows · {historyDays} days</small>}
        </div>
      )}

      <div className="formula-v3-analysis-controls" role="toolbar" aria-label="Formula V3 chart controls">
        <div className="formula-v3-control-group" role="group" aria-label="Time range">
          <span className="formula-v3-control-label">RANGE</span>
          <button type="button" className={rangePreset === "900000" ? "is-active" : ""} aria-pressed={rangePreset === "900000"} title="Show the last 15 minutes" onClick={() => requestOrApplyDuration(15 * 60_000)}>15m</button>
          <button type="button" className={rangePreset === "3600000" ? "is-active" : ""} aria-pressed={rangePreset === "3600000"} title="Show the last hour" onClick={() => requestOrApplyDuration(60 * 60_000)}>1h</button>
          <button type="button" className={rangePreset === "21600000" ? "is-active" : ""} aria-pressed={rangePreset === "21600000"} title="Show the last 6 hours" onClick={() => requestOrApplyDuration(6 * 60 * 60_000)}>6h</button>
          <button type="button" className={rangePreset === "43200000" ? "is-active" : ""} aria-pressed={rangePreset === "43200000"} title="Show the last 12 hours" onClick={() => requestOrApplyDuration(12 * 60 * 60_000)}>12h</button>
          <button type="button" className={rangePreset === "86400000" ? "is-active" : ""} aria-pressed={rangePreset === "86400000"} title="Show the last 24 hours" onClick={() => requestOrApplyDuration(24 * 60 * 60_000)}>24h</button>
          <button type="button" className={rangePreset === "172800000" ? "is-active" : ""} aria-pressed={rangePreset === "172800000"} title="Show the last 2 days" onClick={() => requestOrApplyDuration(2 * 24 * 60 * 60_000)}>2d</button>
          <button type="button" className={rangePreset === "259200000" ? "is-active" : ""} aria-pressed={rangePreset === "259200000"} title="Show the last 3 days" onClick={() => requestOrApplyDuration(3 * 24 * 60 * 60_000)}>3d</button>
          <button type="button" className={rangePreset === "604800000" ? "is-active" : ""} aria-pressed={rangePreset === "604800000"} title="Show the last 7 days" onClick={() => requestOrApplyDuration(7 * 24 * 60 * 60_000)}>7d</button>
          <button type="button" className={rangePreset === "fit" ? "is-active" : ""} aria-pressed={rangePreset === "fit"} title="Fit the complete selected source window in the chart" onClick={() => applyDuration(null)}>Fit window</button>
        </div>

        <div className="formula-v3-control-group" role="group" aria-label="Chart navigation">
          <span className="formula-v3-control-label">NAVIGATE</span>
          <button type="button" onClick={() => panTime(-1)} title="Move the visible time window earlier" aria-label="Pan time window left">←</button>
          <button type="button" onClick={() => panTime(1)} title="Move the visible time window later" aria-label="Pan time window right">→</button>
          {isShadRubikaSeries && onNavigateWindow && (
            <button type="button" onClick={() => onNavigateWindow(-1)} title="Load the previous data-containing source window">Earlier data</button>
          )}
          <button type="button" onClick={() => zoomTime(-1)} title="Zoom out in time" aria-label="Zoom out in time">Zoom −</button>
          <button type="button" onClick={() => zoomTime(1)} title="Zoom in in time" aria-label="Zoom in in time">Zoom +</button>
          <button type="button" onClick={fitVerticalScale} title="Fit the vertical scales on both charts">Fit Y</button>
          {hasPreviousRange && <button type="button" onClick={restorePreviousRange} title="Return to the previous time range">Back</button>}
        </div>

        <div className="formula-v3-control-group" role="group" aria-label="Chart display options">
          <span className="formula-v3-control-label">DISPLAY</span>
          <button type="button" className={logScale ? "is-active" : ""} aria-pressed={logScale} disabled={!canUseLogScale} title={canUseLogScale ? "Logarithmic Y scale · equal percentage changes use equal vertical distance" : "Log scale requires positive plotted values"} onClick={toggleLogScale}>Log Y</button>
          <button type="button" className={selectRangeMode ? "is-active" : ""} aria-pressed={selectRangeMode} title="Select a time range by dragging across the main chart" onClick={() => { setSelectRangeMode((value) => !value); cancelRangeSelection(); }}>
            {selectRangeMode ? "Cancel selection" : "Select range"}
          </button>
        </div>

        <span className="formula-v3-analysis-hint">
          {selectRangeMode
            ? "Selection mode · drag across the main chart to zoom into a time window"
            : "Drag or ←/→ to pan · mouse wheel or Zoom +/− to zoom · drag the price axis to scale · charts share time and crosshair"}
        </span>
      </div>

      <div className="formula-v3-chart-legend" aria-label="Chart series visibility">
        <button type="button" aria-label="Toggle observed series" title="Observed · blue line" aria-pressed={showObserved} onClick={() => setShowObserved((value) => !value)}><i className="observed" />Observed</button>
        <button type="button" aria-label="Toggle expected series" title="Expected · purple dashed line" aria-pressed={showExpected} onClick={() => setShowExpected((value) => !value)}><i className="expected" />Expected</button>
        <button type="button" aria-pressed={show50} title="Show or hide the calibrated 50% band" onClick={() => setShow50((value) => !value)}><i className="band50" />50% band</button>
        <button type="button" aria-pressed={show80} title="Show or hide the outer empirical band" onClick={() => setShow80((value) => !value)}><i className="band80" />Outer band</button>
        <button type="button" aria-pressed={showZ} title="Show or hide the lower Z-Score chart" onClick={() => setShowZ((value) => !value)}><i className="zscore" />Z-Score</button>
        {hasImpulseSeries && <span className="formula-v3-spike-legend"><i className="up" /><i className="down" /> Upward / downward impulse markers</span>}
      </div>

      <div className="formula-v3-main-wrapper">
        <div className="formula-v3-chart-main" ref={mainContainerRef} role="img" aria-label="Main time-series chart with observed values, expected values and calibrated prediction bands" />
        {selectRangeMode && (
          <div
            className="formula-v3-range-select-layer"
            role="application"
            aria-label="Drag to select a time range on the Formula V3 chart"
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
      {showZ && (
        <>
          <div className="formula-v3-z-heading">
            <strong>{hasImpulseSeries ? "BASELINE Z-SCORE + SHORT-TERM IMPULSE" : "WALK-FORWARD Z-SCORE"}</strong>
            <span>{hasImpulseSeries
              ? "Purple · historical Baseline Z  |  Amber · smoothed, past-only local impulse score; raw event detection is preserved"
              : "Dynamic ±m50 / ±effective m80 limits match the bands above; ±3σ remains a separate guardrail"}</span>
          </div>
          <div className="formula-v3-z-legend" aria-label="Z-score reference limits">
            <span><i className="z-m50" /> ±m50 · calibrated 50%</span>
            <span><i className="z-m80" /> ±effective m80 · outer band</span>
            <span><i className="z-guardrail" /> {hasImpulseSeries ? "±3 · Baseline Z guardrail / impulse threshold" : "±3σ · guardrail only"}</span>
            <span><i className="z-center" /> 0 · expected level</span>
            {hasImpulseSeries && <span><i className="z-spike" /> Short-term impulse · ±3 local threshold</span>}
          </div>
        </>
      )}
      <div className="formula-v3-chart-z" ref={zContainerRef} style={{ display: showZ ? "block" : "none" }} role="img" aria-label="Z-Score time-series chart with calibrated m50 and m80 limits and plus or minus three sigma guardrails" />

      <section className="formula-v3-crosshair-tooltip" aria-live="polite">
        <div className="formula-v3-crosshair-time">
          <strong>{selected ? formatTime(selected.timestamp_ms) + " IRAN" : "Move the crosshair over either chart"}</strong>
          <span>{selected?.status || "UNKNOWN"} · {latestDirection}</span>
        </div>
        <div><span>OBSERVED</span><strong>{formatMetric(selectedActual, series.unit)}</strong></div>
        <div><span>EXPECTED</span><strong>{formatMetric(selected?.expected, series.unit)}</strong></div>
        <div><span>50% BAND</span><strong>{formatMetric(selected?.lower_50, series.unit)} — {formatMetric(selected?.upper_50, series.unit)}</strong></div>
        <div><span>OUTER BAND</span><strong>{formatMetric(selected?.lower_80, series.unit)} — {formatMetric(selected?.upper_80, series.unit)}</strong></div>
        <div><span>BASELINE Z-SCORE</span><strong>{formatNumber(selected?.z)}σ</strong></div>
        {hasImpulseSeries && <>
          <div><span>SHORT-TERM IMPULSE</span><strong>{formatNumber(selected?.spike_score)} local σ</strong></div>
          <div><span>{series.series_id === "SHAD_RUBIKA_TRAFFIC" ? "TRAFFIC IMPULSE EVENT" : "SESSION IMPULSE EVENT"}</span><strong>{selected?.spike_detected
            ? (selected.spike_direction === "UP" ? "UPWARD IMPULSE" : "DOWNWARD IMPULSE")
            : "NO IMPULSE DETECTED"}</strong></div>
          <div><span>2-MINUTE CHANGE</span><strong>{finite(selected?.spike_step_log1p) ? formatPercent(Math.expm1(selected?.spike_step_log1p as number) * 100) : "—"}</strong></div>
          <div><span>EXCESS VS RECENT TREND</span><strong>{finite(selected?.spike_deviation_log1p) ? formatPercent(Math.expm1(selected?.spike_deviation_log1p as number) * 100) : "—"}</strong></div>
        </>}
        <div><span>Z VS CALIBRATED LIMITS</span><strong>{selectedZBandStatus}</strong></div>
        <div><span>BASE · LOG1P</span><strong>{formatNumber(selected?.base)}</strong></div>
        <div><span>LEVEL · LOG1P</span><strong>{formatNumber(selected?.level)}</strong></div>
        <div><span>RESIDUAL · LOG1P</span><strong>{formatNumber(selected?.residual)}</strong></div>
        <div><span>SIGMA · LOG1P</span><strong>{formatNumber(selected?.sigma)}</strong></div>
        <div><span>m50 / effective m80</span><strong>{formatNumber(selected?.m50)} / {formatNumber(selected?.m80)}</strong></div>
        <div><span>REFERENCES / WEEKS</span><strong>{selected?.reference_count ?? "—"}/42 · {selected?.reference_week_count ?? "—"}/6</strong></div>
        <div><span>LEVEL SAMPLES</span><strong>{selected?.level_sample_count ?? "—"}</strong></div>
        <div><span>CALIBRATION N</span><strong>{selected?.calibration_sample_count ?? "—"}</strong></div>
        <div><span>LAST-WEEK ACTUAL</span><strong>{formatMetric(selected?.benchmark_last_week, series.unit)}</strong></div>
      </section>

      <>
          <section className="formula-v3-validation" aria-label={"Walk-forward accuracy evidence for " + series.label}>
            <div className="formula-v3-validation-heading">
              <div><strong>WALK-FORWARD VALIDATION</strong><span>READY predictions compared with actual samples at the same timestamps</span></div>
              <b>{matchedCount.toLocaleString("en-US")} samples</b>
            </div>
            <div className="formula-v3-validation-grid">
              <div><span>MAE · ACTUAL UNITS</span><strong>{formatMetric(mae, series.unit)}</strong></div>
              <div><span>RMSE · ACTUAL UNITS</span><strong>{formatMetric(rmse, series.unit)}</strong></div>
              <div><span>WAPE · RELATIVE ERROR</span><strong>{formatPercent(wape)}</strong></div>
              <div><span>VS LAST WEEK · ERROR CHANGE</span><strong>{formatPercent(benchmarkImprovement)}</strong><small>{benchmarkSamples.toLocaleString("en-US")} paired samples · Formula WAPE {formatPercent(formulaBenchmarkWape)} vs prior-week WAPE {formatPercent(benchmarkWape)}</small></div>
              <div><span>BIAS · EXPECTED − ACTUAL</span><strong>{formatPercent(bias)}</strong></div>
              <div><span>INSIDE 50% BAND</span><strong>{formatPercent(coverage50)}</strong><small>{samples50.toLocaleString("en-US")} valid intervals · target 50%</small></div>
              <div><span>INSIDE OUTER BAND</span><strong>{formatPercent(coverage80)}</strong><small>{samples80.toLocaleString("en-US")} valid intervals · observed coverage, not a fixed nominal target</small></div>
              <div><span>Z RECOMPUTE CONSISTENCY</span><strong>{zRecomputeLabel}</strong><small>{zRecomputeMismatches.toLocaleString("en-US")} mismatch(es) · from Actual, Expected log1p and Sigma</small></div>
              <div><span>RAW ↔ Z OUTER-BAND PARITY</span><strong>{zBand80ParityLabel}</strong><small>{zBand80ParityMismatches.toLocaleString("en-US")} mismatch(es) · raw interval versus |Z| ≤ effective m80</small></div>
              <div><span>MEDIAN Z</span><strong>{formatNumber(zMedian)}σ</strong></div>
              <div><span>P95 ABSOLUTE Z</span><strong>{formatNumber(absZ95)}σ</strong></div>
              <div><span>OUTSIDE OUTER BAND · ABOVE / BELOW</span><strong>{outsideAbove} / {outsideBelow}</strong></div>
              {hasImpulseSeries && <div><span>SHORT-TERM IMPULSES · UP / DOWN</span><strong>{spikeDetectedCount} · {spikeUpCount} / {spikeDownCount}</strong><small>Same past-only local impulse detector · max |score| {formatNumber(maxAbsSpikeScore)}σ</small></div>}
            </div>
          </section>

          <section className="formula-v3-calibration-diagnostics">
            <div className="formula-v3-calibration-heading">
              <div><strong>TRAFFIC / SESSIONS CALIBRATION DIAGNOSTICS</strong><span>Temporal slices reveal whether misses are persistent, directional, or concentrated in one part of the window</span></div>
              <small>Read-only · no band or model adjustment</small>
            </div>
            <div className="formula-v3-calibration-grid">
              <div><span>MEDIAN m50</span><strong>{formatNumber(medianM50)}</strong><small>Prior 14-day |Z| quantile</small></div>
              <div><span>MEDIAN EFFECTIVE m80</span><strong>{formatNumber(medianM80)}</strong><small>Prior 14-day q80 × {outerBandMultiplier.toFixed(2)}</small></div>
              <div><span>MEDIAN SIGMA</span><strong>{formatNumber(medianSigma)}</strong><small>Log1p scale</small></div>
              <div><span>MEDIAN |Z|</span><strong>{formatNumber(medianAbsZ)}</strong><small>Absolute model deviation</small></div>
            </div>
            <div className="formula-v3-slice-table">
              <div className="formula-v3-slice-row is-header"><span>TIME SLICE</span><span>READY</span><span>50% COVERAGE</span><span>OUTER COVERAGE</span><span>BIAS</span><span>MEDIAN Z</span></div>
              {segments.map((segment) => (
                <div className="formula-v3-slice-row" key={segment.label}>
                  <span>{segment.label}<small>{formatTime(segment.from)} — {formatTime(segment.to)}</small></span>
                  <span>{segment.count}</span>
                  <span>{formatPercent(segment.coverage50)}</span>
                  <span>{formatPercent(segment.coverage80)}</span>
                  <span>{formatPercent(segment.bias)}</span>
                  <span>{formatNumber(segment.medianZ)}σ</span>
                </div>
              ))}
            </div>
            <small className="formula-v3-calibration-note">m50 and the base q80 are computed only from strictly prior calibration samples. The outer interval applies the configured per-series multiplier to q80; source observations, Expected, Sigma, raw Z, the 50% band and readiness gates are unchanged.</small>
          </section>
      </>

      <div className="formula-v3-history-meta">
        <span>History source: <b>Collector V4 Hot/Cold SQLite</b></span>
        <span>Live causal context: <b>{historyDays} days</b></span>
        <span>Live history rows: <b>{historyRows === null ? "—" : historyRows.toLocaleString("en-US")}</b></span>
        <span>Cache: <b>{cacheHit ? "HIT · diagnostics restored" : "RECOMPUTED"}</b></span>
        {typeof diagnostics.cache_model_revision === "number" && <span>Model revision: <b>r{diagnostics.cache_model_revision}</b></span>}
        {typeof diagnostics.formula_config_sha256 === "string" && <span>Config fingerprint: <b>{diagnostics.formula_config_sha256.slice(0, 12)}</b></span>}
        <span>Dashboard source: <b>current Collector V4 recomputation · saved artifacts excluded</b></span>
        {offlineBuild?.window_start && offlineBuild?.window_end && (
          <span>Offline build window: <b>{offlineBuild.window_start} — {offlineBuild.window_end}</b></span>
        )}
        {typeof offlineBuild?.observed_slots === "number" && (
          <span>Offline READY: <b>{Number(offlineBuild.ready_slots || 0).toLocaleString("en-US")}/{offlineBuild.observed_slots.toLocaleString("en-US")}</b></span>
        )}
        {typeof diagnostics.reference_count_median === "number" && <span>Reference median: <b>{Number(diagnostics.reference_count_median).toFixed(1)}/42</b></span>}
        {typeof diagnostics.level_sample_count_median === "number" && <span>Level median: <b>{Number(diagnostics.level_sample_count_median).toFixed(1)}</b></span>}
        {typeof diagnostics.calibration_sample_count_median === "number" && <span>Calibration median: <b>{Number(diagnostics.calibration_sample_count_median).toFixed(1)}</b></span>}
        <span>Outer-band coefficient: <b>{outerBandMultiplier.toFixed(2)}×</b></span>
        {typeof diagnostics.reference_compute_seconds === "number" && <span>Reference compute: <b>{Number(diagnostics.reference_compute_seconds).toFixed(2)}s</b></span>}
      </div>

      <div className="formula-v3-how-it-works">
        <strong>HOW FORMULA V3 BUILDS EACH POINT</strong>
        <span>1 · Weekly Base = median of up to 42 exact historical references (six prior weeks × seven nearby 2-minute slots).</span>
        <span>2 · Sigma = max(1.4826 × MAD of those references, 0.07), in log1p space.</span>
        <span>3 · Adaptive Level = median of accepted causal residuals. Active series profile: {levelProfileText}. Expected = Base + Level.</span>
        <span>4 · Z = (log1p(Actual) − Expected in log1p space) ÷ Sigma. Base m50/q80 use strictly prior 14-day |Z|; only the outer q80 is widened per Series.</span>
        <span>5 · READY requires at least 95% of expected calibration samples. Missing or gapped source points are not filled.</span>
      </div>
      <small className="formula-v3-analysis-foot">Prediction bands are rendered from their actual calculated limits. On the Z chart, ±m50 and ±effective m80 are the standardized equivalents of the inner and per-series outer bands; ±3σ remains a separate guardrail. Z recompute and raw↔outer-band parity diagnostics verify point alignment. Only the outer interval is widened; observed values, Expected, Sigma and raw Z are not rescaled.</small>
    </div>
  );
}
