/** Language-independent action and state vocabulary. This module has no access to prose. */
export const macroFor=Object.freeze({
  open_gate:'open',close_gate:'close',cross_out:'exit',cross_in:'enter',observe_time:'watch',
  approach_vehicle:'approach_car',board_vehicle:'board',failed_ignition:'start_fail',react_failure:'react',
  run_carrying:'carry_run',trip_on:'trip',release_prop:'release',catch_prop:'catch',
  regain_balance:'recover',approach_person:'approach_recipient',handover_prop:'transfer',approach_gate:'approach_gate',stand:'stand',knock_gate:'knock',
  run_toward_vehicle:'run_toward',observe_prop:'look_prop',approach_holder:'approach_holder',clear_threshold:'clear_threshold',withdraw_gate:'withdraw_gate',
});
const assert=(ok,msg)=>{if(!ok)throw Error(msg);};
const fact=(entity_id,channel,value)=>({entity_id,channel,value});
const contact=(kind,actor_id,target_id)=>({kind,actor_id,target_id});
const dictionaries={
  zone:['inside','outside','near_gate','near_vehicle','in_vehicle','near_recipient'],
  posture:['standing','seated'],activity:['idle','running','tripping','reaching','recovered','holding'],
  balance:['stable','unstable'],attention:['none','time_seen','prop_seen'],reaction:['none','disappointed'],
  openness:['open','closed'],power:['off','running'],ignition:['idle','failed'],
  grip:['held','in_flight','shared_grip','transferred'],clock:[],holder:[],wearer:[],fixed:['true'],
};
const channels={actor:['zone','posture','activity','balance','attention','reaction'],door:['openness'],
 car:['openness','power','ignition'],watch:['clock','wearer'],parcel:['holder','grip'],curb:['fixed']};
const key=x=>x.entity_id+'|'+x.channel;
function checkFact(x,kinds){
  assert(x&&Object.keys(x).sort().join(',')==='channel,entity_id,value','Malformed state atom');
  const k=kinds[x.entity_id];
  assert(channels[k]?.includes(x.channel),'State channel outside capability: '+key(x));
  const vs=dictionaries[x.channel];
  assert(typeof x.value==='string'&&(vs.length?vs.includes(x.value):
    x.channel==='clock'?/^([01][0-9]|2[0-3]):[0-5][0-9]$/.test(x.value):
    x.channel==='holder'&&x.value==='none'||kinds[x.value]==='actor'),'Invalid state value: '+key(x));
}
function factsMap(xs,kinds){
  assert(Array.isArray(xs),'Missing typed state atoms');
  const m=new Map();
  for(const x of xs){checkFact(x,kinds);assert(!m.has(key(x)),'Duplicate state atom '+key(x));m.set(key(x),x.value);}
  return m;
}
const listEqual=(a,b)=>a.length===b.length&&a.every(x=>b.includes(x));
function sameAtoms(a,b,kinds){
  const aa=factsMap(a,kinds),bb=factsMap(b,kinds);
  return aa.size===bb.size&&[...aa].every(([k,v])=>bb.get(k)===v);
}
function sameContacts(a,b){
  const k=x=>x.kind+'|'+x.actor_id+'|'+x.target_id;
  return Array.isArray(a)&&new Set(a.map(k)).size===a.length&&listEqual(a.map(k),b.map(k));
}
/** The planner does not decide which preconditions/effects/contacts are obligatory. */
export function actionRule(a,kinds){
  const {actor_id:A,target_id:T,receiver_id:R,action_type:type}=a;
  assert(kinds[A]==='actor','Unknown actor');
  const is=(...types)=>assert(types.includes(kinds[T]),'Target lacks capability for '+type);
  const F=(id,ch,value)=>fact(id,ch,value), P=(ch,v)=>F(A,ch,v), O=(ch,v)=>F(T,ch,v);
  const C=(kind,id=A)=>contact(kind,id,T);
  let pre=[],effects=[],contacts=[];
  const stand=P('posture','standing');
  assert(a.clock_value==null||type==='observe_time'&&/^([01][0-9]|2[0-3]):[0-5][0-9]$/.test(a.clock_value),'Invalid clock update');
  assert(a.repeat_count==null||type==='knock_gate'&&Number.isInteger(a.repeat_count)&&a.repeat_count>=1&&a.repeat_count<=5,'Invalid repeat count');
  switch(type){
    case 'open_gate':case 'close_gate':
      is('door','car');pre=[O('openness',type==='open_gate'?'closed':'open')];
      effects=[O('openness',type==='open_gate'?'open':'closed')];contacts=[C('handle')];break;
    case 'cross_out':case 'cross_in':
      is('door');pre=[stand,O('openness','open'),P('zone',type==='cross_out'?'inside':'near_gate')];
      effects=[P('zone',type==='cross_out'?'outside':'inside'),P('activity','idle')];break;
    case 'observe_time':
      is('watch');pre=[O('wearer',A)];effects=[P('attention','time_seen'),...(a.clock_value==null?[]:[O('clock',a.clock_value)])];break;
    case 'run_toward_vehicle':
      is('car');pre=[stand];effects=[P('activity','running')];break;
    case 'observe_prop':
      is('parcel');pre=[stand,O('holder',A)];effects=[P('attention','prop_seen')];break;
    case 'withdraw_gate':
      is('door');pre=[stand,P('zone','near_gate')];
      effects=[P('zone','outside'),P('activity','idle')];break;
    case 'clear_threshold':
      is('door');pre=[stand,P('zone','outside'),O('openness','open')];
      effects=[P('activity','idle')];break;
    case 'approach_holder':
      is('actor');assert(T===R&&R!==A,'Invalid destination actor');
      pre=[stand];effects=[P('zone','near_recipient'),F(R,'zone','near_recipient'),P('activity','idle')];break;
    case 'approach_vehicle':
      is('car');pre=[stand];effects=[P('zone','near_vehicle'),P('activity','idle')];break;
    case 'board_vehicle':
      is('car');pre=[stand,P('zone','near_vehicle'),O('openness','open')];
      effects=[P('zone','in_vehicle'),P('posture','seated')];contacts=[C('seat')];break;
    case 'failed_ignition':
      is('car');pre=[P('posture','seated'),P('zone','in_vehicle'),O('power','off')];
      effects=[O('ignition','failed'),O('power','off')];contacts=[C('ignition'),C('steering')];break;
    case 'react_failure':
      is('car');pre=[P('posture','seated'),O('ignition','failed')];effects=[P('reaction','disappointed')];contacts=[contact('face',A,A)];break;
    case 'run_carrying':
      is('parcel');pre=[stand,O('holder',A),O('grip','held')];effects=[P('activity','running')];contacts=[C('grasp_both')];break;
    case 'trip_on':
      is('curb');pre=[stand,P('activity','running'),O('fixed','true')];effects=[P('activity','tripping'),P('balance','unstable')];contacts=[C('foot_obstacle')];break;
    case 'release_prop':
      is('parcel');pre=[P('balance','unstable'),O('holder',A),O('grip','held')];
      effects=[O('holder','none'),O('grip','in_flight'),P('activity','reaching')];break;
    case 'catch_prop':
      is('parcel');pre=[O('holder','none'),O('grip','in_flight')];effects=[O('holder',A),O('grip','held')];contacts=[C('catch_both')];break;
    case 'stand':
      assert(T===null,'Unexpected target');pre=[stand];effects=[P('activity','idle')];break;
    case 'regain_balance':
      assert(T===null,'Unexpected target');pre=[P('balance','unstable')];effects=[P('balance','stable'),P('activity','recovered')];break;
    case 'approach_person':
      is('actor');assert(T===R&&R!==A,'Invalid recipient');pre=[stand];effects=[P('zone','near_recipient'),P('activity','idle')];break;
    case 'handover_prop':
      is('parcel');assert(kinds[R]==='actor'&&R!==A,'Invalid recipient');
      pre=[P('zone','near_recipient'),O('holder',A),O('grip','held')];
      effects=[O('holder',R),O('grip','transferred'),F(R,'activity','holding')];contacts=[C('shared_grip'),C('shared_grip',R)];break;
    case 'knock_gate':
      is('door');pre=[stand,P('zone','near_gate'),O('openness','closed')];
      effects=[];contacts=[C('knuckle')];break;
    case 'approach_gate':
      is('door');pre=[stand,P('zone','outside')];effects=[P('zone','near_gate'),P('activity','idle')];break;
    default:throw Error('Unsupported atomic action '+type);
  }
  assert(['approach_person','handover_prop','approach_holder'].includes(type)||R===null,'Unexpected receiver');
  return {preconditions:pre,expected_effects:effects,contacts};
}
function motionProblems(planned){
  const issues=[];
  for(const f of planned.passport.outline.fragments){
    const atoms=planned.roles['semantic.'+f.id]?.actions;
    if(!Array.isArray(atoms)||!atoms.every(a=>a.required===true&&typeof a.action_id==='string'))continue;
    const required=new Map(atoms.map(a=>[a.action_id,a]));
    if(required.size!==atoms.length)continue;
    const steps=planned.roles['action.'+f.id]?.steps;
    const byId=new Map();
    const add=(code,action_id,repair_type,message,details={})=>issues.push({
      fragment_id:f.id,action_id,role:'action_animator',code,repair_type,message,...details
    });
    for(const [index,step] of (Array.isArray(steps)?steps:[]).entries()){
      const id=typeof step?.action_id==='string'?step.action_id:null;
      if(!byId.has(id))byId.set(id,[]);
      byId.get(id).push({index,step});
    }
    for(const [id,entries] of byId){
      if(!required.has(id))add('extra_action',id,'remove_motion_selection','No semantic action for this primitive.',
        {actual_indices:entries.map(x=>x.index)});
      if(entries.length>1)add('duplicate_action',id,'deduplicate_motion_selection','Action has more than one primitive.',
        {actual_indices:entries.map(x=>x.index)});
    }
    for(const [id,atom] of required){
      const selected=byId.get(id);
      if(!selected){
        add('missing_action',id,'add_motion_selection','Required action has no primitive.');
        continue;
      }
      const wrong=selected.filter(({step:c})=>c.motion!==macroFor[atom.action_type]||
        c.actor!==atom.actor_id||c.target!==atom.target_id||c.receiver!==atom.receiver_id);
      if(wrong.length)add('primitive_mismatch',id,'replace_motion_selection','Primitive does not match the typed action.',
        {expected_motion:macroFor[atom.action_type],actual_indices:wrong.map(x=>x.index)});
    }
    // Compare the surviving known IDs in relative order. A hole or an extra
    // step must not turn every subsequent selection into an order error.
    const expected=[...required.keys()].filter(id=>byId.get(id)?.length===1);
    const actual=[...byId.keys()].filter(id=>required.has(id)&&byId.get(id).length===1);
    for(const [i,id] of expected.entries()){
      if(id!==actual[i])add('wrong_order',id,'reorder_motion_selection','Primitive is out of semantic order.',
        {expected_relative_index:i,actual_relative_index:actual.indexOf(id)});
    }
  }
  return issues;
}

export function validateSemantic(planned){
  const issues=motionProblems(planned);
  if(issues.length)throw Object.assign(Error('Invalid motion selections'),{issues});
  const kinds={...planned.props,...Object.fromEntries(planned.passport.outline.entities.filter(x=>x.kind==='actor').map(x=>[x.id,'actor']))};
  const known=new Set(),state=new Map(),initial=new Map(),atoms={},snapshots={};
  let first=true;
  const ensure=(m,where)=>{for(const [k,v] of m)assert(state.get(k)===v,'Typed state contradiction '+where+' '+k+': '+state.get(k)+' != '+v);};
  for(const f of planned.passport.outline.fragments){
    let role='semantic_translator', actionId=null;
    try{
      const sem=planned.roles['semantic.'+f.id],audit=planned.roles['semantic-audit.'+f.id],anim=planned.roles['action.'+f.id];
      assert(sem,'Missing semantic translation '+f.id);
      role='semantic_auditor';
      assert(audit,'Missing semantic audit '+f.id);
      assert(audit.complete&&audit.omissions.length===0&&listEqual(audit.covered_action_ids,sem.actions.map(x=>x.action_id)),'Incomplete semantic audit '+f.id);
      role='semantic_translator';
      const before=factsMap(sem.before,kinds),after=factsMap(sem.after,kinds);
      for(const xs of [sem.before,sem.after]){
        assert(listEqual([...new Set(xs.map(x=>x.entity_id))],f.objects),'State scope mismatch '+f.id);
      }
      if(first){
        for(const [id,k] of Object.entries(kinds)){
          if(k==='actor')for(const [ch,v] of Object.entries({posture:'standing',activity:'idle',balance:'stable',attention:'none',reaction:'none'}))state.set(id+'|'+ch,v);
        }
        for(const [k,v] of before)state.set(k,v);
        for(const [id,k] of Object.entries(kinds)){
          const needed=k==='actor'?['zone','posture']:channels[k];
          for(const ch of needed)assert(state.has(id+'|'+ch),'Missing initial typed state '+id+'|'+ch);
        }
        for(const [k,v] of state)initial.set(k,v);
        first=false;
      }
      ensure(before,f.id+' before');
      snapshots[f.id]={before:Object.fromEntries(state)};
      role='action_animator';
      actionId=sem.actions.length===1?sem.actions[0].action_id:null;
      assert(Array.isArray(anim?.steps)&&anim.steps.length===sem.actions.length&&!anim.unsupported,'Missing action animation '+f.id);
      for(const [i,a] of sem.actions.entries()){
        actionId=a.action_id;role='semantic_translator';
        assert(a.source_fragment_id===f.id&&!known.has(a.action_id)&&a.dependencies.every(x=>known.has(x)),'Invalid action link/dependency '+a.action_id);
        assert(a.required===true,'Unapproved optional action '+a.action_id);
        if(a.action_type==='unsupported')throw Error('Unsupported atomic action '+a.action_id+': '+a.description);
        const c=anim.steps[i],required=actionRule(a,kinds);
        role='action_animator';
        assert(c?.action_id===a.action_id&&macroFor[a.action_type]===c.motion&&c.actor===a.actor_id&&c.target===a.target_id&&c.receiver===a.receiver_id,'Primitive does not cover '+a.action_id);
        role='semantic_translator';
        assert(sameAtoms(a.preconditions,required.preconditions,kinds)&&sameAtoms(a.expected_effects,required.expected_effects,kinds)&&sameContacts(a.contacts,required.contacts),'Invalid action contract '+a.action_id);
        ensure(factsMap(required.preconditions,kinds),a.action_id+' preconditions');
        for(const [k,v] of factsMap(required.expected_effects,kinds))state.set(k,v);
        known.add(a.action_id);
      }
      actionId=null;
      ensure(after,f.id+' after');
      snapshots[f.id].after=Object.fromEntries(state);
      atoms[f.id]=sem.actions;
    }catch(error){
      throw Object.assign(error,{fragment_id:f.id,action_id:actionId,role,
        repair_type:role==='action_animator'?'replace_motion_selection':role==='semantic_auditor'?'review_action_coverage':'correct_typed_action'});
    }
  }
  return {initial:Object.fromEntries(initial),snapshots,atoms};
}

