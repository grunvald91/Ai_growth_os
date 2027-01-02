const test=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const vm=require('node:vm');
const source=fs.readFileSync('app/api/assets/tinyasr-client.js','utf8');
function harness({failAsset=false, failCleanup=false, saveData=false, text='Привет'}={}) {
  const calls=[], fetches=[], languages=[];
  const hashes=[...source.matchAll(/': '([a-f0-9]{64})'/g)].map(m=>m[1]);
  let i=0;
  const crypto={subtle:{digest:async()=>Buffer.from(hashes[i++%5],'hex')}};
  class W {
    postMessage(data) {
      if(data.type==='recognize')languages.push(data.language);
      queueMicrotask(()=>this.onmessage({data:{id:data.id,...(data.type==='recognize'?{text}:{})}}));
    }
    terminate(){}
  }
  class Audio {
    async close(){}
  }
  class Offline {
    async decodeAudioData(){return {duration:1,numberOfChannels:1,getChannelData:()=>new Float32Array(16000)};}
    createBufferSource(){return {connect(){},start(){}};}
    async startRendering(){return {getChannelData:()=>new Float32Array(16000)};}
  }
  const win={
    crypto,Worker:W, WebAssembly, AudioContext:Audio, OfflineAudioContext:Offline, DecompressionStream,
    AbortSignal, navigator:{connection:{saveData}},
    async fetch(url) {
      fetches.push(url);
      const b=Buffer.from('abc');
      const body=url.endsWith('.gz')?require('node:zlib').gzipSync(b):b;
      return {ok:!failAsset,arrayBuffer:async()=>body.buffer.slice(body.byteOffset,body.byteOffset+body.byteLength)};
    },
    ServGoNetwork:{async writeJson(url,options){
      calls.push({url,body:options.body});
      if(failCleanup&&url.endsWith('local-text')) throw Error('unavailable');
      return {text:'Готово'};
    }}
  };
  vm.runInNewContext(source,{window:win,URL,Worker:W,Blob,Response,FormData,AbortSignal,DecompressionStream,Date,setTimeout,clearTimeout});
  return {api:win.ServGoTinyASR,calls,fetches,languages};
}
function recording() {
  const f=new FormData();f.set('audio',new Blob(['audio']),'sample.webm');f.set('duration_ms','1000');f.set('context','[]');return f;
}
test('RU and EN use the same worker, no audio or correction requests',async()=>{
  const {api,calls,fetches,languages}=harness();
  const r=await api.dictate('/studio/voice/dictate',recording(),{});
  assert.equal(r.text,'Привет');assert.equal(fetches.length,5);
  api.setLanguage('en');
  await api.transcribe(recording().get('audio'));
  assert.deepEqual(languages,['ru','en']);
  assert.equal(fetches.length,5);assert.equal(calls.length,0);
});
test('failed model download cannot upload audio or a transcript',async()=>{
  const {api,calls}=harness({failAsset:true});
  await assert.rejects(api.dictate('/studio/voice/dictate',recording(),{}),/Аудио не отправлено/);
  assert.equal(calls.length,0);
});
test('metered connections still use local inference on explicit dictation',async()=>{
  const {api,calls}=harness({saveData:true});
  const r=await api.transcribe(recording().get('audio'));
  assert.equal(r.text,'Привет');assert.equal(calls.length,0);
});
test('abort and simultaneous callers cannot overwrite worker callbacks',async()=>{
  const {api,calls,languages}=harness();
  const audio=recording().get('audio'), c=new AbortController();
  c.abort();
  await assert.rejects(api.transcribe(audio,c.signal),{name:'AbortError'});
  await Promise.all([api.transcribe(audio),api.transcribe(audio),api.transcribe(audio)]);
  assert.equal(languages.length,3);assert.equal(calls.length,0);
});
test('neither Studio composer constructs an audio upload',()=>{
  for (const path of ['app/api/dispatcher_assets/dispatcher.js','app/api/ai_chat_assets/ai-chat.js']){
    const js=fs.readFileSync(path,'utf8');
    assert.match(js,/ServGoTinyASR\.transcribe\(blob/);
    assert.doesNotMatch(js,/\.append\(["']audio["']/);
  }
  assert.doesNotMatch(source,/writeJson|local-text|voice\/dictate/);
});
test('empty local result and preview do not upload',async()=>{
  const {api,calls}=harness({text:''});
  await api.preview(recording(),{});const r=await api.dictate('/studio/voice/dictate',recording(),{});
  assert.equal(r.empty,true);assert.equal(calls.length,0);
});

test('preview reuses the already armed audio context without owning or resuming it',async()=>{
  const {api}=harness();
  let closes=0,resumes=0,disconnects=0;
  const node=()=>({connect(){},disconnect(){disconnects++;}});
  const shared={state:'running',sampleRate:48000,
    createMediaStreamSource:node,createScriptProcessor:node,
    createGain:()=>({...node(),gain:{value:1}}),
    close(){closes++;return Promise.resolve();},
    resume(){resumes++;return Promise.resolve();}
  };
  api.start({},shared);api.stop();
  assert.equal(closes,0);assert.equal(resumes,0);assert.equal(disconnects,3);
  // Let the background initialization resolve before exiting the test.
  await api.dictate('/studio/voice/dictate',recording(),{});
});

test('a sub-300ms recording is discarded without uploading audio or downloading a model',async()=>{
  const {api,calls,fetches}=harness();
  const form=recording(); form.set('duration_ms','160');
  const r=await api.dictate('/studio/voice/dictate',form,{});
  assert.equal(r.empty,true); assert.equal(r.empty_reason,'too_short');
  assert.equal(calls.length,0); assert.equal(fetches.length,0);
});
