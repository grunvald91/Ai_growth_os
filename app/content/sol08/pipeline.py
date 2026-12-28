"""Use SOL-06 checkpoints, stable task scopes and closed result contracts."""
from pathlib import Path
from copy import deepcopy
from dataclasses import replace
import re
from app.content.sol06.engine import Orchestrator, Step
from app.content.sol06.contracts import ContractViolation
from app.content.sol06.store import encode, digest
from app.content.sol07.contracts import Outline, Dramaturgy, Event, Scene, Dialogue
from app.content.sol07.domain import state_map, transitions
from app.content.sol07.verify import speech_seconds
from .contracts import ROLES, Motion

ID = re.compile(r'[a-z][a-z0-9]*(?:[-_][a-z0-9]+)*\Z')


def require(ok, message):
    if not ok:
        raise ValueError(message)


def validate_handoff(p):
    require(p.get('schema')=='servgo-sol07-scenario-v2' and p.get('handoff_ready') is True,
            'SOL-07 approval required')
    require(isinstance(p.get('issues'),list) and all(x.get('severity')=='advisory' for x in p['issues']),
            'blocking or unknown issues')
    outline=Outline.model_validate(p['outline']).model_dump()
    Dramaturgy.model_validate(p['dramaturgy'])
    require(p.get('topic_review',{}).get('verdict')=='matching' and
            all(x.get('verdict')=='consistent' for x in p.get('boundary_reviews',[])),'scenario audit not approved')
    fs=outline['fragments']
    entities={e['id']:e for e in outline['entities']}
    ids=[f['id'] for f in fs]
    require(len(entities)==len(outline['entities']) and len(set(ids))==len(ids)
            and all(ID.fullmatch(x) and len(x)<=48 for x in [*ids,*entities]),'unstable IDs')
    require(set(ids)==set(p['fragments'])==set(p['state_changes']),'fragment scope mismatch')
    require([x['fragment_id'] for x in p['dramaturgy']['beats']]==ids,'beat order mismatch')
    require([x['fragment_id'] for x in p['timeline'] if x['kind']=='scene']==ids,'timeline order mismatch')
    previous={}
    line_ids=set()
    spoken=[]
    for f in fs:
        fid=f['id']; r=p['fragments'][fid]
        e=Event.model_validate(r['event']).model_dump()
        s=Scene.model_validate(r['scene']).model_dump()
        d=Dialogue.model_validate(r['dialogue']).model_dump()
        require(f['location'] in entities and entities[f['location']]['kind']=='location','location missing')
        objects=set(f['objects'])
        require(objects<=entities.keys() and f['location'] not in objects and
                all(entities[x]['kind']!='location' for x in objects),'unknown objects')
        require(e['fragment_id']==s['fragment_id']==s['scene_id']==d['fragment_id']==fid and
                set(e['objects'])==set(s['objects'])==objects and s['location']==f['location'] and
                e['action'] in s['action'] and e['result'] in s['result'] and
                e['action_seconds']==f['action_seconds'],'scenario mismatch')
        for side in ('before','after'):
            vals=state_map(f[side])
            for row in (f,e,s):
                require(len(row[side])==len(objects) and state_map(row[side])==vals and
                        set(vals)==objects and all(v.strip() for v in vals.values()),'state mismatch')
        for oid,val in state_map(f['before']).items():
            require(oid not in previous or previous[oid]==val,'state discontinuity')
        previous.update(state_map(f['after']))
        require(p['state_changes'][fid]==transitions(f['before'],f['after']),'transition mismatch')
        require(s['speech_ids']==[l['id'] for l in d['lines']],'speech mismatch')
        for l in d['lines']:
            require(ID.fullmatch(l['id']) and l['id'] not in line_ids and
                    (l['speaker']=='narrator' or l['speaker'] in objects and entities[l['speaker']]['kind']=='actor'),
                    'speech identity mismatch')
            line_ids.add(l['id'])
    cursor=0
    for t in p['timeline']:
        require(t['kind'] in ('scene','cta') and t['start']==cursor and t['end']>cursor and
                abs(t['end']-cursor-t['seconds'])<.02,'invalid time')
        cursor=t['end']
        spoken.extend([t['text']] if t['kind']=='cta' else
                      [l['text'] for l in p['fragments'][t['fragment_id']]['dialogue']['lines']])
    if p.get('genre')=='information' and p.get('cta_audit',{}).get('context',{}).get('position') in ('start','middle'):
        answers=set(p.get('research',{}).get('answer_fact_ids',[]))
        beats={b['fragment_id']:b for b in p['dramaturgy']['beats']}
        for t in p['timeline']:
            if t['kind']=='cta':
                break
            fid=t['fragment_id']
            require(not beats[fid]['reveals_answer'] and not any(
                l['reveals_answer'] or answers.intersection(l['facts'])
                for l in p['fragments'][fid]['dialogue']['lines']), 'answer precedes CTA')
        else:
            require(False,'approved CTA missing from timeline')
    require('\n'.join(spoken)==p['voiceover_text'],'voiceover mismatch')
    require(cursor<=60,'SOL-02 duration ceiling')
    return deepcopy(p)


def preliminary_timing(passport):
    """Export the exact line estimates SOL-07 uses, without rounding per line."""
    estimates={}
    ctas=[]
    for row in passport['timeline']:
        if row['kind']=='cta':
            ctas.append(speech_seconds({'text':row['text'],'pace':'normal','pauses':[]}))
        else:
            for line in passport['fragments'][row['fragment_id']]['dialogue']['lines']:
                estimates[line['id']]=speech_seconds(line)
    return {'version':1,'estimate_source':'sol07.speech_seconds','lines':estimates,'ctas':ctas}


def capability(e):
    name=e['name'].casefold()
    for words,kind in ((('дверь','door'),'door'),(('автомобил','машин','car'),'car'),
                       (('час','watch'),'watch'),(('короб','посыл','parcel'),'parcel'),
                       (('бордюр','curb'),'curb')):
        if any(w in name for w in words):
            return kind
    return None


def unsupported(scene, action, missing, reason):
    return {'scene':scene,'action':action,'missing':missing,'reason':reason,
            'equivalent':'','extension':'Add and independently validate a calibrated constructor or motion macro.'}


def fragment_view(p,f):
    r=p['fragments'][f['id']]
    return {'id':f['id'],'location':f['location'],'objects':f['objects'],
            'event':r['event'],'scene':r['scene'],'lines':r['dialogue']['lines']}


class Projection:
    def __init__(self,doc):
        self.doc=doc

    def context(self,step,cfg,supplied,data):
        if supplied:
            raise ValueError('host-owned context')
        return self.doc['contexts'][step.id]


class Domain:
    version='sol08-v3'

    async def prepare(self,doc,steps,roles):
        require(len(encode(doc))<175000,'bounded snapshot')
        return doc['world'],Projection(doc),{}

    def accept(self,role,value,step,context,dependencies):
        if not isinstance(value,dict) or set(value)!={role.output_field}:
            raise ContractViolation('forbidden_output')
        result=role.result_model.model_validate(value[role.output_field]).model_dump()
        field=role.output_field
        if field=='environment' and set(result['zones'])!={'entry','path','interaction','exit'}:
            raise ContractViolation('invalid_output')
        if field=='prop' and result['kind']!=context['capability']:
            raise ContractViolation('scope_mismatch')
        if field=='semantic':
            allowed=context['entity_ids']
            for side in ('before','after'):
                facts=result[side]
                if set(x['entity_id'] for x in facts)!=set(allowed['objects']) or len({(x['entity_id'],x['channel']) for x in facts})!=len(facts):
                    raise ContractViolation('scope_mismatch')
            known=set()
            for a in result['actions']:
                if a['source_fragment_id']!=step.item_id or a['action_id'] in known or not set(a['dependencies'])<=known or a['actor_id'] not in allowed['actors'] or any(x is not None and x not in allowed['objects'] for x in (a['target_id'],a['receiver_id'])) or any(x['entity_id'] not in allowed['objects'] for x in a['preconditions']+a['expected_effects']) or any(x['actor_id'] not in allowed['actors'] or x['target_id'] not in allowed['objects'] for x in a['contacts']):
                    raise ContractViolation('scope_mismatch')
                known.add(a['action_id'])
        if field=='semantic_audit':
            semantic=next(v['semantic'] for v in dependencies.values() if 'semantic' in v)
            ids={a['action_id'] for a in semantic['actions']}
            if len(set(result['covered_action_ids']))!=len(result['covered_action_ids']) or not set(result['covered_action_ids'])<=ids or (result['complete'] and (result['omissions'] or set(result['covered_action_ids'])!=ids)):
                raise ContractViolation('invalid_output')
        if field=='animation':
            semantic=next(v['semantic'] for v in dependencies.values() if 'semantic' in v)
            audit=next(v['semantic_audit'] for v in dependencies.values() if 'semantic_audit' in v)
            expected={x['action_id']:x for x in semantic['actions']}
            if result['steps'] and (not audit['complete'] or any(x['action_type']=='unsupported' and x['required'] for x in expected.values()) or [x['action_id'] for x in result['steps']]!=[x['action_id'] for x in semantic['actions']] or any((x['actor'],x['target'],x['receiver'])!=(expected[x['action_id']]['actor_id'],expected[x['action_id']]['target_id'],expected[x['action_id']]['receiver_id']) for x in result['steps'])):
                raise ContractViolation('invalid_output')
            if bool(result['steps'])==bool(result['unsupported']):
                raise ContractViolation('invalid_output')
            allowed=context['entity_ids']
            if any(x['actor'] not in allowed['actors'] or
                   x['target'] is not None and x['target'] not in allowed['objects'] or
                   x['receiver'] is not None and x['receiver'] not in allowed['actors']
                   for x in result['steps']):
                raise ContractViolation('scope_mismatch')
        if field=='facial' and sorted(x['actor'] for x in result['actors'])!=sorted(context['actor_ids']):
            raise ContractViolation('scope_mismatch')
        if field=='camera' and result['subject'] not in context['fragment']['objects']:
            raise ContractViolation('scope_mismatch')
        return {field:result}


class Pipeline:
    def __init__(self,root,adapter,*,assignments=None):
        roles=ROLES
        if assignments is not None:
            require(set(assignments)==set(ROLES),'explicit staging model assignment required for all roles')
            require(all(assignments['semantic_auditor'][1]!=v[1] for k,v in assignments.items()
                        if k!='semantic_auditor'),'independent staging critic model required')
            roles={k:replace(v,provider=assignments[k][0],model=assignments[k][1]) for k,v in ROLES.items()}
        self.engine=Orchestrator(Path(root)/'sol08',adapter,roles,max_parallel=3,domain=Domain())

    async def run(self,*,tenant_id,project_id,revision,passport,camera_edits=None,light_edits=None):
        p=validate_handoff(passport)
        es={e['id']:e for e in p['outline']['entities']}
        actors=[x for x,e in es.items() if e['kind']=='actor']
        props={x:capability(e) for x,e in es.items() if e['kind']=='prop'}
        fs=p['outline']['fragments']
        places=sorted({f['location'] for f in fs})
        problems=[unsupported(f['id'],p['fragments'][f['id']]['event']['action'],oid,
                              'No supported prop constructor') for f in fs for oid in f['objects']
                  if oid in props and props[oid] is None]
        if problems:
            return {'status':'unsupported','unsupported':problems,'source_digest':digest(p)}
        camera_edits=camera_edits or {};light_edits=light_edits or {}
        require(set(camera_edits)<=set(f['id'] for f in fs) and set(light_edits)<=set(places),'unknown edit scope')
        require(all(v in ('default','alternate') for v in [*camera_edits.values(),*light_edits.values()]),'unsupported edit')
        graph=[];ctx={}
        def add(step,role,scope,context,parents=()):
            graph.append(Step(step,role,scope,tuple(parents)));ctx[step]=context
        for oid in actors:
            add('character.'+oid,'character_designer',oid,{'entity':es[oid]})
        for kind in sorted(set(props.values())):
            add('prop.'+kind,'prop_designer','type-'+kind,{'capability':kind,
                'instances':[es[x] for x in props if props[x]==kind]})
        for loc in places:
            used=set(o for f in fs if f['location']==loc for o in f['objects'])
            add('environment.'+loc,'environment_designer',loc,{'location':es[loc],
                'items':[es[x] for x in sorted(used)],'required_zones':['entry','path','interaction','exit']})
            add('light.'+loc,'lighting_designer',loc,{'location':es[loc],
                'light_revision':light_edits.get(loc,'default')},['environment.'+loc])
        for f in fs:
            fid=f['id'];view=fragment_view(p,f);people=[x for x in f['objects'] if x in actors]
            # Only the current fragment and relevant local design choices are visible.
            ids={'actors':people,'objects':f['objects']}
            sem_context={'fragment':view,'entity_ids':ids,'capabilities':{x:props[x] for x in f['objects'] if x in props}}
            add('semantic.'+fid,'semantic_translator',fid,sem_context)
            add('semantic-audit.'+fid,'semantic_auditor',fid,sem_context,['semantic.'+fid])
            add('action.'+fid,'action_animator',fid,{
                'library':list(Motion.__args__),'entity_ids':ids},
                ['semantic.'+fid,'semantic-audit.'+fid,'environment.'+f['location']]+['character.'+x for x in people]+
                ['prop.'+k for k in sorted({props[x] for x in f['objects'] if x in props})])
            add('face.'+fid,'facial_director',fid,{'fragment':{'event':view['event'],'lines':view['lines']},
                'actor_ids':people},['action.'+fid])
            add('camera.'+fid,'camera_operator',fid,{'fragment':{'objects':f['objects'],'action':view['event']['action']},
                'actor_ids':people,'shot_revision':camera_edits.get(fid,'default')},['action.'+fid])
        doc={'world':{'ids':{'object':actors+['type-'+x for x in sorted(set(props.values()))],
                             'character':actors,'scene':places+[f['id'] for f in fs]}},'contexts':ctx,
             'source_digest':digest(p)}
        run=await self.engine.run(tenant_id=tenant_id,project_id=project_id,revision=revision,
                                  passport=doc,steps=graph,inputs={})
        if run['status']!='complete':
            return {'status':'partial','run':run,'source_digest':digest(p)}
        results={k:next(iter(v.values())) for k,v in run['results'].items()}
        missing=[]
        for f in fs:
            fid=f['id']
            for a in results['semantic.'+fid]['actions']:
                if a['required'] and a['action_type']=='unsupported':
                    missing.append({'scene':fid,'action_id':a['action_id'],**unsupported(fid,a['description'],'atomic_action','No calibrated primitive')})
            audit=results['semantic-audit.'+fid]
            if not audit['complete']:
                missing.append(unsupported(fid,'; '.join(audit['omissions']) or f['event'],'semantic_coverage','Independent coverage audit rejected the plan'))
            if results['action.'+fid]['unsupported'] and not any(x['scene']==fid for x in missing):
                missing.append({'scene':fid,**results['action.'+fid]['unsupported']})
        return {'status':'unsupported' if missing else 'planned','unsupported':missing,
                'passport':p,'roles':results,'props':props,'run':run,'source_digest':digest(p),
                'preliminary_timing':preliminary_timing(p)}
