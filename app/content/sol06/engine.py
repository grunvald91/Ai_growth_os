"""Bounded deterministic DAG execution; models only contribute validated role output."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone
import json
from pathlib import Path
import time
from uuid import uuid4

from .contracts import ROLES, validate_result
from .projection import PassportProjection
from .retention import compact
from .store import ProjectStore, StaleRevision, digest, encode, key

ROOT=Path(__file__).resolve().parents[3]
MAX_STEPS=64
OK={'complete','cached'}


@dataclass(frozen=True)
class Step:
    id: str
    role: str
    item_id: str
    depends_on: tuple[str,...]=()


class ProviderUnavailable(RuntimeError):
    """Transient, authoritative preflight failure: no external request was sent."""
    sent=False
    retryable=False
    code='provider_unavailable'


class RunCancelled(Exception):
    pass


class RuntimeLimit(Exception):
    pass


JSON_ERROR_CODES = frozenset({
    'output_type', 'output_size', 'duplicate_key', 'non_finite_number',
    'markdown_fence', 'trailing_data', 'syntax_error', 'invalid_encoding',
    'nesting_limit', 'invalid_value',
})
OUTPUT_ERROR_CODES = frozenset({
    'invalid_source_schema', 'invalid_source_coverage', 'invalid_source_quote', 'lost_negation',
    'lost_explicit_emotion', 'lost_clock_value', 'lost_repeat_count', 'lost_explicit_subject',
    'missing_or_reordered_requirement', 'unverified_negative_action', 'invalid_event_link',
    'unaccounted_plan_event', 'invalid_source_event_evidence',
})


class StrictJSONError(ValueError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def strict_json(raw):
    if not isinstance(raw,str):
        raise StrictJSONError('output_type', 'output type')
    if not 1<=len(raw.encode())<=12_000:
        raise StrictJSONError('output_size', 'output size')
    def unique(pairs):
        result={}
        for name,value in pairs:
            if name in result:raise StrictJSONError('duplicate_key', 'duplicate JSON key')
            result[name]=value
        return result
    def invalid(_):
        raise StrictJSONError('non_finite_number', 'non-finite JSON')
    return json.loads(raw,object_pairs_hook=unique,parse_constant=invalid)


def json_error_code(raw, error):
    """Classify a parse failure without storing any content or exception text."""
    if isinstance(error, StrictJSONError):
        return error.code
    if isinstance(error, json.JSONDecodeError):
        if raw.lstrip().startswith('```'):
            return 'markdown_fence'
        return 'trailing_data' if error.msg == 'Extra data' else 'syntax_error'
    if isinstance(error, UnicodeError):
        return 'invalid_encoding'
    if isinstance(error, RecursionError):
        return 'nesting_limit'
    return 'invalid_value'


def _restricted(value, depth=0):
    """No entire passport, conversation, credentials or deeply nested context values."""
    if depth>7:
        return False
    if type(value) is dict:
        deny={'history','messages','conversation','credentials','secrets','password','api_key','passport'}
        if set(value)&deny or {'world','staging','camera'}<=set(value):
            return False
        return len(value)<=28 and all(_restricted(x,depth+1) for x in value.values())
    if type(value) is list:
        return len(value)<=32 and all(_restricted(x,depth+1) for x in value)
    return type(value) is not str or len(value)<=3200


def _token_counts(value):
    if type(value) is not dict:
        return None
    observed={k: v for k,v in value.items()
              if k in ('input_tokens','output_tokens') and type(v) is int and 0<=v<=10_000_000}
    return observed or None


def _record_attempt(operation, **fields):
    """Durable last outcome of every used attempt (at most three)."""
    operation.update(**fields)
    if operation.get('error') != 'invalid_json' or operation.get('json_error') is None:
        operation.pop('json_error', None)
    if operation.get('error') != 'invalid_output' or operation.get('output_error') is None:
        operation.pop('output_error', None)
    number=operation['attempt']
    if number:
        row=operation.setdefault('history',{}).setdefault(str(number),{})
        row.update({name:operation.get(name) for name in
                    ('state','outcome','error','payload_hash','started_at','started_revision')})
        for field in ('json_error', 'output_error'):
            if field in operation:
                row[field] = operation[field]
            else:
                row.pop(field, None)


async def compile_passport(passport, selected):
    data=encode({'passport':passport,'selected':selected})
    if type(passport) is not dict or len(data)>175_000:
        raise ValueError('expected bounded SOL-02 document')
    p=await asyncio.create_subprocess_exec('node',str(ROOT/'scripts/sol06/passport.mjs'),
        stdin=asyncio.subprocess.PIPE,stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.PIPE)
    try:
        out,_=await asyncio.wait_for(p.communicate(data),6)
    except BaseException:
        if p.returncode is None:
            p.kill()
            await p.wait()
        raise
    if p.returncode!=0 or len(out)>2_000_000:
        raise ValueError('SOL-02 rejected the passport')
    return json.loads(out)


def validate_graph(steps):
    if not 1<=len(steps)<=MAX_STEPS:
        raise ValueError('invalid number of tasks')
    plan={}
    for s in steps:
        key(s.id);key(s.role);key(s.item_id)
        if s.id in plan or len(s.depends_on)>12 or len(set(s.depends_on))!=len(s.depends_on):
            raise ValueError('duplicate task or dependency')
        plan[s.id]=s
    if any(d not in plan for s in steps for d in s.depends_on):
        raise ValueError('unknown dependency')
    seen=set()
    while len(seen)<len(plan):
        ready={s.id for s in steps if s.id not in seen and set(s.depends_on)<=seen}
        if not ready:
            raise ValueError('cyclic dependency')
        seen|=ready
    return plan


def _ids(world,scope,project_id):
    aliases={'actor':'character','prop':'object','shot':'scene','entity':'object','item':'object',
             'sound':'sound_event','event':'sound_event','sound-event':'sound_event'}
    scope=aliases.get(scope,scope)
    return {project_id} if scope=='project' else set(world['ids'].get(scope,[]))


class Orchestrator:
    def __init__(self,root,adapter,roles=ROLES,max_parallel=3,max_calls=100,run_timeout=120,*,domain=None):
        if type(max_parallel) is not int or not 1<=max_parallel<=12:
            raise ValueError('invalid concurrency limit')
        if type(max_calls) is not int or not 1<=max_calls<=192:
            raise ValueError('invalid call limit')
        if type(run_timeout) not in (int,float) or not .1<=run_timeout<=900:
            raise ValueError('invalid run deadline')
        self.root=Path(root)
        self.adapter=adapter
        self.roles=dict(roles)
        self.domain=domain  # trusted host-side projection/validation, never provider data
        self.max_parallel=max_parallel
        self.max_calls=max_calls
        self.run_timeout=run_timeout
        self._loop=None
        self._slots=None
        self._inflight_runs=0
        self._quarantined=False

    def cancel(self,tenant_id,project_id,revision):
        ProjectStore(self.root,tenant_id,project_id).cancel(revision)

    def resolve_operation(self, *, tenant_id, project_id, operation_id, resolution):
        """Trusted operator entry point; no provider call and no attempt reset.

        'confirmed_not_completed' requires independent provider reconciliation.
        Use 'abandon' if no retry is appropriate. This is not a model action.
        """
        if resolution not in ('confirmed_not_completed','abandon'):
            raise ValueError('unknown operator resolution')
        store=ProjectStore(self.root,tenant_id,project_id)
        with store.lock():
            state=store.read()
            op=state['operations'].get(operation_id)
            if op is None or op['state'] not in ('running','uncertain') or op['provider']=='stub':
                raise ValueError('operation is not an unresolved live call')
            op['resolution']=resolution
            retry=resolution=='confirmed_not_completed' and op['attempt']<op['limit']
            op['state']='retry' if retry else 'terminal'
            op['error']=('operator_confirmed_no_result' if retry else 'attempts_exhausted'
                         if resolution=='confirmed_not_completed' else 'operator_abandoned')
            op['resolved_at']=datetime.now(timezone.utc).isoformat()
            store.save(state)

    async def run(self,*,tenant_id,project_id,revision,passport,steps,inputs,approvals=None):
        store=ProjectStore(self.root,tenant_id,project_id)
        if type(revision) is not int or not 1<=revision<=2**31-1:
            raise ValueError('invalid revision')
        loop=asyncio.get_running_loop()
        if self._loop is not loop:
            if self._inflight_runs:
                raise RuntimeError('use one event loop per worker')
            self._loop=loop
            self._slots=asyncio.Semaphore(self.max_parallel)
        self._inflight_runs+=1
        try:
            with store.lock():
                return await self._run(store,revision,passport,tuple(steps),inputs,approvals or {})
        finally:
            self._inflight_runs-=1

    async def _run(self,store,revision,passport,steps,inputs,approvals):
        tenant,project=store.identity
        state=store.read()
        if revision<state['revision']:
            raise StaleRevision('older project revision')
        plan=validate_graph(steps)
        if type(inputs) is not dict or set(inputs)-set(plan):
            raise ValueError('unknown input task')
        if type(approvals) is not dict or len(encode(approvals))>16_000:
            raise ValueError('invalid approvals snapshot')
        if len(encode(inputs))>200_000:
            raise ValueError('input payload too large')
        # Freeze caller-owned structures before awaiting.
        frozen=json.loads(encode({'passport':passport,'inputs':inputs,'approvals':approvals}))
        if type(frozen['passport']) is not dict:
            raise ValueError('expected bounded SOL-02 document')
        if self.domain is None:
            try:
                projection=PassportProjection(frozen['passport'])
                world=await compile_passport(frozen['passport'],projection.selection(steps,self.roles))
            except (KeyError,AttributeError,TypeError) as error:
                raise ValueError('SOL-02 rejected the passport') from error
            data=world.pop('projections')
        else:
            world,projection,data=await self.domain.prepare(frozen['passport'],steps,self.roles)
        contexts={}
        addresses={}
        outputs=set()
        for s in steps:
            role=self.roles.get(s.role)
            allowed = _ids(world,role.item_scope,project) if role is not None else set()
            if s.role=='character_designer':
                allowed&=_ids(world,'character',project)
            elif s.role=='prop_designer':
                allowed-=_ids(world,'character',project)
            if s.role=='animator':
                allowed|=_ids(world,'action',project)
            if s.role=='sound_designer':
                allowed|=_ids(world,'sound_event',project)
            if role is None or s.item_id not in allowed:
                raise ValueError(f'unknown role or scope for {s.id}')
            if type(role.retries) is not int or not 0<=role.retries<=2 or type(role.timeout_seconds) not in (float,int) or not 0<role.timeout_seconds<=120:
                raise ValueError('role call limits invalid')
            fields=frozen['inputs'].get(s.id,{})
            if type(fields) is not dict or set(fields)-set(role.context_fields) or not _restricted(fields) or len(encode(fields))>12_000:
                raise ValueError(f'{s.id}: context outside role allowlist')
            contexts[s.id]=projection.context(s,role,fields,data)
            addresses[s.id]=digest([s.id,s.role,s.item_id])
            address=role.output_field,s.item_id
            if address in outputs:
                raise ValueError('duplicate output ownership')
            outputs.add(address)
        spec={**frozen,'graph':[{'id':s.id,'role':s.role,'item':s.item_id,'deps':s.depends_on} for s in steps]}
        if self.domain is not None:
            spec['domain']=self.domain.version
        signature=digest(spec)
        if revision==state['revision'] and state.get('input_signature')!=signature:
            raise StaleRevision('a revision cannot be changed in place')
        if revision>state['revision']:
            if 'retained_result_keys' in frozen['approvals']:
                pins=frozen['approvals']['retained_result_keys']
                if (type(pins) is not list or any(type(k) is not str or k not in state['cache'] for k in pins)
                        or len(set(pins))!=len(pins)):
                    raise ValueError('unknown approved result key')
                state['pins']=pins
            state.update(revision=revision,input_signature=signature,passport=frozen['passport'],
                         world=world,approvals=frozen['approvals'],calls=0,
                         heads={k:v for k,v in state['heads'].items() if k in addresses.values()})
            if not compact(state):
                raise ValueError('protected checkpoint exceeds manifest capacity')
            store.save(state)
        deadline=time.monotonic()+self.run_timeout
        serial=uuid4().hex
        rows={}
        results={}
        digests={}
        in_flight=0

        def write_event(step,role,status,*,attempt=0,reason=None,seconds=0,tokens=None,cache_key=None,
                        operation_id=None,payload_hash=None,outcome=None,model=None,json_error=None,output_error=None):
            row=dict(run_id=serial,tenant_id=tenant,project_id=project,revision=revision,
                     step=step.id,role=role.role,item_id=step.item_id,provider=role.provider,model=model or role.model,
                     instruction_version=role.version,dependencies=list(step.depends_on),input_hash=cache_key,
                     attempt=attempt,status=status,seconds=round(seconds,6),error=reason,tokens=tokens,
                     operation_id=operation_id,payload_hash=payload_hash,outcome=outcome)
            if reason == 'invalid_json' and isinstance(json_error, str) and json_error in JSON_ERROR_CODES:
                row['json_error'] = json_error
            if reason == 'invalid_output' and isinstance(output_error, str) and output_error in OUTPUT_ERROR_CODES:
                row['output_error'] = output_error
            state['journal']=(state['journal']+[row])[-512:]
            store.save(state, trim_journal=True)
            return row

        async def bounded_call(role,payload,reserve):
            now=time.monotonic()
            if now>=deadline:
                raise RuntimeLimit()
            if store.cancelled(revision):
                raise RunCancelled()
            # A routed adapter bounds each model attempt separately. The
            # orchestrator still owns the deadline and cancels the entire call.
            normalize = role.role in getattr(self.adapter, 'normalization_roles', ())
            windows = 1 + bool(reserve) + normalize
            until=min(deadline,now+role.timeout_seconds*windows)
            request = self.adapter(role,payload,deadline=until) if windows > 1 else self.adapter(role,payload)
            sub=asyncio.create_task(request)
            try:
                while not sub.done():
                    if store.cancelled(revision):
                        raise RunCancelled()
                    n=until-time.monotonic()
                    if n<=0:
                        if time.monotonic()>=deadline:
                            raise RuntimeLimit()
                        raise TimeoutError()
                    await asyncio.wait({sub},timeout=min(n,.025))
                if store.cancelled(revision):
                    raise RunCancelled()
                return sub.result()
            finally:
                if not sub.done():
                    sub.cancel()
                    done,_=await asyncio.wait({sub},timeout=.1)
                    if not done:
                        # Keep this worker fail-closed if a transport violates the cancellation contract.
                        # The orphan cannot write, and no new provider calls start on this worker.
                        self._quarantined=True
                        sub.add_done_callback(lambda future: None if future.cancelled() else future.exception())
                    elif not sub.cancelled():
                        sub.exception()

        async def perform(s):
            nonlocal in_flight
            role=self.roles[s.role]
            reserve = getattr(self.adapter, 'model_reserves', {}).get(role.model)
            allowed_models = (role.model, reserve) if reserve else (role.model,)
            address=addresses[s.id]
            visible=[d for d in s.depends_on if self.roles[plan[d].role].output_field in role.context_fields]
            req={'scope_id':s.item_id,'context':contexts[s.id],
                 'allowed_actions':list(role.allowed_actions),
                 'dependencies':{d:results[d] for d in visible}}
            if len(encode(req))>46_000:
                return write_event(s,role,'failed',reason='context_too_large')
            fingerprints={d:digests[d] for d in s.depends_on}
            request_identity = [role.version, role.instruction, role.model, role.provider, role.response_schema, req]
            if reserve:
                request_identity.append(reserve)
            request_hash=digest(request_identity)
            operation_id=digest([address,request_hash])
            cache_key=digest(['sol06-cache-v2',operation_id,fingerprints])
            def event(status, **fields):
                return write_event(s,role,status,cache_key=cache_key,operation_id=operation_id,**fields)
            def accept(value):
                if self.domain is not None:
                    return self.domain.accept(role,value,s,contexts[s.id],req['dependencies'])
                scoped_ids=set(world['ids']['object'])
                checked=validate_result(role,value,scoped_ids,s.item_id)
                return value if checked is None else checked
            hit=state['cache'].get(cache_key)
            if hit is not None:
                if digest(hit['value'])!=hit['result_hash'] or hit.get('model', role.model) not in allowed_models:
                    return event('failed',reason='corrupt_cache')
                try:
                    value=accept(hit['value'])
                except (ValueError,TypeError):
                    return event('failed',reason='invalid_cache')
                results[s.id]=value;digests[s.id]=cache_key
                hit['touched']=revision
                state['heads'][address]=cache_key
                return event('cached',outcome='succeeded',model=hit.get('model'))
            if address in state['legacy_guards']:
                return event('blocked',reason='legacy_operation_requires_reconciliation')
            checkpoint=state['operations'].get(operation_id,{'attempt':0,'state':'new',
                    'address':address,'request_hash':request_hash,'provider':role.provider,
                    'step':s.id,'role':s.role,'scope':s.item_id,'model':role.model,
                    'limit':1+role.retries,'dependencies':fingerprints})
            used=checkpoint['attempt']
            if checkpoint['state']=='running':
                _record_attempt(checkpoint, state='retry' if role.provider=='stub' else 'uncertain',
                                  outcome='unknown',
                                  error='missing_completion' if role.provider=='stub' else 'unknown_provider_outcome')
                event('interrupted',attempt=used,reason=checkpoint['error'],outcome='unknown')
            max_attempts=min(checkpoint['limit'],1+role.retries)
            # Migrate only the old, definitive pre-dispatch failure. Do not
            # reinterpret any ambiguous send or reset the remaining budget.
            if (checkpoint['state']=='terminal' and checkpoint.get('error')==ProviderUnavailable.code
                    and 'outcome' not in checkpoint and used<max_attempts):
                _record_attempt(checkpoint,state='unavailable',outcome='not_sent')
            if checkpoint['state'] in ('terminal','uncertain'):
                return event('failed',attempt=used,reason=checkpoint.get('error'),
                             outcome=checkpoint.get('outcome'),json_error=checkpoint.get('json_error'),
                             output_error=checkpoint.get('output_error'))
            for attempt in range(used+1,1+max_attempts):
                async with self._slots:
                    if store.cancelled(revision):
                        return event('cancelled',attempt=attempt-1,reason='cancelled')
                    if self._quarantined:
                        return event('blocked',reason='adapter_unresponsive')
                    if state['calls']>=self.max_calls or time.monotonic()>=deadline:
                        return event('blocked',attempt=attempt-1,reason='technical_limit')
                    if not compact(state,in_flight=in_flight,additional=1):
                        return event('blocked',attempt=attempt-1,reason='protected_checkpoint_capacity')
                    payload=json.loads(encode(req))
                    if attempt>1 and checkpoint.get('error') and checkpoint.get('outcome')!='not_sent':
                        payload['repair']={'previous_error':checkpoint['error'],'attempt':attempt}
                    payload_hash=digest(payload)
                    state['calls']+=1
                    state['operations'][operation_id]=checkpoint
                    _record_attempt(checkpoint, attempt=attempt,state='running',outcome='unknown',error=None,json_error=None,payload_hash=payload_hash,
                                    dependencies=fingerprints,started_revision=revision,
                                    started_at=datetime.now(timezone.utc).isoformat())
                    event('running',attempt=attempt,payload_hash=payload_hash)
                    in_flight+=1
                    start=time.monotonic()
                    retry=role.provider=='stub'
                    error=None;tokens=None;outcome='confirmed_error';defer=False
                    json_error = None
                    output_error = None
                    try:
                        reply=await bounded_call(role,payload,reserve)
                        if type(reply) is not dict or reply.get('provider')!=role.provider or reply.get('model') not in allowed_models:
                            error='model_identity_mismatch';retry=False
                        else:
                            tokens=_token_counts(reply.get('tokens'))
                            output = reply.get('output')
                            try:
                                raw=strict_json(output)
                            except (ValueError,TypeError,RecursionError) as exc:
                                error='invalid_json'
                                json_error = json_error_code(output, exc)
                            else:
                                try:
                                    value=accept(raw)
                                except (ValueError,TypeError,KeyError) as e:
                                    error=getattr(e,'code','invalid_output')
                                    if isinstance(error, str) and error in OUTPUT_ERROR_CODES:
                                        output_error = error
                                    if error not in ('unknown_object','forbidden_output','scope_mismatch','invalid_output','invalid_schema'):
                                        error='invalid_output'
                    except RunCancelled:
                        _record_attempt(checkpoint, state='terminal' if retry else 'uncertain',outcome='unknown',error='cancelled')
                        return event('cancelled',attempt=attempt,reason='cancelled',outcome='unknown',seconds=time.monotonic()-start)
                    except (TimeoutError,RuntimeLimit) as e:
                        error='timeout' if isinstance(e,TimeoutError) else 'technical_limit'
                        outcome='unknown'
                        retry=retry and error=='timeout'
                    except asyncio.CancelledError:
                        # Keep durable running marker: resume policy must account for the ambiguous attempt.
                        raise
                    except ProviderUnavailable:
                        # No in-run retry. A subsequent run may try the exact same
                        # request once, with the original operation's remaining budget.
                        error=ProviderUnavailable.code
                        outcome='not_sent'
                        retry=False
                        defer=True
                    except Exception as e:
                        error=getattr(e,'code','adapter_failed')
                        if not isinstance(error,str) or not error.isascii() or not error.replace('_','').isalnum() or len(error)>65:
                            error='adapter_failed'
                        if getattr(e,'sent',None) is False:
                            outcome='not_sent'  # e.g. permanent local configuration error
                        elif getattr(e,'confirmed_error',None) is not True:
                            outcome='unknown'
                        retry=retry and getattr(e,'retryable',False) is True
                    finally:
                        in_flight-=1
                    dt=time.monotonic()-start
                    if error is None:
                        if state['revision']!=revision or store.cancelled(revision):
                            _record_attempt(checkpoint, state='terminal',outcome='succeeded',error='cancelled')
                            return event('cancelled',attempt=attempt,reason='cancelled',outcome='succeeded',seconds=dt)
                        state['cache'][cache_key]={'value':value,'result_hash':digest(value),'step':s.id,
                            'owner':role.output_field,'role':role.role,'item':s.item_id,'instruction_version':role.version,
                            'provider':role.provider,'model':reply['model'],'revision':revision,'dependencies':fingerprints}
                        state['heads'][address]=cache_key
                        del state['operations'][operation_id]
                        results[s.id]=value;digests[s.id]=cache_key
                        return event('complete',attempt=attempt,seconds=dt,tokens=tokens,payload_hash=payload_hash,outcome='succeeded',model=reply['model'])
                    if defer and attempt<max_attempts:
                        next_state='unavailable'
                    elif retry and attempt<max_attempts:
                        next_state='retry'
                    elif outcome=='unknown' and role.provider!='stub':
                        next_state='uncertain'
                    else:
                        next_state='terminal'
                    _record_attempt(checkpoint,state=next_state,outcome=outcome,error=error,
                                    json_error=json_error,output_error=output_error)
                    row=event('retry' if next_state=='retry' else 'failed',
                              attempt=attempt,reason=error,seconds=dt,tokens=tokens,
                              payload_hash=payload_hash,outcome=outcome,json_error=json_error,output_error=output_error)
                    if checkpoint['state']!='retry':
                        return row
            checkpoint.update(state='terminal',error='attempts_exhausted')
            return event('failed',attempt=used,reason='attempts_exhausted')

        while len(rows)<len(plan):
            ready=[s for s in steps if s.id not in rows and all(d in rows for d in s.depends_on)]
            runnable=[]
            for s in ready:
                role=self.roles[s.role]
                if store.cancelled(revision):
                    rows[s.id]=write_event(s,role,'cancelled',reason='cancelled')
                elif any(rows[d]['status'] not in OK for d in s.depends_on):
                    rows[s.id]=write_event(s,role,'blocked',reason='dependency_incomplete')
                else:
                    runnable.append(s)
            pending=[asyncio.create_task(perform(s)) for s in runnable]
            try:
                completed=await asyncio.gather(*pending)
            except BaseException:
                for task in pending:
                    if not task.done():
                        task.cancel()
                await asyncio.gather(*pending,return_exceptions=True)
                raise
            for s,row in zip(runnable,completed):
                rows[s.id]=row
        status='cancelled' if store.cancelled(revision) else 'complete' if all(r['status'] in OK for r in rows.values()) else 'partial'
        return {'status':status,'run_id':serial,'revision':revision,'results':results,'steps':rows,'journal':state['journal']}
