"""Resume the already upgraded exact owner draft, never change its ceiling."""
from uuid import UUID
import json, hashlib, subprocess, time
from app.core.config import get_settings
from app.db.session import SessionLocal
from app.models.domain import Task,TaskStatus,Product
from app.content.whiteboard.jobs import AGENT,records,resume_job,started_attempts,job_directory
from app.content.whiteboard.recovery_policy import safe_advisory_completion,VISION_MODELS,CLAUDEHUB_VISION_MODEL,CLAUDEHUB_VISION_RESERVE

TASK=UUID('1ab455e9-9a1a-4890-8c24-e1c50086ed39')
settings=get_settings()
if settings.release_sha!='14e0a8c5424e583f62b907255605a06bce749e3b':raise SystemExit('RELEASE_NOT_READY')
with SessionLocal() as db:
    task=db.get(Task,TASK)
    if task is None or task.assigned_agent!=AGENT or db.get(Product,task.product_id).slug!='servgo':raise SystemExit('EXACT_OWNED_TASK_NOT_FOUND')
    source,state,approval,payload=records(db,task)
    value=json.loads(state.content)
    if payload.recovery_policy_version!=1 or payload.max_api_calls!=70 or approval.status!='approved':raise SystemExit('APPROVAL_NOT_MATCHING')
    if task.status in {TaskStatus.QUEUED,TaskStatus.RUNNING,TaskStatus.COMPLETED}:
        print('EXACT_TASK_ALREADY_ACTIVE_OR_COMPLETE='+task.status.value,flush=True)
    elif task.status==TaskStatus.FAILED and value.get('failed_stage')=='visual_recheck' and value.get('error')=='provider_server_error' and value.get('recovery_recheck_switched') and started_attempts(value)<70:
        previous=source.content; previous_reason=approval.reason; previous_count=started_attempts(value)
        resume_job(db,task.product_id,task.id,confirmed=True,decided_by='owner-chat-20261228-claudehub-vision-reserve',extra_calls=0)
        db.expire_all();task=db.get(Task,TASK);source,state,approval,payload=records(db,task);value=json.loads(state.content)
        if source.content!=previous or approval.reason!=previous_reason or payload.max_api_calls!=70 or value.get('recovery_visual_advisory_only') or value.get('recovery_visual_critic_model') not in set(VISION_MODELS)-{CLAUDEHUB_VISION_MODEL,CLAUDEHUB_VISION_RESERVE} or started_attempts(value)!=previous_count:raise SystemExit('READBACK_MISMATCH')
        print('EXACT_TASK_CONTINUED_VISION_RESERVE=true;MODEL='+str(value.get('recovery_visual_critic_model'))+';ORIGINAL_APPROVAL_UNCHANGED=true;CAP=70;ALREADY_STARTED='+str(previous_count),flush=True)
    else:
        print('EXACT_TASK_NOT_CHANGED='+task.status.value+';STOP_REASON='+str(value.get('error','unknown'))+';SAFE_ADVISORY='+str(safe_advisory_completion(value)),flush=True)

# One authenticated SSH session, read-only after the single guarded mutation.
for attempt in range(36):
    with SessionLocal() as db:
        task=db.get(Task,TASK);_,state,_,payload=records(db,task);val=json.loads(state.content)
        p=job_directory(settings.products_root,task.product_id,task.id)/'output'/'video.mp4'
        data={'known_studio_product':str(task.product_id)=='04392041-ea09-4853-874e-8060bee7286c','status':task.status.value,'stage':val.get('stage'),'error':val.get('error'),'last_error':val.get('last_error'),'attempts_started':started_attempts(val),'limit':payload.max_api_calls,'recovery_policy':payload.recovery_policy_version,'tokens':val.get('provider_tokens',0),'progress_done':val.get('progress_done'),'progress_total':val.get('progress_total'),'retry_at':val.get('retry_at'),'media_passed':(val.get('content_guard_result') or {}).get('status')=='passed','video_bytes':p.stat().st_size if task.status.value=='completed' and p.is_file() else None,'visual_review_incomplete':bool((val.get('visual_review_result') or {}).get('final_review_unavailable_reason'))}
        if task.status==TaskStatus.COMPLETED and p.is_file() and not p.is_symlink():
            meta=json.loads(p.with_suffix('.json').read_text(encoding='utf-8'));h=hashlib.sha256()
            with p.open('rb') as f:
                for block in iter(lambda:f.read(1024*1024),b''):h.update(block)
            probe=json.loads(subprocess.run(['ffprobe','-v','error','-show_streams','-show_format','-of','json',str(p)],capture_output=True,check=True,timeout=20).stdout)
            data.update(hash_match=meta.get('video_sha256')==h.hexdigest(),duration_seconds=float(probe['format']['duration']),video_stream=any(s.get('codec_type')=='video' for s in probe['streams']),audio_stream=any(s.get('codec_type')=='audio' for s in probe['streams']))
        print('EXACT_VIDEO_STATE='+json.dumps(data,ensure_ascii=False),flush=True)
        if task.status in {TaskStatus.COMPLETED,TaskStatus.FAILED,TaskStatus.CANCELLED}:break
    time.sleep(10)
