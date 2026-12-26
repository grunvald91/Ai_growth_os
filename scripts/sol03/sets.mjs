import * as T from 'three';
import {box,hinge,mat,ring,root,shape,vec,worldPoint} from './geometry.mjs';

const palette={asphalt:0x505568, curb:0xc9a48a, lawn:0x657861, cream:0xffe6bc, water:0x587683};
const glass=mat(0x9bd5dc,{transparent:true,opacity:.18,roughness:.34,depthWrite:false,side:T.DoubleSide});
const white=mat(0xffebbd,{emissive:0xcf7a28,emissiveIntensity:.75});
const vox=(parent,geo,color,x,y,z)=>shape(parent,geo,color,x,y,z);
const tile=(g,color,x,y,z,w,h,d)=>box(g,color,x,y,z,w,h,d,{cast:false});
export function street(scene) {
  const g=root(scene);
  box(g,palette.lawn,0,-.34,0,45,.55,30,{cast:false});
  box(g,palette.asphalt,0,-.065,.85,38,.12,4.35,{cast:false});
  box(g,0xb48474,0,-.077,-1.7,30,.14,.95,{cast:false});
  for(let n=-17;n<=17;n++){
    const x=n*.86;
    tile(g,n%4===0?0xd4b292:palette.curb,x,-.027,-1.27,.85,.065,.24);
    tile(g,n%3===0?0xb58d7c:0xc39783,x,-.006,-1.83,.846,.012,.63);
  }
  for(let n=-11;n<=11;n++)tile(g,0xe4cfa1,n*1.48,.002,2.13,.77,.007,.065);
  for(let n=0;n<6;n++)tile(g,0xd3c3a9,7.3,.003,-.83+n*.51,.42,.009,.29);
  for(let i=0;i<26;i++){
    const x=-12+(i*19%58)*.44, z=-1.05+(i*13%21)*.17;
    tile(g,i%2?0x5b5e6f:0x474e60,x,.003,z,.11+i%3*.045,.005,.075);
  }
  for(const x of [-11, -7.9, -.8, 2.4, 8.8, 12]) {
    const z=4.8 + (Math.round(x*x)%3)*.65;
    tree(g,x,z,1.05+(Math.round(x*x)%4)*.24);
  }
  for(const [x,z,s] of [[-8.8,-3.3,1.4],[-7.2,-4.8,.85],[-9.9,-5.7,.9],[10.5,-5.7,1.35],[8.25,-3.75,1.2],[11,-4,.95]]) tree(g,x,z,s);
  for(const x of [-7.4,-5.7,-2.5,-1.4,.15,6.45,7,9.3]) {
    for(let i=0;i<3;i++) box(g,[0x8c9870,0x596c51,0xa8a569][i],x+.23*i,.15+(i%2)*.10,-2.7+.05*i,.34,.30+i*.1,.32);
    for(let i=0;i<2;i++) box(g,i?0xf9bd79:0xce8071,x+.12*i,.31+i*.09,-2.56,.075,.075,.075);
  }
  for(const [x,z,h] of [[-14,10,3.8],[-9,12,5.1],[-3,13,3.5],[1,11,4.6],[6,13,4.5],[10,10,3.1],[14,12,5.6],[-13,-11,4],[-8,-10,5.3],[-1,-12,3.7],[5,-10,4.4],[13,-11,4.6]]) {
    box(g,0x87908a,x,h/2-.15,z,2.8,h,2.6);
    box(g,0xa49387,x,h-.14,z,2.95,.16,2.69);
    for(let n=0;n<5;n++)for(const px of [-.7,.1,.9]) {
      if(n*.75+.55>h-.26)continue;
      box(g,n%3===0?0xdead76:0x758289,x+px,n*.75+.55,z-1.304,.37,.31,.02);
      box(g,n%3===0?0xdead76:0x758289,x+px,n*.75+.55,z+1.304,.37,.31,.02);
    }
  }
  lamp(g,-5.30,-2.0);lamp(g,7.7,-2.02);
  const post=root(g,-2.83,0,-2.49);
  box(post,0x294746,0,.485,0,.11,.97,.12);
  box(post,0xc16447,0,1.01,0,.37,.27,.39);
  box(post,0xe7d2ab,0,1.01,.20,.24,.028,.012);
  return g;
}

function tree(parent,x,z,s) {
  const g=root(parent,x,0,z);g.scale.setScalar(s);
  box(g,0x765959,0,.64,0,.22,1.29,.21);
  box(g,0x8d665a,.035,.87,.10,.126,.83,.046);
  for(const [cx,y,cz,w,h,d,c] of [
    [0,1.48,0,.92,.79,.80,0x4b7162],
    [-.3,1.72,.1,.66,.72,.72,0x65836b],
    [.19,1.96,0,.70,.84,.72,0x819775],
    [.28,1.43,.17,.48,.56,.58,0x59775f],
    [-.19,2.15,-.15,.42,.36,.44,0x98a37b],
  ])box(g,c,cx,y,cz,w,h,d);
}
function lamp(g,x,z){
  box(g,0x364755,x,1.21,z,.081,2.42,.09);
  box(g,0x435362,x,.15,z,.17,.30,.18);
  box(g,0x364755,x,2.40,z+.24,.08,.08,.52);
  box(g,0x3c515a,x,2.364,z+.54,.31,.108,.29);
  box(g,white,x,2.297,z+.55,.24,.025,.23);
}

export function townhouse(parent,doorSpec) {
  const [x,,z]=doorSpec.position, g=root(parent,x,0,z), facade=0x50877e, band=0xaac09d;
  // Standard door aperture at facade X=0, z ±0.5. Real jambs rather than a plane hidden on exit.
  box(g,0x4d736a,-1.93,1.49,0,.17,2.98,3.61);
  box(g,facade,-.94,1.51,-1.81,2.08,3.02,.18);
  box(g,facade,-.94,1.51,1.81,2.08,3.02,.18);
  for(const side of [-1,1]) {
    box(g,facade,-.075,1.51,side*1.19,.15,3.02,1.28);
    box(g,band,.011,.16,side*1.19,.04,.32,1.28);
    for(let row=0;row<8;row++)tile(g,0x44796e,.004,.39+row*.296,side*1.17,.009,.012,1.28);
    for(let i=0;i<3;i++)box(g,0xc3b89b,.022,.49+i*.28,side*1.76,.054,.23,.145);
  }
  box(g,facade,-.04,2.54,0,.18,.98,1.10);
  box(g,0x244341,-1.12,-.09,0,2.24,.17,3.83);
  box(g,0x3d4b52,-1.06,3.03,0,2.55,.19,4.13);
  box(g,0x333e49,-1.34,3.17,0,1.94,.15,3.75);
  box(g,0x5e5960,-1.78,3.36,-1.12,.42,.47,.47);
  for(let i=0;i<4;i++)box(g,0x59656e,-.11-i*.51,3.145,0,.025,.041,4.03);
  box(g,0xc3a17d,.015,2.12,0,.20,.095,1.154);
  box(g,0xb49b7b,.020,1.09,-.53,.20,2.16,.11);
  box(g,0xb49b7b,.020,1.09,.53,.20,2.16,.11);
  box(g,0x8e7261,.16,.012,0,.48,.024,1.13);
  box(g,0x754f40,.56,.004,0,.42,.012,.66,{cast:false});
  for(let i=0;i<4;i++)box(g,0xab7b5d,.43+i*.08,.012,0,.023,.004,.62,{cast:false});
  for(const cz of [-1.17,1.19]){
    box(g,0xf2cc9c,.025,1.47,cz,.09,1,.80);
    box(g,0x345f64,.076,1.50,cz,.048,.81,.65);
    const pane=mat(0xdcae77,{emissive:0x9c5c37,emissiveIntensity:.46});
    for(const sy of [-1,1])for(const sz of [-1,1]) box(g,pane,.102,1.5+sy*.194,cz+sz*.151,.02,.36,.275);
    box(g,0xede0bd,.13,1.009,cz,.22,.077,.88);
    box(g,0x826453,.17,.91,cz,.27,.11,.62);
    for(let i=0;i<4;i++)box(g,i%2?0xdf9868:0x6b8564,.19,1.02+i%2*.055,cz-.22+i*.147,.115,.15,.095);
  }
  box(g,0x544e54,.105,2.39,-.74,.19,.15,.20);
  box(g,white,.219,2.305,-.74,.047,.19,.136);
  box(g,0xb2815b,.105,1.72,.69,.035,.17,.17);
  for(let k=0;k<3;k++)box(g,0xffdb9d,.127,1.72-.04+k*.04,.69,.009,.014,.08);
  const door=hinge(g,[.019,.025,-.485],1.49);
  box(door.node,0x694e43,0,1.03,.472,.102,2.06,.944);
  box(door.node,0x9c624a,.058,.49,.468,.033,.69,.72);
  box(door.node,0x834f3d,.073,.49,.468,.010,.53,.565);
  box(door.node,0xc39872,.054,1.55,.47,.036,.69,.71);
  for(const sy of [-1,1])for(const sz of [-1,1])
    box(door.node,0x705855,.078,1.55+.147*sy,.47+.162*sz,.034,.268,.300);
  box(door.node,0x3d3230,-.067,1.00,.829,.039,.135,.064);
  box(door.node,0xf1ba65,-.10,1.018,.827,.083,.045,.112);
  box(door.node,0xf1ba65,.110,1.018,.827,.093,.045,.112);
  door.inside=[-.134,1.018,.825];
  door.outer=[.154,1.018,.825];
  return {door};
}

/** Block-built vehicle. Local +X is forward; door pivots and four rolling axles are independent. */
export function vehicle(scene,position,{showKey=false}={}) {
  const g=root(scene,...position), paint=0xe8a047, golden=0xfac066, edge=0xb96c37;
  const graphite=0x283744, interior=0x674c4c, cushion=0xa46e59;
  const boardingSolids=[];
  const solid=(name,kind,...args)=>{
    const mesh=box(g,...args);
    boardingSolids.push({name,kind,mesh});
    return mesh;
  };
  solid('floor','floor',0x34333e,0,.344,0,3.60,.135,1.63);
  for(const side of [-1,1]) {
    solid('sill-base-'+side,'sill',edge,.10,.366,side*.841,3.79,.15,.095);
    solid('sill-top-'+side,'sill',golden,.10,.447,side*.87,3.7,.047,.05);
  }
  solid('front-body','body',paint,1.30,.662,0,1.25,.57,1.75);
  box(g,golden,1.30,.951,0,1.28,.074,1.76);
  box(g,0xda924f,1.29,.989,0,1.10,.037,1.37);
  solid('rear-body','body',paint,-1.33,.648,0,1.19,.54,1.75);
  box(g,golden,-1.28,.932,0,1.18,.065,1.76);
  box(g,graphite,1.974,.599,0,.093,.125,1.87);
  box(g,graphite,-1.963,.56,0,.087,.125,1.86);
  box(g,0xd1c4a5,2.009,.579,0,.025,.049,1.73);
  box(g,0x273b42,1.934,.749,0,.058,.167,.89);
  for(let i=0;i<5;i++) box(g,0x9dac9b,1.967,.693+i*.022,0,.023,.007,.78);
  for(const side of [-1,1]){
    box(g,0x564744,1.941,.76,side*.665,.075,.187,.281);
    box(g,white,1.993,.772,side*.665,.045,.142,.220);
    box(g,0xec6b45,-1.958,.762,side*.648,.048,.145,.263);
    box(g,0x893f36,-1.985,.735,side*.648,.022,.041,.217);
    solid('seat-pad-'+side,'seat-pad',cushion,-.12,.589,side*.43,.49,.198,.495);
    const back=solid('seat-back-'+side,'seat-back',interior,-.37,.824,side*.43,.167,.58,.49);back.rotation.z=.12;
    box(g,cushion,-.31,.895,side*.43,.067,.37,.42);
    box(g,cushion,-.39,1.164,side*.43,.165,.218,.268);
    for(let k=0;k<3;k++)box(g,0xbf8568,-.123,.694,side*.43+(k-1)*.115,.40,.012,.017);
    box(g,golden,-.77,1.128,side*.785,.28,.21,.091);
    const pillar=box(g,edge,-.79,1.31,side*.787,.11,.72,.11);pillar.rotation.z=.126;
    const frontPillar=box(g,golden,.65,1.33,side*.803,.075,.71,.075);frontPillar.rotation.z=.36;
    box(g,paint,-.027,1.685,side*.82,1.64,.077,.083);
  }
  box(g,0xf6bc66,-.13,1.712,0,1.66,.111,1.69);
  box(g,0xf8cd82,-.15,1.776,0,1.48,.030,1.45);
  box(g,0xdc8e4b,-.13,1.655,0,1.59,.024,1.58);
  const wind=box(g,glass,.672,1.344,0,.032,.709,1.57,{cast:false});wind.rotation.z=.36;
  const rear=box(g,glass,-.87,1.337,0,.029,.66,1.59,{cast:false});rear.rotation.z=-.34;
  solid('dashboard','body',graphite,.778,.93,0,.31,.20,1.58);
  box(g,0x667074,.691,1.04,0,.245,.023,1.51);
  box(g,0x764d4a,-.660,.56,0,.29,.26,1.43);
  const steering=root(g,.585,1.080,-.448);
  steering.rotation.y=Math.PI/2;steering.rotation.x=-.26;
  ring(steering,.176,.025,0x222c36,0,0,0,10);
  for(const [name,color,xyz,dimensions] of [
    ['spoke-vertical',0x3a4850,[0,-.02,0],[.025,.291,.03]],
    ['spoke-horizontal',0x3a4850,[0,.012,0],[.315,.024,.03]],
    ['hub',0x817960,[0,0,.008],[.088,.072,.054]],
  ]){
    const mesh=box(steering,color,...xyz,...dimensions);
    boardingSolids.push({name:'steering-'+name,kind:'steering',mesh});
  }
  for(let i=0;i<10;i++){
    const a=2*Math.PI*i/10,b=2*Math.PI*(i+1)/10,r=.176;
    const x=r*Math.cos(a),y=r*Math.sin(a),xx=r*Math.cos(b),yy=r*Math.sin(b);
    const mesh=box(steering,0x222c36,(x+xx)/2,(y+yy)/2,0,Math.hypot(xx-x,yy-y)+.032,.050,.050);
    mesh.rotation.z=Math.atan2(yy-y,xx-x);mesh.visible=false;
    boardingSolids.push({name:'steering-rim-'+i,kind:'steering',mesh});
  }
  const ignition=[.563,.975,-.22];
  box(g,0x222832,...ignition,.048,.059,.055);
  const key=showKey?root(g,ignition[0]-.025,ignition[1],ignition[2]):null;
  if(key){
    box(key,0xb7b7aa,-.024,0,0,.048,.016,.018);
    box(key,0x313b45,-.055,0,0,.030,.056,.046);
    box(key,0x999d92,-.071,.012,0,.009,.017,.025);
  }
  const doors=new Map();
  for(const side of [-1,1]) {
    const door=hinge(g,[.79,.35,side*.879],side*.99);
    const doorPanel=box(door.node,paint,-.675,.363,0,1.322,.555,.102);
    boardingSolids.push({name:'door-panel-'+side,kind:'door',mesh:doorPanel});
    box(door.node,golden,-.676,.659,0,1.32,.067,.109);
    box(door.node,0x99624c,-.675,.39,-side*.062,1.20,.44,.038);
    box(door.node,0xb48565,-.594,.482,-side*.086,.78,.067,.035);
    box(door.node,0xf6d68f,-.218,.565,-side*.085,.121,.046,.048);
    for(const x of [-.045,-1.294])box(door.node,golden,x,.986,0,.043,.66,.048);
    box(door.node,golden,-.671,1.31,0,1.29,.042,.049);
    box(door.node,glass,-.669,.978,0,1.23,.588,.019,{cast:false});
    box(door.node,0xffd98f,-.92,.563,side*.071,.175,.038,.045);
    const mirror=box(door.node,graphite,-.17,.853,side*.132,.206,.114,.154);
    mirror.rotation.y=-side*.19;
    box(door.node,0x84a8a4,-.277,.858,side*.132,.027,.077,.111);
    door.outer=[-.92,.563,side*.088];door.inner=[-.218,.565,-side*.103];
    doors.set(side,door);
  }
  const wheels=[];
  for(const x of [-1.27,1.28])for(const side of [-1,1]){
    const axle=root(g,x,.309,side*.897);wheels.push(axle);
    const tire=vox(axle,new T.CylinderGeometry(.314,.314,.232,12),0x293443,0,0,0);tire.rotation.x=Math.PI/2;
    boardingSolids.push({name:'wheel-'+x+'-'+side,kind:'wheel',mesh:tire});
    const hub=vox(axle,new T.CylinderGeometry(.184,.184,.023,12),0xb9a68a,0,0,side*.119);hub.rotation.x=Math.PI/2;
    const cap=vox(axle,new T.CylinderGeometry(.088,.088,.030,8),0x647379,0,0,side*.139);cap.rotation.x=Math.PI/2;
    for(let i=0;i<6;i++) {
      const t=i*Math.PI/3,r=.242,b=box(axle,0x53616b,r*Math.sin(t),r*Math.cos(t),side*.122,.043,.082,.021);
      b.rotation.z=-t;
    }
  }
  return {id:g.uuid,root:g,doors,wheels,boardingSolids,ignition:()=>key?worldPoint(key,-.071,0,0):worldPoint(g,...ignition),
    setIgnition(turn){if(key)key.rotation.x=turn*.65;},
    steeringPoint:()=>worldPoint(steering,0,showKey?.176:.095,-.014),
    setTravel(distance){for(const axle of wheels)axle.rotation.z=distance===0?0:-distance/.314;},
  };
}

export function lighting(scene) {
  scene.background=new T.Color(0xd9a98c);
  scene.fog=new T.FogExp2(0xe4b99e,.050);
  const sky=new T.HemisphereLight(0xffe5cb,0x536d80,1.90);
  scene.add(sky);
  const sun=new T.DirectionalLight(0xffc588,3.10);
  sun.position.copy(vec(-5,8,-6));
  sun.target.position.set(.0,.0,0);
  sun.castShadow=true;
  const shadow=sun.shadow;
  shadow.mapSize.set(1024,1024); Object.assign(shadow.camera,{left:-10,right:10,top:7,bottom:-7,near:.6,far:28});
  shadow.bias=-.00032; shadow.normalBias=.018; shadow.radius=2;
  scene.add(sun,sun.target);
  const edge=new T.DirectionalLight(0xadcfff,1.27);edge.position.set(1,4,8);scene.add(edge);
  const bounce=new T.DirectionalLight(0xffffff,.50);bounce.position.set(7,3,-4);scene.add(bounce);
}
