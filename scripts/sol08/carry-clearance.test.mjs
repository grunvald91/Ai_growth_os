import test from 'node:test';
import assert from 'node:assert/strict';
import {boxSeparation} from '../sol03/checks.mjs';
import {boundsRadius,clearance,separation,carryAlternatives,editCarry} from './carry-clearance.mjs';

const box=(x,y,z,half,yaw=0)=>({center:[x,y,z],half,
  axes:[[Math.cos(yaw),0,-Math.sin(yaw)],[0,1,0],[Math.sin(yaw),0,Math.cos(yaw)]]});
const solid=(id,kind,box,owner=id)=>({id,kind,box,owner,radius:boundsRadius(box)});
const sample=(f,parcel,solids,carrier='a')=>({f,box:parcel,solids,carrier});
const load=(x,z,yaw=0)=>box(x,1.22,z,[.15,.14,.20],yaw);
const shoulders=(x,z)=>box(x,1.28,z,[.14,.20,.21]);

test('matches independent SAT and detects the swept midpoint of turns near a person',()=>{
  const target=shoulders(.38,0);
  const a=load(0,0,0),b=load(0,0,Math.PI/2);
  assert.equal(separation(a,target),boxSeparation(a,target));
  const person=solid('body','torso',shoulders(.37,0));
  assert.ok(separation(a,person.box)>0&&separation(b,person.box)>0);
  const samples=[sample(0,a,[person]),sample(1,b,[person])];
  const r=clearance(samples);
  assert.equal(r.status,'staging_error');
  assert.ok(r.interpolated>0);
  assert.ok(r.maxima.torso.max_depth>.008);
});

test('second actor leaving a doorway can cross only after the load waits outside the sweep',()=>{
  const walk=[0,.12,.24,.36,.48].map((x,i)=>sample(i,load(.32,0),[solid('depart','torso',shoulders(x,0))]));
  assert.equal(clearance(walk).status,'staging_error');
  const shifted=walk.map(q=>({...q,box:load(.32,.68)}));
  assert.equal(clearance(shifted).status,'accepted');
});

test('a narrow passage admits aligned cargo but objects extending across it are rejected',()=>{
  const walls=[solid('left','wall',box(0,1.4,-.43,[3,1,.21])),
    solid('right','wall',box(0,1.4,.43,[3,1,.21]))];
  const aligned=[sample(0,load(-1,0),walls),sample(1,load(1,0),walls)];
  assert.equal(clearance(aligned).status,'accepted');
  const wide=aligned.map(q=>({...q,box:{...q.box,half:[.15,.14,.25]}}));
  assert.ok(clearance(wide).maxima.wall.max_depth>.008);
});

test('planned handoff permits touching palms and preserves the torso barrier',()=>{
  const parcel=load(0,0);
  const palms=[solid('palm-left','palm',box(0,1.22,-.244,[.05,.04,.044])),
               solid('palm-right','palm',box(0,1.22,.244,[.05,.04,.044]))];
  assert.equal(clearance([sample(0,parcel,palms)]).status,'accepted');
  const torso=solid('person','torso',shoulders(.19,0));
  assert.equal(clearance([sample(0,parcel,[...palms,torso])]).status,'staging_error');
});

test('tries a timed waypoint for a carrying walk while preserving the original endpoints',()=>{
  const move={id:'a-walk',type:'move',actor:'a',start:0,end:64,gait:'walk',to:[2,0,0]};
  const bundle={project:{staging:{actions:[move]}},visual:{actors:{a:{facing:1}}},
    links:{'a-walk':{fragment_id:'s',action_id:'walk'}},fragments:[{start:0,end:64,fragment_id:'s'}]};
  const barrier=solid('obstacle','object',box(1,1.2,0,[.18,.24,.22]));
  const hit=clearance([sample(21,load(1,0),[barrier])]).collisions[0];
  const options=[...carryAlternatives(bundle,hit,()=>({a:{position:[0,0,0]}}),.6)];
  const alternate=editCarry(bundle,options.find(x=>x.replace));
  const [approach,finish]=alternate.project.staging.actions;
  assert.ok(Math.abs(approach.to[2])>=.55);
  assert.equal(approach.end,finish.start);
  assert.deepEqual(finish.to,move.to);
  const along=[load(0,0),load(.25,-.30),load(.5,-.6),load(1,-.60),load(1.5,-.6),load(1.75,-.30),load(2,0)];
  assert.equal(clearance(along.map((p,f)=>sample(f,p,[barrier]))).status,'accepted');
});

test('reports structured failure for a sealed gate and supplies no semantic action rewrite',()=>{
  const wall=solid('closed','door',box(0,1.2,0,[.2,.9,1.0]));
  const result=clearance([sample(0,load(0,0),[wall],null)]);
  assert.equal(result.code,'carry_clearance');
  assert.equal(result.collisions[0].object,'closed');
  assert.deepEqual([...carryAlternatives({project:{staging:{actions:[]}}},result.collisions[0])],[]);
});
