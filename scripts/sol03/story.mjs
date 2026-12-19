import * as T from 'three';
import {actor} from './actor.mjs';
import {from, lerpV, mix, orientedBounds, smooth, vec, worldPoint} from './geometry.mjs';
import {actionPosition, boarding, gait, hipHeight, progress, relative, sides, stance, windowed} from './motion.mjs';
import {lighting, street, townhouse, vehicle} from './sets.mjs';

/** Control fixture's direction only. Geometry, IK, gates, vehicle and gait are reusable. */
export function digitalWatchParameters(object, settings={displayTime:'09:00'}) {
  if(object?.kind!=='wearable'||object.socket!=='wrist'||typeof settings?.displayTime!=='string'||
     !/^(?:[01][0-9]|2[0-3]):[0-5][0-9](?![\s\S])/.test(settings.displayTime))
    throw new TypeError('Expected wrist wearable with HH:MM display time');
  return {id:object.id,displayTime:settings.displayTime};
}
export function notToday(project,{performance=null,boardingKnees=[null,1.1],trailForward=.25,trailPole=.45,trailPoleZ=-.40,wearables={}}={}) {
  const definition=project.snapshot();
  const scene=new T.Scene();
  lighting(scene);street(scene);
  const registry=new Map(definition.world.objects.map(e=>[e.id,e]));
  const house=townhouse(scene,registry.get('front-door'));
  const car=vehicle(scene,registry.get('car').position);
  const hero=actor(scene,'hero',digitalWatchParameters(registry.get('wristwatch'),wearables.wristwatch));
  const ray=new T.Raycaster();
  const camera=new T.PerspectiveCamera(54,definition.viewport.width/definition.viewport.height,.035,56);
  // Line spans are derived from measured speech, never independent animation timecodes.
  const heroTrack=performance?.frames.hero??null;
  const speechCues=new Map();
  if(heroTrack)heroTrack.forEach(({lineId},f)=>{
    if(!lineId)return;
    const cue=speechCues.get(lineId);
    if(cue)cue.end=f+1;
    else speechCues.set(lineId,{start:f,end:f+1});
  });
  const passiveFace=(blink,look)=>({mouth:'closed',strength:0,emotion:'neutral',intensity:0,lineId:null,
    gaze:[0,-.55*look],blink});
  const act=Object.fromEntries(definition.staging.actions.map(a=>[a.id,a]));
  const movePlan=definition.staging.actions.filter(a=>['move','pass'].includes(a.type))
    .map(a=>({a,endpoints:actionPosition(project,a)}));
  const isScene=(f,a)=>f>=a.start&&f<a.end;
  const entry=act['take-seat'];
  const approach=from(project.frameAt(entry.start).objects.hero.position);
  const seated=from(project.frameAt(entry.end).objects.hero.position);
  const openHouse=act['open-house'], closeHouse=act['close-house'], openCar=act['open-car'], closeCar=act['close-car'];
  const watchAction=act['check-wrist'], engine=act['start-car'], reaction=act.react;
  const interact = {
    houseHandle: openHouse.start+1,
    carHandle: openCar.start+1,
    carPull: closeCar.start+2,
    ignition: engine.start+8,
  };
  const carve=(f,id,open,close)=>{
    if(isScene(f,open))return progress(f,open);
    if(isScene(f,close)) return 1-progress(f,close);
    return project.frameAt(f).objects[id].openness==='open'?1:0;
  };
  const layout=(f,frame)=>{
    const anchor=from(frame.objects.hero.position);
    const moving=movePlan.find(m=>isScene(f,m.a));
    const gaitPose=moving?gait(...moving.endpoints,moving.a,f,{fps:24}):null;
    const boarded=f>=entry.end;
    const gettingIn=isScene(f,entry);
    const board=gettingIn||boarded?boarding(approach,seated,progress(f,entry),{trailForward}):null;
    const hips=board?.hips??gaitPose?.hips??anchor.clone().setY(hipHeight);
    const heading=board?.heading??gaitPose?.heading??0;
    const feet=board?.feet??gaitPose?.feet??sides.map(s=>({at:stance(anchor,heading,s),plant:'idle:'+s}));
    const gesture=windowed(f,reaction.start,reaction.start+13,reaction.end-16,reaction.end+5);
    const shrug=windowed(f,reaction.start+14,reaction.start+25,reaction.end-23,reaction.end);
    const wrist=windowed(f,watchAction.start,watchAction.start+11,watchAction.end-10,watchAction.end);
    const effort=windowed(f,engine.start,engine.start+8,engine.end-12,engine.end);
    const surprise=windowed(f,watchAction.start+10,watchAction.start+20,watchAction.end-9,watchAction.end);
    const anticipation=windowed(f,openHouse.start-5,interact.houseHandle,interact.houseHandle+1,openHouse.start+8);
    const handle=windowed(f,openCar.start-3,interact.carHandle,interact.carHandle+1,openCar.start+9);
    const close=windowed(f,closeCar.start-1,interact.carPull,closeCar.end-3,closeCar.end);
    const lean=(gaitPose?.lean??0)*.35+anticipation*.055+handle*.045
      +effort*.05+gesture*.04;
    const feetStr=Math.sin((f*.22)+.1), runStride=gaitPose?.stride??0;
    const seatWeight=boarded?1:gettingIn?smooth((progress(f,entry)-.34)/.58):0;
    const crouch=gettingIn?Math.sin(Math.PI*progress(f,entry)):0;
    const wrists=sides.map(side=>relative(hips,heading,
      .075+side*runStride*(moving?.a.gait==='run'?.255:.19)+seatWeight*.25+gesture*.21,
      -.23+runStride**2*.075+seatWeight*.39+crouch*.18+gesture*.31,
      side*(.249+gesture*.15)*(1-.21*seatWeight),
    ));
    const leftWatch=relative(hips,heading,.408,.407,-.10);
    wrists[0]=lerpV(wrists[0],leftWatch,wrist);
    wrists[1].y+=shrug*.08*feetStr;
    if(boarded) {
      wrists[0]=lerpV(wrists[0],car.steeringPoint(),effort*.68);
    }
    const touch=[null,null];
    if(anticipation>0) touch[1]={point:house.door.point(house.door.inside),weight:anticipation};
    if(handle>0) touch[1]={point:car.doors.get(-1).point(car.doors.get(-1).outer),weight:handle};
    if(close>0) touch[0]={point:car.doors.get(-1).point(car.doors.get(-1).inner),weight:close};
    if(effort>0){
      touch[1]={point:car.ignition(),weight:effort};
      touch[0]={point:car.steeringPoint(),weight:effort};
    }
    const blink=Math.max(0,...[29,111,200,272,312,353].map(n=>1-Math.abs(f-n)/2));
    const facial=performance?(heroTrack?.[f]??passiveFace(blink,wrist)):null;
    const cue=facial?.lineId?speechCues.get(facial.lineId):null;
    const pulse=cue&&facial.mouth!=='closed'?smooth((f-cue.start+1)/4)*smooth((cue.end-f)/5)*(.48+.52*facial.strength):0;
    const speaking=facial?.emotion;
    // Small accents stay above the accepted gait, wristwatch and contact passes.
    const nod=pulse*(speaking==='disappointed'?-.086:speaking==='afraid'?.090:.037);
    if(cue&&speaking==='disappointed'&&boarded&&!touch[1])wrists[1].y+=pulse*.039;
    return {hips,feet,heading,wrists,touch,lean,gaitPose,gaitMode:moving?.a.gait??null,facial,pulse,
      leanAngle:-(gaitPose?.lean??0)-effort*.08-.12*crouch,
      boarding:gettingIn||(boarded&&f<=closeCar.end)?board:null,
      seatedKnees:board?{weight:board.kneeSeated,z:boardingKnees,trailUp:board.trailKneeUp,trailPole,trailPoleZ}:null,
      twist:(gaitPose?.stride??0)*-.11,
      roll:(gaitPose?.sway??0)*.035+gesture*.07,
      headYaw:wrist*.09-gesture*.32,
      headTilt:-wrist*.38+surprise*.17+effort*.06+gesture*.18-.19*crouch+nod,
      blink,look:wrist,emotion:Math.max(surprise,gesture*.83,effort*.24),
      grip:[close*.5+effort*.22,Math.max(anticipation,handle,effort)*.60],
      presentWatch:windowed(f,watchAction.start-4,watchAction.start+4,watchAction.end-10,watchAction.end),
    };
  };

  function cameraAt(s, marks, f, frame, pose){
    const u=smooth((f-s.start)/(s.end-s.start-1));
    let eye,target,fov;
    const cp=from(frame.objects.car.position);
    switch(s.id){
      case 'wide':
        eye=lerpV(vec(-.18,3.67,-9.64),vec(-.84,2.42,-5.31),u);
        target=lerpV(vec(-.63,1.19,-.08),vec(-2.39,1.11,-.89),u);fov=mix(74,58,u);break;
      case 'wrist-close':
        target=worldPoint(hero.watchCase,0,.041,0);
        const normal=worldPoint(hero.watchCase,0,1.041,0).sub(target).normalize();
        camera.up.copy(worldPoint(hero.watchCase,0,.041,-1).sub(target).normalize());
        eye=target.clone().addScaledVector(normal,mix(.79,.70,u)).addScaledVector(camera.up,.031);
        fov=31;break;
      case 'face-close':
        eye=marks.face.clone().add(lerpV(vec(1.48,.10,-.58),vec(1.29,.087,-.49),u));
        target=marks.face.clone().add(vec(-.035,-.054,.015));fov=32;break;
      case 'side-follow':
        eye=pose.hips.clone().add(lerpV(vec(.83,.63,-2.65),vec(1.49,.77,-2.80),u));
        target=pose.hips.clone().add(vec(.27,.075,.05));fov=54;break;
      case 'entry':
        eye=cp.clone().add(lerpV(vec(-1.68,2.09,-3.13),vec(-1.40,1.93,-2.72),u));
        target=vec(cp.x+.08,.89,-.735);fov=56;break;
      case 'interior-start':
        eye=cp.clone().add(lerpV(vec(.566,1.395,.365),vec(.542,1.390,.30),u));
        target=marks.face.clone().add(vec(.06,-.22,.016));fov=70;break;
      case 'interior-reaction':
        eye=cp.clone().add(lerpV(vec(.56,1.47,.31),vec(.50,1.447,.252),u));
        target=marks.face.clone().add(vec(-.05,-.10,.015));fov=61;break;
      default:
        eye=from(s.cameraPosition);target=marks.head;fov=s.fov;
    }
    camera.position.copy(eye);camera.fov=fov;camera.updateProjectionMatrix();camera.lookAt(target);
  }

  const arr=v=>v.toArray().map(n=>+n.toFixed(7));
  function setFrame(f,{faceCloseup=false,reviewAngle=null}={}) {
    const frame=project.frameAt(f);
    car.root.position.copy(from(frame.objects.car.position));
    car.setTravel(0);
    house.door.set(carve(f,'front-door',openHouse,closeHouse));
    car.doors.get(-1).set(carve(f,'car-door',openCar,closeCar));
    car.doors.get(1).set(0);
    const pose=layout(f,frame), marks=hero.setPose(pose);
    const cue=pose.facial?.lineId?speechCues.get(pose.facial.lineId):null;
    // Let the viewer read the watch before an early line moves to the face.
    const earlyCut=cue&&frame.shot.id==='wrist-close';
    const outside=(frame.shot.id==='face-close'||earlyCut||f<entry.start);
    const viewed=earlyCut?{id:'face-close',start:cue.start,end:120}:frame.shot;
    camera.up.set(0,1,0);
    if(reviewAngle){
      const offset=reviewAngle==='side'?vec(-.30,1.74,-3.3):vec(-2.39,2.50,-2.36);
      camera.position.copy(car.root.position).add(offset);
      camera.fov=52;camera.updateProjectionMatrix();camera.lookAt(car.root.position.clone().add(vec(-.07,.83,-.65)));
    }else if(faceCloseup){
      const angle=outside?vec(1.40,.24,-.54)
        :from(frame.objects.car.position).add(vec(.56,1.46,.31)).sub(marks.face);
      const target=marks.face.clone().lerp(marks.mouth,.40);
      camera.position.copy(marks.face).add(angle);
      camera.fov=outside?27:51;
      camera.updateProjectionMatrix();camera.lookAt(target);
    }else cameraAt(viewed,marks,f,frame,pose);
    scene.updateMatrixWorld(true);camera.updateMatrixWorld(true);
    const faceNDC=marks.face.clone().project(camera);
    const watchDisplay=viewed.id==='wrist-close'&&hero.displayTime?{
      text:hero.displayTime, wristDistance:marks.watch.distanceTo(marks.hands[0].wrist),
      segments:hero.watchMarks.map(({point,index,segment,on})=>({index,segment,on,
        ndc:arr(worldPoint(hero.watchCase,...point).project(camera))})),
    }:null;
    // Absolute listener/emitters from the same world pose used for the picture.
    // Cabin bounds describe the acoustic enclosure, not a change to car geometry.
    const here=camera.position.clone().sub(car.root.position);
    const cabin=here.x>-.79&&here.x<.66&&Math.abs(here.z)<.78&&here.y>.42&&here.y<1.65;
    const listenRight=vec().setFromMatrixColumn(camera.matrixWorld,0).normalize();
    const acoustic={
      listener:{position:arr(camera.position),right:arr(listenRight),zone:cabin?'cabin':'street'},
      emitters:{
        hero:arr(marks.mouth),
        wristwatch:arr(marks.watch),
        car:arr(car.root.position.clone().add(vec(1.0,.62,0))),
        'front-door':arr(house.door.point(house.door.inside)),
        'car-door':arr(car.doors.get(-1).point(car.doors.get(-1).outer)),
      },
      gates:{
        'front-door':{angle:house.door.node.rotation.y,assembly:null},
        'car-door':{angle:car.doors.get(-1).node.rotation.y,assembly:'car'},
      },
      watchPresented:viewed.id==='wrist-close'?pose.presentWatch:0,
    };
    function clear(point){
    const line=point.clone().sub(camera.position);
    ray.set(camera.position,line.clone().normalize());
    ray.far=line.length()-.017;
    return !ray.intersectObjects(scene.children,true).find(hit=>{
      if(!hit.object.isMesh||hit.object.material.transparent)return false;
      for(let node=hit.object;node;node=node.parent) if(node===hero.root)return false;
      return true;
    });
    }
    const faceClear=clear(marks.face);
    const torsoClear=pose.gaitMode?clear(marks.torso):null;
    const events=[];
    for(const [name,index,target,hand,object] of [
      ['house-latch',interact.houseHandle,()=>house.door.point(house.door.inside),1,'front-door'],
      ['car-latch',interact.carHandle,()=>car.doors.get(-1).point(car.doors.get(-1).outer),1,'car-door'],
      ['car-handle-pull',interact.carPull,()=>car.doors.get(-1).point(car.doors.get(-1).inner),0,'car-door'],
      ['ignition-turn',interact.ignition,()=>car.ignition(),1,'car'],
      ['steering-touch',interact.ignition,()=>car.steeringPoint(),0,'car'],
    ]) if(f===index){
      const point=target(), tip=marks.hands[hand].tip;
      events.push({kind:name,object,actor:'hero',distance:point.distanceTo(tip),location:arr(point)});
    }
    if(f===closeCar.end)events.push({kind:'door-sill-close',object:'car-door',location:arr(car.doors.get(-1).point(car.doors.get(-1).outer))});
    if(f===closeHouse.end)events.push({kind:'door-jamb-close',object:'front-door',location:arr(house.door.point(house.door.inside))});
    const sitting=pose.boarding?.seatSupport===true;
    const wasSitting=sitting&&boarding(approach,seated,progress(f-1,entry)).seatSupport;
    if(sitting&&!wasSitting)
      events.push({kind:'seat-contact',object:'driver-seat',actor:'hero',location:[pose.hips.x-.034,.688,pose.hips.z],
        gap:Math.max(0,pose.hips.y-.0655-.688)});
    const boardingProbe=marks.boardingVolumes?{
      seatSupport:sitting,kneeGuide:pose.boarding.kneeGuide,
      pelvis:orientedBounds(marks.boardingVolumes.pelvis),
      legs:marks.boardingVolumes.legs.map(meshes=>meshes.map(orientedBounds)),
      solids:car.boardingSolids.map(({name,kind,mesh})=>({name,kind,...orientedBounds(mesh)})),
    }:null;
    return {
      frame:f,shot:performance?viewed.id:frame.shot.id,actions:frame.actions,hero:arr(pose.hips),car:arr(car.root.position),power:frame.objects.car.power,
      doors:[house.door.node.rotation.y,car.doors.get(-1).node.rotation.y],
      feet:marks.feet.map((p,i)=>{
        const zs=[-.0815,.1935].flatMap(x=>[-.086,.086].map(z=>
          relative(p.at,p.yaw??pose.heading,x,0,z).z));
        const j=marks.legJoints[i];
        return {point:arr(p.at),yaw:p.yaw??pose.heading,plant:p.plant,ikError:j.error,
          kneeDeg:j.kneeDeg,forwardBend:j.forwardBend,lengths:j.lengths,contactAge:p.contactAge??null,
          joints:[j.hip,j.knee,j.ankle].map(arr),
          zBounds:[Math.min(...zs),Math.max(...zs)],sole:p.at.y-.107};
      }),
      wrists:marks.hands.map(h=>arr(h.wrist)),face:arr(faceNDC),head:arr(marks.head),
      faceClear,torsoClear,torsoNDC:arr(marks.torso.clone().project(camera)),
      ...(pose.facial&&{facial:pose.facial,speechGesture:pose.pulse,cameraView:faceCloseup?'face-evidence':viewed.id,
        mouthNDC:arr(marks.mouth.clone().project(camera)),mouthClear:(cue||faceCloseup)?clear(marks.mouth):null}),
      gait:pose.gaitMode,flight:pose.gaitPose?.flight??false,speed:pose.gaitPose?.speed??0,
      acceleration:pose.gaitPose?.acceleration??0,leanAngle:pose.leanAngle,
      armLengths:marks.hands.map(h=>h.lengths),watch:arr(marks.watch),watchNDC:arr(marks.watch.clone().project(camera)),watchDisplay,
      seat:frame.objects.hero.seat,wheelAngles:car.wheels.map(w=>w.rotation.z),events,acoustic,
      ...(boardingProbe&&{boardingProbe:{...boardingProbe, upper:marks.hands.map(h=>[h.shoulder,h.elbow,h.wrist,h.tip].map(arr))}}),
    };
  }
  // Profile camera: same production gait/rig and frame clock without occluding scenery.
  const profileScene=new T.Scene();
  lighting(profileScene);
  const profileActor=actor(profileScene,'profile');
  const floor=new T.Mesh(new T.PlaneGeometry(34,8),new T.MeshStandardMaterial({color:0x7d8f8c}));
  floor.rotation.x=-Math.PI/2;floor.receiveShadow=true;profileScene.add(floor);
  const grid=new T.GridHelper(32,64,0x809692,0x728683);
  grid.position.y=.002;profileScene.add(grid);
  const profileCamera=new T.OrthographicCamera(-2.20,2.20,1.2375,-1.2375,.035,56);
  function setProfileFrame(f){
    const pose=layout(f,project.frameAt(f));
    profileActor.setPose(pose);
    profileCamera.position.copy(relative(pose.hips,pose.heading,0,1.35-pose.hips.y,-7));
    profileCamera.lookAt(relative(pose.hips,pose.heading,0,1.04-pose.hips.y,0));
  }
  const setFaceCloseup=f=>setFrame(f,{faceCloseup:true});
  return {scene,camera,car,hero,setFrame,setFaceCloseup,profileScene,profileCamera,setProfileFrame,
    reviewWindow:{start:openCar.start,end:closeCar.end+4}};
}

