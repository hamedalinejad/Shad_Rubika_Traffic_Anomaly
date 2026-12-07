import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { createChart, LineSeries, LineStyle, type IChartApi, type ISeriesApi, type Time } from "lightweight-charts";

export type FormulaV3ChartPoint = {
  timestamp_ms: number; actual: number | null; expected: number | null;
  lower_50: number | null; upper_50: number | null; lower_80: number | null; upper_80: number | null; z: number | null; sigma?: number | null; m50?: number | null; m80?: number | null;
};
type Props = { points: FormulaV3ChartPoint[]; label: string };
type Hover = { time: number; actual?: number; expected?: number; lower50?: number; upper50?: number; lower80?: number; upper80?: number; z?: number; sigma?: number; m50?: number; m80?: number } | null;
const fmt = (v?: number) => v === undefined || !Number.isFinite(v) ? "—" : new Intl.NumberFormat("en-US",{maximumFractionDigits:2,notation:Math.abs(v)>=1e9?"compact":"standard"}).format(v);
const timeText = (s:number) => new Date(s*1000).toLocaleString("en-GB",{timeZone:"Asia/Tehran",year:"numeric",month:"2-digit",day:"2-digit",hour:"2-digit",minute:"2-digit",second:"2-digit",hour12:false});

function dataSpan(points: FormulaV3ChartPoint[]) {
  if (points.length < 2) return 0;
  let min = Number.POSITIVE_INFINITY;
  let max = Number.NEGATIVE_INFINITY;
  for (const point of points) {
    if (!Number.isFinite(point.timestamp_ms)) continue;
    min = Math.min(min, point.timestamp_ms);
    max = Math.max(max, point.timestamp_ms);
  }
  return Number.isFinite(min) && Number.isFinite(max) ? max - min : 0;
}

export function FormulaV3LineChart({points,label}:Props) {
  const host=useRef<HTMLDivElement>(null), zHost=useRef<HTMLDivElement>(null);
  const chartRef=useRef<IChartApi|null>(null), zChartRef=useRef<IChartApi|null>(null);
  const lines=useRef<Record<string,ISeriesApi<"Line">>>({});
  const syncingCrosshair=useRef(false);
  const [hover,setHover]=useState<Hover>(null);
  const [rangeLabel,setRangeLabel]=useState("ALL LOADED");
  const [visible,setVisible]=useState({actual:true,expected:true,inner:true,outer:true});
  const loadedSpanMs=dataSpan(points);
  const data=useMemo(()=>points.filter(p=>Number.isFinite(p.timestamp_ms)).slice().sort((a,b)=>a.timestamp_ms-b.timestamp_ms).filter((p,i,a)=>i===0||Math.floor(p.timestamp_ms/1000)!==Math.floor(a[i-1].timestamp_ms/1000)),[points]);
  const values=useCallback((key:keyof FormulaV3ChartPoint)=>data.map(p=>{const v=p[key];return typeof v==="number"&&Number.isFinite(v)?{time:Math.floor(p.timestamp_ms/1000) as Time,value:v}:{time:Math.floor(p.timestamp_ms/1000) as Time};}),[data]);
  const bySecond=useMemo(()=>new Map(data.map(p=>[Math.floor(p.timestamp_ms/1000),p] as const)),[data]);

  useEffect(()=>{
    if(!host.current||!zHost.current||!data.length)return;
    const opts:any={autoSize:true,layout:{background:{color:"#fff"},textColor:"#52657a",fontFamily:"Inter, Segoe UI, sans-serif",fontSize:11},grid:{vertLines:{color:"#edf2f7"},horzLines:{color:"#e8eef5"}},crosshair:{mode:0,vertLine:{color:"#64748b",width:1,style:LineStyle.Dashed,labelBackgroundColor:"#334155"},horzLine:{color:"#94a3b8",width:1,style:LineStyle.Dotted,labelBackgroundColor:"#334155"}},rightPriceScale:{borderColor:"#dce5ee",autoScale:true,scaleMargins:{top:.12,bottom:.12}},timeScale:{borderColor:"#dce5ee",timeVisible:true,secondsVisible:false,rightOffset:2,minBarSpacing:.5},handleScroll:{mouseWheel:true,pressedMouseMove:true,horzTouchDrag:true,vertTouchDrag:false},handleScale:{axisPressedMouseMove:{price:true,time:true},mouseWheel:true,pinch:true,axisDoubleClickReset:true},localization:{timeFormatter:(t:Time)=>typeof t==="number"?timeText(t):String(t)}};
    const chart=createChart(host.current,{...opts,height:330});chartRef.current=chart;
    const add=(key:string,title:string,color:string,width:1|2,style=LineStyle.Solid)=>{const primary=key==="expected"||key==="actual";const s=chart.addSeries(LineSeries,{title,color,lineWidth:width,lineStyle:style,priceLineVisible:false,lastValueVisible:primary,crosshairMarkerVisible:primary});s.setData(values(key as keyof FormulaV3ChartPoint) as any);lines.current[key]=s;return s;};
    add("lower_80","80% lower","#9ac4ee",1,LineStyle.Dashed);add("upper_80","80% upper","#9ac4ee",1,LineStyle.Dashed);
    add("lower_50","50% lower","#4db6ac",1,LineStyle.Dotted);add("upper_50","50% upper","#4db6ac",1,LineStyle.Dotted);
    add("expected","Expected","#7c3aed",2);add("actual","Observed","#2563eb",2);
    const z=createChart(zHost.current,{...opts,height:132,rightPriceScale:{borderColor:"#dce5ee",autoScale:true,scaleMargins:{top:.08,bottom:.08}}});zChartRef.current=z;
    const zLine=z.addSeries(LineSeries,{title:"Z-score",color:"#7c3aed",lineWidth:2,priceLineVisible:false,lastValueVisible:true,crosshairMarkerVisible:true});
    zLine.setData(data.map(p=>typeof p.z==="number"&&Number.isFinite(p.z)?{time:Math.floor(p.timestamp_ms/1000) as Time,value:p.z}:{time:Math.floor(p.timestamp_ms/1000) as Time}));
    zLine.createPriceLine({price:3,color:"#d97706",lineWidth:1,lineStyle:LineStyle.Dashed,axisLabelVisible:true,title:"+3σ"});
    zLine.createPriceLine({price:-3,color:"#d97706",lineWidth:1,lineStyle:LineStyle.Dashed,axisLabelVisible:true,title:"−3σ"});
    zLine.createPriceLine({price:0,color:"#94a3b8",lineWidth:1,lineStyle:LineStyle.Dotted,axisLabelVisible:false});
    chart.timeScale().fitContent();z.timeScale().fitContent();
    const syncRange=(range:any)=>{if(range)z.timeScale().setVisibleLogicalRange(range);};
    chart.timeScale().subscribeVisibleLogicalRangeChange(syncRange);
    const cross=(p:any)=>{if(!p?.time||!p.seriesData){setHover(null);z.clearCrosshairPosition();return;}const get=(k:string)=>{const d=p.seriesData.get(lines.current[k]);return typeof d?.value==="number"?d.value:undefined;};const second=typeof p.time==="number"?p.time:0;const matched=bySecond.get(second);const zValue=typeof matched?.z==="number"?matched.z:undefined;setHover({time:second,actual:get("actual"),expected:get("expected"),lower50:get("lower_50"),upper50:get("upper_50"),lower80:get("lower_80"),upper80:get("upper_80"),z:zValue,sigma:matched?.sigma??undefined,m50:matched?.m50??undefined,m80:matched?.m80??undefined});if(zValue!==undefined){syncingCrosshair.current=true;z.setCrosshairPosition(zValue,p.time,zLine);syncingCrosshair.current=false;}else z.clearCrosshairPosition();};
    chart.subscribeCrosshairMove(cross);
    const zCross=(p:any)=>{if(syncingCrosshair.current||!p?.time||!p.seriesData)return;const d=p.seriesData.get(zLine);const zValue=typeof d?.value==="number"?d.value:undefined;const matched=typeof p.time==="number"?bySecond.get(p.time):undefined;setHover({time:typeof p.time==="number"?p.time:0,actual:typeof matched?.actual==="number"?matched.actual:undefined,expected:typeof matched?.expected==="number"?matched.expected:undefined,lower50:typeof matched?.lower_50==="number"?matched.lower_50:undefined,upper50:typeof matched?.upper_50==="number"?matched.upper_50:undefined,lower80:typeof matched?.lower_80==="number"?matched.lower_80:undefined,upper80:typeof matched?.upper_80==="number"?matched.upper_80:undefined,z:zValue,sigma:typeof matched?.sigma==="number"?matched.sigma:undefined,m50:typeof matched?.m50==="number"?matched.m50:undefined,m80:typeof matched?.m80==="number"?matched.m80:undefined});const yValue=typeof matched?.actual==="number"?matched.actual:typeof matched?.expected==="number"?matched.expected:undefined;const actualLine=lines.current.actual;if(yValue!==undefined&&actualLine){syncingCrosshair.current=true;chart.setCrosshairPosition(yValue,p.time,actualLine);syncingCrosshair.current=false;}};
    z.subscribeCrosshairMove(zCross);
    const ro=new ResizeObserver(()=>{if(host.current)chart.resize(host.current.clientWidth,330);if(zHost.current)z.resize(zHost.current.clientWidth,132);});ro.observe(host.current);ro.observe(zHost.current);
    return()=>{ro.disconnect();chart.unsubscribeCrosshairMove(cross);z.unsubscribeCrosshairMove(zCross);chart.remove();z.remove();chartRef.current=null;zChartRef.current=null;lines.current={};};
  },[data,values,bySecond]);

  useEffect(()=>{const map:Record<string,boolean>={actual:visible.actual,expected:visible.expected,lower_50:visible.inner,upper_50:visible.inner,lower_80:visible.outer,upper_80:visible.outer};Object.entries(map).forEach(([k,v])=>lines.current[k]?.applyOptions({visible:v}));},[visible]);
  const range=(ms:number|null,title:string)=>{if(!data.length||!chartRef.current)return;const end=data[data.length-1].timestamp_ms/1000,start=ms===null?data[0].timestamp_ms/1000:Math.max(data[0].timestamp_ms/1000,end-ms/1000);chartRef.current.timeScale().setVisibleRange({from:start as Time,to:end as Time});zChartRef.current?.timeScale().setVisibleRange({from:start as Time,to:end as Time});setRangeLabel(title);};
  const zoom=(factor:number)=>{const c=chartRef.current,r=c?.timeScale().getVisibleRange();if(!c||!r||typeof r.from!=="number"||typeof r.to!=="number")return;const mid=(r.from+r.to)/2,half=(r.to-r.from)*factor/2,from=Math.max(data[0].timestamp_ms/1000,mid-half),to=Math.min(data[data.length-1].timestamp_ms/1000,mid+half);c.timeScale().setVisibleRange({from:from as Time,to:to as Time});zChartRef.current?.timeScale().setVisibleRange({from:from as Time,to:to as Time});};
  return <section className="formula-v3-pro-chart" aria-label={"Professional telemetry line chart for "+label}>
    <div className="formula-v3-pro-toolbar"><div className="formula-v3-range-buttons">{[[900000,"15m"],[3600000,"1h"],[21600000,"6h"],[86400000,"24h"],[604800000,"7d"],[null,"All loaded"]].map(([ms,title])=><button key={String(title)} type="button" disabled={typeof ms==="number"&&loadedSpanMs<ms} className={rangeLabel===title?"active":""} onClick={()=>range(ms as number|null,String(title))}>{title}</button>)}</div><div className="formula-v3-chart-actions"><button type="button" onClick={()=>zoom(.65)}>Time +</button><button type="button" onClick={()=>zoom(1.55)}>Time −</button><button type="button" onClick={()=>{chartRef.current?.priceScale("right").applyOptions({autoScale:true});zChartRef.current?.priceScale("right").applyOptions({autoScale:true});}}>Fit Y</button><button type="button" onClick={()=>{chartRef.current?.timeScale().fitContent();zChartRef.current?.timeScale().fitContent();setRangeLabel("ALL LOADED");}}>Reset</button></div></div>
    <div className="formula-v3-pro-legend">
      <button type="button" className={visible.actual?"active":""} onClick={()=>setVisible(v=>({...v,actual:!v.actual}))}><i style={{background:"#2563eb"}}/>Observed</button>
      <button type="button" className={visible.expected?"active":""} onClick={()=>setVisible(v=>({...v,expected:!v.expected}))}><i style={{background:"#7c3aed"}}/>Expected</button>
      <button type="button" className={visible.inner?"active":""} onClick={()=>setVisible(v=>({...v,inner:!v.inner}))}><i style={{background:"#4db6ac"}}/>50% boundaries</button>
      <button type="button" className={visible.outer?"active":""} onClick={()=>setVisible(v=>({...v,outer:!v.outer}))}><i style={{background:"#9ac4ee"}}/>80% boundaries</button>
    </div>
    <div ref={host} className="formula-v3-pro-canvas"/>
    {hover&&<div className="formula-v3-crosshair-readout"><strong>{timeText(hover.time)} Iran</strong><span>Observed <b>{fmt(hover.actual)}</b></span><span>Expected <b>{fmt(hover.expected)}</b></span><span>50% <b>{fmt(hover.lower50)} – {fmt(hover.upper50)}</b></span><span>80% <b>{fmt(hover.lower80)} – {fmt(hover.upper80)}</b></span><span>Z <b>{fmt(hover.z)}</b></span><span>Sigma <b>{fmt(hover.sigma)}</b></span><span>m50 <b>{fmt(hover.m50)}</b></span><span>m80 <b>{fmt(hover.m80)}</b></span></div>}
    <div className="formula-v3-z-heading">WALK-FORWARD Z-SCORE · ±3σ GUIDES · VISIBLE-RANGE AUTOSCALE</div><div ref={zHost} className="formula-v3-pro-z-canvas"/>
    <small className="formula-v3-pro-foot">{data.length.toLocaleString("en-US")} timestamps · 2-minute telemetry points · line series only · no candle aggregation · wheel/pinch zoom · drag pan · independent value autoscale</small>
  </section>;
}

export type TelemetryLineItem = {
  key: string; label: string; color: string;
  points: Array<{timestamp_ms:number;value:number}>;
  baseline: Array<{timestamp_ms:number;value:number;low?:number|null;high?:number|null;innerLow?:number|null;innerHigh?:number|null}>;
};
type TelemetryProps = {series:TelemetryLineItem[];bands:{outer:boolean;inner:boolean;median:boolean};thresholds:{abovePercent:number|null;belowPercent:number|null};label:string};
export function TelemetryLineChart({series,bands,thresholds,label}:TelemetryProps) {
  const host=useRef<HTMLDivElement>(null), chartRef=useRef<IChartApi|null>(null);
  const [hover,setHover]=useState<{time:number;rows:Array<{label:string;value?:number;color:string}>}|null>(null);
  const allTimes=useMemo(()=>series.flatMap(s=>[...s.points,...s.baseline].map(p=>p.timestamp_ms)).filter(Number.isFinite).sort((a,b)=>a-b),[series]);
  const span=allTimes.length>1?allTimes[allTimes.length-1]-allTimes[0]:0;
  useEffect(()=>{
    if(!host.current||!series.length||!allTimes.length)return;
    const chart=createChart(host.current,{autoSize:true,height:310,layout:{background:{color:"#fff"},textColor:"#52657a",fontFamily:"Inter, Segoe UI, sans-serif",fontSize:11},grid:{vertLines:{color:"#edf2f7"},horzLines:{color:"#e8eef5"}},crosshair:{mode:0,vertLine:{color:"#64748b",width:1,style:LineStyle.Dashed,labelBackgroundColor:"#334155"},horzLine:{color:"#94a3b8",width:1,style:LineStyle.Dotted,labelBackgroundColor:"#334155"}},rightPriceScale:{borderColor:"#dce5ee",autoScale:true,scaleMargins:{top:.12,bottom:.12}},timeScale:{borderColor:"#dce5ee",timeVisible:true,secondsVisible:false,rightOffset:2,minBarSpacing:.5},handleScroll:{mouseWheel:true,pressedMouseMove:true,horzTouchDrag:true,vertTouchDrag:false},handleScale:{axisPressedMouseMove:{price:true,time:true},mouseWheel:true,pinch:true,axisDoubleClickReset:true}});
    chartRef.current=chart;
    const refs:Array<{api:ISeriesApi<"Line">;label:string;color:string}>=[];
    const gapData=(rows:Array<{timestamp_ms:number;value:number}>)=>{
      const sorted=rows.slice().sort((a,b)=>a.timestamp_ms-b.timestamp_ms);
      const ordered=sorted.filter((p,i,a)=>i===0||Math.floor(p.timestamp_ms/1000)!==Math.floor(a[i-1].timestamp_ms/1000));
      const deltas=ordered.slice(1).map((p,i)=>p.timestamp_ms-ordered[i].timestamp_ms).filter(d=>d>0).sort((a,b)=>a-b);
      const typical=deltas.length?deltas[Math.floor((deltas.length-1)/2)]:120000;
      const out:Array<any>=[];
      ordered.forEach((p,i)=>{if(i&&p.timestamp_ms-ordered[i-1].timestamp_ms>Math.max(120000,typical*2.5)){const missing=Math.floor(ordered[i-1].timestamp_ms/1000)+120;out.push({time:missing as Time});}out.push({time:Math.floor(p.timestamp_ms/1000) as Time,value:p.value});});
      return out;
    };
    const add=(title:string,color:string,rows:Array<{timestamp_ms:number;value:number}>,width:1|2,style=LineStyle.Solid,showLastValue=false)=>{
      const clean=rows.filter(p=>Number.isFinite(p.timestamp_ms)&&Number.isFinite(p.value));
      if(!clean.length)return;
      const line=chart.addSeries(LineSeries,{title,color,lineWidth:width,lineStyle:style,priceLineVisible:false,lastValueVisible:showLastValue,crosshairMarkerVisible:showLastValue});
      line.setData(gapData(clean) as any);refs.push({api:line,label:title,color});
    };
    for(const item of series){
      if(bands.outer){
        add(item.label+" 80% lower","#9ac4ee",item.baseline.filter(p=>typeof p.low==="number").map(p=>({timestamp_ms:p.timestamp_ms,value:p.low as number})),1,LineStyle.Dashed);
        add(item.label+" 80% upper","#9ac4ee",item.baseline.filter(p=>typeof p.high==="number").map(p=>({timestamp_ms:p.timestamp_ms,value:p.high as number})),1,LineStyle.Dashed);
      }
      if(bands.inner){
        add(item.label+" 50% lower","#4db6ac",item.baseline.filter(p=>typeof p.innerLow==="number").map(p=>({timestamp_ms:p.timestamp_ms,value:p.innerLow as number})),1,LineStyle.Dotted);
        add(item.label+" 50% upper","#4db6ac",item.baseline.filter(p=>typeof p.innerHigh==="number").map(p=>({timestamp_ms:p.timestamp_ms,value:p.innerHigh as number})),1,LineStyle.Dotted);
      }
      if(bands.median)add(item.label+" median","#c026d3",item.baseline.map(p=>({timestamp_ms:p.timestamp_ms,value:p.value})),2,LineStyle.Dashed,true);
      if(thresholds.abovePercent!==null)add("Upper threshold","#d97706",item.baseline.map(p=>({timestamp_ms:p.timestamp_ms,value:p.value+Math.abs(p.value)*thresholds.abovePercent!/100})),1,LineStyle.LargeDashed);
      if(thresholds.belowPercent!==null)add("Lower threshold","#dc6b6b",item.baseline.map(p=>({timestamp_ms:p.timestamp_ms,value:p.value-Math.abs(p.value)*thresholds.belowPercent!/100})),1,LineStyle.LargeDashed);
      // Observed telemetry is deliberately added last so it remains visible
      // when it overlaps the expected curve or prediction-band boundaries.
      add(item.label,item.color,item.points,2,LineStyle.Solid,true);
    }
    chart.timeScale().fitContent();
    const cross=(p:any)=>{if(!p?.time||!p.seriesData){setHover(null);return;}const rows=refs.map(ref=>{const d=p.seriesData.get(ref.api);return {label:ref.label,value:typeof d?.value==="number"?d.value:undefined,color:ref.color};});setHover({time:typeof p.time==="number"?p.time:0,rows});};
    chart.subscribeCrosshairMove(cross);
    const ro=new ResizeObserver(()=>{if(host.current)chart.resize(host.current.clientWidth,310);});ro.observe(host.current);
    return()=>{ro.disconnect();chart.unsubscribeCrosshairMove(cross);chart.remove();chartRef.current=null;};
  },[series,bands,thresholds,allTimes]);
  const zoom=(factor:number)=>{const c=chartRef.current,r=c?.timeScale().getVisibleRange();if(!c||!r||typeof r.from!=="number"||typeof r.to!=="number")return;const mid=(r.from+r.to)/2,half=(r.to-r.from)*factor/2;c.timeScale().setVisibleRange({from:Math.max(allTimes[0]/1000,mid-half) as Time,to:Math.min(allTimes[allTimes.length-1]/1000,mid+half) as Time});};
  return <section className="formula-v3-pro-chart" aria-label={"Interactive line chart for "+label}>
    <div className="formula-v3-pro-toolbar"><span className="formula-v3-z-heading">TELEMETRY · LINE SERIES · VISIBLE-RANGE AUTOSCALE</span><div className="formula-v3-chart-actions"><button type="button" onClick={()=>zoom(.65)}>Time +</button><button type="button" onClick={()=>zoom(1.55)}>Time −</button><button type="button" onClick={()=>chartRef.current?.priceScale("right").applyOptions({autoScale:true})}>Fit Y</button><button type="button" onClick={()=>chartRef.current?.timeScale().fitContent()}>Reset</button></div></div>
    <div ref={host} className="formula-v3-pro-canvas"/>
    {hover&&<div className="formula-v3-crosshair-readout"><strong>{timeText(hover.time)} Iran</strong>{hover.rows.map(row=><span key={row.label}><i style={{display:"inline-block",width:7,height:7,borderRadius:8,background:row.color,marginRight:5}}/>{row.label} <b>{fmt(row.value)}</b></span>)}</div>}
    <small className="formula-v3-pro-foot">{allTimes.length.toLocaleString("en-US")} timestamps · {span>0?(span/3600000).toFixed(2)+" hours loaded":"single timestamp"} · no candle aggregation · line gaps preserved · wheel/pinch zoom · drag pan</small>
  </section>;
}
