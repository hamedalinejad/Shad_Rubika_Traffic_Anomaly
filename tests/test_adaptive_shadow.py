import unittest
from adaptive_shadow import calibrate, GRID

class ShadowTests(unittest.TestCase):
    def rows(self):
        start=1704067260000
        return [dict(series_id='traffic',timestamp_ms=start+w*604800000+i*GRID,status='READY',value=100+i%3,expected=100,lower_95=80,upper_95=120) for w in range(6) for i in range(60)]
    def test_causal_and_nested(self):
        rows=self.rows(); result=list(calibrate(rows)); ready=[r for r in result if r['shadow_status']=='READY']; self.assertTrue(ready)
        for r in ready:
            self.assertLessEqual(r['shadow_lower_95'],r['shadow_lower_80']); self.assertLessEqual(r['shadow_upper_80'],r['shadow_upper_95'])
        rows[-1]['value']=100000; changed=list(calibrate(rows)); self.assertEqual(result[-1]['shadow_expected'],changed[-1]['shadow_expected'])
    def test_duplicate(self):
        r=self.rows()[0]; self.assertRaises(ValueError,lambda:list(calibrate([r,r])))
