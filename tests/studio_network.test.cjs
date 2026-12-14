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
