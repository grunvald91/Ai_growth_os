/* ServGo voice UI SDK. Only verified, public TinyASR binaries enter storage.
 * The recording, PCM, hypothesis and final transcript stay out of the cache.
 * Studio and the Booking PWA share the same model revision and language key. */
(function(root) {
  'use strict';
  const revision = '388ffb2eb7d3ba39d9c6b39272f2d6a47b1dc454';
  const hashes = {
    'tinyasr.wasm': 'feaf674f85b66ff80243397f3c10f103d5eef92ffae277490601ea45af2eb0e7',
    'en-ru-uk.tzf.gz': '5215d4e6c90b9c119f1267862d83833ba5b6ea9c28c5df4ebefe4265e26f2f53',
    'silero_vad.onnx.gz': '4f4fd094f7d05a852d037c5c190c91fd2c0b87047f4f788da63ad7322e7fbc13',
    'tinypar.tpar.gz': 'e8b35212b43fd673de7fd86ced813fe44a2b126132a52b1c394d227e04917f4c',
    'worker.js': '4b0b81b27beaaa8a4c402a1f03081a0b075d258c816498d950e9b2c7040f29d1'
  };
  const preference = 'servgo.voice.language.v1';
  let language = 'ru', packaged = false;
  try { if (root.localStorage?.getItem(preference) === 'en') language = 'en'; } catch (_) {}
  function setLanguage(value) {
    language = value === 'en' ? 'en' : 'ru';
    try { root.localStorage?.setItem(preference,language); } catch (_) {}
    return language;
  }
  function languageButton(anchor, row) {
    const button = root.document.createElement('button');
    button.type = 'button';
    button.className = 'sg-voice-language';
    button.style.cssText = 'position:relative;z-index:4;min-width:44px;min-height:44px;flex:none;padding:0 6px;border:0;border-radius:var(--r-md,12px);background:transparent;color:var(--s-accent,var(--dp-accent,currentColor));font-family:inherit;font-weight:600;font-size:13px;cursor:pointer';
    function update() {
      const label = language === 'en' ? 'English. Переключить на русский' : 'Русский. Переключить на английский';
      button.textContent = language.toUpperCase();
      button.title = 'Голосовой ввод на устройстве · ' + label;
      button.setAttribute('aria-label','Язык диктовки: ' + label);
    }
    update();
    button.onclick = () => { setLanguage(language === 'ru' ? 'en' : 'ru'); update(); };
    if (row) row.appendChild(button);
    else anchor.before(button);
    return button;
  }
  function assetURL(name) {
    if (packaged) return '/assets/tinyasr/' + revision + '/' + name + (name==='worker.js' ? '' : '.bin');
    return '/studio/voice/tinyasr/' + revision + '/' + name;
  }
  async function matches(data, expected) {
    const bytes = new Uint8Array(await root.crypto.subtle.digest('SHA-256', data));
    return Array.from(bytes,b=>b.toString(16).padStart(2,'0')).join('') === expected;
  }
  async function verified(name) {
    const sha = hashes[name], key = '/__servgo_voice_assets__/' + sha;
    let cache;
    try {
      cache = await root.caches?.open('servgo-tinyasr-v1');
      const hit = await cache?.match(key);
      if (hit) {
        const bytes = await hit.arrayBuffer();
        if (await matches(bytes,sha)) return bytes;
        await cache.delete(key);
      }
    } catch (_) { /* Ephemeral sessions can still use RAM. */ }
    const response = await root.fetch(assetURL(name), {
      credentials:'same-origin', cache:'no-store', redirect:'error', signal:AbortSignal.timeout(120000)
    });
    if (!response.ok) throw new Error('TinyASR asset unavailable');
    const bytes = await response.arrayBuffer();
    if (!await matches(bytes,sha)) throw new Error('Invalid TinyASR asset');
    try { await cache?.put(key,new Response(bytes)); } catch (_) { /* Out of quota. */ }
    return bytes;
  }
  async function get(name, gzip) {
    const data = await verified(name);
    if (!gzip) return data;
    const stream = new Blob([data]).stream().pipeThrough(new DecompressionStream('gzip'));
    return new Response(stream).arrayBuffer();
  }
  const unavailable = 'Не удалось запустить локальный голосовой ввод. Проверьте подключение для первой загрузки модели (37 МБ) или введите текст. Аудио не отправлено.';
  let worker, ready, initialized=false, seq = 0, pending, active = null, capture = null;
  let loading = false;
  function reset() {
    if (worker) worker.terminate();
    worker = null; ready = null; initialized=false;
    if (pending) { pending.reject(new Error('TinyASR stopped')); pending = null; }
  }
  function rpc(data, transfers, timeout) {
    return new Promise((resolve,reject) => {
      const id = ++seq;
      const timer = setTimeout(reset, timeout);
      pending = {id, resolve:r=>{clearTimeout(timer);resolve(r);}, reject:e=>{clearTimeout(timer);reject(e);}};
      try { worker.postMessage({...data,id},transfers); } catch (e) { reset(); }
    });
  }
  function supported() {
    return !!(root.crypto?.subtle && root.Worker && root.WebAssembly && root.OfflineAudioContext && root.DecompressionStream && root.AbortSignal && root.AbortSignal.timeout);
  }
  async function initialize(wasm,weights,vad,para,script) {
    const url = URL.createObjectURL(new Blob([script], {type:'application/javascript'}));
    try {
      worker = new root.Worker(url);
      worker.onmessage = ({data}) => {
        if (!pending || pending.id !== data.id) return;
        const p = pending; pending = null;
        if (data.error) p.reject(new Error(data.error)); else p.resolve(data);
      };
      worker.onerror = reset;
      await rpc({type:'init',wasm,weights,vad,para},[wasm,weights,vad,para],30000);
      initialized=true;
    } finally { URL.revokeObjectURL(url); }
  }
  function ensure() {
    if (!supported()) return Promise.reject(new Error(unavailable));
    if (!ready) {
      loading=true;
      ready = Promise.all([
        get('tinyasr.wasm'),get('en-ru-uk.tzf.gz',true),get('silero_vad.onnx.gz',true),
        get('tinypar.tpar.gz',true),get('worker.js')
      ]).then(files=>initialize(...files))
        .catch(()=>{reset();throw new Error(unavailable);})
        .finally(()=>{loading=false;});
    }
    return ready;
  }
  async function pcm16(blob) {
    // Offline decoding resamples to the recognizer rate without creating or
    // resuming a second live AudioContext (which can fail on mobile).
    const decoder = new root.OfflineAudioContext(1,1,16000);
    const buffer = await decoder.decodeAudioData(await blob.arrayBuffer());
    if (!Number.isFinite(buffer.duration) || buffer.duration > 300) throw new Error('Recording is too long');
    if (buffer.numberOfChannels === 1) return buffer.getChannelData(0);
    const mono = new Float32Array(buffer.length);
    for (let ch=0;ch<buffer.numberOfChannels;ch++) {
      const samples=buffer.getChannelData(ch);
      for (let i=0;i<mono.length;i++) mono[i]+=samples[i]/buffer.numberOfChannels;
    }
    return mono;
  }
  async function recognize(blob, signal) {
    const selected = language;
    while (active) await active.catch(()=>{});
    const task = (async () => {
      signal?.throwIfAborted();
      await ensure();
      signal?.throwIfAborted();
      const pcm=await pcm16(blob);
      signal?.throwIfAborted();
      if (pcm.length < 4800) return {text:'',empty:true,empty_reason:'too_short'};
      const result = await rpc({type:'recognize',language:selected,pcm},[pcm.buffer],60000);
      signal?.throwIfAborted();
      return {text:result.text,empty:!result.text,empty_reason:result.text?null:'silence'};
    })();
    active = task;
    try { return await task; } finally { if (active === task) active=null; }
  }
  // Use the existing recording stream, never request a second microphone.
  // This is a muted graph and is released on every recording exit.
  function stop() {
    const c = capture; capture = null;
    if (!c) return;
    c.processor.onaudioprocess = null;
    for(const node of [c.source,c.processor,c.silent]) { try { node.disconnect(); } catch (_) {} }
    if (c.ownsContext) c.ctx.close().catch(()=>{});
  }
  function start(stream, sharedContext) {
    stop();
    if (!supported()) return;
    ensure().catch(()=>{});
    let ctx, source, processor, silent;
    const ownsContext = !sharedContext;
    try {
      const Audio = root.AudioContext || root.webkitAudioContext;
      ctx = sharedContext || new Audio();
      source = ctx.createMediaStreamSource(stream);
      processor = ctx.createScriptProcessor(4096,1,1);
      silent=ctx.createGain(); silent.gain.value=0;
      const c={ctx,ownsContext,source,processor,silent,language,chunks:[],length:0}; capture=c;
      processor.onaudioprocess = ev => {
        if (capture!==c || c.length > ctx.sampleRate*30) return;
        const chunk = new Float32Array(ev.inputBuffer.getChannelData(0));
        c.chunks.push(chunk); c.length += chunk.length;
      };
      source.connect(processor); processor.connect(silent); silent.connect(ctx.destination);
      if (ownsContext && ctx.state === 'suspended') ctx.resume().catch(()=>{});
    } catch (_) {
      if (capture) stop();
      else {
        for (const node of [source,processor,silent]) { try { node?.disconnect(); } catch (_) {} }
        if (ownsContext && ctx) ctx.close().catch(()=>{});
      }
    }
  }
  async function livePCM(c) {
    if (!c || !c.length || c.length > c.ctx.sampleRate*30) return null;
    const input = c.ctx.createBuffer(1,c.length,c.ctx.sampleRate);
    const dst = input.getChannelData(0); let offset=0;
    for (const chunk of c.chunks) { dst.set(chunk,offset); offset+=chunk.length; }
    const off = new root.OfflineAudioContext(1,Math.ceil(input.duration*16000),16000);
    const src=off.createBufferSource(); src.buffer=input; src.connect(off.destination); src.start();
    return (await off.startRendering()).getChannelData(0);
  }
  // Fire a bounded local preview only; no upload and no stale caption.
  async function preview(_form, options) {
    if (!initialized || !worker || active || !capture) return {};
    const c=capture, signal=options?.signal;
    const task=(async()=>{
      const pcm=await livePCM(c);
      if (!pcm || pcm.length < 4800 || capture!==c || signal?.aborted) return {};
      const r=await rpc({type:'recognize',language:c.language,pcm},[pcm.buffer],30000);
      return capture===c && !signal?.aborted ? {text:r.text} : {};
    })();
    active=task;
    try { return await task; } catch (_) { return {}; }
    finally { if(active===task) active=null; }
  }
  async function transcribe(audio, signal, durationMs) {
    if (durationMs < 300) return {text:'',empty:true,empty_reason:'too_short'};
    try {
      const result = await recognize(audio,signal);
      return {...result,raw_text:result.text,cleaned:false,replacements:[]};
    } catch (e) {
      if (signal?.aborted) throw e;
      if (e?.message === unavailable) throw e;
      throw new Error('Не удалось распознать запись на устройстве. Аудио не отправлено. Повторите или введите текст.');
    }
  }
  async function dictate(_url, form, options) {
    if (Number(form.get('duration_ms')) < 300) return {text:'',empty:true,empty_reason:'too_short'};
    return transcribe(form.get('audio'),options?.signal);
  }
  root.ServGoTinyASR=Object.freeze({
    start,stop,preview,dictate,transcribe,prepare:ensure,supported,
    setLanguage,languageButton,getLanguage:()=>language,
    status:()=>loading ? 'Загружаю модель на устройство · 37 МБ…' : 'Распознаю на устройстве…',
    isLoading:()=>loading,usePackagedAssets:()=>{packaged=true;}
  });
})(typeof window !== 'undefined' ? window : globalThis);
