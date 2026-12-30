"""Independent comparison of the bounded source requirements against staged atoms.

The grammar extracts source clauses; this verifier never receives the composer's
action list. It compares approved and proposed contracts, not simulated verdicts.
Unknown language is not asserted to be understood.
"""
from .offline import clauses, Unsupported
from .source_guard import scan, compare
from .source_roles import project_events

EXPECTED={
    'exit':{'cross_out'}, 'knock':{'knock_gate'}, 'open':{'open_gate'},
    'look_prop':{'observe_prop'}, 'say':{'stand'}, 'thank':{'stand'},
    'run':{'run_toward_vehicle','approach_vehicle'}, 'trip':{'trip_on'},
    'recover':{'regain_balance'}, 'watch':{'observe_time'},
    'continue':{'approach_vehicle'}, 'approach':{'approach_holder'},
    'accept':{'handover_prop'},
}
OBJECTS={'exit':'door','open':'door','knock':'door','look_prop':'parcel',
         'watch':'watch','run':'car','continue':'car','trip':'curb','accept':'parcel'}
# Only these physically necessary auxiliaries are permitted, adjacent to the
# requirement they support. They do not consume a requested independent action.
PREPARATION={'exit':{'open_gate'},'knock':{'approach_gate'},'open':{'withdraw_gate'}}
AFTER={'exit':{'clear_threshold'}}


def audit(description, staging, line_edit=None):
    try:
        rows,names=clauses(description)
    except Unsupported as exc:
        report=blocked(description,exc.details)
        # A proposed positive plan for an unstageable requirement is not
        # a fulfilled source audit, irrespective of how it was composed.
        report['status']='clarification_required' if report['status']=='clarification_required' else 'unresolved'
        return report
    p=staging['passport']
    fragments=p['outline']['fragments']
    actual=[]
    for f in fragments:
        sem=staging['roles']['semantic.'+f['id']]
        for a in sem['actions']:
            actual.append((f['id'],a,sem))
    ledger=[]
    seen=[]
    cursor=0
    holder=next(iter(names))
    errors=[]
    planned_names={a['id']:a['name'] for a in p['outline']['entities'] if a['kind']=='actor'}
    if names!=planned_names:
        errors.append({'kind':'participant_identity','expected':names,'actual':planned_names})
    for i,r in enumerate(rows):
        entry=dict(id=f'req-{i+1}',source=r.text,actor=r.actor,action=r.operation,
                   object=r.target_id or OBJECTS.get(r.operation),receiver=r.actor if r.operation=='accept' else r.target_id,
                   repetitions=(r.count if r.count is not None else 3) if r.operation=='knock' else 1,
                   state_before=None,state_after={'clock':r.clock} if r.clock else None,
                   quote=r.quote or ('Спасибо!' if r.operation=='thank' else None),
                   emotion=r.emotion or 'спокойствие',
                   negated=r.negated,events=[],status='unresolved')
        for allowed in (PREPARATION.get(r.operation,set()),):
            if cursor<len(actual) and actual[cursor][1]['action_type'] in allowed:
                fid,a,_=actual[cursor]
                # Auxiliary must act on this exact door and relevant actor.
                if a['target_id']=='door' and a['actor_id']==(holder if a['action_type']=='withdraw_gate' else r.actor):
                    entry['events'].append(dict(fragment=fid,action=a['action_id'],status='approved_equivalent'))
                    cursor+=1
        if cursor>=len(actual):
            ledger.append(entry);continue
        fid,a,sem=actual[cursor]
        expected_actor=holder if r.operation=='accept' else r.actor
        target=r.target_id if r.operation=='approach' else OBJECTS.get(r.operation)
        receiver=r.actor if r.operation=='accept' else r.target_id if r.operation=='approach' else None
        match=(a['action_type'] in EXPECTED[r.operation] and a['actor_id']==expected_actor
               and a['target_id']==target and a['receiver_id']==receiver)
        if r.operation=='accept' and r.target_id and r.target_id!=holder:match=False
        if r.operation=='knock':
            match=match and (a.get('repeat_count') or 3)==entry['repetitions']
        if r.clock:
            match=match and a.get('clock_value')==r.clock and any(
                x['entity_id']=='watch' and x['channel']=='clock' and x['value']==r.clock for x in sem['after'])
        if entry['quote'] is not None:
            lines=p['fragments'][fid]['dialogue']['lines']
            expected_text=entry['quote']
            if line_edit and line_edit.get('id')==fid+'-line' and expected_text==line_edit['before']:
                expected_text=line_edit['after']
                entry['approved_revision']=expected_text
            match=match and len(lines)==1 and lines[0]['speaker']==r.actor and lines[0]['text']==expected_text and lines[0]['emotion']==entry['emotion'] and lines[0]['addressee']==(r.target_id if r.operation=='thank' else None)
        else:
            # A generated narrator is permitted only as an explicit equivalent
            # to the opening action, not as invented character dialogue.
            lines=p['fragments'][fid]['dialogue']['lines']
            match=match and (not lines or i==0 and all(l['speaker']=='narrator' for l in lines))
        if not match:
            entry['observed']=a
            entry['observed_event']=a['action_id']
            ledger.append(entry)
            continue
        entry['state_before']=sem['before']
        entry['state_after']=sem['after']
        entry['events'].append(dict(fragment=fid,action=a['action_id'],status='fulfilled'))
        cursor+=1
        if r.operation=='accept':holder=r.actor
        if cursor<len(actual) and actual[cursor][1]['action_type'] in AFTER.get(r.operation,set()):
            fid,b,_=actual[cursor]
            if b['actor_id']==r.actor and b['target_id']=='door':
                entry['events'].append(dict(fragment=fid,action=b['action_id'],status='approved_equivalent'))
                cursor+=1
        entry['status']='fulfilled'
        ledger.append(entry)
        seen.append(r.actor)
    if cursor<len(actual):
        errors.append(dict(kind='unapproved_events',ids=[a['action_id'] for _,a,_ in actual[cursor:]]))
    evidence=compare(description,ledger,**project_events(staging),line_edit=line_edit)
    errors.extend(evidence['errors'])
    if any(x['kind']=='raw_source_coverage' for x in evidence['errors']):
        # Do not let a corrupted parser hide a missing negative requirement
        # by changing its excerpt. Report the independently observed source.
        original=blocked(description,[dict(status='unresolved',clause=description,missing='raw_source_coverage')])
        original.update(observed_requirements=ledger,participants=planned_names,
                        errors=errors,independent_raw_check=evidence,status='unresolved')
        return original
    failed_sources={x.get('source') for x in evidence['errors']}
    for row in ledger:
        if row['source'] in failed_sources:
            row['status']='unresolved'
        if any(f['source']==row['source'] and f['negated'] for f in evidence['facts']):
            row['negated']=True
            row['status']='unresolved'
    return dict(status='fulfilled' if not errors and all(x['status']=='fulfilled' for x in ledger) else 'unresolved',
                mode='bounded_source_vs_staged_contract',participants=names,requirements=ledger,errors=errors,
                independent_raw_check=evidence)


def blocked(description, details):
    # Preserve the source in full even when parsing cannot resolve an entity or
    # a clause; incomplete coverage is reported explicitly, never fulfilled.
    try:
        facts=scan(description)
        scan_error=None
    except ValueError as exc:
        facts=[]
        scan_error=str(exc)
    requirements=[]
    for i,fact in enumerate(facts):
        fragment=fact['source']
        matched=[d for d in details if d.get('clause') and (d['clause'] in fragment or fragment in d['clause'])]
        d=matched[0] if matched else None
        requirements.append(dict(id=f'req-{i+1}',source=fragment,actor=d.get('actor') if d else None,action=None,object=None,
                                 receiver=None,repetitions=fact['repetitions'][0] if len(fact['repetitions'])==1 else None,
                                 state_before=None,state_after={'clock':fact['clocks'][0]} if len(fact['clocks'])==1 else None,
                                 quote=fact['quotes'][0] if len(fact['quotes'])==1 else None,
                                 emotion=fact['emotions'][0] if len(fact['emotions'])==1 else None,events=[],negated=fact['negated'],
                                 status=d['status'] if d else 'unsupported_capability' if fact['negated'] else 'unresolved',diagnostic=d))
    if scan_error:
        requirements.append(dict(id='req-1',source=description,actor=None,action=None,object=None,
                                 receiver=None,repetitions=None,state_before=None,state_after=None,quote=None,
                                 emotion=None,events=[],negated=None,status='unresolved',diagnostic=scan_error))
    return dict(status='clarification_required' if any(d['status']=='clarification_required' for d in details) else details[0]['status'],
                source=description,requirements=requirements,
                unverified_remainder=True,errors=details,independent_raw_check=dict(status='unresolved',facts=facts,
                errors=[dict(kind='quoted_source',reason=scan_error)] if scan_error else []))
