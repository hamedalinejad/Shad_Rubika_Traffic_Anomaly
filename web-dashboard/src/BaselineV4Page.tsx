import { useCallback, useEffect, useMemo, useState } from "react";
import { Database, Layers3, ShieldCheck, Clock3, Play, AlertTriangle, RefreshCw } from "lucide-react";
import { fetchBaselineV4BuildJob, fetchBaselineV4HistoryBackfillJob, fetchBaselineV4Info, fetchBaselineV4Runs, fetchLatestBaselineV4BuildJob, fetchLatestBaselineV4HistoryBackfill, postBaselineV4Build, postBaselineV4HistoryBackfill } from "./api/client";

type Graph = { graph_id:string; display_name:string; series_id:string };
type BuildResult = {
 graph_id:string; artifact_id:string; status:string;
 quality:any; source:any; seasonal:any; calibration:any; diagnostics:any;
};
const fmt=(v:any,d=2)=>v===null||v===undefined||!Number.isFinite(Number(v))?"—":Number(v).toLocaleString(undefined,{maximumFractionDigits:d});
export function BaselineV4Page(){
 const [graphs,setGraphs]=useState<Graph[]>([]);
 const [selected,setSelected]=useState<string[]>(["shad_rubika_traffic","shad_rubika_sessions"]);
 const [loading,setLoading]=useState(false);
 const [activeJobId,setActiveJobId]=useState<string|null>(null);
 const [jobStatus,setJobStatus]=useState<any>(null);
 const [initializing,setInitializing]=useState(true);
 const [error,setError]=useState("");
 const [errorDetails,setErrorDetails]=useState<any[]>([]);
 const [results,setResults]=useState<BuildResult[]>([]);
 const [buildErrors,setBuildErrors]=useState<any[]>([]);
 const [runs,setRuns]=useState<Record<string,any[]>>({});
 const [runsErrors,setRunsErrors]=useState<Record<string,string>>({});
 const [minPoints,setMinPoints]=useState(1000);
 const [historyBackfillJobId,setHistoryBackfillJobId]=useState<string|null>(null);
 const [historyBackfillJob,setHistoryBackfillJob]=useState<any>(null);
 const [historyBackfillError,setHistoryBackfillError]=useState("");
 const historyBackfillBusy=Boolean(historyBackfillJobId)||["queued","running"].includes(String(historyBackfillJob?.status||""));
 useEffect(()=>{let alive=true;fetchBaselineV4Info().then(x=>{if(alive){setGraphs(x.graphs||[]);setInitializing(false);}}).catch(e=>{if(alive){setError(e.message||"Could not load V4 registry.");setInitializing(false);}});return()=>{alive=false;};},[]);
 const selectedGraphs=useMemo(()=>graphs.filter(g=>selected.includes(g.graph_id)),[graphs,selected]);
 const refreshRuns=useCallback(async (ids:string[])=>{const pairs=await Promise.all(ids.map(async id=>{try{return [id,(await fetchBaselineV4Runs(id)).runs||[], ""] as const;}catch(e){return [id,[],e instanceof Error?e.message:String(e)] as const;}}));setRuns(old=>({...old,...Object.fromEntries(pairs.map(([id,items])=>[id,items]))}));setRunsErrors(old=>({...old,...Object.fromEntries(pairs.map(([id,,error])=>[id,error]))}));},[]);
 useEffect(()=>{if(selected.length)void refreshRuns(selected);},[selected,refreshRuns]);
 useEffect(()=>{let alive=true;fetchLatestBaselineV4BuildJob().then(response=>{if(!alive||!response.job)return;const job=response.job;setJobStatus(job);setResults(job.results||[]);setBuildErrors(job.errors||[]);setErrorDetails(job.errors||[]);if(job.status==="queued"||job.status==="running"){setLoading(true);setActiveJobId(job.job_id);}else if(job.graph_ids?.length){void refreshRuns(job.graph_ids);}}).catch(()=>{});return()=>{alive=false;};},[refreshRuns]);
 useEffect(()=>{if(!activeJobId)return;let alive=true;let timer:number|undefined;let inFlight=false;const poll=async()=>{if(!alive||inFlight)return;inFlight=true;try{const response=await fetchBaselineV4BuildJob(activeJobId);if(!alive)return;const job=response.job;if(!job)throw new Error("Build-job status was not returned by the server.");setJobStatus(job);setResults(job.results||[]);setBuildErrors(job.errors||[]);setErrorDetails(job.errors||[]);setError("");if(["succeeded","completed_with_errors","failed","interrupted"].includes(job.status)){setLoading(false);setActiveJobId(null);if(job.status==="failed"||job.status==="interrupted")setError(job.fatal_error||"Formula V4 build did not complete.");await refreshRuns(job.graph_ids||[]);}else{timer=window.setTimeout(poll,1200);}}catch(e:any){if(alive){setError((e?.message||"Unable to refresh Formula V4 build status.")+" Retrying…");timer=window.setTimeout(poll,3000);}}finally{inFlight=false;}};void poll();return()=>{alive=false;if(timer!==undefined)window.clearTimeout(timer);};},[activeJobId,refreshRuns]);
 useEffect(()=>{let alive=true;fetchLatestBaselineV4HistoryBackfill().then(response=>{if(!alive||!response.job)return;const job=response.job;setHistoryBackfillJob(job);if(job.status==="queued"||job.status==="running")setHistoryBackfillJobId(job.job_id);}).catch(()=>{});return()=>{alive=false;};},[]);
 useEffect(()=>{if(!historyBackfillJobId)return;let alive=true;let timer:number|undefined;let inFlight=false;const poll=async()=>{if(!alive||inFlight)return;inFlight=true;try{const response=await fetchBaselineV4HistoryBackfillJob(historyBackfillJobId);if(!alive)return;const job=response.job;if(!job)throw new Error("100-day history job status was not returned.");setHistoryBackfillJob(job);if(["succeeded","completed_with_gaps","failed","interrupted"].includes(String(job.status))){setHistoryBackfillJobId(null);if(job.status==="failed"||job.status==="interrupted")setHistoryBackfillError(job.fatal_error||"100-day history refresh did not complete.");else if(job.status==="completed_with_gaps")setHistoryBackfillError("History retrieval finished, but some timestamp gaps remain in the recovery ledger. The normal Formula V4 collector will continue retrying them.");else setHistoryBackfillError("");await refreshRuns(job.graph_ids||[]);}else{timer=window.setTimeout(poll,1200);}}catch(e:any){if(alive){setHistoryBackfillError((e?.message||"Unable to refresh 100-day history status.")+" Retrying…");timer=window.setTimeout(poll,3000);}}finally{inFlight=false;}};void poll();return()=>{alive=false;if(timer!==undefined)window.clearTimeout(timer);};},[historyBackfillJobId,refreshRuns]);
 async function backfillHistory100Days(){if(!selected.length||loading||historyBackfillBusy)return;setHistoryBackfillError("");setHistoryBackfillJob(null);try{const response=await postBaselineV4HistoryBackfill(selected);if(!response.job?.job_id)throw new Error(response.error||"The server did not return a 100-day history job ID.");setHistoryBackfillJob(response.job);setHistoryBackfillJobId(response.job.job_id);}catch(e:any){setHistoryBackfillError(e?.message||"100-day history refresh could not be started.");}}
 async function build(){if(!selected.length||loading||historyBackfillBusy)return;const requestStartedAt=Date.now();setLoading(true);setError("");setResults([]);setBuildErrors([]);setErrorDetails([]);setJobStatus(null);try{const r=await postBaselineV4Build(selected,minPoints);if(!r.job?.job_id)throw new Error(r.error||"The server did not return a Formula V4 build-job ID.");setJobStatus(r.job);setActiveJobId(r.job.job_id);}catch(e:any){
  // The server may have persisted the asynchronous job even if the HTTP
  // response was interrupted. Recover it instead of inviting a duplicate build.
  try{const latest=await fetchLatestBaselineV4BuildJob();const job=latest?.job;const sameGraphs=Array.isArray(job?.graph_ids)&&[...job.graph_ids].sort().join("|")===[...selected].sort().join("|");const sameMinimum=Number(job?.min_points)===Number(minPoints);const startedAt=Date.parse(String(job?.started_at_utc||""));const recent=Number.isFinite(startedAt)&&startedAt>=requestStartedAt-5000&&startedAt<=Date.now()+5000;const knownStatus=["queued","running","succeeded","completed_with_errors","failed","interrupted"].includes(String(job?.status));if(job?.job_id&&sameGraphs&&sameMinimum&&recent&&knownStatus){setJobStatus(job);setResults(job.results||[]);setBuildErrors(job.errors||[]);setErrorDetails(job.errors||[]);if(job.status==="queued"||job.status==="running"){setActiveJobId(job.job_id);}else{setLoading(false);if(job.graph_ids?.length)void refreshRuns(job.graph_ids);}return;}}catch{}
  setError(e.message||"Baseline build could not be queued.");setErrorDetails((e as any).payload?.errors||[]);setLoading(false);}}
 function toggle(id:string){setSelected(old=>old.includes(id)?old.filter(x=>x!==id):[...old,id]);}
 return <div className="baseline-v4-page">
  <section className="v4-hero">
   <div className="v4-hero-top"><span className="v4-eyebrow">FORMULA ENGINE · STATIC BASELINE BUILDER</span><span className="v4-status"><i/> BUILD ONLY · NO LIVE PROCESSING</span></div>
   <h2>Build the initial V4 baseline.</h2>
   <p>Read immutable raw observations from each selected graph’s independent Hot / Cold SQLite stores, calculate the initial slot-based seasonal reference and state seeds, then save a versioned artifact with quality diagnostics.</p>
   <div className="v4-hero-pills"><span>RAW DATA ONLY</span><span>36-DAY SEASONAL SHAPE · 7-DAY LEVEL ANCHOR</span><span>NO LIVE REPLAY</span><span>VERSIONED ARTIFACT</span></div>
  </section>
  <section className="v4-section">
   <div className="v4-section-heading"><div><span className="v4-kicker">01 · SOURCE SELECTION</span><h3>Select graph datasets</h3><p>Each graph is built independently. Selecting multiple graphs runs isolated builds and reports partial failures without blocking successful graphs.</p></div><span className="v4-count">{selected.length} / {graphs.length} selected</span></div>
   {initializing?<div className="v4-loading">Loading V4 graph registry…</div>:<div className="v4-graph-grid">{graphs.map(g=><button key={g.graph_id} type="button" className={"v4-graph-choice "+(selected.includes(g.graph_id)?"selected":"")} onClick={()=>toggle(g.graph_id)}><span className="v4-check">{selected.includes(g.graph_id)?"✓":""}</span><span className="v4-graph-copy"><strong>{g.display_name}</strong><small>{g.series_id}</small><code>{g.graph_id}</code></span><Database size={19}/></button>)}</div>}
   <div className="v4-input-note"><Database size={16}/><span>Reads V4 raw_points from Hot and Cold stores. Original source timestamps and raw values remain unchanged; conflicting timestamps are excluded from the build.</span></div>
   <div className="v4-input-note"><Database size={16}/><span>History Collector runs and History Merge are immutable CSV archives; they do not automatically populate these V4 stores. To include merged history in this baseline, import the matching merged CSV from “Import History Data” into the same graph first.</span></div>
   <div className="v4-history-action">
    <div><strong>دریافت تاریخچه ۱۰۰ روزه</strong><small>تمام بازه ۱۰۰ روز اخیر برای نمودارهای انتخاب‌شده دوباره از Grafana خوانده می‌شود. داده‌های همسان قبلی حفظ می‌شوند؛ شکاف‌های زمانی تشخیص داده‌شده جداگانه برای بازیابی صف‌بندی می‌شوند.</small></div>
    <button className="v4-history-button" type="button" onClick={()=>void backfillHistory100Days()} disabled={!selected.length||initializing||loading||historyBackfillBusy}>{historyBackfillBusy?<RefreshCw size={15} className="v4-spin"/>:<Database size={15}/>} {historyBackfillBusy?"در حال دریافت و تکمیل تاریخچه…":"دریافت هیستوری ۱۰۰ روزه"}</button>
   </div>
   {historyBackfillJob&&<div className="v4-history-progress" role="status">
    <strong>100-DAY HISTORY · {String(historyBackfillJob.status||"UNKNOWN").replaceAll("_"," ").toUpperCase()}</strong>
    <span>{historyBackfillJob.current_graph_id?("Graph · "+historyBackfillJob.current_graph_id+" · "):""}{fmt(historyBackfillJob.completed_chunks,0)} / {fmt(historyBackfillJob.total_chunks,0)} chunks · {fmt(historyBackfillJob.completed_graphs,0)} / {fmt(historyBackfillJob.total_graphs,0)} graphs</span>
    <progress max={Math.max(1,Number(historyBackfillJob.total_chunks)||1)} value={Number(historyBackfillJob.completed_chunks)||0}/>
    {(historyBackfillJob.results||[]).map((item:any)=><small key={item.graph_id}>{item.graph_id} · {String(item.status||"").toUpperCase()} · inserted {fmt(item.points_inserted,0)} · already present {fmt(item.points_already_present,0)} · missing samples {fmt(item.missing_grid_points,0)} · queued gap ranges {fmt(item.gap_ranges_queued,0)} · pending recovery {fmt(item.pending_recovery_chunks,0)}</small>)}
    {historyBackfillJob.fatal_error&&<small>{historyBackfillJob.fatal_error}</small>}
   </div>}
   {historyBackfillError&&<div className="v4-build-error"><AlertTriangle size={15}/>{historyBackfillError}</div>}
  </section>
  <section className="v4-section">
   <div className="v4-section-heading"><div><span className="v4-kicker">02 · BUILD PARAMETERS</span><h3>Initial construction settings</h3><p>Formula V4 · Asia/Tehran · source timestamps preserved; baseline grouped by weekday and two-minute clock slot. No timestamp shifting or interpolation.</p></div></div>
   <div className="v4-build-controls">
    <label>Minimum raw points per graph<input type="number" min={100} max={10000000} step={100} value={minPoints} onChange={e=>setMinPoints(Math.max(100,Math.min(10000000,Number(e.target.value)||100)))}/></label>
    <div className="v4-build-info"><strong>Seasonal window</strong><span>43-day history · 36-day seasonal-shape training · 7-day recent-level anchor · minimum 4 of 6 weekly samples</span></div>
    <button className="v4-build-button" type="button" onClick={()=>void build()} disabled={loading||historyBackfillBusy||!selected.length||initializing}>{loading?<RefreshCw size={16} className="v4-spin"/>:<Play size={16}/>} {loading?"BUILDING INITIAL BASELINE…":"BUILD INITIAL BASELINE"}</button>
   </div>
   {jobStatus&&<div className="v4-build-info" role="status"><strong>BUILD JOB · {String(jobStatus.status||"UNKNOWN").replaceAll("_"," ").toUpperCase()} · {fmt(jobStatus.completed_graphs,0)} / {fmt(jobStatus.total_graphs,0)} graphs</strong><span>{jobStatus.current_graph_id?"Current graph · "+jobStatus.current_graph_id:jobStatus.finished_at_utc?"Finished · "+jobStatus.finished_at_utc:"Job accepted · waiting for worker"}</span><progress max={Math.max(1,Number(jobStatus.total_graphs)||1)} value={Number(jobStatus.completed_graphs)||0}/>{jobStatus.fatal_error&&<small>{jobStatus.fatal_error}</small>}</div>}
   {error&&<div className="v4-build-error"><AlertTriangle size={16}/>{error}</div>}{errorDetails.map((x:any)=><div className="v4-build-error" key={x.graph_id}><AlertTriangle size={15}/><strong>{x.graph_id}:</strong> {x.error}</div>)}
  </section>
  <section className="v4-section">
   <div className="v4-section-heading"><div><span className="v4-kicker">03 · FORMULA CONSTRUCTION</span><h3>What this build calculates</h3><p>This page stops after producing the initial baseline artifact. It does not render telemetry or run live calculations.</p></div></div>
   <div className="v4-build-stage-grid">
    <div><Database/><strong>Raw data audit</strong><p>Read Hot/Cold rows, preserve timestamps, inspect coverage, cadence, phase, quality and source lag.</p></div>
    <div><Clock3/><strong>Seasonal slot profile</strong><p>Build the weekday/two-minute seasonal shape from six prior weeks after removing each day's own level. Anchor it to the median daily level from the latest seven valid days. The live chart reads this saved profile directly.</p></div>
    <div><Layers3/><strong>Initial state seeds</strong><p>Record Near (τ 6m), experimental Middle (τ 24m), and the Reference window definition without using future observations.</p></div>
    <div><ShieldCheck/><strong>History quality / freshness</strong><p>A READY build needs 43 days of recent history. The weekday/time-of-day shape is learned from the previous 36 days after removing each day's own level. The latest seven days provide a robust daily-level anchor, so the baseline follows recent network level without replaying the live graph.</p></div>
   </div>
  </section>
  {(results.length>0||buildErrors.length>0)&&<section className="v4-section">
   <div className="v4-section-heading"><div><span className="v4-kicker">04 · BUILD REPORT</span><h3>Initial baseline artifacts</h3><p>Saved artifacts are versioned and do not replace the legacy active Baseline or modify source data. Only a READY V4 build updates the live-overlay profile; DEGRADED versions stay saved without displacing the previous READY profile.</p></div></div>
   <div className="v4-results">{results.map(r=><article className="v4-result" key={r.artifact_id}>
    <div className="v4-result-head"><div><strong>{graphs.find(g=>g.graph_id===r.graph_id)?.display_name||r.graph_id}</strong><small>{r.artifact_id}</small></div><span className={(r.status==="READY"||r.status==="READY_FOR_REPLAY_CALIBRATION")?"v4-result-ready":"v4-result-degraded"}>{(r.status==="READY"||r.status==="READY_FOR_REPLAY_CALIBRATION")?"READY":r.status}</span></div>
    <div className="v4-result-metrics"><div><small>Raw points</small><strong>{fmt(r.source.raw_point_count,0)}</strong></div><div><small>History days</small><strong>{fmt(r.source.history_days_available)}</strong></div><div><small>Valid ratio · 43d source window</small><strong>{fmt(r.source.valid_ratio*100)}%</strong></div><div><small>Weekly slot coverage</small><strong>{fmt(r.seasonal.weekly_slot_coverage*100)}%</strong></div><div><small>Weekly slots</small><strong>{fmt(r.seasonal.weekly_slot_count,0)} / 5,040</strong></div><div><small>Median cadence</small><strong>{fmt(r.source.median_interval_seconds)}s</strong></div></div>
    <p className="v4-result-note">Live overlay: {(r.status==="READY"||r.status==="READY_FOR_REPLAY_CALIBRATION")?"READY · this saved weekly profile is used directly on the live chart.":"NOT PUBLISHED · the previous READY profile is retained."} Recent level anchor: {fmt(r.source.validation_days_used)} days · build time: {fmt(r.diagnostics.compute_seconds,3)}s.</p>
    {r.source.quality_breakdown&&<div className="v4-result-note">
      <strong>Quality audit:</strong> {fmt(r.source.quality_breakdown.history_valid_points,0)} valid / {fmt(r.source.quality_breakdown.history_raw_points,0)} raw history rows · {fmt(r.source.quality_breakdown.history_conflicted_timestamps_excluded,0)} conflicts excluded · {fmt(r.source.quality_breakdown.history_quality_excluded_points,0)} quality-filtered
      <small>Training · {fmt(r.source.seasonal_training_days_used,2)} days · {fmt(r.source.seasonal_training_valid_points,0)} valid / {fmt(r.source.seasonal_training_raw_points,0)} raw</small>
       <small>Recent level anchor · {fmt(r.source.validation_days_used,2)} days · {fmt(r.source.validation_valid_points,0)} valid / {fmt(r.source.validation_raw_points,0)} raw</small>
       <small>Grid status: {Object.entries(r.source.quality_breakdown.history_grid_status_counts||{}).map(([k,v])=>k+"="+fmt(v,0)).join(" · ")||"none"}</small>
      <small>Grid labels are reported separately from numeric validity; legacy off-grid/out-of-order/duplicate labels are preserved and are not automatically excluded. A 100% valid ratio is not a claim of timestamp-phase conformity.</small>
      <small>Non-finite: {fmt(r.source.quality_breakdown.history_non_finite_values,0)} · Negative: {fmt(r.source.quality_breakdown.history_negative_values,0)}</small>
    </div>}
    {(r.quality.reasons||[]).map((x:string)=><p className="v4-reason" key={x}><AlertTriangle size={13}/>{x}</p>)}
   </article>)}
   {buildErrors.map((x:any)=><div className="v4-build-error" key={x.graph_id}><AlertTriangle size={15}/><strong>{x.graph_id}:</strong> {x.error}</div>)}</div>
  </section>}
  <section className="v4-section">
   <div className="v4-section-heading"><div><span className="v4-kicker">05 · SAVED VERSIONS</span><h3>Previous initial builds</h3><p>Inspect the latest artifact history for each selected graph.</p></div><button type="button" className="v4-refresh-button" onClick={()=>void refreshRuns(selected)} disabled={!selected.length}><RefreshCw size={14}/> Refresh</button></div>
   {selectedGraphs.map(g=><div className="v4-run-group" key={g.graph_id}><strong>{g.display_name}</strong>{(runs[g.graph_id]||[]).length===0?<p>{runsErrors[g.graph_id]?('Could not load saved builds: '+runsErrors[g.graph_id]):'No saved build versions found for this graph.'}</p>:(runs[g.graph_id]||[]).slice(0,5).map((r:any)=><div className="v4-run-row" key={r.artifact_id}><span>{r.artifact_id}</span><small>{r.active?"ACTIVE LIVE PROFILE · ":""}{(r.status==="READY"||r.status==="READY_FOR_REPLAY_CALIBRATION")?"READY":r.status}</small></div>)}</div>)}
  </section>
  <section className="v4-next"><div><span className="v4-kicker">OUTPUT CONTRACT</span><strong>Versioned weekly baseline artifact + quality report</strong><p>A READY artifact becomes the source for the live chart immediately. Each live timestamp selects its weekday/time slot and applies the saved recent-level anchor with nested MAD bands (inner ±MAD; outer ±1.4826×MAD). No history replay, two-minute recalculation, rolling calibration, or Alarm/Detector integration is part of this flow.</p></div><span className="v4-next-label">BUILD ONCE · STATIC LIVE LOOKUP</span></section>
 </div>;
}
