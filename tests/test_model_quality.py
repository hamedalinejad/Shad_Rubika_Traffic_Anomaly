from model_quality import evaluate
import pytest

def test_interval_score():
    row=dict(status='READY',timestamp_ms=60000,value_raw=20,expected=10,lower_95=8,upper_95=12)
    result=next(r for r in evaluate([row]) if r['period']=='all')
    assert result['coverage']==0
    assert result['mean_interval_score']==pytest.approx(324)
    assert result['above']==1
    with pytest.raises(ValueError): evaluate([row,row])
