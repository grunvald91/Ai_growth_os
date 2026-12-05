"""Stage 1 of richer company intake: site crawl, registry check, Studio files and answers."""
import json
from pathlib import Path
from uuid import UUID

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.db.models import Base
from app.db.session import get_db
from app.intake.contracts import IntakeError
from app.intake.registry import DadataRegistryLookup, registry_identifier
from app.intake.service import CompanyIntakeService, MAX_SOURCES
from app.intake.sources import (
    PublicWebsiteFetcher, _VisibleHTML, looks_script_rendered, page_text, rank_internal_links,
)
from app.llm.fake import FakeLLMProvider
from app.llm.schemas import LLMResponse
from app.llm.service import LLMService
from app.main import app
from app.models.domain import Product, Task
from app.privacy.gateway import PrivacyGateway

HOME = """<html><head><title>Ноготок — студия маникюра в Сочи</title>
<meta name="description" content="Маникюр и педикюр в Сочи, запись онлайн">
<script type="application/ld+json">{"@type":"BeautySalon","name":"Ноготок","priceRange":"от 1500 ₽",
 "address":{"addressLocality":"Сочи","streetAddress":"ул. Навагинская, 9"},"secretToken":"zzz"}</script>
</head><body><nav>
<a href="/uslugi/">Услуги</a><a href="/prices">Цены</a><a href="/kontakty">Контакты</a>
<a href="/blog/post-1">Блог</a><a href="/cart">Корзина</a><a href="https://other.example/">Партнёр</a>
<a href="/files/price.pdf">Прайс PDF</a><a href="tel:+79990000000">Позвонить</a><a href="/uslugi/#top">Наверх</a>
</nav><main><h1>Студия маникюра Ноготок</h1><p>Делаем маникюр, педикюр и наращивание для женщин в Сочи.</p></main>
<script>window.a=1</script></body></html>"""

PAGES = {
    "https://nogotok.example/": HOME,
    "https://nogotok.example/uslugi/": "<html><body><h1>Услуги</h1><p>Маникюр с покрытием — 1500 ₽. Педикюр — 2200 ₽. Наращивание ногтей — 3000 ₽.</p></body></html>",
    "https://nogotok.example/prices": "<html><body><h1>Услуги</h1><p>Маникюр с покрытием — 1500 ₽. Педикюр — 2200 ₽. Наращивание ногтей — 3000 ₽.</p></body></html>",
    "https://nogotok.example/kontakty": "<html><body><h1>Контакты</h1><p>Сочи, ул. Навагинская, 9. Работаем ежедневно с 10 до 21 часа.</p></body></html>",
}


@pytest.fixture
def fake_site(monkeypatch):
    requested = []

    def get(self, url):
        requested.append(url)
        if url.count("/") == 2:
            url += "/"  # A real server answers the bare domain with its home page.
        if url not in PAGES:
            raise IntakeError("Страница недоступна (HTTP 404).")
        return url, "text/html; charset=utf-8", PAGES[url]

    monkeypatch.setattr(PublicWebsiteFetcher, "_get", get)
    return requested


def test_internal_links_are_same_site_informative_first_and_without_assets():
    links = [("/blog/post-1", "Блог"), ("/about", "О нас"), ("/prices", "Цены"), ("/cart", "Корзина"),
             ("https://www.nogotok.example/uslugi", "Услуги"), ("https://other.example/prices", "Цены"),
             ("/price.pdf", "Прайс"), ("mailto:a@b.c", "Почта"), ("/prices#x", "Цены"), ("/", "Главная")]
    ranked = rank_internal_links("https://nogotok.example/", links)
    assert ranked[0] == "https://nogotok.example/prices"
    assert "https://www.nogotok.example/uslugi" in ranked and "https://nogotok.example/about" in ranked
    assert all("other.example" not in url and not url.endswith(".pdf") for url in ranked)
    assert "https://nogotok.example/cart" not in ranked and "https://nogotok.example/blog/post-1" not in ranked
    assert ranked.count("https://nogotok.example/prices") == 1


def test_page_text_keeps_title_meta_and_whitelisted_structured_data():
    parser = _VisibleHTML()
    parser.feed(HOME)
    text = page_text(parser)
    assert "Заголовок страницы: Ноготок — студия маникюра в Сочи" in text
    assert "Маникюр и педикюр в Сочи, запись онлайн" in text
    assert "priceRange: от 1500 ₽" in text and "address.addressLocality: Сочи" in text
    assert "secretToken" not in text and "window.a" not in text
    assert "Делаем маникюр, педикюр и наращивание" in text


def test_script_rendered_site_is_flagged():
    parser = _VisibleHTML()
    parser.feed("<html><head><title>App</title></head><body><div id=root></div>"
                "<script src=a.js></script><script src=b.js></script><script src=c.js></script></body></html>")
    assert looks_script_rendered(parser)


@pytest.mark.asyncio
async def test_crawl_reads_home_and_priority_pages_skipping_duplicates_and_failures(fake_site):
    pages = await PublicWebsiteFetcher().crawl("https://nogotok.example/")
    references = [page.reference for page in pages]
    assert references[0] == "https://nogotok.example/"
    # /prices duplicates /uslugi word for word, so only one of them is kept.
    assert len(references) == 3
    assert "https://nogotok.example/kontakty" in references
    assert all(page.source_type == "owned_website" and page.status == "read" for page in pages)
    assert not any("cart" in url or "blog" in url or url.endswith(".pdf") for url in fake_site)


@pytest.mark.asyncio
async def test_crawl_respects_page_limit_and_text_budget(fake_site):
    pages = await PublicWebsiteFetcher().crawl("https://nogotok.example/", max_pages=2)
    assert len(pages) == 2
    small = await PublicWebsiteFetcher().crawl("https://nogotok.example/", text_budget=700)
    assert sum(len(page.text) for page in small) <= 700
    assert len(small) < len(await PublicWebsiteFetcher().crawl("https://nogotok.example/"))


@pytest.mark.asyncio
async def test_unreachable_site_is_one_visible_unavailable_source(monkeypatch):
    def broken(self, url):
        raise OSError("down")
    monkeypatch.setattr(PublicWebsiteFetcher, "_get", broken)
    pages = await PublicWebsiteFetcher().crawl("https://down.example/")
    assert len(pages) == 1 and pages[0].status == "unavailable" and pages[0].note


def _service(db, tmp_path, **kwargs):
    product = Product(name="Ноготок", slug="nogotok")
    db.add(product)
    db.commit()
    provider = FakeLLMProvider(LLMResponse(content='{"claims":[]}', model="kimi-2.7"))
    service = CompanyIntakeService(db, products_root=tmp_path,
                                   llm=LLMService(privacy_gateway=PrivacyGateway(), provider=provider), **kwargs)
    session = UUID(service.start(product.id, actor="owner")["session_id"])
    return product, session, service


@pytest.mark.asyncio
async def test_service_adds_crawled_pages_as_separate_sources_in_one_revision(db, tmp_path, fake_site):
    product, session, service = _service(db, tmp_path)
    state = await service.add_link(product.id, session, "https://nogotok.example/", actor="owner")
    pages = [s for s in state["sources"] if s["source_type"] == "owned_website"]
    assert len(pages) == 3 and state["revision"] == 1
    again = await service.add_link(product.id, session, "https://nogotok.example/", actor="owner")
    assert again["revision"] == 1  # Same pages are deduplicated, no empty revision.
    assert len(state["sources"]) <= MAX_SOURCES


@pytest.mark.asyncio
async def test_owner_answer_is_evidence_for_an_asked_question_only(db, tmp_path):
    product, session, service = _service(db, tmp_path)
    service.add_text(product.id, session, "Студия маникюра в Сочи для женщин.", actor="owner")
    review = await service.build(product.id, session, actor="owner")
    question = review["questions"][0]
    with pytest.raises(IntakeError):
        service.answer_question(product.id, session, "brand.tone_not_asked", "любой", actor="owner")
    with pytest.raises(IntakeError):
        service.answer_question(product.id, session, question["field_path"], "  ", actor="owner")
    state = service.answer_question(product.id, session, question["field_path"], "Ноготок", actor="owner")
    answer = state["sources"][-1]
    assert answer["source_type"] == "owner_message"
    assert question["text"] in answer["text"] and "Ответ владельца: Ноготок" in answer["text"]


def test_registry_identifier_accepts_inn_and_ogrn_only():
    assert registry_identifier("ИНН 7707083893") == "7707083893"
    assert registry_identifier("ОГРН 1027700132195, Сбер") == "1027700132195"
    assert registry_identifier("ИП, ИНН 7707-083-893-12") == "770708389312"
    assert registry_identifier("Ноготок") is None
    assert registry_identifier("12345") is None


def _transport(payload=None, status=200, seen=None):
    def handler(request):
        if seen is not None:
            seen.append(request)
        return httpx.Response(status, json=payload if payload is not None else {})
    return httpx.MockTransport(handler)


PARTY = {"suggestions": [{"value": "ООО \"НОГОТОК\"", "data": {
    "type": "LEGAL", "inn": "2320000000", "ogrn": "1222300000000", "okved": "96.02",
    "name": {"full_with_opf": "ОБЩЕСТВО С ОГРАНИЧЕННОЙ ОТВЕТСТВЕННОСТЬЮ \"НОГОТОК\"", "short_with_opf": "ООО \"НОГОТОК\""},
    "address": {"value": "г Сочи, ул Навагинская, д 9"},
    "state": {"status": "ACTIVE", "registration_date": 1640995200000},
    "management": {"name": "Иванова Анна", "post": "ДИРЕКТОР"}}}]}


@pytest.mark.asyncio
async def test_dadata_lookup_returns_registry_facts_without_leaking_the_key():
    seen = []
    source = await DadataRegistryLookup("secret-key", transport=_transport(PARTY, seen=seen)).lookup("ИНН 2320000000")
    assert source.source_type == "official_registry" and source.status == "read"
    assert "Краткое наименование: ООО \"НОГОТОК\"" in source.text
    assert "Основной ОКВЭД: 96.02" in source.text and "Статус: действует" in source.text
    assert "Дата регистрации: 2022-01-01" in source.text
    assert "secret-key" not in source.text + source.reference and "Иванова" not in source.text
    assert seen[0].headers["Authorization"] == "Token secret-key"
    assert json.loads(seen[0].content)["query"] == "2320000000"


@pytest.mark.asyncio
async def test_dadata_lookup_not_found_name_and_errors():
    missing = await DadataRegistryLookup("k", transport=_transport({"suggestions": []})).lookup("2320000000")
    assert missing.status == "unavailable" and "не найдена" in missing.note
    by_name = await DadataRegistryLookup("k", transport=_transport(PARTY)).lookup("Ноготок")
    assert by_name.status == "unavailable" and "ИНН или ОГРН" in by_name.note
    with pytest.raises(OSError):
        await DadataRegistryLookup("k", transport=_transport(status=403)).lookup("2320000000")


@pytest.mark.asyncio
async def test_service_registry_lookup_adds_official_source_and_survives_outage(db, tmp_path):
    product, session, service = _service(db, tmp_path, registry_lookup=DadataRegistryLookup(
        "k", transport=_transport(PARTY)))
    state = await service.add_identifier(product.id, session, "2320000000", actor="owner")
    registry = [s for s in state["sources"] if s["source_type"] == "official_registry"]
    assert registry and registry[0]["status"] == "read"
    service.registry_lookup = DadataRegistryLookup("k", transport=_transport(status=500))
    state = await service.add_identifier(product.id, session, "1222300000000", actor="owner")
    assert state["sources"][-1]["status"] == "unavailable"


@pytest.fixture
def studio(tmp_path, monkeypatch):
    from app.core.config import get_settings
    monkeypatch.setattr(get_settings(), "products_root", Path(tmp_path))
    engine = create_engine("sqlite+pysqlite:///:memory:", connect_args={"check_same_thread": False},
                           poolclass=StaticPool)
    Base.metadata.create_all(engine)
    with Session(engine, expire_on_commit=False) as db:
        def override():
            yield db
        app.dependency_overrides[get_db] = override

        class Shared:
            """Background jobs use the test database; closing it is the fixture's job."""
            def __getattr__(self, name):
                return getattr(db, name)

            def close(self):
                pass

        import app.api.content_studio_company as company
        monkeypatch.setattr(company, "_background_session", lambda: Shared())
        company._JOBS.clear()
        provider = FakeLLMProvider(LLMResponse(content='{"claims":[]}', model="kimi-2.7"))

        def build_intake(session, settings, provider_override=None):
            return CompanyIntakeService(session, products_root=Path(tmp_path),
                                        llm=LLMService(privacy_gateway=PrivacyGateway(), provider=provider))

        monkeypatch.setattr("app.core.composition.build_intake", build_intake)
        with TestClient(app) as client:
            client.provider = provider
            yield client, db
        app.dependency_overrides.clear()
    Base.metadata.drop_all(engine)
    engine.dispose()


ABOUT = "Студия маникюра в Сочи: маникюр, педикюр, наращивание. Для женщин 25–45, запись онлайн."


def test_new_company_form_offers_site_inn_and_files(studio):
    client, _ = studio
    page = client.get("/studio/new").text
    assert 'enctype="multipart/form-data"' in page
    assert 'name="identifier"' in page and 'name="files"' in page and 'type="file"' in page


def test_new_company_with_site_and_price_file_collects_every_material(studio, fake_site):
    client, db = studio
    response = client.post("/studio/new",
                           data={"name": "Ноготок", "about": ABOUT, "website": "https://nogotok.example/",
                                 "identifier": "2320000000"},
                           files=[("files", ("price.csv", "Услуга;Цена\nМаникюр;1500\n".encode(), "text/csv"))],
                           follow_redirects=False)
    assert response.status_code == 303
    product = db.scalar(select(Product).where(Product.name == "Ноготок"))
    # Site, registry and the first draft ran in the background right after the redirect.
    page = client.get(response.headers["location"]).text
    assert "Прочитано страниц сайта: 3." in page
    assert "Черновик профиля" in page and "Подтвердить профиль" in page
    assert len(client.provider.requests) == 1
    again = client.get(response.headers["location"]).text
    assert "Прочитано страниц сайта" not in again  # Job messages are shown once.
    assert "price.csv" in page and "https://nogotok.example/kontakty" in page
    assert "Материалы · " in page
    task = db.scalar(select(Task).where(Task.product_id == product.id, Task.assigned_agent == "company_intake"))
    assert task is not None


def test_profile_shows_questions_and_answers_rebuild_the_draft(studio):
    client, db = studio
    provider = client.provider
    response = client.post("/studio/new", data={"name": "Ноготок", "about": ABOUT}, follow_redirects=False)
    base = response.headers["location"]
    page = client.get(base).text  # The first draft was built automatically after creation.
    assert "Чего не хватает" in page and "Собрать профиль" in page
    assert '/profile/collect"' in page
    assert 'name="q0_field"' in page
    field = page.split('name="q0_field" value="')[1].split('"')[0]
    second = page.split('name="q1_field" value="')[1].split('"')[0]
    result = client.post(base + "/answers", data={"q0_field": field, "q0_answer": "Ноготок",
                                                  "q1_field": second, "q1_unknown": "1"},
                         follow_redirects=False)
    assert result.status_code == 303
    after = client.get(base).text
    assert "ответ владельца:" in after
    assert "Подтвердить профиль" in after  # Rebuilt draft is current again.
    assert len(provider.requests) == 2
    empty = client.post(base + "/answers", data={"q0_field": field}, follow_redirects=False)
    assert empty.status_code == 409


def test_site_without_https_is_accepted_and_normalized(studio, fake_site):
    client, db = studio
    page = client.get("/studio/new").text
    assert 'name="website" type="text" inputmode="url"' in page  # No browser block on «nogotok.ru».
    response = client.post("/studio/new", data={"name": "Ноготок", "about": ABOUT, "website": "nogotok.example"},
                           follow_redirects=False)
    assert "Прочитано страниц сайта: 3." in client.get(response.headers["location"]).text


def test_running_job_shows_progress_and_blocks_a_second_build(studio):
    import time
    import app.api.content_studio_company as company
    client, db = studio
    response = client.post("/studio/new", data={"name": "Ноготок", "about": ABOUT}, follow_redirects=False)
    base = response.headers["location"]
    client.get(base)
    product = db.scalar(select(Product).where(Product.name == "Ноготок"))
    task = db.scalar(select(Task).where(Task.product_id == product.id, Task.assigned_agent == "company_intake"))
    company._JOBS[str(task.id)] = {"running": True, "started": time.time(), "stage": "Собираю профиль",
                                   "notes": [], "error": None}
    page = client.get(base).text
    assert "Собираю профиль…" in page and 'http-equiv="refresh"' not in page
    assert f'data-sg-profile-progress="{base}/progress"' in page
    progress = client.get(base + "/progress")
    assert progress.status_code == 200 and progress.headers["cache-control"] == "private, no-store"
    data = progress.json()
    assert data["running"] is True and data["stage"] == "Собираю профиль"
    assert isinstance(data["seconds"], int) and data["seconds"] >= 0
    assert "Добавить материалы" not in page
    blocked = client.post(base + "/build", data={"go": "1"}, follow_redirects=False)
    assert blocked.status_code == 409 and "Уже работаю" in blocked.text
    company._JOBS[str(task.id)]["started"] -= company.JOB_STALE_SECONDS + 1
    assert client.get(base + "/progress").json() == {"running": False}
    stale = client.get(base).text
    assert "Работа прервалась" in stale and 'http-equiv="refresh"' not in stale
    assert "Добавить материалы" in stale  # The owner can act again.


def test_failed_background_build_is_explained_on_the_page(studio):
    client, db = studio
    client.provider.response = LLMResponse(content="not json", model="kimi-2.7")
    response = client.post("/studio/new", data={"name": "Ноготок", "about": ABOUT}, follow_redirects=False)
    page = client.get(response.headers["location"]).text
    assert "Не удалось проверить извлечённые данные" in page
    assert "Собрать профиль" in page


def test_oversized_upload_is_rejected_before_parsing(studio):
    client, _ = studio
    response = client.post("/studio/new", data={"name": "Ноготок", "about": ABOUT},
                           files=[("files", ("big.txt", b"x" * 10, "text/plain"))],
                           headers={"content-length": str(30_000_000)})
    assert response.status_code in {400, 413}


@pytest.mark.asyncio
async def test_one_unverifiable_claim_is_dropped_without_losing_the_verified_ones(db, tmp_path):
    product, session, service = _service(db, tmp_path)
    source = service.add_text(product.id, session, "Студия «Ноготок».\nРаботаем   в Сочи для женщин.",
                              actor="owner")["sources"][-1]
    claims = [
        # Re-flowed whitespace, straight quotes and another case still match the source words.
        {"source_id": source["id"], "field_path": "identity.name", "proposed_value": "Ноготок",
         "evidence_excerpt": 'студия "Ноготок". Работаем в Сочи', "kind": "candidate"},
        {"source_id": source["id"], "field_path": "identity.service_geography", "proposed_value": ["Москва"],
         "evidence_excerpt": "Работаем в Москве", "kind": "candidate"},
        {"source_id": source["id"], "field_path": "identity.languages", "proposed_value": 42,
         "evidence_excerpt": "для женщин", "kind": "candidate"},
        {"source_id": "invented", "field_path": "identity.one_liner", "proposed_value": "x",
         "evidence_excerpt": "для женщин", "kind": "candidate"},
    ]
    service.llm._provider.response = LLMResponse(content=json.dumps({"claims": claims}), model="kimi-2.7")
    review = await service.build(product.id, session, actor="owner")
    assert [row["field_path"] for row in review["supported"]] == ["identity.name"]
    assert sorted(row["reason"] for row in review["rejected_claims"]) == ["quote_not_found", "unknown_source", "wrong_type"]
    assert review["profile_preview"]["identity"]["name"] == "Ноготок"
    assert "Москва" not in json.dumps(review["profile_preview"], ensure_ascii=False)
    from app.intake.telegram import render_review
    assert "Отброшено сведений без точной цитаты в источнике: 3" in render_review(review)


@pytest.mark.asyncio
async def test_profile_extraction_is_reviewed_by_a_second_model_even_on_huge_materials(tmp_path):
    from app.core.composition import build_intake
    from app.core.config import Settings
    from app.intake.contracts import IntakeExtraction
    big_text = "Яхта «Атлант» вмещает до 12 гостей. " * 6000  # ~210k chars: far above the old 24k review limit
    reply = LLMResponse(content='{"claims": []}', model="m")
    review = LLMResponse(content='{"findings": []}', model="m")
    class Sequence:
        def __init__(self, *replies):
            self.replies, self.requests = list(replies), []

        async def generate(self, request):
            self.requests.append(request)
            return self.replies.pop(0)

    provider = Sequence(reply, review)
    settings = Settings(_env_file=None, products_root=tmp_path)  # agent_critic_enabled stays off: intake does not depend on it
    service = build_intake(None, settings, provider=provider)
    assert service.llm._critic_enabled is True
    assert service.llm.extra_timeout_seconds > 0
    from app.llm.schemas import LLMMessage, LLMRequest
    response = await service.llm.generate(LLMRequest(
        model="m", max_tokens=100, system_prompt="x", response_schema=IntakeExtraction.model_json_schema(),
        messages=[LLMMessage(role="user", content=big_text)], metadata={"team_role": "company_intake"}))
    assert response.quality_review["status"] == "no_material_issues"
    assert len(provider.requests) == 2  # author + reviewer, nothing skipped for size
    assert big_text[:200] in provider.requests[1].messages[0].content  # the reviewer saw the materials, uncut


@pytest.mark.asyncio
async def test_extra_keys_fences_and_long_quotes_do_not_void_the_reply(db, tmp_path):
    product, session, service = _service(db, tmp_path)
    source = service.add_text(product.id, session, "Студия Ноготок в Сочи.", actor="owner")["sources"][-1]
    reply = {"claims": [
        {"source_id": source["id"], "field_path": "identity.name", "proposed_value": "Ноготок",
         "evidence_excerpt": "Студия Ноготок", "kind": "candidate", "confidence": 0.9},
        {"source_id": source["id"], "field_path": "identity.one_liner", "proposed_value": "x"},
        "not a claim",
    ], "notes": "extra"}
    service.llm._provider.response = LLMResponse(content="```json\n" + json.dumps(reply, ensure_ascii=False) + "\n```",
                                                 model="kimi-2.7")
    review = await service.build(product.id, session, actor="owner")
    assert [row["field_path"] for row in review["supported"]] == ["identity.name"]
    assert [row["reason"] for row in review["rejected_claims"]] == ["malformed", "malformed"]


@pytest.mark.asyncio
async def test_failed_extraction_records_a_reason_code(db, tmp_path):
    from app.models.domain import AgentRun
    product, session, service = _service(db, tmp_path)
    service.add_text(product.id, session, "Студия Ноготок в Сочи.", actor="owner")
    service.llm._provider.response = LLMResponse(content="sorry, no json", model="kimi-2.7")
    with pytest.raises(IntakeError):
        await service.build(product.id, session, actor="owner")
    assert db.scalar(select(AgentRun)).error == "company_intake_extraction_failed:invalid_json"


class _Scripted:
    """Provider answering from a list: an Exception is raised, an LLMResponse is returned."""

    def __init__(self, *steps):
        self.steps = list(steps)
        self.calls = 0

    async def generate(self, request):
        self.calls += 1
        step = self.steps.pop(0)
        if isinstance(step, Exception):
            raise step
        return step


def _chain_service(db, tmp_path, factory, models=("deepseek-v4.1-flash", "kimi-2.7", "grok-4.7")):
    product = Product(name="Ноготок", slug="nogotok")
    db.add(product)
    db.commit()
    service = CompanyIntakeService(
        db, products_root=tmp_path, model="kimi-2.7",
        llm_factory=lambda name: LLMService(
            privacy_gateway=PrivacyGateway(), provider=factory(name), critic_enabled=False),
        models=models)
    session = UUID(service.start(product.id, actor="owner")["session_id"])
    source = service.add_text(product.id, session, "Студия Ноготок в Сочи.", actor="owner")["sources"][-1]
    return product, session, service, source


def _good_reply(source_id, model):
    claim = {"source_id": source_id, "field_path": "identity.name", "proposed_value": "Ноготок",
             "evidence_excerpt": "Студия Ноготок", "kind": "candidate"}
    return LLMResponse(content=json.dumps({"claims": [claim]}), model=model)


def test_model_order_puts_owner_picks_first_and_one_model_per_provider():
    from app.intake.service import intake_model_order
    defaults = ["deepseek-v4.1-flash", "kimi-2.7", "grok-4.7", "claude-sonnet-5-5"]
    assert intake_model_order([], defaults) == ("deepseek-v4.1-flash", "kimi-2.7", "grok-4.7")
    assert intake_model_order(["kimi-k3"], defaults) == ("kimi-k3", "deepseek-v4.1-flash", "grok-4.7")
    # The owner's own picks are kept as chosen, even two of one provider.
    assert intake_model_order(["kimi-k3", "kimi-2.7"], defaults) == ("kimi-k3", "kimi-2.7", "deepseek-v4.1-flash")
    assert intake_model_order([], defaults, max_attempts=1) == ("deepseek-v4.1-flash",)


def test_intake_uses_the_team_page_choice_for_company_intake(tmp_path, monkeypatch):
    from app.core import composition
    from app.core.config import Settings
    monkeypatch.setattr("app.llm.router_store.role_override",
                        lambda settings, role: ["grok-4.7"] if role == "company_intake" else [])
    monkeypatch.setattr(composition, "build_llm_provider", lambda settings: FakeLLMProvider())
    settings = Settings(_env_file=None, llm_provider="xai", xai_api_key="test-key", products_root=tmp_path)
    service = composition.build_intake(None, settings)
    assert service.models == ("grok-4.7", "deepseek-v4.1-flash", "kimi-2.7")
    assert Settings(_env_file=None).intake_models.split(",")[0] == "deepseek-v4.1-flash"


@pytest.mark.asyncio
async def test_failed_model_is_replaced_by_one_from_another_provider(db, tmp_path):
    from app.models.domain import AgentRun
    called = []

    def factory(name):
        def step():
            called.append(name)
            if name.startswith("deepseek"):
                raise RuntimeError("502 upstream")
            if name.startswith("kimi"):
                return LLMResponse(content="sorry, no json", model=name)
            return _good_reply(source["id"], name)
        provider = _Scripted()
        async def generate(request):
            return step()
        provider.generate = generate
        return provider

    source = {}
    product, session, service, src = _chain_service(db, tmp_path, factory)
    source.update(src)
    review = await service.build(product.id, session, actor="owner")
    assert called == ["deepseek-v4.1-flash", "kimi-2.7", "grok-4.7"]
    assert review["extraction_model"] == "grok-4.7"
    assert review["profile_preview"]["identity"]["name"] == "Ноготок"
    runs = db.scalars(select(AgentRun).order_by(AgentRun.started_at)).all()
    assert [(r.model, r.status) for r in runs] == [
        ("deepseek-v4.1-flash", "failed"), ("kimi-2.7", "failed"), ("grok-4.7", "completed")]


@pytest.mark.asyncio
async def test_all_attempts_failing_gives_an_error_after_the_last_model(db, tmp_path):
    from app.models.domain import AgentRun
    product, session, service, _ = _chain_service(db, tmp_path, lambda name: _Scripted(RuntimeError("down")))
    with pytest.raises(IntakeError):
        await service.build(product.id, session, actor="owner")
    runs = db.scalars(select(AgentRun)).all()
    assert len(runs) == 3 and all(r.status == "failed" for r in runs)


@pytest.mark.asyncio
async def test_working_first_model_never_calls_the_others(db, tmp_path):
    made = {}

    def factory(name):
        made[name] = _Scripted(_good_reply(holder["id"], name)) if name.startswith("deepseek") else _Scripted()
        return made[name]

    holder = {"id": None}
    product, session, service, source = _chain_service(db, tmp_path, factory)
    holder["id"] = source["id"]
    review = await service.build(product.id, session, actor="owner")
    assert review["extraction_model"] == "deepseek-v4.1-flash"
    assert made["deepseek-v4.1-flash"].calls == 1
    assert all(p.calls == 0 for name, p in made.items() if name != "deepseek-v4.1-flash")


@pytest.mark.asyncio
async def test_a_long_website_page_is_read_whole_not_cut_at_a_fixed_size(monkeypatch):
    long_text = " ".join(f"Прогулка {i} — яхта по цене {i * 100} рублей." for i in range(1, 700))  # ~30 000 characters
    assert len(long_text) > 20_000

    def get(self, url):
        return "https://yachts.example/", "text/html; charset=utf-8", f"<html><body><p>{long_text}</p></body></html>"

    monkeypatch.setattr(PublicWebsiteFetcher, "_get", get)
    page = (await PublicWebsiteFetcher().crawl("https://yachts.example/"))[0]
    assert page.status == "read" and not page.note
    assert "Прогулка 699" in page.text  # the end of the page is there


@pytest.mark.asyncio
async def test_the_page_is_cut_only_when_the_site_budget_runs_out(monkeypatch):
    long_text = "Яхта в аренду. " * 3000

    def get(self, url):
        return "https://yachts.example/", "text/html; charset=utf-8", f"<html><body><p>{long_text}</p></body></html>"

    monkeypatch.setattr(PublicWebsiteFetcher, "_get", get)
    page = (await PublicWebsiteFetcher().crawl("https://yachts.example/", text_budget=20_000))[0]
    assert page.status == "truncated" and len(page.text) == 20_000 and "20 000" in page.note


@pytest.mark.asyncio
async def test_menu_and_footer_repeated_on_every_page_are_kept_once(monkeypatch):
    menu = ("<footer><p>" + "Аренда яхт и катеров в Сочи без капитана и с капитаном, прогулки, рыбалка, "
            "праздники на воде; оплата картой, бронирование онлайн, условия отмены и возврата на сайте. " * 2
            + "</p></footer>")
    pages = {
        "https://yachts.example/": f"<html><body>{menu}<p>Главная: лучшие яхты Сочи.</p><a href='/prices'>Цены</a></body></html>",
        "https://yachts.example/prices": f"<html><body>{menu}<p>Цены: яхта Azimut 39 — 15000 рублей в час.</p></body></html>",
    }

    def get(self, url):
        return url, "text/html; charset=utf-8", pages[url]

    monkeypatch.setattr(PublicWebsiteFetcher, "_get", get)
    found = await PublicWebsiteFetcher().crawl("https://yachts.example/")
    assert len(found) == 2
    assert "праздники на воде" in found[0].text
    assert "праздники на воде" not in found[1].text and "Azimut 39 — 15000" in found[1].text


@pytest.mark.asyncio
async def test_a_big_site_is_read_in_full_many_pages(monkeypatch):
    base = "https://big.example"
    pages = {f"{base}/": "<html><body><p>Главная: каталог.</p>" + "".join(
        f"<a href='/prices-{i}'>Цены {i}</a>" for i in range(1, 21)) + "</body></html>"}
    for i in range(1, 21):
        pages[f"{base}/prices-{i}"] = f"<html><body><h1>Цены {i}</h1><p>{'Яхта номер ' + str(i) + ' — аренда по часам. ' * 400}</p></body></html>"

    def get(self, url):
        url = url if url in pages else url + "/"
        return url, "text/html; charset=utf-8", pages[url]

    monkeypatch.setattr(PublicWebsiteFetcher, "_get", get)
    found = await PublicWebsiteFetcher().crawl(f"{base}/")
    assert len(found) >= 15  # not stopped after eight pages
    assert all(page.status == "read" for page in found)  # each is ~14 000 characters, none is cut



@pytest.mark.asyncio
async def test_a_price_repeated_for_different_boats_is_kept(monkeypatch):
    price = "Стоимость: от 15 000 рублей за один час прогулки"
    pages = {
        "https://yachts.example/": f"<html><body><h2>Azimut</h2><p>{price}</p><h2>Princess</h2><p>{price}</p>"
                                   "<a href='/bavaria'>Bavaria</a></body></html>",
        "https://yachts.example/bavaria": f"<html><body><h2>Bavaria</h2><p>{price}</p></body></html>",
    }

    def get(self, url):
        return url, "text/html; charset=utf-8", pages[url]

    monkeypatch.setattr(PublicWebsiteFetcher, "_get", get)
    found = await PublicWebsiteFetcher().crawl("https://yachts.example/")
    assert found[0].text.count(price) == 2  # both boats on the same page keep their price
    assert price in found[1].text  # and the next boat's page keeps it too


def _review_service(db, tmp_path, *steps):
    from app.core.composition import INTAKE_CRITIC_LIMITS
    product = Product(name="Ноготок", slug="nogotok")
    db.add(product)
    db.commit()
    provider = _Scripted(*steps)
    service = CompanyIntakeService(db, products_root=tmp_path, model="kimi-2.7", llm=LLMService(
        privacy_gateway=PrivacyGateway(), provider=provider, critic_enabled=True, critic_limits=INTAKE_CRITIC_LIMITS))
    session = UUID(service.start(product.id, actor="owner")["session_id"])
    source = service.add_text(product.id, session, "Студия Ноготок в Сочи. Работаем с 2019 года.",
                              actor="owner")["sources"][-1]
    return product, session, service, source, provider


def _claim(source_id, value, quote):
    return {"source_id": source_id, "field_path": "identity.name", "proposed_value": value,
            "evidence_excerpt": quote, "kind": "candidate", "confidence": 0.9}


def _reply(payload):
    return LLMResponse(content=json.dumps(payload, ensure_ascii=False), model="kimi-2.7")


MAJOR = {"findings": [{"id": "name", "severity": "major", "problem": "Название взято с опечаткой",
                       "evidence_in_draft": "Ногток", "proposed_fix": "Взять название как в источнике",
                       "link_to_original_goal": "Профиль должен совпадать с источником"}]}


@pytest.mark.asyncio
async def test_one_review_and_one_author_correction_for_a_serious_finding(db, tmp_path):
    product, session, service, source, provider = _review_service(db, tmp_path)
    provider.steps = [
        _reply({"claims": [_claim(source["id"], "Ногток", "Студия Ноготок")]}),
        _reply(MAJOR),
        _reply({"decisions": [{"finding_id": "name", "decision": "accept", "rationale": "Исправил по источнику"}],
                "updated_output": {"claims": [_claim(source["id"], "Ноготок", "Студия Ноготок")]}}),
    ]
    review = await service.build(product.id, session, actor="owner")
    assert provider.calls == 3 and provider.steps == []  # draft, one review, one correction; no second round
    assert [row["proposed_value"] for row in review["supported"]] == ["Ноготок"]


@pytest.mark.asyncio
async def test_correction_with_an_unverifiable_quote_is_refused_and_the_draft_stays(db, tmp_path):
    product, session, service, source, provider = _review_service(db, tmp_path)
    provider.steps = [
        _reply({"claims": [_claim(source["id"], "Ногток", "Студия Ноготок")]}),
        _reply(MAJOR),
        _reply({"decisions": [{"finding_id": "name", "decision": "accept", "rationale": "Исправил по источнику"}],
                "updated_output": {"claims": [_claim(source["id"], "Ноготок Люкс", "Студия Ноготок Люкс")]}}),
    ]
    review = await service.build(product.id, session, actor="owner")
    assert provider.calls == 3
    assert [row["proposed_value"] for row in review["supported"]] == ["Ногток"]


@pytest.mark.asyncio
async def test_minor_findings_do_not_trigger_a_correction(db, tmp_path):
    product, session, service, source, provider = _review_service(db, tmp_path)
    minor = {"findings": [{**MAJOR["findings"][0], "severity": "minor"}]}
    provider.steps = [_reply({"claims": [_claim(source["id"], "Ноготок", "Студия Ноготок")]}), _reply(minor)]
    review = await service.build(product.id, session, actor="owner")
    assert provider.calls == 2
    assert [row["proposed_value"] for row in review["supported"]] == ["Ноготок"]


@pytest.mark.asyncio
async def test_draft_in_code_fences_with_extra_keys_is_still_reviewed(db, tmp_path):
    product, session, service, source, provider = _review_service(db, tmp_path)
    fenced = LLMResponse(content="```json\n" + json.dumps(
        {"claims": [_claim(source["id"], "Ноготок", "Студия Ноготок")], "notes": "x"}, ensure_ascii=False) + "\n```",
        model="kimi-2.7")
    provider.steps = [fenced, _reply({"findings": []})]
    await service.build(product.id, session, actor="owner")
    assert provider.calls == 2  # the quirk did not skip the one review


def test_profile_collect_button_is_last_and_saves_everything_before_draft(studio):
    from app.intake.service import CompanyIntakeService
    from app.core.config import get_settings

    client, db = studio
    created = client.post("/studio/new",
                          data={"name": "Ноготок", "about": ABOUT},
                          follow_redirects=False)
    assert created.status_code == 303
    base = created.headers["location"]
    product = db.scalar(select(Product).where(Product.name == "Ноготок"))
    before_requests = len(client.provider.requests)
    page = client.get(base).text
    assert f'action="{base}/collect"' in page
    assert page.index('name="name"') < page.index('name="files"')
    assert page.rfind('name="files"') < page.rfind('>Собрать профиль</button>')
    assert page.rfind('>Собрать профиль</button>') > page.rfind('profile/cancel')
    # Only one build CTA: no earlier build form that ignores unsaved fields.
    assert page.count('>Собрать профиль</button>') == 1
    assert f'action="{base}/build"' not in page
    assert 'name="q0_field"' in page

    source = "Дополнительные сведения о скидках: 25% постоянным клиентам."
    question_field = page.split('name="q0_field" value="')[1].split('"')[0]
    updated = client.post(base + "/collect", data={
        "name": "Ноготок Плюс",
        "description": "Салон маникюра в Сочи",
        "text": source,
        "q0_field": question_field,
        "q0_answer": "Ноготок Плюс",
    }, files=[("files", ("price.txt", b"Service: manicure 2500", "text/plain"))],
                          follow_redirects=False)
    assert updated.status_code == 303
    db.refresh(product)
    assert product.name == "Ноготок Плюс"
    assert product.description == "Салон маникюра в Сочи"
    active = CompanyIntakeService(db, products_root=get_settings().products_root).active(
        product.id, "local_owner")
    assert active is not None
    state = CompanyIntakeService(db, products_root=get_settings().products_root).get(
        product.id, active.id, actor="local_owner")
    all_text = "\n".join(row["text"] for row in state["sources"])
    assert source in all_text and "Service: manicure 2500" in all_text
    assert "Ноготок Плюс" in all_text
    assert "Описание компании: Салон маникюра в Сочи" in all_text
    assert state["review_current"] is True
    assert len(client.provider.requests) > before_requests


def test_collect_from_closed_session_creates_new_review(studio):
    from app.intake.service import CompanyIntakeService
    from app.core.config import get_settings

    client, db = studio
    created = client.post("/studio/new", data={"name": "Ноготок", "about": ABOUT},
                          follow_redirects=False)
    product = db.scalar(select(Product).where(Product.name == "Ноготок"))
    service = CompanyIntakeService(db, products_root=get_settings().products_root)
    session = service.active(product.id, "local_owner")
    service.cancel(product.id, session.id, actor="local_owner")
    base = f"/studio/products/{product.id}/profile"
    page = client.get(base).text
    assert f'action="{base}/collect"' in page
    assert page.rfind('>Собрать профиль</button>') > page.rfind('name="files"')
    submitted = client.post(base + "/collect",
                            data={"name": "Ноготок", "description": "Новая информация",
                                  "text": "Новая услуга: массаж лица"}, follow_redirects=False)
    assert submitted.status_code == 303
    new_session = service.active(product.id, "local_owner")
    assert new_session is not None and new_session.id != session.id
    assert "Новая услуга" in "\n".join(
        row["text"] for row in service.get(product.id, new_session.id, actor="local_owner")["sources"])


def test_long_multi_file_job_is_not_marked_stale_while_making_progress(monkeypatch):
    import time
    import app.api.content_studio_company as company

    sid = "heartbeat-only-test"
    now = time.time()
    company._JOBS[sid] = {
        "running": True,
        "started": now - company.JOB_STALE_SECONDS - 10,
        "heartbeat": now,
        "stage": "Читаю файлы",
        "notes": [], "error": None,
    }
    try:
        assert company._job(sid)["running"] is True
        company._JOBS[sid]["heartbeat"] = now - company.JOB_STALE_SECONDS - 10
        assert company._job(sid)["running"] is False
    finally:
        company._JOBS.pop(sid, None)
