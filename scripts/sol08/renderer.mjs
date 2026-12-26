import * as T from 'three';
import {compileProject} from '../sol02/project.mjs';
import {actor} from '../sol03/actor.mjs';
import {street,townhouse,vehicle,lighting} from '../sol03/sets.mjs';
import {box,root,from,vec,smooth,worldPoint,orientedBounds} from '../sol03/geometry.mjs';
import {boarding,gait,hipHeight,sides,stance,relative,progress,windowed} from '../sol03/motion.mjs';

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
      const c=vehicle(scene,o.position);vehicles.set(id,c);gates.set(id+'-door',{panel:c.doors.get(-1),kind:'car',car:c});continue;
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
  const lead=Object.keys(v.actors).find(x=>v.actors[x].facing===1);
  const meshes=new Map([...models,...rigs.entries()].map(([id,m])=>[id,m.root??m]));
  function setFrame(f){
    const frame=project.frameAt(f),shot=frame.shot;
    const fid=bundle.fragments.find(x=>x.start<=f&&f<x.end)?.fragment_id;
    const macro=acts.filter(a=>active(a,f));
    const poses=new Map(),marks=new Map(),physical=[];
    for(const [id,g] of gates){
      const a=macro.find(x=>x.type==='set-gate'&&x.gate===id);
      g.panel.set(a?(a.to==='open'?progress(f,a):1-progress(f,a)):frame.objects[id].openness==='open'?1:0);
    }
    for(const [id,rig] of rigs){
      const state=frame.objects[id],anchor=from(state.position),heading0=v.actors[id].facing===-1?Math.PI:0;
      const moving=macro.find(a=>a.actor===id&&['move','pass'].includes(a.type));
      const b=acts.find(a=>a.actor===id&&a.type==='board'&&f>=a.start);
      const walk=moving?gait(from(bounds.get(moving.id).initial[id].position),from(bounds.get(moving.id).target[id].position),
        moving,f,{startHeading:heading0,endHeading:heading0}):null;
      const board=b?boarding(from(bounds.get(b.id).initial[id].position),from(bounds.get(b.id).target[id].position),progress(f,b)):null;
      const hips=board?.hips??walk?.hips??anchor.clone().setY(hipHeight);
      const heading=board?.heading??walk?.heading??heading0;
      const feet=board?.feet??walk?.feet??sides.map(s=>({at:stance(anchor,heading,s),plant:'idle:'+s,yaw:heading}));
      const poseAction=macro.find(a=>a.actor===id&&a.type==='pose');
      const watch=poseAction?.to==='look-at-wrist'?pulse(f,poseAction):0;
      const stumble=poseAction?.to==='stumble'?pulse(f,poseAction):0;
      const reach=poseAction?.to==='reach'?pulse(f,poseAction):0;
      const react=poseAction?.to==='seated-gesture'?pulse(f,poseAction):0;
      const engine=macro.find(a=>a.driver===id&&a.type==='attempt-start');
      const effort=pulse(f,engine);
      const wrists=sides.map(side=>relative(hips,heading,.075+side*(walk?.stride??0)*.20+(board?.seatSupport ? .25 : 0)+react*.22,
        -.23+(board?.seatSupport ? .39 : 0)+react*.4,side*.249));
      wrists[0].lerp(relative(hips,heading,.408,.407,-.10),watch);
      const touch=[null,null];
      const car=[...vehicles.values()][0];
      if(engine&&car){
        touch[0]={point:car.steeringPoint(),weight:effort};touch[1]={point:car.ignition(),weight:effort};
      }
      const gate=macro.find(a=>a.type==='set-gate');
      if(gate&&id===lead){
        const g=gates.get(gate.gate),weight=pulse(f,gate);
        if(g.kind==='house'){
          const point=g.panel.point(g.panel.inside);
          touch[1]={point,weight:weight*.8};
        }else{
          const marker=gate.to==='open'?g.panel.outer:g.panel.inner;
          touch[gate.to==='open'?1:0]={point:g.panel.point(marker),weight};
        }
      }
      const face=v.faces[fid]?.actors.find(a=>a.actor===id);
      const intensity=face?.onset==='after_cause'?Math.max(stumble,react,reach,watch*.6):.4;
      const blink=face?.blink==='rare'?0:Math.max(0,1-Math.abs(f%67-31)/2);
      const facial={mouth:'closed',strength:0,lineId:null,
        emotion:intensity>.01?(face?.emotion??'neutral'):'neutral',intensity,
        blink,gaze:[0,face?.gaze==='down'?-.6:face?.gaze==='interaction'?-.3:0]};
      const p={hips,heading,feet,wrists,touch,lean:(walk?.lean??0)*.3,
        leanAngle:-(walk?.lean??0)-stumble*.30-reach*.12-effort*.08-react*.06,
        twist:(walk?.stride??0)*-.11,roll:(walk?.sway??0)*.035+stumble*.12,
        headYaw:0,headTilt:-watch*.38-stumble*.16+react*.22,blink,look:watch,
        emotion:intensity,facial,grip:[.20,.20],presentWatch:watch,
        boarding:board,seatedKnees:board?{weight:board.kneeSeated,z:[null,1.1],trailUp:board.trailKneeUp,trailPole:.45,trailPoleZ:-.40}:null};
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
      let center=from(st.position);
      if(st.holder&&poses.has(st.holder)){
        const p=poses.get(st.holder);
        center=p.hips.clone().add(vec(v.actors[st.holder].facing*.43,1.22-hipHeight,0));
      }
      if(transfer){const u=progress(f,transfer),a=poses.get(transfer.actor),b=poses.get(transfer.receiver);
        center=a.hips.clone().add(vec(.43,1.22-hipHeight,0)).lerp(b.hips.clone().add(vec(-.43,1.22-hipHeight,0)),smooth(u));}
      g.position.copy(center);
      const helpers=new Map();
      if(st.holder)helpers.set(st.holder,1);
      if(transfer){
        const u=progress(f,transfer);
        helpers.set(transfer.actor,1-smooth((u-.65)/.25));
        helpers.set(transfer.receiver,smooth(u/.30));
      }
      if(catching)helpers.set(catching.actor,smooth(progress(f,catching)/.65));
      if(release)helpers.set(release.actor,1-smooth(progress(f,release)/.25));
      for(const [who,weight] of helpers){
        const p=poses.get(who);
        for(const [i,s] of sides.entries())p.touch[i]={point:center.clone().add(vec(0,0,s*.20)),weight};
        p.grip=[.6,.6];
      }
      parcelInfo={id,holder:st.holder,center:arr(center),helpers:[...helpers]};
    }
    for(const [id,p] of poses){
      const m=rigs.get(id).setPose(p);marks.set(id,m);
      physical.push({id,hips:arr(p.hips),feet:m.feet.map((x,i)=>({point:arr(x.at),plant:x.plant,
        sole:+(x.at.y-.107).toFixed(5),knee:m.legJoints[i].kneeDeg,joint:arr(m.legJoints[i].knee),error:m.legJoints[i].error})),
        hands:m.hands.map(x=>arr(x.tip)),contacts:p.touch.map((x,i)=>x?{weight:x.weight,distance:x.point.distanceTo(m.hands[i].tip)}:null),
        seat:frame.objects[id].seat,boarding:p.boarding?.seatSupport??false});
    }
    const plan=v.shots[shot.id]??{subject:lead,scale:'medium',angle:'side',movement:'follow'};
    const subject=plan.subject, primary=marks.get(subject)??marks.get(lead),p=poses.get(subject)??poses.get(lead);
    const watchId=Object.entries(v.props).find(([,x])=>x.kind==='watch')?.[0];
    const carId=Object.keys(v.props).find(x=>v.props[x].kind==='car');
    const doorId=Object.keys(v.props).find(x=>v.props[x].kind==='door');
    const target=primary.torso.clone(), eye=from(shot.cameraPosition);
    let fov=plan.scale==='wide'?67:plan.scale==='close'?38:55, focusPoints=[primary.face,primary.torso];
    camera.up.set(0,1,0);
    if(subject===watchId&&macro.some(a=>a.type==='pose'&&a.to==='look-at-wrist')){
      const rig=rigs.get(lead),point=worldPoint(rig.watchCase,0,.041,0);
      target.copy(point);const normal=worldPoint(rig.watchCase,0,1.041,0).sub(point).normalize();
      camera.up.copy(worldPoint(rig.watchCase,0,.041,-1).sub(point).normalize());
      eye.copy(point).addScaledVector(normal,.75).addScaledVector(camera.up,.031);fov=31;focusPoints=[point];
    }else if(carId&&p.boarding&&frame.objects[lead].seat&& !macro.some(a=>a.type==='set-gate')){
      const cp=from(frame.objects[carId].position);
      target.copy(primary.face).add(vec(.04,-.16,.02));eye.copy(cp).add(vec(.56,1.43,.34));fov=69;
    }else if(carId&&macro.some(a=>a.type==='board'||a.type==='set-gate'&&a.gate===carId+'-door')){
      const cp=from(frame.objects[carId].position);
      target.copy(cp).add(vec(.10,.91,-.76));eye.copy(cp).add(vec(-1.68,2.1,-3.3));fov=57;
    }else if(subject===doorId&&macro.some(a=>a.type==='set-gate'||a.type==='pass')){
      target.copy(primary.torso).lerp(from(registry.get(doorId).position),.35);
      eye.copy(target).add(vec(plan.angle==='front'?2.8:1.7,1.1,-3.8));fov=plan.scale==='wide'?72:65;
    }else if(parcelInfo&&macro.some(a=>a.type==='parcel-transfer')){
      const other=marks.get(Object.keys(v.actors).find(x=>x!==lead));
      target.copy(from(parcelInfo.center)).add(vec(0,.15,0));eye.copy(target).add(vec(.25,.55,-3.9));fov=64;
      focusPoints=[from(parcelInfo.center),primary.face,other.face,...primary.hands.map(x=>x.tip),...other.hands.map(x=>x.tip)];
    }else if(parcelInfo){
      target.lerp(from(parcelInfo.center),.32);focusPoints.push(from(parcelInfo.center));
    }
    camera.position.copy(eye);camera.fov=fov;camera.updateProjectionMatrix();camera.lookAt(target);
    scene.updateMatrixWorld(true);camera.updateMatrixWorld(true);
    function visible(point){
      const ndc=point.clone().project(camera),line=point.clone().sub(camera.position);
      ray.set(camera.position,line.clone().normalize());ray.far=Math.max(0,line.length()-.08);
      // Conservative ray evidence; transparency and the actor's own meshes
      // need separate self-occlusion review.
      const blocked=ray.intersectObjects(scene.children,true).some(hit=>hit.object.isMesh&&!hit.object.material.transparent&&
        ![...rigs.values()].some(r=>{let n=hit.object;while(n){if(n===r.root)return true;n=n.parent}return false}));
      return {ndc:arr(ndc),inFrame:Math.abs(ndc.x)<1&&Math.abs(ndc.y)<1&&ndc.z<1&&ndc.z>-1,clear:!blocked};
    }
    const vehicle=[...vehicles.values()][0],leadMarks=marks.get(lead);
    const boardingProbe=leadMarks.boardingVolumes?{
      pelvis:orientedBounds(leadMarks.boardingVolumes.pelvis),
      legs:leadMarks.boardingVolumes.legs.map(parts=>parts.map(orientedBounds)),
      solids:vehicle.boardingSolids.map(({name,kind,mesh})=>({name,kind,...orientedBounds(mesh)}))
    }:null;
    return {f,fragment:fid,physical,parcel:parcelInfo,boardingProbe,objects:frame.objects,actions:frame.actions,
      camera:{position:arr(eye),target:arr(target),fov,visibility:focusPoints.map(visible)}};
  }
  return {scene,camera,setFrame,project};
}
