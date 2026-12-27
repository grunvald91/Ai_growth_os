"""Synthetic *role choices*, never prepared SOL-02 projects or neural generation."""
from __future__ import annotations
import argparse
import asyncio
import json
from pathlib import Path
from copy import deepcopy
from app.content.sol07.pipeline import ScenarioPipeline
from app.content.sol08.pipeline import Pipeline
from scripts.sol07.fixtures import FixtureAdapter, not_today, courier, line
from scripts.sol08.semantic_fixtures import (semantic_reply, audit_reply, MOTIONS, homecoming, homecoming_inside_close, courier_cta, PARAPHRASES, COMPOUND, phrased)


class SyntheticRoles:
    def __init__(self):
        self.calls=[]

    async def __call__(self,role,payload):
        ctx=payload['context'];field=role.output_field;oid=payload['scope_id']
        self.calls.append({'role':role.role,'scope':oid,'field':field})
        if field=='environment':
            value={'kind':'yard' if 'Двор' in ctx['location']['name'] else 'street',
                   'spacing':'standard','palette':'warm','zones':['entry','path','interaction','exit']}
        elif field=='character':
            value={'rig':'sol03_voxel','jacket':'blue' if 'Курьер' in ctx['entity']['name'] else
                   'green' if 'Получатель' in ctx['entity']['name'] else 'red',
                   'trousers':'grey','hair':'brown' if 'Получатель' in ctx['entity']['name'] else 'dark',
                   'distinguishing_feature':'badge' if 'Курьер' in ctx['entity']['name'] else 'plain'}
        elif field=='prop':
            value={'kind':ctx['capability'],'color':{'door':'brown','car':'gold','watch':'grey','parcel':'brown','curb':'grey'}[ctx['capability']],
                   'profile':'standard'}
        elif field=='semantic':
            value=semantic_reply(ctx)
        elif field=='semantic_audit':
            sem=next(v['semantic'] for v in payload['dependencies'].values() if 'semantic' in v)
            value=audit_reply(ctx,sem)
        elif field=='animation':
            sem=next(v['semantic'] for v in payload['dependencies'].values() if 'semantic' in v)
            audit=next(v['semantic_audit'] for v in payload['dependencies'].values() if 'semantic_audit' in v)
            missing=next((x for x in sem['actions'] if x['action_type'] not in MOTIONS),None)
            steps=[{'action_id':x['action_id'],'motion':MOTIONS[x['action_type']],
                    'actor':x['actor_id'],'target':x['target_id'],'receiver':x['receiver_id']}
                   for x in sem['actions']] if audit['complete'] and not missing else []
            value={'steps':steps,'unsupported':None if steps else {'action':missing['description'] if missing else 'semantic audit',
                'missing':'motion' if missing else 'semantic coverage','reason':'No supported primitive or incomplete semantic audit',
                'equivalent':'','extension':'Add validated motion primitive or correct semantic coverage'}}
        elif field=='facial':
            reaction=ctx['fragment']['event']['result'].casefold()
            emotion='disappointed' if any(x in reaction for x in ('смиряется','неподвижной')) else 'afraid' if 'равновесие' in reaction or 'воздухе' in reaction else 'surprised' if any(x in reaction for x in ('опоздание','посылка спасена')) else 'neutral'
            value={'actors':[{'actor':a,'emotion':emotion,'gaze':'interaction','blink':'normal','onset':'after_cause'} for a in ctx['actor_ids']]}
        elif field=='camera':
            seq=next(iter(payload['dependencies'].values()))['animation']['steps']
            subject=ctx['actor_ids'][0]
            if any(x['motion']=='watch' for x in seq):subject=next(x['target'] for x in seq if x['motion']=='watch')
            elif any(x['motion'] in ('exit','enter','open','close') for x in seq):subject=next(x['target'] for x in seq if x['motion'] in ('exit','enter','open','close'))
            value={'subject':subject,'scale':'wide' if ctx['shot_revision']=='alternate' else 'medium',
                   'angle':'front' if ctx['shot_revision']=='alternate' else 'three_quarter',
                   'movement':'follow'}
        elif field=='lighting':
            value={'time':'morning','mood':'cool' if ctx['light_revision']=='alternate' else 'warm',
                   'key':'right' if ctx['light_revision']=='alternate' else 'left','fill':'soft'}
        else:
            raise AssertionError(field)
        return {'model':role.model,'provider':role.provider,'output':json.dumps({field:value},ensure_ascii=False)}


def write(path,value):
    path.write_text(json.dumps(value,ensure_ascii=False,indent=2)+'\n')


async def source(root,maker):
    c=maker()
    out=await ScenarioPipeline(root,FixtureAdapter(c)).run(tenant_id='public-fixture',project_id=c['name'],
        revision=1,brief=c['brief'],evidence=c['sources'])
    assert out['status']=='complete' and out['passport']['handoff_ready']
    return c['name'],out['passport']


LONG_CTA = ('Если тебе нравятся такие короткие истории, подпишись на канал, поставь лайк '
            'и напиши в комментариях, что бы ты сделал на месте нашего героя в такой ситуации.')


def timing_fixture(name, words, *, duration='auto', sequential=False):
    def make():
        c=courier(duration)
        c['name']=name
        # The 26-word case is the exact user-provided reproduction. Shorter
        # prefixes are synthetic boundary samples of the same word estimator.
        cta=LONG_CTA if words==26 else ' '.join(LONG_CTA.split()[:words]).rstrip(',')+'.'
        c['brief'].update(cta_position='middle',cta=cta)
        if sequential:
            row=c['local']['s5']
            first=row['dialogue']['lines'][0]
            first.update(pace='slow',pauses=[{'after_word':1,'ms':750}])
            second=line('s5',2,'Спасибо за доставку!',speaker='customer')
            row['dialogue']['lines'].append(second)
            row['scene']['speech_ids'].append(second['id'])
        return c
    return make


async def timing_regressions(state,out):
    presets=[(f'cta-{words}',words,{}) for words in (10,20,23,24,26)]
    presets.extend([('fixed-fit',23,{'duration':30}),
                    ('fixed-conflict',26,{'duration':30}),
                    ('sequence-pauses',26,{'sequential':True})])
    plans={}
    for name,words,options in presets:
        _,passport=await source(state/'source',timing_fixture(name,words,**options))
        adapter=SyntheticRoles()
        plan=await Pipeline(state/'staging',adapter).run(tenant_id='public-fixture',project_id='courier',
            revision=5+len(plans),passport=passport)
        assert plan['status']=='planned',plan.get('unsupported')
        if not options.get('sequential'):
            assert not adapter.calls,(name,adapter.calls)
        plans[name]={k:v for k,v in plan.items() if k!='run'}
    write(out/'timing-regression-inputs.json',plans)


async def main(state,out):
    out.mkdir(parents=True,exist_ok=True)
    for maker in (not_today,courier,homecoming):
        name,p=await source(state/'source',maker)
        adapter=SyntheticRoles();runner=Pipeline(state/'staging',adapter)
        args=dict(tenant_id='public-fixture',project_id=name,passport=p)
        normal=await runner.run(**args,revision=1)
        assert normal['status']=='planned',normal.get('unsupported') or normal.get('run',{}).get('steps')
        initial_calls=list(adapter.calls);n=len(adapter.calls)
        replay=await Pipeline(state/'staging',adapter).run(**args,revision=1)
        assert replay['roles']==normal['roles'] and len(adapter.calls)==n
        camera=await runner.run(**args,revision=2,camera_edits={'s1':'alternate'})
        camera_calls=adapter.calls[n:];n=len(adapter.calls)
        assert [x['role'] for x in camera_calls]==['camera_operator'],camera_calls
        light=await runner.run(**args,revision=3,camera_edits={'s1':'alternate'},light_edits={p['outline']['fragments'][0]['location']:'alternate'})
        light_calls=adapter.calls[n:]
        assert [x['role'] for x in light_calls]==['lighting_designer'],light_calls
        for label,plan in [('base',normal),('camera',camera),('light',light)]:
            write(out/(name+'-'+label+'-plan.json'),{k:v for k,v in plan.items() if k!='run'})
        write(out/(name+'-calls.json'),{'mode':'synthetic_role_choices','initial':initial_calls,
            'repeat_calls':0,'camera_edit':camera_calls,'light_edit':light_calls,'steps':normal['run']['steps']})
        write(out/(name+'-sol07.json'),p)
    name,p=await source(state/'source',homecoming_inside_close)
    door_plan=await Pipeline(state/'staging',SyntheticRoles()).run(tenant_id='public-fixture',project_id=name,revision=1,passport=p)
    assert door_plan['status']=='planned',door_plan.get('unsupported')
    write(out/'door-inside-close-plan.json',{k:v for k,v in door_plan.items() if k!='run'})
    name,p=await source(state/'source',courier_cta)
    adapter=SyntheticRoles()
    plan=await Pipeline(state/'staging',adapter).run(tenant_id='public-fixture',project_id='courier',revision=4,passport=p)
    assert plan['status']=='planned' and not adapter.calls,(plan.get('unsupported'),adapter.calls)
    write(out/'courier-cta-plan.json',{k:v for k,v in plan.items() if k!='run'})
    write(out/'courier-cta-cache.json',{'additional_role_calls':len(adapter.calls)})
    await timing_regressions(state,out)
    for i,phrase in enumerate(PARAPHRASES):
        name,p=await source(state/'source',phrased(phrase,'paraphrase-'+str(i+1)))
        result=await Pipeline(state/'staging',SyntheticRoles()).run(tenant_id='public-fixture',project_id=name,revision=1,passport=p)
        assert result['status']=='planned',result.get('unsupported')
        write(out/(name+'-plan.json'),{k:v for k,v in result.items() if k!='run'})
    name,p=await source(state/'source',phrased(COMPOUND,'unsupported-compound'))
    result=await Pipeline(state/'staging',SyntheticRoles()).run(tenant_id='public-fixture',project_id=name,revision=1,passport=p)
    assert result['status']=='unsupported' and any(x['action']=='сальто' for x in result['unsupported'])
    write(out/'unsupported.json',result['unsupported'])
    write(out/'manual-interventions.json',{'project_edits':[], 'synthetic_roles':'Human-prepared bounded choices; no model generation or hand-authored final project.',
        'limitations':['Only calibrated outdoor constructors and motion vocabulary; other actions/locations return unsupported.',
                       'Facial performance is silent and approximate; no speech synthesis.',
                       'Geometry and camera trace checks are not a complete physical simulator or independent visual review.']})


if __name__=='__main__':
    a=argparse.ArgumentParser();a.add_argument('--state',type=Path,required=True);a.add_argument('--out',type=Path,required=True)
    args=a.parse_args();asyncio.run(main(args.state,args.out))
