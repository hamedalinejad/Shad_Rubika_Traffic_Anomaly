# Restore core/worker.py (اقدام فوری)

اگر `core/worker.py` فقط شامل `PLACEHOLDER` است، از آخرین commit سالم قبل از آن برگردانید:

```bat
git checkout 3dd7a5fecc42b8ed39667f761fe2b9d26e2d2812 -- core/worker.py
```

سپس این یک بلوک را عوض کنید تا warning signature برطرف شود:

جایگزین:

```python
                "loaded_file_signature": [
                    [path, size, mtime_ns]
                    for path, size, mtime_ns in getattr(self, "_baseline_signature", ())
                ],
```

با:

```python
                "loaded_file_signature": [
                    list(item) for item in getattr(self, "_baseline_signature", ())
                ],
```

## Collector runner (پچ محلی)

در `collector/runner.py`:

1) داخل `_should_retry_data` در ابتدای تابع:

```python
    if result.get("off_grid"):
        return False
```

2) قبل از `if cycle_had_new_point:` برای final_state:

```python
                    if result.get("off_grid"):
                        final_state = "OFF_GRID"
                        final_detail = (
                            f"Source timestamp off fixed grid · {fmt_iran(result['timestamp_ms'])} Iran · "
                            f"value={result['value']:,} · lag={result['lag_seconds']/60:.1f}m · not stored"
                        )
                    elif cycle_had_new_point:
```

جزئیات تشخیص: `docs-new/RUNTIME_DIAGNOSIS_2026-11-04.md`
