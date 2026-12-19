import assert from 'node:assert/strict';
import {readFile,writeFile} from 'node:fs/promises';
import {fileURLToPath,pathToFileURL} from 'node:url';
import {confirmedFootFall} from '../sol03/checks.mjs';

const clamp=(x,lo=0,hi=1)=>Math.max(lo,Math.min(x,hi));
const distance=(a,b)=>Math.hypot(...a.map((v,i)=>v-b[i]));
const xyz=p=>Array.isArray(p)&&p.length===3&&p.every(Number.isFinite);
const point=(p,label)=>{assert.ok(xyz(p),label);return p;};
const normalize=(p,fallback)=>{const l=Math.hypot(...p);return l<1e-6?fallback:p.map(a=>a/l);};
const sameClock=(fps,frames)=>{assert.ok(Number.isInteger(fps)&&fps>0&&fps<=120);assert.ok(Number.isInteger(frames)&&frames>0&&frames<=18000);};
const effectsFromContact={
  'house-latch':['house-latch','wood',.75],
  'door-jamb-close':['house-door-close','wood',.78],
  'car-latch':['car-latch','metal',.78],
  'car-handle-pull':['car-handle-pull','metal',.58],
  'door-sill-close':['car-door-close','metal',1],
  'seat-contact':['seat-contact','fabric',.8],
  'ignition-turn':['key-turn','metal',.82],
};

export function assertApprovedPictureTrace(traces,approved) {
  assert.equal(traces.length,approved.length,'Accepted picture frame count changed');
  for(const [f,row] of traces.entries()){
    const {acoustic,...original}=row;
    assert.deepEqual(original,approved[f],'Accepted motion/camera/face changed at frame '+f);
  }
}

export function assertApprovedGait(traces,approved) {
  assert.equal(traces.length,approved.length,'Accepted frame count changed');
  const keys=['hero','car','feet','gait','flight','speed','acceleration','leanAngle','wheelAngles'];
  let checked=0;
  for(const [f,row] of traces.entries()){
    if(!approved[f].gait&&!row.gait)continue;
    for(const k of keys)assert.deepEqual(row[k],approved[f][k],`Accepted gait changed: ${k} at frame ${f}`);
    checked++;
  }
  assert.ok(checked>80,'Approved gait comparison did not cover walking and running');
  return checked;
}

/** Smooth the listener transform over two frames on either side of the edit.
 * Retain the actual sampled camera separately for checking. "inside" is
 * crossfade automation, not an invented physical camera translation. */
export function listenerAutomation(traces){
  return traces.map((t,f)=>{
    const raw=t.acoustic?.listener;
    assert.ok(raw&&['street','cabin'].includes(raw.zone),'Missing acoustic listener at frame '+f);
    const position=[0,0,0],right=[0,0,0];
    let inside=0,n=0;
    for(let d=-2;d<=2;d++){
      const s=traces[clamp(f+d,0,traces.length-1)].acoustic?.listener;
      const weight=3-Math.abs(d);
      point(s?.position,'Invalid listener position');point(s.right,'Invalid camera right');
      for(let j=0;j<3;j++){position[j]+=s.position[j]*weight;right[j]+=s.right[j]*weight;}
      inside+=weight*(s.zone==='cabin'?1:0);n+=weight;
    }
    return {position:position.map(a=>a/n),right:normalize(right,raw.right),
      zone:raw.zone,inside:inside/n,rawPosition:raw.position,rawRight:raw.right};
  });
}

function spans(length,active){
  const out=[];
  let start=null;
  for(let f=0;f<=length;f++){
    if(f<length&&active(f)){if(start===null)start=f;}
    else if(start!==null){out.push([start,f]);start=null;}
  }
  return out;
}

/** Compiles stage observations and decoded speech times into a render-neutral
 * audio plan. All contact anchors are actual sampled frames, not a second
 * staging script or the placeholder sound cues from SOL-02. */
export function deriveAudioCues({traces,events,speech,project}) {
  const {fps,frames}=project;
  sameClock(fps,frames);
  assert.equal(traces.length,frames,'Acoustic replay discarded frames');
  assert.equal(events.fps,fps,'Contact journal clock differs from world');
  assert.equal(speech.fps,fps,'Decoded speech clock differs from world');
  assert.equal(speech.durationFrames,frames,'Decoded speech duration differs from world');
  assert.ok(Array.isArray(events.events)&&Array.isArray(speech.lines));
  assert.ok(Number.isInteger(speech.sampleRate)&&speech.sampleRate>0);
  for(const [f,t] of traces.entries())assert.equal(t.frame,f);
  const listenerFrames=listenerAutomation(traces);
  const contactJournal=[],cues=[];
  const place=(f,name)=>point(traces[f]?.acoustic?.emitters[name],f+': missing world emitter '+name);
  const add=(kind,frame,props={})=>{
    if(frame===frames)return;
    const {position=null,endFrame,source='animation',gain=1,emitter,marker=false,...meta}=props;
    assert.ok(Number.isInteger(frame)&&frame>=0&&frame<frames,kind+': invalid cue frame');
    if(endFrame!==undefined)assert.ok(Number.isInteger(endFrame)&&endFrame>frame&&endFrame<=frames,kind+': invalid span');
    if(position!==null)point(position,kind+': invalid world emitter');
    const listener=listenerFrames[frame];
    const rel=position&&position.map((v,i)=>v-listener.position[i]);
    const d=rel&&Math.hypot(...rel);
    const spatial=rel?{distance:d,pan:clamp(rel.reduce((a,v,i)=>a+v*listener.right[i],0)/Math.max(.5,d),-1,1)}:null;
    const trajectory=emitter&&endFrame?Array.from({length:endFrame-frame},(_,i)=>
      ({position:place(frame+i,emitter),activity:traces[frame+i].gait==='run'?traces[frame+i].speed:null})):undefined;
    cues.push({id:[kind,meta.lineId??meta.object??meta.actor??'',meta.foot??'',String(frame)].filter(Boolean).join(':'),
      kind,frame,...(endFrame!==undefined&&{endFrame}),position,listener,spatial,source,gain,marker,
      ...(emitter&&{emitter}),...(trajectory&&{trajectory}),...meta});
  };

  const sourceJournal=events.events.filter(e=>e.kind!=='foot-plant');
  assert.deepEqual(sourceJournal,traces.flatMap(t=>t.events.map(e=>({frame:t.frame,...e,seconds:t.frame/fps}))),
    'Contact journal differs from original trace of latch, seat or ignition');
  for(const e of sourceJournal){
    const mapping=effectsFromContact[e.kind];
    if(!mapping)continue; // steering is a held grip, not a verified impact.
    const [kind,material,gain]=mapping;
    if(e.distance!==undefined)assert.ok(e.distance<=.042,'Contact cue has no verified touch: '+e.kind);
    if(e.gap!==undefined)assert.ok(e.gap<=.012,'Seat cue has no verified contact');
    add(kind,e.frame,{source:'contact',position:e.location,object:e.object,actor:e.actor,
      material,gain,trigger:e.kind});
  }
  for(const [f,t] of traces.entries())for(let i=0;i<t.feet.length;i++){
    const heel=confirmedFootFall(traces,f,i);
    if(!heel)continue;
    contactJournal.push({...heel,seconds:f/fps});
    const gait=t.gait??traces[f-1]?.gait;
    add('footstep',f,{source:'contact',position:heel.location,gain:heel.surface==='car-floor'?.45:gait==='run'?.83:.67,
      foot:heel.foot,surface:heel.surface,actor:heel.actor,gait,trigger:'foot-plant'});
  }
  assert.deepEqual(events.events.filter(e=>e.kind==='foot-plant'),contactJournal,
    'Contact output must use confirmed physical plants; never mix legacy marker-ID changes');

  const gates=Object.keys(traces[0].acoustic?.gates??{});
  for(const gate of gates){
    const values=traces.map(t=>t.acoustic.gates[gate]);
    const isVehicle=Boolean(values[0].assembly);
    for(const [frame,endFrame] of spans(frames,f=>f>0&&
      Math.abs(values[f].angle)-Math.abs(values[f-1].angle)>1e-6)){
      add(isVehicle?'car-door-open':'house-door-open',frame,{endFrame,position:place(frame,gate),
        emitter:gate,object:gate,gain:isVehicle?.59:.49,material:isVehicle?'metal':'wood',trigger:'positive-hinge-travel'});
    }
  }

  const watch=traces.find(t=>t.acoustic.watchPresented>=.72);
  if(watch)add('watch-sting',watch.frame,{source:'score',object:'wristwatch',gain:.58,trigger:'wrist-presentation'});
  for(const [f,endFrame] of spans(frames,i=>traces[i].gait==='run'&&traces[i].speed>.5)){
    add('run-breath',f,{endFrame,position:place(f,'hero'),emitter:'hero',actor:'hero',gain:.44,trigger:'gait-speed'});
    add('run-cloth',f,{endFrame,position:place(f,'hero'),emitter:'hero',actor:'hero',material:'fabric',gain:.37,trigger:'gait-speed'});
  }
  for(const action of project.staging.actions.filter(a=>a.type==='board')){
    const moves=i=>i>0&&traces[i].actions.includes(action.id)&&
      distance(traces[i].hero,traces[i-1].hero)>.002;
    const observed=spans(frames,moves);
    if(observed.length){
      const f=observed[0][0],endFrame=observed.at(-1)[1];
      add('board-cloth',f,{endFrame,position:place(f,action.actor),emitter:action.actor,actor:action.actor,
        material:'fabric',gain:.49,trigger:'board-pelvis-motion'});
    }
  }

  const starterFails=[];
  for(const key of sourceJournal.filter(e=>e.kind==='ignition-turn')){
    const failure=traces.find(t=>t.frame>key.frame&&traces[t.frame-1].power==='starting'&&t.power==='off');
    const actual=traces[key.frame].power==='starting'&&failure;
    if(actual){
      add('starter',key.frame,{endFrame:failure.frame,position:place(key.frame,key.object),emitter:key.object,
        object:key.object,gain:.81,trigger:'ignition-contact-to-start-failure'});
      add('starter-decay',failure.frame,{position:place(failure.frame,key.object),object:key.object,gain:.69,
        trigger:'starter-off'});
      starterFails.push(failure.frame);
    }
  }
  const lines=[...speech.lines].sort((a,b)=>a.startSample-b.startSample);
  for(const l of lines){
    assert.ok(Number.isSafeInteger(l.startSample)&&Number.isSafeInteger(l.endSample)&&l.startSample>=0&&
      l.endSample>l.startSample&&l.endSample<=Math.round(frames/fps*speech.sampleRate),'Invalid PCM dialogue range');
    assert.equal(l.startFrame,Math.floor(l.startSample*fps/speech.sampleRate),'Speech start must follow decoded PCM');
    assert.equal(l.endFrameExclusive,Math.ceil(l.endSample*fps/speech.sampleRate),'Speech end must follow decoded PCM');
    add('dialogue',l.startFrame,{source:'speech',marker:true,endFrame:l.endFrameExclusive,startSample:l.startSample,
      endSample:l.endSample,lineId:l.lineId,speaker:l.speaker,actor:l.actor});
  }
  const lastActor=lines.filter(l=>Boolean(l.actor)).at(-1);
  const lastFailure=starterFails.at(-1);
  if(lastActor){
    if(lastFailure!==undefined&&lastActor.startFrame>lastFailure)
      add('final-pause',lastFailure,{endFrame:lastActor.startFrame,marker:true,trigger:'failure-before-decoded-line'});
    add('comic-sting',lastActor.endFrameExclusive,{source:'score',gain:.61,trigger:'decoded-actor-line-end'});
  }

  add('street-ambience',0,{endFrame:frames,gain:.32,trigger:'world-opening'});
  for(const [f,endFrame] of spans(frames,i=>listenerFrames[i].inside>0)){
    add('cabin-ambience',f,{endFrame,gain:.26,trigger:'listener-enters-acoustic-cabin'});
  }
  add('score-bed',0,{source:'score',endFrame:lastFailure??frames,gain:.45,trigger:'world-opening-to-attempt-result'});

  return {version:1,fps,frames,listenerFrames,cues:cues.sort((a,b)=>a.frame-b.frame||a.id.localeCompare(b.id,'en')),
    contactJournal};
}

async function main(args){
  const flags=Object.create(null);
  for(let i=0;i<args.length;i+=2){
    assert.ok(['--trace','--events','--speech','--project','--baseline-trace','--baseline-gait','--out'].includes(args[i])&&
      args[i+1]&&!flags[args[i]],'Usage: cues.mjs --trace FILE --events FILE --speech FILE --out FILE [--project FILE] [--baseline-trace FILE]');
    flags[args[i]]=args[i+1];
  }
  for(const k of ['--trace','--events','--speech','--out'])assert.ok(flags[k],'Missing '+k);
  const read=async p=>JSON.parse(await readFile(p,'utf8'));
  const [traces,events,speech,project]=await Promise.all([
    read(flags['--trace']),read(flags['--events']),read(flags['--speech']),
    read(flags['--project']??fileURLToPath(new URL('../sol02/fixtures/not-today.json',import.meta.url))),
  ]);
  if(flags['--baseline-trace'])assertApprovedPictureTrace(traces,await read(flags['--baseline-trace']));
  const plan=deriveAudioCues({traces,events,speech,project});
  if(flags['--baseline-gait'])plan.approvedGaitFrames=assertApprovedGait(traces,await read(flags['--baseline-gait']));
  await writeFile(flags['--out'],JSON.stringify(plan,null,2)+'\n');
  process.stdout.write('SOL-05 observed cues: '+plan.cues.length+'; verified foot plants: '+plan.contactJournal.length+'\n');
}
if(process.argv[1]&&pathToFileURL(process.argv[1]).href===import.meta.url)await main(process.argv.slice(2));

