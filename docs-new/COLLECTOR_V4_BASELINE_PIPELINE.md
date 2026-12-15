# Collector V4 → Formula V3.1 Baseline → Live Dashboard

## Source-of-truth contract

The two Shad/Rubika signals are read only from the Formula V4 per-graph stores:

| Signal | Series ID | Graph ID | Hot | Cold |
|---|---|---|---|---|
| Traffic | `SHAD_RUBIKA_TRAFFIC` | `shad_rubika_traffic` | `data/graphs/shad_rubika_traffic/hot/shad_rubika_traffic_hot.sqlite` | `data/graphs/shad_rubika_traffic/cold/shad_rubika_traffic_cold.sqlite` |
| Sessions | `SHAD_RUBIKA_SESSIONS` | `shad_rubika_sessions` | `data/graphs/shad_rubika_sessions/hot/shad_rubika_sessions_hot.sqlite` | `data/graphs/shad_rubika_sessions/cold/shad_rubika_sessions_cold.sqlite` |

The Baseline Builder and Live Formula use the same `collector_v4/baseline_source.py` reader. The dashboard's `/api/points` route uses that reader for these two series. There is deliberately no fallback to the legacy Collector Bus: if a V4 database is missing or unreadable, the API reports an unavailable source instead of silently mixing two datasets.

## Consistent read-only snapshot

1. A graph's `.snapshot.lock` is acquired. Collector point inserts and Hot→Cold moves use the same lock.
2. Hot and Cold are opened using SQLite `mode=ro`, `query_only=ON`, and read transactions.
3. Both stores are read and merged by the original integer `timestamp_ms`. Identical Hot/Cold overlap is counted once. If values differ, that timestamp is treated as conflicted and excluded from model input.
4. Conflict markers are read from both stores. A conflict timestamp is excluded even if the primary raw point itself looks valid.
5. The snapshot is written as an immutable Parquet input plus a JSON manifest. The source SQLite files are never updated by Baseline creation.

The manifest records database paths, per-database row counts and raw-data revisions, union count, duplicate overlap, cross-store mismatches, conflicts, eligible rows, exclusions by reason, source time range, mapped slot range, slot coverage, timestamp-offset distribution, row digest, data version ID, Parquet path and SHA-256.

The data version ID is based on the raw-data revision counters and eligible-row digest. Operational chunk-ledger writes and file modification times do not invalidate the Live cache.

## Quality and no-data-loss policy

The database remains the complete audit record. Exclusion is only from statistical model input; it never deletes or edits a raw row.

| Stored state | Baseline / Live Formula policy |
|---|---|
| `accepted` | Include |
| `historical_backfill` | Include; it is valid historical data |
| `unknown`, `repaired` | Include and retain provenance |
| `stale` | Include as a real historical observation; retain the delayed-ingest label for live freshness diagnostics |
| `future_timestamp` | Exclude from model input; retain in SQLite and report |
| Conflict timestamp | Exclude; retain original row and conflict observations |
| Invalid timestamp/value | Exclude from model input; count in audit |
| Timestamp offset from expected slot | Never a rejection reason; record offset |

For these non-negative traffic/session metrics, non-finite or negative values are invalid for `ln(1+y)`. Zero is valid.

## Timestamp and two-minute slot mathematics

The source samples are expected near odd-minute timestamps:

`00:01, 00:03, 00:05, ...`

The expected slot interval is `120,000 ms` and the phase is `60,000 ms`. A source timestamp may arrive a few seconds late; the exact source timestamp is preserved.

For source timestamp (t), calculate the nearest model slot only as a derived feature:

[
r=(t-60{,}000)\bmod120{,}000
]

[
\delta=
\begin{cases}
r,&r\le60{,}000\\
r-120{,}000,&r>60{,}000
\end{cases}
\qquad
s=t-\delta
]

The recorded offset is (|\delta|). A point at `00:03:04` maps to the `00:03:00` slot with a 4-second offset. Its source timestamp remains `00:03:04`. No modulo-phase filter or exact timestamp equality is used to reject it.

The existing Baseline preparation retains the latest source observation when more than one observation maps to the same local date and two-minute slot. It records how many rows were collapsed. The raw source rows remain in SQLite and in the snapshot audit.

## Formula V3.1 calculation

This implementation intentionally keeps the current Formula V3 causal weekly-reference structure. It is not yet a weekday-neutral V4 algorithm.

### 1. Transform

For each non-negative raw observation (y_t):

[
x_t=\ln(1+y_t)
]

This stabilizes scale differences between high and low traffic periods.

### 2. Historical reference

For target slot (t), take six previous weekly recurrences. In each recurrence, include the same slot and three adjacent two-minute slots on either side. Maximum reference count is (6\times7=42).

[
R_t=\left\{x_{t-7k\cdot24h+2j\cdot min}:
k=1,\ldots,6; j=-3,\ldots,3\right\}
]

Only exact historical model slots are candidates; future observations are never used.

### 3. Base and robust spread

[
Base_t=\operatorname{median}(R_t)
]

[
MAD_t=\operatorname{median}_{x\in R_t}|x-Base_t|
]

[
\sigma_t=\max(1.4826\times MAD_t,\ 0.07)
]

The 1.4826 multiplier makes MAD comparable to standard deviation under a normal distribution. The 0.07 floor prevents a zero-width band in nearly constant periods. Sigma is measured in log1p space.

### 4. Residual and adaptive Level

[
Residual_t=x_t-Base_t
]

Only past residuals satisfying:

[
\left|\frac{Residual_i}{\sigma_i}\right|<3
]

are eligible for the Level calculation. Level is the median of those clean residuals in:

[
[t-26h,\ t-2h]
]

The two-hour exclusion prevents recent behavior from immediately redefining normality. At least 180 clean observations are required for a valid Level.

### 5. Expected value

[
ExpectedLog_t=\max(0,Base_t+Level_t)
]

[
Expected_t=\exp(ExpectedLog_t)-1
]

This is the central Baseline line in raw traffic/session units.

### 6. Causal calibration

Calculate (Z_t) against the Expected value:

[
Z_t=\frac{x_t-ExpectedLog_t}{\sigma_t}
]

Calibration uses only prior (|Z|) values in the previous 14 days; the current sample is excluded:

[
M_{50,t}=Q_{0.50}(|Z|_{[t-14d,t)})
]

[
M_{80,t}=Q_{0.80}(|Z|_{[t-14d,t)})
]

At 120-second cadence, 14 days contain 10,080 expected slots. With the 95% coverage gate, at least 9,576 valid calibration samples are required.

### 7. Bands in raw units

[
Lower_{50,t}=\max(0,\exp(ExpectedLog_t-M_{50,t}\sigma_t)-1)
]

[
Upper_{50,t}=\exp(ExpectedLog_t+M_{50,t}\sigma_t)-1
]

[
Lower_{80,t}=\max(0,\exp(ExpectedLog_t-M_{80,t}\sigma_t)-1)
]

[
Upper_{80,t}=\exp(ExpectedLog_t+M_{80,t}\sigma_t)-1
]

The lower limits are clamped at zero because traffic and session counts cannot be negative. (M_{50}) and (M_{80}) are empirical calibration multipliers, not fixed 1σ/2σ constants.

### 8. READY gate

A timestamp becomes READY only if all of the following hold:

- At least 18 reference observations.
- Those observations cover at least four distinct previous weekly recurrence blocks (out of the six searched).
- At least 180 clean Level observations.
- Both calibration quantiles exist and the previous 14-day calibration has at least 95% coverage.
- All four band values are finite.

Otherwise the point is labelled `INSUFFICIENT_REFERENCE`, `INSUFFICIENT_LEVEL`, `CALIBRATION_WARMUP` or `INVALID_BAND_RANGE`. An artifact can contain many rows but only its mature tail should be READY.

## Live and dashboard behavior

- Live Formula reads an 84-day causal context from V4 Hot/Cold SQLite. The model searches six weekly recurrences; its readiness gate requires at least four independent weeks, plus 26 hours for Level and 14 days for calibration. The earliest READY point can therefore occur after about 43.1 days when four weeks have enough samples; a full six-week reference is available after about 71.1 days. The 84-day live context provides margin for both.
- Live points are mapped to the same odd-minute two-minute slots. Their raw values are not moved toward Expected and are not smoothed.
- `/api/points` serves recent raw values from the same V4 stores, with exact source timestamps and derived slot offsets.
- The Shad/Rubika `/api/source-dashboard` route also reads `SHAD_RUBIKA_TRAFFIC` and `SHAD_RUBIKA_SESSIONS` directly from those V4 Hot/Cold stores; it does not use the legacy Collector Bus for either signal. It accepts explicit `from_ms` / `to_ms` bounds and defaults to the latest six hours.
- The Shad/Rubika UI supports 1-hour, 6-hour, 24-hour and 7-day windows, with Earlier / Later navigation through retained history. Historical windows are fixed (not polled); the latest window refreshes every 30 seconds.
- Formula V3 is evaluated for every timestamp in the selected window (up to 10,000 timestamps per Series), using the same V4 snapshot and exact source timestamps as the actual line. The derived cache stores up to 6,000 tail points.
- The chart overlays actual Live values, Expected, inner 50% calibrated band and outer 80% calibrated band. Time-axis and value-axis zoom/pan are independent; the actual line is never fabricated from the Baseline.
- Cache keys include V4 data version, model configuration and model revision. New telemetry/conflict revisions invalidate stale derived points.

## Collector first run, recovery and incremental behavior

- Initial collection requests the configured 100-day interval in five-day chunks (about 20 chunks per graph).
- Chunk ranges are half-open and converted correctly to integer-second Zabbix bounds using ceiling; source timestamps are not rounded by the collector.
- Four fetch workers are configured. Successful chunks are recorded durably; failed/in-progress chunks remain in the recovery ledger.
- A multi-hour or multi-day empty response is retried and remains pending instead of silently declaring the historical range complete.
- Recovery retries a bounded number of pending historical chunks per cycle while also fetching the incremental tail.
- Incremental collection starts from the latest stored timestamp minus the configured 900-second overlap. This catches late-arriving samples and boundary jitter.
- Same timestamp + same numeric value is an idempotent duplicate. Same timestamp + different value is a conflict; the original row is not overwritten.
- The stale threshold is 1,800 seconds and future tolerance is 120 seconds. Stale is a collection-delay/freshness label, not a bad measurement: delayed observed values remain eligible for historical Baseline calculations. Feed freshness is evaluated separately. Future, conflict, interpolated and invalid rows remain excluded.
- Hot→Cold movement copies bounded batches and verifies all stored fields before deleting the Hot copy. A failed verification leaves the Hot row intact.

## Operational acceptance checklist

1. Both V4 databases exist and the initial chunk ledger has no unresolved failures.
2. Snapshot manifests show the expected 100-day time range, nonzero row counts, sensible two-minute slot coverage and offset distribution.
3. `historical_backfill` is counted as included, not excluded.
4. Conflict, future, interpolated and invalid rows remain excluded and visible; delayed/stale observations remain included in historical calculations and separately reported.
5. Both artifacts contain READY rows in the mature tail; the manifest reports the first READY timestamp and READY coverage.
6. Live Formula reports `collector_v4_sqlite` as its source and the same data version as the raw API snapshot.
7. No API path silently falls back to the legacy Bus for the two Shad/Rubika series.
8. Replay against the same snapshot records false positives, missed injected anomalies and detection delay before any production activation.
