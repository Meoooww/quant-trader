"""Small, dependency-free time/amount chart for local dashboards."""
import json


def equity_chart(points, baseline, *, chart_id="equity-chart", currency="USD"):
    data = json.dumps({"points": points, "baseline": str(baseline)}, separators=(",", ":"))
    return """
<section class="equity-panel" id="CHART_ID-panel">
<div class="chart-heading"><h2>策略权益变化</h2><div class="ranges" aria-label="时间范围">
<button type="button" data-hours="24" aria-pressed="true">近一天</button>
<button type="button" data-hours="168" aria-pressed="false">近七天</button>
<button type="button" data-hours="0" aria-pressed="false">全部</button></div></div>
<div class="chart-caption"><span>实线：策略权益</span><span>虚线：起始资金</span><span id="CHART_ID-hover">移动到曲线上查看金额</span></div>
<svg id="CHART_ID" viewBox="0 0 920 300" role="img" aria-label="策略权益变化，横轴为时间，纵轴为CURRENCY资金额"></svg>
</section>
<script>
(() => {
const data = DATA;
const svg = document.getElementById('CHART_ID'), ns = 'http://www.w3.org/2000/svg';
const all = data.points.map(p => ({...p, value:Number(p.value)}));
const baseline = Number(data.baseline);
const panel = document.getElementById('CHART_ID-panel');
const money = v => v.toLocaleString('en-US',{minimumFractionDigits:2,maximumFractionDigits:4});
const stamp = v => new Date(v).toLocaleString('zh-CN',{month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hour12:false});
function node(tag, attrs, text) {
  const e = document.createElementNS(ns,tag);
  Object.entries(attrs).forEach(([k,v]) => e.setAttribute(k,v));
  if(text !== undefined) e.textContent=text;
  svg.append(e); return e;
}
function draw(hours) {
  svg.replaceChildren();
  const end=all.at(-1).ts, cutoff=hours ? end-hours*3600000 : all[0].ts;
  let index=all.findIndex(p=>p.ts>=cutoff);
  if(index<0) index=all.length-1;
  const visible=all.slice(Math.max(0,index-1));
  const start=Math.max(all[0].ts,cutoff), span=Math.max(60000,end-start);
  const values=visible.map(p=>p.value).concat(baseline);
  let lo=Math.min(...values), hi=Math.max(...values);
  const padding=Math.max((hi-lo)*0.18,0.02);lo-=padding;hi+=padding;
  const x=t=>90+(t-start)/span*800, y=v=>245-(v-lo)/(hi-lo)*205;
  node('text',{x:14,y:20,fill:'#54655b','font-size':12},'资金额 · CURRENCY');
  for(let i=0;i<=4;i++) {
    const v=lo+(hi-lo)*i/4, yy=y(v);
    node('line',{x1:90,x2:890,y1:yy,y2:yy,stroke:'#e5ece7'});
    node('text',{x:80,y:yy+4,'text-anchor':'end',fill:'#54655b','font-size':12},money(v));
  }
  for(let i=0;i<=4;i++) {
    const t=start+span*i/4;
    node('text',{x:x(t),y:271,'text-anchor':i===0?'start':i===4?'end':'middle',fill:'#54655b','font-size':12},stamp(t));
  }
  node('text',{x:890,y:295,'text-anchor':'end',fill:'#54655b','font-size':12},'时间（本机）');
  node('line',{x1:90,x2:890,y1:y(baseline),y2:y(baseline),stroke:'#91a69a','stroke-dasharray':'5 5'});
  const defs=node('defs',{}),clip=document.createElementNS(ns,'clipPath');clip.id='CHART_ID-clip';
  const rect=document.createElementNS(ns,'rect');
  Object.entries({x:90,y:35,width:800,height:215}).forEach(([k,v])=>rect.setAttribute(k,v));
  clip.append(rect);defs.append(clip);
  const path=visible.map((p,i)=>(i===0||p.gap?'M':'L')+x(p.ts)+','+y(p.value)).join(' ');
  node('path',{d:path,fill:'none',stroke:'#217655','stroke-width':2.5,'stroke-linejoin':'round','clip-path':'url(#CHART_ID-clip)'});
  visible.filter(p=>p.ts>=start).forEach(p=>{
    const dot=node('circle',{cx:x(p.ts),cy:y(p.value),r:2.2,fill:'#217655'});
    const title=document.createElementNS(ns,'title'); title.textContent=stamp(p.ts)+' · '+money(p.value)+' CURRENCY';dot.append(title);
  });
  const cursor=node('line',{x1:90,x2:90,y1:35,y2:245,stroke:'#7b9787','stroke-dasharray':'3 3',visibility:'hidden'});
  svg.onpointermove=e=>{
    const pt=svg.createSVGPoint();pt.x=e.clientX;pt.y=e.clientY;
    const local=pt.matrixTransform(svg.getScreenCTM().inverse());
    const target=start+(local.x-90)/800*span;
    const samples=visible.filter(p=>p.ts>=start);
    if(!samples.length)return;
    const p=samples.reduce((a,b)=>Math.abs(a.ts-target)<Math.abs(b.ts-target)?a:b);
    cursor.setAttribute('x1',x(p.ts));cursor.setAttribute('x2',x(p.ts));cursor.setAttribute('visibility','visible');
    document.getElementById('CHART_ID-hover').textContent=stamp(p.ts)+' · '+money(p.value)+' CURRENCY';
  };
  svg.onpointerleave=()=>cursor.setAttribute('visibility','hidden');
}
panel.querySelectorAll('[data-hours]').forEach(b=>b.onclick=()=>{
  panel.querySelectorAll('[data-hours]').forEach(p=>p.setAttribute('aria-pressed',String(p===b)));
  draw(Number(b.dataset.hours));
});
draw(24);
})();
</script>""".replace("DATA", data).replace("CHART_ID", chart_id).replace("CURRENCY", currency)
