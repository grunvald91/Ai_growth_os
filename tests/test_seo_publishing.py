"""Clean AI critic publishes SEO articles automatically; failures are reviewable."""
import json

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.db.models import Base
from app.db.session import get_db
from app.main import app
from app.models.domain import AgentRun, Approval, Artifact, ArtifactStatus, Product, Publication
from app.seo.publishing import publish_if_clear, publish_owner_approved, slugify, reader_hash
from app.seo.activation import set_enabled
from app.sso.models import StudioBusinessLink
from app.workflows.article_contracts import ArticleArtifact
from test_articles import SequenceProvider, build_article_production, Settings
from test_seo_article import BRIEF, outputs_with_geo, request_for


@pytest.fixture
def env():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    with Session(engine, expire_on_commit=False) as db:
        product = Product(name="ServGo", slug="servgo")
        db.add(product)
        db.commit()
        set_enabled(db, product.id, enabled=True, actor='fixture-owner')
        yield db, product
    engine.dispose()


async def make_article(db, product, tmp_path, critic_status="no_material_issues", geo=True):
    outputs = outputs_with_geo(final=geo)
    workflow = build_article_production(db, Settings(products_root=tmp_path), SequenceProvider(outputs))
    result = await workflow.run(request_for(product))
    assert result.status == "completed", result.error
    if critic_status:
        run = db.scalar(select(AgentRun).where(AgentRun.task_id == result.task_id, AgentRun.agent_name == "marketing_editor"))
        review = db.scalar(select(Artifact).where(Artifact.agent_run_id == run.id,
                                                  Artifact.kind == "seo_final_review"))
        review.content = json.dumps({"status": critic_status, "reader_hash": reader_hash(
            ArticleArtifact.model_validate_json(db.get(Artifact, result.artifact_ids[0]).content).reader_article)})
        db.commit()
    return result.artifact_ids[0]


def auto_publish(db, product, tmp_path, article_id):
    outcome = publish_if_clear(db, article_id)
    assert outcome.published and outcome.slug
    return db.scalar(select(Publication).where(Publication.artifact_id == article_id))


def test_slugify_transliterates_russian_to_url_safe_text():
    assert slugify("Как вести запись клиентов?") == "kak-vesti-zapis-klientov"
    assert slugify("ё!!") == "e"
    assert slugify("???") == "article"


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["no_material_issues", "revised"])
async def test_clean_critic_publishes_without_owner_confirmation(env, tmp_path, status):
    db, product = env
    article_id = await make_article(db, product, tmp_path, status)
    outcome = publish_if_clear(db, article_id)
    assert outcome.published and outcome.slug == "kak-vesti-zapis-klientov"
    assert db.get(Artifact, article_id).status == ArtifactStatus.PUBLISHED
    publication = db.scalar(select(Publication))
    approval = db.get(Approval, publication.approval_id)
    assert approval.status == "approved" and approval.decided_by == "policy:critic_reviewed"
    assert publish_if_clear(db, article_id).reason == "already_published"
    assert publish_owner_approved(db) == 0
    # IndexNow is queued ONLY after publication, in the same database transaction.
    notices = list(db.scalars(select(Artifact).where(Artifact.kind == "geo_indexnow_outbox")))
    assert len(notices) == 1
    assert json.loads(notices[0].content)["url"] == "https://servgo.ru/blog/kak-vesti-zapis-klientov"


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [None, "all_rejected", "review_unavailable", "skipped_size_limit", "revision_unavailable"])
async def test_without_clean_critic_review_the_owner_decides(env, tmp_path, status):
    db, product = env
    article_id = await make_article(db, product, tmp_path, status)
    outcome = publish_if_clear(db, article_id)
    assert not outcome.published and "critic review" in outcome.reason
    assert db.get(Artifact, article_id).status == ArtifactStatus.AWAITING_APPROVAL
    approvals = list(db.scalars(select(Approval)))
    assert len(approvals) == 1 and approvals[0].status == "pending"
    assert not list(db.scalars(select(Publication)))
    publish_if_clear(db, article_id)  # asking again does not pile up approvals
    assert len(list(db.scalars(select(Approval)))) == 1


@pytest.mark.asyncio
async def test_same_company_cannot_publish_two_pages_for_one_query(env, tmp_path):
    db, product = env
    first = auto_publish(db, product, tmp_path, await make_article(db, product, tmp_path))
    second_id = await make_article(db, product, tmp_path)
    result = publish_if_clear(db, second_id)
    assert not result.published and "search query already has a published page" in result.reason
    assert first.external_reference == "/blog/kak-vesti-zapis-klientov"
    assert len(list(db.scalars(select(Publication)))) == 1


@pytest.mark.asyncio
async def test_identical_body_with_different_query_stays_unpublished(env, tmp_path):
    db, product = env
    auto_publish(db, product, tmp_path, await make_article(db, product, tmp_path))
    second_id = await make_article(db, product, tmp_path)
    row = db.get(Artifact, second_id)
    data = json.loads(row.content)
    data["seo"]["primary_query"] = "другой поисковый запрос"
    row.content = json.dumps(data, ensure_ascii=False)
    db.commit()
    result = publish_if_clear(db, second_id)
    assert not result.published and "identical article body" in result.reason
    assert len(list(db.scalars(select(Publication)))) == 1


@pytest.mark.asyncio
async def test_public_feed_shows_only_published_articles(env, tmp_path):
    db, product = env
    published = await make_article(db, product, tmp_path)
    held = await make_article(db, product, tmp_path, critic_status=None)
    auto_publish(db, product, tmp_path, published)
    publish_if_clear(db, held)
    app.dependency_overrides[get_db] = lambda: db
    try:
        with TestClient(app) as client:
            listing = client.get("/public/blog/servgo/articles")
            assert listing.status_code == 200
            assert [a["slug"] for a in listing.json()["articles"]] == ["kak-vesti-zapis-klientov"]
            full = client.get("/public/blog/servgo/articles/kak-vesti-zapis-klientov").json()
            assert full["direct_answer"] and len(full["faq"]) == 3 and full["stage"] == BRIEF.stage
            assert all(s["paragraphs"] or s["bullets"] for s in full["sections"])
            assert full["primary_query"] == BRIEF.primary_query
            assert client.get("/public/blog/servgo/articles/kak-vesti-zapis-klientov-2").status_code == 404
            assert client.get("/public/blog/unknown/articles").status_code == 404
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_held_article_goes_live_after_the_owner_approves_it(env, tmp_path):
    from app.content.review import approve_material
    from app.seo.publishing import publish_owner_approved
    db, product = env
    article_id = await make_article(db, product, tmp_path, critic_status=None)
    publish_if_clear(db, article_id)
    assert publish_owner_approved(db) == 0  # optional fallback after critic did not pass
    approve_material(db, tmp_path, product.id, article_id)
    assert publish_owner_approved(db) == 0  # owner cannot bypass absent critic
    row = db.get(Artifact, article_id)
    run = db.scalar(select(AgentRun).where(
        AgentRun.task_id == row.task_id, AgentRun.agent_name == "marketing_editor"))
    review = db.scalar(select(Artifact).where(
        Artifact.agent_run_id == run.id, Artifact.kind == "seo_final_review"))
    review.content = json.dumps({"status": "no_material_issues", "reader_hash": reader_hash(
        ArticleArtifact.model_validate_json(row.content).reader_article)})
    db.commit()
    assert publish_owner_approved(db) == 1
    publication = db.scalar(select(Publication))
    assert publication.external_reference == "/blog/kak-vesti-zapis-klientov"
    assert db.get(Artifact, article_id).status == ArtifactStatus.PUBLISHED
    assert db.get(Approval, publication.approval_id).decided_by == "owner:studio"
    assert publish_owner_approved(db) == 0  # once


@pytest.mark.asyncio
async def test_owner_cannot_bypass_an_unresolved_critic_review(env, tmp_path):
    from app.content.review import approve_material
    db, product = env
    article_id = await make_article(db, product, tmp_path, critic_status="all_rejected")
    outcome = publish_if_clear(db, article_id)
    assert not outcome.published and "critic review" in outcome.reason
    assert not list(db.scalars(select(Publication)))
    approve_material(db, tmp_path, product.id, article_id)
    assert publish_owner_approved(db) == 0
    assert not list(db.scalars(select(Publication)))


@pytest.mark.asyncio
async def test_rejected_article_stays_off_the_blog(env, tmp_path):
    from app.seo.publishing import publish_owner_approved
    db, product = env
    article_id = await make_article(db, product, tmp_path, None)
    publish_if_clear(db, article_id)
    approval = db.scalar(select(Approval))
    approval.status, approval.decided_by = "rejected", "owner"
    db.commit()
    assert publish_owner_approved(db) == 0 and not list(db.scalars(select(Publication)))



@pytest.mark.asyncio
async def test_explicit_owner_rejection_survives_a_later_clean_critic(env, tmp_path):
    db, product = env
    article_id = await make_article(db, product, tmp_path, critic_status="all_rejected")
    assert not publish_if_clear(db, article_id).published
    approval = db.scalar(select(Approval).where(Approval.artifact_id == article_id))
    approval.status, approval.decided_by = "rejected", "owner:studio"
    db.commit()

    row = db.get(Artifact, article_id)
    run = db.scalar(select(AgentRun).where(
        AgentRun.task_id == row.task_id, AgentRun.agent_name == "marketing_editor"))
    review = db.scalar(select(Artifact).where(
        Artifact.agent_run_id == run.id, Artifact.kind == "seo_final_review"))
    review.content = json.dumps({"status": "no_material_issues"})
    db.commit()

    # A retry after critic revision must not override an explicit veto.
    outcome = publish_if_clear(db, article_id)
    assert not outcome.published and outcome.reason == "owner_rejected"
    assert not list(db.scalars(select(Publication)))
    assert [(a.status, a.decided_by) for a in db.scalars(select(Approval))] == [
        ("rejected", "owner:studio")]
    assert row.status != ArtifactStatus.PUBLISHED


@pytest.mark.asyncio
async def test_manual_override_cannot_publish_article_without_reader_content(env, tmp_path):
    from app.content.review import approve_material
    db, product = env
    article_id = await make_article(db, product, tmp_path, critic_status="all_rejected")
    assert not publish_if_clear(db, article_id).published
    row = db.get(Artifact, article_id)
    data = json.loads(row.content)
    data["reader_article"] = None
    row.content = json.dumps(data, ensure_ascii=False)
    db.commit()

    # Explicit owner confirmation may override an editorial critic failure,
    # but it cannot turn an unusable page into a public 200/500 route.
    approve_material(db, tmp_path, product.id, article_id)
    assert publish_owner_approved(db) == 0
    assert not list(db.scalars(select(Publication)))
    assert row.status != ArtifactStatus.PUBLISHED


@pytest.mark.asyncio
async def test_publication_recovery_skips_disabled_companies_before_limit(env, tmp_path):
    from datetime import datetime, timezone
    from app.models.domain import Task, TaskStatus
    from app.seo.publishing import publish_pending

    db, product = env
    active_id = await make_article(db, product, tmp_path)
    active_row = db.get(Artifact, active_id)
    db.get(Task, active_row.task_id).title = "SEO-ARTICLE:active-recovery"
    db.get(Task, active_row.task_id).assigned_agent = "content_factory"

    inactive = Product(name="SEO disabled company", slug="seo-disabled-company")
    db.add(inactive)
    db.flush()
    for n in range(12):
        task = Task(product_id=inactive.id, title=f"SEO-ARTICLE:inactive-{n}",
                    assigned_agent="content_factory", status=TaskStatus.COMPLETED)
        db.add(task)
        db.flush()
        db.add(Artifact(product_id=inactive.id, task_id=task.id, kind="article",
                        title="Inactive draft", content="{}", status=ArtifactStatus.DRAFT,
                        created_at=datetime(2020, 1, 1, tzinfo=timezone.utc)))
    db.commit()

    # The first twelve chronological drafts belong to the OFF company.
    # They must never consume the ten eligible recovery slots.
    assert publish_pending(db) == 1
    assert db.get(Artifact, active_id).status == ArtifactStatus.PUBLISHED
    assert len(list(db.scalars(select(Publication)))) == 1


@pytest.mark.asyncio
async def test_publication_recovery_logs_failed_articles(env, tmp_path, monkeypatch, caplog):
    from app.models.domain import Task
    import app.seo.publishing as publishing

    db, product = env
    article_id = await make_article(db, product, tmp_path)
    db.get(Task, db.get(Artifact, article_id).task_id).title = "SEO-ARTICLE:bad-recovery"
    db.get(Task, db.get(Artifact, article_id).task_id).assigned_agent = "content_factory"
    db.commit()

    def fail(*_args, **_kwargs):
        raise RuntimeError("simulated transient publication error")

    monkeypatch.setattr(publishing, "publish_if_clear", fail)
    with caplog.at_level("ERROR", logger="app.seo.publishing"):
        assert publishing.publish_pending(db) == 1
    assert "SEO publication recovery failed for article" in caplog.text
    assert not list(db.scalars(select(Publication)))


@pytest.mark.asyncio
async def test_changed_reader_requires_matching_critic_version_before_autopublish(env, tmp_path):
    db, product = env
    article_id = await make_article(db, product, tmp_path)
    row = db.get(Artifact, article_id)
    data = json.loads(row.content)
    data["reader_article"]["lead"] += " Изменённый текст."
    row.content = json.dumps(data, ensure_ascii=False)
    db.commit()

    # Automatic publication must not trust a critic verdict for old text.
    outcome = publish_if_clear(db, article_id)
    assert not outcome.published
    assert "content_mismatch" in outcome.reason
    assert db.get(Artifact, article_id).status == ArtifactStatus.AWAITING_APPROVAL
    assert not list(db.scalars(select(Publication)))

    # Once the critic reviews THIS version, no manual confirmation is needed.
    run = db.scalar(select(AgentRun).where(
        AgentRun.task_id == row.task_id, AgentRun.agent_name == "marketing_editor"))
    review = db.scalar(select(Artifact).where(
        Artifact.agent_run_id == run.id, Artifact.kind == "seo_final_review"))
    article = ArticleArtifact.model_validate_json(row.content)
    review.content = json.dumps({
        "status": "no_material_issues",
        "reader_hash": reader_hash(article.reader_article),
    })
    db.commit()
    refreshed = publish_if_clear(db, article_id)
    assert refreshed.published
    assert db.get(Artifact, article_id).status == ArtifactStatus.PUBLISHED


@pytest.mark.asyncio
async def test_critic_verdict_without_hash_cannot_autopublish(env, tmp_path):
    db, product = env
    article_id = await make_article(db, product, tmp_path)
    row = db.get(Artifact, article_id)
    run = db.scalar(select(AgentRun).where(
        AgentRun.task_id == row.task_id, AgentRun.agent_name == "marketing_editor"))
    review = db.scalar(select(Artifact).where(
        Artifact.agent_run_id == run.id, Artifact.kind == "seo_final_review"))
    review.content = json.dumps({"status": "no_material_issues"})
    db.commit()
    outcome = publish_if_clear(db, article_id)
    assert not outcome.published and "content_mismatch" in outcome.reason
    assert not list(db.scalars(select(Publication)))


@pytest.mark.asyncio
async def test_completed_seo_article_auto_publishes_on_worker_recovery_without_owner(env, tmp_path):
    from app.models.domain import Task
    from app.seo.publishing import publish_pending
    db, product = env
    article_id = await make_article(db, product, tmp_path)
    row = db.get(Artifact, article_id)
    db.get(Task, row.task_id).title = "SEO-ARTICLE:worker-recovery"
    db.get(Task, row.task_id).assigned_agent = "content_factory"
    db.commit()
    assert not list(db.scalars(select(Publication)))
    assert publish_pending(db) == 1
    assert db.get(Artifact, article_id).status == ArtifactStatus.PUBLISHED
    approval = db.scalar(select(Approval).where(Approval.artifact_id == article_id))
    assert approval.status == "approved"
    assert approval.decided_by == "policy:critic_reviewed"
    assert publish_pending(db) == 0


@pytest.mark.asyncio
async def test_retry_recovers_stale_article_state_without_creating_second_publication(env, tmp_path):
    db, product = env
    article_id = await make_article(db, product, tmp_path)
    first = publish_if_clear(db, article_id)
    assert first.published
    # Simulate inconsistent legacy/recovery state: the publication already
    # exists, while the article state was reset before worker retry.
    row = db.get(Artifact, article_id)
    row.status = ArtifactStatus.DRAFT
    db.commit()
    again = publish_if_clear(db, article_id)
    assert again.published and again.reason == "already_published"
    assert again.slug == first.slug
    assert row.status == ArtifactStatus.PUBLISHED
    assert len(list(db.scalars(select(Publication).where(
        Publication.artifact_id == article_id)))) == 1
    assert len(list(db.scalars(select(Approval).where(
        Approval.artifact_id == article_id)))) == 1


@pytest.mark.asyncio
async def test_hidden_article_does_not_republish_on_worker_retry(env, tmp_path):
    from app.seo.visibility import change_article_visibility
    db, product = env
    article_id = await make_article(db, product, tmp_path)
    assert publish_if_clear(db, article_id).published
    first = db.scalar(select(Publication).where(Publication.artifact_id == article_id))
    original_url = first.external_reference
    assert change_article_visibility(db, product_id=product.id,
                                     article_id=article_id, action="hide", actor="owner")
    assert not publish_if_clear(db, article_id).published
    assert publish_if_clear(db, article_id).reason == "manually_unpublished"
    assert publish_owner_approved(db) == 0
    assert len(list(db.scalars(select(Publication).where(Publication.artifact_id == article_id)))) == 1
    assert first.status == "unpublished"
    assert first.external_reference == original_url


@pytest.mark.asyncio
async def test_opted_out_company_cannot_auto_publish_its_prepared_article(env, tmp_path):
    db, product = env
    article_id = await make_article(db, product, tmp_path)
    set_enabled(db, product.id, enabled=False, actor="owner")
    outcome = publish_if_clear(db, article_id)
    assert not outcome.published and outcome.reason == "seo_disabled"
    assert db.get(Artifact, article_id).status != ArtifactStatus.PUBLISHED
    assert not list(db.scalars(select(Publication)))


@pytest.mark.asyncio
async def test_auto_publication_can_retry_after_transient_failure(env, tmp_path, monkeypatch):
    import app.seo.publishing as module
    db, product = env
    article_id = await make_article(db, product, tmp_path)
    original = module._go_live
    def unavailable(*args):
        raise RuntimeError("temporary failure")
    monkeypatch.setattr(module, "_go_live", unavailable)
    with pytest.raises(RuntimeError, match="temporary failure"):
        module.publish_if_clear(db, article_id)
    db.rollback()
    assert not list(db.scalars(select(Publication)))
    monkeypatch.setattr(module, "_go_live", original)
    assert module.publish_if_clear(db, article_id).published
    assert db.get(Artifact, article_id).status == ArtifactStatus.PUBLISHED
    assert len(list(db.scalars(select(Publication)))) == 1


@pytest.mark.asyncio
async def test_public_article_keeps_fact_renderings_internal_even_for_legacy_rows(env, tmp_path):
    from app.api.public_blog import _article
    db, product = env
    article_id = await make_article(db, product, tmp_path)
    auto_publish(db, product, tmp_path, article_id)
    row = db.get(Artifact, article_id)
    data = json.loads(row.content)
    data["reader_article"]["fact_renderings"] = [
        {"source_id": "catalog-service", "text": "В этой мастерской собирают букеты на заказ."}
    ]
    row.content = json.dumps(data, ensure_ascii=False)
    db.commit()
    publication = db.scalar(select(Publication).where(Publication.artifact_id == article_id))
    public = _article(row, publication)
    assert public["company_facts"] == []
    assert "fact_renderings" not in public
    assert "В этой мастерской собирают букеты" not in str(public)


@pytest.mark.asyncio
async def test_seo_publication_holds_internal_editorial_report(env, tmp_path):
    db, product = env
    article_id = await make_article(db, product, tmp_path)
    row = db.get(Artifact, article_id)
    article = ArticleArtifact.model_validate_json(row.content)
    article.reader_article.sections[0].heading = "Проверенные возможности: ServGo"
    article.reader_article.sections[0].body += (
        " Связка CRM и Mail не подтверждена."
    )
    article.full_article += (
        "\n\n## Проверенные возможности: ServGo\n\n"
        "- Связка CRM и Mail не подтверждена."
    )
    row.content = article.model_dump_json()
    db.commit()
    outcome = publish_if_clear(db, article_id)
    assert not outcome.published
    assert "internal editorial verification" in outcome.reason
    assert not list(db.scalars(select(Publication)))


@pytest.mark.asyncio
async def test_business_blog_uses_verified_link_and_own_booking_route(env, tmp_path):
    db, product = env
    second = Product(name="Other business", slug="company-other")
    db.add_all([second, StudioBusinessLink(servgo_business_id=64, product_id=product.id)])
    db.flush()
    db.add(StudioBusinessLink(servgo_business_id=65, product_id=second.id))
    db.commit()
    published = await make_article(db, product, tmp_path)
    held = await make_article(db, product, tmp_path, critic_status=None)
    auto_publish(db, product, tmp_path, published)
    publish_if_clear(db, held)

    app.dependency_overrides[get_db] = lambda: db
    try:
        with TestClient(app) as client:
            directory = client.get("/public/blog/businesses/with-articles")
            assert directory.status_code == 200
            assert directory.json()["business_ids"] == [64]
            listing = client.get("/public/blog/businesses/64/articles")
            assert listing.status_code == 200
            data = listing.json()
            assert data["company_url"] == "/business/64"
            assert data["booking_url"] == "/book/64"
            assert [a["slug"] for a in data["articles"]] == ["kak-vesti-zapis-klientov"]
            full = client.get("/public/blog/businesses/64/articles/kak-vesti-zapis-klientov")
            assert full.status_code == 200
            assert full.json()["cta_url"] == "/book/64"
            assert full.json()["company_url"] == "/business/64"
            assert client.get("/public/blog/businesses/64/articles/kak-vesti-zapis-klientov-2").status_code == 404
            assert client.get("/public/blog/businesses/65/articles").json()["articles"] == []
            assert client.get("/public/blog/businesses/65/articles/kak-vesti-zapis-klientov").status_code == 404
            assert client.get("/public/blog/businesses/66/articles").status_code == 404
            assert client.get("/public/blog/businesses/0/articles").status_code == 404
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_reasoned_author_rejection_after_one_critic_can_autopublish(env, tmp_path):
    db, product = env
    article_id = await make_article(db, product, tmp_path, critic_status="all_rejected")
    row = db.get(Artifact, article_id)
    run = db.scalar(select(AgentRun).where(
        AgentRun.task_id == row.task_id, AgentRun.agent_name == "marketing_editor"))
    review = db.scalar(select(Artifact).where(
        Artifact.agent_run_id == run.id, Artifact.kind == "seo_final_review"))
    review.content = json.dumps({
        "status": "all_rejected",
        "reader_hash": reader_hash(ArticleArtifact.model_validate_json(row.content).reader_article),
        "findings": [{"id": "f1", "severity": "major", "problem": "Unnecessary stylistic change"}],
        "decisions": [{"id": "f1", "decision": "reject",
                       "rationale": "The requirement is already covered in this reader-facing draft"}],
    })
    db.commit()
    assert publish_if_clear(db, article_id).published
    assert len(list(db.scalars(select(Publication)))) == 1


@pytest.mark.asyncio
async def test_unsubstantiated_all_rejected_status_still_blocks_publication(env, tmp_path):
    db, product = env
    article_id = await make_article(db, product, tmp_path, critic_status="all_rejected")
    outcome = publish_if_clear(db, article_id)
    assert not outcome.published
    assert "unresolved_critic_findings" in outcome.reason
    assert not list(db.scalars(select(Publication)))



@pytest.mark.asyncio
async def test_fabricated_servgo_price_rejected_by_author_requires_owner_review(env, tmp_path):
    """An AI author's unsupported dismissal of a critical false price is not a release approval."""
    db, company = env
    article_id = await make_article(db, company, tmp_path, critic_status="all_rejected")
    row = db.get(Artifact, article_id)
    article = ArticleArtifact.model_validate_json(row.content)
    article.reader_article.sections[0].body += " ServGo стоит 2 990 ₽ в месяц."
    article.full_article += " ServGo стоит 2 990 ₽ в месяц."
    row.content = article.model_dump_json()
    run = db.scalar(select(AgentRun).where(
        AgentRun.task_id == row.task_id, AgentRun.agent_name == "marketing_editor"))
    review = db.scalar(select(Artifact).where(
        Artifact.agent_run_id == run.id, Artifact.kind == "seo_final_review"))
    review.content = json.dumps({
        "status": "all_rejected",
        "reader_hash": reader_hash(article.reader_article),
        "findings": [{
            "id": "false-price", "severity": "critical",
            "problem": "The article quotes an unverified ServGo subscription price",
            "evidence": "2 990 ₽ в месяц",
            "suggestion": "Remove the invented pricing claim",
        }],
        "decisions": [{
            "id": "false-price", "decision": "reject",
            "rationale": "The author asserts the price without any approved source",
        }],
    }, ensure_ascii=False)
    db.commit()
    blocked = publish_if_clear(db, article_id)
    assert not blocked.published and "critical_finding_unresolved" in blocked.reason
    assert db.get(Artifact, article_id).status == ArtifactStatus.AWAITING_APPROVAL
    assert not list(db.scalars(select(Publication)))



@pytest.mark.asyncio
async def test_unverified_servgo_tariff_blocked_even_when_critic_missed_it(env, tmp_path):
    db, company = env
    article_id = await make_article(db, company, tmp_path, critic_status="no_material_issues")
    row = db.get(Artifact, article_id)
    article = ArticleArtifact.model_validate_json(row.content)
    article.reader_article.sections[0].body += " Наш сервис стоит 2 990 ₽ ежемесячно."
    article.full_article += " Наш сервис стоит 2 990 ₽ ежемесячно."
    row.content = article.model_dump_json()
    reviewer = db.scalar(select(AgentRun).where(
        AgentRun.task_id == row.task_id, AgentRun.agent_name == "marketing_editor"))
    review = db.scalar(select(Artifact).where(
        Artifact.agent_run_id == reviewer.id, Artifact.kind == "seo_final_review"))
    review.content = json.dumps({
        "status": "no_material_issues",
        "reader_hash": reader_hash(article.reader_article),
        "findings": [],
    })
    db.commit()
    blocked = publish_if_clear(db, article_id)
    assert not blocked.published and "unverified ServGo price" in blocked.reason
    assert not list(db.scalars(select(Publication)))


@pytest.mark.asyncio
async def test_unlinked_tenant_cannot_be_marked_published(env, tmp_path):
    db, _ = env
    tenant = Product(name="Unlinked SEO tenant", slug="seo-unlinked-tenant")
    db.add(tenant)
    db.commit()
    set_enabled(db, tenant.id, enabled=True, actor="fixture-owner")
    article_id = await make_article(db, tenant, tmp_path)
    assert publish_if_clear(db, article_id).reason == "public_blog_unavailable"
    assert publish_if_clear(db, article_id, internal_canary=True).reason == "public_blog_unavailable"
    assert db.scalar(select(Publication).where(Publication.product_id == tenant.id)) is None
    db.add(StudioBusinessLink(servgo_business_id=91234, product_id=tenant.id))
    db.commit()
    assert publish_if_clear(db, article_id).published


@pytest.mark.asyncio
async def test_owner_cannot_publish_a_stale_reader_version(env, tmp_path):
    from app.content.review import approve_material
    db, product = env
    article_id = await make_article(db, product, tmp_path, critic_status="no_material_issues")
    row = db.get(Artifact, article_id)
    row.status = ArtifactStatus.AWAITING_APPROVAL
    db.commit()
    approve_material(db, tmp_path, product.id, article_id)
    value = ArticleArtifact.model_validate_json(row.content)
    value.reader_article.lead += " Updated since review."
    row.content = value.model_dump_json()
    db.commit()
    assert publish_owner_approved(db) == 0
    assert not list(db.scalars(select(Publication)))


@pytest.mark.asyncio
async def test_servgo_consumer_query_blocked_with_clean_critic_and_owner_approval(env, tmp_path):
    from app.content.review import approve_material
    db, company = env
    article_id = await make_article(db, company, tmp_path)
    row = db.get(Artifact, article_id)
    article = ArticleArtifact.model_validate_json(row.content)
    article.seo.primary_query = "запись к психологу"
    article.seo_brief.primary_query = "запись к психологу"
    row.content = article.model_dump_json()
    db.commit()
    outcome = publish_if_clear(db, article_id)
    assert not outcome.published and "buyer-intent mismatch" in outcome.reason
    approve_material(db, tmp_path, company.id, article_id)
    assert publish_owner_approved(db) == 0
    assert db.scalar(select(Publication).where(Publication.artifact_id == article_id)) is None


@pytest.mark.asyncio
async def test_consumer_service_company_may_publish_its_own_booking_query(env, tmp_path):
    db, _ = env
    practice = Product(name="Psychology practice", slug="psychology-practice")
    db.add(practice)
    db.commit()
    set_enabled(db, practice.id, enabled=True, actor="fixture-owner")
    db.add(StudioBusinessLink(servgo_business_id=94213, product_id=practice.id))
    db.commit()
    article_id = await make_article(db, practice, tmp_path)
    row = db.get(Artifact, article_id)
    article = ArticleArtifact.model_validate_json(row.content)
    article.seo.primary_query = "запись к психологу"
    article.seo_brief.primary_query = "запись к психологу"
    row.content = article.model_dump_json()
    db.commit()
    assert publish_if_clear(db, article_id).published


@pytest.mark.asyncio
async def test_clean_held_article_reconsidered_without_owner_confirmation(env, tmp_path):
    from app.models.domain import Task
    from app.seo.publishing import publish_pending
    db, product = env
    aid = await make_article(db, product, tmp_path, critic_status=None)
    row = db.get(Artifact, aid)
    task = db.get(Task, row.task_id)
    task.title, task.assigned_agent = "SEO-ARTICLE:plan:a001", "content_factory"
    db.commit()
    assert not publish_if_clear(db, aid).published
    run = db.scalar(select(AgentRun).where(AgentRun.task_id == task.id,
                                         AgentRun.agent_name == "marketing_editor"))
    review = db.scalar(select(Artifact).where(Artifact.agent_run_id == run.id,
                                              Artifact.kind == "seo_final_review"))
    review.content = json.dumps({"status": "no_material_issues", "reader_hash": reader_hash(
        ArticleArtifact.model_validate_json(row.content).reader_article)})
    db.commit()
    publish_pending(db)
    assert row.status == ArtifactStatus.PUBLISHED


@pytest.mark.asyncio
async def test_factory_holds_never_enter_owner_inbox_or_bypass_checks(env, tmp_path):
    from app.content.review import ReviewError, approve_material
    from app.models.domain import Task
    from app.seo.publishing import factory_article_filter, publish_pending
    db, product = env
    article_id = await make_article(db, product, tmp_path, critic_status="all_rejected")
    row = db.get(Artifact, article_id)
    task = db.get(Task, row.task_id)
    task.title, task.assigned_agent = "SEO-ARTICLE:plan:a001", "content_factory"
    db.commit()

    outcome = publish_if_clear(db, article_id)
    assert not outcome.published
    assert row.status == ArtifactStatus.AWAITING_APPROVAL
    assert db.scalar(select(Approval).where(Approval.artifact_id == article_id)) is None
    assert db.scalar(select(Artifact.id).where(Artifact.id == article_id, ~factory_article_filter())) is None
    with pytest.raises(ReviewError, match="выйдут|выходят"):
        approve_material(db, tmp_path, product.id, article_id)

    # A legacy pending vote remains audit history and is never needed.
    approval = Approval(product_id=product.id, artifact_id=row.id, action_type="publish",
                        risk_level="high", requested_by="seo_factory", status="pending")
    db.add(approval)
    db.commit()
    assert publish_owner_approved(db) == 0
    publish_pending(db)
    assert db.scalar(select(Publication).where(Publication.artifact_id == article_id)) is None

    run = db.scalar(select(AgentRun).where(AgentRun.task_id == task.id,
                                         AgentRun.agent_name == "marketing_editor"))
    review = db.scalar(select(Artifact).where(Artifact.agent_run_id == run.id,
                                              Artifact.kind == "seo_final_review"))
    review.content = json.dumps({"status": "no_material_issues", "reader_hash": reader_hash(
        ArticleArtifact.model_validate_json(row.content).reader_article)})
    db.commit()
    assert publish_owner_approved(db) == 0
    publish_pending(db)
    assert row.status == ArtifactStatus.PUBLISHED
    assert approval.status == "approved" and approval.decided_by == "policy:critic_reviewed"


@pytest.mark.asyncio
async def test_second_owner_approval_cannot_override_another_rejected_vote(env, tmp_path):
    db, product = env
    aid = await make_article(db, product, tmp_path, critic_status=None)
    assert not publish_if_clear(db, aid).published
    row = db.get(Artifact, aid)
    approval = db.scalar(select(Approval).where(Approval.artifact_id == aid))
    approval.status = "rejected"
    db.add(Approval(product_id=product.id, artifact_id=aid,
                    action_type=approval.action_type, risk_level=approval.risk_level,
                    requested_by="seo_factory", decided_by="owner:studio",
                    status="approved", reason="test another approval"))
    row.status = ArtifactStatus.APPROVED
    run = db.scalar(select(AgentRun).where(AgentRun.task_id == row.task_id,
                                         AgentRun.agent_name == "marketing_editor"))
    review = db.scalar(select(Artifact).where(Artifact.agent_run_id == run.id,
                                              Artifact.kind == "seo_final_review"))
    review.content = json.dumps({"status": "no_material_issues", "reader_hash": reader_hash(
        ArticleArtifact.model_validate_json(row.content).reader_article)})
    db.commit()
    assert publish_owner_approved(db) == 0
    assert not list(db.scalars(select(Publication)))


@pytest.mark.asyncio
async def test_dispatcher_visibility_confirmations(env, tmp_path):
    from app.dispatcher import service
    from app.dispatcher.outcome import Context
    from app.seo.visibility import change_article_visibility, VisibilityError
    db, product = env
    article_id = await make_article(db, product, tmp_path)
    pub = auto_publish(db, product, tmp_path, article_id)
    original_url = pub.external_reference
    ctx = Context(db=db, product=product, settings=Settings(products_root=tmp_path), account="owner", studio_role="owner")
    params = {"article_id": str(article_id)}
    listing, _, _ = await service.act(ctx, "list_seo_visibility", {})
    assert listing.ok and any(i["params"] == params for b in listing.blocks if b["type"] == "chips" for i in b["items"])
    response = await service.handle_message(db, ctx, None, text="Скрыть", client_key="hide-seo", mode="chip",
        chip={"label": "Скрыть", "capability": "hide_seo_article", "params": params})
    block = next(b for b in response["messages"][-1]["blocks"] if b["type"] == "confirm")
    with pytest.raises(PermissionError):
        await service.confirm(db, ctx, block["confirmation_id"], accept=True, via="voice")
    assert pub.status == "published"
    result = await service.confirm(db, ctx, block["confirmation_id"], accept=True)
    assert not result["replayed"] and pub.status == "unpublished"
    assert (await service.confirm(db, ctx, block["confirmation_id"], accept=True))["replayed"]
    _, restore, _ = await service.act(ctx, "restore_seo_article", params)
    assert restore is not None
    from app.dispatcher.seo_visibility import confirm_restore
    ctx.studio_role = "administrator"
    assert not (await confirm_restore(ctx, restore.params, "button")).ok
    ctx.studio_role = "owner"
    assert (await confirm_restore(ctx, restore.params, "button")).ok
    assert pub.status == "published" and pub.external_reference == original_url
    assert not (await confirm_restore(ctx, restore.params, "button")).ok
    assert change_article_visibility(db, product_id=product.id, article_id=article_id, action="hide", actor="owner")
    second = await make_article(db, product, tmp_path)
    assert publish_if_clear(db, second).published
    with pytest.raises(VisibilityError):
        change_article_visibility(db, product_id=product.id, article_id=article_id, action="restore", actor="owner")
    db.rollback()
    assert pub.status == "unpublished" and pub.external_reference == original_url


@pytest.mark.asyncio
async def test_servgo_legacy_draft_cannot_publish_just_by_rephrasing_booking_automation(env, tmp_path):
    from app.seo.publishing import duplicate_page_problems
    db, product = env

    async def with_query(query):
        article_id = await make_article(db, product, tmp_path)
        row = db.get(Artifact, article_id)
        article = ArticleArtifact.model_validate_json(row.content)
        article.seo.primary_query = query
        row.content = article.model_dump_json()
        db.commit()
        return row, article

    old, _ = await with_query("Автоматизация записи клиентов")
    assert publish_if_clear(db, old.id).published
    repeated, article = await with_query("Как автоматизировать запись клиентов")
    assert duplicate_page_problems(db, repeated, article) == [
        "search query already has a published page for this company"]
    assert not publish_if_clear(db, repeated.id).published


@pytest.mark.asyncio
@pytest.mark.parametrize(("query", "reason"), [
    ("дикиди онлайн запись для клиентов", "requested platform absent"),
    ("бесплатная программа для записи клиентов", "free-price question unanswered"),
])
async def test_servgo_explicit_query_modifier_cannot_disappear(env, tmp_path, query, reason):
    from app.content.review import approve_material
    db, company = env
    article_id = await make_article(db, company, tmp_path)
    row = db.get(Artifact, article_id)
    article = ArticleArtifact.model_validate_json(row.content)
    article.seo.primary_query = query
    article.seo_brief.primary_query = query
    row.content = article.model_dump_json()
    db.commit()
    outcome = publish_if_clear(db, article_id)
    assert not outcome.published and reason in outcome.reason
    approve_material(db, tmp_path, company.id, article_id)
    assert publish_owner_approved(db) == 0
    assert db.scalar(select(Publication).where(Publication.artifact_id == article_id)) is None


@pytest.mark.asyncio
async def test_servgo_can_address_free_query_without_promising_free_product(env, tmp_path):
    from app.seo.publishing import servgo_buyer_intent_problems
    db, company = env
    row = db.get(Artifact, await make_article(db, company, tmp_path))
    article = ArticleArtifact.model_validate_json(row.content)
    article.seo.primary_query = "бесплатная программа для записи клиентов"
    article.reader_article.direct_answer = "Проверьте ограничения бесплатной версии и необходимость платных функций."
    assert servgo_buyer_intent_problems(db, row, article) == []
