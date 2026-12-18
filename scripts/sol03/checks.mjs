import assert from 'node:assert/strict';

export const keyframes=[24,66,85,104,144,177,194,215,225,236,255,281,307,331,359];
const distance=(a,b)=>Math.hypot(...a.map((x,i)=>x-b[i]));

export function validateTrace(traces, rig, repeat) {
  assert.equal(traces.length,360,'Frame count must equal the SOL-02 project');
  assert.deepEqual(traces[217],repeat,'Recomputing a boarding frame changes its pose');
  const {hingeMarker,rotatedGaitError,...wheels}=rig;
  assert.deepEqual(wheels,{before:[0,0,0,0],rotated:[-1,-1,-1,-1],after:[0,0,0,0]},'Wheel rotation is not independent');
  assert.deepEqual(hingeMarker,[4,1,2],'Generic hinge must rotate its marker about the pivot');
  assert.ok(rotatedGaitError<1e-8,'Reusable gait must land in the rotated stance');
  const issues=[];
  const verify=(condition,message)=>{if(!condition && issues.length<96) issues.push(message??'Invalid sample');};
  const footfalls=[], interiorChecks=[];
  let maxFootDrift=0, maxLegError=0, maxHipStep=0, maxWristStep=0;
  let minSillSole=Infinity, crossingCount=0;
  for(let f=0;f<traces.length;f++){
    const t=traces[f];
    assert.equal(t.frame,f);
    assert.deepEqual(t.car,traces[0].car,`Vehicle moved at ${f} although it never started`);
    for(const n of [...t.hero,...t.face,...t.head,...t.wrists.flat(),...t.doors])verify(Number.isFinite(n));
    const previous=traces[f-1];
    if(previous){
      maxHipStep=Math.max(maxHipStep,distance(previous.hero,t.hero));
      maxWristStep=Math.max(maxWristStep,...t.wrists.map((w,i)=>distance(w,previous.wrists[i])));
      if(t.hero[2]>-.88 && previous.hero[2]<=-.88 && f>190){
        verify(Math.abs(t.doors[1])>.80,'Actor body crossed sill while car door was closed');
      }
    }
    for(const [i,p] of t.feet.entries()){
      maxLegError=Math.max(maxLegError,p.ikError);
      verify(p.point[1]>=.1049,'A shoe went below the ground ankle plane');
      const old=previous?.feet[i];
      if(!old)continue;
      if(p.plant && old.plant===p.plant)maxFootDrift=Math.max(maxFootDrift,distance(p.point,old.point));
      const terminalStep=old.plant===null&&p.plant?.startsWith('idle:')&&
        previous.actions.some(a=>a==='walk-out'||a==='run-to-car');
      if(p.plant&&p.plant!==old.plant&&(/(?:^cabin-|:\d+$)/.test(p.plant)||terminalStep)) {
        footfalls.push({frame:f,kind:'foot-plant',actor:'hero',foot:i?'right':'left',
          surface:p.plant.startsWith('cabin-')?'car-floor':
            (p.plant.startsWith('walk-out:')||terminalStep&&previous.actions.includes('walk-out'))?'walkway':'asphalt',
          location:[p.point[0],Math.max(0,+((p.point[1]-.105).toFixed(7))),p.point[2]]});
      }
      if(f>=207&&f<229&&p.zBounds[1]>=-.895&&p.zBounds[0]<=-.7935) {
        minSillSole=Math.min(minSillSole,p.sole);
      }
      if(f>192&&p.point[2]>-.879&&old.point[2]<=-.879) {
        crossingCount++;
        verify(Math.abs(t.doors[1])>.80,'A foot crossed sill with closed car door');
      }
    }
    if([66,104,144,177,255,281,307,331,359].includes(f)){
      verify(Math.abs(t.face[0])<.87&&Math.abs(t.face[1])<.87,`Hero face outside safe frame at ${f}`);
      interiorChecks.push({frame:f,clear:t.faceClear});
    }
  }
  verify(maxFootDrift<1e-6,`Planted foot drift ${maxFootDrift} m`);
  verify(maxLegError<.09,`IK leg extension excessive: ${maxLegError} m`);
  verify(maxHipStep<.15,`Discontinuity over one frame: ${maxHipStep} m`);
  verify(maxWristStep<.26,`Wrist discontinuity over one frame: ${maxWristStep} m`);
  verify(crossingCount>=2,`Both feet must clear the sill. Detected ${crossingCount}`);
  verify(Number.isFinite(minSillSole)&&minSillSole>=.472,`Shoe under top of sill during crossing: ${minSillSole} m`);
  assert.equal(traces[225].seat,null);
  assert.equal(traces[229].seat,'driver-seat');
  assert.equal(traces[255].power,'starting');
  assert.equal(traces[288].power,'off');
  verify(Math.abs(traces[216].doors[1])>.9);
  assert.equal(traces[240].doors[1],0);
  verify(footfalls.filter(e=>e.surface!=='car-floor').length>=12);
  for(const sample of interiorChecks) verify(sample.clear,`Opaque object blocks face at frame ${sample.frame}`);
  const contacts=traces.flatMap(t=>t.events.map(e=>({frame:t.frame,...e})));
  for(const name of ['house-latch','car-latch','car-handle-pull','ignition-turn']){
    const hit=contacts.find(e=>e.kind===name);
    verify(hit&&hit.distance<=.042,`${name} finger-to-target offset ${hit?.distance} m`);
  }
  verify(contacts.some(e=>e.kind==='seat-contact'&&e.gap<.012));
  const events=[...contacts,...footfalls].sort((a,b)=>a.frame-b.frame)
    .map(e=>({...e,seconds:e.frame/24}));
  return {events, issues, metrics:{max_planted_foot_drift_m:maxFootDrift,max_ik_reach_error_m:maxLegError,
    max_hip_step_m:maxHipStep,max_wrist_step_m:maxWristStep,min_sole_height_at_sill_m:minSillSole,foot_crossings:crossingCount,
    checked_face_visibility:interiorChecks,foot_plants:footfalls.length,contact_count:events.length}};
}
