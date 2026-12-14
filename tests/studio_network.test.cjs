const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync(require('node:path').join(__dirname, '../app/api/assets/studio-network.js'), 'utf8');

function harness(fetch) {
  const timers = new Map();
  let seq = 0;
  const window = {location:{href:'https://servgo.test/studio',origin:'https://servgo.test'},fetch};
  vm.runInNewContext(source, {
    window, URL, AbortController,
    setTimeout(fn,ms){timers.set(++seq,{fn,ms});return seq;},
    clearTimeout(id){timers.delete(id);}
  });
  return {read:window.ServGoNetwork.readJson,write:window.ServGoNetwork.writeJson,deadline:window.ServGoNetwork.withDeadline,timers,expire(){
    const timer = timers.values().next().value;
    assert.ok(timer);
    timer.fn();
  }};
}

test('read transport preserves same-origin credentials, no-store and single fetch',async()=>{
  let calls=0;
  const h=harness(async(url,init)=>{
    calls++;
    assert.equal(url,'https://servgo.test/studio/home-summary.json');
    assert.equal(init.credentials,'same-origin');
    assert.equal(init.cache,'no-store');
    assert.equal(init.method,'GET');
    return {ok:true,json:async()=>({count:0})};
  });
  assert.deepEqual(await h.read('/studio/home-summary.json'),{count:0});
  assert.equal(calls,1);
  assert.equal(h.timers.size,0);
});

test('deadline terminates a hung fetch even if it ignores abort',async()=>{
  let signal;
  const h=harness((url,init)=>{signal=init.signal;return new Promise(()=>{});});
  const result=h.read('/studio/organizations.json');
  assert.equal(h.timers.values().next().value.ms,15000);
  h.expire();
  await assert.rejects(result,{name:'TimeoutError'});
  assert.equal(signal.aborted,true);
  assert.equal(h.timers.size,0);
});

test('deadline includes a stalled response body',async()=>{
  let bodyStarted;
  const ready=new Promise(resolve=>{bodyStarted=resolve;});
  const h=harness(async()=>({ok:true,json:()=>{bodyStarted();return new Promise(()=>{});}}));
  const result=h.read('/studio/home-summary.json');
  await ready;
  h.expire();
  await assert.rejects(result,{name:'TimeoutError'});
  assert.equal(h.timers.size,0);
});

test('caller cancellation rejects pending reads and ignores late success',async()=>{
  let resolveFetch;
  const h=harness(()=>new Promise(resolve=>{resolveFetch=resolve;}));
  const caller=new AbortController();
  const result=h.read('/studio/create/topics.json',{signal:caller.signal});
  caller.abort();
  resolveFetch({ok:true,json:async()=>({topics:['late']})});
  await assert.rejects(result,{name:'AbortError'});
  assert.equal(h.timers.size,0);
});

test('HTTP denial stays an error and does not parse a success payload',async()=>{
  const h=harness(async()=>({ok:false,status:403,json(){throw Error('must not parse');}}));
  await assert.rejects(h.read('/studio/home-summary.json'),{status:403});
  assert.equal(h.timers.size,0);
});

test('rejects pre-aborted, cross-origin and mutation requests without sending',async()=>{
  const h=harness(()=>{throw Error('unexpected network request');});
  const caller=new AbortController();caller.abort();
  await assert.rejects(h.read('/studio/organizations.json',{signal:caller.signal}),{name:'AbortError'});
  await assert.rejects(h.read('https://other.test/x'),{name:'TypeError'});
  await assert.rejects(h.read('/studio/create',{method:'POST'}),{name:'TypeError'});
  assert.equal(h.timers.size,0);
});

test('mutation deadline bounds even a non-cooperative response body and never retries', async()=>{
  let calls=0, signal, bodyStarted;
  const ready=new Promise(resolve=>{bodyStarted=resolve;});
  const h=harness(async(url,init)=>{
    calls++;signal=init.signal;
    assert.equal(init.method,'POST');
    return {ok:true,status:200,json(){bodyStarted();return new Promise(()=>{});}};
  });
  const result=h.write('/studio/action',{timeoutMs:60000});
  await ready;h.expire();
  await assert.rejects(result,{name:'TimeoutError',outcomeUnknown:true});
  assert.equal(signal.aborted,true);
  assert.equal(calls,1);
  assert.equal(h.timers.size,0);
});
test('mutation HTTP rejection remains distinct from unconfirmed server failure',async()=>{
  const denied=harness(async()=>({ok:false,status:409,json:async()=>({detail:'Conflict'})}));
  await assert.rejects(denied.write('/studio/action'),{status:409,message:'Conflict'});
  const unknown=harness(async()=>({ok:false,status:503,json:async()=>({detail:'Unavailable'})}));
  await assert.rejects(unknown.write('/studio/action'),{status:503,outcomeUnknown:true});
});
test('mutation malformed success response is not an acknowledgement',async()=>{
  const h=harness(async()=>({ok:true,status:200,json:async()=>{throw SyntaxError('invalid JSON');}}));
  await assert.rejects(h.write('/studio/action'),{outcomeUnknown:true});
});
test('204 mutation acknowledgement and upload body are preserved',async()=>{
  const body={fixture:true};
  const h=harness(async(url,init)=>{
    assert.equal(init.body,body);assert.equal(init.method,'DELETE');
    return {ok:true,status:204,json(){throw Error('must not parse 204');}};
  });
  assert.equal(await h.write('/studio/action',{method:'DELETE',body}),null);
  assert.equal(h.timers.size,0);
});
test('cancelled upload rejects and cannot publish late success',async()=>{
  let settle,calls=0;
  const h=harness(()=>{calls++;return new Promise(resolve=>{settle=resolve;});});
  const controller=new AbortController();
  const result=h.write('/studio/upload',{signal:controller.signal});
  controller.abort();
  settle({ok:true,status:200,json:async()=>({file:'late'})});
  await assert.rejects(result,{name:'AbortError'});
  assert.equal(calls,1);assert.equal(h.timers.size,0);
});


function journalHarness(storage, namespace='account-A:company-A'){
  const window={location:{href:'https://servgo.test/studio',origin:'https://servgo.test'},
    localStorage:storage,crypto:require('node:crypto').webcrypto};
  vm.runInNewContext(source,{window,URL,AbortController,TextEncoder,Uint8Array,setTimeout,clearTimeout});
  return window.ServGoNetwork.operationJournal(namespace);
}
function sharedStorage(){
  const entries=new Map();
  return {entries,getItem:k=>entries.get(k)??null,setItem:(k,v)=>entries.set(k,v),removeItem:k=>entries.delete(k)};
}
test('operation key survives reload without persisting payload and refuses changed request',async()=>{
  const storage=sharedStorage();
  const first=journalHarness(storage);
  const scope='send:conversation';
  const original={content:'private message example',attachment_ids:['private-attachment']};
  assert.equal(await first.begin(scope,original,()=> 'opaque-first'),'opaque-first');
  assert.equal(storage.entries.size,1);
  assert.ok(!JSON.stringify([...storage.entries]).includes('private'));
  await first.finish(scope,'opaque-first',{outcomeUnknown:true});
  const afterReload=journalHarness(storage);
  assert.equal(await afterReload.begin(scope,original,()=> 'must-not-use'),'opaque-first');
  await assert.rejects(afterReload.begin(scope,{content:'different'},()=> 'new'),{pendingOperation:true});
  await afterReload.finish(scope,'stale-other-key');
  assert.equal(afterReload.read(scope).key,'opaque-first');
  await afterReload.finish(scope,'opaque-first');
  assert.equal(await afterReload.begin(scope,original,()=> 'opaque-second'),'opaque-second');
});
test('journal is separated by account and company',async()=>{
  const storage=sharedStorage();
  const a=journalHarness(storage,'account-A:company-A');
  const b=journalHarness(storage,'account-B:company-A');
  const c=journalHarness(storage,'account-A:company-B');
  await a.begin('same',{text:'one'},()=> 'first');
  assert.equal(b.read('same'),null);
  assert.equal(c.read('same'),null);
  assert.equal(await b.begin('same',{text:'one'},()=> 'second'),'second');
});
test('journal storage failure does not issue a usable operation key',async()=>{
  const storage=sharedStorage();
  storage.setItem=()=>{throw Error('quota');};
  const journal=journalHarness(storage);
  await assert.rejects(journal.begin('send:A',{content:'private'},()=> 'not-sent'),{outcomeUnknown:true});
  assert.equal(storage.entries.size,0);
});

test('confirmed first rejection releases key but rejection after reload does not',async()=>{
  const storage=sharedStorage();
  const first=journalHarness(storage);
  await first.begin('first',{text:'one'},()=> 'first-key');
  await first.finish('first','first-key',{status:422});
  assert.equal(first.read('first'),null);
  await first.begin('repeated',{text:'two'},()=> 'repeat-key');
  const reload=journalHarness(storage);
  assert.equal(await reload.begin('repeated',{text:'two'},()=> 'unused'),'repeat-key');
  await reload.finish('repeated','repeat-key',{status:401});
  assert.equal(reload.read('repeated').key,'repeat-key');
  await reload.finish('repeated','repeat-key');
  assert.equal(reload.read('repeated'),null);
});

test('journal fingerprint ignores object property order but not array order',async()=>{
  const storage=sharedStorage();
  const first=journalHarness(storage);
  await first.begin('form',{params:{b:'2',a:'1'},files:['a','b']},()=> 'key-one');
  const reload=journalHarness(storage);
  assert.equal(await reload.begin('form',{files:['a','b'],params:{a:'1',b:'2'}},()=> 'unused'),'key-one');
  await assert.rejects(reload.begin('form',{params:{a:'1',b:'2'},files:['b','a']},()=> 'unused'),{pendingOperation:true});
});
test('operation-key conflict is distinct from a stale conversation',async()=>{
  const h=harness(async()=>({ok:false,status:409,json:async()=>({detail:'Conflict',code:'operation_key_conflict'})}));
  await assert.rejects(h.write('/messages',{method:'POST'}),{status:409,code:'operation_key_conflict',outcomeUnknown:true});
  const read=harness(async()=>({ok:false,status:409,json:async()=>({detail:'Changed',code:'conversation_changed'})}));
  await assert.rejects(read.read('/operation-receipt'),{status:409,code:'conversation_changed'});
});


// Exercise the actual AI Chat clipboard helper with the same deterministic
// deadline implementation used by its other network operations.
const chatSource = fs.readFileSync(require('node:path').join(__dirname, '../app/api/ai_chat_assets/ai-chat.js'), 'utf8');
function imageCopyHarness(fetch, write) {
  const net = harness(fetch);
  const notices=[], copied=[];
  const h={URL,fetch,window:{location:{href:'https://servgo.test/studio',origin:'https://servgo.test'},
    ServGoNetwork:{withDeadline:net.deadline}},
    ClipboardItem:class {constructor(data){this.data=data;}},
    navigator:{clipboard:{write:async items=>{if(write)await write(items);copied.push(items);}}},
    showToast:message=>notices.push(message)};
  const start=chatSource.indexOf('  async function copyImageFromUrl(url) {');
  const end=chatSource.indexOf('  // ---------- UI Events & Init ----------',start);
  assert.ok(start>=0&&end>start);
  vm.createContext(h);
  vm.runInContext(chatSource.slice(start,end),h);
  return {...net,copy:h.copyImageFromUrl,copied,notices};
}
test('image copy acknowledges success only after validated same-origin image and clipboard write',async()=>{
  let calls=0;
  const image={size:12,type:'image/png'};
  const h=imageCopyHarness(async(url,init)=>{
    calls++;
    assert.equal(url,'https://servgo.test/studio/image.png');
    assert.equal(init.credentials,'same-origin');
    assert.equal(init.cache,'no-store');
    assert.equal(init.redirect,'error');
    return {ok:true,blob:async()=>image};
  });
  assert.equal(await h.copy('/studio/image.png'),true);
  assert.equal(calls,1);
  assert.equal(h.copied[0][0].data['image/png'],image);
  assert.match(h.notices[0],/скопировано/);
});
test('image copy refuses cross-origin, HTTP failures, non-image bodies and denied clipboard',async()=>{
  let calls=0;
  const foreign=imageCopyHarness(async()=>{calls++;});
  assert.equal(await foreign.copy('https://other.test/x.png'),false);
  assert.equal(calls,0);
  for(const response of [{ok:false,blob:async()=>{throw Error('must not read error body');}},
    {ok:true,blob:async()=>({size:12,type:'text/html'})},
    {ok:true,blob:async()=>({size:0,type:'image/png'})}]){
    const h=imageCopyHarness(async()=>response);
    assert.equal(await h.copy('/studio/image.png'),false);
    assert.equal(h.copied.length,0);
    assert.match(h.notices[0],/Не удалось/);
  }
  const denied=imageCopyHarness(async()=>({ok:true,blob:async()=>({size:12,type:'image/png'})}),
    async()=>{throw Error('permission denied');});
  assert.equal(await denied.copy('/studio/image.png'),false);
  assert.equal(denied.copied.length,0);
});
test('image copy times out during body read and ignores late success without another fetch',async()=>{
  let signal,calls=0,resolveBody;
  const h=imageCopyHarness(async(url,init)=>{
    calls++;signal=init.signal;
    return {ok:true,blob:()=>new Promise(resolve=>{resolveBody=resolve;})};
  });
  const result=h.copy('/studio/image.png');
  await Promise.resolve();
  await Promise.resolve();
  assert.equal(h.timers.values().next().value.ms,30000);
  h.expire();
  assert.equal(await result,false);
  assert.equal(signal.aborted,true);
  resolveBody({size:12,type:'image/png'});
  await Promise.resolve();
  assert.equal(h.copied.length,0);
  assert.equal(calls,1);
  assert.equal(h.timers.size,0);
});
