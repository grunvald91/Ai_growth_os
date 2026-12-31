"""Trusted projection and structural validation for the existing SOL-06 executor."""
from __future__ import annotations

from collections import Counter

from app.content.sol06.contracts import ContractViolation
from app.content.sol06.store import encode
from .contracts import Brief, Outline, Dramaturgy, Research, Source


def unique(xs):
    return len(xs)==len(set(xs))


def state_map(rows):
    return {row['object_id']:row['value'] for row in rows}


def supported(research):
    return {f['id']:f for f in (research or {}).get('facts',[]) if f['verdict']=='supported'}


def normalized(s):
    return ' '.join(s.casefold().split())


def sanitize_research(result, sources):
    """The verifier checks exact evidence, not provider-invented source IDs.
    A semantic finding remains advisory until the independent critic checks it.
    Missing/contradicted evidence is retained only as an audit, never narration input.
    """
    lookup={s['id']:normalized(s['claim']) for s in sources}
    if not unique([f['id'] for f in result['facts']]):
        raise ContractViolation('invalid_output')
    for f in result['facts']:
        quote=normalized(f['evidence_quote'])
        if f['verdict']=='supported' and (len(quote)<12 or quote not in lookup.get(f['reference_id'],'')):
            f.update(verdict='unverified',reference_id=None,evidence_quote='')
        elif f['verdict']!='supported':
            f.update(reference_id=None,evidence_quote='')
    reconcile_answers(result)
    return result


def reconcile_answers(result):
    ids=result['answer_fact_ids']
    if not unique(ids):
        raise ContractViolation('invalid_output')
    accepted=supported(result)
    kept=[x for x in ids if x in accepted]
    if len(kept)!=len(ids):
        result['limitation']='Часть утверждений не подтверждена источниками.'
        result['status']='partial' if kept else 'unverified'
    elif not kept:
        result['status']='unverified'
        result['limitation']=result['limitation'] or 'Недостаточно подтверждённых источников для ответа.'
    elif result['status']=='unverified':
        kept=[]
    result['answer_fact_ids']=kept


def verify_semantics(research,checks):
    """Only independent semantic supported verdicts enter the downstream evidence."""
    from copy import deepcopy
    research=deepcopy(research)
    warnings=[]
    for f in research['facts']:
        c=checks.get(f['id'])
        if f['verdict']=='supported':
            if not c or c['verdict']!='supported':
                f['verdict']='contradicted' if c and c['verdict']=='contradicted' else 'unverified'
                warnings.append({'fact_id':f['id'],'claim':f['claim'],'verdict':c['verdict'] if c else 'insufficient',
                                 'reason':c['explanation'] if c else 'Нет независимого смыслового подтверждения.'})
        elif f['verdict']!='supported':
            warnings.append({'fact_id':f['id'],'claim':f['claim'],'verdict':'insufficient' if f['verdict']!='contradicted' else 'contradicted',
                             'reason':'Утверждение не имеет подтверждённой цитаты.'})
        if f['verdict']!='supported':
            f.update(reference_id=None,evidence_quote='')
    reconcile_answers(research)
    if warnings and research['status']=='supported':
        research['status']='partial'
        research['limitation']='Часть утверждений исключена как неподтверждённая.'
    return research,warnings


def transitions(before,after):
    a,b=state_map(before),state_map(after)
    return [{'object_id':oid,'from':a[oid],'to':b[oid]} for oid in sorted(a.keys()&b.keys()) if a[oid]!=b[oid]]


def outline_shape(raw, brief, research):
    # Reject impossible ownership/identity before constructing the local DAG.
    entities={e['id']:e for e in raw['entities']}
    if len(entities)!=len(raw['entities']) or 'narrator' in entities:
        raise ContractViolation('invalid_output')
    approved={r.id:r for r in brief.approved_lines}
    fragments=raw['fragments']
    if not unique([f['id'] for f in fragments]):
        raise ContractViolation('invalid_output')
    phases=['opening','cause','development','key','resolution']
    order=[phases.index(f['phase']) for f in fragments]
    if order!=sorted(order) or order[0]!=0 or order[-1]!=4 or order.count(3)!=1:
        raise ContractViolation('invalid_output')
    if not {0,1,2,3,4}<=set(order):
        raise ContractViolation('invalid_output')
    if Counter(x for f in fragments for x in f['approved_line_ids'])!=Counter(approved.keys()):
        raise ContractViolation('invalid_output')
    facts=supported(research)
    answers=set((research or {}).get('answer_fact_ids',[]))
    key=order.index(3)
    for i,f in enumerate(fragments):
        ids=set(f['objects'])
        if not ids or not unique(f['objects']) or not ids<=set(entities) or f['location'] not in entities or entities[f['location']]['kind']!='location':
            raise ContractViolation('unknown_object')
        if f['location'] in ids or any(entities[x]['kind']=='location' for x in ids):
            raise ContractViolation('scope_mismatch')
        for side in ('before','after'):
            if set(state_map(f[side]))!=ids or len(f[side])!=len(ids):
                raise ContractViolation('invalid_output')
        if any(approved[x].speaker!='narrator' and approved[x].speaker not in ids for x in f['approved_line_ids']):
            raise ContractViolation('scope_mismatch')
        if not set(f['facts'])<=set(facts) or not unique(f['facts']):
            raise ContractViolation('invalid_output')
        if brief.genre=='information' and (brief.intrigue or brief.cta_position=='middle'):
            if i<key and answers&set(f['facts']):
                raise ContractViolation('invalid_output')
            if i>key and answers&set(f['facts']):
                raise ContractViolation('invalid_output')
    if answers and not answers<=set(fragments[key]['facts']):
        raise ContractViolation('invalid_output')
    if brief.cta_position=='middle' and key<len(fragments)//2:
        raise ContractViolation('invalid_output')


class ScenarioProjection:
    def __init__(self, doc):
        self.doc=doc
        self.brief=Brief.model_validate(doc['brief'])
        self.fragments={f['id']:f for f in doc.get('outline',{}).get('fragments',[])}
        self.beats={b['fragment_id']:b for b in doc.get('dramaturgy',{}).get('beats',[])}

    def context(self, step, cfg, supplied, data):
        if supplied:
            raise ValueError('SOL-07 context is derived from the typed snapshot')
        brief=self.brief
        common={'topic':brief.subject,'source_script':brief.source_script,'genre':brief.genre,
                'duration':brief.duration,'intrigue':brief.intrigue,'cta_position':brief.cta_position,
                'approved_lines':[x.model_dump() for x in brief.approved_lines],
                'evidence':self.doc.get('evidence',[]),'research':self.doc.get('research')}
        if self.doc['phase']=='facts':
            candidate=next(x for x in self.doc['research']['facts'] if x['id']==step.item_id)
            source=next(x for x in self.doc['evidence'] if x['id']==candidate['reference_id'])
            common.update(candidate=candidate,source=source)
        elif self.doc['phase'] in ('audit','cta'):
            research=self.doc.get('research') or {}
            rows=self.doc['rows']
            sequence=[]
            for fid,f in self.fragments.items():
                r=rows[fid]
                sequence.append({'id':fid,'phase':f['phase'],'planned_event':f['event'],
                                 'planned_before':f['before'],'planned_after':f['after'],
                                 'event':r['event'],'beat':r['beat'],
                                 'speech':[{k:l[k] for k in ('id','speaker','text','facts','reveals_answer')} for l in r['dialogue']['lines']],
                                 'scene':{k:r['scene'][k] for k in ('action','result','before','after')},
                                 'state_changes':transitions(r['scene']['before'],r['scene']['after'])})
            common.update(question=research.get('question',brief.subject),main_idea=self.doc['outline']['main_idea'],
                          sequence_actual=sequence)
            if cfg.output_field=='cta_review':
                common['cta']=self.doc['cta']
                # Exact spoken lines and observable events in order, without unrelated metadata.
                common['sequence_actual']=[
                    {'id':x['id'],'phase':x['phase'],'speech':x['speech'],
                     'action':x['scene']['action'],'result':x['scene']['result'],
                     'event_result':x['event']['result']} for x in sequence]
            if cfg.output_field=='boundary_review':
                index=list(self.fragments).index(step.item_id)
                common.update(left=sequence[index-1],right=sequence[index])
        elif self.doc['phase']=='fragments':
            f=self.fragments[step.item_id]
            all_facts=supported(self.doc.get('research'))
            answers=set((self.doc.get('research') or {}).get('answer_fact_ids',[]))
            common.update(fragment=f,beat_plan=self.beats[step.item_id],
                entities=[e for e in self.doc['outline']['entities'] if e['id'] in f['objects']+[f['location']]],
                facts=[all_facts[x] for x in f['facts']],
                answer_facts=[all_facts[x] for x in sorted(answers)],
                research_status=(self.doc.get('research') or {}).get('status','skipped'),
                sequence=[{'id':x['id'],'phase':x['phase'],'event':x['event']} for x in self.doc['outline']['fragments']],
                approved_lines=[x.model_dump() for x in brief.approved_lines if x.id in f['approved_line_ids']],
                feedback=self.doc.get('feedback',{}).get(step.item_id,{}).get(step.role,[]))
            directions=(self.doc.get('capability_catalog') or {}).get('source_line_directions',{})
            common['source_line_directions']={k:directions[k] for k in f['approved_line_ids'] if k in directions}
        if 'capability_catalog' in cfg.context_fields and self.doc.get('capability_catalog') is not None:
            catalog=self.doc['capability_catalog']
            if self.doc['phase']=='fragments':
                # Project only relevant categories; unknown prop identity is
                # conservative (the full typed prop list, not a guessed mapping).
                entities=common['entities']
                has_prop=any(e['kind']=='prop' for e in entities)
                actors=sum(e['kind']=='actor' for e in entities)
                catalog={**catalog,'actions':{name:a for name,a in catalog['actions'].items()
                    if (has_prop or all(p.strip() in ('none','actor') for p in a['objects'].split(',')))
                    and (actors>1 or 'actor' not in a['objects'])}}
            common['capability_catalog']=catalog
        return {k:v for k,v in common.items() if k in cfg.context_fields}


class ScenarioDomain:
    version='sol07-scenario-v2'

    async def prepare(self, doc, steps, roles):
        if doc.get('phase') not in ('research','facts','plan','fragments','audit','cta') or len(encode(doc))>175_000:
            raise ValueError('invalid scenario snapshot')
        projection=ScenarioProjection(doc)
        sources=[Source.model_validate(v) for v in doc.get('evidence',[])]
        if len(sources)>5 or not unique([x.id for x in sources]):
            raise ValueError('invalid source snapshot')
        if doc['phase'] in ('fragments','audit','cta'):
            Outline.model_validate(doc['outline'])
            Dramaturgy.model_validate(doc['dramaturgy'])
        world={'ids':{'object':[], 'scene':([x['id'] for x in doc['research']['facts'] if x['verdict']=='supported'] if doc['phase']=='facts' else list(projection.fragments))}}
        return world,projection,{}

    def accept(self, role, value, step, context, dependencies):
        if type(value) is not dict or set(value)!={role.output_field}:
            raise ContractViolation('forbidden_output')
        result=role.result_model.model_validate(value[role.output_field]).model_dump()
        parents={k:next(iter(v.values())) for k,v in dependencies.items()}
        if role.output_field=='research':
            result=sanitize_research(result,context['evidence'])
        elif role.output_field=='outline':
            # Topic/source checks use the same host snapshot as the model.
            brief=Brief(topic=context['topic'],source_script=context['source_script'],genre=context['genre'],
                        duration=context['duration'],intrigue=context['intrigue'],cta_position=context['cta_position'],
                        approved_lines=context['approved_lines'])
            outline_shape(result,brief,context.get('research'))
        elif role.output_field=='dramaturgy':
            fragments=parents['screenwriter']['fragments']
            beats=result['beats']
            if [x['fragment_id'] for x in beats]!=[x['id'] for x in fragments]:
                raise ContractViolation('invalid_output')
            reveal=[i for i,b in enumerate(beats) if b['role']=='REVEAL' or b['reveals_answer']]
            key=next(i for i,f in enumerate(fragments) if f['phase']=='key')
            if (reveal!=[key] or beats[key]['role']!='REVEAL' or not beats[key]['reveals_answer']
                    or beats[0]['role'] not in ('HOOK','QUESTION') or not beats[0]['first_second'].strip()
                    or any(b['role']!='PAYOFF' for b in beats[key+1:])):
                raise ContractViolation('invalid_output')
        elif role.output_field=='fact_check':
            if result['fact_id']!=step.item_id:
                raise ContractViolation('scope_mismatch')
            if not result['conclusion'].strip() or not result['explanation'].strip():
                raise ContractViolation('invalid_output')
        elif role.output_field=='topic_review':
            ids=[f['id'] for f in context['sequence_actual']]
            if [x['fragment_id'] for x in result['functions']]!=ids or any(x['fragment_id'] not in ids for x in result['issues']):
                raise ContractViolation('scope_mismatch')
        elif role.output_field=='cta_review':
            if any(not x['explanation'].strip() for x in result.values()):
                raise ContractViolation('invalid_output')
        elif role.output_field=='boundary_review':
            ids=[context['left']['id'],context['right']['id']]
            if [result['left_id'],result['right_id']]!=ids or any(x['fragment_id'] not in ids for x in result['issues']):
                raise ContractViolation('scope_mismatch')
        elif role.item_scope=='scene':
            if result['fragment_id']!=step.item_id:
                raise ContractViolation('scope_mismatch')
            if role.output_field=='event' and not any(x['code']=='duration' for x in context.get('feedback',[])):
                if result['action_seconds']!=context['fragment']['action_seconds']:
                    raise ContractViolation('invalid_output')
            if role.output_field=='dialogue' and context.get('source_line_directions'):
                from app.content.sol09.prosody import approved_emotion
                lines={l['id']:l for l in result['lines']}
                for lid,direction in context['source_line_directions'].items():
                    expected=approved_emotion(direction)
                    if expected is None or lid not in lines or approved_emotion(lines[lid]['emotion'])!=expected:
                        raise ContractViolation('scope_mismatch')
            if role.output_field=='review':
                if any(x['fragment_id']!=step.item_id for x in result['issues']):
                    raise ContractViolation('scope_mismatch')
                if context['genre']=='information':
                    lines=parents[step.item_id+'.dialogue_writer']['lines']
                    if Counter(x['line_id'] for x in result['speech_checks'])!=Counter(x['id'] for x in lines):
                        raise ContractViolation('invalid_output')
        return {role.output_field:result}
