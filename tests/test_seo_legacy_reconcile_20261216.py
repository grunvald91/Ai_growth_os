"""The one-time Actions batch must use the owner service and fail closed."""
import json

import pytest
from app.models.domain import Artifact, Product, TaskStatus
from app.seo import reconcile_servgo_legacy_20261216 as batch
from sqlalchemy import select
from test_seo_factory import env  # noqa: F401
from test_seo_owner_backlog import make_task


def test_owner_batch_is_read_only_until_exact_plan_confirmed(env):
    factory, _, pid = env
    with factory() as db:
        failed = make_task(db, pid, "CRM для салона красоты")
        active = make_task(db, pid, "CRM для салона красоты", TaskStatus.QUEUED)
        retry = make_task(db, pid, "Управление загрузкой мастеров")
        stale = make_task(db, pid, "Управление очередью")
        other = Product(name="Other", slug="other-batch")
        db.add(other)
        db.commit()
        foreign = make_task(db, other.id, "Чужая тема")
        scope = {str(failed.id): failed.updated_at.isoformat(),
                 str(retry.id): retry.updated_at.isoformat(),
                 str(stale.id): "stale",
                 str(foreign.id): foreign.updated_at.isoformat()}
        plan = batch.build_plan(db, pid, scope)
        assert [p["action"] for p in plan] == ["duplicate", "retry", None, None]
        assert [p["reason"] for p in plan[2:]] == ["stale_snapshot", "not_failed_or_not_found"]
        assert "CRM для" not in json.dumps(plan, ensure_ascii=False)
        assert not db.new and not db.dirty and not db.deleted
        with pytest.raises(ValueError):
            batch.apply_plan(db, pid, "wrong-digest", scope)
        assert failed.status == retry.status == TaskStatus.FAILED
        results = batch.apply_plan(db, pid, batch.digest(plan), scope)
        assert [r["outcome"] for r in results] == ["cancelled", "queued", "unchanged", "unchanged"]
        assert failed.status == TaskStatus.CANCELLED
        assert retry.status == active.status == TaskStatus.QUEUED
        assert stale.status == foreign.status == TaskStatus.FAILED
        for task, kind in [(failed, "seo_article_cancelled"), (retry, "seo_article_manual_retry")]:
            audit = db.scalar(select(Artifact).where(Artifact.task_id == task.id,
                                                     Artifact.kind == kind))
            assert json.loads(audit.content)["actor"] == batch.ACTOR
        after = batch.build_plan(db, pid, scope)
        assert all(r["action"] is None for r in after)


def test_batch_does_not_cancel_without_usable_concrete_successor(env):
    factory, _, pid = env
    with factory() as db:
        failed = make_task(db, pid, "CRM для студии")
        make_task(db, pid, "CRM для студии", TaskStatus.COMPLETED)
        scope = {str(failed.id): failed.updated_at.isoformat()}
        plan = batch.build_plan(db, pid, scope)
        assert plan[0]["action"] is None
        assert plan[0]["reason"] == "current_plan"
        assert failed.status == TaskStatus.FAILED
