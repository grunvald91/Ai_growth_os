import * as T from 'three';
import {validatePerformance,sampleFace} from '../sol04/face.mjs';
import {compileProject} from '../sol02/project.mjs';
import {actor} from '../sol03/actor.mjs';
import {installWatchClock} from './watch-state.mjs';
import {street,townhouse,vehicle,lighting} from '../sol03/sets.mjs';
import {box,root,from,vec,smooth,worldPoint,orientedBounds} from '../sol03/geometry.mjs';
import {boarding,gait,hipHeight,sides,stance,relative,progress,windowed} from '../sol03/motion.mjs';
import {stumbleSample,doorSwing} from './kinematics.mjs';
import {reviewCamera} from './review-camera.mjs';
import {boundsRadius,carryAlternatives,clearance,editCarry} from './carry-clearance.mjs';

const colors={red:0xc44945,blue:0x396b9c,green:0x557c5c,brown:0xa98158,gold:0xe8a047,grey:0x65727e};
const active=(a,f)=>a.start<=f&&f<a.end;
const arr=v=>v.toArray().map(x=>+x.toFixed(5));
const pulse=(f,a)=>a?Math.sin(Math.PI*progress(f,a))**.8:0;
const pullCut=a=>a.start+Math.round((a.end-a.start)*.39);

export function createStaging(bundle){
  let project=compileProject(bundle.project),def=project.snapshot(),v=bundle.visual;
  const speech=bundle.speechPerformance?validatePerformance(bundle.speechPerformance,{fps:def.fps,frames:def.frames,actors:Object.keys(v.actors)}):null;
  const scene=new T.Scene(),streetRoot=street(scene);lighting(scene);
  const light=Object.values(v.locations)[0].light;
  const sun=scene.children.find(o=>o.isDirectionalLight);
  sun.position.x=light.key==='left'?-5:5;
  sun.intensity=light.time==='evening'?2:3.1;
  sun.color.setHex(light.mood==='cool'?0xd7e9ff:0xffc588);
  scene.children.find(o=>o.isHemisphereLight).intensity=light.fill==='strong'?2.4:1.55;
  const registry=new Map(def.world.objects.map(o=>[o.id,o]));
  const models=new Map(),gates=new Map(),rigs=new Map(),vehicles=new Map();
  const inanimate=new Map([[streetRoot,{id:'street',kind:'object'}]]);
  for(const [id,p] of Object.entries(v.props)){
    const o=registry.get(id);
    if(p.kind==='door'){
      const h=townhouse(scene,o);gates.set(id,{panel:h.door,kind:'house'});
      inanimate.set(h.door.node.parent,{id,kind:'wall'});continue;
    }
    if(p.kind==='car'){
      const c=vehicle(scene,o.position,{showKey:true});vehicles.set(id,c);gates.set(id+'-door',{panel:c.doors.get(-1),kind:'car',car:c});
      inanimate.set(c.root,{id,kind:'vehicle'});continue;
    }
    if(p.kind==='watch')continue;
    const g=root(scene,...o.position);
    box(g,colors[p.color],0,0,0,...o.size);
    if(p.kind==='parcel'){
      box(g,0xe6cc9e,0,.142,0,.06,.008,.40);
      box(g,0xf6e9d8,.06,.144,-.09,.12,.007,.13);
      box(g,0xc0a37c,0,0,-.201,.055,.28,.009);
    }
    if(p.kind!=='parcel')inanimate.set(g,{id,kind:'object'});
    models.set(id,g);
  }
  for(const [id,p] of Object.entries(v.actors)){
    const rig=actor(scene,id,{displayTime:p.watch,showWatch:Boolean(p.watch),
      wardrobe:{jacket:colors[p.jacket],trousers:colors[p.trousers],hair:p.hair==='brown'?0x584038:0x332b37},
      badge:p.distinguishing_feature==='badge'});
    if(p.watch)installWatchClock(rig,Object.values(v.actionProperties??{}).some(x=>x.clock_value&&x.clock_value!==p.watch),
      (parent,material,mark)=>{
        const horizontal=['a','g','d'].includes(mark.segment);
        return box(parent,material,mark.point[0],.040,mark.point[2],horizontal?.018:.004,.002,
          horizontal?.004:.018,{cast:false,receive:false});
      });
    rigs.set(id,rig);
  }
  const camera=new T.PerspectiveCamera(54,720/1280,.035,56),ray=new T.Raycaster();
  let acts=def.staging.actions;
  const calibratedCameras=new Map(),doorStates=new Map(),reviewViews=new Map();
  const cameraReviewEnabled=bundle.reviewCamera===true;
  // Old serialized projects were approved under the original camera policy.
  // Its exact behavior is needed by SOL-10 when repairing persisted frames.
  // New plans explicitly opt into the versioned generalization.
  const cameraPolicy=bundle.cameraReviewPolicy??'accepted-v1';
  if(!['accepted-v1','continuity-v2'].includes(cameraPolicy))throw Error('Unknown camera review policy');
  const currentCameraPolicy=cameraPolicy==='continuity-v2';
  const spokenAt=Array(def.frames).fill(null);
  if(cameraReviewEnabled)for(const row of bundle.measuredDialogue??[]){
    if(row.actor===null)continue;
    if(!rigs.has(row.actor)||row.start<0||row.end>def.frames||row.start>=row.end)
      throw Error('Invalid measured dialogue interval');
    for(let f=row.start;f<row.end;f++){
      if(spokenAt[f])throw Error('Overlapping measured actor dialogue');
      spokenAt[f]=row;
    }
  }
  let bounds=new Map(acts.map(a=>[a.id,project.actionBoundary(a.id)]));
  const carried=Object.entries(v.props).find(([,p])=>p.kind==='parcel');
  const staticSolids=[],movingSolids=[];
  function solid(id,kind,owner,box){
    return {id,kind,owner,box,radius:boundsRadius(box)};
  }
  if(carried){
    scene.updateMatrixWorld(true);
    const doorRoots=new Map([...gates.entries()].map(([id,g])=>[g.panel.node,id]));
    for(const [object,{id,kind}] of inanimate) object.traverse(mesh=>{
      if(!mesh.isMesh||!mesh.visible)return;
      let parent=mesh.parent,door;
      while(parent){if(doorRoots.has(parent)){door=doorRoots.get(parent);break;}parent=parent.parent;}
      const key=id+':'+staticSolids.length+':'+movingSolids.length;
      const shape=orientedBounds(mesh);
      if(door)movingSolids.push({key,door,mesh});
      else staticSolids.push(solid(key,kind,id,shape));
    });
  }
  function applyBundle(next){
    const checked=compileProject(next.project);
    bundle=next;v=next.visual;project=checked;def=project.snapshot();acts=def.staging.actions;
    bounds=new Map(acts.map(a=>[a.id,project.actionBoundary(a.id)]));
  }
  const lead=v.lead;
  const meshes=new Map([...models,...rigs.entries()].map(([id,m])=>[id,m.root??m]));
  // Extend the existing facial rig only for the new expressive states.
  // The accepted SOL-03 actor and its geometry stay byte-for-byte unchanged.
  const expressions=new Map();
  function express(id,pose,marks){
    const smile=pose.facial.emotion==='joyful'?1:pose.facial.emotion==='embarrassed'?.35:0;
    let corners=expressions.get(id);
    if(smile&&!corners){
      const head=marks.torsoVolume.parent.children.find(node=>node.isGroup);
      if(!head)throw Error('Missing actor head group for expression');
      corners=[-1,1].map(side=>box(head,0x875045,.225,-.084,side*.046,.016,.009,.017,{cast:false}));
      expressions.set(id,corners);
    }
    const strength=smile*pose.facial.intensity;
    for(const [i,corner] of (corners??[]).entries()){
      const side=[-1,1][i],mouth=pose.facial.mouth;
      const widths={closed:.078,ajar:.098,open:.100,wide:.117,round:.068};
      const heights={closed:.005,ajar:.023,open:.046,wide:.067,round:.060};
      const height=mouth==='closed'?.005:heights[mouth]*(.63+.37*pose.facial.strength);
      corner.visible=strength>.05&&mouth!=='round';
      corner.position.set(.225,-.086+(mouth==='closed'?0:height*.01)+strength*.016,side*widths[mouth]*.51);
      corner.rotation.x=side*strength*.65;
    }
  }
  function setFrame(f,calibration=null){
    const frame=project.frameAt(f),shot=frame.shot;
    const fid=bundle.fragments.find(x=>x.start<=f&&f<x.end)?.fragment_id;
    const macro=acts.filter(a=>active(a,f));
    const poses=new Map(),marks=new Map(),physical=[],audioGates={};
    doorStates.clear();
    for(const [id,g] of gates){
      const a=macro.find(x=>x.type==='set-gate'&&x.gate===id);
      const u=a?progress(f,a):0;
      // The seated driver first secures the handle, then pulls. The later
      // start only changes the door swing, not the boarding or seat track.
      const driveStart=g.kind==='car'&&a?.to==='closed'?.31:.24;
      const phase=smooth((u-driveStart)/(.94-driveStart));
      if(a&&g.kind==='house'){
        const inside=v.doorUse?.[a.id]?.side==='inside'||frame.objects[v.gateActors?.[a.id]??lead].position[0]<registry.get(id).position[0];
        const swing=doorSwing(u,inside,a.to==='open');
        const fraction=a.to==='open'?swing.sweep:1-swing.sweep;
        g.panel.setAngle(fraction);
        doorStates.set(id,{...swing,inside,fraction,action_id:bundle.links[a.id].action_id});
      }else g.panel.set(a?(a.to==='open'?phase:1-phase):frame.objects[id].openness==='open'?1:0);
      if(bundle.captureAudio)audioGates[id]={angle:g.panel.node.rotation.y,kind:g.kind};
    }
    for(const [id,rig] of rigs){
      if(v.actors[id].watch){
        // Replay by frame, not by call order: seeking/backward/cache probes are deterministic.
        const updated=acts.findLast(a=>a.actor===id&&a.start<=f&&v.actionProperties?.[a.id]?.clock_value);
        rig.setDisplayTime(updated?v.actionProperties[updated.id].clock_value:v.actors[id].watch);
      }
      const state=frame.objects[id],anchor=from(state.position);
      const lastDoorStep=acts.findLast(a=>a.actor===id&&a.end<=f&&v.doorSteps?.[a.id]);
      const heading0=v.doorSteps?.[lastDoorStep?.id]?.endHeading??(v.actors[id].facing===-1?Math.PI:0);
      const moving=macro.find(a=>a.actor===id&&['move','pass'].includes(a.type));
      const b=acts.find(a=>a.actor===id&&a.type==='board'&&f>=a.start);
      const walk=moving?gait(from(bounds.get(moving.id).initial[id].position),from(bounds.get(moving.id).target[id].position),
        moving,f,{startHeading:heading0,endHeading:heading0,continuousHeight:true,...v.doorSteps?.[moving.id]}):null;
      const board=b?boarding(from(bounds.get(b.id).initial[id].position),from(bounds.get(b.id).target[id].position),progress(f,b)):null;
      const hips=board?.hips??walk?.hips??anchor.clone().setY(hipHeight);
      const profile=(v.stumbles??[]).find(x=>x.actor===id&&x.start<=f&&f<x.end);
      const stumblePose=stumbleSample(f,profile);
      if(profile)hips.copy(relative(hips,heading0,stumblePose.shift,stumblePose.drop,0));
      let heading=board?.heading??walk?.heading??heading0;
      const feet=board?.feet??walk?.feet??sides.map(s=>({at:stance(anchor,heading,s),plant:'idle:'+s,yaw:heading}));
      const poseAction=macro.find(a=>a.actor===id&&a.type==='pose');
      const watch=poseAction?.to==='look-at-wrist'?windowed(f,poseAction.start,poseAction.start+12,poseAction.end-12,poseAction.end):0;
      const lookProp=poseAction?.to==='look-at-parcel'?pulse(f,poseAction):0;
      const stumble=stumblePose.lean/.44;
      const reach=profile&&!profile.unladen&&f>=profile.launch&&f<=profile.settle?1:0;
      const react=poseAction?.to==='seated-gesture'?pulse(f,poseAction):0;
      const engine=macro.find(a=>a.driver===id&&a.type==='attempt-start');
      const effort=pulse(f,engine);
      const wrists=sides.map(side=>relative(hips,heading,.075+side*(walk?.stride??0)*.20+(board?.seatSupport ? .25 : 0)+react*.22,
        -.23+(board?.seatSupport ? .39 : 0)+react*.4,side*.249));
      wrists[0].lerp(relative(hips,heading,.408,.407,-.10),watch);
      const touch=[null,null];
      const car=[...vehicles.values()][0];
      if(car&&id===lead)car.setIgnition(effort);
      if(engine&&car){
        touch[0]={point:car.steeringPoint(),weight:effort,kind:'steering'};touch[1]={point:car.ignition(),weight:effort,kind:'ignition'};
      }
      let doorLean=0;
      const gate=macro.find(a=>a.type==='set-gate');
      if(gate&&id===(v.gateActors?.[gate.id]??lead)){
        const g=gates.get(gate.gate),weight=pulse(f,gate);
        if(g.kind==='house'){
          const state=doorStates.get(gate.gate);
          const point=g.panel.point(state.inside?g.panel.inside:g.panel.outer);
          const turn=state.inside?0:Math.PI;
          // Physical contact ends when the door starts coasting. The wrist
          // returns from the release point, never chasing a departing handle.
          // Keep the contact weight (used by SOL-09) independent of the IK blend.
          let weight=state.grip;
          const actualPoint=point.clone();
          if(state.inside&&gate.to==='open'&&state.coasting){
            const u=progress(f,gate),duration=gate.end-gate.start;
            const elapsed=(u-.49)*duration;
            weight=1-smooth(elapsed/Math.min(10,.40*duration));
            g.panel.setAngle(doorSwing(.49,true,true).sweep);
            point.copy(g.panel.point(g.panel.inside));
            g.panel.setAngle(state.fraction);
          }
          heading+=Math.atan2(Math.sin(turn-heading),Math.cos(turn-heading))*weight;
          const hand=state.inside?1:0;
          const shoulder=relative(hips,heading,.016,.392,sides[hand]*.228);
          const toward=point.clone().sub(shoulder);toward.y=0;
          const shift=Math.min(.22,Math.max(0,toward.length()-.46))*weight;
          if(shift>0)hips.addScaledVector(toward.normalize(),shift);
          touch[hand]={point,actualPoint,weight:state.grip,poseWeight:weight,kind:'handle'};
          doorLean=.16*weight;
        }else{
          const marker=gate.to==='open'?g.panel.outer:g.panel.inner;
          const u=progress(f,gate),grip=gate.to==='open'?smooth(u/.22)*(1-smooth((u-.43)/.32)):smooth(u/.17)*(1-smooth((u-.76)/.24));
          touch[gate.to==='open'?1:0]={point:g.panel.point(marker),weight:grip,kind:'handle'};
        }
      }
      const face=v.faces[fid]?.actors.find(a=>a.actor===id);
      const intensity=face?.onset==='after_cause'?Math.max(stumble,react,reach,watch*.6):.4;
      const blink=face?.blink==='rare'?0:Math.max(0,1-Math.abs(f%67-31)/2);
      const relief=profile?windowed(f,profile.settle,profile.settle+9,profile.end-12,profile.end-1):0;
      const facial={mouth:'closed',strength:0,lineId:null,
        emotion:intensity>.01?(face?.emotion??'neutral'):'neutral',intensity,
        blink,gaze:[0,face?.gaze==='down'?-.6:face?.gaze==='interaction'?-.3:0]};
      if(speech&&(!calibration||calibration.reviewProbe)){
        const mouth=sampleFace(speech,id,f);
        Object.assign(facial,{mouth:mouth.mouth,strength:mouth.strength,lineId:mouth.lineId});
      }
      const p={hips,heading,feet,wrists,touch,lean:(walk?.lean??0)*.3,
        leanAngle:-(walk?.lean??0)-stumblePose.lean-effort*.08-react*.06-doorLean,
        twist:(walk?.stride??0)*-.11,roll:(walk?.sway??0)*.035+stumble*.12,
        torsoDrop:react*.035+relief*.023,reactionWeight:react,headYaw:0,headTilt:-watch*.38-stumble*.16+react*.22+relief*.23-lookProp*.64,blink,look:watch,
        emotion:intensity,facial,grip:[.20,.20],presentWatch:watch,
        stumblePose,boarding:board,seatedKnees:board?{weight:board.kneeSeated,z:[null,1.1],trailUp:board.trailKneeUp,trailPole:.45,trailPoleZ:-.40}:null};
      poses.set(id,p);
    }
    // A single prop mesh and a single ownership track. Drive carried position
    // from the very same continuous gait sample, not the linear SOL-02 root.
    const parcelEntry=carried;
    let parcelInfo=null;
    if(parcelEntry){
      const [id]=parcelEntry,st=frame.objects[id],g=models.get(id);
      const transfer=macro.find(a=>a.type==='parcel-transfer'),catching=macro.find(a=>a.type==='parcel-catch'),
        release=macro.find(a=>a.type==='parcel-release');
      const carry=who=>{
        const p=poses.get(who);
        // Close overhead around a physical gate calls for a chest-high
        // narrow carrying pose. Keep the same world parcel and re-solve both
        // grips from its faces; the offset varies continuously with position.
        const nearest=Math.min(Infinity,...[...gates.entries()].filter(([,g])=>g.kind==='house').map(([key])=>{
          const [x,,z]=registry.get(key).position;
          return Math.hypot(p.hips.x-x,p.hips.z-z);
        }));
        const tuck=.09*smooth((1.10-nearest)/.38);
        return relative(p.hips,p.heading,.43-tuck+p.stumblePose.extension,1.22-hipHeight+p.stumblePose.lift,0);
      };
      let center=from(st.position),yaw=0;
      const previousTransfer=acts.findLast(a=>a.type==='parcel-transfer'&&a.prop===id&&f>=a.start);
      const carrier=st.holder&&poses.get(st.holder);
      if(carrier){
        yaw=carrier.heading;
        // Transfer preserves the object's world orientation; a subsequent
        // change in the receiver's heading rotates it relative to that grip.
        if(previousTransfer&&st.holder===previousTransfer.receiver)yaw+=Math.PI;
        if(!st.settling)center=carry(st.holder);
      }
      if(transfer){
        const u=progress(f,transfer),a=poses.get(transfer.actor);
        center=carry(transfer.actor).lerp(carry(transfer.receiver),smooth((u-.30)/.39));yaw=a.heading;
      }
      if(release||catching){yaw=(v.stumbles??[]).find(x=>x.prop===id&&x.launch<=f&&f<x.end)?.heading??yaw;}
      g.position.copy(center);g.rotation.y=yaw;
      const helpers=new Map();
      if(st.holder)helpers.set(st.holder,1);
      if(transfer){
        const u=progress(f,transfer);
        helpers.set(transfer.actor,1-smooth((u-.69)/.21));
        helpers.set(transfer.receiver,smooth(u/.30));
      }
      // A ballistic release has no supporting hand. Aim toward the free
      // object during reach; on the actual impact frame acquire both grips.
      if(release)helpers.set(release.actor, 1-.2*Math.sin(Math.PI*progress(f,release)));
      if(catching)helpers.set(catching.actor,1);
      for(const [who,weight] of helpers){
        const p=poses.get(who),direction=Math.cos(p.heading-yaw)>=0?1:-1;
        // Grasp the near corners in the parcel's local frame. Opposing
        // participants use different corners, not the same palm coordinates.
        for(const [i,s] of sides.entries()){
          // Keep the palm parallel to the surface until it has moved clear;
          // only then blend back to the free-arm pose. Approaching grips use
          // the same path in reverse. No solid is crossed on release.
          const air=release?Math.sin(Math.PI*progress(f,release)):0;
          const out=release ? .185*air : .22*(1-weight),back=release ? .235*air : .08*(1-weight);
          p.touch[i]={point:relative(center,yaw,-direction*(.11+back),.045,direction*s*(.20+out)),
            normal:relative(vec(),yaw,0,0,-direction*s),tangent:relative(vec(),yaw,direction,0,0),
            weight,poseWeight:release?1:smooth(weight/.30),kind:release||weight<.999?'reach':'parcel',target:id};
        }
        p.grip=[.6*weight,.6*weight];
      }
      parcelInfo={id,holder:st.holder,grip:st.grip,grippers:st.grippers,settling:st.settling,
        center:arr(center),yaw,helpers:[...helpers],velocity:st.velocity};
    }
    const knock=macro.find(a=>a.type==='knock');
    if(knock){
      const p=poses.get(knock.actor),g=gates.get(knock.gate);
      const phase=progress(f,knock);
      const holding=parcelInfo?.holder===knock.actor;
      const travel=holding?.10:0;
      const repeats=v.actionProperties?.[knock.id]?.repeat_count??3;
      const u=(phase-travel)/(1-2*travel)*repeats;
      const beat=Math.max(0,Math.min(repeats-1e-8,u))%1;
      const weight=smooth(beat/.32)*(1-smooth((beat-.55)/.36));
      const point=g.panel.point(holding?[.055,1.47,.93]:[.055,1.31,.73]);
      if(holding){
        const grip=p.touch[0];
        const sideways=relative(vec(),p.heading,0,0,-1);
        const outside=grip.point.clone().addScaledVector(sideways,.13).add(vec(0,.15,0));
        if(phase<travel||phase>1-travel){
          const q=smooth(Math.min(phase,1-phase)/travel);
          p.touch[0]={...grip,point:grip.point.clone().lerp(outside,q),kind:q<.0001?'parcel':'clearance'};
        }else{
          // Travel and impact are outside the volume instead of crossing
          // from a relaxed hand position through its front face.
          p.wrists[0].copy(outside.clone().addScaledVector(sideways,.035).add(vec(.015,.01,0)));
          p.touch[0]={point,weight,kind:'knuckle',target:knock.gate};
        }
      }else p.touch[0]={point,weight,kind:'knuckle',target:knock.gate};

    }
    for(const [id,p] of poses){
      let m=rigs.get(id).setPose(p);
      if(p.reactionWeight){
        const point=m.face.clone().add(relative(vec(),p.heading,.015,.085,-.055));
        p.touch[0]={point,weight:p.reactionWeight,kind:'face'};p.wrists[1]=relative(p.hips,p.heading,.12,.1,.23);
        m=rigs.get(id).setPose(p);
      }
      express(id,p,m);
      marks.set(id,m);
      physical.push({id,hips:arr(p.hips),feet:m.feet.map((x,i)=>({point:arr(x.at),plant:x.plant,
        sole:+(x.at.y-.107).toFixed(5),knee:m.legJoints[i].kneeDeg,joint:arr(m.legJoints[i].knee),error:m.legJoints[i].error})),
        hands:m.hands.map(x=>arr(x.tip)),wrists:m.hands.map(x=>arr(x.wrist)),
        contacts:p.touch.map((x,i)=>x?{kind:x.kind,weight:x.weight,distance:(x.actualPoint??x.point).distanceTo(m.hands[i].contact)}:null),
        seat:frame.objects[id].seat,boarding:p.boarding?.seatSupport??false,lean:p.leanAngle,heading:p.heading});
    }
    if(calibration?.physicsOnly){
      if(!parcelInfo)return null;
      scene.updateMatrixWorld(true);
      const object=orientedBounds(models.get(parcelInfo.id).children[0]);
      const actors=[...marks].flatMap(([id,m])=>{
        const head=m.torsoVolume.parent.children.find(node=>node.isGroup);
        const pelvis=rigs.get(id).root.children[0].children.find(node=>node.isMesh);
        const arrays=[['torso',[m.torsoVolume]],['head',head.children.filter(node=>node.isMesh).slice(0,3)],
          ['pelvis',[pelvis]],['palm',m.palmVolumes],['arm',m.armVolumes.flat()],['finger',m.fingerVolumes.flat()]];
        return arrays.flatMap(([kind,meshes])=>meshes.map((mesh,i)=>solid(id+':'+kind+':'+i,kind,id,orientedBounds(mesh))));
      });
      const moving=movingSolids.map(({key,door,mesh})=>solid(key,'door',door,orientedBounds(mesh)));
      const carrier=parcelInfo.holder??parcelInfo.helpers[0]?.[0]??null;
      const body=actors.find(x=>x.owner===carrier&&x.kind==='torso');
      const releasing=macro.some(a=>a.type==='parcel-release');
      const grips=parcelInfo.helpers.flatMap(([id,weight])=>{
        if(weight<.999||releasing)return [];
        const subject=physical.find(x=>x.id===id);
        return subject.contacts.flatMap((contact,i)=>contact?.kind==='parcel'?[{id,hand:i,error:contact.distance}]:
          knock?.actor===id&&i===0?[]:[{id,hand:i,error:null}]);
      });
      return {f,box:object,carrier,body,grips,solids:[...actors,...moving,...staticSolids],physical,
        action_ids:frame.actions};
    }
    const plan=v.shots[shot.id]??{subject:lead,scale:'medium',angle:'side',movement:'follow'};
    const subject=plan.subject, primary=marks.get(lead),p=poses.get(lead),rig=rigs.get(lead);
    const watchId=Object.entries(v.props).find(([,x])=>x.kind==='watch')?.[0];
    const carId=Object.keys(v.props).find(x=>v.props[x].kind==='car');
    const doorId=Object.keys(v.props).find(x=>v.props[x].kind==='door');
    const curbId=Object.keys(v.props).find(x=>v.props[x].kind==='curb');
    const target=primary.torso.clone(), eye=from(shot.cameraPosition);
    const watchAct=macro.find(a=>a.type==='pose'&&a.to==='look-at-wrist');
    const lookAct=macro.find(a=>a.type==='pose'&&a.to==='look-at-parcel');
    const gateAct=macro.find(a=>a.type==='set-gate'),passAct=macro.find(a=>a.type==='pass');
    const boardAct=macro.find(a=>a.type==='board'),engineAct=macro.find(a=>a.type==='attempt-start');
    const transfer=macro.find(a=>a.type==='parcel-transfer');
    const shoulder=plan.scale==='wide'?1.13:1;
    let fov=plan.scale==='wide'?67:plan.scale==='close'?38:55;
    camera.up.set(0,1,0);
    // A hard cut must also suppress the roll into and out of the macro lens.
    // Keep the staging camera level until the dial is held still.
    const manualInsert=watchAct&&bundle.detailInserts?.includes(watchAct.id);
    if(watchAct&&p.presentWatch>0&&(!manualInsert||p.presentWatch>.98)){
      const point=worldPoint(rig.watchCase,0,.043,0);
      const normal=worldPoint(rig.watchCase,0,1.043,0).sub(point).normalize();
      const blend=smooth((p.presentWatch-.60)/.38);
      const screenUp=worldPoint(rig.watchCase,0,.043,-1).sub(point).normalize();
      camera.up.lerp(screenUp,blend).normalize();
      target.lerp(point,blend);
      eye.lerp(point.clone().addScaledVector(normal,.65*shoulder).addScaledVector(screenUp,.025),blend);
      fov+=(31-fov)*blend;
    }else if(carId&&p.boarding&&frame.objects[lead].seat&&!gateAct){
      const cp=from(frame.objects[carId].position);
      target.copy(primary.face).add(vec(.19,-.27,.06));
      eye.copy(cp).add(engineAct?vec(.43,1.59,.58):vec(.56,1.43,.34));fov=78;
    }else if(carId&&(boardAct||gateAct?.gate===carId+'-door')){
      const cp=from(frame.objects[carId].position);
      target.copy(cp).add(vec(.10,.91,-.76));eye.copy(cp).add(gateAct?.to==='closed'?vec(-.28,1.52,-.96):vec(-1.68,2.1,-3.3));fov=gateAct?.to==='closed'?84:60;
    }else if(doorId&&(gateAct?.gate===doorId||passAct?.gate===doorId||p.hips.x<registry.get(doorId).position[0])){
      const dp=from(registry.get(doorId).position);
      const inside=p.hips.x<dp.x;
      target.copy(primary.torso).lerp(dp,.30);
      if(inside)eye.copy(dp).add(vec(-1.22, .89, 1.38*shoulder));
      else eye.copy(dp).add(vec(2.1*shoulder,1.12,1.34));
      fov=inside?82:65;
    }else if(lookAct&&parcelInfo){
      const looker=marks.get(lookAct.actor),heading=poses.get(lookAct.actor).heading;
      target.copy(looker.head).lerp(from(parcelInfo.center),.55);
      eye.copy(target).add(vec(Math.cos(heading)*1.12,1.05,2.4));
      fov=56;
    }else if(transfer&&parcelInfo){
      target.copy(from(parcelInfo.center)).add(vec(0,.15,0));
      eye.copy(target).add(vec(.20,2.0,2.8*shoulder));fov=59;
    }else if(parcelInfo){
      target.copy(primary.torso).lerp(from(parcelInfo.center),.32);
      if(macro.some(a=>bundle.links[a.id]?.macro==='trip')){
        target.lerp(from(registry.get(curbId).position).add(vec(0,.65,0)),.45);
      }
      const tripping=macro.some(a=>bundle.links[a.id]?.macro==='trip');
      const approaching=macro.some(a=>bundle.links[a.id]?.macro==='approach_recipient');
      eye.copy(target).add(tripping?vec(-1.15*shoulder,1.2,3.0):
        approaching?vec(-1.4*shoulder,1.5,3.4):vec(1.7*shoulder,1.5,3.4));fov=60;
    }
    const catchSequence=(v.stumbles??[]).find(x=>x.shotStart<=f&&f<x.end);
    if(catchSequence){
      target.copy(from(catchSequence.anchor)).add(vec(.27,.96,0));
      eye.copy(target).add(vec(1.0*shoulder,.86,3.0*shoulder));
      fov=55;
    }
    scene.updateMatrixWorld(true);
    function setCamera(e,t,field){camera.position.copy(e);camera.fov=field;camera.updateProjectionMatrix();camera.lookAt(t);camera.updateMatrixWorld(true);}
    setCamera(eye,target,fov);
    function belongs(node,root){while(node){if(node===root)return true;node=node.parent;}return false;}
    function visible(point,ignore=[]){
      const ndc=point.clone().project(camera),line=point.clone().sub(camera.position);
      ray.set(camera.position,line.clone().normalize());ray.far=Math.max(0,line.length()-.018);
      const blocked=ray.intersectObjects(scene.children,true).find(hit=>{
        let n=hit.object;while(n){if(!n.visible)return false;n=n.parent;}
        return hit.object.isMesh&&!hit.object.material.transparent&&!ignore.some(x=>x&&belongs(hit.object,x));
      });
      const owner=blocked&&(
        [...rigs.entries()].find(([,r])=>belongs(blocked.object,r.root))?.[0]??
        [...gates.entries()].find(([,g])=>belongs(blocked.object,g.panel.node))?.[0]??
        [...vehicles.entries()].find(([,r])=>belongs(blocked.object,r.root))?.[0]??
        [...models.entries()].find(([,m])=>belongs(blocked.object,m))?.[0]??'environment');
      return {ndc:arr(ndc),inFrame:Math.abs(ndc.x)<1&&Math.abs(ndc.y)<1&&ndc.z<1&&ndc.z>-1,
        clear:!blocked,occluder:owner??null};
    }
    const markerSpecs=[];
    const emit=(a,name,point,ignore=[])=>markerSpecs.push({action_id:bundle.links[a.id].action_id,marker:name,points:Array.isArray(point)?point:[point],ignore});
    const handPoints=(r,i)=>[
      ...[[0,-.045,0],[.046,-.025,.036],[.046,-.078,-.036],[-.046,-.025,-.036],[-.046,-.078,.036],
        [0,-.096,.045],[0,-.096,-.045]].map(q=>worldPoint(r.handRoots[i],...q)),
      ...r.fingerVolumes[i].map(mesh=>worldPoint(mesh,0,0,0)),
    ];
    function measureMarker(m){
      const samples=m.points.map(point=>visible(point,m.ignore)),good=samples.filter(x=>x.clear&&x.inFrame);
      const picked=good[0]??samples[0],need=m.points.length===1?1:2;
      const clearPoints=m.points.filter((q,i)=>samples[i].clear&&samples[i].inFrame);
      const span=Math.max(0,...clearPoints.flatMap((q,i)=>clearPoints.slice(i+1).map(r=>q.distanceTo(r))));
      return {...picked,inFrame:samples.some(x=>x.inFrame),clear:good.length>=need&&(need===1||span>=.025),
        visible_points:good.length,total_points:samples.length,visible_span:span,occluders:samples.map(x=>x.occluder)};
    }
    function cameraInside(point){
      let inside=false;
      scene.traverse(mesh=>{
        if(inside||!mesh.isMesh||mesh.material.transparent)return;
        let node=mesh;while(node){if(!node.visible)return;node=node.parent;}
        const geo=mesh.geometry;if(!geo.boundingBox)geo.computeBoundingBox();
        const local=mesh.worldToLocal(point.clone());
        if(geo.boundingBox.containsPoint(local))inside=true;
      });
      return inside;
    }
    const actorMarker=a=>{
      const who=currentCameraPolicy?(a.actor??a.driver??v.gateActors?.[a.id]??lead):null;
      if(who===null){emit(a,'actor',[primary.torso,primary.head,p.hips,...primary.feet.map(foot=>foot.at)],[rig.root]);return;}
      const m=marks.get(who),pose=poses.get(who);
      emit(a,'actor',[m.torso,m.head,pose.hips,...m.feet.map(foot=>foot.at)],[rigs.get(who).root]);
    };
    const anatomy=[
      {marker:'head',points:[primary.head,primary.head.clone().add(vec(0,.27,0))],ignore:[rig.root]},
      {marker:'face',points:primary.faceMarkers,ignore:[]},
      {marker:'chest',points:[primary.torso],ignore:[rig.root]},
      {marker:'pelvis',points:[p.hips],ignore:[rig.root]},
      ...primary.feet.map((foot,i)=>({marker:'foot-'+i,points:[foot.at],ignore:[rig.root]})),
      ...primary.hands.map((hand,i)=>({marker:'hand-'+i,points:handPoints(primary,i),ignore:[primary.handRoots[i]]})),
    ];
    const toe=relative(primary.feet[1].at,primary.feet[1].yaw??p.heading,.1935,-.05,0);
    let toeDistance=null;
    for(const a of macro){
      const m=bundle.links[a.id]?.macro;
      if(!m)continue;
      if(m==='watch'){
        if(p.presentWatch>.98){
          for(const [i,mark] of rig.watchMarks.filter(x=>x.on).entries())
            emit(a,'dial-'+i,worldPoint(rig.watchCase,...mark.point),[rig.watchCase]);
        }
      }else if(m==='open'||m==='close'){
        actorMarker(a);
        const who=currentCameraPolicy?(v.gateActors?.[a.id]??a.actor??lead):null;
        const opener=who===null?primary:marks.get(who);
        for(const [i,t] of (who===null?p:poses.get(who)).touch.entries())if(t?.kind==='handle'&&t.weight>.95)
          emit(a,'handle',handPoints(opener,i),[opener.handRoots[i]]);
      }else if(['exit','enter','approach_gate','approach_car','approach_recipient','stand','recover','carry_run','react','board','run_toward','look_prop','approach_holder','clear_threshold','withdraw_gate'].includes(m)){
        actorMarker(a);
        if(m==='recover'&&catchSequence)emit(a,'recovery-face',primary.faceMarkers);
        if(m==='look_prop'&&parcelInfo)emit(a,'parcel',boxCorners(from(parcelInfo.center),parcelInfo.yaw,registry.get(parcelInfo.id).size),[models.get(parcelInfo.id)]);
        if(m==='react'){
          emit(a,'face',primary.faceMarkers);
          for(const [i,t] of p.touch.entries())if(t?.kind==='face'&&t.weight>.95)emit(a,'facepalm',handPoints(primary,i),[primary.handRoots[i]]);
        }
      }else if(m==='start_fail'){
        actorMarker(a);
        for(const [i,t] of p.touch.entries())if(t&&t.weight>.8)
          emit(a,t.kind,handPoints(primary,i),[primary.handRoots[i]]);
      }else if(m==='trip'){
        actorMarker(a);
        if(macro.some(q=>q.type==='pose'&&q.to==='stumble')){
          const o=registry.get(curbId);
          const edge=o.position[0]-o.size[0]/2;
          toeDistance=Math.hypot(Math.max(0,edge-toe.x,toe.x-(o.position[0]+o.size[0]/2)),
            Math.max(0,toe.y-(o.position[1]+o.size[1]/2),-toe.y),Math.max(0,Math.abs(toe.z-o.position[2])-o.size[2]/2));
          const foot=primary.feet[1],yaw=foot.yaw??p.heading;
          // Sample the visible upper edge of the toe block. The independent
          // distance probe above still uses the actual impact point.
          const toeSurface=[[-.055,.019],[.055,.019],[0,.029]].map(([side,height])=>
            relative(foot.at,yaw,.157,height,side));
          emit(a,'toe',toeSurface,[primary.shoeRoots[1]]);
          emit(a,'obstacle',from(o.position),[models.get(curbId)]);
        }
      }else if(['release','catch','transfer'].includes(m)&&parcelInfo){
        emit(a,'parcel',from(parcelInfo.center),[models.get(parcelInfo.id)]);
        if(m==='catch'||m==='transfer'&&parcelInfo.grip==='shared_grip'){
          for(const [who,weight] of parcelInfo.helpers)if(weight>.95){
            const r=marks.get(who);
            for(const [i,h] of r.hands.entries())emit(a,who+'-hand-'+i,handPoints(r,i),[r.handRoots[i]]);
          }
        }
      }
    }
    const tail=acts.at(-1);
    const holdingShot=macro.length===0&&f>=tail.end?acts.findLast(a=>a.end===tail.end&&
      (a.type==='parcel-transfer'||a.type==='set-gate'||a.type==='pose'&&a.to==='seated-gesture')):null;
    const critical=gateAct??passAct??engineAct??transfer??macro.find(a=>a.type==='pose'&&a.to==='seated-gesture')??holdingShot;
    const innerPull=v.doorUse?.[critical?.id]?.step_back;
    const reachDetail=innerPull&&f<pullCut(critical);
    const group=catchSequence?'catch-'+catchSequence.launch:reachDetail?critical.id+'-reach':critical?.id;
    const insert=watchAct&&p.presentWatch>.98;
    const shotId=group??(watchAct?.id??boardAct?.id??shot.id);
    const house=doorId&&(gateAct?.gate===doorId||passAct?.gate===doorId);
    const latch=carId&&gateAct?.gate===carId+'-door'&&gateAct.to==='closed';
    const scale=insert||critical&&(engineAct||latch||innerPull||critical.to==='seated-gesture'||critical.type==='parcel-transfer')?'close':plan.scale;
    if(calibration?.collect){
      const options=[{eye:eye.clone(),target:target.clone(),fov}];
      const aim=target.clone();
      const push=(c,t,field)=>options.push({eye:c,target:t.clone(),fov:field});
      if(house&&reachDetail){
        const dp=from(registry.get(doorId).position);
        const t=vec(dp.x+.49,1.15,dp.z-.04);
        for(const x of [.48,.75,1.12,1.55,1.92])for(const y of [1.30,1.64,1.93,2.22,2.53])
          for(const z of [.32,.58,.86,1.20,1.56]){
            const c=vec(dp.x+x,y,dp.z+z);
            push(c,t,Math.min(89,Math.max(61,2*Math.atan(1.02/c.distanceTo(t))*180/Math.PI)));
          }
      }else if(house){
        const dp=from(registry.get(doorId).position),sign=p.hips.x<dp.x?-1:1;
        const retreat=innerPull;
        const xValues=retreat?[-1.58,-1.35,-1.1,-.82,-.60]:
          sign<0?[-.44,-.70,-.9,-1.30,-1.6]:[.65,.85,1.27,1.66,2.1,2.55];
        for(const x of xValues)for(const y of [1.32,1.76,2.07])for(const z of (retreat?[-.88,-.54,-.27,.20,.45,.75,.98]:[-1.40,-1.05,.72,1.05,1.42])){
          const c=vec(dp.x+x,y,dp.z+z);
          const t=vec(dp.x+(retreat?-.18:gateAct?.to==='closed'?.40:sign*.24),1.08,dp.z);
          const lens=Math.min(96,Math.max(61,2*Math.atan(1.18/c.distanceTo(t))*180/Math.PI));
          push(c,t,lens+(plan.scale==='wide'?5:0));
        }
        if(retreat){
          // An inward-side pull is framed over the near shoulder. The
          // camera may recede with the actor while facing the latch.
          for(const y of [1.50,1.78,1.98,2.22,2.48,2.68])for(const x of [-.24,-.44,-.68,-1.02])
            for(const z of [-.49,-.27,.23,.40,.65,.90]){
              const c=vec(dp.x+x,y,dp.z+z);
              const t=vec(dp.x+.24,1.13,dp.z-.09),endTarget=vec(dp.x-.29,1.20,dp.z+.18);
              push(c,t,76);
              if(Math.abs(z)<.5&&y<2.1){
                const start=c.clone().add(vec(.31,0,0)),end=c.clone().add(vec(-.60,.07,0));
                options.push({eye:start,target:t,fov:78,endEye:end,endTarget});
              }
            }
        }

      }else if(carId&&(gateAct||engineAct||critical?.to==='seated-gesture')){
        const cp=from(frame.objects[carId].position);
        const points=markerSpecs.flatMap(x=>x.points.slice(0,1));
        if(points.length)aim.copy(points.reduce((sum,q)=>sum.add(q),vec()).multiplyScalar(1/points.length));
        for(const x of (latch?[.68,.78,.85,.92,.99,1.06,1.16]:[-.45,.05,.42,.68,.92,1.16]))
          for(const y of (latch?[1.49,1.57,1.62,1.70]:[1.24,1.44,1.62]))
          for(const z of (latch?[-1.28,-1.16,-1.10,-1.03,-.94,-.79,-.56,-.35]:[-1.48,-1.10,-.72,-.35,.05,.35,.72])){
          const c=cp.clone().add(vec(x,y,z)),d=c.distanceTo(aim);
          if(d>.34)push(c,aim,Math.min(96,Math.max(69,78/d*.95))+(plan.scale==='wide'?3:0));
        }
        if(latch)for(const x of [-.42,-.10,.18,.43,.69,.89])for(const y of [1.12,1.27,1.42,1.57])
          for(const z of [-.62,-.43,-.24,.03,.20])push(cp.clone().add(vec(x,y,z)),aim,80);
      }else if(parcelInfo){
        for(const y of [.65,1.15,2.2,2.9])for(const x of [-1.65,-.45,.25,1.65])for(const z of [-3.1,-1.7,.1,1.7,3.1]){
          const c=target.clone().add(vec(x,y,z));
          push(c,aim,(catchSequence?57:62)+(plan.scale==='wide'?4:0));
        }
        if(catchSequence){
          const focus=aim.clone().add(vec(.20,.04,0));
          for(const x of [1.90,2.25,2.55,2.9])for(const y of [.88,1.23,1.67])for(const z of [-.9,-.5,.1,.5,.9])
            push(focus.clone().add(vec(x,y,z)),focus,66+(plan.scale==='wide'?4:0));
        }
      }
      return options;
    }
    const spoken=spokenAt[f];
    const dominant=gateAct??passAct??boardAct??engineAct??transfer??watchAct??macro[0];
    const actionActor=dominant?.actor??dominant?.driver??v.gateActors?.[dominant?.id]??lead;
    // Keep the original staging view on both sides of the held dial.
    // An isolated review override at release would create a one-frame cut.
    const detailCut=insert&&manualInsert;
    const reviewed=manualInsert?null:calibration?.reviewCandidate??((!calibration||calibration?.reviewProbe)&&reviewViews.get(f));
    const chosen=calibration?.candidate??(group&&calibratedCameras.get(group));
    if(chosen){
      eye.copy(chosen.eye);target.copy(chosen.target);fov=chosen.fov;
      if(chosen.endEye){
        const u=gateAct?smooth((progress(f,gateAct)-.13)/.77):1;
        eye.lerp(chosen.endEye,u);target.lerp(chosen.endTarget,u);
      }
    }
    if(reviewed){
      const ids=reviewed.actors.length?reviewed.actors:[actionActor];
      const people=ids.map(id=>marks.get(id));
      const dialogue=reviewed.framing==='dialogue';
      target.copy(people.reduce((sum,m)=>sum.add(dialogue?m.face:m.torso),vec()).multiplyScalar(1/people.length));
      target.y+=dialogue?-.14:-.20;
      if(reviewed.framing==='door'&&gateAct){
        const {panel,kind}=gates.get(gateAct.gate);
        const leaf=panel.node.children.find(m=>m.isMesh);
        const center=worldPoint(leaf,0,0,0);
        const opening=from(registry.get(gateAct.gate).position);
        // Favor the stable opening while allowing the framing to follow
        // the actual leaf. The same geometry drives house and car doors.
        opening.y=kind==='car'?center.y+.32:1.04;
        target.copy(opening).lerp(center,reviewed.follow);
      }
      const direction=reviewed.angle*Math.PI/180;
      eye.copy(target).add(vec(Math.cos(direction)*reviewed.distance,reviewed.height,
                            Math.sin(direction)*reviewed.distance));
      camera.up.set(0,1,0);
      fov=reviewed.fov;
    }
    setCamera(eye,target,fov);
    const keyEvents=markerSpecs.filter(m=>!(latch&&m.marker==='actor')).map(m=>({action_id:m.action_id,marker:m.marker,...measureMarker(m)}));
    const cameraCollision=cameraInside(eye);
    const actorView=anatomy.map(m=>({marker:m.marker,...measureMarker(m)}));
    const body=anatomy.flatMap(m=>['head','chest','pelvis','foot-0','foot-1'].includes(m.marker)?m.points:[]);
    const extents=points=>{
      const ndc=points.map(q=>q.clone().project(camera));
      const [x0,x1,y0,y1]=[Math.min(...ndc.map(q=>q.x)),Math.max(...ndc.map(q=>q.x)),
        Math.min(...ndc.map(q=>q.y)),Math.max(...ndc.map(q=>q.y))];
      return {bounds:[x0,y0,x1,y1],width:(x1-x0)*360,height:(y1-y0)*640,
        margin:Math.min(1+x0,1+y0,1-x1,1-y1),inFront:ndc.every(q=>q.z>-1&&q.z<1)};
    };
    const bodyFrame=extents(body),headFrame=extents(anatomy[0].points);
    const subjectFrame=insert?extents(rig.watchMarks.filter(x=>x.on).map(x=>worldPoint(rig.watchCase,...x.point))):
      parcelInfo&&(catchSequence||transfer)?extents(boxCorners(from(parcelInfo.center),parcelInfo.yaw,registry.get(parcelInfo.id).size)):bodyFrame;
    const head=actorView[0],chest=actorView[2],pelvis=actorView[3];
    const actionVisible=scale==='close'?keyEvents.some(x=>x.clear&&x.inFrame&&x.marker!=='actor')||head.clear&&chest.clear:
      head.clear&&chest.clear&&(pelvis.clear||actorView[4].clear||actorView[5].clear)&&
        headFrame.margin>.025&&bodyFrame.margin>-.035;
    const flightGap=catchSequence&&parcelInfo?.grip==='in_flight'?Math.min(...primary.hands.map(h=>{
      const q=h.contact.clone().project(camera);
      const [x0,y0,x1,y1]=subjectFrame.bounds;
      return Math.hypot(Math.max(0,x0-q.x,q.x-x1)*360,Math.max(0,y0-q.y,q.y-y1)*640);
    })):null;
    const panel=house?gates.get(doorId).panel:null;
    const doorFrame=panel?extents([[0,.32,.18],[0,1.79,.72],panel.outer].map(q=>panel.point(q))):null;
    const composition={actionVisible,body:bodyFrame,head:headFrame,subject:subjectFrame,
      actor:actorView,door:doorFrame,flightGap};
    if(calibration?.candidate)return {composition,keyEvents,cameraCollision,scale};
    let review=null;
    if(cameraReviewEnabled){
      const actor=marks.get(actionActor),actorRig=rigs.get(actionActor);
      const hasBody=[actor.head,actor.torso,poses.get(actionActor).hips]
        .map(q=>visible(q,[actorRig.root])).filter(q=>q.clear&&q.inFrame).length>=2;
      const faceView=(id)=>{
        const m=marks.get(id);
        const facing=m.face.clone().sub(m.head).normalize().dot(eye.clone().sub(m.face).normalize());
        const face=measureMarker({points:m.faceMarkers,ignore:[]});
        const mouth=visible(m.mouth);
        const height=extents(m.faceMarkers).height;
        return {visible:facing>.16&&face.clear&&mouth.clear&&mouth.inFrame&&height>=32,
          facing,height,mouth_visible:mouth.clear&&mouth.inFrame,occluder:mouth.occluder,
          face_points:face.visible_points};
      };
      function gateWitness(){
        if(!gateAct)return false;
        // Test actual surface points of the moving leaf. A car occupant or
        // inside latch operator may deliberately be framed through the door
        // motion; neither a wall nor another actor can count as that action.
        const leafRoot=gates.get(gateAct.gate).panel.node;
        const panel=leafRoot.children.find(m=>m.isMesh);
        const sizes=panel.scale.toArray(),thin=sizes.indexOf(Math.min(...sizes));
        const other=[0,1,2].filter(i=>i!==thin);
        const side=Math.sign(panel.worldToLocal(eye.clone()).getComponent(thin))||1;
        const points=[[-.34,-.32],[.34,-.32],[-.34,.32],[.34,.32],[0,0]].map(([u,w])=>{
          const coordinates=[0,0,0];
          coordinates[thin]=side*.505;
          coordinates[other[0]]=u;
          coordinates[other[1]]=w;
          return worldPoint(panel,...coordinates);
        });
        const projected=extents(points);
        return projected.height>38&&projected.width>16&&measureMarker({points,ignore:[leafRoot]}).clear;
      }
      const focused=keyEvents.filter(m=>m.marker!=='actor');
      const detail=focused.some(m=>m.clear&&m.inFrame);
      const contacts=focused.filter(m=>m.clear&&m.inFrame&&
        (m.marker.startsWith('dial-')||m.marker.includes('-hand-')||['toe','handle','ignition','steering','parcel','obstacle','facepalm'].includes(m.marker)))
        .map(m=>m.action_id+'|'+m.marker);
      const speaker=spoken?{line:spoken.line,actor:spoken.actor,...faceView(spoken.actor)}:
        {line:null,actor:null,visible:false,height:0};
      let partnerVisible=0;
      if(spoken&&reviewed?.actors.length>1)
        partnerVisible=reviewed.actors.filter(id=>id!==spoken.actor&&faceView(id).visible).length;
      const showsLeaf=gateWitness();
      const resolved=dominant===undefined||transfer&&parcelInfo?.grip==='transferred';
      const speakingSubject=speaker.visible&&(resolved||speaker.actor===actionActor);
      const closingPortrait=resolved&&reviewed?.actors.some(id=>faceView(id).visible);
      // An observable gaze toward a held prop needs both an actor and the
      // actual prop. Seeing only the back of the actor is not a witness.
      const attentionVisible=lookAct&&hasBody&&focused.some(m=>m.marker==='parcel'&&m.clear&&m.inFrame);
      const witness=lookAct?(attentionVisible?'interaction':null):
        hasBody?'actor':detail?'interaction':showsLeaf?'door_leaf':
        speakingSubject||closingPortrait?'portrait':null;
      review={f,...(detailCut?{purpose:'prop_insert'}:{}),action:bundle.links[dominant?.id]?.action_id??'settled',shot:shotId,
        visible:witness!==null,witness,collision:cameraCollision,kind:dominant?.type??'settled',
        contacts,speaker,subjectHeight:subjectFrame.height,partnerVisible};
      if(calibration?.reviewProbe)return review;
      composition.actionVisible=review.visible&&!cameraCollision;
    }
    const parcelProbe=parcelInfo?{box:orientedBounds(models.get(parcelInfo.id).children[0]),
      actors:[...marks].map(([id,m])=>({id,torso:orientedBounds(m.torsoVolume),palms:m.palmVolumes.map(orientedBounds),arms:m.armVolumes.flat().map(orientedBounds),fingers:m.fingerVolumes.flat().map(orientedBounds)}))}:null;
    const vehicle=[...vehicles.values()][0],leadMarks=marks.get(lead);
    const boardingProbe=leadMarks.boardingVolumes?{
      pelvis:orientedBounds(leadMarks.boardingVolumes.pelvis),
      legs:leadMarks.boardingVolumes.legs.map(parts=>parts.map(orientedBounds)),
      solids:vehicle.boardingSolids.map(({name,kind,mesh})=>({name,kind,...orientedBounds(mesh)}))
    }:null;
    const lookMarks=lookAct&&marks.get(lookAct.actor);
    const attention=lookMarks&&parcelInfo?{
      actor:lookAct.actor,prop:parcelInfo.id,holder:parcelInfo.holder,
      angle_degrees:+(lookMarks.face.clone().sub(lookMarks.head).angleTo(from(parcelInfo.center).sub(lookMarks.head))*180/Math.PI).toFixed(3),
      visible:keyEvents.some(x=>x.action_id===bundle.links[lookAct.id]?.action_id&&x.marker==='parcel'&&x.clear&&x.inFrame)
    }:null;
    return {f,fragment:fid,...(lookAct?{prop_attention:attention}:{}),...(bundle.captureAudio?{audioGates,mouths:Object.fromEntries([...poses].map(([id,p])=>[id,{mouth:p.facial.mouth,lineId:p.facial.lineId}]))}:{}),doors:Object.fromEntries(doorStates),physical,parcel:parcelInfo,parcelProbe,toeDistance,boardingProbe,objects:frame.objects,actions:frame.actions,keyEvents,
      watch_readout:watchAct&&p.presentWatch>.98?rig.displayTime:null,
      ...(watchId?{watch_state:rigs.get(registry.get(watchId).actor)?.displayTime??rigs.get(lead).displayTime}:{}),
      camera:{position:arr(eye),target:arr(target),fov,shot_id:shotId,scale,composition,visibility:keyEvents,collision:cameraCollision,
        ...(review?{review}:{} )}};
  }
  function boxCorners(center,yaw,size){
    return [-1,1].flatMap(x=>[-1,1].flatMap(y=>[-1,1].map(z=>
      relative(center,yaw,x*size[0]/2,y*size[1]/2,z*size[2]/2))));
  }
  let carryReview=null;
  if(carried){
    const tests=()=>Array.from({length:def.frames},(_,f)=>setFrame(f,{physicsOnly:true}));
    const original=bundle;
    const initial=clearance(tests(),{detail:false});
    let best=initial, selected=bundle;
    const repairs=[];
    // The correction does not depend on camera, speech, or story identifiers.
    // Probe the same poses later used by the renderer and event sampler.
    if(!bundle.carryResolution){
      for(let attempt=0;attempt<3&&best.count;attempt++){
        const obstruction=best.collisions.find(c=>['torso','wall','door','vehicle','object'].includes(c.kind))
          ??best.collisions[0];
        const radius=Math.max(...registry.get(carried[0]).size)/2+.24;
        const plans=[...carryAlternatives(selected,obstruction,f=>project.frameAt(f).objects,radius)];
        let replacement=null;
        for(const patch of plans){
          const candidate=editCarry(selected,patch);
          try{applyBundle(candidate);}catch{continue;}
          const outcome=clearance(tests(),{detail:false});
          if(outcome.grips.failed_count<=best.grips.failed_count&&
            (outcome.count<best.count||outcome.count===best.count&&outcome.peak<best.peak)){
            best=outcome;
            replacement={candidate,patch};
            if(!best.count)break;
          }
        }
        if(!replacement){applyBundle(selected);break;}
        selected=replacement.candidate;repairs.push(replacement.patch);
        applyBundle(selected);
      }
    }
    const source=original.carryResolution??{maxima:initial.maxima,collisions:initial.collisions.slice(0,120),
      count:initial.count,repairs};
    carryReview={...best,collisions:best.collisions.slice(0,120),baseline:source};
    if(best.status!=='accepted')return {scene,camera,project,setFrame,visibilityReview:null,carryReview,physicalBundle:null};
    if(!bundle.carryResolution)applyBundle({...selected,carryResolution:source});
  }
  const windows=acts.filter(a=>['set-gate','pass','attempt-start','parcel-transfer'].includes(a.type)||
    a.type==='pose'&&a.to==='seated-gesture').map(a=>({id:a.id,start:a.start,end:a.end,
      detail:Boolean(v.doorUse?.[a.id]?.step_back)})).flatMap(w=>{
    if(!w.detail)return [w];
    const split=pullCut(w);
    return [{...w,id:w.id+'-reach',end:split},{...w,start:split}];
  });
  for(const x of v.stumbles??[])windows.push({id:'catch-'+x.launch,start:x.shotStart,end:x.end,launch:x.launch,impact:x.impact,contact:x.start});
  for(const w of windows){
    const sample=u=>w.start+Math.floor((w.end-w.start-1)*u);
    const frames=[...new Set([sample(0),sample(.23),sample(.49),sample(.68),sample(.84),sample(1),
      ...[w.contact,w.launch,w.launch==null?null:w.launch+3,w.impact,w.impact==null?null:w.impact+2].filter(Number.isInteger)])];
    const options=setFrame(sample(.37),{collect:true});
    const score=(option,f)=>{
      const {composition:c,keyEvents,cameraCollision,scale}=setFrame(f,{candidate:option});
      if(cameraCollision)return -2000;
      const specific=keyEvents.filter(m=>m.marker!=='actor');
      const coverage=specific.length?specific.filter(m=>m.inFrame&&m.clear).length/specific.length:.75;
      const margin=Math.min(.3,c.subject.margin);
      const size=Math.min(1,c.subject.height/(scale==='close'?90:470));
      const contactMissing=specific.some(m=>m.marker.includes('-hand-')||m.marker==='handle'||m.marker==='toe')&&coverage<1;
      return coverage*100+(c.actionVisible?70:0)+margin*15+size*10+
        (contactMissing?-80:0)+(c.door?Math.min(.2,c.door.margin)*35:0)+
        Math.min(c.flightGap??0,20)*2-(scale!=='close'?Math.max(0,-c.head.margin)*100:0);
    };
    // Rank at two anchors, then score the shortlisted views at every phase.
    const anchors=w.detail?[sample(.19),sample(.31),sample(.43),sample(.64),sample(.78)]:w.launch==null?[sample(.28),sample(.54),sample(.78)]:[w.contact,w.launch+3,w.impact,w.impact+2,w.end-8];
    const short=options.map((option,i)=>({option,i,score:anchors.reduce((total,f)=>total+score(option,f),0)}))
      .sort((a,b)=>b.score-a.score).slice(0,18);
    let best=null;
    for(const {option,i} of short){
      const scores=frames.map(f=>score(option,f));
      const total=scores.reduce((a,b)=>a+b,0)/scores.length+.40*Math.min(...scores)-i*.0001;
      if(!best||total>best.total)best={option,total};
    }
    if(best)calibratedCameras.set(w.id,best.option);
  }
  const visibilityReview=cameraReviewEnabled?reviewCamera(def.frames,
    (f,candidate)=>setFrame(f,{reviewProbe:true,reviewCandidate:candidate}),
    (actors,subject)=>{
      const dialogue=actors.length>0,options=[];
      const distances=actors.length>1?[1.05,1.45,2.1,2.8]:dialogue?[1.45,2.1,2.8]:[2,3.2,4.4];
      for(let angle=0;angle<360;angle+=30){
        for(const distance of distances){
          for(const height of (dialogue?[.18,.58]:[.4,1.05])){
            options.push({actors,angle,distance,height,framing:dialogue?'dialogue':'action',
              fov:actors.length>1?65:dialogue?58:65});
          }
        }
      }
      if(!dialogue&&subject.kind==='set-gate'){
        for(let angle=0;angle<360;angle+=30){
          for(const distance of [1.35,2.05,3,4]){
            for(const height of [.25,.72,1.30]){
              options.push({actors:[],angle,distance,height,follow:0,framing:'door',fov:67});
              options.push({actors:[],angle,distance,height,follow:.45,framing:'door',fov:72});
            }
          }
        }
      }
      return options;
    },(f,view)=>reviewViews.set(f,view),{policy:cameraPolicy}):null;
  return {scene,camera,setFrame,project,visibilityReview,carryReview,physicalBundle:bundle};
}
