"""Evaluate saved walk-forward predictions, without changing the model."""
import argparse
import csv
import json
import math
from collections import defaultdict
from datetime import datetime, timezone, timedelta

def evaluate(rows):
    groups = defaultdict(lambda: [0, 0., 0., 0., 0., 0., 0])
    seen = set()
    for row in rows:
        if row.get('status') != 'READY':
            continue
        try:
            t = int(row['timestamp_ms']); actual = float(row.get('value_raw', row.get('value'))); expected = float(row['expected'])
            if t <= 0 or t % 120000 != 60000 or not all(math.isfinite(x) and x >= 0 for x in (actual, expected)): continue
            dt = datetime.fromtimestamp(t / 1000, timezone(timedelta(hours=3, minutes=30)))
        except (ValueError, TypeError, KeyError, OverflowError, OSError): continue
        series = row.get('series_id') or 'default'
        if (series,t) in seen: raise ValueError('Duplicate series/slot in evaluation')
        seen.add((series,t))
        for level in (50,80,95):
            try: lo, hi = float(row[f'lower_{level}']), float(row[f'upper_{level}'])
            except (ValueError,TypeError,KeyError): continue
            if not (math.isfinite(lo) and math.isfinite(hi) and 0 <= lo <= hi): continue
            alpha = 1-level/100
            score = hi-lo + 2/alpha * (max(lo-actual,0)+max(actual-hi,0))
            for key in ((series,'all',level),(series,f'{dt.strftime("%a")} {dt.hour:02d}:00',level)):
                g=groups[key]; g[0]+=1; g[1]+=lo<=actual<=hi; g[2]+=hi-lo; g[3]+=score; g[4]+=abs(actual-expected); g[5]+=actual; g[6]+=actual<lo
    return [dict(series=k[0],period=k[1],band=k[2],n=g[0],coverage=g[1]/g[0],mean_width=g[2]/g[0],mean_interval_score=g[3]/g[0],mae=g[4]/g[0],wape=g[4]/g[5] if g[5] else None,below=g[6],above=g[0]-g[1]-g[6]) for k,g in sorted(groups.items())]

if __name__ == '__main__':
    parser=argparse.ArgumentParser(description=__doc__); parser.add_argument('csv'); args=parser.parse_args()
    with open(args.csv,encoding='utf-8-sig',newline='') as f: print(json.dumps(evaluate(csv.DictReader(f)),indent=2))
