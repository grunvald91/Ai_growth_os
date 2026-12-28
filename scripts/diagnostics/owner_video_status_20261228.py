"""Read exact owner task state only; no private content or model calls."""
from uuid import UUID
import json
import hashlib
import subprocess
from app.core.config import get_settings
from app.db.session import SessionLocal
from app.models.domain import Task, Product
from app.content.whiteboard.jobs import AGENT, records, started_attempts, job_directory
from pathlib import Path
settings=get_settings(); task_id=UUID('1ab455e9-9a1a-4890-8c24-e1c50086ed39')
with SessionLocal() as db:
    task=db.get(Task,task_id)
    if task is None or task.assigned_agent!=AGENT or db.get(Product,task.product_id).slug!='servgo':raise SystemExit('EXACT_OWNED_TASK_NOT_FOUND')
    _,state,_,payload=records(db,task); val=json.loads(state.content)
    p=job_directory(settings.products_root,task.product_id,task.id)/'output'/'video.mp4'
    data={'status':task.status.value,'stage':val.get('stage'),'error':val.get('error'),'last_error':val.get('last_error'),'attempts_started':started_attempts(val),'limit':payload.max_api_calls,'recovery_policy':payload.recovery_policy_version,'tokens':val.get('provider_tokens',0),'progress_done':val.get('progress_done'),'progress_total':val.get('progress_total'),'retry_at':val.get('retry_at'),'media_passed':(val.get('content_guard_result') or {}).get('status')=='passed','video_bytes':p.stat().st_size if task.status.value=='completed' and p.is_file() else None}
    if task.status.value=='completed' and p.is_file() and not p.is_symlink():
        meta=json.loads(p.with_suffix('.json').read_text(encoding='utf-8'));h=hashlib.sha256()
        with p.open('rb') as f:
            for block in iter(lambda:f.read(1024*1024),b''):h.update(block)
        probe=json.loads(subprocess.run(['ffprobe','-v','error','-show_streams','-show_format','-of','json',str(p)],capture_output=True,check=True,timeout=20).stdout)
        data.update(hash_match=meta.get('video_sha256')==h.hexdigest(),duration_seconds=float(probe['format']['duration']),
            video_stream=any(s.get('codec_type')=='video' for s in probe['streams']),audio_stream=any(s.get('codec_type')=='audio' for s in probe['streams']))
    print('EXACT_VIDEO_STATE='+json.dumps(data,ensure_ascii=False))
