import { useEffect, useMemo, useRef, useState } from "react";
import { createChart, LineSeries, LineStyle, type IChartApi, type ISeriesApi, type Time } from "lightweight-charts";

const fmt = (v?: number) => v === undefined || !Number.isFinite(v) ? "—" : new Intl.NumberFormat("en-US",{maximumFractionDigits:2,notation:Math.abs(v)>=1e9?"compact":"standard"}).format(v);
const timeText = (s:number) => new Date(s*1000).toLocaleString("en-GB",{timeZone:"Asia/Tehran",year:"numeric",month:"2-digit",day:"2-digit",hour:"2-digit",minute:"2-digit",second:"2-digit",hour12:false});

export type TelemetryLineItem = {
  key: string; label: string; color: string;
  points: Array<{timestamp_ms:number;value:number}>;
  baseline: Array<{timestamp_ms:number;value:number;low?:number|null;high?:number|null;innerLow?:number|null;innerHigh?:number|null}>;
};
type TelemetryProps = {series:TelemetryLineItem[];bands:{outer:boolean;inner:boolean;median:boolean};thresholds:{abovePercent:number|null;belowPercent:number|null};label:string};
export function TelemetryLineChart({series,bands,thresholds,label}:TelemetryProps) {
  const host=useRef<HTMLDivElement>(null), chartRef=useRef<IChartApi|null>(null);
  const [hover,setHover]=useState<{time:number;rows:Array<{label:string;value?:number;color:string}>}|null>(null);
  const baselineVisible = bands.outer || bands.inner || bands.median || thresholds.abovePercent !== null || thresholds.belowPercent !== null;
  const allTimes=useMemo(()=>series.flatMap(s=>[...s.points,...(baselineVisible?s.baseline:[])].map(p=>p.timestamp_ms)).filter(Number.isFinite).sort((a,b)=>a-b),[series,baselineVisible]);
  const span=allTimes.length>1?allTimes[allTimes.length-1]-allTimes[0]:0;
  useEffect(()=>{
    if(!host.current||!series.length||!allTimes.length)return;
    const chart=createChart(host.current,{autoSize:true,height:310,layout:{background:{color:"#fff"},textColor:"#52657a",fontFamily:"Inter, Segoe UI, sans-serif",fontSize:11},grid:{vertLines:{color:"#edf2f7"},horzLines:{color:"#e8eef5"}},crosshair:{mode:0,vertLine:{color:"#64748b",width:1,style:LineStyle.Dashed,labelBackgroundColor:"#334155"},horzLine:{color:"#94a3b8",width:1,style:LineStyle.Dotted,labelBackgroundColor:"#334155"}},rightPriceScale:{borderColor:"#dce5ee",autoScale:true,scaleMargins:{top:.12,bottom:.12}},timeScale:{borderColor:"#dce5ee",timeVisible:true,secondsVisible:false,rightOffset:2,minBarSpacing:.5},handleScroll:{mouseWheel:true,pressedMouseMove:true,horzTouchDrag:true,vertTouchDrag:false},handleScale:{axisPressedMouseMove:{price:true,time:true},mouseWheel:true,pinch:true,axisDoubleClickReset:true}});
    chartRef.current=chart;
    const refs:Array<{api:ISeriesApi<"Line">;label:string;color:string}>=[];
    const gapData=(rows:Array<{timestamp_ms:number;value:number}>)=>{
      const sorted=rows.slice().sort((a,b)=>a.timestamp_ms-b.timestamp_ms);
      const ordered=sorted.reduce<Array<{timestamp_ms:number;value:number}>>((acc,p)=>{const second=Math.floor(p.timestamp_ms/1000);if(acc.length&&Math.floor(acc[acc.length-1].timestamp_ms/1000)===second)acc[acc.length-1]=p;else acc.push(p);return acc;},[]);
      const deltas=ordered.slice(1).map((p,i)=>p.timestamp_ms-ordered[i].timestamp_ms).filter(d=>d>0).sort((a,b)=>a-b);
      const typical=deltas.length?deltas[Math.floor((deltas.length-1)/2)]:120000;
      const out:Array<any>=[];
      ordered.forEach((p,i)=>{if(i&&p.timestamp_ms-ordered[i-1].timestamp_ms>Math.max(120000,typical*1.5)){const missing=Math.floor((ordered[i-1].timestamp_ms+p.timestamp_ms)/2000);out.push({time:missing as Time});}out.push({time:Math.floor(p.timestamp_ms/1000) as Time,value:p.value});});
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
