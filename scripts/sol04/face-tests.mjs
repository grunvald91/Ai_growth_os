import {test} from 'node:test';
import assert from 'node:assert/strict';
import {MOUTHS,validatePerformance,sampleFace} from './face.mjs';

const item=(x={})=>({mouth:'closed',strength:0,emotion:'neutral',intensity:0,lineId:null,
  gaze:[0,0],blink:0,...x});
const cfg={fps:24,frames:2,actors:['first','second']};
const example=()=>({version:1,fps:24,frames:{
  first:[item({mouth:'wide',strength:.8,lineId:'a'}),item()],
  second:[item({emotion:'disappointed',intensity:.3}),item({mouth:'round',strength:.8,lineId:'b'})],
}});
test('isolated multi-actor facial tracks and random seeks',()=>{
  const t=validatePerformance(example(),cfg);
  assert.equal(sampleFace(t,'first',0).mouth,'wide');
  assert.equal(sampleFace(t,'second',0).mouth,'closed');
  assert.equal(sampleFace(t,'first',1).mouth,'closed');
  assert.equal(sampleFace(t,'second',1).mouth,'round');
  assert.equal(sampleFace(t,'first',0).lineId,'a');
  assert.equal(sampleFace(t,'absent',0).mouth,'closed');
});
test('all five mouth shapes are independently expressible',()=>{
  for(const mouth of MOUTHS){
    const fixture=example();
    fixture.frames.first[0].mouth=mouth;
    assert.equal(sampleFace(validatePerformance(fixture,cfg),'first',0).mouth,mouth);
  }
});
test('strict validation rejects overridden clock, unknown actor, or code field',()=>{
  const x=example();x.fps=25;
  assert.throws(()=>validatePerformance(x,cfg));
  const y=example();y.frames.third=[item(),item()];
  assert.throws(()=>validatePerformance(y,cfg));
  const z=example();z.frames.second[0].code='any()';
  assert.throws(()=>validatePerformance(z,cfg));
});
test('no neutral mouth movement, mismatched track duration or out-of-range controls',()=>{
  for(const x of [{mouth:'open'},{gaze:[0,2]},{blink:NaN},{lineId:'../wrong'}]){
    const f=example();f.frames.first[1]=item(x);
    assert.throws(()=>validatePerformance(f,cfg));
  }
  const f=example();f.frames.first.pop();
  assert.throws(()=>validatePerformance(f,cfg));
});
