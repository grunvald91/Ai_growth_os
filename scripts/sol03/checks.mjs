import assert from 'node:assert/strict';

export const keyframes=[24,66,85,104,130,144,177,194,215,225,236,255,281,307,331,359];
const distance=(a,b)=>Math.hypot(...a.map((x,i)=>x-b[i]));
const degrees=(d,a,b)=>180/Math.PI*Math.acos(Math.max(-1,Math.min(1,(d*d-a*a-b*b)/(2*a*b))));
const mode=(t)=>t.actions.includes('walk-out')?'walk':t.actions.includes('run-to-car')?'run':
  t.frame<207?'stand':'boarding-or-seated';
const range=(xs)=>({min:Math.min(...xs),max:Math.max(...xs),samples:xs.length});

/** A plant ID is a stance label, not a sound trigger. Confirm a measurable
 * arrival over the prior two rendered samples before declaring audible impact.
 * A quiet ease-in within two millimetres and a planted-foot ID swap are silent. */
export function confirmedFootFall(traces,f,i) {
  const curr=traces[f]?.feet[i],prev=traces[f-1]?.feet[i],approach=traces[f-2]?.feet[i]??prev;
  if(!curr?.plant || !prev || !approach || prev.plant !== null) return null;
  const vertical=Math.max(0,prev.sole-curr.sole,approach.sole-curr.sole);
  const approachDistance=Math.max(...[prev,approach].map(p=>Math.hypot(curr.point[0]-p.point[0],curr.point[2]-p.point[2])));
  if(vertical<=.002&&approachDistance<=.002) return null;
  const gait=traces[f].gait??traces[f-1].gait;
  const surface=curr.plant.startsWith('cabin-')?'car-floor':gait==='walk'?'walkway':gait==='run'?'asphalt':null;
  if(!surface)return null;
  return {frame:f,kind:'foot-plant',actor:'hero',foot:i?'right':'left',surface,
    location:[curr.point[0],Math.max(0,+curr.sole.toFixed(7)),curr.point[2]]};
}
export function compareKnees(before,after,heading) {
  assert.deepEqual(before.map(r=>r.actions),after.map(r=>r.actions),'Baseline action timeline changed');
  const records=after.flatMap((t,f)=>t.feet.map((p,i)=>{
    const old=before[f], oldFoot=old.feet[i], yaw=mode(old)==='run'?heading:0, z=(i===0?-1:1)*.138;
    const hip=[old.hero[0]+Math.sin(yaw)*z,old.hero[1],old.hero[2]+Math.cos(yaw)*z];
    // SOL-03 original solved .496 /.499 bone lengths; its trace lacks the actual joint.
    const d=Math.min(.9949,Math.max(.0031,distance(hip,oldFoot.point)));
    return {frame:f,leg:i?'right':'left',mode:mode(t),
      before_deg:f<207?degrees(d,.496,.499):null,after_deg:p.kneeDeg,
      before_ground:!!oldFoot.plant,after_ground:!!p.plant};
  }));
  const summary=Object.fromEntries(['stand','walk','run'].map(gait=>{
    const rows=records.filter(r=>r.mode===gait);
    return [gait,Object.fromEntries(['ground','swing'].map(contact=>[contact,Object.fromEntries(
      ['before','after'].flatMap(which=>{
        const values=rows.filter(r=>r[which+'_ground']===(contact==='ground')).map(r=>r[which+'_deg']);
        return values.length?[[which,range(values)]]:[];
      }))]))];
  }));
  return {baseline_sha:'f0ff70e9b8d1be85672e400e93faa23ad2bed628',summary,records};
}

const dot=(a,b)=>a.reduce((t,v,i)=>t+v*b[i],0);
const minus=(a,b)=>a.map((v,i)=>v-b[i]);
const cross=(a,b)=>[a[1]*b[2]-a[2]*b[1],a[2]*b[0]-a[0]*b[2],a[0]*b[1]-a[1]*b[0]];
const norm=v=>Math.hypot(...v);
const unit=v=>v.map(x=>x/Math.max(1e-12,norm(v)));
const kneeDirection=([hip,knee,ankle])=>{
  const limb=unit(minus(ankle,hip)),thigh=minus(knee,hip),along=dot(thigh,limb);
  return unit(thigh.map((v,i)=>v-along*limb[i]));
};
/** Signed separation of exact cuboid bounds on all 15 SAT axes. Wheel
 * cylinders use a conservative enclosing box; do not infer contact from it. */
export function boxSeparation(a,b){
  const axes=[...a.axes,...b.axes,...a.axes.flatMap(x=>b.axes.map(y=>cross(x,y)))];
  const delta=minus(a.center,b.center);
  return Math.max(...axes.filter(x=>norm(x)>1e-8).map(x=>{
    const axis=unit(x);
    const reach=box=>box.axes.reduce((s,d,i)=>s+box.half[i]*Math.abs(dot(d,axis)),0);
    return Math.abs(dot(delta,axis))-reach(a)-reach(b);
  }));
}

export function boardingDiagnostics(traces,verify){
  const stage=traces.filter(t=>t.boardingProbe);
  // The original, pre-revision SOL-03 reference runner doesn't have probes.
  verify(stage.length>=20,'Boarding pose evidence is missing');
  if(!stage.length)return null;
  let maxKneeStep=0,minKneeDirection=1,maxLegPointStep=0,maxUpperStep=0,maxHeadStep=0;
  let outsideLostBeforeCabin=0;
  const capture={leadPlant:null,seat:null,trailLift:null,trailPlant:null,unsupported:[],doubleAirborne:[]};
  const clearance={};
  for(const t of stage){
    const p=t.boardingProbe,f=t.frame,old=traces[f-1];
    maxHeadStep=Math.max(maxHeadStep,distance(t.head,old.head));
    if(p.upper&&old.boardingProbe?.upper)for(const [i,arm] of p.upper.entries())
      maxUpperStep=Math.max(maxUpperStep,...arm.map((q,j)=>distance(q,old.boardingProbe.upper[i][j])));
    const supported=t.feet.filter(x=>x.plant);
    const floor=p.solids.find(x=>x.kind==='floor');
    const topOfFloor=floor.center[1]+floor.half[1];
    for(const shoe of supported){
      const onCabin=shoe.plant.startsWith('cabin-');
      const surface=onCabin?topOfFloor:0;
      verify(Math.abs(shoe.sole-surface)<=.008,`Support label without sole on its surface at ${f} (${shoe.plant})`);
      if(onCabin)verify(Math.abs(shoe.point[2]-floor.center[2])<floor.half[2]&&
        Math.abs(shoe.point[0]-floor.center[0])<floor.half[0],`Cabin support is outside physical floor at ${f}`);
    }
    if(!supported.length)capture.doubleAirborne.push(f);
    if(!supported.length&&!p.seatSupport)capture.unsupported.push(f);
    if(!supported.some(x=>x.plant.startsWith('entry-'))&&capture.leadPlant===null)
      outsideLostBeforeCabin++;
    if(t.feet[1].plant==='cabin-1')capture.leadPlant??=f;
    if(p.seatSupport)capture.seat??=f;
    if(t.feet[0].plant===null)capture.trailLift??=f;
    if(t.feet[0].plant==='cabin-0')capture.trailPlant??=f;
    for(const [i,foot] of t.feet.entries()){
      maxKneeStep=Math.max(maxKneeStep,distance(foot.joints[1],old.feet[i].joints[1]));
      maxLegPointStep=Math.max(maxLegPointStep,...foot.joints.map((v,k)=>distance(v,old.feet[i].joints[k])));
      minKneeDirection=Math.min(minKneeDirection,dot(kneeDirection(foot.joints),kneeDirection(old.feet[i].joints)));
      if(foot.plant===old.feet[i].plant&&foot.plant)
        verify(distance(foot.point,old.feet[i].point)<=1e-6,`Planted boarding foot moved at ${f}:${i}`);
    }
    const parts=[['pelvis',p.pelvis],...p.legs.flatMap((leg,i)=>leg.map((box,j)=>
      [`${i===0?'left':'right'}-${j===0?'thigh':j===1?'shin':j===2?'knee':'shoe-'+(j-3)}`,box]))];
    for(const solid of p.solids)for(const [part,box] of parts){
      // Designed to accept the hip/thigh against a cushion. Check shin/boot
      // against the pad, all parts against the backrest, and a separate
      // pelvis-to-seat plane bound below for non-penetrating sitting.
      if(solid.kind==='seat-pad'&&(part==='pelvis'||part.endsWith('-thigh')||part.endsWith('-knee')))continue;
      const gap=boxSeparation(box,solid);
      const prev=clearance[solid.kind];
      if(!prev||gap<prev.meters)clearance[solid.kind]={meters:gap,frame:f,part,solid:solid.name};
    }
    if(p.seatSupport){
      const pad=p.solids.find(x=>x.name==='seat-pad--1');
      const lower=p.pelvis.center[1]-p.pelvis.axes.reduce((sum,v,i)=>sum+Math.abs(v[1])*p.pelvis.half[i],0);
      const top=pad.center[1]+pad.half[1];
      verify(lower-top>=-.006&&lower-top<=.04,`Pelvis detached from/inside cushion at ${f}`);
      verify(Math.abs(p.pelvis.center[2]-pad.center[2])<pad.half[2],`Pelvis not supported by cushion at ${f}`);
    }
  }
  verify(capture.unsupported.length===0,'Body has no support while boarding: '+capture.unsupported);
  verify(capture.doubleAirborne.length===0,'Both feet are airborne while boarding: '+capture.doubleAirborne);
  verify(outsideLostBeforeCabin===0,'Weight left ground before lead foot reached floor');
  const {leadPlant,seat,trailLift,trailPlant}=capture;
  verify([leadPlant,seat,trailLift,trailPlant].every(Number.isInteger)&&leadPlant<seat&&seat<trailLift&&trailLift<trailPlant,
    'Wrong support order: '+JSON.stringify(capture));
  verify(maxKneeStep<=.21,'Boarding knee takes a discontinuous step: '+maxKneeStep);
  verify(maxUpperStep<=.25&&maxHeadStep<=.16,`Boarding upper body is discontinuous: arms ${maxUpperStep} head ${maxHeadStep}`);
  verify(minKneeDirection>=.10,'Boarding knee flips bend plane: '+minKneeDirection);
  for(const [kind,item] of Object.entries(clearance))
    verify(item.meters>=-.008,`Boarding ${kind} penetration: ${JSON.stringify(item)}`);
  return {support:capture,maxKneeStep,minKneeDirection,maxLegPointStep,maxUpperStep,maxHeadStep,clearance};
}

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
  let minSillSole=Infinity, crossingCount=0, maxBoneError=0, maxKneeDelta=0, maxShoeMismatch=0,maxPlantedYawDrift=0,maxBoardingKneeDelta=0;
  let flightFrames=0,flightBursts=0,walkNearStraight=0,runVisibleFrames=0;
  const walkContacts=new Map(),runContacts=new Map();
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
    if(t.gait==='run'){
      const airborne=t.feet.every(p=>!p.plant && p.sole>0);
      if(t.flight){
        verify(airborne,`Flight without both soles off ground: ${f}`);
        flightFrames++;
        if(!previous?.flight)flightBursts++;
      }
      verify(t.faceClear&&t.torsoClear&&[t.face,t.torsoNDC].every(q=>Math.abs(q[0])<.9&&Math.abs(q[1])<.9),
        `Run occluded/cropped at ${f}`);
      if(t.faceClear&&t.torsoClear)runVisibleFrames++;
    }
    if(t.gait==='walk')verify(Math.abs(t.leanAngle)<=.045,`Walk torso lean at ${f}`);
    if(t.shot==='wrist-close'){
      verify(distance(t.watch,t.wrists[0])<.038,`Watch not attached at ${f}`);
      verify(Math.abs(t.watchNDC[0])<.8&&Math.abs(t.watchNDC[1])<.8,`Watch out of frame at ${f}`);
    }
    for(const [i,arm] of t.armLengths.entries()){
      maxBoneError=Math.max(maxBoneError,Math.abs(arm[0]-.308),Math.abs(arm[1]-.297));
    }
    for(const [i,p] of t.feet.entries()){
      maxBoneError=Math.max(maxBoneError,Math.abs(p.lengths[0]-.455),Math.abs(p.lengths[1]-.462));
      maxShoeMismatch=Math.max(maxShoeMismatch,distance(p.point,p.joints[2]));
      verify(p.forwardBend>0&&p.kneeDeg>=2.95&&p.kneeDeg<158,`Knee hyperextension/reversal at ${f}:${i}`);
      if(f<207&&!t.gait)verify(p.kneeDeg>=3&&p.kneeDeg<=10,`Standing knee outside 3–10° at ${f}:${i}`);
      if(p.plant&&t.gait==='walk'){
        if(p.kneeDeg<=15)walkNearStraight++;
        if(p.contactAge!==null&&p.contactAge>=.27&&p.contactAge<=.82&&/:[1-9]$/.test(p.plant)){
          const frames=walkContacts.get(p.plant)??[];
          frames.push(p.kneeDeg);
          walkContacts.set(p.plant,frames);
        }
      }
      if(p.plant&&t.gait==='run'&&p.contactAge!==null&&/:[1-9]$/.test(p.plant)){
        const frames=runContacts.get(p.plant)??[];
        frames.push({angle:p.kneeDeg,height:t.hero[1]});
        runContacts.set(p.plant,frames);
      }
      maxLegError=Math.max(maxLegError,p.ikError);
      verify(p.point[1]>=.1049,'A shoe went below the ground ankle plane');
      const old=previous?.feet[i];
      if(!old)continue;
      if(f<207)maxKneeDelta=Math.max(maxKneeDelta,Math.abs(old.kneeDeg-p.kneeDeg));
      else if(f<=229)maxBoardingKneeDelta=Math.max(maxBoardingKneeDelta,Math.abs(old.kneeDeg-p.kneeDeg));
      if(p.plant&&old.plant===p.plant){
        maxFootDrift=Math.max(maxFootDrift,distance(p.point,old.point));
        maxPlantedYawDrift=Math.max(maxPlantedYawDrift,Math.abs(p.yaw-old.yaw));
      }
      const landing=confirmedFootFall(traces,f,i);
      if(landing)footfalls.push(landing);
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
  verify(maxPlantedYawDrift<1e-8,`Planted shoe rotates: ${maxPlantedYawDrift} rad`);
  verify(maxBoneError<1e-8,`Bone stretch: ${maxBoneError} m`);
  verify(maxShoeMismatch<2e-6,`Detached ankle / shoe: ${maxShoeMismatch} m`);
  verify(maxKneeDelta<28,`Abrupt knee change: ${maxKneeDelta} degrees per frame`);
  verify(maxBoardingKneeDelta<38,`Abrupt knee change during boarding: ${maxBoardingKneeDelta} degrees per frame`);
  verify(walkNearStraight>=15&&[...walkContacts.values()].filter(xs=>Math.min(...xs)<=15).length>=3,
    'Walking must straighten the supporting leg during midstance');
  verify(flightFrames>=7&&flightBursts>=4,'Run does not repeatedly become airborne');
  const runRebounds=[...runContacts.values()].filter(xs=>xs.length>=4&&xs[0].angle<xs[1].angle+5&&
     xs.at(-1).height>Math.min(...xs.slice(0,-1).map(x=>x.height))+.008&&
     xs.at(-1).angle<Math.max(...xs.map(x=>x.angle))-3).length;
  verify(runRebounds>=3,'Run must compress on landing and rise into push-off');
  verify(runVisibleFrames===72,'Entire side-follow shot must keep face and torso visible');
  verify(maxLegError<2e-6,`IK leg extension excessive: ${maxLegError} m`);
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
  for(const name of ['house-latch','car-latch','car-handle-pull','ignition-turn','steering-touch']){
    const hit=contacts.find(e=>e.kind===name);
    verify(hit&&hit.distance<=.042,`${name} finger-to-target offset ${hit?.distance} m`);
  }
  verify(contacts.some(e=>e.kind==='seat-contact'&&e.gap<.012));
  const boarding=boardingDiagnostics(traces,verify);
  const events=[...contacts,...footfalls].sort((a,b)=>a.frame-b.frame)
    .map(e=>({...e,seconds:e.frame/24}));
  return {events, issues, metrics:{max_planted_foot_drift_m:maxFootDrift,max_ik_reach_error_m:maxLegError,
    max_hip_step_m:maxHipStep,max_wrist_step_m:maxWristStep,min_sole_height_at_sill_m:minSillSole,foot_crossings:crossingCount,
    max_planted_shoe_yaw_drift_rad:maxPlantedYawDrift,max_bone_length_error_m:maxBoneError,max_shoe_ankle_gap_m:maxShoeMismatch,max_knee_change_deg_per_frame:maxKneeDelta,max_boarding_knee_change_deg_per_frame:maxBoardingKneeDelta,
    walk_near_straight_samples:walkNearStraight,run_flight_frames:flightFrames,run_flight_bursts:flightBursts,
    run_rebound_contacts:runRebounds,run_visible_frames:runVisibleFrames,
    checked_face_visibility:interiorChecks,foot_plants:footfalls.length,contact_count:events.length,boarding}};
}

