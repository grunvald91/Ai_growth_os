"""Owner-requested read-only ServGo cost audit. No generation; no private content in output."""
import json,re,math,hashlib
from datetime import datetime,timezone
from collections import defaultdict,Counter
from sqlalchemy import select,text,func
from app.core.config import get_settings
from app.db.session import SessionLocal
from app.models.domain import Task,TaskStatus,Product,AgentRun,CostRecord
from urllib.parse import urlsplit
import httpx
CUT=datetime(2026,12,28,8,13,tzinfo=timezone.utc)
def label(value):
    return value if isinstance(value,str) and re.fullmatch(r'[A-Za-z0-9._:/-]{1,128}',value) else 'unknown'
def num(x):
    return x if type(x) in (int,float) and math.isfinite(x) and x>=0 else None
s=get_settings()
print('VIDEO_RELEASE='+label(s.release_sha))
with SessionLocal() as db:
    db.execute(text('SET TRANSACTION READ ONLY'))
    q=select(Task.id,Task.created_at,Task.updated_at).join(Product,Product.id==Task.product_id).where(
        Product.slug=='servgo',Task.assigned_agent=='whiteboard_renderer',
        Task.status==TaskStatus.COMPLETED,Task.created_at>=CUT).order_by(Task.created_at.desc()).limit(8)
    tasks=list(db.execute(q))
    print('VIDEO_NEW_COMPLETED='+str(len(tasks)))
    if not tasks:raise SystemExit(0)
    u=urlsplit(s.xai_base_url)
    if u.scheme!='https' or u.hostname!='api.claudehub.fun' or u.path.rstrip('/')!='/v1' or not s.xai_api_key:
        raise SystemExit('CATALOG_CONFIG_INVALID')
    with httpx.Client(base_url=s.xai_base_url.rstrip('/')+'/',timeout=20,trust_env=False,follow_redirects=False) as c:
        rsp=c.get('models',headers={'Authorization':'Bearer '+s.xai_api_key})
        print('VIDEO_CATALOG_HTTP='+str(rsp.status_code))
        rates={label(m.get('id')):m.get('pricing',{}) for m in rsp.json().get('data',[]) if isinstance(m,dict)} if rsp.status_code==200 else {}
    for task,created,updated in tasks:
        runs=list(db.execute(select(AgentRun.id,AgentRun.agent_name,AgentRun.provider,AgentRun.model,
                                    AgentRun.status,AgentRun.output_references).where(AgentRun.task_id==task)))
        groups=defaultdict(Counter)
        costs=db.execute(select(CostRecord.currency,func.sum(CostRecord.amount)).join(
            AgentRun,AgentRun.id==CostRecord.agent_run_id).where(AgentRun.task_id==task).group_by(CostRecord.currency)).all()
        for rid,stage,provider,model,status,refs in runs:
            attempts=[x for x in (refs or []) if isinstance(x,dict) and x.get('kind')=='whiteboard_provider_attempt']
            if not attempts and provider and model:
                groups[(label(stage),label(provider),label(model))]['missing_trace_runs']+=1
            for event in attempts:
                m=label(event.get('requested_model') or model)
                g=groups[(label(stage),label(provider),m)]
                g['attempts']+=1
                statuscode=event.get('http_status')
                if type(statuscode) is not int or not 200<=statuscode<300:
                    g['non_2xx_or_transport']+=1;continue
                g['success_posts']+=1
                inp,out=num(event.get('prompt_tokens')),num(event.get('completion_tokens'))
                chars=num(event.get('billable_characters_count'))
                if chars is not None:g['speechify_billed_chars']+=chars
                elif provider in ('speechify','fish_audio'):g['speech_chars_missing']+=1
                if provider in ('speechify','fish_audio'):continue
                p=rates.get(m) or {}
                rp=num(p.get('price_per_request_usd')) if isinstance(p,dict) else None
                ri=num(p.get('price_input_per_1m_usd')) if isinstance(p,dict) else None
                ro=num(p.get('price_output_per_1m_usd')) if isinstance(p,dict) else None
                if rp is not None:
                    g['priced_requests']+=1;g['computed_usd']+=rp
                elif inp is not None and out is not None and ri is not None and ro is not None:
                    g['priced_text_calls']+=1;g['input_tokens']+=inp;g['output_tokens']+=out
                    g['computed_usd']+=(inp*ri+out*ro)/1000000
                else:
                    g['unpriced_success_posts']+=1
                    if inp is not None:g['input_tokens']+=inp
                    if out is not None:g['output_tokens']+=out
        print('VIDEO_COST='+json.dumps({'job':hashlib.sha256(str(task).encode()).hexdigest()[:10],
            'created':created.isoformat(),'updated':updated.isoformat(),
            'agent_runs':len(runs),'cost_records':{label(k):float(v) for k,v in costs},
            'stages':[{'stage':k[0],'provider':k[1],'model':k[2],**dict(g)} for k,g in sorted(groups.items())]},ensure_ascii=False))
