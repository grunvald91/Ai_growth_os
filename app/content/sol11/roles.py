"""Offline role choices consumed by the ordinary SOL-07/08 pipelines.

These are deliberately labelled simulations, not independent neural opinions.
They do not read fixture filenames, expected verdicts or full rendered projects.
"""
from __future__ import annotations

import json
from hashlib import sha256

from .offline import derive_rules, PHYSICAL


def result(role, value):
    return {'model':role.model,'provider':role.provider,
            'output':json.dumps({role.output_field:value},ensure_ascii=False)}


def parent(payload, field):
    return next(v[field] for v in payload['dependencies'].values() if field in v)


def parse_event(event):
    code,prose=event.split(' | ',1)
    actor,typ,target,receiver,emotion=code.split(':')[:5]
    return actor,typ,None if target=='-' else target,None if receiver=='-' else receiver,emotion,prose


def atoms(rows, lead):
    result=[]
    for r in rows:
        channels={'clock':r['value'],'wearer':lead} if r['object_id']=='watch' else dict(x.split('=',1) for x in r['value'].split(';'))
        result.extend(dict(entity_id=r['object_id'],channel=k,value=v) for k,v in channels.items())
    return result


def beat(f):
    role={'opening':'HOOK','cause':'CLUE','development':'TENSION','key':'REVEAL','resolution':'PAYOFF'}[f['phase']]
    _,_,_,_,_,prose=parse_event(f['event'])
    return dict(fragment_id=f['id'],role=role,first_second=prose[:160] if role=='HOOK' else '',
                open_question='',tension=prose,payoff=prose,reveals_answer=role=='REVEAL')


class ScenarioChoices:
    def __init__(self,plan):
        self.plan=plan
        self.calls=[]

    async def __call__(self,role,payload):
        ctx=payload['context'];field=role.output_field
        self.calls.append(dict(role=role.role,field=field,scope=payload['scope_id']))
        if field=='outline':
            value=self.plan['outline']
        elif field=='dramaturgy':
            value={'beats':[beat(f) for f in parent(payload,'outline')['fragments']]}
        elif field=='event':
            f=ctx['fragment'];_,_,_,_,_,prose=parse_event(f['event'])
            value={k:f[k] for k in ('objects','before','after','facts','action_seconds')}
            value.update(fragment_id=f['id'],cause='Предшествующее состояние',action=f['event'],result=prose)
        elif field=='beat':
            value=ctx['beat_plan']
        elif field=='dialogue':
            f=ctx['fragment'];_,_,_,_,emotion,_=parse_event(f['event'])
            extra=f['event'].split(' | ',1)[0].split(':')[5:]
            addressee=extra[2] if len(extra)>2 else None
            value=dict(fragment_id=f['id'],lines=[dict(**line,addressee=addressee,
                kind='narrator' if line['speaker']=='narrator' else 'character',
                emotion=ctx.get('source_line_directions',{}).get(line['id'],emotion),intensity=65,
                pace='normal',stress=[],pauses=[],gesture='',listener_reaction='',facts=[],reveals_answer=False)
                for line in ctx['approved_lines']])
        elif field=='scene':
            f=ctx['fragment'];e=parent(payload,'event');d=parent(payload,'dialogue')
            value={k:e[k] for k in ('objects','before','after','action','result')}
            value.update(fragment_id=f['id'],scene_id=f['id'],location=f['location'],seconds=e['action_seconds'],
                         speech_ids=[x['id'] for x in d['lines']],participants=[x['id'] for x in ctx['entities'] if x['kind']=='actor'],
                         reaction=parse_event(f['event'])[4],sound_events=[])
        elif field=='review':
            value=dict(fragment_id=ctx['fragment']['id'],issues=[],speech_checks=[])
        elif field=='topic_review':
            value=dict(verdict='matching',explanation='Offline grammar coverage; semantic model not executed.',
                       functions=[dict(fragment_id=f['id'],function={'opening':'intrigue','cause':'observation',
                       'development':'development','key':'climax','resolution':'resolution'}[f['phase']],
                       advances=True,gain=parse_event(f['planned_event'])[-1]) for f in ctx['sequence_actual']],
                       causal_demonstration=True,issues=[])
        elif field=='boundary_review':
            left,right=ctx['left'],ctx['right']
            equal=left['scene']['after']==right['scene']['before']
            value=dict(left_id=left['id'],right_id=right['id'],verdict='consistent' if equal else 'contradicted',
                       explanation='Deterministic state boundary comparison.',issues=[])
        elif field=='cta_review':
            value={k:dict(verdict='clear',explanation='Offline simulation; independent CTA semantics not verified.')
                   for k in ('facts','premises','early_reveal','repeats_answer','consistency')}
        else:
            raise ValueError('Role not implemented by offline grammar: '+field)
        return result(role,value)


class StagingChoices:
    def __init__(self):
        self.calls=[]

    async def __call__(self,role,payload):
        c=payload['context'];field=role.output_field
        self.calls.append(dict(role=role.role,field=field,scope=payload['scope_id']))
        if field=='environment':
            value=dict(kind='yard' if 'Двор' in c['location']['name'] else 'street',
                       spacing='standard',palette='warm',zones=['entry','path','interaction','exit'])
        elif field=='character':
            # Stable identity-derived palette, not role names or fixture names.
            n=int(sha256(c['entity']['id'].encode()).hexdigest()[:8],16)
            value=dict(rig='sol03_voxel',jacket=['red','blue','green','gold'][n%4],
                       trousers='grey',hair='brown' if n%2 else 'dark',distinguishing_feature='plain')
        elif field=='prop':
            value=dict(kind=c['capability'],color={'door':'brown','car':'gold','watch':'grey','parcel':'brown','curb':'grey'}[c['capability']],profile='standard')
        elif field=='semantic':
            f=c['fragment'];actor,typ,t,r,_,prose=parse_event(f['event']['action'])
            a=dict(action_id=f['id']+'-action',source_fragment_id=f['id'],actor_id=actor,action_type=typ,
                   target_id=t,receiver_id=r,dependencies=[],required=True,description=prose)
            extra=f['event']['action'].split(' | ',1)[0].split(':')[5:]
            if extra:
                clock,count=extra[:2]
                if clock!='-':a['clock_value']=clock[:2]+':'+clock[2:]
                if count!='-':a['repeat_count']=int(count)
            kinds={**dict.fromkeys(c['entity_ids']['actors'],'actor'),**c['capabilities']}
            value_action=derive_rules([a],kinds)[0];value_action.pop('motion')
            value=dict(before=atoms(f['event']['before'],c['entity_ids']['actors'][0]),after=atoms(f['event']['after'],c['entity_ids']['actors'][0]),actions=[value_action])
        elif field=='semantic_audit':
            sem=parent(payload,'semantic')
            actor,typ,t,r,_,_=parse_event(c['fragment']['event']['action'])
            equal=len(sem['actions'])==1 and (actor,typ,t,r)==tuple(sem['actions'][0][k] for k in ('actor_id','action_type','target_id','receiver_id'))
            value=dict(complete=equal,covered_action_ids=[a['action_id'] for a in sem['actions']] if equal else [],
                       omissions=[] if equal else ['Typed clause coverage mismatch'])
        elif field=='animation':
            sem=parent(payload,'semantic');audit=parent(payload,'semantic_audit')
            kinds=dict.fromkeys(c['entity_ids']['actors'],'actor')
            # Motion lookup is derived from the validated action types, not text.
            from .offline import DISPLAY
            for oid in c['entity_ids']['objects']:
                if oid not in kinds and oid in DISPLAY:kinds[oid]=oid
            rows=derive_rules(sem['actions'],kinds)
            valid=audit['complete'] and all(a['motion'] in c['library'] for a in rows)
            value=dict(steps=[dict(action_id=a['action_id'],motion=a['motion'],actor=a['actor_id'],target=a['target_id'],receiver=a['receiver_id']) for a in rows] if valid else [],
                       unsupported=None if valid else dict(action='Typed action',missing='Motion',reason='No validated macro',equivalent='',extension='Calibrate primitive'))
        elif field=='facial':
            actor,typ,_,_,emotion,_=parse_event(c['fragment']['event']['action'])
            value=dict(actors=[dict(actor=a,emotion='afraid' if a==actor and typ=='trip_on' else
                 'joyful' if a==actor and emotion=='радость' else 'embarrassed' if a==actor and emotion=='смущение' else
                 'disappointed' if a==actor and emotion=='грусть' else 'neutral',
                 gaze='down' if a==actor and typ=='observe_prop' else 'interaction',
                 blink='normal',onset='throughout') for a in c['actor_ids']])
        elif field=='camera':
            seq=parent(payload,'animation')['steps']
            a=seq[0];subject=a['target'] if a['motion']=='watch' else a['actor']
            value=dict(subject=subject,scale='medium',angle='front' if c['shot_revision']=='alternate' else 'three_quarter',movement='follow')
        elif field=='lighting':
            value=dict(time='morning',mood='cool' if c['light_revision']=='alternate' else 'warm',key='left',fill='soft')
        else:
            raise ValueError('Unknown staging role: '+field)
        return result(role,value)
