"""Compute per-series behaviour profiles from baseline + recent bus points.

Profile classification is deterministic and config-driven:
  - cv_mad = median(mad/median) across baseline slots  → scale volatility
  - pct_change distribution from recent bus points       → jump volatility

Classification thresholds live under series_profiles.classification in core.json.
"""

from __future__ import annotations

import json
import math
import sqlite3
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pandas as pd

from core import constants as C
from core.config import resolve_path
from core.logging_util import get_logger
from core.profiles.thresholds import suggest_thresholds_for_profile

log = get_logger("core.profiles")


@dataclass
class SeriesProfile:
    series_id: str
    profile: str = C.PROFILE_UNKNOWN
    cv_mad: float | None = None
    pct_change_p50: float | None = None
    pct_change_p90: float | None = None
    pct_change_p95: float | None = None
    pct_change_p99: float | None = None
    baseline_slots: int = 0
    bus_points_used: int = 0
    override: str | None = None
    suggested: dict[str, Any] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _quantile(sorted_vals: list[float], q: float) -> float | None:
    if not sorted_vals:
        return None
    if len(sorted_vals) == 1:
        return float(sorted_vals[0])
    q = min(1.0, max(0.0, q))
    idx = q * (len(sorted_vals) - 1)
    lo = int(math.floor(idx))
    hi = int(math.ceil(idx))
    if lo == hi:
        return float(sorted_vals[lo])
    w = idx - lo
    return float(sorted_vals[lo] * (1 - w) + sorted_vals[hi] * w)


def _default_classification() -> dict[str, Any]:
    return {
        "stable_cv_mad_max": 0.12,
        "volatile_cv_mad_min": 0.28,
        "volatile_pct_p95_min": 60.0,
        "counter_median_max": 1_000_000.0,
        "min_baseline_slots": 24,
        "min_bus_points": 30,
        "bus_lookback_points": 2000,
    }


class ProfileEngine:
    """Build profiles for all series that have baseline and/or bus data."""

    def __init__(self, core_cfg: dict[str, Any]):
        self.cfg = core_cfg
        sp = core_cfg.get("series_profiles") if isinstance(core_cfg.get("series_profiles"), dict) else {}
        self.sp = sp
        self.classification = {
            **_default_classification(),
            **(sp.get("classification") if isinstance(sp.get("classification"), dict) else {}),
        }
        self.overrides = {
            str(k): str(v)
            for k, v in (sp.get("overrides") or {}).items()
            if v
        }
        bl = core_cfg.get("baseline") if isinstance(core_cfg.get("baseline"), dict) else {}
        self.baseline_root = resolve_path(str(bl.get("root") or "data/baseline"))
        self.panel_map = {
            str(k): str(v)
            for k, v in (bl.get("panel_map") or {}).items()
        }
        bus = core_cfg.get("bus") if isinstance(core_cfg.get("bus"), dict) else {}
        self.bus_path = resolve_path(str(bus.get("sqlite_path") or "data/bus/points.sqlite"))
        self.bus_table = str(bus.get("table") or "points")

    def _load_baseline_frame(self, series_id: str) -> pd.DataFrame | None:
        folder = self.panel_map.get(series_id)
        candidates: list[Path] = []
        if folder:
            candidates.append(self.baseline_root / folder / "baseline_current.parquet")
            candidates.append(self.baseline_root / folder / "baseline_current.csv")
        # legacy flat file
        candidates.append(self.baseline_root / "baseline_current.parquet")
        for path in candidates:
            if not path.is_file():
                continue
            try:
                if path.suffix.lower() == ".parquet":
                    df = pd.read_parquet(path)
                else:
                    df = pd.read_csv(path)
            except Exception as exc:
                log.warning("profile: cannot read %s: %s", path, exc)
                continue
            if "series_id" in df.columns:
                sub = df[df["series_id"].astype(str) == series_id]
                if sub.empty and folder:
                    # panel folder often stores folder-upper series id
                    sub = df
                df = sub
            if df is None or df.empty:
                continue
            return df
        return None

    def _cv_from_baseline(self, df: pd.DataFrame) -> tuple[float | None, int, float | None]:
        if "median" not in df.columns:
            return None, 0, None
        med = pd.to_numeric(df["median"], errors="coerce")
        mad = pd.to_numeric(df["mad"], errors="coerce") if "mad" in df.columns else None
        ratios = []
        medians = []
        for i in range(len(df)):
            m = float(med.iloc[i]) if pd.notna(med.iloc[i]) else None
            if m is None or abs(m) < 1e-12:
                continue
            medians.append(abs(m))
            if mad is not None and pd.notna(mad.iloc[i]):
                ratios.append(abs(float(mad.iloc[i])) / abs(m))
        if not ratios:
            return None, len(df), (float(sorted(medians)[len(medians)//2]) if medians else None)
        ratios.sort()
        cv = _quantile(ratios, 0.5)
        global_med = float(sorted(medians)[len(medians)//2]) if medians else None
        return cv, len(df), global_med

    def _pct_changes_from_bus(self, series_id: str) -> tuple[list[float], int]:
        if not self.bus_path.is_file():
            return [], 0
        limit = int(self.classification.get("bus_lookback_points") or 2000)
        try:
            conn = sqlite3.connect(str(self.bus_path), timeout=30)
            try:
                # schema-tolerant
                cols = [r[1] for r in conn.execute(f"PRAGMA table_info({self.bus_table})").fetchall()]
                if not cols:
                    # try discover series tables — fallback to points only
                    pass
                if "series_id" in cols and "value" in cols and "timestamp_ms" in cols:
                    rows = conn.execute(
                        f"""
                        SELECT timestamp_ms, value FROM {self.bus_table}
                        WHERE series_id = ?
                        ORDER BY timestamp_ms DESC
                        LIMIT ?
                        """,
                        (series_id, limit),
                    ).fetchall()
                else:
                    return [], 0
            finally:
                conn.close()
        except Exception as exc:
            log.warning("profile: bus read failed for %s: %s", series_id, exc)
            return [], 0

        rows = list(reversed(rows))
        pcts: list[float] = []
        prev = None
        for _, val in rows:
            try:
                v = float(val)
            except (TypeError, ValueError):
                continue
            if prev is not None and abs(prev) > 1e-12:
                pcts.append(abs((v - prev) / prev) * 100.0)
            prev = v
        return pcts, len(rows)

    def classify(
        self,
        *,
        cv_mad: float | None,
        pct_p95: float | None,
        median_level: float | None,
        notes: list[str],
    ) -> str:
        cfg = self.classification
        # Manual style: counter = small absolute magnitude typical of session counts
        if median_level is not None and median_level <= float(cfg.get("counter_median_max") or 1e6):
            if cv_mad is not None and cv_mad >= float(cfg.get("volatile_cv_mad_min") or 0.28):
                notes.append("counter_like magnitude with high relative dispersion")
                return C.PROFILE_COUNTER
            if pct_p95 is not None and pct_p95 >= float(cfg.get("volatile_pct_p95_min") or 60):
                notes.append("counter_like magnitude with large jump p95")
                return C.PROFILE_COUNTER

        if pct_p95 is not None and pct_p95 >= float(cfg.get("volatile_pct_p95_min") or 60):
            notes.append(f"pct_change_p95={pct_p95:.1f} >= volatile threshold")
            return C.PROFILE_VOLATILE
        if cv_mad is not None and cv_mad >= float(cfg.get("volatile_cv_mad_min") or 0.28):
            notes.append(f"cv_mad={cv_mad:.3f} >= volatile threshold")
            return C.PROFILE_VOLATILE
        if cv_mad is not None and cv_mad <= float(cfg.get("stable_cv_mad_max") or 0.12):
            notes.append(f"cv_mad={cv_mad:.3f} <= stable threshold")
            return C.PROFILE_STABLE
        if pct_p95 is not None and pct_p95 < 25.0:
            notes.append(f"pct_change_p95={pct_p95:.1f} modest → stable")
            return C.PROFILE_STABLE
        notes.append("no strong signal → unknown")
        return C.PROFILE_UNKNOWN

    def build_one(self, series_id: str) -> SeriesProfile:
        notes: list[str] = []
        override = self.overrides.get(series_id)
        df = self._load_baseline_frame(series_id)
        cv_mad, slots, median_level = (None, 0, None)
        if df is not None and not df.empty:
            cv_mad, slots, median_level = self._cv_from_baseline(df)
        else:
            notes.append("no baseline frame")

        pcts, n_bus = self._pct_changes_from_bus(series_id)
        pcts_sorted = sorted(pcts)
        p50 = _quantile(pcts_sorted, 0.50)
        p90 = _quantile(pcts_sorted, 0.90)
        p95 = _quantile(pcts_sorted, 0.95)
        p99 = _quantile(pcts_sorted, 0.99)

        min_slots = int(self.classification.get("min_baseline_slots") or 24)
        min_bus = int(self.classification.get("min_bus_points") or 30)
        if slots < min_slots:
            notes.append(f"baseline_slots={slots} < {min_slots}")
        if n_bus < min_bus:
            notes.append(f"bus_points={n_bus} < {min_bus}")

        if override:
            profile = override
            notes.append(f"override={override}")
        else:
            profile = self.classify(
                cv_mad=cv_mad,
                pct_p95=p95,
                median_level=median_level,
                notes=notes,
            )

        stats = {
            "pct_change_p95": p95,
            "pct_change_p99": p99,
            "cv_mad": cv_mad,
        }
        suggested = suggest_thresholds_for_profile(profile, core_cfg=self.cfg, stats=stats)
        return SeriesProfile(
            series_id=series_id,
            profile=profile,
            cv_mad=round(cv_mad, 6) if cv_mad is not None else None,
            pct_change_p50=round(p50, 4) if p50 is not None else None,
            pct_change_p90=round(p90, 4) if p90 is not None else None,
            pct_change_p95=round(p95, 4) if p95 is not None else None,
            pct_change_p99=round(p99, 4) if p99 is not None else None,
            baseline_slots=int(slots),
            bus_points_used=int(n_bus),
            override=override,
            suggested=suggested,
            notes=notes,
        )

    def series_ids(self) -> list[str]:
        ids = set(self.panel_map.keys())
        series_cfg = self.cfg.get("series") if isinstance(self.cfg.get("series"), dict) else {}
        ids.update(str(k) for k in series_cfg.keys())
        return sorted(ids)

    def build_all(self) -> dict[str, Any]:
        rows = []
        for sid in self.series_ids():
            try:
                rows.append(self.build_one(sid).to_dict())
            except Exception as exc:
                log.warning("profile failed %s: %s", sid, exc)
                rows.append(
                    SeriesProfile(
                        series_id=sid,
                        profile=C.PROFILE_UNKNOWN,
                        notes=[f"error:{type(exc).__name__}:{exc}"],
                    ).to_dict()
                )
        report = {
            "generated_at_utc": datetime.now(timezone.utc).isoformat(),
            "version": 1,
            "series_count": len(rows),
            "classification": self.classification,
            "series": rows,
        }
        return report

    def save_report(self, report: dict[str, Any], path: Path | None = None) -> Path:
        out = path or resolve_path(
            str((self.sp.get("report_path") if isinstance(self.sp, dict) else None)
                or "data/reports/core/series_profiles.json")
        )
        out = Path(out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        return out
