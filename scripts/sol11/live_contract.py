"""Contract trial: existing strict text gateway -> SOL-07/08 -> SOL-09/10.

All model responses are local fixture choices over httpx.MockTransport.
Optional media uses the same local renderer, local Silero and actual SOL-10
checks as ordinary SOL-11; no real provider or credential is accessed.
"""
from pathlib import Path
from dataclasses import replace
from types import SimpleNamespace
import argparse
import asyncio
import json

import httpx
from app.content.sol06.providers import GATEWAY,PROVIDER,LiveModelAdapter
from app.content.sol07.contracts import PLAN_ROLES,LOCAL_ROLES,AUDIT_ROLES,FACT_ROLES,CTA_ROLES
from app.content.sol07.pipeline import CHECKERS
from app.content.sol08.contracts import ROLES as STAGING
from app.content.sol11.source_roles import ROLES as SOURCE
from app.content.sol11.offline import clauses,make_plan
from app.content.sol11.duration import propose
from app.content.sol11.roles import ScenarioChoices,StagingChoices
from app.content.sol11.pipeline import read,write,deliver_media
from app.content.sol11.modes import Execution
from scripts.sol11.live import run_text_trial
from scripts.sol11.reaccept import DIALOGUE

DESCRIPTION=DIALOGUE.replace('спокойно отвечает: «Понятно»','спокойно отвечает: «Мне грустно»')
AUTHOR='mock-public-author'
REVIEWER='mock-public-independent-reviewer'


class LocalProvider:
    def __init__(self,description,*,author=AUTHOR,review_model=REVIEWER):
        self.description=description
        self.author=author
        self.review_model=review_model
        self.plan=make_plan(description,'auto')
        self.duration=propose(self.plan,'auto')
        rows,names=clauses(description)
        requirements=[]
        self.coverage=[]
        cursor=0
        for i,row in enumerate(rows):
            start=description.index(row.text,cursor)
            end=start+len(row.text)
            source=description[cursor:end]
            cursor=end
            rid=f'r{i+1}'
            requirements.append(dict(id=rid,source=source,actor=names[row.actor],action=row.operation,
                object=row.target,receiver=names.get(row.target_id),repetitions=row.count,
                before=None,after=row.clock,quote=row.quote,emotion=row.emotion,negated=row.negated,status='unresolved'))
            self.coverage.append(dict(requirement_id=rid,event_ids=[a['action_id'] for a in self.plan['actions']
                if a['source']==row.text],status='fulfilled',reason='Public mock role response; not independent semantic evidence'))
        requirements[-1]['source']+=description[cursor:]
        self.analysis=dict(requirements=requirements)
        # Mirror the live host's stable approved quote IDs in the simulator.
        ids={l['id']:f'source-line-{i+1}' for i,l in enumerate(self.plan['lines'])}
        for f in self.plan['outline']['fragments']:
            f['approved_line_ids']=[ids[x] for x in f['approved_line_ids']]
        for l in self.plan['lines']:
            l['id']=ids[l['id']]
        self.scenario=ScenarioChoices(self.plan)
        self.staging=StagingChoices()
        self.calls=[]
        self.roles={c.output_field:c for group in (PLAN_ROLES,LOCAL_ROLES,AUDIT_ROLES,FACT_ROLES,CTA_ROLES,STAGING,SOURCE)
                    for c in group.values()}
        self.stage_fields={c.output_field for c in STAGING.values()}

    async def __call__(self,request):
        assert request.url.host=='api.claudehub.fun'
        wire=json.loads(request.content)
        payload=json.loads(wire['messages'][-1]['content'])
        field=next(iter(wire['response_format']['json_schema']['schema']['properties']))
        cfg=self.roles[field]
        reviewer=field=='audit' or cfg.role=='semantic_auditor' or cfg.role in CHECKERS
        assert wire['model']==(self.review_model if reviewer else self.author)
        self.calls.append(dict(role=cfg.role,field=field,model=wire['model'],scope=payload['scope_id']))
        if field=='analysis':
            assert payload['context']['description']==self.description
            content=json.dumps({'analysis':self.analysis},ensure_ascii=False)
        elif field=='audit':
            assert payload['context']['description']==self.description
            assert payload['context']['analysis']==self.analysis
            content=json.dumps({'audit':{'requirements':self.coverage,'unapproved_events':[]}},ensure_ascii=False)
        else:
            role=replace(cfg,provider=PROVIDER,model=wire['model'])
            adapter=self.staging if field in self.stage_fields else self.scenario
            content=(await adapter(role,payload))['output']
        return httpx.Response(200,json={'model':wire['model'],'choices':[{
            'finish_reason':'stop','message':{'content':content}}]})


async def run_fixture(out,state,model=None):
    out.mkdir(parents=True,exist_ok=True)
    state.mkdir(parents=True,exist_ok=True)
    provider=LocalProvider(DESCRIPTION)
    async with httpx.AsyncClient(base_url=GATEWAY+'/',transport=httpx.MockTransport(provider),
                                 follow_redirects=False,trust_env=False) as client:
        transport=LiveModelAdapter(SimpleNamespace(xai_base_url=GATEWAY,xai_api_key='public-local-mock'),
            allowed_models=[AUTHOR,REVIEWER],max_output_tokens=2048,client=client)
        args=dict(state=state,out=out,transport=transport,author=AUTHOR,reviewer=REVIEWER,max_calls=100,simulated=True)
        status=await run_text_trial(DESCRIPTION,**args)
        assert status['stage']=='assembled' and status['source_contract_covered'],status
        count=len(provider.calls)
        assert count==status['calls']==87,status
        replay=await run_text_trial(DESCRIPTION,**args)
        assert replay==status and len(provider.calls)==count,'replayed provider call'
    inputs=state/'handoff'
    staging=read(inputs/'sol11-live-plan.json')
    bundle=read(inputs/'sol11-live-base-bundle.json')
    passport=staging['passport']
    from scripts.sol09.demo import approved_lines,cue_input
    approved=approved_lines(passport)
    speech=[cue_input(l,approved[l['id']]) for l in bundle['project']['dialogue']['speech']]
    assert [(l['text'],l['emotion']) for l in speech]==[('Понятно','спокойствие'),('Мне грустно','спокойствие')]
    # Public synthetic fixture only: exact artifacts from the private bridge.
    for source,dest in [(state/'source-analysis.json','source-analysis.json'),(state/'source-critic.json','source-critic.json'),
                        (state/'raw-check.json','raw-check.json'),(inputs/'sol11-live-plan.json','typed-plan.json'),
                        (inputs/'sol11-live-base-bundle.json','compiled-bundle.json')]:
        write(out/dest,read(source))
    report=dict(request=DESCRIPTION,mode='strict-local-mock',real_model_calls=0,text_requests=count,
                replay_requests=len(provider.calls)-count,source_critic='simulated',
                calls=provider.calls,stage=status,sol09_speech_input=speech,
                sol10_expected_lines=[dict(id=l['id'],text=l['text'],emotion=l['emotion']) for l in approved.values()])
    if model is not None:
        planned=dict(status='planned',mode='strict-local-mock',real_model_calls=0,semantic_quality_confirmed=False,
                     publish_allowed=False,duration_frames=bundle['project']['frames'],
                     duration_seconds=bundle['project']['frames']/bundle['project']['fps'])
        result=await deliver_media(state=state/'delivery',out=out,name='sol11-live',inputs=inputs,passport=passport,
                    revision=1,model=model,music_enabled=False,duration=provider.duration,planned=planned,
                    execution=Execution())
        write(out/'result.json',result)
        assert result.get('mp4') and result['blocking']==0,result
        timeline=read(out/'media/dialogue/speech-timeline.json')['lines']
        choices=read(out/'media/role-journal.json')['decisions']
        assert [(l['text'],l['emotion']) for l in timeline]==[('Понятно','neutral'),('Мне грустно','neutral')],timeline
        assert all(choices['line-'+l['id']]['emotion']=='neutral' for l in speech)
        report.update(media=result,sol09_delivered_lines=timeline,sol10_report='quality.json')
    write(out/'live-contract.json',report)
    return report


if __name__=='__main__':
    p=argparse.ArgumentParser()
    p.add_argument('--out',type=Path,required=True)
    p.add_argument('--state',type=Path,required=True)
    p.add_argument('--model',type=Path)
    args=p.parse_args()
    asyncio.run(run_fixture(args.out,args.state,args.model))
