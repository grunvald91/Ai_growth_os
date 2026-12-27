/** Shared deterministic physical profile. All time is integer frames at 24fps. */
const clamp=x=>Math.max(0,Math.min(1,x));
const smooth=x=>{x=clamp(x);return x*x*(3-2*x);};
export function stumbleSample(f,p){
  if(!p||f<p.start||f>=p.end)return {shift:0,drop:0,lift:0,extension:0,lean:0};
  if(f<=p.launch){
    const t=clamp((f-p.start)/(p.launch-p.start)),q=t*t;
    return {shift:.095*q,drop:-.035*q,lift:.15*q,extension:.025*q,lean:.34*smooth(t)};
  }
  if(f<=p.impact){
    const q=smooth((f-p.launch)/(p.impact-p.launch));
    return {shift:.095+.055*q,drop:-.035-.04*q,lift:.15*(1-q),extension:.025*(1-q),lean:.34+.10*q};
  }
  const q=smooth((f-p.impact)/(p.end-p.impact));
  return {shift:.15*(1-q),drop:-.075*(1-q),lift:0,extension:0,lean:.44*(1-q)};
}
export function heldAt(anchor,heading,profile){
  const front=.43+profile.shift+profile.extension;
  return [anchor[0]+front*Math.cos(heading),1.22+anchor[1]+profile.drop+profile.lift,anchor[2]-front*Math.sin(heading)];
}
export const ballistic=(origin,velocity,t)=>origin.map((v,i)=>v+velocity[i]*t+(i===1?-4.905*t*t:0));

/** Contact-driven swing with a C1 coast for a push from the opposite side.
 * u is time, sweep is the normalized physical hinge angle (before inversion).
 */
export function doorSwing(u,inside,opening){
  const drivenFrom=.18, drivenTo=inside&&opening?.49:.84;
  const grip=smooth((u-.04)/.12)*(1-smooth((u-drivenTo)/.13));
  if(!inside||!opening){
    return {grip,sweep:smooth((u-drivenFrom)/(drivenTo-drivenFrom)),
      driven:u>=drivenFrom&&u<drivenTo,coasting:false};
  }
  // Constant deceleration after separation. Match position and angular
  // velocity at release, and arrive at the stop with zero velocity.
  const coastEnd=.94, drive=drivenTo-drivenFrom, coast=coastEnd-drivenTo;
  const v=2/(drive+coast);
  const t=clamp((u-drivenFrom)/drive), q=clamp((u-drivenTo)/coast);
  return {grip:u<=drivenTo?grip:1-smooth((u-drivenTo)/.045),
    sweep:u<=drivenTo?v*drive*t*t/2:v*(drive+coast*(2*q-q*q))/2,
    driven:u>=drivenFrom&&u<drivenTo,coasting:u>=drivenTo&&u<coastEnd};
}
