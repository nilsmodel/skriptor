/* Skriptor site: optional motion and a copy button (see site.css); loads nothing. */
(()=>{
const d=document,M=Math,mm=q=>matchMedia(q),$=s=>d.querySelector(s),$$=s=>[...d.querySelectorAll(s)],h1=$('#hero h1');
if(!(window.IntersectionObserver&&window.ResizeObserver))return;
// a morph only from top to top, not back or forward: else the pages are out of register
for(const n of'pageswap pagereveal'.split(' '))addEventListener(n,({viewTransition:v,activation:a})=>v&&(scrollY||a?.navigationType=='traverse')&&(v.ready.catch(()=>0),v.skipTransition()));
const OUT='cubic-bezier(.16,1,.3,1)',still=mm('(prefers-reduced-motion: reduce)'),vt=d.activeViewTransition,cbs=new Map(),
 el=(tag,c,p)=>Object.assign(d.createElement(tag),{className:c},p),bb=e=>e.getBoundingClientRect(),
 at=(e,x,y,w,h)=>(Object.assign(e.style,{left:x+'px',top:y+'px',width:w+'px',height:h+'px'}),e),
 now=()=>d.timeline.currentTime,rf=f=>requestAnimationFrame(f),G=(v,w)=>M.exp(-((v/w)**2)),
 fin=e=>e.getAnimations({subtree:1}).map(a=>a.timeline==d.timeline&&a.finish()),
 // once in view, in reading order (i: the place in the batch)
 io=new IntersectionObserver(es=>{let i=0;for(const e of es.filter(e=>e.isIntersecting).sort((a,b)=>a.boundingClientRect.top-b.boundingClientRect.top))io.unobserve(e.target),cbs.get(e.target)(i++)},{rootMargin:'0px 0px -8% 0px'}),
 once=(t,f)=>(cbs.set(t,f),io.observe(t)),
 ro=new ResizeObserver(()=>first?first=0:redo()),
 pre=$('pre[data-copy]'),L=el('div','ap',{ariaHidden:'true'});
let raf,tm,first=1,spec,ty,done,hand=()=>{};

// 1. The alignment pass: the h1's words, measured in place, marked on a layer. The box grows
// into the first word and hops to the last within 1.65 s; returns when it gets there.
const align=play=>{
 const f=parseFloat(getComputedStyle(h1).fontSize),o=bb(L),r=bb(h1),tw=d.createTreeWalker(h1,4),g=d.createRange(),ws=[],ts=[],ks=[];
 let t=0,s=0,v;
 L.textContent='';
 play&&=!still.matches&&r.top<innerHeight&&r.bottom>0;
 for(let n;n=tw.nextNode();)for(const m of n.data.matchAll(/\S+/g)){
  g.setStart(n,m.index);g.setEnd(n,m.index+m[0].length);
  // a box per line: a word broken at its soft hyphen has two
  const qs=[];
  for(const q of g.getClientRects()){const z=qs.at(-1);if(z&&M.abs(z.top-q.top)<1)z.width=q.right-z.left;else if(q.width>1)qs.push(q)}
  for(const q of qs)ws.push([q,v=m[0].length/qs.length]),s+=60+22*v;
 }
 for(const[q,n]of ws){
  const x=q.left-o.left,y=q.bottom-o.top-.05*f;
  if(play)ts.push(t+=(60+22*n)*M.min(1,1650/s)),ks.push([x-.06*f,y,(q.width+.12*f)/100]);
  // corners between the descenders and the next line's ascenders
  for(const[c,cx]of[['ap-c',x-.03*f],['ap-c ap-r',x+q.width-.11*f]]){
   const e=at(L.appendChild(el('i',c)),cx,y-.021*f);
   play&&e.animate([{transform:'scale(0)'},{}],{duration:420,delay:t,easing:OUT,fill:'backwards'});
  }
 }
 if(!t)return 0;
 // [box, shown, offset, cut]: a hop to the next line is a cut, not a sweep back
 const D=t+300,K=[[ks[0],0,0],...ks.map((k,i)=>[k,1,ts[i]/D,M.abs(ks[i+1]?.[1]-k[1])>1]),[ks.at(-1),0,1]];
 for(const[c,dy]of[['ap-box',1.04*f],['ap-rule',1]]){
  const tf=([x,y,w],v=w)=>`translateY(-${dy}px) translate(${x}px,${y}px) scaleX(${v})`;
  L.prepend(el('i',c));
  L.firstChild.animate(K.map(([k,opacity,offset,j],i)=>({transform:tf(k,i&&k[2]),opacity,offset,easing:j?'steps(1)':OUT})),D);
 }
 return t;
};
const redo=()=>{cancelAnimationFrame(raf);raf=rf(()=>(done&&align(),spec?.(),ty?.()))};
if(h1){
 h1.after(L);ro.observe(h1);ro.observe(L);
 void h1.offsetWidth; // lay out, so the fonts load
 Promise.race([d.fonts.ready.then(()=>1),new Promise(ok=>setTimeout(ok,900,0))]).then(won=>{
  const go=()=>(done=1,hand(align(won)));
  // after a morph, the pass follows it; still, the corners come at once
  vt?vt.finished.then(go):setTimeout(go,won&&!still.matches?M.max(250,700-performance.now()):0);
 });
 d.fonts.onloadingdone=redo;
}

// 2. Below the fold: rise once, in time, when in view.
if(!still.matches)for(const e of $$('[data-rv], [data-rv-list] > *'))bb(e).top>innerHeight&&(e.classList.add('rv'),once(e,i=>(e.style.setProperty('--i',M.min(i,3)),e.classList.add('in'))));

// 3. Copy the commands, not their comments (zsh may run those); labels in the page's language.
const cb=navigator.clipboard;
if(pre&&cb){
 const l=pre.dataset,b=el('button','copy',{type:'button',textContent:l.copy}),st=el('span','visually-hidden',{role:'status'}),
  say=s=>{b.textContent=st.textContent=s;clearTimeout(tm);tm=setTimeout(()=>{b.textContent=l.copy;st.textContent=''},2400)};
 b.onclick=()=>cb.writeText(pre.textContent.replace(/ *#.*$/gm, '')).then(()=>say(l.copied),()=>say(l.copyFailed));
 pre.before(b);pre.after(st);
}

// 4. The voice lane, drawn from a fixed model of the four stamps (S: from, to, ink, syllables):
// the excerpt at 1:4 from the hand-off, each line on its stamp; then the pointer scrubs it.
const fig=$('.sample'),lns=$$('.ln'),ph=$('.playhead');
if(fig&&lns[0]){
 const cv=el('canvas','spec',{ariaHidden:'true'}),x=cv.getContext('2d'),S=[[1,2.6,2,5],[3,5,2,5],[6,7.4,1,4],[8,9.6,1,4]],
  sp=t=>S.find(s=>t>=s[0]&&t<s[1]),E=new Float32Array(999),hg=fig.parentNode.classList,
  // the clocks of the lane, the frame and the lines (site.css), as they stand
  A=()=>[cv,fig,...lns].map(e=>e.getAnimations()[0]);
 fig.before(cv);
 let W,H,C,R,ox,oy,ink,t0=vt?-1/0:1/0,P=-1,col,lt,loop;
 const size=()=>{
  const dp=M.min(devicePixelRatio,2),cs=getComputedStyle(fig);
  cv.width=(W=cv.clientWidth)*dp;cv.height=(H=cv.clientHeight)*dp;x.scale(dp,dp);
  // whole pixels, so the 1 px head is sharp
  C=W/10|0;R=H/10|0;ox=(W-C*10>>1)+5;oy=H/2+R*5-5;
  ink=['ink','s1','s0'].map(v=>cs.getPropertyValue('--'+v));
 },
 // the excerpt's second, at a quarter of its speed from the hand-off (t0 -1/0: no run)
 sec=()=>still.matches?99:(now()-t0)/250,head=T=>T>=0&&T<10?T:P,
 draw=T=>{
  const Q=[0,0,0].map(()=>new Path2D()),hd=head(T);
  x.clearRect(0,0,W,H);
  for(let i=0;i<C*R;i++){
   // syllable x gliding band x harmonic; onsets are wideband; fresh ink is larger
   const c=i/R|0,j=i%R,t=(c+.5)*10/C,y=(j+.5)/R,[p,q,s,n]=sp(t)||[0,1,0,0],u=(t-p)/(q-p),w=u*n%1,
    b=.16+.07*M.sin(t*4.7+3-s)+.08*M.sin(M.PI*w),
    e=n&&(t>T?0:T-t<.5?1.5-T+t:1)*(.3+.7*M.sin(M.PI*w)**2)*M.sin(M.PI*u)**.4*(1+.8*E[c]),
    v=M.min(1,e*(w<.1?.6:(.6+.4*M.cos(j*(3.1-s/2)))*(G(y-b,.17)+.75*G(y-2.4*b,.12)))),
    k=v>.06?s:0,r=k?1+3.6*v:.9,X=ox+c*10,Y=oy-j*10;
   Q[k].moveTo(X+r,Y);Q[k].arc(X,Y,r,0,7);
  }
  Q.map((p,k)=>(x.globalAlpha=k?1:.2,x.fillStyle=ink[k],x.fill(p)));
  if(hd>=0){const c=hd*C/10|0;x.fillStyle=ink[sp((c+.5)*10/C)?.[2]||2];x.fillRect(ox+c*10,0,1,H)}
 },
 // a frame only when the head reaches a new column, or while the voice fades
 tick=ts=>{
  const T=sec(),h=head(T),k=h<0?-1:h*C/10|0;
  let m=0;
  for(let c=0;c<C;c++)m=M.max(m,E[c]*=.9**((ts-lt)/16.7));
  lt=ts;
  if(k!=col||m>.01)draw(T),col=k;
  loop=(T<10.2||m>.01)&&rf(tick);
 },
 // no frames for a lane not shown, nor before the run
 wake=()=>loop||=C&&t0<1/0&&(lt=performance.now(),rf(tick)),
 // one head at a time: the ruler's waits for the run, then for the hero at rest
 rest=r=>(r=bb($('#hero')),onscroll=ph?.offsetWidth&&r.top<0&&r.bottom<innerHeight?rest:hg.remove('playing')),
 go=h=>{still.matches?t0=-1/0:(t0=h,A().map(a=>a&&(a.startTime=h-2350)));h-=now();setTimeout(wake,h);setTimeout(rest,h+2550)};
 size();draw(sec());
 still.matches||vt||hg.add('playing');
 // a lane shown again at a new width stands, once handed off
 spec=()=>(size(),draw(sec()),t0<now()&&(fin(cv),wake()));
 ro.observe(cv);
 mm('(prefers-color-scheme: dark)').onchange=redo;
 // lines below the fold: the run waits for the first to come into view, not the last
 hand=a=>vt||(a=a?M.min(now()+a,2450):2350,bb(lns[0]).top<innerHeight||still.matches?go(a):(A().map(a=>a?.pause()),once(lns[0],()=>go(M.max(now()+600,a)))));
 h1||hand(0);
 if(mm('(hover: hover)').matches){
  const mark=()=>lns.map((l,i)=>l.classList.toggle('on',P>=S[i][0]&&!(P>=S[i+1]?.[0])));
  cv.onpointermove=e=>{
   if(still.matches||sec()<10.2)return;
   P=M.min(9.99,M.max(0,(e.clientX-bb(cv).left-ox+5)/C));
   for(let c=0;c<C;c++)E[c]=M.max(E[c],G(c-P*C/10,1.5));
   mark();wake();
  };
  cv.onpointerleave=()=>{P=-1;mark();wake()};
 }
}

// 5. Typing: slab-coloured covers step off once in view; the text stays whole underneath.
if(pre&&!still.matches&&!vt&&bb(pre).top>innerHeight){
 const T=pre.appendChild(el('span','ty',{ariaHidden:'true'})),o=bb(T),g=d.createRange(),all=[],w=pre.clientWidth,
  cover=r=>at(T.appendChild(el('i','')),r.left-o.left,r.top-o.top-1,o.right-r.left,r.height+2);
 let t=450;
 for(const l of pre.querySelectorAll('.cl')){
  const n=l.firstChild,m=n.data.match(/\S.*?(?=\s*$)/),N=m[0].length;
  g.setStart(n,m.index);g.setEnd(n,m.index+N);
  const q=bb(g);
  all.push(cover(q).animate({transform:['none',`translateX(${q.width}px)`]},{duration:N*25,delay:t,easing:`steps(${N})`,fill:'both'}));
  t+=N*25;
  // then its comment, where it has lines of its own (under 30rem)
  for(const r of l.lastChild.getClientRects())all.push(cover(r).animate({opacity:[1,0]},{duration:120,delay:t,easing:OUT,fill:'both'}));
 }
 for(const a of all)a.pause();
 // stale at a new width
 ty=()=>pre.clientWidth!=w&&T.remove();
 once(pre,()=>{for(const a of all)a.play();T.animate({opacity:[1,0]},{duration:120,delay:t,easing:OUT,fill:'forwards'}).finished.then(()=>T.remove())});
}

still.onchange=()=>{fin(d);for(const e of $$('.rv'))e.classList.add('in');spec?.()};
// arrived by a morph: the page stands at once
if(vt)fin($('header')),fin($('#hero'));
})();
