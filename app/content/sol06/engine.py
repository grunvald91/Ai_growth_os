"""Bounded deterministic DAG execution; models only contribute validated role output."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
import json
from pathlib import Path
import time
from uuid import uuid4

from .contracts import ROLES, validate_result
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
    """The adapter did not begin an external call."""
    retryable=False
    code='provider_unavailable'


class RunCancelled(Exception):
    pass


class RuntimeLimit(Exception):
    pass


def strict_json(raw):
    if not isinstance(raw,str) or not 1<=len(raw.encode())<=12_000:
        raise ValueError('output size')
    def unique(pairs):
        result={}
        for name,value in pairs:
            if name in result:raise ValueError('duplicate JSON key')
            result[name]=value
        return result
    def invalid(_):
        raise ValueError('non-finite JSON')
    return json.loads(raw,object_pairs_hook=unique,parse_constant=invalid)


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


async def compile_passport(passport):
    data=encode(passport)
    if type(passport) is not dict or len(data)>140_000:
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
    if p.returncode!=0 or len(out)>140_000:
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
    def __init__(self,root,adapter,roles=ROLES,max_parallel=3,max_calls=100,run_timeout=120):
        if type(max_parallel) is not int or not 1<=max_parallel<=12:
            raise ValueError('invalid concurrency limit')
        if type(max_calls) is not int or not 1<=max_calls<=192:
            raise ValueError('invalid call limit')
        if type(run_timeout) not in (int,float) or not .1<=run_timeout<=900:
            raise ValueError('invalid run deadline')
        self.root=Path(root)
        self.adapter=adapter
        self.roles=dict(roles)
        self.max_parallel=max_parallel
        self.max_calls=max_calls
        self.run_timeout=run_timeout
        self._loop=None
        self._slots=None
        self._inflight_runs=0
        self._quarantined=False

    def cancel(self,tenant_id,project_id,revision):
        ProjectStore(self.root,tenant_id,project_id).cancel(revision)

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
        world=await compile_passport(frozen['passport'])
        raw=frozen['passport']
        anchors={kind:{row['id']:row for row in rows} for kind,rows in {
            'object':raw['world']['objects'],'scene':raw['camera']['shots'],'speech':raw['dialogue']['speech'],
            'action':raw['staging']['actions'],'sound_event':raw['sound']['cues'],
        }.items()}
        anchors['character']=anchors['object']
        want={}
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
            scope=role.item_scope
            if s.item_id not in anchors.get(scope,{}) and s.role in ('animator','sound_designer'):
                scope='action' if s.role=='animator' else 'sound_event'
            want[s.id]=anchors.get(scope,{}).get(s.item_id)
            fields=frozen['inputs'].get(s.id,{})
            if type(fields) is not dict or set(fields)-set(role.context_fields) or not _restricted(fields) or len(encode(fields))>12_000:
                raise ValueError(f'{s.id}: context outside role allowlist')
            if 'approved_lines' in role.context_fields:
                lines=[{k: row[k] for k in ('id','speaker','text')} for row in raw['dialogue']['speech']]
                if 'approved_lines' in fields and fields['approved_lines']!=lines:
                    raise ValueError(f'{s.id}: approved text differs from SOL-02')
                frozen['inputs'].setdefault(s.id,{})['approved_lines']=lines
            if role.item_scope=='speech' and 'line_spec' in role.context_fields:
                line=anchors['speech'][s.item_id]
                measured={k:line[k] for k in ('id','speaker','text','start','end')}
                if 'line_spec' in fields and fields['line_spec']!=measured:
                    raise ValueError(f'{s.id}: speech window differs from SOL-02')
                frozen['inputs'].setdefault(s.id,{})['line_spec']=measured
            if len(encode(frozen['inputs'].get(s.id,{})))>12_000:
                raise ValueError(f'{s.id}: projected canonical context too large')
            address=role.output_field,s.item_id
            if address in outputs:
                raise ValueError('duplicate output ownership')
            outputs.add(address)
        spec={**frozen,'graph':[{'id':s.id,'role':s.role,'item':s.item_id,'deps':s.depends_on} for s in steps]}
        signature=digest(spec)
        if revision==state['revision'] and state.get('input_signature')!=signature:
            raise StaleRevision('a revision cannot be changed in place')
        if revision>state['revision']:
            state.update(revision=revision,input_signature=signature,passport=frozen['passport'],
                         world=world,approvals=frozen['approvals'],attempts={},calls=0)
            store.save(state)
        deadline=time.monotonic()+self.run_timeout
        serial=uuid4().hex
        rows={}
        results={}
        digests={}

        def write_event(step,role,status,*,attempt=0,reason=None,seconds=0,tokens=None,cache_key=None):
            row=dict(run_id=serial,tenant_id=tenant,project_id=project,revision=revision,
                     step=step.id,role=role.role,item_id=step.item_id,provider=role.provider,model=role.model,
                     instruction_version=role.version,dependencies=list(step.depends_on),input_hash=cache_key,
                     attempt=attempt,status=status,seconds=round(seconds,6),error=reason,tokens=tokens)
            state['journal']=(state['journal']+[row])[-512:]
            store.save(state)
            return row

        async def bounded_call(role,payload):
            remain=deadline-time.monotonic()
            if remain<=0:
                raise RuntimeLimit()
            if store.cancelled(revision):
                raise RunCancelled()
            sub=asyncio.create_task(self.adapter(role,payload))
            until=min(deadline,time.monotonic()+role.timeout_seconds)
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
            role=self.roles[s.role]
            visible=[d for d in s.depends_on if self.roles[plan[d].role].output_field in role.context_fields]
            req={'scope_id':s.item_id,'context':frozen['inputs'].get(s.id,{}),
                 'allowed_actions':list(role.allowed_actions),
                 'dependencies':{d:results[d] for d in visible}}
            if len(encode(req))>48_000:
                return write_event(s,role,'failed',reason='context_too_large')
            fingerprints={d:digests[d] for d in s.depends_on}
            # Role-scoped local request, declared dependency hashes, role/prompt and exact model identity.
            cache_key=digest(['sol06-engine-v1',tenant,project,s.id,role.role,role.version,role.instruction,role.model,
                              role.provider,role.response_schema,want[s.id],req,fingerprints])
            def accept(value):
                scoped_ids=set(world['ids']['object'])
                checked=validate_result(role,value,scoped_ids,s.item_id)
                return value if checked is None else checked
            hit=state['cache'].get(cache_key)
            if hit is not None:
                if digest(hit['value'])!=hit['result_hash']:
                    return write_event(s,role,'failed',reason='corrupt_cache',cache_key=cache_key)
                try:
                    value=accept(hit['value'])
                except (ValueError,TypeError):
                    return write_event(s,role,'failed',reason='invalid_cache',cache_key=cache_key)
                results[s.id]=value;digests[s.id]=cache_key
                return write_event(s,role,'cached',cache_key=cache_key)
            checkpoint=state['attempts'].setdefault(cache_key,{'attempt':0,'state':'new'})
            used=checkpoint['attempt']
            if checkpoint['state']=='running':
                write_event(s,role,'interrupted',attempt=used,reason='missing_completion',cache_key=cache_key)
                checkpoint['error']='missing_completion'
                if role.provider!='stub':
                    checkpoint.update(state='terminal',error='unknown_provider_outcome')
            if checkpoint['state']=='terminal':
                return write_event(s,role,'failed',attempt=used,reason=checkpoint.get('error'),cache_key=cache_key)
            for attempt in range(used+1,2+role.retries):
                async with self._slots:
                    if store.cancelled(revision):
                        return write_event(s,role,'cancelled',attempt=attempt-1,reason='cancelled',cache_key=cache_key)
                    if self._quarantined:
                        return write_event(s,role,'blocked',reason='adapter_unresponsive',cache_key=cache_key)
                    if state['calls']>=self.max_calls or time.monotonic()>=deadline:
                        return write_event(s,role,'blocked',attempt=attempt-1,reason='technical_limit',cache_key=cache_key)
                    if len(state['cache'])>=150:
                        return write_event(s,role,'blocked',attempt=attempt-1,reason='checkpoint_limit',cache_key=cache_key)
                    state['calls']+=1
                    checkpoint.update(attempt=attempt,state='running')
                    write_event(s,role,'running',attempt=attempt,cache_key=cache_key)
                    start=time.monotonic()
                    retry=role.provider=='stub'
                    error=None;tokens=None
                    try:
                        payload=json.loads(encode(req))
                        if attempt>1 and checkpoint.get('error'):
                            payload['repair']={'previous_error':checkpoint['error'],'attempt':attempt}
                        reply=await bounded_call(role,payload)
                        if type(reply) is not dict or (reply.get('provider'),reply.get('model'))!=(role.provider,role.model):
                            error='model_identity_mismatch';retry=False
                        else:
                            tokens=_token_counts(reply.get('tokens'))
                            try:
                                raw=strict_json(reply.get('output'))
                            except (ValueError,UnicodeError,TypeError,RecursionError):
                                error='invalid_json'
                            else:
                                try:
                                    value=accept(raw)
                                except (ValueError,TypeError,KeyError) as e:
                                    error=getattr(e,'code','invalid_output')
                                    if error not in ('unknown_object','forbidden_output','scope_mismatch','invalid_output','invalid_schema'):
                                        error='invalid_output'
                    except RunCancelled:
                        checkpoint.update(state='terminal',error='cancelled')
                        return write_event(s,role,'cancelled',attempt=attempt,reason='cancelled',seconds=time.monotonic()-start,cache_key=cache_key)
                    except (TimeoutError,RuntimeLimit) as e:
                        error='timeout' if isinstance(e,TimeoutError) else 'technical_limit'
                        retry=retry and error=='timeout'
                    except asyncio.CancelledError:
                        # Keep durable running marker: resume policy must account for the ambiguous attempt.
                        raise
                    except Exception as e:
                        error=getattr(e,'code','adapter_failed')
                        if not isinstance(error,str) or not error.isascii() or not error.replace('_','').isalnum() or len(error)>65:
                            error='adapter_failed'
                        retry=retry and getattr(e,'retryable',False) is True
                    dt=time.monotonic()-start
                    if error is None:
                        # Revision is locked by this worker; no stale writes, even when a call completes late.
                        if state['revision']!=revision or store.cancelled(revision):
                            checkpoint.update(state='terminal',error='cancelled')
                            return write_event(s,role,'cancelled',attempt=attempt,reason='cancelled',seconds=dt,cache_key=cache_key)
                        state['cache'][cache_key]={'value':value,'result_hash':digest(value),'step':s.id,
                            'owner':role.output_field,'role':role.role,'item':s.item_id,'instruction_version':role.version,
                            'provider':role.provider,'model':role.model,'revision':revision,'dependencies':fingerprints}
                        checkpoint.update(state='complete',error=None)
                        results[s.id]=value;digests[s.id]=cache_key
                        return write_event(s,role,'complete',attempt=attempt,seconds=dt,tokens=tokens,cache_key=cache_key)
                    checkpoint.update(state='retry' if retry and attempt<=role.retries else 'terminal',error=error)
                    row=write_event(s,role,'retry' if checkpoint['state']=='retry' else 'failed',
                                    attempt=attempt,reason=error,seconds=dt,tokens=tokens,cache_key=cache_key)
                    if checkpoint['state']=='terminal':
                        return row
            return write_event(s,role,'failed',attempt=used,reason='attempts_exhausted',cache_key=cache_key)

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
