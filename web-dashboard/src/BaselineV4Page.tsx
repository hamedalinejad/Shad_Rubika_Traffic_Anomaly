import { useMemo, useState } from "react";
import { Activity, Layers3, GitCompareArrows, Gauge, ShieldCheck, FlaskConical, Target, Clock3, Database, ChevronRight } from "lucide-react";

type GraphKey = "shad_rubika_traffic" | "shad_rubika_sessions";
const GRAPHS: {id:GraphKey;name:string;series:string;detail:string}[] = [
 {id:"shad_rubika_traffic",name:"Shad / Rubika Traffic",series:"SHAD_RUBIKA_TRAFFIC",detail:"Traffic volume and ramp behavior"},
 {id:"shad_rubika_sessions",name:"Shad / Rubika Sessions",series:"SHAD_RUBIKA_SESSIONS",detail:"Concurrent session behavior"}
];
const STAGES = [
 {n:"01",title:"Raw data & slot alignment",tag:"FOUNDATION",desc:"Read exact raw timestamps from each graph's independent Hot/Cold stores. Align observations to the established two-minute collection grid and expose missing slots without fabricating values.",icon:Database},
 {n:"02",title:"Near / Middle / Reference",tag:"CORE FORMULA",desc:"Build three complementary views: fast local behavior, a middle horizon for ramps, and stable historical references. Keep each component independently inspectable.",icon:Layers3},
 {n:"03",title:"Slot-based seasonal base",tag:"HISTORICAL COMPARISON",desc:"Compare a slot with matching clock-time slots from historical weeks. Weekday and calendar identity are secondary context, never the dominant grouping key.",icon:Clock3},
 {n:"04",title:"Robust spread & confidence",tag:"ROBUST STATISTICS",desc:"Use median and MAD-based spread, effective sample size, shrinkage and coverage-aware confidence. Sparse history must widen uncertainty rather than create false certainty.",icon:Gauge},
 {n:"05",title:"Calibration & event budget",tag:"CALIBRATION",desc:"Calibrate expected deviations from a rolling historical evidence window, then constrain how many unusual points can be treated as normal drift.",icon:ShieldCheck},
 {n:"06",title:"Forecast challengers & D5",tag:"EXPERIMENTAL",desc:"Evaluate D5 as an experimental challenger and compare forecasts against persistence and reversion baselines before allowing any candidate to influence the reference.",icon:GitCompareArrows},
 {n:"07",title:"Injection lab & acceptance",tag:"VALIDATION",desc:"Inject controlled spikes, drops, ramps, level shifts, missing intervals and noisy segments. Publish numeric pass/fail criteria and retain the frozen V3 reference for comparison.",icon:FlaskConical}
];
export function BaselineV4Page(){
 const [selected,setSelected]=useState<GraphKey[]>(["shad_rubika_traffic","shad_rubika_sessions"]);
 const [expanded,setExpanded]=useState("01");
 const selectedGraphs=useMemo(()=>GRAPHS.filter(g=>selected.includes(g.id)),[selected]);
 function toggle(id:GraphKey){setSelected(old=>old.includes(id)?old.filter(x=>x!==id):[...old,id]);}
 return <div className="baseline-v4-page">
  <section className="v4-hero">
   <div className="v4-hero-top"><span className="v4-eyebrow">FORMULA ENGINE · V4 WORKSPACE</span><span className="v4-status"><i/> DESIGN & IMPLEMENTATION</span></div>
   <h2>Build a baseline that follows the signal.</h2>
   <p>Develop and validate the V4 formula against live raw graph data. Start with Shad/Rubika Traffic and Sessions; keep the engine reusable for the wider graph registry.</p>
   <div className="v4-hero-pills"><span>RAW-FIRST</span><span>SLOT-ALIGNED</span><span>ROBUST & CONFIDENCE-AWARE</span><span>LIVE + HISTORICAL</span></div>
  </section>
  <section className="v4-section">
   <div className="v4-section-heading"><div><span className="v4-kicker">01 · INPUT SCOPE</span><h3>Choose graphs to work on</h3><p>Multiple graphs can be selected together; each retains its own data and formula diagnostics.</p></div><span className="v4-count">{selected.length} / {GRAPHS.length} selected</span></div>
   <div className="v4-graph-grid">{GRAPHS.map(g=><button key={g.id} type="button" className={"v4-graph-choice "+(selected.includes(g.id)?"selected":"")} onClick={()=>toggle(g.id)}><span className="v4-check">{selected.includes(g.id)?"✓":""}</span><span className="v4-graph-copy"><strong>{g.name}</strong><small>{g.detail}</small><code>{g.series}</code></span><Activity size={20}/></button>)}</div>
   <div className="v4-input-note"><Database size={16}/><span>Input source: Formula V4 raw Hot / Cold databases · original timestamps and values · 120-second collection grid</span></div>
  </section>
  <section className="v4-section">
   <div className="v4-section-heading"><div><span className="v4-kicker">02 · FORMULA ROADMAP</span><h3>V4 implementation plan</h3><p>Build in layers, expose intermediate calculations, and validate each stage before moving forward.</p></div></div>
   <div className="v4-stage-list">{STAGES.map(s=>{const Icon=s.icon;const open=expanded===s.n;return <div className={"v4-stage "+(open?"open":"")} key={s.n}><button type="button" className="v4-stage-trigger" onClick={()=>setExpanded(open?"":s.n)}><span className="v4-stage-number">{s.n}</span><span className="v4-stage-main"><small>{s.tag}</small><strong>{s.title}</strong></span><ChevronRight className="v4-stage-chevron" size={18}/></button>{open&&<div className="v4-stage-detail"><p>{s.desc}</p></div>}</div>})}</div>
  </section>
  <section className="v4-section v4-principles">
   <div className="v4-section-heading"><div><span className="v4-kicker">03 · NON-NEGOTIABLE DESIGN RULES</span><h3>What V4 must get right</h3></div></div>
   <div className="v4-principle-grid">
    <div><Clock3/><strong>Same-time slot comparison</strong><p>Historical observations from matching clock-time slots are the primary reference. Weekday/calendar weighting stays secondary and switchable.</p></div>
    <div><Target/><strong>Explain every value</strong><p>Show the live point, Near, Middle, Reference, spread, confidence, sample support and final expected range—not just a baseline line.</p></div>
    <div><ShieldCheck/><strong>Never hide weak evidence</strong><p>Missing slots, low effective sample size, stale history and low coverage must be visible and reduce readiness.</p></div>
    <div><GitCompareArrows/><strong>Challenge before promotion</strong><p>Compare candidates with the frozen V3 reference and simple forecast challengers using the same test windows.</p></div>
   </div>
  </section>
  <section className="v4-next">
   <div><span className="v4-kicker">CURRENT WORKING SET</span><strong>{selectedGraphs.length?selectedGraphs.map(g=>g.name).join(" · "):"No graph selected"}</strong><p>{selectedGraphs.length?"The V4 workspace scope is selected. Formula execution and live overlay are the next implementation steps.":"Select at least one graph to define the initial implementation scope."}</p></div>
   <span className="v4-next-label">FORMULA V4 · NOT YET RUNNING</span>
  </section>
 </div>;
}
