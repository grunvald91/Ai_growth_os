import {clamp, from, lerpV, smooth, vec} from './geometry.mjs';

export const groundAnkle=.107;
export const skeleton=Object.freeze({
  thigh:.455, shin:.462, hipOffset:.138, footWidth:.163, stagger:.13,
  upperArm:.308, forearm:.297, restFlex:6,
});
export const sides=[-1,1];
const reachAt=(degrees,s=skeleton)=>(s.thigh+s.shin)**2
  -2*s.thigh*s.shin*(1-Math.cos(degrees*Math.PI/180));
export const hipHeight=groundAnkle+Math.sqrt(reachAt(skeleton.restFlex)-skeleton.stagger**2
  -(skeleton.footWidth-skeleton.hipOffset)**2);
export const progress=(frame,a)=>clamp((frame-a.start)/(a.end-a.start));
export const windowed=(f,a,b,c,d)=>smooth((f-a)/(b-a))*(1-smooth((f-c)/(d-c)));
export const relative=(origin,heading,x,y,z)=>origin.clone().add(vec(
  x*Math.cos(heading)+z*Math.sin(heading), y, z*Math.cos(heading)-x*Math.sin(heading),
));
export function stance(origin, heading, side) {
  return relative(origin,heading,side*skeleton.stagger,groundAnkle,side*skeleton.footWidth);
}

const ease=x=>{x=clamp(x);return x*x*x*(10+x*(-15+6*x));};
const smoothMin=(a,b,k=.008)=>Math.min(a,b)-Math.max(0,k-Math.abs(a-b))**2/(4*k);
// Integrate a smooth velocity ramp: no instantaneous start/stop, steady cadence in the middle.
function travelClock(p,ramp){
  const area=x=>x**3-.5*x**4;
  if(p<ramp){const x=p/ramp;return [ramp*area(x)/(1-ramp),smooth(x)/(1-ramp),6*x*(1-x)/(ramp*(1-ramp))];}
  if(p>1-ramp){const [x,v,a]=travelClock(1-p,ramp);return [1-x,v,-a];}
  return [(p-ramp/2)/(1-ramp),1/(1-ramp),0];
}

export function pelvisWithinReach(hips,heading,feet,minimumFlex=3) {
  // Avoid stretching a shin to reach a planted world-space anchor.
  return feet.reduce((h,foot,i)=>{
    const d=relative(hips,heading,0,0,sides[i]*skeleton.hipOffset).sub(foot.at);
    const vertical=Math.sqrt(Math.max(0,reachAt(minimumFlex)-d.x*d.x-d.z*d.z));
    return smoothMin(h,foot.at.y+vertical);
  },hips.y);
}

/** Contacts are fixed in world coordinates. Running swing intervals overlap to create
 * real flight; walking has double support. Height derives from reach and the stride phase. */
export function gait(fromPos,toPos,action,frame,{startHeading=0,endHeading=0,fps=24}={}) {
  const distance=toPos.distanceTo(fromPos), heading=Math.atan2(fromPos.z-toPos.z,toPos.x-fromPos.x);
  const running=action.gait==='run';
  const steps=Math.max(2,Math.ceil(distance/(running?.76:.43)));
  const [travel,rate,acc]=travelClock(progress(frame,action),running?.08:.12);
  const u=travel*steps;
  const blend=smooth(u/.65)*smooth((steps-u)/.65);
  const headingDelta=(a,b)=>Math.atan2(Math.sin(b-a),Math.cos(b-a));
  const bodyHeading=heading+headingDelta(heading,startHeading)*(1-ease(u/.62))
    +headingDelta(heading,endHeading)*(1-ease((steps-u)/.62));
  const feet=sides.map((side,i)=>{
    let at=stance(fromPos,startHeading,side), plant=`${action.id}:${i}:start`, contactAge=1, yaw=startHeading;
    for(let k=i;k<steps;k+=2) {
      const penultimate=k===steps-2, last=k===steps-1;
      const start=last?steps-(running?.80:.59):k+(running?(k===0?.025:-.105):.12);
      const end=last?steps:penultimate?steps-(running?.59:.70):k+(running?1.08:1.00);
      const finalStep=k+2>=steps;
      const nextYaw=finalStep?endHeading:heading;
      const next=finalStep?stance(toPos,endHeading,side):
        relative(lerpV(fromPos,toPos,(end+(running?.39:.44)+(k===steps-3?.24:0))/steps),heading,0,groundAnkle,side*skeleton.footWidth);
      if(u<start) return {at,plant,contactAge,yaw};
      if(u<end){
        const q=(u-start)/(end-start);
        const point=lerpV(at,next,.72*smooth(q)+.28*ease(q));
        point.y+=(running?.188:.095)*Math.sin(Math.PI*q)**1.85*(1+(running?.16:0)*Math.sin(2*Math.PI*q));
        return {at:point,plant:null,contactAge:null,phase:q,yaw:yaw+headingDelta(yaw,nextYaw)*ease(q)};
      }
      at=next;yaw=nextYaw;plant=`${action.id}:${i}:${k+1}`;contactAge=u-end;
    }
    return {at,plant,contactAge,yaw};
  });
  const phase=u%1;
  const load=(Math.cos(Math.PI*2*(phase-(running?.29:.05)))+1)/2;
  const flight=running&&feet.every(p=>!p.plant);
  const sway=Math.sin(Math.PI*(u-(running?.27:0)))*blend;
  const hips=relative(lerpV(fromPos,toPos,travel),heading,0,hipHeight,sway*(running?.024:.036));
  hips.y+=blend*(running?.029-.068*load:.015-.030*load);
  // Favor the planned swing flexion envelope instead of yanking the pelvis down
  // to chase a trailing toe. Height correction vanishes smoothly at actual contacts.
  function shapeSwing(){
    for(const [i,p] of feet.entries()){
      if(p.phase===undefined)continue;
      const d=relative(hips,bodyHeading,0,0,sides[i]*skeleton.hipOffset).sub(p.at);
      const horizontal2=d.x*d.x+d.z*d.z;
      const maxFlex=21+(running?57:42)*Math.sin(Math.PI*p.phase)**1.25;
      const maxY=hips.y-Math.sqrt(Math.max(0,reachAt(maxFlex)-horizontal2));
      const minY=hips.y-Math.sqrt(Math.max(0,reachAt(running?17:12)-horizontal2));
      const rising=smooth(p.phase/.23)*smooth((1-p.phase)/.23);
      p.at.y+=(Math.min(Math.max(p.at.y,minY),Math.max(groundAnkle+.002*Math.sin(Math.PI*p.phase)**2,minY,maxY))-p.at.y)*rising;
    }
  }
  shapeSwing();
  hips.y=blend===0?hipHeight:pelvisWithinReach(hips,bodyHeading,feet,3+blend*(running?8:5));
  const stride=-Math.cos(Math.PI*(u-(running?.02:.05)));
  const seconds=(action.end-action.start)/fps;
  const speed=distance/seconds*rate, acceleration=distance/seconds**2*acc;
  const lean=running?Math.max(0,Math.min(.18,.044*speed+.012*acceleration)):.035*blend;
  return {heading:bodyHeading,feet,hips,stride:stride*blend,blend,sway,speed,acceleration,lean,flight};
}

export function boarding(standing,seated,u,{sill=.415, side=-1}={}) {
  const travel=smooth((u-.17)/.70), dip=smooth((u-.02)/.36);
  const standFeet=sides.map(s=>stance(standing,0,s));
  const riderFeet=sides.map(s=>relative(seated,0,.42,sill+groundAnkle,s*.135));
  const feet=standFeet.map((foot,i)=>{
    const early=sides[i]===-side;
    const start=early?.06:.43,end=early?.58:.94, f=clamp((u-start)/(end-start));
    // Lift before crossing the sill; translate only once the toe is above it.
    const at=lerpV(foot,riderFeet[i],smooth((f-.20)/.80));
    at.y+=Math.sin(Math.PI*f)*.54*smooth(f/.24)*smooth((1-f)/.22);
    return {at,yaw:0,plant:f===0?`entry-${i}`:f===1?`cabin-${i}`:null};
  });
  const hips=lerpV(standing,seated,travel);
  hips.x+=-.075*Math.sin(Math.PI*u);
  hips.y=hipHeight+(.76-hipHeight)*dip;
  const heading=-.29*Math.sin(Math.PI*u);
  hips.y=pelvisWithinReach(hips,heading,feet);
  return {hips,feet,heading,dip};
}
export function actionPosition(project,a) {
  return [from(project.frameAt(a.start).objects[a.actor].position),from(project.frameAt(a.end).objects[a.actor].position)];
}
