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
  let interpolated=0,maxGrip=0;
  const badGrips=[];
  function check(frame,parcel,solid,box,carrier,subject){
    const signed=separation(parcel,box),depth=Math.max(0,-signed);
    if(depth>maxima[solid.kind].max_depth)maxima[solid.kind]={max_depth:depth,sample:frame,object:solid.owner,subject};
    if(depth<=penetrationTolerance)return;
    collisions.push({frame,kind:solid.kind,object:solid.owner,solid:solid.id,carrier,depth,
      point:box.center,subject});
  }
  for(const [i,row] of samples.entries()){
    if(!row)continue;
    for(const g of row.grips??[]){
      maxGrip=Math.max(maxGrip,g.error??0);
      if(g.error===null||g.error>.03)badGrips.push({frame:row.f,...g});
    }
    const next=samples[i+1];
    const nearby=new Map((next?.solids??[]).map(s=>[s.id,s]));
    for(const subject of ['parcel','body']){
      const shape=subject==='parcel'?row.box:row.body?.box;
      const nextShape=subject==='parcel'?next?.box:next?.body?.id===row.body?.id?next?.body?.box:null;
      if(!shape)continue;
      const radius=boundsRadius(shape);
      const objectTravel=nextShape?travel(shape,nextShape):0;
      for(const solid of row.solids){
        if(subject==='body'&&(solid.owner===row.carrier||['head','arm','palm','finger','pelvis'].includes(solid.kind)))continue;
        const other=nextShape?nearby.get(solid.id):null;
        if(!other){
          if(norm(delta(shape.center,solid.box.center))<=radius+solid.radius)
            check(row.f,shape,solid,solid.box,row.carrier,subject);
          continue;
        }
        const speed=objectTravel+(other.box===solid.box?0:travel(solid.box,other.box));
        if(norm(delta(shape.center,solid.box.center))>radius+solid.radius+speed)continue;
        check(row.f,shape,solid,solid.box,row.carrier,subject);
        const parts=Math.min(12,Math.max(1,Math.ceil(speed/.025)));
        for(let j=1;j<parts;j++){
          const u=j/parts;
          interpolated++;
          check(row.f+u,interpolate(shape,nextShape,u),solid,
            other.box===solid.box?solid.box:interpolate(solid.box,other.box,u),row.carrier??next.carrier,subject);
        }
      }
    }
  }
  const count=collisions.length, peak=Math.max(0,...collisions.map(s=>s.depth));
  return {status:count||badGrips.length?'staging_error':'accepted',
    code:count?'carry_clearance':badGrips.length?'carry_grip':null,
    tolerance:penetrationTolerance,frames:samples.filter(Boolean).length,interpolated,maxima,count,peak,
    grips:{maximum_contact_error:maxGrip,failed:badGrips.slice(0,40),failed_count:badGrips.length},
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
function* gateClearance(bundle,carrier,hit,stateAt,radius,baseHeading){
  const actions=bundle.project.staging.actions;
  const knock=actions.find(q=>q.type==='knock'&&q.actor===carrier&&Math.abs(q.end-hit.frame)<144);
  if(!knock)return;
  const crossing=actions.find(q=>q.type==='pass'&&q.actor!==carrier&&q.gate===knock.gate&&q.start>=knock.end);
  if(!crossing||crossing.start-knock.end<22)return;
  const handoff=actions.find(q=>q.type==='parcel-transfer'&&q.actor===carrier&&q.receiver===crossing.actor&&q.start>=crossing.end);
  const approach=handoff&&actions.findLast(q=>isMove(q)&&q.actor===carrier&&q.start>=crossing.end&&q.end<=handoff.start);
  const receiverFixed=handoff&&!actions.some(q=>isMove(q)&&q.actor===crossing.actor&&q.start>=crossing.end&&q.end<=handoff.start);
  const hinge=stateAt(knock.end)[knock.gate].position,rest=stateAt(knock.end)[carrier].position;
  const outward=unit([rest[0]-hinge[0],0,rest[2]-hinge[2]]);
  const departure=stateAt(crossing.start)[crossing.actor].position;
  const exitDirection=unit(delta(crossing.to,departure));
  const id=crossing.id+'-clear-'+carrier;
  if(actions.some(a=>a.id===id))return;
  const frame=bundle.fragments.find(q=>q.start<=knock.end&&knock.end<q.end);
  const link=bundle.links[crossing.id];
  for(const distancePastGate of (receiverFixed&&approach?[1.8*radius,2.4*radius,1.25*radius,0]:[0])){
    // Both endpoints of the meeting are translated together. Their relative
    // distance and the original contact/ownership choreography stay intact.
    const offset=scale(exitDirection,distancePastGate);
    const replace=distancePastGate?{
      [crossing.id]:[{...crossing,to:sum(crossing.to,offset)}],
      [approach.id]:[{...approach,to:sum(approach.to,offset)}],
    }:{};
    for(const angle of [.85,.50,1.14,0,-.55,-.9]){
      const theta=heading(outward)+angle;
      for(const distance of [2.4*radius,1.8*radius,1.4*radius,3*radius]){
        const pocket=sum(rest,scale([Math.cos(theta),0,-Math.sin(theta)],distance));
        const retreat={id,type:'move',actor:carrier,start:knock.end,end:crossing.start,to:pocket,gait:'walk'};
        const steps={[id]:{startHeading:baseHeading,endHeading:baseHeading,facing:baseHeading}};
        if(approach)steps[approach.id]={...bundle.visual.doorSteps?.[approach.id],facing:baseHeading};
        yield {replace,append:[retreat],steps,links:{[id]:{...link,fragment_id:frame?.fragment_id??link.fragment_id,macro:'carry_clearance'}}};
      }
    }
  }
}

export function* carryAlternatives(bundle, hit, stateAt, carryRadius){
  const actions=bundle.project.staging.actions,carrier=hit.carrier,f=Math.floor(hit.frame);
  if(!carrier)return;
  const walking=motionAt(actions,carrier,f);
  const a=actions.find(q=>q.start<=f&&f<q.end&&(q.actor===hit.object||q.gate===hit.object||
    bundle.visual.gateActors?.[q.id]===hit.object));
  const followingPass=a?.type==='set-gate'?actions.find(q=>q.type==='pass'&&q.gate===a.gate&&q.start>=a.end):null;
  const actorHeading=bundle.visual.actors[carrier].facing<0?Math.PI:0;
  const local=bundle.visual.doorSteps??{};
  yield* gateClearance(bundle,carrier,hit,stateAt,carryRadius,actorHeading);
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
