import test from 'node:test';
import assert from 'node:assert/strict';
import {confirmedFootFall} from '../sol03/checks.mjs';
import {assertApprovedPictureTrace,deriveAudioCues,listenerAutomation} from './cues.mjs';

const fps=24,frames=18;
const foot=(x,sole,plant)=>({point:[x,.107+sole,0],sole,plant});
const fixture=()=>Array.from({length:frames},(_,frame)=>({
  frame,gait:frame<6?'walk':null,feet:[foot(0,0,'walk:0'),foot(1,0,'walk:1')],
  speed:frame<6?1:0,hero:[0,1,0],actions:[],power:frame>=8&&frame<12?'starting':'off',
  events:frame===9?[{kind:'ignition-turn',object:'car',actor:'hero',distance:.001,location:[0,.9,0]}]:[],
  acoustic:{listener:{position:[frame/10,1,1],right:[1,0,0],zone:frame>=8?'cabin':'street'},
    gates:{door:{angle:frame<5?0:frame===5?.15:.34,assembly:null}},
    emitters:{car:[1,1,0],door:[-1,1,0],hero:[0,1,0]},watchPresented:0},
}));
const world={fps,frames,staging:{actions:[]}};
const speech={fps,durationFrames:frames,sampleRate:48000,
  lines:[{actor:'hero',speaker:'hero',lineId:'answer',startSample:28000,endSample:31800,startFrame:14,endFrameExclusive:16}]};

test('stance ID renames and zero-height terminal ease-out are not footsteps',()=>{
  const t=fixture();
  t[1].feet[0]=foot(0,0,'renamed');
  t[2].feet[0]=foot(.000041,.00009,null);
  t[3].feet[0]=foot(.00002,.00003,null);
  t[4].feet[0]=foot(0,0,'new-stance');
  assert.equal(confirmedFootFall(t,1,0),null);
  assert.equal(confirmedFootFall(t,4,0),null);
});

test('world stage supplies a genuine landing, hinge motion, key/starter/failure, pause and final sting',()=>{
  const t=fixture();
  t[2].feet[0]=foot(.11,.022,null);
  t[3].feet[0]=foot(.08,.013,null);
  const event={frame:4,kind:'foot-plant',actor:'hero',foot:'left',surface:'walkway',location:[0,0,0],seconds:4/24};
  assert.deepEqual(confirmedFootFall(t,4,0),Object.fromEntries(Object.entries(event).filter(([k])=>k!=='seconds')));
  const events={fps,events:[event,{frame:9,...t[9].events[0],seconds:9/24}]};
  const plan=deriveAudioCues({traces:t,events,speech,project:world});
  const get=kind=>plan.cues.find(c=>c.kind===kind);
  assert.equal(get('footstep').frame,4);
  assert.deepEqual([get('house-door-open').frame,get('house-door-open').endFrame],[5,7]);
  assert.equal(get('key-turn').frame,9);
  assert.deepEqual([get('starter').frame,get('starter').endFrame],[9,12]);
  assert.equal(get('starter-decay').frame,12);
  assert.deepEqual([get('final-pause').frame,get('final-pause').endFrame,get('final-pause').marker],[12,14,true]);
  assert.equal(get('comic-sting').frame,16);
  assert.ok(get('footstep').spatial.distance>0);
  assert.ok(get('footstep').spatial.pan<0);
  assert.throws(()=>deriveAudioCues({traces:t,events:{fps,events:events.events.slice(1)},speech,project:world}),/physical plants/);
});

test('listener crossfade retains raw camera and cabin boundary',()=>{
  const frames=listenerAutomation(fixture());
  assert.equal(frames[5].inside,0);
  assert.ok(frames[7].inside>0&&frames[7].inside<1);
  assert.ok(frames[8].inside>frames[7].inside&&frames[8].inside<1);
  assert.equal(frames[10].inside,1);
  assert.deepEqual(frames[0].rawPosition,[0,1,1]);
  assert.deepEqual(frames[8].right,[1,0,0]);
});

test('acoustic replay permits only additive trace keys',()=>{
  const t=fixture();
  const old=t.map(({acoustic,...r})=>r);
  assert.doesNotThrow(()=>assertApprovedPictureTrace(t,old));
  old[3]={...old[3],gait:'jump'};
  assert.throws(()=>assertApprovedPictureTrace(t,old),/frame 3/);
});
