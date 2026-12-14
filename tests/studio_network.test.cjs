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
  return {read:window.ServGoNetwork.readJson,timers,expire(){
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
