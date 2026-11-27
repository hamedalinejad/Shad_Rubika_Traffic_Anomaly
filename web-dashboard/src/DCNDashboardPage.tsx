import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { AlertCircle, RefreshCw, Search, Waves } from "lucide-react";
import { errorMessage, fetchBaselineCurves, fetchDcnDashboard, fetchMciWanDashboard, fetchSourceDashboard } from "./api/client";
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
  sigma?: number | null;
  cycle_count?: number | null;
  band_type?: "robust_3sigma" | "legacy_p10_p90" | "none";
  slot_timestamp_ms: number;
  slot_offset_ms: number;
};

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
  baseline_quality?: {
    algorithm?: string | null;
    algorithm_version?: number | null;
    selected_period?: string | null;
    weekday_policy?: string | null;
    value_transform?: string | null;
    source_interval_seconds?: number | null;
    window_requested_days?: number | null;
    window_effective_days?: number | null;
    window_effective_sample_coverage_ratio?: number | null;
    window_coverage_warning?: boolean;
    ready_slots?: number | null;
    total_slots?: number | null;
    ready_ratio?: number | null;
    cycle_count_median?: number | null;
    minimum_independent_cycles?: number | null;
    source_slot_coverage_ratio?: number | null;
    baseline_slot_coverage_ratio?: number | null;
  } | null;
  baseline_legacy?: boolean;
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

function Chart({
  series,
  bands = { outer: false, inner: false, median: false },
  thresholds = { abovePercent: null, belowPercent: null },
}: {
  series: DcnSeries[];
  bands?: BandVisibility;
  thresholds?: BaselineThresholds;
}) {
  const thresholdsEnabled = thresholds.abovePercent !== null || thresholds.belowPercent !== null;
  const baselineVisible = bands.outer || bands.inner || bands.median || thresholdsEnabled;
  const safeSeries = series.map((item) => ({
    ...item,
    points: item.points.filter((point) => Number.isFinite(point.timestamp_ms) && Number.isFinite(point.value)),
    baseline_points: (item.baseline_points || []).filter((point) => Number.isFinite(point.timestamp_ms) && Number.isFinite(point.value)),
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
  const drawable = safeSeries.filter((item) => item.points.length > 0 || (baselineVisible && (item.baseline_points?.length || 0) > 0));
  if (!drawable.length) {
    const reasons = [...new Set(series.map((item) => item.reason || item.baseline_reason).filter(Boolean))];
    return (
      <div className="dcn-empty-chart">
        <div>
          <strong>No live samples or READY Baseline slots in this window</strong>
          <div>{reasons[0] || "The source is registered, but neither live samples nor a usable active Baseline slot is available."}</div>
        </div>
      </div>
    );
  }

  const all = drawable.flatMap((item) => [
    ...item.points,
    ...(baselineVisible ? item.baseline_points || [] : []),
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
      ...item.points.map((point) => point.value),
      ...(bands.median ? (item.baseline_points || []).map((point) => point.value) : []),
      ...(bands.outer ? (item.baseline_points || []).flatMap((point) => [
        ...(Number.isFinite(point.low_value) ? [Number(point.low_value)] : []),
        ...(Number.isFinite(point.high_value) ? [Number(point.high_value)] : []),
      ]) : []),
      ...(bands.inner ? (item.baseline_points || []).flatMap((point) => [
        ...(Number.isFinite(point.inner_low_value) ? [Number(point.inner_low_value)] : []),
        ...(Number.isFinite(point.inner_high_value) ? [Number(point.inner_high_value)] : []),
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
          <div>Enable a Baseline layer or wait for finite live samples.</div>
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
  const left = 62;
  const top = 14;
  const width = 870;
  const height = 184;
  const xAt = (timestamp: number) =>
    left + (maxTime === minTime ? width : ((timestamp - minTime) / (maxTime - minTime)) * width);
  const yAt = (value: number) => top + height - ((value - minValue) / (maxValue - minValue)) * height;
  const yTicks = Array.from({ length: 5 }, (_, index) => minValue + ((maxValue - minValue) * index) / 4);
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

  const linePath = (points: Array<{ timestamp_ms: number; value: number }>) => {
    const ordered = [...points].sort((a, b) => a.timestamp_ms - b.timestamp_ms);
    const intervals = ordered.slice(1)
      .map((point, index) => point.timestamp_ms - ordered[index].timestamp_ms)
      .filter((interval) => Number.isFinite(interval) && interval > 0)
      .sort((a, b) => a - b);
    const typicalInterval = intervals.length
      ? intervals[Math.floor((intervals.length - 1) / 2)]
      : null;
    const maxContinuousGap = typicalInterval !== null ? typicalInterval * 2.5 : null;
    const segments: Array<Array<{ timestamp_ms: number; value: number }>> = [];
    let current: Array<{ timestamp_ms: number; value: number }> = [];
    for (const point of ordered) {
      const previous = current[current.length - 1];
      if (
        previous &&
        maxContinuousGap !== null &&
        point.timestamp_ms - previous.timestamp_ms > maxContinuousGap
      ) {
        if (current.length) segments.push(current);
        current = [];
      }
      current.push(point);
    }
    if (current.length) segments.push(current);
    return segments.map((segment) => segment.map((point, index) =>
      (index === 0 ? "M" : "L") + xAt(point.timestamp_ms).toFixed(2) + "," + yAt(point.value).toFixed(2)
    ).join(" ")).join(" ");
  };

  return (
    <svg className="dcn-chart" viewBox="0 0 960 238" role="img" aria-label="Live telemetry with active Baseline median overlay">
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
        <text className="dcn-chart-axis" key={index} x={xAt(value)} y={top + height + 19} textAnchor={index === 0 ? "start" : index === 2 ? "end" : "middle"}>
          {timeLabel(value)}
        </text>
      ))}
      {drawable.map((item, index) => {
        const points = item.baseline_points || [];
        if (!points.length) return null;
        const key = item.series_id || item.itemid || item.label;
        const outerPath = bands.outer ? bandPath(points, "low_value", "high_value") : "";
        const innerPath = bands.inner ? bandPath(points, "inner_low_value", "inner_high_value") : "";
        return (
          <g key={key + "-baseline-" + index}>
            {outerPath && <path d={outerPath} fill="#60a5fa" fillOpacity="0.15" stroke="none"><title>{points.some((point) => point.band_type === "robust_3sigma") ? "Robust weighted-MAD envelope · ±3σ (visual only; not a 99.7% coverage guarantee)" : "Legacy Baseline range · P10–P90 (central 80%)"}</title></path>}
            {innerPath && <path d={innerPath} fill="#0d9488" fillOpacity="0.22" stroke="none"><title>Inner Baseline range · P25–P75 (central 50%)</title></path>}
            {bands.median && <path d={linePath(points)} fill="none" stroke="#c026d3" strokeWidth="2.5" strokeDasharray="7 4" strokeLinecap="round" strokeLinejoin="round" opacity="0.96">
              <title>Active Baseline median · {item.baseline_id || "active version"} · {points.length} READY slots</title>
            </path>}
          </g>
        );
      })}
      {drawable.map((item, index) => {
        const points = item.points;
        if (!points.length) return null;
        return (
          <path
            key={(item.series_id || item.itemid || item.label) + "-live-" + index}
            className="dcn-chart-line"
            d={linePath(points)}
            stroke={LINE_COLORS[index % LINE_COLORS.length]}
            strokeWidth="2.1"
            fill="none"
          >
            <title>{item.label}: {points.length} live points · latest {numberLabel([...points].sort((a, b) => a.timestamp_ms - b.timestamp_ms)[points.length - 1].value)}</title>
          </path>
        );
      })}
      {thresholdsEnabled && thresholdSeries.map((line, index) => {
        const abovePath = line.above.length ? linePath(line.above) : "";
        const belowPath = line.below.length ? linePath(line.below) : "";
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
      ) : (
        <>
          <Chart series={visible} bands={{ outer: false, inner: false, median: true }} />
          {visible.some((item) => (item.baseline_points || []).length > 0) && (
            <div className="dcn-baseline-legend">
              <i /> ACTIVE BASELINE MEDIAN · {visible.find((item) => item.baseline_quality?.algorithm_version)
                ? "v" + visible.find((item) => item.baseline_quality?.algorithm_version)?.baseline_quality?.algorithm_version
                : "LEGACY"}
            </div>
          )}
        </>
      )}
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

type QueryAnalyticsProps = { panels: DcnPanel[]; search: string; pointLimit: string };

/** One independent live chart per unique collected series; repeated panel references are deduplicated. */
function QueryAnalytics({ panels, search, pointLimit }: QueryAnalyticsProps) {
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
  const [thresholdInputBySeries, setThresholdInputBySeries] = useState<Record<string, ThresholdInput>>({});
  const activeBaselineCount = new Set(queryCards
    .filter(({ series }) => series.series_id && String(series.baseline_status || "").startsWith("active"))
    .map(({ series }) => series.series_id)).size;
  const baselineNoReadyCount = new Set(queryCards
    .filter(({ series }) => series.series_id && series.baseline_status === "active_no_ready_slots")
    .map(({ series }) => series.series_id)).size;
  const baselineNoTimestampCount = new Set(queryCards
    .filter(({ series }) => series.series_id && series.baseline_status === "active_no_requested_timestamps")
    .map(({ series }) => series.series_id)).size;
  const baselineUnavailableCount = new Set(queryCards
    .filter(({ series }) => series.series_id && (!series.baseline_status || series.baseline_status === "unavailable"))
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
        <div><i className="query-dot query-dot-baseline" /><strong>{activeBaselineCount}</strong><span>Active Baselines</span></div>
        <div><i className="query-dot query-dot-empty" /><strong>{baselineNoReadyCount}</strong><span>Active · no READY slots in view</span></div>
        <div><i className="query-dot query-dot-muted" /><strong>{baselineNoTimestampCount}</strong><span>Active · waiting for live timestamps</span></div>
        <div><i className="query-dot query-dot-muted" /><strong>{baselineUnavailableCount}</strong><span>Unavailable</span></div>
        <small>Last {pointLimit} points per series · Auto-refresh every 30 seconds</small>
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
            const hasInnerQuantiles = (series.baseline_points || []).some(
              (point) => Number.isFinite(point.inner_low_value) && Number.isFinite(point.inner_high_value),
            );
            const hasRobustEnvelope = (series.baseline_points || []).some(
              (point) => point.band_type === "robust_3sigma",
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
                  <span className="query-band-controls-label">Baseline</span>
                  {(["outer", "inner", "median"] as const).map((layer) => {
                    const current = bandVisibilityBySeries[key] || DEFAULT_BANDS;
                    const labels = {
                      outer: hasRobustEnvelope ? "Robust ±3σ" : "P10–P90",
                      inner: "P25–P75",
                      median: "Median",
                    };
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
                  <small className="query-threshold-help">Explore-only visual limits relative to the Baseline median. They do not change the thresholds used by Core alert rules.</small>
                </div>
                <div className="query-chart-plot">
                  <Chart series={[series]} bands={bandVisibilityBySeries[key] || DEFAULT_BANDS} thresholds={thresholdValues} />
                </div>
                {hasThresholdInput && !hasBaselineMedian && (
                  <p className="query-threshold-notice">Entered visual limits cannot be drawn because no active READY Baseline median points are available in this window.</p>
                )}
                {series.baseline_points?.length && !hasInnerQuantiles && (
                  <p className="query-baseline-notice">
                    P25–P75 values are not stored in this active Baseline version. Rebuild the Baseline to generate the inner range.
                  </p>
                )}
                <div className="query-baseline-legend">
                  <span><i className="query-legend-live" /> LIVE TELEMETRY</span>
                  <span><i className="query-legend-baseline" /> BASELINE MEDIAN</span>
                  <span><i className="query-legend-outer-band" /> {hasRobustEnvelope ? "ROBUST ENVELOPE · ±3σ · VISUAL ONLY" : "LEGACY ENVELOPE · P10–P90 · CENTRAL 80%"}</span>
                  <span><i className="query-legend-inner-band" /> INNER BAND · P25–P75</span>
                  {thresholdValues.abovePercent !== null && <span><i className="query-legend-threshold-upper" /> +{percentLabel(thresholdValues.abovePercent)} ABOVE</span>}
                  {thresholdValues.belowPercent !== null && <span><i className="query-legend-threshold-lower" /> −{percentLabel(thresholdValues.belowPercent)} BELOW</span>}
                  <small title={series.baseline_reason || undefined}>
                    {String(series.baseline_status || "").startsWith("active")
                      ? `${series.baseline_legacy ? "LEGACY" : "VERSION"} · ${series.baseline_id || "ACTIVE"} · ${series.baseline_status === "active_no_requested_timestamps" ? "WAITING FOR LIVE DATA" : series.baseline_status === "active_no_ready_slots" ? "NO READY SLOTS IN VIEW" : "READY"}`
                      : `BASELINE · NOT AVAILABLE${series.baseline_reason ? " · " + series.baseline_reason.slice(0, 150) : ""}`}
                  </small>
                </div>
                {series.baseline_quality && (
                  <div className={"query-baseline-quality" + (series.baseline_quality.window_coverage_warning ? " is-warning" : "")}>
                    <strong>
                      {String(series.baseline_quality.selected_period || "seasonal").toUpperCase()} MODEL
                      {series.baseline_quality.algorithm_version ? " · v" + series.baseline_quality.algorithm_version : ""}
                    </strong>
                    <span>
                      {typeof series.baseline_quality.window_effective_days === "number"
                        ? "HISTORY " + series.baseline_quality.window_effective_days.toFixed(1) + "d"
                        : "HISTORY —"}
                    </span>
                    <span>
                      {typeof series.baseline_quality.window_effective_sample_coverage_ratio === "number"
                        ? "SOURCE COVERAGE " + (series.baseline_quality.window_effective_sample_coverage_ratio * 100).toFixed(1) + "%"
                        : ""}
                    </span>
                    <span>
                      {typeof series.baseline_quality.cycle_count_median === "number"
                        ? "CYCLES " + series.baseline_quality.cycle_count_median.toFixed(1)
                        : ""}
                    </span>
                    <span>
                      {typeof series.baseline_quality.ready_ratio === "number"
                        ? "READY " + (series.baseline_quality.ready_ratio * 100).toFixed(1) + "%"
                        : ""}
                    </span>
                    {series.baseline_quality.window_coverage_warning && (
                      <strong className="query-baseline-quality-warning">HISTORY / SAMPLE COVERAGE BELOW TARGET</strong>
                    )}
                  </div>
                )}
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
  const requestSequence = useRef(0);

  const refresh = useCallback(async () => {
    const requestId = ++requestSequence.current;
    setLoading(true);
    try {
      const result = dashboardType === "mci-wan" ? await fetchMciWanDashboard(Number(limit)) : dashboardType === "dcn" ? await fetchDcnDashboard(Number(limit)) : await fetchSourceDashboard(dashboardType, Number(limit));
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
      let baselineApiError: string | null = null;
      if (Object.keys(seriesTimestamps).length) {
        try {
          const baselineResult = await fetchBaselineCurves(seriesTimestamps);
          baselineItems = baselineResult?.items || {};
          if (baselineResult?.status === "error" || baselineResult?.status === "unavailable") {
            baselineApiError = String(baselineResult.error || baselineResult.reason || "Baseline API returned an unavailable status.");
          }
        } catch (reason) {
          // Preserve live telemetry, but surface why the Baseline overlay could not load.
          baselineApiError = errorMessage(reason);
          baselineItems = {};
        }
      }
      if (requestId !== requestSequence.current) return;
      const panelsWithBaselines = (result.panels || []).map((panel: DcnPanel) => ({
        ...panel,
        series: (panel.series || []).map((series) => {
          const baseline = series.series_id ? baselineItems[series.series_id] : null;
          return {
            ...series,
            baseline_points: baseline?.points || [],
            baseline_status: baseline?.status || "unavailable",
            baseline_id: baseline?.baseline_id || null,
            baseline_reason: baseline?.reason || baselineApiError || (baseline ? null : "active Baseline data could not be loaded"),
            baseline_quality: baseline?.quality || null,
            baseline_legacy: Boolean(baseline?.legacy),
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
  }, [limit, dashboardType]);

  useEffect(() => {
    void refresh();
    const timer = window.setInterval(() => void refresh(), 30000);
    return () => {
      window.clearInterval(timer);
      requestSequence.current += 1;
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
            <div className="eyebrow">{dashboardType === "mci-wan" ? "MCI WAN · SOURCE DASHBOARD REPLICA" : dashboardType === "dcn" ? "MCI DATA CENTER · SOURCE DASHBOARD REPLICA" : dashboardType === "keyhan-users" ? "KEYHAN USERS · SOURCE DASHBOARD REPLICA" : "SHAD + RUBIKA · SOURCE DASHBOARD REPLICA"}</div>
            <h2 style={{ margin: "5px 0 4px" }}>{data?.dashboard_title || (dashboardType === "mci-wan" ? "MCI-WAN Dashboard" : dashboardType === "dcn" ? "DCN Dashboard" : dashboardType === "keyhan-users" ? "Keyhan Users Dashboard" : "Shad + Rubika Dashboard")}</h2>
            <p className="dcn-source-note">Panel layout and signal definitions are read from {dashboardType === "mci-wan" ? "Other-Data/grafana-mci-wan.json" : dashboardType === "dcn" ? "Other-Data/grafana-mci-dcn.json" : dashboardType === "keyhan-users" ? "Other-Data/grafana-keyhan-users.json" : "Other-Data/grafana-rubika.json"}. Bus data is refreshed every 30 seconds.</p>
          </div>
          <Waves size={25} color="var(--blue)" />
        </div>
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
          <div className="dcn-summary-card"><span>WITH STORED DATA</span><strong>{readySignals}/{totalSignals || "—"}</strong><small>Series with Bus samples</small></div>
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
      <QueryAnalytics panels={filteredPanels} search={search} pointLimit={limit} />
    </div>
  );
}


export function MciWanDashboardPage() {
  return <DCNDashboardPage dashboardType="mci-wan" />;
}
