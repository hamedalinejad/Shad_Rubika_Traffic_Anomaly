import unittest
from adaptive_shadow import calibrate, GRID
from test_adaptive_shadow import ShadowTests

class SharpnessTests(unittest.TestCase):
    def test_flat_floor_and_nested(self):
        rows=ShadowTests().rows()
        for r in rows:r['value']=100
        ready=[r for r in calibrate(rows) if r['shadow_status']=='READY']
        self.assertTrue(ready)
        for r in ready:
            self.assertLess(r['shadow_lower_95'],r['shadow_lower_80'])
            self.assertLess(r['shadow_upper_80'],r['shadow_upper_95'])
    def test_spike_history_clipped(self):
        rows=ShadowTests().rows()
        for r in rows:r['value']=100
        for i in range(0,60,5):rows[i]['value']=10000
        ready=[r for r in calibrate(rows) if r['shadow_status']=='READY']
        self.assertTrue(any(r['shadow_clipped_history_n']>0 for r in ready))
        self.assertLess(ready[-1]['shadow_upper_95'],110)
