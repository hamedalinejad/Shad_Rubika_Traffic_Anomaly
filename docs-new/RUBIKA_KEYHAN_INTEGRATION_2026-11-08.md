# Rubika + Keyhan Collector Integration (2026-11-08)

Source exports:
- `Other-Data/grafana-rubika.json` (dashboard uid `5oujDq14k`)
- `Other-Data/grafana-keyhan-users.json` (dashboard uid `mCkqe264k`)

## Rubika — series added (time-series only; stat/MAX/Old-shift panels skipped)

| series_id | itemid | panel |
|-----------|--------|-------|
| SHAD_RUBIKA_TRAFFIC (existing) | 771910 | SHAD-Traffic |
| SHAD_RUBIKA_SESSIONS (existing) | 771818 | SHAD-Sessions |
| SHAD_RUBIKA_TRAFFIC_IN (enabled) | 771912 | SHAD-Traffic IN |
| SHAD_RUBIKA_TRAFFIC_OUT (enabled) | 771911 | SHAD-Traffic OUT |
| SHAD_RUBIKA_RDC | 820656 | RDC |
| SHAD_RUBIKA_KDC | 820657 | KDC |
| SHAD_RUBIKA_BDC | 820658 | BDC |
| SHAD_RUBIKA_MSH | 820659 | MSH |
| SHAD_RUBIKA_SHZ | 820660 | SHZ |
| SHAD_RUBIKA_ESF | 820661 | ESF |
| SHAD_RUBIKA_TBR | 831267 | TBR |
| SHAD_RUBIKA_COUNTY_SESSIONS | 820663 | FG-County |

Stat panels (Current/MAX) and Timeshift "Old data" are derived views — not separate collector series.

## Keyhan Users — 12 series

Gov/IT/CC/OMC Master+Slave and Provinces 1–4 (itemids 846150–846165).

## Live SQL contract

`ORDER BY clock DESC LIMIT 10` — no time-window filter so freshness/skew detection works.

## After deploy

```powershell
python -m collector init
python -m collector once
python -m collector status
```
