/** Test-only renderer. Alter a 3D scene, never the critic's evidence. */
import {createRequire} from 'node:module';
import {readFile, writeFile} from 'node:fs/promises';
import {resolve} from 'node:path';
const {chromium}=createRequire(new URL('../sol01/package.json',import.meta.url))('playwright');
const folder=process.argv[2];
const req=JSON.parse(await readFile(resolve(folder,'request.json'),'utf8'));
const bundle=JSON.parse(await readFile(req.bundle,'utf8'));
bundle.detailInserts=req.detailInserts??[];
if(req.change==='mouth'){
  const track=bundle.speechPerformance.frames[req.actor];
  for(let f=req.lo;f<req.hi;f++) if(f!==req.lo+3) Object.assign(track[f],{mouth:'closed',strength:0});
}
if(req.change==='clock') bundle.visual.actors[req.actor].watch='07:15';
const browser=await chromium.launch({args:['--use-gl=angle','--use-angle=swiftshader','--enable-unsafe-swiftshader']});
try {
  const page=await browser.newPage({viewport:{width:720,height:1280}});
  const origin='http://127.0.0.1';
  await page.route('**/*',async route=>{
    const url=new URL(route.request().url());
    if(url.origin!==origin)return route.abort();
    const p=url.pathname;
    if(p==='/bundle.json')return route.fulfill({json:bundle});
    if(p==='/')return route.fulfill({path:resolve('scripts/sol08/index.html'),contentType:'text/html'});
    if(p==='/sol08/page.mjs'){
      const source=await readFile('scripts/sol08/page.mjs','utf8');
      return route.fulfill({contentType:'text/javascript',body:source+`
window.altered=(f,request)=>{
  const trace=staging.setFrame(f);
  let object;
  if(request.change==='actor')object=staging.scene.getObjectByName(request.actor);
  if(['parcel','penetration'].includes(request.change)){
    const center=trace.parcelProbe.box.center;
    object=staging.scene.children.find(g=>g.isGroup&&g.position.distanceTo(new T.Vector3(...center))<.4&&
      !g.name&&g.children.some(m=>m.isMesh));
  }
  if(['actor','parcel','penetration'].includes(request.change)&&!object)throw Error('mutation target missing');
  const old=object?.position.clone();
  if(object&&request.change==='penetration'){
    object.position.set(...trace.parcelProbe.actors[1].torso.center);
    object.updateMatrixWorld(true);
  } else if(object)object.visible=false;
  renderer.render(staging.scene,staging.camera);
  if(object){object.visible=true;object.position.copy(old);object.updateMatrixWorld(true);}
  return renderer.domElement.toDataURL('image/png').split(',')[1];
};`});
    }
    const file=/^\/three\/three\.(module|core)\.js$/.test(p)?'scripts/sol01/node_modules/three/build/'+p.slice(7):
      /^\/sol0[2348]\/[a-z0-9-]+\.mjs$/.test(p)?'scripts'+p:null;
    return file?route.fulfill({path:resolve(file),contentType:'text/javascript'}):route.abort();
  });
  await page.goto(origin+'/');
  await page.waitForFunction(()=>typeof window.altered==='function',null,{timeout:120000});
  for(let f=req.lo;f<req.hi;f++){
    const png=await page.evaluate(([n,r])=>window.altered(n,r),[f,req]);
    await writeFile(resolve(folder,f+'.png'),Buffer.from(png,'base64'));
  }
} finally {await browser.close();}
