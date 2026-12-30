/** Acknowledged contacts and state edges on the actual rendered frame clock. */
import assert from 'node:assert/strict';
import {readFile,writeFile} from 'node:fs/promises';
import {confirmedFootFall} from '../sol03/checks.mjs';

export function observe(bundle,trace){
  const {fps,frames,staging:{actions},world:{objects}}=bundle.project;
  assert.equal(trace.length,frames);
  const props=new Map(objects.map(o=>[o.id,o]));
  const lead=bundle.visual.lead;
  const door=objects.find(o=>bundle.visual.props[o.id]?.kind==='door');
  const car=objects.find(o=>bundle.visual.props[o.id]?.kind==='car');
  const events=[];
  function add(a,t,kind,actor,object,position,detail={}){
    const link=bundle.links[a.id];
    events.push({id:`${link.action_id}:${kind}:${t.f}:${events.length}`,kind,frame:t.f,
      position,fragment_id:link.fragment_id,action_id:link.action_id,actor_id:actor??null,
      object_id:object??null,contact_id:`${a.id}-${kind}-${t.f}`,...detail});
  }
  for(const [id] of Object.entries(bundle.visual.actors)){
    const gaitAt=f=>actions.find(a=>a.actor===id&&['move','pass','board'].includes(a.type)&&a.start<=f&&f<a.end);
    const samples=trace.map(t=>({feet:t.physical.find(p=>p.id===id).feet,gait:gaitAt(t.f)?.gait}));
    for(let f=1;f<frames;f++)for(let foot=0;foot<2;foot++){
      const contact=confirmedFootFall(samples,f,foot),a=gaitAt(f)??gaitAt(f-1);
      if(!contact||!a)continue;
      const x=contact.location[0];
      const surface=contact.surface==='car-floor'?contact.surface:door&&x<door.position[0]?'interior':contact.surface;
      add(a,trace[f],'footstep',id,null,contact.location,{surface,foot:contact.foot,gait:a.gait});
    }
  }
  for(const a of actions){
    const window=trace.slice(a.start,a.end);
    const atom=bundle.semantic.atoms[bundle.links[a.id]?.fragment_id]?.find(x=>x.action_id===bundle.links[a.id]?.action_id);
    const actor=a.actor??a.driver??bundle.visual.gateActors?.[a.id]??atom?.actor_id??lead;
    const touch=(t,kind)=>t.physical.find(p=>p.id===actor)?.contacts.find(c=>c?.kind===kind&&c.weight>.95&&c.distance<=.03);
    const firstContact=kind=>window.find(t=>touch(t,kind));
    if(a.type==='set-gate'){
      const object=props.get(a.gate),vehicle=object.id===car?.id+'-door';
      const asset=vehicle?'car':'house';
      const handle=firstContact('handle');
      assert.ok(handle,`Unconfirmed handle ${a.id}`);
      add(a,handle,asset==='car'&&a.to==='closed'?'car-handle-pull':asset+'-latch',actor,a.gate,object.position);
      const idx=window.findIndex((t,i)=>i>0&&Math.abs(t.audioGates[a.gate].angle-window[i-1].audioGates[a.gate].angle)>1e-4);
      if(a.to==='open'&&idx>=0)add(a,window[idx],asset+'-door-open',actor,a.gate,object.position);
      if(a.to==='closed'){
        const close=window.find(t=>t.f>a.start&&Math.abs(t.audioGates[a.gate].angle)<1e-5);
        assert.ok(close,`No closed gate sample ${a.id}`);
        add(a,close,asset+'-door-close',actor,a.gate,object.position);
      }
    }else if(a.type==='board'){
      const seat=window.find(t=>t.physical.find(p=>p.id===actor)?.boarding);
      assert.ok(seat,'No sampled seat support');
      add(a,seat,'seat-contact',actor,a.seat,seat.physical.find(p=>p.id===actor).hips);
    }else if(a.type==='attempt-start'){
      assert.equal(a.outcome,'off','No running-engine sound is in this catalog');
      const key=firstContact('ignition');
      assert.ok(key,'No measured ignition contact');
      const stop=window.find(t=>t.f>key.f&&t.physical.find(p=>p.id===actor).contacts.find(c=>c?.kind==='ignition')?.weight<.65)??window.at(-1);
      const position=props.get(a.assembly).position;
      add(a,key,'key-turn',actor,a.assembly,position);
      add(a,key,'starter',actor,a.assembly,position,{endFrame:stop.f});
      add(a,stop,'starter-decay',actor,a.assembly,position);
    }else if(a.type==='knock'){
      let contacts=0,previous=false;
      for(const t of window){
        const hit=Boolean(touch(t,'knuckle'));
        if(hit&&!previous){
          add(a,t,'knock',actor,a.gate,t.physical.find(p=>p.id===actor).hands[0]);
          contacts++;
        }
        previous=hit;
      }
      assert.equal(contacts,atom?.repeat_count??3,'Expected approved distinct knuckle impacts');
    }else if(a.type==='parcel-release'||a.type==='parcel-catch'||a.type==='parcel-transfer'){
      const [grip,kind]=a.type==='parcel-release'?['in_flight','parcel-rustle']:
        a.type==='parcel-catch'?['held','parcel-catch']:['shared_grip','parcel-transfer'];
      const t=window.find(row=>row.parcel?.grip===grip);
      assert.ok(t,'Missing parcel state edge '+a.id);
      if(a.type==='parcel-catch')assert.ok(touch(t,'parcel'),'Catch must have a measured grip');
      add(a,t,kind,actor,a.prop,t.parcel.center);
    }else if(a.type==='pose'&&a.to==='stumble'){
      const t=window.find(row=>row.toeDistance!==null&&row.toeDistance<=.025);
      assert.ok(t,'Missing toe impact');
      const curb=objects.find(o=>bundle.visual.props[o.id]?.kind==='curb');
      add(a,t,'obstacle-hit',actor,curb.id,curb.position);
    }
  }
  const listenerFrames=trace.map(t=>{
    const leadState=t.objects[lead];
    const inside=leadState.seat&&car?Math.abs(t.audioGates[car.id+'-door'].angle)<.05?1:.25:
      door&&leadState.position[0]<door.position[0]?Math.abs(t.audioGates[door.id].angle)<.05?.83:.38:0;
    const position=t.camera.position;
    const dx=t.camera.target[0]-position[0],dz=t.camera.target[2]-position[2],d=Math.hypot(dx,dz);
    const zone=leadState.seat&&car?'car':door&&leadState.position[0]<door.position[0]?'room':
      Object.values(bundle.visual.locations)[0].kind;
    return {position,right:d?[-dz/d,0,dx/d]:[1,0,0],inside,zone};
  });
  const watch=trace.find(t=>t.watch_readout!==null);
  const handed=trace.find(t=>t.parcel?.grip==='transferred');
  return {fps,frames,anchors:{
    watch:watch?{frame:watch.f,fragment_id:watch.fragment}:null,
    transferred:handed?{frame:handed.f,fragment_id:handed.fragment}:null
  },events:events.sort((a,b)=>a.frame-b.frame),listenerFrames};
}

if(process.argv[2]){
  const [file,traces,out]=process.argv.slice(2);
  const read=async p=>JSON.parse(await readFile(p,'utf8'));
  const [bundle,trace]=await Promise.all([read(file),read(traces)]);
  await writeFile(out,JSON.stringify(observe(bundle,trace),null,2)+'\n');
}

