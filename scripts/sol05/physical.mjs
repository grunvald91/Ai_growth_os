/** Headless geometry/planted contact precheck before video services are installed. */
import {registerHooks} from 'node:module';
import {readFile,writeFile,mkdir} from 'node:fs/promises';
import {join} from 'node:path';
registerHooks({resolve(spec,ctx,next){return spec==='three'?
  {url:new URL('../sol01/node_modules/three/build/three.module.js',import.meta.url).href,shortCircuit:true}:next(spec,ctx);}});
const [{compileProject},{notToday,digitalWatchParameters},{validateTrace},{hinge,vec},{stance,gait},T]=await Promise.all([
  import('../sol02/project.mjs'),import('../sol03/story.mjs'),import('../sol03/checks.mjs'),
  import('../sol03/geometry.mjs'),import('../sol03/motion.mjs'),import('three')]);
const fixture=JSON.parse(await readFile(new URL('../sol02/fixtures/not-today.json',import.meta.url),'utf8'));
const watch=fixture.world.objects.find(x=>x.id==='wristwatch');
if(digitalWatchParameters(watch,{displayTime:'18:42'}).displayTime!=='18:42')throw new Error('Watch ignored its object setting');
for(const displayTime of ['25:00','9:00','09:60','09:00\n',900]){
  let rejected=false;try{digitalWatchParameters(watch,{displayTime});}catch(e){if(e instanceof TypeError)rejected=true;else throw e;}
  if(!rejected)throw new Error('Bad digital time was accepted');
}
const scene=notToday(compileProject(fixture));
const trace=Array.from({length:fixture.frames},(_,f)=>scene.setFrame(f));
const repeat=scene.setFrame(217);
const before=scene.car.wheels.map(w=>w.rotation.z);
scene.car.setTravel(.314);const rotated=scene.car.wheels.map(w=>w.rotation.z);
scene.car.setTravel(0);
const joint=hinge(new T.Group(),[3,1,2],Math.PI/2);
joint.set(1);
const a=vec(),b=vec(0,0,-2),move={id:'turned-walk',start:0,end:48,gait:'walk'};
const feet=gait(a,b,move,48,{startHeading:Math.PI/2,endHeading:Math.PI/2}).feet;
const rig={before,rotated,after:scene.car.wheels.map(w=>w.rotation.z),
  hingeMarker:joint.point([0,0,1]).toArray().map(x=>+x.toFixed(7)),
  rotatedGaitError:Math.max(...feet.map((foot,i)=>foot.at.distanceTo(stance(b,Math.PI/2,i===0?-1:1))))};
const result=validateTrace(trace,rig,repeat);
const out=process.argv[2]??'.';
await mkdir(out,{recursive:true});
await writeFile(join(out,'node-physics-trace.json'),JSON.stringify(trace));
await writeFile(join(out,'node-physics-report.json'),JSON.stringify(result,null,2));
console.log(JSON.stringify({issues:result.issues,checks:result.metrics}));
if(result.issues.length){
  // Authoring diagnostics only: never replace the committed choreography or pass a failed run.
  const tried=[];
  for(const trailForward of [.21,.25,.28])for(const trailPoleZ of [-.25,-.40,-.55,-.70])for(const trailPole of [.20,.45]){
    const alt=notToday(compileProject(fixture),{trailForward,trailPole,trailPoleZ});
    const rows=Array.from({length:fixture.frames},(_,f)=>alt.setFrame(f));
    const r=validateTrace(rows,rig,alt.setFrame(217));
    tried.push({trailForward,trailPole,trailPoleZ,issues:r.issues,boarding:r.metrics.boarding});
  }
  await writeFile(join(out,'node-physics-design-options.json'),JSON.stringify(tried,null,2));
  process.exitCode=1;
}
