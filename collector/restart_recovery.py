"""Conservative legacy catch-up for the registered simple MySQL history queries."""
import copy
import time
from collector_v4.grid import map_source
from datetime import datetime, timezone
from collector.extract import extract_points
from collector.schema import TrafficPoint
from collector.time_normalize import check_grid_timestamp_ms
from history_collector.query_loader import build_historical_sql


def recover(client, bus, body, series, cfg, phase_sec, identity, query_hash):
    if series["series_id"] not in ("SHAD_RUBIKA_TRAFFIC", "SHAD_RUBIKA_SESSIONS"):
        return
    queries = body.get('queries', [])
    if len(queries) != 1 or queries[0].get('datasource', {}).get('type') != 'mysql' or not queries[0].get('rawSql'):
        return
    now = int(time.time())
    with bus._connection() as conn:
        last = conn.execute(f'SELECT MAX(COALESCE(source_timestamp_ms,timestamp_ms)) FROM {bus.table} WHERE series_id=? AND COALESCE(source_timestamp_ms,timestamp_ms)<=?', (series['series_id'], now*1000)).fetchone()[0]
    if last is None or now - last//1000 < 900:
        return
    start = max(0, last//1000 - 120)
    end = now - 300
    defaults = cfg.get('defaults') or {}
    # One bounded day per cycle; do not advance live cursor until caught up.
    stop = min(end, start + 86400)
    request = copy.deepcopy(body)
    query = request['queries'][0]
    query['rawSql'] = build_historical_sql(query['rawSql'], start, stop)
    query['maxDataPoints'] = 100000
    request.update({'from':str(start*1000),'to':str(stop*1000)})
    points = extract_points(client.query(request), time_field_names=series.get('time_field_names') or defaults.get('time_field_names') or ['clock*1000','time'], value_field_names=series.get('value_field_names') or defaults.get('value_field_names') or ['value'])
    points = sorted((ts,v) for ts,v in points if start*1000 <= ts <= stop*1000)
    if not points or points[-1][0] < (stop-900)*1000:
        raise RuntimeError('Legacy recovery incomplete: source has not returned the end of the requested range')
    # Check the 2-minute series for missing slots before advancing the cursor.
    # Other series may have different cadence; preserve their original behavior.
    if series['series_id'] in ('SHAD_RUBIKA_TRAFFIC','SHAD_RUBIKA_SESSIONS'):
        from collector_v4.collector import _expected_grid_coverage
        audit = _expected_grid_coverage(map_source(last)[0]+120000, stop*1000, points, now_ms=now*1000)
        if audit['missing_points']:
            raise RuntimeError('Legacy recovery incomplete: missing expected source slots')
    for ts,value in points:
        bus.publish(TrafficPoint(series_id=series['series_id'],source_timestamp_ms=ts,value_raw=value,source='grafana_ds_query',collected_at_utc=datetime.now(timezone.utc).isoformat(),source_lag_seconds=now-ts/1000,query_identity=identity,query_hash=query_hash,grid_status='on_grid' if check_grid_timestamp_ms(ts,phase_sec=phase_sec).on_grid else 'off_grid'))
    if stop < end:
        raise RuntimeError('Legacy recovery progressing; next cycle will resume before live intake')
