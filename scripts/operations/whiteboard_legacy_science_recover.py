"""Resume only the first exact owner video from its already-paid science response.
Never call a provider; never change the captured response, original approval,
completed video, storyboard, source checkpoint, or existing call allowance.
"""
import json
import re
import sys
import time
import hashlib
from datetime import timezone
from sqlalchemy import select
from app.core.config import get_settings
from app.db.session import SessionLocal
from app.models.domain import Task, Product, Approval, AgentRun, TaskStatus
from app.content.whiteboard.jobs import (AGENT, records, owner_task, LEGACY_START, LEGACY_CUTOFF,
    LEGACY_TOPUP_MARKER, LEGACY_SCIENCE_REPAIR_MARKER, RESUME_ACTION, resume_job, budgeted_attempts, call_limit, digest,
    legacy_grant_remaining, job_directory)
from app.content.whiteboard.checkpoints import CheckpointStore

MARKER='owner-chat-legacy-science-annotation-recovery-20261226'

def utc(value):
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value

def select_capture(directory, attempt, *, corrected=False):
    if (attempt.model!='gemini-flash-3.8' or attempt.status!='failed'
            or attempt.error!='provider_call_failed_billing_unknown:ValidationError'
            or not attempt.started_at or not attempt.finished_at):
        raise RuntimeError('unexpected_science_attempt')
    events=[e for e in attempt.output_references or [] if isinstance(e,dict) and e.get('kind')=='whiteboard_provider_attempt']
    if len(events)!=1 or events[0].get('http_status')!=200 or events[0].get('requested_model')!=attempt.model:
        raise RuntimeError('missing_unique_provider_trace')
    begin,end=utc(attempt.started_at).timestamp(),utc(attempt.finished_at).timestamp()
    hits=[]
    for path in directory.glob('storyboard-response-*.json'):
        if path.is_symlink() or not path.is_file() or not begin-2<=path.stat().st_mtime<=end+5:
            continue
        if path.stat().st_size>120000:
            raise RuntimeError('capture_size')
        raw=path.read_bytes()
        body=json.loads(raw)
        response=json.loads(body['body'])
        choice=response['choices'][0]
        if (body.get('http_status')==200 and response.get('model')==attempt.model
                and choice.get('finish_reason')=='stop' and isinstance(choice['message'].get('content'),str)):
            hits.append((raw,choice['message']['content']))
    if len(hits)!=1:
        raise RuntimeError('unique_capture_required')
    raw,content=hits[0]
    if len(content)!=(4488 if corrected else 4621):
        raise RuntimeError('unexpected_capture_length')
    envelope=re.fullmatch(r"\s*```(?:json)?[ \t]*\r?\n(.*?)\r?\n[ \t]*```\s*",content,flags=re.I|re.S)
    data=json.loads(envelope.group(1) if envelope else content)
    overlong=[i for i,f in enumerate(data['findings']) if isinstance(f.get('explanation'),str) and len(f['explanation'])>600]
    if corrected:
        if not isinstance(data.get('status'),str) or not data['status'].strip() or data['status'] in ('supported','blocked'):
            raise RuntimeError('unexpected_corrected_annotation_structure')
    elif overlong!=[3]:
        raise RuntimeError('unexpected_annotation_structure')
    return content,hashlib.sha256(raw).hexdigest()

def recover(db, settings, *, apply=False, repair=False):
    resume_marker = LEGACY_SCIENCE_REPAIR_MARKER + '-resume' if repair else MARKER
    product=db.execute(select(Product).where(Product.slug=='servgo').with_for_update()).scalar_one()
    ids=list(db.scalars(select(Task.id).where(Task.product_id==product.id,Task.assigned_agent==AGENT,
        Task.created_at>=LEGACY_START,Task.created_at<=LEGACY_CUTOFF).order_by(Task.created_at.desc(),Task.id.desc()).limit(2)))
    if len(ids)!=2:
        raise RuntimeError('scope')
    task=owner_task(db,product.id,ids[0],lock=True)
    source,state,approval,payload=records(db,task,lock=True)
    value=json.loads(state.content)
    other=owner_task(db,product.id,ids[1])
    _,other_state,_,_=records(db,other)
    other_output=job_directory(settings.products_root,product.id,other.id)/'output'/'video.mp4'
    if other.status!=TaskStatus.COMPLETED or not other_output.is_file() or other_output.stat().st_size==0 or not json.loads(other_state.content).get('artifact_id'):
        raise RuntimeError('expected_completed_other_video')
    prior=db.scalar(select(Approval.id).where(Approval.product_id==product.id,Approval.artifact_id==source.id,
        Approval.action_type==RESUME_ACTION,Approval.decided_by==resume_marker).limit(1))
    if prior:
        print('SCIENCE_RECOVERY_ALREADY_APPLIED',flush=True)
        return task.id, True
    cap=value.get('owner_chat_paid_attempt_cap') or {}
    diagnostic=value.get('diagnostic') or {}
    if (cap.get('authorization')!=LEGACY_TOPUP_MARKER or task.status!=TaskStatus.FAILED
            or approval.status!='approved' or value.get('failed_stage')!='science_review'
            or value.get('error')!='generation_failed' or diagnostic.get('exception_type')!='ValidationError'
            or diagnostic.get('validation_types')!=['string_too_long']
            or budgeted_attempts(value)!=17 or call_limit(value,payload)!=57 or legacy_grant_remaining(value)!=40
            or value.get('active_storyboard_model')!='kimi-k3' or payload.request.science_policy_version<2):
        raise RuntimeError('unexpected_original_failure')
    all_runs=list(db.scalars(select(AgentRun).where(AgentRun.task_id==task.id).order_by(AgentRun.started_at,AgentRun.id)))
    new_runs=all_runs[cap['baseline_runs']:]
    if [(run.agent_name,run.status) for run in new_runs] != [('whiteboard_storyboard','completed'),('whiteboard_storyboard_quality','completed'),('whiteboard_science_review','failed')]:
        raise RuntimeError('unexpected_completed_stages')
    attempts=[run for run in all_runs if run.agent_name=='whiteboard_science_review']
    if len(attempts)!=1:
        raise RuntimeError('unique_science_attempt_required')
    directory=job_directory(settings.products_root,product.id,task.id)/'stages'
    store=CheckpointStore(directory,payload.request,models=payload.models.model_dump(),
                          visual_review=payload.visual_review,image_provider='claudehub')
    store.load('storyboard-draft',limit=64000)
    store.load('storyboard-quality',limit=64000)
    raw,sha=select_capture(directory,attempts[0])
    review,gate=store.recover_science_annotation(raw,source_run_id=attempts[0].id,response_sha256=sha,apply=apply,for_repair=repair)
    from collections import Counter
    print('SCIENCE_RECOVERY_GATE '+json.dumps({'gate':gate,'verdict_counts':dict(Counter(f.verdict for f in review.findings)),
        'source_count':len(review.verified_source_ids),'remaining':legacy_grant_remaining(value),'provider_calls':0}),flush=True)
    if gate=='blocked' and not repair:
        return task.id,False
    if repair and gate!='blocked':
        raise RuntimeError('unexpected_repair_gate')
    if repair:
        print('SCIENCE_TARGETED_REPAIR_ELIGIBLE; one_author_and_one_independent_review; no_new_grant_calls',flush=True)
    if apply:
        if repair:
            from datetime import datetime
            grant=Approval(product_id=product.id,artifact_id=source.id,action_type=RESUME_ACTION,risk_level='YELLOW',
                status='approved',requested_by='owner',decided_by=LEGACY_SCIENCE_REPAIR_MARKER,decided_at=datetime.now(timezone.utc),
                reason=json.dumps({'request_digest':digest(source.content),'task_id':str(task.id),
                    'source_run_id':str(attempts[0].id),'capture_digest':sha,'baseline_budgeted':17,
                    'hard_remaining_at_grant':40,'max_repair_calls':2},sort_keys=True))
            db.add(grant)
            db.flush()
            value['science_repair_approval_id']=str(grant.id)
            state.content=json.dumps(value)
            db.flush()
        resume_job(db,product.id,task.id,confirmed=True,decided_by=resume_marker,extra_calls=0)
        resumed=owner_task(db,product.id,task.id)
        _,resumed_state,_,resumed_payload=records(db,resumed)
        resumed_value=json.loads(resumed_state.content)
        # The worker may claim the job immediately after resume_job commits.
        # A concurrent legitimate next-stage attempt must not be mistaken for
        # an expanded allowance; verify the frozen cap and nondecreasing use.
        resumed_grant=db.scalar(select(Approval.id).where(Approval.product_id==product.id,Approval.artifact_id==source.id,
            Approval.action_type==RESUME_ACTION,Approval.decided_by==resume_marker,Approval.status=='approved').limit(1))
        exact_queued=(resumed.status==TaskStatus.QUEUED and resumed_value.get('stage')=='queued')
        if (resumed_grant is None or resumed_value.get('owner_chat_paid_attempt_cap')!=cap
                or (exact_queued and (budgeted_attempts(resumed_value)!=17 or legacy_grant_remaining(resumed_value)!=40))
                or not 17<=budgeted_attempts(resumed_value)<=57 or not 0<=legacy_grant_remaining(resumed_value)<=40
                or call_limit(resumed_value,resumed_payload)!=57 or resumed.status not in
                (TaskStatus.QUEUED,TaskStatus.RUNNING,TaskStatus.COMPLETED,TaskStatus.FAILED)):
            raise RuntimeError('resume_readback_changed_budget')
        print('SCIENCE_RECOVERY_REQUEUED_ONLY_INDEX1; prior_counts_preserved; no_original_reviewer_repeat; targeted_repair='+str(repair),flush=True)
    return task.id,True

CORRECTED_MARKER=LEGACY_SCIENCE_REPAIR_MARKER+'-envelope-recovery'

def recover_corrected(db, settings, *, apply=False):
    """Continue the same repaired story, without authoring or reviewing again."""
    product=db.execute(select(Product).where(Product.slug=='servgo').with_for_update()).scalar_one()
    ids=list(db.scalars(select(Task.id).where(Task.product_id==product.id,Task.assigned_agent==AGENT,
        Task.created_at>=LEGACY_START,Task.created_at<=LEGACY_CUTOFF).order_by(Task.created_at.desc(),Task.id.desc()).limit(2)))
    if len(ids)!=2:
        raise RuntimeError('scope')
    task=owner_task(db,product.id,ids[0],lock=True)
    source,state,approval,payload=records(db,task,lock=True)
    value=json.loads(state.content)
    other=owner_task(db,product.id,ids[1])
    _,other_state,_,_=records(db,other)
    other_output=job_directory(settings.products_root,product.id,other.id)/'output'/'video.mp4'
    if other.status!=TaskStatus.COMPLETED or not other_output.is_file() or other_output.stat().st_size==0 or not json.loads(other_state.content).get('artifact_id'):
        raise RuntimeError('expected_completed_other_video')
    prior=db.scalar(select(Approval.id).where(Approval.product_id==product.id,Approval.artifact_id==source.id,
        Approval.action_type==RESUME_ACTION,Approval.decided_by==CORRECTED_MARKER,Approval.status=='approved').limit(1))
    if prior:
        print('CORRECTED_RECOVERY_ALREADY_APPLIED',flush=True)
        return task.id, True
    cap=value.get('owner_chat_paid_attempt_cap') or {}
    diagnostic=value.get('diagnostic') or {}
    if (cap.get('authorization')!=LEGACY_TOPUP_MARKER or task.status!=TaskStatus.FAILED
            or approval.status!='approved' or value.get('failed_stage')!='science_corrected_review'
            or value.get('error')!='generation_failed' or diagnostic.get('exception_type')!='ValidationError'
            or diagnostic.get('validation_types')!=['literal_error']
            or budgeted_attempts(value)!=19 or call_limit(value,payload)!=57 or legacy_grant_remaining(value)!=38
            or value.get('active_storyboard_model')!='kimi-k3' or not payload.science_repair):
        raise RuntimeError('unexpected_corrected_failure')
    all_runs=list(db.scalars(select(AgentRun).where(AgentRun.task_id==task.id).order_by(AgentRun.started_at,AgentRun.id)))
    if [(run.agent_name,run.status) for run in all_runs[cap['baseline_runs']:]] != [
            ('whiteboard_storyboard','completed'),('whiteboard_storyboard_quality','completed'),
            ('whiteboard_science_review','failed'),('whiteboard_science_correction','completed'),
            ('whiteboard_science_corrected_review','failed')]:
        raise RuntimeError('unexpected_corrected_stages')
    attempts=[run for run in all_runs if run.agent_name=='whiteboard_science_corrected_review']
    if len(attempts)!=1:
        raise RuntimeError('unique_corrected_attempt_required')
    directory=job_directory(settings.products_root,product.id,task.id)/'stages'
    store=CheckpointStore(directory,payload.request,models=payload.models.model_dump(),
                          visual_review=payload.visual_review,image_provider='claudehub')
    raw,sha=select_capture(directory,attempts[0],corrected=True)
    review,gate=store.recover_corrected_science_annotation(raw,source_run_id=attempts[0].id,response_sha256=sha,apply=apply)
    from collections import Counter
    print('CORRECTED_RECOVERY_GATE '+json.dumps({'gate':gate,'verdict_counts':dict(Counter(f.verdict for f in review.findings)),
        'source_count':len(review.verified_source_ids),'remaining':legacy_grant_remaining(value),'provider_calls':0}),flush=True)
    if gate=='blocked':
        return task.id,False
    if apply:
        resume_job(db,product.id,task.id,confirmed=True,decided_by=CORRECTED_MARKER,extra_calls=0)
        resumed=owner_task(db,product.id,task.id)
        _,resumed_state,_,resumed_payload=records(db,resumed)
        resumed_value=json.loads(resumed_state.content)
        exact_queued=(resumed.status==TaskStatus.QUEUED and resumed_value.get('stage')=='queued')
        if (resumed_value.get('owner_chat_paid_attempt_cap')!=cap
                or (exact_queued and (budgeted_attempts(resumed_value)!=19 or legacy_grant_remaining(resumed_value)!=38))
                or not 19<=budgeted_attempts(resumed_value)<=57 or not 0<=legacy_grant_remaining(resumed_value)<=38
                or call_limit(resumed_value,resumed_payload)!=57 or resumed.status not in
                (TaskStatus.QUEUED,TaskStatus.RUNNING,TaskStatus.COMPLETED,TaskStatus.FAILED)):
            raise RuntimeError('corrected_resume_changed_budget')
        print('CORRECTED_RECOVERY_ONLY_INDEX1; no_repeat_author_or_reviewer; prior_counts_preserved',flush=True)
    return task.id,True

def monitor(settings, tid):
    for _ in range(40):
        with SessionLocal() as db:
            task=db.get(Task,tid)
            _,state,_,payload=records(db,task)
            value=json.loads(state.content)
            output=job_directory(settings.products_root,task.product_id,tid)/'output'/'video.mp4'
            verified=task.status==TaskStatus.COMPLETED and output.is_file() and output.stat().st_size>0 and bool(value.get('artifact_id'))
            print('SCIENCE_RECOVERY_STATE '+json.dumps({'status':task.status.value,'stage':value.get('stage'),'error':value.get('error'),
                'failed_stage':value.get('failed_stage'),'remaining':legacy_grant_remaining(value),'output_verified':verified}),flush=True)
            if task.status in (TaskStatus.COMPLETED,TaskStatus.FAILED,TaskStatus.CANCELLED):
                print('SCIENCE_RECOVERY_COMPLETE' if verified else 'SCIENCE_RECOVERY_TERMINAL_NOT_COMPLETE',flush=True)
                return
        time.sleep(30)
    print('SCIENCE_RECOVERY_MONITOR_WINDOW_ENDED',flush=True)

if __name__=='__main__':
    try:
        settings=get_settings()
        with SessionLocal() as db:
            if '--recover-corrected' in sys.argv:
                tid,ok=recover_corrected(db,settings,apply='--apply' in sys.argv)
            else:
                tid,ok=recover(db,settings,apply='--apply' in sys.argv,repair='--repair-blocked' in sys.argv)
        if ok and '--apply' in sys.argv:
            monitor(settings,tid)
    except Exception as exc:
        print('SCIENCE_RECOVERY_BLOCKED='+type(exc).__name__,flush=True)
        sys.exit(1)
