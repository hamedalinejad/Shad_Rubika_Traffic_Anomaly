'use strict';
const $ = id => document.getElementById(id);
const step = 120000, day = 86400000;
const zone = 'Asia/Tehran';
const timeFmt = new Intl.DateTimeFormat('en-GB', { timeZone:zone, hour:'2-digit', minute:'2-digit', hour12:false });
const secFmt = new Intl.DateTimeFormat('en-GB', { timeZone:zone, hour:'2-digit', minute:'2-digit', second:'2-digit', hour12:false });
const dateFmt = new Intl.DateTimeFormat('fa-IR', { timeZone:zone, day:'numeric', month:'short' });
const longFmt = new Intl.DateTimeFormat('fa-IR', { timeZone:zone, weekday:'long', day:'numeric', month:'long' });
const clock = t => timeFmt.format(t);
const stamp = t => dateFmt.format(t)+'، '+clock(t);
const seconds = t => secFmt.format(t);
const fa = v => Number(v).toLocaleString('fa-IR');
const dir = value => '<bdi dir="ltr">'+value+'</bdi>';
const color = { above:'#ff9964', below:'#f384b7', returned:'#6ae99f', forecast:'#f7cf73' };
const labels = { inside:'داخل باند', above:'بالای باند', below:'زیر باند', gap:'دادهٔ مفقود', forecast:'پیش‌بینی', warmup:'در حال یادگیری' };
const states = { starting:'راه‌اندازی', waiting:'در انتظار کالکتور ۴', building:'در حال محاسبهٔ بیس‌لاین', empty:'بدون نمونهٔ معتبر', error:'خطای خواندن یا ساخت بیس‌لاین' };
const seriesName = g => g.unit === 'bps' ? 'ترافیک' : 'سشن';
const accent = g => g.unit === 'bps' ? '#58e1d1' : '#b3a0ff';
const finite = Number.isFinite;
const clamp = (a,lo,hi) => Math.max(lo,Math.min(hi,a));
const unit = g => g.unit==='bps' ? 'bps' : '';
function units(value,g){
  const idx = value>=1e12?4:value>=1e9?3:value>=1e6?2:value>=1e3?1:0;
  return [1000**idx, ['', 'K','M','G','T'][idx]+unit(g)];
}
function fmt(v,g,prec=3) {
  if(!finite(v)) return '—';
  const [factor,suffix]=units(Math.abs(v),g);
  return (v/factor).toLocaleString('en-US',{maximumFractionDigits:prec})+' '+suffix;
}
const raw = (v,g) => finite(v)?v.toLocaleString('en-US',{maximumFractionDigits:1})+' '+unit(g):'—';
const pct = v => finite(v)?v.toFixed(2)+'%':'—';
let data, end=0, slots=360, offset=0, dragging=null, cursor=null, request=null;
let cards=[], allEvents=[], showCount=12, known='';
const lastIndex = g => g.data?.time.indexOf(g.info?.latest);
const isStale = g => g.info && g.info.latest<data.mature;
function elapsed(){
  const now=Date.now()+offset;
  $('clock').textContent=seconds(now);
  $('today').textContent=longFmt.format(now);
}
elapsed();
setInterval(elapsed,1000);

function signature(d){
  return JSON.stringify([d.due,d.mature,d.cfg,...d.graphs.map(g=>[g.state,g.info?.built,g.info?.version,g.info?.display_slot,g.collector,g.attempt])]);
}
async function read(url,controller){
  const res=await fetch(url, {cache:'no-store',signal:controller.signal});
  if(!res.ok)throw Error(res.status);
  return res.json();
}
async function refresh(quiet=false){
  if(quiet && (request || document.hidden || dragging))return;
  if(request)request.abort();
  const controller=request=new AbortController();
  const timer=setTimeout(()=>controller.abort(),15000);
  try{
    if(quiet && data){
      const status=await read('/api/v4/status',controller);
      offset=status.now-Date.now();
      if(signature(status)===known && $('notice').hidden)return;
    }
    const next=await read('/api/v4/monitor?slots='+slots+'&end='+end,controller);
    if(controller!==request)return;
    data=next; offset=data.now-Date.now(); known=signature(data);
    $('notice').hidden=true;
    elapsed(); render();
  }catch(err){
    if(controller===request){
      $('notice').hidden=false;
      $('notice').textContent='دریافت داده متوقف شد. اطلاعات روی صفحه ممکن است قدیمی باشد.';
      $('live').classList.remove('selected');
      console.error(err);
    }
  }finally{
    clearTimeout(timer);
    if(request===controller)request=null;
  }
}
function range(n,t=0){
  slots=clamp(Math.round(n),15,5040);
  end=t && (!data || t<data.due)?Math.round(t):0;
  cursor=null; showCount=12; refresh();
}
function createCard(){
  const node=$('chart').content.firstElementChild.cloneNode(true);
  $('graphs').appendChild(node);
  const canvas=node.querySelector('canvas');
  const card={node,canvas,ctx:canvas.getContext('2d'),hint:node.querySelector('.hint')};
  const point=e=>clamp(Math.round((e.clientX-canvas.getBoundingClientRect().left-card.L)/card.dx),0,card.n-1);
  canvas.addEventListener('pointermove',e=>{
    if(!card.n || (e.pointerType==='touch' && !dragging))return;
    cursor=point(e); repaint();
  });
  canvas.addEventListener('pointerleave',()=>{if(!dragging){cursor=null; repaint();}});
  canvas.addEventListener('pointerdown',e=>{
    if(!card.n || e.button!==0)return;
    canvas.setPointerCapture(e.pointerId);
    dragging={start:point(e),card}; cursor=dragging.start; repaint();
  });
  canvas.addEventListener('pointerup',e=>{
    if(!dragging)return;
    const a=dragging.start,b=point(e); dragging=null;
    const right=Math.min(Math.max(a,b),slots-1),left=Math.min(a,b);
    if(right-left>=14 && Math.abs(a-b)*card.dx>=9)range(right-left+1,data.start+right*step);
    else repaint();
  });
  canvas.addEventListener('pointercancel',()=>{dragging=null;cursor=null;repaint();});
  canvas.addEventListener('dblclick',()=>range(360));
  canvas.addEventListener('keydown',e=>{
    if(e.key==='Escape')cursor=null;
    else if(e.key==='ArrowLeft'||e.key==='ArrowRight'){
      e.preventDefault();
      cursor=clamp((cursor??(slots-1))+(e.key==='ArrowLeft'?-1:1),0,card.n-1);
    }else return;
    repaint();
  });
  canvas.addEventListener('blur',()=>{cursor=null;repaint();});
  return card;
}
function render(){
  $('live').classList.toggle('selected',data.live);
  $('next').disabled=data.live;
  $('back').disabled=data.start<=data.due-28*day+step;
  $('period').textContent=(dateFmt.format(data.start)===dateFmt.format(data.end)?clock(data.start):stamp(data.start))+' تا '+stamp(data.end);
  document.querySelectorAll('[data-n]').forEach(b=>b.classList.toggle('selected',+b.dataset.n===slots));
  $('lag').textContent='گام ۲ دقیقه  ·  تأخیر ۵ دقیقه  ·  مهلت ۶۰ ثانیه  ·  آخرین اسلات مورد انتظار '+clock(data.due);
  const errors=data.graphs.filter(g=>g.state==='error'||g.collector==='error');
  if(errors.length){
    $('notice').hidden=false;
    $('notice').textContent=errors.map(g=>seriesName(g)+' — '+(g.state==='error'?states.error:'خطای کالکتور')).join('  /  ')+'؛ زمان آخرین نمونه را بررسی کنید.';
  }
  data.graphs.forEach((g,i)=>{
    const card=cards[i]??(cards[i]=createCard());
    card.g=g; card.relative=null;
    const sel=s=>card.node.querySelector(s);
    sel('h2').textContent=seriesName(g);
    card.canvas.setAttribute('aria-label',seriesName(g)+'، برای مرور از کلیدهای جهت استفاده کنید');
    card.node.style.setProperty('--accent',accent(g));
    let badge=sel('.badge'), msg=sel('.empty');
    const d=g.data;
    msg.hidden=!!d?.time.length;
    sel('.readings').innerHTML=sel('.source').innerHTML=sel('.last').innerHTML=sel('.sub').innerHTML='';
    if(!d?.time.length){
      msg.textContent=g.info?'داده‌ای در این بازه وجود ندارد. آخرین نمونه '+stamp(g.info.latest):states[g.state]||'بدون داده';
      badge.className='badge'; badge.textContent=g.info?'بدون داده':states[g.state];
      card.n=0; card.canvas.width=1; card.hint.hidden=true; return;
    }
    card.base=Math.round((d.time[0]-data.start)/step);
    let j=d.value.findLastIndex(finite);
    const stale=data.live && isStale(g);
    const status=j>=0?d.status[j]:'gap';
    badge.className='badge '+(stale?'stale':status);
    badge.textContent=stale?'داده قدیمی است':labels[status];
    const exp=d.expected[j], val=d.value[j];
    const delta=exp>0?(val/exp-1)*100:null;
    sel('.sub').innerHTML=finite(delta)?'فاصله از انتظار '+dir((delta>=0?'+':'')+pct(delta)):'';
    const read=(a,b)=>'<div><b>'+a+'</b><small dir="rtl">'+b+'</small></div>';
    sel('.readings').innerHTML=read(fmt(val,g),j<0?'مشاهده':'مشاهده '+clock(d.time[j]))+
      read(fmt(exp,g),'انتظار')+read(finite(d.low[j])?fmt(d.low[j],g,2)+' – '+fmt(d.high[j],g,2):'—','باند بیرونی');
    const missing=d.status.filter((s,k)=>s==='gap'&&d.time[k]<=Math.min(data.end,data.mature)).length+
      Math.max(0, Math.min(slots,Math.floor((Math.min(data.end,data.mature)-g.info.latest)/step)));
    const waiting=data.live && g.info.latest<data.due && !stale;
    sel('.source').innerHTML=(j>=0?'زمان منبع '+dir(seconds(d.source[j]))+' · '+fa(d.weeks[j])+' هفتهٔ مرجع':'بدون مشاهده')+
       (waiting?' · در انتظار '+clock(data.due):'')+(missing?' · '+fa(missing)+' اسلات مفقود':'')+
       (stale?' · آخرین داده '+stamp(g.info.latest):'');
    const latest=g.events.at(-1);
    sel('.last').innerHTML=fa(g.events.length)+' رویداد'+(latest?' · آخرین خروج '+stamp(latest.start)+' · '+eventEnd(latest,g):'');
  });
  repaint(); renderEvents(); if($('detail').open)quality();
}
function eventEnd(e,g){
  if(e.returned && e.returned<=data.end)return 'بازگشت '+stamp(e.returned);
  if(e.last>=data.end && !data.live)return 'خارج در پایان بازه';
  if(e.endType==='unknown'||(e.endType==='open' && data.live && isStale(g)))return 'بازگشت نامشخص';
  return e.endType==='opposite'?'تغییر جهت':'هنوز خارج';
}
function normalized(rawData){
  const d={...rawData};
  for(const key of ['expected','value','high','low','innerHigh','innerLow','previous']){
    d[key]=rawData[key].map((v,k)=>{
      const center=rawData.expected[k],high=rawData.high[k],low=rawData.low[k];
      if(!finite(v)||!finite(center)||!finite(high)||!finite(low))return null;
      const width=v>=center?high-center:center-low;
      return width>0?(v-center)/width:0;
    });
  }
  return d;
}
function paint(c,n){
  const {canvas,ctx,g}=c, original=g.data;
  if(!original?.time.length)return;
  const relative=$('relative').checked;
  const d=relative?(c.relative??=normalized(original)):original;
  const compare=$('compare').checked && !relative && !!d.shadow;
  const unavailable=relative&&!d.high.some(finite);
  const empty=c.node.querySelector('.empty');
  empty.hidden=!unavailable;
  if(unavailable){
    empty.textContent='برای نمای نسبی هنوز باندی آماده نیست.';
    canvas.width=1;c.hint.hidden=true;c.n=0;return;
  }
  const el=canvas.getBoundingClientRect(), w=el.width, h=el.height;
  if(w<60 || h<50)return;
  const dpi=Math.min(window.devicePixelRatio||1,3);
  if(canvas.width!==Math.round(w*dpi)||canvas.height!==Math.round(h*dpi)){
    canvas.width=Math.round(w*dpi);canvas.height=Math.round(h*dpi);
  }
  ctx.setTransform(dpi,0,0,dpi,0,0);ctx.clearRect(0,0,w,h);
  const small=w<650, L=small?50:71, R=w-(small?11:24), T=18, B=h-28;
  const dx=(R-L)/(n-1), x=k=>L+dx*(k+c.base), tX=t=>L+dx*(t-data.start)/step;
  c.L=L;c.dx=dx;c.n=n;
  const weekly=$('weekly').checked;
  let min=Infinity,max=0;
  for(const a of [d.value,d.expected,d.low,d.high,...(compare?[d.shadow,d.criticalLow,d.criticalHigh]:[]),...(weekly?[d.previous]:[])]){
    for(const v of a)if(finite(v)){min=Math.min(min,v);max=Math.max(max,v);}
  }
  if(!finite(min))min=0;
  if(relative){
    // Keep both limits readable even when an extreme event is many bands away.
    max=Math.max(1.45,max*1.12,-min*1.12);min=-max;
  }else{
    const pad=Math.max((max-min)*.1,max*.002,1);
    min=Math.max(0,min-pad);max+=pad;
  }
  const axis=v=>relative?Math.asinh(v):v;
  const bottom=axis(min),span=axis(max)-bottom;
  const y=v=>B-(B-T)*(axis(v)-bottom)/span;
  const line=(x1,y1,x2,y2,col,width=1,dash=[])=>{
    ctx.beginPath();ctx.setLineDash(dash);ctx.strokeStyle=col;ctx.lineWidth=width;
    ctx.moveTo(x1,y1);ctx.lineTo(x2,y2);ctx.stroke();ctx.setLineDash([]);
  };
  const dot=(a,b,r,col,hollow=false)=>{
    ctx.beginPath();ctx.arc(a,b,r,0,2*Math.PI);
    ctx.fillStyle=hollow?'#0f1a29':col;ctx.fill();
    ctx.strokeStyle=hollow?col:'#101d2c';ctx.lineWidth=hollow?1.8:1;ctx.stroke();
  };
  ctx.font=(small?'10':'11')+'px "Segoe UI", sans-serif';
  ctx.fillStyle='#9bb0c6';ctx.textAlign='right';ctx.textBaseline='middle';
  const [factor,suffix]=relative?[1,""]:units(max,g);
  const digits=clamp(Math.ceil(-Math.log10((max-min)/4/factor)) + 1,0,5);
  const ticks=relative?(max<2.5?[-1,0,1]:[min*.85,-1,0,1,max*.85]):
    Array.from({length:5},(_,i)=>min+(max-min)*i/4);
  for(const v of ticks){
    line(L,y(v),R,y(v),'#233447');
    ctx.fillText((v/factor).toFixed(digits)+' '+suffix,L-7,y(v),L-8);
  }
  const stride=[1,2,5,10,15,30,60,90,120,180,360,720,1440,2880].find(s=>s*dx>=(small?58:92))||2880;
  const midnightOffset=(data.start+12600000-60000)/step;
  for(let i=(stride-midnightOffset%stride)%stride;i<n;i+=stride){
    const px=L+i*dx, time=data.start+i*step;
    line(px,T,px,B,'#1d2e41');
    ctx.textAlign='center';ctx.fillStyle='#94aac2';
    ctx.fillText(stride>=720||((midnightOffset+i)%720===0&&n>720)?dateFmt.format(time):clock(time),clamp(px,L,R-15),B+16);
  }
  ctx.save();ctx.beginPath();ctx.rect(L-4,T-10,R-L+8,B-T+15);ctx.clip();
  const projected=d.status.findIndex((v,k)=>v==='forecast'&&finite(d.expected[k]));
  const projectionStart=projected<0?Infinity:x(projected);
  if(projected>=0){
    ctx.fillStyle='#f4cd7610';ctx.fillRect(projectionStart,T,R-projectionStart,B-T);
    line(projectionStart,T,projectionStart,B,'#cda95e88',1,[3,4]);
    if(R-projectionStart>54){
      ctx.fillStyle=color.forecast;ctx.textAlign='center';
      ctx.fillText('پیش‌بینی',(projectionStart+R)/2,T+6);
    }
  }
  const count=d.time.length;
  function runs(valid,draw){
    let a=-1;
    for(let k=0;k<=count;k++){
      if(k<count && valid(k)){if(a<0)a=k;}
      else if(a>=0){draw(a,k-1);a=-1;}
    }
  }
  function band(lo,hi,fill){
    runs(k=>finite(lo[k])&&finite(hi[k]),(a,b)=>{
      ctx.beginPath();ctx.moveTo(x(a),y(hi[a]));
      for(let k=a+1;k<=b;k++)ctx.lineTo(x(k),y(hi[k]));
      for(let k=b;k>=a;k--)ctx.lineTo(x(k),y(lo[k]));
      ctx.closePath();ctx.fillStyle=fill;ctx.fill();
    });
  }
  function curve(arr,col,width,dash=[],valid=()=>true){
    ctx.lineWidth=width;ctx.strokeStyle=col;ctx.setLineDash(dash);ctx.lineJoin='round';
    ctx.beginPath();
    runs(k=>finite(arr[k])&&valid(k),(a,b)=>{
      ctx.moveTo(x(a),y(arr[a]));
      if(a===b)ctx.lineTo(x(a)+1,y(arr[a]));
      for(let k=a+1;k<=b;k++)ctx.lineTo(x(k),y(arr[k]));
    });
    ctx.stroke();ctx.setLineDash([]);
  }
  if(compare){
    band(d.criticalLow,d.criticalHigh,'#ed719525');
    band(d.warningLow,d.warningHigh,'#ffc36f38');
    band(d.normalLow,d.normalHigh,'#53e0b544');
    curve(d.shadow,'#60ebcd',1.7);
  }else band(d.low,d.high,'#32649c50');
  if(!compare && $('inner').checked)band(d.innerLow,d.innerHigh,'#548fd752');
  for(const a of [d.low,d.high])curve(a,'#608bbac9',1);
  if(relative){
    for(const boundary of [-1,1])line(L,y(boundary),R,y(boundary),'#6495ba',1,[2,3]);
  }
  if(weekly)curve(d.previous,'#c39e80',1.25,[2,4]);
  curve(d.expected,'#d9e6f0',1.3,[5,4],k=>d.status[k]!=='forecast');
  if(projected>=0)curve(d.expected,color.forecast,1.8,[6,3],k=>k>=projected-1);
  function gap(a,b){
    const l=Math.max(L,a-dx/2),r=Math.min(R,b+dx/2);
    if(r<=l)return;
    ctx.fillStyle='#8097b22e';ctx.fillRect(l,T,Math.max(r-l,1),B-T);
    ctx.save();ctx.beginPath();ctx.rect(l,T,r-l,B-T);ctx.clip();
    for(let u=l;u<r+200;u+=7)line(u,T,u-120,B,'#b5c5da26');
    ctx.restore();
  }
  runs(k=>d.status[k]==='gap',(a,b)=>gap(x(a),x(b)));
  if(g.info.latest<Math.min(data.end,data.mature))gap(Math.max(L,tX(g.info.latest+step)),tX(Math.min(data.end,data.mature)));
  curve(d.value,accent(g),n>1000?1.25:1.8);
  runs(k=>d.status[k]==='above'||d.status[k]==='below',(a,b)=>{
    for(let k=a;k<=b;k++){
      const col=color[d.status[k]];
      if(k>a && d.status[k-1]===d.status[k])line(x(k-1),y(d.value[k-1]),x(k),y(d.value[k]),col,2.4);
      dot(x(k),y(d.value[k]),n>800?2:3.3,col);
    }
  });
  for(const e of g.events){
    if(e.returned===null)continue;
    const j=Math.round((e.returned-d.time[0])/step);
    if(finite(d.value[j]))dot(x(j),y(d.value[j]),n>800?2.2:3.5,color.returned,true);
  }
  const last=lastIndex(g);
  if(last>=0 && finite(d.value[last]) && d.status[last]==='inside' && !g.events.some(e=>e.returned===d.time[last]))
    dot(x(last),y(d.value[last]),3.5,accent(g));
  c.hint.hidden=true;
  if(cursor!==null && cursor<n){
    const k=cursor-c.base, px=L+cursor*dx;
    if(dragging){
      ctx.fillStyle='#6499ff33';ctx.fillRect(px,T,(dragging.start-cursor)*dx,B-T);
    }
    line(px,T,px,B,'#b7cad3',1,[4,3]);
    if(finite(d.value[k]))dot(px,y(d.value[k]),4,accent(g),true);
    if(!dragging && k>=0 && k<count && (!small || canvas.matches(':hover,:focus'))){
      const row=(a,b)=>'<div><span>'+a+'</span><b dir="ltr">'+b+'</b></div>';
      c.hint.innerHTML='<strong>'+stamp(original.time[k])+' · '+labels[original.status[k]]+'</strong>'+
        (original.source[k]?row('زمان منبع',seconds(original.source[k]))+row('مشاهده',raw(original.value[k],g)):'')+
        row('انتظار',fmt(original.expected[k],g,4))+row('مرز بالا',fmt(original.high[k],g,4))+row('مرز پایین',fmt(original.low[k],g,4))+
        (compare?row('انتظار آزمایشی',fmt(original.shadow[k],g,4))+
          row('باند ۹۰٪',fmt(original.warningLow[k],g,3)+' – '+fmt(original.warningHigh[k],g,3)):'')+
        row('هفتهٔ قبل',fmt(original.previous[k],g,4))+row('هفته‌های مرجع',fa(original.weeks[k]));
      c.hint.hidden=false;
      const size=c.hint.offsetWidth;
      c.hint.style.left=clamp(px+size+16>w?px-size-14:px+14,0,w-size)+'px';
    }
  }
  ctx.restore();
}
function repaint(){
  if(!data)return;
  $('relativeHelp').hidden=!$('relative').checked;
  const n=Math.max(slots,...cards.map(c=>c.g?.data?.time.length+c.base||0));
  cards.forEach(c=>paint(c,n));
}

function renderEvents(){
  const type=$('filter').value;
  allEvents=data.graphs.flatMap(g=>(g.events||[]).map(e=>({e,g})))
    .filter(({e,g})=>type==='all'||(type==='multi' && e.slots>=2)||(type==='long'&&e.long)||
      (type==='open'&&e.endType==='open'&&!isStale(g)))
    .sort((a,b)=>b.e.start-a.e.start);
  $('total').textContent=fa(allEvents.length);
  $('events').innerHTML=allEvents.slice(0,showCount).map(({e,g},i)=>
    '<tr><td>'+seriesName(g)+'</td><td class="'+e.side+'">'+labels[e.side]+'</td><td>'+
    stamp(e.start)+(e.entered?'':' *')+'</td><td class="'+(e.returned?'returned':'')+'">'+eventEnd(e,g)+
    '</td><td>'+fa(e.slots)+(e.long?' · طولانی':'')+'</td><td>'+dir(fmt(e.peakDelta,g))+' در '+clock(e.peak)+
    '</td><td><button data-event="'+i+'">بزرگ‌نمایی</button></td></tr>').join('')||
    '<tr><td colspan="7">در این بازه رویدادی با این فیلتر ثبت نشده است.</td></tr>';
  $('more').hidden=showCount>=allEvents.length;
  $('note').textContent='* نقطهٔ قبل داخل باند نبوده یا دادهٔ کافی در دسترس نیست. هر اسلات ۲ دقیقه است.';
}
function quality(){
  if(!data)return;
  const pair=(a,b)=>'<div class="statsrow"><span>'+a+'</span><b>'+b+'</b></div>';
  const cfg=data.cfg;
  $('stats').innerHTML='<p>ارزیابی هفت روز منتهی به آخرین اسلات زنده، مستقل از بازهٔ نمایشی. هدف پوشش باند بیرونی '+
    fa(cfg.outer_coverage*100)+'٪ است. اعداد زیر روی داده‌های موجود با استفاده از تاریخچهٔ قبل از هر نقطه محاسبه می‌شوند.</p>'+
    data.graphs.map(g=>{
      let a=g.info, title='<h3>'+seriesName(g)+'</h3>';
      if(!a)return title+'<p>'+states[g.state]+'</p>';
      const m=a.score;
      return title+pair('آخرین نمونهٔ منبع',stamp(a.lastSource))+
        pair('وضعیت کالکتور',({success:'موفق',success_with_quality_warnings:'موفق با هشدار کیفیت',partial:'ناقص',
          partial_history:'تاریخچه ناقص',error:'خطا'})[g.collector]||'نامشخص')+
        pair('آخرین تلاش کالکتور',g.attempt?stamp(Date.parse(g.attempt)):'—')+
        pair('بازه‌های حل‌نشده',g.pending==null?'—':fa(g.pending))+
        (g.backlog?pair('مسدود / شکاف منبع / تلاش‌های مکرر',dir(
          [g.backlog.blocked,g.backlog.coverage,g.backlog.cooldown_or_due].map(v=>fa(v||0)).join(' / '))):'')+
        pair('هفته‌های مرجع نقطهٔ آخر',fa(a.weeks)+' از '+fa(cfg.reference_weeks))+
        pair('نمونه‌های کالیبراسیون',fa(a.calibration)+' · حداقل '+fa(cfg.minimum_calibration_slots))+
        pair('نمونه‌های ارزیابی‌شده',fa(m.samples)+' از '+fa(5040))+
        pair('بدون دادهٔ معتبر / در حال یادگیری',dir(fa(m.missing)+' / '+fa(m.warmup)))+
        (a.shadow?.mode==='shadow_only'?
          pair('خطای مرجع / آزمایشی تا آخرین مشاهده',dir(pct(a.shadow.reference_wape)+' / '+pct(a.shadow.candidate_wape)))+
          pair('تطبیق کوتاه‌مدت',a.shadow.guarded?'متوقف پس از تغییر ناگهانی':'مجاز')+
          ['normal','warning','critical'].map(key=>{
            const b=a.shadow[key];
            return pair('پوشش آزمایشی با هدف '+pct(b.target*100),pct(b.coverage)+' · '+fa(b.samples)+' نمونه');
          }).join(''):'')+
        (a.issued?pair('پیش‌بینی ثبت‌شده قبل از نمونه · '+fa(a.issued.samples)+' جفت',dir(pct(a.issued.reference)+' / '+pct(a.issued.candidate))):'')+
        pair('پوشش واقعی باند',dir(pct(m.coverage)))+
        pair('خطای مدل / خطای تکرار هفتهٔ قبل',dir(pct(m.wape)+' / '+pct(m.previousWape)))+
        pair('نمونه‌های قابل مقایسه',fa(m.paired))+
        pair('کل اسلات‌های معتبر ورودی',fa(a.rows))+
        pair('ردیف‌های کنارگذاشته‌شده / تکراری',dir(fa(Object.values(a.excluded).reduce((a,b)=>a+b,0))+' / '+fa(a.duplicates)))+
        pair('صدک ۹۵ اختلاف زمان نمونه با اسلات',a.delay95===null?'—':fa(a.delay95/1000)+' ثانیه');
    }).join('')+
    '<p>خطا برابر مجموع قدر مطلق اختلاف با مقدار واقعی، تقسیم بر مجموع مقدارهای واقعی در نمونه‌های مشترک است (WAPE). کمتر بهتر است. خط تیره یعنی دادهٔ کافی نیست.</p>'+
    '<p>باند میانی از چارک‌های خطا و باند بیرونی از دو دُم توزیع خطا ساخته می‌شود. نقاط نارنجی و صورتی خروج از باند بیرونی را نشان می‌دهند. حلقهٔ سبز نخستین بازگشت مشاهده‌شده است. پس از وقفه، زمان بازگشت نامشخص می‌ماند.</p>'+
    '<p>حداقل '+fa(cfg.minimum_weeks)+' هفتهٔ مرجع و نمونه‌های کافی کالیبراسیون لازم است. رویدادهای '+fa(cfg.long_event_minutes)+
    ' دقیقه‌ای یا بیشتر برچسب طولانی می‌گیرند. پیش‌بینی خط‌چین طلایی تا '+fa(cfg.forecast_minutes)+' دقیقه بعد از آخرین مشاهده ادامه دارد.</p>';
}
function exportCsv(){
  if(!data)return;
  const keys=['time','source','value','expected','low','high','innerLow','innerHigh','status','previous','weeks','calibration','shadow','normalLow','normalHigh','warningLow','warningHigh','criticalLow','criticalHigh'];
  const rows=[['series','unit','slot_utc','source_utc',...keys.slice(2),'transition'].join(',')];
  for(const g of data.graphs){
    if(!g.data)continue;
    const transitions=new Map();
    for(const e of g.events){
      transitions.set(e.start,e.entered?'exit':'first_outside');
      if(e.returned)transitions.set(e.returned,'return');
    }
    g.data.time.forEach((t,i)=>{
      const row=keys.map((k,j)=>j<2 && g.data[k][i]?new Date(g.data[k][i]).toISOString():g.data[k][i]);
      rows.push([g.series||g.info.series,g.unit,...row,transitions.get(t)].join(','));
    });
  }
  const url=URL.createObjectURL(new Blob([rows.join('\r\n')],{type:'text/csv;charset=utf-8'}));
  const a=document.createElement('a'); a.href=url; a.download='Shad-Rubika-'+data.end+'.csv';a.click();
  setTimeout(()=>URL.revokeObjectURL(url),5000);
}
$('reload').onclick=()=>refresh();
$('ranges').onclick=e=>{if(e.target.dataset.n)range(+e.target.dataset.n,end);};
$('back').onclick=()=>{if(data)range(slots,Math.max(data.end-slots*step,data.due-28*day+slots*step));};
$('next').onclick=()=>{if(data)range(slots,data.end+slots*step);};
$('live').onclick=()=>range(slots);
$('period').onclick=()=>{
  if(!data)return;
  const local=t=>new Date(t+12600000).toISOString().slice(0,16);
  $('chosen').value=local(data.end);$('chosen').max=local(data.due);
  $('chosen').min=local(data.due-28*day+step);
  $('jump').showModal();
};
$('jumpForm').onsubmit=e=>{
  e.preventDefault();$('jump').close();
  range(slots,Date.parse($('chosen').value+'+03:30'));
};
$('inspect').onclick=()=>{quality();$('detail').showModal();};
$('relative').onchange=$('inner').onchange=$('weekly').onchange=$('compare').onchange=()=>{
  $('compare').disabled=$('relative').checked;
  const compare=$('compare').checked && !$('compare').disabled;
  $('comparisonNote').hidden=!compare;
  $('inner').disabled=compare;
  repaint();
};
$('csv').onclick=exportCsv;
$('filter').onchange=()=>{if(data){showCount=12;renderEvents();}};
$('more').onclick=()=>{showCount+=25;renderEvents();};
$('events').onclick=ev=>{
  const i=ev.target.dataset.event;
  if(i===undefined)return;
  const e=allEvents[+i].e;
  range(Math.max(30,e.slots+18),Math.min(data.due,e.last+step*9));
  $('graphs').scrollIntoView({behavior:'smooth'});
};
window.addEventListener('resize',repaint);
document.addEventListener('visibilitychange',()=>{if(!document.hidden)refresh(true);});
setInterval(()=>refresh(true),10000);
refresh();
