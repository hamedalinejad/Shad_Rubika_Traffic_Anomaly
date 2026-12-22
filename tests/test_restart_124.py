import unittest, tempfile, time
from pathlib import Path
from unittest.mock import patch, Mock
from collector.bus import PointBus
from collector.schema import TrafficPoint
from collector.restart_recovery import recover
from collector_v4.grid import floor_slot, GRID_MS
from collector_v4.collector import _expected_grid_coverage

class RestartTests(unittest.TestCase):
    def test_legacy_two_day_restart(self):
        now = 1700000000
        last = floor_slot(now*1000-48*3600000)
        series = {'series_id':'SHAD_RUBIKA_TRAFFIC'}
        body = {'queries':[{'datasource':{'type':'mysql'},'rawSql':"SELECT clock*1000 AS time, value FROM zabbix.history_uint WHERE itemid=1 ORDER BY clock DESC LIMIT 10"}]}
        with tempfile.TemporaryDirectory() as d:
            bus = PointBus(Path(d)/'bus.sqlite','points')
            bus.publish(TrafficPoint(series_id=series['series_id'],source_timestamp_ms=last,value_raw=1))
            client=Mock()
            def points(*args,**kwargs):
                import re
                sql=client.query.call_args.args[0]['queries'][0]['rawSql']
                a,b=map(int,re.search(r'clock >= (\d+) AND clock <= (\d+)',sql).groups())
                return [(t,2) for t in range(floor_slot(a*1000),b*1000+1,GRID_MS) if t>=a*1000]
            with patch('collector.restart_recovery.time.time',return_value=now),patch('collector.restart_recovery.extract_points',side_effect=points):
                for _ in range(3):
                    try: recover(client,bus,body,series,{},60,'query','hash')
                    except RuntimeError as e:
                        self.assertIn('progressing',str(e))
            rows=bus.recent(2000)
            self.assertGreater(len(rows),1430)
            self.assertEqual(len(rows),len({r['source_timestamp_ms'] for r in rows}))
            self.assertLess(now*1000-max(r['source_timestamp_ms'] for r in rows), 600000)

    def test_48h_delayed_grid(self):
        start=60000; end=start+48*3600000
        points=[(t+60000,1) for t in range(start,end,GRID_MS)]
        audit=_expected_grid_coverage(start,end,points,now_ms=end+600000)
        self.assertEqual(audit['expected_points'],1440)
        self.assertEqual(audit['missing_points'],0)
