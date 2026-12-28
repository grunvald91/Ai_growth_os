"""Read-only cost records and token estimates for exact completed owner video."""
from uuid import UUID
from collections import Counter,defaultdict
import json,re
from sqlalchemy import select,or_
from app.core.config import get_settings
from app.db.session import SessionLocal
from app.models.domain import Task,TaskStatus,Product,AgentRun,ToolCall,CostRecord
from app.content.whiteboard.jobs import AGENT,records,started_attempts
TASK=UUID('1ab455e9-9a1a-4890-8c24-e1c50086ed39')
settings=get_settings()
if settings.release_sha!='14e0a8c5424e583f62b907255605a06bce749e3b':raise SystemExit('RELEASE_NOT_READY')
def safe(x):
    return x if isinstance(x,str) and re.fullmatch(r'[A-Za-z0-9._:/-]{1,150}',x) else None
def extract_numeric(d):
    if not isinstance(d,dict):return {}
    return {k:v for k,v in d.items() if isinstance(k,str) and (re.search(r'token|cost|price|amount|char|duration|count|bill',k,re.I)) and type(v) in (int,float)}
def cost_rows(db,task_id,product_id,detail=False):
    runs=list(db.scalars(select(AgentRun).where(AgentRun.task_id==task_id)))
    calls=list(db.scalars(select(ToolCall).where(ToolCall.task_id==task_id)))
    runs_by={x.id:x for x in runs}; calls_by={x.id:x for x in calls}
    costs=list(db.scalars(select(CostRecord).where(CostRecord.product_id==product_id,or_(CostRecord.agent_run_id.in_(list(runs_by)),CostRecord.tool_call_id.in_(list(calls_by))))))
    totals=defaultdict(float)
    for row in costs:
        totals[row.currency]+=float(row.amount)
        if detail:
            ar=runs_by.get(row.agent_run_id); tc=calls_by.get(row.tool_call_id); d=row.details or {}
            print('VIDEO_COST_ROW='+json.dumps({'category':safe(row.category),'provider':safe(row.provider),'amount':float(row.amount),'currency':safe(row.currency),'input_tokens':row.input_tokens,'output_tokens':row.output_tokens,'agent':safe(ar.agent_name) if ar else None,'model':safe(ar.model) if ar else safe(d.get('model')),'tool':safe(tc.tool_name) if tc else None,'operation':safe(tc.operation) if tc else None,'stage':safe(d.get('stage')),'numeric':extract_numeric(d)}))
    if detail:
        for ar in runs:
            print('VIDEO_AGENT_ROW='+json.dumps({'agent':safe(ar.agent_name),'provider':safe(ar.provider),'model':safe(ar.model),'status':safe(ar.status),'cost_rows':len([x for x in costs if x.agent_run_id==ar.id])}))
        for t in calls:
            d=t.response_data or {}; req=t.request_data or {}
            usage=d.get('usage') if isinstance(d.get('usage'),dict) else {}
            print('VIDEO_TOOL_ROW='+json.dumps({'tool':safe(t.tool_name),'operation':safe(t.operation),'status':safe(t.status),'model':safe(req.get('model')) or safe(d.get('model')),'numeric':extract_numeric(d),'usage':extract_numeric(usage),'cost_rows':len([x for x in costs if x.tool_call_id==t.id])}))
    return {'agent_runs':len(runs),'tool_calls':len(calls),'cost_rows':len(costs),'totals':dict(totals)}
with SessionLocal() as db:
    task=db.get(Task,TASK)
    if task is None or task.assigned_agent!=AGENT or db.get(Product,task.product_id).slug!='servgo':raise SystemExit('EXACT_OWNED_TASK_NOT_FOUND')
    _,state,_,payload=records(db,task);v=json.loads(state.content)
    print('VIDEO_COST_EXACT='+json.dumps({'status':task.status.value,'attempts':started_attempts(v),'provider_tokens':v.get('provider_tokens'),**cost_rows(db,TASK,task.product_id,True)}))
    # Analogous recent completed jobs of same owner workspace, without leaking titles or content.
    recent=list(db.scalars(select(Task).where(Task.product_id==task.product_id,Task.assigned_agent==AGENT,Task.status==TaskStatus.COMPLETED,Task.id!=TASK).order_by(Task.updated_at.desc()).limit(5)))
    for t in recent:
        print('VIDEO_COST_RECENT='+json.dumps({'created':t.created_at.isoformat(),**cost_rows(db,t.id,task.product_id)}))
