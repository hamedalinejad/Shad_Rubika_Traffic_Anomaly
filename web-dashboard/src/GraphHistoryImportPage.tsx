import { useEffect, useState } from "react";
import { Database, FileUp, ShieldCheck, Clock3, AlertTriangle } from "lucide-react";
import { fetchGraphImportInfo, postGraphCsvImport } from "./api/client";

type Graph = { graph_id:string; display_name:string; series_id:string; hot_days?:number };
type ImportResult = { rows_read:number; valid_unique_points:number; invalid_rows:number; inserted_hot:number; inserted_cold:number; skipped_existing:number; conflicting_existing:number; first_timestamp_ms:number; last_timestamp_ms:number; coverage?:any };

function dateLabel(ms:number){return Number.isFinite(ms)?new Date(ms).toLocaleString("en-GB",{timeZone:"Asia/Tehran"}):"—";}
export function GraphHistoryImportPage(){
 const [graphs,setGraphs]=useState<Graph[]>([]);
 const [graphId,setGraphId]=useState("");
 const [file,setFile]=useState<File|null>(null);
 const [busy,setBusy]=useState(false);
 const [error,setError]=useState("");
 const [result,setResult]=useState<ImportResult|null>(null);
 const [loading,setLoading]=useState(true);
 useEffect(()=>{fetchGraphImportInfo().then((x:any)=>{setGraphs(x.graphs||[]);setGraphId(x.graphs?.[0]?.graph_id||"");}).catch(e=>setError(e.message||String(e))).finally(()=>setLoading(false));},[]);
 async function submit(){
  if(!file||!graphId)return;
  setBusy(true);setError("");setResult(null);
  try{
   if(file.size>40*1024*1024)throw new Error("File exceeds 40 MB limit.");
   const text=await file.text();
   const data=await postGraphCsvImport(graphId,text);
   setResult(data);
  }catch(e){setError(e instanceof Error?e.message:String(e));}
  finally{setBusy(false);}
 }
 const selected=graphs.find(g=>g.graph_id===graphId);
 return <div className="graph-import-page">
  <section className="graph-import-intro">
   <div className="graph-import-icon"><Database size={22}/></div>
   <div><span className="graph-import-kicker">FORMULA V4 · RAW HISTORY REPAIR</span><h2>Import missing history</h2><p>Upload a CSV for one graph. Only timestamps that are not already stored are added; existing records remain untouched. Data is automatically placed into Hot or Cold storage based on the 100-day retention boundary.</p></div>
  </section>
  <div className="graph-import-grid">
   <section className="graph-import-card">
    <h3>Import source</h3>
    <label>Graph<select value={graphId} onChange={e=>{setGraphId(e.target.value);setResult(null);}} disabled={busy||loading}>{graphs.map(g=><option key={g.graph_id} value={g.graph_id}>{g.display_name}</option>)}</select></label>
    {selected&&<div className="graph-import-series"><span>Series ID</span><code>{selected.series_id}</code></div>}
    <label className="graph-import-file"><FileUp size={19}/><span><strong>{file?.name||"Choose CSV file"}</strong><small>{file?`${(file.size/1024/1024).toFixed(2)} MB`:"CSV columns: Timestamp and Value"}</small><input type="file" accept=".csv,text/csv" onChange={e=>{setFile(e.target.files?.[0]||null);setResult(null);}} disabled={busy}/></span></label>
    <div className="graph-import-format"><strong>Accepted column names</strong><p>Timestamp / Time / Datetime / Date / Timestamp_ms</p><p>Value / Traffic / Sessions / Count</p><small>Epoch seconds, milliseconds, microseconds or ISO datetime. Invalid rows are skipped.</small></div>
    <button className="graph-import-submit" onClick={()=>void submit()} disabled={busy||loading||!graphId||!file}>{busy?"Importing CSV…":"Import missing data"}</button>
   </section>
   <section className="graph-import-card graph-import-rules">
    <h3>Import rules</h3>
    <div><ShieldCheck/><span><strong>Gap-fill only</strong><p>Existing timestamps are not overwritten, even if CSV values differ.</p></span></div>
    <div><Database/><span><strong>Automatic Hot / Cold routing</strong><p>Records newer than 100 days go to Hot; older records go to Cold.</p></span></div>
    <div><Clock3/><span><strong>Metadata refreshed</strong><p>Coverage boundaries, total point counts and Hot/Cold counts refresh after a successful import. Import summary is recorded in graph metadata.</p></span></div>
    <div><AlertTriangle/><span><strong>Timestamp required</strong><p>Rows without a valid timestamp or numeric value are rejected. Duplicate CSV timestamps are consolidated.</p></span></div>
   </section>
  </div>
  {error&&<div className="graph-import-error">{error}</div>}
  {result&&<section className="graph-import-results"><div className="graph-import-results-head"><strong>Import completed</strong><span>{selected?.display_name||graphId}</span></div>
   <div className="graph-import-result-metrics">
    <div><small>Added to Hot</small><strong>{result.inserted_hot.toLocaleString()}</strong></div>
    <div><small>Added to Cold</small><strong>{result.inserted_cold.toLocaleString()}</strong></div>
    <div><small>Already existed</small><strong>{result.skipped_existing.toLocaleString()}</strong></div>
    <div><small>Value conflicts skipped</small><strong>{result.conflicting_existing.toLocaleString()}</strong></div>
    <div><small>Invalid rows</small><strong>{result.invalid_rows.toLocaleString()}</strong></div>
    <div><small>Unique valid CSV points</small><strong>{result.valid_unique_points.toLocaleString()}</strong></div>
   </div>
   <p className="graph-import-range">CSV coverage: {dateLabel(result.first_timestamp_ms)} — {dateLabel(result.last_timestamp_ms)}</p>
   {result.coverage&&<p className="graph-import-range">Database coverage: {dateLabel(result.coverage.first_timestamp_ms)} — {dateLabel(result.coverage.last_timestamp_ms)} · {Number(result.coverage.total_points||0).toLocaleString()} total points · {Number(result.coverage.hot_points||0).toLocaleString()} Hot · {Number(result.coverage.cold_points||0).toLocaleString()} Cold</p>}
  </section>}
 </div>;
}
