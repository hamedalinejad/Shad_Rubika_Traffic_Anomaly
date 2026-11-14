import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import {
  fetchBaselines,
  fetchCollectorStatus,
  fetchCollectorConfig,
  fetchEvaluations,
  fetchMonitorStatus,
  fetchRulesConfig,
  fetchSeriesList,
  fetchSeriesPoints,
  postBaselineActivate,
  postCollectorConfig,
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
  source_axis_alias?: string;
  itemid?: string;
  panel_id?: number;
  dashboard_source?: string;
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
  return <p role="alert" aria-live="polite" style={{ color: "#c0392b" }}>{error}</p>;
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
const RULE_META: Record<string, { title: string; subtitle: string; description: string }> = {
  "live.change_pct_from_previous": { title: "Live change detection", subtitle: "Change from previous sample", description: "Compares the current value with the latest accepted sample to detect significant upward or downward movement." },
  "baseline.median_deviation": { title: "Baseline deviation", subtitle: "Deviation from baseline", description: "Compares the current value with the median of the active baseline." },
  "live.value_threshold": { title: "Absolute value threshold", subtitle: "Absolute numeric threshold", description: "Detects when a value crosses a numeric limit or falls outside an allowed range." },
};

function cloneRuleList(value: any): any[] {
  return Array.isArray(value) ? value.map((item) => ({
    ...item,
    series_ids: Array.isArray(item.series_ids) ? [...item.series_ids] : [],
    parameters: {
      ...(item.parameters || {}),
      default: { ...((item.parameters || {}).default || {}) },
      by_series: Object.fromEntries(Object.entries((item.parameters || {}).by_series || {}).map(
        ([key, params]) => [key, { ...(params as Record<string, unknown>) }],
      )),
    },
  })) : [];
}

function numberValue(value: unknown, _fallback: number): number | "" {
  if (value === "" || value === null || value === undefined) return "";
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed : "";
}

export function RulesConfigPage() {
  const [rules, setRules] = useState<any[]>([]);
  const [revision, setRevision] = useState("");
  const [series, setSeries] = useState<SeriesItem[]>([]);
  const [selectedRuleId, setSelectedRuleId] = useState("live.change_pct_from_previous");
  const [selectedSeriesId, setSelectedSeriesId] = useState("");
  const [seriesSearch, setSeriesSearch] = useState("");
  const [scope, setScope] = useState<"default" | "series">("default");
  const [error, setError] = useState<string | null>(null);
  const [info, setInfo] = useState<string | null>(null);
  const [dirty, setDirty] = useState(false);
  const [saving, setSaving] = useState(false);
  const [loading, setLoading] = useState(true);
  const [freshnessConfig, setFreshnessConfig] = useState<Record<string, any>>({});
  const [collectorRevision, setCollectorRevision] = useState("");
  const [freshnessDirty, setFreshnessDirty] = useState(false);
  const [freshnessDirtySeriesIds, setFreshnessDirtySeriesIds] = useState<string[]>([]);
  const [freshnessSaving, setFreshnessSaving] = useState(false);
  const dirtyRef = useRef(false);
  const loadSequence = useRef(0);
  const pollInFlight = useRef(false);

  const load = useCallback(async (force = false) => {
    const requestId = ++loadSequence.current;
    try {
      const [configData, seriesData, collectorData] = await Promise.all([fetchRulesConfig(), fetchSeriesList(), fetchCollectorConfig()]);
      if (requestId !== loadSequence.current || (!force && dirtyRef.current)) return;
      setRules(cloneRuleList(configData.rules?.rules || configData.rules || []));
      setRevision(configData.revision || "");
      const aliases = Array.isArray(configData.series_id_aliases) ? configData.series_id_aliases : [];
      const items = Array.isArray(seriesData.items) ? seriesData.items as SeriesItem[] : [];
      setSeries(items);
      setCollectorRevision(collectorData.revision || "");
      setFreshnessConfig(Object.fromEntries((collectorData.items || []).map((item: any) => [item.series_id, {
        warn_after_seconds: item.warn_after_seconds ?? 420,
        warn_after_cycles: item.warn_after_cycles ?? 4,
        error_after_seconds: item.error_after_seconds ?? 600,
        error_after_cycles: item.error_after_cycles ?? 5,
        expected_lag_seconds: item.expected_lag_seconds ?? 300,
        source_interval_seconds: item.source_interval_seconds ?? 120,
      }])));
      setFreshnessDirty(false);
      setFreshnessDirtySeriesIds([]);
      setSelectedSeriesId((current) => current && items.some((item) => item.series_id === current && item.enabled !== false)
        ? current : (items.find((item) => item.enabled !== false)?.series_id || ""));
      dirtyRef.current = aliases.length > 0;
      setDirty(aliases.length > 0);
      setError(null);
      setInfo(aliases.length ? `Repaired ${aliases.length} outdated Series ID reference(s). Save changes to persist the canonical IDs.` : null);
    } catch (reason) {
      if (requestId === loadSequence.current) setError(errorMessage(reason));
    } finally {
      if (requestId === loadSequence.current) setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load(true);
    return () => { loadSequence.current += 1; };
  }, [load]);

  useEffect(() => {
    if (selectedRuleId === "live.value_threshold") setScope("series");
  }, [selectedRuleId]);

  useEffect(() => {
    const timer = window.setInterval(() => {
      if (dirtyRef.current || pollInFlight.current) return;
      pollInFlight.current = true;
      void (async () => {
        try {
          const latest = await fetchRulesConfig();
          if (!dirtyRef.current && latest.revision && latest.revision !== revision) await load();
        } catch {
          // Keep the current editor state during transient API failures.
        } finally {
          pollInFlight.current = false;
        }
      })();
    }, 15000);
    return () => window.clearInterval(timer);
  }, [dirty, revision, load]);

  const selectedRule = rules.find((rule) => rule.rule_id === selectedRuleId) || rules[0] || null;
  const paramsRoot = selectedRule?.parameters || {};
  const defaultParams = paramsRoot.default || {};
  const overrideParams = (paramsRoot.by_series || {})[selectedSeriesId] || {};
  const effective = scope === "series" ? { ...defaultParams, ...overrideParams } : defaultParams;
  const selectedSeries = series.find((item) => item.series_id === selectedSeriesId) || null;
  const meta = selectedRule ? RULE_META[selectedRule.rule_id] : null;
  const filteredSeries = series.filter((item) => {
    if (item.enabled === false) return false;
    const q = seriesSearch.trim().toLocaleLowerCase();
    return !q || [
      item.series_id, item.display_name, item.panel_title, item.axis_name,
      item.source_axis_alias, item.itemid, item.dashboard_source,
    ].some((value) => String(value || "").toLocaleLowerCase().includes(q));
  });
  const visibleSeriesOptions = filteredSeries.slice(0, 8);
  const overrideExists = Boolean(selectedSeriesId && Object.prototype.hasOwnProperty.call(paramsRoot.by_series || {}, selectedSeriesId));

  const selectedFreshness = freshnessConfig[selectedSeriesId] || {
    warn_after_seconds: 420, warn_after_cycles: 4,
    error_after_seconds: 600, error_after_cycles: 5,
    expected_lag_seconds: 300, source_interval_seconds: 120,
  };

  function updateFreshness(key: string, raw: string) {
    const parsed = raw === "" ? "" : Number(raw);
    setFreshnessConfig((current) => ({
      ...current,
      [selectedSeriesId]: { ...selectedFreshness, [key]: parsed },
    }));
    setFreshnessDirty(true);
    setFreshnessDirtySeriesIds((current) => current.includes(selectedSeriesId) ? current : [...current, selectedSeriesId]);
    setError(null);
    setInfo(null);
  }

  async function saveFreshness() {
    if (!freshnessDirtySeriesIds.length || freshnessSaving) return;
    let changes: Array<{
      series_id: string;
      warn_after_seconds: number;
      warn_after_cycles: number;
      error_after_seconds: number;
      error_after_cycles: number;
    }>;
    try {
      changes = freshnessDirtySeriesIds.map((seriesId) => {
      const values = freshnessConfig[seriesId] || {};
      const numbers = ["warn_after_seconds", "warn_after_cycles", "error_after_seconds", "error_after_cycles"].map((key) => Number(values[key]));
      if (numbers.some((value) => !Number.isInteger(value) || value < 1 || value > 100000)) {
        throw new Error("Invalid freshness threshold for " + seriesId + ". Use whole numbers between 1 and 100000.");
      }
      const interval = Number(values.source_interval_seconds || 120);
      const warnEffective = Math.max(Number(values.warn_after_seconds), Number(values.warn_after_cycles) * interval);
      const errorEffective = Math.max(Number(values.error_after_seconds), Number(values.error_after_cycles) * interval);
      if (warnEffective < Number(values.expected_lag_seconds || 0) || errorEffective <= warnEffective) {
        throw new Error("Critical error must exceed warning and warning cannot precede expected source lag for " + seriesId + ".");
      }
      return {
        series_id: seriesId,
        warn_after_seconds: Number(values.warn_after_seconds),
        warn_after_cycles: Number(values.warn_after_cycles),
        error_after_seconds: Number(values.error_after_seconds),
        error_after_cycles: Number(values.error_after_cycles),
      };
      });
    } catch (reason) {
      setError(errorMessage(reason));
      return;
    }
    setFreshnessSaving(true);
    try {
      const result = await postCollectorConfig(collectorRevision, changes);
      setCollectorRevision(result.revision || collectorRevision);
      setFreshnessDirty(false);
      setFreshnessDirtySeriesIds([]);
      setInfo("Availability policies saved for " + changes.length + " Series. Restart Live Collector and Core Engine to apply the new thresholds to running processes.");
    } catch (reason: any) {
      if (reason instanceof Error && !("status" in reason)) {
        setError(reason.message);
      } else if (reason?.status === 409) {
        setError("Collector Registry changed elsewhere. Reload the latest configuration before saving again.");
        try {
          const latest = await fetchCollectorConfig();
          setCollectorRevision(latest.revision || "");
          setFreshnessConfig(Object.fromEntries((latest.items || []).map((item: any) => [item.series_id, {
            warn_after_seconds: item.warn_after_seconds ?? 420,
            warn_after_cycles: item.warn_after_cycles ?? 4,
            error_after_seconds: item.error_after_seconds ?? 600,
            error_after_cycles: item.error_after_cycles ?? 5,
            expected_lag_seconds: item.expected_lag_seconds ?? 300,
            source_interval_seconds: item.source_interval_seconds ?? 120,
          }])));
          setFreshnessDirty(false);
          setFreshnessDirtySeriesIds([]);
        } catch { /* Preserve the revision conflict message. */ }
      } else setError(errorMessage(reason));
    } finally {
      setFreshnessSaving(false);
    }
  }

  function markDirty(nextRules: any[]) {
    dirtyRef.current = true;
    setRules(nextRules);
    setDirty(true);
    setInfo(null);
    setError(null);
  }

  function updateParameter(key: string, value: unknown) {
    if (!selectedRule || (scope === "series" && !selectedSeriesId)) return;
    markDirty(rules.map((rule) => {
      if (rule.rule_id !== selectedRule.rule_id) return rule;
      const parameters = { ...(rule.parameters || {}) };
      if (scope === "default") parameters.default = { ...(parameters.default || {}), [key]: value };
      else {
        if (!selectedSeriesId) return rule;
        const bySeries = { ...(parameters.by_series || {}) };
        bySeries[selectedSeriesId] = { ...(bySeries[selectedSeriesId] || {}), [key]: value };
        parameters.by_series = bySeries;
      }
      // Absolute thresholds are intentionally enabled only by explicit per-series thresholds.
      const next = { ...rule, parameters };
      if (rule.rule_id === "live.value_threshold" && scope === "series" && key === "enabled") {
        next.enabled = Boolean(value) || Object.values(parameters.by_series || {}).some((entry: any) => entry?.enabled === true);
      }
      return next;
    }));
  }

  function updateRuleEnabled(enabled: boolean) {
    if (!selectedRule) return;
    markDirty(rules.map((rule) => rule.rule_id === selectedRule.rule_id
      ? { ...rule, enabled, parameters: { ...(rule.parameters || {}), default: { ...(rule.parameters?.default || {}), enabled } } }
      : rule));
  }

  function clearOverride() {
    if (!selectedRule || !selectedSeriesId) return;
    markDirty(rules.map((rule) => {
      if (rule.rule_id !== selectedRule.rule_id) return rule;
      const bySeries = { ...(rule.parameters?.by_series || {}) };
      delete bySeries[selectedSeriesId];
      const next = { ...rule, parameters: { ...(rule.parameters || {}), by_series: bySeries } };
      if (rule.rule_id === "live.value_threshold") {
        next.enabled = Object.values(bySeries).some((entry: any) => entry?.enabled === true);
      }
      return next;
    }));
  }

  function incompleteNumericField(): string | null {
    const numericKeys = new Set([
      "high_pct", "low_pct", "max_comparison_gap_slots",
      "zero_epsilon", "threshold", "low", "high",
    ]);
    for (const rule of rules) {
      const buckets = [
        { label: "default", values: rule.parameters?.default || {} },
        ...Object.entries(rule.parameters?.by_series || {}).map(([seriesId, values]) => ({
          label: String(seriesId), values: values as Record<string, unknown>,
        })),
      ];
      for (const bucket of buckets) {
        for (const key of numericKeys) {
          if (Object.prototype.hasOwnProperty.call(bucket.values, key) && bucket.values[key] === "") {
            return `${rule.rule_id} · ${bucket.label} · ${key}`;
          }
        }
      }
    }
    return null;
  }

  async function save() {
    if (saving || !dirtyRef.current) return;
    const incomplete = incompleteNumericField();
    if (incomplete) {
      setError(`Complete the empty numeric field before saving: ${incomplete}`);
      return;
    }
    setSaving(true);
    setError(null);
    try {
      const data = await postRulesConfig(rules, revision);
      setRules(cloneRuleList(data.rules?.rules || data.rules || rules));
      setRevision(data.revision || revision);
      dirtyRef.current = false;
      setDirty(false);
      setInfo("Rules saved. The Core engine will reload the updated rule configuration automatically.");
    } catch (reason: any) {
      if (reason?.status === 409) {
        dirtyRef.current = false;
        await load(true);
        setError("The configuration changed elsewhere. The latest revision has been loaded; your unsaved edits were not applied.");
      } else setError(errorMessage(reason));
    } finally {
      setSaving(false);
    }
  }

  if (loading && rules.length === 0) return <Panel title="Rule Management Studio"><div className="rule-loading">Loading rules and series…</div></Panel>;

  return (
    <div className="rule-studio" dir="ltr" lang="en">
      <header className="rule-studio-hero">
        <div className="rule-hero-copy">
          <div className="rule-eyebrow"><span className="rule-live-dot" /> DETECTION CONTROL CENTER</div>
          <h2>Rule Management Studio</h2>
          <p>Configure detection thresholds, sensitivity and alert policies across registered signals.</p>
          <div className="rule-hero-foot"><span>Revision <strong>{revision ? revision.slice(0, 12) : "—"}</strong></span><span>{series.filter((item) => item.enabled !== false).length} active registry series</span></div>
        </div>
        <div className="rule-hero-actions">
          <span className={"rule-save-state " + (dirty ? "is-dirty" : "is-clean")}><i />{dirty ? "Unsaved changes" : "Synced with Core"}</span>
          <button type="button" className="rule-secondary-btn" onClick={() => void load(true)} disabled={saving}>Reload</button>
          <button type="button" className="rule-primary-btn" onClick={() => void save()} disabled={saving || !dirty}>{saving ? "Saving…" : "Save changes"}</button>
        </div>
      </header>

      {error && <div className="rule-alert rule-alert-error" role="alert">{error}</div>}
      {info && <div className="rule-alert rule-alert-success" role="status">{info}</div>}

      <section className="rule-overview">
        <div className="rule-overview-card"><span>Defined rules</span><strong>{rules.length}</strong><small>CANONICAL RULES</small></div>
        <div className="rule-overview-card"><span>Enabled rules</span><strong>{rules.filter((r) => r.enabled).length}<em> / {rules.length}</em></strong><small>GLOBAL SWITCHES</small></div>
        <div className="rule-overview-card"><span>Configurable series</span><strong>{series.length}</strong><small>COLLECTOR REGISTRY</small></div>
        <div className="rule-overview-card"><span>Series overrides</span><strong>{rules.reduce((n, r) => n + Object.keys(r.parameters?.by_series || {}).length, 0)}</strong><small>PER-SERIES PARAMETERS</small></div>
      </section>

      <div className="rule-studio-layout">
        <aside className="rule-sidebar">
          <div className="rule-sidebar-heading"><span>DETECTION RULES</span><small>{rules.length} RULES</small></div>
          {rules.map((rule) => {
            const itemMeta = RULE_META[rule.rule_id];
            const active = selectedRule?.rule_id === rule.rule_id;
            return <button type="button" key={rule.rule_id} className={"rule-nav-card " + (active ? "selected" : "")} onClick={() => setSelectedRuleId(rule.rule_id)}>
              <span className={"rule-nav-icon " + (rule.enabled ? "enabled" : "disabled")}>{rule.rule_id.includes("baseline") ? "B" : rule.rule_id.includes("value") ? "V" : "%"}</span>
              <span className="rule-nav-copy"><strong>{itemMeta?.title || rule.name || rule.rule_id}</strong><small>{itemMeta?.subtitle || rule.rule_id}</small></span>
              <span className={"rule-status-pill " + (rule.enabled ? "on" : "off")}>{rule.enabled ? "ON" : "OFF"}</span>
            </button>;
          })}
          <div className="rule-sidebar-note"><strong>How rule scope works</strong><p>Default values apply to every series. A series override affects only the selected signal.</p></div>
        </aside>

        <main className="rule-editor">
          {selectedRule && meta ? <>
            <div className="rule-editor-heading">
              <div><div className="rule-section-kicker">RULE CONFIGURATION / {selectedRule.rule_id}</div><h3>{meta.title}</h3><p>{meta.description}</p></div>
              <label className={"rule-switch " + (selectedRule.enabled ? "checked" : "")}>
                <input type="checkbox" checked={Boolean(selectedRule.enabled)} disabled={selectedRule.rule_id === "live.value_threshold"} onChange={(event) => updateRuleEnabled(event.target.checked)} />
                <span className="rule-switch-track" /><span className="rule-switch-label">{selectedRule.rule_id === "live.value_threshold" ? "Enabled per series" : selectedRule.enabled ? "Rule enabled" : "Rule disabled"}</span>
              </label>
            </div>

            <div className="rule-scope-bar">
              <div className="rule-scope-tabs">
                <button type="button" className={scope === "default" ? "active" : ""} disabled={selectedRule.rule_id === "live.value_threshold"} onClick={() => setScope("default")}>Global defaults <small>GLOBAL</small></button>
                <button type="button" className={scope === "series" ? "active" : ""} onClick={() => setScope("series")}>Per-series override <small>OVERRIDE</small></button>
              </div>
              {scope === "series" && <div className="rule-series-picker rule-series-picker-enhanced">
                <input aria-label="Search series" value={seriesSearch} onChange={(event) => setSeriesSearch(event.target.value)} placeholder="Search series ID, panel, axis, Grafana alias or Item ID…" />
                <div className="rule-series-results" role="listbox" aria-label="Matching series">
                  {visibleSeriesOptions.map((item) => <button type="button" role="option" aria-selected={selectedSeriesId === item.series_id} key={item.series_id} className={selectedSeriesId === item.series_id ? "selected" : ""} onClick={() => setSelectedSeriesId(item.series_id)}>
                    <span className="rule-series-result-main"><strong>{item.series_id}</strong><small>{item.display_name || item.panel_title || "Registered signal"}{item.axis_name ? " · " + item.axis_name : ""}{item.source_axis_alias && item.source_axis_alias !== item.axis_name ? " · Grafana alias: " + item.source_axis_alias : ""}{item.itemid ? " · Item " + item.itemid : ""}</small></span>
                  </button>)}
                  {filteredSeries.length === 0 && <div className="rule-series-no-results">No registered series match this search.</div>}
                  {filteredSeries.length > visibleSeriesOptions.length && <div className="rule-series-more">Showing first {visibleSeriesOptions.length} of {filteredSeries.length} matches. Refine your search to narrow the list.</div>}
                </div>
              </div>}
              {scope === "series" && <small className="rule-series-meta">
                {filteredSeries.length} matching series · {series.filter((item) => item.enabled !== false).length} enabled · Series ID is the canonical key
              </small>}
            </div>

            {scope === "series" && <div className="rule-override-banner">
              <span><strong>{selectedSeriesId || "No series selected"}</strong><small>{selectedSeries?.display_name || selectedSeries?.panel_title || "Choose a registered series from the search results"}{selectedSeries?.axis_name ? " · " + selectedSeries.axis_name : ""}</small></span>
              <span className={overrideExists ? "override-defined" : "override-inherited"}>{overrideExists ? "Override configured" : "Using inherited defaults"}</span>
              {overrideExists && <button type="button" onClick={clearOverride}>Remove override</button>}
            </div>}

            <div className="rule-parameter-panel">
              <div className="rule-parameter-heading"><div><strong>{scope === "default" ? "Rule defaults" : "Selected series values"}</strong><small>{scope === "default" ? "Applied to all series unless overridden" : "Applied only to the selected series"}</small></div>
                <label className="rule-inline-toggle"><input type="checkbox" checked={effective.enabled !== false} onChange={(event) => updateParameter("enabled", event.target.checked)} /><span>{effective.enabled !== false ? "Enabled" : "Disabled"}</span></label>
              </div>

              {selectedRule.rule_id === "live.change_pct_from_previous" && <>
                <div className="rule-field-grid">
                  <label className="rule-field"><span>Increase threshold <b>HIGH</b></span><div className="rule-number-wrap"><input type="number" min="0" max="1000000" step="0.1" value={effective.high_pct ?? 20} onChange={(event) => updateParameter("high_pct", numberValue(event.target.value, 20))} /><i>%</i></div><small>Trigger when the increase exceeds this percentage.</small></label>
                  <label className="rule-field"><span>Decrease threshold <b>LOW</b></span><div className="rule-number-wrap"><input type="number" min="-1000000" max="0" step="0.1" value={effective.low_pct ?? -20} onChange={(event) => updateParameter("low_pct", numberValue(event.target.value, -20))} /><i>%</i></div><small>Trigger when the decrease exceeds this percentage.</small></label>
                  <label className="rule-field"><span>Maximum comparison gap</span><div className="rule-number-wrap"><input type="number" min="0.1" max="100" step="0.1" value={effective.max_comparison_gap_slots ?? 1} onChange={(event) => updateParameter("max_comparison_gap_slots", numberValue(event.target.value, 1))} /><i>slot</i></div><small>Maximum allowed distance between samples used for comparison.</small></label>
                  <label className="rule-field"><span>Near-zero tolerance</span><div className="rule-number-wrap"><input type="number" min="0.000000000001" step="any" value={effective.zero_epsilon ?? 1e-12} onChange={(event) => updateParameter("zero_epsilon", numberValue(event.target.value, 1e-12))} /><i>ε</i></div><small>Prevents unstable percentage calculations near zero.</small></label>
                </div>
                <label className="rule-check-row"><input type="checkbox" checked={Boolean(effective.alert_zero_transition)} onChange={(event) => updateParameter("alert_zero_transition", event.target.checked)} /><span><strong>Alert on zero transition</strong><small>Report separately when the previous value is near zero and the current value is non-zero.</small></span></label>
              </>}

              {selectedRule.rule_id === "baseline.median_deviation" && <div className="rule-field-grid">
                <label className="rule-field"><span>Positive deviation <b>HIGH</b></span><div className="rule-number-wrap"><input type="number" min="0" max="1000000" step="0.1" value={effective.high_pct ?? 15} onChange={(event) => updateParameter("high_pct", numberValue(event.target.value, 15))} /><i>%</i></div><small>Percentage above the baseline median.</small></label>
                <label className="rule-field"><span>Negative deviation <b>LOW</b></span><div className="rule-number-wrap"><input type="number" min="-1000000" max="0" step="0.1" value={effective.low_pct ?? -20} onChange={(event) => updateParameter("low_pct", numberValue(event.target.value, -20))} /><i>%</i></div><small>Percentage below the baseline median.</small></label>
              </div>}

              {selectedRule.rule_id === "live.value_threshold" && <>
                <div className="rule-field-grid">
                  <label className="rule-field"><span>Comparison operator</span><select value={effective.comparator || "gt"} onChange={(event) => updateParameter("comparator", event.target.value)}><option value="gt">Greater than (&gt;)</option><option value="gte">Greater than or equal to (≥)</option><option value="lt">Less than (&lt;)</option><option value="lte">Less than or equal to (≤)</option><option value="between">Within range (BETWEEN)</option></select><small>Numeric condition applied to this signal.</small></label>
                  {effective.comparator === "between" ? <>
                    <label className="rule-field"><span>Lower bound</span><div className="rule-number-wrap"><input type="number" step="any" value={effective.low ?? 0} onChange={(event) => updateParameter("low", numberValue(event.target.value, 0))} /></div></label>
                    <label className="rule-field"><span>Upper bound</span><div className="rule-number-wrap"><input type="number" step="any" value={effective.high ?? 0} onChange={(event) => updateParameter("high", numberValue(event.target.value, 0))} /></div></label>
                  </> : <label className="rule-field"><span>Threshold value</span><div className="rule-number-wrap"><input type="number" step="any" value={effective.threshold ?? 0} onChange={(event) => updateParameter("threshold", numberValue(event.target.value, 0))} /></div><small>Boundary value used for comparison.</small></label>}
                </div>
                {scope === "default" && <div className="rule-info-note">Absolute thresholds are enabled only when a valid threshold is configured for an individual series. A global switch alone cannot activate this rule.</div>}
              </>}

              <div className="rule-preview"><span>Rule preview</span>
                {selectedRule.rule_id === "live.change_pct_from_previous" && <strong>Increase ≥ {effective.high_pct ?? 20}% <i>or</i> decrease ≤ {effective.low_pct ?? -20}%</strong>}
                {selectedRule.rule_id === "baseline.median_deviation" && <strong>Deviation ≥ +{effective.high_pct ?? 15}% <i>or</i> ≤ {effective.low_pct ?? -20}%</strong>}
                {selectedRule.rule_id === "live.value_threshold" && <strong>{effective.comparator || "gt"} · {effective.comparator === "between" ? String(effective.low ?? "—") + " to " + String(effective.high ?? "—") : String(effective.threshold ?? "—")}</strong>}
              </div>
            </div>

            <section className="freshness-policy-panel">
              <div className="freshness-policy-heading">
                <div><span className="rule-section-kicker">SOURCE AVAILABILITY · PER-SERIES POLICY</span><h4>Missing data escalation</h4><p>Raise a warning or critical alert when this signal stops publishing fresh samples. Seconds and collection cycles are both enforced; the later threshold is used.</p></div>
                <select className="freshness-series-select" value={selectedSeriesId} onChange={(event) => setSelectedSeriesId(event.target.value)} aria-label="Select series for availability policy">
                  {series.filter((item) => item.enabled !== false).map((item) => <option key={item.series_id} value={item.series_id}>{item.series_id} · {item.display_name || item.panel_title || "Signal"}</option>)}
                </select>
              </div>
              <div className="freshness-policy-grid">
                <div className="freshness-threshold-card warning">
                  <div className="freshness-threshold-title"><i /> WARNING <small>EARLY ATTENTION</small></div>
                  <label><span>After seconds</span><input type="number" min="1" step="1" value={selectedFreshness.warn_after_seconds} onChange={(event) => updateFreshness("warn_after_seconds", event.target.value)} /></label>
                  <label><span>After missed cycles</span><input type="number" min="1" step="1" value={selectedFreshness.warn_after_cycles} onChange={(event) => updateFreshness("warn_after_cycles", event.target.value)} /></label>
                  <small>Effective trigger: {Math.max(Number(selectedFreshness.warn_after_seconds || 0), Number(selectedFreshness.warn_after_cycles || 0) * Number(selectedFreshness.source_interval_seconds || 120)).toLocaleString("en-GB")} seconds</small>
                </div>
                <div className="freshness-threshold-card critical">
                  <div className="freshness-threshold-title"><i /> CRITICAL ERROR <small>OPERATIONAL ALARM</small></div>
                  <label><span>After seconds</span><input type="number" min="1" step="1" value={selectedFreshness.error_after_seconds} onChange={(event) => updateFreshness("error_after_seconds", event.target.value)} /></label>
                  <label><span>After missed cycles</span><input type="number" min="1" step="1" value={selectedFreshness.error_after_cycles} onChange={(event) => updateFreshness("error_after_cycles", event.target.value)} /></label>
                  <small>Effective trigger: {Math.max(Number(selectedFreshness.error_after_seconds || 0), Number(selectedFreshness.error_after_cycles || 0) * Number(selectedFreshness.source_interval_seconds || 120)).toLocaleString("en-GB")} seconds</small>
                </div>
              </div>
              <div className="freshness-policy-footer"><span>Expected source lag: <strong>{Number(selectedFreshness.expected_lag_seconds || 0).toLocaleString("en-GB")}s</strong> · polling cycle: <strong>{Number(selectedFreshness.source_interval_seconds || 120)}s</strong></span><button type="button" className="rule-primary-btn" onClick={() => void saveFreshness()} disabled={!freshnessDirty || freshnessSaving || !selectedSeriesId}>{freshnessSaving ? "Saving policy…" : "Save availability policy"}</button></div>
            </section>
            <div className="rule-editor-footer"><div><strong>Rule version {selectedRule.rule_version || 1}</strong><small>{Object.keys(paramsRoot.by_series || {}).length} overrides configured for this rule</small></div><span>Edits remain local to this page until saved.</span></div>
          </> : <div className="rule-empty">No rule configuration is available.</div>}
        </main>
      </div>
      <div className="rule-studio-bottom"><span>CORE ENGINE · CANONICAL RULES</span><span>Atomic save · revision conflict protection · automatic reload</span></div>
    </div>
  );
}

/** D4.1.1 / D4.1.2 Evaluations */
export function EvaluationsPage() {
  const [items, setItems] = useState<any[]>([]);
  const [collectorHealth, setCollectorHealth] = useState<any | null>(null);
  const [collectorHealthError, setCollectorHealthError] = useState<string | null>(null);
  const [seriesCatalog, setSeriesCatalog] = useState<SeriesItem[]>([]);
  const [nextCursor, setNextCursor] = useState<number | null>(null);
  const [seriesId, setSeriesId] = useState("");
  const [result, setResult] = useState("");
  const [selected, setSelected] = useState<any | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const requestSequence = useRef(0);
  const manualPaging = useRef(false);
  const [browsingHistory, setBrowsingHistory] = useState(false);

  useEffect(() => {
    let cancelled = false;
    let inFlight = false;
    const refreshCollectorHealth = async () => {
      if (inFlight) return;
      inFlight = true;
      try {
        const payload = await fetchCollectorStatus();
        if (!cancelled) { setCollectorHealth(payload); setCollectorHealthError(null); }
      } catch (reason) {
        if (!cancelled) setCollectorHealthError(errorMessage(reason));
      } finally { inFlight = false; }
    };
    void refreshCollectorHealth();
    const timer = window.setInterval(() => void refreshCollectorHealth(), 15000);
    return () => { cancelled = true; window.clearInterval(timer); };
  }, []);

  useEffect(() => {
    let cancelled = false;
    void fetchSeriesList().then((data) => {
      if (!cancelled) setSeriesCatalog(Array.isArray(data.items) ? data.items as SeriesItem[] : []);
    }).catch(() => {
      // Evaluation records remain usable by canonical Series ID if the registry lookup is unavailable.
    });
    return () => { cancelled = true; };
  }, []);

  const seriesById = useMemo(
    () => new Map<string, SeriesItem>(seriesCatalog.map((item): [string, SeriesItem] => [item.series_id, item])),
    [seriesCatalog],
  );
  const seriesQuery = seriesId.trim().toLocaleLowerCase();
  const exactSeriesMatches = seriesQuery ? seriesCatalog.filter((item) =>
    [item.series_id, item.display_name, item.panel_title, item.axis_name, item.source_axis_alias, item.itemid]
      .some((value) => String(value || "").toLocaleLowerCase() === seriesQuery),
  ) : [];
  const exactSeriesIdMatch = seriesCatalog.some((item) => item.series_id.toLocaleLowerCase() === seriesQuery);
  const ambiguousSeriesName = exactSeriesMatches.length > 1 && !exactSeriesIdMatch;
  const resolvedSeriesId = exactSeriesMatches.length === 1 ? exactSeriesMatches[0].series_id : seriesId.trim();

  const load = useCallback(async (pageCursor?: number, append = false) => {
    const requestId = ++requestSequence.current;
    setLoading(true);
    if (ambiguousSeriesName) {
      setItems([]);
      setError("This name matches multiple registered series. Use the canonical Series ID to select one.");
      setLoading(false);
      return;
    }
    try {
      const data = await fetchEvaluations({
        series_id: resolvedSeriesId || undefined,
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
  }, [resolvedSeriesId, result, ambiguousSeriesName]);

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
      <section className="evaluation-health-panel" aria-label="Live collector source health">
        <div className="evaluation-health-heading">
          <div><strong>Live source health</strong><small>Collector freshness warnings and errors · auto-refresh every 8 seconds</small></div>
          <span className="evaluation-health-counts">
            <b className="evaluation-health-error">{(collectorHealth?.series || []).filter((row: any) => row.enabled && row.status === "error").length} errors</b>
            <b className="evaluation-health-warning">{(collectorHealth?.series || []).filter((row: any) => row.enabled && row.status === "delayed").length} warnings</b>
          </span>
        </div>
        {collectorHealthError && <p role="alert" className="evaluation-health-load-error">Collector health unavailable: {collectorHealthError}</p>}
        {(() => {
          const issues = (collectorHealth?.series || []).filter((row: any) =>
            row.enabled && ["error", "delayed", "future", "never_seen", "unknown"].includes(String(row.status || "").toLowerCase()),
          );
          return issues.length ? (
            <div className="evaluation-health-table-wrap">
              <table className="evaluation-health-table">
                <thead><tr><th>Series</th><th>State</th><th>Source age</th><th>Warning at</th><th>Error at</th><th>Last sample (Iran)</th><th>Details</th></tr></thead>
                <tbody>{issues.map((row: any) => {
                  const isError = ["error", "future", "unknown"].includes(String(row.status));
                  return <tr key={row.series_id}>
                    <td><strong>{row.series_id}</strong></td>
                    <td><span className={isError ? "evaluation-health-pill is-error" : "evaluation-health-pill is-warning"}>{isError ? "ERROR" : "WARNING"} · {row.status}</span></td>
                    <td>{row.age_seconds == null ? "—" : Number(row.age_seconds).toLocaleString("en-GB", { maximumFractionDigits: 1 }) + " s"}</td>
                    <td>{row.warn_age_seconds == null ? "—" : row.warn_age_seconds + " s"}</td>
                    <td>{row.error_age_seconds == null ? "—" : row.error_age_seconds + " s"}</td>
                    <td>{row.last_point_iran || "No sample recorded"}</td>
                    <td>{row.error || (row.status === "error" ? "Source age exceeded the configured error threshold." : row.status === "delayed" ? "Source age exceeded the warning threshold." : row.status === "never_seen" ? "No source sample has ever been stored." : row.status === "future" ? "Source timestamp is ahead of the local clock." : "Collector could not determine source health.")}</td>
                  </tr>;
                })}</tbody>
              </table>
            </div>
          ) : <p className="evaluation-health-empty">No active source freshness warnings or errors.</p>;
        })()}
      </section>
      <div style={{ display: "flex", gap: 8, marginBottom: 12, flexWrap: "wrap" }}>
        <input placeholder="Series ID or exact registered series name" aria-label="Filter evaluations by Series ID or exact series name" value={seriesId} onChange={(event) => setSeriesId(event.target.value)} />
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
                  <td>{item.evaluation_id}</td><td><strong>{seriesById.get(item.series_id)?.display_name || item.series_id}</strong><br /><small>{item.series_id}</small></td><td>{item.rule_id}</td><td>{item.result}</td>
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
  const [lastUpdatedAt, setLastUpdatedAt] = useState<number | null>(null);
  const loadInFlight = useRef(false);

  const load = useCallback(async () => {
    if (loadInFlight.current) return;
    loadInFlight.current = true;
    try {
      setData(await fetchMonitorStatus());
      setLastUpdatedAt(Date.now());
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
  const totalPendingBusRows = data && rows.every((item: any) => item.pending_bus_rows != null)
    ? rows.reduce(
        (total: number, item: any) => total + Number(item.pending_bus_rows),
        0,
      )
    : null;

  return (
    <Panel title="Core engine health">
      <Err error={error} />
      <p className="dcn-source-note" aria-live="polite">
        {lastUpdatedAt ? "Last successful health snapshot · " + formatIranDateTime(new Date(lastUpdatedAt)) : "Waiting for the first Core health snapshot…"}
        {error && data ? " · Displaying the previous successful snapshot" : ""}
      </p>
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
          <strong>{totalPendingBusRows == null ? "—" : totalPendingBusRows.toLocaleString("en-GB")}</strong>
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
        <p style={{ margin: 0, fontSize: 11 }}>
          {data ? "No quarantined points are currently recorded in the visible ledger window." : "Waiting for the first Core health snapshot…"}
        </p>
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
            {rows.length ? rows.map((row: any) => (
              <tr key={row.series_id}>
                <td>{row.display_name || row.series_id}</td>
                <td>{row.state}</td>
                <td>{row.missed_slots ?? "—"}</td>
                <td>{row.pending_bus_rows != null ? Number(row.pending_bus_rows).toLocaleString("en-GB") : "—"}</td>
                <td>{row.raw_age_seconds != null ? Number(row.raw_age_seconds).toFixed(1) : "—"}</td>
                <td>{row.effective_age_seconds != null ? Number(row.effective_age_seconds).toFixed(1) : "—"}</td>
              </tr>
            )) : (
              <tr><td colSpan={6} style={{ textAlign: "center", color: "var(--muted)" }}>
                {data ? "No enabled series health records are available." : "Waiting for the first Core health snapshot…"}
              </td></tr>
            )}
          </tbody>
        </table>
      </div>
    </Panel>
  );
}
