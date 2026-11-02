import { useCallback, useEffect, useMemo, useState } from "react";
import {
  Activity,
  AlertCircle,
  BarChart3,
  Bell,
  Database,
  CheckCircle2,
  Clock3,
  FileText,
  LayoutDashboard,
  RefreshCw,
  Radio,
  Search,
  Server,
  Settings,
  Settings2,
  ShieldAlert,
  TrendingUp,
  Wifi,
  WifiOff,
} from "lucide-react";
import {
  Area,
  AreaChart,
  CartesianGrid,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import { errorMessage, fetchJson, isAbortError, postJson } from "./api/client";
import ShadRubikaDashboard from "./ShadRubikaDashboard";
import CollectorStatusPage from "./CollectorStatusPage";
import CoreConfigPage from "./CoreConfigPage";
import {
  BaselinePage,
  EvaluationsPage,
  RulesConfigPage,
  SeriesPage,
  SystemStatusPage,
} from "./PhaseDPages";
import "./App.css";

type EventStatus = "Critical" | "Warning" | "Info";
type NavId = "overview" | "shad-rubika" | "collector" | "reports" | "logs" | "core" | "core-config" | "settings" | "series" | "baseline" | "rules" | "evaluations" | "system-status";

interface TrafficEvent {
  id: string;
  title: string;
  source: string;
  time: string;
  status: EventStatus;
  description: string;
  value: string;
}

interface TrafficPoint {
  id: number;
  series_id: string;
  timestamp_ms: number;
  value: number;
  label_iran: string;
  datetime_iran: string;
  processed: boolean;
}

interface PointsResponse {
  points?: TrafficPoint[];
  total?: number;
  pending?: number;
  processed?: number;
  latest?: TrafficPoint | null;
  error?: string;
}

interface EventsResponse {
  events?: TrafficEvent[];
  error?: string;
}

interface CoreDetection {
  id: number;
  series_id: string;
  timestamp_ms: number;
  time_iran: string;
  value: number;
  label: string;
  severity: string;
  agree: number;
  baseline_status: string;
  created_at_utc: string;
}

interface CoreAlert {
  id: number;
  series_id: string;
  direction: string;
  fingerprint?: string;
  severity: string;
  status: string;
  title: string;
  detail?: Record<string, unknown>;
  first_seen_utc: string;
  last_seen_utc: string;
  resolved_at_utc: string;
}

interface BaselineAggregate {
  min: number | null;
  median: number | null;
  mean: number | null;
  max: number | null;
}

interface BaselineDetails {
  file_exists?: boolean;
  file_format?: string | null;
  file_size_bytes?: number | null;
  file_modified_at_utc?: string | null;
  file_inventory?: Record<string, { exists?: boolean; path?: string | null; size_bytes?: number | null; modified_at_utc?: string | null }>;
  report_file_size_bytes?: number | null;
  report_file_modified_at_utc?: string | null;
  actual_file_folder?: string | null;
  source_invalid_rows?: number;
  report_path?: string;
  report_meta?: Record<string, unknown>;
  expected_slots?: number;
  slots_total?: number;
  ready_slots?: number;
  insufficient_slots?: number;
  missing_slots?: number;
  slot_coverage_pct?: number;
  ready_coverage_pct?: number;
  total_samples?: number;
  sample_count_min?: number | null;
  sample_count_median?: number | null;
  sample_count_max?: number | null;
  status_counts?: Record<string, number>;
  weekday_counts?: Record<string, number>;
  field_aggregates?: Record<string, BaselineAggregate>;
  loader?: { load_errors?: number; sources?: Array<Record<string, unknown>> };
  core_runtime?: { state?: string; phase?: string; pid?: number; updated_at_utc?: string; age_seconds?: number | null; slots_total?: number; ready_slots?: number; total_samples?: number; signature_matches?: boolean };
}

interface CoreMonitorSeries {
  series_id: string;
  panel_title: string;
  axis_name: string;
  panel_id?: string | number | null;
  itemid?: string;
  dashboard_url?: string;
  query_file?: string;
  endpoint?: string;
  status: string;
  reason: string;
  latest_value?: number | string | null;
  latest_timestamp_ms?: number | null;
  latest_time_iran?: string;
  last_collected_at_utc?: string;
  raw_age_seconds?: number | null;
  effective_age_seconds?: number | null;
  expected_lag_seconds: number;
  interval_seconds: number;
  missed_slots?: number | null;
  panel_folder?: string;
  baseline_file?: string;
  baseline_loaded?: boolean;
  baseline_detect_enabled?: boolean;
  baseline_coverage?: string;
  baseline_details?: BaselineDetails;
  baseline_thresholds?: {
    high_pct?: number | null;
    low_pct?: number | null;
    z_threshold?: number | null;
    min_methods_agree?: number | null;
  };
  rule_thresholds?: {
    point_change?: Record<string, unknown>;
    missing_data?: Record<string, unknown>;
    flatline?: Record<string, unknown>;
  };
  active_alert_count: number;
  active_alerts: CoreAlert[];
  bus_error?: string | null;
}

interface CoreMonitorStatusResponse {
  series?: CoreMonitorSeries[];
  summary?: {
    total: number;
    healthy: number;
    warning: number;
    critical: number;
    waiting: number;
    unknown: number;
    open_alerts: number;
    baseline_active?: number;
    baseline_configured_missing_file?: number;
    baseline_not_active?: number;
    baseline_configured_invalid_file?: number;
    baseline_configured_no_ready_slots?: number;
    baseline_configured_partial_file?: number;
    baseline_core_synced?: number;
    baseline_core_out_of_sync?: number;
    baseline_expected_slots?: number;
    baseline_total_slots?: number;
    baseline_ready_slots?: number;
    baseline_insufficient_slots?: number;
    baseline_missing_slots?: number;
    baseline_total_samples?: number;
    baseline_detect_global?: boolean;
  };
  baseline?: {
    root?: string;
    detect_enabled?: boolean;
    panel_map_count?: number;
    active_series?: number;
    missing_file_series?: number;
    invalid_file_series?: number;
    no_ready_slots_series?: number;
    partial_file_series?: number;
    core_synced_series?: number;
    core_runtime_status_path?: string;
    core_runtime_updated_at_utc?: string;
    core_runtime_state?: string;
  };
  thresholds?: Record<string, number>;
  source?: {
    points_database_available?: boolean;
    alert_state_database_available?: boolean;
    points_error?: string | null;
    alert_state_error?: string | null;
  };
  generated_at_utc?: string;
  error?: string;
}

interface CoreAlertHistoryItem {
  id: number;
  alert_id?: number | null;
  series_id: string;
  direction: string;
  event_type: string;
  severity: string;
  status: string;
  title: string;
  created_at_utc: string;
  time_iran?: string;
  detail?: Record<string, unknown>;
}

interface CoreAlertHistoryResponse {
  history?: CoreAlertHistoryItem[];
  count?: number;
  exists?: boolean;
  error?: string;
}

interface CoreDetectionsResponse {
  detections?: CoreDetection[];
  exists?: boolean;
  error?: string;
}

interface CoreAlertsResponse {
  alerts?: CoreAlert[];
  exists?: boolean;
  error?: string;
}

interface HealthResponse {
  ok?: boolean;
  error?: string;
  database?: string;
  table?: string;
  events?: {
    exists?: boolean;
    readable?: boolean;
    database?: string;
    table?: string;
    error?: string | null;
  };
  points?: {
    exists?: boolean;
    readable?: boolean;
    database?: string;
    table?: string;
    error?: string | null;
  };
}

type FilterValue = "All" | EventStatus;

const POLL_MS = 5_000;
const EVENT_LIMIT = 80;
const POINT_LIMIT = 120;
const FILTERS: FilterValue[] = ["All", "Critical", "Warning", "Info"];

const NAV_GROUPS: { label: string; items: { id: NavId; label: string; icon: typeof LayoutDashboard }[] }[] = [
  {
    label: "WORKSPACE",
    items: [
      { id: "overview", label: "Overview", icon: LayoutDashboard },
      { id: "series", label: "Series", icon: Activity },
      { id: "shad-rubika", label: "SHAD + RUBIKA", icon: Activity },
      { id: "collector", label: "Collector live", icon: Radio },
    ],
  },
  {
    label: "CORE",
    items: [
      { id: "baseline", label: "Baseline", icon: Database },
      { id: "rules", label: "Rules", icon: Settings2 },
      { id: "evaluations", label: "Evaluations", icon: Search },
      { id: "system-status", label: "System status", icon: Server },
    ],
  },
  {
    label: "OPERATIONS",
    items: [
      { id: "logs", label: "Event log", icon: Bell },
      { id: "core", label: "Core monitoring", icon: ShieldAlert },
      { id: "core-config", label: "Core config (legacy)", icon: Settings2 },
    ],
  },
  {
    label: "REPORTING & SYSTEM",
    items: [
      { id: "reports", label: "Reports & exports", icon: FileText },
      { id: "settings", label: "System health", icon: Settings },
    ],
  },
];

const NAV = NAV_GROUPS.flatMap((group) => group.items);

function normalizeStatus(value: unknown): EventStatus {
  const status = String(value ?? "").toLowerCase();
  if (status === "critical" || status === "error") return "Critical";
  if (status === "warning" || status === "warn") return "Warning";
  return "Info";
}

function normalizeEvent(raw: Partial<TrafficEvent>, index: number): TrafficEvent {
  return {
    id: String(raw.id ?? `EVENT-${index + 1}`),
    title: String(raw.title ?? "Untitled"),
    source: String(raw.source ?? "COLLECTOR"),
    time: String(raw.time ?? ""),
    status: normalizeStatus(raw.status),
    description: String(raw.description ?? ""),
    value: String(raw.value ?? "INFO"),
  };
}

function formatTime(value: string): string {
  if (!value) return "—";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return new Intl.DateTimeFormat(undefined, {
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hour12: false,
  }).format(date);
}

function formatDateTime(value: string): string {
  if (!value) return "—";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return new Intl.DateTimeFormat(undefined, {
    month: "short",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  }).format(date);
}

function formatDateTimeIran(value: string): string {
  if (!value) return "—";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return new Intl.DateTimeFormat("en-GB", {
    timeZone: "Asia/Tehran",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hour12: false,
  }).format(date);
}

function formatEpochIran(value: number): string {
  if (!Number.isFinite(value)) return "—";
  return formatDateTimeIran(new Date(value).toISOString());
}

function formatValue(value: number): string {
  if (!Number.isFinite(value)) return "—";
  if (value >= 1e12) return `${(value / 1e12).toFixed(2)}T`;
  if (value >= 1e9) return `${(value / 1e9).toFixed(2)}B`;
  if (value >= 1e6) return `${(value / 1e6).toFixed(2)}M`;
  return value.toLocaleString();
}

function formatBytes(value: number | null | undefined): string {
  if (value == null || !Number.isFinite(value)) return "—";
  if (value < 1024) return `${Math.round(value)} B`;
  if (value < 1024 * 1024) return `${(value / 1024).toFixed(1)} KB`;
  return `${(value / (1024 * 1024)).toFixed(2)} MB`;
}

function formatSeconds(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return "—";
  if (value < 60) return `${Math.round(value)}s`;
  const minutes = value / 60;
  return `${minutes.toFixed(minutes >= 10 ? 0 : 1)}m`;
}

function coreStatusLabel(status: string): string {
  const labels: Record<string, string> = {
    healthy: "HEALTHY",
    warning: "WARNING",
    critical: "CRITICAL",
    waiting: "WAITING",
    unknown: "UNKNOWN",
  };
  return labels[status] ?? status.toUpperCase();
}

function numOrNull(v: unknown): number | null {
  return typeof v === "number" && Number.isFinite(v) ? v : null;
}

function alertEvidence(alert: CoreAlert): string {
  const detail = alert.detail ?? {};
  if (typeof detail.explanation === "string" && detail.explanation.trim()) {
    return detail.explanation.trim();
  }
  const rule = String(detail.rule ?? alert.direction);
  if (rule === "point_change" || rule === "ops_point_change") {
    const pct = numOrNull(detail.percent_change);
    const previous = numOrNull(detail.previous_value);
    const value = numOrNull(detail.value);
    const thr = numOrNull(detail.threshold_applied_pct) ?? numOrNull(detail.high_pct);
    const over = numOrNull(detail.over_threshold_pp);
    const streak = numOrNull(detail.streak);
    const movement = pct != null ? `${pct >= 0 ? "+" : ""}${pct.toFixed(1)}% vs previous` : "zero-transition";
    const values = previous != null && value != null ? `${formatValue(previous)} → ${formatValue(value)}` : "values n/a";
    const thrBit = thr != null ? `threshold ${thr >= 0 ? "+" : ""}${thr}%` : "";
    const overBit = over != null ? `${over >= 0 ? "+" : ""}${over.toFixed(1)}pp over thr` : "";
    return [movement, values, thrBit, overBit, streak != null ? `hits ${streak}` : ""].filter(Boolean).join(" · ");
  }
  if (rule === "missing_data" || rule === "ops_missing") {
    if (detail.never_seen === true) {
      return `Never received · grace ${formatSeconds(numOrNull(detail.warn_after_seconds) ?? undefined)} / critical ${formatSeconds(numOrNull(detail.critical_after_seconds) ?? undefined)}`;
    }
    const missed = numOrNull(detail.missed_slots);
    const age = numOrNull(detail.effective_age_seconds);
    const lag = numOrNull(detail.expected_lag_seconds);
    const warnSlots = numOrNull(detail.warn_after_missed_slots);
    const critSlots = numOrNull(detail.critical_after_missed_slots);
    return [
      missed != null ? `${missed} missed slot(s)` : null,
      age != null ? `effective lag ${formatSeconds(age)}` : null,
      lag != null ? `expected lag ${formatSeconds(lag)}` : null,
      warnSlots != null ? `warn≥${warnSlots}` : null,
      critSlots != null ? `crit≥${critSlots}` : null,
    ].filter(Boolean).join(" · ");
  }
  if (rule === "baseline_detect") {
    const pct = numOrNull(detail.percent_vs_median);
    const median = numOrNull(detail.median);
    const value = numOrNull(detail.value);
    const high = numOrNull(detail.threshold_high_pct);
    const low = numOrNull(detail.threshold_low_pct);
    const z = numOrNull(detail.threshold_z);
    const agree = numOrNull(detail.agree);
    const flags = Array.isArray(detail.flags) ? detail.flags.join(", ") : "";
    return [
      pct != null ? `${pct >= 0 ? "+" : ""}${pct.toFixed(1)}% vs median` : null,
      value != null ? `value ${formatValue(value)}` : null,
      median != null ? `median ${formatValue(median)}` : null,
      high != null || low != null ? `L1 +${high ?? "—"}% / ${low ?? "—"}%` : null,
      z != null ? `z≥${z}` : null,
      agree != null ? `methods ${agree}${flags ? ` [${flags}]` : ""}` : null,
    ].filter(Boolean).join(" · ");
  }
  if (rule === "flatline" || rule === "ops_flatline") {
    return typeof detail.explanation === "string" && detail.explanation.trim()
      ? detail.explanation.trim()
      : `Value unchanged · ${numOrNull(detail.streak) ?? "—"} consecutive intervals`;
  }
  if (rule === "hard_zero") {
    const value = numOrNull(detail.value);
    const median = numOrNull(detail.median);
    const limit = numOrNull(detail.near_zero_threshold);
    return [
      value != null ? `observed ${formatValue(value)}` : null,
      median != null ? `weekday/slot median ${formatValue(median)}` : null,
      limit != null ? `near-zero limit ±${formatValue(limit)}` : null,
      `baseline ${String(detail.baseline_status ?? "READY")}`,
    ].filter(Boolean).join(" · ");
  }
  if (rule === "hard_clip") {
    const value = numOrNull(detail.value);
    const ceiling = numOrNull(detail.ceiling);
    const excess = numOrNull(detail.excess_pct);
    return [
      value != null ? `observed ${formatValue(value)}` : null,
      ceiling != null ? `reference ceiling ${formatValue(ceiling)} (${String(detail.source_field ?? "baseline")})` : null,
      excess != null ? `${excess.toFixed(1)}% above ceiling` : null,
    ].filter(Boolean).join(" · ");
  }
  if (rule === "drift_ewma" || rule === "drift_cusum") {
    const score = numOrNull(detail.score);
    const threshold = numOrNull(detail.threshold_applied) ?? numOrNull(detail.z_threshold) ?? numOrNull(detail.cusum_h);
    const trigger = String(detail.triggered_by ?? detail.score_type ?? rule.replace("drift_", "").toUpperCase());
    const thresholdName = String(detail.threshold_parameter ?? (trigger === "CUSUM" ? "cusum_h" : "z_threshold"));
    const median = numOrNull(detail.median);
    return [
      trigger,
      score != null ? `normalized score ${score.toFixed(2)}` : null,
      threshold != null ? `${thresholdName}=${threshold}` : null,
      median != null ? `slot median ${formatValue(median)}` : null,
      numOrNull(detail.streak) != null ? `hits ${numOrNull(detail.streak)}` : null,
    ].filter(Boolean).join(" · ");
  }
  return rule.replace(/_/g, " ");
}

function alertWhyChips(alert: CoreAlert): { label: string; value: string }[] {
  const d = alert.detail ?? {};
  const chips: { label: string; value: string }[] = [];
  const rule = String(d.rule ?? "");
  if (rule) chips.push({ label: "Rule", value: rule });
  const pct = numOrNull(d.percent_change) ?? numOrNull(d.percent_vs_median);
  if (pct != null) chips.push({ label: "Δ%", value: `${pct >= 0 ? "+" : ""}${pct.toFixed(1)}%` });
  const thr = numOrNull(d.threshold_applied_pct) ?? numOrNull(d.threshold_high_pct) ?? numOrNull(d.high_pct);
  if (thr != null) chips.push({ label: "Threshold", value: `${thr >= 0 ? "+" : ""}${thr}%` });
  const over = numOrNull(d.over_threshold_pp);
  if (over != null) chips.push({ label: "Over by", value: `${over >= 0 ? "+" : ""}${over.toFixed(1)}pp` });
  const median = numOrNull(d.median);
  if (median != null) chips.push({ label: "Median", value: formatValue(median) });
  const z = numOrNull(d.threshold_z);
  if (z != null) chips.push({ label: "z≥", value: String(z) });
  const missed = numOrNull(d.missed_slots);
  if (missed != null) chips.push({ label: "Missed", value: String(missed) });
  const streak = numOrNull(d.streak);
  if (streak != null) chips.push({ label: "Hits", value: String(streak) });
  return chips.slice(0, 6);
}

function evidenceText(value: unknown): string {
  if (value == null) return "—";
  if (typeof value === "boolean") return value ? "Yes" : "No";
  if (typeof value === "number") {
    return Number.isFinite(value) ? new Intl.NumberFormat("en-US", { maximumFractionDigits: 4 }).format(value) : "—";
  }
  if (typeof value === "string") return value;
  if (Array.isArray(value)) return value.map(evidenceText).join(", ");
  try { return JSON.stringify(value); } catch { return String(value); }
}

function alertEvidenceRows(alert: CoreAlert): Array<{ label: string; value: string }> {
  const d = alert.detail ?? {};
  const keys: Array<[string, string]> = [
    ["rule", "Rule family"], ["reason", "Trigger reason"], ["decision_reason", "Decision outcome"],
    ["value", "Observed value"], ["previous_value", "Previous value"],
    ["previous_timestamp_ms", "Previous observation timestamp"],
    ["percent_change", "Change vs previous (%)"], ["percent_vs_median", "Deviation from slot median (%)"],
    ["threshold_applied_pct", "Applied change threshold (%)"],
    ["threshold_high_pct", "Configured upper change threshold (%)"], ["threshold_low_pct", "Configured lower change threshold (%)"],
    ["critical_pct", "Immediate critical threshold (%)"], ["over_threshold_pp", "Distance beyond threshold (pp)"],
    ["gap_seconds", "Comparison gap (seconds)"], ["max_comparison_gap_seconds", "Maximum allowed comparison gap (seconds)"],
    ["median", "Historical slot median"], ["baseline_count", "Historical samples for this slot"],
    ["min_samples_ready", "Minimum historical samples for READY"],
    ["status_inferred", "Baseline status inferred from count"],
    ["status_downgrade_reason", "Baseline readiness correction"],
    ["baseline_status", "Baseline slot status"], ["missed_slots", "Missed source intervals"],
    ["raw_age_seconds", "Raw age (seconds)"], ["effective_age_seconds", "Age after source-lag adjustment (seconds)"],
    ["expected_lag_seconds", "Expected source lag (seconds)"], ["lag_slack_seconds", "Additional lag allowance (seconds)"],
    ["lag_budget_seconds", "Total silence budget (seconds)"], ["interval_seconds", "Expected sample interval (seconds)"],
    ["warn_after_seconds", "Never-seen warning grace (seconds)"], ["critical_after_seconds", "Never-seen critical grace (seconds)"],
    ["streak", "Consecutive signal hits"], ["warn_after_hits", "Warning hit requirement"],
    ["critical_after_hits", "Critical hit requirement"], ["critical_trigger", "Why Critical fired"],
    ["immediate_critical", "Immediate Critical condition met"], ["magnitude_critical", "Magnitude trigger met"],
    ["zero_transition_critical", "Zero transition override enabled"], ["agree", "Same-direction detector votes"],
    ["configured_methods", "Enabled detectors in the decision"], ["active_methods", "Detectors voting anomaly"],
    ["evaluated_methods", "Detectors with usable votes"], ["critical_when", "Critical consensus rule"],
    ["critical_eligible", "Detector consensus eligible for Critical"],
    ["critical_blockers", "Why detector consensus was blocked"],
    ["critical_escalation_state", "Final Critical escalation state"],
    ["critical_escalation_blockers", "All remaining Critical escalation blockers"],
    ["ok_detectors", "Detectors voting NORMAL"], ["opposing_detectors", "Detectors voting in the opposite direction"],
    ["skipped_detectors", "Detectors unable to evaluate this sample"], ["flags", "Detectors supporting this direction"],
    ["current_consecutive_hits", "Current consecutive anomaly observations"],
    ["score_type", "Drift engine that triggered"], ["triggered_by", "Triggering engine"],
    ["threshold_parameter", "Applied threshold parameter"], ["threshold_applied", "Applied drift threshold"],
    ["score", "Normalized detector score"], ["score_type", "Primary drift engine"],
    ["supporting_engines", "Drift engines agreeing on direction"],
    ["ewma_direction", "EWMA signal direction"], ["ewma_score", "EWMA normalized score"],
    ["cusum_direction", "CUSUM signal direction"], ["cusum_score", "CUSUM normalized score"],
    ["cusum_pos", "CUSUM positive accumulator"], ["cusum_neg", "CUSUM negative accumulator"],
    ["cusum_k", "CUSUM reference value (k)"], ["z_threshold", "EWMA Z threshold"], ["cusum_h", "CUSUM decision threshold"],
    ["residual", "Live-minus-median residual"], ["scale", "Robust normalization scale"], ["ewma", "EWMA residual state"],
    ["excess_pct", "Amount beyond hard ceiling (%)"], ["excess_absolute", "Absolute amount beyond ceiling"],
    ["ceiling", "Hard ceiling"], ["reference_value", "Historical reference value"],
    ["ceiling_formula", "Hard ceiling calculation"], ["source_field", "Historical field used for ceiling"],
    ["max_multiplier", "Hard-clip multiplier"],
    ["abs_epsilon", "Absolute near-zero epsilon"], ["relative_to_median", "Near-zero ratio of historical median"],
    ["min_median", "Minimum median required for HARD ZERO"], ["near_zero_threshold", "Near-zero limit"],
  ];
  const rows = keys
    .filter(([key]) => d[key] !== undefined && d[key] !== null)
    .map(([key, label]) => ({ label, value: evidenceText(d[key]) }));
  const context = d.context && typeof d.context === "object" ? d.context as Record<string, unknown> : {};
  if (context.panel_title) rows.unshift({ label: "Panel", value: evidenceText(context.panel_title) });
  if (context.axis_name) rows.unshift({ label: "Axis", value: evidenceText(context.axis_name) });
  const window = d.multi_window && typeof d.multi_window === "object" ? d.multi_window as Record<string, unknown> : {};
  if (Object.keys(window).length) {
    rows.push({ label: "Short confirmation window", value: `${evidenceText(window.short_hits)}/${evidenceText(window.short_slots)} · ready=${evidenceText(window.short_ready)}` });
    rows.push({ label: "Long confirmation window", value: `${evidenceText(window.long_hits)}/${evidenceText(window.long_slots)} · ready=${evidenceText(window.long_ready)}` });
    rows.push({ label: "Multi-window confirmed", value: evidenceText(window.confirmed) });
  }
  return rows;
}

function alertDetectorHits(alert: CoreAlert): Array<Record<string, unknown>> {
  const raw = alert.detail?.hits;
  return Array.isArray(raw)
    ? raw.filter((item): item is Record<string, unknown> => Boolean(item) && typeof item === "object")
    : [];
}

function InfoIcon() {
  return <span className="info-icon" aria-hidden="true">i</span>;
}

function StatusPill({ status }: { status: EventStatus }) {
  return <span className={`pill pill-${status.toLowerCase()}`}>{status}</span>;
}

function downloadCsv(
  filename: string,
  rows: Array<Record<string, unknown>>,
): void {
  if (rows.length === 0) return;

  const columns = Object.keys(rows[0]);
  const escapeCell = (value: unknown) =>
    `"${String(value ?? "").replace(/"/g, '""')}"`;
  const csv = [
    columns.map(escapeCell).join(","),
    ...rows.map((row) => columns.map((column) => escapeCell(row[column])).join(",")),
  ].join("\r\n");

  const blob = new Blob(["\uFEFF", csv], {
    type: "text/csv;charset=utf-8;",
  });
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = filename;
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  URL.revokeObjectURL(url);
}

function App() {
  const [nav, setNav] = useState<NavId>("overview");
  const [events, setEvents] = useState<TrafficEvent[]>([]);
  const [coreDetections, setCoreDetections] = useState<CoreDetection[]>([]);
  const [coreAlerts, setCoreAlerts] = useState<CoreAlert[]>([]);
  const [feedbackMsg, setFeedbackMsg] = useState<string | null>(null);
  const [feedbackBusy, setFeedbackBusy] = useState<number | null>(null);

  const submitAlertFeedback = async (
    alert: CoreAlert,
    label: "true_positive" | "false_positive" | "expected" | "unknown",
  ) => {
    let note: string | undefined;
    let resolveOnFp = true;
    if (label === "false_positive") {
      const entered = window.prompt("False positive — enter a short reason (required).", "");
      if (entered === null) return;
      note = entered.trim();
      if (!note) {
        setFeedbackMsg("False positive requires a note.");
        return;
      }
      resolveOnFp = window.confirm(
        "Resolve this alert after saving the false-positive label?\\n\\nOK: resolve the alert. Cancel: keep it OPEN."
      );
    }
    setFeedbackBusy(alert.id);
    setFeedbackMsg(null);
    try {
      const res = await postJson<{ ok: boolean; id: number; resolved?: number }>("/api/core/feedback", {
        series_id: alert.series_id,
        label,
        note,
        alert_id: alert.id,
        direction: alert.direction,
        severity: alert.severity,
        title: alert.title,
        fingerprint: alert.fingerprint || `${alert.series_id}:${alert.direction}:${String(alert.detail?.rule || "legacy")}`,
        rule: typeof alert.detail?.rule === "string" ? alert.detail.rule : undefined,
        detail: alert.detail ?? {},
        idempotency_key: typeof crypto !== "undefined" && typeof crypto.randomUUID === "function"
          ? crypto.randomUUID()
          : undefined,
        source: "web",
        resolve_on_fp: resolveOnFp,
        resolve_alert: label === "false_positive" ? resolveOnFp : false,
      });
      const resolved = Number(res.resolved || 0);
      setFeedbackMsg(
        resolved > 0
          ? `Saved ${label} on ${alert.series_id} and resolved ${resolved} open alert(s)`
          : `Saved ${label} on ${alert.series_id}`,
      );
      // refresh alerts shortly
      try {
        const latest = await fetchJson<{ alerts?: CoreAlert[] }>("/api/core/alerts?limit=80&open=1");
        if (Array.isArray(latest.alerts)) setCoreAlerts(latest.alerts);
      } catch {
        /* ignore */
      }
    } catch (err) {
      setFeedbackMsg(err instanceof Error ? err.message : String(err));
    } finally {
      setFeedbackBusy(null);
    }
  };

  const resolveAlert = async (alert: CoreAlert) => {
    setFeedbackBusy(alert.id);
    setFeedbackMsg(null);
    try {
      const res = await postJson<{ ok: boolean; resolved?: number }>("/api/core/alerts/resolve", {
        series_id: alert.series_id,
        alert_id: alert.id,
        rule: typeof alert.detail?.rule === "string" ? alert.detail.rule : undefined,
        direction: alert.direction,
        note: "Resolved from dashboard",
      });
      setFeedbackMsg(`Resolved ${res.resolved ?? 0} alert(s) for ${alert.series_id}`);
      try {
        const latest = await fetchJson<{ alerts?: CoreAlert[] }>("/api/core/alerts?limit=80&open=0");
        if (Array.isArray(latest.alerts)) setCoreAlerts(latest.alerts);
      } catch {
        /* ignore */
      }
    } catch (err) {
      setFeedbackMsg(err instanceof Error ? err.message : String(err));
    } finally {
      setFeedbackBusy(null);
    }
  };

  const [coreMonitor, setCoreMonitor] = useState<CoreMonitorStatusResponse | null>(null);
  const [coreAlertHistory, setCoreAlertHistory] = useState<CoreAlertHistoryItem[]>([]);
  const [points, setPoints] = useState<TrafficPoint[]>([]);
  const [latest, setLatest] = useState<TrafficPoint | null>(null);
  const [busStats, setBusStats] = useState({ total: 0, pending: 0, processed: 0 });
  const [search, setSearch] = useState("");
  const [filter, setFilter] = useState<FilterValue>("All");
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [apiError, setApiError] = useState("");
  const [health, setHealth] = useState<HealthResponse | null>(null);
  const [lastUpdated, setLastUpdated] = useState("");
  const [token, setToken] = useState(0);
  const [liveClock, setLiveClock] = useState("");

  useEffect(() => {
    const tick = () => {
      setLiveClock(
        new Intl.DateTimeFormat("en-GB", {
          timeZone: "Asia/Tehran",
          hour: "2-digit",
          minute: "2-digit",
          second: "2-digit",
          hour12: false,
        }).format(new Date()),
      );
    };
    tick();
    const id = window.setInterval(tick, 1000);
    return () => window.clearInterval(id);
  }, []);

  const refreshNow = useCallback(() => setToken((v) => v + 1), []);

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
        const [eventsResult, pointsResult, healthResult, coreDetResult, coreAlertResult, coreMonitorResult, coreHistoryResult] =
          await Promise.allSettled([
          fetchJson<EventsResponse>(`/api/events?limit=${EVENT_LIMIT}`, controller.signal),
          fetchJson<PointsResponse>(`/api/points?limit=${POINT_LIMIT}`, controller.signal),
          fetchJson<HealthResponse>("/api/health", controller.signal, {
            allowUnhealthy: true,
          }),
          fetchJson<CoreDetectionsResponse>(`/api/core/detections?limit=80`, controller.signal),
          fetchJson<CoreAlertsResponse>(`/api/core/alerts?limit=80&open=1`, controller.signal),
          fetchJson<CoreMonitorStatusResponse>("/api/core/monitor-status", controller.signal),
          fetchJson<CoreAlertHistoryResponse>("/api/core/alert-history?limit=40", controller.signal),
        ]);

        if (!disposed) {
          const errors: string[] = [];
          let successfulReads = 0;

          if (eventsResult.status === "fulfilled") {
            if (Array.isArray(eventsResult.value.events)) {
              setEvents(eventsResult.value.events.map(normalizeEvent));
              successfulReads += 1;
            } else {
              errors.push("Events API response is missing the events array.");
            }
          } else if (!isAbortError(eventsResult.reason)) {
            errors.push(`Events: ${errorMessage(eventsResult.reason)}`);
          }

          if (pointsResult.status === "fulfilled") {
            if (Array.isArray(pointsResult.value.points)) {
              setPoints(pointsResult.value.points);
              setLatest(pointsResult.value.latest ?? null);
              setBusStats({
                total: pointsResult.value.total ?? 0,
                pending: pointsResult.value.pending ?? 0,
                processed: pointsResult.value.processed ?? 0,
              });
              successfulReads += 1;
            } else {
              errors.push("Points API response is missing the points array.");
            }
          } else if (!isAbortError(pointsResult.reason)) {
            errors.push(`Points: ${errorMessage(pointsResult.reason)}`);
          }

          if (coreDetResult.status === "fulfilled") {
            setCoreDetections(
              Array.isArray(coreDetResult.value.detections)
                ? coreDetResult.value.detections
                : [],
            );
          } else if (!isAbortError(coreDetResult.reason)) {
            // Core optional until worker has run
            setCoreDetections([]);
          }

          if (coreAlertResult.status === "fulfilled") {
            setCoreAlerts(
              Array.isArray(coreAlertResult.value.alerts)
                ? coreAlertResult.value.alerts
                : [],
            );
          } else if (!isAbortError(coreAlertResult.reason)) {
            setCoreAlerts([]);
          }

          if (coreMonitorResult.status === "fulfilled") {
            setCoreMonitor(coreMonitorResult.value);
          } else if (!isAbortError(coreMonitorResult.reason)) {
            setCoreMonitor(null);
            errors.push(`Core monitor: ${errorMessage(coreMonitorResult.reason)}`);
          }

          if (coreHistoryResult.status === "fulfilled") {
            setCoreAlertHistory(Array.isArray(coreHistoryResult.value.history) ? coreHistoryResult.value.history : []);
          } else if (!isAbortError(coreHistoryResult.reason)) {
            setCoreAlertHistory([]);
          }

          if (healthResult.status === "fulfilled") {
            setHealth(healthResult.value);
            successfulReads += 1;
            if (healthResult.value.ok === false) {
              errors.push(
                healthResult.value.error || "One or more local data stores are unhealthy.",
              );
            }
          } else if (!isAbortError(healthResult.reason)) {
            setHealth(null);
            errors.push(`Health: ${errorMessage(healthResult.reason)}`);
          }

          setApiError(errors.join(" · "));
          if (successfulReads > 0) {
            setLastUpdated(new Date().toISOString());
          }
        }
      } catch (error) {
        if (
          !disposed &&
          !(error instanceof DOMException && error.name === "AbortError")
        ) {
          setApiError(
            error instanceof Error ? error.message : "Failed to load dashboard",
          );
        }
      } finally {
        inFlight = false;
        if (!disposed) {
          setLoading(false);
          setRefreshing(false);
        }
      }
    };

    void load();
    const timer = window.setInterval(() => void load(), POLL_MS);
    return () => {
      disposed = true;
      window.clearInterval(timer);
      controller?.abort();
    };
  }, [token]);

  const filteredEvents = useMemo(() => {
    const q = search.trim().toLowerCase();
    return events.filter((event) => {
      const okFilter = filter === "All" || event.status === filter;
      const hay = [event.id, event.title, event.source, event.description, event.status]
        .join(" ")
        .toLowerCase();
      return okFilter && hay.includes(q);
    });
  }, [events, search, filter]);

  const eventCritical = events.filter((e) => e.status === "Critical").length;
  const eventWarning = events.filter((e) => e.status === "Warning").length;
  const isOpenCoreAlert = (alert: CoreAlert) =>
    String(alert.status || "").trim().toUpperCase() === "OPEN";
  const coreCriticalAlerts = coreAlerts.filter(
    (a) => isOpenCoreAlert(a) && String(a.severity || "").toLowerCase() === "critical",
  );
  const coreWarningAlerts = coreAlerts.filter(
    (a) => isOpenCoreAlert(a) && String(a.severity || "").toLowerCase() === "warning",
  );
  const criticalCount = Math.max(eventCritical, coreCriticalAlerts.length);
  const warningCount = Math.max(eventWarning, coreWarningAlerts.length);
  const isConnected = health?.ok === true;
  const coreSummary = coreMonitor?.summary ?? {
    total: 0,
    healthy: 0,
    warning: 0,
    critical: 0,
    waiting: 0,
    unknown: 0,
    open_alerts: 0,
  };

  const openCoreSorted = coreAlerts.filter(isOpenCoreAlert).sort((a, b) => {
    const sa = String(a.severity || "").toLowerCase() === "critical" ? 0 : 1;
    const sb = String(b.severity || "").toLowerCase() === "critical" ? 0 : 1;
    return sa - sb || String(b.last_seen_utc || "").localeCompare(String(a.last_seen_utc || ""));
  });

  const chartData = useMemo(
    () =>
      points.map((p) => ({
        label: p.label_iran,
        value: p.value,
        full: p.datetime_iran,
      })),
    [points],
  );

  return (
    <div className="app-shell">
      <aside className="sidebar">
        <div className="sidebar-brand">
          <div className="logo">SR</div>
          <div className="sidebar-brand-copy">
            <strong>SHAD + RUBIKA</strong>
            <span>Traffic intelligence console</span>
            <small>OPERATIONS CONSOLE</small>
          </div>
        </div>

        <nav className="side-nav" aria-label="Main navigation">
          {NAV_GROUPS.map((group) => (
            <div className="side-nav-group" key={group.label}>
              <span className="side-nav-label">{group.label}</span>
              <div className="side-nav-items">
                {group.items.map((item) => {
                  const Icon = item.icon;
                  return (
                    <button
                      key={item.id}
                      type="button"
                      className={nav === item.id ? "active" : ""}
                      onClick={() => setNav(item.id)}
                      aria-current={nav === item.id ? "page" : undefined}
                    >
                      <Icon size={17} strokeWidth={nav === item.id ? 2.3 : 1.8} />
                      <span className="nav-item-label">{item.label}</span>
                      {item.id === "collector" ? (
                        <span className="nav-live-badge"><span /> LIVE</span>
                      ) : (
                        <span className="nav-chevron" aria-hidden="true">›</span>
                      )}
                    </button>
                  );
                })}
              </div>
            </div>
          ))}
        </nav>

        <div className="sidebar-foot">
          <span className={`conn ${isConnected ? "ok" : "bad"}`}>
            {isConnected ? <Wifi size={14} /> : <WifiOff size={14} />}
            {isConnected ? "Data path live" : "Stores need attention"}
          </span>
        </div>
      </aside>

      <div className="main">
        <header className="topbar">
          <div>
            <h1>
              {nav === "overview"
                ? "Operations overview"
                : NAV.find((n) => n.id === nav)?.label}
            </h1>
            <p className="subtitle">
              {nav === "collector" ? "Operational telemetry · live freshness · queue diagnostics" : nav === "shad-rubika" ? "Live traffic · historical weekday comparison · detector context" : "Operations workspace · live data · read-only monitoring"}
            </p>
          </div>
          <div className="top-actions">
            <span className="live-clock" title="Asia/Tehran">
              <Clock3 size={14} />
              {liveClock || "—"}
              <em>IRAN</em>
            </span>
            <span className="muted">
              Sync {lastUpdated ? formatDateTime(lastUpdated) : "—"}
            </span>
            <span className={"topbar-refresh-state " + (refreshing ? "is-refreshing" : "")}>
              <span aria-hidden="true" />
              {refreshing ? "Neural sync…" : "Autonomous · 5s"}
            </span>
            <button type="button" className="btn" onClick={refreshNow}>
              <RefreshCw size={15} className={refreshing ? "spin" : ""} />
              Refresh
            </button>
          </div>
        </header>

        <div className="intel-rail" aria-label="System intelligence status">
          <div className={"intel-chip " + (isConnected ? "is-live" : "is-bad")}>
            <span className="pulse-dot" />
            <small>Data plane</small>
            <strong>{isConnected ? "Linked" : "Degraded"}</strong>
            <span className="meta">SQLite bus · events · core</span>
          </div>
          <div className={"intel-chip " + (refreshing ? "is-warn" : "is-live")}>
            <span className="pulse-dot" />
            <small>Telemetry cycle</small>
            <strong>{refreshing ? "Ingesting" : "Streaming"}</strong>
            <span className="meta">Poll every 5 seconds</span>
          </div>
          <div className={"intel-chip " + (criticalCount > 0 ? "is-bad" : warningCount > 0 ? "is-warn" : "is-live")}>
            <span className="pulse-dot" />
            <small>Signal health</small>
            <strong>{criticalCount > 0 ? criticalCount + " critical" : warningCount > 0 ? warningCount + " warning" : "Nominal"}</strong>
            <span className="meta">{events.length} recent events in view</span>
          </div>
          <div className="intel-chip is-live">
            <span className="pulse-dot" />
            <small>Queue pressure</small>
            <strong>{busStats.pending.toLocaleString()} pending</strong>
            <span className="meta">{busStats.total.toLocaleString()} total · {busStats.processed.toLocaleString()} done</span>
          </div>
        </div>

        {apiError && (
          <div className="alert">
            <AlertCircle size={18} />
            <span>{apiError}</span>
            <button type="button" onClick={refreshNow}>
              Retry
            </button>
          </div>
        )}

        {nav === "series" ? (
          <SeriesPage />
        ) : nav === "baseline" ? (
          <BaselinePage />
        ) : nav === "rules" ? (
          <RulesConfigPage />
        ) : nav === "evaluations" ? (
          <EvaluationsPage />
        ) : nav === "system-status" ? (
          <SystemStatusPage />
        ) : nav === "shad-rubika" ? (
          <ShadRubikaDashboard />
        ) : nav === "collector" ? (
          <CollectorStatusPage />
        ) : nav === "reports" ? (
          <section className="module-page">
            <div className="module-heading">
              <span className="module-icon"><BarChart3 size={20} /></span>
              <div>
                <h2>Reports & exports</h2>
                <p>Export the data currently loaded by this dashboard.</p>
              </div>
            </div>

            <div className="report-actions">
              <article className="module-card">
                <FileText size={22} />
                <h3>Operational events</h3>
                <p>{events.length} recent event records loaded from SQLite.</p>
                <button
                  type="button"
                  className="btn"
                  disabled={events.length === 0}
                  onClick={() => downloadCsv("collector-events.csv", events.map((event) => ({
                    id: event.id,
                    time_utc: event.time,
                    status: event.status,
                    type: event.title,
                    source: event.source,
                    value: event.value,
                    description: event.description,
                  })))}
                >
                  Export events CSV
                </button>
              </article>

              <article className="module-card">
                <TrendingUp size={22} />
                <h3>Traffic points</h3>
                <p>{points.length} recent points loaded from the points database.</p>
                <button
                  type="button"
                  className="btn"
                  disabled={points.length === 0}
                  onClick={() => downloadCsv("traffic-points.csv", points.map((point) => ({
                    id: point.id,
                    series_id: point.series_id,
                    timestamp_ms: point.timestamp_ms,
                    datetime_iran: point.datetime_iran,
                    value: point.value,
                    processed: point.processed,
                  })))}
                >
                  Export points CSV
                </button>
              </article>
            </div>

            <div className="module-notice">
              <InfoIcon />
              <p>
                These exports contain only the recent records loaded by this page
                ({EVENT_LIMIT} events and {POINT_LIMIT} points maximum). Full historical,
                scheduled and PDF reports require the future report API and are not
                represented as available yet.
              </p>
            </div>
          </section>
        ) : nav === "logs" ? (
          <section className="card logs-module">
            <div className="card-head">
              <div>
                <h2><Activity size={18} /> Collector event log</h2>
                <p>Search and inspect recent operational signals.</p>
              </div>
              <span className="tag">{filteredEvents.length}/{events.length}</span>
            </div>

            <div className="toolbar">
              <label className="search">
                <Search size={15} />
                <input
                  value={search}
                  onChange={(event) => setSearch(event.target.value)}
                  placeholder="Search event ID, source or message..."
                  aria-label="Search collector events"
                />
              </label>
              <div className="filters" aria-label="Filter event severity">
                {FILTERS.map((item) => (
                  <button
                    key={item}
                    type="button"
                    className={filter === item ? "active" : ""}
                    onClick={() => setFilter(item)}
                    aria-pressed={filter === item}
                  >
                    {item}
                  </button>
                ))}
              </div>
            </div>

            <div className="event-list logs-list">
              {filteredEvents.length === 0 ? (
                <div className="empty compact">
                  <ShieldAlert size={22} />
                  <p>{loading ? "Loading events..." : "No events match this filter."}</p>
                </div>
              ) : (
                filteredEvents.map((event) => (
                  <article key={event.id} className="event-row">
                    <div className="event-main">
                      <div className="event-title-row">
                        <StatusPill status={event.status} />
                        <strong>{event.title}</strong>
                      </div>
                      <p>{event.description || "—"}</p>
                      <div className="event-meta">
                        <span>{event.source}</span>
                        <span>{event.id}</span>
                      </div>
                    </div>
                    <time dateTime={event.time} title={event.time}>
                      {formatTime(event.time)}
                    </time>
                  </article>
                ))
              )}
            </div>
          </section>
        ) : nav === "core" ? (
          <section className="card logs-module core-monitor-module">
            <div className="card-head">
              <div>
                <h2><ShieldAlert size={18} /> Core · all-series monitoring</h2>
                <p>Operational rules (spike / missing) for every Collector axis, plus multi-panel baseline L1/L2/L3 where a baseline file is loaded and series detection is enabled in core.json.</p>
              </div>
              <span className="tag">{coreSummary.open_alerts} active</span>
            </div>

            <div className="core-monitor-kpis">
              <article className="core-monitor-kpi">
                <span>MONITORED AXES</span>
                <strong>{coreSummary.total}</strong>
                <small>Enabled Collector series</small>
              </article>
              <article className="core-monitor-kpi is-healthy">
                <span>HEALTHY</span>
                <strong>{coreSummary.healthy}</strong>
                <small>Within adjusted freshness limits</small>
              </article>
              <article className="core-monitor-kpi is-warning">
                <span>WARNING</span>
                <strong>{coreSummary.warning}</strong>
                <small>Requires operator review</small>
              </article>
              <article className="core-monitor-kpi is-critical">
                <span>CRITICAL</span>
                <strong>{coreSummary.critical}</strong>
                <small>Threshold escalated or no data</small>
              </article>
              <article className="core-monitor-kpi is-baseline">
                <span>BASELINE ACTIVE</span>
                <strong>{coreMonitor?.summary?.baseline_active == null ? "—" : coreMonitor.summary.baseline_active}</strong>
                <small>{coreMonitor?.summary?.baseline_active == null ? "Not reported by API" : "Series with file + detect on"}</small>
              </article>
              <article className={"core-monitor-kpi " + ((coreSummary.baseline_configured_missing_file ?? 0) > 0 ? "is-warning" : "")}>
                <span>BASELINE MISSING FILE</span>
                <strong>{coreMonitor?.summary?.baseline_configured_missing_file == null ? "—" : coreMonitor.summary.baseline_configured_missing_file}</strong>
                <small>{coreMonitor?.summary?.baseline_configured_missing_file == null ? "Not reported by API" : "Enabled in config, no parquet yet"}</small>
              </article>

            </div>

            <div className="core-monitor-policy">
              <div>
                <strong>Operational policy</strong>
                <p>
                  Ops: point-to-point change (±20% default) and data silence after expected lag.
                  Baseline: L1/L2/L3 against per-panel parquet under data/baseline/&#123;folder&#125; when coverage is BL ON.
                  Panel map count: {coreMonitor?.baseline?.panel_map_count ?? "—"} · active {coreMonitor?.summary?.baseline_active ?? "—"}.
                </p>
              </div>
              <div className="core-policy-values">
                <span><small>Default source lag</small><strong>{formatSeconds(coreMonitor?.thresholds?.expected_lag_default_seconds)}</strong></span>
                <span><small>Warn after missed slots</small><strong>{coreMonitor?.thresholds?.warn_after_missed_slots ?? "—"}</strong></span>
                <span><small>Critical after missed slots</small><strong>{coreMonitor?.thresholds?.critical_after_missed_slots ?? "—"}</strong></span>
              </div>
            </div>

            {coreMonitor?.source && (!coreMonitor.source.points_database_available || !coreMonitor.source.alert_state_database_available) && (
              <div className="core-monitor-source-warning">
                <AlertCircle size={16} />
                <div>
                  <strong>Some monitoring data sources are unavailable</strong>
                  <p>{coreMonitor.source.points_error || coreMonitor.source.alert_state_error || "A Core data store could not be verified."}</p>
                </div>
              </div>
            )}

            <h3 className="core-subtitle">
              Monitored panels and axes
              <span className="core-subtitle-meta">{coreMonitor?.series?.length ?? 0} series · refreshed every {POLL_MS / 1000}s</span>
            </h3>
            <div className="table-wrap core-monitor-table-wrap">
              <table className="data-table core-monitor-table">
                <thead>
                  <tr>
                    <th>Health</th>
                    <th>Panel / axis</th>
                    <th>Series / item</th>
                    <th>Baseline</th>
                    <th>Latest value</th>
                    <th>Last source point (Iran)</th>
                    <th>Effective lag (after source lag)</th>
                    <th>Open</th>
                    <th>Investigation</th>
                  </tr>
                </thead>
                <tbody>
                  {(coreMonitor?.series ?? []).length === 0 ? (
                    <tr><td colSpan={9} className="table-empty">{loading ? "Loading Core monitor…" : "No monitor rows returned. Start the Core worker and verify config/collector.json."}</td></tr>
                  ) : (
                    (coreMonitor?.series ?? []).map((series) => (
                      <tr key={series.series_id} className={`core-row-${series.status}`}>
                        <td><span className={`core-monitor-state state-${series.status}`}>{coreStatusLabel(series.status)}</span></td>
                        <td>
                          <strong>{series.panel_title || series.series_id}</strong>
                          <small className="core-axis-name">{series.axis_name || "Axis not named"}</small>
                          {series.panel_id !== null && series.panel_id !== undefined && <small>Panel #{series.panel_id}</small>}
                        </td>
                        <td>
                          <code>{series.series_id}</code>
                          {series.itemid && <small>itemid {series.itemid}</small>}
                        </td>
                        <td>
                          <span className={"core-bl-pill is-" + (series.baseline_coverage || "off")}>
                            {series.baseline_coverage === "active"
                              ? "BL READY"
                              : series.baseline_coverage === "configured_missing_file"
                                ? "BL MISSING"
                                : series.baseline_coverage === "configured_invalid_file"
                                  ? "BL INVALID"
                                  : series.baseline_coverage === "configured_no_ready_slots"
                                    ? "BL NO READY"
                                    : series.baseline_coverage === "configured_partial_file"
                                      ? "BL PARTIAL"
                                      : series.baseline_coverage === "file_only"
                                      ? "BL FILE ONLY"
                                      : "BL OFF"}
                          </span>
                          <small className="core-axis-name">{series.panel_folder || "—"}</small>
                          <small className="core-bl-meta">
                            {series.baseline_details
                              ? `${series.baseline_details.ready_slots ?? 0}/${series.baseline_details.slots_total ?? 0} READY slots`
                              : "Slot inventory unavailable"}
                          </small>
                          {series.baseline_thresholds?.high_pct != null && (
                            <small>
                              L1 +{series.baseline_thresholds.high_pct}% / {series.baseline_thresholds.low_pct}%
                              {series.baseline_thresholds.z_threshold != null ? ` · z≥${series.baseline_thresholds.z_threshold}` : ""}
                            </small>
                          )}
                        </td>
                        <td className="core-value-cell">
                          {typeof series.latest_value === "number" ? formatValue(series.latest_value) : series.latest_value ?? "—"}
                        </td>
                        <td>
                          <strong>{series.latest_time_iran || "No point stored"}</strong>
                          <small>{series.last_collected_at_utc ? `collected ${formatDateTimeIran(series.last_collected_at_utc)}` : "—"}</small>
                        </td>
                        <td>
                          <strong>{formatSeconds(series.effective_age_seconds)}</strong>
                          <small>raw age {formatSeconds(series.raw_age_seconds)} · per-series Grafana lag allowance {formatSeconds(series.expected_lag_seconds)}</small>
                          {typeof series.missed_slots === "number" && series.missed_slots > 0 && <small>{series.missed_slots} missed slot(s)</small>}
                        </td>
                        <td>
                          <span className={series.active_alert_count > 0 ? "core-open-alert-count is-open" : "core-open-alert-count"}>
                            {series.active_alert_count}
                          </span>
                          {series.active_alerts?.[0] && <small>{series.active_alerts[0].severity}</small>}
                        </td>
                        <td>
                          <details className="core-row-details">
                            <summary>Evidence</summary>
                            <p>{series.reason}</p>
                            <dl>
                              <div><dt>Cadence</dt><dd>{formatSeconds(series.interval_seconds)}</dd></div>
                              <div><dt>Source lag allowance</dt><dd>{formatSeconds(series.expected_lag_seconds)}</dd></div>
                              <div><dt>Change band</dt><dd>+{String(series.rule_thresholds?.point_change?.high_pct ?? 20)}% / {String(series.rule_thresholds?.point_change?.low_pct ?? -20)}%</dd></div>
                              <div><dt>Change escalation</dt><dd>warn {String(series.rule_thresholds?.point_change?.warn_after_hits ?? 1)} hit(s) · critical {String(series.rule_thresholds?.point_change?.critical_after_hits ?? 2)}</dd></div>
                              <div><dt>Missing escalation</dt><dd>warn {String(series.rule_thresholds?.missing_data?.warn_after_missed_slots ?? 1)} slot(s) · critical {String(series.rule_thresholds?.missing_data?.critical_after_missed_slots ?? 2)}</dd></div>
                              <div><dt>Never-seen grace</dt><dd>{formatSeconds(typeof series.rule_thresholds?.missing_data?.never_seen_warn_after_seconds === "number" ? series.rule_thresholds.missing_data.never_seen_warn_after_seconds : undefined)} / {formatSeconds(typeof series.rule_thresholds?.missing_data?.never_seen_critical_after_seconds === "number" ? series.rule_thresholds.missing_data.never_seen_critical_after_seconds : undefined)}</dd></div>
                              <div><dt>Baseline folder</dt><dd>{series.panel_folder || "—"}</dd></div>
                              <div><dt>Baseline file</dt><dd>{series.baseline_file || (series.baseline_loaded ? "found" : "missing")}</dd></div>
                              <div><dt>Baseline detect</dt><dd>{series.baseline_detect_enabled ? "enabled" : "disabled"} · {series.baseline_coverage || "off"}</dd></div>
                              <div><dt>Baseline slots</dt><dd>{series.baseline_details?.ready_slots ?? 0} READY / {series.baseline_details?.slots_total ?? 0} total · {series.baseline_details?.missing_slots ?? 5040} missing</dd></div>
                              <div><dt>Baseline samples</dt><dd>{formatValue(series.baseline_details?.total_samples ?? 0)} total · count per slot {series.baseline_details?.sample_count_min ?? "—"} / {series.baseline_details?.sample_count_median ?? "—"} / {series.baseline_details?.sample_count_max ?? "—"}</dd></div>
                              <div><dt>Core runtime</dt><dd>{series.baseline_details?.core_runtime?.state || "not_reported"} · {series.baseline_details?.core_runtime?.updated_at_utc || "—"}</dd></div>
                              <div><dt>Query</dt><dd>{series.query_file || "—"}</dd></div>
                              <div><dt>Endpoint</dt><dd>{series.endpoint || "—"}</dd></div>
                            </dl>
                            {series.dashboard_url && <a href={series.dashboard_url} target="_blank" rel="noreferrer">Open source Grafana panel ↗</a>}
                            {series.bus_error && <p className="core-evidence-error">{series.bus_error}</p>}
                          </details>
                        </td>
                      </tr>
                    ))
                  )}
                </tbody>
              </table>
            </div>

            <h3 className="core-subtitle">
              Baseline inventory
              <span className="core-subtitle-meta">
                {coreMonitor?.baseline?.panel_map_count ?? coreMonitor?.series?.length ?? 0} mapped series · {coreMonitor?.summary?.baseline_ready_slots ?? 0} READY slots · refreshed with Core monitor
              </span>
            </h3>
            <div className="baseline-inventory-kpis">
              <article><span>CORE SYNCHRONISED</span><strong>{coreMonitor?.summary?.baseline_core_synced ?? "—"}</strong><small>Fresh worker index matches disk signature</small></article>
              <article><span>CORE OUT OF SYNC</span><strong>{coreMonitor?.summary?.baseline_core_out_of_sync ?? "—"}</strong><small>Stale, not loaded, or signature mismatch</small></article>
              <article><span>FILES MISSING</span><strong>{coreMonitor?.summary?.baseline_configured_missing_file ?? "—"}</strong><small>Baseline expected but not present</small></article>
              <article><span>INVALID / PARTIAL / NO READY</span><strong>{(coreMonitor?.summary?.baseline_configured_invalid_file ?? 0) + (coreMonitor?.summary?.baseline_configured_partial_file ?? 0) + (coreMonitor?.summary?.baseline_configured_no_ready_slots ?? 0)}</strong><small>Invalid, partially rejected, or no READY slots</small></article>
              <article><span>READY SLOTS</span><strong>{(coreMonitor?.summary?.baseline_ready_slots ?? 0).toLocaleString()}</strong><small>Across all monitored series</small></article>
              <article><span>TOTAL SAMPLES</span><strong>{formatValue(coreMonitor?.summary?.baseline_total_samples ?? 0)}</strong><small>Sum of historical samples per slot</small></article>
            </div>
            <p className="baseline-inventory-note">
              Each series has 5,040 expected weekly slots (7 weekdays × 720 two-minute slots).
              Core sync is reported separately from disk validity: a file can exist while the running worker is stale or out of sync.
            </p>
            <div className="table-wrap baseline-inventory-wrap">
              <table className="data-table baseline-inventory-table">
                <thead><tr><th>Panel / series</th><th>Baseline status</th><th>Core sync</th><th>Slots</th><th>Samples</th><th>Training window</th><th>File</th><th>Details</th></tr></thead>
                <tbody>
                  {(coreMonitor?.series ?? []).length === 0 ? (
                    <tr><td colSpan={8} className="table-empty">Baseline inventory has no monitored series.</td></tr>
                  ) : (coreMonitor?.series ?? []).map((series) => {
                    const d = series.baseline_details;
                    const meta = d?.report_meta ?? {};
                    const aggregates = d?.field_aggregates ?? {};
                    const runtime = d?.core_runtime;
                    const status = series.baseline_coverage || "off";
                    const statusLabel = status === "active" ? "READY / DETECT ON"
                      : status === "configured_missing_file" ? "MISSING FILE"
                        : status === "configured_invalid_file" ? "INVALID / UNREADABLE"
                          : status === "configured_no_ready_slots" ? "NO READY SLOTS"
                            : status === "configured_partial_file" ? "PARTIAL / INVALID ROWS"
                              : status === "file_only" ? "VALID FILE / DETECT OFF" : "OFF";
                    const windowStart = typeof meta.window_start === "string" ? meta.window_start : "—";
                    const windowEnd = typeof meta.window_end === "string" ? meta.window_end : "—";
                    return (
                      <tr key={`baseline-${series.series_id}`}>
                        <td><strong>{series.panel_title || series.series_id}</strong><small><code>{series.series_id}</code></small><small>{series.panel_folder || "No mapped folder"}</small></td>
                        <td><span className={`core-bl-pill is-${status}`}>{statusLabel}</span><small>{series.baseline_file || "No baseline file on disk"}</small></td>
                        <td><span className={`baseline-runtime-pill is-${runtime?.state || "not_reported"}`}>{(runtime?.state || "not_reported").replace(/_/g, " ").toUpperCase()}</span><small>{runtime?.updated_at_utc || "Core has not reported a baseline load"}</small></td>
                        <td><strong>{(d?.ready_slots ?? 0).toLocaleString()} / {(d?.slots_total ?? 0).toLocaleString()}</strong><small>{(d?.missing_slots ?? 5040).toLocaleString()} missing of {(d?.expected_slots ?? 5040).toLocaleString()}</small><div className="baseline-slot-meter"><i style={{ width: `${Math.min(100, Math.max(0, d?.slot_coverage_pct ?? 0))}%` }} /></div><small>{(d?.slot_coverage_pct ?? 0).toFixed(1)}% total coverage · {(d?.ready_coverage_pct ?? 0).toFixed(1)}% READY coverage · {d?.insufficient_slots ?? 0} insufficient</small></td>
                        <td><strong>{formatValue(d?.total_samples ?? 0)}</strong><small>count per slot min / median / max</small><small>{d?.sample_count_min ?? "—"} / {d?.sample_count_median ?? "—"} / {d?.sample_count_max ?? "—"}</small></td>
                        <td><strong>{windowStart} → {windowEnd}</strong><small>{meta.window_days != null ? `${String(meta.window_days)} day window` : "Build metadata unavailable"}</small><small>{meta.rows_in_window != null ? `${formatValue(Number(meta.rows_in_window))} prepared rows` : ""}</small></td>
                        <td><strong>{d?.file_exists ? formatBytes(d.file_size_bytes) : "No file"}</strong><small>{d?.file_format ? d.file_format.toUpperCase() : "—"} · {d?.file_modified_at_utc || "—"}</small><small>{d?.file_exists ? "On disk" : "Not found"}</small></td>
                        <td>
                          <details className="baseline-inventory-details">
                            <summary>Inspect full baseline</summary>
                            <div className="baseline-detail-grid">
                              <div><span>File path</span><code>{series.baseline_file || "—"}</code></div>
                              <div><span>Mapped / actual folder</span><strong>{series.panel_folder || "—"} / {d?.actual_file_folder || "—"}</strong></div>
                              <div><span>Invalid rows skipped</span><strong>{d?.source_invalid_rows ?? 0}</strong></div>
                              <div><span>Build version</span><strong>{String(meta.baseline_version ?? "—")}</strong></div>
                              <div><span>Built at (UTC)</span><strong>{String(meta.built_at_utc ?? "—")}</strong></div>
                              <div><span>History coverage</span><strong>{String(meta.history_date_min ?? "—")} → {String(meta.history_date_max ?? "—")}</strong></div>
                              <div><span>Window rows</span><strong>{String(meta.rows_in_window ?? "—")}</strong></div>
                              <div><span>Min samples for READY</span><strong>{String(meta.min_samples ?? "—")}</strong></div>
                              <div><span>Core-preferred file</span><strong>{d?.file_format || "—"} · {formatBytes(d?.file_size_bytes)}</strong></div>
                              <div><span>Parquet file</span><strong>{d?.file_inventory?.parquet?.exists ? formatBytes(d.file_inventory.parquet.size_bytes) : "Not present"}</strong><small>{d?.file_inventory?.parquet?.path || "—"} · {d?.file_inventory?.parquet?.modified_at_utc || "—"}</small></div>
                              <div><span>CSV fallback file</span><strong>{d?.file_inventory?.csv?.exists ? formatBytes(d.file_inventory.csv.size_bytes) : "Not present"}</strong><small>{d?.file_inventory?.csv?.path || "—"} · {d?.file_inventory?.csv?.modified_at_utc || "—"}</small></div>
                              <div><span>Build report JSON</span><strong>{formatBytes(d?.report_file_size_bytes)} · {d?.report_file_modified_at_utc || "—"}</strong></div>
                              <div><span>File modified (UTC)</span><strong>{d?.file_modified_at_utc || "—"}</strong></div>
                              <div><span>Core runtime</span><strong>{runtime?.state || "not_reported"} · PID {runtime?.pid ?? "—"}</strong></div>
                              <div><span>Runtime signature</span><strong>{runtime?.signature_matches ? "Matches disk" : "Does not match disk"}</strong></div>
                              <div><span>Core loaded slots</span><strong>{runtime?.ready_slots ?? 0} READY / {runtime?.slots_total ?? 0} total</strong></div>
                              <div><span>Report file</span><code>{d?.report_path || "—"}</code></div>
                              <div><span>Loader errors</span><strong>{d?.loader?.load_errors ?? 0}</strong></div>
                            </div>
                            <h4>Complete saved baseline report metadata</h4>
                            <pre className="baseline-meta-json">{JSON.stringify(meta, null, 2)}</pre>
                            <h4>Validated per-slot statistics (min / median / mean / max)</h4>
                            <div className="table-wrap"><table className="data-table baseline-stat-table">
                              <thead><tr><th>Field</th><th>Min</th><th>Median</th><th>Mean</th><th>Max</th></tr></thead>
                              <tbody>{Object.entries(aggregates).map(([field, values]) => <tr key={field}><td><code>{field}</code></td><td>{values.min == null ? "—" : formatValue(values.min)}</td><td>{values.median == null ? "—" : formatValue(values.median)}</td><td>{values.mean == null ? "—" : formatValue(values.mean)}</td><td>{values.max == null ? "—" : formatValue(values.max)}</td></tr>)}</tbody>
                            </table></div>
                            <p className="baseline-detail-footnote">These aggregates summarize validated baseline slot rows, not raw traffic points. Sample counts per slot: {d?.sample_count_min ?? "—"} / {d?.sample_count_median ?? "—"} / {d?.sample_count_max ?? "—"}. Slot statuses: {Object.entries(d?.status_counts ?? {}).map(([key, value]) => `${key}=${value}`).join(" · ") || "no indexed slots"}. Weekday distribution (weekday index=count): {Object.entries(d?.weekday_counts ?? {}).map(([key, value]) => `${key}=${value}`).join(" · ") || "—"}.</p>
                            {d?.loader?.sources?.map((source, index) => <p className="baseline-detail-footnote" key={index}>Loader: {String(source.path ?? "—")} · indexed {String(source.rows_indexed ?? 0)} · invalid keys {String(source.invalid_keys ?? 0)} · invalid values {String(source.invalid_values ?? 0)} · duplicates {String(source.duplicates_skipped ?? 0)}</p>)}
                          </details>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>

            <h3 className="core-subtitle">
              Active alerts
              <span className="core-subtitle-meta">{coreAlerts.length} records loaded</span>
            </h3>
            <p className="core-subtitle-meta">
              FP feedback requires a reason. After saving, confirm whether to resolve this exact alert;
              cancelling the confirmation records the label and keeps the alert OPEN.
            </p>
            {feedbackMsg && (
              <div className="core-feedback-banner" role="status">{feedbackMsg}</div>
            )}
            <div className="table-wrap">
              <table className="data-table core-alert-table">
                <thead>
                  <tr>
                    <th>Status</th>
                    <th>Severity</th>
                    <th>Panel / series</th>
                    <th>Signal</th>
                    <th>Evidence</th>
                    <th>First seen</th>
                    <th>Last seen</th>
                    <th>Feedback</th>
                  </tr>
                </thead>
                <tbody>
                  {coreAlerts.length === 0 ? (
                    <tr><td colSpan={8} className="table-empty">{loading ? "Loading…" : "No Core alerts yet. The Core worker must run for operational alerts to be evaluated."}</td></tr>
                  ) : (
                    coreAlerts.map((alert) => {
                      const detail = alert.detail ?? {};
                      const panelTitle = typeof detail.panel_title === "string" ? detail.panel_title : alert.series_id;
                      const axisName = typeof detail.axis_name === "string" ? detail.axis_name : "";
                      const sourceUrl = typeof detail.dashboard_url === "string" ? detail.dashboard_url : "";
                      const sev = String(alert.severity || "none").toLowerCase();
                      const chips = alertWhyChips(alert);
                      const evidence = alertEvidence(alert);
                      return (
                        <tr key={`alert-${alert.id}`} className={`core-alert-row is-${sev}`}>
                          <td><span className={`pill pill-${alert.status === "OPEN" ? (sev === "critical" ? "critical" : "warning") : "info"}`}>{alert.status}</span></td>
                          <td><span className={`sev-tag is-${sev}`}>{String(alert.severity || "—").toUpperCase()}</span></td>
                          <td>
                            <strong>{panelTitle}</strong>
                            <small className="core-axis-name">{axisName || alert.series_id}</small>
                            <small><code>{alert.series_id}</code></small>
                            {sourceUrl && <a className="core-inline-link" href={sourceUrl} target="_blank" rel="noreferrer">Open panel ↗</a>}
                          </td>
                          <td>
                            <strong className={`signal-tag is-${String(alert.direction || "").toLowerCase()}`}>{alert.direction}</strong>
                          </td>
                          <td className="core-evidence-cell">
                            <div className="core-alert-title">{alert.title}</div>
                            <div className="core-alert-evidence">{evidence}</div>
                            {chips.length > 0 && (
                              <div className="core-why-chips">
                                {chips.map((c) => (
                                  <span key={c.label} className="core-why-chip"><em>{c.label}</em> {c.value}</span>
                                ))}
                              </div>
                            )}
                            <details className="core-row-details">
                              <summary>Full investigation · {alertEvidenceRows(alert).length + alertDetectorHits(alert).length} evidence items</summary>
                              {typeof detail.explanation === "string" && detail.explanation.trim() && (
                                <p className="core-alert-explanation">{detail.explanation}</p>
                              )}
                              <dl>
                                {alertEvidenceRows(alert).map((item) => (
                                  <div key={item.label}><dt>{item.label}</dt><dd>{item.value}</dd></div>
                                ))}
                                {typeof detail.timestamp_ms === "number" && <div><dt>Triggered at (Iran time)</dt><dd>{formatEpochIran(detail.timestamp_ms)}</dd></div>}
                                {typeof detail.itemid === "string" && detail.itemid && <div><dt>Zabbix item</dt><dd>{detail.itemid}</dd></div>}
                                {typeof detail.query_file === "string" && detail.query_file && <div><dt>Query JSON</dt><dd>{detail.query_file}</dd></div>}
                              </dl>
                              {alertDetectorHits(alert).length > 0 && (
                                <div className="core-alert-votes">
                                  <strong>Detector-by-detector decision</strong>
                                  <div className="core-alert-votes-scroll">
                                    <table>
                                      <thead><tr><th>Detector</th><th>Vote</th><th>Score</th><th>Reason</th><th>Evidence</th></tr></thead>
                                      <tbody>
                                        {alertDetectorHits(alert).map((hit, index) => (
                                          <tr key={String(hit.detector_id || index)}>
                                            <td>{evidenceText(hit.detector_id)}</td>
                                            <td>{evidenceText(hit.status)}</td>
                                            <td>{evidenceText(hit.score)}</td>
                                            <td>{evidenceText(hit.reason)}</td>
                                            <td>{evidenceText(hit.detail)}</td>
                                          </tr>
                                        ))}
                                      </tbody>
                                    </table>
                                  </div>
                                </div>
                              )}
                              <details className="noc-alert-raw">
                                <summary>Raw structured alert payload</summary>
                                <pre>{JSON.stringify(detail, null, 2)}</pre>
                              </details>
                            </details>
                          </td>
                          <td>{formatDateTimeIran(alert.first_seen_utc)}</td>
                          <td>{formatDateTimeIran(alert.last_seen_utc)}</td>
                          <td className="core-feedback-cell">
                            <div className="core-feedback-actions">
                              <button
                                type="button"
                                className="fb-btn fb-tp"
                                disabled={feedbackBusy === alert.id}
                                title="True positive — real incident"
                                onClick={() => void submitAlertFeedback(alert, "true_positive")}
                              >TP</button>
                              <button
                                type="button"
                                className="fb-btn fb-fp"
                                disabled={feedbackBusy === alert.id}
                                title="False positive — noise"
                                onClick={() => void submitAlertFeedback(alert, "false_positive")}
                              >FP</button>
                              <button
                                type="button"
                                className="fb-btn fb-ex"
                                disabled={feedbackBusy === alert.id}
                                title="Expected / known behaviour"
                                onClick={() => void submitAlertFeedback(alert, "expected")}
                              >Exp</button>
                              {alert.status === "OPEN" && (
                                <button
                                  type="button"
                                  className="fb-btn fb-resolve"
                                  disabled={feedbackBusy === alert.id}
                                  title="Resolve open alert"
                                  onClick={() => void resolveAlert(alert)}
                                >Resolve</button>
                              )}
                            </div>
                          </td>
                        </tr>
                      );
                    })
                  )}
                </tbody>
              </table>
            </div>

            <h3 className="core-subtitle">
              Alert transition history
              <span className="core-subtitle-meta">{coreAlertHistory.length} recent transitions</span>
            </h3>
            <div className="core-alert-history">
              {coreAlertHistory.length === 0 ? (
                <div className="empty compact"><p>{loading ? "Loading alert history…" : "No transitions recorded yet. OPENED, ESCALATED and RESOLVED records appear here as Core evaluates samples."}</p></div>
              ) : (
                coreAlertHistory.slice(0, 20).map((entry) => (
                  <article className="core-history-row" key={entry.id}>
                    <span className={`core-history-event event-${entry.event_type.toLowerCase()}`}>{entry.event_type}</span>
                    <div>
                      <strong>{entry.title}</strong>
                      <small>{entry.series_id} · {entry.direction} · {entry.severity}</small>
                    </div>
                    <time>{formatDateTimeIran(entry.created_at_utc)}</time>
                  </article>
                ))
              )}
            </div>

            <h3 className="core-subtitle">Baseline detection log (optional)</h3>
            <div className="table-wrap">
              <table className="data-table">
                <thead><tr><th>Time (Iran)</th><th>Label</th><th>Severity</th><th>Agree</th><th>Value</th><th>Series</th><th>Baseline</th></tr></thead>
                <tbody>
                  {coreDetections.length === 0 ? (
                    <tr><td colSpan={7} className="table-empty">{loading ? "Loading…" : "No baseline detections yet. Operational monitoring above does not require a baseline."}</td></tr>
                  ) : coreDetections.map((detection) => (
                    <tr key={`det-${detection.id}`} className={detection.label.startsWith("ANOMALY") ? "row-anomaly" : ""}>
                      <td>{detection.time_iran || formatDateTime(detection.created_at_utc)}</td>
                      <td><strong className={detection.label.startsWith("ANOMALY") ? "text-anomaly" : ""}>{detection.label}</strong></td>
                      <td>{detection.severity}</td>
                      <td>{detection.agree}</td>
                      <td>{formatValue(detection.value)}</td>
                      <td>{detection.series_id}</td>
                      <td>{detection.baseline_status || "—"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>

        ) : nav === "core-config" ? (
          <CoreConfigPage />
        ) : nav === "settings" ? (
          <section className="module-page">
            <div className="module-heading">
              <span className="module-icon"><Settings size={20} /></span>
              <div>
                <h2>System diagnostics</h2>
                <p>Read-only diagnostics for the local dashboard and SQLite stores.</p>
              </div>
            </div>

            <div className="settings-grid">
              <article className="module-card">
                <Database size={21} />
                <h3>Events database</h3>
                <strong>{health?.events?.database ?? health?.database ?? "Not confirmed"}</strong>
                <p>Table: {health?.events?.table ?? health?.table ?? "—"}</p>
                <span className={health?.events?.readable ? "diagnostic-ok" : "diagnostic-bad"}>
                  {health?.events?.readable ? "Readable" : "Not confirmed"}
                </span>
                {health?.events?.error && <small>{health.events.error}</small>}
              </article>

              <article className="module-card">
                <Database size={21} />
                <h3>Points database</h3>
                <strong>{health?.points?.database ?? "Not confirmed"}</strong>
                <p>Table: {health?.points?.table ?? "—"}</p>
                <span className={health?.points?.readable ? "diagnostic-ok" : "diagnostic-bad"}>
                  {health?.points?.readable ? "Readable" : "Not confirmed"}
                </span>
                {health?.points?.error && <small>{health.points.error}</small>}
              </article>

              <article className="module-card">
                <Server size={21} />
                <h3>Dashboard API</h3>
                <strong>{isConnected ? "Data stores healthy" : "Health not confirmed"}</strong>
                <p>Local Python server · automatic refresh every {POLL_MS / 1000}s.</p>
                <span className={isConnected ? "diagnostic-ok" : "diagnostic-bad"}>
                  {isConnected ? "Healthy store checks" : "Degraded / unknown"}
                </span>
              </article>

              <article className="module-card">
                <ShieldAlert size={21} />
                <h3>Configuration management</h3>
                <strong>Managed via Core config</strong>
                <p>
                  Use the Core config page to edit settings. Saves are validated, revision-checked,
                  backed up, and hot-reloaded by the Core worker on its next poll.
                </p>
                <span className="diagnostic-neutral">Configuration changes are available</span>
              </article>
            </div>

            <div className="module-notice">
              <InfoIcon />
              <p>
                The Collector Live page reports process heartbeat and source-point freshness separately. A healthy process heartbeat confirms the loop is alive; it does not guarantee that Grafana data is current.
              </p>
            </div>
          </section>
        ) : (
          <>
            <section className="noc-hero" aria-label="Live operations command center">
              <div className="noc-hero-main">
                <div className="noc-pulse-ring" aria-hidden="true">
                  <span /><span /><span />
                  <Activity size={22} />
                </div>
                <div>
                  <div className="noc-eyebrow">
                    <span className={"noc-dot " + (isConnected ? "is-live" : "is-bad")} />
                    AUTONOMOUS NOC · IRAN {liveClock || "—"}
                  </div>
                  <h2>Operations intelligence center</h2>
                  <p>
                    Single surface for intake, thresholds, Core anomalies and traffic signal.
                    Auto-refresh every {POLL_MS / 1000}s — critical spikes, drops and outages surface here first.
                  </p>
                </div>
              </div>
              <div className="noc-hero-kpis">
                <article className={"noc-kpi " + (coreCriticalAlerts.length > 0 ? "is-crit" : "is-ok")}>
                  <small>CORE CRITICAL</small>
                  <strong>{coreCriticalAlerts.length}</strong>
                  <span>Open alerts with Critical severity</span>
                </article>
                <article className={"noc-kpi " + (coreSummary.critical > 0 ? "is-crit" : coreSummary.warning > 0 ? "is-warn" : "is-ok")}>
                  <small>SERIES HEALTH</small>
                  <strong>{coreSummary.healthy}/{coreSummary.total || "—"}</strong>
                  <span>warn {coreSummary.warning} · crit {coreSummary.critical}</span>
                </article>
                <article className="noc-kpi">
                  <small>BUS PRESSURE</small>
                  <strong>{busStats.pending.toLocaleString()}</strong>
                  <span>pending · {busStats.total.toLocaleString()} total</span>
                </article>
                <article className="noc-kpi">
                  <small>LATEST TRAFFIC</small>
                  <strong>{latest ? formatValue(latest.value) : loading ? "…" : "—"}</strong>
                  <span>{latest ? latest.datetime_iran : "awaiting collector"}</span>
                </article>
              </div>
            </section>

            <section className="noc-threshold-bar" aria-label="Detection sensitivity">
              <div>
                <strong>Sensitivity policy</strong>
                <p>
                  Point change ±{coreMonitor?.thresholds?.point_change_high_pct ?? 20}% ·
                  silence after lag budget · warn {coreMonitor?.thresholds?.warn_after_missed_slots ?? 2} slots ·
                  critical {coreMonitor?.thresholds?.critical_after_missed_slots ?? 2} slots ·
                  expected lag {formatSeconds(coreMonitor?.thresholds?.expected_lag_default_seconds ?? 360)}
                </p>
              </div>
              <div className="noc-threshold-chips">
                <span className={coreCriticalAlerts.length ? "is-crit" : "is-ok"}>
                  <Bell size={13} /> Core open {coreAlerts.length}
                </span>
                <span className={eventCritical ? "is-crit" : eventWarning ? "is-warn" : "is-ok"}>
                  <ShieldAlert size={13} /> Collector events C{eventCritical}/W{eventWarning}
                </span>
                <span className={isConnected ? "is-ok" : "is-bad"}>
                  <Radio size={13} /> API {isConnected ? "healthy" : "degraded"}
                </span>
                <span className={refreshing ? "is-warn" : "is-ok"}>
                  <RefreshCw size={13} /> {refreshing ? "syncing…" : "live"}
                </span>
              </div>
            </section>

            <div className="noc-board">
              <section className="noc-panel noc-alerts-panel">
                <div className="noc-panel-head">
                  <div>
                    <h3>Core critical & open alerts</h3>
                    <p>Live from Core worker — spikes, drops, outages and escalations.</p>
                  </div>
                  <span className={"noc-badge " + (coreCriticalAlerts.length ? "is-crit" : "is-ok")}>
                    {coreCriticalAlerts.length} critical · {coreAlerts.length} open
                  </span>
                </div>
                {openCoreSorted.length === 0 ? (
                  <div className="noc-empty is-ok">
                    <CheckCircle2 size={18} />
                    <p>No open Core alerts. Intelligence layer is watching all enabled series.</p>
                  </div>
                ) : (
                  <div className="noc-alert-list">
                    {openCoreSorted.slice(0, 10).map((alert) => {
                      const evidenceRows = alertEvidenceRows(alert);
                      const detectorHits = alertDetectorHits(alert);
                      const severity = String(alert.severity || "none").toLowerCase();
                      const severityClass = severity === "critical" ? "is-crit" : "is-warn";
                      return (
                      <article
                        key={alert.id}
                        className={"noc-alert-card " + severityClass}
                      >
                        <div className="noc-alert-top">
                          <strong>{alert.title || alert.series_id}</strong>
                          <span>{String(alert.severity || "").toUpperCase()}</span>
                        </div>
                        <div className="noc-alert-meta">
                          <code>{alert.series_id}</code>
                          <em>{alert.direction}</em>
                          <time>{formatDateTimeIran(alert.last_seen_utc || alert.first_seen_utc || "")}</time>
                        </div>
                        <p className="noc-alert-evidence">{alertEvidence(alert)}</p>
                        {(evidenceRows.length > 0 || detectorHits.length > 0) && (
                          <details className="noc-alert-investigation">
                            <summary>Investigation evidence · {evidenceRows.length + detectorHits.length} items</summary>
                            {evidenceRows.length > 0 && (
                              <dl className="noc-alert-evidence-grid">
                                {evidenceRows.map((item) => (
                                  <div key={item.label}>
                                    <dt>{item.label}</dt>
                                    <dd>{item.value}</dd>
                                  </div>
                                ))}
                              </dl>
                            )}
                            {detectorHits.length > 0 && (
                              <div className="noc-alert-detectors">
                                <strong>Baseline detector votes</strong>
                                <div className="noc-alert-detectors-scroll">
                                  <table>
                                    <thead><tr><th>Detector</th><th>Result</th><th>Score</th><th>Reason / evidence</th></tr></thead>
                                    <tbody>
                                      {detectorHits.map((hit, index) => (
                                        <tr key={String(hit.detector_id || index)}>
                                          <td>{evidenceText(hit.detector_id)}</td>
                                          <td>{evidenceText(hit.status)}</td>
                                          <td>{evidenceText(hit.score)}</td>
                                          <td>
                                            <span>{evidenceText(hit.reason)}</span>
                                            {hit.detail && <small>{evidenceText(hit.detail)}</small>}
                                          </td>
                                        </tr>
                                      ))}
                                    </tbody>
                                  </table>
                                </div>
                              </div>
                            )}
                            <details className="noc-alert-raw">
                              <summary>Raw structured alert payload</summary>
                              <pre>{JSON.stringify(alert.detail ?? {}, null, 2)}</pre>
                            </details>
                          </details>
                        )}
                      </article>
                    )})}
                  </div>
                )}
              </section>

              <section className="noc-panel">
                <div className="noc-panel-head">
                  <div>
                    <h3>Series health snapshot</h3>
                    <p>All monitored axes — status after lag budget.</p>
                  </div>
                  <span className="noc-badge">{coreSummary.total} series</span>
                </div>
                <div className="noc-series-mini">
                  {(coreMonitor?.series ?? []).length === 0 ? (
                    <div className="noc-empty">
                      <p>{loading ? "Loading monitor…" : "Start Core loop to populate series health."}</p>
                    </div>
                  ) : (
                    (coreMonitor?.series ?? []).slice(0, 12).map((series) => (
                      <div key={series.series_id} className={"noc-series-row state-" + series.status}>
                        <span className={"noc-series-dot state-" + series.status} />
                        <div>
                          <strong>{series.panel_title || series.series_id}</strong>
                          <small>{series.axis_name || series.series_id}</small>
                          <small className="core-bl-meta">
                            BL: {series.baseline_coverage || "off"}
                            {series.panel_folder ? ` · ${series.panel_folder}` : ""}
                            {series.baseline_thresholds?.high_pct != null
                              ? ` · L1 +${series.baseline_thresholds.high_pct}%/${series.baseline_thresholds.low_pct}%`
                              : ""}
                          </small>
                        </div>
                        <em>{coreStatusLabel(series.status)}</em>
                        <time>
                          {typeof series.effective_age_seconds === "number"
                            ? formatSeconds(series.effective_age_seconds)
                            : "—"}
                        </time>
                      </div>
                    ))
                  )}
                </div>
              </section>

              <section className="noc-panel noc-chart-panel">
                <div className="noc-panel-head">
                  <div>
                    <h3>Traffic pulse</h3>
                    <p>Recent SHAD/RUBIKA points · Iran time axis</p>
                  </div>
                  <span className="noc-badge">{points.length} pts</span>
                </div>
                <div className="noc-chart-body">
                  {chartData.length === 0 ? (
                    <div className="noc-empty">
                      <p>No points yet. Start collector loop.</p>
                    </div>
                  ) : (
                    <ResponsiveContainer width="100%" height="100%">
                      <AreaChart data={chartData}>
                        <defs>
                          <linearGradient id="nocFill" x1="0" y1="0" x2="0" y2="1">
                            <stop offset="0%" stopColor="#2563eb" stopOpacity={0.35} />
                            <stop offset="100%" stopColor="#2563eb" stopOpacity={0.02} />
                          </linearGradient>
                        </defs>
                        <CartesianGrid strokeDasharray="3 3" stroke="#e2e8f0" />
                        <XAxis dataKey="label" tick={{ fontSize: 10 }} minTickGap={24} />
                        <YAxis tick={{ fontSize: 10 }} width={56} tickFormatter={(v) => formatValue(Number(v))} />
                        <Tooltip
                          formatter={(v) => [formatValue(Number(v ?? 0)), "value"]}
                          labelFormatter={(_, payload) => payload?.[0]?.payload?.full || ""}
                        />
                        <Area type="monotone" dataKey="value" stroke="#2563eb" fill="url(#nocFill)" strokeWidth={2} dot={false} isAnimationActive={false} />
                      </AreaChart>
                    </ResponsiveContainer>
                  )}
                </div>
              </section>

              <section className="noc-panel">
                <div className="noc-panel-head">
                  <div>
                    <h3>Live signal stream</h3>
                    <p>Collector operational events (warn/crit prioritized in full logs).</p>
                  </div>
                  <span className="noc-badge">{events.length}</span>
                </div>
                <div className="noc-stream">
                  {events.slice(0, 8).length === 0 ? (
                    <div className="noc-empty">
                      <p>{loading ? "Waiting for telemetry…" : "No recent operational signals"}</p>
                    </div>
                  ) : (
                    events.slice(0, 8).map((event) => (
                      <div className="noc-stream-line" key={event.id}>
                        <span className="t">{formatTime(event.time)}</span>
                        <span className="m">{event.title} · {event.description || event.source}</span>
                        <span className={"s " + (event.status === "Critical" ? "crit" : event.status === "Warning" ? "warn" : "")}>
                          {event.status === "Critical" ? "CRIT" : event.status === "Warning" ? "WARN" : "OK"}
                        </span>
                      </div>
                    ))
                  )}
                </div>
              </section>
            </div>

            <section className="noc-quick-actions" aria-label="Jump to detail pages">
              <button type="button" className="noc-jump" onClick={() => setNav("core")}>
                <ShieldAlert size={16} /> Core monitor detail
              </button>
              <button type="button" className="noc-jump" onClick={() => setNav("collector")}>
                <Server size={16} /> Collector live
              </button>
              <button type="button" className="noc-jump" onClick={() => setNav("shad-rubika")}>
                <TrendingUp size={16} /> SHAD + RUBIKA panel
              </button>
              <button type="button" className="noc-jump" onClick={() => setNav("logs")}>
                <FileText size={16} /> Full event logs
              </button>
            </section>
          </>

        )}

        <footer className="footer">
          <span>Events DB: {health?.events?.database ?? "—"}</span>
          <span>Points DB: {health?.points?.database ?? "—"}</span>
          <span>Auto-refresh {POLL_MS / 1000}s</span>
        </footer>
      </div>
    </div>
  );
}

export default App;
