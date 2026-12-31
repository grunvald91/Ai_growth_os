import test from 'node:test';
import assert from 'node:assert/strict';
import {installWatchClock} from './watch-state.mjs';

const masks=['abcdef','bc','abdeg','abcdg','bcfg','acdfg','acdefg','abc','abcdefg','abcdfg'];
function fixture(){
  const rig={displayTime:'06:45',watchCase:{children:[]},watchMarks:[]};
  const add=(parent,material,mark)=>{
    const mesh={isMesh:true,position:{x:mark.point[0],y:.040,z:mark.point[2]},material,visible:true};
    parent.children.push(mesh);return mesh;
  };
  for(const [index,digit] of [...'0645'].entries()){
    for(const [s,segment] of [...'agdfbec'].entries()){
      const mark={index,segment,on:masks[Number(digit)].includes(segment),point:[index+.001*s,.0411,s*.001]};
      rig.watchMarks.push(mark);
      if(mark.on)add(rig.watchCase,'approved-green',mark);
    }
  }
  return {rig,add};
}
test('event dial changes and seeks without changing the accepted rig or allocating per frame',()=>{
  const {rig,add}=fixture();
  installWatchClock(rig,true,add);
  assert.equal(rig.watchCase.children.length,28);
  for(const value of ['06:47','06:49','06:45','06:47']){
    rig.setDisplayTime(value);
    assert.equal(rig.displayTime,value);
    assert.equal(rig.watchCase.children.length,28);
    for(const mark of rig.watchMarks){
      const on=masks[Number(value.replace(':','')[mark.index])].includes(mark.segment);
      assert.equal(mark.on,on);
      const mesh=rig.watchCase.children.find(x=>x.position.x===mark.point[0]&&x.position.z===mark.point[2]);
      assert.equal(mesh.visible,on);
      assert.equal(mesh.material,'approved-green');
    }
  }
  assert.throws(()=>rig.setDisplayTime('29:75'));
});
test('unchanged legacy watch allocates no new geometry and refuses unapproved state',()=>{
  const {rig,add}=fixture();const n=rig.watchCase.children.length;
  installWatchClock(rig,false,add);rig.setDisplayTime('06:45');
  assert.equal(rig.watchCase.children.length,n);
  assert.throws(()=>rig.setDisplayTime('06:47'));
});
