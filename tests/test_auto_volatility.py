import numpy as np
from src.auto_volatility import adaptive_multiplier

def test_learned_bounds():
    assert np.isclose(adaptive_multiplier(10, 1, .8, 1.2, .01), 1.2)
    assert np.isclose(adaptive_multiplier(10, 1, .8, 2.4, .01), 2.4)
    assert np.isclose(adaptive_multiplier(.1, 1, .8, 1.2, .01), .8)
    assert adaptive_multiplier(10, np.nan, np.nan, np.nan, .01) == 1
    assert adaptive_multiplier(10, 1, np.nan, np.nan, .01, 3) == 3
