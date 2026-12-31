import test from 'node:test';
import assert from 'node:assert/strict';
import {reviewCamera} from './review-camera.mjs';

function run(frames, makeSample, choices, policy){
  const views=new Map();
  return reviewCamera(frames,(f,c)=>makeSample(f,c??views.get(f)),choices,(f,v)=>views.set(f,v),policy);
}

function frame(f,overrides={}){
  return {f,action:'walk',shot:'continuous',visible:true,collision:false,contacts:[],subjectHeight:400,
    speaker:{line:null,actor:null,visible:false,height:0},partnerVisible:0,...overrides};
}

test('rechecks every transition frame and repairs a hidden stretch within a moving shot',()=>{
  const attacked=[];
  const repaired=run(48,(f,c)=>{
    attacked.push(f);
    return frame(f,{visible:f<12||f>=32||c?.angle===90,collision:f===18&&!c});
  },()=>[{angle:90,actors:[],framing:'action',distance:2}]);
  assert.equal(repaired.status,'accepted');
  assert.equal(repaired.baseline_issues[0].collisions[0],18);
  assert.equal(repaired.actions[0].visible,48);
  assert.equal(new Set(attacked).size,48);
});

test('rejects a persistent wall and reports its scene and frame range',()=>{
  const report=run(30,f=>frame(f,{visible:false}),()=>[]);
  assert.equal(report.status,'staging_error');
  assert.deepEqual(report.issues[0],{code:'action_occluded',start:0,end:30,action:'walk',shot:'continuous',
    collisions:[],frames:30,visible:0,longest_hidden_frames:30});
});

test('keeps adjacent measured lines in one two shot and excludes voiceover',()=>{
  const report=run(32,(f,c)=>{
    const actor=f>=8&&f<28?(f<18?'giver':'receiver'):null;
    const visible=c?.actors.length===2;
    return frame(f,{speaker:{line:actor,actor,visible,height:visible?160:0},partnerVisible:visible?1:0});
  },actors=>[{angle:90,actors,framing:'dialogue',distance:2}]);
  assert.equal(report.status,'accepted');
  assert.equal(report.repairs.length,1);
  assert.deepEqual(report.repairs[0].actors,['giver','receiver']);
  assert.deepEqual(report.speakers.map(s=>s.visible),[10,10]);
});

test('does not trade a previously visible protected contact for a face',()=>{
  const report=run(24,(f,c)=>frame(f,{contacts:c?[]:['transfer|hand'],
    speaker:{line:'line-a',actor:'a',visible:Boolean(c),height:c?150:0}}),
    actors=>[{angle:90,actors,framing:'dialogue',distance:2}]);
  assert.equal(report.status,'staging_error');
  assert.ok(report.issues.some(r=>r.code==='speaker_occluded'||r.code==='protected_contact_occluded'));
});

test('extends a corrected moving camera through the settled tail of the same take',()=>{
  const report=run(44,(f,c)=>frame(f,{action:f<32?'walk':'settled',
    visible:f>=32||Boolean(c)}),()=>[{angle:90,actors:[],framing:'action',distance:2}]);
  assert.equal(report.status,'accepted');
  assert.equal(report.repairs[0].end,44);
});

test('keeps dialogue framing through silent reaction in the same action and shot',()=>{
  const report=run(44,(f,c)=>frame(f,{action:f<35?'speaking-pose':'settled',
    speaker:{line:f>=8&&f<20?'line-a':null,actor:f>=8&&f<20?'a':null,
      visible:Boolean(c),height:c?150:0}}),actors=>[{angle:90,actors,framing:'dialogue',distance:2}]);
  assert.equal(report.status,'accepted');
  assert.equal(report.repairs[0].start,0);
  assert.equal(report.repairs[0].end,44);
});

test('single speaker gets a local take if the extended tail cannot show the face and maintain contact',()=>{
  const report=run(44,(f,c)=>frame(f,{action:f<35?'speaking-pose':'settled',
    contacts:f>=20?(c?[]:['handle']):[],
    speaker:{line:f>=8&&f<20?'line-a':null,actor:f>=8&&f<20?'a':null,
      visible:Boolean(c),height:c?150:0}}),actors=>[{angle:90,actors,framing:'dialogue',distance:2}]);
  assert.equal(report.status,'accepted');
  assert.equal(report.speakers[0].visible,12);
  assert.ok(report.repairs.every(r=>r.end<=20));
});

test('persisted accepted camera policy replays the original measured interval without taking the idle tail',()=>{
  const report=run(44,(f,c)=>frame(f,{action:f<35?'speaking-pose':'settled',
    speaker:{line:f>=8&&f<20?'line-a':null,actor:f>=8&&f<20?'a':null,
      visible:Boolean(c),height:c?150:0}}),actors=>[{angle:90,actors,framing:'dialogue',distance:2}],{policy:'accepted-v1'});
  assert.equal(report.status,'accepted');
  assert.equal(report.repairs[0].start,8);
  assert.equal(report.repairs[0].end,20);
});
