import {readFile,writeFile} from 'node:fs/promises';
import {join} from 'node:path';
import assert from 'node:assert/strict';
import {assemble} from './compile.mjs';
import {compileProject} from '../sol02/project.mjs';
const out=process.argv[2];
const read=async n=>JSON.parse(await readFile(join(out,n),'utf8'));
const write=(n,v)=>writeFile(join(out,n),JSON.stringify(v,null,2)+'\n');
for(const name of ['not-today','courier']){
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
  const corrupted=structuredClone(plans[0]);corrupted.roles['action.s2'].steps.pop();
  assert.equal(assemble(corrupted).status,'unsupported');
  if(name==='courier'){
    const a=base.project.staging.actions.find(x=>x.type==='parcel-transfer');
    assert.equal(c.frameAt(a.start).objects.parcel.holder,'courier');
    const end=c.actionBoundary(a.id).target.parcel;
    assert.equal(end.holder,'customer');
    assert.equal(base.project.world.objects.filter(x=>x.id==='parcel').length,1);
  }
  await write(name+'-project.json',base.project);
  await write(name+'-assembly-checks.json',{mode:'synthetic',frames:c.frames,motion_hash:base.motion_hash,
    camera_edit_motion_unchanged:true,light_edit_motion_unchanged:true,exact_speech:true,unsupported_macro_rejected:true});
}
