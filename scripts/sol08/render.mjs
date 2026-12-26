import assert from 'node:assert/strict';
import {boxSeparation} from '../sol03/checks.mjs';
import {createServer} from 'node:http';
import {createRequire} from 'node:module';
import {readFile,writeFile,mkdir,mkdtemp,rm} from 'node:fs/promises';
import {join,resolve} from 'node:path';
import {tmpdir} from 'node:os';
import {spawnSync} from 'node:child_process';
import {createHash} from 'node:crypto';
const require=createRequire(new URL('../sol01/package.json',import.meta.url));
const {chromium}=require('playwright');
const out=resolve(process.argv[2]);
const read=async n=>JSON.parse(await readFile(join(out,n),'utf8'));
const write=(n,v)=>writeFile(join(out,n),JSON.stringify(v,null,2)+'\n');
const digest=b=>createHash('sha256').update(b).digest('hex');
const ff=(tool,args)=>{
  const p=spawnSync(tool,args,{encoding:'utf8',timeout:240000,maxBuffer:16000000});
  if(p.error||p.status!==0)throw Error(tool+': '+(p.error??p.stderr));
  return p.stdout;
};
const files=new Map([['/',new URL('./index.html',import.meta.url)]]);
for(const [dir,names] of [['sol08',['page','renderer']],['sol03',['actor','geometry','motion','sets']],['sol02',['project','actions','schema']]])
  for(const name of names)files.set('/'+dir+'/'+name+'.mjs',new URL('../'+dir+'/'+name+'.mjs',import.meta.url));
for(const file of ['three.module.js','three.core.js'])files.set('/three/'+file,new URL('../sol01/node_modules/three/build/'+file,import.meta.url));
const bodies=new Map(await Promise.all([...files].map(async([url,path])=>[url,await readFile(path)])));
let bundle;
const server=createServer((req,res)=>{
  if(req.url==='/bundle.json'){res.writeHead(200,{'Content-Type':'application/json'}).end(JSON.stringify(bundle));return;}
  const b=bodies.get(req.url);
  if(!b){res.writeHead(404).end();return;}
  res.writeHead(200,{'Content-Type':req.url==='/'?'text/html':'text/javascript'}).end(b);
});
await new Promise(ok=>server.listen(0,'127.0.0.1',ok));
const origin='http://127.0.0.1:'+server.address().port;
const browser=await chromium.launch({headless:true,args:['--use-gl=angle','--use-angle=swiftshader','--enable-unsafe-swiftshader','--disable-dev-shm-usage']});
const page=await browser.newPage({viewport:{width:720,height:1280},deviceScaleFactor:1});
let pageError=null;
page.on('pageerror',e=>{pageError=String(e);console.error(pageError)});
await page.route('**/*',r=>r.request().url().startsWith(origin+'/')?r.continue():r.abort());
const load=async b=>{
  bundle=b;pageError=null;await page.goto(origin,{waitUntil:'load'});
  await page.waitForFunction(()=>typeof window.renderFrame==='function',{},{timeout:20000});
  assert.match(await page.evaluate(()=>window.glInfo),/SwiftShader/i);
};
const tmp=await mkdtemp(join(tmpdir(),'sol08-'));
try{
  for(const name of ['not-today','courier']){
    const base=await read(name+'-base-bundle.json'),n=base.project.frames;
    await load(base);
    const dir=join(tmp,name);await mkdir(dir);
    const start=performance.now(),trace=[],keySamples={};
    const keys=new Set(base.fragments.flatMap(x=>[x.start,Math.floor((x.start+x.end)/2),x.end-1]));
    for(const a of base.project.staging.actions)keys.add(Math.floor((a.start+a.end)/2));
    const keyIds=[...keys].sort((a,b)=>a-b);
    for(let f=0;f<n;f++){
      const sample=await page.evaluate(f=>window.renderFrame(f),f);
      const png=Buffer.from(sample.png,'base64');trace.push(sample.trace);
      await writeFile(join(dir,'f-'+String(f).padStart(4,'0')+'.png'),png);
      if(keys.has(f))keySamples[f]=digest(png);
      if(f%120===119)console.log(name+' '+(f+1)+'/'+n);
    }
    const mp4=join(out,name+'.mp4');
    ff('ffmpeg',['-v','error','-y','-framerate','24','-i',join(dir,'f-%04d.png'),
      '-c:v','libx264','-preset','fast','-crf','20','-pix_fmt','yuv420p','-movflags','+faststart',mp4]);
    const probe=JSON.parse(ff('ffprobe',['-v','error','-count_frames','-show_streams','-of','json',mp4])).streams[0];
    assert.deepEqual([probe.width,probe.height,probe.avg_frame_rate,+probe.nb_read_frames,probe.codec_name],[720,1280,'24/1',n,'h264']);
    const select=keyIds.map(f=>'eq(n,'+f+')').join('+');
    ff('ffmpeg',['-v','error','-y','-i',mp4,'-vf',"select='"+select+"',scale=144:256,tile=5x"+Math.ceil(keyIds.length/5)+':padding=4:margin=4',
      '-frames:v','1','-threads','1',join(out,name+'-contact-sheet.png')]);
    await write(name+'-trace.json',trace);
    const floors=trace.flatMap(t=>t.physical.flatMap(a=>a.feet.map(x=>x.sole)));
    const knee=trace.flatMap(t=>t.physical.flatMap(a=>a.feet.map(x=>x.knee)));
    const contacts=trace.flatMap(t=>t.physical.flatMap(a=>a.contacts.filter(c=>c&&c.weight>.95).map(c=>c.distance)));
    const visibility=trace.flatMap(t=>t.camera.visibility);
    let drift=0,kneeJump=0;
    for(let i=1;i<trace.length;i++)for(let j=0;j<trace[i].physical.length;j++){
      const a=trace[i-1].physical[j],b=trace[i].physical[j];
      for(let k=0;k<2;k++){
        if(a.feet[k].plant&&a.feet[k].plant===b.feet[k].plant)
          drift=Math.max(drift,Math.hypot(...a.feet[k].point.map((x,h)=>x-b.feet[k].point[h])));
        kneeJump=Math.max(kneeJump,Math.abs(a.feet[k].knee-b.feet[k].knee));
      }
    }
    const experiments=[];
    for(const variant of ['camera','light']){
      const b=await read(name+'-'+variant+'-bundle.json');await load(b);
      let changed=0;let samples=0;
      for(const f of keyIds){
        const q=await page.evaluate(f=>window.renderFrame(f),f);
        assert.deepEqual(q.trace.physical,trace[f].physical,'camera/light changed rig');
        assert.deepEqual(q.trace.parcel,trace[f].parcel,'camera/light changed parcel');
        if(digest(Buffer.from(q.png,'base64'))!==keySamples[f])changed++;
        samples++;
      }
      experiments.push({variant,samples,changed_pixels_frames:changed,motion_identical:true});
      assert.ok(changed>0,'creative edit had no pixel effect');
    }
    assert.equal(pageError,null);
    const flags=[];
    const clearance={};
    for(const t of trace.filter(x=>x.boardingProbe)){
      const p=t.boardingProbe;
      for(const solid of p.solids)for(const [part,b] of [['pelvis',p.pelvis],...p.legs.flatMap((leg,i)=>leg.map((b,j)=>[i+'-'+j,b]))]){
        if(solid.kind==='seat-pad'&&(part==='pelvis'||part.endsWith('-0')||part.endsWith('-2')))continue;
        const gap=boxSeparation(b,solid);
        if(!clearance[solid.kind]||gap<clearance[solid.kind].meters)clearance[solid.kind]={meters:gap,frame:t.f,part,solid:solid.name};
      }
    }
    if(Object.values(clearance).some(x=>x.meters<-.008))flags.push('boarding/seated geometry penetration in oriented-bounds probe');
    if(Math.min(...floors)<-.005)flags.push('floor penetration');
    if(drift>.005)flags.push('planted foot drift');
    if(Math.max(0,...contacts)>.10)flags.push('one or more requested full-weight contacts exceed 10 cm');
    if(visibility.some(x=>!x.inFrame||!x.clear))flags.push('some sampled attention markers not fully visible');
    await write(name+'-render-checks.json',{mode:'synthetic_role_choices',probe,seconds:(performance.now()-start)/1000,
      min_sole:Math.min(...floors),max_planted_drift:drift,max_knee_degrees:Math.max(...knee),max_knee_delta:kneeJump,
      contact_samples:contacts.length,max_contact_error:Math.max(0,...contacts),boarding_clearance:clearance,
      visibility_samples:visibility.length,visibility_in_frame:visibility.filter(x=>x.inFrame).length,
      visibility_clear:visibility.filter(x=>x.clear).length,review_flags:flags,experiments,
      physical_gate:'limited sampled diagnostics, not continuous collision simulation'});
    assert.ok(Math.min(...floors)>=-.005,'floor penetration');
    assert.ok(drift<=.005,'planted foot drift');
  }
}finally{await browser.close();await new Promise(ok=>server.close(ok));await rm(tmp,{recursive:true,force:true});}
