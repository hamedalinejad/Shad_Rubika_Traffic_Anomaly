import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  fetchHistoryCollection,
  fetchManagedHistories,
  fetchManagedHistoryDetail,
  fetchHistoryCollections,
  fetchHistoryInfo,
  fetchHistoryStatus,
  fetchSeriesList,
  postHistoryStart,
  postHistoryStop,
  postHistoryMerge,
  postHistoryDelete,
} from "./api/client";

type HistoryInfo = {
  timezone?: string;
  configured_panels?: number;
  output_root?: string;
  max_duration_days?: number;
};

type CollectionSummary = {
  date: string;
  run_id: string;
  status: string;
  duration_days?: number;
  started_at_local?: string;
  start_local?: string;
  end_local?: string;
  total_panels?: number;
  completed_panels?: number;
  successful_panels?: number;
  failed_panels?: number;
  verification_failed_panels?: number;
  total_rows?: number;
};

type RunSnapshot = {
  date?: string;
  run_id?: string;
  active?: boolean;
  stop_requested?: boolean;
  manifest?: any;
  progress?: any;
  log_tail?: string;
};

function timeLabel(value: unknown): string {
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

function statusClass(status: unknown): string {
  const value = String(status || "unknown").toLowerCase();
  if (["starting", "running", "stopping", "verification", "verifying"].includes(value)) return "running";
  if (value === "completed" || value === "dry_run") return "completed";
  if (value.includes("error") || value === "failed") return "failed";
  return "";
}

function statusLabel(status: unknown): string {
  return String(status || "unknown").replace(/_/g, " ");
}

function Metric({ label, value }: { label: string; value: string | number }) {
  return (
    <div className="history-metric">
      <span>{label}</span>
      <strong>{value}</strong>
    </div>
  );
}

function HistoryStatus({ status }: { status: unknown }) {
  return <span className={"history-status " + statusClass(status)}>{statusLabel(status)}</span>;
}

export function HistoryCollectorPage() {
  const [days, setDays] = useState("90");
  const [info, setInfo] = useState<HistoryInfo | null>(null);
  const [current, setCurrent] = useState<RunSnapshot | null>(null);
  const [collections, setCollections] = useState<CollectionSummary[]>([]);
  const [series, setSeries] = useState<Array<{ series_id: string; display_name?: string; panel_title?: string; axis_name?: string; enabled?: boolean }>>([]);
  const [selectedSeriesIds, setSelectedSeriesIds] = useState<string[]>([]);
  const [seriesSearch, setSeriesSearch] = useState("");
  const [folders, setFolders] = useState<Array<{ date: string; collections_count: number }>>([]);
  const [selectedKey, setSelectedKey] = useState("");
  const [detail, setDetail] = useState<RunSnapshot | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [liveError, setLiveError] = useState("");
  const [listError, setListError] = useState("");
  const [notice, setNotice] = useState("");
  const [managedHistories, setManagedHistories] = useState<any[]>([]);
  const [mergeSelection, setMergeSelection] = useState<string[]>([]);
  const [mergeName, setMergeName] = useState("");
  const [managedDetail, setManagedDetail] = useState<any | null>(null);
  const [managementBusy, setManagementBusy] = useState(false);
  const liveRefreshInFlight = useRef(false);
  const listRefreshInFlight = useRef(false);
  const detailRequestSequence = useRef(0);
  const seriesSelectionInitialized = useRef(false);

  const refreshLive = useCallback(async () => {
    if (liveRefreshInFlight.current) return;
    liveRefreshInFlight.current = true;
    try {
      const statusData = await fetchHistoryStatus();
      setCurrent(statusData.current || null);
      if (selectedKey && statusData.current) {
        const liveKey = String(statusData.current.date || "") + "/" + String(statusData.current.run_id || "");
        if (liveKey === selectedKey) setDetail(statusData.current);
      }
      setLiveError("");
    } catch (reason) {
      setLiveError(reason instanceof Error ? reason.message : "History status is unavailable.");
    } finally {
      liveRefreshInFlight.current = false;
    }
  }, [selectedKey]);

  const refreshLists = useCallback(async () => {
    if (listRefreshInFlight.current) return;
    listRefreshInFlight.current = true;
    try {
      const [infoData, collectionsData, seriesData, managedData] = await Promise.all([
        fetchHistoryInfo(),
        fetchHistoryCollections(150),
        fetchSeriesList(),
        fetchManagedHistories(),
      ]);
      setInfo(infoData);
      setCollections(collectionsData.items || []);
      setFolders(collectionsData.folders || []);
      setManagedHistories(managedData.items || []);
      const registryItems = Array.isArray(seriesData.items) ? seriesData.items : [];
      const enabledItems = registryItems.filter((item: any) => item.enabled !== false);
      setSeries(enabledItems);
      if (!seriesSelectionInitialized.current) {
        setSelectedSeriesIds(enabledItems.map((item: any) => String(item.series_id)));
        seriesSelectionInitialized.current = true;
      } else {
        const validIds = new Set(enabledItems.map((item: any) => String(item.series_id)));
        setSelectedSeriesIds((current) => current.filter((id) => validIds.has(id)));
      }
      setListError("");
    } catch (reason) {
      setListError(reason instanceof Error ? reason.message : "History collection index is unavailable.");
    } finally {
      listRefreshInFlight.current = false;
    }
  }, []);

  const refresh = useCallback(async () => {
    await Promise.all([refreshLive(), refreshLists()]);
  }, [refreshLive, refreshLists]);

  useEffect(() => {
    void refreshLive();
    const timer = window.setInterval(() => void refreshLive(), 2500);
    return () => window.clearInterval(timer);
  }, [refreshLive]);

  useEffect(() => {
    void refreshLists();
    const timer = window.setInterval(() => void refreshLists(), 15000);
    return () => window.clearInterval(timer);
  }, [refreshLists]);
  const currentManifest = current?.manifest;
  const isRunning = Boolean(current?.active);
  const shownRun = selectedKey ? detail : current;
  const manifest = shownRun?.manifest;
  const summary = manifest?.summary || shownRun?.progress || {};
  const panelItems = Array.isArray(manifest?.panels) ? manifest.panels : [];
  const percent = Math.max(0, Math.min(100, Number(summary.progress_percent || 0)));
  const activePanel = panelItems.find((item: any) => ["running", "verifying"].includes(String(item.status || "")))?.panel_file || shownRun?.progress?.current_panel;

  const selectedSummary = useMemo(
    () => collections.find((item) => item.date + "/" + item.run_id === selectedKey),
    [collections, selectedKey],
  );

  async function beginCollection() {
    const parsed = Number(days);
    if (!selectedSeriesIds.length) {
      setError("Select at least one registered Series before starting a collection.");
      return;
    }
    if (!Number.isInteger(parsed) || parsed < 1 || parsed > (info?.max_duration_days || 3650)) {
      setError("Enter a whole number of days between 1 and " + (info?.max_duration_days || 3650) + ".");
      return;
    }
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const result = await postHistoryStart(parsed, selectedSeriesIds);
      setSelectedKey("");
      setDetail(null);
      setNotice("Collection started · " + selectedSeriesIds.length + " selected series · run " + result.run_id);
      await refresh();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Unable to start collection.");
    } finally {
      setBusy(false);
    }
  }

  async function stopCollection() {
    if (!window.confirm("Stop after the panel currently in progress has finished?")) return;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const result = await postHistoryStop();
      setNotice(result.message || "Stop request accepted.");
      await refresh();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Unable to stop collection.");
    } finally {
      setBusy(false);
    }
  }

  async function openCollection(item: CollectionSummary) {
    const requestId = ++detailRequestSequence.current;
    setSelectedKey(item.date + "/" + item.run_id);
    setBusy(true);
    setError("");
    try {
      const result = await fetchHistoryCollection(item.date, item.run_id);
      if (requestId === detailRequestSequence.current) setDetail(result);
    } catch (reason) {
      if (requestId === detailRequestSequence.current) {
        setError(reason instanceof Error ? reason.message : "Unable to load collection report.");
        setDetail(null);
      }
    } finally {
      if (requestId === detailRequestSequence.current) setBusy(false);
    }
  }

  function showLatest() {
    detailRequestSequence.current += 1;
    setSelectedKey("");
    setDetail(null);
    setBusy(false);
  }


  const currentStatus = currentManifest?.status || current?.progress?.status || "idle";

  return (
    <>
      <section className="phase-d-panel">
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 12, flexWrap: "wrap" }}>
          <div>
            <h2 style={{ marginBottom: 5 }}>Historical data collection</h2>
            <p className="history-muted" style={{ margin: 0 }}>
              Run the Python History Collector from this dashboard. The selected duration ends at the exact run-start time.
              Each valid query has a 10-second request limit: one first-pass attempt, then one final check after the full first pass. No extra retry loop is used.
            </p>
          </div>
          <HistoryStatus status={isRunning ? currentStatus : (currentStatus === "idle" ? "ready" : currentStatus)} />
        </div>
        {(error || liveError || listError) && (
          <p role="alert" style={{ color: "#c0392b", marginTop: 12 }}>
            {[error, liveError, listError].filter(Boolean).join(" · ")}
          </p>
        )}
        {notice && <p style={{ color: "#047857", marginTop: 12 }}>{notice}</p>}

        <div className="history-layout" style={{ marginTop: 16 }}>
          <div className="history-card">
            <h3>Start a new collection</h3>
            <div className="history-controls">
              <label>
                History window (days)
                <input
                  type="number"
                  min={1}
                  max={info?.max_duration_days || 3650}
                  step={1}
                  value={days}
                  onChange={(event) => setDays(event.target.value)}
                  disabled={isRunning || busy}
                  aria-label="Number of history days"
                />
              </label>
              <button
                type="button"
                className="history-primary"
                onClick={() => void beginCollection()}
                disabled={isRunning || busy}
              >
                {busy ? "Please wait…" : "Start collection"}
              </button>
              <button
                type="button"
                className="history-danger"
                onClick={() => void stopCollection()}
                disabled={!isRunning || busy || Boolean(current?.stop_requested)}
              >
                Request stop
              </button>
            </div>
            <div className="history-presets">
              {[7, 30, 90, 180, 365].map((value) => (
                <button key={value} type="button" onClick={() => setDays(String(value))} disabled={isRunning || busy}>
                  {value} days
                </button>
              ))}
            </div>
            <div className="history-series-selector">
              <div className="history-series-selector-head">
                <div><strong>Series selection</strong><small>{selectedSeriesIds.length} of {series.length} enabled signals selected</small></div>
                <div><button type="button" onClick={() => setSelectedSeriesIds(series.map((item) => item.series_id))} disabled={isRunning || busy}>Select all</button><button type="button" onClick={() => setSelectedSeriesIds([])} disabled={isRunning || busy}>Clear</button></div>
              </div>
              <input className="history-series-search" value={seriesSearch} onChange={(event) => setSeriesSearch(event.target.value)} placeholder="Search Series ID, panel or signal name…" aria-label="Search historical collection series" disabled={isRunning || busy} />
              <div className="history-series-list">
                {series.filter((item) => [item.series_id, item.display_name, item.panel_title, item.axis_name].some((value) => String(value || "").toLowerCase().includes(seriesSearch.trim().toLowerCase()))).map((item) => (
                  <label key={item.series_id} className={selectedSeriesIds.includes(item.series_id) ? "selected" : ""}>
                    <input type="checkbox" checked={selectedSeriesIds.includes(item.series_id)} disabled={isRunning || busy} onChange={(event) => setSelectedSeriesIds((current) => event.target.checked ? [...current, item.series_id] : current.filter((id) => id !== item.series_id))} />
                    <span><strong>{item.display_name || item.panel_title || item.series_id}</strong><small>{item.series_id}{item.axis_name ? " · " + item.axis_name : ""}</small></span>
                  </label>
                ))}
                {!series.length && <p className="history-muted">No enabled registry series are available.</p>}
              </div>
              <small className="history-series-footnote">Each selected signal is downloaded independently into its configured source-group folder (for example DCN or MCI-WAN) inside the dated run directory. The run manifest and metadata retain the canonical Series ID.</small>
            </div>
            <p className="history-muted" style={{ margin: "12px 0 0" }}>
              The collector requests the selected interval for each selected Series. Each signal is exported independently; partial source coverage is preserved and recorded in that Series manifest. A query can take up to 20 seconds total in the worst case (two separate attempts, each capped at 10 seconds).
            </p>
            <div className="history-detail-grid" style={{ marginTop: 14 }}>
              <div><span>Enabled query files</span><strong>{info?.configured_panels ?? "—"}</strong></div>
              <div><span>Timezone</span><strong>{info?.timezone || "—"}</strong></div>
              <div style={{ gridColumn: "1 / -1" }}><span>History storage root</span><strong>{info?.output_root || "—"}</strong></div>
            </div>
          </div>

          <div className="history-card">
            <h3>{selectedKey ? "Selected collection report" : "Live collection status"}</h3>
            {manifest ? (
              <>
                <div style={{ display: "flex", justifyContent: "space-between", gap: 10, flexWrap: "wrap" }}>
                  <HistoryStatus status={manifest.status} />
                  <span className="history-muted">{manifest.run_id || shownRun?.run_id || "—"}</span>
                </div>
                <div className="history-metrics">
                  <Metric label="PROGRESS" value={percent.toFixed(0) + "%"} />
                  <Metric label="SUCCESS" value={summary.successful_panels ?? 0} />
                  <Metric label="FAILED" value={summary.failed_panels ?? 0} />
                  <Metric label="VERIFY WARNINGS" value={manifest.verification_failed_panels ?? 0} />
                  <Metric label="REUSED FILES" value={summary.reused_existing_files ?? 0} />
                  <Metric label="NOT STARTED" value={summary.not_started_panels ?? 0} />
                  <Metric label="ROWS SAVED" value={Number(summary.total_rows || 0).toLocaleString("en-GB")} />
                </div>
                <div className="history-progress" aria-label={"Collection progress " + percent + "%"}>
                  <span style={{ width: percent + "%" }} />
                </div>
                <div className="history-detail-grid" style={{ marginTop: 14 }}>
                  <div><span>Requested interval</span><strong>Last {manifest.requested_range?.duration_days ?? "—"} days</strong></div>
                  <div><span>Stage</span><strong>{manifest.stage || shownRun?.progress?.stage || "—"}</strong></div>
                  <div><span>Panels completed</span><strong>{summary.completed_panels ?? 0} / {summary.total_panels ?? panelItems.length}</strong></div>
                  <div><span>From</span><strong>{manifest.requested_range?.start_local || "—"}</strong></div>
                  <div><span>To</span><strong>{manifest.requested_range?.end_local || "—"}</strong></div>
                  <div><span>Started</span><strong>{timeLabel(manifest.started_at_utc || manifest.started_at_local)}</strong></div>
                  <div><span>Finished</span><strong>{timeLabel(manifest.completed_at_utc)}</strong></div>
                  <div><span>Worker exit code</span><strong>{manifest.process_exit_code ?? "—"}</strong></div>
                  <div style={{ gridColumn: "1 / -1" }}><span>Output folder</span><strong>{manifest.storage?.output_directory || "—"}</strong></div>
                  {activePanel && <div style={{ gridColumn: "1 / -1" }}><span>Current panel</span><strong>{activePanel}</strong></div>}
                </div>
                {selectedKey && (
                  <button type="button" style={{ marginTop: 14 }} onClick={showLatest}>Back to latest run</button>
                )}
              </>
            ) : (
              <p className="history-muted">No History Collector runs are available yet. Choose a duration and start the first collection.</p>
            )}
          </div>
        </div>
      </section>

      <section className="phase-d-panel">
        <h2>Daily collection folders</h2>
        {folders.length ? (
          <div className="history-folder-list">
            {folders.map((folder) => (
              <div className="history-folder" key={folder.date}>
                <strong>{folder.date}</strong> · {folder.collections_count} run(s)
              </div>
            ))}
          </div>
        ) : (
          <p className="history-muted">No date folders have been created yet.</p>
        )}
      </section>

      <section className="phase-d-panel">
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 12, flexWrap: "wrap", marginBottom: 12 }}>
          <h2 style={{ margin: 0 }}>Collection history</h2>
          <button type="button" onClick={() => void refresh()} disabled={busy}>Refresh</button>
        </div>
        <div className="history-table-wrap">
          <table className="history-table">
            <thead>
              <tr>
                <th>Date / run</th>
                <th>Status</th>
                <th>Requested range</th>
                <th>Success / failed</th>
                <th>Rows</th>
                <th>Report</th>
              </tr>
            </thead>
            <tbody>
              {collections.map((item) => (
                <tr key={item.date + "/" + item.run_id}>
                  <td><strong>{item.date}</strong><br /><span className="history-muted">{item.run_id}</span></td>
                  <td><HistoryStatus status={item.status} /></td>
                  <td>{item.duration_days ? "Last " + item.duration_days + " days" : "—"}<br /><span className="history-muted">{item.start_local || "—"} → {item.end_local || "—"}</span></td>
                  <td>
                    {item.successful_panels ?? 0} / {item.failed_panels ?? 0}
                    <br /><span className="history-muted">{item.completed_panels ?? 0} / {item.total_panels ?? 0} processed</span>
                    {Boolean(item.verification_failed_panels) && (
                      <><br /><span className="bad">{item.verification_failed_panels} verification warning(s)</span></>
                    )}
                  </td>
                  <td>{Number(item.total_rows || 0).toLocaleString("en-GB")}</td>
                  <td><button type="button" onClick={() => void openCollection(item)}>Open report</button></td>
                </tr>
              ))}
              {!collections.length && (
                <tr><td colSpan={6} className="history-muted">No historical collection runs yet.</td></tr>
              )}
            </tbody>
          </table>
        </div>
      </section>

      <section className="phase-d-panel">
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 12, flexWrap: "wrap" }}>
          <div>
            <h2 style={{ margin: 0 }}>History Data management & merge</h2>
            <p className="history-muted" style={{ margin: "6px 0 0" }}>Choose exactly two completed histories. Merged results are saved as a new immutable History and can be merged again.</p>
          </div>
          <button type="button" onClick={() => void refreshLists()} disabled={managementBusy}>Refresh histories</button>
        </div>
        <div className="history-controls" style={{ margin: "14px 0" }}>
          <label>New merged History name
            <input value={mergeName} maxLength={64} onChange={(event) => setMergeName(event.target.value)} placeholder="e.g. DCN_120d_combined" disabled={managementBusy} />
          </label>
          <button type="button" className="history-primary" disabled={managementBusy || mergeSelection.length !== 2 || !mergeName.trim()} onClick={async () => {
            const [left, right] = mergeSelection.map((key) => managedHistories.find((item) => item.date + "/" + item.run_id === key));
            if (!left || !right) return;
            setManagementBusy(true); setError(""); setNotice("");
            try {
              const result = await postHistoryMerge({ date_a: left.date, run_a: left.run_id, date_b: right.date, run_b: right.run_id, name: mergeName.trim() });
              setNotice("Merged History created: " + result.name + " · " + result.summary.total_rows.toLocaleString("en-GB") + " rows");
              setMergeSelection([]); setMergeName(""); setManagedDetail(null);
              await refreshLists();
            } catch (reason) {
              setError(reason instanceof Error ? reason.message : "History merge failed.");
            } finally { setManagementBusy(false); }
          }}>Merge selected ({mergeSelection.length}/2)</button>
        </div>
        <div className="history-table-wrap">
          <table className="history-table">
            <thead><tr><th>Merge</th><th>History name / date</th><th>Type</th><th>Created</th><th>Range</th><th>Queries / rows</th><th>Actions</th></tr></thead>
            <tbody>
              {managedHistories.map((item) => {
                const key = item.date + "/" + item.run_id;
                const selectable = ["completed", "completed_with_errors"].includes(item.status);
                return <tr key={key}>
                  <td><input aria-label={"Select " + (item.name || item.run_id) + " for merge"} type="checkbox" checked={mergeSelection.includes(key)} disabled={managementBusy || (!mergeSelection.includes(key) && mergeSelection.length >= 2) || !selectable} onChange={(event) => setMergeSelection((current) => event.target.checked ? [...current, key] : current.filter((value) => value !== key))} /></td>
                  <td><strong>{item.name || item.run_id}</strong><br /><span className="history-muted">{item.date} · {item.run_id}</span></td>
                  <td>{item.kind === "merged" ? "Merged" : "Downloaded"}</td>
                  <td>{timeLabel(item.started_at_utc || item.completed_at_utc)}</td>
                  <td>{item.start_local || "—"}<br /><span className="history-muted">to {item.end_local || "—"}</span></td>
                  <td>{item.total_panels ?? 0} queries<br /><span className="history-muted">{Number(item.total_rows || 0).toLocaleString("en-GB")} rows</span></td>
                  <td style={{ whiteSpace: "nowrap" }}>
                    <button type="button" disabled={managementBusy} onClick={async () => {
                      setManagementBusy(true); setError("");
                      try { setManagedDetail(await fetchManagedHistoryDetail(item.date, item.run_id)); }
                      catch (reason) { setError(reason instanceof Error ? reason.message : "Could not inspect History."); }
                      finally { setManagementBusy(false); }
                    }}>View</button>{" "}
                    <button type="button" className="history-danger" disabled={managementBusy || isRunning || ["starting", "running", "stopping"].includes(item.status)} onClick={async () => {
                      if (!window.confirm("Permanently delete this History and all files inside its folder? This cannot be undone.")) return;
                      setManagementBusy(true); setError("");
                      try {
                        await postHistoryDelete(item.date, item.run_id);
                        setManagedHistories((current) => current.filter((row) => row.date + "/" + row.run_id !== key));
                        setMergeSelection((current) => current.filter((value) => value !== key));
                        if (managedDetail?.date === item.date && managedDetail?.run_id === item.run_id) setManagedDetail(null);
                        setNotice("History and its files were deleted.");
                        await refreshLists();
                      } catch (reason) { setError(reason instanceof Error ? reason.message : "Could not delete History."); }
                      finally { setManagementBusy(false); }
                    }}>Delete</button>
                  </td>
                </tr>;
              })}
              {!managedHistories.length && <tr><td colSpan={7} className="history-muted">No saved History Data found.</td></tr>}
            </tbody>
          </table>
        </div>
        {managedDetail && (
          <div style={{ marginTop: 18 }}>
            <div style={{ display: "flex", justifyContent: "space-between", gap: 10, flexWrap: "wrap" }}>
              <h3 style={{ margin: 0 }}>Query details · {managedDetail.date} / {managedDetail.run_id}</h3>
              <button type="button" onClick={() => setManagedDetail(null)}>Close</button>
            </div>
            <div className="history-table-wrap" style={{ marginTop: 10 }}>
              <table className="history-table">
                <thead><tr><th>Query</th><th>Series</th><th>Rows</th><th>First sample</th><th>Last sample</th><th>Source interval</th><th>Coverage quality</th><th>Deduplication</th><th>CSV</th></tr></thead>
                <tbody>{(managedDetail.panels || []).map((panel: any) => <tr key={panel.panel_file}>
                  <td><strong>{panel.panel_title || panel.panel_file}</strong><br /><span className="history-muted">{panel.panel_file}</span></td>
                  <td>{panel.series_id || "—"}</td>
                  <td>{Number(panel.rows || 0).toLocaleString("en-GB")}</td>
                  <td>{panel.data_start_utc ? timeLabel(panel.data_start_utc) : "—"}</td>
                  <td>{panel.data_end_utc ? timeLabel(panel.data_end_utc) : "—"}</td>
                  <td>{panel.source_interval_seconds ? panel.source_interval_seconds + "s" : "—"}</td>
                  <td>{panel.merge?.coverage_audit ? <><strong>{(Number(panel.merge.coverage_audit.coverage_ratio || 0) * 100).toFixed(1)}%</strong><br /><span className="history-muted">{Number(panel.merge.coverage_audit.missing_grid_slots || 0).toLocaleString("en-GB")} missing / {Number(panel.merge.coverage_audit.expected_slots || 0).toLocaleString("en-GB")} expected slots{panel.merge.coverage_audit.requested_range_audit ? " · requested range" : " · observed range only"}</span>{panel.merge.warnings?.length ? <><br /><span className="bad">{panel.merge.warnings.length} warning(s)</span></> : null}</> : "—"}</td>
                  <td>{panel.merge ? (Number(panel.merge.exact_duplicates_removed || 0) + Number(panel.merge.clock_jitter_duplicates_removed_within_5s || 0)).toLocaleString("en-GB") + " removed" : "—"}{panel.merge?.near_timestamp_collisions_outside_grid_matching_preserved ? <><br /><span className="history-muted">{panel.merge.near_timestamp_collisions_outside_grid_matching_preserved} close points preserved</span></> : null}</td>
                  <td>{panel.csv_file || "—"}</td>
                </tr>)}</tbody>
              </table>
            </div>
            <p className="history-muted">Merge policy: exact duplicates and same-value samples within 5 seconds of the canonical 120-second grid are deduplicated. Conflicting values in the same sample slot stop the merge. Off-grid close samples are preserved and reported; original timestamps are never rounded.</p>
          </div>
        )}
      </section>

      {manifest && (
        <section className="phase-d-panel">
          <h2>Per-query collection report</h2>
          {panelItems.length ? (
            <div className="history-table-wrap">
              <table className="history-table history-panel-table">
                <thead>
                  <tr>
                    <th>Query / panel</th>
                    <th>Series ID</th>
                    <th>Status</th>
                    <th>Rows</th>
                    <th>Actual data coverage</th>
                    <th>Saved file</th>
                  </tr>
                </thead>
                <tbody>
                  {panelItems.map((item: any) => (
                    <tr key={item.panel_file}>
                      <td><strong>{item.panel_title || item.panel_file}</strong><br /><span className="history-muted">{item.panel_file}</span></td>
                      <td>{item.series_id || "—"}</td>
                      <td className={
                        item.status === "downloaded" ? "ok"
                          : item.status === "failed" ? "bad"
                            : item.status === "verifying" ? "running" : ""
                      }>
                        {item.reused_existing_file ? "Existing immutable file" : statusLabel(item.status)}
                        {item.reused_existing_file && !item.existing_row_count_known && <><br /><span className="history-muted">Row count sidecar unavailable / hash mismatch</span></>}
                        {item.metadata_warning && <><br /><span className="bad">Metadata warning: {item.metadata_warning}</span></>}
                        {item.verification && (
                          <>
                            <br />
                            <span className={item.verification.status === "failed" ? "bad" : "history-muted"}>
                              Second check: {statusLabel(item.verification.status)}
                              {item.verification.error ? " · " + item.verification.error : ""}
                              {item.verification.rows != null ? " · " + Number(item.verification.rows).toLocaleString("en-GB") + " rows" : ""}
                            </span>
                          </>
                        )}
                      </td>
                      <td>{Number(item.rows || 0).toLocaleString("en-GB")}</td>
                      <td>
                        {item.data_start_local || item.first_timestamp_ms
                          ? (item.data_start_local || timeLabel(item.first_timestamp_ms)) + " → " + (item.data_end_local || timeLabel(item.last_timestamp_ms))
                          : "—"}
                        {item.range_label && <><br /><span className="history-muted">window: {item.range_label}</span></>}
                      </td>
                      <td>{item.csv ? item.csv : item.error ? <span className="bad">{item.error}</span> : "—"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : (
            <p className="history-muted">Panel details will appear as soon as the Python worker validates the query files.</p>
          )}
          {manifest.fatal_error && (
            <div role="alert" style={{ marginTop: 14, padding: 12, border: "1px solid #dc7b7b", borderRadius: 8, color: "#b42335" }}>
              <strong>Worker terminated unexpectedly</strong>
              <div style={{ marginTop: 5 }}>{manifest.fatal_error}</div>
              {manifest.process_exit_code != null && <small>Process exit code: {manifest.process_exit_code}</small>}
            </div>
          )}
          {manifest.errors?.length > 0 && (
            <div style={{ marginTop: 14 }}>
              <h3 style={{ fontSize: 12 }}>Collection errors</h3>
              <pre className="history-log">{JSON.stringify(manifest.errors, null, 2)}</pre>
            </div>
          )}
          {shownRun?.log_tail && (
            <div style={{ marginTop: 14 }}>
              <h3 style={{ fontSize: 12 }}>Worker log (tail)</h3>
              <pre className="history-log">{shownRun.log_tail}</pre>
            </div>
          )}
        </section>
      )}

      {selectedSummary && (
        <p className="history-muted" style={{ textAlign: "right" }}>
          Viewing report for {selectedSummary.date} / {selectedSummary.run_id}.
        </p>
      )}
    </>
  );
}
