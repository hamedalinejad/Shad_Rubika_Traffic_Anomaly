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

  const load = useCallback(async () => {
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
    }
  }, []);

  useEffect(() => { void load(); }, [load]);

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

  const refresh = useCallback(async () => {
    try {
      const data = await fetchBaselines(seriesId || undefined);
      setItems(data.items || []);
      setError(null);
    } catch (e) {
      setError(errorMessage(e));
    }
  }, [seriesId]);

  useEffect(() => {
    void refresh();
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

  const load = useCallback(async () => {
    try {
      const data = await fetchRulesConfig();
      const list = data.rules?.rules || data.rules || [];
      setRules(Array.isArray(list) ? list : []);
      setRevision(data.revision || "");
      setText(JSON.stringify(list, null, 2));
      setError(null);
      setInfo(null);
    } catch (e) {
      setError(errorMessage(e));
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  async function save() {
    try {
      const parsed = JSON.parse(text);
      const data = await postRulesConfig(parsed, revision);
      setInfo(`Saved. new revision=${data.revision}`);
      await load();
    } catch (e: any) {
      if (e?.status === 409) {
        setError("409 revision mismatch — reloading fresh config (not treated as success).");
        await load();
        return;
      }
      setError(errorMessage(e));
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
      <textarea
        value={text}
        onChange={(e) => setText(e.target.value)}
        rows={18}
        style={{ width: "100%", fontFamily: "monospace", fontSize: 12 }}
      />
      <div style={{ marginTop: 8, display: "flex", gap: 8 }}>
        <button type="button" onClick={() => void save()}>Save with expected_revision</button>
        <button type="button" onClick={() => void load()}>Reload</button>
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
    void load();
    return () => { requestSequence.current += 1; };
  }, [load]);

  function refresh() {
    setSelected(null);
    setNextCursor(null);
    void load();
  }

  return (
    <Panel title="Evaluations">
      <Err error={error} />
      <div style={{ display: "flex", gap: 8, marginBottom: 12, flexWrap: "wrap" }}>
        <input placeholder="series_id" value={seriesId} onChange={(event) => setSeriesId(event.target.value)} />
        <select value={result} onChange={(event) => setResult(event.target.value)}>
          <option value="">all results</option><option value="MATCH">MATCH</option>
          <option value="NO_MATCH">NO_MATCH</option><option value="SKIPPED">SKIPPED</option><option value="ERROR">ERROR</option>
        </select>
        <button type="button" onClick={refresh} disabled={loading}>Refresh</button>
        <button type="button" disabled={nextCursor == null || loading}
          onClick={() => { if (nextCursor != null) void load(nextCursor, true); }}>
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
    const t = setInterval(() => void load(), 15000);
    return () => clearInterval(t);
  }, [load]);

  const services = data?.services || {};
  const rows = data?.series_health || [];

  return (
    <Panel title="System status">
      <Err error={error} />
      <div style={{ display: "flex", gap: 16, marginBottom: 16, flexWrap: "wrap" }}>
        {Object.entries(services).map(([k, v]) => (
          <div key={k} style={{ border: "1px solid #444", borderRadius: 8, padding: 10 }}>
            <div style={{ opacity: 0.7, fontSize: 11 }}>{k}</div>
            <strong>{String(v)}</strong>
          </div>
        ))}
        <div style={{ border: "1px solid #444", borderRadius: 8, padding: 10 }}>
          <div style={{ opacity: 0.7, fontSize: 11 }}>series_health_count</div>
          <strong>{data?.series_health_count ?? "—"}</strong>
        </div>
      </div>
      <table style={{ width: "100%", borderCollapse: "collapse", fontSize: 12 }}>
        <thead>
          <tr>
            <th align="left">series</th>
            <th align="left">state</th>
            <th align="left">missed_slots</th>
            <th align="left">raw_age_s</th>
            <th align="left">effective_age_s</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((r: any) => (
            <tr key={r.series_id}>
              <td>{r.display_name || r.series_id}</td>
              <td>{r.state}</td>
              <td>{r.missed_slots ?? "—"}</td>
              <td>{r.raw_age_seconds != null ? Number(r.raw_age_seconds).toFixed(1) : "—"}</td>
              <td>{r.effective_age_seconds != null ? Number(r.effective_age_seconds).toFixed(1) : "—"}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </Panel>
  );
}
