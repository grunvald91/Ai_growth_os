export const penetrationTolerance=.008;
const kinds=['torso','head','pelvis','arm','palm','finger','wall','door','vehicle','object'];
const delta=(a,b)=>a.map((x,i)=>x-b[i]);
const sum=(a,b)=>a.map((x,i)=>x+b[i]);
const scale=(v,s)=>v.map(x=>s*x);
const norm=v=>Math.hypot(...v);
const unit=v=>scale(v,1/Math.max(1e-8,norm(v)));
const lerp=(a,b,u)=>a.map((x,i)=>x+(b[i]-x)*u);
const dot=(a,b)=>a.reduce((n,x,i)=>n+x*b[i],0);
const cross=(a,b)=>[a[1]*b[2]-a[2]*b[1],a[2]*b[0]-a[0]*b[2],a[0]*b[1]-a[1]*b[0]];
export const boundsRadius=b=>norm(b.half);
export function separation(a,b){
  const axes=[...a.axes,...b.axes,...a.axes.flatMap(x=>b.axes.map(y=>cross(x,y)))];
  const distance=delta(a.center,b.center);
  return Math.max(...axes.filter(x=>norm(x)>1e-8).map(x=>{
    const n=unit(x),reach=box=>box.axes.reduce((r,axis,i)=>r+box.half[i]*Math.abs(dot(axis,n)),0);
    return Math.abs(dot(distance,n))-reach(a)-reach(b);
  }));
}

function interpolate(a,b,u){
  // The axes of small inter-frame rotations stay on their shortest arc.
  const x=unit(lerp(a.axes[0],b.axes[0],u));
  const y0=lerp(a.axes[1],b.axes[1],u), y=unit(delta(y0,scale(x,dot(x,y0))));
  return {center:lerp(a.center,b.center,u),half:lerp(a.half,b.half,u),axes:[x,y,cross(x,y)]};
}
function travel(a,b){
  const angle=Math.max(...a.axes.map((axis,i)=>Math.acos(Math.max(-1,Math.min(1,dot(axis,b.axes[i]))))));
  return norm(delta(a.center,b.center))+boundsRadius(a)*angle;
}
export function clearance(samples, {detail=true}={}){
  const maxima=Object.fromEntries(kinds.map(kind=>[kind,{max_depth:0,sample:null,object:null}]));
  const collisions=[];
  let interpolated=0;
  function check(frame,parcel,solid,box,carrier){
    const signed=separation(parcel,box),depth=Math.max(0,-signed);
    if(depth>maxima[solid.kind].max_depth)maxima[solid.kind]={max_depth:depth,sample:frame,object:solid.owner};
    if(depth<=penetrationTolerance||solid.allowed)return;
    collisions.push({frame,kind:solid.kind,object:solid.owner,solid:solid.id,carrier,depth,
      point:box.center});
  }
  for(const [i,row] of samples.entries()){
    if(!row)continue;
    const next=samples[i+1];
    const radius=boundsRadius(row.box);
    const nearby=new Map((next?.solids??[]).map(s=>[s.id,s]));
    const objectTravel=next?travel(row.box,next.box):0;
    for(const solid of row.solids){
      const other=nearby.get(solid.id);
      if(!other){
        if(norm(delta(row.box.center,solid.box.center))<=radius+solid.radius)
          check(row.f,row.box,solid,solid.box,row.carrier);
        continue;
      }
      const speed=objectTravel+(other.box===solid.box?0:travel(solid.box,other.box));
      if(norm(delta(row.box.center,solid.box.center))>radius+solid.radius+speed)continue;
      check(row.f,row.box,solid,solid.box,row.carrier);
      const parts=Math.min(12,Math.max(1,Math.ceil(speed/.025)));
      for(let j=1;j<parts;j++){
        const u=j/parts;
        interpolated++;
        check(row.f+u,interpolate(row.box,next.box,u),{...solid,allowed:solid.allowed&&other.allowed},
          other.box===solid.box?solid.box:interpolate(solid.box,other.box,u),row.carrier??next.carrier);
      }
    }
  }
  const count=collisions.length, peak=Math.max(0,...collisions.map(s=>s.depth));
  return {status:count?'staging_error':'accepted',code:count?'carry_clearance':null,
    tolerance:penetrationTolerance,frames:samples.filter(Boolean).length,interpolated,maxima,count,peak,
    collisions:detail?collisions.slice(0,120):collisions};
}

const isMove=a=>a.type==='move'||a.type==='pass';
const motionAt=(list,actor,f)=>list.find(a=>isMove(a)&&a.actor===actor&&a.start<=f&&f<a.end);
const heading=v=>Math.atan2(-v[2],v[0]);

/**
 * Generate bounded local edits to position claims. Keep semantic operations and
 * the speech/scene clock. Recompile every edit and test its actual animated
 * poses, so a clear endpoint alone can never admit an obstructed rotation.
 */
export function* carryAlternatives(bundle, hit, stateAt, carryRadius){
  const actions=bundle.project.staging.actions,carrier=hit.carrier,f=Math.floor(hit.frame);
  if(!carrier)return;
  const state=stateAt(f),here=state[carrier].position;
  const walking=motionAt(actions,carrier,f);
  const a=actions.find(q=>q.start<=f&&f<q.end&&(q.actor===hit.object||q.gate===hit.object||
    bundle.visual.gateActors?.[q.id]===hit.object));
  const followingPass=a?.type==='set-gate'?actions.find(q=>q.type==='pass'&&q.gate===a.gate&&q.start>=a.end):null;
  const actorHeading=bundle.visual.actors[carrier].facing<0?Math.PI:0;
  const local=bundle.visual.doorSteps??{};
  if(walking){
    const stance=local[walking.id]?.endHeading??actorHeading;
    yield {steps:{[walking.id]:{...local[walking.id],facing:stance}}};
    if(walking.type==='move'&&walking.end-walking.start>=44){
      const origin=stateAt(walking.start)[carrier].position;
      const along=unit(delta(walking.to,origin));
      const normal=[-along[2],0,along[0]];
      for(const depth of [carryRadius,1.6*carryRadius,2.4*carryRadius]){
        for(const side of [-1,1]){
          const waypoint=sum(lerp(origin,walking.to,.50),scale(normal,depth*side));
          const middle=Math.round((walking.start+walking.end)/2);
          const suffix={...walking,id:walking.id+'-clear',start:middle};
          yield {replace:{[walking.id]:[{...walking,end:middle,to:waypoint},suffix]},
            links:{[suffix.id]:bundle.links[walking.id]},steps:{
              [walking.id]:{...local[walking.id],startHeading:stance,endHeading:stance,facing:stance},
              [suffix.id]:{...local[walking.id],startHeading:stance,endHeading:stance,facing:stance}}};
        }
      }
    }
  }
  const gapEnd=walking?.start??followingPass?.start??Math.min(f,a?.start??f);
  const previous=actions.filter(q=>q.actor===carrier||q.driver===carrier||
    q.receiver===carrier||bundle.visual.gateActors?.[q.id]===carrier).filter(q=>q.end<=gapEnd).at(-1);
  const gapStart=Math.max(previous?.end??0,gapEnd-72);
  if(gapEnd-gapStart<22||actions.some(q=>q.actor===carrier&&q.start<gapEnd&&q.end>gapStart))return;
  const rest=stateAt(gapStart)[carrier].position;
  const away=unit([rest[0]-hit.point[0],0,rest[2]-hit.point[2]]);
  const forward=norm(away)>.5?away:[Math.cos(actorHeading+Math.PI),0,-Math.sin(actorHeading+Math.PI)];
  const source=a??walking??actions.find(q=>q.start<=f&&f<q.end);
  if(!source)return;
  const id=source.id+'-clear-'+carrier;
  if(actions.some(q=>q.id===id))return;
  for(const arc of [-.65,.65,0,-1.1,1.1]){
    const angle=heading(forward)+arc;
    const direction=[Math.cos(angle),0,-Math.sin(angle)];
    for(const length of [1.35*carryRadius,1.8*carryRadius,2.4*carryRadius]){
      const move={id,type:'move',actor:carrier,start:gapStart,end:gapEnd,to:sum(rest,scale(direction,length)),gait:'walk'};
      const link=bundle.links[source.id],fragment=bundle.fragments.find(fragment=>fragment.start<=gapStart&&gapStart<fragment.end);
      const steps={[id]:{startHeading:actorHeading,endHeading:actorHeading,facing:actorHeading}};
      if(walking)steps[walking.id]={...local[walking.id],facing:actorHeading};
      yield {append:[move],steps,links:{[id]:{...link,fragment_id:fragment?.fragment_id??link.fragment_id,macro:'carry_clearance'}}};
    }
  }
}

export function editCarry(bundle,{replace={},append=[],steps={},links={}}){
  return {...bundle,project:{...bundle.project,staging:{actions:[
    ...bundle.project.staging.actions.flatMap(a=>replace[a.id]??[a]),...append
  ].sort((a,b)=>a.start-b.start||a.end-b.end)}},
  links:{...bundle.links,...links},visual:{...bundle.visual,doorSteps:{...bundle.visual.doorSteps,...steps}}};
}
