/** Re-evaluate only amended frames with the existing SOL-08 page and rig. */
import {createRequire} from 'node:module';
import {readFile, writeFile, mkdir} from 'node:fs/promises';
import {resolve} from 'node:path';
import assert from 'node:assert/strict';
import {createInterface} from 'node:readline';
const {chromium}=createRequire(new URL('../sol01/package.json',import.meta.url))('playwright');
const [inputs,out]=process.argv.slice(2);
const read=async file=>JSON.parse(await readFile(file,'utf8'));
const browser=await chromium.launch({args:['--use-gl=angle','--use-angle=swiftshader','--enable-unsafe-swiftshader']});
try {
  const page=await browser.newPage({viewport:{width:720,height:1280}});
  let bundle;
  const origin='http://127.0.0.1';
  await page.route('**/*',async route=>{
    const url=new URL(route.request().url());
    if(url.origin!==origin)return route.abort();
    const p=url.pathname;
    if(p==='/bundle.json')return route.fulfill({json:bundle});
    if(p==='/')return route.fulfill({path:resolve('scripts/sol08/index.html'),contentType:'text/html'});
    const file=/^\/three\/three\.(module|core)\.js$/.test(p)?'scripts/sol01/node_modules/three/build/'+p.slice(7):
      /^\/sol0[2348]\/[a-z0-9-]+\.mjs$/.test(p)?'scripts'+p:null;
    return file?route.fulfill({path:resolve(file),contentType:'text/javascript'}):route.abort();
  });
  page.on('pageerror',err=>console.error(err.message));
  let loadedKey;
  async function renderRequest(folder){
    const request=await read(resolve(folder,'request.json'));
    const key=JSON.stringify([request.bundle,request.detailInserts??[]]);
    if(key!==loadedKey){
      bundle=await read(request.bundle);
      bundle.detailInserts=request.detailInserts??[];
      await page.goto(origin+'/');
      await page.waitForFunction(()=>typeof window.renderFrame==='function',null,{timeout:120000});
      loadedKey=key;
    }
    const rows=[];
    for(const [lo,hi] of request.spans){
      assert.ok(Number.isInteger(lo)&&Number.isInteger(hi)&&0<=lo&&lo<hi&&hi<=bundle.project.frames);
      for(let f=lo;f<hi;f++){
        const {trace,png}=await page.evaluate(n=>window.renderFrame(n),f);
        assert.equal(trace.f,f);
        assert.ok(!trace.camera.collision);
        await writeFile(resolve(folder,f+'.png'),Buffer.from(png,'base64'));
        rows.push(trace);
      }
    }
    await writeFile(resolve(folder,'trace.json'),JSON.stringify(rows));
  }
  if(inputs==='--session'){
    for await(const line of createInterface({input:process.stdin})){
      await renderRequest(JSON.parse(line).folder);
      console.log('rendered');
    }
  }else if(inputs==='--request'){
    await renderRequest(out);
  }else{
  for(const [id,project,field,actor] of [[1,'not-today','watch','hero-voice'],[12,'doorstep','jacket','courier']]){
    const folder=resolve(out,String(id));
    const review=await read(folder+'/before-review.json');
    const finding=Object.values(review.issues).find(x=>x.category===(field==='watch'?'clock':'continuity'));
    const f=finding.frame_start;
    const rendered=[];
    for(const phase of ['before','after']){
      const patch=await read(folder+'/'+phase+'.json');
      bundle=await read(resolve(inputs,project,project+'-base-bundle.json'));
      const value=field==='watch'?patch.find(r=>r.f===f).watch_readout:patch[actor+'.jacket'];
      bundle.visual.actors[actor][field]=value;
      if(field==='watch')bundle.detailInserts=bundle.project.staging.actions.filter(a=>a.to==='look-at-wrist').map(a=>a.id);
      await page.goto(origin+'/');
      await page.waitForFunction(()=>typeof window.renderFrame==='function',null,{timeout:120000});
      const {trace,png}=await page.evaluate(n=>window.renderFrame(n),f);
      assert.equal(trace.f,f);
      if(field==='watch')assert.equal(trace.watch_readout,value);
      await writeFile(folder+'/'+phase+'.png',Buffer.from(png,'base64'));
      rendered.push(png);
    }
    assert.notEqual(rendered[0]===rendered[1],true,'No rendered pixel change');
    console.log(project,field,f,'changed');
  }
  }
} finally {
  await browser.close();
}

