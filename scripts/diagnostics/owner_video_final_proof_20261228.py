"""Read-only final media guard, hash, and streams."""
from uuid import UUID
import json, hashlib, subprocess
from app.core.config import get_settings
from app.db.session import SessionLocal
from app.models.domain import Task,TaskStatus,Product
from app.content.whiteboard.jobs import AGENT,records,started_attempts,job_directory
TASK=UUID('1ab455e9-9a1a-4890-8c24-e1c50086ed39')
settings=get_settings()
if settings.release_sha!='14e0a8c5424e583f62b907255605a06bce749e3b':raise SystemExit('RELEASE_NOT_READY')
with SessionLocal() as db:
    task=db.get(Task,TASK)
    if task is None or task.assigned_agent!=AGENT or db.get(Product,task.product_id).slug!='servgo':raise SystemExit('EXACT_OWNED_TASK_NOT_FOUND')
    source,state,approval,payload=records(db,task);val=json.loads(state.content)
    if payload.recovery_policy_version!=1 or payload.max_api_calls!=70 or approval.status!='approved':raise SystemExit('APPROVAL_NOT_MATCHING')
    p=job_directory(settings.products_root,task.product_id,task.id)/'output'/'video.mp4'
    data={'known_studio_product':str(task.product_id)=='04392041-ea09-4853-874e-8060bee7286c','status':task.status.value,'stage':val.get('stage'),'error':val.get('error'),'attempts_started':started_attempts(val),'limit':payload.max_api_calls,'recovery_policy':payload.recovery_policy_version,'tokens':val.get('provider_tokens',0),'progress_done':val.get('progress_done'),'progress_total':val.get('progress_total'),'media_passed':(val.get('content_guard_result') or {}).get('status')=='passed','video_bytes':p.stat().st_size if task.status.value=='completed' and p.is_file() else None,'visual_review_incomplete':bool((val.get('visual_review_result') or {}).get('final_review_unavailable_reason'))}
    if task.status==TaskStatus.COMPLETED and p.is_file() and not p.is_symlink():
        meta=json.loads(p.with_suffix('.json').read_text(encoding='utf-8'));h=hashlib.sha256()
        with p.open('rb') as f:
            for block in iter(lambda:f.read(1024*1024),b''):h.update(block)
        probe=json.loads(subprocess.run(['ffprobe','-v','error','-show_streams','-show_format','-of','json',str(p)],capture_output=True,check=True,timeout=20).stdout)
        data.update(hash_match=meta.get('video_sha256')==h.hexdigest(),duration_seconds=float(probe['format']['duration']),video_stream=any(s.get('codec_type')=='video' for s in probe['streams']),audio_stream=any(s.get('codec_type')=='audio' for s in probe['streams']))
    print('EXACT_FINAL_MEDIA='+json.dumps(data,ensure_ascii=False),flush=True)
    if not all((data['status']=='completed',data['media_passed'],data['video_bytes'],data.get('hash_match'),data.get('video_stream'),data.get('audio_stream'))):raise SystemExit('MEDIA_NOT_VERIFIED')
