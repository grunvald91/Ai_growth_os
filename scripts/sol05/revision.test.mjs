import test from 'node:test';
import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import {compileProject} from '../sol02/project.mjs';
import {assertApprovedGait} from './cues.mjs';
const world=JSON.parse(await readFile(new URL('../sol02/fixtures/not-today.json',import.meta.url),'utf8'));
const wrist=doc=>doc.world.objects.find(x=>x.id==='wristwatch');

test('valid digital time is authored on the wearable; invalid times fail the world contract',()=>{
  assert.equal(wrist(compileProject(world).snapshot()).displayTime,'09:00');
  const alternate=structuredClone(world);
  wrist(alternate).displayTime='18:42';
  assert.equal(wrist(compileProject(alternate).snapshot()).displayTime,'18:42');
  for(const time of ['25:00','9:00','09:60','09:00\n',900]){
    wrist(alternate).displayTime=time;
    assert.throws(()=>compileProject(alternate));
  }
  delete wrist(alternate).displayTime;
  assert.doesNotThrow(()=>compileProject(alternate));
});

test('gait comparator permits different acting/camera but rejects physical gait changes',()=>{
  const inherited=Array.from({length:120},(_,i)=>({frame:i,gait:'walk',feet:i,watchNDC:[0,0]}));
  const retake=inherited.map(row=>({...row,watchNDC:[0,.2]}));
  assert.equal(assertApprovedGait(retake,inherited),120);
  retake[55].feet=9;
  assert.throws(()=>assertApprovedGait(retake,inherited),/frame 55/);
});

test('3D collision proxy detects a swinging cuboid even when its centre misses the obstacle',async()=>{
  const {boxSeparation}=await import('../sol03/checks.mjs');
  const a={center:[0,0,0],axes:[[1,0,0],[0,1,0],[0,0,1]],half:[.3,.105,.08]};
  const c=Math.SQRT1_2;
  const b={center:[.33,0,.045],axes:[[c,0,c],[0,1,0],[-c,0,c]],half:[.16,.06,.03]};
  assert.ok(boxSeparation(a,b)<0);
  assert.ok(boxSeparation(a,{...b,center:[.49,0,.045]})>0);
});
