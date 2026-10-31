"""Slow-drift detection (Phase 3) — EWMA residual and optional CUSUM.

Compares live value to the baseline slot expectation (median) and tracks
smoothed residual over time. Designed for gradual degradation that never
trips point-to-point Ops thresholds.

Config root: core.json → drift
  enabled, method (ewma|cusum|both), alpha, z_threshold, cusum_k, cusum_h,
  warn_after_hits, critical_after_hits, min_median, scale_floor,
  series_overrides: { SERIES: { enabled, alpha, ... } }

Shadow: when shadow_mode applies to drift rules, actions are emitted with
severity "info" and detail.shadow=true so they do not page.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import math
from typing import Any

from core import constants as C
from core.baseline_store import BaselineStore
from core.taxonomy import enrich_detail


@dataclass
class DriftState:
    ewma: float | None = None
    cusum_pos: float = 0.0
    cusum_neg: float = 0.0
    streak: int = 0
    ok_streak: int = 0
    direction: str | None = None
    last_residual: float | None = None
    last_score: float | None = None
    last_timestamp_ms: int | None = None


class DriftEngine:
    def __init__(self, cfg: dict[str, Any], baseline: BaselineStore | None = None):
        root = cfg.get("drift") if isinstance(cfg.get("drift"), dict) else {}
        self.root = root
        self.cfg = cfg
        self.baseline = baseline
        self.enabled = bool(root.get("enabled", False))
        self.states: dict[str, DriftState] = {}
        self._last_window_signals: dict[str, set[str]] = {}
        self._last_window_observation_valid: set[str] = set()
        shadow = cfg.get("shadow_mode") if isinstance(cfg.get("shadow_mode"), dict) else {}
        self.shadow_global = bool(shadow.get("enabled", False))
        apply_to = shadow.get("apply_to_rules") or []
        self.shadow_rules = {str(x) for x in apply_to}

    def _series_params(self, series_id: str) -> dict[str, Any]:
        base = {
            "enabled": self.enabled,
            "method": str(self.root.get("method") if self.root.get("method") is not None else "ewma").lower(),
            "alpha": float(self.root.get("alpha") if self.root.get("alpha") is not None else 0.2),
            "z_threshold": float(self.root.get("z_threshold") if self.root.get("z_threshold") is not None else 3.0),
            "cusum_k": float(self.root.get("cusum_k") if self.root.get("cusum_k") is not None else 0.5),
            "cusum_h": float(self.root.get("cusum_h") if self.root.get("cusum_h") is not None else 5.0),
            "warn_after_hits": int(self.root.get("warn_after_hits") if self.root.get("warn_after_hits") is not None else 3),
            "critical_after_hits": int(self.root.get("critical_after_hits") if self.root.get("critical_after_hits") is not None else 6),
            "min_median": float(self.root.get("min_median") if self.root.get("min_median") is not None else 1.0),
            "scale_floor_ratio": float(self.root.get("scale_floor_ratio") if self.root.get("scale_floor_ratio") is not None else 0.02),
            "resolve_after_ok_hits": int(self.root.get("resolve_after_ok_hits") if self.root.get("resolve_after_ok_hits") is not None else 3),
        }
        overrides = self.root.get("series_overrides") if isinstance(self.root.get("series_overrides"), dict) else {}
        ov = overrides.get(series_id) if isinstance(overrides.get(series_id), dict) else {}
        base.update({k: ov[k] for k in ov})
        return base

    def window_signals(self, series_id: str) -> tuple[str, ...]:
        """Return direction(s) breached by the latest evaluated source point."""
        return tuple(sorted(self._last_window_signals.get(str(series_id), set())))

    def window_observation_valid(self, series_id: str) -> bool:
        """Whether the latest point had valid READY-Baseline evidence for Drift."""
        return str(series_id) in self._last_window_observation_valid

    def _state(self, series_id: str) -> DriftState:
        st = self.states.get(series_id)
        if st is None:
            st = DriftState()
            self.states[series_id] = st
        return st

    def export_state(self) -> dict[str, Any]:
        """Return a JSON-safe checkpoint for durable restart recovery."""
        return {
            sid: {
                "ewma": state.ewma,
                "cusum_pos": state.cusum_pos,
                "cusum_neg": state.cusum_neg,
                "streak": state.streak,
                "ok_streak": state.ok_streak,
                "direction": state.direction,
                "last_residual": state.last_residual,
                "last_score": state.last_score,
                "last_timestamp_ms": state.last_timestamp_ms,
            }
            for sid, state in self.states.items()
        }

    def load_state(self, payload: dict[str, Any] | None) -> None:
        """Restore valid series checkpoints; skip malformed entries independently."""
        restored: dict[str, DriftState] = {}
        if not isinstance(payload, dict):
            self.states = restored
            return
        for sid, raw in payload.items():
            if not isinstance(raw, dict):
                continue
            try:
                restored[str(sid)] = DriftState(
                    ewma=float(raw["ewma"]) if raw.get("ewma") is not None else None,
                    cusum_pos=float(raw.get("cusum_pos") or 0.0),
                    cusum_neg=float(raw.get("cusum_neg") or 0.0),
                    streak=max(0, int(raw.get("streak") or 0)),
                    ok_streak=max(0, int(raw.get("ok_streak") or 0)),
                    direction=str(raw["direction"]) if raw.get("direction") else None,
                    last_residual=float(raw["last_residual"]) if raw.get("last_residual") is not None else None,
                    last_score=float(raw["last_score"]) if raw.get("last_score") is not None else None,
                    last_timestamp_ms=int(raw["last_timestamp_ms"]) if raw.get("last_timestamp_ms") is not None else None,
                )
            except (TypeError, ValueError, OverflowError):
                continue
        self.states = restored

    def _scale(self, ref: dict[str, Any], median: float, params: dict[str, Any]) -> float:
        mad = ref.get("mad")
        try:
            mad_f = float(mad) if mad is not None else 0.0
            floor_ratio = float(params["scale_floor_ratio"])
        except (KeyError, TypeError, ValueError, OverflowError):
            return math.nan
        if not math.isfinite(mad_f) or mad_f < 0:
            return math.nan
        if not math.isfinite(floor_ratio) or floor_ratio <= 0:
            return math.nan
        # Robust scale; fall back to a finite fraction of the median only when
        # MAD is genuinely absent (None), never when MAD is corrupt.
        floor = abs(median) * floor_ratio
        scale = max(mad_f * 1.4826, floor, 1e-9)
        return scale if math.isfinite(scale) and scale > 0 else math.nan

    def evaluate_point(
        self,
        *,
        series_id: str,
        value: float,
        weekday_index: int,
        slot_index: int,
        timestamp_ms: int,
        context: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        series_key = str(series_id)
        self._last_window_signals[series_key] = set()
        self._last_window_observation_valid.discard(series_key)
        params = self._series_params(series_id)
        if not params.get("enabled", False):
            return []
        try:
            observed = float(value)
        except (TypeError, ValueError, OverflowError):
            return []
        if not math.isfinite(observed) or int(timestamp_ms) <= 0:
            return []
        value = observed
        if self.baseline is None:
            return []
        try:
            ref = self.baseline.lookup(series_id, weekday_index, slot_index)
        except Exception:
            ref = None
        # Do not infer readiness from a missing status. The production
        # BaselineStore emits a normalized status; unknown/partial references
        # are insufficient evidence for a drift decision.
        if not ref or str(ref.get("status") or "INSUFFICIENT").strip().upper() != "READY":
            return []
        try:
            median = float(ref.get("median") or 0.0)
        except (TypeError, ValueError):
            return []
        if not math.isfinite(median) or abs(median) < float(params["min_median"]):
            return []

        residual = float(value) - median
        if not math.isfinite(residual):
            return []
        scale = self._scale(ref, median, params)
        if not math.isfinite(scale) or scale <= 0:
            return []
        st = self._state(series_id)
        current_timestamp = int(timestamp_ms)
        # Bus rows may be retried after a crash. A durable timestamp checkpoint
        # prevents EWMA/CUSUM streaks from counting the same source point twice.
        if st.last_timestamp_ms is not None and current_timestamp <= st.last_timestamp_ms:
            return []
        st.last_timestamp_ms = current_timestamp
        st.last_residual = residual

        method = str(params["method"])
        alpha = float(params["alpha"])
        z_thr = float(params["z_threshold"])
        score = 0.0
        ewma_score: float | None = None
        cusum_score: float | None = None
        ewma_direction: str | None = None
        cusum_direction: str | None = None
        direction: str | None = None
        detected_rule: str | None = None

        if method in ("ewma", "both"):
            if st.ewma is None:
                st.ewma = residual
            else:
                st.ewma = alpha * residual + (1.0 - alpha) * st.ewma
            ewma_score = st.ewma / scale
            if ewma_score >= z_thr:
                ewma_direction = C.DIR_DRIFT_UP
            elif ewma_score <= -z_thr:
                ewma_direction = C.DIR_DRIFT_DOWN
            if ewma_direction:
                direction = ewma_direction
                detected_rule = C.RULE_DRIFT_EWMA
                score = ewma_score

        if method in ("cusum", "both"):
            k = float(params["cusum_k"]) * scale
            h = float(params["cusum_h"]) * scale
            st.cusum_pos = max(0.0, st.cusum_pos + residual - k)
            st.cusum_neg = min(0.0, st.cusum_neg + residual + k)
            if st.cusum_pos > h:
                cusum_direction = C.DIR_DRIFT_UP
                cusum_score = st.cusum_pos / scale
            elif abs(st.cusum_neg) > h:
                cusum_direction = C.DIR_DRIFT_DOWN
                cusum_score = st.cusum_neg / scale
            if cusum_direction:
                direction = cusum_direction
                detected_rule = C.RULE_DRIFT_CUSUM
                score = float(cusum_score)

        # EWMA and CUSUM have different memory and response profiles. If both
        # are enabled and actively signal opposite directions on the same
        # accepted observation, that is conflicting evidence, not a confirmed
        # reversal. Keep any existing alert open, break the escalation streak,
        # and wait for the engines to agree or for clean recovery observations.
        if method == "both" and ewma_direction and cusum_direction and ewma_direction != cusum_direction:
            st.last_score = score
            st.streak = 0
            st.ok_streak = 0
            return []

        # This source point is known to have valid numeric and READY weekday/slot
        # Baseline evidence. Conflicting EWMA/CUSUM directions returned above
        # and intentionally do not contribute a confirmation vote.
        self._last_window_observation_valid.add(series_key)
        supporting_engines = [
            engine for engine, signal in (("EWMA", ewma_direction), ("CUSUM", cusum_direction))
            if signal is not None and signal == direction
        ]
        st.last_score = score
        if direction:
            # Expose raw signals even during warn_after_hits warm-up, when no
            # alert action exists yet but a real anomaly observation occurred.
            self._last_window_signals[str(series_id)].add(direction)
        actions: list[dict[str, Any]] = []
        warn_after = max(1, int(params["warn_after_hits"]))
        crit_after = max(warn_after, int(params["critical_after_hits"]))
        resolve_after = max(1, int(params["resolve_after_ok_hits"]))

        if direction:
            # In "both" mode the detector that actually crossed its threshold
            # owns the alert fingerprint. CUSUM is evaluated second and therefore
            # takes precedence only when it independently triggers.
            rule = detected_rule or (
                C.RULE_DRIFT_CUSUM if method == "cusum" else C.RULE_DRIFT_EWMA
            )
            if st.direction and st.direction != direction:
                st.streak = 1
            else:
                st.streak = int(st.streak or 0) + 1
            st.direction = direction
            st.ok_streak = 0

            # Clear stale alerts owned by another drift detector and the opposite
            # direction before the warm-up gate can return. In "both" mode this
            # prevents the inactive detector's fingerprint from remaining OPEN.
            for stale_rule in (C.RULE_DRIFT_EWMA, C.RULE_DRIFT_CUSUM):
                if stale_rule == rule:
                    continue
                for stale_direction in (C.DIR_DRIFT_UP, C.DIR_DRIFT_DOWN):
                    actions.append({
                        "action": "resolve",
                        "series_id": series_id,
                        "direction": stale_direction,
                        "detail": {"rule": stale_rule, "reason": "drift_detector_not_active"},
                    })
            other = C.DIR_DRIFT_DOWN if direction == C.DIR_DRIFT_UP else C.DIR_DRIFT_UP
            actions.append({
                "action": "resolve",
                "series_id": series_id,
                "direction": other,
                "detail": {"rule": rule, "reason": "opposite_drift_direction"},
            })

            if st.streak < warn_after:
                return actions  # warm-up hits, no alert yet
            severity = C.SEV_WARNING
            if st.streak >= crit_after:
                severity = C.SEV_CRITICAL
            # shadow mode → info only
            if self.shadow_global and rule in self.shadow_rules:
                severity = C.SEV_INFO
            score_name = "CUSUM" if rule == C.RULE_DRIFT_CUSUM else "EWMA"
            score_threshold = float(params["cusum_h"]) if score_name == "CUSUM" else z_thr
            threshold_parameter = "cusum_h" if score_name == "CUSUM" else "z_threshold"
            supporting_text = ", ".join(supporting_engines) or score_name
            title = (
                f"{series_id}: DRIFT {direction} — {score_name} normalized score={score:+.2f} "
                f"(threshold={threshold_parameter}={score_threshold:g}, consecutive hits={st.streak}, "
                f"value={value:,.0f}, slot median={median:,.0f})"
            )
            explanation = (
                f"{title}. The live value is compared with the READY weekday/slot baseline median. "
                f"Residual=value−median={value:,.6g}−{median:,.6g}={residual:+,.6g}; "
                f"robust scale=max(1.4826×MAD, {float(params['scale_floor_ratio']):g}×|median|, 1e−9)="
                f"{scale:,.6g}. The selected {score_name} normalized score is {score:+.6g}, "
                f"compared with its actual threshold {threshold_parameter}={score_threshold:g}. "
                f"Configured mode={method}; engines supporting this direction={supporting_text}. "
                f"The current direction persisted for {st.streak} accepted source observations "
                f"(warning after {warn_after}, Critical after {crit_after})."
            )
            actions.append({
                "action": "open_or_touch",
                "series_id": series_id,
                "direction": direction,
                "severity": severity,
                "title": title,
                "detail": enrich_detail(
                    rule=rule,
                    series_id=series_id,
                    direction=direction,
                    explanation=explanation,
                    extra={
                        "value": value,
                        "median": median,
                        "residual": residual,
                        "ewma": st.ewma,
                        "score": score,
                        "score_type": score_name,
                        "triggered_by": score_name,
                        "supporting_engines": supporting_engines,
                        "ewma_direction": ewma_direction,
                        "ewma_score": ewma_score,
                        "cusum_direction": cusum_direction,
                        "cusum_score": cusum_score,
                        "cusum_pos": st.cusum_pos,
                        "cusum_neg": st.cusum_neg,
                        "cusum_k": float(params["cusum_k"]),
                        "threshold_parameter": threshold_parameter,
                        "threshold_applied": score_threshold,
                        "z_threshold": z_thr if score_name == "EWMA" else None,
                        "cusum_h": float(params["cusum_h"]) if score_name == "CUSUM" else None,
                        "warn_after_hits": warn_after,
                        "critical_after_hits": crit_after,
                        "resolve_after_ok_hits": resolve_after,
                        "baseline_status": str(ref.get("status") or "READY"),
                        "baseline_count": ref.get("count"),
                        "scale": scale,
                        "streak": st.streak,
                        "method": method,
                        "shadow": severity == C.SEV_INFO,
                        "timestamp_ms": timestamp_ms,
                        "weekday_index": weekday_index,
                        "slot_index": slot_index,
                        "context": context or {},
                    },
                ),
            })
        else:
            st.ok_streak = int(st.ok_streak or 0) + 1
            # A neutral point breaks the signal streak immediately, but keep the
            # prior direction/fingerprint alive until the configured recovery
            # confirmation has been observed.
            st.streak = 0
            if st.ok_streak < resolve_after:
                return actions
            st.direction = None
            # A confirmed recovery clears either detector's previous fingerprint.
            # This also handles a prior configuration change from EWMA to CUSUM.
            for stale_rule in (C.RULE_DRIFT_EWMA, C.RULE_DRIFT_CUSUM):
                for d in (C.DIR_DRIFT_UP, C.DIR_DRIFT_DOWN):
                    actions.append({
                        "action": "resolve",
                        "series_id": series_id,
                        "direction": d,
                        "detail": {"rule": stale_rule, "reason": "drift_condition_cleared"},
                    })

        return actions
