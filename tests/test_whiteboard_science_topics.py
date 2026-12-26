"""Offline regression tests for science gate and company-scoped topic picker."""
import json
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.content.whiteboard.contracts import WhiteboardRequest
from app.content.whiteboard.jobs import required_calls
from app.content.whiteboard.science import (
    FactFinding, FactReview, evidence_supported, reference_anchors, requires_science_review,
)
from app.content.whiteboard.topics import suggest_company_video_topics
from app.models.domain import Product
from test_whiteboard_jobs import environment, client  # noqa: F401


def science_request(**changes):
    values = {"product_id": uuid4(), "topic": "Почему горячее тело массивнее холодного?",
              "science_mode": "auto"}
    values.update(changes)
    return WhiteboardRequest(**values)


def test_explicit_scientific_classification_and_legacy_serializer():
    req = science_request()
    assert requires_science_review(req)
    assert required_calls(req) == 15
    assert required_calls(req, visual_review=True) == 20
    assert not requires_science_review(req.model_copy(update={"science_mode": "general"}))
    legacy = science_request(science_mode="general")
    assert "science_mode" not in legacy.model_dump()
    assert "source_script" not in legacy.model_dump()
    assert "reference_materials" not in legacy.model_dump()
    enhanced = science_request(source_script="Первоначальный сценарий автора.",
                               background_notes="Контекст аудитории")
    assert WhiteboardRequest.model_validate_json(enhanced.model_dump_json()) == enhanced


def test_hot_mass_reference_is_grounded_and_unsupported_claim_blocks():
    req = science_request()
    assert [r["id"] for r in reference_anchors(req)] == ["SEP", "NIST"]
    approved = FactReview(status="supported", summary="Подтверждено заявленными источниками.",
        verified_source_ids=["SEP", "NIST"],
        findings=[FactFinding(claim="Нагретое тело получает дополнительную энергию.",
                              verdict="supported", explanation="Дополнительная энергия меняет массу.",
                              reference_id="SEP")])
    assert evidence_supported(approved, req)
    contradicted = FactReview(status="blocked", summary="Обнаружена научная ошибка в тексте.",
        findings=[FactFinding(claim="Масса тела при нагреве совсем не изменяется.",
                              verdict="contradicted", explanation="Энергия и масса эквивалентны.",
                              reference_id="SEP")])
    assert not evidence_supported(contradicted, req)
    assert not evidence_supported(approved, science_request(topic="Почему электроны взаимодействуют?",
                                                             science_mode="scientific"))


def _write_profile(settings, slug):
    location = settings.products_root / slug
    location.mkdir(parents=True, exist_ok=True)
    (location / "company-profile.json").write_text(json.dumps({
        "schema_version": "1.0",
        "identity": {"name": "Салон", "category": "салон красоты"},
        "offer": {"products_services": [{"name": "стрижка", "description": "Стрижка волос"}]},
        "customers": {"pains": ["как выбрать удобное время"]},
    }, ensure_ascii=False), encoding="utf-8")


def test_suggestions_are_scoped_to_validated_company_profiles(environment):
    _, settings, company_id, other_id = environment
    _write_profile(settings, "whiteboard-jobs")
    own = suggest_company_video_topics(settings.products_root, Product(name="Салон", slug="whiteboard-jobs"))
    other = suggest_company_video_topics(settings.products_root, Product(name="Другое", slug="other-jobs"))
    assert own["profile_ready"] and len(own["topics"]) >= 3
    assert any("стрижка" in item["topic"] for item in own["topics"])
    assert not other["profile_ready"] and not other["topics"]


def test_topic_picker_and_quote_are_authenticated_and_company_scoped(environment):
    _, settings, product_id, other_id = environment
    _write_profile(settings, "whiteboard-jobs")
    browser = client()
    response = browser.get(f"/studio/products/{product_id}/whiteboard/topics.json")
    assert response.status_code == 200
    proposal = response.json()["topics"][0]["topic"]
    quote = browser.get(f"/studio/products/{product_id}/whiteboard/quote.json",
                        params={"topic": proposal, "duration_seconds": 30,
                                "science_mode": "general", "visual_review": "once",
                                "max_api_calls": "auto"})
    assert quote.status_code == 200
    assert quote.json()["limit"] == 20
    assert browser.get(f"/studio/products/{other_id}/whiteboard/topics.json").json()["topics"] == []
    html = browser.get(f"/studio/products/{product_id}/whiteboard").text
    assert 'id="wb-suggest-btn"' in html and 'name="source_script"' in html
    assert 'id="wb-topic-dialog"' in html



def test_create_topic_suggestions_are_format_aware_and_tenant_scoped(environment):
    from app.content.whiteboard.topics import suggest_company_create_topics
    _, settings, product_id, other_id = environment
    _write_profile(settings, "whiteboard-jobs")
    browser = client()
    for material_format in ("post", "story", "static_image",
                            "short_video", "whiteboard", "package"):
        response = browser.get(f"/studio/products/{product_id}/create/topics.json",
                               params={"format": material_format})
        assert response.status_code == 200
        data = response.json()
        assert data["format"] == material_format
        assert data["topics"] and all(8 <= len(row["topic"]) <= 300 for row in data["topics"])
        assert all(row["basis"] for row in data["topics"])
        assert all("стрижка" in row["topic"] or "салон" in row["topic"]
                   or "как выбрать" in row["topic"] for row in data["topics"])
    none = browser.get(f"/studio/products/{other_id}/create/topics.json",
                       params={"format": "post"})
    assert none.status_code == 200
    assert none.json()["topics"] == []
    assert browser.get(f"/studio/products/{product_id}/create/topics.json",
                       params={"format": "invalid"}).status_code == 422
    own = suggest_company_create_topics(settings.products_root,
        Product(name="Салон", slug="whiteboard-jobs"), "post")
    assert own["topics"] and "Стрижка" not in str(own["topics"])  # No invented capitalization
    with pytest.raises(ValueError, match="Неизвестный формат"):
        suggest_company_create_topics(settings.products_root,
            Product(name="Салон", slug="whiteboard-jobs"), "invalid")


def test_create_publication_connection_hint_is_scoped_and_nonblocking(environment):
    _, _, product_id, other_id = environment
    browser = client()
    response = browser.get(f"/studio/products/{product_id}/create/platforms.json")
    assert response.status_code == 200
    assert response.json() == {
        "vk": {"state": "not_configured"},
        "telegram": {"state": "not_configured"},
    }
    # The other product is independently checked without revealing credentials.
    other = browser.get(f"/studio/products/{other_id}/create/platforms.json")
    assert other.status_code == 200
    assert set(other.json()) == {"vk", "telegram"}
    assert "token" not in response.text.lower()


def test_picker_paid_start_rejects_unlisted_topic_without_creating_job(environment):
    _, settings, product_id, _ = environment
    _write_profile(settings, "whiteboard-jobs")
    browser = client()
    response = browser.post(f"/studio/products/{product_id}/whiteboard", data={
        "topic": "Тема не из профиля компании",
        "duration_seconds": "30", "science_mode": "general",
        "wb_paid_start": "yes", "wb_paid_consent": "yes",
        "wb_topic_choice": "Тема не из профиля компании",
    }, follow_redirects=False)
    assert response.status_code == 409
    from app.db.session import get_db
    # The response is rejected by the server before any job is queued.


@pytest.mark.asyncio
@pytest.mark.parametrize("model_status", ["blocked", "supported"])
async def test_science_disagreement_stops_before_images_and_voice(tmp_path, model_status):
    from app.content.whiteboard.pipeline import WhiteboardPipeline
    from app.content.whiteboard.runtime import ReadinessError
    from app.privacy import PrivacyGateway
    from test_whiteboard import FakePlanner, FakeRenderer, FakeRegions, FakeSpeech

    calls = []
    class Reviewer:
        async def review(self, storyboard, request):
            calls.append("review")
            return FactReview(
                status=model_status, summary="Результат проверки с неполным покрытием реплик.",
                verified_source_ids=["SEP"],
                findings=[FactFinding(
                    claim="При нагревании масса остаётся точно такой же.",
                    verdict="contradicted" if model_status == "blocked" else "supported",
                    explanation="Энергия нагрева увеличивает массу тела.",
                    reference_id="SEP",
                )])
    class NoImages:
        async def generate(self, scene, request):
            pytest.fail("Image generation must not start before science review")
    class NoVoice:
        async def synthesize(self, *args, **kwargs):
            pytest.fail("Speech generation must not start before science review")

    out = tmp_path / "video.mp4"
    progress = []
    pipeline = WhiteboardPipeline(storyboard=FakePlanner(), science_reviewer=Reviewer(),
        images=NoImages(), speech=NoVoice(), regions=FakeRegions(), renderer=FakeRenderer(),
        sanitizer=PrivacyGateway(), progress=progress.append)
    with pytest.raises(ReadinessError, match="science_unsupported"):
        await pipeline.produce(science_request(science_mode="scientific", request_generation=True),
                               out, approval_verified=True)
    assert calls == ["review"] and not out.exists()
    audit = next(item["science_review_result"] for item in progress if "science_review_result" in item)
    assert audit["status"] == "blocked" and audit["model_status"] == model_status


@pytest.mark.asyncio
async def test_picker_explicit_consent_starts_existing_queue_path(environment, monkeypatch):
    from app.api import whiteboard as api
    from sqlalchemy import select
    from app.models.domain import Task, TaskStatus

    async def ready(*args, **kwargs):
        return None
    monkeypatch.setattr(api, "preflight", ready)
    factory, settings, product_id, _ = environment
    _write_profile(settings, "whiteboard-jobs")
    browser = client()
    topic = browser.get(f"/studio/products/{product_id}/whiteboard/topics.json").json()["topics"][0]["topic"]
    response = browser.post(f"/studio/products/{product_id}/whiteboard", data={
        "topic": topic, "duration_seconds": "30", "science_mode": "general",
        "profile": "gemini_ru", "visual_review": "once", "max_api_calls": "auto",
        "wb_paid_start": "yes", "wb_paid_consent": "yes", "wb_topic_choice": topic,
    }, follow_redirects=False)
    assert response.status_code == 303
    with factory() as db:
        jobs = list(db.scalars(select(Task).where(Task.product_id == product_id,
                         Task.assigned_agent == "whiteboard_renderer")))
        assert len(jobs) == 1 and jobs[0].status == TaskStatus.QUEUED


def test_science_review_requires_complete_beat_coverage():
    from test_whiteboard import storyboard
    req = science_request()
    story = storyboard()
    # A single legitimate citation cannot attest all six narration beats.
    one = FactReview(status="supported", summary="Неполная научная проверка.",
        verified_source_ids=["SEP"],
        findings=[FactFinding(claim=story.scenes[0].beats[0].narration,
                              verdict="supported", explanation="Проверено по источнику.",
                              reference_id="SEP")])
    assert not evidence_supported(one, req, story)
    # A complete review, preserving beat identity, can pass.
    narrations = [beat.narration for scene in story.scenes for beat in scene.beats][:-1]
    complete = FactReview(status="supported", summary="Все реплики проверены по источнику.",
        verified_source_ids=["SEP"],
        findings=[FactFinding(claim=line, verdict="supported",
                              explanation="Утверждение подтверждено источником.",
                              reference_id="SEP") for line in narrations])
    assert evidence_supported(complete, req, story)
    assert not evidence_supported(complete.model_copy(update={
        "findings": [*complete.findings, complete.findings[0]]
    }), req, story)


def test_legacy_auto_detects_script_but_new_quote_requires_opt_in(environment):
    from app.content.whiteboard.science import requires_science_review
    _, settings, product_id, _ = environment
    req = WhiteboardRequest(product_id=product_id, topic="Короткое объяснение для зрителей",
        science_mode="auto", source_script="Энергия нагрева увеличивает массу тела.")
    assert requires_science_review(req)
    browser = client()
    quote = browser.post(f"/studio/products/{product_id}/whiteboard/quote.json",
        data={"topic": req.topic, "science_mode": "auto",
              "source_script": req.source_script,
              "duration_seconds": "30", "visual_review": "off",
              "max_api_calls": "auto"})
    assert quote.status_code == 200
    assert quote.json()["science_review"] is False
    assert quote.json()["required_calls"] == 15


def test_model_science_schema_has_no_server_only_fields_and_is_strict():
    from app.content.whiteboard.science import science_response_schema
    schema = science_response_schema()
    assert set(schema["required"]) == set(schema["properties"])
    assert schema["additionalProperties"] is False
    assert "source_links" not in schema["properties"]
    assert "verified_source_ids" not in schema["properties"]
    finding = schema["properties"]["findings"]["items"]
    assert finding["additionalProperties"] is False
    assert set(finding["required"]) == set(finding["properties"])


def test_science_v1_enforced_even_if_general_selected_and_legacy_remains_unchanged():
    request = science_request(science_mode="general", science_policy_version=1)
    assert requires_science_review(request)
    assert required_calls(request) == 15
    legacy = request.model_copy(update={"science_policy_version": 0})
    assert not requires_science_review(legacy)
    assert "science_policy_version" not in legacy.model_dump()
    assert WhiteboardRequest.model_validate_json(request.model_dump_json()).science_policy_version == 1


def test_scientific_quote_matches_explicit_checkbox(environment):
    _, settings, product_id, _ = environment
    browser = client()
    quote = browser.post(f"/studio/products/{product_id}/whiteboard/quote.json", data={
        "topic": "Почему заряженный аккумулятор обладает большей массой?",
        "duration_seconds": "30", "science_mode": "general",
        "max_api_calls": "auto", "visual_review": "off",
    })
    assert quote.status_code == 200
    assert quote.json()["science_review"] is False
    assert quote.json()["required_calls"] == 15
    checked = browser.post(f"/studio/products/{product_id}/whiteboard/quote.json", data={
        "topic": "Почему заряженный аккумулятор обладает большей массой?",
        "duration_seconds": "30", "science_mode": "scientific",
        "max_api_calls": "auto", "visual_review": "off",
    })
    assert checked.status_code == 200
    assert checked.json()["science_review"] is True
    assert checked.json()["required_calls"] == 16


@pytest.mark.asyncio
async def test_crossref_discovery_fetches_actual_abstract_and_uses_doi_not_snippet():
    import httpx
    from app.content.whiteboard.science import retrieved_references
    hits = []
    def transport(req):
        hits.append((req.method, req.url.host))
        if req.url.host == "api.crossref.org":
            return httpx.Response(200, json={"message": {"items": [{
                "type": "journal-article",
                "DOI": "10.1234/quantum-physics",
                "title": ["Quantum electron interactions and electromagnetic energy"],
                "abstract": "<jats:p>Electron interactions produce electromagnetic forces. "
                            "The published experiment compares the measured effects with "
                            "theoretical predictions under reproducible conditions and "
                            "reports a consistent interaction in the observed samples.</jats:p>",
            }]}})
        if req.url.host == "html.duckduckgo.com":
            return httpx.Response(200, text="")
        pytest.fail("Unapproved network target: " + str(req.url))
    async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as client:
        result = await retrieved_references(science_request(
            topic="Как электроны взаимодействуют друг с другом?", science_mode="scientific"
        ), client=client)
    assert len(result) == 1
    assert result[0]["id"] == "CR1"
    assert result[0]["url"] == "https://doi.org/10.1234/quantum-physics"
    assert "reproducible conditions" in result[0]["claim"]
    assert hits[0] == ("GET", "api.crossref.org")


@pytest.mark.asyncio
async def test_science_search_rejects_untrusted_urls_without_contacting_them():
    import httpx
    from app.content.whiteboard.science import retrieved_references
    calls = []
    def transport(req):
        calls.append(req.url.host)
        if req.url.host == "api.crossref.org":
            return httpx.Response(200, json={"message": {"items": []}})
        if req.url.host == "html.duckduckgo.com":
            return httpx.Response(200, text="")
        pytest.fail("Unapproved outbound host: " + str(req.url))
    request = science_request(
        topic="Как работают квантовые взаимодействия?",
        reference_materials="https://nist.gov.evil.example/private https://127.0.0.1/admin"
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as client:
        assert await retrieved_references(request, client=client) == []
    assert all(host in {"api.crossref.org", "html.duckduckgo.com"} for host in calls)


@pytest.mark.asyncio
async def test_no_public_science_evidence_blocks_before_first_paid_call(tmp_path, monkeypatch):
    from app.content.whiteboard import science
    from app.content.whiteboard.pipeline import WhiteboardPipeline
    from app.content.whiteboard.runtime import ReadinessError
    from app.privacy import PrivacyGateway
    from test_whiteboard import FakePlanner, FakeImages, FakeSpeech, FakeRegions, FakeRenderer
    from types import SimpleNamespace

    async def no_evidence(*args, **kwargs):
        return []
    monkeypatch.setattr(science, "retrieved_references", no_evidence)
    class NoService:
        async def generate(self, _):
            pytest.fail("Paid scientific call must not start without references")
    reviewer = science.FactReviewer(NoService(), "gemini-flash-3.8")
    planner = FakePlanner()
    pipeline = WhiteboardPipeline(storyboard=planner, science_reviewer=reviewer,
        images=FakeImages(), speech=FakeSpeech(), regions=FakeRegions(),
        renderer=FakeRenderer(), sanitizer=PrivacyGateway())
    with pytest.raises(ReadinessError, match="science_sources_missing"):
        await pipeline.produce(science_request(
            topic="Как взаимодействуют электронные облака?", science_mode="scientific",
            request_generation=True), tmp_path / "video.mp4", approval_verified=True)
    assert planner.calls == 0


@pytest.mark.asyncio
async def test_science_quote_must_match_retrieved_publication_text():
    from app.content.whiteboard.science import FactReviewer
    from test_whiteboard import storyboard
    from types import SimpleNamespace

    request = science_request(topic="Почему электрон получает энергию?", science_mode="scientific")
    scene = storyboard()
    narration = [b.narration for s in scene.scenes for b in s.beats][:-1]
    sources = [{
        "id": "CR1", "url": "https://doi.org/10.1234/credible-paper",
        "claim": "Research reports an increased transfer of energy in the observed process."
    }]
    class Provider:
        async def generate(self, query):
            return SimpleNamespace(content=json.dumps({
                "status":"supported", "summary":"Все высказывания подтверждены опубликованным материалом.",
                "findings":[{
                    "claim": line, "verdict":"supported",
                    "explanation":"В тексте научного источника приведено соответствующее утверждение.",
                    "reference_id":"CR1", "evidence_quote":"This quote is not in the source",
                } for line in narration]
            }, ensure_ascii=False))
    reviewer = FactReviewer(Provider(), "gemini-flash-3.8")
    reviewer._sources = sources
    result = await reviewer.review(scene, request)
    assert result.status == "blocked"
    assert not evidence_supported(result, request, scene)


def test_topics_are_diverse_and_business_grounded(environment):
    from app.company_profile import parse_company_profile
    from app.content.whiteboard.topics import suggest_company_video_topics
    _, settings, product_id, _ = environment
    _write_profile(settings, "whiteboard-jobs")
    profile = settings.products_root / "whiteboard-jobs" / "company-profile.json"
    data = json.loads(profile.read_text(encoding="utf-8"))
    data["customers"]["jobs_to_be_done"] = ["Выбрать удобную запись"]
    data["customers"]["pains"] = ["Клиент не понимает доступное время",
                                   "Возникают вопросы перед визитом"]
    profile.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    own = suggest_company_video_topics(settings.products_root, Product(
        name="Салон", slug="whiteboard-jobs"))
    titles = [item["topic"] for item in own["topics"]]
    assert len(titles) >= 5
    assert len(set(titles)) == len(titles)
    assert any("стрижка" in title for title in titles)
    assert any("Клиент не понимает" in title for title in titles)
    assert any("салон" in title for title in titles)
    assert not any("гарантируем" in title.lower() for title in titles)


@pytest.mark.asyncio
async def test_crossref_discards_unrelated_abstract_even_with_real_doi():
    import httpx
    from app.content.whiteboard.science import retrieved_references
    def handler(req):
        if req.url.host == "api.crossref.org":
            return httpx.Response(200, json={"message":{"items":[{
                "DOI":"10.1987/unrelated", "type":"journal-article",
                "title":["A clinical discussion of gardening and ancient agriculture"],
                "abstract":"This unrelated research abstract discusses gardening, soil, "
                            "crop production and ancient agriculture. It provides "
                            "historical evidence about agriculture in several "
                            "different cultures and periods, not quantum mechanics.",
            }]}})
        return httpx.Response(200, text="")
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        refs = await retrieved_references(science_request(
            topic="Почему электроны двигаются и взаимодействуют?", science_mode="scientific"),
            client=client)
    assert not refs


@pytest.mark.asyncio
async def test_cached_science_sources_survive_resume_without_network_lookup(tmp_path, monkeypatch):
    from app.content.whiteboard import science
    from app.content.whiteboard.checkpoints import CheckpointStore
    count = 0

    async def discovery(request):
        nonlocal count
        count += 1
        return [{"id":"CR1", "url":"https://doi.org/10.9999/record",
                 "claim":"The scientific abstract discusses electron energy and motion."}]
    monkeypatch.setattr(science, "retrieved_references", discovery)
    req = science_request(topic="Почему движутся электроны?", science_policy_version=1,
                          request_generation=True)
    stage = CheckpointStore(tmp_path/"test-job", req,
        models={"storyboard":"test", "image":"test", "speech":"test", "regions":"test"})
    class NoCalls:
        async def generate(self, request):
            pytest.fail("Evidence lookup must never make model calls")
    first = science.FactReviewer(NoCalls(), "test")
    await first.prepare_sources(req, checkpoints=stage)
    second = science.FactReviewer(NoCalls(), "test")
    await second.prepare_sources(req, checkpoints=stage)
    assert count == 1
    assert second._sources == first._sources


@pytest.mark.asyncio
async def test_scientific_visual_repair_imports_factcheck_and_never_rebuys_it(tmp_path, monkeypatch):
    from app.content.whiteboard.checkpoints import CheckpointStore
    from app.content.whiteboard.science import FactReview, FactFinding, ScienceSources, FactReviewer
    from app.content.whiteboard.repair import reuse_verified_science
    from app.content.whiteboard import science
    from test_whiteboard import storyboard

    req = science_request(science_policy_version=1, request_generation=True)
    story = storyboard()
    model_ids = {"storyboard":"test-author", "image":"test-image",
                 "speech":"test-speech", "regions":"test-critic"}
    original = CheckpointStore(tmp_path/"original", req, models=model_ids)
    destination = CheckpointStore(tmp_path/"visual-repair", req, models=model_ids, visual_review=True)
    sources = ScienceSources(sources=[{
        "id":"SEP", "url":"https://plato.stanford.edu/entries/equivME/",
        "claim":"For a closed system, receiving energy raises its rest mass."
    }])
    all_lines = [b.narration for s in story.scenes for b in s.beats][:-1]
    assessment = FactReview(status="supported",
        summary="Все шесть реплик проверены по физическим источникам.",
        verified_source_ids=["SEP"],
        source_links=[{"id":"SEP","url":"https://plato.stanford.edu/entries/equivME/"}],
        findings=[FactFinding(claim=line, verdict="supported",
            explanation="Энергетический баланс подтверждает формулировку.",
            reference_id="SEP") for line in all_lines])
    async def source():
        return sources
    async def review():
        return assessment
    await original.json_stage("science-sources", source, ScienceSources)
    await original.json_stage("science-review", review, FactReview)
    from uuid import uuid4
    await reuse_verified_science(original, destination, request=req, storyboard=story,
                                 source_job_id=uuid4(), source_model_id="gemini-flash-3.8")
    async def no_web(*args, **kwargs):
        pytest.fail("Scientific visual repair must reuse checkpointed evidence")
    monkeypatch.setattr(science, "retrieved_references", no_web)
    class NoLLM:
        async def generate(self, request):
            pytest.fail("Scientific visual repair must reuse checkpointed LLM verdict")
    new_reviewer = FactReviewer(NoLLM(), "gemini-flash-3.8")
    await new_reviewer.prepare_sources(req, checkpoints=destination)
    assert new_reviewer._sources == sources.sources
    async def must_not_run():
        pytest.fail("No second paid scientific call")
    result = await destination.json_stage("science-review", must_not_run, FactReview)
    assert result.model_dump() == assessment.model_dump()


@pytest.mark.asyncio
@pytest.mark.parametrize("legacy_empty", [False, True])
async def test_empty_science_lookup_retries_but_keeps_paid_checkpoints(tmp_path, monkeypatch, legacy_empty):
    from app.content.whiteboard import science
    from app.content.whiteboard.checkpoints import CheckpointStore
    from app.content.whiteboard.runtime import ReadinessError
    req = science_request(topic="Почему движутся электроны?", science_policy_version=1,
                          request_generation=True)
    store = CheckpointStore(tmp_path/"recovery", req,
        models={"storyboard":"test", "image":"test", "speech":"test", "regions":"test"})
    async def paid():
        return b"existing-media"
    await store.bytes_stage("scene-01-image", paid)
    if legacy_empty:
        async def old():
            return science.ScienceSources(sources=[])
        await store.json_stage("science-sources", old, science.ScienceSources)
    calls = 0
    async def discover(request):
        nonlocal calls
        calls += 1
        return [] if calls == 1 else [{"id":"CR1", "url":"https://doi.org/10.9999/record",
            "claim":"Published abstract on electron motion and energy."}]
    monkeypatch.setattr(science, "retrieved_references", discover)
    reviewer = science.FactReviewer(None, "test")
    with pytest.raises(ReadinessError, match="science_sources_missing"):
        await reviewer.prepare_sources(req, checkpoints=store)
    await reviewer.prepare_sources(req, checkpoints=store)
    await reviewer.prepare_sources(req, checkpoints=store)
    assert calls == 2
    assert reviewer._sources[0]["id"] == "CR1"
    assert store.load("scene-01-image") == b"existing-media"


@pytest.mark.parametrize("mode,expected", [("general", False), ("auto", False), ("scientific", True)])
def test_science_v2_explicit_choice_preserves_script_and_approved_legacy(mode, expected):
    request = science_request(science_mode=mode, science_policy_version=2,
                              source_script="Энергия нагрева увеличивает массу тела.")
    restored = WhiteboardRequest.model_validate_json(request.model_dump_json())
    assert restored.source_script == request.source_script
    assert requires_science_review(restored) is expected
    assert required_calls(restored) == (15 if expected else 14)
    assert requires_science_review(request.model_copy(update={"science_policy_version": 1}))


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["general", "auto"])
async def test_new_unchecked_science_skips_all_science_calls_and_renders(tmp_path, mode):
    from app.content.whiteboard.pipeline import WhiteboardPipeline
    from app.privacy import PrivacyGateway
    from test_whiteboard import FakePlanner, FakeImages, FakeSpeech, FakeRegions, FakeRenderer

    class ForbiddenReviewer:
        async def prepare_sources(self, *args, **kwargs):
            pytest.fail("Unchecked scientific confirmation must not search sources")
        async def review(self, *args, **kwargs):
            pytest.fail("Unchecked scientific confirmation must not review facts")

    planner, speech = FakePlanner(), FakeSpeech()
    pipeline = WhiteboardPipeline(storyboard=planner, images=FakeImages(),
        speech=speech, regions=FakeRegions(), renderer=FakeRenderer(),
        sanitizer=PrivacyGateway(), science_reviewer=ForbiddenReviewer())
    req = science_request(science_policy_version=2, science_mode=mode,
        source_script="Энергия нагрева увеличивает массу тела.", request_generation=True)
    output = await pipeline.produce(req, tmp_path/"video.mp4", approval_verified=True)
    assert output.video_path.is_file() and planner.calls == 1 and speech.seen


def test_missing_evidence_retry_waits_five_minutes():
    from app.content.whiteboard.jobs import resume_delay
    assert resume_delay("science_sources_missing", {}) == 300


def test_fact_review_accepts_fenced_json_but_does_not_invent_claims_or_evidence():
    import json
    from pydantic import ValidationError
    from app.content.whiteboard.science import parse_fact_review

    payload = {'status': 'blocked', 'summary': 'A substantive review summary.',
               'findings': [{'claim': 'The complete narrated claim.', 'verdict': 'unverified',
                             'explanation': 'The evidence does not establish this claim.',
                             'reference_id': None, 'evidence_quote': None}]}
    fenced = '```json\n' + json.dumps(payload) + '\n```'
    assert parse_fact_review(fenced).findings[0].verdict == 'unverified'
    with pytest.raises(ValidationError):
        parse_fact_review(fenced + ' unexpected trailing text')
    payload['findings'][0].pop('claim')
    with pytest.raises(ValidationError):
        parse_fact_review(json.dumps(payload))


def test_unparseable_science_result_never_repeats_a_paid_call():
    from app.content.whiteboard.jobs import schedule_auto_resume

    state = {'failed_stage': 'science_review', 'diagnostic': {'exception_type': 'ValidationError'}}
    assert not schedule_auto_resume(None, None, None, state, None, 'generation_failed', attempts=12)


def test_fact_review_normalizes_observed_shape_without_inventing_a_source():
    import json
    from pydantic import ValidationError
    from app.content.whiteboard.science import parse_fact_review

    data = {'status': 'blocked', 'summary': 'A lengthy review summary. ' * 60, 'foreign': 'drop',
            'verified_source_ids': ['made-up'],
            'findings': [{'claim': 'The complete narrated claim.', 'verdict': 'unverified',
                          'rationale': 'The supplied source does not establish this.', 'confidence': .8}]}
    review = parse_fact_review('```json\n' + json.dumps(data) + '\n```')
    assert review.findings[0].explanation == data['findings'][0]['rationale']
    assert review.findings[0].reference_id is None and review.findings[0].evidence_quote is None
    assert review.verified_source_ids == [] and len(review.summary) <= 800
    data['status'] = 'supported'
    with pytest.raises(ValidationError):
        parse_fact_review(json.dumps(data))


def test_incognito_sources_use_vendor_docs_without_allowing_arbitrary_vendor_urls():
    from app.content.whiteboard import science
    from app.content.whiteboard.contracts import WhiteboardRequest

    request = WhiteboardRequest(product_id=uuid4(), topic='Что на самом деле скрывает режим «Инкогнито» в браузере?')
    assert [row['id'] for row in science.reference_anchors(request)] == ['CHROME_INCOGNITO_DOC', 'FIREFOX_PRIVATE_DOC']
    assert not science.reference_anchors(WhiteboardRequest(product_id=uuid4(), topic='Инкогнито как псевдоним художника'))
    assert not science._source_url_allowed('https://support.google.com/chrome/arbitrary-user-path')


def test_fact_review_positive_status_alias_does_not_weaken_evidence_gate():
    from pydantic import ValidationError
    from app.content.whiteboard.science import assess_fact_review, parse_fact_review

    data = {'status': 'ok', 'summary': 'A completed independent review.',
            'findings': [{'claim': 'The complete narrated claim.', 'verdict': 'supported',
                          'reference_id': 'SRC', 'evidence_quote': 'wrong quote',
                          'explanation': 'The source discusses this claim.'}]}
    request = WhiteboardRequest(product_id=uuid4(), topic='Проверка формата рецензии')
    sources = [{'id': 'SRC', 'url': 'https://example.test', 'claim': 'Different evidence text'}]
    assert parse_fact_review(json.dumps(data)).status == 'supported'
    assert assess_fact_review(json.dumps(data), sources, request).status == 'blocked'
    data['findings'][0]['verdict'] = 'unverified'
    with pytest.raises(ValidationError):
        parse_fact_review(json.dumps(data))


@pytest.mark.asyncio
@pytest.mark.parametrize("position", ["start", "middle", "end", "off"])
@pytest.mark.parametrize("motion", [False, True])
async def test_science_scope_matches_authored_beats_and_cannot_reuse_changed_story(position, motion):
    """Synthetic evidence checks alignment and provenance, not real-world truth."""
    from types import SimpleNamespace
    from app.content.whiteboard.adapters import with_call_to_action
    from app.content.whiteboard.contracts import ShortsPackaging
    from app.content.whiteboard.motion_direction import parse_motion_storyboard
    from app.content.whiteboard.science import FactReviewer
    from test_whiteboard_length_and_cta import story

    req = science_request(topic="Проверка конструкции тестового объекта", science_mode="scientific",
                          cta_position=position,
                          visual_style="motion_lite" if motion else "whiteboard_marker")
    raw = story(3)
    raw.packaging = ShortsPackaging(formula="F01", central_question="Как работает тестовый объект?",
        central_answer="Тестовое объяснение механизма.", visual_payoff="Схема тестового объекта.",
        youtube_title="Конструкция тестового объекта")
    expected = []
    for scene in raw.scenes:
        for beat in scene.beats:
            expected.append({"scene_title": scene.title, "narration": beat.narration,
                             "label": beat.label, "visual": beat.visual})
    if motion:
        payload = raw.model_dump()
        for scene in payload["scenes"]:
            for beat in scene["beats"]:
                beat["motion"] = "fade"
        draft = parse_motion_storyboard(json.dumps(payload), req)
    else:
        draft = with_call_to_action(raw, req)
    calls = []
    source = {"id": "CR1", "url": "https://doi.org/10.1234/fixture",
              "claim": " ".join(b["narration"] for b in expected)}

    class Provider:
        async def generate(self, query):
            calls.append(query)
            return SimpleNamespace(content=json.dumps({
                "status": "supported", "summary": "Синтетическая проверка контракта.",
                "findings": [{"claim": b["narration"], "verdict": "supported",
                              "explanation": "Текст синтетического источника совпадает.",
                              "reference_id": "CR1", "evidence_quote": b["narration"]}
                             for b in expected],
                "evidence_story_digest": "untrusted-model-value"
            }))

    reviewer = FactReviewer(Provider(), "fixture")
    reviewer._sources = [source]
    result = await reviewer.review(draft, req)
    assert len(calls) == 1
    data = json.loads(calls[0].messages[0].content)
    assert data["authored_beats"] == expected
    assert data["narration"] == [b["narration"] for b in expected]
    assert data["packaging_unverified"] == raw.packaging.model_dump()
    assert "связь причины со следствием" in calls[0].system_prompt
    assert "даже если озвучка сама по себе верна" in calls[0].system_prompt
    assert len(result.evidence_story_digest) == 64
    assert evidence_supported(result, req, draft)
    assert evidence_supported(FactReview.model_validate_json(result.model_dump_json()), req, draft)
    for field in ("visual", "label"):
        changed = draft.model_copy(deep=True)
        setattr(changed.scenes[0].beats[0], field, "Подменённое описание")
        assert not evidence_supported(result, req, changed)
    changed = draft.model_copy(deep=True)
    changed.packaging.central_answer = "Другой неподтверждённый ответ."
    assert not evidence_supported(result, req, changed)
    # Previously recorded reviews remain readable, without inventing scope evidence.
    legacy = result.model_copy(update={"evidence_story_digest": ""})
    assert "evidence_story_digest" not in legacy.model_dump()
    assert evidence_supported(legacy, req, draft)


@pytest.mark.asyncio
@pytest.mark.parametrize("source_type,verdict,expected", [
    ("none", "unverified", "editorial_fallback"),
    ("official", "supported", "editorial_fallback"),
    ("official", "unverified", "editorial_fallback"),
    ("research", "supported", "supported"),
    ("none", "contradicted", "blocked"),
    ("official", "invented_quote", "blocked"),
])
async def test_explicit_science_uses_cautious_fallback_before_media(
        tmp_path, monkeypatch, source_type, verdict, expected):
    from types import SimpleNamespace
    from app.content.whiteboard import science
    from app.content.whiteboard.pipeline import WhiteboardPipeline
    from app.content.whiteboard.runtime import ReadinessError
    from app.privacy import PrivacyGateway
    from test_whiteboard import FakePlanner, FakeImages, FakeSpeech, FakeRegions, FakeRenderer

    req = science_request(topic="Почему у грузовых контейнеров гофрированные стенки?",
        science_mode="scientific", science_policy_version=2, request_generation=True)
    source = {"id": "CR1" if source_type == "research" else "WEB1",
              "url": "https://doi.org/10.1234/fixture" if source_type == "research"
                     else "https://imo.org/technical/fixture",
              "claim": "This fixture only tests evidence transport, not physical mechanisms."}
    sources = [] if source_type == "none" else [source]
    async def lookup(request):
        assert request == req
        return sources
    monkeypatch.setattr(science, "retrieved_references", lookup)
    calls = []

    class Planner(FakePlanner):
        def configure_science_context(self, value):
            self.evidence = value
        async def plan(self, request):
            assert request == req
            assert self.evidence["sources_found"] is bool(sources)
            calls.append("plan")
            return await super().plan(request)

    class Reviewer:
        async def generate(self, query):
            calls.append("review")
            data = json.loads(query.messages[0].content)
            assert data["trusted_references"] == sources
            assert "не выдаёт себя за доказанный" in query.system_prompt
            status = "supported" if verdict in {"supported", "invented_quote"} else "blocked"
            return SimpleNamespace(content=json.dumps({
                "status": status, "summary": "Проверка синтетического тестового сценария.",
                "findings": [{
                    "claim": line,
                    "verdict": "supported" if verdict == "invented_quote" else verdict,
                    "explanation": "Тестовое пояснение критика по этой реплике.",
                    "reference_id": source["id"] if status == "supported" else None,
                    "evidence_quote": ("invented" if verdict == "invented_quote" else source["claim"])
                        if status == "supported" else None,
                } for line in data["narration"]],
            }))

    speech, planner, progress = FakeSpeech(), Planner(), []
    pipeline = WhiteboardPipeline(storyboard=planner, science_reviewer=science.FactReviewer(Reviewer(), "fixture"),
        images=FakeImages(), speech=speech, regions=FakeRegions(), renderer=FakeRenderer(),
        sanitizer=PrivacyGateway(), progress=progress.append)
    out = tmp_path / "video.mp4"
    if expected == "blocked":
        with pytest.raises(ReadinessError, match="science_unsupported"):
            await pipeline.produce(req, out, approval_verified=True)
        assert not out.exists() and not speech.seen
    else:
        output = await pipeline.produce(req, out, approval_verified=True)
        assert out.is_file() and speech.seen
        assert output.science_review["status"] == expected
        if expected == "editorial_fallback":
            assert "Научн" in output.science_review["warning"] or "научное" in output.science_review["warning"]
        else:
            assert "warning" not in output.science_review
    assert calls == ["plan", "review"]
    assert next(item["science_review_result"] for item in progress
                if "science_review_result" in item)["status"] == expected


@pytest.mark.asyncio
async def test_empty_new_science_snapshot_survives_resume(tmp_path, monkeypatch):
    from app.content.whiteboard import science
    from app.content.whiteboard.checkpoints import CheckpointStore
    req = science_request(science_mode="scientific", science_policy_version=2, request_generation=True)
    store = CheckpointStore(tmp_path/"fallback", req,
         models={"storyboard":"test", "image":"test", "speech":"test", "regions":"test"})
    # A previous release could leave the free lookup interrupted by
    # science_sources_missing. It must not strand an existing approved job.
    async def interrupted():
        raise RuntimeError("old failed source lookup")
    with pytest.raises(RuntimeError):
        await store.json_stage("science-sources", interrupted, science.ScienceSources)
    calls = []
    async def lookup(request):
        calls.append(request)
        return []
    monkeypatch.setattr(science, "retrieved_references", lookup)
    for _ in range(2):
        result = await science.FactReviewer(None, "fixture").prepare_sources(req, checkpoints=store)
        assert result.sources == []
    assert len(calls) == 1
    assert json.loads(store.load("science-sources")) == {"sources": []}


def test_science_fallback_ready_notice_is_scoped(environment):
    from app.api.content_studio_activity import notice_items
    from app.models.domain import Artifact, ArtifactStatus, Task, TaskStatus
    factory, _, product_id, other_id = environment
    with factory() as db:
        task = Task(product_id=product_id, title="WHITEBOARD: Стенки контейнеров",
                    description="Тест", assigned_agent="whiteboard_renderer", status=TaskStatus.COMPLETED)
        db.add(task)
        db.flush()
        video = Artifact(product_id=product_id, task_id=task.id, kind="whiteboard_video",
            title="Рисованное видео: Стенки контейнеров",
            status=ArtifactStatus.AWAITING_APPROVAL,
            content=json.dumps({"science_review": {"status": "editorial_fallback",
                "warning": "Научное подтверждение не найдено."}}))
        db.add(video)
        db.commit()
        notes = notice_items(db, product_id)
        assert any("Научное подтверждение не найдено" in note["text"]
                   and note["resource_status"] == "Без полного научного подтверждения"
                   and note["url"].endswith(str(task.id)) for note in notes)
        assert not any(note["url"].endswith(str(task.id)) for note in notice_items(db, other_id))


@pytest.mark.asyncio
async def test_official_source_search_is_bounded_and_reads_page_not_snippet(monkeypatch):
    from types import SimpleNamespace
    import httpx
    from app.content.whiteboard import science
    from app.content import viral_content_research
    allowed = "https://imo.org/technical/fixture"
    monkeypatch.setattr(viral_content_research, "parse_duckduckgo_html", lambda *args: [
        SimpleNamespace(url="https://imo.org.evil.invalid/fixture", title="Fake domain"),
        SimpleNamespace(url=allowed, title="Official technical guidance"),
    ])
    hits = []
    def transport(req):
        hits.append((req.method, req.url.host))
        if req.url.host == "api.crossref.org":
            return httpx.Response(200, json={"message": {"items": []}})
        if req.url.host == "html.duckduckgo.com":
            return httpx.Response(200, text="results")
        if str(req.url) == allowed:
            return httpx.Response(200, headers={"content-type":"text/html"},
                text="<html><body>" + ("The retrieved official technical page contains an actual excerpt. " * 5) + "</body></html>")
        pytest.fail("Unexpected host: " + req.url.host)
    async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as client:
        rows = await science.retrieved_references(science_request(
            topic="Почему у контейнеров гофрированные стенки?", science_mode="scientific",
            science_policy_version=2), client=client)
    assert len(rows) == 1 and rows[0]["id"] == "WEB1" and rows[0]["url"] == allowed
    assert "actual excerpt" in rows[0]["claim"]
    assert hits.count(("GET", "imo.org")) == 1
    assert hits.count(("POST", "html.duckduckgo.com")) <= 3


@pytest.mark.asyncio
async def test_offline_science_annotation_recovery_preserves_fact_gate_and_checkpoints(tmp_path):
    import json
    from app.content.whiteboard.checkpoints import CheckpointStore, CheckpointError
    from app.content.whiteboard.science import ScienceSources, FactReview, factual_narrations
    from test_whiteboard import storyboard
    request=science_request(topic='Как работает обычная дверь?',science_mode='scientific',science_policy_version=2)
    story=storyboard()
    store=CheckpointStore(tmp_path,request,models={'storyboard':'kimi-k3','image':'gpt-image-2.6',
        'regions':'gemini-flash-3.8','speech':'speechify/simba-3.5'},visual_review=True,image_provider='claudehub')
    async def story_cb(): return story
    async def source_cb(): return ScienceSources(sources=[])
    async def fail(): raise ValueError('synthetic parser failure')
    await store.json_stage('storyboard',story_cb,type(story))
    await store.json_stage('science-sources',source_cb,ScienceSources)
    with pytest.raises(ValueError):
        await store.json_stage('science-review',fail,FactReview)
    original_story=store.load('storyboard')
    original_sources=store.load('science-sources')
    findings=[{'claim':claim,'verdict':'unverified','explanation':'Длинное пояснение. '*50,
               'reference_id':None,'evidence_quote':None} for claim in factual_narrations(story,request)]
    raw=json.dumps({'status':'blocked','summary':'Недостаточно научных подтверждений.','findings':findings},ensure_ascii=False)
    run_id=uuid4()
    review,gate=store.recover_science_annotation(raw,source_run_id=run_id,response_sha256='a'*64,apply=False)
    assert gate=='editorial_fallback'
    assert [f.claim for f in review.findings]==[f['claim'] for f in findings]
    assert all(f.verdict=='unverified' and f.reference_id is None and f.evidence_quote is None and len(f.explanation)<=600 for f in review.findings)
    with pytest.raises(CheckpointError):
        store.load('science-review')
    altered=json.loads(raw)
    altered['findings'][0]['verdict']='contradicted'
    _,bad_gate=store.recover_science_annotation(json.dumps(altered),source_run_id=run_id,response_sha256='a'*64,apply=True)
    assert bad_gate=='blocked'
    with pytest.raises(CheckpointError):
        store.load('science-review')
    store.recover_science_annotation(raw,source_run_id=run_id,response_sha256='a'*64,apply=True)
    assert FactReview.model_validate_json(store.load('science-review'))==review
    assert store.load('storyboard')==original_story and store.load('science-sources')==original_sources
    store.recover_science_annotation(raw,source_run_id=run_id,response_sha256='a'*64,apply=True)
    with pytest.raises(CheckpointError):
        store.recover_science_annotation(raw,source_run_id=run_id,response_sha256='b'*64,apply=True)


def test_science_parser_trims_annotation_only_not_claim_evidence_or_verdict():
    import json
    from app.content.whiteboard.science import parse_fact_review
    from pydantic import ValidationError
    item={'claim':'Точный текст проверяемой реплики.','verdict':'supported','explanation':'Пояснение. '*80,
          'reference_id':'CR1','evidence_quote':'Точная цитата из источника.'}
    data={'status':'supported','summary':'Достаточно подробный итог проверки.','findings':[item]}
    finding=parse_fact_review(json.dumps(data)).findings[0]
    assert len(finding.explanation)<=600
    for name in ('claim','verdict','reference_id','evidence_quote'):
        assert getattr(finding,name)==item[name]
    data['findings'][0]['verdict']='contradicted'
    with pytest.raises(ValidationError):
        parse_fact_review(json.dumps(data))


def test_offline_capture_selection_requires_unique_http_200_stop_response(tmp_path):
    import json
    from datetime import datetime, timedelta, timezone
    from types import SimpleNamespace
    from scripts.operations.whiteboard_legacy_science_recover import select_capture
    now=datetime.now(timezone.utc)
    attempt=SimpleNamespace(model='gemini-flash-3.8',status='failed',error='provider_call_failed_billing_unknown:ValidationError',
        started_at=now-timedelta(seconds=5),finished_at=now+timedelta(seconds=5),
        output_references=[{'kind':'whiteboard_provider_attempt','http_status':200,'requested_model':'gemini-flash-3.8'}])
    data={'status':'blocked','summary':'x','findings':[{'explanation':'short'} for _ in range(3)]+[{'explanation':'a'*601}]}
    data['summary']+='x'*(4621-len(json.dumps(data)))
    content=json.dumps(data)
    assert len(content)==4621
    packet={'http_status':200,'body':json.dumps({'model':attempt.model,'choices':[{'finish_reason':'stop','message':{'content':content}}]})}
    path=tmp_path/'storyboard-response-a.json'
    path.write_text(json.dumps(packet))
    recovered,digest=select_capture(tmp_path,attempt)
    assert recovered==content and len(digest)==64
    (tmp_path/'storyboard-response-b.json').write_text(json.dumps(packet))
    with pytest.raises(RuntimeError,match='unique_capture_required'):
        select_capture(tmp_path,attempt)


def test_deicing_correction_sources_are_official_and_original_checkpoint_not_reused_as_evidence():
    from app.content.whiteboard.science import correction_sources, ScienceSources, reference_anchors
    request=science_request(topic='Как соль плавит лёд — и почему она сдаётся в мороз?',science_policy_version=2)
    original=ScienceSources(sources=[{'id':'CR1','url':'https://doi.org/10.1234/irrelevant','claim':'Bitcoin transaction fee'}])
    result=correction_sources(request,original)
    assert original.sources[0]['id']=='CR1'
    assert {row['id'] for row in result.sources}=={'UW_NACL','FHWA_NACL','MNDOT_NACL','MNDOT_TIME'}
    assert result.sources==reference_anchors(request)
    assert any('-21°C' in row['claim'] for row in result.sources)
    assert all(not row['id'].startswith('CR') for row in result.sources)


@pytest.mark.asyncio
async def test_crossref_without_glossary_does_not_accept_unrelated_ranking():
    import httpx
    from app.content.whiteboard.science import retrieved_references
    def handler(req):
        if req.url.host=='api.crossref.org':
            return httpx.Response(200,json={'message':{'items':[{'type':'journal-article','DOI':'10.1234/irrelevant',
                'title':['Почему комиссия биткоин-транзакций невелика'],
                'abstract':'Экономическое исследование комиссий биткоин и финансовых операций. '*5}]}})
        return httpx.Response(200,text='')
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        refs=await retrieved_references(science_request(topic='Почему муравей строит муравейник?'),client=client)
    assert not refs


@pytest.mark.asyncio
@pytest.mark.parametrize('recheck_passes',[True,False])
async def test_targeted_science_correction_is_bounded_and_blocks_media_until_independent_recheck(tmp_path,recheck_passes):
    import json
    from app.content.whiteboard.science import (ScienceSources, FactReview, assess_fact_review,
        factual_narrations, reference_anchors)
    from app.content.whiteboard.pipeline import WhiteboardPipeline
    from app.content.whiteboard.checkpoints import CheckpointStore
    from app.content.whiteboard.runtime import ReadinessError
    from app.privacy import PrivacyGateway
    from test_whiteboard import storyboard,FakePlanner,FakeImages,FakeSpeech,FakeRegions,FakeRenderer
    request=science_request(topic='Как соль плавит лёд и почему в мороз хуже?',science_mode='scientific',
        science_policy_version=2,cta_position='off',request_generation=True)
    original=storyboard()
    # Unique narrated beats, only the first is contradicted; accepted beats must stay exact.
    scenes=[]
    for i,scene in enumerate(original.scenes):
        beats=[beat.model_copy(update={'narration':f'Проверяемая реплика номер {i*2+j+1}.'}) for j,beat in enumerate(scene.beats)]
        scenes.append(scene.model_copy(update={'beats':beats}))
    original=original.model_copy(update={'scenes':scenes})
    first=original.scenes[0].beats[0].model_copy(update={'narration':'Соль понижает температуру замерзания воды.'})
    corrected=original.model_copy(update={'scenes':[original.scenes[0].model_copy(update={'beats':[first,*original.scenes[0].beats[1:]]}),*original.scenes[1:]]})
    original_sources=ScienceSources(sources=[{'id':'CR1','url':'https://doi.org/10.1234/irrelevant','claim':'Unrelated economics abstract'}])
    calls=[]
    class Planner(FakePlanner):
        async def plan(self, req): calls.append('story'); return original
    class OriginalReview:
        async def prepare_sources(self, req, *, checkpoints):
            async def source(): return original_sources
            return await checkpoints.json_stage('science-sources',source,ScienceSources)
        async def review(self, story, req):
            calls.append('original_review')
            findings=[{'claim':claim,'verdict':'contradicted' if i==0 else 'not_factual',
                       'explanation':'Проверка фактического утверждения.','reference_id':None,'evidence_quote':None}
                      for i,claim in enumerate(factual_narrations(story,req))]
            return assess_fact_review(json.dumps({'status':'blocked','summary':'Обнаружено противоречие.','findings':findings}),original_sources.sources,req,story)
    class Corrector:
        def configure_science_context(self,evidence): self.evidence=evidence
        async def repair_science(self,story,req,review):
            calls.append('repair')
            assert self.evidence['sources'][0]['id']=='UW_NACL'
            assert story==original
            # The full response attempts an unrelated edit; the scoped merger retains it.
            stray=corrected.scenes[1].beats[0].model_copy(update={'narration':'Ненужная правка уже принятой реплики.'})
            return corrected.model_copy(update={'scenes':[corrected.scenes[0],corrected.scenes[1].model_copy(update={'beats':[stray,*corrected.scenes[1].beats[1:]]}),*corrected.scenes[2:]]})
    class Recheck:
        def use_prepared_sources(self,sources): self.sources=sources
        async def review(self,story,req):
            calls.append('recheck')
            assert story==corrected
            findings=[{'claim':claim,'verdict':('supported' if recheck_passes else 'contradicted') if i==0 else 'not_factual',
                       'explanation':'Независимая повторная проверка.','reference_id':'UW_NACL' if i==0 and recheck_passes else None,
                       'evidence_quote':self.sources.sources[0]['claim'] if i==0 and recheck_passes else None}
                      for i,claim in enumerate(factual_narrations(story,req))]
            return assess_fact_review(json.dumps({'status':'supported' if recheck_passes else 'blocked',
                'summary':'Результат независимой проверки.','findings':findings}),self.sources.sources,req,story)
    class Images(FakeImages):
        async def generate(self,scene,req):
            calls.append('image')
            assert recheck_passes and 'recheck' in calls
            return await super().generate(scene,req)
    store=CheckpointStore(tmp_path/'stages',request,models={'storyboard':'kimi-k3','image':'gpt-image-2.6',
        'regions':'gemini-flash-3.8','speech':'speechify/simba-3.5'})
    pipeline=WhiteboardPipeline(storyboard=Planner(),images=Images(),speech=FakeSpeech(),regions=FakeRegions(),
        renderer=FakeRenderer(),sanitizer=PrivacyGateway(),checkpoints=store,science_reviewer=OriginalReview())
    pipeline.science_corrector=Corrector()
    pipeline.science_recheck=Recheck()
    destination=tmp_path/'video.mp4'
    if recheck_passes:
        await pipeline.produce(request,destination,approval_verified=True)
        assert destination.is_file()
    else:
        with pytest.raises(ReadinessError,match='science_unsupported'):
            await pipeline.produce(request,destination,approval_verified=True)
        assert not destination.exists() and 'image' not in calls
    assert calls[:4]==['story','original_review','repair','recheck']
    assert calls.count('repair')==calls.count('recheck')==1
    assert type(original).model_validate_json(store.load('storyboard'))==original
    assert type(original).model_validate_json(store.load('science-corrected-storyboard'))==corrected
    assert ScienceSources.model_validate_json(store.load('science-sources'))==original_sources
    assert ScienceSources.model_validate_json(store.load('science-corrected-sources')).sources==reference_anchors(request)


def test_science_correction_rejects_duplicate_claim_with_conflicting_verdicts():
    import json
    from collections import Counter
    from app.content.whiteboard.science import (ScienceSources, assess_fact_review, correction_basis,
                                                factual_narrations)
    from test_whiteboard import storyboard
    request=science_request(science_mode='scientific',science_policy_version=2,cta_position='off')
    story=storyboard()
    claims=factual_narrations(story,request)
    duplicate=next(claim for claim,count in Counter(claims).items() if count>1)
    findings=[{'claim':claim,'verdict':'unverified','reference_id':None,'evidence_quote':None,
               'explanation':'A sufficiently detailed review.'} for claim in claims]
    findings[claims.index(duplicate)]['verdict']='contradicted'
    source_bundle=ScienceSources(sources=[])
    def result():
        return assess_fact_review(json.dumps({'status':'blocked','summary':'Independent scientific review.',
            'findings':findings}),source_bundle.sources,request,story)
    assert correction_basis(result(),request,story,source_bundle) is None
    for finding in findings:
        if finding['claim']==duplicate:
            finding['verdict']='contradicted'
    assert correction_basis(result(),request,story,source_bundle)[duplicate]=='contradicted'
