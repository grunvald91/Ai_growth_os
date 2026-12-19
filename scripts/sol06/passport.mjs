import {compileProject} from '../sol02/project.mjs';
let body='';
for await(const chunk of process.stdin){
  body+=chunk;
  if(body.length>200000)throw new Error('Passport exceeds bridge limit');
}
const project=compileProject(JSON.parse(body));
const doc=project.snapshot();
const world=project.frameAt(0).objects;
const finalWorld=project.frameAt(doc.frames-1).objects;
process.stdout.write(JSON.stringify({
  fps:doc.fps,frames:doc.frames,
  ids:{object:doc.world.objects.map(o=>o.id),character:doc.world.objects.filter(o=>o.kind==='actor').map(o=>o.id),
    scene:doc.camera.shots.map(o=>o.id),speech:doc.dialogue.speech.map(o=>o.id),action:doc.staging.actions.map(o=>o.id),sound_event:doc.sound.cues.map(o=>o.id)},
  world,finalWorld
}));
