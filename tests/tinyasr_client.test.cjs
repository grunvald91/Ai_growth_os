const test=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const vm=require('node:vm');
const source=fs.readFileSync('app/api/assets/tinyasr-client.js','utf8');
function harness({failAsset=false, failCleanup=false, saveData=false, text='Привет'}={}) {
  const calls=[], fetches=[];
  class W {
    postMessage(data) {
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
    Worker:W, WebAssembly, AudioContext:Audio, OfflineAudioContext:Offline, DecompressionStream,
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
  vm.runInNewContext(source,{window:win,Worker:W,Blob,Response,FormData,AbortSignal,DecompressionStream,Date,setTimeout,clearTimeout});
  return {api:win.ServGoTinyASR,calls,fetches};
}
function recording() {
  const f=new FormData();f.set('audio',new Blob(['audio']),'sample.webm');f.set('duration_ms','1000');f.set('context','[]');return f;
}
test('local success sends text only, not the recording',async()=>{
  const {api,calls,fetches}=harness();
  const r=await api.dictate('/studio/voice/dictate',recording(),{});
  assert.equal(r.text,'Готово');assert.equal(fetches.length,4);assert.equal(calls.length,1);
  assert.equal(calls[0].url,'/studio/voice/local-text');assert.equal(calls[0].body.get('raw_text'),'Привет');
  assert.equal(calls[0].body.has('audio'),false);
});
test('failed correction preserves local text, never retries via audio',async()=>{
  const {api,calls}=harness({failCleanup:true});
  const r=await api.dictate('/studio/voice/dictate',recording(),{});
  assert.equal(r.text,'Привет');assert.equal(calls.length,1);assert.equal(calls[0].body.has('audio'),false);
});
test('asset failure and metered data saver go through existing fallback once',async()=>{
  for(const options of [{failAsset:true},{saveData:true}]){
    const {api,calls,fetches}=harness(options);
    await api.dictate('/studio/voice/dictate',recording(),{});
    assert.equal(calls.length,1);assert.equal(calls[0].url,'/studio/voice/dictate');
    assert.equal(calls[0].body.has('audio'),true);if(options.saveData)assert.equal(fetches.length,0);
  }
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
