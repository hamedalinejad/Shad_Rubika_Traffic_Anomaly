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
  ChevronDown,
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

const BUILTIN_BASELINE_DETECTORS: JsonMap = {
  l1_pct: { enabled: true, high_pct: 15, low_pct: -20 },
  l2_robust_z: { enabled: true, z_threshold: 2.5, mad_scale: 1.4826 },
  l3_quantile: { enabled: true, low_field: "p10", high_field: "p90" },
  l4_iqr: { enabled: false, k: 1.5 },
};

const BUILTIN_BASELINE_POLICY: JsonMap = {
  enabled: true,
  min_methods_agree: 2,
  warn_after_hits: 1,
  critical_after_hits: 2,
  resolve_after_ok_hits: 2,
  severities: { warning_when: "min_agree", critical_when: "all_agree" },
};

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
  disk_engines?: JsonMap;
  engine_matches?: Record<string, boolean | null>;
  engines_match_core?: boolean | null;
  engine_snapshot_error?: string | null;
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
  effective_engines?: Record<string, JsonMap>;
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
    resource_state?: "matched" | "mismatch" | "unreported";
    configured_resources?: Record<string, string>;
    opened_resources?: Record<string, string>;
    resource_mismatches?: Record<string, { configured?: string; opened?: string }>;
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
    csv_fallback?: string;
    auto_discover?: boolean;
    runtime_status_path?: string;
    note?: string;
  };
  worker?: JsonMap;
  time?: JsonMap;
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

type TabId = "ops" | "baseline" | "series" | "advanced" | "system" | "feedback" | "notify";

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
  const [missLagSlack, setMissLagSlack] = useState(120);
  const [neverSeenWarn, setNeverSeenWarn] = useState(600);
  const [neverSeenCritical, setNeverSeenCritical] = useState(900);
  const [pcMaxGapSlots, setPcMaxGapSlots] = useState(1.5);
  const [pcZeroEpsilon, setPcZeroEpsilon] = useState(1e-12);
  const [pcAlertZeroTransition, setPcAlertZeroTransition] = useState(true);
  const [pcZeroTransitionCritical, setPcZeroTransitionCritical] = useState(false);
  const [flatlineEnabled, setFlatlineEnabled] = useState(false);
  const [flatlineWarnHits, setFlatlineWarnHits] = useState(5);
  const [flatlineCriticalHits, setFlatlineCriticalHits] = useState(10);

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
  const [hardZeroAbsEpsilon, setHardZeroAbsEpsilon] = useState(1);
  const [hardZeroMinMedian, setHardZeroMinMedian] = useState(100);
  const [hardZeroSeverity, setHardZeroSeverity] = useState("critical");
  const [hardClipEnabled, setHardClipEnabled] = useState(true);
  const [hardClipMult, setHardClipMult] = useState(3);
  const [hardClipSeverity, setHardClipSeverity] = useState("critical");
  const [driftEnabled, setDriftEnabled] = useState(true);
  const [driftMethod, setDriftMethod] = useState("ewma");
  const [driftAlpha, setDriftAlpha] = useState(0.2);
  const [driftZ, setDriftZ] = useState(3);
  const [driftWarnHits, setDriftWarnHits] = useState(3);
  const [driftCritHits, setDriftCritHits] = useState(6);
  const [driftCusumK, setDriftCusumK] = useState(0.5);
  const [driftCusumH, setDriftCusumH] = useState(5);
  const [driftMinMedian, setDriftMinMedian] = useState(100);
  const [driftScaleFloorRatio, setDriftScaleFloorRatio] = useState(0.02);
  const [driftResolveOkHits, setDriftResolveOkHits] = useState(3);
  const [mwEnabled, setMwEnabled] = useState(true);
  const [mwShort, setMwShort] = useState(2);
  const [mwLong, setMwLong] = useState(6);
  const [mwMinShort, setMwMinShort] = useState(2);
  const [mwMinLong, setMwMinLong] = useState(3);
  const [mwApplySeverity, setMwApplySeverity] = useState("critical");
  const [mwApplyDirections, setMwApplyDirections] = useState<string[]>([]);
  const [workerDraft, setWorkerDraft] = useState<JsonMap>({});
  const [timeDraft, setTimeDraft] = useState<JsonMap>({});
  const [baselineDraft, setBaselineDraft] = useState<JsonMap>({});
  const [mappingCandidate, setMappingCandidate] = useState("");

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
    setMissLagSlack(num(miss.lag_slack_seconds, 120));
    setNeverSeenWarn(num(miss.never_seen_warn_after_seconds, 600));
    setNeverSeenCritical(num(miss.never_seen_critical_after_seconds, 900));
    setPcMaxGapSlots(num(pc.max_comparison_gap_slots, 1.5));
    setPcZeroEpsilon(num(pc.zero_epsilon, 1e-12));
    setPcAlertZeroTransition(bool(pc.alert_zero_transition, true));
    setPcZeroTransitionCritical(bool(pc.zero_transition_critical, false));
    const flatline = (ops.flatline || {}) as JsonMap;
    setFlatlineEnabled(bool(flatline.enabled, false));
    setFlatlineWarnHits(num(flatline.warn_after_hits, 5));
    setFlatlineCriticalHits(num(flatline.critical_after_hits, 10));

    setBlDetectEnabled(bool(payload.baseline_detect?.enabled, true));
    // Keep the editable canonical draft separate, but initialize the visible
    // global controls from the exact effective global fallback: built-in →
    // legacy defaults → current defaults. This prevents a legacy value from
    // being displayed as a built-in value and then silently shadowed on Save.
    setDefaultsDraft((payload.defaults || {}) as JsonMap);
    setLegacySeriesDraft((payload.baseline_detect?.series || {}) as Record<string, JsonMap>);
    const legacyDefaults = (payload.baseline_detect?.defaults || {}) as JsonMap;
    const legacyDetectors = (legacyDefaults.detectors || {}) as JsonMap;
    const legacyPolicy = (legacyDefaults.alert_policy || {}) as JsonMap;
    const canonicalDetectors = (payload.defaults?.detectors || {}) as JsonMap;
    const canonicalPolicy = (payload.defaults?.alert_policy || {}) as JsonMap;
    const effectiveDefaultDetectors = mergeJsonMaps(
      mergeJsonMaps(BUILTIN_BASELINE_DETECTORS, legacyDetectors), canonicalDetectors,
    );
    const effectiveDefaultPolicy = mergeJsonMaps(
      mergeJsonMaps(BUILTIN_BASELINE_POLICY, legacyPolicy), canonicalPolicy,
    );
    const l1 = (effectiveDefaultDetectors.l1_pct || {}) as JsonMap;
    const l2 = (effectiveDefaultDetectors.l2_robust_z || {}) as JsonMap;
    setDefHigh(num(l1.high_pct, 15));
    setDefLow(num(l1.low_pct, -20));
    setDefZ(num(l2.z_threshold, 2.5));
    setMinAgree(num(effectiveDefaultPolicy.min_methods_agree, 2));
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
    setHardZeroAbsEpsilon(num(zero.abs_epsilon, 1));
    setHardZeroMinMedian(num(zero.min_median, 100));
    setHardZeroSeverity(str(zero.severity, "critical"));
    setHardClipEnabled(bool(clip.enabled, true));
    setHardClipMult(num(clip.max_multiplier, 3));
    setHardClipSeverity(str(clip.severity, "critical"));

    const drift = payload.drift || {};
    setDriftOverridesDraft((drift.series_overrides || {}) as Record<string, JsonMap>);
    setDriftEnabled(bool(drift.enabled, true));
    setDriftMethod(str(drift.method, "ewma"));
    setDriftAlpha(num(drift.alpha, 0.2));
    setDriftZ(num(drift.z_threshold, 3));
    setDriftWarnHits(num(drift.warn_after_hits, 3));
    setDriftCritHits(num(drift.critical_after_hits, 6));
    setDriftCusumK(num(drift.cusum_k, 0.5));
    setDriftCusumH(num(drift.cusum_h, 5));
    setDriftMinMedian(num(drift.min_median, 100));
    setDriftScaleFloorRatio(num(drift.scale_floor_ratio, 0.02));
    setDriftResolveOkHits(num(drift.resolve_after_ok_hits, 3));

    const mw = payload.multi_window || {};
    const rawMwOverrides = (mw.series_overrides || {}) as Record<string, JsonMap>;
    const normalizedMwOverrides: Record<string, JsonMap> = {};
    for (const [sid, rawOverride] of Object.entries(rawMwOverrides)) {
      const override = { ...(rawOverride || {}) } as JsonMap;
      if (Array.isArray(override.apply_to_directions)) {
        const supported = override.apply_to_directions.map(String).filter(
          (direction) => !["MISSING", "HARD_ZERO", "HARD_CLIP"].includes(direction),
        );
        if (supported.length) override.apply_to_directions = supported;
        else delete override.apply_to_directions;
      }
      if (Object.keys(override).length) normalizedMwOverrides[sid] = override;
    }
    setMwOverridesDraft(normalizedMwOverrides);
    setMwEnabled(bool(mw.enabled, true));
    setMwShort(num(mw.short_slots, 2));
    setMwLong(num(mw.long_slots, 6));
    setMwMinShort(num(mw.min_short_breaches, 2));
    setMwMinLong(num(mw.min_long_breaches, 3));
    setMwApplySeverity(str(mw.apply_to_severity, "critical"));
    setMwApplyDirections(Array.isArray(mw.apply_to_directions) ? mw.apply_to_directions.map(String).filter((d) => !["MISSING", "HARD_ZERO", "HARD_CLIP"].includes(d)) : []);
    setWorkerDraft((payload.worker || {}) as JsonMap);
    setTimeDraft((payload.time || {}) as JsonMap);
    setBaselineDraft((payload.baseline || {}) as JsonMap);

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
        effective_engines: status.effective_engines,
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
    for (const id of Object.keys(data?.effective_series || {})) ids.add(id);
    return Array.from(ids)
      .filter((id) => !q || id.toLowerCase().includes(q))
      .sort();
  }, [seriesDraft, overridesDraft, legacySeriesDraft, data?.baseline?.panel_map, data?.effective_series, filter]);

  const seriesOverview = useMemo(() => {
    let configured = 0;
    let enabled = 0;
    let custom = 0;
    let corePending = 0;
    for (const sid of seriesIds) {
      const effective = data?.effective_series?.[sid];
      if (effective?.configured) configured += 1;
      if (effective?.enabled) enabled += 1;
      const maps = [
        seriesDraft[sid], legacySeriesDraft[sid], overridesDraft[sid],
        hardOverridesDraft[sid], driftOverridesDraft[sid], mwOverridesDraft[sid],
      ];
      if (maps.some((value) => value && Object.keys(value).length > 0)) custom += 1;
      const confirmed = effective?.runtime_state === "synced"
        && effective?.matches_core === true
        && effective?.engines_match_core === true;
      if (effective?.configured && !confirmed) corePending += 1;
    }
    return { total: seriesIds.length, configured, enabled, custom, corePending };
  }, [
    seriesIds, data?.effective_series, seriesDraft, legacySeriesDraft,
    overridesDraft, hardOverridesDraft, driftOverridesDraft, mwOverridesDraft,
  ]);

  const updateOpsOverride = (sid: string, section: string, field: string, value: unknown) => {
    setOverridesDraft((prev) => {
      const row = { ...(prev[sid] || {}) };
      if (section === "root") {
        if (value === null || value === undefined) delete row[field];
        else row[field] = value;
      } else {
        const block = { ...((row[section] as JsonMap) || {}) };
        if (value === null || value === undefined) delete block[field];
        else block[field] = value;
        if (Object.keys(block).length) row[section] = block;
        else delete row[section];
      }
      if (Object.keys(row).length) return { ...prev, [sid]: row };
      const next = { ...prev };
      delete next[sid];
      return next;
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
    const legacyEnabled = (legacySeriesDraft[sid] || {}).enabled;
    setSeriesDraft((prev) => {
      const current = { ...(prev[sid] || {}) } as JsonMap;
      // An explicit enabled flag registers an otherwise new/unconfigured
      // collector series with Core, while removing policy blocks makes every
      // detector and threshold inherit from the canonical global defaults.
      delete current.detectors;
      delete current.alert_policy;
      current.enabled = bool(current.enabled, bool(legacyEnabled, true));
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
        worker: { ...(data?.worker || {}), ...workerDraft },
        time: { ...(data?.time || {}), ...timeDraft },
        baseline: { ...(data?.baseline || {}), ...baselineDraft },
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
            max_comparison_gap_slots: pcMaxGapSlots,
            zero_epsilon: pcZeroEpsilon,
            alert_zero_transition: pcAlertZeroTransition,
            zero_transition_critical: pcZeroTransitionCritical,
          },
          missing_data: {
            ...((data?.ops_monitor?.missing_data as JsonMap) || {}),
            warn_after_missed_slots: missWarn,
            critical_after_missed_slots: missCrit,
            lag_slack_seconds: missLagSlack,
            never_seen_warn_after_seconds: neverSeenWarn,
            never_seen_critical_after_seconds: neverSeenCritical,
          },
          flatline: {
            ...((data?.ops_monitor?.flatline as JsonMap) || {}),
            enabled: flatlineEnabled,
            warn_after_hits: flatlineWarnHits,
            critical_after_hits: flatlineCriticalHits,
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
            abs_epsilon: hardZeroAbsEpsilon,
            min_median: hardZeroMinMedian,
            severity: hardZeroSeverity,
          },
          clip: {
            ...(((data?.hard_rules || {}).clip as JsonMap) || {}),
            enabled: hardClipEnabled,
            max_multiplier: hardClipMult,
            severity: hardClipSeverity,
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
          cusum_k: driftCusumK,
          cusum_h: driftCusumH,
          min_median: driftMinMedian,
          scale_floor_ratio: driftScaleFloorRatio,
          resolve_after_ok_hits: driftResolveOkHits,
        },
        multi_window: {
          ...(data?.multi_window || {}),
          enabled: mwEnabled,
          series_overrides: mwOverridesDraft,
          short_slots: mwShort,
          long_slots: mwLong,
          min_short_breaches: mwMinShort,
          min_long_breaches: mwMinLong,
          apply_to_severity: mwApplySeverity,
          apply_to_directions: mwApplyDirections.length ? mwApplyDirections : null,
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
      await load();
      // load() refreshes the generic GET state; restore the precise save
      // response afterward so construction-time restart requirements remain
      // visible instead of being overwritten by a generic hot-reload note.
      setInfo(
        payload.note_reload ||
          "Saved. Core hot-reloads on next cycle — no process restart needed.",
      );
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

  const legacyGlobalBaseline = (data?.baseline_detect?.defaults || {}) as JsonMap;
  const effectiveGlobalBaselineDetectors = mergeJsonMaps(
    mergeJsonMaps(
      BUILTIN_BASELINE_DETECTORS,
      (legacyGlobalBaseline.detectors || {}) as JsonMap,
    ),
    (defaultsDraft.detectors || {}) as JsonMap,
  );
  const effectiveGlobalBaselinePolicy = mergeJsonMaps(
    mergeJsonMaps(
      BUILTIN_BASELINE_POLICY,
      (legacyGlobalBaseline.alert_policy || {}) as JsonMap,
    ),
    (defaultsDraft.alert_policy || {}) as JsonMap,
  );
  const globalL1 = (effectiveGlobalBaselineDetectors.l1_pct || {}) as JsonMap;
  const globalL2 = (effectiveGlobalBaselineDetectors.l2_robust_z || {}) as JsonMap;
  const globalL3 = (effectiveGlobalBaselineDetectors.l3_quantile || {}) as JsonMap;
  const globalL4 = (effectiveGlobalBaselineDetectors.l4_iqr || {}) as JsonMap;
  const globalSeverities = (effectiveGlobalBaselinePolicy.severities || {}) as JsonMap;

  const tabs: Array<{ id: TabId; label: string; icon: ReactNode }> = [
    { id: "ops", label: "Ops live", icon: <Activity size={14} /> },
    { id: "baseline", label: "Baseline defaults", icon: <Shield size={14} /> },
    { id: "series", label: "Series · Baseline + Ops", icon: <SlidersHorizontal size={14} /> },
    { id: "advanced", label: "Hard / Drift / MW", icon: <Settings2 size={14} /> },
    { id: "system", label: "System", icon: <Settings2 size={14} /> },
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
                : data.config_runtime.state === "restart_required" ? "Thresholds loaded · Core restart required for database/table changes"
                  : data.config_runtime.state === "out_of_sync" ? "Saved on disk · Core is still on an older revision"
                    : data.config_runtime.state === "stale" ? "Core heartbeat is stale"
                      : data.config_runtime.state === "revision_unavailable" ? "Core runtime revision unavailable"
                        : "Core has not reported its loaded configuration"}
            </strong>
            <small>Worker PID {data.config_runtime.core_pid ?? "—"} · Last heartbeat {data.config_runtime.last_heartbeat_utc || "—"} · Last config load {data.config_runtime.config_loaded_at_utc || "—"}</small>
            {Object.keys(data.config_runtime.resource_mismatches || {}).length > 0 && (
              <div className="cc-runtime-resource-warning">
                <strong>Restart required to re-open these live resources:</strong>
                {Object.entries(data.config_runtime.resource_mismatches || {}).map(([key, values]) => (
                  <span key={key}>
                    <code>{key}</code> · configured <code>{values.configured || "—"}</code> · currently open <code>{values.opened || "—"}</code>
                  </span>
                ))}
              </div>
            )}
            {data.config_runtime.resource_state === "unreported" && (
              <small className="cc-runtime-resource-note">This Worker version does not yet report its opened database/table handles. Restart Core after deploying the upgraded Worker to enable full resource-level verification.</small>
            )}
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
        <div className="cc-panel cc-baseline-global">
          <div className="cc-section-head">
            <div><h3>Operational monitoring defaults</h3><p className="cc-muted">SPIKE compares consecutive samples; MISSING compensates for source lag; FLATLINE detects repeated unchanged values. Per-series overrides are under Series.</p></div>
            <span className="cc-pill">Independent from Baseline</span>
          </div>
          <label className="cc-toggle-card"><span><strong>Operational monitoring master</strong><small>Enables or disables all operational rules for monitored series.</small></span>
            <input type="checkbox" checked={opsEnabled} onChange={(e) => setOpsEnabled(e.target.checked)} /></label>
          <div className="cc-global-engine-grid">
            <section className="cc-engine-card">
              <header><span className="cc-engine-kicker">POINT CHANGE</span><h4>SPIKE up / down</h4></header>
              <div className="cc-field-grid">
                <label><span>Expected source lag (seconds)</span><input type="number" min="0" value={expectedLag} onChange={(e) => setExpectedLag(Number(e.target.value))} /></label>
                <label><span>High deviation (%)</span><input type="number" value={pcHigh} onChange={(e) => setPcHigh(Number(e.target.value))} /></label>
                <label><span>Low deviation (%)</span><input type="number" value={pcLow} onChange={(e) => setPcLow(Number(e.target.value))} /></label>
                <label><span>Immediate Critical at |change| (%)</span><input type="number" min="0" value={pcCrit} onChange={(e) => setPcCrit(Number(e.target.value))} /></label>
                <label><span>Warn after hits</span><input type="number" min="1" value={pcWarnHits} onChange={(e) => setPcWarnHits(Number(e.target.value))} /></label>
                <label><span>Critical after hits</span><input type="number" min="1" value={pcCritHits} onChange={(e) => setPcCritHits(Number(e.target.value))} /></label>
                <label><span>Resolve after OK hits</span><input type="number" min="1" value={pcResolveOk} onChange={(e) => setPcResolveOk(Number(e.target.value))} /></label>
                <label><span>Maximum comparison gap (slots)</span><input type="number" min="1" step="0.1" value={pcMaxGapSlots} onChange={(e) => setPcMaxGapSlots(Number(e.target.value))} /></label>
                <label><span>Zero epsilon</span><input type="number" min="0" step="any" value={pcZeroEpsilon} onChange={(e) => setPcZeroEpsilon(Number(e.target.value))} /></label>
                <label className="cc-toggle-row"><span>Alert on zero transition</span><input type="checkbox" checked={pcAlertZeroTransition} onChange={(e) => setPcAlertZeroTransition(e.target.checked)} /></label>
                <label className="cc-toggle-row"><span>Zero transition is immediate Critical</span><input type="checkbox" checked={pcZeroTransitionCritical} onChange={(e) => setPcZeroTransitionCritical(e.target.checked)} /></label>
                <p className="cc-inline-warning">Critical is triggered by either the consecutive-hit requirement or the immediate percentage threshold above. A zero transition is Warning by default unless explicitly enabled here.</p>
              </div>
            </section>
            <section className="cc-engine-card">
              <header><span className="cc-engine-kicker">MISSING DATA</span><h4>Silence / collector lag</h4></header>
              <div className="cc-field-grid">
                <label><span>Warn after missed slots</span><input type="number" min="1" value={missWarn} onChange={(e) => setMissWarn(Number(e.target.value))} /></label>
                <label><span>Critical after missed slots</span><input type="number" min="1" value={missCrit} onChange={(e) => setMissCrit(Number(e.target.value))} /></label>
                <label><span>Lag slack (seconds)</span><input type="number" min="0" value={missLagSlack} onChange={(e) => setMissLagSlack(Number(e.target.value))} /></label>
                <label><span>Never-seen warning (seconds)</span><input type="number" min="0" value={neverSeenWarn} onChange={(e) => setNeverSeenWarn(Number(e.target.value))} /></label>
                <label><span>Never-seen critical (seconds)</span><input type="number" min="0" value={neverSeenCritical} onChange={(e) => setNeverSeenCritical(Number(e.target.value))} /></label>
              </div>
            </section>
            <section className="cc-engine-card">
              <header><span className="cc-engine-kicker">FLATLINE</span><h4>Unchanged values</h4></header>
              <label className="cc-toggle-row"><span>Flatline detector enabled</span><input type="checkbox" checked={flatlineEnabled} onChange={(e) => setFlatlineEnabled(e.target.checked)} /></label>
              <div className="cc-field-grid">
                <label><span>Warn after unchanged intervals</span><input type="number" min="1" value={flatlineWarnHits} onChange={(e) => setFlatlineWarnHits(Number(e.target.value))} /></label>
                <label><span>Critical after unchanged intervals</span><input type="number" min="1" value={flatlineCriticalHits} onChange={(e) => setFlatlineCriticalHits(Number(e.target.value))} /></label>
              </div>
              <p>Disabled by default. Enable selectively for counters or traffic series where constant values are abnormal.</p>
            </section>
          </div>
        </div>
      )}
      {!loading && tab === "baseline" && (
        <div className="cc-panel cc-baseline-global">
          <div className="cc-section-head">
            <div>
              <h3>Baseline global policy</h3>
              <p className="cc-muted">
                The displayed values are the effective global fallback after built-in and legacy-global settings. Per-series legacy and current overrides can replace individual fields. Clearing a series override makes that field inherit again. The master switch below disables Baseline detection for every series.
              </p>
            </div>
            <span className="cc-pill">Field precedence: current series → legacy series → current defaults → legacy defaults → built-in</span>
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
                <input type="checkbox" checked={bool(globalL1.enabled, true)}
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
                <input type="checkbox" checked={bool(globalL2.enabled, true)}
                  onChange={(e) => updateDefaultDetector("l2_robust_z", "enabled", e.target.checked)} />
              </label>
              <div className="cc-field-grid">
                <label><span>Z threshold</span><input type="number" step="0.1" value={defZ}
                  onChange={(e) => { const v = Number(e.target.value); setDefZ(v); updateDefaultDetector("l2_robust_z", "z_threshold", v); }} /></label>
                <label><span>MAD scale</span><input type="number" step="0.01"
                  value={num(globalL2.mad_scale, 1.4826)}
                  onChange={(e) => updateDefaultDetector("l2_robust_z", "mad_scale", Number(e.target.value))} /></label>
              </div>
              <p>Uses median absolute deviation (MAD), not standard deviation.</p>
            </section>

            <section className="cc-engine-card">
              <header><span className="cc-engine-kicker">LAYER 3</span><h4>Quantile bounds</h4></header>
              <label className="cc-toggle-row"><span>Detector enabled</span>
                <input type="checkbox" checked={bool(globalL3.enabled, true)}
                  onChange={(e) => updateDefaultDetector("l3_quantile", "enabled", e.target.checked)} />
              </label>
              <div className="cc-field-grid">
                <label><span>Lower field</span><select value={str(globalL3.low_field, "p10")}
                  onChange={(e) => updateDefaultDetector("l3_quantile", "low_field", e.target.value)}>
                  {["min", "p10", "p25", "median"].map((v) => <option key={v} value={v}>{v}</option>)}
                </select></label>
                <label><span>Upper field</span><select value={str(globalL3.high_field, "p90")}
                  onChange={(e) => updateDefaultDetector("l3_quantile", "high_field", e.target.value)}>
                  {["median", "p75", "p90", "max"].map((v) => <option key={v} value={v}>{v}</option>)}
                </select></label>
              </div>
              <p>Uses the selected lower and upper historical quantile fields.</p>
            </section>

            <section className="cc-engine-card">
              <header><span className="cc-engine-kicker">LAYER 4</span><h4>IQR fence</h4></header>
              <label className="cc-toggle-row"><span>Detector enabled</span>
                <input type="checkbox" checked={bool(globalL4.enabled, false)}
                  onChange={(e) => updateDefaultDetector("l4_iqr", "enabled", e.target.checked)} />
              </label>
              <label><span>IQR multiplier (k)</span><input type="number" min={0.1} step={0.1}
                value={num(globalL4.k, 1.5)}
                onChange={(e) => updateDefaultDetector("l4_iqr", "k", Number(e.target.value))} /></label>
              <p>Flags values outside the configured interquartile range fence.</p>
            </section>

            <section className="cc-engine-card cc-engine-card-wide">
              <header><span className="cc-engine-kicker">DECISION POLICY</span><h4>Agreement and alert persistence</h4></header>
              <label className="cc-toggle-row"><span>Baseline alert policy enabled</span>
                <input type="checkbox" checked={bool(effectiveGlobalBaselinePolicy.enabled, true)}
                  onChange={(e) => updateDefaultPolicy("enabled", e.target.checked)} />
              </label>
              <div className="cc-field-grid cc-policy-grid">
                <label><span>Minimum methods agreeing</span><input type="number" min={1} max={4} value={minAgree}
                  onChange={(e) => { const v = Number(e.target.value); setMinAgree(v); updateDefaultPolicy("min_methods_agree", v); }} /></label>
                <label><span>Cooldown slots</span><input type="number" min={0}
                  value={num(effectiveGlobalBaselinePolicy.cooldown_slots, 0)}
                  onChange={(e) => updateDefaultPolicy("cooldown_slots", Number(e.target.value))} /></label>
                <label><span>Warn after hits</span><input type="number" min={1}
                  value={num(effectiveGlobalBaselinePolicy.warn_after_hits, 1)}
                  onChange={(e) => updateDefaultPolicy("warn_after_hits", Number(e.target.value))} /></label>
                <label><span>Critical after hits</span><input type="number" min={1}
                  value={num(effectiveGlobalBaselinePolicy.critical_after_hits, 2)}
                  onChange={(e) => updateDefaultPolicy("critical_after_hits", Number(e.target.value))} /></label>
                <label><span>Resolve after OK hits</span><input type="number" min={1}
                  value={num(effectiveGlobalBaselinePolicy.resolve_after_ok_hits, 2)}
                  onChange={(e) => updateDefaultPolicy("resolve_after_ok_hits", Number(e.target.value))} /></label>
                <label><span>Critical when</span><select
                  value={str(globalSeverities.critical_when, "all_agree")}
                  onChange={(e) => updateDefaultPolicy("severities.critical_when", e.target.value)}>
                  <option value="all_agree">All methods agree</option><option value="min_agree">Minimum methods agree</option>
                </select></label>
                <label><span>Warning when</span><select
                  value={str(globalSeverities.warning_when, "min_agree")}
                  onChange={(e) => updateDefaultPolicy("severities.warning_when", e.target.value)}>
                  <option value="min_agree">Minimum methods agree</option><option value="any_agree">Any method agrees</option>
                </select></label>
              </div>
            </section>
          </div>
        </div>
      )}


      {!loading && tab === "series" && (
        <div className="cc-panel cc-series-panel cc-series-v3">
          <div className="cc-section-head">
            <div>
              <h3>Per-series effective configuration</h3>
              <p className="cc-muted">
                Effective values are merged field-by-field in this exact order: built-in fallback → legacy global defaults → global Defaults → legacy per-series values → current per-series override. A higher layer overrides only the fields it defines; the remaining fields continue to inherit from lower layers.
              </p>
            </div>
            <input
              className="cc-filter"
              placeholder="Search series ID…"
              value={filter}
              onChange={(e) => setFilter(e.target.value)}
            />
          </div>

          <div className="cc-series-overview" aria-label="Series configuration summary">
            <div className="cc-series-stat"><strong>{seriesOverview.total}</strong><span>Monitored series</span></div>
            <div className="cc-series-stat"><strong>{seriesOverview.enabled}/{seriesOverview.configured}</strong><span>Baseline active / configured</span></div>
            <div className="cc-series-stat"><strong>{seriesOverview.custom}</strong><span>Series with explicit overrides</span></div>
            <div className="cc-series-stat"><strong>{seriesOverview.corePending}</strong><span>Awaiting Core confirmation</span></div>
          </div>

          <div className="cc-precedence-guide">
            <div><strong>1</strong><span>Built-in fallback</span></div>
            <div><strong>2</strong><span>Legacy global defaults</span></div>
            <div><strong>3</strong><span>Global defaults</span></div>
            <div><strong>4</strong><span>Legacy series values</span></div>
            <div><strong>5</strong><span>Current series override</span></div>
            <div><strong>6</strong><span>Core runtime revision</span></div>
          </div>

          {!blDetectEnabled && (
            <div className="cc-inline-warning">
              Baseline detection master is OFF. All per-series Baseline settings are saved but no Baseline detector is executed.
              Enable it in the Baseline defaults tab to activate the per-series policies.
            </div>
          )}

          <div className="cc-series-cards">
            {seriesIds.map((sid) => {
              const row = (seriesDraft[sid] || {}) as JsonMap;
              const explicitDetectors = (row.detectors as JsonMap) || {};
              const explicitPolicy = (row.alert_policy as JsonMap) || {};
              const legacyRow = (legacySeriesDraft[sid] || {}) as JsonMap;
              const legacyDetectors = (legacyRow.detectors as JsonMap) || {};
              const legacyPolicy = (legacyRow.alert_policy as JsonMap) || {};
              const legacyDefaults = (data?.baseline_detect?.defaults || {}) as JsonMap;
              const legacyDefaultDetectors = (legacyDefaults.detectors as JsonMap) || {};
              const legacyDefaultPolicy = (legacyDefaults.alert_policy as JsonMap) || {};
              const globalDetectors = (defaultsDraft.detectors as JsonMap) || {};
              const globalPolicy = (defaultsDraft.alert_policy as JsonMap) || {};
              let effectiveDetectors = mergeJsonMaps(BUILTIN_BASELINE_DETECTORS, legacyDefaultDetectors);
              effectiveDetectors = mergeJsonMaps(effectiveDetectors, globalDetectors);
              effectiveDetectors = mergeJsonMaps(effectiveDetectors, legacyDetectors);
              effectiveDetectors = mergeJsonMaps(effectiveDetectors, explicitDetectors);
              let effectivePolicy = mergeJsonMaps(BUILTIN_BASELINE_POLICY, legacyDefaultPolicy);
              effectivePolicy = mergeJsonMaps(effectivePolicy, globalPolicy);
              effectivePolicy = mergeJsonMaps(effectivePolicy, legacyPolicy);
              effectivePolicy = mergeJsonMaps(effectivePolicy, explicitPolicy);
              const l1 = (effectiveDetectors.l1_pct as JsonMap) || {};
              const l2 = (effectiveDetectors.l2_robust_z as JsonMap) || {};
              const l3 = (effectiveDetectors.l3_quantile as JsonMap) || {};
              const l4 = (effectiveDetectors.l4_iqr as JsonMap) || {};
              const severities = (effectivePolicy.severities as JsonMap) || {};
              const enabledBaselineDetectorCount = [
                bool(l1.enabled, true),
                bool(l2.enabled, true),
                bool(l3.enabled, true),
                bool(l4.enabled, false),
              ].filter(Boolean).length;
              const requiredBaselineVotes = Math.max(1, Math.trunc(num(effectivePolicy.min_methods_agree, minAgree)));
              const warningWhen = str(severities.warning_when, "min_agree");
              const criticalWhen = str(severities.critical_when, "all_agree");
              // min_methods_agree is also the minimum number of EVALUABLE
              // detectors, even when warning_when=any_agree.
              const baselineConsensusImpossible =
                enabledBaselineDetectorCount === 0 || requiredBaselineVotes > enabledBaselineDetectorCount;
              const applied = data?.effective_series?.[sid];
              const hasBaselineOverride =
                Object.keys(explicitDetectors).length > 0 ||
                Object.keys(explicitPolicy).length > 0 ||
                Object.keys(legacyDetectors).length > 0 ||
                Object.keys(legacyPolicy).length > 0;
              const hasSeriesConfig = applied?.configured === true || Object.keys(row).length > 0 || Object.keys(legacyRow).length > 0;
              const isSeriesEnabled = bool(row.enabled, bool(legacyRow.enabled, true));
              const policyEnabled = bool(effectivePolicy.enabled, true);
              const effectiveEnabled = blDetectEnabled && hasSeriesConfig && isSeriesEnabled && policyEnabled;

              const loadedEngines = data?.effective_engines?.[sid] || {};
              const savedConfig = (applied?.config || {}) as JsonMap;
              const savedDetectors = (savedConfig.detectors || {}) as JsonMap;
              const savedL1 = (savedDetectors.l1_pct || {}) as JsonMap;
              const savedL2 = (savedDetectors.l2_robust_z || {}) as JsonMap;
              const coreConfig = (applied?.core_effective?.config || {}) as JsonMap;
              const coreDetectors = (coreConfig.detectors || {}) as JsonMap;
              const coreL1 = (coreDetectors.l1_pct || {}) as JsonMap;
              const coreL2 = (coreDetectors.l2_robust_z || {}) as JsonMap;
              const sourceMap = (applied?.sources || {}) as JsonMap;
              const sourceDetectors = (sourceMap.detectors || {}) as JsonMap;
              const sourceL1 = (sourceDetectors.l1_pct || {}) as JsonMap;
              const sourceL2 = (sourceDetectors.l2_robust_z || {}) as JsonMap;
              const sourceL3 = (sourceDetectors.l3_quantile || {}) as JsonMap;
              const sourceL4 = (sourceDetectors.l4_iqr || {}) as JsonMap;
              const sourcePolicy = (sourceMap.alert_policy || {}) as JsonMap;
              const sourcePolicySeverities = (sourcePolicy.severities || {}) as JsonMap;
              const sourceLabel = (source: unknown) => {
                const value = str(source, "built-in");
                if (value === "series") return "This series";
                if (value === "defaults") return "Global defaults";
                if (value === "baseline_detect.series (legacy)") return "Legacy series";
                if (value === "baseline_detect.defaults (legacy)") return "Legacy global";
                return "Built-in fallback";
              };
              const engineMatches = (applied?.engine_matches || {}) as Record<string, boolean | null>;
              const anyEngineMismatch = Object.values(engineMatches).some((value) => value === false);
              const allEnginesMatch = applied?.engines_match_core === true;
              const runtimeState = str(applied?.runtime_state, str(data?.config_runtime?.state, "not_reported"));
              const runtimeLabel = runtimeState !== "synced"
                ? runtimeState === "restart_required" ? "CORE RESTART REQUIRED"
                  : runtimeState === "stale" ? "CORE HEARTBEAT STALE"
                    : runtimeState === "out_of_sync" ? "CORE REVISION OUT OF SYNC"
                      : "CORE NOT CONFIRMED"
                : applied?.matches_core === false || anyEngineMismatch ? "PENDING / DIFFERENT"
                  : applied?.matches_core === true && allEnginesMatch ? "ALL ENGINES APPLIED"
                    : "ENGINE STATE NOT REPORTED";
              const runtimeClass = runtimeLabel === "ALL ENGINES APPLIED" ? "is-good"
                : runtimeLabel === "PENDING / DIFFERENT" || runtimeLabel.includes("STALE")
                  || runtimeLabel.includes("OUT OF SYNC") || runtimeLabel.includes("RESTART REQUIRED")
                  ? "is-pending" : "is-unknown";

              const ops = overridesDraft[sid] || {};
              const expectedOps = ((((applied?.disk_engines || {}) as JsonMap).ops || {}) as JsonMap);
              const expectedSeriesLag = num(expectedOps.expected_lag_seconds, expectedLag);
              const expectedSeriesInterval = num(expectedOps.interval_seconds, 120);
              const opsPoint = (ops.point_change as JsonMap) || {};
              const opsMissing = (ops.missing_data as JsonMap) || {};
              const opsFlatline = (ops.flatline as JsonMap) || {};
              const hard = hardOverridesDraft[sid] || {};
              const hardZero = (hard.zero as JsonMap) || {};
              const hardClip = (hard.clip as JsonMap) || {};
              const drift = driftOverridesDraft[sid] || {};
              const mw = mwOverridesDraft[sid] || {};

              return (
                <details className="cc-series-card" key={sid}>
                  <summary className="cc-series-summary">
                    <div className="cc-series-identity">
                      <strong>{sid}</strong>
                      <small>{data?.baseline?.panel_map?.[sid] || "No mapped Baseline folder"}</small>
                    </div>
                    <div className="cc-series-summary-values">
                      <span className={effectiveEnabled ? "cc-status-chip is-good" : "cc-status-chip is-muted"}>
                        {!hasSeriesConfig ? "NO BASELINE POLICY" : effectiveEnabled ? "BASELINE ENABLED" : !blDetectEnabled ? "GLOBAL OFF" : !isSeriesEnabled ? "SERIES OFF" : "POLICY OFF"}
                      </span>
                      <span className={`cc-status-chip ${runtimeClass}`}>{runtimeLabel}</span>
                      <span className={hasBaselineOverride ? "cc-source-chip is-override" : "cc-source-chip is-inherit"}>
                        {hasBaselineOverride ? "Custom detector / policy fields" : "Inherits global detector / policy values"}
                      </span>
                      <span className="cc-series-effective-preview">
                        L1 +{num(l1.high_pct, defHigh)}% / {num(l1.low_pct, defLow)}% · Z {num(l2.z_threshold, defZ)}
                      </span>
                    </div>
                    <span className="cc-expand-label">Edit series <ChevronDown size={15} /></span>
                  </summary>

                  <div className="cc-series-card-body">
                    <div className="cc-series-toolbar">
                      <label className="cc-toggle-card">
                        <span><strong>Series enabled</strong><small>{hasSeriesConfig ? "Disabling this series excludes it from Baseline evaluation." : "Not yet registered in Core. Use “Inherit all global Baseline defaults” to register this series and execute the global policy."}</small></span>
                        <input type="checkbox" checked={isSeriesEnabled} onChange={(e) => setSeriesEnabled(sid, e.target.checked)} />
                      </label>
                      <button type="button" className="cc-btn ghost tiny" onClick={() => inheritSeriesFromDefaults(sid)}>
                        Inherit all global Baseline defaults
                      </button>
                    </div>

                    <div className="cc-effective-comparison">
                      <div>
                        <span>SAVED EFFECTIVE VALUES</span>
                        <strong>
                          {savedConfig.enabled === false ? "Disabled"
                            : savedConfig.series_id ? `L1 +${num(savedL1.high_pct, defHigh)}% / ${num(savedL1.low_pct, defLow)}% · Z ${num(savedL2.z_threshold, defZ)}`
                              : "No saved Baseline policy"}
                        </strong>
                        <small>Calculated from the current core.json on disk.</small>
                      </div>
                      <div>
                        <span>VALUES ACTUALLY LOADED IN CORE</span>
                        <strong>
                          {coreConfig.series_id
                            ? `L1 +${num(coreL1.high_pct, defHigh)}% / ${num(coreL1.low_pct, defLow)}% · Z ${num(coreL2.z_threshold, defZ)}`
                            : "Awaiting Core runtime report"}
                        </strong>
                        <small>{applied?.core_effective?.enabled === true ? "Baseline execution gate is ON" : applied?.core_effective ? "Baseline execution gate is OFF" : "Core has not published effective settings yet"}</small>
                      </div>
                    </div>

                    <details className="cc-engine-runtime-details">
                      <summary><span>Actual Core engine configuration</span><ChevronDown size={14} /></summary>
                      <div className="cc-engine-runtime-meta">
                        <span>Core revision: {data?.config_runtime?.state || "not reported"}</span>
                        <span>Heartbeat: {data?.config_runtime?.last_heartbeat_utc || "—"}</span>
                      </div>
                      <div className="cc-engine-runtime-grid">
                        {(["ops", "hard", "drift", "multi_window"] as const).map((engine) => {
                          const value = (loadedEngines[engine] || {}) as JsonMap;
                          const expected = ((applied?.disk_engines || {}) as JsonMap)[engine] as JsonMap | undefined;
                          const sync = engineMatches[engine];
                          return (
                            <section key={engine}>
                              <div className="cc-engine-runtime-title">
                                <strong>{engine.replace("_", " ").toUpperCase()}</strong>
                                <span className={"cc-runtime-engine-chip " + (sync === true ? "is-good" : sync === false ? "is-pending" : "is-unknown")}>
                                  {sync === true ? "SYNCED" : sync === false ? "DIFFERENT" : "NOT REPORTED"}
                                </span>
                              </div>
                              <small>Loaded in running Core</small>
                              <pre>{JSON.stringify(value, null, 2)}</pre>
                              {sync === false && expected && (
                                <>
                                  <small>Expected from current core.json</small>
                                  <pre>{JSON.stringify(expected, null, 2)}</pre>
                                </>
                              )}
                            </section>
                          );
                        })}
                      </div>
                      {applied?.engine_snapshot_error && <div className="cc-inline-warning">Engine comparison unavailable: {applied.engine_snapshot_error}</div>}
                      <small>Each badge compares this engine live settings with the configuration resolved by the same Core engine classes from the current core.json.</small>
                    </details>

                    <section className="cc-series-section">
                      <header><span>BASELINE DETECTORS</span><small>Blanking a value removes the override and restores inheritance.</small></header>
                      <div className="cc-series-detector-grid">
                        <article className="cc-series-engine">
                          <div className="cc-series-engine-title">
                            <strong>L1 · Percentage deviation</strong>
                            <label><input type="checkbox" checked={bool(l1.enabled, true)} onChange={(e) => updateSeriesDetector(sid, "l1_pct", "enabled", e.target.checked)} /> On</label>
                          </div>
                          <div className="cc-field-grid">
                            <label><span>High %</span><input type="number" value={String(num(l1.high_pct, defHigh))}
                              onChange={(e) => updateSeriesDetector(sid, "l1_pct", "high_pct", e.target.value === "" ? null : Number(e.target.value))} /></label>
                            <label><span>Low %</span><input type="number" value={String(num(l1.low_pct, defLow))}
                              onChange={(e) => updateSeriesDetector(sid, "l1_pct", "low_pct", e.target.value === "" ? null : Number(e.target.value))} /></label>
                          </div>
                          <small>Saved source: high {sourceLabel(sourceL1.high_pct)} · low {sourceLabel(sourceL1.low_pct)}</small>
                        </article>

                        <article className="cc-series-engine">
                          <div className="cc-series-engine-title">
                            <strong>L2 · Robust Z-score</strong>
                            <label><input type="checkbox" checked={bool(l2.enabled, true)} onChange={(e) => updateSeriesDetector(sid, "l2_robust_z", "enabled", e.target.checked)} /> On</label>
                          </div>
                          <div className="cc-field-grid">
                            <label><span>Z threshold</span><input type="number" step="0.1" value={String(num(l2.z_threshold, defZ))}
                              onChange={(e) => updateSeriesDetector(sid, "l2_robust_z", "z_threshold", e.target.value === "" ? null : Number(e.target.value))} /></label>
                            <label><span>MAD scale</span><input type="number" step="0.01" value={String(num(l2.mad_scale, 1.4826))}
                              onChange={(e) => updateSeriesDetector(sid, "l2_robust_z", "mad_scale", e.target.value === "" ? null : Number(e.target.value))} /></label>
                          </div>
                          <small>Saved source: Z {sourceLabel(sourceL2.z_threshold)}</small>
                        </article>

                        <article className="cc-series-engine">
                          <div className="cc-series-engine-title">
                            <strong>L3 · Quantile bounds</strong>
                            <label><input type="checkbox" checked={bool(l3.enabled, true)} onChange={(e) => updateSeriesDetector(sid, "l3_quantile", "enabled", e.target.checked)} /> On</label>
                          </div>
                          <div className="cc-field-grid">
                            <label><span>Lower field</span><select value={str(l3.low_field, "p10")} onChange={(e) => updateSeriesDetector(sid, "l3_quantile", "low_field", e.target.value)}>
                              {["min", "p10", "p25", "median"].map((v) => <option key={v} value={v}>{v}</option>)}
                            </select></label>
                            <label><span>Upper field</span><select value={str(l3.high_field, "p90")} onChange={(e) => updateSeriesDetector(sid, "l3_quantile", "high_field", e.target.value)}>
                              {["median", "p75", "p90", "max"].map((v) => <option key={v} value={v}>{v}</option>)}
                            </select></label>
                          </div>
                          <small>Saved source: lower {sourceLabel(sourceL3.low_field)} · upper {sourceLabel(sourceL3.high_field)}</small>
                        </article>

                        <article className="cc-series-engine">
                          <div className="cc-series-engine-title">
                            <strong>L4 · IQR fence</strong>
                            <label><input type="checkbox" checked={bool(l4.enabled, false)} onChange={(e) => updateSeriesDetector(sid, "l4_iqr", "enabled", e.target.checked)} /> On</label>
                          </div>
                          <label><span>IQR multiplier (k)</span><input type="number" step="0.1" min="0.1" value={String(num(l4.k, 1.5))}
                            onChange={(e) => updateSeriesDetector(sid, "l4_iqr", "k", e.target.value === "" ? null : Number(e.target.value))} /></label>
                          <small>Saved source: k {sourceLabel(sourceL4.k)}</small>
                        </article>
                      </div>
                    </section>

                    <section className="cc-series-section">
                      <header><span>BASELINE ALERT POLICY</span><small>These values control agreement, escalation and recovery for this series.</small></header>
                      <div className="cc-field-grid cc-policy-grid">
                        <label className="cc-toggle-row"><span>Policy enabled</span><input type="checkbox" checked={bool(effectivePolicy.enabled, true)}
                          onChange={(e) => updateSeriesPolicy(sid, "enabled", e.target.checked)} /></label>
                        <label><span>Minimum methods agreeing</span><input type="number" min="1" value={String(num(effectivePolicy.min_methods_agree, minAgree))}
                          onChange={(e) => updateSeriesPolicy(sid, "min_methods_agree", e.target.value === "" ? null : Number(e.target.value))} /></label>
                        <label><span>Cooldown slots</span><input type="number" min="0" value={String(num(effectivePolicy.cooldown_slots, 0))}
                          onChange={(e) => updateSeriesPolicy(sid, "cooldown_slots", e.target.value === "" ? null : Number(e.target.value))} /></label>
                        <label><span>Warn after hits</span><input type="number" min="1" value={String(num(effectivePolicy.warn_after_hits, 1))}
                          onChange={(e) => updateSeriesPolicy(sid, "warn_after_hits", e.target.value === "" ? null : Number(e.target.value))} /></label>
                        <label><span>Critical after hits</span><input type="number" min="1" value={String(num(effectivePolicy.critical_after_hits, 2))}
                          onChange={(e) => updateSeriesPolicy(sid, "critical_after_hits", e.target.value === "" ? null : Number(e.target.value))} /></label>
                        <label><span>Resolve after OK hits</span><input type="number" min="1" value={String(num(effectivePolicy.resolve_after_ok_hits, 2))}
                          onChange={(e) => updateSeriesPolicy(sid, "resolve_after_ok_hits", e.target.value === "" ? null : Number(e.target.value))} /></label>
                        <label><span>Critical when</span><select value={str(severities.critical_when, "all_agree")}
                          onChange={(e) => updateSeriesPolicy(sid, "severities.critical_when", e.target.value)}>
                          <option value="all_agree">All methods agree</option><option value="min_agree">Minimum methods agree</option>
                        </select></label>
                        <label><span>Warning when</span><select value={str(severities.warning_when, "min_agree")}
                          onChange={(e) => updateSeriesPolicy(sid, "severities.warning_when", e.target.value)}>
                          <option value="min_agree">Minimum methods agree</option><option value="any_agree">Any method agrees</option>
                        </select></label>
                      </div>
                      <small className="cc-field-provenance">
                        Saved sources: minimum votes {sourceLabel(sourcePolicy.min_methods_agree)} · warning hits {sourceLabel(sourcePolicy.warn_after_hits)} · critical hits {sourceLabel(sourcePolicy.critical_after_hits)} · critical rule {sourceLabel(sourcePolicySeverities.critical_when)}
                      </small>
                      {baselineConsensusImpossible && (
                        <div className="cc-inline-warning" role="alert">
                          {enabledBaselineDetectorCount === 0
                            ? "No Baseline detector is enabled. This series cannot produce Baseline anomaly alerts."
                            : `Neither Warning nor Critical can pass the minimum evaluable-method gate: min_methods_agree=${requiredBaselineVotes}, but only ${enabledBaselineDetectorCount} detector(s) are enabled. This remains true even with warning_when=any_agree, because min_methods_agree is checked before the warning consensus rule.`}
                          {" "}Enable more detectors or lower the minimum evaluable-method count. Saving an unreachable threshold does not make it executable.
                        </div>
                      )}
                      <div className="cc-policy-explainer">
                        WARNING uses the configured warning rule and consecutive-hit threshold. CRITICAL additionally requires {str(severities.critical_when, "all_agree") === "all_agree" ? "every enabled detector to return the same anomaly direction (a skipped or normal vote blocks unanimity)" : "the configured minimum number of same-direction votes"}, the Critical hit count, and any enabled short/long Multi-window confirmation.
                      </div>
                    </section>

                    <section className="cc-series-section">
                      <header><span>OPS OVERRIDE</span><small>Each rule is independently merged over the global Operational defaults.</small></header>
                      <div className="cc-field-grid">
                        <label><span>Expected source lag (s)</span><input type="number" min="0" value={String(num(ops.expected_lag_seconds, expectedSeriesLag))}
                          onChange={(e) => updateOpsOverride(sid, "root", "expected_lag_seconds", e.target.value === "" ? null : Number(e.target.value))} /></label>
                        <label><span>Series interval (s)</span><input type="number" min="30" value={String(num(ops.interval_seconds, expectedSeriesInterval))}
                          onChange={(e) => updateOpsOverride(sid, "root", "interval_seconds", e.target.value === "" ? null : Number(e.target.value))} /></label>
                      </div>
                      <h5 className="cc-mini-heading">Point-to-point change / SPIKE</h5>
                      <div className="cc-field-grid">
                        <label className="cc-toggle-row"><span>Rule enabled</span><input type="checkbox" checked={bool(opsPoint.enabled, true)} onChange={(e) => updateOpsOverride(sid, "point_change", "enabled", e.target.checked)} /></label>
                        <label><span>High %</span><input type="number" value={String(num(opsPoint.high_pct, pcHigh))} onChange={(e) => updateOpsOverride(sid, "point_change", "high_pct", e.target.value === "" ? null : Number(e.target.value))} /></label>
                        <label><span>Low %</span><input type="number" value={String(num(opsPoint.low_pct, pcLow))} onChange={(e) => updateOpsOverride(sid, "point_change", "low_pct", e.target.value === "" ? null : Number(e.target.value))} /></label>
                        <label><span>Immediate Critical at |change| (%)</span><input type="number" min="0" value={String(num(opsPoint.critical_pct, pcCrit))} onChange={(e) => updateOpsOverride(sid, "point_change", "critical_pct", e.target.value === "" ? null : Number(e.target.value))} /></label>
                        <label><span>Warn after hits</span><input type="number" min="1" value={String(num(opsPoint.warn_after_hits, pcWarnHits))} onChange={(e) => updateOpsOverride(sid, "point_change", "warn_after_hits", e.target.value === "" ? null : Number(e.target.value))} /></label>
                        <label><span>Critical after hits</span><input type="number" min="1" value={String(num(opsPoint.critical_after_hits, pcCritHits))} onChange={(e) => updateOpsOverride(sid, "point_change", "critical_after_hits", e.target.value === "" ? null : Number(e.target.value))} /></label>
                        <label><span>Resolve after OK hits</span><input type="number" min="1" value={String(num(opsPoint.resolve_after_ok_hits, pcResolveOk))} onChange={(e) => updateOpsOverride(sid, "point_change", "resolve_after_ok_hits", e.target.value === "" ? null : Number(e.target.value))} /></label>
                        <label><span>Max comparison gap (slots)</span><input type="number" min="1" step="0.1" value={String(num(opsPoint.max_comparison_gap_slots, pcMaxGapSlots))} onChange={(e) => updateOpsOverride(sid, "point_change", "max_comparison_gap_slots", e.target.value === "" ? null : Number(e.target.value))} /></label>
                        <label><span>Zero epsilon</span><input type="number" step="any" value={String(num(opsPoint.zero_epsilon, pcZeroEpsilon))} onChange={(e) => updateOpsOverride(sid, "point_change", "zero_epsilon", e.target.value === "" ? null : Number(e.target.value))} /></label>
                        <label className="cc-toggle-row"><span>Alert on zero transition</span><input type="checkbox" checked={bool(opsPoint.alert_zero_transition, pcAlertZeroTransition)} onChange={(e) => updateOpsOverride(sid, "point_change", "alert_zero_transition", e.target.checked)} /></label>
                        <label className="cc-toggle-row"><span>Zero transition is immediate Critical</span><input type="checkbox" checked={bool(opsPoint.zero_transition_critical, pcZeroTransitionCritical)} onChange={(e) => updateOpsOverride(sid, "point_change", "zero_transition_critical", e.target.checked)} /></label>
                      </div>

                      <h5 className="cc-mini-heading">Missing data / silence</h5>
                      <div className="cc-field-grid">
                        <label className="cc-toggle-row"><span>Rule enabled</span><input type="checkbox" checked={bool(opsMissing.enabled, true)} onChange={(e) => updateOpsOverride(sid, "missing_data", "enabled", e.target.checked)} /></label>
                        <label><span>Warn after missed slots</span><input type="number" min="1" value={String(num(opsMissing.warn_after_missed_slots, missWarn))} onChange={(e) => updateOpsOverride(sid, "missing_data", "warn_after_missed_slots", e.target.value === "" ? null : Number(e.target.value))} /></label>
                        <label><span>Critical after missed slots</span><input type="number" min="1" value={String(num(opsMissing.critical_after_missed_slots, missCrit))} onChange={(e) => updateOpsOverride(sid, "missing_data", "critical_after_missed_slots", e.target.value === "" ? null : Number(e.target.value))} /></label>
                        <label><span>Lag slack (s)</span><input type="number" min="0" value={String(num(opsMissing.lag_slack_seconds, missLagSlack))} onChange={(e) => updateOpsOverride(sid, "missing_data", "lag_slack_seconds", e.target.value === "" ? null : Number(e.target.value))} /></label>
                        <label><span>Never-seen warning (s)</span><input type="number" min="0" value={String(num(opsMissing.never_seen_warn_after_seconds, neverSeenWarn))} onChange={(e) => updateOpsOverride(sid, "missing_data", "never_seen_warn_after_seconds", e.target.value === "" ? null : Number(e.target.value))} /></label>
                        <label><span>Never-seen critical (s)</span><input type="number" min="0" value={String(num(opsMissing.never_seen_critical_after_seconds, neverSeenCritical))} onChange={(e) => updateOpsOverride(sid, "missing_data", "never_seen_critical_after_seconds", e.target.value === "" ? null : Number(e.target.value))} /></label>
                      </div>

                      <h5 className="cc-mini-heading">Flatline / unchanged values</h5>
                      <div className="cc-field-grid">
                        <label className="cc-toggle-row"><span>Rule enabled</span><input type="checkbox" checked={bool(opsFlatline.enabled, flatlineEnabled)} onChange={(e) => updateOpsOverride(sid, "flatline", "enabled", e.target.checked)} /></label>
                        <label><span>Warn after unchanged intervals</span><input type="number" min="1" value={String(num(opsFlatline.warn_after_hits, flatlineWarnHits))} onChange={(e) => updateOpsOverride(sid, "flatline", "warn_after_hits", e.target.value === "" ? null : Number(e.target.value))} /></label>
                        <label><span>Critical after unchanged intervals</span><input type="number" min="1" value={String(num(opsFlatline.critical_after_hits, flatlineCriticalHits))} onChange={(e) => updateOpsOverride(sid, "flatline", "critical_after_hits", e.target.value === "" ? null : Number(e.target.value))} /></label>
                        <button type="button" className="cc-btn ghost tiny" onClick={() => clearOpsOverride(sid)}>Clear all Ops overrides for this series</button>
                      </div>
                    </section>

                    <section className="cc-series-section">
                      <header><span>HARD RULES OVERRIDE</span><small>ZERO and CLIP parameters are read by the HardRulesEngine for this series.</small></header>
                      <div className="cc-field-grid">
                        <label className="cc-toggle-row"><span>ZERO enabled</span><input type="checkbox" checked={bool(hardZero.enabled, hardZeroEnabled)}
                          onChange={(e) => updateHardOverride(sid, "zero", "enabled", e.target.checked)} /></label>
                        <label><span>ZERO relative to median</span><input type="number" step="0.001" value={String(num(hardZero.relative_to_median, hardZeroRel))}
                          onChange={(e) => updateHardOverride(sid, "zero", "relative_to_median", e.target.value === "" ? null : Number(e.target.value))} /></label>
                        <label><span>ZERO absolute epsilon</span><input type="number" min="0" step="any" value={String(num(hardZero.abs_epsilon, hardZeroAbsEpsilon))}
                          onChange={(e) => updateHardOverride(sid, "zero", "abs_epsilon", e.target.value === "" ? null : Number(e.target.value))} /></label>
                        <label><span>ZERO minimum median</span><input type="number" min="0" value={String(num(hardZero.min_median, hardZeroMinMedian))}
                          onChange={(e) => updateHardOverride(sid, "zero", "min_median", e.target.value === "" ? null : Number(e.target.value))} /></label>
                        <label><span>ZERO severity</span><select value={str(hardZero.severity, hardZeroSeverity)} onChange={(e) => updateHardOverride(sid, "zero", "severity", e.target.value)}><option value="critical">Critical</option><option value="warning">Warning</option></select></label>
                        <label className="cc-toggle-row"><span>CLIP enabled</span><input type="checkbox" checked={bool(hardClip.enabled, hardClipEnabled)}
                          onChange={(e) => updateHardOverride(sid, "clip", "enabled", e.target.checked)} /></label>
                        <label><span>CLIP multiplier</span><input type="number" min="0.1" step="0.1" value={String(num(hardClip.max_multiplier, hardClipMult))}
                          onChange={(e) => updateHardOverride(sid, "clip", "max_multiplier", e.target.value === "" ? null : Number(e.target.value))} /></label>
                        <label><span>CLIP severity</span><select value={str(hardClip.severity, hardClipSeverity)} onChange={(e) => updateHardOverride(sid, "clip", "severity", e.target.value)}><option value="critical">Critical</option><option value="warning">Warning</option></select></label>
                        <button type="button" className="cc-btn ghost tiny" onClick={() => setHardOverridesDraft((prev) => { const next = { ...prev }; delete next[sid]; return next; })}>Clear Hard override</button>
                      </div>
                    </section>

                    <section className="cc-series-section">
                      <header><span>DRIFT OVERRIDE</span><small>EWMA/CUSUM slow-shift detection parameters for this series.</small></header>
                      <div className="cc-field-grid">
                        <label className="cc-toggle-row"><span>Drift enabled</span><input type="checkbox" checked={bool(drift.enabled, driftEnabled)}
                          onChange={(e) => updateDriftOverride(sid, "enabled", e.target.checked)} /></label>
                        <label><span>Method</span><select value={str(drift.method, driftMethod)} onChange={(e) => updateDriftOverride(sid, "method", e.target.value)}>
                          <option value="ewma">EWMA</option><option value="cusum">CUSUM</option><option value="both">Both</option>
                        </select></label>
                        <label><span>Alpha</span><input type="number" step="0.05" value={String(num(drift.alpha, driftAlpha))}
                          onChange={(e) => updateDriftOverride(sid, "alpha", e.target.value === "" ? null : Number(e.target.value))} /></label>
                        <label><span>Z threshold</span><input type="number" step="0.1" value={String(num(drift.z_threshold, driftZ))}
                          onChange={(e) => updateDriftOverride(sid, "z_threshold", e.target.value === "" ? null : Number(e.target.value))} /></label>
                        <label><span>CUSUM k</span><input type="number" step="0.1" value={String(num(drift.cusum_k, 0.5))}
                          onChange={(e) => updateDriftOverride(sid, "cusum_k", e.target.value === "" ? null : Number(e.target.value))} /></label>
                        <label><span>CUSUM h</span><input type="number" step="0.1" value={String(num(drift.cusum_h, 5))}
                          onChange={(e) => updateDriftOverride(sid, "cusum_h", e.target.value === "" ? null : Number(e.target.value))} /></label>
                        <label><span>Warn hits</span><input type="number" value={String(num(drift.warn_after_hits, driftWarnHits))}
                          onChange={(e) => updateDriftOverride(sid, "warn_after_hits", e.target.value === "" ? null : Number(e.target.value))} /></label>
                        <label><span>Critical hits</span><input type="number" min="1" value={String(num(drift.critical_after_hits, driftCritHits))}
                          onChange={(e) => updateDriftOverride(sid, "critical_after_hits", e.target.value === "" ? null : Number(e.target.value))} /></label>
                        <label><span>Minimum historical median</span><input type="number" min="0" value={String(num(drift.min_median, driftMinMedian))}
                          onChange={(e) => updateDriftOverride(sid, "min_median", e.target.value === "" ? null : Number(e.target.value))} /></label>
                        <label><span>Scale floor ratio</span><input type="number" min="0.000001" step="0.001" value={String(num(drift.scale_floor_ratio, driftScaleFloorRatio))}
                          onChange={(e) => updateDriftOverride(sid, "scale_floor_ratio", e.target.value === "" ? null : Number(e.target.value))} /></label>
                        <label><span>Resolve after OK hits</span><input type="number" min="1" value={String(num(drift.resolve_after_ok_hits, driftResolveOkHits))}
                          onChange={(e) => updateDriftOverride(sid, "resolve_after_ok_hits", e.target.value === "" ? null : Number(e.target.value))} /></label>
                        <button type="button" className="cc-btn ghost tiny" onClick={() => setDriftOverridesDraft((prev) => { const next = { ...prev }; delete next[sid]; return next; })}>Clear Drift override</button>
                      </div>
                    </section>

                    <section className="cc-series-section">
                      <header><span>MULTI-WINDOW OVERRIDE</span><small>Overrides the confirmation window applied before critical escalation. MISSING and HARD guards are excluded: MISSING uses age/source-lag thresholds; HARD is absolute.</small></header>
                      <div className="cc-field-grid">
                        <label><span>Short slots</span><input type="number" min="1" value={String(num(mw.short_slots, mwShort))}
                          onChange={(e) => updateMultiWindowOverride(sid, "short_slots", e.target.value === "" ? null : Number(e.target.value))} /></label>
                        <label><span>Long slots</span><input type="number" min="1" value={String(num(mw.long_slots, mwLong))}
                          onChange={(e) => updateMultiWindowOverride(sid, "long_slots", e.target.value === "" ? null : Number(e.target.value))} /></label>
                        <label><span>Minimum short breaches</span><input type="number" min="1" value={String(num(mw.min_short_breaches, mwMinShort))}
                          onChange={(e) => updateMultiWindowOverride(sid, "min_short_breaches", e.target.value === "" ? null : Number(e.target.value))} /></label>
                        <label><span>Minimum long breaches</span><input type="number" min="1" value={String(num(mw.min_long_breaches, mwMinLong))}
                          onChange={(e) => updateMultiWindowOverride(sid, "min_long_breaches", e.target.value === "" ? null : Number(e.target.value))} /></label>
                        <label><span>Apply to severity</span><select value={str(mw.apply_to_severity, mwApplySeverity)} onChange={(e) => updateMultiWindowOverride(sid, "apply_to_severity", e.target.value)}><option value="critical">Critical only</option><option value="warning">Warning and above</option></select></label>
                        <label className="cc-multi-select-label"><span>Directions (empty = all)</span>
                          <select multiple value={Array.isArray(mw.apply_to_directions) ? mw.apply_to_directions.map(String).filter((d) => !["MISSING", "HARD_ZERO", "HARD_CLIP"].includes(d)) : []} onChange={(e) => updateMultiWindowOverride(sid, "apply_to_directions", Array.from(e.currentTarget.selectedOptions).map((option) => option.value))}>
                            {["SPIKE_UP", "SPIKE_DOWN", "FLATLINE", "HIGH", "LOW", "MIXED", "DRIFT_UP", "DRIFT_DOWN"].map((direction) => <option key={direction} value={direction}>{direction}</option>)}
                          </select>
                        </label>
                        <button type="button" className="cc-btn ghost tiny" onClick={() => setMwOverridesDraft((prev) => { const next = { ...prev }; delete next[sid]; return next; })}>Clear Multi-window override</button>
                      </div>
                    </section>
                  </div>
                </details>
              );
            })}
            {seriesIds.length === 0 && <div className="cc-empty">No series match this search.</div>}
          </div>
        </div>
      )}
      {!loading && tab === "advanced" && (
        <div className="cc-panel cc-baseline-global">
          <div className="cc-section-head"><div><h3>Advanced detector engines</h3><p className="cc-muted">Hard absolute guards, slow trend detection and multi-window confirmation. Per-series overrides remain in the Series tab.</p></div><span className="cc-pill">Engine configuration</span></div>
          <div className="cc-global-engine-grid">
            <section className="cc-engine-card">
              <header><span className="cc-engine-kicker">ABSOLUTE GUARDS</span><h4>Hard rules</h4></header>
              <label className="cc-toggle-row"><span>Hard engine enabled</span><input type="checkbox" checked={hardEnabled} onChange={(e) => setHardEnabled(e.target.checked)} /></label>
              <div className="cc-subengine">
                <label className="cc-toggle-row"><span>HARD ZERO enabled</span><input type="checkbox" checked={hardZeroEnabled} onChange={(e) => setHardZeroEnabled(e.target.checked)} /></label>
                <div className="cc-field-grid">
                  <label><span>Absolute epsilon</span><input type="number" min="0" step="any" value={hardZeroAbsEpsilon} onChange={(e) => setHardZeroAbsEpsilon(Number(e.target.value))} /></label>
                  <label><span>Relative to historical median</span><input type="number" min="0" step="0.001" value={hardZeroRel} onChange={(e) => setHardZeroRel(Number(e.target.value))} /></label>
                  <label><span>Minimum historical median</span><input type="number" min="0" value={hardZeroMinMedian} onChange={(e) => setHardZeroMinMedian(Number(e.target.value))} /></label>
                  <label><span>Severity</span><select value={hardZeroSeverity} onChange={(e) => setHardZeroSeverity(e.target.value)}><option value="critical">Critical</option><option value="warning">Warning</option></select></label>
                </div>
              </div>
              <div className="cc-subengine">
                <label className="cc-toggle-row"><span>HARD CLIP enabled</span><input type="checkbox" checked={hardClipEnabled} onChange={(e) => setHardClipEnabled(e.target.checked)} /></label>
                <div className="cc-field-grid">
                  <label><span>Maximum multiplier</span><input type="number" min="0.1" step="0.1" value={hardClipMult} onChange={(e) => setHardClipMult(Number(e.target.value))} /></label>
                  <label><span>Severity</span><select value={hardClipSeverity} onChange={(e) => setHardClipSeverity(e.target.value)}><option value="critical">Critical</option><option value="warning">Warning</option></select></label>
                </div>
              </div>
            </section>
            <section className="cc-engine-card">
              <header><span className="cc-engine-kicker">SLOW TREND</span><h4>Drift / EWMA + CUSUM</h4></header>
              <label className="cc-toggle-row"><span>Drift engine enabled</span><input type="checkbox" checked={driftEnabled} onChange={(e) => setDriftEnabled(e.target.checked)} /></label>
              <div className="cc-field-grid">
                <label><span>Method</span><select value={driftMethod} onChange={(e) => setDriftMethod(e.target.value)}><option value="ewma">EWMA</option><option value="cusum">CUSUM</option><option value="both">Both</option></select></label>
                <label><span>EWMA alpha</span><input type="number" min="0" max="1" step="0.05" value={driftAlpha} onChange={(e) => setDriftAlpha(Number(e.target.value))} /></label>
                <label><span>Robust Z threshold</span><input type="number" min="0" step="0.1" value={driftZ} onChange={(e) => setDriftZ(Number(e.target.value))} /></label>
                <label><span>CUSUM k</span><input type="number" min="0" step="0.1" value={driftCusumK} onChange={(e) => setDriftCusumK(Number(e.target.value))} /></label>
                <label><span>CUSUM h</span><input type="number" min="0" step="0.1" value={driftCusumH} onChange={(e) => setDriftCusumH(Number(e.target.value))} /></label>
                <label><span>Minimum historical median</span><input type="number" min="0" value={driftMinMedian} onChange={(e) => setDriftMinMedian(Number(e.target.value))} /></label>
                <label><span>Scale floor ratio</span><input type="number" min="0.000001" step="0.001" value={driftScaleFloorRatio} onChange={(e) => setDriftScaleFloorRatio(Number(e.target.value))} /></label>
                <label><span>Warn after hits</span><input type="number" min="1" value={driftWarnHits} onChange={(e) => setDriftWarnHits(Number(e.target.value))} /></label>
                <label><span>Critical after hits</span><input type="number" min="1" value={driftCritHits} onChange={(e) => setDriftCritHits(Number(e.target.value))} /></label>
                <label><span>Resolve after OK hits</span><input type="number" min="1" value={driftResolveOkHits} onChange={(e) => setDriftResolveOkHits(Number(e.target.value))} /></label>
              </div>
            </section>
            <section className="cc-engine-card cc-engine-card-wide">
              <header><span className="cc-engine-kicker">CONFIRMATION GATE</span><h4>Multi-window</h4></header>
              <label className="cc-toggle-row"><span>Multi-window enabled</span><input type="checkbox" checked={mwEnabled} onChange={(e) => setMwEnabled(e.target.checked)} /></label>
              <div className="cc-field-grid">
                <label><span>Apply to severity</span><select value={mwApplySeverity} onChange={(e) => setMwApplySeverity(e.target.value)}><option value="critical">Critical only</option><option value="warning">Warning and above</option></select></label>
                <label><span>Short window (slots)</span><input type="number" min="1" value={mwShort} onChange={(e) => setMwShort(Number(e.target.value))} /></label>
                <label><span>Long window (slots)</span><input type="number" min="1" value={mwLong} onChange={(e) => setMwLong(Number(e.target.value))} /></label>
                <label><span>Minimum short breaches</span><input type="number" min="1" value={mwMinShort} onChange={(e) => setMwMinShort(Number(e.target.value))} /></label>
                <label><span>Minimum long breaches</span><input type="number" min="1" value={mwMinLong} onChange={(e) => setMwMinLong(Number(e.target.value))} /></label>
              </div>
              <label className="cc-multi-select-label"><span>Directions (empty = all)</span>
                <select multiple value={mwApplyDirections} onChange={(e) => setMwApplyDirections(Array.from(e.currentTarget.selectedOptions).map((option) => option.value))}>
                  {["SPIKE_UP", "SPIKE_DOWN", "FLATLINE", "HIGH", "LOW", "MIXED", "DRIFT_UP", "DRIFT_DOWN"].map((direction) => <option key={direction} value={direction}>{direction}</option>)}
                </select>
              </label>
              <p>Multi-window supports SPIKE, FLATLINE, Baseline and valid DRIFT observations only. HARD ZERO/CLIP are absolute guards; MISSING uses source lag, missed slots and never-seen grace. These three families are intentionally outside the sample-count gate.</p>
            </section>
          </div>
        </div>
      )}
      {!loading && tab === "system" && (
        <div className="cc-panel cc-system-panel">
          <div className="cc-section-head">
            <div>
              <h3>System and Baseline storage</h3>
              <p className="cc-muted">These values are read by Core or its series catalog. Worker settings are hot-reloaded on the next Core poll; Baseline path and panel-map changes rebuild the BaselineStore.</p>
            </div>
            <span className="cc-pill">Runtime configuration</span>
          </div>

          <section className="cc-system-section">
            <header><span className="cc-engine-kicker">WORKER RUNTIME</span><h4>Processing and polling</h4></header>
            <div className="cc-field-grid">
              <label><span>Poll interval (seconds)</span><input type="number" min="1" step="1"
                value={String(num(workerDraft.poll_seconds, 30))}
                onChange={(e) => setWorkerDraft((prev) => ({ ...prev, poll_seconds: Number(e.target.value) }))} /></label>
              <label><span>Batch size (points per cycle)</span><input type="number" min="1" step="1"
                value={String(num(workerDraft.batch_size, 300))}
                onChange={(e) => setWorkerDraft((prev) => ({ ...prev, batch_size: Number(e.target.value) }))} /></label>
              <label><span>Maximum processing attempts</span><input type="number" min="1" max="100" step="1"
                value={String(num(workerDraft.max_processing_attempts, 5))}
                onChange={(e) => setWorkerDraft((prev) => ({ ...prev, max_processing_attempts: Number(e.target.value) }))} /></label>
            </div>
            <p className="cc-muted">The Worker applies poll interval, batch size and maximum processing attempts when it hot-reloads core.json. The running Core heartbeat above shows when the new revision is active.</p>
          </section>

          <section className="cc-system-section">
            <header><span className="cc-engine-kicker">TIME GRID</span><h4>Monitoring interval</h4></header>
            <div className="cc-field-grid">
              <label><span>Baseline / Core slot duration (minutes)</span><input type="number" value="2" readOnly /></label>
              <label><span>Configured timezone</span><input type="text" value={str(timeDraft.timezone, "Asia/Tehran")} readOnly /></label>
              <label><span>Configured weekday start</span><input type="text" value={str(timeDraft.weekday_start, "saturday")} readOnly /></label>
            </div>
            <div className="cc-inline-warning">The Baseline feature grid is fixed to 2-minute slots, Asia/Tehran time and Saturday-first weekdays. Changing only the polling interval would shift the data away from its historical weekday/slot baseline, so these grid-defining values are locked. Per-series source cadence and lag remain configurable under Series.</div>
          </section>

          <section className="cc-system-section">
            <header><span className="cc-engine-kicker">BASELINE STORAGE</span><h4>Paths and discovery</h4></header>
            <div className="cc-field-grid">
              <label><span>Baseline root directory</span><input type="text" value={str(baselineDraft.root, "data/baseline")}
                onChange={(e) => setBaselineDraft((prev) => ({ ...prev, root: e.target.value }))} /></label>
              <label><span>Legacy single-file Parquet path</span><input type="text" value={str(baselineDraft.path, "data/baseline/baseline_current.parquet")}
                onChange={(e) => setBaselineDraft((prev) => ({ ...prev, path: e.target.value }))} /></label>
              <label><span>Legacy CSV fallback path</span><input type="text" value={str(baselineDraft.csv_fallback, "data/baseline/baseline_current.csv")}
                onChange={(e) => setBaselineDraft((prev) => ({ ...prev, csv_fallback: e.target.value }))} /></label>
              <label className="cc-toggle-row"><span>Auto-discover baseline folders</span><input type="checkbox" checked={bool(baselineDraft.auto_discover, true)}
                onChange={(e) => setBaselineDraft((prev) => ({ ...prev, auto_discover: e.target.checked }))} /></label>
            </div>
            <div className="cc-readonly-path"><span>Core runtime status file</span><code>{str(baselineDraft.runtime_status_path, "data/reports/core/baseline_runtime_status.json")}</code></div>
            <p className="cc-muted">The per-series panel map below takes precedence over automatic folder-name discovery. Change a folder only when the matching baseline files are stored in that destination.</p>
          </section>

          <section className="cc-system-section">
            <header><span className="cc-engine-kicker">SERIES → BASELINE FOLDER</span><h4>Panel map</h4></header>
            <div className="cc-map-add-row">
              <select value={mappingCandidate} onChange={(e) => setMappingCandidate(e.target.value)}>
                <option value="">Select an unmapped series…</option>
                {seriesIds.filter((sid) => !(((baselineDraft.panel_map as Record<string, string>) || {})[sid])).map((sid) => <option key={sid} value={sid}>{sid}</option>)}
              </select>
              <button type="button" className="cc-btn ghost" disabled={!mappingCandidate}
                onClick={() => {
                  const sid = mappingCandidate;
                  setBaselineDraft((prev) => {
                    const map = { ...(((prev.panel_map as Record<string, string>) || {})) };
                    map[sid] = sid.toLowerCase();
                    return { ...prev, panel_map: map };
                  });
                  setMappingCandidate("");
                }}>Add series mapping</button>
            </div>
            <div className="table-wrap cc-map-table-wrap">
              <table className="data-table cc-map-table">
                <thead><tr><th>Collector series ID</th><th>Baseline folder under root</th><th>Action</th></tr></thead>
                <tbody>
                  {Object.entries((baselineDraft.panel_map as Record<string, string>) || {}).sort(([a], [b]) => a.localeCompare(b)).map(([sid, folder]) => (
                    <tr key={sid}>
                      <td><code>{sid}</code></td>
                      <td><input type="text" value={String(folder)} onChange={(e) => setBaselineDraft((prev) => {
                        const map = { ...(((prev.panel_map as Record<string, string>) || {})) };
                        map[sid] = e.target.value;
                        return { ...prev, panel_map: map };
                      })} /></td>
                      <td><button type="button" className="cc-btn ghost tiny" onClick={() => setBaselineDraft((prev) => {
                        const map = { ...(((prev.panel_map as Record<string, string>) || {})) };
                        delete map[sid];
                        return { ...prev, panel_map: map };
                      })}>Remove mapping</button></td>
                    </tr>
                  ))}
                  {Object.keys((baselineDraft.panel_map as Record<string, string>) || {}).length === 0 && <tr><td colSpan={3} className="table-empty">No Baseline panel mappings configured.</td></tr>}
                </tbody>
              </table>
            </div>
            <div className="cc-inline-warning">Folder-map changes do not move or rename historical files. After saving, verify that <code>data/baseline/[folder]/baseline_current.parquet</code> already exists in the new location or run Baseline Creator again for that series.</div>
          </section>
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
