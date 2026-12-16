"""One-time owner-authorized reconciliation of the audited 2026-12-16 ServGo SEO backlog.

Run only via the owner-gated production Actions workflow. No direct task writes,
deletions, raw request text, or generation calls. Existing owner services perform
the state changes and write their usual audit records.
"""
import argparse
import hashlib
import json
import os
from collections import Counter
from pathlib import Path
from uuid import UUID

from sqlalchemy import select

from app.models.domain import Product, Task
from app.seo import article_retry, backlog

ACTOR = "github-actions:grunvald91:legacy-seo-20261216"
# Exact versions from the successful production read-only audit 49713893158.
SCOPE = {
    "7fa9f470-d42b-407b-830a-10ad6c077a59": "2026-12-06T11:23:46.201353+00:00",
    "1a84b2cd-8b66-4460-ae75-d74826a3a2ec": "2026-12-06T10:55:21.563456+00:00",
    "f8116a25-b52e-427c-b742-e3440948552d": "2026-12-06T10:24:14.347928+00:00",
    "d5b57570-25a7-423a-a0bb-d996f20587cb": "2026-12-02T17:09:23.436264+00:00",
    "6fb74df8-0f73-427d-a46a-2c8ac61a36c6": "2026-12-02T16:30:51.242413+00:00",
    "c6da33ee-006d-4c77-b219-06999be382eb": "2026-12-02T15:20:26.274814+00:00",
    "cf2aca2f-4223-4e92-9f3c-3d6316b5148a": "2026-12-02T15:18:04.927788+00:00",
    "cfff6482-c797-40cb-a445-248176247c5e": "2026-12-02T15:06:52.631809+00:00",
    "35ab2f09-9704-4ba3-872c-78157f8f3cd8": "2026-12-02T13:47:06.487944+00:00",
    "4940bd0f-70bd-437d-835c-e162b9df6aeb": "2026-12-02T12:17:23.512985+00:00",
}
RETRY_LIMIT = 6


def _decision(db, product_id, task_id, expected, row):
    result = {"task_id": task_id, "expected_updated_at": expected, "action": None}
    if row is None:
        return {**result, "reason": "not_failed_or_not_found"}
    if row["updated_at"] != expected:
        return {**result, "reason": "stale_snapshot"}
    if not row["can_cancel"]:
        return {**result, "reason": "existing_work"}
    recommendation = row["recommendation"]
    published = sorted(str(a["article_id"]) for a in row["published"])
    successors = sorted(
        ({"task_id": str(s["task_id"]), "status": s["status"],
          "article_states": sorted(s["article_states"])}
         for s in row["successors"]
         if s["status"] in {"queued", "running", "waiting_approval"}
         or (s["status"] == "completed" and
             any(a != "rejected" for a in s["article_states"]))),
        key=lambda s: s["task_id"])
    if published or (recommendation == "current_plan" and successors):
        return {**result, "action": "duplicate", "reason": recommendation,
                "published_ids": published, "successors": successors}
    if recommendation == "consumer_intent":
        return {**result, "action": "outdated", "reason": recommendation}
    if recommendation == "retry":
        try:
            article_retry.inspect_failed_article(
                db, product_id=product_id, task_id=UUID(task_id))
        except article_retry.RecoveryBlocked as exc:
            return {**result, "reason": exc.code}
        except (LookupError, ValueError):
            return {**result, "reason": "manual_retry_not_eligible"}
        return {**result, "action": "retry", "reason": "manual_retry_eligible"}
    return {**result, "reason": recommendation}


def build_plan(db, product_id, scope=SCOPE):
    rows = {str(r["task_id"]): r for r in backlog.failed_articles(db, product_id)}
    decisions = []
    retries = 0
    for task_id, expected in scope.items():
        item = _decision(db, product_id, task_id, expected, rows.get(task_id))
        if item["action"] == "retry":
            retries += 1
            if retries > RETRY_LIMIT:
                item.update(action=None, reason="owner_batch_retry_limit")
        decisions.append(item)
    return decisions


def digest(plan):
    return hashlib.sha256(json.dumps(plan, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def apply_plan(db, product_id, expected_digest, scope=SCOPE, emit=None):
    approved = build_plan(db, product_id, scope)
    if digest(approved) != expected_digest:
        raise ValueError("Production plan changed since dry-run; no actions applied")
    outcomes = []
    for item in approved:
        task_id = item["task_id"]
        action = item["action"]
        result = {"task_id": task_id, "action": action, "reason": item["reason"]}
        if action is None:
            result["outcome"] = "unchanged"
        else:
            db.expire_all()
            current = next((r for r in backlog.failed_articles(db, product_id)
                            if str(r["task_id"]) == task_id), None)
            fresh = _decision(db, product_id, task_id, item["expected_updated_at"], current)
            if fresh != item:
                result["outcome"] = "changed_after_plan"
            else:
                try:
                    result["outcome"] = backlog.resolve_failed_article(
                        db, product_id=product_id, task_id=UUID(task_id),
                        expected_updated_at=item["expected_updated_at"], action=action, actor=ACTOR)
                except (LookupError, ValueError):
                    db.rollback()
                    result["outcome"] = "service_guard_rejected"
        outcomes.append(result)
        if emit:
            emit(result)
    return outcomes


def _assert_reviewed_runtime():
    # Allow another release only if both reviewed service implementations are identical.
    for module, expected in (
        (backlog, "c2cb426e9cdcf11c90f8796fb31d3c3f85257824"),
        (article_retry, "9dd65dbd67017846d173c0bc07f5db48a4988b08"),
    ):
        data = Path(module.__file__).read_bytes()
        blob_sha = hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest()
        if blob_sha != expected:
            raise RuntimeError("Reviewed production service version no longer matches")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--plan", action="store_true")
    mode.add_argument("--apply", metavar="PLAN_SHA256")
    args = parser.parse_args()
    _assert_reviewed_runtime()
    release = os.environ.get("RELEASE_SHA")
    if not release:
        raise RuntimeError("Deployed release identity unavailable")
    print("SEO_LEGACY_RELEASE=" + release, flush=True)
    from app.db.session import SessionLocal
    with SessionLocal() as db:
        product_id = db.scalar(select(Product.id).where(Product.slug == "servgo"))
        if product_id is None:
            raise RuntimeError("ServGo product not found")
        if args.plan:
            plan = build_plan(db, product_id)
            print("SEO_LEGACY_PLAN=" + json.dumps(
                {"digest": digest(plan), "actions": plan}, ensure_ascii=False), flush=True)
            return
        outcomes = apply_plan(db, product_id, args.apply,
            emit=lambda r: print("SEO_LEGACY_RESULT=" + json.dumps(r), flush=True))
        db.expire_all()
        states = {str(t.id): t.status.value for t in db.scalars(select(Task).where(
            Task.product_id == product_id, Task.id.in_([UUID(task_id) for task_id in SCOPE])))}
        remaining = backlog.failed_articles(db, product_id)
        print("SEO_LEGACY_VERIFIED=" + json.dumps({
            "outcomes": dict(Counter(r["outcome"] for r in outcomes)),
            "scoped_task_states": states,
            "remaining_failed_total": len(remaining),
            "remaining_scoped_failed": [str(r["task_id"]) for r in remaining
                                        if str(r["task_id"]) in SCOPE],
        }), flush=True)


if __name__ == "__main__":
    main()
