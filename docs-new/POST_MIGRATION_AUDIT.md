# Post-Migration Full Audit (updated)

## Residual risks — closed

| Risk | Resolution |
|------|------------|
| DetectionStore dual-write | `_save_detection` is no-op; worker `self.detections = None`; EvaluationStore sole SoT |
| Dead config keys (shadow/profiles/…) | Removed from `config/core.json` |
| Retired detector defaults in config.py | l2/l3/l4 default blocks trimmed |
| tests importing deleted modules | Removed |
| `config/detection.json` | Deleted; `src/config.py` no longer loads it |
| Empty `.github/` | Removed |
| Architecture doc drift | `core/CORE_ARCHITECTURE.md` rewritten to canonical path |

## Runtime checks

- `load_core_config` → 3 canonical rules
- No `ops_monitor` / `feedback` / `shadow` in active config
- `process_point` persists only via EvaluationStore
- Worker / pipeline compile + import OK

## Product path

Bus → features → canonical rules → **EvaluationStore** → Dashboard formal APIs.
