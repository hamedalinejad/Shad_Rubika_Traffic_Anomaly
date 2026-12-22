import numpy as np
from src.baseline_v4 import adaptive_candidate

def test_shadow_is_causal_and_guards_jump():
    x = np.log1p(np.linspace(100, 120, 1000))
    center = np.full(len(x), np.log1p(100.))
    a,w = adaptive_candidate(x, center, .008)
    changed = x.copy(); changed[800:] -= .5
    b,v = adaptive_candidate(changed, center, .008)
    np.testing.assert_array_equal(a[:801], b[:801])
    assert v[801:831].max() == 0
    assert w[799] > 0

def test_long_outage_and_recovery():
    x = np.full(1200, np.log1p(100.))
    x[:700] += np.linspace(.0,.1,700)
    x[700:900] = x[699] - .5
    x[900:] = x[699]
    center = np.full(len(x), np.log1p(90.))
    _, w = adaptive_candidate(x, center, .008)
    assert np.all(w[701:906] == 0)
    assert w[920] > 0
