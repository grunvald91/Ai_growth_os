import * as T from 'three';
export const vec = (x=0,y=0,z=0) => new T.Vector3(x,y,z);
export const from = a => vec(...a);
export const clamp = x => Math.max(0, Math.min(1,x));
export const smooth = x => { x=clamp(x); return x*x*(3-2*x); };
export const mix = (a,b,t) => a+(b-a)*t;
export const lerpV = (a,b,t) => a.clone().lerp(b,t);
export const UP = vec(0,1,0);
export const X = vec(1,0,0);
export const root = (parent,x=0,y=0,z=0) => {
  const g=new T.Group(); g.position.set(x,y,z); parent.add(g); return g;
};
const materials=new Map();
export function mat(color, options={}) {
  const key=JSON.stringify([color,options]);
  if(!materials.has(key)) materials.set(key,new T.MeshStandardMaterial({color,roughness:.83,...options}));
  return materials.get(key);
}
const cube=new T.BoxGeometry(1,1,1);
export function box(parent,color,x,y,z,w,h,d,opts={}) {
  const mesh=new T.Mesh(cube,typeof color==='object'?color:mat(color));
  mesh.position.set(x,y,z); mesh.scale.set(w,h,d);
  mesh.castShadow=opts.cast??true; mesh.receiveShadow=opts.receive??true;
  parent.add(mesh); return mesh;
}
export function shape(parent,geo,color,x=0,y=0,z=0) {
  const m=new T.Mesh(geo, typeof color==='object'?color:mat(color));
  m.position.set(x,y,z); m.castShadow=true; m.receiveShadow=true; parent.add(m); return m;
}
export function ring(parent,r,t,color,x,y,z,segments=12) {
  return shape(parent,new T.TorusGeometry(r,t,5,segments),color,x,y,z);
}
export function worldPoint(node,x=0,y=0,z=0) {
  return node.localToWorld(vec(x,y,z));
}
/** Two-bone analytic IK. The pole chooses the plane, not a second animated target. */
export function solve(start,target,upper,lower,pole) {
  const delta=target.clone().sub(start), distance=delta.length();
  const axis=distance<1e-8?vec(0,-1,0):delta.multiplyScalar(1/distance);
  const reach=Math.max(Math.abs(upper-lower)+.0001,Math.min(distance,upper+lower-.0001));
  const bend=pole.clone().addScaledVector(axis,-pole.dot(axis));
  if(bend.lengthSq()<1e-8) bend.copy(Math.abs(axis.x)<.8?X:UP).addScaledVector(axis,-(Math.abs(axis.x)<.8?axis.x:axis.y));
  bend.normalize();
  const along=(upper*upper-lower*lower+reach*reach)/(2*reach);
  const joint=start.clone().addScaledVector(axis,along).addScaledVector(bend,Math.sqrt(Math.max(0,upper*upper-along*along)));
  return {joint,end:start.clone().addScaledVector(axis,reach),error:Math.abs(reach-distance)};
}
function align(mesh,a,b,extra=.025) {
  const delta=b.clone().sub(a);
  mesh.position.copy(a).lerp(b,.5);
  mesh.scale.y=delta.length()+extra;
  mesh.quaternion.setFromUnitVectors(UP,delta.normalize());
}
export function limb(parent,upperColor,lowerColor,w,d) {
  const top=box(parent,upperColor,0,0,0,w,1,d);
  const lower=box(parent,lowerColor,0,0,0,w*.86,1,d*.86);
  const knee=box(parent,upperColor,0,0,0,w*.9,w*.84,d*.9);
  return (a,b,len1,len2,pole,exact=false) => {
    const s=solve(a,b,len1,len2,pole);
    align(top,a,s.joint); align(lower,s.joint,exact?b:s.end); knee.position.copy(s.joint);
    return {...s,volumes:[top,lower,knee]};
  };
}
/** Local geometry bounds transformed as an oriented world box for probe SAT. */
export function orientedBounds(mesh){
  const g=mesh.geometry;
  if(!g.boundingBox)g.computeBoundingBox();
  const b=g.boundingBox,center=b.getCenter(vec()).applyMatrix4(mesh.matrixWorld),size=b.getSize(vec()).multiplyScalar(.5);
  const axes=[0,1,2].map(i=>vec().setFromMatrixColumn(mesh.matrixWorld,i));
  const half=axes.map((v,i)=>size.getComponent(i)*v.length());
  return {center:center.toArray(),half,axes:axes.map(v=>v.normalize().toArray())};
}
/** A reusable hinged panel with a local handle/brace marker. */
export function hinge(parent, position, angleOpen) {
  const node=root(parent,...position);
  return {
    node, angleOpen, set(f){const u=smooth(f);node.rotation.y=u===0?0:angleOpen*u;},
    setAngle(f){node.rotation.y=angleOpen*f;},
    point(marker){return worldPoint(node,...marker);},
  };
}
