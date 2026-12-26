import {readFile,writeFile} from 'node:fs/promises';
import {join} from 'node:path';
import assert from 'node:assert/strict';
import {assemble} from './compile.mjs';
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
