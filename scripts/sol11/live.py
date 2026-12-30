"""Owner-gated future text-model trial. Never imported by offline CI.

Use existing SOL-06 gateway, settings and closed SOL-07/08 contracts. This phase
does not claim multimedia critique or audio/model integration quality.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
from pathlib import Path
from types import SimpleNamespace

from app.content.sol06.providers import GATEWAY, PROVIDER, LiveModelAdapter, valid_model, LiveProviderError
from app.content.sol07.pipeline import ALL_ROLES, CHECKERS, ScenarioPipeline
from app.content.sol08.contracts import ROLES
from app.content.sol08.pipeline import Pipeline
from app.content.sol11.pipeline import write, read
from app.content.sol11.catalog import planning_catalog
from app.content.sol11.modes import Execution
from app.content.sol11.source_roles import SourcePipeline,project_events
from app.content.checkpoint_io import DirectoryLock
from app.content.sol06.store import digest


class Bounded:
    def __init__(self, adapter, path, limit, identity):
        self.adapter=adapter
        self.path=path
        self.limit=limit
        self.identity=identity
        self.lock=asyncio.Lock()

    async def __call__(self, role, payload):
        async with self.lock:
            ledger=read(self.path) if self.path.is_file() else dict(identity=self.identity,requests=[])
            if ledger['identity']!=self.identity:
                raise LiveProviderError('different_trial_budget',sent=False)
            if len(ledger['requests'])>=self.limit:
                raise LiveProviderError('trial_call_limit',sent=False)
            # Charge a slot before delivery. No replay of an uncertain transport.
            ledger['requests'].append(dict(role=role.role,scope=payload['scope_id'],model=role.model))
            write(self.path,ledger)
        return await self.adapter(role,payload)


async def main(args):
    # This guard is checked before constructing a provider or reading a key.
    if os.getenv('SOL11_OWNER_APPROVAL')!='ALLOW_PAID_SOL11_TEXT_TRIAL':
        raise SystemExit('Separate owner authorization required')
    author=os.getenv('SOL07_AUTHOR_MODEL','')
    reviewer=os.getenv('SOL07_REVIEW_MODEL','')
    if not valid_model(author) or not valid_model(reviewer) or author==reviewer or not 1<=args.max_calls<=100:
        raise SystemExit('Distinct existing gateway models and bounded call count required')
    args.state.mkdir(parents=True,exist_ok=True)
    args.out.mkdir(parents=True,exist_ok=True)
    brief={'topic':args.description,'genre':'fiction','duration':'auto'}
    assignment={r:(PROVIDER,reviewer if r in CHECKERS else author) for r in ALL_ROLES}
    stage_assignment={r:(PROVIDER,reviewer if r=='semantic_auditor' else author) for r in ROLES}
    source_assignment={'source_analyzer':(PROVIDER,author),'source_plan_auditor':(PROVIDER,reviewer)}
    with DirectoryLock(args.state/'trial.lock'):
        transport=LiveModelAdapter(SimpleNamespace(xai_base_url=GATEWAY,xai_api_key=os.getenv('SOL07_TEST_KEY','')),
                                  allowed_models=[author,reviewer],max_output_tokens=2048)
        adapter=Bounded(transport,args.state/'requests.json',args.max_calls,
                        digest([brief,assignment,stage_assignment,source_assignment,args.max_calls]))
        execution=Execution('live',owner_approved=True,adapters={'analysis':adapter,'scenario':adapter,'staging':adapter},
                            assignments={'analysis':source_assignment,'scenario':assignment,'staging':stage_assignment})
        source_adapter,source_models=execution.select('analysis',None)
        source=SourcePipeline(args.state/'source',source_adapter,source_models)
        catalog=planning_catalog()
        inspected=await source.run('source_analyzer',dict(description=args.description,catalog=catalog),
            tenant='public-fixture',project='sol11-live-analysis',revision=1)
        result=dict(mode='real_text_models',stage='source_analysis',status=inspected['status'],
                    calls=len(read(adapter.path)['requests']) if adapter.path.exists() else 0,max_calls=args.max_calls,semantic_media='not_run',publish_allowed=False)
        if inspected['status']!='complete':
            write(args.out/'live-status.json',result)
            return
        analysis=inspected['results']['source_analyzer']['analysis']
        pending=[r for r in analysis['requirements'] if r['status']!='unresolved']
        if pending:
            result.update(status='clarification_required' if any(r['status']=='clarification_required' for r in pending) else 'unsupported_capability')
            write(args.out/'live-status.json',result)
            return
        catalog={**catalog,'source_requirements':analysis}
        scenario_adapter,scenario_models=execution.select('scenario',None)
        scenario=await ScenarioPipeline(args.state/'scenario',scenario_adapter,assignments=scenario_models,max_parallel=2,capability_catalog=catalog).run(
            tenant_id='public-fixture',project_id='sol11-live',revision=1,brief=brief,evidence=[])
        passport=scenario.get('passport')
        result=dict(mode='real_text_models',stage='scenario',status=scenario['status'],
                    assignments=assignment,staging_assignments=stage_assignment,
                    calls=len(read(adapter.path)['requests']) if adapter.path.exists() else 0,
                    max_calls=args.max_calls,semantic_media='not_run',publish_allowed=False)
        if passport and passport['handoff_ready']:
            staging_adapter,staging_models=execution.select('staging',None)
            staging=await Pipeline(args.state/'staging',staging_adapter,assignments=staging_models).run(
                tenant_id='public-fixture',project_id='sol11-live',revision=1,passport=passport)
            result.update(stage='staging',status=staging['status'],calls=len(read(adapter.path)['requests']))
            if staging['status']=='planned':
                verified=await source.run('source_plan_auditor',dict(description=args.description,analysis=analysis,**project_events(staging)),
                    tenant='public-fixture',project='sol11-live-audit',revision=1)
                result.update(stage='source_audit',status='review_required',calls=len(read(adapter.path)['requests']),
                              independent_source_audit=verified['status'])
                if verified['status']=='complete':
                    coverage=verified['results']['source_plan_auditor']['audit']
                    result['source_status_counts']={k:sum(r['status']==k for r in coverage['requirements']) for k in
                        ('fulfilled','approved_equivalent','clarification_required','unsupported_capability','unresolved')}
                    result['unapproved_events']=len(coverage['unapproved_events'])
                    result['source_contract_covered']=not coverage['unapproved_events'] and all(
                        r['status'] in ('fulfilled','approved_equivalent') for r in coverage['requirements'])
        # Public workflow exposes status/counts only, not provider payloads.
        write(args.out/'live-status.json',result)


if __name__=='__main__':
    p=argparse.ArgumentParser()
    p.add_argument('--description',required=True)
    p.add_argument('--max-calls',type=int,required=True)
    p.add_argument('--state',type=Path,required=True)
    p.add_argument('--out',type=Path,required=True)
    asyncio.run(main(p.parse_args()))
