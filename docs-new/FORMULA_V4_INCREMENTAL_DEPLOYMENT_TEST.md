# Formula V4 incremental deployment test

## Scope

This release keeps Collector V4 Hot/Cold SQLite as the sole observation source. Formula V4 may use a validated active Core Baseline, or the newest fully validated unactivated version as a read-only preview. It never activates a Core Baseline automatically.

The first calculation for a Series builds the complete causal context and persists a Formula V4 model checkpoint. Later append-only Collector changes advance that checkpoint by processing only newly appended observations. A corrected/deleted/late historical point, changed model configuration, or changed Baseline signature rejects checkpoint reuse and triggers a complete causal rebuild.

## Deploy

1. Deploy the `newbaseline-v3.2` branch and retain `data/baseline/formula_v3_live_cache.sqlite` across normal application restarts. The checkpoint is disposable/rebuildable, but deleting it forces a full initial replay.
2. Keep Collector V4 Hot/Cold SQLite and `data/baseline` in the same deployment as the application. Do not copy a checkpoint between different Collector databases or Baseline versions.
3. Build the dashboard from the repository's locked dependencies:

   ```powershell
   cd web-dashboard
   npm ci
   npm run build
   ```

4. Validate Python modules before starting the services:

   ```powershell
   cd ..
   python -m compileall -q main.py process_utils.py collector core src history_collector scripts web-dashboard/dashboard_api web-dashboard/server.py
   ```

## Live validation

After startup, inspect Formula V4 diagnostics per Series.

| `calculation_mode` | Meaning |
| --- | --- |
| `full_rebuild` | Initial model build, or safe rebuild after a configuration/Baseline/source-history change. |
| `incremental_append` | Only newly appended canonical observations were evaluated. |
| `persistent_checkpoint_reuse` | Same source revision and same requested timestamps; checkpoint was served without reading 100 days again. |
| `checkpoint_reuse_after_source_revision` | Collector revision changed, but the verified historical prefix was unchanged and no new points required recomputation. |

Also verify:

- `active_core_baseline.status` is `active` or `candidate_not_activated`, as applicable.
- `active_core_baseline.matched_ready_slots` and `coverage_ratio` are non-zero for the expected Series/time range.
- `seasonal_base_source` identifies the active/candidate Core Baseline where that slot was READY; missing/non-READY Baseline slots use the six-week Formula V4 reference.
- `level_applied` is `0` whenever current Level support is insufficient or stale. The prior `level` remains visible for audit.
- `incremental_recomputed_points` is close to the number of newly appended Collector observations, not the full 100-day count.
- A source correction/deletion/late-arriving timestamp results in `calculation_mode=full_rebuild`, never incremental reuse.

The 15-second dashboard poll is Formula V4-only. It must not refresh `/api/source-dashboard` or `/api/core/baseline-curves`; the normal source refresh remains independent.

## Level-profile replay

The replay is read-only by default and evaluates the configured candidate windows over 28 selection days plus a 7-day holdout. It uses the same validated Core Baseline inputs as the live Formula V4 evaluator.

```powershell
python scripts/replay_formula_v4.py --series-id SHAD_RUBIKA_SESSIONS --series-id SHAD_RUBIKA_TRAFFIC
```

Review the generated JSON/CSV report under `reports/formula_v4_replay`. A profile is not selected unless selection improvement, the holdout guardrail, and all event/data-quality stress guardrails pass. Only after reviewing the report should an operator explicitly rerun with `--apply`; that operation backs up `config/baseline.json` before changing the selected profile.

## Acceptance

Do not accept deployment based only on a successful build. Confirm all of the following with the live Collector data:

- Both Sessions and Traffic show an active or validated candidate Baseline source.
- Expected is available from the first completed full calculation; a stale Level does not displace Seasonal Base.
- First unchanged refreshes use the checkpoint/cache and do not scan the full history.
- New Collector rows use incremental append; historical edits/deletions cause a full rebuild.
- Process restart preserves checkpoint reuse.
- Replay reports a valid selected/current profile and passing holdout/stress guardrails before any profile is applied.

The deployment workflow does not automatically activate candidate Baselines or apply replay-selected profiles.