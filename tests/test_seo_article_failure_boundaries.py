"""Article workflow failures keep phase evidence and follow the SEO call deadline."""
import httpx
import pytest
from sqlalchemy.exc import SQLAlchemyError

from app.llm.timeouts import PROVIDER_TIMEOUT_SECONDS
from app.models.domain import AgentRun, Task, TaskStatus
from app.workflows import article_production as module
from test_articles import Settings, SequenceProvider, build_article_production, product, valid_outputs  # noqa:F401
from test_seo_article import outputs_with_geo, request_for


@pytest.mark.asyncio
async def test_seo_author_repair_http_failure_is_not_invalid_output(db, product, tmp_path):
    class RepairFails(SequenceProvider):
        async def generate(self, request):
            if self.requests:
                req = httpx.Request("POST", "https://test.invalid/private-token")
                raise httpx.HTTPStatusError("private-token", request=req,
                    response=httpx.Response(401, request=req, text="private-token"))
            return await super().generate(request)

    workflow = build_article_production(db, Settings(products_root=tmp_path), RepairFails([{}]))
    result = await workflow.run(request_for(product))
    assert result.error == "provider_request_failed:content_strategist:repair_call:http_401"
    assert not result.retryable and not result.artifact_ids
    assert db.get(Task, result.task_id).status == TaskStatus.FAILED
    assert db.get(AgentRun, result.run_ids[0]).error == result.error


@pytest.mark.asyncio
async def test_seo_observation_database_failure_is_not_provider_error(db, product, tmp_path, monkeypatch):
    def fail(*args, **kwargs):
        raise SQLAlchemyError("private-token")

    monkeypatch.setattr(module, "persist_observed_llm_call", fail)
    workflow = build_article_production(db, Settings(products_root=tmp_path), SequenceProvider(valid_outputs()))
    result = await workflow.run(request_for(product))
    assert result.error == "article_persistence_failed:content_strategist:initial_call:database_or_audit"
    assert not result.retryable and not result.artifact_ids
    assert db.get(AgentRun, result.run_ids[0]).error == result.error


@pytest.mark.asyncio
async def test_seo_writer_repair_gets_normal_provider_deadline_and_completes(db, product, tmp_path):
    outputs = outputs_with_geo()
    provider = SequenceProvider([*outputs[:2], {}, *outputs[2:]])
    workflow = build_article_production(db, Settings(products_root=tmp_path), provider)
    result = await workflow.run(request_for(product))
    assert result.status == "completed", result.error
    requests = [r for r in provider.requests if r.metadata.get("team_role") == "article_writer"]
    assert len(requests) == 2
    assert all(r.metadata["provider_timeout_seconds"] == PROVIDER_TIMEOUT_SECONDS for r in requests)


def test_seo_internal_audit_sections_do_not_displace_reader_sections():
    from app.workflows.article_contracts import ArticleBodyDraft
    facts = {f"product:test:L{i}": f"Факт {i}" for i in range(30)}
    body = ArticleBodyDraft(sections=[{"heading": f"Совет {i}", "body": "Практический совет.",
                                     "kind": "advice"} for i in range(25)])
    draft = module.assemble_verified_draft(product_name="ServGo", language="ru",
        body_draft=body, facts=facts, selected_source_ids=list(facts))
    assert len(draft.sections) == 28 and len(draft.claims) == 30
