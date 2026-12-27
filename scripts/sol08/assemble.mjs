import {readFile,writeFile} from 'node:fs/promises';
import {join} from 'node:path';
import assert from 'node:assert/strict';
import {assemble} from './compile.mjs';
import {doorSwing} from './kinematics.mjs';
import {compileProject} from '../sol02/project.mjs';
const out=process.argv[2];
const read=async n=>JSON.parse(await readFile(join(out,n),'utf8'));
const write=(n,v)=>writeFile(join(out,n),JSON.stringify(v,null,2)+'\n');
for(const name of ['not-today','courier','homecoming']){
  const plans=await Promise.all(['base','camera','light'].map(x=>read(name+'-'+x+'-plan.json')));
  const bundles=plans.map(assemble);
  for(const [i,b] of bundles.entries()){
    if(b.status!=='assembled'){await write(name+'-assembly-unsupported.json',b);throw Error(JSON.stringify(b));}
    await write(name+'-'+['base','camera','light'][i]+'-bundle.json',b);
  }
  const [base,camera,light]=bundles;
  assert.equal(base.motion_hash,camera.motion_hash);assert.equal(base.motion_hash,light.motion_hash);
  assert.notDeepEqual(base.project.camera,camera.project.camera);
  assert.notDeepEqual(camera.visual.locations,light.visual.locations);
  const c=compileProject(base.project),d=compileProject(camera.project),e=compileProject(light.project);
  for(let f=0;f<c.frames;f++){
    assert.deepEqual(c.frameAt(f).objects,d.frameAt(f).objects);
    assert.deepEqual(c.frameAt(f).objects,e.frameAt(f).objects);
  }
  const source=plans[0].passport;
  assert.deepEqual(base.project.dialogue.speech.map(x=>x.text),source.voiceover_text.split('\n'));
  assert.ok(base.project.staging.actions.every(x=>base.links[x.id]?.fragment_id));
  assert.deepEqual(base.project.world.objects.filter(x=>x.kind==='actor').map(x=>x.id),
    source.outline.entities.filter(x=>x.kind==='actor').map(x=>x.id));
  assert.deepEqual(c.frameAt(c.frames-1).objects,c.terminalState(),'Terminal state not shown');
  const corrupted=structuredClone(plans[0]);corrupted.roles['action.s2'].steps.pop();
  assert.equal(assemble(corrupted).status,'unsupported');
  const contradiction=structuredClone(plans[0]);
  contradiction.roles['semantic.s2'].after[0].value='contradictory-untyped-value';
  assert.equal(assemble(contradiction).status,'unsupported');
  if(name==='courier'){
    const a=base.project.staging.actions.find(x=>x.type==='parcel-transfer');
    assert.equal(c.frameAt(a.start).objects.parcel.holder,'courier');
    const end=c.actionBoundary(a.id).target.parcel;
    assert.equal(end.holder,'customer');
    assert.equal(end.grip,'transferred');
    assert.equal(c.frameAt(c.frames-1).objects.parcel.holder,'customer');
    assert.equal(c.frameAt(c.frames-1).objects.parcel.grip,'transferred');
    assert.ok(Array.from({length:a.end-a.start},(_,i)=>c.frameAt(a.start+i).objects.parcel).some(x=>x.grip==='shared_grip'&&x.grippers.length===2));
    const rel=base.project.staging.actions.find(x=>x.type==='parcel-release');
    const impact=c.actionBoundary(rel.id).target.parcel.position;
    assert.deepEqual(c.frameAt(rel.end).objects.parcel.position,impact,'Discontinuous catch');
    assert.equal(base.project.world.objects.filter(x=>x.id==='parcel').length,1);
  }
  await write(name+'-project.json',base.project);
  await write(name+'-assembly-checks.json',{mode:'synthetic',frames:c.frames,motion_hash:base.motion_hash,
    camera_edit_motion_unchanged:true,light_edit_motion_unchanged:true,exact_speech:true,unsupported_macro_rejected:true});
}

const courier=await read('courier-base-bundle.json');
for(let i=1;i<=3;i++){
  const plan=await read('paraphrase-'+i+'-plan.json'),b=assemble(plan);
  assert.equal(b.status,'assembled',JSON.stringify(b));
  assert.equal(b.motion_hash,courier.motion_hash,'Paraphrase changed the physical project');
}
await write('semantic-regression.json',{mode:'synthetic_role_choices',paraphrases:3,same_motion_hash:true,compound_unsupported:await read('unsupported.json'),third_story:'homecoming'});

const cta=assemble(await read('courier-cta-plan.json'));
assert.equal(cta.status,'assembled',JSON.stringify(cta));
assert.deepEqual(cta.project.staging,courier.project.staging);
assert.deepEqual(cta.project.camera,courier.project.camera);
assert.deepEqual(cta.visual.stumbles,courier.visual.stumbles);
const call=cta.project.dialogue.speech.find(x=>x.id==='line-cta'), profile=cta.visual.stumbles[0];
assert.equal(cta.links[call.id].after_fragment_id,'s2');
assert.equal(call.start,profile.launch);
assert.ok(call.end>profile.impact);
assert.equal(call.text,'Подпишись, чтобы узнать больше.');
const ctaProject=compileProject(cta.project), original=compileProject(courier.project);
for(let f=0;f<original.frames;f++)assert.deepEqual(ctaProject.frameAt(f).objects,original.frameAt(f).objects);
await write('courier-cta-bundle.json',cta);
await write('cta-regression.json',{text:call.text,after_fragment:'s2',voice:[call.start,call.end],
  launch:profile.launch,impact:profile.impact,all_object_frames_equal:true,...await read('courier-cta-cache.json')});

const addressed=[];
for(const fragment of ['s1','s2','s3','s5']){
  for(const field of ['steps','primitive']){
    const plan=await read('courier-base-plan.json');
    const role=plan.roles['action.'+fragment];
    const expected=role.steps.map(s=>s.action_id);
    if(field==='steps')delete role.steps;
    else role.steps[0].motion='stand';
    const result=assemble(plan);
    assert.equal(result.status,'unsupported');
    const repairs=field==='steps'?expected:[expected[0]];
    assert.deepEqual(result.unsupported.map(x=>x.action_id),repairs);
    for(const problem of result.unsupported){
      assert.equal(problem.scene,fragment);
      assert.equal(problem.fragment_id,fragment);
      assert.equal(problem.role,'action_animator');
      assert.equal(problem.repair_type,field==='primitive'?'replace_motion_selection':'add_motion_selection');
    }
    addressed.push(...result.unsupported);
  }
}
const compoundAddressing=[];
for(const [name,fragment,edit,wanted] of [
  ['missing-second-s4','s4',xs=>xs.pop(),[['s4-atom-2','missing_action']]],
  ['missing-second-s5','s5',xs=>xs.pop(),[['s5-atom-2','missing_action']]],
  ['missing-first-s4','s4',xs=>xs.shift(),[['s4-atom-1','missing_action']]],
  ['swapped','s4',xs=>xs.reverse(),[['s4-atom-1','wrong_order'],['s4-atom-2','wrong_order']]],
  ['duplicated','s5',xs=>xs.push({...xs[1]}),[['s5-atom-2','duplicate_action']]],
  ['extra','s4',xs=>xs.push({...xs[0],action_id:'unknown-atom'}),[['unknown-atom','extra_action']]],
  ['combined','s5',xs=>{xs.shift();xs[0].motion='stand';xs.push({...xs[0]});},[
    ['s5-atom-2','duplicate_action'],['s5-atom-1','missing_action'],['s5-atom-2','primitive_mismatch']]],
]){
  const plan=await read('courier-base-plan.json');
  edit(plan.roles['action.'+fragment].steps);
  const rolesBefore=structuredClone(plan.roles);
  const result=assemble(plan);
  assert.equal(result.status,'unsupported');
  assert.deepEqual(result.unsupported.map(x=>[x.action_id,x.code]),wanted);
  assert.ok(result.unsupported.every(x=>x.fragment_id===fragment&&x.role==='action_animator'&&x.repair_type));
  assert.deepEqual(plan.roles,rolesBefore);
  compoundAddressing.push({name,issues:result.unsupported});
}
await write('error-addressing.json',{previous_regressions:addressed,multi_action_regressions:compoundAddressing});


const doorProfiles=[];
for(const inside of [false,true])for(const opening of [false,true]){
  const samples=Array.from({length:101},(_,i)=>doorSwing(i/100,inside,opening));
  assert.equal(samples[0].sweep,0);
  assert.equal(samples.at(-1).sweep,1);
  assert.ok(samples.every((s,i)=>i===0||s.sweep>=samples[i-1].sweep-1e-12));
  assert.ok(samples.filter(s=>s.driven).every(s=>s.grip>.95));
  assert.ok(samples.filter(s=>s.coasting).every((s,i,coast)=>i<2||
    s.sweep-coast[i-1].sweep<=coast[i-1].sweep-coast[i-2].sweep+1e-12));
  doorProfiles.push({inside,opening,driven_samples:samples.filter(s=>s.driven).length,
    coast_samples:samples.filter(s=>s.coasting).length});
}
await write('door-profile-regression.json',doorProfiles);

const innerDoor=assemble(await read('door-inside-close-plan.json'));
assert.equal(innerDoor.status,'assembled',JSON.stringify(innerDoor));
const doorAction=innerDoor.project.staging.actions.find(a=>a.type==='set-gate'&&a.to==='closed');
assert.equal(innerDoor.visual.doorUse[doorAction.id].side,'inside');
await write('door-inside-close-base-bundle.json',innerDoor);
