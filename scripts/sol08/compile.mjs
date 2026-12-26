/** Deterministic macro expansion. No model-supplied coordinates or code. */
import {compileProject} from '../sol02/project.mjs';
import {createHash} from 'node:crypto';
const hash=x=>createHash('sha256').update(JSON.stringify(x)).digest('hex');
const assert=(ok,why)=>{if(!ok)throw new Error(why);};
const pos=(x,y=0,z=0)=>[x,y,z];
export const colors={red:0xc44945,blue:0x396b9c,green:0x557c5c,brown:0xa98158,gold:0xe8a047,grey:0x65727e};
const spec=(id,kind,position,size,extra={})=>({id,kind,position,size,...extra});
const group=(props,k)=>Object.keys(props).filter(x=>props[x]===k);
const required=[
  [/открывает дверь и выходит/i,['open','exit']],
  [/закрывает дверь и смотрит на часы/i,['close','watch']],
  [/бежит к машине.*садится/i,['approach_car','open','board','close']],
  [/стартер.*не запускается/i,['start_fail']],
  [/опускает плечи.*ладонь/i,['react']],
  [/прижимает посылку и стартует/i,['carry_run']],
  [/задевает носком бордюр/i,['trip']],
  [/посылка вылетает из рук/i,['release']],
  [/ловит коробку обеими руками/i,['catch','recover']],
  [/подходит к получателю и передаёт/i,['approach_recipient','transfer']],
];
const matchState=(value,pattern)=>pattern.test(value);
const typeFor=(props,id,k)=>assert(props[id]===k,'wrong prop capability '+id+' / '+k);
const unsupported=(f,reason)=>({scene:f.id,action:f.event,missing:'calibrated staging',
  reason,equivalent:'',extension:'Add a supported semantic-state mapping and tested physical primitive.'});

/** The supported semantic vocabulary is deliberately narrow; unknown wording is
 * not automatically accepted as physically equivalent. No story/project name branches. */
export function assemble(planned){
  if(planned.status!=='planned')return {status:planned.status,unsupported:planned.unsupported??[]};
  const {passport:p,roles,props}=planned, fs=p.outline.fragments;
  const locs=[...new Set(fs.map(f=>f.location))];
  const objects=[],actions=[],shots=[],speech=[],links={},frames=[],visual={actors:{},props:{},locations:{},faces:{},shots:{}};
  const speakerMap=new Map(), locations=new Map();
  const fail=(f,why)=>({status:'unsupported',unsupported:[unsupported(f,why)]});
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
  const carX=compact?2.8:3.4, doorX=-3.4, curbX=2.19, receiverX=5.1;
  if(!lead||!actorIds.includes(lead))return fail(fs[0],'No lead actor');
  if((car||door)&&env.kind!=='yard'||(parcel||curb)&&env.kind!=='street')return fail(fs[0],'Incompatible calibrated environment');
  if(actorIds.length>(parcel?2:1)||actorIds.length<1)return fail(fs[0],'Unsupported actor layout');
  if(parcel&&(!recipient||!curb))return fail(fs[0],'Parcel interaction needs receiver and obstacle');
  const gate=car?car+'-door':null, seat=car?car+'-seat':null;
  const at=new Map();
  const initial=Object.fromEntries(fs[0].before.map(x=>[x.object_id,x.value]));
  const expectedInitial=door?{[lead]:'в доме',[door]:'закрыта',[watch]:'09:00',[car]:'припаркован, двигатель выключен'}:
    parcel?{[lead]:'стоит',[parcel]:'в руках курьера',[curb]:'неподвижен',[recipient]:'у двери'}:{};
  if(Object.keys(initial).length!==Object.keys(expectedInitial).length||
     Object.entries(initial).some(([id,value])=>expectedInitial[id]!==value))return fail(fs[0],'Unmapped initial semantic states');
  for(const id of actorIds){
    const facing=id===recipient?-1:1;
    const start=id===recipient?pos(receiverX):door?pos(doorX-.53,0,-1):pos(-.65);
    at.set(id,start);
    objects.push(spec(id,'actor',start,[.6,1.8,.5],{initialPose:'stand',facing}));
    visual.actors[id]={...roles['character.'+id],facing,watch:id===lead&&watch?'09:00':null};
  }
  objects.push(spec(loc,'prop',pos(0,-.10,0),[20,.2,9]));
  if(door){objects.push(spec(door,'gate',pos(doorX,1,-1),[.11,2,.95],{initialOpenness:'closed'}));}
  if(car){
    objects.push(spec(car,'assembly',pos(carX),[4,1.8,1.8],{initialPower:'off'}));
    objects.push(spec(gate,'gate',pos(carX,.8,-.95),[1,1.2,.1],{initialOpenness:'closed'}));
    objects.push(spec(seat,'seat',pos(.15,0,-.45),[.5,.8,.5],{assembly:car,gate}));
  }
  if(watch)objects.push(spec(watch,'wearable',pos(0,.02,0),[.06,.04,.01],{actor:lead,socket:'wrist'}));
  if(parcel)objects.push(spec(parcel,'prop',pos(-.22,1.22,0),[.30,.28,.40],{initialHolder:lead}));
  if(curb)objects.push(spec(curb,'prop',pos(curbX+.13,.055,0),[.26,.11,.48]));
  for(const [id,kind] of Object.entries(props))visual.props[id]={...roles['prop.'+kind],kind};
  const add=(fid,type,start,end,fields,macro)=>{
    assert(end>start,'empty motion');
    const id='a-'+fid+'-'+actions.length;
    actions.push({id,type,start,end,...fields});links[id]={fragment_id:fid,macro};return id;
  };
  const min={open:32,exit:38,close:24,watch:35,approach_car:72,board:31,start_fail:50,react:40,
    carry_run:45,trip:42,release:24,catch:18,recover:25,approach_recipient:65,transfer:34};
  let cursor=0;
  let ownership=parcel?lead:null,houseOpen=false,carOpen=false,boarded=false,failed=false,flight=false,trip=false,delivery=false;
  for(const t of p.timeline){
    if(t.kind==='cta'){
      const last=shots.at(-1),end=cursor+Math.max(1,Math.ceil(t.seconds*24));
      if(!last)return fail(fs[0],'CTA cannot precede first scene');
      shots.push({...last,id:'shot-cta',start:cursor,end});
      if(!speakerMap.has('narrator'))speakerMap.set('narrator',{id:'voice-narrator',kind:'narrator',voice:'unvoiced'});
      speech.push({id:'line-cta',speaker:'voice-narrator',text:t.text,start:cursor,end});links['line-cta']={fragment_id:'cta'};
      cursor=end;continue;
    }
    const f=fs.find(x=>x.id===t.fragment_id),row=p.fragments[f.id],choices=roles['action.'+f.id].steps;
    const expected=required.find(([pattern])=>pattern.test(row.event.action))?.[1];
    if(!expected||JSON.stringify(choices.map(x=>x.motion))!==JSON.stringify(expected))
      return fail(f,'Action is outside validated semantic motion vocabulary or required macro omitted');
    if(choices.some(x=>x.actor!==lead))return fail(f,'Unexpected motion actor');
    try{
      const start=cursor,needed=choices.reduce((n,x)=>n+min[x.motion],0);
      const starts=new Map(at);
      const end=start+Math.max(needed,Math.ceil(t.seconds*24),row.dialogue.lines.length);
      const surplus=end-start-needed;
      for(let i=0;i<choices.length;i++){
        const c=choices[i],a=cursor,b=a+min[c.motion]+(i===choices.length-1?surplus:0);
        const emit=(type,x,y,fields)=>add(f.id,type,x,y,fields,c.motion);
        const move=(x,y,to,gait='walk',gateId=null)=>{
          emit(gateId?'pass':'move',x,y,{actor:lead,to,gait,...(gateId?{gate:gateId}:{})});at.set(lead,to);
        };
        switch(c.motion){
          case 'open': {
            assert(c.target===door||c.target===car,'invalid gate');
            const g=c.target===door?door:gate;
            emit('set-gate',a,b,{gate:g,to:'open'});if(g===door)houseOpen=true;else carOpen=true;break;}
          case 'exit':typeFor(props,c.target,'door');assert(houseOpen,'closed door');
            move(a,b,pos(doorX+.60,0,-1),'walk',door);break;
          case 'close':{
            assert(c.target===door||c.target===car,'invalid gate');
            const g=c.target===door?door:gate;emit('set-gate',a,b,{gate:g,to:'closed'});
            if(g===door)houseOpen=false;else carOpen=false;break;}
          case 'watch':typeFor(props,c.target,'watch');emit('pose',a,b,{actor:lead,to:'look-at-wrist'});break;
          case 'approach_car':typeFor(props,c.target,'car');move(a,b,pos(carX+.15,0,-1.2),'run');break;
          case 'board':typeFor(props,c.target,'car');assert(carOpen,'board closed gate');
            emit('board',a,b,{actor:lead,seat});at.set(lead,pos(carX+.15,0,-.45));boarded=true;break;
          case 'start_fail':typeFor(props,c.target,'car');assert(boarded,'not seated');
            emit('attempt-start',a,b,{assembly:car,driver:lead,outcome:'off'});failed=true;break;
          case 'react':assert(failed,'reaction before failure');emit('pose',a,b,{actor:lead,to:'seated-gesture'});break;
          case 'carry_run':typeFor(props,c.target,'parcel');assert(ownership===lead,'not held');move(a,b,pos(.65),'run');break;
          case 'trip':typeFor(props,c.target,'curb');
            move(a,a+Math.floor((b-a)*.64),pos(curbX-.3235),'run');
            emit('pose',a+Math.floor((b-a)*.64),b,{actor:lead,to:'stumble'});trip=true;break;
          case 'release':typeFor(props,c.target,'parcel');assert(trip&&ownership===lead,'release without trip');
            emit('pose',a,b,{actor:lead,to:'reach'});
            emit('parcel-release',b-12,b,{actor:lead,prop:parcel,to:pos(at.get(lead)[0]+.58,1.32,0)});
            ownership=null;flight=true;break;
          case 'catch':typeFor(props,c.target,'parcel');assert(flight,'not airborne');
            emit('parcel-catch',a,a+Math.min(12,b-a),{actor:lead,prop:parcel});ownership=lead;flight=false;break;
          case 'recover':emit('pose',a,b,{actor:lead,to:'stand'});trip=false;break;
          case 'approach_recipient':assert(c.receiver===recipient,'wrong receiver');
            // A lateral bypass avoids crossing the curb after the stumble.
            {const q=Math.floor((b-a)/4);move(a,a+q,pos(at.get(lead)[0],0,-.9));
            move(a+q,b-q,pos(receiverX-.86,0,-.9));move(b-q,b,pos(receiverX-.86));}break;
          case 'transfer':typeFor(props,c.target,'parcel');assert(c.receiver===recipient&&ownership===lead,'invalid transfer');
            emit('parcel-transfer',a,b,{actor:lead,prop:parcel,receiver:recipient});ownership=recipient;delivery=true;break;
          default:throw new Error('Unsupported motion');
        }
        cursor=b;
      }
      // Semantic end-state checks are intentionally limited to the calibrated vocabulary.
      for(const {object_id:id,value} of f.after){
        let ok=false;
        if(id===door)ok=value===(houseOpen?'открыта':'закрыта');
        else if(id===car)ok=failed?value==='двигатель не запустился':boarded?value==='дверца закрыта, двигатель выключен':value==='припаркован, двигатель выключен';
        else if(id===watch)ok=value==='09:00';
        else if(id===parcel)ok=value===(flight?'в воздухе':ownership===recipient?'в руках получателя':'в руках курьера');
        else if(id===curb)ok=value==='неподвижен';
        else if(id===recipient)ok=value===(delivery?'держит посылку':'у двери');
        else if(id===lead){
          const last=choices.at(-1).motion;
          const values={exit:'во дворе',watch:'увидел время',close:'за рулём',start_fail:'понимает неудачу',react:'расстроен',
            carry_run:'бежит',trip:'спотыкается',release:'тянется',recover:'удерживает равновесие',transfer:'у двери'};
          ok=value===values[last];
        }
        assert(ok,'Unmapped or contradicted semantic end state '+id+': '+value);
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
      const lines=row.dialogue.lines;
      for(const [i,l] of lines.entries()){
        if(!speakerMap.has(l.speaker))speakerMap.set(l.speaker,{id:'voice-'+l.speaker,kind:l.speaker==='narrator'?'narrator':'actor',
          ...(l.speaker==='narrator'?{}:{actor:l.speaker}),voice:'unvoiced'});
        const ls=start+Math.floor((end-start)*i/lines.length),le=start+Math.floor((end-start)*(i+1)/lines.length);
        speech.push({id:l.id,speaker:'voice-'+l.speaker,text:l.text,start:ls,end:le});links[l.id]={fragment_id:f.id};
      }
    }catch(error){return fail(f,error.message)}
  }
  const project={version:1,id:'sol08-'+planned.source_digest.slice(0,20),fps:24,frames:cursor,viewport:{width:720,height:1280},world:{objects},
    staging:{actions},camera:{shots},dialogue:{speakers:[...speakerMap.values()],speech},sound:{assets:[],cues:[]}};
  try{compileProject(project)}catch(error){return fail(fs.at(-1),error.message)}
  return {status:'assembled',project,visual,links,fragments:frames,source_digest:planned.source_digest,
    motion_hash:hash({world:project.world,staging:project.staging,dialogue:project.dialogue}),
    unsupported:[],manual_interventions:[]};
}
