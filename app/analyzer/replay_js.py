"""Canvas-based slow-motion aim replay used inside the per-demo report."""

REPLAY_CSS = """
.rp{background:var(--panel);border:1px solid var(--line);border-radius:8px;padding:12px;margin:12px 0}
.rp .hd{display:flex;flex-wrap:wrap;gap:6px 16px;align-items:baseline;margin-bottom:8px}
.rp .hd b{font-size:15px}.rp canvas{width:100%;display:block;border-radius:6px;background:var(--bg)}
.rp .ctl{display:flex;flex-wrap:wrap;gap:6px;align-items:center;margin-top:8px}
.rp button{background:var(--panel2);color:var(--text);border:1px solid var(--line);border-radius:6px;padding:4px 10px;cursor:pointer;font:inherit}
.rp button.on{border-color:var(--accent);color:var(--accent)}
.rp input[type=range]{flex:1;min-width:140px}
.rp .ro{display:grid;grid-template-columns:repeat(auto-fit,minmax(120px,1fr));gap:6px;margin-top:8px}
.rp .ro div{background:var(--panel2);border-radius:6px;padding:4px 8px;font-variant-numeric:tabular-nums}
.rp .ro span{display:block;color:var(--muted);font-size:11px}
.rpl{cursor:pointer;color:var(--link)}
.rp .rpids{color:var(--accent);font-size:12.5px}.rp{position:relative}
.rptip{position:absolute;display:none;pointer-events:none;background:var(--panel2);border:1px solid var(--line);border-radius:6px;padding:6px 8px;font-size:12px;max-width:340px;z-index:5;white-space:pre-line}.rp #rpTime{width:100%;display:block;margin-top:6px}
"""

REPLAY_HTML = """
<div class="rp" id="rp">
 <div class="hd"><b id="rpTitle">Aim replay</b><span id="rpIds" class="rpids"></span><span class="dim" id="rpSub"></span></div>
 <canvas id="rpCanvas" height="380"></canvas>
 <canvas id="rpTime" height="112"></canvas><div id="rpTip" class="rptip"></div>
 <div class="ctl">
  <button id="rpPlay">Play</button><button id="rpFocus" title="Play only the highlighted part, slowly">Play highlighted part</button><button id="rpRestart">Restart</button><button id="rpMapMode" title="Switch the map from above between the detailed view (floor heights, see-through surfaces, jump pads) and the original outlines">Map: detailed</button><button id="rpLevels" title="Show only the floors at the players' level (default), or also the floors above and below them">Levels: players' only</button><button id="rpLegend" title="Show or hide the full map legend">Legend</button>
  <button data-r="0.1">0.1x</button><button data-r="0.25" class="on">0.25x</button><button data-r="0.5">0.5x</button><button data-r="1">1x</button>
  <input type="range" id="rpSlider" min="0" max="1000" value="0">
 </div>
 <div class="ro">
  <div><span id="roTl">Time from shot</span><b id="roT">-</b></div>
  <div><span>Target visible</span><b id="roV">-</b></div>
  <div><span>Aim off target center</span><b id="roE">-</b></div>
  <div><span>Target distance</span><b id="roD">-</b></div>
  <div><span>Crosshair speed</span><b id="roS">-</b></div>
  <div><span>Weapon</span><b id="roW" title="The recording player's weapon and its state at this moment (observed every 25 ms)">-</b></div>
  <div><span>Target's weapon</span><b id="roTW" title="Only known while the target is seen in the recording; never guessed">-</b></div>
 </div>
 <div id="rpNotes" class="dim" style="margin-top:8px;font-size:12.5px"></div>
 <p class="dim" style="margin:8px 0 0">Left: the shooter's view (target hitbox solid when visible, dashed and hatched when hidden; walls
 drawn see-through in blue). Middle, for wall moments: the target's direction against the crosshair over time, and how far the crosshair
 was from the target (1x or less = on the hitbox); hidden periods shaded purple, the highlighted interval outlined. For shots: the
 crosshair's path around the target; the star is where the shot went. Right: the map from above, zoomed on the two players with the
 whole area inset; X marks the first wall blocking the view at eye height. The timeline shows the highlighted interval (what the
 check measured; outside it the conditions do not apply) and when the target was last seen or heard. Under it, for wall
 moments: blue ticks are the target's recorded sound events (height = estimated level), grey ticks other players' sounds and
 explosions, green bars when a teammate had line of sight to the target, squares the target's weapon effects (red = visible
 to the player). Hover any of them to see where it comes from. Sound levels and left/right are Quake 3-derived estimates. Hitboxes are reconstructed and
 can be off by about 1&deg; because of lag compensation, so a hit just outside the box is normal.</p>
</div>
"""

REPLAY_JS = r"""
(function(){
if(typeof RP==='undefined'||!Object.keys(RP).length){const e=document.getElementById('rp');if(e)e.style.display='none';return;}
const cv=document.getElementById('rpCanvas'),ctx=cv.getContext('2d'),tc=document.getElementById('rpTime'),tctx=tc.getContext('2d');
let R=null,T=0,t0=0,t1=0,playing=false,rate=0.25,last=null,meta=null,VA=8,VB=5,S=[],stopAt=null;
const HC='#b07cff',HBG='rgba(176,124,255,0.16)';
const css=n=>getComputedStyle(document.documentElement).getPropertyValue(n).trim();
const wr=a=>((a%360)+540)%360-180;
const la=(a,b,s)=>a+wr(b-a)*s;
function at(t){const F=R.frames;let i=1;while(i<F.length&&F[i][0]<t)i++;
 const a=F[Math.max(0,i-1)],b=F[Math.min(F.length-1,i)];const s=b[0]>a[0]?Math.min(1,Math.max(0,(t-a[0])/(b[0]-a[0]))):0;
 const tg=[];for(const x of a[3]){const y=b[3].find(z=>z[0]===x[0])||x;
  tg.push({id:x[0],yaw:la(x[1],y[1],s),pitch:x[2]+(y[2]-x[2])*s,hy:x[3]+(y[3]-x[3])*s,hp:x[4]+(y[4]-x[4])*s,dist:x[5]+(y[5]-x[5])*s,hid:(s<0.5?x[6]:y[6])||0})}
 return {yaw:la(a[1],b[1],s),pitch:a[2]+(b[2]-a[2])*s,tg,i:s<0.5?Math.max(0,i-1):Math.min(F.length-1,i)}}
function speedAt(t){const F=R.frames;let i=1;while(i<F.length-1&&F[i][0]<t)i++;const a=F[i-1],b=F[i];
 const dt=(b[0]-a[0])/1000;if(dt<=0)return 0;return Math.hypot(wr(b[1]-a[1]),b[2]-a[2])/dt}
function tgtOf(st){return st.tg.find(x=>x.id===R.target)}
function rel(st,x){return [wr(x.yaw-st.yaw),x.pitch-st.pitch]}
function series(){return R.frames.map(f=>{const x=f[3].find(z=>z[0]===R.target);if(!x)return [f[0],false,null];
 const dy=wr(f[1]-x[1]),dp=f[2]-x[2];return [f[0],true,R.walls?!!x[6]:null,x[1],x[2],Math.max(Math.abs(dy)/Math.max(x[3],.05),Math.abs(dp)/Math.max(x[4],.05))]})}
function spans(test){const out=[];let cur=null;S.forEach((s,k)=>{if(test(s)){if(!cur)cur=[s[0],s[0]];cur[1]=k+1<S.length?S[k+1][0]:s[0]}else if(cur){out.push(cur);cur=null}});if(cur)out.push(cur);return out}
function mk(){return R.mark||{}}
const WN={1:'Gauntlet',2:'Machinegun',3:'Shotgun',4:'Grenade Launcher',5:'Rocket Launcher',6:'Lightning Gun',7:'Railgun',
8:'Plasma Gun',9:'BFG',10:'Grappling Hook',11:'Nailgun',12:'Proximity Launcher',13:'Chaingun',14:'Heavy Machinegun'},
WSH={1:'GT',2:'MG',3:'SG',4:'GL',5:'RL',6:'LG',7:'RG',8:'PG',9:'BFG',10:'GH',11:'NG',12:'PL',13:'CG',14:'HMG'},
WST={0:'ready',1:'raising',2:'lowering',3:'firing or reloading'};let curW=null;
function wAt(list,k){let cur=null;for(const c of list||[]){if(c[0]<=k)cur=c;else break}return cur}
function frameIdx(t){const F=R.frames;let i=0;while(i+1<F.length&&F[i+1][0]<=t)i++;return i}
function wSwitches(){const out=[];if(!curW)return out;let last=null;for(const c of curW.shooter||[]){if(last!==null&&c[1]!==last)out.push(c);last=c[1]}return out}
function focusRange(){const m=mk();let a,b;if(m.run)[a,b]=m.run;else if(m.ep)[a,b]=m.ep;else if(R.fire)[a,b]=[-500,250];else return [t0,t1];
 return [Math.max(t0,a-400),Math.min(t1,b+300)]}
function markers(){const m=mk(),out=[];for(const c of wSwitches())out.push([R.frames[c[0]][0],'now '+(WSH[c[1]]||('weapon '+c[1])),css('--muted')]);if(R.fire)out.push([0,'shot',css('--bad')]);
 if(m.seen!=null)out.push([m.seen,'last seen',css('--good')]);
 if(m.heard)out.push([m.heard[0],'last heard ('+m.heard[1]+')','#7fb2ff']);
 if(m.heard_in)out.push([m.heard_in[0],'heard ('+m.heard_in[1]+')','#7fb2ff']);
 if(m.run){out.push([m.run[0],'tracking start',css('--accent')]);out.push([m.run[1],'tracking end',css('--accent')])}
 if(m.kind==='wall'){const ref=(m.run||m.ep||[0,0])[1],e0=(m.ep||[t0])[0];let seen=false;
  for(const s of S){if(s[0]<e0)continue;if(s[2])seen=true;if(seen&&s[0]>=ref-50&&s[1]&&s[2]===false){out.push([s[0],'reappears',css('--good')]);break}}}
 const cx=ctxOk(),hl=m.run||m.ep;
 if(cx&&hl){const pre=((cx.mates||{}).contacts||[]).filter(x=>x[1]<=hl[0]);if(pre.length){const x=pre.reduce((a,b)=>b[1]>a[1]?b:a);out.push([x[1],'teammate saw target',css('--good')])}
  for(const e of cx.effects||[])if(e[2]&&e[0]<=hl[1])out.push([e[0],e[1].split(' near')[0]+' visible',css('--bad')])}
 return out.sort((a,b)=>a[0]-b[0])}
function ctxOk(){return R.ctx&&!R.ctx.error?R.ctx:null}
function hatch(x0,y0,w,h){ctx.save();ctx.beginPath();ctx.rect(x0,y0,w,h);ctx.clip();ctx.strokeStyle='rgba(176,124,255,0.55)';ctx.lineWidth=1;
 for(let k=-h;k<w;k+=8){ctx.beginPath();ctx.moveTo(x0+k,y0+h);ctx.lineTo(x0+k+h,y0);ctx.stroke()}ctx.restore()}
function label(x,y,txt,col,font){ctx.font=font||'bold 12px system-ui';const w=ctx.measureText(txt).width;ctx.fillStyle='rgba(15,17,21,0.85)';ctx.fillRect(x-2,y-12,w+4,16);ctx.fillStyle=col;ctx.fillText(txt,x,y)}
function draw(){
 const NP=R.top?3:2;const W=cv.clientWidth;cv.width=W*devicePixelRatio;const H=W<640?W*(NP===3?1.75:1.2):Math.min(420,W*(NP===3?0.34:0.42));cv.style.height=H+'px';cv.height=H*devicePixelRatio;
 ctx.setTransform(devicePixelRatio,0,0,devicePixelRatio,0,0);ctx.clearRect(0,0,W,H);
 const stack=W<640,pw=stack?W:(W-12*(NP-1))/NP,ph=stack?(H-12*(NP-1))/NP:H;
 const P=[...Array(NP).keys()].map(k=>stack?{x:0,y:k*(ph+12)}:{x:k*(pw+12),y:0});
 const C={line:css('--line'),muted:css('--muted'),text:css('--text'),acc:css('--accent'),bad:css('--bad'),good:css('--good'),panel:css('--panel2')};
 const st=at(T),tg=tgtOf(st),VIEW=VA,sc=Math.min(pw,ph)/(2*VIEW);
 // panel A: crosshair view
 let ox=P[0].x+pw/2,oy=P[0].y+ph/2;ctx.save();ctx.beginPath();ctx.rect(P[0].x,P[0].y,pw,ph);ctx.clip();
 ctx.fillStyle=C.panel;ctx.fillRect(P[0].x,P[0].y,pw,ph);
 const gs=VIEW>20?5:1,gy=((st.yaw%gs)+gs)%gs/gs,gp=((st.pitch%gs)+gs)%gs/gs;ctx.strokeStyle=C.line;ctx.lineWidth=1;
 if(!R.wire)for(let k=-Math.ceil(VIEW/gs)*2;k<=Math.ceil(VIEW/gs)*2;k++){const x=ox+(k+gy)*gs*sc;ctx.beginPath();ctx.moveTo(x,P[0].y);ctx.lineTo(x,P[0].y+ph);ctx.stroke();
  const y=oy+(k-gp)*gs*sc;ctx.beginPath();ctx.moveTo(P[0].x,y);ctx.lineTo(P[0].x+pw,y);ctx.stroke()}
 // see-through walls: only walls within 1000 units, nearest brightest, so the ones that matter stand out
 if(R.wire&&R.eyes){const e=R.eyes[Math.min(st.i,R.eyes.length-1)]||R.eyes.find(x=>x);
  if(e){const Wr=R.wire,pj=(x,y,z)=>{const vx=x-e[0],vy=y-e[1],vz=z-e[2];
    const dy=wr(Math.atan2(vy,vx)*180/Math.PI-st.yaw),dp=-Math.atan2(vz,Math.hypot(vx,vy))*180/Math.PI-st.pitch;return [dy,dp]};
   const bands=[[0,450,'rgba(140,180,250,0.75)',1.6],[450,1000,'rgba(110,150,220,0.30)',1]];
   for(const [d0,d1,col,lw] of bands){ctx.strokeStyle=col;ctx.lineWidth=lw;ctx.beginPath();
    for(let k=0;k<Wr.length;k+=6){const mx=(Wr[k]+Wr[k+3])/2-e[0],my=(Wr[k+1]+Wr[k+4])/2-e[1],mz=(Wr[k+2]+Wr[k+5])/2-e[2],md=Math.hypot(mx,my,mz);
     if(md<d0||md>=d1)continue;
     const L=Math.hypot(Wr[k+3]-Wr[k],Wr[k+4]-Wr[k+1],Wr[k+5]-Wr[k+2]),n=Math.max(1,Math.ceil(L/64));let pen=false;
     for(let j=0;j<=n;j++){const s=j/n,q=pj(Wr[k]+(Wr[k+3]-Wr[k])*s,Wr[k+1]+(Wr[k+4]-Wr[k+1])*s,Wr[k+2]+(Wr[k+5]-Wr[k+2])*s);
      if(Math.abs(q[0])>80||Math.abs(q[1])>80){pen=false;continue}const X=ox-q[0]*sc,Y=oy+q[1]*sc;
      if(pen)ctx.lineTo(X,Y);else ctx.moveTo(X,Y);pen=true}}
    ctx.stroke()}}}
 let on=false;
 for(const x of st.tg){const [dy,dp]=rel(st,x);const cx=ox-dy*sc,cy=oy+dp*sc,isT=x.id===R.target;
  const inside=Math.abs(dy)<=x.hy&&Math.abs(dp)<=x.hp;if(isT&&inside)on=true;
  const bx=cx-x.hy*sc,by=cy-x.hp*sc,bw=2*x.hy*sc,bh=2*x.hp*sc,hid=isT&&R.walls&&x.hid;
  if(!isT){ctx.strokeStyle=C.muted;ctx.lineWidth=1.5;ctx.strokeRect(bx,by,bw,bh)}
  else if(hid){ctx.fillStyle=HBG;ctx.fillRect(bx,by,bw,bh);hatch(bx,by,bw,bh);ctx.strokeStyle=HC;ctx.lineWidth=2.5;ctx.setLineDash([6,4]);ctx.strokeRect(bx,by,bw,bh);ctx.setLineDash([]);
   label(bx,by-6,'HIDDEN BY WALL',HC)}
  else{const col=R.walls?C.bad:C.acc;ctx.fillStyle=col+'33';ctx.fillRect(bx,by,bw,bh);ctx.strokeStyle=col;ctx.lineWidth=2.5;ctx.strokeRect(bx,by,bw,bh);
   if(R.walls)label(bx,by-6,'VISIBLE',C.bad)}
  if(Math.abs(cx-ox)>pw/2||Math.abs(cy-oy)>ph/2){const a=Math.atan2(cy-oy,cx-ox),r=Math.min(pw,ph)/2-14;
   ctx.fillStyle=isT?C.acc:C.muted;ctx.beginPath();const ex=ox+Math.cos(a)*r,ey=oy+Math.sin(a)*r;
   ctx.moveTo(ex+Math.cos(a)*10,ey+Math.sin(a)*10);ctx.lineTo(ex+Math.cos(a+2.5)*8,ey+Math.sin(a+2.5)*8);ctx.lineTo(ex+Math.cos(a-2.5)*8,ey+Math.sin(a-2.5)*8);ctx.fill()}}
 if(R.fire&&T>=0){const dy=wr(R.fire[0]-st.yaw),dp=R.fire[1]-st.pitch,sx=ox-dy*sc,sy=oy+dp*sc;
  ctx.fillStyle=C.bad;ctx.beginPath();for(let k=0;k<10;k++){const r=k%2?4:10,a=-Math.PI/2+k*Math.PI/5;ctx.lineTo(sx+Math.cos(a)*r,sy+Math.sin(a)*r)}ctx.fill();
  if(T<200){ctx.fillStyle=C.bad;ctx.font='bold 16px system-ui';ctx.fillText('FIRE',P[0].x+10,P[0].y+24)}}
 ctx.strokeStyle=on?C.good:C.text;ctx.lineWidth=2;ctx.beginPath();ctx.moveTo(ox-10,oy);ctx.lineTo(ox-3,oy);ctx.moveTo(ox+3,oy);ctx.lineTo(ox+10,oy);
 ctx.moveTo(ox,oy-10);ctx.lineTo(ox,oy-3);ctx.moveTo(ox,oy+3);ctx.lineTo(ox,oy+10);ctx.stroke();
 ctx.fillStyle=C.muted;ctx.font='12px system-ui';ctx.fillText(R.wire?"Shooter's view, walls see-through (blue)":"Shooter's view",P[0].x+10,P[0].y+ph-10);ctx.restore();
 if(mk().kind==='wall')drawGraph(P[1],pw,ph,C);else drawPath(P[1],pw,ph,C,st,on);
 if(R.top)drawTop(P[2],pw,ph,C,tg);
 drawTime(C);
 // readouts
 document.getElementById('roTl').textContent=R.fire?'Time from shot':'Time';document.getElementById('roT').textContent=(T>=0?'+':'')+(T/1000).toFixed(2)+' s';
 document.getElementById('roS').textContent=speedAt(T).toFixed(0)+' deg/s';
 document.getElementById('roD').textContent=tg?tg.dist.toFixed(0)+' units':'-';
 const e=document.getElementById('roE');if(tg){const dy=wr(st.yaw-tg.yaw),dp=st.pitch-tg.pitch,u=Math.max(Math.abs(dy)/Math.max(tg.hy,.05),Math.abs(dp)/Math.max(tg.hp,.05));
  e.textContent=Math.hypot(dy,dp).toFixed(1)+'° ('+u.toFixed(1)+'x hitbox)';e.style.color=u<=1?C.good:''}else{e.textContent='target out of view';e.style.color=''}
 const vv=document.getElementById('roV');vv.textContent=!R.walls?'not checked':!tg?'out of view':tg.hid?'NO, hidden':'yes';vv.style.color=(R.walls&&tg&&tg.hid)?HC:'';
 {const ew=document.getElementById('roW'),et=document.getElementById('roTW');
  if(curW){const k=frameIdx(T),sw=wAt(curW.shooter,k);ew.textContent=sw?(WN[sw[1]]||('weapon '+sw[1]))+' ('+(WST[sw[2]]||'')+')':'-';
   const tl=(curW.targets||{})[String(R.target)],tv=tl?wAt(tl,k):null;
   et.textContent=tv?(tv[1]<0?'not seen at this moment':(WN[tv[1]]||('weapon '+tv[1]))+(tv[2]?' (firing)':'')):'-'}
  else{ew.textContent='not recorded for this replay';et.textContent='-'}}
 document.getElementById('rpSlider').value=Math.round((T-t0)/(t1-t0)*1000)}
function drawPath(P1,pw,ph,C,st,on){const ox=P1.x+pw/2,oy=P1.y+ph/2,sb=Math.min(pw,ph)/(2*VB),tg=tgtOf(st);ctx.save();ctx.beginPath();ctx.rect(P1.x,P1.y,pw,ph);ctx.clip();
 ctx.fillStyle=C.panel;ctx.fillRect(P1.x,P1.y,pw,ph);
 if(tg){const hc2=tg.hid?HC:C.acc;ctx.strokeStyle=hc2;ctx.lineWidth=2.5;ctx.fillStyle=hc2+'33';ctx.fillRect(ox-tg.hy*sb,oy-tg.hp*sb,2*tg.hy*sb,2*tg.hp*sb);ctx.strokeRect(ox-tg.hy*sb,oy-tg.hp*sb,2*tg.hy*sb,2*tg.hp*sb);
  const pts=[];for(const f of R.frames){if(f[0]>T)break;const x=f[3].find(z=>z[0]===R.target);if(!x)continue;pts.push([ox-wr(f[1]-x[1])*sb,oy+(f[2]-x[2])*sb])}
  pts.push([ox-wr(st.yaw-tg.yaw)*sb,oy+(st.pitch-tg.pitch)*sb]);
  ctx.strokeStyle=C.text;ctx.lineWidth=1.5;ctx.globalAlpha=.55;ctx.beginPath();pts.forEach((p,k)=>k?ctx.lineTo(p[0],p[1]):ctx.moveTo(p[0],p[1]));ctx.stroke();ctx.globalAlpha=1;
  ctx.fillStyle=C.text;for(const p of pts.slice(0,-1)){ctx.beginPath();ctx.arc(p[0],p[1],2.6,0,7);ctx.fill()}
  const c=pts[pts.length-1];ctx.fillStyle=on?C.good:C.text;ctx.beginPath();ctx.arc(c[0],c[1],5,0,7);ctx.fill();
  if(R.fire&&T>=0){const x0=tgtOf(at(0));if(x0){const sx=ox-wr(R.fire[0]-x0.yaw)*sb,sy=oy+(R.fire[1]-x0.pitch)*sb;
   ctx.fillStyle=C.bad;ctx.beginPath();for(let k=0;k<10;k++){const r=k%2?4:10,a=-Math.PI/2+k*Math.PI/5;ctx.lineTo(sx+Math.cos(a)*r,sy+Math.sin(a)*r)}ctx.fill()}}}
 ctx.fillStyle=C.muted;ctx.font='12px system-ui';ctx.fillText('Crosshair path around the target (dots: real 25 ms samples)',P1.x+10,P1.y+ph-10);ctx.restore()}
function drawGraph(P1,pw,ph,C){ctx.save();ctx.beginPath();ctx.rect(P1.x,P1.y,pw,ph);ctx.clip();ctx.fillStyle=C.panel;ctx.fillRect(P1.x,P1.y,pw,ph);
 const L=P1.x+34,Rr=P1.x+pw-8,X=t=>L+(t-t0)/Math.max(1,t1-t0)*(Rr-L),top0=P1.y+28,top1=P1.y+ph*0.48,bot0=P1.y+ph*0.6,bot1=P1.y+ph-26,m=mk();
 ctx.fillStyle=HBG;for(const [a,b] of spans(s=>s[2]===true))ctx.fillRect(X(a),top0,X(b)-X(a),bot1-top0);
 const hl=m.run||m.ep;if(hl){ctx.strokeStyle=C.acc;ctx.lineWidth=2;ctx.strokeRect(X(hl[0]),top0-3,X(hl[1])-X(hl[0]),bot1-top0+6)}
 const yaws=S.filter(s=>s[1]).map(s=>s[3]),ref=yaws.length?yaws[yaws.length>>1]:R.frames[R.frames.length>>1][1];
 const vals=S.filter(s=>s[1]).map(s=>wr(s[3]-ref)).concat(R.frames.map(f=>wr(f[1]-ref)));let lo=Math.max(Math.min(-8,...vals),-90)-2,hi=Math.min(Math.max(8,...vals),90)+2;
 const Y=v=>top1-(Math.min(Math.max(v,lo),hi)-lo)/(hi-lo)*(top1-top0);ctx.font='11px system-ui';
 const step=hi-lo<60?10:20;for(let g=Math.ceil(lo/step)*step;g<=hi;g+=step){ctx.strokeStyle=C.line;ctx.lineWidth=1;ctx.beginPath();ctx.moveTo(L,Y(g));ctx.lineTo(Rr,Y(g));ctx.stroke();ctx.fillStyle=C.muted;ctx.fillText((g>0?'+':'')+g+'°',P1.x+2,Y(g)+4)}
 function line(pts,colf,w){for(let k=1;k<pts.length;k++){const a=pts[k-1],b=pts[k];if(!a||!b)continue;ctx.strokeStyle=colf(k);ctx.globalAlpha=a[2]>T?0.35:1;ctx.lineWidth=w;ctx.beginPath();ctx.moveTo(a[0],a[1]);ctx.lineTo(b[0],b[1]);ctx.stroke()}ctx.globalAlpha=1}
 line(S.map(s=>s[1]?[X(s[0]),Y(wr(s[3]-ref)),s[0]]:null),k=>S[k][2]?HC:S[k][2]===false?C.bad:C.muted,3.5);
 line(R.frames.map(f=>[X(f[0]),Y(wr(f[1]-ref)),f[0]]),()=>C.acc,2);
 ctx.font='12px system-ui';ctx.fillStyle=C.text;ctx.fillText('Target (purple = hidden) vs crosshair',L,P1.y+16);ctx.fillStyle=C.acc;ctx.fillText('(orange)',L+ctx.measureText('Target (purple = hidden) vs crosshair ').width,P1.y+16);
 const UM=6,YB=u=>bot1-Math.min(u,UM)/UM*(bot1-bot0);ctx.fillStyle=C.good+'2e';ctx.fillRect(L,YB(1),Rr-L,bot1-YB(1));
 ctx.font='11px system-ui';for(const u of [1,2,4,6]){ctx.strokeStyle=C.line;ctx.beginPath();ctx.moveTo(L,YB(u));ctx.lineTo(Rr,YB(u));ctx.stroke();ctx.fillStyle=C.muted;ctx.fillText(u+'x',P1.x+4,YB(u)+4)}
 line(S.map(s=>s[1]?[X(s[0]),YB(s[5]),s[0]]:null),k=>S[k][5]<=1?C.good:C.text,2);
 ctx.font='12px system-ui';ctx.fillStyle=C.text;ctx.fillText('Aim distance from target (green = on hitbox)',L,bot0-8);
 ctx.strokeStyle=C.text;ctx.lineWidth=2;ctx.beginPath();ctx.moveTo(X(T),top0-4);ctx.lineTo(X(T),bot1+4);ctx.stroke();
 ctx.fillStyle=C.muted;ctx.fillText('Time left to right. Gaps: target out of view',P1.x+10,P1.y+ph-8);ctx.restore()}
let TIPS=[];
function drawTime(C){const W=tc.clientWidth,H=112;TIPS=[];tc.width=W*devicePixelRatio;tc.height=H*devicePixelRatio;tc.style.height=H+'px';
 const c=tctx;c.setTransform(devicePixelRatio,0,0,devicePixelRatio,0,0);c.clearRect(0,0,W,H);
 const tx0=6,tx1=W-6,ty=20,X=t=>tx0+(Math.min(Math.max(t,t0),t1)-t0)/(t1-t0)*(tx1-tx0),m=mk();
 c.fillStyle=HC;for(const [a,b] of spans(s=>s[2]===true))c.fillRect(X(a),ty+6,X(b)-X(a),4);
 c.fillStyle=C.bad;for(const [a,b] of spans(s=>s[2]===false))c.fillRect(X(a),ty+6,X(b)-X(a),4);
 c.fillStyle=C.line;c.fillRect(tx0,ty-2,tx1-tx0,4);
 if(m.ep){c.fillStyle='rgba(150,115,215,0.7)';c.fillRect(X(m.ep[0]),ty-4,X(m.ep[1])-X(m.ep[0]),8)}
 if(m.run){c.fillStyle=C.acc;c.fillRect(X(m.run[0]),ty-6,X(m.run[1])-X(m.run[0]),12)}
 const hl=m.run||m.ep;c.font='11px system-ui';
 if(hl){const lab=(m.run?'Highlighted: longest unbroken tracking of the hidden target, ':'Highlighted: the hidden-target episode the check measured, ')+((hl[1]-hl[0])/1000).toFixed(1)+' s'+(m.src==='partial'?' (at least)':'');
  c.fillStyle=C.acc;c.fillText(lab,Math.max(tx0,Math.min(X(hl[0]),tx1-c.measureText(lab).width)),ty-9)}
 else{const [a,b]=focusRange();c.fillStyle=C.muted;c.fillRect(X(a),ty-1,X(b)-X(a),2)}
 const cx=ctxOk();let ly=ty+24;
 if(cx){const base=ty+36;c.fillStyle=C.line;c.fillRect(tx0,base,tx1-tx0,1);
  for(const e of cx.env||[])if(e[0]>=t0&&e[0]<=t1){c.fillStyle=C.muted+'99';c.fillRect(X(e[0])-0.5,base+1,1,6*e[1])}
  for(const q of cx.quiet||[]){c.fillStyle=C.muted;c.fillRect(X(q[0]),base+3,X(q[1])-X(q[0]),2);
   TIPS.push([X((q[0]+q[1])/2),base+4,'Target moving at running speed on the ground for '+((q[1]-q[0])/1000).toFixed(1)+' s with no footstep event recorded.\nActual audibility unknown (high frame rate, server settings or demo limits can explain it).'])}
  for(const s of cx.sounds||[])if(s[0]>=t0&&s[0]<=t1){const x=X(s[0]),lv=s[3]||0;c.fillStyle=lv>0?'#7fb2ff':C.muted;c.fillRect(x-1.5,base-Math.max(2,18*lv),3,Math.max(2,18*lv));
   TIPS.push([x,base-6,'Target sound: '+s[1]+' at '+(s[0]/1000).toFixed(2)+' s\nSource: recorded demo '+s[5]+', matched to the target\'s Steam ID\nDistance: '+(s[2]==null?'unknown':s[2]+' units')+'\nLevel: '+(s[3]==null?'unknown':Math.round(100*s[3])+'% (Q3-derived estimate, not measured)')+'\nDirection: '+side(s[4])+' (Q3-derived; stereo cannot tell front from back)'])}
  for(const e of cx.effects||[])if(e[0]>=t0&&e[0]<=t1){const x=X(e[0]);c.strokeStyle=e[2]?C.bad:C.muted;c.lineWidth=2;c.strokeRect(x-4,ty-14,8,8);
   TIPS.push([x,ty-10,(e[1].charAt(0).toUpperCase()+e[1].slice(1))+' at '+(e[0]/1000).toFixed(2)+' s\nSource: '+e[5]+'\nVisible to the player: '+(e[2]==null?'unknown':e[2]?'yes'+(e[3]!=null?' ('+Math.round(100*e[3])+'% of the trail)':''):'no')+' (reconstructed from the map)\nLimit: a visible effect does not show the exact position the player perceived'])}
  for(const x of ((cx.mates||{}).contacts||[])){if(x[1]<t0||x[0]>t1)continue;c.fillStyle=C.good;c.fillRect(X(x[0]),ty+12,Math.max(2,X(x[1])-X(x[0])),2);
   TIPS.push([X((x[0]+x[1])/2),ty+13,'Teammate '+x[2]+(x[3]?' ['+x[3]+']':'')+' had line of sight to the target\n'+(x[0]/1000).toFixed(2)+' to '+(x[1]/1000).toFixed(2)+' s'+(x[4]===false?', facing away':x[4]?', target in their view (approx.)':'')+'\nReconstructed from recorded positions and the map. Voice communication unknown.'])}
  ly=ty+50}
 const rows=[-1e9,-1e9,-1e9];for(const [t,lab,col] of markers()){let txt=lab,x;if(t<t0-1){txt='< '+lab+' at '+(t>=0?'+':'')+(t/1000).toFixed(1)+' s';x=tx0}else if(t>t1+1)continue;
  else{x=X(t);c.fillStyle=col;c.fillRect(x-1.5,ty-9,3,20)}const w=c.measureText(txt).width,xl=Math.min(Math.max(tx0,x-w/2),tx1-w);
  const r=xl>rows[0]+6?0:xl>rows[1]+6?1:xl>rows[2]+6?2:-1;if(r<0)continue;c.fillStyle=col;c.fillText(txt,xl,ly+r*13);rows[r]=xl+w}
 c.fillStyle=C.text;c.beginPath();c.arc(X(T),ty,6,0,7);c.fill()}
function side(b){return b==null?'unknown':b>0.35?'from the left':b<-0.35?'from the right':'centred (front or behind)'}
tc.addEventListener('mousemove',ev=>{const r=tc.getBoundingClientRect(),x=ev.clientX-r.left,y=ev.clientY-r.top,tip=document.getElementById('rpTip');
 let best=null,bd=9;for(const t of TIPS){const dd=Math.hypot(t[0]-x,(t[1]-y)*0.5);if(dd<bd){bd=dd;best=t}}
 if(!best){tip.style.display='none';return}tip.textContent=best[2];tip.style.display='block';
 const rp=document.getElementById('rp').getBoundingClientRect();tip.style.left=Math.min(rp.width-350,Math.max(4,ev.clientX-rp.left+12))+'px';tip.style.top=(ev.clientY-rp.top+14)+'px'});
tc.addEventListener('mouseleave',()=>{document.getElementById('rpTip').style.display='none'});
function posAt(t){const F=R.frames,Q=R.top.pos;let i=1;while(i<F.length&&F[i][0]<t)i++;
 const a=Q[Math.max(0,i-1)],b=Q[Math.min(F.length-1,i)];if(!a||!b){if(a||b)return a||b;let best=null;F.forEach((f,k)=>{if(Q[k]&&Math.abs(f[0]-t)<=250&&(!best||Math.abs(f[0]-t)<best[0]))best=[Math.abs(f[0]-t),Q[k]]});return best&&best[1]}
 const fa=F[Math.max(0,i-1)][0],fb=F[Math.min(F.length-1,i)][0];
 const s=fb>fa?Math.min(1,Math.max(0,(t-fa)/(fb-fa))):0;return a.map((v,k)=>v+(b[k]-v)*s)}
function edges(){const T0=R.top;if(T0._e)return T0._e;const E=T0.segs.map(g=>g.slice());for(const pg of T0.polys){const n=pg.length/2;for(let k=0;k<n;k++){const j=(k+1)%n;E.push([pg[2*k],pg[2*k+1],pg[2*j],pg[2*j+1]])}}return T0._e=E}
function losBlock(q){let best=null;const [sx,sy,tx,ty]=q;for(const e of edges()){const dx1=tx-sx,dy1=ty-sy,dx2=e[2]-e[0],dy2=e[3]-e[1],den=dx1*dy2-dy1*dx2;if(Math.abs(den)<1e-9)continue;
 const u=((e[0]-sx)*dy2-(e[1]-sy)*dx2)/den,v=((e[0]-sx)*dy1-(e[1]-sy)*dx1)/den;if(u>0&&u<1&&v>=0&&v<=1&&(!best||u<best[0]))best=[u,sx+dx1*u,sy+dy1*u,e]}return best}
function viewBox(aspect){const F=R.frames,Q=R.top.pos;let pts=Q.filter((q,k)=>q&&Math.abs(F[k][0]-T)<=300);if(!pts.length)pts=Q.filter(q=>q);
 const xs=pts.flatMap(q=>[q[0],q[2]]),ys=pts.flatMap(q=>[q[1],q[3]]);const cx=(Math.min(...xs)+Math.max(...xs))/2,cy=(Math.min(...ys)+Math.max(...ys))/2;
 let w=Math.max(800,Math.max(Math.max(...xs)-Math.min(...xs),(Math.max(...ys)-Math.min(...ys))*aspect)+640);const h=w/aspect;return [cx-w/2,cy-h/2,cx+w/2,cy+h/2]}
let mapDetail=true,allLevels=false,fullLegend=false;
function polyPath(pg,X,Y){ctx.beginPath();for(let k=0;k<pg.length;k+=2){const x=X(pg[k]),y=Y(pg[k+1]);k?ctx.lineTo(x,y):ctx.moveTo(x,y)}ctx.closePath()}
function drawLayers(L,X,Y,C,z){const feet=z-50;
 if(allLevels)for(const f of L.floors||[]){if(f[1]!=='below')continue;polyPath(f[2],X,Y);ctx.fillStyle='rgba(120,130,150,0.10)';ctx.fill()}
 for(const f of L.floors||[]){if(f[1]!=='in')continue;const r=Math.max(-1,Math.min(1,(f[0]-feet)/256)),l=Math.round(46+r*22);
  polyPath(f[2],X,Y);ctx.fillStyle='hsla(210,18%,'+l+'%,0.55)';ctx.fill()}
 if(allLevels){ctx.setLineDash([3,4]);ctx.strokeStyle='rgba(200,200,220,0.35)';ctx.lineWidth=1;
 for(const f of L.floors||[]){if(f[1]!=='above')continue;polyPath(f[2],X,Y);ctx.stroke()}ctx.setLineDash([])}}
function drawLayersTop(L,X,Y,C){
 for(const s of L.see||[]){polyPath(s[1],X,Y);ctx.fillStyle='rgba(90,200,255,0.18)';ctx.fill();ctx.setLineDash(s[0]==='certain'?[]:[5,3]);
  ctx.strokeStyle='rgba(90,200,255,0.95)';ctx.lineWidth=2;ctx.stroke();ctx.setLineDash([])}
 ctx.setLineDash([2,3]);ctx.strokeStyle='rgba(220,220,220,0.45)';ctx.lineWidth=1;for(const c of L.clip||[]){polyPath(c,X,Y);ctx.stroke()}ctx.setLineDash([]);
 ctx.font='bold 10px system-ui';for(const p of L.pads||[]){const x=X((p[1]+p[3])/2),y=Y((p[2]+p[4])/2);ctx.strokeStyle=p[0]==='teleporter'?'#c58cff':'#7dd88a';ctx.lineWidth=2;
  ctx.strokeRect(X(p[1]),Y(p[4]),Math.max(4,X(p[3])-X(p[1])),Math.max(4,Y(p[2])-Y(p[4])));ctx.fillStyle=ctx.strokeStyle;ctx.fillText(p[0]==='teleporter'?'tele':'pad',x-8,y+3)}}
function drawKey(P0,pw,ph,C){const items=[['hsla(210,18%,60%,0.9)','floor'],['rgba(90,200,255,0.95)','see-through'],
  ['rgba(220,220,220,0.6)','clip'],['#7dd88a','pad'],['#c58cff','tele']];let x=P0.x+8;const y=P0.y+ph-27;ctx.font='10px system-ui';
 ctx.fillStyle='rgba(15,17,21,0.7)';ctx.fillRect(P0.x+4,y-10,Math.min(pw-130,300),14);
 for(const [c,t] of items){ctx.fillStyle=c;ctx.fillRect(x,y-7,8,8);ctx.fillStyle=C.muted;ctx.fillText(t,x+11,y);x+=ctx.measureText(t).width+22}}
function drawLegend(P0,ph,C){const items=[['hsla(210,18%,60%,0.9)','floor at the players\' level (lighter = higher)'],['rgba(200,200,220,0.6)','floor above both, outline (Levels: all)'],
  ['rgba(90,200,255,0.95)','see-through (dashed: by name only)'],['rgba(220,220,220,0.6)','collision only, does not block sight'],['#7dd88a','jump pad'],['#c58cff','teleporter']];
 const x=P0.x+8,y0=P0.y+ph-26-items.length*13;ctx.fillStyle='rgba(15,17,21,0.78)';ctx.fillRect(x-4,y0-11,206,items.length*13+6);ctx.font='10px system-ui';
 items.forEach(([c,t],k)=>{ctx.fillStyle=c;ctx.fillRect(x,y0+k*13-7,9,8);ctx.fillStyle=C.text;ctx.fillText(t,x+14,y0+k*13)})}
function drawTop(P0,pw,ph,C,tg){const T0=R.top,hdr=44,[x0,y0,x1,y1]=viewBox(pw/(ph-hdr)),sc=pw/(x1-x0);
 const X=x=>P0.x+(x-x0)*sc,Y=y=>P0.y+hdr+(y1-y)*sc,L=mapDetail&&curW&&curW.map?curW.map:null;
 ctx.save();ctx.beginPath();ctx.rect(P0.x,P0.y,pw,ph);ctx.clip();ctx.fillStyle=C.panel;ctx.fillRect(P0.x,P0.y,pw,ph);
 if(L)drawLayers(L,X,Y,C,T0.z);
 ctx.fillStyle=C.muted+'66';for(const pg of T0.polys){ctx.beginPath();for(let k=0;k<pg.length;k+=2){const x=X(pg[k]),y=Y(pg[k+1]);k?ctx.lineTo(x,y):ctx.moveTo(x,y)}ctx.closePath();ctx.fill()}
 ctx.strokeStyle=C.muted;ctx.lineWidth=1.5;for(const g of T0.segs){ctx.beginPath();ctx.moveTo(X(g[0]),Y(g[1]));ctx.lineTo(X(g[2]),Y(g[3]));ctx.stroke()}
 if(L)drawLayersTop(L,X,Y,C);
 ctx.globalAlpha=.4;for(const [k,col] of [[0,C.acc],[2,HC]]){ctx.strokeStyle=col;ctx.beginPath();let first=true;
  R.frames.forEach((f,i)=>{if(f[0]>T)return;const q=T0.pos[i];if(!q)return;const x=X(q[k]),y=Y(q[k+1]);first?ctx.moveTo(x,y):ctx.lineTo(x,y);first=false});ctx.stroke()}
 ctx.globalAlpha=1;const cx=ctxOk();
 for(const e of (cx&&cx.effects)||[]){if(e[1]==='rail trail'&&e[4]&&T-e[0]>=-150&&T-e[0]<=900){ctx.setLineDash(e[2]?[]:[5,5]);ctx.strokeStyle=e[2]?'#ff7864':C.muted;ctx.lineWidth=e[2]?3:1.5;
  ctx.beginPath();ctx.moveTo(X(e[4][0]),Y(e[4][1]));ctx.lineTo(X(e[4][2]),Y(e[4][3]));ctx.stroke();ctx.setLineDash([])}
  else if(e[1].startsWith('explosion')&&e[2]&&T-e[0]>=-150&&T-e[0]<=600){ctx.strokeStyle='#ff9650';ctx.lineWidth=3;ctx.beginPath();ctx.arc(X(e[4][0]),Y(e[4][1]),7,0,7);ctx.stroke()}}
 const q=posAt(T);let note='';
 if(q){const st=at(T),hid=tg&&tg.hid;const sx=X(q[0]),sy=Y(q[1]),tx=X(q[2]),ty=Y(q[3]);
  const len=Math.hypot(tx-sx,ty-sy)+40,a=st.yaw*Math.PI/180;ctx.strokeStyle=C.acc;ctx.lineWidth=1.5;ctx.beginPath();ctx.moveTo(sx,sy);ctx.lineTo(sx+Math.cos(a)*len,sy-Math.sin(a)*len);ctx.stroke();
  ctx.setLineDash(hid||!tg?[6,5]:[]);ctx.strokeStyle=hid?C.bad:tg?C.good:C.muted;ctx.lineWidth=2.5;ctx.beginPath();ctx.moveTo(sx,sy);ctx.lineTo(tx,ty);ctx.stroke();ctx.setLineDash([]);
  if(hid){const b=losBlock(q);if(b){const e=b[3];ctx.strokeStyle=C.text;ctx.lineWidth=4;ctx.beginPath();ctx.moveTo(X(e[0]),Y(e[1]));ctx.lineTo(X(e[2]),Y(e[3]));ctx.stroke();
    const bx=X(b[1]),by=Y(b[2]);ctx.strokeStyle=C.bad;ctx.lineWidth=3.5;ctx.beginPath();ctx.moveTo(bx-7,by-7);ctx.lineTo(bx+7,by+7);ctx.moveTo(bx-7,by+7);ctx.lineTo(bx+7,by-7);ctx.stroke();note='X: first wall blocking the view (at eye height)'}
   else note='View blocked above or below eye height (floor, ceiling or ledge)'}
  ctx.lineWidth=2;ctx.strokeStyle=C.text;ctx.fillStyle=C.acc;ctx.beginPath();ctx.arc(sx,sy,8,0,7);ctx.fill();ctx.stroke();ctx.fillStyle=hid?HC:C.bad;ctx.beginPath();ctx.arc(tx,ty,8,0,7);ctx.fill();ctx.stroke();
  ctx.font='bold 11px system-ui';const lab=(x,y,t,col)=>{const w=ctx.measureText(t).width;ctx.fillStyle=col;ctx.fillText(t,x+11+w<P0.x+pw-4?x+11:x-11-w,y)};
  lab(sx,sy-6,'shooter',C.acc);lab(tx,ty-6,'target'+(hid?' (hidden)':''),hid?HC:C.bad);
  if(q.length>4&&Math.abs(q[4])>64)lab(tx,ty+9,Math.abs(Math.round(q[4]))+' units '+(q[4]<0?'below':'above'),HC)}
 // inset: whole stored area with the zoom window
 const [bx0,by0,bx1,by1]=T0.box,iw=Math.min(110,pw*0.3),ih=Math.max(40,Math.min(100,iw*(by1-by0)/Math.max(1,bx1-bx0))),isc=Math.min(iw/(bx1-bx0),ih/(by1-by0)),ix=P0.x+pw-iw-6,iy=P0.y+ph-ih-26;
 ctx.fillStyle=css('--bg');ctx.fillRect(ix-3,iy-3,iw+6,ih+6);const IX=x=>ix+(x-bx0)*isc,IY=y=>iy+(by1-y)*isc;
 ctx.fillStyle=C.muted+'55';for(const pg of T0.polys){ctx.beginPath();for(let k=0;k<pg.length;k+=2){const x=IX(pg[k]),y=IY(pg[k+1]);k?ctx.lineTo(x,y):ctx.moveTo(x,y)}ctx.closePath();ctx.fill()}
 ctx.strokeStyle=C.text;ctx.lineWidth=1;ctx.strokeRect(Math.max(ix,IX(x0)),Math.max(iy,IY(y1)),Math.min(ix+iw,IX(x1))-Math.max(ix,IX(x0)),Math.min(iy+ih,IY(y0))-Math.max(iy,IY(y1)));
 if(q){ctx.fillStyle=C.acc;ctx.beginPath();ctx.arc(IX(q[0]),IY(q[1]),2.5,0,7);ctx.fill();ctx.fillStyle=HC;ctx.beginPath();ctx.arc(IX(q[2]),IY(q[3]),2.5,0,7);ctx.fill()}
 const inf=T0.info||{};ctx.fillStyle=C.panel;ctx.fillRect(P0.x,P0.y,pw,hdr);ctx.fillStyle=C.text;ctx.font='bold 13px system-ui';
 ctx.fillText((inf.map||'Map')+(inf.level?' · '+inf.level:''),P0.x+10,P0.y+17);ctx.fillStyle=C.muted;ctx.font='11px system-ui';
 ctx.fillText([inf.you?'shooter at '+inf.you:'',inf.them?'target at '+inf.them:''].filter(Boolean).join(' · ')||'Map from above, zoomed on the two players',P0.x+10,P0.y+34);
 if(L){if(fullLegend)drawLegend(P0,ph,C);else drawKey(P0,pw,ph,C)}
 ctx.fillStyle=C.panel;ctx.fillRect(P0.x,P0.y+ph-20,pw,20);ctx.fillStyle=note?C.text:C.muted;ctx.fillText(note||(L?'Reconstruction from map geometry, not the player\'s screen; dashed red = view blocked':'Map from above at eye height; dashed red = view blocked'),P0.x+10,P0.y+ph-6);ctx.restore()}
function tick(ts){if(!playing){last=null;return}if(last!==null){T+=(ts-last)*rate;const end=stopAt!=null?stopAt:t1;if(T>=end){T=end;playing=false;stopAt=null;document.getElementById('rpPlay').textContent='Play'}}
 last=ts;draw();if(playing)requestAnimationFrame(tick)}
function load(k){R=RP[k];meta=RPM[k]||{};curW=(typeof RPW!=='undefined'&&RPW[k])||null;S=series();t0=R.frames[0][0];t1=R.frames[R.frames.length-1][0];T=Math.max(t0,-600);stopAt=null;
 const x=tgtOf(at(0));const hp=x?Math.max(x.hp,x.hy):2;VA=Math.min(45,Math.max(6,hp*4));VB=Math.min(30,Math.max(2,hp*2.2));
 if(R.wire)VA=Math.max(VA,24);   // wider view when walls are drawn, so the layout around the target is visible
 document.getElementById('rpTitle').textContent=(meta.title||'Aim replay');document.getElementById('rpIds').textContent=meta.ids||'';document.getElementById('rpSub').textContent=meta.sub||'';
 const nt=document.getElementById('rpNotes');nt.innerHTML='';(meta.notes||[]).forEach(s=>{const d=document.createElement('div');d.textContent=s;nt.appendChild(d)});
 playing=false;document.getElementById('rpPlay').textContent='Play';draw()}
document.getElementById('rpLevels').onclick=e=>{allLevels=!allLevels;e.target.textContent=allLevels?'Levels: all':'Levels: players\' only';draw()};
document.getElementById('rpLegend').onclick=()=>{fullLegend=!fullLegend;draw()};
document.getElementById('rpMapMode').onclick=e=>{mapDetail=!mapDetail;e.target.textContent=mapDetail?'Map: detailed':'Map: outlines';draw()};
document.getElementById('rpPlay').onclick=()=>{if(T>=t1)T=t0;stopAt=null;playing=!playing;document.getElementById('rpPlay').textContent=playing?'Pause':'Play';if(playing)requestAnimationFrame(tick)};
document.getElementById('rpFocus').onclick=()=>{const [a,b]=focusRange();T=a;stopAt=b;rate=0.25;document.querySelectorAll('.rp [data-r]').forEach(x=>x.classList.toggle('on',x.dataset.r==='0.25'));
 playing=true;document.getElementById('rpPlay').textContent='Pause';requestAnimationFrame(tick)};
document.getElementById('rpRestart').onclick=()=>{T=t0;draw()};
document.querySelectorAll('.rp [data-r]').forEach(b=>b.onclick=()=>{rate=+b.dataset.r;document.querySelectorAll('.rp [data-r]').forEach(x=>x.classList.toggle('on',x===b))});
document.getElementById('rpSlider').oninput=e=>{T=t0+(t1-t0)*e.target.value/1000;draw()};
document.querySelectorAll('.rpl').forEach(a=>a.onclick=()=>{load(a.dataset.k);document.getElementById('rp').scrollIntoView({behavior:'smooth',block:'start'})});
window.addEventListener('resize',()=>R&&draw());
(function(){const m=/[#&]rpl=([^&]+)/.exec(location.hash),k=m&&decodeURIComponent(m[1]);
if(k&&RP[k]){load(k);setTimeout(()=>document.getElementById('rp').scrollIntoView({block:'start'}),50)}else load(RPO[0])})();
})();
"""
