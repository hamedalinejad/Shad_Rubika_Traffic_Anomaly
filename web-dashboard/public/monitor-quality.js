(() => {
  const slot=t=>{const d=((t-60000)%120000+120000)%120000;return t-(d<=60000?d:d-120000)};
  const valid=x=>typeof x==='number'&&Number.isFinite(x)&&x>=0;
  const fmt=t=>new Intl.DateTimeFormat('en-GB',{timeZone:'Asia/Tehran',month:'short',day:'2-digit',hour:'2-digit',minute:'2-digit',hourCycle:'h23'}).format(t);
  function summarize(data){
    const actual=new Map(), model=new Map();
    for(const p of data.actual||[]) if(valid(p.timestamp_ms)&&valid(p.value)){const k=slot(p.timestamp_ms);if(!actual.has(k)||actual.get(k).timestamp_ms<=p.timestamp_ms)actual.set(k,p)}
    for(const p of data.model||[]) if(p.status==='READY'&&valid(p.timestamp_ms)&&valid(p.lower_95)&&valid(p.upper_95)&&p.lower_95<=p.upper_95)model.set(slot(p.timestamp_ms),p);
    let n=0,hits=0,active=null,prev=null,widthSum=0,widthN=0,lastDeviation=null,lastWidth=null,lastDirection=null;const episodes=[];
    for(const [t,p] of [...actual].sort((a,b)=>a[0]-b[0])){
      const m=model.get(t);const dir=!m?null:p.value>m.upper_95?'Above':p.value<m.lower_95?'Below':'Inside';
      lastDirection=dir;
      if(m){n++;hits+=dir==='Inside';if(valid(m.expected)&&m.expected>0){lastWidth=100*(m.upper_95-m.lower_95)/m.expected;lastDeviation=100*(p.value-m.expected)/m.expected;widthSum+=lastWidth;widthN++}else{lastWidth=null;lastDeviation=null}}else{lastWidth=null;lastDeviation=null}
      if(active&&(t-prev!==120000||dir!==active.dir)){active.end=t-prev!==120000||!m?'Gap / unknown':dir==='Inside'?'Returned '+fmt(t):'Direction changed';episodes.push(active);active=null}
      if(dir==='Above'||dir==='Below'){if(!active)active={dir,start:t,count:0,end:'Open'};active.count++}
      prev=t;
    }
    if(active)episodes.push(active);
    return {n,hits,episodes,last:prev,meanWidth:widthN?widthSum/widthN:null,lastWidth,lastDeviation,lastDirection};
  }
  const cache=new WeakMap();
  function install(){for(const chart of document.querySelectorAll('.formula-v3-analysis')){
    const heading=chart.querySelector('.formula-v3-analysis-heading');if(!heading)continue;
    let tools=chart.querySelector('.monitor-quality-tools');
    if(!tools){tools=document.createElement('div');tools.className='monitor-quality-tools';const note=document.createElement('span');note.textContent='Observed 95% band exits · Tehran time · no alarms';const b=document.createElement('button');b.type='button';b.textContent='Focus chart';b.setAttribute('aria-pressed','false');b.onclick=()=>{const a=chart.classList.toggle('monitor-focus');b.textContent=a?'Exit focus':'Focus chart';b.setAttribute('aria-pressed',String(a))};tools.append(note,b);heading.after(tools)}
    const raw=chart.getAttribute('data-monitor-series');if(!raw||cache.get(chart)===raw)continue;cache.set(chart,raw);
    let summary;try{summary=summarize(JSON.parse(raw))}catch{continue}
    let panel=chart.querySelector('.monitor-episodes');if(!panel){panel=document.createElement('section');panel.className='monitor-episodes';tools.after(panel)}
    const title=document.createElement('strong');title.textContent=summary.n?`Observed coverage: ${(100*summary.hits/summary.n).toFixed(1)}% · ${summary.n} matched READY slots · ${summary.episodes.length} excursions`:'No matched READY samples';
    const list=document.createElement('div');list.className='monitor-episode-list';
    for(const e of summary.episodes.slice(-10).reverse()){const row=document.createElement('div');row.className='monitor-episode';row.textContent=`${e.dir} · ${fmt(e.start)} · ${e.count} slots · ${e.end}`;list.append(row)}
    const metrics=document.createElement('div');metrics.className='monitor-episode';const pct=x=>x===null?'N/A':`${x.toFixed(2)}%`;metrics.textContent=`Mean 95% width: ${pct(summary.meanWidth)} · Latest width: ${pct(summary.lastWidth)} · Latest deviation: ${pct(summary.lastDeviation)}`;
    const state=document.createElement('strong');
    state.textContent=summary.lastDirection ? `Last observed slot: ${summary.lastDirection} · ${fmt(summary.last)}` : 'Last observed slot: model unavailable';
    state.style.color=summary.lastDirection==='Above'?'#ef4444':summary.lastDirection==='Below'?'#f59e0b':summary.lastDirection==='Inside'?'#16a34a':'inherit';
    panel.replaceChildren(state,title,metrics,list);
  }}
  let pending=false;const observer=new MutationObserver(()=>{if(!pending){pending=true;requestAnimationFrame(()=>{pending=false;install()})}});observer.observe(document.getElementById('root'),{childList:true,subtree:true,attributes:true,attributeFilter:['data-monitor-series']});install();
  document.addEventListener('keydown',e=>{if(e.key==='Escape')for(const chart of document.querySelectorAll('.monitor-focus')){chart.classList.remove('monitor-focus');const b=chart.querySelector('.monitor-quality-tools button');if(b){b.textContent='Focus chart';b.setAttribute('aria-pressed','false')}}});
})();
