"""One-time owner-authorized reserve grant for the exact two earlier video jobs.
No provider call here, no new jobs, no original request writes. The explicit
--topup-approved mode is restricted to the two audited originals and adds 14 ordinary and up to 7 bounded contingency slots each.
"""
import json
import sys
import time
from datetime import datetime, timezone
from sqlalchemy import select, func
from app.core.config import get_settings
from app.db.session import SessionLocal
from app.models.domain import Task, Product, Approval, AgentRun, TaskStatus
from app.content.whiteboard.jobs import (
    AGENT, records, owner_task, call_limit, budgeted_attempts, required_calls,
    started_attempts, digest, RESUME_ACTION, LEGACY_RESERVE_MARKER,
    LEGACY_TOPUP_MARKER, LEGACY_TOPUP_AUTHORIZATION, LEGACY_RESUME_MARKER, LEGACY_RESERVE_CANDIDATES, LEGACY_START, LEGACY_CUTOFF, job_directory,
)
from app.content.whiteboard.runtime import SingleCallStoryboardLLM

def report(index, **values):
    print("LEGACY_VIDEO " + json.dumps(dict(index=index, **values)), flush=True)

def target_ids(db, product):
    ids = list(db.scalars(select(Task.id).where(Task.product_id == product,
        Task.assigned_agent == AGENT, Task.created_at >= LEGACY_START, Task.created_at <= LEGACY_CUTOFF)
        .order_by(Task.created_at.desc(), Task.id.desc()).limit(2)))
    if len(ids) != 2:
        raise RuntimeError("exact_two_targets_required")
    return ids

def grant_two(db, settings, *, apply=False, topup=False):
    marker = LEGACY_TOPUP_MARKER if topup else LEGACY_RESERVE_MARKER
    product = db.execute(select(Product).where(Product.slug == "servgo").with_for_update()).scalar_one()
    ids = target_ids(db, product.id)
    plan = []
    existing = 0
    for index, tid in enumerate(ids, 1):
        task = owner_task(db, product.id, tid, lock=True)
        source, state, approval, payload = records(db, task, lock=True)
        value = json.loads(state.content)
        prior = db.scalar(select(Approval.id).where(Approval.product_id == product.id,
            Approval.artifact_id == source.id, Approval.action_type == RESUME_ACTION,
            Approval.decided_by == LEGACY_RESUME_MARKER, Approval.status == "approved").limit(1))
        previous_grant = db.scalar(select(Approval.id).where(Approval.product_id == product.id,
            Approval.artifact_id == source.id, Approval.action_type == RESUME_ACTION,
            Approval.decided_by.in_((LEGACY_RESERVE_MARKER, LEGACY_TOPUP_MARKER))).limit(1))
        if previous_grant:
            if (value.get('owner_chat_paid_attempt_cap') or {}).get('authorization') != marker:
                raise RuntimeError('different_previous_grant')
            existing += 1
            report(index, status=task.status.value, already_granted=True)
            continue
        remaining = call_limit(value, payload) - budgeted_attempts(value)
        needed = required_calls(payload.request, visual_review=payload.visual_review)
        # No successful storyboard means no media checkpoint can safely reduce
        # the count. An adaptive job reserves its maximum approved scene count.
        completed = db.scalar(select(func.count()).select_from(AgentRun).where(
            AgentRun.task_id == tid, AgentRun.status == "completed"))
        run_count = db.scalar(select(func.count()).select_from(AgentRun).where(AgentRun.task_id == tid))
        configured = SingleCallStoryboardLLM(settings).fallback_models(payload.models.storyboard)
        reason = None
        if prior is None or approval.status != "approved" or task.status != TaskStatus.FAILED:
            reason = "target_scope_or_status"
        elif (value.get("failed_stage") != "storyboard" or (value.get("diagnostic") or {}).get("http_status") != 502
              or payload.models.storyboard != "kimi-2.7" or payload.storyboard_reserves
              or payload.image_provider != "claudehub" or payload.visual_repair_from is not None
              or value.get("owner_chat_paid_attempt_cap") is not None):
            reason = "target_failure_or_approval_mismatch"
        elif completed or run_count != started_attempts(value):
            reason = "existing_completed_stage_or_ledger_mismatch"
        elif (call_limit(value, payload) != 36 or not 0 < remaining <= 22
              or any(model not in configured for model in LEGACY_RESERVE_CANDIDATES)):
            reason = "original_budget_or_config_mismatch"
        elif topup and (remaining != 22 or budgeted_attempts(value) != 14 or payload.request.duration_seconds != 'auto'
                        or payload.request.scenes != 6 or not payload.visual_review or payload.request.quality_policy_version != 2 or needed != 36):
            reason = 'audited_original_parameters_mismatch'
        elif needed > remaining + (21 if topup else 0):
            reason = "remaining_budget_insufficient"
        report(index, status=task.status.value, duration=payload.request.duration_seconds, scenes=payload.request.scenes,
               visual_review=payload.visual_review, quality_policy=payload.request.quality_policy_version,
               remaining=remaining, approved_additional=14 if topup else 0, contingency=7 if topup else 0, available=remaining+(21 if topup else 0),
               configured_reserve_match=all(model in configured for model in LEGACY_RESERVE_CANDIDATES),
               required=needed, completed_provider_stages=completed,
               eligible=reason is None, reason=reason)
        plan.append((task, source, state, value, payload, remaining, run_count, reason))
    if existing:
        if existing != 2:
            raise RuntimeError("partial_previous_grant")
        return ids, True
    if len(plan) != 2 or any(p[-1] for p in plan):
        return ids, False
    if not apply:
        return ids, True
    # Both targets checked/locked before any write. Commit both grants together.
    for index, (task, source, state, value, payload, remaining, run_count, _) in enumerate(plan, 1):
        baseline_started = started_attempts(value)
        original_extra_calls = int(value.get('extra_calls', 0))
        remaining += 21 if topup else 0
        data = {"request_digest": digest(source.content), "task_id": str(task.id),
            "primary": payload.models.storyboard, "reserves": list(LEGACY_RESERVE_CANDIDATES),
            "baseline_started": baseline_started, "baseline_runs": run_count,
            "max_additional": remaining, "call_limit": 57 if topup else 36}
        if topup:
            data.update(baseline_budgeted=14, authorization=LEGACY_TOPUP_AUTHORIZATION, original_extra_calls=original_extra_calls)
            value['extra_calls'] = original_extra_calls + 21
        grant = Approval(product_id=product.id, artifact_id=source.id, action_type=RESUME_ACTION,
            risk_level="YELLOW", status="approved", requested_by="owner", decided_by=marker,
            decided_at=datetime.now(timezone.utc), reason=json.dumps(data, sort_keys=True))
        db.add(grant)
        db.flush()
        value.update(owner_chat_paid_attempt_cap={"approval_id": str(grant.id), "authorization": marker,
            "baseline_runs": run_count, "max_additional": remaining},
            legacy_storyboard_baseline_started=baseline_started,
            active_storyboard_model=LEGACY_RESERVE_CANDIDATES[0],
            stage="queued", error=None, failed_stage=None, diagnostic=None, retry_at=None,
            resume_requested=True, resumes=int(value.get("resumes", 0))+1, auto_resumes=0)
        state.content = json.dumps(value)
        task.status = TaskStatus.QUEUED
        db.flush()
        _, _, _, effective = records(db, task, lock=True)
        if (effective.storyboard_reserves != list(LEGACY_RESERVE_CANDIDATES)
                or (topup and (call_limit(value, effective) != 57 or budgeted_attempts(value) != 14))):
            raise RuntimeError("grant_readback_failed")
    db.commit()
    print("LEGACY_VIDEO_BOTH_GRANTED; no_new_jobs; approved_topup_per_job=" + str(14 if topup else 0) + "; contingency_per_job=" + str(7 if topup else 0), flush=True)
    return ids, True

def monitor(settings, ids):
    for _ in range(40):
        with SessionLocal() as db:
            product = db.execute(select(Product.id).where(Product.slug=="servgo")).scalar_one()
            done = []
            for index, tid in enumerate(ids, 1):
                task = owner_task(db, product, tid)
                _, state, _, payload = records(db, task)
                value = json.loads(state.content)
                output = job_directory(settings.products_root, product, tid) / "output" / "video.mp4"
                complete = task.status == TaskStatus.COMPLETED and output.is_file() and output.stat().st_size>0 and bool(value.get("artifact_id"))
                report(index,status=task.status.value,stage=value.get("stage"), active_model=value.get("active_storyboard_model"),
                       remaining=call_limit(value,payload)-budgeted_attempts(value),
                       http_status=(value.get("diagnostic") or {}).get("http_status"),output_verified=complete)
                done.append((task.status, complete))
            if all(status in (TaskStatus.COMPLETED,TaskStatus.FAILED,TaskStatus.CANCELLED) for status,_ in done):
                print("LEGACY_VIDEO_BOTH_COMPLETE" if all(ok for _,ok in done) else "LEGACY_VIDEO_TERMINAL_NOT_BOTH_COMPLETE",flush=True)
                return
        time.sleep(30)
    print("LEGACY_VIDEO_MONITOR_WINDOW_ENDED",flush=True)

def main():
    settings = get_settings()
    with SessionLocal() as db:
        ids, eligible = grant_two(db, settings, apply="--apply" in sys.argv, topup="--topup-approved" in sys.argv)
    if not eligible:
        print("LEGACY_VIDEO_BLOCKED_NO_CHANGES",flush=True)
        return
    if "--apply" in sys.argv:
        monitor(settings, ids)

if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print("LEGACY_VIDEO_BLOCKED=" + type(exc).__name__,flush=True)
        sys.exit(1)
