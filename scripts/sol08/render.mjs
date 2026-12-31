import assert from 'node:assert/strict';
import {boxSeparation} from '../sol03/checks.mjs';
import {createServer} from 'node:http';
import {createRequire} from 'node:module';
import {readFile,writeFile,mkdir,mkdtemp,rm,rename,readdir,stat,utimes} from 'node:fs/promises';
import {join,resolve} from 'node:path';
import {tmpdir} from 'node:os';
import {spawnSync} from 'node:child_process';
import {createHash} from 'node:crypto';
const require=createRequire(new URL('../sol01/package.json',import.meta.url));
const {chromium}=require('playwright');
const out=resolve(process.argv[2]),traceOnly=process.argv.includes('--trace-only');
const single=process.argv[3]==='--project'?process.argv[4]:null;
const read=async n=>JSON.parse(await readFile(join(out,n),'utf8'));
const write=(n,v)=>writeFile(join(out,n),JSON.stringify(v,null,2)+'\n');
const digest=b=>createHash('sha256').update(b).digest('hex');
const ff=(tool,args)=>{
  const p=spawnSync(tool,args,{encoding:'utf8',timeout:240000,maxBuffer:16000000});
  if(p.error||p.status!==0)throw Error(tool+': '+(p.error??p.stderr));
  return p.stdout;
};
const files=new Map([['/',new URL('./index.html',import.meta.url)]]);
for(const [dir,names] of [['sol04',['face']],['sol08',['page','renderer','kinematics','review-camera','carry-clearance','watch-state']],['sol03',['actor','geometry','motion','sets']],['sol02',['project','actions','schema']]])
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
  bundle=b;pageError=null;await page.goto(origin,{waitUntil:'load',timeout:90000});
  await page.waitForFunction(()=>typeof window.renderFrame==='function',{},{timeout:90000});
  assert.match(await page.evaluate(()=>window.glInfo),/SwiftShader/i);
};
const tmp=await mkdtemp(join(tmpdir(),'sol08-'));
try{
  const failures=[];
  for(const name of single?[single]:['not-today','courier','homecoming','door-inside-close']){
    let base=await read(name+'-base-bundle.json');
    const n=base.project.frames;
    const encodeVideo=!traceOnly&&name!=='door-inside-close';
    await load(base);
    const carry=await page.evaluate(()=>window.carryReview);
    if(carry){
      await write(name+'-carry-clearance.json',carry);
      if(carry.status!=='accepted')throw Error(JSON.stringify({status:'staging_error',
        code:carry.code,collisions:carry.collisions.slice(0,12),grip:carry.grips}));
    }
    base=await page.evaluate(()=>window.physicalBundle);
    await write(name+'-physical-bundle.json',base);
    if(base.reviewCamera){
      const review=await page.evaluate(()=>window.visibilityReview);
      await write(name+'-visibility-review.json',review);
      if(review.status!=='accepted')throw Error(JSON.stringify({
        status:'staging_error',code:'camera_visibility',issues:review.issues.slice(0,30)
      }));
    }
    const dir=join(tmp,name);await mkdir(dir);
    // Opt-in to SOL-11's private, same-project lossless PNG checkpoint store.
    // The full geometry and camera visibility are still measured every time.
    const reuse=encodeVideo&&single&&process.argv.includes('--frame-cache');
    const frameCache=reuse?resolve(process.argv[process.argv.indexOf('--frame-cache')+1]):null;
    const frameStats={rendered:[],reused:[],from_prior:[],validated_reuse:[],validated_prior:[],sha256:{}};
    const implementationKey=reuse?digest(Buffer.concat([...bodies.values(),Buffer.from(browser.version()),
      Buffer.from(await page.evaluate(()=>window.glInfo))])):null;
    if(reuse)await mkdir(frameCache,{recursive:true});
    const priorKeys=reuse?new Set(await readdir(frameCache)):null;

    const start=performance.now(),trace=[],keySamples={};
    const keys=new Set(base.fragments.flatMap(x=>[x.start,Math.floor((x.start+x.end)/2),x.end-1]));
    for(const a of base.project.staging.actions)keys.add(Math.floor((a.start+a.end)/2));
    for(const c of base.measuredDialogue??[])if(c.actor){
      keys.add(Math.floor((c.start+c.end)/2));
      keys.add(c.end-1);
    }
    for(const x of base.visual.stumbles??[])
      for(const f of [x.start,x.launch-1,x.launch,Math.floor((x.launch+x.impact)/2),x.impact,x.settle,x.settle+8])
        keys.add(f);

    const keyIds=[...keys].sort((a,b)=>a-b);
    for(let f=0;f<n;f++){
      if(!encodeVideo)trace.push(await page.evaluate(f=>window.traceFrame(f),f));
      else{
        let sample,png;
        if(reuse){
          const finger=await page.evaluate(f=>window.fingerprintFrame(f),f);
          const key=digest(Buffer.from(implementationKey+finger.key));
          const path=join(frameCache,key+'.png'),receipt=path+'.sha256';
          try{
            const candidate=await readFile(path);
            if(digest(candidate)===await readFile(receipt,'utf8')){
              // Independently rerender one reused frame per picture revision.
              // A mismatch fails closed instead of silently reusing stale pixels.
              const fromPrior=priorKeys.has(key+'.png');
              if(frameStats.validated_reuse.length===0||fromPrior&&frameStats.validated_prior.length===0){
                const fresh=await page.evaluate(f=>window.renderFrame(f),f);
                if(!candidate.equals(Buffer.from(fresh.png,'base64')))
                  throw new Error('Frame cache verification mismatch');
                frameStats.validated_reuse.push(f);
                if(fromPrior)frameStats.validated_prior.push(f);
              }
              png=candidate;sample=finger;frameStats.reused.push(f);
              if(fromPrior)frameStats.from_prior.push(f);
              await utimes(path,new Date(),new Date());
            }
          }catch(e){if(e.code!=='ENOENT')throw e;}
          if(!png){
            sample=await page.evaluate(f=>window.renderFrame(f),f);
            png=Buffer.from(sample.png,'base64');
            const pending=path+'.pending';
            await writeFile(pending,png);await rename(pending,path);
            await writeFile(receipt,digest(png));frameStats.rendered.push(f);
          }
          frameStats.sha256[f]=digest(png);
        }else{
          sample=await page.evaluate(f=>window.renderFrame(f),f);
          png=Buffer.from(sample.png,'base64');
        }
        trace.push(sample.trace);
        await writeFile(join(dir,'f-'+String(f).padStart(4,'0')+'.png'),png);
        if(keys.has(f))keySamples[f]=digest(png);
      }
      if(f%120===119)console.log(name+' '+(f+1)+'/'+n);
    }
    if(reuse){
      await write(name+'-frame-cache.json',frameStats);
      // Bound private storage without discarding the current materialization.
      const files=(await readdir(frameCache)).filter(x=>/^[0-9a-f]{64}\.png$/.test(x));
      if(files.length>2000){
        const age=await Promise.all(files.map(async file=>[file,(await stat(join(frameCache,file))).mtimeMs]));
        age.sort((a,b)=>a[1]-b[1]);
        for(const [file] of age.slice(0,age.length-2000)){
          await rm(join(frameCache,file),{force:true});await rm(join(frameCache,file+'.sha256'),{force:true});
        }
      }
    }
    let probe=null;
    if(encodeVideo){
    const mp4=join(out,name+'.mp4');
    ff('ffmpeg',['-v','error','-y','-framerate','24','-i',join(dir,'f-%04d.png'),
      '-c:v','libx264','-preset','fast','-crf','20','-pix_fmt','yuv420p','-movflags','+faststart',mp4]);
    probe=JSON.parse(ff('ffprobe',['-v','error','-count_frames','-show_streams','-of','json',mp4])).streams[0];
    assert.deepEqual([probe.width,probe.height,probe.avg_frame_rate,+probe.nb_read_frames,probe.codec_name],[720,1280,'24/1',n,'h264']);
    const select=keyIds.map(f=>'eq(n,'+f+')').join('+');
    ff('ffmpeg',['-v','error','-y','-i',mp4,'-vf',"select='"+select+"',scale=144:256,tile=5x"+Math.ceil(keyIds.length/5)+':padding=4:margin=4',
      '-frames:v','1','-threads','1',join(out,name+'-contact-sheet.png')]);
    }
    await write(name+'-trace.json',trace);
    if(single){
      const recorded=trace.flatMap(t=>t.physical.flatMap(a=>a.feet));
      let plantedDrift=0;
      for(let f=1;f<trace.length;f++){
        for(const [i,actor] of trace[f].physical.entries()){
          const before=trace[f-1].physical[i];
          for(const [j,foot] of actor.feet.entries()){
            if(foot.plant&&foot.plant===before.feet[j].plant)
              plantedDrift=Math.max(plantedDrift,Math.hypot(...foot.point.map((x,k)=>x-before.feet[j].point[k])));
          }
        }
      }
      const floor=Math.min(...recorded.map(x=>x.sole));
      const support={max_planted_drift:plantedDrift,min_sole:floor,passed:plantedDrift<=.005&&floor>=-.005};
      await write(name+'-foot-support.json',support);
      if(!support.passed)throw Error(JSON.stringify({status:'staging_error',code:'foot_support',...support}));
      if(pageError)throw Error(pageError);
      continue;
    }
    const floors=trace.flatMap(t=>t.physical.flatMap(a=>a.feet.map(x=>x.sole)));
    const knee=trace.flatMap(t=>t.physical.flatMap(a=>a.feet.map(x=>x.knee)));
    const contacts=trace.flatMap(t=>t.physical.flatMap(a=>a.contacts.filter(c=>c&&c.weight>.95).map(c=>c.distance)));
    const visibility=trace.flatMap(t=>t.camera.visibility);
    let drift=0,kneeJump=0,kneePeak=null;
    for(let i=1;i<trace.length;i++)for(let j=0;j<trace[i].physical.length;j++){
      const a=trace[i-1].physical[j],b=trace[i].physical[j];
      for(let k=0;k<2;k++){
        if(a.feet[k].plant&&a.feet[k].plant===b.feet[k].plant)
          drift=Math.max(drift,Math.hypot(...a.feet[k].point.map((x,h)=>x-b.feet[k].point[h])));
        const delta=Math.abs(a.feet[k].knee-b.feet[k].knee);
        if(delta>kneeJump){kneeJump=delta;kneePeak={frame:i,actor:b.id,leg:k,previous:a.feet[k].knee,current:b.feet[k].knee,hip_from:a.hips,hip_to:b.hips};}
      }
    }
    const blocking=[],advisory=[];
    const experiments=[],cameraPixels={},cameraTraces={};
    for(const variant of encodeVideo?['camera','light']:[]){
      const b=await read(name+'-'+variant+'-bundle.json');await load(b);
      let changed=0;let samples=0;
      for(const f of keyIds){
        const q=await page.evaluate(f=>window.renderFrame(f),f);
        if(JSON.stringify(q.trace.physical)!==JSON.stringify(trace[f].physical)||JSON.stringify(q.trace.parcel)!==JSON.stringify(trace[f].parcel))blocking.push(variant+' edit changed motion at frame '+f);
        const pixels=digest(Buffer.from(q.png,'base64'));
        if(variant==='camera'){cameraPixels[f]=pixels;cameraTraces[f]=q.trace.camera;}
        else if(JSON.stringify(q.trace.camera)!==JSON.stringify(cameraTraces[f]))blocking.push('lighting edit changed camera at frame '+f);
        if(pixels!==(variant==='light'?cameraPixels[f]:keySamples[f]))changed++;
        samples++;
      }
      experiments.push({variant,samples,changed_pixels_frames:changed,motion_identical:true,compared_to:variant==='light'?'camera-only':'base'});
      if(!changed)blocking.push(variant+' edit had no pixel effect');
    }
    if(pageError!==null)blocking.push('browser reported an exception');
    const clearance={};
    for(const t of trace.filter(x=>x.boardingProbe)){
      const p=t.boardingProbe;
      for(const solid of p.solids)for(const [part,b] of [['pelvis',p.pelvis],...p.legs.flatMap((leg,i)=>leg.map((b,j)=>[i+'-'+j,b]))]){
        if(solid.kind==='seat-pad'&&(part==='pelvis'||part.endsWith('-0')||part.endsWith('-2')))continue;
        const gap=boxSeparation(b,solid);
        if(!clearance[solid.kind]||gap<clearance[solid.kind].meters)clearance[solid.kind]={meters:gap,frame:t.f,part,solid:solid.name};
      }
    }
    if(Object.values(clearance).some(x=>x.meters<-.008))blocking.push('boarding/seated geometry penetration in oriented-bounds probe');
    if(Math.min(...floors)<-.005)blocking.push('floor penetration');
    if(trace.some(t=>t.camera.collision))blocking.push('camera intersects opaque geometry');
    if(drift>.005)blocking.push('planted foot drift');
    if(kneeJump>20)advisory.push('knee frame-to-frame change exceeds 20 degrees');
    const parcelContacts=[],missingGrip=[],parcelClearance={};
    for(const t of trace.filter(x=>x.parcel)){
      const pp=t.parcel;
      for(const actor of t.physical){
        const full=actor.contacts.filter(c=>c?.kind==='parcel'&&c.weight>=.999);
        for(const c of full)parcelContacts.push({frame:t.f,actor:actor.id,distance:c.distance});
        if(['held','transferred'].includes(pp.grip)&&pp.holder===actor.id&&full.length!==2)
          missingGrip.push({frame:t.f,actor:actor.id,grip:pp.grip});
      }
      for(const a of t.parcelProbe.actors)for(const [part,b] of [['torso',a.torso],...a.palms.map((b,i)=>['palm-'+i,b]),...a.arms.map((b,i)=>['arm-'+i,b]),...a.fingers.map((b,i)=>['finger-'+i,b])]){
        const gap=boxSeparation(b,t.parcelProbe.box);
        if(!parcelClearance[part]||gap<parcelClearance[part].meters)parcelClearance[part]={meters:gap,frame:t.f,actor:a.id};
      }
    }
    const contactPeak=parcelContacts.reduce((p,c)=>!p||c.distance>p.distance?c:p,null);
    if(contactPeak&&contactPeak.distance>.03)blocking.push('full parcel grip exceeds 3 cm');
    if(missingGrip.length)blocking.push('missing mandatory two-hand grip');
    if(Object.values(parcelClearance).some(x=>x.meters<-.008))blocking.push('parcel penetration into hand, arm or torso');
    // All obligatory semantic contacts must have actual frame evidence. The
    // toe marker measures the distance to the obstacle volume, not a string.
    const actionChecks=[];
    const last=trace.at(-1),parcelId=last.parcel?.id;
    const finalExpected=parcelId?base.semantic.snapshots[base.fragments.at(-1).fragment_id].after[parcelId+'|holder']:null;
    const finalHolder=parcelId?{expected:finalExpected,actual:last.parcel.holder,grip:last.parcel.grip,grippers:last.parcel.grippers,helpers:last.parcel.helpers}:null;
    if(finalHolder&&(finalHolder.actual!==finalExpected||finalHolder.grip!=='transferred'||finalHolder.grippers.length!==1||finalHolder.grippers[0]!==finalExpected))
      blocking.push('terminal parcel ownership not delivered');
    const flightChecks=[];
    for(const a of base.project.staging.actions.filter(a=>a.type==='parcel-release')){
      const prev=trace[a.start-1].parcel.center,prev2=trace[a.start-2].parcel.center;
      const actual=trace[a.start].parcel.center;
      const launchError=Math.hypot(...actual.map((x,i)=>x-(2*prev[i]-prev2[i])));
      let maxBallisticError=0;
      for(let f=a.start;f<=a.end;f++){
        const expected=a.launch_position.map((x,i)=>x+a.launch_velocity[i]*(f-a.start)/24+(i===1?-4.905*((f-a.start)/24)**2:0));
        maxBallisticError=Math.max(maxBallisticError,Math.hypot(...expected.map((x,i)=>x-trace[f].parcel.center[i])));
      }
      const passed=launchError<=.03&&maxBallisticError<=.002;
      flightChecks.push({action_id:a.id,launch_position_error:launchError,ballistic_position_error_including_impact:maxBallisticError,passed});
      if(!passed)blocking.push('discontinuous release or free flight '+a.id);
    }
    const watchId=Object.keys(base.visual.props).find(x=>base.visual.props[x].kind==='watch');
    const watchReadout=watchId?{expected:base.semantic.initial[watchId+'|clock'],samples:trace.filter(t=>t.watch_readout!==null).map(t=>t.watch_readout),
      mismatches:trace.filter(t=>{
        const f=base.fragments.find(x=>x.start<=t.f&&t.f<x.end);
        const expected=f?base.semantic.snapshots[f.fragment_id].after[watchId+'|clock']:base.semantic.initial[watchId+'|clock'];
        return t.watch_state!==expected||(t.watch_readout!==null&&t.watch_readout!==expected);
      }).map(t=>t.f)}:null;
    if(watchReadout&&(!watchReadout.samples.length||watchReadout.mismatches.length))blocking.push('watch readout differs from typed state');
    const intervalsOf=(rows,test)=>{
      const intervals=[];
      for(const row of rows.filter(test)){
        const last=intervals.at(-1);
        if(last?.end===row.frame)last.end++;
        else intervals.push({start:row.frame,end:row.frame+1});
      }
      return intervals.map(({start,end})=>({start,end,frames:end-start,seconds:(end-start)/24}));
    };
    const summary=rows=>{
      const covered=rows.filter(x=>x.clear).length;
      const occlusions=intervalsOf(rows,x=>!x.clear);
      return {samples:rows.length,visible_frames:covered,visible_fraction:rows.length?covered/rows.length:0,
        occlusions,longest_occlusion_seconds:Math.max(0,...occlusions.map(x=>x.seconds))};
    };
    const shots=[];
    for(const t of trace){
      const last=shots.at(-1);
      if(last?.id===t.camera.shot_id){last.end++;continue;}
      shots.push({id:t.camera.shot_id,start:t.f,end:t.f+1});
    }
    for(const shot of shots){
      shot.seconds=(shot.end-shot.start)/24;
      if(shot.seconds<.7)blocking.push('unmotivated short shot '+shot.id+' at '+shot.start);
    }
    const catchShots=(base.visual.stumbles??[]).map(x=>{
      const frames=trace.slice(x.shotStart,x.end);
      const ids=[...new Set(frames.map(t=>t.camera.shot_id))];
      const cameraPoses=new Set(frames.map(({camera:c})=>JSON.stringify([c.position,c.target,c.fov])));
      const gaps=trace.slice(x.launch,x.impact).map(t=>({frame:t.f,gap_px:t.camera.composition.flightGap}));
      const separated=gaps.filter(t=>t.gap_px>=4);
      const passed=ids.length===1&&cameraPoses.size===1&&separated.length>=2;
      if(!passed)blocking.push('stumble shot continuity or screen separation');
      return {start:x.shotStart,contact:x.start,launch:x.launch,impact:x.impact,settle:x.settle,end:x.end,shot_ids:ids,
        camera_poses:cameraPoses.size,flight_separation:gaps,separated_frames:separated.length,passed};
    });
    const doorChecks=[];
    for(const a of base.project.staging.actions.filter(a=>a.type==='set-gate')){
      const frames=trace.slice(a.start,a.end).filter(t=>t.doors[a.gate]);
      if(!frames.length)continue;
      const expected=a.to==='open'?1:0;
      const driven=frames.filter(t=>t.doors[a.gate].driven);
      const drivenErrors=driven.map(t=>t.physical.flatMap(p=>p.contacts).find(c=>c?.kind==='handle'&&c.weight>.95)?.distance??1);
      const maxDrivenError=Math.max(0,...drivenErrors);
      const passed=driven.length>=6&&maxDrivenError<=.03&&
        Math.abs(frames.at(-1).doors[a.gate].fraction-expected)<1e-8;
      if(!passed)blocking.push('door panel moved without a valid driving contact '+a.id);
      doorChecks.push({action:a.id,inside:frames[0].doors[a.gate].inside,opening:a.to==='open',
        driven_frames:driven.map(x=>x.f),coasting_frames:frames.filter(t=>t.doors[a.gate].coasting).map(x=>x.f),maxDrivenError,passed});
    }
    const establishing=name==='not-today'?summary(trace.slice(0,24).map(t=>({frame:t.f,
      clear:t.camera.composition.actionVisible&&t.camera.composition.head.margin>.025&&
        t.camera.composition.door?.margin>-.05}))):null;
    if(establishing&&(establishing.visible_fraction<.8||establishing.longest_occlusion_seconds>.4))
      blocking.push('opening shot does not establish the actor at the door');
    const compositionChecks=[];
    const markerChecks=[];
    for(const atom of Object.values(base.semantic.atoms).flat()){
      const intervals=base.project.staging.actions.filter(a=>base.links[a.id]?.action_id===atom.action_id);
      const samples=trace.filter(t=>intervals.some(a=>a.start<=t.f&&t.f<a.end));
      const markers=new Map();
      for(const t of samples)for(const m of t.keyEvents.filter(x=>x.action_id===atom.action_id)){
        if(!markers.has(m.marker))markers.set(m.marker,[]);
        const rows=markers.get(m.marker),existing=rows.at(-1);
        if(existing?.frame===t.f)existing.clear||=m.clear&&m.inFrame;
        else rows.push({frame:t.f,clear:m.clear&&m.inFrame});
      }
      if(!markers.size)blocking.push('no key marker for '+atom.action_id);
      const required=atom.action_type==='observe_time'?['dial-0']:
        atom.action_type==='trip_on'?['toe','obstacle','actor']:
        ['open_gate','close_gate'].includes(atom.action_type)?(atom.action_type==='close_gate'&&base.visual.props[atom.target_id]?.kind==='car'?['handle']:['actor','handle']):
        atom.action_type==='failed_ignition'?['actor','ignition','steering']:
        atom.action_type==='react_failure'?['actor','face','facepalm']:
        atom.action_type==='handover_prop'?['parcel',...([atom.actor_id,atom.receiver_id].flatMap(a=>[a+'-hand-0',a+'-hand-1']))]:
        atom.action_type==='catch_prop'?['parcel',atom.actor_id+'-hand-0',atom.actor_id+'-hand-1']:
        atom.action_type==='release_prop'?['parcel']:['actor'];
      for(const name of new Set([...required,...markers.keys()])){
        const rows=markers.get(name)??[],clear=rows.filter(x=>x.clear).length;
        let streak=0,longest=0,prev=-10;
        for(const r of rows){streak=r.clear?(r.frame<=prev+1?streak+1:1):0;prev=r.frame;longest=Math.max(longest,streak);}
        const stats=summary(rows);
        const center=rows[Math.floor(rows.length/2)]?.frame;
        const contactWindow=rows.filter(r=>Math.abs(center-r.frame)<=1);
        const short=rows.length<10;
        const passed=name.startsWith('dial-')?longest>=12&&stats.visible_fraction>=.8:
          short?contactWindow.some(r=>r.frame===center&&r.clear)&&contactWindow.filter(r=>r.clear).length>=Math.min(2,contactWindow.length):
          stats.visible_fraction>=.8&&stats.longest_occlusion_seconds<=.4;
        markerChecks.push({action_id:atom.action_id,marker:name,...stats,clear,longest,
          contact_window:contactWindow,passed});
        if(!passed)blocking.push('key action not readable: '+atom.action_id+' '+name);
      }
      const main=['open_gate','close_gate','cross_in','cross_out','trip_on','release_prop','catch_prop','regain_balance',
        'failed_ignition','react_failure','handover_prop'].includes(atom.action_type);
      if(main){
        const motivatedInsert=atom.action_type==='failed_ignition'||
          atom.action_type==='close_gate'&&base.visual.props[atom.target_id]?.kind==='car';
        const content=motivatedInsert?samples.filter(t=>t.keyEvents.some(m=>m.marker!=='actor')):samples;
        const rows=content.map(t=>({frame:t.f,clear:t.camera.composition.actionVisible}));
        const stats=summary(rows);
        const phases=['start','preparation','contact','development','completion','reaction'].map((phase,i)=>{
          const at=samples[Math.floor((samples.length-1)*i/5)],c=at.camera.composition;
          return {phase,frame:at.f,visible:c.actionVisible,subject_px:[c.subject.width,c.subject.height],
            border_margin:c.subject.margin,head_margin:c.head.margin};
        });
        const passed=rows.length<10?Boolean(rows[Math.floor(rows.length/2)]?.clear):
          stats.visible_fraction>=.8&&stats.longest_occlusion_seconds<=.4;
        const chest=summary(samples.map(t=>({frame:t.f,clear:t.camera.composition.actor.find(m=>m.marker==='chest').clear})));
        compositionChecks.push({action:atom.action_type,action_id:atom.action_id,...stats,chest,phases,passed});
        if(!passed)blocking.push('composition not readable: '+atom.action_id+' '+atom.action_type);
      }
      for(const contact of atom.contacts){
        let distances=[];
        for(const t of samples){
          const a=t.physical.find(x=>x.id===contact.actor_id);
          if(contact.kind==='foot_obstacle'&&t.toeDistance!==null)distances.push(t.toeDistance);
          else if(contact.kind==='seat'&&a?.boarding&&t.boardingProbe){
            const gaps=t.boardingProbe.solids.filter(s=>s.kind==='seat-pad').map(s=>Math.abs(boxSeparation(t.boardingProbe.pelvis,s)));
            if(gaps.length)distances.push(Math.min(...gaps));
          }
          else if(a){
            const name=['grasp_both','catch_both','shared_grip'].includes(contact.kind)?'parcel':contact.kind;
            if(contact.kind==='shared_grip'&&t.parcel?.grip!=='shared_grip')continue;
            for(const c of a.contacts.filter(c=>c?.kind===name&&c.weight>.95))distances.push(c.distance);
          }
        }
        const isFoot=contact.kind==='foot_obstacle',parcelKind=['grasp_both','catch_both','shared_grip'].includes(contact.kind);
        const error=distances.length?(isFoot?Math.min(...distances):Math.max(...distances)):null;
        const passed=error!==null&&error<=(parcelKind ? .03 : isFoot ? .025 : .03);
        actionChecks.push({action_id:atom.action_id,...contact,samples:distances.length,error,passed});
        if(!passed)blocking.push('mandatory contact failed: '+atom.action_id+' '+contact.kind+' '+contact.actor_id);
      }
    }
    let ctaComparison=null;
    if(name==='courier'){
      const variant=await read('courier-cta-bundle.json');
      await load(variant);
      const mismatches=[];let checked=0;
      for(const x of catchShots)for(let f=x.start;f<x.end;f++){
        const frame=await page.evaluate(f=>window.traceFrame(f),f);
        checked++;
        for(const key of ['physical','parcel','camera','actions'])
          if(JSON.stringify(frame[key])!==JSON.stringify(trace[f][key]))mismatches.push({field:key,frame:f});
      }
      ctaComparison={...await read('cta-regression.json'),render_samples:checked,mismatches,passed:!mismatches.length};
      if(mismatches.length)blocking.push('CTA modified the rendered interaction');
    }
    const report={cta_comparison:ctaComparison,shots,catch_shots:catchShots,door_checks:doorChecks,establishing,composition_checks:compositionChecks,mode:traceOnly?'synthetic_role_choices_trace_only':'synthetic_role_choices',probe,seconds:(performance.now()-start)/1000,
      min_sole:Math.min(...floors),max_planted_drift:drift,max_knee_degrees:Math.max(...knee),max_knee_delta:kneeJump,knee_peak:kneePeak,
      contact_samples:contacts.length,max_contact_error:Math.max(0,...contacts),boarding_clearance:clearance,
      parcel_full_contact_samples:parcelContacts.length,parcel_max_contact:contactPeak,missing_grip:missingGrip,parcel_clearance:parcelClearance,
      terminal_holder:finalHolder,flight_checks:flightChecks,watch_readout:watchReadout,action_contact_checks:actionChecks,key_visibility:markerChecks,
      visibility_samples:visibility.length,visibility_in_frame:visibility.filter(x=>x.inFrame).length,
      visibility_clear:visibility.filter(x=>x.clear).length,blocking,advisory,experiments,accepted:blocking.length===0,
      physical_gate:'frame-sampled oriented bounds, contact and visibility checks; not continuous collision simulation'};
    await write(name+'-render-checks.json',report);
    if(blocking.length)failures.push({name,blocking});

  }
  if(!single){
  const previous={commit:'f7a190d595297d7df687d17d72f9d30e8b1ddeba',
    artifact:'https://github.com/grunvald91/Ai_growth_os/actions/runs/51988206950/artifacts/17928701199',
    homecoming_open_chest:{visible_fraction:29/48,occlusion_frames:19},
    courier_review_cut_frames:[108,115,123],courier_full_grip_max_m:2.220446049250313e-16};
  const home=await read('homecoming-render-checks.json'),courier=await read('courier-render-checks.json');
  const first=await read('not-today-render-checks.json');
  await write('staging-comparison.json',{previous,current:{
    homecoming_open_chest:home.composition_checks.find(x=>x.action==='open_gate')?.chest,
    courier_catch_shots:courier.catch_shots,courier_full_grip_max_m:courier.parcel_max_contact?.distance,
    not_today_first_second:first.establishing}});
  await write('acceptance.json',{trace_only:traceOnly,accepted:failures.length===0,failures});
  assert.equal(failures.length,0,JSON.stringify(failures));
  }
}finally{await browser.close();await new Promise(ok=>server.close(ok));await rm(tmp,{recursive:true,force:true});}
