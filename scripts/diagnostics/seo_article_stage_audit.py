"""Aggregate cost, scheduling and readiness for ServGo's SEO articles; read-only."""
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from statistics import median
import json, re
from sqlalchemy import select, text
from app.db.session import SessionLocal
from app.core.config import get_settings
from app.models.domain import Task, Product, Artifact, AgentRun, CostRecord, Publication
from app.seo.activation import SeoFactoryActivation, editorial_preferences
from app.seo.publishing import (static_problems, unsupported_servgo_pricing, servgo_buyer_intent_problems,
                                duplicate_page_problems, critic_verdict, CLEAN_CRITIC_STATUSES)
from app.workflows.article_contracts import ArticleArtifact

START = datetime(2026, 12, 8, 21, tzinfo=timezone.utc)
END = datetime(2026, 12, 25, 21, tzinfo=timezone.utc)
MSK = timezone(timedelta(hours=3))

def token(v):
    v=str(getattr(v,"value",v))
    return v if re.fullmatch(r"[a-zA-Z0-9_./:-]{1,180}",v) else "unknown"

def local(v):
    if v.tzinfo is None: v=v.replace(tzinfo=timezone.utc)
    return v.astimezone(MSK).date().isoformat()

def period(v):
    d=int(local(v)[-2:])
    return "09-12" if d <= 12 else ("13-18" if d <= 18 else "19-25")

def obj(raw):
    try:
        v=json.loads(raw); return v if isinstance(v,dict) else {}
    except (ValueError,TypeError):
        return {}

def summary(xs):
    return {"n": len(xs), "mean": round(sum(xs)/len(xs),1), "median": median(xs),
            "max": max(xs)} if xs else {"n": 0}

def main():
    report={}
    settings=get_settings()
    with SessionLocal() as db:
        if db.bind.dialect.name!="postgresql": raise RuntimeError("expected PostgreSQL")
        db.execute(text("SET TRANSACTION READ ONLY"))
        p=db.scalar(select(Product).where(Product.slug=="servgo"))
        if p is None: raise RuntimeError("owner product unavailable")
        act=db.get(SeoFactoryActivation,p.id)
        prefs=editorial_preferences(db,p.id,default_articles_per_day=settings.seo_articles_per_day,
            default_publications_per_day=settings.seo_publications_per_day,
            default_interval_days=settings.seo_servgo_autorun_interval_days)
        report["settings"]={"opt_in":bool(act and act.enabled),"article_generation_limit":prefs.articles_per_day,
            "publication_limit":prefs.publications_per_day,"planning_interval_days":prefs.autorun_interval_days,
            "horizon_days":prefs.autorun_horizon_days, "global_autorun":settings.seo_autorun_enabled,
            "servgo_autorun":settings.seo_servgo_autorun_enabled,"reserve":settings.seo_reserve_enabled,
            "repair":settings.seo_held_repair_enabled,"schema_recovery":settings.seo_schema_recovery_enabled}
        rows=defaultdict(list); totals=defaultdict(lambda:[0,0,0,0])
        task_map={}; task_cost=defaultdict(lambda:[0,0,0])
        for incurred, model, stage_role, task_id, inp, out, details, status in db.execute(
            select(CostRecord.incurred_at,AgentRun.model,AgentRun.agent_name,Task.id,
                   CostRecord.input_tokens,CostRecord.output_tokens,CostRecord.details,Task.status)
            .select_from(CostRecord).join(AgentRun,AgentRun.id==CostRecord.agent_run_id)
            .join(Task,AgentRun.task_id==Task.id)
            .where(CostRecord.product_id==p.id,Task.product_id==p.id,
                   Task.title.like("SEO-ARTICLE:%"),CostRecord.incurred_at>=START,CostRecord.incurred_at<END)):
            detail=details if isinstance(details,dict) else {}
            key=(period(incurred),token(stage_role),token(detail.get("llm_stage")),
                 token(detail.get("response_model") or detail.get("model") or model))
            v=totals[key]; v[0]+=1; v[1]+=inp or 0; v[2]+=out or 0; v[3]+=int(inp is not None and out is not None)
            if inp is not None and out is not None: rows[key].append(inp+out)
            key2=(period(incurred),task_id); t=task_cost[key2];t[0]+=1;t[1]+=inp or 0;t[2]+=out or 0;task_map[task_id]=token(status)
        report["role_usage"]=[{"key":k,"calls":v[0],"input":v[1],"output":v[2],"known_usage":v[3],"total_per_call":summary(rows[k])} for k,v in totals.items()]
        report["article_usage"]={}
        for cohort in ("09-12","13-18","19-25"):
            selected=[(task,t) for (pr,task),t in task_cost.items() if pr==cohort]
            report["article_usage"][cohort]={"unique_tasks":len(selected),
                 "current_statuses":dict(Counter(task_map[task] for task,_ in selected)),
                 "calls":summary([t[0] for _,t in selected]),"tokens":summary([t[1]+t[2] for _,t in selected])}
        starts=Counter(); started_ids=defaultdict(Counter); planning=Counter(); states=Counter(); outputs=defaultdict(list)
        for tid,created,status in db.execute(select(Task.id,Task.created_at,Task.status).where(
            Task.product_id==p.id,Task.assigned_agent=="seo_factory",Task.created_at>=START,Task.created_at<END)):
            planning[(local(created),token(status))]+=1
        for tid,created in db.execute(select(Artifact.task_id,Artifact.created_at).join(Task,Task.id==Artifact.task_id)
            .where(Artifact.product_id==p.id,Task.product_id==p.id,Task.title.like("SEO-ARTICLE:%"),
                   Artifact.kind=="seo_article_started",Artifact.created_at>=START,Artifact.created_at<END)):
            starts[local(created)]+=1; started_ids[period(created)][tid]+=1
        report["planning"]=[{"date":k[0],"status":k[1],"count":v} for k,v in planning.items()]
        report["daily_starts"]=dict(starts)
        report["start_retries"]={k:{"distinct_tasks":len(v),"starts":sum(v.values()),"repeated_tasks":sum(n>1 for n in v.values())} for k,v in started_ids.items()}
        for name,provider,status,created,content in db.execute(select(AgentRun.agent_name,AgentRun.provider,AgentRun.status,
                    AgentRun.created_at,Artifact.content).select_from(AgentRun).join(Task,Task.id==AgentRun.task_id)
            .outerjoin(Artifact,(Artifact.agent_run_id==AgentRun.id)&(Artifact.kind=="content_stage_output"))
            .where(Task.product_id==p.id,Task.title.like("SEO-ARTICLE:%"),AgentRun.created_at>=START,AgentRun.created_at<END)):
            states[(period(created),token(name),token(provider),token(status))]+=1
            if content:
                data=obj(content)
                if "output" in data: outputs[token(name)].append(len(json.dumps(data["output"],ensure_ascii=False)))
        report["stage_runs"]=[{"key":k,"count":v} for k,v in states.items()]
        report["saved_output_characters"]={k:summary(v) for k,v in outputs.items()}
        preds=Counter(); blocking=Counter(); verdicts=Counter(); eligible=0
        pubids=set(db.scalars(select(Publication.artifact_id).where(Publication.product_id==p.id,Publication.channel=="own_site")))
        arts=list(db.scalars(select(Artifact).join(Task,Task.id==Artifact.task_id).where(Artifact.product_id==p.id,
                            Task.product_id==p.id,Task.title.like("SEO-ARTICLE:%"),Artifact.kind=="article")))
        for art in arts:
            st=token(art.status);preds[st]+=1
            if st in ("published","rejected") or art.id in pubids: continue
            try:
                a=ArticleArtifact.model_validate_json(art.content)
                v=critic_verdict(db,art.task_id,a.reader_article)
                verdicts[token(v)]+=1
                problems=static_problems(a)+unsupported_servgo_pricing(db,art,a)+servgo_buyer_intent_problems(db,art,a)+duplicate_page_problems(db,art,a)
                for x in problems:
                    # Only fixed diagnostic labels, never free-form content or query strings.
                    if "duplicate" in x.lower() or "repeat" in x.lower(): blocking["duplicate"]+=1
                    elif "intent" in x.lower(): blocking["search_intent"]+=1
                    elif "pricing" in x.lower() or "price" in x.lower(): blocking["pricing"]+=1
                    elif "leaked" in x.lower(): blocking["editorial_leak"]+=1
                    elif "description" in x.lower(): blocking["description"]+=1
                    elif "answer" in x.lower(): blocking["direct_answer"]+=1
                    else: blocking["static_other"]+=1
                if v not in CLEAN_CRITIC_STATUSES: blocking["critic_not_clear"]+=1
                if not problems and v in CLEAN_CRITIC_STATUSES: eligible+=1
            except (ValueError,TypeError): blocking["invalid_article"]+=1
        report["backlog"]={"artifact_states":dict(preds),"unpublished_critic_verdicts":dict(verdicts),
                           "blocking_signals_nonexclusive":dict(blocking),"passes_checked_content_gates":eligible}
        try:
            from app.company_profile import load_company_profile,render_company_profile
            from app.workflows.article_production import product_facts
            c=load_company_profile(settings.products_root,p.slug)
            stable=render_company_profile(c.profile) if c.profile is not None else (c.legacy_text or "")[:12000]
            facts=product_facts(stable)
            report["context_lengths"]={"profile_chars":len(stable),"facts_count":len(facts),
                                          "facts_json_chars":len(json.dumps(facts,ensure_ascii=False))}
        except Exception as e:
            report["context_lengths"]={"status":token(type(e).__name__)}
        db.rollback()
    print(json.dumps(report,ensure_ascii=True,separators=(",",":")))
if __name__=="__main__": main()
