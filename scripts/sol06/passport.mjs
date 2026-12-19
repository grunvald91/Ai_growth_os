import {compileProject} from '../sol02/project.mjs';
import {actions} from '../sol02/actions.mjs';

let body='';
for await(const chunk of process.stdin){
  body+=chunk;
  if(Buffer.byteLength(body)>200000)throw new Error('Passport exceeds bridge limit');
}
const {passport, selected}=JSON.parse(body);
const project=compileProject(passport);
const doc=project.snapshot();
const byId=rows=>new Map(rows.map(row=>[row.id,row]));
const objects=byId(doc.world.objects);
const stage=byId(doc.staging.actions);
const tracks=project.tracks();
const frames=new Map();
const at=i=>{
  if(!frames.has(i))frames.set(i,project.frameAt(i));
  return frames.get(i);
};
const constraints={
  move:['actor_grounded'], pass:['actor_grounded','gate_open'],
  'set-gate':['exclusive_gate_openness'], pose:['pose_compatible_with_seating'],
  board:['actor_grounded','gate_open','seat_unoccupied','seat_reach_max_2m'],
  unboard:['actor_seated_here','gate_open','exit_reach_max_2m'],
  'attempt-start':['driver_seated_in_assembly','assembly_initially_off']
};
const actionSpec=a=>{
  const trace=project.actionBoundary(a.id);
  const related=Object.keys(trace.initial).map(id=>objects.get(id));
  return {action:a, performer:a.actor??a.driver??null,
    target_object:a.seat??a.gate??a.assembly??a.actor??null,
    initial_state:trace.initial, required_final_state:trace.target,
    object_geometry:related.map(({id,kind,size})=>({id,kind,size})),
    time:{start_frame:a.start,end_frame:a.end,fps:doc.fps},
    available_movements:a.gait?[a.type,a.gait]:[a.type],
    physical_constraints:{checks:constraints[a.type]??[],resource_claims:trace.claims}};
};
const makeSound=cue=>{
  const source=cue.source.kind==='object'?objects.get(cue.source.object):null;
  const action=cue.anchor.kind==='action'?stage.get(cue.anchor.action):null;
  const sample=source?at(cue.start).objects[source.id].position:null;
  // Seat/wearable offsets are local in SOL-02. Do not claim a measured socket transform.
  const pos=source?.kind==='seat'?sample.map((v,i)=>v+at(cue.start).objects[source.assembly].position[i]):
    source?.kind==='wearable'?null:sample;
  return {id:cue.id,asset:cue.asset,layer:cue.layer,gain:cue.gain,source:cue.source,
    material:cue.material??source?.material??null,
    time:{start_frame:cue.start,end_frame:cue.end,fps:doc.fps,seconds:cue.start/doc.fps},
    position:pos, position_source:pos?'sol02_state':null,anchor:cue.anchor,
    linked_action:action??null,timing_source:'sol02_resolved_timeline'};
};
const overlaps=(x,y)=>x.start<y.end&&y.start<x.end;
const pick=(rows,ids)=>rows.filter(r=>ids.has(r.id));
const scenes=new Set(selected.scene), motionScenes=new Set(selected.motion_scene),
  soundScenes=new Set(selected.sound_scene), actionIds=new Set(selected.action), soundIds=new Set(selected.sound_event);
const sceneIndex=pick(tracks.shots,new Set([...scenes,...motionScenes,...soundScenes]));
for(const shot of sceneIndex){
  if(motionScenes.has(shot.id)){
    for(const action of stage.values())if(overlaps(shot,action))actionIds.add(action.id);
  }
  if(soundScenes.has(shot.id)){
    for(const cue of tracks.sound)if(cue.layer==='effect'&&overlaps(shot,cue))soundIds.add(cue.id);
  }
}
process.stdout.write(JSON.stringify({
  fps:doc.fps,frames:doc.frames,
  ids:{object:[...objects.keys()],character:doc.world.objects.filter(o=>o.kind==='actor').map(o=>o.id),
    scene:tracks.shots.map(o=>o.id),speech:tracks.speech.map(o=>o.id),action:[...stage.keys()],sound_event:tracks.sound.map(o=>o.id)},
  world:at(0).objects,finalWorld:at(doc.frames-1).objects,
  projections:{actions:Object.fromEntries(pick([...stage.values()],actionIds).map(a=>[a.id,actionSpec(a)])),
    sounds:Object.fromEntries(pick(tracks.sound,soundIds).map(c=>[c.id,makeSound(c)])),
    boundaries:Object.fromEntries(pick(sceneIndex,scenes).map(shot=>[shot.id,{
      before:at(shot.start).objects,
      after:at(Math.min(shot.end,doc.frames-1)).objects,
    }])), catalog:Object.keys(actions).sort()}
}));
