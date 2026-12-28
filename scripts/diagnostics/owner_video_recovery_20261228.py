"""One exact owner-approved recovery; no direct model calls or media writes."""
from datetime import datetime, timezone
from uuid import UUID
import json
from sqlalchemy import select
from app.core.config import get_settings
from app.db.session import SessionLocal
from app.models.domain import Task, TaskStatus, Product
from app.content.whiteboard.jobs import AGENT, records, digest, upgrade_recovery_job, started_attempts

TASK=UUID('1ab455e9-9a1a-4890-8c24-e1c50086ed39')
EXPECTED_RELEASE='de92e4f5a706d331f8e8fd3bda929e420926f3a2'
settings=get_settings()
if settings.release_sha != EXPECTED_RELEASE:
    raise SystemExit('RELEASE_NOT_READY')
with SessionLocal() as db:
    task=db.scalar(select(Task).where(Task.id==TASK,Task.assigned_agent==AGENT))
    if task is None or db.get(Product,task.product_id).slug!='servgo':
        raise SystemExit('EXACT_OWNED_TASK_NOT_FOUND')
    source,state,approval,payload=records(db,task)
    value=json.loads(state.content)
    if task.status in {TaskStatus.QUEUED,TaskStatus.RUNNING,TaskStatus.COMPLETED}:
        print('EXACT_TASK_ALREADY_ACTIVE_OR_COMPLETE='+task.status.value)
    elif task.status==TaskStatus.FAILED and value.get('error')=='science_unsupported' and payload.recovery_policy_version==0:
        before=source.content; previous=approval.reason
        upgrade_recovery_job(db,task.product_id,task.id,settings,decided_by='owner-chat-20261228-recovery-policy',
            confirmed=True,request_digest=digest(source.content))
        db.expire_all(); task=db.get(Task,TASK); source,state,approval,payload=records(db,task)
        if source.content!=before or approval.reason!=previous or payload.recovery_policy_version!=1 or payload.max_api_calls!=70:
            raise SystemExit('READBACK_MISMATCH')
        print('EXACT_TASK_RECOVERY_QUEUED=true;MAX_STARTED=70;ORIGINAL_APPROVAL_UNCHANGED=true')
    else:
        print('EXACT_TASK_NOT_CHANGED='+task.status.value+';NEW_POLICY='+str(payload.recovery_policy_version))
        if task.status==TaskStatus.FAILED:
            print('STOP_REASON='+str(value.get('error','unknown')))
