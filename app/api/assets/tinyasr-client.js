/* One on-device recognizer shared by the Studio voice entry points. */
(function(root) {
  'use strict';
  const base = '/studio/voice/tinyasr/388ffb2eb7d3ba39d9c6b39272f2d6a47b1dc454/';
  let worker, ready, initialized=false, seq = 0, pending, active = null, capture = null, failureUntil = 0;
  function reset() {
    if (worker) worker.terminate();
    worker = null; ready = null; initialized=false;
    if (pending) { pending.reject(new Error('TinyASR stopped')); pending = null; }
  }
  async function get(name, gzip) {
    const response = await root.fetch(base + name, {credentials:'same-origin', cache:'force-cache', signal:AbortSignal.timeout(60000)});
    if (!response.ok) throw new Error('TinyASR asset unavailable');
    const data = await response.arrayBuffer();
    if (!gzip) return data;
    const stream = new Blob([data]).stream().pipeThrough(new DecompressionStream('gzip'));
    return new Response(stream).arrayBuffer();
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
    return !!(root.Worker && root.WebAssembly && root.OfflineAudioContext && root.DecompressionStream && root.AbortSignal && root.AbortSignal.timeout);
  }
  async function ensure() {
    if (!supported() || root.navigator?.connection?.saveData || Date.now()<failureUntil) throw new Error('TinyASR unavailable');
    if (!ready) ready = (async () => {
      const [wasm,weights,vad,para] = await Promise.all([
        get('tinyasr.wasm'),get('en-ru-uk.tzf.gz',true),get('silero_vad.onnx.gz',true),get('tinypar.tpar.gz',true)
      ]);
      worker = new Worker(base+'worker.js');
      worker.onmessage = ({data}) => {
        if (!pending || pending.id !== data.id) return;
        const p = pending; pending = null;
        if (data.error) p.reject(new Error(data.error)); else p.resolve(data);
      };
      worker.onerror = reset;
      await rpc({type:'init',wasm,weights,vad,para},[wasm,weights,vad,para],30000);
      initialized=true;
    })().catch(e=>{reset();failureUntil=Date.now()+60000;throw e;});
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
    if (active) await active.catch(()=>{});
    const task = (async () => {
      signal?.throwIfAborted();
      await ensure();
      signal?.throwIfAborted();
      const pcm=await pcm16(blob);
      signal?.throwIfAborted();
      if (pcm.length < 4800) return {text:'',empty:true,empty_reason:'too_short'};
      const result = await rpc({type:'recognize',language:'ru',pcm},[pcm.buffer],60000);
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
    if (!supported() || root.navigator?.connection?.saveData) return;
    ensure().catch(()=>{});
    let ctx, source, processor, silent;
    const ownsContext = !sharedContext;
    try {
      const Audio = root.AudioContext || root.webkitAudioContext;
      ctx = sharedContext || new Audio();
      source = ctx.createMediaStreamSource(stream);
      processor = ctx.createScriptProcessor(4096,1,1);
      silent=ctx.createGain(); silent.gain.value=0;
      const c={ctx,ownsContext,source,processor,silent,chunks:[],length:0}; capture=c;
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
  async function preview(form, options) {
    if (!initialized || !worker || active || !capture) return {};
    const c=capture, signal=options?.signal;
    const task=(async()=>{
      const pcm=await livePCM(c);
      if (!pcm || pcm.length < 4800 || capture!==c || signal?.aborted) return {};
      const r=await rpc({type:'recognize',language:'ru',pcm},[pcm.buffer],30000);
      return capture===c && !signal?.aborted ? {text:r.text} : {};
    })();
    active=task;
    try { return await task; } catch (_) { return {}; }
    finally { if(active===task) active=null; }
  }
  async function dictate(url, form, options) {
    if (Number(form.get('duration_ms')) < 300) return {text:'',empty:true,empty_reason:'too_short'};
    let result;
    try { result = await recognize(form.get('audio')); }
    catch (_) { return root.ServGoNetwork.writeJson(url, {...options,body:form}); }
    if (result.empty) return result;
    // Once local recognition succeeded, the cloud sees text only. If the
    // correction endpoint fails, preserve the raw text instead of replaying audio.
    const textForm = new FormData();
    for (const key of ['project','context','duration_ms']) if (form.has(key)) textForm.set(key,form.get(key));
    textForm.set('raw_text',result.text);
    try {
      return await root.ServGoNetwork.writeJson('/studio/voice/local-text', {...options,body:textForm});
    } catch (e) {
      if (e?.status===401 || e?.status===403) throw e;
      return {...result,raw_text:result.text,cleaned:false,fallback_reason:'cleanup_unavailable'};
    }
  }
  root.ServGoTinyASR=Object.freeze({start,stop,preview,dictate});
})(typeof window !== 'undefined' ? window : globalThis);
