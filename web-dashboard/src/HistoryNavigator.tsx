import { useEffect, useMemo, useState } from "react";

type OverviewPoint = { timestamp_ms: number; value: number };
type OverviewSeries = {
  series_id: string;
  label: string;
  points: OverviewPoint[];
  raw_unique_slots?: number;
  source_audit?: {
    source_timestamp_min_ms?: number | null;
    source_timestamp_max_ms?: number | null;
    rows_included?: number;
  };
};
export type HistoryOverview = {
  status: string;
  window_start_ms: number;
  window_end_ms: number;
  days: number;
  maximum_points_per_series: number;
  series: OverviewSeries[];
};

type Props = {
  overview: HistoryOverview;
  selectedFromMs: number;
  selectedToMs: number;
  onSelectWindowEnd: (timestamp: number) => void;
};

function iranTime(timestamp: number): string {
  if (!Number.isFinite(timestamp)) return "—";
  return new Intl.DateTimeFormat("en-GB", {
    timeZone: "Asia/Tehran",
    day: "2-digit",
    month: "short",
    hour: "2-digit",
    minute: "2-digit",
    hourCycle: "h23",
  }).format(new Date(timestamp));
}

function numberLabel(value: number): string {
  return Number(value).toLocaleString("en-US", { maximumFractionDigits: 1 });
}

function coverageLabel(series: OverviewSeries | undefined): string {
  if (!series) return "unavailable";
  const first = Number(series.source_audit?.source_timestamp_min_ms);
  const last = Number(series.source_audit?.source_timestamp_max_ms);
  const slots = Number(series.raw_unique_slots ?? 0);
  if (!Number.isFinite(first) || !Number.isFinite(last) || first <= 0 || last < first) {
    return "no stored points in the 90-day window";
  }
  return `${iranTime(first)} → ${iranTime(last)} · ${numberLabel(slots)} stored slots`;
}

function linePath(points: OverviewPoint[], start: number, end: number, top: number, height: number): string {
  if (points.length < 2 || end <= start) return "";
  const values = points.map((point) => point.value).filter(Number.isFinite);
  if (!values.length) return "";
  const min = values.reduce((minimum, value) => Math.min(minimum, value), Number.POSITIVE_INFINITY);
  const max = values.reduce((maximum, value) => Math.max(maximum, value), Number.NEGATIVE_INFINITY);
  const span = Math.max(max - min, Math.abs(max) * 0.000001, 1);
  return points.reduce((path, point, index) => {
    const x = 12 + ((point.timestamp_ms - start) / (end - start)) * 936;
    const y = top + height - ((point.value - min) / span) * height;
    return path + (index === 0 ? "M" : "L") + x.toFixed(2) + "," + y.toFixed(2) + " ";
  }, "");
}

export function HistoryNavigator({ overview, selectedFromMs, selectedToMs, onSelectWindowEnd }: Props) {
  // Use the real retained-data coverage rather than allowing the slider to
  // travel through empty parts of the nominal 90-day query window.
  const storedStarts = overview.series
    .map((item) => Number(item.source_audit?.source_timestamp_min_ms))
    .filter((value) => Number.isFinite(value) && value > 0);
  const storedEnds = overview.series
    .map((item) => Number(item.source_audit?.source_timestamp_max_ms))
    .filter((value) => Number.isFinite(value) && value > 0);
  const start = Math.max(
    overview.window_start_ms,
    storedStarts.length ? Math.min(...storedStarts) : overview.window_start_ms,
  );
  const end = Math.min(
    overview.window_end_ms,
    storedEnds.length ? Math.max(...storedEnds) : overview.window_end_ms,
  );
  const duration = Math.max(120_000, selectedToMs - selectedFromMs);
  const minEnd = Math.min(end, start + duration);
  const maxEnd = Math.max(minEnd, end);
  const clampEnd = (value: number) => Math.min(maxEnd, Math.max(minEnd, value));
  const [draftEnd, setDraftEnd] = useState(clampEnd(selectedToMs));

  useEffect(() => {
    const minimum = Math.min(end, start + duration);
    setDraftEnd(Math.min(end, Math.max(minimum, selectedToMs)));
  }, [selectedToMs, start, end, duration]);

  const selectedStart = clampEnd(draftEnd) - duration;
  const left = 12 + ((selectedStart - start) / Math.max(1, end - start)) * 936;
  const right = 12 + ((clampEnd(draftEnd) - start) / Math.max(1, end - start)) * 936;
  const sessions = useMemo(() => overview.series.find((item) => item.series_id === "SHAD_RUBIKA_SESSIONS"), [overview.series]);
  const traffic = useMemo(() => overview.series.find((item) => item.series_id === "SHAD_RUBIKA_TRAFFIC"), [overview.series]);
  const commit = () => onSelectWindowEnd(clampEnd(draftEnd));

  return (
    <section className="shad-history-navigator" aria-label="Ninety-day history navigator">
      <div className="shad-history-navigator-head">
        <div>
          <strong>90-DAY HISTORY NAVIGATOR</strong>
          <span>Overview is downsampled for navigation only. Selected chart data and Formula V3 calculations are fetched at their original stored timestamps.</span>
        </div>
        <small>{numberLabel(overview.series.reduce((sum, item) => sum + item.points.length, 0))} overview points</small>
      </div>
      <svg className="shad-history-navigator-plot" viewBox="0 0 960 64" role="img" aria-label="Ninety-day Sessions and Traffic history with selected time window">
        <rect x="12" y="5" width="936" height="24" rx="4" fill="var(--surface-soft)" />
        <rect x="12" y="35" width="936" height="24" rx="4" fill="var(--surface-soft)" />
        <path d={sessions ? linePath(sessions.points, start, end, 7, 20) : ""} fill="none" stroke="#2563eb" strokeWidth="1.5" vectorEffect="non-scaling-stroke" />
        <path d={traffic ? linePath(traffic.points, start, end, 37, 20) : ""} fill="none" stroke="#0d9488" strokeWidth="1.5" vectorEffect="non-scaling-stroke" />
        <rect x={left} y="4" width={Math.max(1, right - left)} height="56" fill="#64748b" fillOpacity="0.13" stroke="#64748b" strokeOpacity="0.72" strokeWidth="1" vectorEffect="non-scaling-stroke" />
        <line x1={left} x2={left} y1="3" y2="61" stroke="#64748b" strokeWidth="1" vectorEffect="non-scaling-stroke" />
        <line x1={right} x2={right} y1="3" y2="61" stroke="#64748b" strokeWidth="1" vectorEffect="non-scaling-stroke" />
      </svg>
      <div className="shad-history-navigator-legend">
        <span><i className="sessions" /> Sessions</span>
        <span><i className="traffic" /> Traffic</span>
        <small>{iranTime(start)} — {iranTime(end)} Iran</small>
      </div>
      <div className="shad-history-navigator-coverage" aria-label="Stored history coverage">
        <span><b>Sessions stored:</b> {coverageLabel(sessions)}</span>
        <span><b>Traffic stored:</b> {coverageLabel(traffic)}</span>
      </div>
      <div className="shad-history-navigator-slider">
        <button
          type="button"
          disabled={maxEnd <= minEnd || clampEnd(draftEnd) <= minEnd + 120_000}
          onClick={() => { const oldestEnd = minEnd; setDraftEnd(oldestEnd); onSelectWindowEnd(oldestEnd); }}
          title="Load the oldest retained time window"
        >Oldest</button>
        <span>{iranTime(selectedStart)}</span>
        <input
          type="range"
          min={minEnd}
          max={maxEnd}
          step={120_000}
          value={clampEnd(draftEnd)}
          disabled={maxEnd <= minEnd}
          aria-label="Move the selected chart window across retained 90-day history"
          onChange={(event) => setDraftEnd(Number(event.target.value))}
          onPointerUp={commit}
          onKeyUp={commit}
          onBlur={commit}
        />
        <span>{iranTime(clampEnd(draftEnd))}</span>
        <button
          type="button"
          disabled={maxEnd <= minEnd || clampEnd(draftEnd) >= maxEnd - 120_000}
          onClick={() => { setDraftEnd(maxEnd); onSelectWindowEnd(maxEnd); }}
          title="Return to the latest retained time window"
        >Latest</button>
      </div>
      <div className="shad-history-navigator-foot">
        Selected interval: {duration >= 86_400_000
          ? (duration / 86_400_000).toFixed(0) + "-day"
          : duration >= 3_600_000
            ? (duration / 3_600_000).toFixed(duration % 3_600_000 ? 1 : 0) + "-hour"
            : Math.max(1, Math.round(duration / 60_000)) + "-minute"} window
        · Use the slider to move this exact interval through retained history.
      </div>
    </section>
  );
}
