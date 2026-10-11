# SHAD + RUBIKA Traffic Anomaly Detection

Statistical anomaly detection for network traffic (no ML in current phases).

## Requirements

- Python 3.10+
- Windows or Linux

```bash
pip install -r requirements.txt
```

```text
pandas>=2.2
pyarrow>=16
numpy>=1.26
PyYAML>=6.0
```

## Project layout

```text
Shad_Rubika_Traffic_Anomaly/
├── main.py
├── requirements.txt
├── config/                 # reserved for future config.yaml
├── data/
│   ├── raw/                # put source CSV files here
│   ├── historical/         # prepared history (parquet + csv)
│   ├── baseline/           # baseline tables
│   ├── results/            # detection outputs (next phases)
│   └── reports/            # JSON reports
├── src/
│   ├── utils.py
│   ├── colors.py
│   ├── prepare_historical.py
│   └── baseline.py
├── logs/
└── tests/
```

## Data rules

| Item | Rule |
|------|------|
| Raw CSV | Only first two columns used: `timestamp_ms`, `value` |
| Extra columns | Ignored automatically |
| Timezone | Asia/Tehran (UTC+3:30) |
| Sample step | 2 minutes |
| Week start | Saturday = 0 … Friday = 6 |
| Slot | `slot_index = (hour * 60 + minute) // 2` → 0..719 |
| Large values | Handled as float64 (12–14 digit traffic OK) |

## Baseline key

```text
series_id + weekday_index + slot_index
```

Year and month remain in the **historical** file for later use, but are **not**
part of the baseline group key. A rolling window (default 120 days) limits how
far back samples are taken, so enough same-weekday/same-slot points accumulate
while old periods do not stay forever.

## How to run

```bash
cd Shad_Rubika_Traffic_Anomaly
python main.py
```

### Menu

```text
1. Prepare Historical Data
2. Fix / Fill Missing Gaps
3. Build Baseline
4. Run Detection on New Data   (not implemented yet)
5. Exit
```

---

## Task guide (execution order)

### Task A — Prepare history (menu 1)

**Input:** CSV files in `data/raw/`

**Steps inside option 1:**
1. Load all CSV files (first two columns only)
2. Clean nulls / non-numeric / duplicates
3. Convert timestamps to Iran time
4. Build features: year, month, date, time, weekday, weekday_index, hour, minute, slot_index
5. Ask for start/end date filter
6. Quality check + list gaps
7. Save:
   - `data/historical/shad_rubika_traffic_historical.parquet`
   - `data/historical/shad_rubika_traffic_historical.csv`
   - `data/reports/historical_quality_report.json`

**Acceptance:**
- File has columns including `year`, `month`, `weekday_index`, `slot_index`
- No crash on multi-column CSV
- Gap list printed clearly

---

### Task B — Fill gaps (menu 2) — optional

**When:** After option 1 if gaps were reported.

**Method:** Linear interpolation on the full 2-minute timeline.

**Output:** Overwrites the same historical parquet/csv with filled points.

**Acceptance:**
- Row count increases by number of filled points
- Summary shows method and filled count

---

### Task C — Build Baseline (menu 3)

**Input:** Historical parquet from Task A (with `month` column).

**Steps:**
1. Load historical file
2. Apply rolling window (default 120 days, user can change)
3. Group by:
   `series_id + year + month + weekday_index + slot_index`
4. Compute for each group:
   - count
   - median
   - mad
   - mean
   - std
   - p10, p25, p75, p90
   - iqr
   - min, max
   - status = READY if count >= 7 else INSUFFICIENT
5. Save:
   - `data/baseline/baseline_current.parquet`
   - `data/baseline/baseline_current.csv`
   - `data/baseline/baseline_YYYYMMDD_HHMMSS.parquet` (versioned)
   - `data/reports/baseline_report.json`

**Acceptance:**
- Baseline file contains all stats columns
- READY / INSUFFICIENT counts shown
- Version string stored

---

### Task D — Point Detection (next phase)

Not implemented yet.

Will:
- Take a new point (or batch)
- Lookup baseline by year + month + weekday_index + slot_index
- Compute deviation_percent and robust_z
- Classify: NORMAL / ANOMALY_HIGH / ANOMALY_LOW / INSUFFICIENT

---

## Recommended first run

```text
1. Copy raw CSV → data/raw/
2. python main.py → option 1 → choose date range
3. If gaps exist → option 2
4. option 3 → confirm window days (Enter = 120)
5. Check data/baseline/baseline_current.csv
```

## Notes

- Re-run option 1 after code updates that add columns (e.g. month).
- Baseline is statistics only; no alert/decision logic in this phase.
- Detection thresholds (+20% / -30%, robust_z) belong to the next phase.
