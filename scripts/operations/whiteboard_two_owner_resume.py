"""Resume only the two latest owner ServGo whiteboard jobs before explicit approval.
No new generation jobs, no top-ups, no provider calls directly, no raw content in logs.
"""
import json
import sys
import time
from datetime import datetime, timezone
from sqlalchemy import select
from app.core.config import get_settings
from app.db.session import SessionLocal
from app.models.domain import Task, Product, Approval, TaskStatus
from app.content.whiteboard.jobs import (
    AGENT, records, owner_task, resume_job, can_resume, call_limit,
    refund_unanswered, budgeted_attempts, RESUME_ACTION, job_directory,
)

MARKER = 'owner-chat-resume-two-20261225T211205Z'
START = datetime(2026, 12, 24, 21, 0, tzinfo=timezone.utc)
CUTOFF = datetime(2026, 12, 25, 21, 12, 5, tzinfo=timezone.utc)
EXPECTED_ERRORS = {402, 502, 503, 504}

def say(index, kind, **values):
    print('OWNER_VIDEO ' + json.dumps(dict(index=index, kind=kind, **values)), flush=True)

def summarize(db, product, tid, index):
    task = owner_task(db, product, tid)
    source, state, approval, payload = records(db, task)
    value = json.loads(state.content)
    errors = [x.get('http_status') for x in value.get('errors', []) if isinstance(x, dict)]
    status = task.status.value
    output = None
    if task.status == TaskStatus.COMPLETED:
        path = job_directory(get_settings().products_root, product, tid) / 'output' / 'video.mp4'
        output = bool(path.is_file() and path.stat().st_size > 0 and value.get('artifact_id'))
    say(index, 'state', status=status, stage=value.get('stage'), failed_stage=value.get('failed_stage'),
        error=value.get('error'), http_status=(value.get('diagnostic') or {}).get('http_status'),
        recent_http=[x for x in errors if type(x) is int][-4:],
        recent_provider_errors=[{k: x.get(k) for k in ('stage','model','http_status')} for x in value.get('errors', []) if isinstance(x, dict) and x.get('http_status') in EXPECTED_ERRORS][-3:],
        configured_models=payload.models.model_dump(), image_provider=payload.image_provider,
        calls=budgeted_attempts(value), limit=call_limit(value, payload),
        output_verified=output)
    return task, source, approval, payload, value, errors, output

def main():
    with SessionLocal() as db:
        product = db.execute(select(Product.id).where(Product.slug == 'servgo')).scalar_one()
        ids = list(db.scalars(select(Task.id).where(Task.product_id == product,
            Task.assigned_agent == AGENT, Task.created_at >= START, Task.created_at <= CUTOFF)
            .order_by(Task.created_at.desc(), Task.id.desc()).limit(2)))
        if len(ids) != 2:
            raise RuntimeError('exactly_two_recent_jobs_required')
        for index, tid in enumerate(ids, 1):
            task, source, approval, payload, value, errors, output = summarize(db, product, tid, index)
            d = value.get('diagnostic') or {}
            # Never select an unrelated job: both must have the observed provider failure.
            if not (set(errors) & EXPECTED_ERRORS or d.get('http_status') in EXPECTED_ERRORS):
                raise RuntimeError('target_failure_not_matched')
            if approval.status != 'approved' or task.status not in (
                TaskStatus.FAILED, TaskStatus.QUEUED, TaskStatus.RUNNING, TaskStatus.COMPLETED):
                raise RuntimeError('target_not_owner_approved')
    if '--apply' in sys.argv:
        for index, tid in enumerate(ids, 1):
            with SessionLocal() as db:
                db.scalar(select(Product).where(Product.id == product).with_for_update())
                task = owner_task(db, product, tid, lock=True)
                source, state, approval, payload = records(db, task, lock=True)
                value = json.loads(state.content)
                prior = db.scalar(select(Approval.id).where(Approval.product_id == product,
                    Approval.artifact_id == source.id, Approval.action_type == RESUME_ACTION,
                    Approval.decided_by == MARKER).limit(1))
                if prior or task.status in (TaskStatus.QUEUED, TaskStatus.RUNNING, TaskStatus.COMPLETED):
                    say(index, 'not_requeued', status=task.status.value)
                    continue
                refund_unanswered(value)
                if approval.status != 'approved' or not can_resume(task.status, value, payload):
                    say(index, 'blocked', reason='existing_limit_or_state')
                    continue
                # Normal audited continuation; saved checkpoints and original cap remain intact.
                resume_job(db, product, tid, confirmed=True, decided_by=MARKER, extra_calls=0)
                say(index, 'requeued', status='queued')
    if '--monitor' in sys.argv:
        for _ in range(32):
            with SessionLocal() as db:
                states = [summarize(db, product, tid, i) for i, tid in enumerate(ids, 1)]
                if all(t.status in (TaskStatus.COMPLETED, TaskStatus.FAILED, TaskStatus.CANCELLED)
                       for t, *_ in states):
                    if all(t.status == TaskStatus.COMPLETED and x[-1] for x in states for t in (x[0],)):
                        print('OWNER_VIDEO_BOTH_COMPLETE', flush=True)
                    else:
                        print('OWNER_VIDEO_TERMINAL_NOT_BOTH_COMPLETE', flush=True)
                    return
            time.sleep(30)
        print('OWNER_VIDEO_MONITOR_WINDOW_ENDED', flush=True)
if __name__ == '__main__':
    try:
        main()
    except Exception as exc:
        # Never log exception strings containing prompts, credentials, or request data.
        print('OWNER_VIDEO_BLOCKED=' + type(exc).__name__, flush=True)
        sys.exit(1)
