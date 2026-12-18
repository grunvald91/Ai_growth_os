import {clamp, from, lerpV, smooth, vec} from './geometry.mjs';

export const groundAnkle=.105;
export const hipHeight=.895;
export const sides=[-1,1];
export const progress=(frame,a)=>clamp((frame-a.start)/(a.end-a.start));
export const windowed=(f,a,b,c,d)=>smooth((f-a)/(b-a))*(1-smooth((f-c)/(d-c)));
export const relative=(origin,heading,x,y,z)=>origin.clone().add(vec(
  x*Math.cos(heading)+z*Math.sin(heading), y, z*Math.cos(heading)-x*Math.sin(heading),
));
export function stance(origin, heading, side) {
  return relative(origin,heading,side*.13,groundAnkle,side*.163);
}

/** Alternating world-space footsteps. Swing interpolates between fixed anchors.
 * The next support starts only on contact; the renderer never translates a planted shoe.
 */
export function gait(fromPos,toPos,action,frame) {
  const distance=toPos.distanceTo(fromPos), heading=Math.atan2(fromPos.z-toPos.z,toPos.x-fromPos.x);
  const running=action.gait==='run';
  // Limit stride length for this rig; the count adapts to other walk segments.
  const steps=Math.max(2,Math.ceil(distance/(running?.68:.43)));
  const u=progress(frame,action)*steps;
  const footStates=sides.map((side,i)=>{
    let at=stance(fromPos,heading,side), plant=`${action.id}:${i}:start`;
    for(let k=i;k<steps;k+=2) {
      const current=k+1, swingStart=k+(running?.07:.16);
      const next=k+2>=steps?stance(toPos,heading,side):
        relative(lerpV(fromPos,toPos,Math.min(.995,(current+.22)/steps)),heading,0,groundAnkle,side*.163);
      if(u<swingStart) return {at,plant};
      if(u<current) {
        const s=(u-swingStart)/(current-swingStart);
        const point=lerpV(at,next,smooth(s));
        point.y+=(running?.24:.115)*Math.sin(Math.PI*s)**1.35;
        return {at:point,plant:null};
      }
      at=next; plant=`${action.id}:${i}:${current}`;
    }
    return {at,plant};
  });
  const fade=smooth(u/.8)*smooth((steps-u)/.8);
  return {heading,feet:footStates,hip:hipHeight+fade*((running?-.06:-.025)
    +(running?.049:.023)*(-Math.cos(u*Math.PI*2))), stride:Math.sin(u*Math.PI)*fade, fade};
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
    at.y+=Math.sin(Math.PI*f)*.54;
    return {at,plant:f===0?`entry-${i}`:f===1?`cabin-${i}`:null};
  });
  const hips=lerpV(standing,seated,travel);
  hips.x+=-.075*Math.sin(Math.PI*u);
  hips.y=hipHeight+(.76-hipHeight)*dip;
  return {hips,feet,heading:-.29*Math.sin(Math.PI*u),dip};
}
export function actionPosition(project,a) {
  return [from(project.frameAt(a.start).objects[a.actor].position),from(project.frameAt(a.end).objects[a.actor].position)];
}
