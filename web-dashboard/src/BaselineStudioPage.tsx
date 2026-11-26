import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  fetchBaselineBuilderInfo,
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
    max_parallel_panels: number;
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
      minimum_points_per_cycle?: number;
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

export function BaselineStudioPage() {
  const [info, setInfo] = useState<BaselineInfo | null>(null);
  const [selectedHistoryCollectionId, setSelectedHistoryCollectionId] = useState("");
  const [windowDays, setWindowDays] = useState("120");
  const [minSamplesReady, setMinSamplesReady] = useState("");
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
  const targetCount = selectedHistoryCollection?.panel_count || 0;

  function applyApiToken() {
    setDashboardApiToken(tokenDraft);
    setTokenConfigured(Boolean(tokenDraft.trim()));
    setError("");
    void refresh();
  }

  async function startBuild() {
    const window = Number(windowDays);
    const minWindow = info?.settings.minimum_window_days || 7;
    const maxWindow = info?.settings.maximum_window_days || 3650;
    if (!Number.isInteger(window) || window < minWindow || window > maxWindow) {
      setError("Baseline window must be a whole number between " + minWindow + " and " + maxWindow + " days.");
      return;
    }
    const minSamples = Number(minSamplesReady || info?.settings.min_samples_ready || 3);
    if (!Number.isInteger(minSamples) || minSamples < 1) {
      setError("Minimum independent recurrence cycles must be a positive whole number.");
      return;
    }
    const configuredSeasonality = String(info?.settings.algorithm?.seasonality || "auto").toLowerCase();
    const requiredPeriodDays = configuredSeasonality === "weekly" ? 7 : 1;
    const requiredWindowDays = requiredPeriodDays * minSamples;
    if (window < requiredWindowDays) {
      setError(
        "A " + window + "-day window cannot provide " + minSamples +
        " independent " + (configuredSeasonality === "weekly" ? "weekly" : "daily") +
        " recurrence cycles. Use at least " + requiredWindowDays + " days.",
      );
      return;
    }
    if (!selectedHistoryCollection || !selectedHistoryCollection.panel_count) {
      setError("Select a completed History download or merged History collection.");
      return;
    }
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const result = await postBaselineBuilderStart({
        mode: "selected_history",
        history_collection_id: selectedHistoryCollection.id,
        window_days: window,
        min_samples_ready: minSamples,
      });
      setSelectedRunKey("");
      setSelectedRun(null);
      setNotice(
        "Baseline run started · " + result.selected_panels + " panel(s) from " +
        selectedHistoryCollection.label + " · " +
        "up to " + (result.max_parallel_panels || info?.settings.max_parallel_panels || 4) +
        " panels in parallel.",
      );
      await refresh();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Unable to start Baseline creation.");
    } finally {
      setBusy(false);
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
              Build Baselines from one explicitly selected History Collector download or merged History collection.
              Every eligible panel in that collection is processed from the same immutable source run.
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
          <Metric label="BASELINE PARALLELISM" value={info?.settings.max_parallel_panels ?? 4} hint="Independent panel builds at a time" />
          <Metric label="COVERAGE WARNING TARGET" value={((info?.settings.minimum_window_coverage_ratio ?? 0.95) * 100).toFixed(0) + "%"} hint="Below-target coverage is reported as a warning; per-slot READY still requires independent recurrence cycles." />
        </div>
        <div className="baseline-policy">
          <div>
            <span>READY threshold</span>
            <strong>{info?.settings.min_samples_ready ?? 3} cycles</strong>
            <small>
              A slot is READY only when it has this many independent recurrence cycles. The model selects daily or weekly seasonality from autocorrelation unless explicitly configured otherwise.
            </small>
          </div>
          <div>
            <span>History source policy</span>
            <strong>One explicitly selected collection</strong>
            <small>Original download or merged History · {info?.settings.timezone || "Asia/Tehran"}</small>
          </div>
          <div>
            <span>Baseline v2 model</span>
            <strong>Weighted Seasonal Median + MAD</strong>
            <small>
              {info?.settings.algorithm?.seasonality || "auto"} seasonality ·
              {" "}{info?.settings.algorithm?.window_radius_minutes ?? 30} min local window ·
              {" "}{info?.settings.algorithm?.display_band_sigma ?? 3}σ robust visual envelope ·
              {" "}transform: {info?.settings.algorithm?.transform || "auto"} ·
              {" "}≥{info?.settings.algorithm?.minimum_points_per_cycle ?? 5} points/cycle
            </small>
          </div>
        </div>

        <div className="baseline-config-grid">
          <label className="baseline-field">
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
          </label>
          {selectedHistoryCollection ? (
            <div className="baseline-field baseline-history-selection">
              <strong>{selectedHistoryCollection.label}</strong>
              <small>
                {selectedHistoryCollection.panel_count} eligible panel(s)
                {" · "}{selectedHistoryCollection.total_rows.toLocaleString()} source rows
                {" · "}{selectedHistoryCollection.requested_start || "start unavailable"}
                {" → "}{selectedHistoryCollection.requested_end || "end unavailable"}
                {" · "}{selectedHistoryCollection.timezone || "Asia/Tehran"}
              </small>
              <small>
                Included Series: {selectedHistoryCollection.panels.slice(0, 8).map((panel) => panel.series_id).join(", ")}
                {selectedHistoryCollection.panels.length > 8
                  ? " · +" + (selectedHistoryCollection.panels.length - 8) + " more"
                  : ""}
              </small>
            </div>
          ) : (
            <div className="baseline-field baseline-history-empty">
              No eligible History collections are available. Download or merge History from the History Collector page first.
            </div>
          )}
          <label className="baseline-field">
            Baseline window (days)
            <input
              type="number"
              min={info?.settings.minimum_window_days || 7}
              max={info?.settings.maximum_window_days || 3650}
              step={1}
              value={windowDays}
              disabled={active || busy}
              onChange={(event) => setWindowDays(event.target.value)}
            />
            <small>
              Maximum lookback applied independently to every panel in the selected collection. Baseline never contacts Grafana.
            </small>
          </label>
          <label className="baseline-field">
            Minimum independent cycles for READY
            <input
              type="number"
              min={1}
              step={1}
              value={minSamplesReady || String(info?.settings.min_samples_ready ?? 3)}
              disabled={active || busy}
              onChange={(event) => setMinSamplesReady(event.target.value)}
            />
            <small>
              Each slot needs this many independent daily or weekly recurrences. Nearby samples improve the estimate but do not count as separate cycles.
            </small>
          </label>
          <div className="baseline-target-summary">
            <span>Selected History set</span>
            <strong>{selectedHistoryCollection?.kind === "merged" ? "Merged History" : "History Collector download"}</strong>
            <small>
              {selectedHistoryCollection
                ? selectedHistoryCollection.panel_count + " Baseline(s) will be built from " + selectedHistoryCollection.id
                : "Select one History collection to continue."}
            </small>
          </div>
        </div>
        <div className="baseline-actions">
          <button type="button" className="baseline-start" onClick={() => void startBuild()} disabled={active || busy || !info || !selectedHistoryCollection || !targetCount}>
            {busy ? "Please wait…" : "Start Baseline build"}
          </button>
          <button type="button" className="baseline-stop" onClick={() => void stopBuild()} disabled={!active || busy || Boolean(current?.stop_requested)}>
            Request stop
          </button>
          <button type="button" onClick={() => void refresh()} disabled={busy}>Refresh</button>
          <span className="baseline-muted">
            {selectedHistoryCollection ? selectedHistoryCollection.panel_count + " panels from selected History" : "No History collection selected"}
          </span>
        </div>
      </section>

      <section className="phase-d-panel">
        <div className="baseline-heading-row">
          <div>
            <h2>{selectedRunKey ? "Selected Baseline report" : "Live Baseline progress"}</h2>
            <p className="baseline-muted">
              Builds every eligible Baseline contained in the selected History collection. Original and merged History source files remain unchanged; this page never queries Grafana.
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
              <div><span>Window</span><strong>{shownManifest.window_days || shownManifest.baseline_window?.days || "—"} days</strong></div>
              <div><span>Min READY samples</span><strong>{shownManifest.min_samples_ready ?? info?.settings.min_samples_ready ?? 3}</strong></div>
              <div><span>Started</span><strong>{formatTime(shownManifest.started_at_utc)}</strong></div>
              <div><span>Finished</span><strong>{formatTime(shownManifest.finished_at_utc)}</strong></div>
              <div className="wide"><span>Report folder</span><strong>{shownManifest.storage?.run_directory || "—"}</strong></div>
            </div>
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
                <th>READY slots</th>
                <th>Week coverage</th>
                <th>Published artifact</th>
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
                      ? (item.baseline_ready_coverage_ratio * 100).toFixed(1) + "% READY"
                      : "—"}
                    <br />
                    <small>
                      {typeof item.baseline_slot_coverage_ratio === "number"
                        ? (item.baseline_slot_coverage_ratio * 100).toFixed(1) + "% observed"
                        : ""}
                      {item.baseline_source_interval_seconds
                        ? " · source " + item.baseline_source_interval_seconds + "s"
                        : ""}
                    </small>
                  </td>
                  <td>{item.baseline_file || item.baseline_version || "—"}</td>
                  <td>{item.error || item.reason || (item.status === "COMPLETED" ? "Published" : "—")}</td>
                </tr>
              ))}
              {!shownPanels.length && (
                <tr><td colSpan={8} className="baseline-muted">Panel results will appear after the worker loads the Registry and starts processing.</td></tr>
              )}
            </tbody>
          </table>
        </div>
        {shownManifest?.fatal_error && <pre className="baseline-log">{shownManifest.fatal_error}{shownManifest.traceback ? "\n\n" + shownManifest.traceback : ""}</pre>}
        {shownRun?.log_tail && <pre className="baseline-log">{shownRun.log_tail}</pre>}
      </section>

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
