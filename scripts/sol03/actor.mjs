import * as T from 'three';
import {box, limb, root, solve, vec, worldPoint} from './geometry.mjs';
import {relative,sides,skeleton} from './motion.mjs';

const skin=0xca8865, lightSkin=0xe6a57b, hair=0x332b37, jacket=0xc44945, collar=0xf49b74, shirt=0xf6d8b2;
const cloth=0x293d53, boot=0x374850, sole=0xc8b59d, dark=0x211c28;
const rigUp=vec(0,1,0);

/** Low-poly human with independently articulated shoulders, elbows, wrists, hips, knees and ankles. */
export function actor(parent, id, {displayTime=null, wardrobe=null, showWatch=true, badge=false, dynamicWatch=false}={}) {
  const g=root(parent); g.name=id;
  const jacket=wardrobe?.jacket??0xc44945, cloth=wardrobe?.trousers??0x293d53, hair=wardrobe?.hair??0x332b37;
  const pelvis=root(g), torso=root(g), head=root(torso,.012,.37,0);
  const pelvisBox=box(pelvis,cloth,0,.033,0,.274,.197,.327);
  const torsoVolume=box(torso,jacket,0,.011,0,.277,.391,.425);
  if(badge)box(torso,0xf5c17e,.164,.125,.133,.019,.055,.075);
  box(torso,wardrobe?.jacket??0xa6333d,-.086,.034,0,.119,.349,.383);
  box(torso,shirt,.145,.058,0,.022,.338,.141);
  box(torso,collar,.149,.153,-.086,.034,.127,.080).rotation.x=.20;
  box(torso,collar,.149,.153,.086,.034,.127,.080).rotation.x=-.20;
  for(let i=0;i<3;i++)box(torso,0xf5c17e,.164,.058-i*.07,.008,.017,.024,.021);
  box(torso,0xe68c65,.149,.015,-.142,.022,.043,.097);
  box(torso,skin,.010,.218,0,.139,.11,.136);
  box(head,lightSkin,.007,.012,0,.362,.330,.341);
  box(head,skin,-.040,-.058,0,.310,.198,.324);
  box(head,lightSkin,.101,-.060,0,.201,.200,.260);
  box(head,hair,-.026,.155,0,.397,.115,.370);
  box(head,hair,-.168,.045,0,.093,.233,.357);
  for(const [x,y,z,w,h,d] of [[.075,.209,-.111,.258,.063,.133],[-.016,.226,.007,.252,.070,.126],[-.073,.208,.135,.211,.065,.114],[.128,.175,-.159,.153,.074,.064]])
    box(head,hair,x,y,z,w,h,d);
  box(head,0x514050,.023,.255,.022,.159,.010,.058);
  const eyes=[],brows=[],pupils=[],glints=[];
  for(const side of sides) {
    box(head,skin,.016,.005,side*.178,.109,.13,.048);
    box(head,lightSkin,.031,.011,side*.201,.063,.078,.018);
    box(head,0xc97961,.192,-.043,side*.115,.014,.026,.057);
    const eye=box(head,0xffe6c6,.192,.032,side*.084,.024,.054,.062);
    const pupil=box(head,dark,.208,.029,side*.079,.021,.047,.029);
    glints.push(box(head,0xfbf0c4,.222,.045,side*.082,.011,.012,.011));
    const brow=box(head,hair,.199,.085,side*.088,.026,.021,.085);
    eyes.push(eye); pupils.push(pupil); brows.push(brow);
  }
  box(head,0xda9573,.209,-.019,0,.094,.063,.073);
  const mouth=box(head,0x63373c,.209,-.083,0,.016,.022,.081);
  const lowerLip=box(head,0xf2ab85,.207,-.112,0,.015,.022,.095);
  let talkRig;
  const arms=sides.map(()=>limb(g,jacket,0xd66a51,.119,.137));
  const legs=sides.map(()=>limb(g,cloth,0x40566b,.155,.171));
  const shoes=sides.map(()=>{
    const s=root(g);
    box(s,boot,.050,-.040,0,.261,.115,.166);
    box(s,sole,.056,-.091,0,.275,.032,.172);
    box(s,0x627281,.093,.018,0,.126,.024,.124);
    for(let i=0;i<2;i++)box(s,0xbbac92,.061+i*.038,.034,0,.017,.012,.109);
    return s;
  });
  const hands=sides.map(()=>{
    const h=root(g);
    const palm=box(h,skin,0,-.045,0,.092,.102,.101);
    box(h,lightSkin,.009,-.058,0,.085,.081,.097);
    const digits=root(h,0,-.086,0);
    for(let i=0;i<4;i++) box(digits,lightSkin,.009,-.027,-.036+i*.024,.071,.061,.021);
    const thumb=box(h,lightSkin,.035,-.056,-.056,.060,.065,.036);
    thumb.rotation.z=.31;
    return {h,digits,palm};
  });
  const watch=root(g);watch.visible=showWatch;
  box(watch,0x25232a,0,-.013,0,.159,.035,.109);
  box(watch,0x353942,0,-.026,0,.117,.072,.237);
  const watchCase=root(watch,0,.100,0);
  box(watch,0x25232a,0,.043,0,.112,.127,.089);
  for(const z of [-.054,.054])box(watch,0x353942,0,.053,z,.122,.114,.028);
  box(watchCase,0x967c5f,0,.009,0,.161,.037,.107);
  box(watchCase,0x161b21,0,.031,0,.151,.012,.097);
  const lit=new T.MeshBasicMaterial({color:0xb8ff59,toneMapped:false});
  const bg=new T.MeshBasicMaterial({color:0x101913,toneMapped:false});
  box(watchCase,bg,0,.038,0,.135,.002,.083,{cast:false,receive:false});
  const digitMasks=['abcdef','bc','abdeg','abcdg','bcfg','acdfg','acdefg','abc','abcdefg','abcdfg'];
  const segmentGeometry={a:[0,-.024,.018,.004],g:[0,0,.018,.004],d:[0,.024,.018,.004],
    f:[-.011,-.012,.004,.018],b:[.011,-.012,.004,.018],e:[-.011,.012,.004,.018],c:[.011,.012,.004,.018]};
  const watchMarks=[],segmentMeshes=[];
  if(displayTime)for(const [i,digit] of [...displayTime.replace(':','')].entries()){
    const x=[-.048,-.019,.019,.048][i];
    for(const [segment,[dx,z,w,h]] of Object.entries(segmentGeometry)){
      const on=digitMasks[Number(digit)].includes(segment);
      const mesh=on||dynamicWatch?box(watchCase,lit,x+dx,.040,z,w,.002,h,{cast:false,receive:false}):null;
      if(mesh)mesh.visible=on;
      segmentMeshes.push(mesh);
      watchMarks.push({index:i,segment,on,point:[x+dx,.0411,z]});
    }
  }
  for(const z of [-.008,.008])if(displayTime)box(watchCase,lit,0,.04,z,.004,.002,.004,{cast:false,receive:false});


  function setFace(f,p){
    if(!f){
      mouth.visible=true;
      lowerLip.visible=true;
      if(talkRig)talkRig.group.visible=false;
      for(let i=0;i<2;i++){
        const side=sides[i];
        eyes[i].scale.y=.054*(1-.89*p.blink);
        pupils[i].scale.y=.047*(1-.91*p.blink);
        pupils[i].position.y=.029-.007*(p.look??0);
        pupils[i].position.z=side*.079;
        pupils[i].scale.z=.029;
        brows[i].position.y=.085+p.emotion*.031;
        brows[i].rotation.x=side*(-.09+p.emotion*.34);
        glints[i].position.set(.222,.045,side*.082);
        glints[i].scale.y=.012;
        glints[i].visible=true;
      }
      mouth.scale.y=.022+p.emotion*.022;
      mouth.scale.z=.081+p.emotion*.012;
      return;
    }
    if(!talkRig){
      const group=root(head);
      const piece=(color,x,w=.016)=>box(group,color,x,-.084,0,w,.010,.08,{cast:false});
      talkRig={group,cavity:piece(0x3b242e,.219),roundTop:piece(0x3b242e,.219),
        roundBottom:piece(0x3b242e,.219),teeth:piece(0xffdfbb,.229,.010),
        tongue:piece(0xc6615b,.228,.010),upper:piece(0x875045,.225,.015),
        lower:piece(0xdd8b70,.225,.015)};
    }
    const {group,cavity,roundTop,roundBottom,teeth,tongue,upper,lower}=talkRig;
    mouth.visible=false;
    lowerLip.visible=false;
    group.visible=true;
    const raised=f.emotion==='surprised'?1:f.emotion==='afraid'?.78:0;
    const fear=f.emotion==='afraid'?1:0;
    const low=f.emotion==='disappointed'?1:0;
    const strength=f.intensity;
    for(let i=0;i<2;i++){
      const side=sides[i];
      const lid=1-.94*f.blink;
      const baseEyeHeight=.054*(1+strength*(raised*.29-low*.26));
      const gazeY=f.gaze[1]*(.012+fear*.002)*lid;
      const gazeZ=f.gaze[0]*.013;
      eyes[i].scale.y=baseEyeHeight*lid;
      pupils[i].scale.y=Math.min(.037,baseEyeHeight*(.70+fear*.07))*lid;
      pupils[i].position.set(.208,.030+gazeY,side*.083+gazeZ);
      pupils[i].scale.z=.025-fear*strength*.005;
      glints[i].position.set(.222,.040+gazeY,side*.085+gazeZ);
      glints[i].scale.y=.010*lid;
      glints[i].visible=f.blink<.75;
      brows[i].position.y=.085+strength*(raised*.035-low*.012+side*fear*.005);
      // Raise the inner brow on fear/disappointment; a V-shaped frown reads as anger.
      brows[i].rotation.x=side*(-.09+strength*(raised*.16+low*.215+fear*.235));
    }
    const state=f.lineId===null?'closed':f.mouth;
    const flat=state==='closed', rounded=state==='round';
    const preset={closed:[.078,.005],ajar:[.098,.023],open:[.100,.046],wide:[.117,.067],round:[.068,.060]};
    const [w,h]=preset[state]??preset.closed;
    const height=flat?h:h*(.63+.37*f.strength);
    const y=-.086-(flat?0:height*.24)-low*strength*.003;
    const part=(m,cy,width,tall,show=true)=>{
      m.visible=show;m.position.y=cy;m.scale.y=tall;m.scale.z=width;
    };
    part(cavity,y,w,rounded?height*.59:height);
    part(roundTop,y+height*.33,w*.64,height*.32,rounded);
    part(roundBottom,y-height*.33,w*.64,height*.32,rounded);
    part(upper,y+height*(rounded?.49:.50),w*(rounded?.65:1),flat?.005:.007);
    part(lower,y-height*(rounded?.50:.52),w*(rounded?.64:1.04),flat?.007:.010);
    part(teeth,y+height*.25,w*.72,Math.max(.006,height*.18),!flat&&!rounded);
    part(tongue,y-height*.265,w*(rounded?.48:.61),height*.17,height>.039);
  }
  function setPose(p){
    pelvis.position.copy(p.hips); pelvis.rotation.y=p.heading;
    torso.position.copy(relative(p.hips,p.heading,p.lean,.266-(p.torsoDrop??0),0));
    torso.rotation.set(p.roll??0,p.heading+(p.twist??0),p.leanAngle??.0,'YXZ');
    head.rotation.set(0,p.headYaw??0,p.headTilt??0,'YXZ');
    setFace(p.facial,p);
    const handPoints=[],legJoints=[],armVolumes=[];
    for(const [i,s] of sides.entries()){
      const ankle=p.feet[i].at;
      const hip=relative(p.hips,p.heading,0,.0,s*skeleton.hipOffset);
      const guide=p.boarding?.kneeGuide??0;
      const fwd=relative(vec(),p.heading,1-guide*.27,guide*.82,s*(.12+guide*.07));
      if(p.seatedKnees?.weight&&p.seatedKnees.z[i]!==null)fwd.lerp(relative(vec(),p.heading,1,-.22,p.seatedKnees.z[i]),p.seatedKnees.weight);
      // A positive up component keeps the trailing knee away from the wheel without crossing the IK line of action.
      if(i===0&&p.seatedKnees?.trailUp)fwd.lerp(relative(vec(),p.heading,p.seatedKnees.trailPole,1.24,p.seatedKnees.trailPoleZ),p.seatedKnees.trailUp);
      const leg=legs[i](hip,ankle,skeleton.thigh,skeleton.shin,fwd);
      const thigh=leg.joint.clone().sub(hip), shin=leg.end.clone().sub(leg.joint);
      const axis=leg.end.clone().sub(hip).normalize();
      const perpendicular=thigh.clone().addScaledVector(axis,-thigh.dot(axis));
      legJoints.push({hip,knee:leg.joint,ankle:leg.end,error:leg.error,
        kneeDeg:thigh.angleTo(shin)*180/Math.PI,forwardBend:perpendicular.dot(fwd),
        lengths:[thigh.length(),shin.length()],volumes:leg.volumes});
      shoes[i].position.copy(ankle);shoes[i].rotation.y=p.feet[i].yaw??p.heading;
      const shoulder=worldPoint(torso,.016,.126,s*.228);
      const pole=relative(vec(),p.heading,-.22,-.28,s*.96);
      let target=p.wrists[i],contactOrientation=null,contactMarker=vec(.007,-.103,0);
      if(p.touch?.[i]) {
        const {point,weight,normal,tangent}=p.touch[i];
        const poseWeight=p.touch[i].poseWeight??weight;
        if(normal&&tangent){
          // The broad outside face of the palm bears against the object's
          // side, rather than pushing a fingertip through the solid.
          const x=normal.clone().negate().normalize(),y=tangent.clone().negate().normalize();
          contactOrientation=new T.Quaternion().setFromRotationMatrix(new T.Matrix4().makeBasis(x,y,x.clone().cross(y).normalize()));
          contactMarker=vec(-.046,-.045,0);
        }
        let contact=point.clone();
        // Subtract modeled fingertip offset from the requested surface point, not just wrist distance.
        for(let n=0;n<10;n++){
          const guess=solve(shoulder,contact,skeleton.upperArm,skeleton.forearm,pole);
          const dir=guess.end.clone().sub(guess.joint).normalize();
          const q=new T.Quaternion().setFromUnitVectors(vec(0,-1,0),dir);
          if(contactOrientation)q.slerp(contactOrientation,poseWeight);
          const offset=contactMarker.clone().applyQuaternion(q);
          contact=point.clone().sub(offset);
        }
        target=p.wrists[i].clone().lerp(contact,poseWeight);
      }
      const result=arms[i](shoulder,target,skeleton.upperArm,skeleton.forearm,pole);
      armVolumes.push(result.volumes);
      hands[i].h.position.copy(result.end);
      const direction=result.end.clone().sub(result.joint).normalize();
      hands[i].h.quaternion.setFromUnitVectors(vec(0,-1,0),direction);
      if(contactOrientation)hands[i].h.quaternion.slerp(contactOrientation,p.touch[i].poseWeight??p.touch[i].weight);
      hands[i].digits.rotation.z=p.grip?.[i]??0;
      handPoints.push({shoulder,elbow:result.joint,wrist:result.end,tip:worldPoint(hands[i].h,.007,-.103,0),contact:worldPoint(hands[i].h,...contactMarker.toArray()),error:result.error,lengths:[shoulder.distanceTo(result.joint),result.joint.distanceTo(result.end)]});
    }
    watch.position.copy(handPoints[0].wrist).add(vec(0,.036,0));
    watch.quaternion.copy(hands[0].h.quaternion);
    watch.rotateY(p.heading);
    const presentation=watch.quaternion.clone()
      .setFromUnitVectors(rigUp,relative(vec(),p.heading,.66,.53,-.53).normalize());
    watch.quaternion.slerp(presentation,p.presentWatch);
    return {face:worldPoint(head,.195,.015,0),faceMarkers:[[.228,.033,-.084],[.228,.033,.084],[.226,-.086,0],[.213,.095,-.12],[.213,.095,.12]].map(q=>worldPoint(head,...q)),mouth:worldPoint(head,.237,-.096,0),head:worldPoint(head,0,.01,0),torso:worldPoint(torso,.125,.01,0),watch:watch.position.clone(),hands:handPoints,feet:p.feet,legJoints,
      torsoVolume,armVolumes,palmVolumes:hands.map(x=>x.palm),fingerVolumes:hands.map(x=>x.digits.children),handRoots:hands.map(x=>x.h),shoeRoots:shoes,boardingVolumes:p.boarding?{pelvis:pelvisBox,legs:legJoints.map((j,i)=>[...j.volumes,...shoes[i].children])}:null};
  }
  function setDisplayTime(value){
    if(value===displayTime)return;
    if(!dynamicWatch||!/^([01][0-9]|2[0-3]):[0-5][0-9]$/.test(value))throw Error('Unapproved watch state');
    displayTime=value;
    for(const [index,mark] of watchMarks.entries()){
      mark.on=digitMasks[Number(value.replace(':','')[mark.index])].includes(mark.segment);
      segmentMeshes[index].visible=mark.on;
    }
  }
  return {setPose,root:g,watch,watchCase,watchMarks,get displayTime(){return displayTime;},setDisplayTime};
}

