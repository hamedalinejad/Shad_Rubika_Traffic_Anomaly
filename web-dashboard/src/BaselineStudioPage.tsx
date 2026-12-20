import { Fragment, useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  fetchBaselineBuilderInfo,
  fetchBaselineBuilderPreview,
  fetchBaselineBuilderRun,
  fetchBaselineBuilderRuns,
  fetchBaselineBuilderStatus,
  postBaselineBuilderStart,
  postBaselineBuilderStop,
  setDashboardApiToken,
} from "./api/client";

type HistoryCollection = {
  id: string;
  date: string;
  run_id: string;
  kind: "download" | "merged";
  name: string;
  label: string;
  created_at_utc?: string;
  completed_at_utc?: string;
  requested_start?: string | null;
  requested_end?: string | null;
  timezone?: string;
  reported_panel_count?: number;
  panel_count: number;
  available_panel_count: number;
  total_rows: number;
  panels: Array<{
    panel_folder: string;
    series_id: string;
    panel_title: string;
    query_file: string;
    source_interval_seconds?: number;
    rows: number;
    start?: string | null;
    end?: string | null;
  }>;
};

type BaselinePanel = {
  series_id: string;
  panel_folder: string;
  panel_title: string;
  axis_name?: string;
  query_file: string;
  is_new_dcn: boolean;
  historical_ready: boolean;
  history_configured?: boolean;
  historical_file?: string | null;
  raw_ready?: boolean;
  active_baseline_id?: string | null;
  active_baseline?: any;
  active_baseline_error?: string | null;
  history_versions?: Array<{ id: string; created_at_utc?: string; status?: string; rows?: number; start?: string; end?: string; file: string }>;
  raw_history_runs?: Array<{ id: string; date: string; run_id: string; status?: string; created_at_utc?: string; completed_at_utc?: string; rows?: number; start?: string; end?: string; csv: string; metadata_file?: string | null }>;
};

type BaselineInfo = {
  items: BaselinePanel[];
  history_collections: HistoryCollection[];
  counts: {
    enabled_panels: number;
    configured_history_panels: number;
    new_dcn_panels: number;
    raw_history_ready_panels: number;
    raw_history_ready_new_dcn_panels: number;
    historical_ready: number;
    active_baselines: number;
  };
  settings: {
    min_samples_ready: number;
    manual_default_window_days: number;
    automatic_default_window_days: number;
    minimum_window_days: number;
    minimum_window_coverage_ratio: number;
    maximum_window_days: number;
    max_fill_missing_points: number;
    reference_workers: number;
    formula_v4_replay_minimum_history_days?: number;
    formula_v4_history_context_days?: number;
    formula_v4_minimum_source_coverage_ratio?: number;
    formula_v3: Record<string, any>;
    timezone: string;
    algorithm: {
      seasonality?: string;
      weekly_cycles?: number;
      daily_cycles?: number;
      window_radius_minutes?: number;
      recency_lambda?: number;
      transform?: string;
      sigma_floor?: number;
      display_band_sigma?: number;
    };
  };
  storage: { history_root: string; baseline_root: string; reports_root: string };
};

type BaselineRunSummary = {
  date: string;
  run_id: string;
  mode?: string;
  status?: string;
  stage?: string;
  target_folder?: string;
  window_days?: number;
  started_at_utc?: string;
  finished_at_utc?: string;
  expected_panels?: number;
  completed_panels?: number;
  failed_panels?: number;
  progress_percent?: number;
};

type BaselineRun = {
  date?: string;
  run_id?: string;
  active?: boolean;
  stop_requested?: boolean;
  manifest?: any;
  progress?: any;
  history_sources?: Record<string, { date?: string; run_id?: string; rows?: number }>;
  log_tail?: string;
};

function prettyStatus(value: unknown): string {
  return String(value || "unknown").replace(/_/g, " ").toLowerCase();
}

function statusClass(value: unknown): string {
  const status = String(value || "").toLowerCase();
  if (["starting", "running"].includes(status)) return "running";
  if (status === "waiting_for_initial_backfill") return "waiting";
  if (["completed"].includes(status)) return "completed";
  if (["failed", "completed_with_errors", "partial"].includes(status)) return "failed";
  if (["stopped", "cancelled", "interrupted"].includes(status)) return "stopped";
  return "";
}

function formatTime(value: unknown): string {
  if (!value) return "—";
  const date = new Date(String(value));
  if (!Number.isFinite(date.getTime())) return String(value);
  return new Intl.DateTimeFormat("en-GB", {
    timeZone: "Asia/Tehran",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hourCycle: "h23",
  }).format(date);
}

function Metric({ label, value, hint }: { label: string; value: string | number; hint?: string }) {
  return (
    <div className="baseline-metric">
      <span>{label}</span>
      <strong>{value}</strong>
      {hint && <small>{hint}</small>}
    </div>
  );
}

function RunStatus({ status }: { status: unknown }) {
  return <span className={"baseline-status " + statusClass(status)}>{prettyStatus(status)}</span>;
}

function FormulaPreviewChart({ rows }: { rows: Array<Record<string, any>> }) {
  const values = rows.flatMap((row) =>
    [row.value_raw, row.lower_80, row.upper_80, row.expected]
      .filter((value) => typeof value === "number" && Number.isFinite(value)) as number[],
  );
  if (!rows.length || !values.length) return <p className="baseline-muted">No finite values are available for this chart.</p>;
  let min = values.reduce((minimum, value) => Math.min(minimum, value), Number.POSITIVE_INFINITY);
  let max = values.reduce((maximum, value) => Math.max(maximum, value), Number.NEGATIVE_INFINITY);
  if (min === max) { min -= 1; max += 1; }
  const x = (index: number) => rows.length < 2 ? 500 : (index / (rows.length - 1)) * 1000;
  const y = (value: number | null) =>
    typeof value !== "number" || !Number.isFinite(value)
      ? null
      : 292 - ((value - min) / (max - min)) * 264;
  const path = (key: string) => rows.map((row, index) => {
    const yy = y(row[key]);
    return yy === null ? "" : (index === 0 || y(rows[index - 1]?.[key]) === null ? "M" : "L") + x(index).toFixed(1) + "," + yy.toFixed(1);
  }).filter(Boolean).join(" ");
  // Detect the artifact contract, not whether this particular window has a
  // finite score. Schema 3 can legitimately contain only null S95 values
  // during calibration warm-up and must never fall back to the legacy Z label.
  const isS95 = rows.some((row) => Object.prototype.hasOwnProperty.call(row, "s95"));
  const scoreKey = isS95 ? "s95" : "z";
  const scoreLimit = isS95 ? 4 : 8;
  const scoreEdge = isS95 ? 1 : 3;
  const scoreCritical = isS95 ? 1.5 : 3;
  const scorePath = rows.map((row, index) => {
    const score = row[scoreKey];
    if (typeof score !== "number" || !Number.isFinite(score)) return "";
    const bounded = Math.max(-scoreLimit, Math.min(scoreLimit, score));
    const yy = 160 - ((bounded + scoreLimit) / (2 * scoreLimit)) * 132;
    const previousScore = rows[index - 1]?.[scoreKey];
    return (index === 0 || typeof previousScore !== "number" || !Number.isFinite(previousScore) ? "M" : "L") + x(index).toFixed(1) + "," + yy.toFixed(1);
  }).filter(Boolean).join(" ");
  const scoreY = (value: number) => 160 - ((value + scoreLimit) / (2 * scoreLimit)) * 132;
  return (
    <div>
      <div style={{ display: "flex", flexWrap: "wrap", gap: "14px", marginBottom: "12px", fontSize: "12px" }}>
        <span><i style={{ display: "inline-block", width: "18px", borderTop: "3px solid #2563eb", marginRight: "5px", verticalAlign: "middle" }} />Observed</span>
        <span><i style={{ display: "inline-block", width: "18px", borderTop: "3px solid #0f766e", marginRight: "5px", verticalAlign: "middle" }} />Expected</span>
        <span><i style={{ display: "inline-block", width: "18px", borderTop: "2px dashed #94a3b8", marginRight: "5px", verticalAlign: "middle" }} />80% calibrated band</span>
        <span><i style={{ display: "inline-block", width: "18px", borderTop: "2px dashed #0ea5e9", marginRight: "5px", verticalAlign: "middle" }} />50% calibrated band</span>
      </div>
      <svg viewBox="0 0 1000 320" role="img" aria-label="Formula V4 observed traffic, expected value and calibrated bands" style={{ width: "100%", height: "auto", display: "block" }}>
        {[0, 1, 2, 3].map((step) => {
          const yy = 28 + step * 88;
          return <line key={step} x1="0" x2="1000" y1={yy} y2={yy} stroke="currentColor" opacity="0.12" strokeDasharray="4 6" />;
        })}
        <path d={path("upper_80")} fill="none" stroke="#94a3b8" strokeWidth="1.5" strokeDasharray="5 5" />
        <path d={path("lower_80")} fill="none" stroke="#94a3b8" strokeWidth="1.5" strokeDasharray="5 5" />
        <path d={path("upper_50")} fill="none" stroke="#0ea5e9" strokeWidth="1.3" strokeDasharray="3 5" />
        <path d={path("lower_50")} fill="none" stroke="#0ea5e9" strokeWidth="1.3" strokeDasharray="3 5" />
        <path d={path("expected")} fill="none" stroke="#0f766e" strokeWidth="2.5" />
        <path d={path("value_raw")} fill="none" stroke="#2563eb" strokeWidth="2" />
      </svg>
      <p style={{ margin: "14px 0 4px", fontWeight: 600, fontSize: "13px" }}>
        {isS95 ? "Walk-forward S95 · normalized 95% empirical band score · clipped at ±4" : "Walk-forward Z-score · display clipped at ±8"}
      </p>
      <svg viewBox="0 0 1000 180" role="img" aria-label={isS95 ? "Formula V4 walk-forward S95 normalized 95 percent band score" : "Formula V4 legacy walk-forward Z-score"} style={{ width: "100%", height: "auto", display: "block" }}>
        <line x1="0" x2="1000" y1={scoreY(0)} y2={scoreY(0)} stroke="currentColor" opacity="0.35" />
        <line x1="0" x2="1000" y1={scoreY(scoreEdge)} y2={scoreY(scoreEdge)} stroke="#0d9488" strokeDasharray="3 5" opacity="0.85" />
        <line x1="0" x2="1000" y1={scoreY(-scoreEdge)} y2={scoreY(-scoreEdge)} stroke="#0d9488" strokeDasharray="3 5" opacity="0.85" />
        {isS95 && <line x1="0" x2="1000" y1={scoreY(scoreCritical)} y2={scoreY(scoreCritical)} stroke="#d97706" strokeDasharray="5 5" opacity="0.85" />}
        {isS95 && <line x1="0" x2="1000" y1={scoreY(-scoreCritical)} y2={scoreY(-scoreCritical)} stroke="#d97706" strokeDasharray="5 5" opacity="0.85" />}
        <path d={scorePath} fill="none" stroke="#7c3aed" strokeWidth="2" />
      </svg>
      <small style={{ color: "var(--muted, #64748b)", fontSize: "11px" }}>
        {isS95 ? "±1 · empirical 95% band edge · ±1.5 · critical review threshold" : "±3σ · legacy guardrail"}
      </small>
      <div style={{ display: "flex", justifyContent: "space-between", color: "var(--muted, #64748b)", fontSize: "11px" }}><span>Older samples</span><span>Newest sample</span></div>
    </div>
  );
}

export function BaselineStudioPage() {
  const [info, setInfo] = useState<BaselineInfo | null>(null);
  const [selectedHistoryCollectionId, setSelectedHistoryCollectionId] = useState("");
  const [baselineSource, setBaselineSource] = useState<"history_collection" | "collector_v4">("collector_v4");
  const [selectedPanelFolders, setSelectedPanelFolders] = useState<string[]>([]);
  const [windowDays, setWindowDays] = useState("100");
  const [previewData, setPreviewData] = useState<any>(null);
  const [previewError, setPreviewError] = useState("");
  const [previewBusy, setPreviewBusy] = useState(false);
  const [tokenDraft, setTokenDraft] = useState("");
  const [tokenConfigured, setTokenConfigured] = useState(false);
  const [current, setCurrent] = useState<BaselineRun | null>(null);
  const [runs, setRuns] = useState<BaselineRunSummary[]>([]);
  const [selectedRunKey, setSelectedRunKey] = useState("");
  const [selectedRun, setSelectedRun] = useState<BaselineRun | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [statusError, setStatusError] = useState("");
  const [catalogError, setCatalogError] = useState("");
  const [notice, setNotice] = useState("");
  const statusRefreshInFlight = useRef(false);
  const catalogRefreshInFlight = useRef(false);
  const runRequestSequence = useRef(0);

  const refreshStatus = useCallback(async () => {
    if (statusRefreshInFlight.current) return;
    statusRefreshInFlight.current = true;
    try {
      const statusData = await fetchBaselineBuilderStatus();
      setCurrent(statusData.current || null);
      setStatusError("");
    } catch (reason) {
      setStatusError(reason instanceof Error ? reason.message : "Baseline run status is unavailable.");
    } finally {
      statusRefreshInFlight.current = false;
    }
  }, []);

  const refreshCatalog = useCallback(async () => {
    if (catalogRefreshInFlight.current) return;
    catalogRefreshInFlight.current = true;
    try {
      const [infoData, runsData] = await Promise.all([
        fetchBaselineBuilderInfo(),
        fetchBaselineBuilderRuns(120),
      ]);
      setInfo(infoData);
      setRuns(runsData.items || []);
      setCatalogError("");
      setSelectedHistoryCollectionId((previous) => {
        const collections = (infoData.history_collections || []) as HistoryCollection[];
        return previous && collections.some((item) => item.id === previous)
          ? previous
          : (collections[0]?.id || "");
      });
    } catch (reason) {
      setCatalogError(reason instanceof Error ? reason.message : "Baseline catalog is unavailable.");
    } finally {
      catalogRefreshInFlight.current = false;
    }
  }, []);

  const refresh = useCallback(async () => {
    await Promise.all([refreshStatus(), refreshCatalog()]);
  }, [refreshStatus, refreshCatalog]);

  useEffect(() => {
    void refresh();
    const statusTimer = window.setInterval(() => void refreshStatus(), 3000);
    const catalogTimer = window.setInterval(() => void refreshCatalog(), 30000);
    return () => {
      window.clearInterval(statusTimer);
      window.clearInterval(catalogTimer);
    };
  }, [refresh, refreshStatus, refreshCatalog]);

  const active = Boolean(current?.active);
  const manifest = current?.manifest;
  const currentStatus = manifest?.status || current?.progress?.status || "idle";
  const selectedRunSummary = useMemo(
    () => runs.find((run) => run.date + "/" + run.run_id === selectedRunKey),
    [runs, selectedRunKey],
  );
  const shownRun = selectedRunKey ? selectedRun : current;
  const shownManifest = shownRun?.manifest;
  const shownPanels = Array.isArray(shownManifest?.panels) ? shownManifest.panels : [];
  const shownHistorySources = (
    shownRun?.history_sources || shownManifest?.history_sources || {}
  ) as Record<string, { date?: string; run_id?: string; rows?: number }>;
  const shownHistorySourceEntries = Object.entries(shownHistorySources);
  const selectedHistoryCollection = info?.history_collections?.find(
    (item) => item.id === selectedHistoryCollectionId,
  );
  const collectorV4Panels = (info?.items || [])
    .filter((panel) => ["SHAD_RUBIKA_TRAFFIC", "SHAD_RUBIKA_SESSIONS"].includes(panel.series_id))
    .map((panel) => ({
      panel_folder: panel.panel_folder,
      series_id: panel.series_id,
      panel_title: panel.panel_title,
      query_file: panel.query_file,
      source_interval_seconds: 120,
      rows: 0,
    }));
  const eligibleHistoryPanels = baselineSource === "collector_v4"
    ? collectorV4Panels
    : (selectedHistoryCollection?.panels || []).filter((panel) => (panel.source_interval_seconds ?? 120) === 120);
  const selectedHistoryPanels = eligibleHistoryPanels.filter((panel) => selectedPanelFolders.includes(panel.panel_folder));
  const targetCount = selectedHistoryPanels.length;

  useEffect(() => {
    const available = new Set(eligibleHistoryPanels.map((panel) => panel.panel_folder));
    setSelectedPanelFolders((previous) => {
      if (baselineSource === "collector_v4") {
        return eligibleHistoryPanels.map((panel) => panel.panel_folder);
      }
      const retained = previous.filter((folder) => available.has(folder));
      return retained.length ? retained : (eligibleHistoryPanels[0] ? [eligibleHistoryPanels[0].panel_folder] : []);
    });
  }, [selectedHistoryCollectionId, baselineSource, info]);

  function applyApiToken() {
    setDashboardApiToken(tokenDraft);
    setTokenConfigured(Boolean(tokenDraft.trim()));
    setError("");
    void refresh();
  }

  async function startBuild() {
    const window = Number(windowDays);
    const configuredMinWindow = info?.settings.minimum_window_days || 7;
    const minWindow = baselineSource === "collector_v4"
      ? Math.max(configuredMinWindow, info?.settings.formula_v4_replay_minimum_history_days || 91)
      : configuredMinWindow;
    const maxWindow = info?.settings.maximum_window_days || 3650;
    if (!Number.isInteger(window) || window < minWindow || window > maxWindow) {
      setError("Baseline window must be a whole number between " + minWindow + " and " + maxWindow + " days.");
      return;
    }
    if ((baselineSource === "history_collection" && !selectedHistoryCollection) || !selectedHistoryPanels.length) {
      setError(baselineSource === "collector_v4"
        ? "Select at least one Shad/Rubika Collector V4 graph."
        : "Select at least one supported panel/query from the selected History collection.");
      return;
    }
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const result = await postBaselineBuilderStart({
        mode: "selected_history",
        source_type: baselineSource === "collector_v4" ? "collector_v4" : "history_collection",
        ...(baselineSource === "history_collection" && selectedHistoryCollection
          ? { history_collection_id: selectedHistoryCollection.id } : {}),
        panel_folders: selectedHistoryPanels.map((panel) => panel.panel_folder),
        window_days: window,
        min_samples_ready: 1,
      });
      setSelectedRunKey("");
      setSelectedRun(null);
      setPreviewData(null);
      setPreviewError("");
      setNotice(
        baselineSource === "collector_v4"
          ? "Formula V4 paired build + automatic Replay started · 100-day target / " +
            (info?.settings.formula_v4_replay_minimum_history_days || 91) +
            "-day minimum · 28-day selection · 7-day Holdout"
          : "Formula preview build started · " + selectedHistoryPanels.length + " panel(s) · " +
            (result.max_parallel_panels || 1) + " panel workers × " +
            (result.reference_workers || info?.settings.reference_workers || 5) + " formula workers · " +
            (selectedHistoryCollection?.label || "History collection"),
      );
      await refresh();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Unable to start Baseline creation.");
    } finally {
      setBusy(false);
    }
  }
  async function loadPreview(panel: any) {
    if (!shownRun?.date || !shownRun?.run_id || !panel?.panel_folder) {
      setPreviewError("The run identifier or panel folder is unavailable.");
      return;
    }
    setPreviewBusy(true);
    setPreviewError("");
    setPreviewData(null);
    try {
      const result = await fetchBaselineBuilderPreview(
        shownRun.date,
        shownRun.run_id,
        panel.panel_folder,
      );
      setPreviewData(result);
    } catch (reason) {
      setPreviewError(reason instanceof Error ? reason.message : "Unable to load Formula V4 chart data.");
    } finally {
      setPreviewBusy(false);
    }
  }

  async function stopBuild() {
    if (!window.confirm("Request a stop at the next safe processing checkpoint? The current panel may stop before its Baseline is published.")) return;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const result = await postBaselineBuilderStop();
      setNotice(result.message || "Stop request accepted.");
      await refresh();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Unable to stop Baseline creation.");
    } finally {
      setBusy(false);
    }
  }

  async function openRun(run: BaselineRunSummary) {
    const requestId = ++runRequestSequence.current;
    setSelectedRunKey(run.date + "/" + run.run_id);
    setBusy(true);
    setError("");
    try {
      const data = await fetchBaselineBuilderRun(run.date, run.run_id);
      if (requestId === runRequestSequence.current) setSelectedRun(data);
    } catch (reason) {
      if (requestId === runRequestSequence.current) {
        setError(reason instanceof Error ? reason.message : "Unable to load the Baseline run report.");
        setSelectedRun(null);
      }
    } finally {
      if (requestId === runRequestSequence.current) setBusy(false);
    }
  }

  function showCurrent() {
    runRequestSequence.current += 1;
    setSelectedRunKey("");
    setSelectedRun(null);
    setBusy(false);
  }

  return (
    <>
      <section className="phase-d-panel">
        <div className="baseline-heading-row">
          <div>
            <h2>Baseline Studio</h2>
            <p className="baseline-muted">
              Build auditable Formula V4 candidates from a consistent read-only Collector V4 snapshot. Both Shad/Rubika graphs are replayed together; only a passing pair updates the selected Level profiles and prepares Live checkpoints. Core Active Baseline is not published or changed.
            </p>
          </div>
          <RunStatus status={active ? currentStatus : (currentStatus === "idle" ? "ready" : currentStatus)} />
        </div>
        {error && <p role="alert" style={{ color: "#c0392b" }}>{error}</p>}
        {statusError && <p role="alert" style={{ color: "#b45309" }}>Run status refresh failed; the last successful snapshot is retained. {statusError}</p>}
        {catalogError && <p role="alert" style={{ color: "#b45309" }}>Baseline catalog refresh failed; the last successful panel and run lists are retained. {catalogError}</p>}
        {notice && <p role="status" style={{ color: "#047857" }}>{notice}</p>}

        <div className="baseline-auth">
          <label>
            Remote dashboard API token <span>(only required for protected remote access)</span>
            <input
              type="password"
              autoComplete="off"
              value={tokenDraft}
              onChange={(event) => setTokenDraft(event.target.value)}
              placeholder="Paste DASHBOARD_API_TOKEN"
              aria-label="Dashboard API token"
            />
          </label>
          <button type="button" onClick={applyApiToken}>Apply token</button>
          <button
            type="button"
            onClick={() => { setTokenDraft(""); setDashboardApiToken(""); setTokenConfigured(false); void refresh(); }}
          >
            Clear
          </button>
          {tokenConfigured && <span>Token set for this browser tab</span>}
        </div>

        <div className="baseline-metrics">
          <Metric label="ENABLED REGISTRY PANELS" value={info?.counts.enabled_panels ?? "—"} />
          <Metric label="AVAILABLE HISTORY COLLECTIONS" value={info?.history_collections?.length ?? "—"} hint="Includes original downloads and merged collections" />
          <Metric label="ACTIVE BASELINES" value={info?.counts.active_baselines ?? "—"} />
          <Metric label="FORMULA COMPUTE WORKERS" value={info?.settings.reference_workers ?? 5} hint="Parallel workers inside each selected panel" />
          <Metric label="COVERAGE WARNING TARGET" value={((info?.settings.minimum_window_coverage_ratio ?? 0.95) * 100).toFixed(0) + "%"} hint="Below-target coverage is reported as a warning; per-slot READY still follows the sample threshold." />
        </div>
        <div className="baseline-policy">
          <div>
            <span>Reference model</span>
            <strong>Formula V4 · 6 weekly cycles</strong>
            <small>±3 two-minute slots · maximum 42 past observations · Log1p + robust MAD</small>
          </div>
          <div>
            <span>Adaptive Level</span>
            <strong>Series-specific replay-selected window</strong>
            <small>Traffic and Sessions are selected independently, then accepted as one guarded pair.</small>
          </div>
          <div>
            <span>Calibration / profile acceptance</span>
            <strong>56-day primary + 14-day fallback</strong>
            <small>28-day profile selection + 7-day Holdout; {info?.settings.formula_v4_replay_minimum_history_days || 91} days is the minimum verified history, while 100 days remains preferred.</small>
          </div>
        </div>

        <div className="baseline-config-grid">
          <label className="baseline-field">
            Baseline data source
            <select value={baselineSource} onChange={(event) => setBaselineSource(event.target.value as "history_collection" | "collector_v4")} disabled={active || busy}>
              <option value="collector_v4">Collector V4 · Shad/Rubika SQLite (recommended)</option>
              <option value="history_collection">Immutable History collection</option>
            </select>
            <small>Collector V4 reads Hot and Cold databases under a snapshot lock, without modifying source records.</small>
          </label>
          {baselineSource === "history_collection" ? <label className="baseline-field">
            History collection
            <select
              value={selectedHistoryCollectionId}
              onChange={(event) => setSelectedHistoryCollectionId(event.target.value)}
              disabled={active || busy}
            >
              {(info?.history_collections || []).map((collection) => (
                <option key={collection.id} value={collection.id}>
                  {collection.kind === "merged" ? "MERGED" : "HISTORY"} · {collection.name} ·
                  {" "}{collection.date} / {collection.run_id} ·
                  {" "}{collection.panel_count} panels · {collection.total_rows.toLocaleString()} rows
                </option>
              ))}
            </select>
            <small>
              Select any completed History download or merged History. Only integrity-checked panels present in that exact collection are processed.
            </small>
          </label> : (
            <div className="baseline-field baseline-history-selection">
              <strong>Collector V4 SQLite source</strong>
              <small>Shad/Rubika Traffic and Sessions are read directly from their Hot + Cold SQLite stores at build time. The resulting input snapshot is immutable and recorded in each artifact manifest.</small>
            </div>
          )}
          <div className="baseline-field">
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 12, flexWrap: "wrap" }}>
              <strong>Panel / Query selection</strong>
              <span style={{ display: "flex", gap: 8 }}>
                <button type="button" onClick={() => setSelectedPanelFolders(eligibleHistoryPanels.map((panel) => panel.panel_folder))} disabled={active || busy || !eligibleHistoryPanels.length || baselineSource === "collector_v4"}>Select all</button>
                <button type="button" onClick={() => setSelectedPanelFolders([])} disabled={active || busy || !selectedPanelFolders.length || baselineSource === "collector_v4"}>Clear</button>
              </span>
            </div>
            <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(260px, 1fr))", gap: 8, maxHeight: 280, overflowY: "auto", padding: "8px 2px" }}>
              {eligibleHistoryPanels.map((panel) => {
                const supported = (panel.source_interval_seconds ?? 120) === 120;
                const checked = selectedPanelFolders.includes(panel.panel_folder);
                return (
                  <label key={panel.panel_folder} style={{ display: "flex", alignItems: "flex-start", gap: 8, padding: 9, border: "1px solid var(--border, #dbe2ea)", borderRadius: 8, opacity: supported ? 1 : 0.55 }}>
                    <input type="checkbox" checked={checked} disabled={active || busy || !supported || baselineSource === "collector_v4"}
                      onChange={(event) => setSelectedPanelFolders((previous) => event.target.checked ? [...previous, panel.panel_folder] : previous.filter((folder) => folder !== panel.panel_folder))} />
                    <span><strong>{panel.panel_title}</strong><small style={{ display: "block" }}>{panel.series_id} · {panel.source_interval_seconds ?? 120}s · {baselineSource === "collector_v4" ? "SQLite snapshot" : panel.rows.toLocaleString() + " rows"}{supported ? "" : " · unsupported cadence"}</small></span>
                  </label>
                );
              })}
            </div>
            <small>{baselineSource === "collector_v4"
              ? "Traffic and Sessions form one replay pair and are always processed together."
              : "Choose one, several or all supported panels. Unsupported cadences are disabled."}</small>
          </div>
          {baselineSource === "history_collection" && selectedHistoryCollection ? (
            <div className="baseline-field baseline-history-selection">
              <strong>{selectedHistoryCollection.label}</strong>
              <small>
                {selectedHistoryCollection.panel_count} eligible panel(s) · {selectedHistoryCollection.total_rows.toLocaleString()} source rows
                {" · "}{selectedHistoryCollection.requested_start || "start unavailable"}
                {" → "}{selectedHistoryCollection.requested_end || "end unavailable"}
                {" · "}{selectedHistoryCollection.timezone || "Asia/Tehran"}
              </small>
            </div>
          ) : (
            <div className="baseline-field baseline-history-empty">
              {baselineSource === "collector_v4" ? "No Shad/Rubika series are available in the Collector Registry." : "No eligible History collections are available. Download or merge History from the History Collector page first."}
            </div>
          )}
          <label className="baseline-field">
            Baseline window (days)
            <input
              type="number"
              min={baselineSource === "collector_v4"
                ? Math.max(info?.settings.minimum_window_days || 7, info?.settings.formula_v4_replay_minimum_history_days || 91)
                : (info?.settings.minimum_window_days || 7)}
              max={info?.settings.maximum_window_days || 3650}
              step={1}
              value={windowDays}
              disabled={active || busy}
              onChange={(event) => setWindowDays(event.target.value)}
            />
            <small>
              {baselineSource === "collector_v4"
                ? "Minimum: " + (info?.settings.formula_v4_replay_minimum_history_days || 91) + " verified days. Preferred target: 100 days. If 100 days is not ready, both graphs use the same verified minimum window. Source-slot coverage must be at least " + Math.round((info?.settings.formula_v4_minimum_source_coverage_ratio ?? 0.90) * 100) + "%. Missing points are not synthesized; Formula V4 READY checks and the 28-day selection / 7-day Holdout Replay remain mandatory."
                : "Historical lookback applied independently to every selected panel. Baseline never contacts Grafana."}
            </small>
          </label>
          <div className="baseline-target-summary">
            <span>Selected build targets</span>
            <strong>{targetCount} / {eligibleHistoryPanels.length} panels</strong>
            <small>
              {selectedHistoryPanels.length
                ? (baselineSource === "collector_v4" ? "Paired read-only SQLite snapshots" : selectedHistoryPanels.reduce((sum, panel) => sum + panel.rows, 0).toLocaleString() + " source rows") + " · " + selectedHistoryPanels.length + (baselineSource === "collector_v4" ? " Formula V4 artifacts · one coordinated Replay" : " independent Formula preview artifacts")
                : "Select one or more supported panels."}
            </small>
          </div>
        </div>
        <div className="baseline-actions">
          <button type="button" className="baseline-start" onClick={() => void startBuild()} disabled={active || busy || !info || (baselineSource === "history_collection" && !selectedHistoryCollection) || !targetCount}>
            {busy ? "Please wait…" : "Start Baseline build"}
          </button>
          <button type="button" className="baseline-stop" onClick={() => void stopBuild()} disabled={!active || busy || Boolean(current?.stop_requested)}>
            Request stop
          </button>
          <button type="button" onClick={() => void refresh()} disabled={busy}>Refresh</button>
          <span className="baseline-muted">
            {targetCount ? targetCount + " panel(s) selected" : "Select one or more panels"}
          </span>
        </div>
      </section>

      <section className="phase-d-panel">
        <div className="baseline-heading-row">
          <div>
            <h2>{selectedRunKey ? "Selected Baseline report" : "Live Baseline progress"}</h2>
            <p className="baseline-muted">
              Builds each selected panel from the selected source. Collector V4 mode reads SQLite read-only and records an immutable snapshot; no Grafana query is made.
            </p>
          </div>
          {shownManifest && <RunStatus status={shownManifest.status} />}
        </div>
        {shownManifest ? (
          <>
            <div className="baseline-metrics baseline-metrics-run">
              <Metric label="PROGRESS" value={(shownRun?.progress?.progress_percent ?? shownManifest.summary?.progress_percent ?? 0) + "%"} />
              <Metric label="COMPLETED" value={shownManifest.completed_panels ?? 0} />
              <Metric label="FAILED / SKIPPED" value={shownManifest.failed_panels ?? 0} />
              <Metric label="EXPECTED" value={shownManifest.expected_panels ?? shownPanels.length} />
            </div>
            <div className="baseline-progress">
              <span style={{ width: Math.max(0, Math.min(100, Number(shownRun?.progress?.progress_percent ?? shownManifest.summary?.progress_percent ?? 0))) + "%" }} />
            </div>
            <div className="baseline-run-details">
              <div><span>Run ID</span><strong>{shownManifest.run_id || shownRun?.run_id || "—"}</strong></div>
              <div><span>Mode</span><strong>{shownManifest.mode || "—"}</strong></div>
              <div><span>Stage</span><strong>{shownManifest.stage || shownManifest.current_stage || "—"}</strong></div>
              <div><span>Current panel</span><strong>{shownManifest.current_panel || "—"}</strong></div>
              <div><span>Requested window</span><strong>{shownManifest.readiness_window?.selected_baseline_window_days || shownManifest.window_days || shownManifest.baseline_window?.days || "—"} days</strong></div>
              {shownManifest.readiness_window?.effective_baseline_window_days && (
                <div><span>Effective Baseline window</span><strong>{shownManifest.readiness_window.effective_baseline_window_days} days</strong></div>
              )}
              {shownManifest.readiness_window?.days && (
                <div><span>Formula source context</span><strong>{shownManifest.readiness_window.days} days{shownManifest.readiness_window.fallback_used ? " · minimum fallback" : " · preferred"}</strong></div>
              )}
              <div><span>Parallel workers</span><strong>{shownManifest.reference_workers ?? 5}</strong></div>
              <div><span>Started</span><strong>{formatTime(shownManifest.started_at_utc)}</strong></div>
              <div><span>Finished</span><strong>{formatTime(shownManifest.finished_at_utc)}</strong></div>
              <div className="wide"><span>Report folder</span><strong>{shownManifest.storage?.run_directory || "—"}</strong></div>
            </div>
            {shownManifest.status === "waiting_for_initial_backfill" && (
              <div className="baseline-history-progress">
                <strong>Collector V4 source readiness · automatic recheck every 30 seconds</strong>
                <span>
                  This Baseline run remains active and will continue automatically when both
                  current {shownManifest.readiness_window?.days || 100}-day source windows satisfy
                  the configured coverage and time-span checks.
                </span>
                {shownManifest.waiting_reason && <small>{shownManifest.waiting_reason}</small>}
                {Object.entries(shownManifest.collector_v4_initial_backfill_readiness || {}).map(
                  ([seriesId, health]: [string, any]) => (
                    <Fragment key={seriesId}>
                      <small>
                        {seriesId}: {String(health.recovery_state || "checking").replace(/_/g, " ")} ·
                        {" "}coverage {typeof health.required_window_coverage_ratio === "number"
                          ? (health.required_window_coverage_ratio * 100).toFixed(2) + "%"
                          : "unknown"} / {typeof health.required_window_minimum_coverage_ratio === "number"
                            ? (health.required_window_minimum_coverage_ratio * 100).toFixed(2) + "%"
                            : Math.round((info?.settings.formula_v4_minimum_source_coverage_ratio ?? 0.90) * 100) + "%"} ·
                        {" "}missing slots {health.required_window_missing_slots ?? "unknown"} ·
                        {" "}retry due {health.required_window_retry_due_chunks ?? 0} ·
                        {" "}backoff {health.required_window_retry_backoff_chunks ?? 0} ·
                        {" "}blocked {health.required_window_blocked_chunks ?? 0} ·
                        {" "}Collector {health.collector_activity_state || "unknown"}
                        {health.required_window_next_retry_at_utc
                          ? " · next retry " + formatTime(health.required_window_next_retry_at_utc)
                          : ""}
                      </small>
                      {health.required_window_database_audit && (
                        <small>
                          SQLite stores: Hot {Number(health.required_window_database_audit.hot?.raw_rows || 0).toLocaleString()} rows ·
                          {" "}Cold {Number(health.required_window_database_audit.cold?.raw_rows || 0).toLocaleString()} rows ·
                          {" "}Cold DB {health.required_window_database_audit.cold?.path || "path unavailable"}
                        </small>
                      )}
                    </Fragment>
                  ),
                )}
                <small>
                  Readiness checks: {shownManifest.readiness_check_count ?? 0} ·
                  {" "}last check {formatTime(shownManifest.last_readiness_check_at_utc)} ·
                  {" "}next check {formatTime(shownManifest.next_readiness_check_at_utc)}
                </small>
                {shownManifest.next_action && <small>Next action: {shownManifest.next_action}</small>}
                <span>
                  Do not start a duplicate build. Use Request stop if you want to cancel this waiting run.
                </span>
              </div>
            )}
            {shownManifest.collector_v4_snapshots && (
              <div className="baseline-history-progress">
                <strong>Immutable Collector V4 input snapshots</strong>
                {Object.entries(shownManifest.collector_v4_snapshots).map(([seriesId, snapshot]: [string, any]) => (
                  <small key={seriesId}>
                    {seriesId}: {snapshot.rows?.toLocaleString?.() ?? "—"} rows ·
                    {" "}data version {snapshot.data_version_id || "—"} ·
                    {" "}SHA-256 {snapshot.snapshot_parquet_sha256 || "not recorded"}
                  </small>
                ))}
                <span>These exact Parquet snapshots were shared by profile Replay and Baseline artifact generation.</span>
              </div>
            )}
            {shownManifest.formula_v4_profile_replay && (
              <div className="baseline-history-progress">
                <strong>Formula V4 profile Replay · {shownManifest.formula_v4_profile_replay.status || "UNKNOWN"}</strong>
                <span>
                  {shownManifest.formula_v4_profile_replay.selection_applied
                    ? "Both Traffic and Sessions passed Replay; selected profiles were saved with a configuration backup."
                    : String(shownManifest.formula_v4_profile_replay.status || "").toUpperCase() === "ERROR"
                      ? "The Replay process crashed before producing a valid report. The existing profile configuration was preserved; inspect the exact traceback below."
                      : "Replay completed, but the paired profile did not pass all acceptance gates. The existing profile configuration was preserved; visual Baseline preparation continues independently."}
                </span>
                <small>
                  28-day selection · 7-day Holdout · {shownManifest.formula_v4_profile_replay.minimum_history_days || 91}-day minimum history
                  {" · "}Exit {shownManifest.formula_v4_profile_replay.process_exit_code ?? "—"}
                  {typeof shownManifest.formula_v4_profile_replay.duration_seconds === "number"
                    ? " · " + shownManifest.formula_v4_profile_replay.duration_seconds.toFixed(1) + "s"
                    : ""}
                  {" · "}Report: {shownManifest.formula_v4_profile_replay.report_file || "unavailable"}
                </small>
                {shownManifest.formula_v4_profile_replay.error && (
                  <small role="alert" style={{ color: "var(--red)", whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>
                    REPLAY ERROR · {String(shownManifest.formula_v4_profile_replay.error).slice(-6000)}
                  </small>
                )}
                {shownManifest.formula_v4_profile_replay.stderr_tail && (
                  <details>
                    <summary>Formula V4 Replay stderr</summary>
                    <pre style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere", maxHeight: 260, overflow: "auto", fontSize: 10 }}>
                      {String(shownManifest.formula_v4_profile_replay.stderr_tail).slice(-6000)}
                    </pre>
                  </details>
                )}
                {shownManifest.formula_v4_profile_replay.stdout_tail && (
                  <details>
                    <summary>Formula V4 Replay stdout</summary>
                    <pre style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere", maxHeight: 260, overflow: "auto", fontSize: 10 }}>
                      {String(shownManifest.formula_v4_profile_replay.stdout_tail).slice(-6000)}
                    </pre>
                  </details>
                )}
                {shownManifest.formula_v4_profile_replay.diagnostics_file && (
                  <small>Launcher diagnostics: {shownManifest.formula_v4_profile_replay.diagnostics_file}</small>
                )}
                {Object.entries(shownManifest.formula_v4_profile_replay.series || {}).map(([seriesId, result]: [string, any]) => (
                  <small key={seriesId}>
                    {seriesId}: {result.decision || result.status || "—"} · selected Level {result.selected_level_window_hours ?? "—"}h ·
                    {" "}Reference {result.reference_basis || "—"} ({typeof result.reference_coverage_ratio === "number" ? (result.reference_coverage_ratio * 100).toFixed(1) + "%" : "—"}) ·
                    {" "}Selection {typeof result.selection_reference_coverage_ratio === "number" ? (result.selection_reference_coverage_ratio * 100).toFixed(1) + "%" : "—"} ·
                    {" "}Holdout {typeof result.holdout_reference_coverage_ratio === "number" ? (result.holdout_reference_coverage_ratio * 100).toFixed(1) + "%" : "—"} ·
                    {" "}Replay guards {result.stress_guardrails_passed === true ? "passed" : "not passed"}
                  </small>
                ))}
              </div>
            )}
            {shownManifest.formula_v4_live_preparation && (
              <div className="baseline-history-progress">
                <strong>Formula V4 visual Baseline preparation · {shownManifest.formula_v4_live_preparation.status || "UNKNOWN"}</strong>
                <span>
                  {shownManifest.formula_v4_preparation_status === "READY_FOR_VISUALS"
                    ? "Expected curves for the latest 24-hour operator view and durable Checkpoints are prepared. This is visual readiness only; calibrated bands and alert readiness are shown separately."
                    : "Visual Baseline preparation is incomplete; inspect each graph status before using the curves."}
                </span>
                {Object.entries(shownManifest.formula_v4_live_preparation.series || {}).map(([seriesId, result]: [string, any]) => (
                  <small key={seriesId}>
                    {seriesId}: {result.status || "—"} · {result.visual_points ?? 0}/{result.requested_points ?? 0} visual points ·
                    {" "}{result.ready_points ?? 0} calibrated READY · {result.calibrated_band_points ?? 0} calibrated-band points ·
                    {" "}Feed {result.source_feed_status || "UNKNOWN"} · {result.requested_view_feed_scope || "UNKNOWN"} ·
                    {" "}Checkpoint {result.checkpoint_persisted ? "saved" : "missing"} · Cache {result.cache_persisted ? "saved" : "missing"}
                  </small>
                ))}
                {Object.entries(shownManifest.formula_v4_live_preparation.series || {}).map(([seriesId, result]: [string, any]) => (
                  <small key={seriesId + "-model-diagnostics"}>
                    {seriesId} model diagnostics · Reference {result.rows_with_reference ?? "—"} · Level {result.rows_with_level ?? "—"} ·
                    {" "}Calibration warmup {result.rows_calibration_warmup ?? "—"} · Insufficient reference {result.rows_insufficient_reference ?? "—"} ·
                    {" "}Insufficient Level {result.rows_insufficient_level ?? "—"} · Level candidates {result.level_candidates ?? "—"} ·
                    {" "}Admission rejected {result.level_admission_rejected ?? "—"} · Effective calibration N median {result.calibration_effective_n_median ?? "—"}
                  </small>
                ))}
                {Object.entries(shownManifest.formula_v4_live_preparation.series || {}).map(([seriesId, result]: [string, any]) => (
                  result.reason ? <small key={seriesId + "-visual-reason"}> {seriesId} visual status detail · {result.reason}</small> : null
                ))}
              </div>
            )}
            {(shownManifest.source || shownPanels[0]?.source_provenance) && (
              <div className="baseline-history-progress">
                <strong>
                  Data lineage · {shownManifest.source?.history_collection
                    ? String(shownManifest.source.history_collection.kind || "history").toUpperCase() + " · " +
                      (shownManifest.source.history_collection.name || "selected History") + " · " +
                      (shownManifest.source.history_collection.id || "")
                    : String((shownManifest.source || shownPanels[0]?.source_provenance)?.source_type || "historical source").replace(/_/g, " ")}
                </strong>
                <span>
                  {shownManifest.source?.history_collection
                    ? "All panel inputs are drawn from the selected immutable History collection; no Grafana requests are made."
                    : (shownManifest.source || shownPanels[0]?.source_provenance)?.history_version_id
                      ? "Prepared snapshot " + (shownManifest.source || shownPanels[0]?.source_provenance).history_version_id
                      : shownHistorySourceEntries.length
                        ? "Baseline is reading already-downloaded Raw History; no Grafana request is made here."
                        : "Historical source"}
                </span>
                {shownManifest.selected_history_collection && (
                  <small>
                    Selected collection: {shownManifest.selected_history_collection.date} / {shownManifest.selected_history_collection.run_id}
                    {" · "}{shownManifest.selected_history_collection.panel_count} panels
                  </small>
                )}
                {shownHistorySourceEntries.length > 0 && (
                  <small>
                    Inputs: {shownHistorySourceEntries.slice(0, 4).map(([panelFolder, source]) =>
                      panelFolder + " " + (source.date || "—") + "/" + (source.run_id || "—")
                    ).join(" · ")}
                    {shownHistorySourceEntries.length > 4 ? " · +" + (shownHistorySourceEntries.length - 4) + " more" : ""}
                  </small>
                )}
                <small>
                  Raw CSV SHA-256: {(shownManifest.source || shownPanels[0]?.source_provenance)?.raw_csv_sha256 || "not recorded"}
                </small>
                <small>
                  Validation: {(shownManifest.source || shownPanels[0]?.source_provenance)?.validation_status || "previously prepared"}
                  {" · "}
                  Prepared rows: {(shownManifest.source || shownPanels[0]?.source_provenance)?.prepared_historical_rows ?? "—"}
                </small>
              </div>
            )}
            {selectedRunKey && <button type="button" onClick={showCurrent}>Back to current run</button>}
          </>
        ) : (
          <p className="baseline-muted">No Baseline Creator run has been started yet.</p>
        )}
      </section>

      <section className="phase-d-panel">
        <h2>Per-panel Baseline results</h2>
        <div className="baseline-table-wrap">
          <table className="baseline-table">
            <thead>
              <tr>
                <th>Panel / folder</th>
                <th>Series ID</th>
                <th>Status</th>
                <th>Window</th>
                <th>READY rows</th>
                <th>Model readiness</th>
                <th>Formula V4 artifact / chart</th>
                <th>Result / error</th>
              </tr>
            </thead>
            <tbody>
              {shownPanels.map((item: any, index: number) => (
                <tr key={item.panel_folder || item.series_id || index}>
                  <td><strong>{item.panel_title || item.series_id || item.panel_folder}</strong><br /><small>{item.panel_folder || "—"} · {item.query_file || "—"}</small></td>
                  <td>{item.series_id || "—"}</td>
                  <td><RunStatus status={item.status} /></td>
                  <td>
                    {item.baseline_window_start || "—"}<br />
                    <small>→ {item.baseline_window_end || "—"}</small>
                    <br />
                    <small>
                      {item.baseline_window_days && item.baseline_window_days !== "all"
                        ? String(item.baseline_window_days) + "d requested · actual " +
                          (typeof item.baseline_window_effective_days === "number" ? item.baseline_window_effective_days.toFixed(2) + "d" : "—") +
                          " · requested coverage " +
                          (typeof item.baseline_window_coverage_ratio === "number" ? (item.baseline_window_coverage_ratio * 100).toFixed(1) + "%" : "—") +
                          " · actual samples " +
                          (typeof item.baseline_window_effective_sample_coverage_ratio === "number" ? (item.baseline_window_effective_sample_coverage_ratio * 100).toFixed(1) + "%" : "—") +
                          (item.baseline_window_coverage_warning ? " · below target (warning)" : "")
                        : "Full available history"}
                    </small>
                  </td>
                  <td>{item.baseline_ready_slots ?? item.ready_slots ?? "—"}</td>
                  <td>
                    {typeof item.baseline_ready_coverage_ratio === "number"
                      ? (item.baseline_ready_coverage_ratio * 100).toFixed(1) + "% of expected slots READY"
                      : "—"}
                    <br />
                    <small>
                      {typeof item.baseline_slot_coverage_ratio === "number"
                        ? (item.baseline_slot_coverage_ratio * 100).toFixed(1) + "% data coverage"
                        : ""}
                      {typeof item.baseline_observed_ready_ratio === "number"
                        ? " · " + (item.baseline_observed_ready_ratio * 100).toFixed(1) + "% of observed rows READY"
                        : ""}
                      {item.baseline_source_interval_seconds
                        ? " · source " + item.baseline_source_interval_seconds + "s"
                        : ""}
                    </small>
                  </td>
                  <td>
                    {item.baseline_file || "—"}
                    <br />
                    <button
                      type="button"
                      onClick={() => void loadPreview(item)}
                      disabled={!item.baseline_file || !shownRun?.date || previewBusy}
                    >
                      {previewBusy ? "Loading…" : "View curve"}
                    </button>
                  </td>
                  <td>{item.error || item.reason || (item.status === "COMPLETED" ? "Published" : "—")}</td>
                </tr>
              ))}
              {!shownPanels.length && (
                <tr><td colSpan={8} className="baseline-muted">Panel results will appear after the worker loads the Registry and starts processing.</td></tr>
              )}
            </tbody>
          </table>
        </div>
        <p className="baseline-muted">Data coverage measures how many source slots were actually received. Model readiness is different: a point becomes READY only after it has enough past weekly references, at least 180 clean Level samples, and at least 95% of the preceding 14-day calibration window. The initial history warm-up is expected and is not missing telemetry.</p>
        {shownManifest?.fatal_error && <pre className="baseline-log">{shownManifest.fatal_error}{shownManifest.traceback ? "\n\n" + shownManifest.traceback : ""}</pre>}
        {shownRun?.log_tail && <pre className="baseline-log">{shownRun.log_tail}</pre>}
      </section>

      {previewError && <section className="phase-d-panel"><p role="alert" style={{ color: "#b45309" }}>{previewError}</p></section>}
      {previewData && (
        <section className="phase-d-panel">
          <div className="baseline-heading-row">
            <div>
              <h2>Formula V4 · {previewData.series_id}</h2>
              <p className="baseline-muted">
                {previewData.panel_title} · {previewData.returned_rows?.toLocaleString()} newest points from {previewData.available_rows?.toLocaleString()} rows
              </p>
            </div>
            <RunStatus status="completed" />
          </div>
          <div className="baseline-metrics baseline-metrics-run">
            <Metric label="READY" value={previewData.formula_v3?.diagnostics?.rows_ready?.toLocaleString?.() ?? "—"} />
            <Metric label="REFERENCE ROWS" value={previewData.formula_v3?.diagnostics?.rows_with_reference?.toLocaleString?.() ?? "—"} />
            <Metric label="LEVEL ROWS" value={previewData.formula_v3?.diagnostics?.rows_with_level?.toLocaleString?.() ?? "—"} />
            <Metric label="REFERENCE WORKERS" value={previewData.formula_v3?.reference_workers ?? 5} />
            <Metric label="TOTAL BUILD" value={typeof previewData.total_build_seconds === "number" ? previewData.total_build_seconds.toFixed(2) + "s" : "—"} />
            <Metric label="REFERENCE CALC" value={typeof previewData.formula_v3?.diagnostics?.reference_compute_seconds === "number" ? previewData.formula_v3.diagnostics.reference_compute_seconds.toFixed(2) + "s" : "—"} />
            <Metric label="LEVEL + CALIBRATION" value={
              typeof previewData.formula_v3?.diagnostics?.level_compute_seconds === "number"
                && typeof previewData.formula_v3?.diagnostics?.calibration_compute_seconds === "number"
                ? (previewData.formula_v3.diagnostics.level_compute_seconds + previewData.formula_v3.diagnostics.calibration_compute_seconds).toFixed(2) + "s"
                : "—"
            } />
          </div>
          <FormulaPreviewChart rows={previewData.rows || []} />
          <p className="baseline-muted">{previewData.artifact}</p>
        </section>
      )}
      <section className="phase-d-panel">
        <div className="baseline-heading-row">
          <div>
            <h2>Baseline build history</h2>
            <p className="baseline-muted">Each run is stored in its own dated report folder.</p>
          </div>
          <button type="button" onClick={() => void refresh()} disabled={busy}>Refresh list</button>
        </div>
        <div className="baseline-table-wrap">
          <table className="baseline-table">
            <thead>
              <tr>
                <th>Date / Run</th>
                <th>Mode</th>
                <th>Status</th>
                <th>Window</th>
                <th>Completed</th>
                <th>Progress</th>
                <th>Report</th>
              </tr>
            </thead>
            <tbody>
              {runs.map((run) => (
                <tr key={run.date + "/" + run.run_id}>
                  <td><strong>{run.date}</strong><br /><small>{run.run_id}</small></td>
                  <td>{run.mode || "—"}<br /><small>{run.target_folder || "Registry group"}</small></td>
                  <td><RunStatus status={run.status} /></td>
                  <td>{run.window_days ?? "—"} days</td>
                  <td>{run.completed_panels ?? 0} / {run.expected_panels ?? 0}</td>
                  <td>{Number(run.progress_percent || 0).toFixed(0)}%</td>
                  <td><button type="button" onClick={() => void openRun(run)}>Open report</button></td>
                </tr>
              ))}
              {!runs.length && <tr><td colSpan={7} className="baseline-muted">No previous Baseline runs found.</td></tr>}
            </tbody>
          </table>
        </div>
      </section>
      {selectedRunSummary && (
        <p className="baseline-muted" style={{ textAlign: "right" }}>
          Report: {selectedRunSummary.date} / {selectedRunSummary.run_id}.
        </p>
      )}
    </>
  );
}
