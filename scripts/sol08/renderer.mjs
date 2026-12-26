import * as T from 'three';
import {compileProject} from '../sol02/project.mjs';
import {actor} from '../sol03/actor.mjs';
import {street,townhouse,vehicle,lighting} from '../sol03/sets.mjs';
import {box,root,from,vec,smooth,worldPoint,orientedBounds} from '../sol03/geometry.mjs';
import {boarding,gait,hipHeight,sides,stance,relative,progress,windowed} from '../sol03/motion.mjs';
import {stumbleSample} from './kinematics.mjs';

const colors={red:0xc44945,blue:0x396b9c,green:0x557c5c,brown:0xa98158,gold:0xe8a047,grey:0x65727e};
const active=(a,f)=>a.start<=f&&f<a.end;
const arr=v=>v.toArray().map(x=>+x.toFixed(5));
const pulse=(f,a)=>a?Math.sin(Math.PI*progress(f,a))**.8:0;

export function createStaging(bundle){
  const project=compileProject(bundle.project),def=project.snapshot(),v=bundle.visual;
  const scene=new T.Scene();street(scene);lighting(scene);
  const light=Object.values(v.locations)[0].light;
  const sun=scene.children.find(o=>o.isDirectionalLight);
  sun.position.x=light.key==='left'?-5:5;
  sun.intensity=light.time==='evening'?2:3.1;
  sun.color.setHex(light.mood==='cool'?0xd7e9ff:0xffc588);
  scene.children.find(o=>o.isHemisphereLight).intensity=light.fill==='strong'?2.4:1.55;
  const registry=new Map(def.world.objects.map(o=>[o.id,o]));
  const models=new Map(),gates=new Map(),rigs=new Map(),vehicles=new Map();
  for(const [id,p] of Object.entries(v.props)){
    const o=registry.get(id);
    if(p.kind==='door'){
      const h=townhouse(scene,o);gates.set(id,{panel:h.door,kind:'house'});continue;
    }
    if(p.kind==='car'){
      const c=vehicle(scene,o.position,{showKey:true});vehicles.set(id,c);gates.set(id+'-door',{panel:c.doors.get(-1),kind:'car',car:c});continue;
    }
    if(p.kind==='watch')continue;
    const g=root(scene,...o.position);
    box(g,colors[p.color],0,0,0,...o.size);
    if(p.kind==='parcel'){
      box(g,0xe6cc9e,0,.142,0,.06,.008,.40);
      box(g,0xf6e9d8,.06,.144,-.09,.12,.007,.13);
      box(g,0xc0a37c,0,0,-.201,.055,.28,.009);
    }
    models.set(id,g);
  }
  for(const [id,p] of Object.entries(v.actors)){
    rigs.set(id,actor(scene,id,{displayTime:p.watch,showWatch:Boolean(p.watch),
      wardrobe:{jacket:colors[p.jacket],trousers:colors[p.trousers],hair:p.hair==='brown'?0x584038:0x332b37},
      badge:p.distinguishing_feature==='badge'}));
  }
  const camera=new T.PerspectiveCamera(54,720/1280,.035,56),ray=new T.Raycaster();
  const acts=def.staging.actions;
  const bounds=new Map(acts.map(a=>[a.id,project.actionBoundary(a.id)]));
  const lead=v.lead;
  const meshes=new Map([...models,...rigs.entries()].map(([id,m])=>[id,m.root??m]));
  function setFrame(f){
    const frame=project.frameAt(f),shot=frame.shot;
    const fid=bundle.fragments.find(x=>x.start<=f&&f<x.end)?.fragment_id;
    const macro=acts.filter(a=>active(a,f));
    const poses=new Map(),marks=new Map(),physical=[];
    for(const [id,g] of gates){
      const a=macro.find(x=>x.type==='set-gate'&&x.gate===id);
      const u=a?progress(f,a):0,phase=smooth((u-.24)/.70);
      g.panel.set(a?(a.to==='open'?phase:1-phase):frame.objects[id].openness==='open'?1:0);
    }
    for(const [id,rig] of rigs){
      const state=frame.objects[id],anchor=from(state.position),heading0=v.actors[id].facing===-1?Math.PI:0;
      const moving=macro.find(a=>a.actor===id&&['move','pass'].includes(a.type));
      const b=acts.find(a=>a.actor===id&&a.type==='board'&&f>=a.start);
      const walk=moving?gait(from(bounds.get(moving.id).initial[id].position),from(bounds.get(moving.id).target[id].position),
        moving,f,{startHeading:heading0,endHeading:heading0,continuousHeight:true}):null;
      const board=b?boarding(from(bounds.get(b.id).initial[id].position),from(bounds.get(b.id).target[id].position),progress(f,b)):null;
      const hips=board?.hips??walk?.hips??anchor.clone().setY(hipHeight);
      const profile=(v.stumbles??[]).find(x=>x.actor===id&&x.start<=f&&f<x.end);
      const stumblePose=stumbleSample(f,profile);
      if(profile)hips.copy(relative(hips,heading0,stumblePose.shift,stumblePose.drop,0));
      const heading=board?.heading??walk?.heading??heading0;
      const feet=board?.feet??walk?.feet??sides.map(s=>({at:stance(anchor,heading,s),plant:'idle:'+s,yaw:heading}));
      const poseAction=macro.find(a=>a.actor===id&&a.type==='pose');
      const watch=poseAction?.to==='look-at-wrist'?windowed(f,poseAction.start,poseAction.start+12,poseAction.end-12,poseAction.end):0;
      const stumble=stumblePose.lean/.44;
      const reach=profile&&f>=profile.launch&&f<=profile.settle?1:0;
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
      const gate=macro.find(a=>a.type==='set-gate');
      if(gate&&id===lead){
        const g=gates.get(gate.gate),weight=pulse(f,gate);
        if(g.kind==='house'){
          const door=registry.get(gate.gate),inside=anchor.x<door.position[0];
          const point=g.panel.point(inside?g.panel.inside:[.154,1.018,.825]);
          const u=progress(f,gate),grip=smooth(u/.15)*(1-smooth((u-.29)/.19));
          touch[inside?1:0]={point,weight:grip,kind:'handle'};
        }else{
          const marker=gate.to==='open'?g.panel.outer:g.panel.inner;
          const u=progress(f,gate),grip=gate.to==='open'?smooth(u/.22)*(1-smooth((u-.43)/.32)):smooth(u/.23)*(1-smooth((u-.76)/.24));
          touch[gate.to==='open'?1:0]={point:g.panel.point(marker),weight:grip,kind:'handle'};
        }
      }
      const face=v.faces[fid]?.actors.find(a=>a.actor===id);
      const intensity=face?.onset==='after_cause'?Math.max(stumble,react,reach,watch*.6):.4;
      const blink=face?.blink==='rare'?0:Math.max(0,1-Math.abs(f%67-31)/2);
      const facial={mouth:'closed',strength:0,lineId:null,
        emotion:intensity>.01?(face?.emotion??'neutral'):'neutral',intensity,
        blink,gaze:[0,face?.gaze==='down'?-.6:face?.gaze==='interaction'?-.3:0]};
      const p={hips,heading,feet,wrists,touch,lean:(walk?.lean??0)*.3,
        leanAngle:-(walk?.lean??0)-stumblePose.lean-effort*.08-react*.06,
        twist:(walk?.stride??0)*-.11,roll:(walk?.sway??0)*.035+stumble*.12,
        torsoDrop:react*.035,reactionWeight:react,headYaw:0,headTilt:-watch*.38-stumble*.16+react*.22,blink,look:watch,
        emotion:intensity,facial,grip:[.20,.20],presentWatch:watch,
        stumblePose,boarding:board,seatedKnees:board?{weight:board.kneeSeated,z:[null,1.1],trailUp:board.trailKneeUp,trailPole:.45,trailPoleZ:-.40}:null};
      poses.set(id,p);
    }
    // A single prop mesh and a single ownership track. Drive carried position
    // from the very same continuous gait sample, not the linear SOL-02 root.
    const parcelEntry=Object.entries(v.props).find(([,p])=>p.kind==='parcel');
    let parcelInfo=null;
    if(parcelEntry){
      const [id]=parcelEntry,st=frame.objects[id],g=models.get(id);
      const transfer=macro.find(a=>a.type==='parcel-transfer'),catching=macro.find(a=>a.type==='parcel-catch'),
        release=macro.find(a=>a.type==='parcel-release');
      const carry=who=>{
        const p=poses.get(who);
        return relative(p.hips,p.heading,.43+p.stumblePose.extension,1.22-hipHeight+p.stumblePose.lift,0);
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
        for(const [i,s] of sides.entries())p.touch[i]={
          point:relative(center,yaw,-direction*.11,.045,direction*s*(release ? .20+.045*Math.sin(Math.PI*progress(f,release)):.20)),normal:relative(vec(),yaw,0,0,-direction*s),tangent:relative(vec(),yaw,direction,0,0),weight,kind:release?'reach':'parcel',target:id};
        p.grip=[.6*weight,.6*weight];
      }
      parcelInfo={id,holder:st.holder,grip:st.grip,grippers:st.grippers,settling:st.settling,
        center:arr(center),yaw,helpers:[...helpers],velocity:st.velocity};
    }
    for(const [id,p] of poses){
      let m=rigs.get(id).setPose(p);
      if(p.reactionWeight){
        const point=m.face.clone().add(relative(vec(),p.heading,.015,.085,-.055));
        p.touch[0]={point,weight:p.reactionWeight,kind:'face'};p.wrists[1]=relative(p.hips,p.heading,.12,.1,.23);
        m=rigs.get(id).setPose(p);
      }
      marks.set(id,m);
      physical.push({id,hips:arr(p.hips),feet:m.feet.map((x,i)=>({point:arr(x.at),plant:x.plant,
        sole:+(x.at.y-.107).toFixed(5),knee:m.legJoints[i].kneeDeg,joint:arr(m.legJoints[i].knee),error:m.legJoints[i].error})),
        hands:m.hands.map(x=>arr(x.tip)),wrists:m.hands.map(x=>arr(x.wrist)),
        contacts:p.touch.map((x,i)=>x?{kind:x.kind,weight:x.weight,distance:x.point.distanceTo(m.hands[i].contact)}:null),
        seat:frame.objects[id].seat,boarding:p.boarding?.seatSupport??false,lean:p.leanAngle,heading:p.heading});
    }
    const plan=v.shots[shot.id]??{subject:lead,scale:'medium',angle:'side',movement:'follow'};
    const subject=plan.subject, primary=marks.get(lead),p=poses.get(lead),rig=rigs.get(lead);
    const watchId=Object.entries(v.props).find(([,x])=>x.kind==='watch')?.[0];
    const carId=Object.keys(v.props).find(x=>v.props[x].kind==='car');
    const doorId=Object.keys(v.props).find(x=>v.props[x].kind==='door');
    const curbId=Object.keys(v.props).find(x=>v.props[x].kind==='curb');
    const target=primary.torso.clone(), eye=from(shot.cameraPosition);
    const watchAct=macro.find(a=>a.type==='pose'&&a.to==='look-at-wrist');
    const gateAct=macro.find(a=>a.type==='set-gate'),passAct=macro.find(a=>a.type==='pass');
    const boardAct=macro.find(a=>a.type==='board'),engineAct=macro.find(a=>a.type==='attempt-start');
    const transfer=macro.find(a=>a.type==='parcel-transfer');
    const shoulder=plan.scale==='wide'?1.13:1;
    let fov=plan.scale==='wide'?67:plan.scale==='close'?38:55;
    camera.up.set(0,1,0);
    if(watchAct&&p.presentWatch>.98){
      const point=worldPoint(rig.watchCase,0,.043,0);
      target.copy(point);const normal=worldPoint(rig.watchCase,0,1.043,0).sub(point).normalize();
      camera.up.copy(worldPoint(rig.watchCase,0,.043,-1).sub(point).normalize());
      eye.copy(point).addScaledVector(normal,.65*shoulder).addScaledVector(camera.up,.025);fov=31;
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
    }else if(transfer&&parcelInfo){
      target.copy(from(parcelInfo.center)).add(vec(0,.15,0));
      eye.copy(target).add(vec(.20,2.0,2.8*shoulder));fov=59;
    }else if(parcelInfo){
      target.copy(primary.torso).lerp(from(parcelInfo.center),.32);
      if(macro.some(a=>bundle.links[a.id]?.macro==='trip')){
        target.lerp(from(registry.get(curbId).position).add(vec(0,.65,0)),.45);
      }
      const tripping=macro.some(a=>bundle.links[a.id]?.macro==='trip');
      eye.copy(target).add(tripping?vec(-1.15*shoulder,1.2,3.0):vec(1.7*shoulder,1.5,3.4));fov=60;
    }
    camera.position.copy(eye);camera.fov=fov;camera.updateProjectionMatrix();camera.lookAt(target);
    scene.updateMatrixWorld(true);camera.updateMatrixWorld(true);
    function belongs(node,root){while(node){if(node===root)return true;node=node.parent;}return false;}
    function visible(point,ignore=[]){
      const ndc=point.clone().project(camera),line=point.clone().sub(camera.position);
      ray.set(camera.position,line.clone().normalize());ray.far=Math.max(0,line.length()-.018);
      const blocked=ray.intersectObjects(scene.children,true).find(hit=>{
        let n=hit.object;while(n){if(!n.visible)return false;n=n.parent;}
        return hit.object.isMesh&&!hit.object.material.transparent&&!ignore.some(x=>x&&belongs(hit.object,x));
      });
      return {ndc:arr(ndc),inFrame:Math.abs(ndc.x)<1&&Math.abs(ndc.y)<1&&ndc.z<1&&ndc.z>-1,clear:!blocked,occluder:blocked?([...rigs.entries()].find(([id,r])=>belongs(blocked.object,r.root))?.[0]??([...vehicles.entries()].find(([id,r])=>belongs(blocked.object,r.root))?.[0]??'environment')):null};
    }
    const keyEvents=[];
    const emit=(a,name,point,ignore=[])=>keyEvents.push({action_id:bundle.links[a.id].action_id,marker:name,...visible(point,ignore)});
    const actorMarker=a=>emit(a,'actor',primary.torso,[rig.root]);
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
        for(const [i,t] of p.touch.entries())if(t?.kind==='handle'&&t.weight>.95)
          emit(a,'handle',worldPoint(primary.handRoots[i],0,-.045,0),[primary.handRoots[i]]);
      }else if(['exit','enter','approach_gate','approach_car','approach_recipient','stand','recover','carry_run','react','board'].includes(m)){
        actorMarker(a);
        if(m==='react')for(const [i,t] of p.touch.entries())if(t?.kind==='face'&&t.weight>.95)emit(a,'facepalm',worldPoint(primary.handRoots[i],0,-.045,0),[primary.handRoots[i]]);
      }else if(m==='start_fail'){
        actorMarker(a);
        for(const [i,t] of p.touch.entries())if(t&&t.weight>.8)
          emit(a,t.kind,worldPoint(primary.handRoots[i],0,-.045,0),[primary.handRoots[i]]);
      }else if(m==='trip'){
        actorMarker(a);
        if(macro.some(q=>q.type==='pose'&&q.to==='stumble')){
          const o=registry.get(curbId);
          const edge=o.position[0]-o.size[0]/2;
          toeDistance=Math.hypot(Math.max(0,edge-toe.x,toe.x-(o.position[0]+o.size[0]/2)),
            Math.max(0,toe.y-(o.position[1]+o.size[1]/2),-toe.y),Math.max(0,Math.abs(toe.z-o.position[2])-o.size[2]/2));
          emit(a,'toe',toe,[primary.shoeRoots[1]]);emit(a,'obstacle',from(o.position),[models.get(curbId)]);
        }
      }else if(['release','catch','transfer'].includes(m)&&parcelInfo){
        emit(a,'parcel',from(parcelInfo.center),[models.get(parcelInfo.id)]);
        if(m==='catch'||m==='transfer'&&parcelInfo.grip==='shared_grip'){
          for(const [who,weight] of parcelInfo.helpers)if(weight>.95){
            const r=marks.get(who);
            for(const [i,h] of r.hands.entries())emit(a,who+'-hand-'+i,worldPoint(r.handRoots[i],0,-.045,0),[r.handRoots[i]]);
          }
        }
      }
    }
    const parcelProbe=parcelInfo?{box:orientedBounds(models.get(parcelInfo.id).children[0]),
      actors:[...marks].map(([id,m])=>({id,torso:orientedBounds(m.torsoVolume),palms:m.palmVolumes.map(orientedBounds),arms:m.armVolumes.flat().map(orientedBounds),fingers:m.fingerVolumes.flat().map(orientedBounds)}))}:null;
    const vehicle=[...vehicles.values()][0],leadMarks=marks.get(lead);
    const boardingProbe=leadMarks.boardingVolumes?{
      pelvis:orientedBounds(leadMarks.boardingVolumes.pelvis),
      legs:leadMarks.boardingVolumes.legs.map(parts=>parts.map(orientedBounds)),
      solids:vehicle.boardingSolids.map(({name,kind,mesh})=>({name,kind,...orientedBounds(mesh)}))
    }:null;
    return {f,fragment:fid,physical,parcel:parcelInfo,parcelProbe,toeDistance,boardingProbe,objects:frame.objects,actions:frame.actions,keyEvents,
      watch_readout:watchAct&&p.presentWatch>.98?rig.displayTime:null,
      camera:{position:arr(eye),target:arr(target),fov,visibility:keyEvents}};
  }
  return {scene,camera,setFrame,project};
}
