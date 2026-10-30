import { useCallback, useEffect, useMemo, useState } from "react";
import {
  AlertTriangle,
  CheckCircle2,
  RefreshCw,
  Save,
  Settings2,
  Shield,
  SlidersHorizontal,
} from "lucide-react";
import { errorMessage, fetchJson, isAbortError } from "./api/client";
import "./CoreConfigPage.css";

type JsonMap = Record<string, unknown>;

interface CoreConfigResponse {
  ok?: boolean;
  error?: string;
  path?: string;
  version?: string;
  description?: string;
  baseline_detect?: { enabled?: boolean; note?: string };
  defaults?: { detectors?: JsonMap; alert_policy?: JsonMap };
  ops_monitor?: {
    enabled?: boolean;
    expected_lag_seconds?: number;
    point_change?: JsonMap;
    missing_data?: JsonMap;
    flatline?: JsonMap;
    note?: string;
  };
  series?: Record<string, JsonMap>;
  series_overrides?: Record<string, JsonMap>;
  baseline?: {
    root?: string;
    panel_map?: Record<string, string>;
    path?: string;
  };
  note_reload?: string;
}

function num(v: unknown, fb = 0): number {
  const n = typeof v === "number" ? v : Number(v);
  return Number.isFinite(n) ? n : fb;
}

function bool(v: unknown, fb = false): boolean {
  return typeof v === "boolean" ? v : fb;
}

export default function CoreConfigPage() {
  const [data, setData] = useState<CoreConfigResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [info, setInfo] = useState<string | null>(null);
  const [filter, setFilter] = useState("");
  const [tab, setTab] = useState<"ops" | "baseline" | "series">("ops");

  const [opsEnabled, setOpsEnabled] = useState(true);
  const [expectedLag, setExpectedLag] = useState(360);
  const [pcHigh, setPcHigh] = useState(20);
  const [pcLow, setPcLow] = useState(-20);
  const [pcCrit, setPcCrit] = useState(30);
  const [pcWarnHits, setPcWarnHits] = useState(1);
  const [pcCritHits, setPcCritHits] = useState(2);
  const [pcResolveOk, setPcResolveOk] = useState(1);
  const [missWarn, setMissWarn] = useState(2);
  const [missCrit, setMissCrit] = useState(2);
  const [blDetectEnabled, setBlDetectEnabled] = useState(true);
  const [defHigh, setDefHigh] = useState(15);
  const [defLow, setDefLow] = useState(-20);
  const [defZ, setDefZ] = useState(2.5);
  const [minAgree, setMinAgree] = useState(2);
  const [seriesDraft, setSeriesDraft] = useState<Record<string, JsonMap>>({});
  const [overridesDraft, setOverridesDraft] = useState<Record<string, JsonMap>>({});

  const applyResponse = useCallback((payload: CoreConfigResponse) => {
    setData(payload);
    const ops = payload.ops_monitor || {};
    const pc = (ops.point_change || {}) as JsonMap;
    const md = (ops.missing_data || {}) as JsonMap;
    setOpsEnabled(bool(ops.enabled, true));
    setExpectedLag(num(ops.expected_lag_seconds, 360));
    setPcHigh(num(pc.high_pct, 20));
    setPcLow(num(pc.low_pct, -20));
    setPcCrit(num(pc.critical_pct, num(pc.high_pct, 20)));
    setPcWarnHits(num(pc.warn_after_hits, 1));
    setPcCritHits(num(pc.critical_after_hits, 2));
    setPcResolveOk(num(pc.resolve_after_ok_hits, 1));
    setMissWarn(num(md.warn_after_missed_slots, 2));
    setMissCrit(num(md.critical_after_missed_slots, 2));
    setBlDetectEnabled(bool(payload.baseline_detect?.enabled, true));
    const det = (payload.defaults?.detectors || {}) as JsonMap;
    const l1 = (det.l1_pct || {}) as JsonMap;
    const l2 = (det.l2_robust_z || {}) as JsonMap;
    const pol = (payload.defaults?.alert_policy || {}) as JsonMap;
    setDefHigh(num(l1.high_pct, 15));
    setDefLow(num(l1.low_pct, -20));
    setDefZ(num(l2.z_threshold, 2.5));
    setMinAgree(num(pol.min_methods_agree, 2));
    setSeriesDraft(payload.series || {});
    setOverridesDraft(payload.series_overrides || {});
  }, []);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const payload = await fetchJson<CoreConfigResponse>("/api/core/config");
      if (payload.ok === false) {
        setError(payload.error || "Failed to load core config");
        setData(payload);
      } else {
        applyResponse(payload);
      }
    } catch (exc) {
      if (!isAbortError(exc)) setError(errorMessage(exc));
    } finally {
      setLoading(false);
    }
  }, [applyResponse]);

  useEffect(() => {
    void load();
  }, [load]);

  const seriesIds = useMemo(() => {
    const ids = new Set<string>([
      ...Object.keys(seriesDraft || {}),
      ...Object.keys(overridesDraft || {}),
      ...Object.keys(data?.baseline?.panel_map || {}),
    ]);
    return Array.from(ids).sort((a, b) => a.localeCompare(b));
  }, [seriesDraft, overridesDraft, data?.baseline?.panel_map]);

  const filteredIds = useMemo(() => {
    const q = filter.trim().toLowerCase();
    if (!q) return seriesIds;
    return seriesIds.filter((id) => id.toLowerCase().includes(q));
  }, [filter, seriesIds]);

  const save = async () => {
    setSaving(true);
    setError(null);
    setInfo(null);
    try {
      const defaults = {
        detectors: {
          l1_pct: { enabled: true, high_pct: defHigh, low_pct: defLow },
          l2_robust_z: { enabled: true, z_threshold: defZ, mad_scale: 1.4826 },
          l3_quantile: { enabled: true },
        },
        alert_policy: {
          enabled: true,
          min_methods_agree: minAgree,
          cooldown_slots: 0,
          severities: { critical_when: "all_agree", warning_when: "min_agree" },
        },
      };
      const ops_monitor = {
        ...(data?.ops_monitor || {}),
        enabled: opsEnabled,
        expected_lag_seconds: expectedLag,
        point_change: {
          ...((data?.ops_monitor?.point_change as JsonMap) || {}),
          enabled: true,
          high_pct: pcHigh,
          low_pct: pcLow,
          critical_pct: pcCrit,
          warn_after_hits: pcWarnHits,
          critical_after_hits: pcCritHits,
          resolve_after_ok_hits: pcResolveOk,
        },
        missing_data: {
          ...((data?.ops_monitor?.missing_data as JsonMap) || {}),
          enabled: true,
          warn_after_missed_slots: missWarn,
          critical_after_missed_slots: missCrit,
        },
        series_overrides: overridesDraft,
      };
      const res = await fetch("/api/core/config", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          ops_monitor,
          series_overrides: overridesDraft,
          defaults,
          series: seriesDraft,
          baseline_detect: { ...(data?.baseline_detect || {}), enabled: blDetectEnabled },
        }),
      });
      const json = (await res.json()) as {
        ok?: boolean;
        error?: string;
        backup?: string;
        note_reload?: string;
      };
      if (!res.ok || json.ok === false) {
        throw new Error(json.error || "HTTP " + String(res.status));
      }
      const backupNote = json.backup ? " · backup " + json.backup : "";
      const reloadNote = "If Core is running, thresholds apply on the next poll cycle (hot-reload).";
      setInfo("Saved config/core.json" + backupNote + ". " + reloadNote);
      await load();
    } catch (exc) {
      setError(errorMessage(exc));
    } finally {
      setSaving(false);
    }
  };

  const updateSeriesDetector = (
    sid: string,
    path: "high_pct" | "low_pct" | "z_threshold" | "enabled",
    value: number | boolean,
  ) => {
    setSeriesDraft((prev) => {
      const row = { ...(prev[sid] || { enabled: true }) };
      const detectors = { ...((row.detectors as JsonMap) || {}) };
      if (path === "enabled") {
        row.enabled = value as boolean;
      } else if (path === "z_threshold") {
        detectors.l2_robust_z = {
          ...((detectors.l2_robust_z as JsonMap) || { enabled: true }),
          z_threshold: value as number,
        };
        row.detectors = detectors;
      } else {
        detectors.l1_pct = {
          ...((detectors.l1_pct as JsonMap) || { enabled: true }),
          [path]: value as number,
        };
        row.detectors = detectors;
      }
      return { ...prev, [sid]: row };
    });
  };

  const updateSeriesPolicy = (
    sid: string,
    field: "warn_after_hits" | "critical_after_hits" | "resolve_after_ok_hits",
    value: number,
  ) => {
    setSeriesDraft((prev) => {
      const row = { ...(prev[sid] || { enabled: true }) };
      const ap = { ...((row.alert_policy as JsonMap) || {}) };
      ap[field] = value;
      row.alert_policy = ap;
      return { ...prev, [sid]: row };
    });
  };

  const updateDetectorEnabled = (
    sid: string,
    detector: "l3_quantile" | "l4_iqr",
    enabled: boolean,
  ) => {
    setSeriesDraft((prev) => {
      const row = { ...(prev[sid] || { enabled: true }) };
      const detectors = { ...((row.detectors as JsonMap) || {}) };
      const d = { ...((detectors[detector] as JsonMap) || {}) };
      d.enabled = enabled;
      detectors[detector] = d;
      row.detectors = detectors;
      return { ...prev, [sid]: row };
    });
  };

  const updateOverridePct = (

    sid: string,
    field: "high_pct" | "low_pct" | "critical_pct",
    value: number,
  ) => {
    setOverridesDraft((prev) => {
      const row = { ...(prev[sid] || {}) };
      row.point_change = { ...((row.point_change as JsonMap) || {}), [field]: value };
      return { ...prev, [sid]: row };
    });
  };

  return (
    <section className="core-config-page">
      <header className="cc-hero">
        <div>
          <div className="cc-kicker">
            <Settings2 size={16} /> CORE CONFIGURATION
          </div>
          <h2>Alert & detection thresholds</h2>
          <p>
            Edit <code>config/core.json</code> — ops spike/missing and multi-panel baseline L1/L2/L3.
            Save writes a disk backup. Running Core hot-reloads thresholds automatically within one poll cycle — no restart needed.
          </p>
        </div>
        <div className="cc-hero-actions">
          <button type="button" className="cc-btn ghost" onClick={() => void load()} disabled={loading || saving}>
            <RefreshCw size={15} /> Reload
          </button>
          <button type="button" className="cc-btn primary" onClick={() => void save()} disabled={loading || saving}>
            <Save size={15} /> {saving ? "Saving…" : "Save config"}
          </button>
        </div>
      </header>

      {error && (
        <div className="cc-banner is-error">
          <AlertTriangle size={16} /> {error}
        </div>
      )}
      {info && (
        <div className="cc-banner is-ok">
          <CheckCircle2 size={16} /> {info}
        </div>
      )}

      <div className="cc-meta">
        <span>File: {data?.path || "config/core.json"}</span>
        <span>Version: {data?.version || "—"}</span>
        <span>Series: {Object.keys(seriesDraft || {}).length}</span>
        <span>Panel map: {Object.keys(data?.baseline?.panel_map || {}).length}</span>
      </div>

      <div className="cc-tabs">
        <button type="button" className={tab === "ops" ? "active" : ""} onClick={() => setTab("ops")}>
          <SlidersHorizontal size={14} /> Ops monitor
        </button>
        <button type="button" className={tab === "baseline" ? "active" : ""} onClick={() => setTab("baseline")}>
          <Shield size={14} /> Baseline defaults
        </button>
        <button type="button" className={tab === "series" ? "active" : ""} onClick={() => setTab("series")}>
          Per-series
        </button>
      </div>

      {loading && !data ? (
        <div className="cc-empty">Loading core configuration…</div>
      ) : tab === "ops" ? (
        <div className="cc-grid">
          <article className="cc-card">
            <h3>Global ops</h3>
            <label className="cc-check">
              <input type="checkbox" checked={opsEnabled} onChange={(e) => setOpsEnabled(e.target.checked)} />
              Ops monitor enabled
            </label>
            <label className="cc-field">
              <span>Expected source lag (seconds)</span>
              <input type="number" value={expectedLag} onChange={(e) => setExpectedLag(Number(e.target.value))} />
            </label>
            <p className="cc-hint">Subtracted from raw age before missed-slot counting (Grafana lag budget).</p>
          </article>
          <article className="cc-card">
            <h3>Point-change (spike)</h3>
            <div className="cc-row2">
              <label className="cc-field">
                <span>High % (+)</span>
                <input type="number" value={pcHigh} onChange={(e) => setPcHigh(Number(e.target.value))} />
              </label>
              <label className="cc-field">
                <span>Low % (−)</span>
                <input type="number" value={pcLow} onChange={(e) => setPcLow(Number(e.target.value))} />
              </label>
              <label className="cc-field">
                <span>Critical magnitude %</span>
                <input type="number" value={pcCrit} onChange={(e) => setPcCrit(Number(e.target.value))} />
              </label>
              <label className="cc-field">
                <span>Warn after hits</span>
                <input type="number" value={pcWarnHits} onChange={(e) => setPcWarnHits(Number(e.target.value))} />
              </label>
              <label className="cc-field">
                <span>Critical after hits</span>
                <input type="number" value={pcCritHits} onChange={(e) => setPcCritHits(Number(e.target.value))} />
              </label>
              <label className="cc-field">
                <span>Resolve after OK hits</span>
                <input type="number" value={pcResolveOk} onChange={(e) => setPcResolveOk(Number(e.target.value))} />
              </label>
            </div>
          </article>
          <article className="cc-card">
            <h3>Missing data</h3>
            <div className="cc-row2">
              <label className="cc-field">
                <span>Warn after missed slots</span>
                <input type="number" value={missWarn} onChange={(e) => setMissWarn(Number(e.target.value))} />
              </label>
              <label className="cc-field">
                <span>Critical after missed slots</span>
                <input type="number" value={missCrit} onChange={(e) => setMissCrit(Number(e.target.value))} />
              </label>
            </div>
          </article>
        </div>
      ) : tab === "baseline" ? (
        <div className="cc-grid">
          <article className="cc-card">
            <h3>Baseline detection</h3>
            <label className="cc-check">
              <input
                type="checkbox"
                checked={blDetectEnabled}
                onChange={(e) => setBlDetectEnabled(e.target.checked)}
              />
              baseline_detect.enabled
            </label>
            <p className="cc-hint">
              {data?.baseline_detect?.note ||
                "L1/L2/L3 for series with enabled flag and a loaded baseline file."}
            </p>
          </article>
          <article className="cc-card">
            <h3>Default detectors</h3>
            <div className="cc-row2">
              <label className="cc-field">
                <span>L1 high %</span>
                <input type="number" value={defHigh} onChange={(e) => setDefHigh(Number(e.target.value))} />
              </label>
              <label className="cc-field">
                <span>L1 low %</span>
                <input type="number" value={defLow} onChange={(e) => setDefLow(Number(e.target.value))} />
              </label>
              <label className="cc-field">
                <span>L2 z threshold</span>
                <input type="number" step="0.1" value={defZ} onChange={(e) => setDefZ(Number(e.target.value))} />
              </label>
              <label className="cc-field">
                <span>Min methods agree</span>
                <input type="number" value={minAgree} onChange={(e) => setMinAgree(Number(e.target.value))} />
              </label>
              <p className="cc-hint">Per-series baseline warn/critical/resolve hits are edited in the Per-series tab. L3 uses p10–p90; L4 IQR is optional.</p>
            </div>
          </article>
          <article className="cc-card wide">
            <h3>Baseline panel map</h3>
            <div className="cc-map-table">
              <div className="cc-map-head">
                <span>Series ID</span>
                <span>Folder under data/baseline/</span>
              </div>
              {Object.entries(data?.baseline?.panel_map || {}).map(([sid, folder]) => (
                <div key={sid} className="cc-map-row">
                  <code>{sid}</code>
                  <span>{folder}</span>
                </div>
              ))}
            </div>
          </article>
        </div>
      ) : (
        <div>
          <div className="cc-series-toolbar">
            <input
              type="search"
              placeholder="Filter series…"
              value={filter}
              onChange={(e) => setFilter(e.target.value)}
            />
            <span>{filteredIds.length} series</span>
          </div>
          <div className="cc-series-table-wrap">
            <table className="cc-series-table">
              <thead>
                <tr>
                  <th>Series</th>
                  <th>BL on</th>
                  <th>L1 high%</th>
                  <th>L1 low%</th>
                  <th>z≥</th>
                  <th>L3</th>
                  <th>L4</th>
                  <th>BL warn hits</th>
                  <th>BL crit hits</th>
                  <th>BL resolve</th>
                  <th>Ops high%</th>
                  <th>Ops low%</th>
                  <th>Ops crit%</th>
                  <th>Ops warn hits</th>
                  <th>Ops crit hits</th>
                  <th>Folder</th>
                </tr>
              </thead>
              <tbody>
                {filteredIds.map((sid) => {
                  const row = seriesDraft[sid] || {};
                  const det = (row.detectors as JsonMap) || {};
                  const l1 = (det.l1_pct as JsonMap) || {};
                  const l2 = (det.l2_robust_z as JsonMap) || {};
                  const opc = ((overridesDraft[sid] || {}).point_change as JsonMap) || {};
                  return (
                    <tr key={sid}>
                      <td>
                        <code>{sid}</code>
                      </td>
                      <td>
                        <input
                          type="checkbox"
                          checked={bool(row.enabled, true)}
                          onChange={(e) => updateSeriesDetector(sid, "enabled", e.target.checked)}
                        />
                      </td>
                      <td>
                        <input
                          type="number"
                          value={num(l1.high_pct, defHigh)}
                          onChange={(e) => updateSeriesDetector(sid, "high_pct", Number(e.target.value))}
                        />
                      </td>
                      <td>
                        <input
                          type="number"
                          value={num(l1.low_pct, defLow)}
                          onChange={(e) => updateSeriesDetector(sid, "low_pct", Number(e.target.value))}
                        />
                      </td>
                      <td>
                        <input
                          type="number"
                          step="0.1"
                          value={num(l2.z_threshold, defZ)}
                          onChange={(e) => updateSeriesDetector(sid, "z_threshold", Number(e.target.value))}
                        />
                      </td>
                      <td>
                        <input
                          type="checkbox"
                          checked={bool((det.l3_quantile as JsonMap | undefined)?.enabled, true)}
                          onChange={(e) => updateDetectorEnabled(sid, "l3_quantile", e.target.checked)}
                          title="L3 quantile band"
                        />
                      </td>
                      <td>
                        <input
                          type="checkbox"
                          checked={bool((det.l4_iqr as JsonMap | undefined)?.enabled, false)}
                          onChange={(e) => updateDetectorEnabled(sid, "l4_iqr", e.target.checked)}
                          title="L4 IQR fence"
                        />
                      </td>
                      <td>
                        <input
                          type="number"
                          value={num(((row.alert_policy as JsonMap | undefined)?.warn_after_hits), 1)}
                          onChange={(e) => updateSeriesPolicy(sid, "warn_after_hits", Number(e.target.value))}
                        />
                      </td>
                      <td>
                        <input
                          type="number"
                          value={num(((row.alert_policy as JsonMap | undefined)?.critical_after_hits), 2)}
                          onChange={(e) => updateSeriesPolicy(sid, "critical_after_hits", Number(e.target.value))}
                        />
                      </td>
                      <td>
                        <input
                          type="number"
                          value={num(((row.alert_policy as JsonMap | undefined)?.resolve_after_ok_hits), 2)}
                          onChange={(e) => updateSeriesPolicy(sid, "resolve_after_ok_hits", Number(e.target.value))}
                        />
                      </td>
                      <td>
                        <input
                          type="number"
                          value={num(opc.high_pct, pcHigh)}
                          onChange={(e) => updateOverridePct(sid, "high_pct", Number(e.target.value))}
                        />
                      </td>
                      <td>
                        <input
                          type="number"
                          value={num(opc.low_pct, pcLow)}
                          onChange={(e) => updateOverridePct(sid, "low_pct", Number(e.target.value))}
                        />
                      </td>
                      <td>
                        <input
                          type="number"
                          value={num(opc.critical_pct, pcCrit)}
                          onChange={(e) => updateOverridePct(sid, "critical_pct", Number(e.target.value))}
                        />
                      </td>
                      <td>
                        <input
                          type="number"
                          value={num(opc.warn_after_hits, pcWarnHits)}
                          onChange={(e) => {
                            const v = Number(e.target.value);
                            setOverridesDraft((prev) => {
                              const row2 = { ...(prev[sid] || {}) };
                              const pc = { ...((row2.point_change as JsonMap) || {}) };
                              pc.warn_after_hits = v;
                              row2.point_change = pc;
                              return { ...prev, [sid]: row2 };
                            });
                          }}
                        />
                      </td>
                      <td>
                        <input
                          type="number"
                          value={num(opc.critical_after_hits, pcCritHits)}
                          onChange={(e) => {
                            const v = Number(e.target.value);
                            setOverridesDraft((prev) => {
                              const row2 = { ...(prev[sid] || {}) };
                              const pc = { ...((row2.point_change as JsonMap) || {}) };
                              pc.critical_after_hits = v;
                              row2.point_change = pc;
                              return { ...prev, [sid]: row2 };
                            });
                          }}
                        />
                      </td>
                      <td className="muted">{data?.baseline?.panel_map?.[sid] || "—"}</td>
                    </tr>

                  );
                })}
              </tbody>
            </table>
          </div>
        </div>
      )}

      <footer className="cc-foot">
        <AlertTriangle size={14} />
        Saving updates disk. If Core loop is running, thresholds apply automatically on the next cycle (hot-reload).
      </footer>
    </section>
  );
}
