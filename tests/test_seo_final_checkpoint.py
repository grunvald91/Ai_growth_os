"""Reuse only the exact, approved ServGo reader after a downstream failure."""
import json
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.models.domain import AgentRun, Artifact, Task, TaskStatus
from app.seo.activation import set_enabled
from app.seo.publishing import critic_verdict
from app.workflows import article_production as module
from app.workflows.article_contracts import ArticleArtifact
from test_articles import Settings, SequenceProvider, build_article_production, product  # noqa:F401
from test_seo_article import outputs_with_geo, request_for


@pytest.mark.asyncio
@pytest.mark.parametrize("review_state", ["clean", "changed_hash", "critical", "unreviewed", "changed_policy", "other_tenant"])
async def test_resume_final_reader_without_rebuying_approved_editor(db, product, tmp_path, monkeypatch, review_state):
    if review_state == "other_tenant":
        product.slug = "other-tenant"
    set_enabled(db, product.id, enabled=True, actor="test")
    task = Task(product_id=product.id, title=f"SEO-ARTICLE:{uuid4()}:a001",
                assigned_agent="content_factory", status=TaskStatus.QUEUED)
    db.add(task)
    db.commit()
    request = request_for(product).model_copy(update={
        "light": True, "task_id": task.id, "channel": "own_site",
    })
    outputs = outputs_with_geo()[:6]
    with monkeypatch.context() as failed_assembly:
        def fail(*args, **kwargs):
            raise ValueError("simulated failure after the final review")
        failed_assembly.setattr(module, "assemble_verified_draft", fail)
        first = SequenceProvider([*outputs, {"findings": []}])
        failed = await build_article_production(
            db, Settings(products_root=tmp_path), first, force_critic=True,
        ).run(request)
    assert failed.status == "failed"
    assert len(first.requests) == 7
    assert len(failed.checkpoint_artifact_ids) == 6
    editor_review = db.scalar(select(Artifact).where(
        Artifact.task_id == task.id, Artifact.kind == "seo_final_review"))
    proof = json.loads(editor_review.content)
    assert proof["status"] == "no_material_issues"
    if review_state == "changed_hash":
        proof["reader_hash"] = "changed"
    if review_state == "critical":
        proof["findings"] = [{"id": "test", "severity": "critical"}]
        proof["decisions"] = []
    if review_state == "unreviewed":
        proof["status"] = "skipped_invalid_original"
    if review_state == "changed_policy":
        from app.llm import critic
        monkeypatch.setattr(critic, "SERVGO_CRITIC_RULES", critic.SERVGO_CRITIC_RULES + " New rule.")
    editor_review.content = json.dumps(proof)
    db.get(Task, task.id).status = TaskStatus.QUEUED
    db.commit()
    second = SequenceProvider([] if review_state == "clean" else [outputs[5], {"findings": []}])
    result = await build_article_production(
        db, Settings(products_root=tmp_path), second, force_critic=True,
    ).run(request)
    assert result.status == "completed", result.error
    assert len(second.requests) == (0 if review_state == "clean" else 2)
    latest = db.get(AgentRun, result.run_ids[-1])
    assert (latest.provider == "checkpoint") is (review_state == "clean")
    artifact = db.scalar(select(Artifact).where(Artifact.task_id == task.id, Artifact.kind == "article"))
    parsed = ArticleArtifact.model_validate_json(artifact.content)
    assert critic_verdict(db, task.id, parsed.reader_article) == "no_material_issues"
