# کنترل کیفیت PHASE A + B

## Compile
- `core/baseline_versions.py`, `baseline_store.py`, `worker.py`, `bus_consumer.py`
- `collector/schema.py`, `bus.py`
- `src/baseline.py`, `prepare_historical.py`
- همه بدون SyntaxError

## PHASE A
| مورد | وضعیت |
|------|--------|
| Registry-only catalog | OK |
| بدون WAF name filter | OK |
| RawPoint alias mapping | OK |
| Bus conflict retain-first | OK |
| Worker table/series isolation | OK |

## PHASE B
| مورد | وضعیت |
|------|--------|
| versions/{id} + active.json | OK |
| auto_discover در core.json | **اصلاح شد → false** |
| Core load فقط active | OK |
| adaptive min_samples | حذف شده |
| point_source conflict/interpolated exclude | OK |

## ریسک باقی‌مانده
- محیط CI بدون pyarrow نمی‌تواند parquet را runtime تست کند (سرور NOC معمولاً دارد).
- Ruleهای canonical فعلاً **موازی** legacy detectors اجرا می‌شوند تا C1.4.3.
