/** Deterministic macro expansion. No model-supplied coordinates or code. */
import {compileProject} from '../sol02/project.mjs';
import {createHash} from 'node:crypto';
import {validateSemantic} from './semantic.mjs';
import {scheduleSpeech} from './timing.mjs';
import {stumbleSample, heldAt, ballistic} from './kinematics.mjs';
const hash=x=>createHash('sha256').update(JSON.stringify(x)).digest('hex');
const assert=(ok,why)=>{if(!ok)throw new Error(why);};
const pos=(x,y=0,z=0)=>[x,y,z];
export const colors={red:0xc44945,blue:0x396b9c,green:0x557c5c,brown:0xa98158,gold:0xe8a047,grey:0x65727e};
const spec=(id,kind,position,size,extra={})=>({id,kind,position,size,...extra});
const group=(props,k)=>Object.keys(props).filter(x=>props[x]===k);
const typeFor=(props,id,k)=>assert(props[id]===k,'wrong prop capability '+id+' / '+k);
const unsupported=(f,reason,action_id=null)=>({scene:f.id,fragment_id:f.id,action_id,
  role:'action_animator',repair_type:'correct_staging',action:f.event,missing:'calibrated staging',
  reason,equivalent:'',extension:'Add a supported semantic-state mapping and tested physical primitive.'});

/** Atomic typed actions, independent of source wording. */
export function assemble(planned){
  if(planned.status!=='planned')return {status:planned.status,unsupported:planned.unsupported??[]};
  const {passport:p,roles,props}=planned, fs=p.outline.fragments;
  let semantic;
  try{semantic=validateSemantic(planned)}catch(error){
    const issues=error.issues??[error];
    return {status:'unsupported',unsupported:issues.map(issue=>{
      const {fragment_id=null,action_id=null,role='semantic_translator',
        repair_type='correct_typed_action',code='semantic_validation',message,...details}=issue;
      return {...details,scene:fragment_id,fragment_id,action_id,role,repair_type,code,
        action:'typed semantic plan',missing:'semantic validation',reason:message,
        equivalent:'',extension:'Correct only the reported typed or motion selection errors.'};
    })};
  }
  const typed=(id,ch)=>semantic.initial[id+'|'+ch];
  const locs=[...new Set(fs.map(f=>f.location))];
  const objects=[],actions=[],shots=[],links={},frames=[],visual={actors:{},props:{},locations:{},faces:{},shots:{},stumbles:[],doorUse:{},doorSteps:{}};
  const fail=(f,why,id=null)=>({status:'unsupported',unsupported:[unsupported(f,why,id)]});
  if(locs.length!==1)return fail(fs[0],'Multiple locations not calibrated');
  const loc=locs[0],env=roles['environment.'+loc];
  visual.locations[loc]={...env,light:roles['light.'+loc]};
  const actorIds=p.outline.entities.filter(e=>e.kind==='actor').map(e=>e.id);
  const door=group(props,'door')[0],car=group(props,'car')[0],watch=group(props,'watch')[0],
    parcel=group(props,'parcel')[0],curb=group(props,'curb')[0];
  if(Object.keys(props).length!==new Set(Object.values(props)).size)return fail(fs[0],'Multiple instances of one constructor not yet spatially calibrated');
  const firstSteps=roles['action.'+fs[0].id].steps;
  const lead=firstSteps[0]?.actor;
  const recipient=actorIds.find(x=>x!==lead);
  const compact=env.spacing==='compact';
  const carX=car&&curb?5.7:compact?2.8:3.4, doorX=-3.4, curbX=2.19, receiverX=5.1;
  if(!lead||!actorIds.includes(lead))return fail(fs[0],'No lead actor');
  if((car||door)&&env.kind!=='yard'||!door&&!car&&(parcel||curb)&&env.kind!=='street')return fail(fs[0],'Incompatible calibrated environment');
  if(actorIds.length>(parcel?2:1)||actorIds.length<1)return fail(fs[0],'Unsupported actor layout');
  visual.lead=lead;
  const gate=car?car+'-door':null, seat=car?car+'-seat':null;
  const at=new Map();
  for(const id of actorIds){
    const zone=typed(id,'zone');
    const facing=door?(zone==='inside'?1:-1):id===recipient?-1:1;
    const start=zone==='inside'&&door?pos(doorX-.53,0,-1):
      zone==='near_gate'&&door?pos(doorX+.70,0,-1):
      zone==='near_recipient'?pos(receiverX):
      id===recipient&&zone==='outside'&&door?pos(doorX+4.0,0,-1):
      zone==='outside'&&door?pos(doorX+2.7,0,-1):pos(-.65);
    if(!['inside','outside','near_gate','near_recipient'].includes(zone)||typed(id,'posture')!=='standing')return fail(fs[0],'Unsupported initial placement or posture for '+id);
    at.set(id,start);
    objects.push(spec(id,'actor',start,[.6,1.8,.5],{initialPose:'stand',facing}));
    visual.actors[id]={...roles['character.'+id],facing,watch:watch&&typed(watch,'wearer')===id?typed(watch,'clock'):null};
  }
  objects.push(spec(loc,'prop',pos(0,-.10,0),[20,.2,9]));
  if(door)objects.push(spec(door,'gate',pos(doorX,1,-1),[.11,2,.95],{initialOpenness:typed(door,'openness')}));
  if(car){
    objects.push(spec(car,'assembly',pos(carX),[4,1.8,1.8],{initialPower:typed(car,'power')}));
    objects.push(spec(gate,'gate',pos(carX,.8,-.95),[1,1.2,.1],{initialOpenness:typed(car,'openness')}));
    objects.push(spec(seat,'seat',pos(.15,0,-.45),[.5,.8,.5],{assembly:car,gate}));
  }
  if(watch)objects.push(spec(watch,'wearable',pos(0,.02,0),[.06,.04,.01],{actor:typed(watch,'wearer'),socket:'wrist'}));
  if(parcel){
    const holder=typed(parcel,'holder');
    if(typed(parcel,'grip')!=='held'||!at.has(holder))return fail(fs[0],'Unsupported initial parcel state');
    const center=at.get(holder).map((x,i)=>x+[visual.actors[holder].facing*.43,1.22,0][i]);
    objects.push(spec(parcel,'prop',center,[.30,.28,.40],{initialHolder:holder}));
  }
  if(curb)objects.push(spec(curb,'prop',pos(curbX+.13,.055,0),[.26,.11,.48]));
  for(const [id,kind] of Object.entries(props))visual.props[id]={...roles['prop.'+kind],kind};
  const add=(fid,type,start,end,fields,macro,atom)=>{
    assert(end>start,'empty motion');
    const id='a-'+fid+'-'+actions.length;
    actions.push({id,type,start,end,...fields});links[id]={fragment_id:fid,macro,action_id:atom};return id;
  };
  const min={open:36,exit:44,enter:44,approach_gate:52,close:32,watch:52,approach_car:96,board:60,start_fail:56,react:40,
    carry_run:56,trip:52,release:7,catch:8,recover:32,approach_recipient:132,transfer:42,stand:24,knock:32,run_toward:56,look_prop:40,approach_holder:96,clear_threshold:44,withdraw_gate:56};
  let cursor=0;
  let ownership=parcel?typed(parcel,'holder'):null,houseOpen=door&&typed(door,'openness')==='open',carOpen=car&&typed(car,'openness')==='open',boarded=false,failed=false,flight=false,trip=false;
  for(const t of p.timeline){
    if(t.kind==='cta')continue;
    const f=fs.find(x=>x.id===t.fragment_id),row=p.fragments[f.id],choices=roles['action.'+f.id].steps;
    if(choices.some(x=>x.actor!==lead&&(!door||!['open','close','exit','stand','approach_holder'].includes(x.motion))))
      return fail(f,'Unsupported secondary actor motion');
    let actionId=null;
    try{
      const innerClosures=new Set();
      let actorZone=semantic.snapshots[f.id].before[lead+'|zone'];
      for(const choice of choices){
        if(choice.motion==='close'&&choice.target===door&&actorZone==='inside')innerClosures.add(choice.action_id);
        if(choice.motion==='enter')actorZone='inside';
        if(choice.motion==='exit')actorZone='outside';
      }
      const closingFromInside=c=>innerClosures.has(c.action_id);
      const atomFor=c=>semantic.atoms[f.id].find(a=>a.action_id===c.action_id);
      const duration=c=>closingFromInside(c)?132:c.motion==='knock'?Math.max(min.knock,((atomFor(c).repeat_count??3)-3)*14+min.knock):min[c.motion];
      const start=cursor,needed=choices.reduce((n,x)=>n+duration(x),0);
      const starts=new Map(at);
      // A free flight is physical time, not padded to a preliminary speech-free slot.
      const end=start+Math.max(needed,choices.every(x=>x.motion==='release')&&row.dialogue.lines.length===0?needed:Math.ceil(t.seconds*24),row.dialogue.lines.length);
      const surplus=end-start-needed;
      for(let i=0;i<choices.length;i++){
        const c=choices[i],a=cursor,b=a+duration(c)+(i===choices.length-1?surplus:0);
        actionId=c.action_id;
        const emit=(type,x,y,fields)=>add(f.id,type,x,y,fields,c.motion,c.action_id);
        const move=(x,y,to,gait='walk',gateId=null)=>{
          const id=emit(gateId?'pass':'move',x,y,{actor:c.actor,to,gait,...(gateId?{gate:gateId}:{})});
          at.set(c.actor,to);return id;
        };
        switch(c.motion){
          case 'open': {
            assert(c.target===door||c.target===car,'invalid gate');
            const g=c.target===door?door:gate;
            const id=emit('set-gate',a,b,{gate:g,to:'open'});if(c.actor!==lead)(visual.gateActors??={})[id]=c.actor;if(g===door)houseOpen=true;else carOpen=true;break;}
          case 'exit':typeFor(props,c.target,'door');assert(houseOpen,'closed door');
            move(a,b,c.actor===lead?pos(doorX+.70,0,-1):pos(doorX+.60,0,-1.34),'walk',door);break;
          case 'enter':typeFor(props,c.target,'door');assert(houseOpen,'closed door');move(a,b,pos(doorX-.53,0,-1),'walk',door);break;
          case 'approach_gate':typeFor(props,c.target,'door');move(a,b,pos(doorX+(parcel?.66:.70),0,parcel?-.82:-1));break;
          case 'knock':{
            typeFor(props,c.target,'door');
            const id=emit('knock',a,b,{actor:c.actor,gate:door});
            if(atomFor(c).repeat_count!=null)(visual.actionProperties??={})[id]={repeat_count:atomFor(c).repeat_count};
            break;}
          case 'close':{
            assert(c.target===door||c.target===car,'invalid gate');
            const g=c.target===door?door:gate;
            if(closingFromInside(c)){
              // Reach the outer end of an outward-swung panel from its inner face.
              // Step into the already open aperture, then draw the panel while stepping back.
              const inside=at.get(lead),reachAt=a+60;
              const approach=move(a,reachAt,pos(doorX+.30,0,-1.13),'walk',g);
              visual.doorSteps[approach]={endHeading:0};
              const gateId=emit('set-gate',reachAt,b,{gate:g,to:'closed'});
              visual.doorUse[gateId]={side:'inside',step_back:true};
              const retreat=move(reachAt,b,inside);
              visual.doorSteps[retreat]={startHeading:0,endHeading:0,facing:0};
            }else emit('set-gate',a,b,{gate:g,to:'closed'});
            if(g===door)houseOpen=false;else carOpen=false;break;}
          case 'watch':{
            typeFor(props,c.target,'watch');
            const id=emit('pose',a,b,{actor:c.actor,to:'look-at-wrist'});
            if(atomFor(c).clock_value!=null)(visual.actionProperties??={})[id]={clock_value:atomFor(c).clock_value};
            break;}
          case 'withdraw_gate':{
            typeFor(props,c.target,'door');
            const away=move(a,b,pos(doorX+1.85,0,-1));
            const facing=visual.actors[c.actor].facing===-1?Math.PI:0;
            visual.doorSteps[away]={startHeading:facing,endHeading:facing,facing};break;}
          case 'clear_threshold':typeFor(props,c.target,'door');
            move(a,b,pos(doorX+1.6,0,-1));break;
          case 'run_toward':typeFor(props,c.target,'car');move(a,b,pos(.65),'run');break;
          case 'look_prop':typeFor(props,c.target,'parcel');assert(ownership===c.actor,'prop is not held');
            emit('pose',a,b,{actor:c.actor,to:'look-at-parcel'});break;
          case 'approach_holder':{
            assert(c.actor===recipient&&c.receiver===lead&&ownership===lead,'Expected approach to the current holder');
            const to=at.get(lead);
            move(a,b,pos(to[0]+.86,0,to[2]));break;}
          case 'approach_car':typeFor(props,c.target,'car');
            if(curb&&at.get(c.actor)[0]<curbX){
              // Clear the obstacle laterally before continuing toward the car.
              const cut=a+Math.floor((b-a)*.35);
              move(a,cut,pos(at.get(c.actor)[0],0,-1.2),'walk');
              move(cut,b,pos(carX+.15,0,-1.2),'run');
            }else move(a,b,pos(carX+.15,0,-1.2),'run');
            break;
          case 'board':typeFor(props,c.target,'car');assert(carOpen,'board closed gate');
            emit('board',a,b,{actor:lead,seat});at.set(lead,pos(carX+.15,0,-.45));boarded=true;break;
          case 'start_fail':typeFor(props,c.target,'car');assert(boarded,'not seated');
            emit('attempt-start',a,b,{assembly:car,driver:lead,outcome:'off'});failed=true;break;
          case 'react':assert(failed,'reaction before failure');emit('pose',a,b,{actor:lead,to:'seated-gesture'});break;
          case 'carry_run':typeFor(props,c.target,'parcel');assert(ownership===lead,'not held');move(a,b,pos(.65),'run');break;
          case 'trip':typeFor(props,c.target,'curb');
            move(a,a+Math.floor((b-a)*.68),pos(curbX-.3235),'run');
            emit('pose',a+Math.floor((b-a)*.68),b,{actor:lead,to:'stumble'});trip=true;break;
          case 'release':typeFor(props,c.target,'parcel');assert(trip&&ownership===lead,'release without trip');
            emit('pose',a,b,{actor:lead,to:'reach'});
            emit('parcel-release',a,b,{actor:lead,prop:parcel,to:pos(at.get(lead)[0]+.58,1.32,0)});
            ownership=null;flight=true;break;
          case 'catch':typeFor(props,c.target,'parcel');assert(flight,'not airborne');
            emit('parcel-catch',a,b,{actor:lead,prop:parcel});ownership=lead;flight=false;break;
          case 'stand':emit('pose',a,b,{actor:c.actor,to:'stand'});break;
          case 'recover':emit('pose',a,b,{actor:lead,to:'stand'});trip=false;break;
          case 'approach_recipient':assert(c.receiver===recipient,'wrong receiver');
            if(door){
              const receiverPosition=at.get(recipient);
              move(a,b,pos(receiverPosition[0]+.86,0,receiverPosition[2]));break;
            }
            // A lateral bypass avoids crossing the curb after the stumble.
            {const q=Math.floor((b-a)/4);move(a,a+q,pos(at.get(lead)[0],0,-.9));
            move(a+q,b-q,pos(receiverX-.86,0,-.9));move(b-q,b,pos(receiverX-.86));}break;
          case 'transfer':typeFor(props,c.target,'parcel');assert(c.receiver===recipient&&ownership===lead,'invalid transfer');
            emit('parcel-transfer',a,b,{actor:lead,prop:parcel,receiver:recipient});ownership=recipient;break;
          default:throw new Error('Unsupported motion');
        }
        cursor=b;
      }
      const cam=roles['camera.'+f.id];
      const subject=cam.subject;
      const offset=pos(cam.angle==='front'?3.4:cam.angle==='three_quarter'?1.9:.7,2.4,-3.9);
      const target=starts.get(subject)??starts.get(lead);
      const mount=cam.movement==='follow'?{kind:'follow',actor:starts.has(subject)?subject:lead,offset}:
        {kind:'fixed',position:target.map((x,i)=>x+offset[i])};
      shots.push({id:'shot-'+f.id,start,end,subject,focus:starts.has(subject)?'face':'center',fov:cam.scale==='wide'?64:cam.scale==='close'?38:50,mount});
      visual.shots['shot-'+f.id]=cam;visual.faces[f.id]=roles['face.'+f.id];frames.push({fragment_id:f.id,start,end});
      links['shot-'+f.id]={fragment_id:f.id};
    }catch(error){return fail(f,error.message,actionId)}
  }
  // Cross-fragment motion family: the exact ballistic path is derived from the
  // same body profile as the rendered held pose. No fixture wording/IDs.
  for(const release of actions.filter(x=>x.type==='parcel-release')){
    const prior=actions.findLast(x=>x.actor===release.actor&&x.type==='pose'&&x.to==='stumble'&&x.end<=release.start);
    const caught=actions.find(x=>x.actor===release.actor&&x.type==='parcel-catch'&&x.start===release.end);
    const recovered=actions.find(x=>x.actor===release.actor&&x.type==='pose'&&x.to==='stand'&&caught&&x.start===caught.end);
    if(!prior||!caught||!recovered)return fail(fs.find(x=>x.id===links[release.id].fragment_id),'Unpaired stumble/release/catch sequence');
    const move=actions.findLast(x=>x.actor===release.actor&&x.type==='move'&&x.end===prior.start);
    if(!move)return fail(fs[0],'Missing obstacle approach');
    const profile={actor:release.actor,prop:release.prop,start:prior.start,shotStart:Math.max(move.start,move.end-18),launch:release.start,impact:caught.start,
      settle:caught.end,end:recovered.end,anchor:move.to,heading:visual.actors[release.actor].facing===-1?Math.PI:0};
    const launch=heldAt(profile.anchor,profile.heading,stumbleSample(profile.launch,profile));
    const previous=heldAt(profile.anchor,profile.heading,stumbleSample(profile.launch-1,profile));
    release.launch_position=launch;release.launch_velocity=launch.map((v,i)=>(v-previous[i])*24);
    release.to=ballistic(launch,release.launch_velocity,(release.end-release.start)/24);
    caught.settle_to=heldAt(profile.anchor,profile.heading,stumbleSample(caught.end,profile));
    visual.stumbles.push(profile);
  }
  for(const a of actions.filter(x=>x.type==='pose'&&x.to==='stumble')){
    if(visual.stumbles.some(x=>x.start===a.start))continue;
    const recover=actions.find(x=>x.actor===a.actor&&x.type==='pose'&&x.to==='stand'&&x.start===a.end);
    const move=actions.findLast(x=>x.actor===a.actor&&x.type==='move'&&x.end===a.start);
    if(!recover||!move)return fail(fs[0],'Unpaired stumble/recovery');
    const launch=a.start+Math.max(1,Math.floor((a.end-a.start)*.5));
    const impact=Math.max(launch+1,a.end-1);
    visual.stumbles.push({actor:a.actor,prop:null,start:a.start,shotStart:Math.max(move.start,move.end-18),
      launch,impact,settle:a.end,end:recover.end,anchor:move.to,heading:0,unladen:true});
  }
  // The SOL-02 clock is half-open; show a genuine post-action hold. Never
  // pretend the exclusive terminal boundary itself was a rendered frame.
  const fps=24,finalHold=12;
  const schedule=scheduleSpeech({passport:p,estimates:planned.preliminary_timing,fragments:frames,actions,
    protectedIntervals:visual.stumbles.map(x=>({kind:'stumble_release_catch_recovery',start:x.start,end:x.end})),
    visualFrames:cursor+finalHold,fps});
  if(schedule.status!=='ready')return schedule;
  cursor=schedule.frames;
  shots.at(-1).end=cursor;frames.at(-1).end=cursor;
  Object.assign(links,schedule.links);
  const project={version:1,id:'sol08-'+planned.source_digest.slice(0,20),fps,frames:cursor,viewport:{width:720,height:1280},world:{objects},
    staging:{actions},camera:{shots},dialogue:schedule.dialogue,sound:{assets:[],cues:[]}};
  let checkedFragment=fs.at(-1);
  try{
    const compiled=compileProject(project);
    for(const f of frames){
      checkedFragment=fs.find(x=>x.id===f.fragment_id);
      const expected=semantic.snapshots[f.fragment_id].after;
      const actual=f.end===cursor?compiled.terminalState():compiled.frameAt(f.end).objects;
      // Only the explicit approach-holder primitive establishes a reciprocal
      // near-recipient state. It must prove real separation in both axes.
      // All inherited primitives keep their accepted zone validation.
      const reciprocal=actions.some(a=>a.end<=f.end&&links[a.id]?.macro==='approach_holder');
      for(const atom of semantic.atoms[f.fragment_id])assert(Object.values(links).some(x=>x.action_id===atom.action_id),'Uncompiled atom '+atom.action_id);
      // At a shared boundary the next interval can already have started. The
      // previous atom's terminal sample is checked via its action boundary.
      for(const [k,value] of Object.entries(expected)){
        const [id,ch]=k.split('|'),o=actual[id],kind=props[id];
        if(!o)continue;
        if(ch==='holder'||ch==='grip'){
          const lastAction=actions.findLast(a=>a.prop===id&&a.end<=f.end);
          const ended=lastAction?compiled.actionBoundary(lastAction.id).target[id]:compiled.frameAt(0).objects[id];
          assert((ended[ch]??'none')===value,'Physical parcel state contradiction '+k);
        }
        if(ch==='openness'){
          const oid=kind==='car'?gate:id;
          const lastAction=actions.findLast(a=>a.type==='set-gate'&&a.gate===oid&&a.end<=f.end);
          const ended=lastAction?compiled.actionBoundary(lastAction.id).target[oid]:actual[oid];
          assert(ended.openness===value,'Physical gate state contradiction '+k);
        }
        if(ch==='power'){
          const lastAction=actions.findLast(a=>a.assembly===id&&a.end<=f.end);
          const ended=lastAction?compiled.actionBoundary(lastAction.id).target[id]:compiled.frameAt(0).objects[id];
          assert(ended.power===value,'Physical power state contradiction '+k);
        }
        if(ch==='posture')assert(Boolean(o.seat)===(value==='seated'),'Physical posture contradiction '+k);
        if(ch==='zone'){
          const x=o.position[0],z=o.position[2];
          const ok=value==='inside'?door&&x<doorX:
            value==='outside'?(!door||x>=doorX):
            value==='near_gate'?door&&Math.abs(x-doorX)<=1&&Math.abs(z+1)<=.5:
            value==='near_vehicle'?car&&Math.abs(x-carX)<=.7&&Math.abs(z+1.2)<=.5:
            value==='in_vehicle'?Boolean(o.seat):
            value==='near_recipient'?recipient&&(reciprocal?
              Math.hypot(x-actual[id===recipient?lead:recipient].position[0],z-actual[id===recipient?lead:recipient].position[2])<=1.0:
              Math.abs(x-(door?actual[recipient].position[0]:receiverX))<=1.0):false;
          assert(ok,'Physical zone contradiction '+k);
        }
      }
    }
  }catch(error){return fail(checkedFragment,error.message)}
  return {status:'assembled',project,visual,timing:schedule.timing,links,fragments:frames,semantic,source_digest:planned.source_digest,
    motion_hash:hash({world:project.world,staging:project.staging,dialogue:project.dialogue}),
    unsupported:[],manual_interventions:[]};
}

