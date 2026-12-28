"""Read only exact completed task transport traces, not content or IDs."""
from uuid import UUID
import json,re,hashlib
from sqlalchemy import select
from app.core.config import get_settings
from app.db.session import SessionLocal
from app.models.domain import Task,Product,AgentRun
from app.content.whiteboard.jobs import AGENT,records,job_directory
TASK=UUID('1ab455e9-9a1a-4890-8c24-e1c50086ed39')
settings=get_settings()
if settings.release_sha!='14e0a8c5424e583f62b907255605a06bce749e3b':raise SystemExit('RELEASE_NOT_READY')
def safe(x):
    return x if isinstance(x,str) and re.fullmatch(r'[A-Za-z0-9._:/-]{1,150}',x) else None
with SessionLocal() as db:
    t=db.get(Task,TASK)
    if t is None or t.assigned_agent!=AGENT or db.get(Product,t.product_id).slug!='servgo':raise SystemExit('EXACT_OWNED_TASK_NOT_FOUND')
    _,state,_,payload=records(db,t)
    runs=list(db.scalars(select(AgentRun).where(AgentRun.task_id==TASK).order_by(AgentRun.started_at)))
    for r in runs:
        events=[]
        for e in r.output_references or []:
            if isinstance(e,dict) and e.get('kind')=='whiteboard_provider_attempt':
                events.append({**{k:e[k] for k in ('http_status','total_tokens','prompt_tokens','completion_tokens','elapsed_ms') if type(e.get(k)) is int and e[k]>=0},'model':safe(e.get('requested_model')),'reason':safe(e.get('reason'))})
        print('VIDEO_TRACE='+json.dumps({'stage':safe(r.agent_name),'provider':safe(r.provider),'model':safe(r.model),'status':safe(r.status),'traces':events}))
    folder=job_directory(settings.products_root,t.product_id,t.id)/'stages'
    m=folder/'manifest.json'
    if m.is_file() and not m.is_symlink() and m.stat().st_size<=64000:
        stages=json.loads(m.read_text()).get('stages',{})
        for name,st in stages.items():
            if isinstance(name,str) and re.fullmatch(r'[A-Za-z0-9-]{1,100}',name):
                print('VIDEO_STAGE='+json.dumps({'name':name,'status':safe(st.get('status')),'size_bytes':st.get('size_bytes') if type(st.get('size_bytes')) is int else None}))
        for name in ('science-corrected-storyboard','storyboard'):
            st=stages.get(name,{});p=folder/(name+'.data')
            if st.get('status')!='complete' or not p.is_file() or p.is_symlink() or p.stat().st_size>64000:continue
            data=p.read_bytes()
            if hashlib.sha256(data).hexdigest()!=st.get('sha256'):continue
            try:
                raw=json.loads(data);scenes=raw.get('scenes',[])
                counts=[]
                for scene in scenes:
                    if not isinstance(scene,dict):continue
                    texts={}
                    for key in ('narration','voiceover','spoken_text','speech','text'):
                        if isinstance(scene.get(key),str):texts[key]=len(scene[key])
                    beats=scene.get('beats') or []
                    bt=0
                    for beat in beats:
                        if isinstance(beat,dict):
                            for key in ('narration','voiceover','spoken_text','speech','text'):
                                if isinstance(beat.get(key),str):bt+=len(beat[key]);break
                    counts.append({'scene_fields':texts,'beat_chars':bt,'beats':len(beats)})
                print('VIDEO_TEXT_COUNTS='+json.dumps({'checkpoint':name,'scene_count':len(scenes),'counts':counts}))
            except (ValueError,TypeError):pass
