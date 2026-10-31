import { useCallback, useEffect, useMemo, useState, type ReactNode } from "react";
import {
  AlertTriangle,
  Bell,
  CheckCircle2,
  RefreshCw,
  Save,
  Settings2,
  Shield,
  SlidersHorizontal,
  Activity,
  MessageSquare,
} from "lucide-react";
import { errorMessage, fetchJson, isAbortError, postJson } from "./api/client";
import "./CoreConfigPage.css";

type JsonMap = Record<string, unknown>;

function mergeJsonMaps(base: JsonMap, override: JsonMap): JsonMap {
  const result: JsonMap = { ...base };
  for (const [key, value] of Object.entries(override)) {
    const previous = result[key];
    if (
      value && typeof value === "object" && !Array.isArray(value) &&
      previous && typeof previous === "object" && !Array.isArray(previous)
    ) {
      result[key] = mergeJsonMaps(previous as JsonMap, value as JsonMap);
    } else {
      result[key] = value;
    }
  }
  return result;
}

interface EffectiveSeriesConfig {
  enabled?: boolean;
  master_enabled?: boolean;
  configured?: boolean;
  policy_enabled?: boolean;
  config?: JsonMap | null;
  sources?: JsonMap;
  core_effective?: EffectiveSeriesConfig | null;
  runtime_state?: string;
  matches_core?: boolean | null;
}

interface CoreConfigResponse {
  ok?: boolean;
  error?: string;
  path?: string;
  version?: string;
  description?: string;
  baseline_detect?: { enabled?: boolean; note?: string; defaults?: JsonMap; series?: Record<string, JsonMap> };
  defaults?: { detectors?: JsonMap; alert_policy?: JsonMap; [key: string]: unknown };
  effective_series?: Record<string, EffectiveSeriesConfig>;
  config_runtime?: {
    state?: string;
    runtime_status_path?: string;
    core_pid?: number;
    phase?: string;
    worker_started_at_utc?: string;
    config_loaded_at_utc?: string;
    last_heartbeat_utc?: string;
    age_seconds?: number | null;
    stale_after_seconds?: number;
    disk_revision?: string;
    core_loaded_revision?: string | null;
    revision_matches?: boolean | null;
  };
  ops_monitor?: {
    enabled?: boolean;
    expected_lag_seconds?: number;
    point_change?: JsonMap;
    missing_data?: JsonMap;
    flatline?: JsonMap;
    series_overrides?: Record<string, JsonMap>;
    note?: string;
  };
  series?: Record<string, JsonMap>;
  series_overrides?: Record<string, JsonMap>;
  baseline?: {
    root?: string;
    panel_map?: Record<string, string>;
    path?: string;
  };
  hard_rules?: JsonMap;
  drift?: JsonMap;
  multi_window?: JsonMap;
  feedback?: JsonMap;
  feedback_tune?: JsonMap;
  shadow_mode?: JsonMap;
  shadow_store?: JsonMap;
  series_profiles?: JsonMap;
  regression?: JsonMap;
  notify?: { webhook?: JsonMap };
  maintenance?: JsonMap;
  note_reload?: string;
  config_revision?: string;
}

interface FeedbackStatsResponse {
  ok?: boolean;
  error?: string;
  stats?: {
    total?: number;
    by_label?: Record<string, number>;
    precision_tp_fp?: number | null;
    top_series?: Array<{ series_id: string; label: string; n: number }>;
  };
  recent?: Array<Record<string, unknown>>;
  tune?: {
    change_count?: number;
    skip_count?: number;
    changes?: Array<Record<string, unknown>>;
    error?: string;
  };
}

function num(v: unknown, fb = 0): number {
  const n = typeof v === "number" ? v : Number(v);
  return Number.isFinite(n) ? n : fb;
}

function bool(v: unknown, fb = false): boolean {
  return typeof v === "boolean" ? v : fb;
}

function str(v: unknown, fb = ""): string {
  return typeof v === "string" ? v : fb;
}

type TabId = "ops" | "baseline" | "series" | "advanced" | "feedback" | "notify";

export default function CoreConfigPage() {
  const [data, setData] = useState<CoreConfigResponse | null>(null);
  const [fbStats, setFbStats] = useState<FeedbackStatsResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [info, setInfo] = useState<string | null>(null);
  const [filter, setFilter] = useState("");
  const [tab, setTab] = useState<TabId>("ops");

  // Ops globals
  const [opsEnabled, setOpsEnabled] = useState(true);
  const [expectedLag, setExpectedLag] = useState(360);
  const [pcHigh, setPcHigh] = useState(20);
  const [pcLow, setPcLow] = useState(-20);
  const [pcCrit, setPcCrit] = useState(30);
  const [pcWarnHits, setPcWarnHits] = useState(1);
  const [pcCritHits, setPcCritHits] = useState(2);
  const [pcResolveOk, setPcResolveOk] = useState(1);
  const [missWarn, setMissWarn] = useState(2);
  const [missCrit, setMissCrit] = useState(3);

  // Baseline defaults
  const [blDetectEnabled, setBlDetectEnabled] = useState(true);
  const [defHigh, setDefHigh] = useState(15);
  const [defLow, setDefLow] = useState(-20);
  const [defZ, setDefZ] = useState(2.5);
  const [minAgree, setMinAgree] = useState(2);
  const [defaultsDraft, setDefaultsDraft] = useState<JsonMap>({});
  const [legacySeriesDraft, setLegacySeriesDraft] = useState<Record<string, JsonMap>>({});
  const [seriesDraft, setSeriesDraft] = useState<Record<string, JsonMap>>({});
  const [overridesDraft, setOverridesDraft] = useState<Record<string, JsonMap>>({});
  const [hardOverridesDraft, setHardOverridesDraft] = useState<Record<string, JsonMap>>({});
  const [driftOverridesDraft, setDriftOverridesDraft] = useState<Record<string, JsonMap>>({});
  const [mwOverridesDraft, setMwOverridesDraft] = useState<Record<string, JsonMap>>({});

  // Advanced engines
  const [hardEnabled, setHardEnabled] = useState(true);
  const [hardZeroEnabled, setHardZeroEnabled] = useState(true);
  const [hardZeroRel, setHardZeroRel] = useState(0.01);
  const [hardClipEnabled, setHardClipEnabled] = useState(true);
  const [hardClipMult, setHardClipMult] = useState(3);
  const [driftEnabled, setDriftEnabled] = useState(true);
  const [driftMethod, setDriftMethod] = useState("ewma");
  const [driftAlpha, setDriftAlpha] = useState(0.2);
  const [driftZ, setDriftZ] = useState(3);
  const [driftWarnHits, setDriftWarnHits] = useState(3);
  const [driftCritHits, setDriftCritHits] = useState(6);
  const [mwEnabled, setMwEnabled] = useState(true);
  const [mwShort, setMwShort] = useState(2);
  const [mwLong, setMwLong] = useState(6);
  const [mwMinShort, setMwMinShort] = useState(2);
  const [mwMinLong, setMwMinLong] = useState(3);

  // Feedback / tune
  const [fbEnabled, setFbEnabled] = useState(true);
  const [fbRequireNote, setFbRequireNote] = useState(true);
  const [tuneEnabled, setTuneEnabled] = useState(true);
  const [tuneMinLabels, setTuneMinLabels] = useState(5);
  const [tuneFpWiden, setTuneFpWiden] = useState(0.4);
  const [tuneWidenFactor, setTuneWidenFactor] = useState(1.25);

  // Notify
  const [whEnabled, setWhEnabled] = useState(false);
  const [whUrl, setWhUrl] = useState("");
  const [whMinSev, setWhMinSev] = useState("critical");
  const [whTimeout, setWhTimeout] = useState(5);
  const [whIncludeDetail, setWhIncludeDetail] = useState(true);
  const [notifyLog, setNotifyLog] = useState<Array<Record<string, unknown>>>([]);
  const [notifyLogEvent, setNotifyLogEvent] = useState("");
  const [notifyLogSeries, setNotifyLogSeries] = useState("");
  const [notifyLogOk, setNotifyLogOk] = useState("");
  const [notifyLogOffset, setNotifyLogOffset] = useState(0);
  const [notifyLogTotal, setNotifyLogTotal] = useState(0);
  const [notifyLogHasMore, setNotifyLogHasMore] = useState(false);
  const [maintenanceAutoRun, setMaintenanceAutoRun] = useState(false);
  const [maintenanceIntervalHours, setMaintenanceIntervalHours] = useState(24);

  const applyConfig = useCallback((payload: CoreConfigResponse) => {
    setData(payload);
    const ops = payload.ops_monitor || {};
    const pc = (ops.point_change || {}) as JsonMap;
    const miss = (ops.missing_data || {}) as JsonMap;
    setOpsEnabled(bool(ops.enabled, true));
    setExpectedLag(num(ops.expected_lag_seconds, 360));
    setPcHigh(num(pc.high_pct, 20));
    setPcLow(num(pc.low_pct, -20));
    setPcCrit(num(pc.critical_pct, 30));
    setPcWarnHits(num(pc.warn_after_hits, 1));
    setPcCritHits(num(pc.critical_after_hits, 2));
    setPcResolveOk(num(pc.resolve_after_ok_hits, 1));
    setMissWarn(num(miss.warn_after_missed_slots, 2));
    setMissCrit(num(miss.critical_after_missed_slots, 3));

    setBlDetectEnabled(bool(payload.baseline_detect?.enabled, true));
    setDefaultsDraft((payload.defaults || {}) as JsonMap);
    setLegacySeriesDraft((payload.baseline_detect?.series || {}) as Record<string, JsonMap>);
    const det = (payload.defaults?.detectors || {}) as JsonMap;
    const l1 = (det.l1_pct || {}) as JsonMap;
    const l2 = (det.l2_robust_z || {}) as JsonMap;
    const pol = (payload.defaults?.alert_policy || {}) as JsonMap;
    setDefHigh(num(l1.high_pct, 15));
    setDefLow(num(l1.low_pct, -20));
    setDefZ(num(l2.z_threshold, 2.5));
    setMinAgree(num(pol.min_methods_agree, 2));
    setSeriesDraft(payload.series || {});
    // Per-series operational overrides live under ops_monitor in core.json.
    // Keep the top-level fallback only for legacy dashboard responses.
    setOverridesDraft(ops.series_overrides || payload.series_overrides || {});

    const hard = payload.hard_rules || {};
    const zero = (hard.zero || {}) as JsonMap;
    const clip = (hard.clip || {}) as JsonMap;
    setHardOverridesDraft((hard.series_overrides || {}) as Record<string, JsonMap>);
    setHardEnabled(bool(hard.enabled, true));
    setHardZeroEnabled(bool(zero.enabled, true));
    setHardZeroRel(num(zero.relative_to_median, 0.01));
    setHardClipEnabled(bool(clip.enabled, true));
    setHardClipMult(num(clip.max_multiplier, 3));

    const drift = payload.drift || {};
    setDriftOverridesDraft((drift.series_overrides || {}) as Record<string, JsonMap>);
    setDriftEnabled(bool(drift.enabled, true));
    setDriftMethod(str(drift.method, "ewma"));
    setDriftAlpha(num(drift.alpha, 0.2));
    setDriftZ(num(drift.z_threshold, 3));
    setDriftWarnHits(num(drift.warn_after_hits, 3));
    setDriftCritHits(num(drift.critical_after_hits, 6));

    const mw = payload.multi_window || {};
    setMwOverridesDraft((mw.series_overrides || {}) as Record<string, JsonMap>);
    setMwEnabled(bool(mw.enabled, true));
    setMwShort(num(mw.short_slots, 2));
    setMwLong(num(mw.long_slots, 6));
    setMwMinShort(num(mw.min_short_breaches, 2));
    setMwMinLong(num(mw.min_long_breaches, 3));

    const fb = payload.feedback || {};
    setFbEnabled(bool(fb.enabled, true));
    setFbRequireNote(bool(fb.require_note_for_fp, true));
    const ft = payload.feedback_tune || {};
    setTuneEnabled(bool(ft.enabled, true));
    setTuneMinLabels(num(ft.min_labels, 5));
    setTuneFpWiden(num(ft.fp_rate_widen, 0.4));
    setTuneWidenFactor(num(ft.widen_factor, 1.25));

    const wh = (payload.notify?.webhook || {}) as JsonMap;
    setWhEnabled(bool(wh.enabled, false));
    setWhUrl(str(wh.url, ""));
    setWhMinSev(str(wh.min_severity, "critical"));
    setWhTimeout(num(wh.timeout_seconds, 5));
    setWhIncludeDetail(bool(wh.include_detail, true));

    const maintenance = payload.maintenance || {};
    setMaintenanceAutoRun(bool(maintenance.auto_run, false));
    setMaintenanceIntervalHours(num(maintenance.interval_hours, 24));
  }, []);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const [cfg, stats] = await Promise.all([
        fetchJson<CoreConfigResponse>("/api/core/config"),
        fetchJson<FeedbackStatsResponse>("/api/core/feedback-stats").catch(() => null),
      ]);
      if (cfg.ok === false) throw new Error(cfg.error || "Config load failed");
      applyConfig(cfg);
      if (stats) setFbStats(stats);
      setInfo(cfg.note_reload || null);
    } catch (err) {
      if (!isAbortError(err)) setError(errorMessage(err));
    } finally {
      setLoading(false);
    }
  }, [applyConfig]);

  useEffect(() => {
    const request = window.setTimeout(() => {
      void load();
    }, 0);
    return () => window.clearTimeout(request);
  }, [load]);

  const refreshRuntimeStatus = useCallback(async () => {
    try {
      const status = await fetchJson<CoreConfigResponse>("/api/core/config");
      if (status.ok === false) return;
      setData((previous) => previous ? {
        ...previous,
        config_runtime: status.config_runtime,
        effective_series: status.effective_series,
      } : previous);
    } catch {
      // Retain the last known values; the next heartbeat poll retries.
    }
  }, []);

  useEffect(() => {
    const timer = window.setInterval(() => void refreshRuntimeStatus(), 5000);
    return () => window.clearInterval(timer);
  }, [refreshRuntimeStatus]);

  const loadNotifyLog = useCallback(async (offset = notifyLogOffset) => {
    const params = new URLSearchParams({ limit: "30", offset: String(Math.max(0, offset)) });
    if (notifyLogEvent) params.set("event", notifyLogEvent);
    if (notifyLogSeries.trim()) params.set("series_id", notifyLogSeries.trim());
    if (notifyLogOk) params.set("ok", notifyLogOk);
    try {
      const result = await fetchJson<{
        rows?: Array<Record<string, unknown>>;
        total?: number;
        has_more?: boolean;
        offset?: number;
      }>(`/api/core/notify-log?${params.toString()}`);
      setNotifyLog(Array.isArray(result.rows) ? result.rows : []);
      setNotifyLogTotal(Number(result.total || 0));
      setNotifyLogHasMore(Boolean(result.has_more));
      setNotifyLogOffset(Number(result.offset || 0));
    } catch {
      setNotifyLog([]);
      setNotifyLogTotal(0);
      setNotifyLogHasMore(false);
    }
  }, [notifyLogOffset, notifyLogEvent, notifyLogSeries, notifyLogOk]);

  useEffect(() => {
    const request = window.setTimeout(() => {
      void loadNotifyLog(0);
    }, 0);
    return () => window.clearTimeout(request);
  }, [loadNotifyLog]);

  const seriesIds = useMemo(() => {
    const ids = new Set<string>([
      ...Object.keys(seriesDraft || {}),
      ...Object.keys(overridesDraft || {}),
      ...Object.keys(legacySeriesDraft || {}),
      ...Object.keys(data?.baseline?.panel_map || {}),
    ]);
    const q = filter.trim().toLowerCase();
    return Array.from(ids)
      .filter((id) => !q || id.toLowerCase().includes(q))
      .sort();
  }, [seriesDraft, overridesDraft, legacySeriesDraft, data?.baseline?.panel_map, filter]);

  const updateOverridePct = (sid: string, key: string, value: number) => {
    setOverridesDraft((prev) => {
      const row = { ...(prev[sid] || {}) };
      const pc = { ...((row.point_change as JsonMap) || {}) };
      pc[key] = value;
      row.point_change = pc;
      return { ...prev, [sid]: row };
    });
  };

  const updateDefaultDetector = (detector: string, field: string, value: unknown) => {
    setDefaultsDraft((prev) => {
      const detectors = { ...((prev.detectors as JsonMap) || {}) };
      const block = { ...((detectors[detector] as JsonMap) || {}) };
      if (value === null || value === undefined) delete block[field];
      else block[field] = value;
      detectors[detector] = block;
      return { ...prev, detectors };
    });
  };

  const updateDefaultPolicy = (field: string, value: unknown) => {
    setDefaultsDraft((prev) => {
      const policy = { ...((prev.alert_policy as JsonMap) || {}) };
      const [parent, child] = field.split(".", 2);
      if (child) {
        const nested = { ...((policy[parent] as JsonMap) || {}) };
        if (value === null || value === undefined) delete nested[child];
        else nested[child] = value;
        policy[parent] = nested;
      } else if (value === null || value === undefined) {
        delete policy[field];
      } else {
        policy[field] = value;
      }
      return { ...prev, alert_policy: policy };
    });
  };

  const updateSeriesDetector = (
    sid: string,
    detector: string,
    field: string,
    value: unknown,
  ) => {
    setSeriesDraft((prev) => {
      const current = { ...(prev[sid] || {}) } as JsonMap;
      const detectors = { ...((current.detectors as JsonMap) || {}) } as JsonMap;
      const block = { ...((detectors[detector] as JsonMap) || {}) } as JsonMap;
      if (value === null || value === undefined) delete block[field];
      else block[field] = value;
      if (Object.keys(block).length) detectors[detector] = block;
      else delete detectors[detector];
      if (Object.keys(detectors).length) current.detectors = detectors;
      else delete current.detectors;
      current.enabled = bool(current.enabled, true);
      return { ...prev, [sid]: current };
    });
  };

  const updateSeriesPolicy = (sid: string, field: string, value: unknown) => {
    setSeriesDraft((prev) => {
      const current = { ...(prev[sid] || {}) } as JsonMap;
      const policy = { ...((current.alert_policy as JsonMap) || {}) } as JsonMap;
      const [parent, child] = field.split(".", 2);
      if (child) {
        const nested = { ...((policy[parent] as JsonMap) || {}) };
        if (value === null || value === undefined) delete nested[child];
        else nested[child] = value;
        if (Object.keys(nested).length) policy[parent] = nested;
        else delete policy[parent];
      } else if (value === null || value === undefined) {
        delete policy[field];
      } else {
        policy[field] = value;
      }
      if (Object.keys(policy).length) current.alert_policy = policy;
      else delete current.alert_policy;
      current.enabled = bool(current.enabled, true);
      return { ...prev, [sid]: current };
    });
  };

  const updateHardOverride = (sid: string, blockName: string, field: string, value: unknown) => {
    setHardOverridesDraft((prev) => {
      const row = { ...(prev[sid] || {}) };
      const block = { ...((row[blockName] as JsonMap) || {}) };
      if (value === null || value === undefined) delete block[field];
      else block[field] = value;
      if (Object.keys(block).length) row[blockName] = block;
      else delete row[blockName];
      if (Object.keys(row).length) return { ...prev, [sid]: row };
      const next = { ...prev };
      delete next[sid];
      return next;
    });
  };

  const updateDriftOverride = (sid: string, field: string, value: unknown) => {
    setDriftOverridesDraft((prev) => {
      const row = { ...(prev[sid] || {}) };
      if (value === null || value === undefined) delete row[field];
      else row[field] = value;
      if (Object.keys(row).length) return { ...prev, [sid]: row };
      const next = { ...prev };
      delete next[sid];
      return next;
    });
  };

  const updateMultiWindowOverride = (sid: string, field: string, value: unknown) => {
    setMwOverridesDraft((prev) => {
      const row = { ...(prev[sid] || {}) };
      if (value === null || value === undefined) delete row[field];
      else row[field] = value;
      if (Object.keys(row).length) return { ...prev, [sid]: row };
      const next = { ...prev };
      delete next[sid];
      return next;
    });
  };

  const clearOpsOverride = (sid: string) => {
    setOverridesDraft((prev) => {
      const next = { ...prev };
      delete next[sid];
      return next;
    });
  };

  const setSeriesEnabled = (sid: string, enabled: boolean) => {
    setSeriesDraft((prev) => {
      const current = { ...(prev[sid] || {}) } as JsonMap;
      current.enabled = enabled;
      return { ...prev, [sid]: current };
    });
  };

  const inheritSeriesFromDefaults = (sid: string) => {
    setSeriesDraft((prev) => {
      const current = { ...(prev[sid] || {}) } as JsonMap;
      // Removing the complete detector/policy blocks is the only unambiguous
      // way to inherit every current global setting, including future fields.
      delete current.detectors;
      delete current.alert_policy;
      return { ...prev, [sid]: current };
    });
    setLegacySeriesDraft((prev) => {
      const next = { ...prev };
      delete next[sid];
      return next;
    });
  };


  const save = async () => {
    setSaving(true);
    setError(null);
    setInfo(null);
    try {
      const defaultsDetectors = {
        ...((defaultsDraft.detectors as JsonMap) || {}),
        l1_pct: {
          ...(((defaultsDraft.detectors as JsonMap)?.l1_pct as JsonMap) || {}),
          high_pct: defHigh,
          low_pct: defLow,
        },
        l2_robust_z: {
          ...(((defaultsDraft.detectors as JsonMap)?.l2_robust_z as JsonMap) || {}),
          z_threshold: defZ,
        },
      };
      const defaultsPolicy = {
        ...((defaultsDraft.alert_policy as JsonMap) || {}),
        min_methods_agree: minAgree,
      };

      const body = {
        expected_revision: data?.config_revision,
        maintenance: {
          ...(data?.maintenance || {}),
          enabled: bool(data?.maintenance?.enabled, true),
          auto_run: maintenanceAutoRun,
          interval_hours: maintenanceIntervalHours,
        },
        baseline_detect: {
          ...(data?.baseline_detect || {}),
          enabled: blDetectEnabled,
          series: legacySeriesDraft,
        },
        defaults: {
          ...(data?.defaults || {}),
          detectors: defaultsDetectors,
          alert_policy: defaultsPolicy,
        },
        ops_monitor: {
          enabled: opsEnabled,
          expected_lag_seconds: expectedLag,
          point_change: {
            ...((data?.ops_monitor?.point_change as JsonMap) || {}),
            high_pct: pcHigh,
            low_pct: pcLow,
            critical_pct: pcCrit,
            warn_after_hits: pcWarnHits,
            critical_after_hits: pcCritHits,
            resolve_after_ok_hits: pcResolveOk,
          },
          missing_data: {
            ...((data?.ops_monitor?.missing_data as JsonMap) || {}),
            warn_after_missed_slots: missWarn,
            critical_after_missed_slots: missCrit,
          },
          series_overrides: overridesDraft,
        },
        series: seriesDraft,
        hard_rules: {
          ...(data?.hard_rules || {}),
          enabled: hardEnabled,
          series_overrides: hardOverridesDraft,
          zero: {
            ...(((data?.hard_rules || {}).zero as JsonMap) || {}),
            enabled: hardZeroEnabled,
            relative_to_median: hardZeroRel,
          },
          clip: {
            ...(((data?.hard_rules || {}).clip as JsonMap) || {}),
            enabled: hardClipEnabled,
            max_multiplier: hardClipMult,
          },
        },
        drift: {
          ...(data?.drift || {}),
          enabled: driftEnabled,
          series_overrides: driftOverridesDraft,
          method: driftMethod,
          alpha: driftAlpha,
          z_threshold: driftZ,
          warn_after_hits: driftWarnHits,
          critical_after_hits: driftCritHits,
        },
        multi_window: {
          ...(data?.multi_window || {}),
          enabled: mwEnabled,
          series_overrides: mwOverridesDraft,
          short_slots: mwShort,
          long_slots: mwLong,
          min_short_breaches: mwMinShort,
          min_long_breaches: mwMinLong,
        },
        feedback: {
          ...(data?.feedback || {}),
          enabled: fbEnabled,
          require_note_for_fp: fbRequireNote,
        },
        feedback_tune: {
          ...(data?.feedback_tune || {}),
          enabled: tuneEnabled,
          min_labels: tuneMinLabels,
          fp_rate_widen: tuneFpWiden,
          widen_factor: tuneWidenFactor,
        },
        notify: {
          ...(data?.notify || {}),
          webhook: {
            ...((data?.notify?.webhook as JsonMap) || {}),
            enabled: whEnabled,
            url: whUrl,
            min_severity: whMinSev,
            timeout_seconds: whTimeout,
            include_detail: whIncludeDetail,
            method: "POST",
          },
        },
      };

      const payload = await postJson<{
        ok?: boolean;
        error?: string;
        note_reload?: string;
        config_revision?: string;
      }>("/api/core/config", body);
      if (payload.ok === false) {
        throw new Error(payload.error || "Save failed");
      }
      setInfo(
        payload.note_reload ||
          "Saved. Core hot-reloads on next cycle — no process restart needed.",
      );
      await load();
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setSaving(false);
    }
  };

  
  const runTunePlan = async (dryRun: boolean) => {
    setSaving(true);
    setError(null);
    setInfo(null);
    try {
      if (!dryRun) {
        const ok = window.confirm(
          "Apply feedback tune plan to config/core.json? A backup will be created. Core will hot-reload thresholds.",
        );
        if (!ok) {
          setSaving(false);
          return;
        }
      }
      const res = await postJson<{
        ok: boolean;
        change_count?: number;
        skip_count?: number;
        written?: boolean;
        dry_run?: boolean;
        backup_path?: string;
        report_path?: string;
        error?: string;
      }>("/api/core/tune-feedback", { dry_run: dryRun });
      if (res.ok === false) throw new Error(res.error || "Tune failed");
      setInfo(
        dryRun
          ? `Tune dry-run: ${res.change_count ?? 0} proposed changes (${res.skip_count ?? 0} skipped). Report: ${res.report_path || "—"}`
          : `Tune applied: ${res.change_count ?? 0} series updated. Backup: ${res.backup_path || "—"}`,
      );
      await load();
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setSaving(false);
    }
  };

  const runMaintenance = async (dryRun: boolean) => {
    setSaving(true);
    setError(null);
    setInfo(null);
    try {
      if (!dryRun) {
        const ok = window.confirm("Run maintenance purge for old notify/shadow logs?");
        if (!ok) { setSaving(false); return; }
      }
      const res = await postJson<{ ok: boolean; actions?: Array<Record<string, unknown>>; error?: string }>(
        "/api/core/maintenance",
        { dry_run: dryRun },
      );
      if (res.ok === false) throw new Error(res.error || "Maintenance failed");
      const total = (res.actions || []).reduce((acc, a) => acc + Number(a.deleted || 0), 0);
      setInfo(
        dryRun
          ? `Maintenance dry-run: would delete ~${total} rows across stores`
          : `Maintenance done: deleted ~${total} rows`,
      );
      await load();
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setSaving(false);
    }
  };

  const runWebhookTest = async () => {
    setSaving(true);
    setError(null);
    setInfo(null);
    try {
      // Save current webhook fields first is caller's responsibility; test uses disk config
      const res = await postJson<{ ok: boolean; result?: Record<string, unknown>; error?: string }>(
        "/api/core/webhook-test",
        {},
      );
      if (res.ok) {
        setInfo(`Webhook test OK — status=${String(res.result?.status ?? "200")}`);
      } else {
        const r = res.result || {};
        throw new Error(String(res.error || r.error || r.skipped || "Webhook test failed"));
      }
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setSaving(false);
    }
  };

  const tabs: Array<{ id: TabId; label: string; icon: ReactNode }> = [
    { id: "ops", label: "Ops live", icon: <Activity size={14} /> },
    { id: "baseline", label: "Baseline defaults", icon: <Shield size={14} /> },
    { id: "series", label: "Series · Baseline + Ops", icon: <SlidersHorizontal size={14} /> },
    { id: "advanced", label: "Hard / Drift / MW", icon: <Settings2 size={14} /> },
    { id: "feedback", label: "Feedback", icon: <MessageSquare size={14} /> },
    { id: "notify", label: "Webhook", icon: <Bell size={14} /> },
  ];

  return (
    <section className="core-config-page">
      <header className="cc-header">
        <div>
          <h2>
            <Settings2 size={18} /> Core detection configuration
          </h2>
          <p>
            All engines (Ops, Baseline, Hard, Drift, Multi-window, Feedback, Webhook) are editable here.
            Changes write to <code>config/core.json</code> and hot-reload in the Core loop.
          </p>
        </div>
        <div className="cc-actions">
          <button type="button" className="cc-btn ghost" onClick={() => void load()} disabled={loading || saving}>
            <RefreshCw size={14} /> Reload
          </button>
          <button type="button" className="cc-btn primary" onClick={() => void save()} disabled={loading || saving}>
            <Save size={14} /> {saving ? "Saving…" : "Save all tabs"}
          </button>
        </div>
      </header>

      {error && (
        <div className="cc-banner error">
          <AlertTriangle size={14} /> {error}
        </div>
      )}
      {info && (
        <div className="cc-banner ok">
          <CheckCircle2 size={14} /> {info}
        </div>
      )}

      {data?.config_runtime && (
        <div className={`cc-runtime-strip is-${data.config_runtime.state || "not_reported"}`}>
          <div className="cc-runtime-main">
            <span className="cc-runtime-label">LIVE CORE CONFIGURATION</span>
            <strong>
              {data.config_runtime.state === "synced" ? "Applied in Core"
                : data.config_runtime.state === "out_of_sync" ? "Saved on disk · Core is still on an older revision"
                  : data.config_runtime.state === "stale" ? "Core heartbeat is stale"
                    : data.config_runtime.state === "revision_unavailable" ? "Core runtime revision unavailable"
                      : "Core has not reported its loaded configuration"}
            </strong>
            <small>Worker PID {data.config_runtime.core_pid ?? "—"} · Last heartbeat {data.config_runtime.last_heartbeat_utc || "—"} · Last config load {data.config_runtime.config_loaded_at_utc || "—"}</small>
          </div>
          <div className="cc-runtime-revisions">
            <div><span>DISK REVISION</span><code>{(data.config_runtime.disk_revision || data.config_revision || "—").slice(0, 12)}</code></div>
            <div><span>CORE LOADED REVISION</span><code>{(data.config_runtime.core_loaded_revision || "—").slice(0, 12)}</code></div>
          </div>
          <button type="button" className="cc-btn ghost tiny" onClick={() => void refreshRuntimeStatus()} disabled={loading || saving}>
            <RefreshCw size={13} /> Refresh applied state
          </button>
        </div>
      )}

      <nav className="cc-tabs" aria-label="Config sections">
        {tabs.map((t) => (
          <button
            key={t.id}
            type="button"
            className={tab === t.id ? "active" : ""}
            onClick={() => setTab(t.id)}
          >
            {t.icon} {t.label}
          </button>
        ))}
      </nav>

      {loading && <p className="cc-muted">Loading configuration…</p>}

      {!loading && tab === "ops" && (
        <div className="cc-panel">
          <h3>Operational (point-to-point) thresholds</h3>
          <div className="cc-grid">
            <label>
              <span>Enabled</span>
              <input type="checkbox" checked={opsEnabled} onChange={(e) => setOpsEnabled(e.target.checked)} />
            </label>
            <label>
              <span>Expected lag (s)</span>
              <input type="number" value={expectedLag} onChange={(e) => setExpectedLag(Number(e.target.value))} />
            </label>
            <label>
              <span>Ops high %</span>
              <input type="number" value={pcHigh} onChange={(e) => setPcHigh(Number(e.target.value))} />
            </label>
            <label>
              <span>Ops low %</span>
              <input type="number" value={pcLow} onChange={(e) => setPcLow(Number(e.target.value))} />
            </label>
            <label>
              <span>Ops critical %</span>
              <input type="number" value={pcCrit} onChange={(e) => setPcCrit(Number(e.target.value))} />
            </label>
            <label>
              <span>Warn after hits</span>
              <input type="number" value={pcWarnHits} onChange={(e) => setPcWarnHits(Number(e.target.value))} />
            </label>
            <label>
              <span>Critical after hits</span>
              <input type="number" value={pcCritHits} onChange={(e) => setPcCritHits(Number(e.target.value))} />
            </label>
            <label>
              <span>Resolve after OK hits</span>
              <input type="number" value={pcResolveOk} onChange={(e) => setPcResolveOk(Number(e.target.value))} />
            </label>
            <label>
              <span>Missing warn slots</span>
              <input type="number" value={missWarn} onChange={(e) => setMissWarn(Number(e.target.value))} />
            </label>
            <label>
              <span>Missing critical slots</span>
              <input type="number" value={missCrit} onChange={(e) => setMissCrit(Number(e.target.value))} />
            </label>
          </div>
        </div>
      )}

      {!loading && tab === "baseline" && (
        <div className="cc-panel cc-baseline-global">
          <div className="cc-section-head">
            <div>
              <h3>Baseline global policy</h3>
              <p className="cc-muted">
                These are fallback values. A field explicitly set in <code>series.[SERIES_ID]</code>
                wins over the global value. Clearing a series override makes it inherit these values.
                The global master switch below disables Baseline detection for every series.
              </p>
            </div>
            <span className="cc-pill">Effective precedence: series → global → built-in</span>
          </div>

          <div className="cc-master-control">
            <label className="cc-toggle-card">
              <span><strong>Baseline detection master</strong><small>When OFF, no series runs Baseline detection.</small></span>
              <input type="checkbox" checked={blDetectEnabled} onChange={(e) => setBlDetectEnabled(e.target.checked)} />
            </label>
            {!blDetectEnabled && (
              <div className="cc-inline-warning">
                Baseline is globally disabled. Per-series settings remain saved but are not executed until this switch is enabled.
              </div>
            )}
          </div>

          <div className="cc-global-engine-grid">
            <section className="cc-engine-card">
              <header><span className="cc-engine-kicker">LAYER 1</span><h4>Percentage deviation</h4></header>
              <label className="cc-toggle-row"><span>Detector enabled</span>
                <input type="checkbox" checked={bool(((defaultsDraft.detectors as JsonMap)?.l1_pct as JsonMap)?.enabled, true)}
                  onChange={(e) => updateDefaultDetector("l1_pct", "enabled", e.target.checked)} />
              </label>
              <div className="cc-field-grid">
                <label><span>High breach (%)</span><input type="number" value={defHigh}
                  onChange={(e) => { const v = Number(e.target.value); setDefHigh(v); updateDefaultDetector("l1_pct", "high_pct", v); }} /></label>
                <label><span>Low breach (%)</span><input type="number" value={defLow}
                  onChange={(e) => { const v = Number(e.target.value); setDefLow(v); updateDefaultDetector("l1_pct", "low_pct", v); }} /></label>
              </div>
              <p>Compares the live value with the historical slot median.</p>
            </section>

            <section className="cc-engine-card">
              <header><span className="cc-engine-kicker">LAYER 2</span><h4>Robust Z-score</h4></header>
              <label className="cc-toggle-row"><span>Detector enabled</span>
                <input type="checkbox" checked={bool(((defaultsDraft.detectors as JsonMap)?.l2_robust_z as JsonMap)?.enabled, true)}
                  onChange={(e) => updateDefaultDetector("l2_robust_z", "enabled", e.target.checked)} />
              </label>
              <div className="cc-field-grid">
                <label><span>Z threshold</span><input type="number" step="0.1" value={defZ}
                  onChange={(e) => { const v = Number(e.target.value); setDefZ(v); updateDefaultDetector("l2_robust_z", "z_threshold", v); }} /></label>
                <label><span>MAD scale</span><input type="number" step="0.01"
                  value={num(((defaultsDraft.detectors as JsonMap)?.l2_robust_z as JsonMap)?.mad_scale, 1.4826)}
                  onChange={(e) => updateDefaultDetector("l2_robust_z", "mad_scale", Number(e.target.value))} /></label>
              </div>
              <p>Uses median absolute deviation (MAD), not standard deviation.</p>
            </section>

            <section className="cc-engine-card">
              <header><span className="cc-engine-kicker">LAYER 3</span><h4>Quantile bounds</h4></header>
              <label className="cc-toggle-row"><span>Detector enabled</span>
                <input type="checkbox" checked={bool(((defaultsDraft.detectors as JsonMap)?.l3_quantile as JsonMap)?.enabled, true)}
                  onChange={(e) => updateDefaultDetector("l3_quantile", "enabled", e.target.checked)} />
              </label>
              <div className="cc-field-grid">
                <label><span>Lower field</span><select value={str(((defaultsDraft.detectors as JsonMap)?.l3_quantile as JsonMap)?.low_field, "p10")}
                  onChange={(e) => updateDefaultDetector("l3_quantile", "low_field", e.target.value)}>
                  {["min", "p10", "p25", "median"].map((v) => <option key={v} value={v}>{v}</option>)}
                </select></label>
                <label><span>Upper field</span><select value={str(((defaultsDraft.detectors as JsonMap)?.l3_quantile as JsonMap)?.high_field, "p90")}
                  onChange={(e) => updateDefaultDetector("l3_quantile", "high_field", e.target.value)}>
                  {["median", "p75", "p90", "max"].map((v) => <option key={v} value={v}>{v}</option>)}
                </select></label>
              </div>
              <p>Uses the selected lower and upper historical quantile fields.</p>
            </section>

            <section className="cc-engine-card">
              <header><span className="cc-engine-kicker">LAYER 4</span><h4>IQR fence</h4></header>
              <label className="cc-toggle-row"><span>Detector enabled</span>
                <input type="checkbox" checked={bool(((defaultsDraft.detectors as JsonMap)?.l4_iqr as JsonMap)?.enabled, false)}
                  onChange={(e) => updateDefaultDetector("l4_iqr", "enabled", e.target.checked)} />
              </label>
              <label><span>IQR multiplier (k)</span><input type="number" min={0.1} step={0.1}
                value={num(((defaultsDraft.detectors as JsonMap)?.l4_iqr as JsonMap)?.k, 1.5)}
                onChange={(e) => updateDefaultDetector("l4_iqr", "k", Number(e.target.value))} /></label>
              <p>Flags values outside the configured interquartile range fence.</p>
            </section>

            <section className="cc-engine-card cc-engine-card-wide">
              <header><span className="cc-engine-kicker">DECISION POLICY</span><h4>Agreement and alert persistence</h4></header>
              <label className="cc-toggle-row"><span>Baseline alert policy enabled</span>
                <input type="checkbox" checked={bool(((defaultsDraft.alert_policy as JsonMap) || {}).enabled, true)}
                  onChange={(e) => updateDefaultPolicy("enabled", e.target.checked)} />
              </label>
              <div className="cc-field-grid cc-policy-grid">
                <label><span>Minimum methods agreeing</span><input type="number" min={1} max={4} value={minAgree}
                  onChange={(e) => { const v = Number(e.target.value); setMinAgree(v); updateDefaultPolicy("min_methods_agree", v); }} /></label>
                <label><span>Cooldown slots</span><input type="number" min={0}
                  value={num((defaultsDraft.alert_policy as JsonMap)?.cooldown_slots, 0)}
                  onChange={(e) => updateDefaultPolicy("cooldown_slots", Number(e.target.value))} /></label>
                <label><span>Warn after hits</span><input type="number" min={1}
                  value={num((defaultsDraft.alert_policy as JsonMap)?.warn_after_hits, 1)}
                  onChange={(e) => updateDefaultPolicy("warn_after_hits", Number(e.target.value))} /></label>
                <label><span>Critical after hits</span><input type="number" min={1}
                  value={num((defaultsDraft.alert_policy as JsonMap)?.critical_after_hits, 2)}
                  onChange={(e) => updateDefaultPolicy("critical_after_hits", Number(e.target.value))} /></label>
                <label><span>Resolve after OK hits</span><input type="number" min={1}
                  value={num((defaultsDraft.alert_policy as JsonMap)?.resolve_after_ok_hits, 2)}
                  onChange={(e) => updateDefaultPolicy("resolve_after_ok_hits", Number(e.target.value))} /></label>
                <label><span>Critical when</span><select
                  value={str(((defaultsDraft.alert_policy as JsonMap)?.severities as JsonMap)?.critical_when, "all_agree")}
                  onChange={(e) => updateDefaultPolicy("severities.critical_when", e.target.value)}>
                  <option value="all_agree">All methods agree</option><option value="min_agree">Minimum methods agree</option>
                </select></label>
                <label><span>Warning when</span><select
                  value={str(((defaultsDraft.alert_policy as JsonMap)?.severities as JsonMap)?.warning_when, "min_agree")}
                  onChange={(e) => updateDefaultPolicy("severities.warning_when", e.target.value)}>
                  <option value="min_agree">Minimum methods agree</option><option value="any_agree">Any method agrees</option>
                </select></label>
              </div>
            </section>
          </div>
        </div>
      )}

      {!loading && tab === "series" && (
        <div className="cc-panel cc-series-panel">
          <div className="cc-section-head">
            <div>
              <h3>Per-series configuration</h3>
              <p className="cc-muted">
                Two independent worlds per series:
                <strong> Baseline</strong> (vs historical weekday/slot median) and
                <strong> Ops</strong> (point-to-point change / missing data).
                Saving writes both into <code>config/core.json</code>; Core hot-reloads on the next poll.
              </p>
            </div>
            <input
              className="cc-filter"
              placeholder="Filter series…"
              value={filter}
              onChange={(e) => setFilter(e.target.value)}
            />
          </div>

          <div className="cc-callout">
            <strong>Why it felt like Baseline defaults always win</strong>
            <span>
              The old Series tab only edited Ops spike %. Baseline thresholds live under
              <code>series.&lt;ID&gt;.detectors</code>. If a series has explicit high/low %, changing the
              Baseline tab defaults does nothing for that series — edit the Baseline columns here instead.
            </span>
          </div>

          <h4 className="cc-subhead">Baseline detectors (per series)</h4>
          <div className="table-wrap">
            <table className="data-table cc-dense">
              <thead>
                <tr>
                  <th>Series</th>
                  <th>On</th>
                  <th>L1 high%</th>
                  <th>L1 low%</th>
                  <th>L2 z≥</th>
                  <th>Min agree</th>
                  <th>Warn hits</th>
                  <th>Crit hits</th>
                  <th>Effective</th>
                  <th></th>
                </tr>
              </thead>
              <tbody>
                {seriesIds.map((sid) => {
                  const row = (seriesDraft[sid] || {}) as JsonMap;
                  const det = (row.detectors as JsonMap) || {};
                  const l1 = (det.l1_pct as JsonMap) || {};
                  const l2 = (det.l2_robust_z as JsonMap) || {};
                  const pol = (row.alert_policy as JsonMap) || {};
                  const effHigh = num(l1.high_pct, defHigh);
                  const effLow = num(l1.low_pct, defLow);
                  const effZ = num(l2.z_threshold, defZ);
                  const hasOverride =
                    l1.high_pct != null || l1.low_pct != null || l2.z_threshold != null ||
                    pol.min_methods_agree != null;
                  return (
                    <tr key={"bl-" + sid}>
                      <td><code>{sid}</code></td>
                      <td>
                        <input
                          type="checkbox"
                          checked={bool(row.enabled, true)}
                          onChange={(e) => setSeriesEnabled(sid, e.target.checked)}
                        />
                      </td>
                      <td>
                        <input
                          type="number"
                          value={effHigh}
                          onChange={(e) => updateSeriesDetector(sid, "l1_pct", "high_pct", Number(e.target.value))}
                        />
                      </td>
                      <td>
                        <input
                          type="number"
                          value={effLow}
                          onChange={(e) => updateSeriesDetector(sid, "l1_pct", "low_pct", Number(e.target.value))}
                        />
                      </td>
                      <td>
                        <input
                          type="number"
                          step="0.1"
                          value={effZ}
                          onChange={(e) => updateSeriesDetector(sid, "l2_robust_z", "z_threshold", Number(e.target.value))}
                        />
                      </td>
                      <td>
                        <input
                          type="number"
                          value={num(pol.min_methods_agree, minAgree)}
                          onChange={(e) => updateSeriesPolicy(sid, "min_methods_agree", Number(e.target.value))}
                        />
                      </td>
                      <td>
                        <input
                          type="number"
                          value={num(pol.warn_after_hits, 1)}
                          onChange={(e) => updateSeriesPolicy(sid, "warn_after_hits", Number(e.target.value))}
                        />
                      </td>
                      <td>
                        <input
                          type="number"
                          value={num(pol.critical_after_hits, 2)}
                          onChange={(e) => updateSeriesPolicy(sid, "critical_after_hits", Number(e.target.value))}
                        />
                      </td>
                      <td className="muted">
                        {hasOverride ? (
                          <span className="cc-tag override">override</span>
                        ) : (
                          <span className="cc-tag inherit">inherit</span>
                        )}
                        <div className="cc-eff">{effHigh}% / {effLow}% / z{effZ}</div>
                      </td>
                      <td>
                        <button
                          type="button"
                          className="cc-btn ghost tiny"
                          title="Remove explicit baseline thresholds so global defaults apply"
                          onClick={() => inheritSeriesFromDefaults(sid)}
                        >
                          Use defaults
                        </button>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>

          <h4 className="cc-subhead">Ops overrides (point-to-point, per series)</h4>
          <p className="cc-muted">Empty cells inherit the global Ops thresholds from the Ops tab.</p>
          <div className="table-wrap">
            <table className="data-table cc-dense">
              <thead>
                <tr>
                  <th>Series</th>
                  <th>Ops high%</th>
                  <th>Ops low%</th>
                  <th>Ops crit%</th>
                  <th>Warn hits</th>
                  <th>Crit hits</th>
                  <th>Source</th>
                </tr>
              </thead>
              <tbody>
                {seriesIds.map((sid) => {
                  const row = overridesDraft[sid] || {};
                  const opc = (row.point_change as JsonMap) || {};
                  const inherited =
                    opc.high_pct == null && opc.low_pct == null && opc.critical_pct == null;
                  return (
                    <tr key={"ops-" + sid}>
                      <td><code>{sid}</code></td>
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
                          onChange={(e) => updateOverridePct(sid, "warn_after_hits", Number(e.target.value))}
                        />
                      </td>
                      <td>
                        <input
                          type="number"
                          value={num(opc.critical_after_hits, pcCritHits)}
                          onChange={(e) => updateOverridePct(sid, "critical_after_hits", Number(e.target.value))}
                        />
                      </td>
                      <td className="muted">
                        {inherited ? (
                          <span className="cc-tag inherit">global ops</span>
                        ) : (
                          <span className="cc-tag override">override</span>
                        )}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {!loading && tab === "advanced" && (
        <div className="cc-panel">
          <h3>Hard rules</h3>
          <div className="cc-grid">
            <label>
              <span>Hard rules enabled</span>
              <input type="checkbox" checked={hardEnabled} onChange={(e) => setHardEnabled(e.target.checked)} />
            </label>
            <label>
              <span>ZERO rule</span>
              <input type="checkbox" checked={hardZeroEnabled} onChange={(e) => setHardZeroEnabled(e.target.checked)} />
            </label>
            <label>
              <span>ZERO relative to median</span>
              <input type="number" step="0.001" value={hardZeroRel} onChange={(e) => setHardZeroRel(Number(e.target.value))} />
            </label>
            <label>
              <span>CLIP rule</span>
              <input type="checkbox" checked={hardClipEnabled} onChange={(e) => setHardClipEnabled(e.target.checked)} />
            </label>
            <label>
              <span>CLIP max × median/max</span>
              <input type="number" step="0.1" value={hardClipMult} onChange={(e) => setHardClipMult(Number(e.target.value))} />
            </label>
          </div>

          <h3>Drift (slow trend)</h3>
          <div className="cc-grid">
            <label>
              <span>Enabled</span>
              <input type="checkbox" checked={driftEnabled} onChange={(e) => setDriftEnabled(e.target.checked)} />
            </label>
            <label>
              <span>Method</span>
              <select value={driftMethod} onChange={(e) => setDriftMethod(e.target.value)}>
                <option value="ewma">ewma</option>
                <option value="cusum">cusum</option>
                <option value="both">both</option>
              </select>
            </label>
            <label>
              <span>Alpha</span>
              <input type="number" step="0.05" value={driftAlpha} onChange={(e) => setDriftAlpha(Number(e.target.value))} />
            </label>
            <label>
              <span>Z threshold</span>
              <input type="number" step="0.1" value={driftZ} onChange={(e) => setDriftZ(Number(e.target.value))} />
            </label>
            <label>
              <span>Warn after hits</span>
              <input type="number" value={driftWarnHits} onChange={(e) => setDriftWarnHits(Number(e.target.value))} />
            </label>
            <label>
              <span>Critical after hits</span>
              <input type="number" value={driftCritHits} onChange={(e) => setDriftCritHits(Number(e.target.value))} />
            </label>
          </div>

          <h3>Multi-window (critical confirmation)</h3>
          <div className="cc-grid">
            <label>
              <span>Enabled</span>
              <input type="checkbox" checked={mwEnabled} onChange={(e) => setMwEnabled(e.target.checked)} />
            </label>
            <label>
              <span>Short slots</span>
              <input type="number" value={mwShort} onChange={(e) => setMwShort(Number(e.target.value))} />
            </label>
            <label>
              <span>Long slots</span>
              <input type="number" value={mwLong} onChange={(e) => setMwLong(Number(e.target.value))} />
            </label>
            <label>
              <span>Min short breaches</span>
              <input type="number" value={mwMinShort} onChange={(e) => setMwMinShort(Number(e.target.value))} />
            </label>
            <label>
              <span>Min long breaches</span>
              <input type="number" value={mwMinLong} onChange={(e) => setMwMinLong(Number(e.target.value))} />
            </label>
          </div>
        </div>
      )}

      {!loading && tab === "feedback" && (
        <div className="cc-panel">
          <h3>Feedback store</h3>
          <div className="cc-grid">
            <label>
              <span>Enabled</span>
              <input type="checkbox" checked={fbEnabled} onChange={(e) => setFbEnabled(e.target.checked)} />
            </label>
            <label>
              <span>Require note for FP</span>
              <input type="checkbox" checked={fbRequireNote} onChange={(e) => setFbRequireNote(e.target.checked)} />
            </label>
          </div>

          <h3>Auto-tune from feedback rates</h3>
          <div className="cc-grid">
            <label>
              <span>Tune enabled</span>
              <input type="checkbox" checked={tuneEnabled} onChange={(e) => setTuneEnabled(e.target.checked)} />
            </label>
            <label>
              <span>Min labels / series</span>
              <input type="number" value={tuneMinLabels} onChange={(e) => setTuneMinLabels(Number(e.target.value))} />
            </label>
            <label>
              <span>FP + Expected rate to widen</span>
              <input type="number" step="0.05" min={0} max={1} value={tuneFpWiden} onChange={(e) => setTuneFpWiden(Number(e.target.value))} />
            </label>
            <label>
              <span>Widen factor</span>
              <input type="number" step="0.05" value={tuneWidenFactor} onChange={(e) => setTuneWidenFactor(Number(e.target.value))} />
            </label>
          </div>
          <p className="cc-muted">
            Widening treats False Positive + Expected as non-actionable noise. The FP share shown in the plan is false_positive / classified labels (false_positive + true_positive + expected); unknown labels are excluded. Tightening requires a low FP rate and a high True Positive rate.
          </p>
          <p className="cc-muted">
            Save tune parameters with <strong>Save all tabs</strong>, then run the plan below. CLI also available:
            <code>run_core.py tune-feedback --dry-run</code>
          </p>
          <div className="cc-actions" style={{ marginBottom: "1rem" }}>
            <button type="button" className="cc-btn ghost" disabled={saving} onClick={() => void runTunePlan(true)}>
              Preview tune plan
            </button>
            <button type="button" className="cc-btn primary" disabled={saving} onClick={() => void runTunePlan(false)}>
              Apply tune plan
            </button>
          </div>

          <h3>Live feedback stats</h3>
          {fbStats?.stats ? (
            <div className="cc-stats">
              <div className="cc-stat">
                <strong>{fbStats.stats.total ?? 0}</strong>
                <span>Total labels</span>
              </div>
              <div className="cc-stat">
                <strong>
                  {fbStats.stats.precision_tp_fp != null
                    ? `${(Number(fbStats.stats.precision_tp_fp) * 100).toFixed(1)}%`
                    : "—"}
                </strong>
                <span>Precision TP/(TP+FP)</span>
              </div>
              {Object.entries(fbStats.stats.by_label || {}).map(([k, v]) => (
                <div className="cc-stat" key={k}>
                  <strong>{v}</strong>
                  <span>{k}</span>
                </div>
              ))}
            </div>
          ) : (
            <p className="cc-muted">No feedback stats yet — label alerts from Core monitor (TP/FP/Exp).</p>
          )}

          {fbStats?.tune && !fbStats.tune.error && (
            <>
              <h3>
                Suggested tune plan{" "}
                <span className="cc-muted">
                  ({fbStats.tune.change_count ?? 0} changes / {fbStats.tune.skip_count ?? 0} skipped)
                </span>
              </h3>
              <div className="table-wrap">
                <table className="data-table">
                  <thead>
                    <tr>
                      <th>Series</th>
                      <th>Action</th>
                      <th>FP share</th>
                      <th>Noise rate (FP + Exp)</th>
                      <th>Samples</th>
                    </tr>
                  </thead>
                  <tbody>
                    {(fbStats.tune.changes || []).length === 0 ? (
                      <tr>
                        <td colSpan={5} className="table-empty">
                          No series ready for tune (need more labels).
                        </td>
                      </tr>
                    ) : (
                      (fbStats.tune.changes || []).map((ch) => (
                        <tr key={String(ch.series_id)}>
                          <td>
                            <code>{String(ch.series_id)}</code>
                          </td>
                          <td>{String(ch.action)}</td>
                          <td>{String(ch.fp_rate)}</td>
                          <td>{String(ch.noise_rate ?? "—")}</td>
                          <td>{String(ch.samples)}</td>
                        </tr>
                      ))
                    )}
                  </tbody>
                </table>
              </div>
            </>
          )}

          {Array.isArray(fbStats?.recent) && fbStats!.recent!.length > 0 && (
            <>
              <h3>Recent feedback</h3>
              <div className="table-wrap">
                <table className="data-table">
                  <thead>
                    <tr>
                      <th>When</th>
                      <th>Series</th>
                      <th>Label</th>
                      <th>Note</th>
                    </tr>
                  </thead>
                  <tbody>
                    {fbStats!.recent!.slice(0, 20).map((r, i) => (
                      <tr key={i}>
                        <td>{String(r.created_at_utc || "")}</td>
                        <td>
                          <code>{String(r.series_id || "")}</code>
                        </td>
                        <td>{String(r.label || "")}</td>
                        <td>{String(r.note || "")}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </>
          )}
        </div>
      )}

      {!loading && tab === "notify" && (
        <div className="cc-panel">
          <h3>Webhook notifications</h3>
          <p className="cc-muted">
            When an alert is opened/updated at or above min severity, Core POSTs JSON to the URL (best-effort; never
            blocks detection).
          </p>
          <div className="cc-grid">
            <label>
              <span>Enabled</span>
              <input type="checkbox" checked={whEnabled} onChange={(e) => setWhEnabled(e.target.checked)} />
            </label>
            <label className="cc-wide">
              <span>URL</span>
              <input type="text" value={whUrl} onChange={(e) => setWhUrl(e.target.value)} placeholder="https://…" />
            </label>
            <label>
              <span>Min severity</span>
              <select value={whMinSev} onChange={(e) => setWhMinSev(e.target.value)}>
                <option value="critical">critical</option>
                <option value="warning">warning</option>
                <option value="info">info</option>
              </select>
            </label>
            <label>
              <span>Timeout (s)</span>
              <input type="number" value={whTimeout} onChange={(e) => setWhTimeout(Number(e.target.value))} />
            </label>
            <label>
              <span>Include detail JSON</span>
              <input
                type="checkbox"
                checked={whIncludeDetail}
                onChange={(e) => setWhIncludeDetail(e.target.checked)}
              />
            </label>
          </div>
          <p className="cc-muted">
            Save webhook settings first, then send a synthetic critical test payload.
          </p>

          <h3>Scheduled retention maintenance</h3>
          <p className="cc-muted">
            Automatic cleanup is disabled by default. Enable it only after reviewing the retention windows in core.json.
            The worker records the last successful run so restarts do not trigger a purge every cycle.
          </p>
          <div className="cc-grid">
            <label>
              <span>Run retention automatically</span>
              <input
                type="checkbox"
                checked={maintenanceAutoRun}
                onChange={(e) => setMaintenanceAutoRun(e.target.checked)}
              />
            </label>
            <label>
              <span>Interval (hours)</span>
              <input
                type="number"
                min={1}
                max={8760}
                value={maintenanceIntervalHours}
                onChange={(e) => setMaintenanceIntervalHours(Math.max(1, Number(e.target.value) || 1))}
              />
            </label>
          </div>
          <div className="cc-actions">
            <button type="button" className="cc-btn primary" disabled={saving} onClick={() => void save()}>
              Save maintenance schedule
            </button>
          </div>

          <div className="cc-actions">
            <button type="button" className="cc-btn primary" disabled={saving} onClick={() => void runWebhookTest()}>
              Send test webhook
            </button>
            <button type="button" className="cc-btn ghost" disabled={saving} onClick={() => void runMaintenance(true)}>
              Maintenance preview
            </button>
            <button type="button" className="cc-btn ghost" disabled={saving} onClick={() => void runMaintenance(false)}>
              Run maintenance
            </button>
          </div>

          <h3>Webhook delivery log</h3>
          <div className="cc-grid">
            <label>
              <span>Event</span>
              <select value={notifyLogEvent} onChange={(e) => setNotifyLogEvent(e.target.value)}>
                <option value="">All events</option>
                <option value="opened">opened</option>
                <option value="updated">updated</option>
              </select>
            </label>
            <label>
              <span>Series ID</span>
              <input
                type="text"
                value={notifyLogSeries}
                onChange={(e) => setNotifyLogSeries(e.target.value)}
                placeholder="Filter by series"
              />
            </label>
            <label>
              <span>Delivery status</span>
              <select value={notifyLogOk} onChange={(e) => setNotifyLogOk(e.target.value)}>
                <option value="">All</option>
                <option value="1">Success</option>
                <option value="0">Failed</option>
              </select>
            </label>
          </div>
          <p className="cc-muted">
            Showing {notifyLog.length ? notifyLogOffset + 1 : 0}–{notifyLogOffset + notifyLog.length} of {notifyLogTotal} matching deliveries.
          </p>
          <div className="cc-actions">
            <button
              type="button"
              className="cc-btn ghost"
              disabled={notifyLogOffset <= 0}
              onClick={() => void loadNotifyLog(Math.max(0, notifyLogOffset - 30))}
            >Newer</button>
            <button
              type="button"
              className="cc-btn ghost"
              disabled={!notifyLogHasMore}
              onClick={() => void loadNotifyLog(notifyLogOffset + 30)}
            >Older</button>
            <button type="button" className="cc-btn ghost" onClick={() => void loadNotifyLog(notifyLogOffset)}>
              Refresh log
            </button>
          </div>
          <div className="table-wrap">
            <table className="data-table">
              <thead>
                <tr>
                  <th>When</th>
                  <th>Event</th>
                  <th>Series</th>
                  <th>Severity</th>
                  <th>OK</th>
                  <th>Status</th>
                </tr>
              </thead>
              <tbody>
                {notifyLog.length === 0 ? (
                  <tr>
                    <td colSpan={6} className="table-empty">No webhook deliveries logged yet.</td>
                  </tr>
                ) : (
                  notifyLog.map((row, i) => (
                    <tr key={i}>
                      <td>{String(row.created_at_utc || "")}</td>
                      <td>{String(row.event || "")}</td>
                      <td><code>{String(row.series_id || "")}</code></td>
                      <td>{String(row.severity || "")}</td>
                      <td>{Number(row.ok) === 1 ? "yes" : "no"}</td>
                      <td>{String(row.status_code ?? "—")}</td>
                    </tr>
                  ))
                )}
              </tbody>
            </table>
          </div>
        </div>
      )}

      <footer className="cc-foot">
        <AlertTriangle size={14} />
        Saving updates disk for every tab at once. Running Core loop picks up thresholds on the next poll (hot-reload).
      </footer>
    </section>
  );
}
