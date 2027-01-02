(() => {
  const page = document.documentElement;
  const main = document.querySelector('#main');
  const opening = document.querySelector('#top');
  const pages = ['#gap','#growth','#demo','#channels','#start'].map(s=>document.querySelector(s));
  const voice = document.querySelector('#voice');
  const dialog = document.querySelector('#voice-dialog');
  const play = document.querySelector('.voice-play');
  const dock = voice.parentElement;
  play.addEventListener('click',()=>{
    if(!enabled) return;
    dialog.querySelector('.voice-dialog-media').append(voice);
    dialog.showModal();
    voice.play().catch(()=>{});
  });
  dialog.querySelector('button').addEventListener('click',()=>dialog.close());
  dialog.addEventListener('close',()=>{voice.pause();dock.append(voice);if(enabled)play.focus({preventScroll:true});});
  const media = opening.querySelector('.opening-native');
  const poster = opening.querySelector('.opening-poster');
  const source = poster.querySelector('source');
  const posterImg = poster.querySelector('img');
  const phone = matchMedia('(max-width: 700px)');
  const cached = new Map();
  const painted = new Map();
  let activeClip=null, advanceTimer=0, deferredWarm=0;
  const nav = document.querySelector('.chapter-nav');
  const name = document.querySelector('#chapter-name');
  const next = nav.querySelector('.chapter-next');
  const prev = nav.querySelector('.chapter-prev');
  const motion = matchMedia('(prefers-reduced-motion: reduce)');
  const clamp = n => Math.min(1,Math.max(0,n));
  const between = (p,a,b) => {const t=clamp((p-a)/(b-a));return t*t*(3-2*t);};
  const beats = [
    {view:opening, label:'Творческая студия',time:0,id:'top'},
    {view:opening, label:'Пятница · 16:30',time:.46,id:'friday'},
    {view:opening, label:'Как рождается кампания',time:.94,id:'campaign'},
    {view:pages[0],label:'Расписание и клиенты',time:.94,id:'gap',light:true},
    {view:pages[1],label:'Команда маркетинга',time:.94,id:'growth'},
    {view:pages[2],label:'Запись голосом',time:.94,id:'demo',light:true},
    {view:pages[3],label:'Контент, поиск и почта',time:.94,id:'channels'},
    {view:pages[4],label:'Подключение',time:.94,id:'start',light:true}
  ];
  const scenes=[opening,...pages];
  let index=0, frame=0, enabled=false, lastP=-1;
  let wheelLock=false,wheelLast=0,wheelTotal=0,wheelDir=0, touch=null;
  const hrefIndex = () => beats.findIndex(s=>s.id===location.hash.slice(1));
  const blocked = el => el instanceof Element && el.closest('video, input, textarea, select, [contenteditable]');
  const interactive = el => el instanceof Element && el.closest('a,button');
  function setPoster(n){
    const i=Math.min(2,n), m='/static/promo-story-v1/assets/beat-m-'+i+'.webp', d='/static/promo-story-v1/assets/beat-d-'+i+'.webp';
    if(source.getAttribute('srcset')!==m)source.srcset=m;
    if(posterImg.getAttribute('src')!==d)posterImg.src=d;
  }
  function codecKey(from,to){return (phone.matches?'m':'d')+'-'+from+to;}
  function acquire(from,to){
    const key=codecKey(from,to);
    if(cached.has(key))return cached.get(key);
    const clip=document.createElement('video');
    clip.className='opening-beat';
    clip.playsInline=true;
    clip.muted=true;
    clip.defaultMuted=true;
    clip.setAttribute('muted','');
    clip.preload='auto';
    clip.src='/static/promo-story-v1/assets/beat-'+key+'.mp4';
    media.append(clip);
    cached.set(key,clip);
    return clip;
  }
  function warm(n) {
    if(!enabled||n>2||navigator.connection?.saveData)return;
    const adjacent=n<2?n+1:1;
    const nextPoster=new Image();
    nextPoster.src='/static/promo-story-v1/assets/beat-'+(phone.matches?'m':'d')+'-'+adjacent+'.webp';
    acquire(n,adjacent);
    if(n===1)acquire(1,0);
    if(n===1){
      const other=new Image();other.src='/static/promo-story-v1/assets/beat-'+(phone.matches?'m':'d')+'-0.webp';
    }
    for(const [key,clip] of cached) {
      if(clip===activeClip||key===codecKey(n,adjacent)||key===codecKey(n,n-1))continue;
      clip.removeAttribute('src');clip.load();clip.remove();cached.delete(key);
    }
  }
  function scheduleWarm(n){
    clearTimeout(deferredWarm);
    deferredWarm=setTimeout(()=>warm(n),n===0?90:28);
  }
  function stopClip(){
    clearTimeout(advanceTimer);
    if(activeClip)activeClip.pause();
    for(const clip of media.querySelectorAll('.opening-playing')){
      clip.pause();clip.classList.remove('opening-playing');
    }
    activeClip=null;
  }
  function paint(p) {
    if (Math.abs(lastP-p)<.0002) return;
    lastP=p;
    const vars={
      p,out:between(p,.12,.34),board:between(p,.23,.43),unfold:between(p,.47,.77),
      shade:between(p,.50,.78),surge:between(p,.52,.70)*(1-.86*between(p,.76,.98)),
      text:between(p,.66,.85),one:between(p,.54,.72),two:between(p,.62,.80),three:between(p,.70,.87),
      pause:between(p,.23,.40)*(1-between(p,.46,.64))
    };
    Object.entries(vars).forEach(([key,v])=>{const value=v.toFixed(4);if(painted.get(key)!==value){opening.style.setProperty('--shot-'+key,value);painted.set(key,value);}});
    opening.dataset.shot=p<.32?'studio':p<.59?'slot':'campaign';
  }
  function updateNav(n) {
    page.dataset.chapter=beats[n].id;
    nav.classList.toggle('chapter-last',n===beats.length-1);
    page.classList.toggle('chapter-light',!!beats[n].light);
    nav.style.setProperty('--place', (n+1)/beats.length);
    name.textContent=beats[n].label;
    prev.setAttribute('aria-disabled',String(n===0));
    next.setAttribute('aria-disabled',String(n===beats.length-1));
    next.firstChild.nodeValue=n===beats.length-1?'Финал ':'Дальше ';
  }
  function reveal(view) {
    scenes.forEach(el=>{
      el.classList.toggle('scene-current',el===view);
      el.classList.remove('scene-transitioning','scene-above');
      el.style.removeProperty('--veil');
      el.style.removeProperty('--lift');
      el.style.removeProperty('--zoom');
      el.inert=el!==view;
    });
  }
  function focusScene(view) {
    const heading=view.querySelector('h1,h2');
    if(heading){heading.tabIndex=-1;heading.focus({preventScroll:true});}
  }
  function go(target,{focus=false,instant=false,save=true}={}){
    if(!enabled||frame||target<0||target>=beats.length||target===index)return false;
    const old=beats[index], now=beats[target], dir=target>index?1:-1;
    const different=old.view!==now.view;
    if(old.view===pages[2]&&different)voice.pause();
    const finalized=()=>{
      frame=0; index=target; reveal(now.view); paint(now.time); updateNav(target);
      setPoster(target);
      stopClip();scheduleWarm(target);
      if(save&&location.hash!==('#'+now.id)){
        history.replaceState(null,'',location.pathname+location.search+(target?'#'+now.id:''));
      }
      if(focus)focusScene(now.view);
    };
    if(instant){finalized();return true;}
    if(different){
      now.view.scrollTop=0;
      now.view.classList.add('scene-transitioning','scene-above');
      now.view.style.setProperty('--veil','0');
      now.view.style.setProperty('--lift',16*dir+'px');
    }
    const start=performance.now();
    const duration=!different?(target===2||index===2?1960:1780):(old.view===opening||now.view===opening?1450:1230);
    page.dataset.playing='yes';
    const native=!different&&index<=2&&Math.abs(target-index)===1 ? acquire(index,target):null;
    let useFilm=false, filmRejected=false;
    const readyBy=start+320;
    if(native){
      activeClip=native;
      if(native.currentTime>.04)native.currentTime=0;
      // Synchronous with the gesture; all four clips play normally, forward.
      native.play().catch(()=>{filmRejected=true;});
    }
    const finish=()=>{
      delete page.dataset.playing;
      finalized();
    };
    const tick=(ts)=>{
      if(!enabled){frame=0;return;}
      if(native&&!useFilm&&!filmRejected&&ts<=readyBy&&native.currentTime>.025&&native.currentTime<.42&&!native.seeking&&!native.paused&&native.readyState>=2){
        useFilm=true;
        native.classList.add('opening-playing');
      }
      if(native&&!useFilm&&ts>readyBy&&!filmRejected){filmRejected=true;native.pause();}
      const t=useFilm&&Number.isFinite(native.duration)
        ? clamp(native.currentTime/native.duration)
        : clamp((ts-start)/duration);
      const drift=between(t,0,1);
      if(different){
        const blend=between(t,.08,.91);
        now.view.style.setProperty('--veil',blend);
        now.view.style.setProperty('--lift',16*dir*(1-drift)+'px');
        now.view.style.setProperty('--zoom',(.994+.006*drift).toFixed(5));
        old.view.style.setProperty('--lift',(-23*dir*drift)+'px');
        old.view.style.setProperty('--zoom',(1+.018*drift).toFixed(5));
        if(now.view===opening){setPoster(target);paint(now.time);}
      } else {
        const v=useFilm?t:drift;
        paint(old.time+(now.time-old.time)*v);
      }
      if(t<.999&&!(useFilm&&native.ended)&&ts-start<duration+1500){
        frame=requestAnimationFrame(tick);
      }else finish();
    };
    if(native)advanceTimer=setTimeout(()=>{if(frame){cancelAnimationFrame(frame);finish();}},duration+1550);
    frame=requestAnimationFrame(tick);
    return true;
  }
  function canScroll(dir){
    const sc=beats[index].view;
    const max=sc.scrollHeight-sc.clientHeight;
    return max>4&&(dir>0?sc.scrollTop<max-3:sc.scrollTop>3);
  }
  main.addEventListener('wheel',e=>{
    if(!enabled||e.ctrlKey||Math.abs(e.deltaY)<=Math.abs(e.deltaX)||blocked(e.target))return;
    const now=performance.now(), dir=Math.sign(e.deltaY);
    // One wheel burst includes the decaying trackpad tail. No input queue.
    if(now-wheelLast>165){wheelLock=false;wheelTotal=0;}
    wheelLast=now;
    if(!frame&&!wheelLock&&canScroll(dir))return;
    if(e.cancelable)e.preventDefault();
    if(frame||wheelLock){wheelLock=true;return;}
    if(wheelDir!==dir)wheelTotal=0;
    wheelDir=dir;
    wheelTotal+=Math.abs(e.deltaY)*(e.deltaMode===1?16:e.deltaMode===2?120:1);
    if(wheelTotal>=26){wheelLock=true;go(index+dir);}
  },{passive:false});
  main.addEventListener('touchstart',e=>{
    if(!enabled||e.touches.length!==1||blocked(e.target)){touch=null;return;}
    const v=e.touches[0]; touch={x:v.clientX,y:v.clientY,id:v.identifier,mode:frame?'blocked':null,dy:0};
  },{passive:true});
  main.addEventListener('touchmove',e=>{
    if(!touch)return;
    const v=e.touches[0];if(e.touches.length!==1||!v||v.identifier!==touch.id){touch=null;return;}
    const dy=touch.y-v.clientY, dx=v.clientX-touch.x;
    if(!touch.mode&&Math.max(Math.abs(dy),Math.abs(dx))>=7){
      touch.mode=Math.abs(dy)<=Math.abs(dx)*1.12||canScroll(Math.sign(dy))?'native':'chapter';
    }
    touch.dy=dy;
    if((touch.mode==='chapter'||touch.mode==='blocked')&&e.cancelable)e.preventDefault();
  },{passive:false});
  main.addEventListener('touchend',()=>{const t=touch;touch=null;if(t?.mode==='chapter'&&Math.abs(t.dy)>=29)go(index+Math.sign(t.dy));},{passive:true});
  main.addEventListener('touchcancel',()=>{touch=null;},{passive:true});
  addEventListener('keydown',e=>{
    if(!enabled||document.querySelector('dialog[open]')||blocked(e.target)||e.altKey||e.ctrlKey||e.metaKey||e.defaultPrevented)return;
    if(e.key==='Home'||e.key==='End'){e.preventDefault();if(!e.repeat)go(e.key==='Home'?0:beats.length-1,{focus:true});return;}
    const dir=({ArrowDown:1,PageDown:1,ArrowUp:-1,PageUp:-1,' ':e.shiftKey?-1:1})[e.key];
    if(!dir||(e.key===' '&&interactive(e.target))||(!frame&&canScroll(dir)))return;
    e.preventDefault();if(!e.repeat)go(index+dir,{focus:true});
  });
  next.addEventListener('click',e=>go(index+1,{focus:e.detail===0}));
  prev.addEventListener('click',e=>go(index-1,{focus:e.detail===0}));
  document.addEventListener('click',e=>{
    if(!enabled||e.defaultPrevented||e.metaKey||e.ctrlKey||e.altKey||e.shiftKey)return;
    const a=e.target.closest('a[href^="#"]');
    const target=a?beats.findIndex(b=>a.getAttribute('href')==='#'+b.id):-1;
    if(target>=0){e.preventDefault();go(target,{focus:e.detail===0});}
  });
  addEventListener('hashchange',()=>{const i=hrefIndex();if(enabled&&i>=0)go(i,{instant:true,save:false});});
  function setup(){
    enabled=!motion.matches&&new URLSearchParams(location.search).get('view')!=='all';
    nav.hidden=!enabled;
    play.hidden=!enabled;
    if(!enabled&&dialog.open)dialog.close();
    page.classList.toggle('chapter-mode',enabled);
    if(!enabled){
      cancelAnimationFrame(frame);frame=0;delete page.dataset.playing;stopClip();setPoster(0);
      scenes.forEach(el=>{el.inert=false;el.classList.remove('scene-current','scene-transitioning','scene-above');['--veil','--lift','--zoom'].forEach(k=>el.style.removeProperty(k));});
      ['--shot-p','--shot-out','--shot-board','--shot-unfold','--shot-shade','--shot-surge','--shot-text','--shot-one','--shot-two','--shot-three','--shot-pause'].forEach(k=>opening.style.removeProperty(k));
      lastP=-1;painted.clear();
      const el=beats[index].view;
      if(index>0)requestAnimationFrame(()=>el.scrollIntoView({behavior:'instant'}));
      return;
    }
    index=Math.max(0,hrefIndex()); reveal(beats[index].view); paint(beats[index].time); updateNav(index);
    setPoster(index);scheduleWarm(index);
  }
  motion.addEventListener('change',setup);
  phone.addEventListener('change',()=>scheduleWarm(index));
  setup();
})();
