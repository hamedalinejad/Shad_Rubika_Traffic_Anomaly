from band_exit_report import band_episodes
from core.features import nearest_grid_timestamp_ms
from src.formula_v4_incremental import _bool

def test_delayed_slots():
    t = 1783197060000
    for delay in (0, 10000, 59999, 60000):
        assert nearest_grid_timestamp_ms(t + delay) == (t, delay)

def test_gap_is_not_recovery():
    def p(t, score, actual=120):
        return dict(timestamp_ms=t, score_ratio=score, actual=actual, expected=100)
    events = band_episodes([p(60000, 2), p(180000, 2), p(420000, .5), p(540000, 2, 80), p(660000, .5)])
    assert events[0]['end_reason'] == 'gap'
    assert events[0]['return_timestamp_ms'] is None
    assert events[1]['direction'] == 'below'
    assert events[1]['return_timestamp_ms'] == 660000

def test_serialized_boolean():
    assert not _bool('false')
    assert _bool('true')
