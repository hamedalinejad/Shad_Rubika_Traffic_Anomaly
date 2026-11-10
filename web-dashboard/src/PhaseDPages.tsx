import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import {
  fetchBaselines,
  fetchEvaluations,
  fetchMonitorStatus,
  fetchRulesConfig,
  fetchSeriesList,
  fetchSeriesPoints,
  postBaselineActivate,
  postRulesConfig,
  errorMessage,
} from "./api/client";

type SeriesItem = {
  series_id: string;
  display_name?: string;
  panel_title?: string;
  axis_name?: string;
  enabled?: boolean;
  status?: string;
};

const iranDateTimeFormatter = new Intl.DateTimeFormat("en-GB", {
  timeZone: "Asia/Tehran",
  year: "numeric",
  month: "2-digit",
  day: "2-digit",
  hour: "2-digit",
  minute: "2-digit",
  second: "2-digit",
  hourCycle: "h23",
});

function formatIranDateTime(date: Date): string {
  if (!Number.isFinite(date.getTime())) return "—";
  const parts = Object.fromEntries(
    iranDateTimeFormatter.formatToParts(date).map((part) => [part.type, part.value]),
  );
  return `${parts.year}-${parts.month}-${parts.day} ${parts.hour}:${parts.minute}:${parts.second} IRAN`;
}

function formatIranEpoch(value: unknown): string {
  if (value === null || value === undefined || value === "") return "—";
  const epochMs = Number(value);
  return Number.isFinite(epochMs) ? formatIranDateTime(new Date(epochMs)) : "—";
}

function formatIranIso(value: unknown): string {
  if (value === null || value === undefined || value === "") return "—";
  const date = new Date(String(value));
  return formatIranDateTime(date);
}

function Panel({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="phase-d-panel" style={{ marginBottom: 24 }}>
      <h2 style={{ margin: "0 0 12px", fontSize: 18 }}>{title}</h2>
      {children}
    </section>
  );
}

function Err({ error }: { error: string | null }) {
  if (!error) return null;
  return <p style={{ color: "#c0392b" }}>{error}</p>;
}

/** D5.2.1 — generic series page */
export function SeriesPage() {
  const [series, setSeries] = useState<SeriesItem[]>([]);
  const [selected, setSelected] = useState("");
  const [points, setPoints] = useState<any[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [status, setStatus] = useState<string>("");
  const listLoadInFlight = useRef(false);

  const load = useCallback(async () => {
    if (listLoadInFlight.current) return;
    listLoadInFlight.current = true;
    try {
      const data = await fetchSeriesList();
      const enabledItems = ((data.items || []) as SeriesItem[]).filter((item) => item.enabled !== false);
      setSeries(enabledItems);
      setSelected((current) =>
        current && enabledItems.some((item) => item.series_id === current)
          ? current
          : (enabledItems[0]?.series_id || "")
      );
      setError(null);
    } catch (reason) {
      setError(errorMessage(reason));
    } finally {
      listLoadInFlight.current = false;
    }
  }, []);

  useEffect(() => {
    void load();
    const timer = window.setInterval(() => void load(), 15000);
    return () => window.clearInterval(timer);
  }, [load]);

  useEffect(() => {
    setPoints([]);
    setStatus("");
    if (!selected) return;

    let cancelled = false;
    let inFlight = false;
    const refreshPoints = async () => {
      if (inFlight) return;
      inFlight = true;
      try {
        const data = await fetchSeriesPoints(selected, 180);
        if (data.status && data.status !== "ok") {
          throw new Error(data.error || data.reason || "Series point data is unavailable.");
        }
        if (cancelled) return;
        setPoints(Array.isArray(data.items) ? data.items : []);
        setStatus(data.status || "");
        setError(null);
      } catch (reason) {
        if (!cancelled) setError(errorMessage(reason));
      } finally {
        inFlight = false;
      }
    };
    void refreshPoints();
    const timer = window.setInterval(() => void refreshPoints(), 15000);
    return () => { cancelled = true; window.clearInterval(timer); };
  }, [selected]);

  const latest = points.length ? points[points.length - 1] : null;
  const visiblePoints = points.slice(-80);

  return (
    <Panel title="Series (raw points)">
      <Err error={error} />
      <div style={{ display: "flex", gap: 12, marginBottom: 12, flexWrap: "wrap" }}>
        <select value={selected} onChange={(event) => setSelected(event.target.value)} style={{ minWidth: 280 }}>
          {series.length === 0 && <option value="">No enabled series available</option>}
          {series.map((item) => (
            <option key={item.series_id} value={item.series_id}>{item.display_name || item.series_id}</option>
          ))}
        </select>
        <span style={{ opacity: 0.7 }}>status: {status || "—"} · points: {points.length}</span>
      </div>
      {latest && (
        <div className="series-latest">
          source={formatIranEpoch(latest.source_timestamp_ms)} baseline_slot={formatIranEpoch(latest.baseline_slot_timestamp_ms)} offset={latest.baseline_slot_offset_ms == null ? "—" : String(Number(latest.baseline_slot_offset_ms) / 1000) + "s"} value={String(latest.value)} grid={String(latest.grid_status || "unknown")} collected={formatIranIso(latest.collected_at_utc)}
        </div>
      )}
      <div className="series-table-wrap">
        <table style={{ width: "100%", borderCollapse: "collapse", fontSize: 12 }}>
          <thead><tr>
            <th align="left">source time (Asia/Tehran)</th><th align="left">Baseline slot (Asia/Tehran)</th>
            <th align="left">slot offset</th><th align="left">value</th><th align="left">grid_status</th>
            <th align="left">source_lag_seconds</th><th align="left">collected time (Asia/Tehran)</th>
          </tr></thead>
          <tbody>
            {visiblePoints.length === 0 ? (
              <tr><td className="evaluations-empty" colSpan={7}>No telemetry samples are available for this series yet.</td></tr>
            ) : visiblePoints.map((point, index) => (
              <tr key={String(point.source_timestamp_ms ?? "point") + "-" + index}>
                <td title={`epoch ms: ${String(point.source_timestamp_ms)}`}>{formatIranEpoch(point.source_timestamp_ms)}</td>
                <td title={point.baseline_slot_timestamp_ms == null ? "" : `epoch ms: ${String(point.baseline_slot_timestamp_ms)}`}>{formatIranEpoch(point.baseline_slot_timestamp_ms)}</td>
                <td>{point.baseline_slot_offset_ms == null ? "—" : `${(Number(point.baseline_slot_offset_ms) / 1000).toFixed(3)}s`}</td>
                <td>{point.value}</td><td>{point.grid_status || "unknown"}</td>
                <td>{point.source_lag_seconds ?? "—"}</td>
                <td title={String(point.collected_at_utc || "")}>{formatIranIso(point.collected_at_utc)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </Panel>
  );
}

/** D2.1.1 / D2.1.2 Baseline */
export function BaselinePage() {
  const [items, setItems] = useState<any[]>([]);
  const [seriesId, setSeriesId] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [msg, setMsg] = useState<string | null>(null);
  const requestSequence = useRef(0);

  const refresh = useCallback(async () => {
    const requestId = ++requestSequence.current;
    try {
      const data = await fetchBaselines(seriesId || undefined);
      if (requestId !== requestSequence.current) return;
      setItems(data.items || []);
      setError(null);
    } catch (e) {
      if (requestId === requestSequence.current) setError(errorMessage(e));
    }
  }, [seriesId]);

  useEffect(() => {
    void refresh();
    const timer = window.setInterval(() => void refresh(), 30000);
    return () => {
      window.clearInterval(timer);
      requestSequence.current += 1;
    };
  }, [refresh]);

  async function onActivate(targetSeriesId: string, baselineId: string) {
    if (!targetSeriesId) return;
    try {
      const r = await postBaselineActivate(targetSeriesId, baselineId);
      setMsg(JSON.stringify(r));
      await refresh();
    } catch (e) {
      setError(errorMessage(e));
    }
  }

  return (
    <Panel title="Baseline versions">
      <Err error={error} />
      {msg && <p style={{ color: "#27ae60", fontSize: 12 }}>{msg}</p>}
      <div style={{ display: "flex", gap: 8, marginBottom: 12, flexWrap: "wrap" }}>
        <input
          placeholder="series_id filter (optional)"
          value={seriesId}
          onChange={(e) => setSeriesId(e.target.value)}
          style={{ minWidth: 260 }}
        />
        <button type="button" onClick={() => void refresh()}>Refresh</button>
      </div>
      <div style={{ maxHeight: 480, overflow: "auto" }}>
        <table style={{ width: "100%", borderCollapse: "collapse", fontSize: 12 }}>
          <thead>
            <tr>
              <th align="left">series</th>
              <th align="left">status</th>
              <th align="left">baseline_id</th>
              <th align="left">quality</th>
              <th align="left">actions</th>
            </tr>
          </thead>
          <tbody>
            {items.map((it) => {
              const mid = it.active?.baseline_id || it.manifest?.baseline_id || "";
              const q = it.manifest?.quality || it.manifest || {};
              return (
                <tr key={it.series_id}>
                  <td>{it.series_id}</td>
                  <td>{it.status}{it.reason ? ` (${it.reason})` : ""}</td>
                  <td>{mid || "—"}</td>
                  <td style={{ fontFamily: "monospace" }}>
                    {q.ready_slots != null ? `ready=${q.ready_slots}` : ""}{" "}
                    {q.total_slots != null ? `total=${q.total_slots}` : ""}{" "}
                    {q.min_samples != null ? `min=${q.min_samples}` : ""}
                  </td>
                  <td>
                    {mid ? (
                      <button type="button" onClick={() => void onActivate(String(it.series_id), String(mid))}>Activate</button>
                    ) : (
                      "—"
                    )}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </Panel>
  );
}

/** D3.1.1 / D3.1.2 Rules */
export function RulesConfigPage() {
  const [rules, setRules] = useState<any[]>([]);
  const [revision, setRevision] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [info, setInfo] = useState<string | null>(null);
  const [text, setText] = useState("");
  const [dirty, setDirty] = useState(false);
  const [saving, setSaving] = useState(false);
  const dirtyRef = useRef(false);
  const loadSequence = useRef(0);
  const pollInFlight = useRef(false);

  const load = useCallback(async (force = false) => {
    const requestId = ++loadSequence.current;
    try {
      const data = await fetchRulesConfig();
      if (requestId !== loadSequence.current || (!force && dirtyRef.current)) return;
      const list = data.rules?.rules || data.rules || [];
      setRules(Array.isArray(list) ? list : []);
      setRevision(data.revision || "");
      setText(JSON.stringify(list, null, 2));
      dirtyRef.current = false;
      setDirty(false);
      setError(null);
      setInfo(null);
    } catch (e) {
      if (requestId === loadSequence.current) setError(errorMessage(e));
    }
  }, []);

  useEffect(() => {
    void load(true);
  }, [load]);

  useEffect(() => {
    const timer = window.setInterval(() => {
      if (dirtyRef.current || pollInFlight.current) return;
      pollInFlight.current = true;
      void (async () => {
        try {
          const latest = await fetchRulesConfig();
          if (dirtyRef.current) return;
          if (latest.revision && latest.revision !== revision) await load();
        } catch {
          // Keep the existing editor state during transient network failures.
        } finally {
          pollInFlight.current = false;
        }
      })();
    }, 15000);
    return () => window.clearInterval(timer);
  }, [dirty, revision, load]);

  async function save() {
    if (saving) return;
    setSaving(true);
    try {
      const parsed = JSON.parse(text);
      const data = await postRulesConfig(parsed, revision);
      dirtyRef.current = false;
      await load(true);
      setInfo(`Saved. new revision=${data.revision}`);
    } catch (e: any) {
      if (e?.status === 409) {
        dirtyRef.current = false;
        await load(true);
        setError("409 revision mismatch — reloaded the current config; the unsaved changes were not applied.");
        return;
      }
      setError(errorMessage(e));
    } finally {
      setSaving(false);
    }
  }

  return (
    <Panel title="Rule config (3 canonical rules)">
      <Err error={error} />
      {info && <p style={{ color: "#27ae60" }}>{info}</p>}
      <p style={{ fontSize: 12, opacity: 0.75 }}>revision: {revision || "—"}</p>
      <div style={{ display: "flex", gap: 16, flexWrap: "wrap", marginBottom: 12 }}>
        {rules.map((r) => (
          <div key={r.rule_id} style={{ border: "1px solid #444", borderRadius: 8, padding: 10, minWidth: 200 }}>
            <strong>{r.rule_id}</strong>
            <div>enabled: {String(r.enabled)}</div>
            <div>family: {r.family}</div>
            <div>version: {r.rule_version}</div>
          </div>
        ))}
      </div>
      {dirty && <p style={{ fontSize: 11, color: "var(--muted)" }}>Automatic refresh is paused while local edits are unsaved.</p>}
      <textarea
        disabled={saving}
        value={text}
        onChange={(e) => { dirtyRef.current = true; setText(e.target.value); setDirty(true); }}
        rows={18}
        style={{ width: "100%", fontFamily: "monospace", fontSize: 12 }}
      />
      <div style={{ marginTop: 8, display: "flex", gap: 8 }}>
        <button type="button" onClick={() => void save()} disabled={saving}>Save with expected_revision</button>
        <button type="button" onClick={() => void load(true)} disabled={saving}>Reload</button>
      </div>
    </Panel>
  );
}

/** D4.1.1 / D4.1.2 Evaluations */
export function EvaluationsPage() {
  const [items, setItems] = useState<any[]>([]);
  const [nextCursor, setNextCursor] = useState<number | null>(null);
  const [seriesId, setSeriesId] = useState("");
  const [result, setResult] = useState("");
  const [selected, setSelected] = useState<any | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const requestSequence = useRef(0);
  const manualPaging = useRef(false);
  const [browsingHistory, setBrowsingHistory] = useState(false);

  const load = useCallback(async (pageCursor?: number, append = false) => {
    const requestId = ++requestSequence.current;
    setLoading(true);
    try {
      const data = await fetchEvaluations({
        series_id: seriesId || undefined,
        result: result || undefined,
        cursor: pageCursor,
        limit: 40,
      });
      if (requestId !== requestSequence.current) return;
      if (data.status === "error" || data.status === "unavailable") {
        throw new Error(data.error || "Core evaluation store is unavailable.");
      }
      const batch = Array.isArray(data.items) ? data.items : [];
      setItems((current) => append ? [...current, ...batch] : batch);
      setNextCursor(data.next_cursor ?? null);
      setError(null);
    } catch (reason) {
      if (requestId === requestSequence.current) setError(errorMessage(reason));
    } finally {
      if (requestId === requestSequence.current) setLoading(false);
    }
  }, [seriesId, result]);

  useEffect(() => {
    setItems([]);
    setSelected(null);
    setNextCursor(null);
    manualPaging.current = false;
    setBrowsingHistory(false);
    void load();
    const timer = window.setInterval(() => {
      if (!manualPaging.current) void load();
    }, 8000);
    return () => {
      window.clearInterval(timer);
      requestSequence.current += 1;
    };
  }, [load]);

  function refresh() {
    manualPaging.current = false;
    setBrowsingHistory(false);
    setSelected(null);
    setNextCursor(null);
    void load();
  }

  return (
    <Panel title="Evaluations">
      <Err error={error} />
      {browsingHistory && <p style={{ margin: "0 0 10px", fontSize: 10, color: "var(--muted)" }}>Browsing older pages · automatic latest-page refresh is paused. Select Refresh to return to live mode.</p>}
      <div style={{ display: "flex", gap: 8, marginBottom: 12, flexWrap: "wrap" }}>
        <input placeholder="series_id" value={seriesId} onChange={(event) => setSeriesId(event.target.value)} />
        <select value={result} onChange={(event) => setResult(event.target.value)}>
          <option value="">all results</option><option value="MATCH">MATCH</option>
          <option value="NO_MATCH">NO_MATCH</option><option value="SKIPPED">SKIPPED</option><option value="ERROR">ERROR</option>
        </select>
        <button type="button" onClick={refresh} disabled={loading}>Refresh</button>
        <button type="button" disabled={nextCursor == null || loading}
          onClick={() => {
            if (nextCursor != null) {
              manualPaging.current = true;
              setBrowsingHistory(true);
              void load(nextCursor, true);
            }
          }}>
          {loading ? "Loading…" : "Next page"}
        </button>
      </div>
      <div style={{ display: "grid", gridTemplateColumns: "minmax(0,1.4fr) minmax(260px,1fr)", gap: 12 }}>
        <div style={{ maxHeight: 420, overflow: "auto" }}>
          <table style={{ width: "100%", borderCollapse: "collapse", fontSize: 12 }}>
            <thead><tr><th align="left">id</th><th align="left">series</th><th align="left">rule</th><th align="left">result</th><th align="left">ts</th></tr></thead>
            <tbody>
              {items.map((item) => (
                <tr key={item.evaluation_id} className="evaluation-table-row" tabIndex={0}
                  aria-label={`Show evaluation ${item.evaluation_id}`}
                  onClick={() => setSelected(item)}
                  onKeyDown={(event) => {
                    if (event.key === "Enter" || event.key === " ") { event.preventDefault(); setSelected(item); }
                  }}>
                  <td>{item.evaluation_id}</td><td>{item.series_id}</td><td>{item.rule_id}</td><td>{item.result}</td>
                  <td title={`epoch ms: ${String(item.source_timestamp_ms)}`}>{formatIranEpoch(item.source_timestamp_ms)}</td>
                </tr>
              ))}
              {items.length === 0 && !loading && (
                <tr><td className="evaluations-empty" colSpan={5}>No evaluations match the selected filters.</td></tr>
              )}
            </tbody>
          </table>
        </div>
        <div className="evaluation-detail">
          <h3 style={{ marginTop: 0, color: "#29445f" }}>Evaluation evidence</h3>
          {!selected && <p>Select a row to inspect its evidence.</p>}
          {selected && <pre>{JSON.stringify({
            evaluation_id: selected.evaluation_id, series_id: selected.series_id, rule_id: selected.rule_id,
            rule_version: selected.rule_version, result: selected.result, actual_value: selected.actual_value,
            previous_value: selected.previous_value, baseline_id: selected.baseline_id,
            reason_code: selected.reason_code, reason_text: selected.reason_text, threshold_json: selected.threshold_json,
            config_revision: selected.config_revision, evaluated_at_utc: selected.evaluated_at_utc,
          }, null, 2)}</pre>}
        </div>
      </div>
      {loading && <p aria-live="polite">Loading evaluation records…</p>}
    </Panel>
  );
}

/** D5.1.1 / D5.1.2 System status */
export function SystemStatusPage() {
  const [data, setData] = useState<any | null>(null);
  const [error, setError] = useState<string | null>(null);
  const loadInFlight = useRef(false);

  const load = useCallback(async () => {
    if (loadInFlight.current) return;
    loadInFlight.current = true;
    try {
      setData(await fetchMonitorStatus());
      setError(null);
    } catch (reason) {
      setError(errorMessage(reason));
    } finally {
      loadInFlight.current = false;
    }
  }, []);

  useEffect(() => {
    void load();
    const timer = window.setInterval(() => void load(), 15000);
    return () => window.clearInterval(timer);
  }, [load]);

  const services = data?.services || {};
  const rows = data?.series_health || [];
  const runtime = data?.core_runtime || {};
  const ledger = data?.processing_ledger || {};
  const resourceMismatches = Array.isArray(runtime.resource_mismatches) ? runtime.resource_mismatches : [];
  const recentQuarantined = Array.isArray(ledger.recent_quarantined) ? ledger.recent_quarantined : [];
  const diagnostics = Array.isArray(data?.diagnostics) ? data.diagnostics : [];
  const totalPendingBusRows = rows.reduce(
    (total: number, item: any) => total + Number(item.pending_bus_rows || 0),
    0,
  );

  return (
    <Panel title="Core engine health">
      <Err error={error} />
      <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit,minmax(190px,1fr))", gap: 10, marginBottom: 14 }}>
        <div className="core-runtime-card">
          <span>Core worker process</span>
          <strong>{runtime.status || services.core_worker || "unknown"}</strong>
          <small>{runtime.explanation || runtime.error || "Core runtime status has not been published."}</small>
        </div>
        <div className="core-runtime-card">
          <span>Heartbeat age</span>
          <strong>{runtime.heartbeat_age_seconds != null ? Number(runtime.heartbeat_age_seconds).toFixed(1) + " s" : "—"}</strong>
          <small>Phase: {runtime.phase || "unknown"} · PID: {runtime.pid ?? "—"}</small>
        </div>
        <div className="core-runtime-card">
          <span>Processing retries</span>
          <strong>{ledger.retrying ?? "—"}</strong>
          <small>Durable rows waiting for another processing attempt</small>
        </div>
        <div className="core-runtime-card">
          <span>Quarantined points</span>
          <strong>{ledger.quarantined ?? "—"}</strong>
          <small>Terminally quarantined Bus rows requiring review</small>
        </div>
        <div className="core-runtime-card">
          <span>Bus rows awaiting Core</span>
          <strong>{totalPendingBusRows.toLocaleString("en-GB")}</strong>
          <small>Raw telemetry still marked processed = 0</small>
        </div>
      </div>

      {runtime.restart_required && (
        <div className="core-runtime-warning" role="alert">
          <strong>Core restart required:</strong> configuration now points to resources or Collector Registry content that this running Core process has not opened.
          {resourceMismatches.map((item: any) => (
            <div key={item.resource} style={{ marginTop: 5 }}>
              <strong>{item.resource}</strong> · running: {item.opened || "unknown"} · configured: {item.configured || "unknown"}
            </div>
          ))}
        </div>
      )}
      {runtime.config_reload_status === "invalid" && runtime.config_reload_error && (
        <div className="core-runtime-warning" role="alert">
          <strong>Core config reload rejected:</strong> {runtime.config_reload_error}
        </div>
      )}
      {diagnostics.length > 0 && (
        <div className="core-runtime-warning" role="status" style={{ marginTop: 10 }}>
          <strong>Health diagnostics · {diagnostics.length}</strong>
          <p style={{ margin: "5px 0", fontSize: 10 }}>A subsystem could not be inspected. The rest of the System Health page remains available.</p>
          {diagnostics.slice(0, 30).map((item: any, index: number) => (
            <div key={String(item.stage) + "-" + String(item.series_id || index)} style={{ marginTop: 5, overflowWrap: "anywhere" }}>
              <strong>{item.stage || "diagnostic"}</strong>{item.series_id ? " · " + item.series_id : ""} · {item.error || "unknown error"}
            </div>
          ))}
        </div>
      )}
      {ledger.error && <Err error={"Core processing ledger: " + ledger.error} />}
      {ledger.available && ledger.schema_present === false && (
        <p style={{ margin: "8px 0", fontSize: 10 }}>
          Processing-failure ledger schema is not present yet; no retry/quarantine history is available in this Core database.
        </p>
      )}

      <div className="core-runtime-service-list">
        {Object.entries(services).map(([key, value]) => (
          <div key={key}><span>{key.replace(/_/g, " ")}</span><strong>{String(value)}</strong></div>
        ))}
        <div><span>Monitored series</span><strong>{data?.series_health_count ?? "—"}</strong></div>
        <div><span>Retry ledger total</span><strong>{ledger.total ?? "—"}</strong></div>
        <div><span>Recovered points</span><strong>{ledger.recovered ?? "—"}</strong></div>
      </div>

      <h3 style={{ margin: "18px 0 6px", color: "var(--ink-secondary)", fontSize: 12 }}>Quarantined point review</h3>
      {recentQuarantined.length ? (
        <div style={{ maxHeight: 220, overflow: "auto" }}>
          <table style={{ width: "100%", borderCollapse: "collapse", fontSize: 11 }}>
            <thead><tr><th align="left">series</th><th align="left">Bus table / ID</th><th align="left">attempts</th><th align="left">last error</th></tr></thead>
            <tbody>
              {recentQuarantined.map((item: any) => (
                <tr key={String(item.bus_table) + "/" + String(item.bus_id)}>
                  <td>{item.series_id}</td>
                  <td>{item.bus_table} · {item.bus_id}</td>
                  <td>{item.attempts}</td>
                  <td>{item.last_error}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <p style={{ margin: 0, fontSize: 11 }}>No quarantined points are currently recorded in the visible ledger window.</p>
      )}

      <h3 style={{ margin: "20px 0 5px", color: "var(--ink-secondary)", fontSize: 12 }}>Source freshness by series</h3>
      <p style={{ margin: "0 0 10px", fontSize: 10 }}>
        These rows measure the age of incoming Bus samples. They do not, by themselves, prove that the Core worker process is running.
      </p>
      <div style={{ maxHeight: 480, overflow: "auto" }}>
        <table style={{ width: "100%", borderCollapse: "collapse", fontSize: 12 }}>
          <thead><tr>
            <th align="left">series</th><th align="left">source state</th><th align="left">missed slots</th>
            <th align="left">pending Bus rows</th><th align="left">raw age (s)</th><th align="left">effective age (s)</th>
          </tr></thead>
          <tbody>
            {rows.map((row: any) => (
              <tr key={row.series_id}>
                <td>{row.display_name || row.series_id}</td>
                <td>{row.state}</td>
                <td>{row.missed_slots ?? "—"}</td>
                <td>{row.pending_bus_rows != null ? Number(row.pending_bus_rows).toLocaleString("en-GB") : "—"}</td>
                <td>{row.raw_age_seconds != null ? Number(row.raw_age_seconds).toFixed(1) : "—"}</td>
                <td>{row.effective_age_seconds != null ? Number(row.effective_age_seconds).toFixed(1) : "—"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </Panel>
  );
}
