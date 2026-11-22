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

type BaselineMode = "manual" | "automatic_selected" | "automatic_all" | "automatic_new";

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
    timezone: string;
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

const MODES: Array<{ id: BaselineMode; title: string; description: string }> = [
  {
    id: "manual",
    title: "Manual · selected history",
    description: "Build one Baseline from a selected raw History Collector run, an immutable prepared-history snapshot, or current prepared history. This workflow never contacts Grafana.",
  },
  {
    id: "automatic_selected",
    title: "Build · latest downloaded History",
    description: "Build from the latest completed History Collector run already downloaded for the selected Series. No History download or Grafana query is started.",
  },
  {
    id: "automatic_all",
    title: "Build · all available downloaded History",
    description: "Build Baselines for all configured Series that already have a completed History Collector run. Each Series uses its latest available downloaded run.",
  },
  {
    id: "automatic_new",
    title: "Build · downloaded History for new DCN",
    description: "Build only new DCN Series that already have a completed History Collector run. No new download is performed.",
  },
];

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
  const [mode, setMode] = useState<BaselineMode>("manual");
  const [folder, setFolder] = useState("");
  const [selectedHistoryVersion, setSelectedHistoryVersion] = useState("");
  const [selectedHistorySource, setSelectedHistorySource] = useState<"prepared" | "raw">("prepared");
  const [selectedRawHistoryRunId, setSelectedRawHistoryRunId] = useState("");
  const [windowDays, setWindowDays] = useState("60");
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
      setFolder((previous) => {
        const eligible = (infoData.items || []).filter((item: BaselinePanel) =>
          mode === "manual"
            ? (item.historical_ready || Boolean(item.history_versions?.length) || Boolean(item.raw_history_runs?.length))
            : item.history_configured && Boolean(item.raw_history_runs?.length)
        );
        return previous && eligible.some((item: BaselinePanel) => item.panel_folder === previous)
          ? previous
          : (eligible[0]?.panel_folder || "");
      });
    } catch (reason) {
      setCatalogError(reason instanceof Error ? reason.message : "Baseline catalog is unavailable.");
    } finally {
      catalogRefreshInFlight.current = false;
    }
  }, [mode]);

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
  const selectedPanel = info?.items.find((item) => item.panel_folder === folder);
  useEffect(() => {
    if (!selectedPanel) return;
    const preparedAvailable = Boolean(
      selectedPanel.history_versions?.length || selectedPanel.historical_ready
    );
    const rawRuns = selectedPanel.raw_history_runs || [];
    setSelectedHistoryVersion((current) =>
      current && selectedPanel.history_versions?.some((version) => version.id === current)
        ? current
        : (selectedPanel.history_versions?.[0]?.id || "")
    );
    setSelectedHistorySource((current) => {
      if (current === "raw" && rawRuns.length) return "raw";
      if (current === "prepared" && preparedAvailable) return "prepared";
      if (preparedAvailable) return "prepared";
      if (rawRuns.length) return "raw";
      return current;
    });
    setSelectedRawHistoryRunId((current) =>
      current && rawRuns.some((run) => run.id === current)
        ? current
        : (rawRuns[0]?.id || "")
    );
  }, [folder, info]);
  const modeMeta = MODES.find((item) => item.id === mode) || MODES[0];
  const selectedPreparedVersionAvailable = Boolean(
    selectedPanel
    && selectedHistoryVersion
    && selectedPanel.history_versions?.some((version) => version.id === selectedHistoryVersion)
  );
  const manualSourceReady = mode !== "manual" || Boolean(
    selectedPanel && (selectedHistorySource === "raw"
      ? selectedRawHistoryRunId && selectedPanel.raw_history_runs?.some((run) => run.id === selectedRawHistoryRunId)
      : selectedHistoryVersion
        ? selectedPreparedVersionAvailable
        : !selectedPanel.history_versions?.length && selectedPanel.historical_ready)
  );
  const downloadedHistoryPanels = (info?.items || []).filter(
    (item) => item.history_configured && Boolean(item.raw_history_runs?.length)
  );
  const targetCount = mode === "automatic_new"
    ? downloadedHistoryPanels.filter((item) => item.is_new_dcn).length
    : mode === "automatic_all"
      ? downloadedHistoryPanels.length
      : 1;

  function changeMode(next: BaselineMode) {
    setMode(next);
    setWindowDays(String(
      next === "manual"
        ? (info?.settings.manual_default_window_days || 60)
        : (info?.settings.automatic_default_window_days || 120),
    ));
    setSelectedRunKey("");
    setSelectedRun(null);
  }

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
      setError("Minimum READY samples must be a positive whole number.");
      return;
    }
    if (window < 7 * minSamples) {
      setError(
        "A " + window + "-day window cannot provide " + minSamples +
        " observations for each weekday/slot group. Use at least " +
        (7 * minSamples) + " days or lower the READY sample threshold.",
      );
      return;
    }
    if ((mode === "manual" || mode === "automatic_selected") && !folder) {
      setError("Select a target Baseline folder.");
      return;
    }
    if (mode === "manual" && selectedHistorySource === "raw" && !selectedRawHistoryRunId) {
      setError("Select a completed raw History Collector run for this Series.");
      return;
    }
    if (
      mode === "manual"
      && selectedHistorySource === "prepared"
      && selectedHistoryVersion
      && !selectedPanel?.history_versions?.some((version) => version.id === selectedHistoryVersion)
    ) {
      setError("The selected prepared-history snapshot is no longer available for this Series. Refresh the catalog and select a valid version.");
      return;
    }
    if (
      mode === "manual"
      && selectedHistorySource === "prepared"
      && !selectedHistoryVersion
      && Boolean(selectedPanel?.history_versions?.length)
    ) {
      setError("Select one of the available immutable prepared-history snapshots.");
      return;
    }
    if (mode === "manual" && selectedHistorySource === "prepared" && !selectedHistoryVersion && !selectedPanel?.historical_ready) {
      setError("Select a prepared-history snapshot or switch the source to a raw History Collector run.");
      return;
    }
    if ((mode === "automatic_new" || mode === "automatic_all") && !targetCount) {
      setError(
        mode === "automatic_new"
          ? "No new DCN panels have downloaded History. Download them from the History Collector page first."
          : "No configured Series have downloaded History. Run History Collector first."
      );
      return;
    }
    if (mode === "automatic_selected" && !selectedPanel?.raw_history_runs?.length) {
      setError("This Series has no completed History download. Download it from the History Collector page first.");
      return;
    }
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const result = await postBaselineBuilderStart({
        mode,
        folder: mode === "manual" || mode === "automatic_selected" ? folder : undefined,
        window_days: window,
        min_samples_ready: minSamples,
        history_version_id: mode === "manual" && selectedHistorySource === "prepared" ? (selectedHistoryVersion || undefined) : undefined,
        raw_history_date: mode === "manual" && selectedHistorySource === "raw" ? selectedRawHistoryRunId.split("/")[0] : undefined,
        raw_history_run_id: mode === "manual" && selectedHistorySource === "raw" ? selectedRawHistoryRunId.split("/")[1] : undefined,
      });
      setSelectedRunKey("");
      setSelectedRun(null);
      setNotice(
        "Baseline run started · " + result.selected_panels + " panel(s) · " +
        "minimum READY samples " + result.min_samples_ready + ".",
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
              Manual and automated Baseline creation, driven by Python and the Collector Registry.
              Published versions are validated before their active pointer is changed.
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
          <Metric label="HISTORY CONFIGURED" value={info?.counts.configured_history_panels ?? "—"} />
          <Metric label="NEW DCN CONFIGURED" value={info?.counts.new_dcn_panels ?? "—"} />
          <Metric label="SERIES WITH RAW HISTORY" value={info?.counts.raw_history_ready_panels ?? "—"} hint="Completed, validated History available" />
          <Metric label="NEW DCN WITH HISTORY" value={info?.counts.raw_history_ready_new_dcn_panels ?? "—"} />
          <Metric label="ACTIVE BASELINES" value={info?.counts.active_baselines ?? "—"} />
          <Metric label="RAW HISTORY RUNS" value={(info?.items || []).reduce((total, item) => total + (item.raw_history_runs?.length || 0), 0)} hint="Completed, Series-matched runs" />
          <Metric label="COVERAGE WARNING TARGET" value={((info?.settings.minimum_window_coverage_ratio ?? 0.95) * 100).toFixed(0) + "%"} hint="Below-target coverage is reported as a warning; per-slot READY still follows the sample threshold." />
        </div>
        <div className="baseline-policy">
          <div>
            <span>READY threshold</span>
            <strong>{info?.settings.min_samples_ready ?? 3} samples</strong>
            <small>
              A slot is READY only when its weekday + 2-minute slot group has this many valid observations.
              At least 7 × this setting days of actual History are needed; shorter-than-requested windows are reported explicitly.
            </small>
          </div>
          <div>
            <span>Automatic Baseline source</span>
            <strong>Existing History Collector runs</strong>
            <small>Latest completed run per Series · {info?.settings.timezone || "Asia/Tehran"}</small>
          </div>
        </div>

        <div className="baseline-mode-grid">
          {MODES.map((item, index) => (
            <button
              type="button"
              key={item.id}
              className={mode === item.id ? "baseline-mode active" : "baseline-mode"}
              onClick={() => changeMode(item.id)}
              disabled={active || busy}
            >
              <span className="baseline-mode-index">0{index + 1}</span>
              <strong>{item.title}</strong>
              <small>{item.description}</small>
            </button>
          ))}
        </div>

        <div className="baseline-config-grid">
          {(mode === "manual" || mode === "automatic_selected") && (
            <label className="baseline-field">
              Target folder / panel
              <select value={folder} onChange={(event) => setFolder(event.target.value)} disabled={active || busy}>
                {(info?.items || []).map((item) => (
                  <option key={item.panel_folder} value={item.panel_folder} disabled={mode === "manual" ? (!item.historical_ready && !(item.history_versions?.length) && !(item.raw_history_runs?.length)) : (!item.history_configured || !(item.raw_history_runs?.length))}>
                    {item.panel_folder} · {item.series_id}
                    {item.is_new_dcn ? " · DCN" : ""}
                    {!item.history_configured ? " · not in History Collector" : ""}
                    {mode === "manual" && !item.historical_ready ? (item.raw_history_runs?.length ? " · raw history available" : " · history missing") : ""}
                  </option>
                ))}
              </select>
              {selectedPanel && (
                <small>
                  {selectedPanel.panel_title}
                  {selectedPanel.axis_name ? " · " + selectedPanel.axis_name : ""}
                  {" · "}
                  {mode === "automatic_selected"
                    ? (selectedPanel.raw_history_runs?.length
                      ? "latest available run: " + selectedPanel.raw_history_runs[0].date + " / " + selectedPanel.raw_history_runs[0].run_id
                      : "download History first")
                    : selectedPanel.historical_ready
                      ? "prepared history available"
                      : (selectedPanel.raw_history_runs?.length ? selectedPanel.raw_history_runs.length + " raw History run(s) available" : "history source missing")}
                  {selectedPanel.active_baseline_id ? " · active: " + selectedPanel.active_baseline_id : " · no active Baseline"}
                </small>
              )}
            </label>
          )}
          {mode === "manual" && (
            <>
              <label className="baseline-field">
                Historical source type
                <select
                  value={selectedHistorySource}
                  onChange={(event) => setSelectedHistorySource(event.target.value as "prepared" | "raw")}
                  disabled={active || busy}
                >
                  <option value="prepared" disabled={!selectedPanel?.history_versions?.length && !selectedPanel?.historical_ready}>
                    Prepared history · immutable Parquet
                  </option>
                  <option value="raw" disabled={!selectedPanel?.raw_history_runs?.length}>
                    Raw History Collector run · CSV
                  </option>
                </select>
                <small>
                  {selectedHistorySource === "raw"
                    ? "The selected run's CSV will be prepared and validated in this Baseline run's private workspace. Original History files remain unchanged."
                    : "Uses an immutable prepared snapshot when selected; otherwise uses the current prepared history file."}
                </small>
              </label>
              {selectedHistorySource === "raw" ? (
                <label className="baseline-field">
                  History Collector run
                  <select
                    value={selectedRawHistoryRunId}
                    onChange={(event) => setSelectedRawHistoryRunId(event.target.value)}
                    disabled={active || busy}
                  >
                    {(selectedPanel?.raw_history_runs || []).map((run) => (
                      <option key={run.id} value={run.id}>
                        {run.date} / {run.run_id} · {run.rows ?? "—"} rows · {run.start || "—"} → {run.end || "—"}
                      </option>
                    ))}
                  </select>
                  <small>Only successfully downloaded Series records from completed History Collector runs are listed.</small>
                </label>
              ) : selectedPanel?.history_versions?.length ? (
                <label className="baseline-field">
                  Prepared history version
                  <select value={selectedHistoryVersion} onChange={(event) => setSelectedHistoryVersion(event.target.value)} disabled={active || busy}>
                    {selectedPanel.history_versions.map((version) => (
                      <option key={version.id} value={version.id}>
                        {version.id} · {version.created_at_utc ? formatTime(version.created_at_utc) : "versioned history"} · {version.rows ?? "—"} rows
                      </option>
                    ))}
                  </select>
                  <small>Baseline reads this immutable Parquet snapshot and records its manifest, checksums and source lineage.</small>
                </label>
              ) : (
                <div className="baseline-field baseline-history-empty">
                  {selectedPanel?.historical_ready
                    ? "No versioned snapshot exists. The current prepared history file will be used."
                    : selectedPanel?.raw_history_runs?.length
                      ? "Raw History runs are available. Select Raw History as the source type."
                      : "No prepared or raw history source is available for this Series."}
                </div>
              )}
            </>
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
              {mode === "manual"
                ? (selectedHistorySource === "raw" ? "Prepares the selected raw History CSV in isolation; no Grafana download." : "Uses prepared Historical Parquet; no Grafana download.")
                : "Uses only the latest downloaded Raw History run for each selected Series; this Baseline operation does not query Grafana."}
            </small>
          </label>
          <label className="baseline-field">
            Minimum samples for READY
            <input
              type="number"
              min={1}
              step={1}
              value={minSamplesReady || String(info?.settings.min_samples_ready ?? 3)}
              disabled={active || busy}
              onChange={(event) => setMinSamplesReady(event.target.value)}
            />
            <small>
              Each weekday + 2-minute slot needs at least this many valid observations.
              This setting is saved with the Baseline version and used by Core when loading it.
            </small>
          </label>
          <div className="baseline-target-summary">
            <span>Selected workflow</span>
            <strong>{modeMeta.title}</strong>
            <small>
              {mode === "manual" || mode === "automatic_selected"
                ? (selectedPanel ? selectedPanel.series_id + " → data/baseline/" + selectedPanel.panel_folder : "Select a Registry folder")
                : targetCount + " panel(s) will be processed from enabled Registry entries."}
            </small>
          </div>
        </div>

        <div className="baseline-actions">
          <button type="button" className="baseline-start" onClick={() => void startBuild()} disabled={active || busy || !info || !manualSourceReady}>
            {busy ? "Please wait…" : "Start Baseline build"}
          </button>
          <button type="button" className="baseline-stop" onClick={() => void stopBuild()} disabled={!active || busy || Boolean(current?.stop_requested)}>
            Request stop
          </button>
          <button type="button" onClick={() => void refresh()} disabled={busy}>Refresh</button>
          <span className="baseline-muted">
            {mode === "automatic_new" ? "New DCN with downloaded History" : mode === "automatic_all" ? "All Series with downloaded History" : "One Series / History source"}
          </span>
        </div>
      </section>

      <section className="phase-d-panel">
        <div className="baseline-heading-row">
          <div>
            <h2>{selectedRunKey ? "Selected Baseline report" : "Live Baseline progress"}</h2>
            <p className="baseline-muted">
              Builds Baselines only from existing History Collector downloads or validated prepared-history snapshots. This page never downloads from Grafana.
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
                  Data lineage · {shownHistorySourceEntries.length
                    ? shownHistorySourceEntries.length + " existing History Collector run(s)"
                    : String((shownManifest.source || shownPanels[0]?.source_provenance)?.source_type || "historical source").replace(/_/g, " ")}
                </strong>
                <span>
                  {(shownManifest.source || shownPanels[0]?.source_provenance)?.history_date
                    ? "History run " + (shownManifest.source || shownPanels[0]?.source_provenance).history_date + " / " + (shownManifest.source || shownPanels[0]?.source_provenance).history_run_id
                    : (shownManifest.source || shownPanels[0]?.source_provenance)?.history_version_id
                      ? "Prepared snapshot " + (shownManifest.source || shownPanels[0]?.source_provenance).history_version_id
                      : shownHistorySourceEntries.length
                        ? "Baseline is reading already-downloaded Raw History; no Grafana request is made here."
                        : "Current prepared history"}
                </span>
                {shownManifest.raw_history_date && shownManifest.raw_history_run_id && (
                  <small>Selected History run: {shownManifest.raw_history_date} / {shownManifest.raw_history_run_id}</small>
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
