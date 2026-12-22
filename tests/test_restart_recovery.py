from collector_v4.collector import _restart_ranges, _expected_grid_coverage

def test_two_day_outage_ranges():
    now = 1_800_000_000_000
    start = now - 48*3600_000 - 900_000
    ranges = _restart_ranges(start, now)
    assert ranges[0][1] == now
    assert ranges[0][0] <= now - 12*3600_000
    assert ranges[-1][0] <= start
    assert all(a[0] <= b[1] for a,b in zip(ranges,ranges[1:]))
    assert all(e-s <= 12*3600_000+240_000 for s,e in ranges)

def test_normal_tail_not_split():
    assert _restart_ranges(1_800_000_000_000-900_000,1_800_000_000_000)==[]

def test_delayed_timestamp_at_maturity_boundary():
    start=60_000
    result=_expected_grid_coverage(start,240_000,[(110_000,1)],now_ms=390_000,source_lag_seconds=300)
    assert result['missing_points']==0
