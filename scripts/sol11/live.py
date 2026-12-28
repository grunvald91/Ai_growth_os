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
    with DirectoryLock(args.state/'trial.lock'):
        transport=LiveModelAdapter(SimpleNamespace(xai_base_url=GATEWAY,xai_api_key=os.getenv('SOL07_TEST_KEY','')),
                                  allowed_models=[author,reviewer],max_output_tokens=2048)
        adapter=Bounded(transport,args.state/'requests.json',args.max_calls,
                        digest([brief,assignment,stage_assignment,args.max_calls]))
        scenario=await ScenarioPipeline(args.state/'scenario',adapter,assignments=assignment,max_parallel=2,capability_catalog=planning_catalog()).run(
            tenant_id='public-fixture',project_id='sol11-live',revision=1,brief=brief,evidence=[])
        passport=scenario.get('passport')
        result=dict(mode='real_text_models',stage='scenario',status=scenario['status'],
                    assignments=assignment,staging_assignments=stage_assignment,
                    calls=len(read(adapter.path)['requests']) if adapter.path.exists() else 0,
                    max_calls=args.max_calls,semantic_media='not_run',publish_allowed=False)
        if passport and passport['handoff_ready']:
            staging=await Pipeline(args.state/'staging',adapter,assignments=stage_assignment).run(
                tenant_id='public-fixture',project_id='sol11-live',revision=1,passport=passport)
            result.update(stage='staging',status=staging['status'],calls=len(read(adapter.path)['requests']))
        # Public workflow exposes status/counts only, not provider payloads.
        write(args.out/'live-status.json',result)


if __name__=='__main__':
    p=argparse.ArgumentParser()
    p.add_argument('--description',required=True)
    p.add_argument('--max-calls',type=int,required=True)
    p.add_argument('--state',type=Path,required=True)
    p.add_argument('--out',type=Path,required=True)
    asyncio.run(main(p.parse_args()))
