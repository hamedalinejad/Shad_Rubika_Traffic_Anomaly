"""Causal candidate calibration of existing Formula V4 replay predictions.
Never modifies production artifacts. Input must be genuine walk-forward rows.
"""
import csv, argparse, math
from collections import defaultdict, deque
from datetime import datetime, timezone, timedelta
from statistics import median

GRID=120000
TZ=timezone(timedelta(hours=3,minutes=30))

def quantile(values,p):
    v=sorted(values); i=(len(v)-1)*p; a=int(i)
    return v[a]+(v[min(a+1,len(v)-1)]-v[a])*(i-a)

def calibrate(rows):
    histories=defaultdict(deque); seen=set()
    for row in sorted(rows,key=lambda r:(str(r.get('series_id') or 'default'),int(r['timestamp_ms']))):
        out=dict(row); t=int(row['timestamp_ms']); sid=row.get('series_id') or 'default'
        if (sid,t) in seen: raise ValueError('duplicate series/slot')
        seen.add((sid,t)); out['shadow_status']='UNAVAILABLE'
        try:
            y=float(row.get('value_raw',row.get('value'))); e=float(row['expected']); lo=float(row['lower_95']); hi=float(row['upper_95'])
            if row.get('status')!='READY' or t%GRID!=60000 or t<=0 or not all(math.isfinite(x) and x>=0 for x in (y,e,lo,hi)) or not lo<e<hi: raise ValueError()
        except (ValueError,TypeError,KeyError): yield out; continue
        try: dt=datetime.fromtimestamp(t/1000,TZ)
        except (ValueError,OverflowError,OSError): yield out; continue
        key=(sid,dt.weekday(),dt.hour//2)
        q=histories[key]
        while q and q[0][0]<t-91*86400000: q.popleft()
        # Publication lag: only use errors from slots at least six minutes older.
        eligible=[v for ts,v in q if ts<=t-360000]
        weeks={ts//604800000 for ts,v in q if ts<=t-360000}
        if len(eligible)>=120 and len(weeks)>=4:
            center=max(-.15,min(.15,median(eligible)))
            mid=median(eligible)
            mad=median([abs(v-mid) for v in eligible])
            radius=max(.03,6*1.4826*mad)
            robust=[max(center-radius,min(center+radius,v)) for v in eligible]
            out["shadow_clipped_history_n"]=sum(a!=b for a,b in zip(eligible,robust))
            base=math.log1p(e); left=base-math.log1p(lo); right=math.log1p(hi)-base
            out['shadow_expected']=math.expm1(max(0,base+center)); out['shadow_status']='READY'; out['shadow_n']=len(eligible)
            for level in (50,80,95):
                a=(1-level/100)/2
                floor=.01*{50:.25,80:.65,95:1}[level]
                low=min(center-floor,quantile(robust,a)); high=max(center+floor,quantile(robust,1-a))
                # Bound experimental widths relative to existing outer envelope.
                low=max(center-max(floor,1.25*left),low); high=min(center+max(floor,1.25*right),high)
                out[f'shadow_lower_{level}']=math.expm1(max(0,base+low)); out[f'shadow_upper_{level}']=math.expm1(max(0,base+high))
        q.append((t,math.log1p(y)-math.log1p(e)))
        yield out

def main():
    p=argparse.ArgumentParser(description=__doc__); p.add_argument('input'); p.add_argument('output'); a=p.parse_args()
    with open(a.input,encoding='utf-8-sig',newline='') as f: rows=list(calibrate(csv.DictReader(f)))
    fields=list(dict.fromkeys(k for r in rows for k in r))
    with open(a.output,'w',encoding='utf-8',newline='') as f:
        w=csv.DictWriter(f,fieldnames=fields); w.writeheader(); w.writerows(rows)
if __name__=='__main__': main()
