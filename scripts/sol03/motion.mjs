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

const continuousEnvelopes=new WeakMap();
/** Contacts are fixed in world coordinates. Running swing intervals overlap to create
 * real flight; walking has double support. Height derives from reach and the stride phase. */
export function gait(fromPos,toPos,action,frame,{startHeading=0,endHeading=0,fps=24,continuousHeight=false,facing}={}) {
  const distance=toPos.distanceTo(fromPos), heading=facing??Math.atan2(fromPos.z-toPos.z,toPos.x-fromPos.x);
  const running=action.gait==='run';
  const steps=Math.max(2,Math.ceil(distance/(running?.76:.43)));
  const headingDelta=(a,b)=>Math.atan2(Math.sin(b-a),Math.cos(b-a));
  function sampleBody(sample) {
    const [travel,rate,acc]=travelClock(progress(sample,action),running?.08:.12);
    const u=travel*steps;
    const blend=smooth(u/.65)*smooth((steps-u)/.65);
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
    hips.y=blend===0?hipHeight:pelvisWithinReach(hips,bodyHeading,feet.map(p=>p.plant?p:{at:p.at.clone().setY(p.at.y+.43)}),3+blend*(continuousHeight?(running?12:9):(running?8:5)));
    return {hips,feet,u,rate,acc,bodyHeading,sway,blend,flight};
  }
  const {hips,feet,u,rate,acc,bodyHeading,sway,blend,flight}=sampleBody(frame);
  // A bounded vertical speed is planned from nearby support poses. This is a
  // symmetric look-ahead, not accumulated state: random seeks give the same pose.
  // Lowering (never raising) the envelope preserves the reach of planted feet.
  if(continuousHeight){
    // Full symmetric Lipschitz envelope rather than a sliding six-frame
    // window (a low sample falling out of the window can jump the pelvis).
    const key=[...fromPos.toArray(),...toPos.toArray(),startHeading,endHeading,heading,fps,action.start,action.end,action.gait].join(',');
    let cached=continuousEnvelopes.get(action);
    if(!cached||cached.key!==key){
      const samples=Array.from({length:action.end-action.start+1},(_,i)=>sampleBody(action.start+i).hips.y);
      const rise=(running?.62:.53)/fps;
      for(let i=1;i<samples.length;i++)samples[i]=Math.min(samples[i],samples[i-1]+rise);
      for(let i=samples.length-2;i>=0;i--)samples[i]=Math.min(samples[i],samples[i+1]+rise);
      cached={key,samples};continuousEnvelopes.set(action,cached);
    }
    hips.y=Math.min(hips.y,cached.samples[Math.max(0,Math.min(cached.samples.length-1,frame-action.start))]);
  }else if(blend>0){
    const maxRisePerFrame=(running?.62:.53)/fps;
    for(let d=-5;d<=5;d++){
      if(d!==0) hips.y=Math.min(hips.y,sampleBody(frame+d).hips.y+maxRisePerFrame*Math.abs(d));
    }
  }
  for(const [i,p] of feet.entries()){
    if(p.phase===undefined)continue;
    const d=relative(hips,bodyHeading,0,0,sides[i]*skeleton.hipOffset).sub(p.at);
    const horizontal2=d.x*d.x+d.z*d.z;
    const q=p.phase;
    const curve=Math.sin(Math.PI*q);
    const flex=(running?18:13)+(running?42:32)*curve**1.42;
    const want=hips.y-Math.sqrt(Math.max(0,reachAt(flex)-horizontal2));
    // Retain a little flexion in the airborne knee before the next contact.
    // Avoid snapping the swinging leg to near full extension one frame early.
    const swingFlex=continuousHeight?(running?12:9)+(running?12:10)*smooth(q/.15)*smooth((1-q)/.15):(running?9:4);
    const required=hips.y-Math.sqrt(Math.max(0,reachAt(swingFlex)-horizontal2));
    const edge=continuousHeight?.16:.075;
    const inAir=smooth(q/edge)*smooth((1-q)/edge);
    const clearance=groundAnkle+(running?.032:.019)*curve**1.5;
    p.at.y=Math.max(required,clearance,want*inAir+groundAnkle*(1-inAir));
  }
  const stride=-Math.cos(Math.PI*(u-(running?.02:.05)));
  const seconds=(action.end-action.start)/fps;
  const speed=distance/seconds*rate, acceleration=distance/seconds**2*acc;
  const lean=running?Math.max(0,Math.min(.18,.044*speed+.012*acceleration)):.035*blend;
  return {heading:bodyHeading,feet,hips,stride:stride*blend,blend,sway,speed,acceleration,lean,flight};
}

// Normalized action phases. Airborne intervals never overlap. The physical
// seat contact precedes the second swing; the SOL-02 seat commit stays fixed.
export const boardingPhases=Object.freeze({
  firstLift:.042,firstLand:.497,seatContact:.568,secondLift:.597,secondLand:.990,
});
const smoothBetween=(u,a,b)=>smooth((u-a)/(b-a));
const poseCurve=(u,knots)=>{
  if(u<=knots[0][0])return knots[0][1];
  for(let i=1;i<knots.length;i++){
    const [right,y]=knots[i],[left,x]=knots[i-1];
    if(u<=right)return x+(y-x)*smoothBetween(u,left,right);
  }
  return knots.at(-1)[1];
};
export function boarding(standing,seated,u,{sill=.415,side=-1,seatHeight=.76,trailForward=.25}={}) {
  const phase=boardingPhases;
  const entrySide=Math.sign(seated.z-standing.z)||-side;
  const turn=smoothBetween(u,.018,.23)*(1-smoothBetween(u,.462,.94));
  const stanceShift=smoothBetween(u,0,.135)*(1-smoothBetween(u,.22,.46));
  const hipTransfer=.74*smoothBetween(u,.215,phase.seatContact)+.26*smoothBetween(u,.657,.966);
  const hipDrop=smoothBetween(u,.052,phase.seatContact);
  const heading=-entrySide*.50*turn;
  const standFeet=sides.map(s=>stance(standing,0,s));
  const riderFeet=sides.map(s=>relative(seated,0,s===side?trailForward:.305,sill+groundAnkle,s*.135));
  const feet=standFeet.map((foot,i)=>{
    const early=sides[i]===-side,into=riderFeet[i];
    const start=early?phase.firstLift:phase.secondLift;
    const end=early?phase.firstLand:phase.secondLand;
    if(u<=start)return {at:foot,yaw:0,plant:`entry-${i}`};
    if(u>=end)return {at:into,yaw:0,plant:`cabin-${i}`};
    // Lift before crossing and retain a clearance plateau while the entire
    // cuboid boot, not only its ankle, passes over the threshold.
    const forward=early?smoothBetween(u,.125,.49):smoothBetween(u,.672,.960);
    const across=early?smoothBetween(u,.234,.444):travelClock(clamp((u-.710)/(.985-.710)),.24)[0];
    const high=sill+groundAnkle+(early?.139:.149);
    const y=poseCurve(u,early?[[start,foot.y],[.246,high],[.431,high],[end,into.y]]:
      [[start,foot.y],[.806,high],[.925,high],[end,into.y]]);
    const at=vec(foot.x+(into.x-foot.x)*forward,y,foot.z+(into.z-foot.z)*across);
    const yaw=-entrySide*.13*windowed(u,start,start+.09,end-.055,end);
    return {at,yaw,plant:null};
  });
  const hips=lerpV(standing,seated,hipTransfer);
  hips.x+=-.038*turn;
  hips.z-=entrySide*.056*stanceShift;
  hips.y=hipHeight+(seatHeight-hipHeight)*hipDrop;
  // With the entrance foot still planted, cap height by actual segment reach.
  // Never lower the accepted seat height once the cushion takes the weight.
  if(u<phase.seatContact)hips.y=Math.max(seatHeight,pelvisWithinReach(hips,heading,feet));
  const kneeGuide=windowed(u,.013,.21,.76,.98);
  const kneeSeated=smoothBetween(u,.36,.78);
  const trailKneeUp=smoothBetween(u,.658,.79);
  return {hips,feet,heading,dip:hipDrop,kneeGuide,kneeSeated,trailKneeUp,seatSupport:u>=phase.seatContact};
}
export function actionPosition(project,a) {
  return [from(project.frameAt(a.start).objects[a.actor].position),from(project.frameAt(a.end).objects[a.actor].position)];
}
