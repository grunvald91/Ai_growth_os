"""Read-only, owner-product-scoped audit. No media or prompts leave the database."""
from collections import Counter
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
import re
from sqlalchemy import select, text
from app.db.session import SessionLocal
from app.models.domain import Task, Product, Artifact, AgentRun, CostRecord

START = datetime(2026, 12, 8, 21, tzinfo=timezone.utc)
END = datetime(2026, 12, 25, 21, tzinfo=timezone.utc)
MSK = timezone(timedelta(hours=3))
KINDS = ("whiteboard_request", "whiteboard_job_state", "whiteboard_video")

def token(value):
    value = str(getattr(value, "value", value))
    return value if re.fullmatch(r"[a-zA-Z0-9_./:-]{1,180}", value) else "unknown"

def object_or_empty(raw):
    try:
        v = json.loads(raw)
        return v if isinstance(v, dict) else {}
    except (ValueError, TypeError):
        return {}

def period(day):
    return "09-12" if day <= 12 else ("13-18" if day <= 18 else "19-25")

def main():
    report = {"scope": "servgo", "jobs": []}
    with SessionLocal() as db:
        if db.bind.dialect.name != "postgresql":
            raise RuntimeError("expected PostgreSQL read-only transaction")
        db.execute(text("SET TRANSACTION READ ONLY"))
        owner_id = db.scalar(select(Product.id).where(Product.slug == "servgo"))
        if owner_id is None:
            print(json.dumps({"scope": "servgo", "status": "not_found"}))
            return
        rows = list(db.execute(select(Task.id, Task.created_at, Task.status)
            .where(Task.product_id == owner_id, Task.assigned_agent == "whiteboard_renderer",
                   Task.created_at >= START, Task.created_at < END)
            .order_by(Task.created_at, Task.id).limit(301)))
        if len(rows) > 300:
            print(json.dumps({"scope": "servgo", "status": "too_many_jobs"}))
            return
        for task_id, created, status in rows:
            artifacts = {}
            for kind, body in db.execute(select(Artifact.kind, Artifact.content)
                .where(Artifact.product_id == owner_id, Artifact.task_id == task_id,
                       Artifact.kind.in_(KINDS))
                .order_by(Artifact.created_at, Artifact.id)):
                artifacts[kind] = object_or_empty(body)
            payload = artifacts.get("whiteboard_request", {})
            req = payload.get("request", {})
            if not isinstance(req, dict): req = {}
            models = payload.get("models", {})
            if not isinstance(models, dict): models = {}
            state = artifacts.get("whiteboard_job_state", {})
            video = artifacts.get("whiteboard_video", {})
            stage_counts = Counter(); post_counts = Counter(); trace_status = Counter()
            runs_n = 0; trace_n = 0; runs_without_trace = 0; unknown_cost_rows = 0
            raw_cost = {}; verified_cost = {}; tokens_in = tokens_out = cost_rows = 0
            for rid, stage, provider, model, rstatus, refs in db.execute(
                select(AgentRun.id, AgentRun.agent_name, AgentRun.provider, AgentRun.model,
                       AgentRun.status, AgentRun.output_references).where(AgentRun.task_id == task_id)):
                runs_n += 1
                stage_counts["|".join(map(token, (stage, provider, model, rstatus)))] += 1
                trace = [e for e in (refs or []) if isinstance(e, dict)
                         and e.get("kind") == "whiteboard_provider_attempt"]
                if not trace: runs_without_trace += 1
                for e in trace:
                    trace_n += 1
                    post_counts["|".join(map(token, (stage, e.get("requested_model", model))))] += 1
                    trace_status["|".join(map(token, (stage, e.get("http_status", e.get("reason", "unknown")))))] += 1
                for category, currency, amount, inp, out, details in db.execute(
                    select(CostRecord.category, CostRecord.currency, CostRecord.amount,
                           CostRecord.input_tokens, CostRecord.output_tokens, CostRecord.details)
                    .where(CostRecord.agent_run_id == rid, CostRecord.product_id == owner_id)):
                    cost_rows += 1
                    key = "|".join(map(token, (stage, category, currency)))
                    raw_cost[key] = raw_cost.get(key, Decimal(0)) + (amount or Decimal(0))
                    tokens_in += inp or 0
                    tokens_out += out or 0
                    if isinstance(details, dict) and details.get("cost_known") is True:
                        verified_cost[key] = verified_cost.get(key, Decimal(0)) + (amount or Decimal(0))
                    else: unknown_cost_rows += 1
            date = created.astimezone(MSK).date()
            report["jobs"].append({
                "date": date.isoformat(), "period": period(date.day), "status": token(status),
                "target_seconds": req.get("duration_seconds"), "target_scenes": req.get("scenes"),
                "actual_seconds": video.get("duration_seconds"), "actual_scenes": video.get("scene_count"),
                "style": token(req.get("visual_style", "whiteboard_marker")),
                "visual_review": bool(payload.get("visual_review")),
                "quality_version": req.get("quality_policy_version", 0),
                "science_mode": token(req.get("science_mode", "general")),
                "models": {k: token(models.get(k)) for k in ("storyboard","image","regions","speech")},
                "state_calls": state.get("calls"), "attempts_started": state.get("attempts_started"),
                "auto_resumes": state.get("auto_resumes", 0), "outage_attempts": state.get("provider_outage_attempts", 0),
                "failure": token(state.get("error")), "stage_counts": dict(stage_counts),
                "run_count": runs_n, "trace_count": trace_n, "untraced_runs": runs_without_trace,
                "post_counts": dict(post_counts), "trace_status": dict(trace_status),
                "cost_rows": cost_rows, "unknown_cost_rows": unknown_cost_rows,
                "recorded_amounts": {k: str(v) for k,v in raw_cost.items()},
                "explicit_known_amounts": {k: str(v) for k,v in verified_cost.items()},
                "input_tokens": tokens_in, "output_tokens": tokens_out,
            })

        # Platform-wide operational totals only: no company IDs/names, prompts, content,
        # request identifiers or customer records. This separates video from other usage.
        report["other_usage"] = []
        groups = {}
        for created, product_id, category, provider, amount, currency, inp, out, details, agent, model, task_agent in db.execute(
            select(CostRecord.incurred_at, CostRecord.product_id, CostRecord.category,
                   CostRecord.provider, CostRecord.amount, CostRecord.currency, CostRecord.input_tokens,
                   CostRecord.output_tokens, CostRecord.details, AgentRun.agent_name, AgentRun.model,
                   Task.assigned_agent)
            .select_from(CostRecord)
            .outerjoin(AgentRun, AgentRun.id == CostRecord.agent_run_id)
            .outerjoin(Task, Task.id == AgentRun.task_id)
            .where(CostRecord.incurred_at >= START, CostRecord.incurred_at < END)):
            details = details if isinstance(details, dict) else {}
            day = created.astimezone(MSK).date().day
            name = token(details.get("response_model") or details.get("model") or model)
            kind = token(details.get("task_type") or task_agent or agent)
            stage = token(details.get("llm_stage") or agent or category)
            key = (period(day), "servgo" if product_id == owner_id else "other", name, kind, stage,
                   token(category), token(provider), token(currency))
            g = groups.setdefault(key, {"rows": 0, "input_tokens": 0, "output_tokens": 0,
                                         "rows_with_known_usage": 0, "rows_explicit_cost_known": 0,
                                         "amount_field_total": Decimal(0), "estimate_field_total": Decimal(0)})
            g["rows"] += 1
            g["input_tokens"] += inp or 0
            g["output_tokens"] += out or 0
            g["rows_with_known_usage"] += int(inp is not None and out is not None)
            g["rows_explicit_cost_known"] += int(details.get("cost_known") is True)
            g["amount_field_total"] += amount or Decimal(0)
            if details.get("estimate_known") is True:
                try:
                    v = Decimal(str(details.get("estimated_amount_usd")))
                    if v.is_finite() and v >= 0: g["estimate_field_total"] += v
                except (ValueError, ArithmeticError):
                    pass
        for key, g in groups.items():
            report["other_usage"].append({"key": key, **{k: str(v) if isinstance(v, Decimal) else v for k,v in g.items()}})
        report["other_runs"] = []
        run_groups = Counter()
        for created, product_id, agent, model, provider, status, task_agent in db.execute(
            select(AgentRun.created_at, Task.product_id, AgentRun.agent_name, AgentRun.model,
                   AgentRun.provider, AgentRun.status, Task.assigned_agent)
            .select_from(AgentRun)
            .join(Task, Task.id == AgentRun.task_id)
            .where(AgentRun.created_at >= START, AgentRun.created_at < END)):
            if str(agent).startswith("whiteboard_"): continue
            key = (period(created.astimezone(MSK).date().day),
                   "servgo" if product_id == owner_id else "other",
                   *map(token, (agent, model, provider, status, task_agent)))
            run_groups[key] += 1
        report["other_runs"] = [{"key": k, "count": n} for k,n in run_groups.items()]
        db.rollback()
    try:
        from app.core.config import get_settings
        from app.llm.router_store import read_state, role_override
        settings = get_settings()
        router = read_state(settings)
        report["runtime"] = {"release": token(settings.release_sha), "revision": router.revision,
            "enabled": router.config.enabled, "llm": token(settings.llm_model),
            "dispatcher": token(settings.dispatcher_llm_model),
            "storyboard_default": token(settings.whiteboard_storyboard_model),
            "storyboard_override": [token(x) for x in role_override(settings, "whiteboard_storyboard")],
            "overrides": {token(k): [token(x) for x in v]
                          for k,v in router.config.overrides.items() if isinstance(v,list)}}
    except Exception as exc:
        report["runtime"] = {"status": "unavailable", "reason": type(exc).__name__}
    print(json.dumps(report, ensure_ascii=True, separators=(",",":")))

if __name__ == "__main__":
    main()
