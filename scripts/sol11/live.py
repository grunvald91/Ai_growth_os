"""Owner-gated text-model trial and shared locally simulated contract path."""
from __future__ import annotations

import argparse
import asyncio
from dataclasses import replace
import os
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace

from app.content.sol06.engine import JSON_ERROR_CODES
from app.content.sol06.providers import (
    GATEWAY, PROVIDER, LiveModelAdapter, LiveProviderError, safe_provider_diagnostic, valid_model,
)
from app.content.sol07.pipeline import ALL_ROLES, CHECKERS, ScenarioPipeline
from app.content.sol08.contracts import ROLES
from app.content.sol08.pipeline import Pipeline
from app.content.sol11.pipeline import write, read
from app.content.sol11.catalog import planning_catalog
from app.content.sol11.modes import Execution
from app.content.sol11.source_roles import SourcePipeline,project_events,verify_live_handoff
from app.content.sol11.source_guard import scan
from app.content.sol11.handoff import assemble_staging
from app.content.checkpoint_io import DirectoryLock
from app.content.sol06.store import digest


DEFAULT_MODEL_RESERVES = {
    'kimi-2.7': 'kimi-k3',
    'grok-4.7': 'claude-sonnet-5-5',
}
GATEWAY_FAILOVER_STATUSES = {502, 503, 504}


class Bounded:
    """Persist attempted dispatches before sending. Serial transport makes the
    stop/cap global across source, scenario, staging, and critic roles."""
    def __init__(self, adapter, path, limit, identity, model_reserves=None):
        self.adapter=adapter
        self.path=Path(path)
        if type(limit) is not int or not 1<=limit<=100:
            raise ValueError('invalid trial call limit')
        self.limit=limit
        self.identity=identity
        self.model_reserves = dict(model_reserves or {})
        self.lock=asyncio.Lock()

    def ledger(self):
        return read(self.path) if self.path.is_file() else dict(identity=self.identity,requests=[])

    async def __call__(self, role, payload, *, deadline=None):
        async with self.lock:
            ledger=self.ledger()
            if ledger['identity']!=self.identity:
                raise LiveProviderError('different_trial_budget',sent=False)
            if (self.path.parent/'STOP').exists():
                raise LiveProviderError('owner_stop',sent=False)
            if ledger.get('stop_reason') or any(r.get('state')=='reserved' for r in ledger['requests']):
                ledger['stop_reason']=ledger.get('stop_reason') or 'reconciliation_required'
                write(self.path,ledger)
                raise LiveProviderError('reconciliation_required',sent=False)
            primary = role.model
            reserve = self.model_reserves.get(primary)
            already_switched = reserve and any(
                row['model'] == primary and row.get('fallback_to') == reserve
                for row in ledger['requests']
            )
            routes = (primary, reserve) if reserve else (primary,)
            if already_switched:
                routes = (reserve,)
            for model in routes:
                if deadline is not None and time.monotonic()>=deadline:
                    raise LiveProviderError('technical_limit',sent=False)
                if (self.path.parent/'STOP').exists():
                    raise LiveProviderError('owner_stop',sent=False)
                if len(ledger['requests'])>=self.limit:
                    raise LiveProviderError('trial_call_limit',sent=False)
                slot=dict(role=role.role,scope=payload['scope_id'],model=model,state='reserved')
                ledger['requests'].append(slot)
                write(self.path,ledger)
                active_role = role if model == primary else replace(role, model=model)
                attempt_timer = asyncio.timeout(role.timeout_seconds if reserve else None)
                try:
                    if deadline is not None and time.monotonic()>=deadline:
                        raise LiveProviderError('technical_limit',sent=False)
                    async with attempt_timer:
                        reply=await self.adapter(active_role,payload)
                    if attempt_timer.expired():
                        raise TimeoutError()
                except BaseException as exc:
                    known=getattr(exc,'sent',None) is False or getattr(exc,'confirmed_error',None) is True
                    slot['state']='confirmed_error' if known else 'uncertain'
                    diagnostic = exc.diagnostic if isinstance(exc, LiveProviderError) else {}
                    if diagnostic:
                        slot['provider_diagnostic'] = diagnostic
                    if (model == primary and reserve and not attempt_timer.expired()
                            and len(ledger['requests']) < self.limit
                            and diagnostic.get('http_status') in GATEWAY_FAILOVER_STATUSES):
                        slot['fallback_to'] = reserve
                        write(self.path,ledger)
                        continue
                    ledger['stop_reason']='provider_error' if known else 'reconciliation_required'
                    write(self.path,ledger)
                    raise
                slot['state']='returned'
                write(self.path,ledger)
                return reply


def text_assignments(author,reviewer):
    return {
        'scenario':{r:(PROVIDER,reviewer if r in CHECKERS else author) for r in sorted(ALL_ROLES)},
        'staging':{r:(PROVIDER,reviewer if r=='semantic_auditor' else author) for r in sorted(ROLES)},
        'analysis':{'source_analyzer':(PROVIDER,author),'source_plan_auditor':(PROVIDER,reviewer)},
    }


def bind_approved_quotes(analysis):
    """Host-owned exact spoken text and explicit directions, not model prose
    rewriting. Stable ASCII speaker IDs are supplied to the scenario contract."""
    actors={}
    lines=[]
    directions={}
    for req in analysis['requirements']:
        actor=req['actor']
        if actor and actor.casefold() not in actors:
            actors[actor.casefold()]=dict(id=f'actor-{len(actors)+1}',name=actor)
        if req['quote'] is not None:
            if not actor:
                raise ValueError('quoted line speaker unresolved')
            lid=f'source-line-{len(lines)+1}'
            lines.append(dict(id=lid,speaker=actors[actor.casefold()]['id'],text=req['quote']))
            explicit=[e for f in scan(req['source']) for e in f['emotions']]
            if explicit:
                if len(set(explicit))!=1:raise ValueError('ambiguous author direction')
                directions[lid]=explicit[0]
    return lines,list(actors.values()),directions


def trial_reserves(author, reviewer, model_reserves):
    reserves = dict(model_reserves or {})
    models = [author, reviewer, *reserves.values()]
    if reserves and (not set(reserves) <= {author, reviewer} or not all(valid_model(m) for m in models)
                     or len({m.casefold() for m in models}) != len(models)):
        raise ValueError('Author and reviewer routes must use distinct approved models')
    return reserves


def json_errors_by_role(state, assignments):
    models = {role: set() for phase in assignments.values() for role in phase}
    for phase in assignments.values():
        for role, (_, model) in phase.items():
            models[role].add(model)
    findings = {}
    for path in state.rglob('sol06-manifest.json'):
        for row in read(path).get('journal', []):
            role = row.get('role')
            reason = row.get('json_error')
            if (row.get('error') == 'invalid_json' and isinstance(reason, str) and reason in JSON_ERROR_CODES
                    and row.get('model') in models.get(role, ())):
                findings.setdefault(role, set()).add(reason)
    return {role: sorted(reasons) for role, reasons in sorted(findings.items())}


async def run_text_trial(description,*,state,out,transport,author,reviewer,max_calls,simulated=False,
                          model_reserves=None,source_analysis_timeout=None):
    """The CLI supplies an authorized strict adapter; tests supply the same
    adapter through local HTTP MockTransport. State is PRIVATE, out is status-only."""
    if not simulated and (type(max_calls) is not int or not 1<=max_calls<=80):
        raise ValueError('live trial cap must be between 1 and 80 requests')
    state=Path(state);out=Path(out)
    state.mkdir(parents=True,exist_ok=True)
    out.mkdir(parents=True,exist_ok=True)
    assignments=text_assignments(author,reviewer)
    reserves = trial_reserves(author, reviewer, model_reserves)
    brief={'topic':description,'genre':'fiction','duration':'auto'}
    mode='mock_text_models' if simulated else 'real_text_models'
    with DirectoryLock(state/'trial.lock'):
        identity = ['sol11.3-text-v1', brief, assignments, max_calls, mode]
        if reserves:
            identity.append(reserves)
        if source_analysis_timeout is not None:
            identity.append({'source_analysis_timeout_seconds': source_analysis_timeout})
        adapter=Bounded(transport,state/'requests.json',max_calls,digest(identity),reserves)
        execution=Execution('simulated' if simulated else 'live',owner_approved=not simulated,
                            adapters={k:adapter for k in assignments},assignments=assignments)
        source_adapter,source_models=execution.select('analysis',None)
        source=SourcePipeline(state/'source',source_adapter,source_models,analysis_timeout=source_analysis_timeout)
        catalog=planning_catalog()
        result=dict(mode=mode,stage='source_analysis',status='review_required',max_calls=max_calls,
                    assignments=assignments,semantic_media='not_run',publish_allowed=False)
        if source_analysis_timeout is not None:
            result['source_analysis_timeout_seconds'] = source_analysis_timeout
        def finish():
            ledger=adapter.ledger()
            result['calls']=len(ledger['requests'])
            if reserves:
                result['fallbacks'] = [
                    {'role': slot['role'], 'from_model': slot['model'], 'to_model': slot['fallback_to'],
                     **safe_provider_diagnostic(slot.get('provider_diagnostic'))}
                    for slot in ledger['requests'] if 'fallback_to' in slot
                ]
                result['models_confirmed_by_response'] = sorted({
                    slot['model'] for slot in ledger['requests'] if slot['state'] == 'returned'
                })
            if ledger['requests']:
                diagnostic = safe_provider_diagnostic(ledger['requests'][-1].get('provider_diagnostic'))
                if diagnostic:
                    result['provider_diagnostic'] = diagnostic
            result['stop_reason']=ledger.get('stop_reason') or ('owner_stop' if (state/'STOP').exists() else
                'trial_call_limit' if result['calls']>=max_calls else None)
            if ledger['identity'] == adapter.identity:
                errors = json_errors_by_role(state, assignments)
                if errors:
                    result['json_errors_by_role'] = errors
            write(out/'live-status.json',result)
            return result
        # A negative action cannot be staged, even if an author would make the
        # same lexical mistake. Quote-only negation is explicitly not an action.
        try:
            raw=scan(description)
        except ValueError:
            result.update(status='clarification_required',reason='unbalanced_source_quote')
            return finish()
        if any(f['negated'] for f in raw):
            result.update(status='unsupported_capability',reason='negative_staging_unverified')
            return finish()
        inspected=await source.run('source_analyzer',dict(description=description,catalog=catalog),
            tenant='public-fixture',project='sol11-live-analysis',revision=1)
        result['source_analysis_status']=inspected['status']
        if inspected['status']!='complete':
            return finish()
        analysis=inspected['results']['source_analyzer']['analysis']
        write(state/'source-analysis.json',analysis)
        pending=[r for r in analysis['requirements'] if r['status']!='unresolved']
        if pending:
            result.update(status='clarification_required' if any(r['status']=='clarification_required' for r in pending) else 'unsupported_capability')
            return finish()
        try:
            lines,actors,directions=bind_approved_quotes(analysis)
        except ValueError:
            result.update(status='clarification_required',reason='speaker_or_direction')
            return finish()
        brief['approved_lines']=lines
        catalog={**catalog,'source_requirements':analysis,'source_actor_bindings':actors,
                 'source_line_directions':directions}
        scenario_adapter,scenario_models=execution.select('scenario',None)
        scenario=await ScenarioPipeline(state/'scenario',scenario_adapter,assignments=scenario_models,
            max_parallel=2,capability_catalog=catalog).run(
            tenant_id='public-fixture',project_id='sol11-live',revision=1,brief=brief,evidence=[])
        passport=scenario.get('passport')
        result.update(stage='scenario',scenario_status=scenario['status'])
        if not passport or not passport['handoff_ready']:
            return finish()
        write(state/'scenario.json',passport)
        # Exact identity lock for approved quotes, not just matching actor IDs.
        actual={e['id']:e['name'] for e in passport['outline']['entities'] if e['kind']=='actor'}
        if any(actual.get(a['id'],'').casefold()!=a['name'].casefold() for a in actors):
            result.update(status='unresolved',reason='actor_binding_changed')
            return finish()
        staging_adapter,staging_models=execution.select('staging',None)
        staging=await Pipeline(state/'staging',staging_adapter,assignments=staging_models).run(
            tenant_id='public-fixture',project_id='sol11-live',revision=1,passport=passport)
        result.update(stage='staging',staging_status=staging['status'])
        if staging['status']!='planned':
            return finish()
        try:
            projection=project_events(staging,timed=True)
        except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError):
            result.update(status='unresolved',reason='typed_preview_rejected')
            return finish()
        verified=await source.run('source_plan_auditor',dict(description=description,analysis=analysis,**projection),
            tenant='public-fixture',project='sol11-live-audit',revision=1)
        result.update(stage='source_audit',independent_source_audit=verified['status'])
        if verified['status']!='complete':
            return finish()
        coverage=verified['results']['source_plan_auditor']['audit']
        write(state/'source-critic.json',coverage)
        result['source_status_counts']={k:sum(r['status']==k for r in coverage['requirements']) for k in
            ('fulfilled','approved_equivalent','clarification_required','unsupported_capability','unresolved')}
        result['unapproved_events']=len(coverage['unapproved_events'])
        guard=verify_live_handoff(description,analysis,coverage,staging)
        write(state/'raw-check.json',guard)
        result['source_contract_covered']=guard['status']=='fulfilled'
        result['raw_gate_errors']=len(guard['errors'])
        if guard['status']!='fulfilled':
            result.update(status='unresolved')
            return finish()
        # Real text may reach the existing compiler only. No live or paid
        # media generation is enabled; private bundle is not uploaded.
        bundle=assemble_staging(staging,guard,state/'handoff','sol11-live')
        result.update(stage='compiler',compiler_status=bundle['status'])
        if bundle['status']=='assembled':
            result.update(stage='assembled',duration_frames=bundle['project']['frames'],
                          speech_lines=len(bundle['project']['dialogue']['speech']))
        return finish()


async def main(args):
    # Guard before constructing any provider or reading a credential.
    if os.getenv('SOL11_OWNER_APPROVAL')!='ALLOW_PAID_SOL11_TEXT_TRIAL':
        raise SystemExit('Separate owner authorization required')
    author=os.getenv('SOL07_AUTHOR_MODEL','')
    reviewer=os.getenv('SOL07_REVIEW_MODEL','')
    if not valid_model(author) or not valid_model(reviewer) or author==reviewer or not 1<=args.max_calls<=80:
        raise SystemExit('Distinct existing gateway models and bounded call count required')
    reserves = trial_reserves(author, reviewer, {
        model: DEFAULT_MODEL_RESERVES[model] for model in (author, reviewer) if model in DEFAULT_MODEL_RESERVES
    })
    transport=LiveModelAdapter(SimpleNamespace(xai_base_url=GATEWAY,xai_api_key=os.getenv('SOL07_TEST_KEY','')),
                              allowed_models=[author,reviewer,*reserves.values()],max_output_tokens=2048)
    await run_text_trial(args.description,state=args.state,out=args.out,transport=transport,
                         author=author,reviewer=reviewer,max_calls=args.max_calls,model_reserves=reserves,
                         source_analysis_timeout=args.source_analysis_timeout)


if __name__=='__main__':
    p=argparse.ArgumentParser()
    p.add_argument('--description',required=True)
    p.add_argument('--max-calls',type=int,required=True)
    p.add_argument('--source-analysis-timeout', type=int, help='First analysis request timeout in seconds (1–120)')
    p.add_argument('--state',type=Path,required=True)
    p.add_argument('--out',type=Path,required=True)
    asyncio.run(main(p.parse_args()))
