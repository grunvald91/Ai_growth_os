"""Read-only Search Console / Yandex Webmaster: strict URL tenant isolation.

MockTransports only. No real credentials, web requests, indexing or LLM spend.
"""
from datetime import datetime, timezone
import json

import httpx
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.db.models import Base
from app.models.domain import Artifact, ArtifactStatus, Product, Publication
from app.seo.search_metrics import (article_urls, company_search_metrics,
                                    indexnow_delivery_metrics, inspect_google_article)
from app.sso.models import StudioBusinessLink


@pytest.fixture
def env():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False},
                           poolclass=StaticPool)
    Base.metadata.create_all(engine)
    with Session(engine, expire_on_commit=False) as db:
        one = Product(name="Студия А", slug="studio-a")
        other = Product(name="Студия Б", slug="studio-b")
        db.add_all([one, other])
        db.flush()
        db.add_all([StudioBusinessLink(product_id=one.id, servgo_business_id=64),
                    StudioBusinessLink(product_id=other.id, servgo_business_id=65)])
        for product, slug, status in ((one, "main-topic", "published"),
                                      (one, "hidden-topic", "unpublished"),
                                      (other, "other-topic", "published")):
            a = Artifact(product_id=product.id, kind="article", title=slug, content="{}",
                         status=ArtifactStatus.PUBLISHED if status == "published"
                         else ArtifactStatus.APPROVED)
            db.add(a)
            db.flush()
            db.add(Publication(product_id=product.id, artifact_id=a.id,
                channel="own_site", status=status, external_reference="/blog/" + slug,
                published_at=datetime.now(timezone.utc)))
        db.commit()
        yield db, one.id, other.id
    engine.dispose()


@pytest.mark.asyncio
async def test_unconfigured_sources_are_unknown_not_zero(env):
    db, one, other = env
    async with httpx.AsyncClient(transport=httpx.MockTransport(
            lambda _: pytest.fail("No requests without credentials"))) as client:
        report = await company_search_metrics(db, one, days=28, client=client, env={})
    assert report["published_url_count"] == 1
    assert article_urls(db, other) == ["https://servgo.ru/business/65/blog/other-topic"]
    assert report["google_search_console"]["clicks"] is None
    assert report["yandex_webmaster"]["impressions"] is None
    assert report["bing_ai_performance"]["citations"] is None


@pytest.mark.asyncio
async def test_google_and_yandex_return_only_exact_published_company_urls(env):
    db, one, other = env
    mine = "https://servgo.ru/business/64/blog/main-topic"
    hidden = "https://servgo.ru/business/64/blog/hidden-topic"
    foreign = "https://servgo.ru/business/65/blog/other-topic"
    day = datetime.now(timezone.utc).date().isoformat()
    requests = []

    def fake(request):
        requests.append(request)
        if request.url.host == "www.googleapis.com":
            body = json.loads(request.content)
            assert body["dimensionFilterGroups"][0]["filters"][0]["expression"] == (
                "https://servgo.ru/business/64/blog/")
            assert request.headers["authorization"] == "Bearer secret-google"
            return httpx.Response(200, json={"rows": [
                {"keys": [mine], "clicks": 4, "impressions": 80},
                {"keys": [hidden], "clicks": 100, "impressions": 900},
                {"keys": [foreign], "clicks": 1000, "impressions": 9000},
            ]})
        assert request.url.host == "api.webmaster.yandex.net"
        assert request.headers["authorization"] == "OAuth secret-yandex"
        body = json.loads(request.content)
        assert body["text_indicator"] == "URL"
        assert body["filters"]["text_filters"][0]["value"] == (
            "https://servgo.ru/business/64/blog/")
        return httpx.Response(200, json={"count": 3, "text_indicator_to_statistics": [
            {"text_indicator": {"type": "URL", "value": mine},
             "statistics": [{"date": day, "field": "CLICKS", "value": 2},
                            {"date": day, "field": "IMPRESSIONS", "value": 17}]},
            {"text_indicator": {"type": "URL", "value": foreign},
             "statistics": [{"date": day, "field": "CLICKS", "value": 400}]},
            {"text_indicator": {"type": "URL", "value": hidden},
             "statistics": [{"date": day, "field": "CLICKS", "value": 50}]},
        ]})

    creds = {"SERVGO_GSC_READONLY_TOKEN": "secret-google",
             "SERVGO_GSC_SITE_URL": "sc-domain:servgo.ru",
             "SERVGO_YANDEX_WEBMASTER_TOKEN": "secret-yandex",
             "SERVGO_YANDEX_WEBMASTER_USER_ID": "123",
             "SERVGO_YANDEX_WEBMASTER_HOST_ID": "https:servgo.ru:443"}
    async with httpx.AsyncClient(transport=httpx.MockTransport(fake)) as client:
        report = await company_search_metrics(db, one, days=28, client=client, env=creds)

    google, yandex = report["google_search_console"], report["yandex_webmaster"]
    assert google["status"] == yandex["status"] == "connected"
    assert google["clicks"] == 4 and google["impressions"] == 80
    assert yandex["clicks"] == 2 and yandex["impressions"] == 17
    assert yandex["period_days"] == 14
    assert [x["url"] for x in google["pages"]] == [mine]
    assert [x["url"] for x in yandex["pages"]] == [mine]
    serialized = json.dumps(report)
    assert "secret-google" not in serialized and "secret-yandex" not in serialized
    assert "/business/65/" not in serialized and "hidden-topic" not in serialized
    assert len(requests) == 2


@pytest.mark.asyncio
async def test_provider_error_never_looks_like_zero_traffic(env):
    db, pid, _ = env
    def unavailable(request):
        return httpx.Response(403, json={"error": "private provider message"})
    async with httpx.AsyncClient(transport=httpx.MockTransport(unavailable)) as client:
        report = await company_search_metrics(db, pid, client=client, env={
            "SERVGO_GSC_READONLY_TOKEN": "expired",
            "SERVGO_GSC_SITE_URL": "https://servgo.ru/",
            "SERVGO_YANDEX_WEBMASTER_TOKEN": "expired",
            "SERVGO_YANDEX_WEBMASTER_USER_ID": "123",
            "SERVGO_YANDEX_WEBMASTER_HOST_ID": "https:servgo.ru:443",
        })
    for source in ("google_search_console", "yandex_webmaster"):
        assert report[source]["status"] == "provider_unavailable"
        assert report[source]["clicks"] is None
        assert "private provider message" not in str(report)


@pytest.mark.asyncio
async def test_invalid_page_filters_are_not_accepted(env):
    db, pid, _ = env
    a = Artifact(product_id=pid, kind="article", title="Malformed", content="{}",
                 status=ArtifactStatus.PUBLISHED)
    db.add(a)
    db.flush()
    db.add(Publication(product_id=pid, artifact_id=a.id, channel="own_site",
                       status="published", external_reference="/blog/../../my",
                       published_at=datetime.now(timezone.utc)))
    db.commit()
    assert article_urls(db, pid) == ["https://servgo.ru/business/64/blog/main-topic"]
    with pytest.raises(ValueError, match="days"):
        await company_search_metrics(db, pid, days=365, env={})


@pytest.mark.asyncio
async def test_url_inspection_is_explicit_owner_scoped_and_index_only(env):
    db, one, other = env
    mine = "https://servgo.ru/business/64/blog/main-topic"
    foreign = "https://servgo.ru/business/65/blog/other-topic"
    messages = []
    def fake(request):
        messages.append(request)
        assert request.url.host == "searchconsole.googleapis.com"
        assert json.loads(request.content) == {
            "inspectionUrl": mine, "siteUrl": "sc-domain:servgo.ru",
            "languageCode": "ru-RU"}
        return httpx.Response(200, json={
            "inspectionResult": {"indexStatusResult": {
                "verdict": "PASS", "coverageState": "Submitted and indexed",
                "lastCrawlTime": "2026-10-30T05:00:00Z", "pageFetchState": "SUCCESSFUL"}}})
    async with httpx.AsyncClient(transport=httpx.MockTransport(fake)) as client:
        envs = {"SERVGO_GSC_READONLY_TOKEN": "secret",
                "SERVGO_GSC_SITE_URL": "sc-domain:servgo.ru"}
        report = await inspect_google_article(db, one, url=mine,
                                              client=client, env=envs)
        assert report["status"] == "connected"
        assert report["indexing"]["verdict"] == "PASS"
        assert report["indexing"]["coverageState"] == "Submitted and indexed"
        assert "clicks" not in report and "citations" not in report
        with pytest.raises(LookupError):
            await inspect_google_article(db, one, url=foreign,
                                         client=client, env=envs)
        with pytest.raises(LookupError):
            await inspect_google_article(
                db, one, url="https://servgo.ru/business/64/blog/hidden-topic",
                client=client, env=envs)
        assert len(messages) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", [None, "unknown", -1, True])
async def test_malformed_provider_statistics_are_unknown_not_zero(env, bad):
    db, product_id, _ = env
    mine = "https://servgo.ru/business/64/blog/main-topic"
    day = datetime.now(timezone.utc).date().isoformat()

    def fake(request):
        if request.url.host == "www.googleapis.com":
            return httpx.Response(200, json={"rows": [
                {"keys": [mine], "clicks": bad, "impressions": 12},
            ]})
        return httpx.Response(200, json={"text_indicator_to_statistics": [
            {"text_indicator": {"type": "URL", "value": mine},
             "statistics": [{"date": day, "field": "CLICKS", "value": bad},
                            {"date": day, "field": "IMPRESSIONS", "value": 12}]},
        ]})

    creds = {
        "SERVGO_GSC_READONLY_TOKEN": "google-token",
        "SERVGO_GSC_SITE_URL": "sc-domain:servgo.ru",
        "SERVGO_YANDEX_WEBMASTER_TOKEN": "yandex-token",
        "SERVGO_YANDEX_WEBMASTER_USER_ID": "123",
        "SERVGO_YANDEX_WEBMASTER_HOST_ID": "https:servgo.ru:443",
    }
    async with httpx.AsyncClient(transport=httpx.MockTransport(fake)) as client:
        report = await company_search_metrics(db, product_id, client=client, env=creds)
    for source in ("google_search_console", "yandex_webmaster"):
        assert report[source]["status"] == "provider_unavailable"
        assert report[source]["clicks"] is None
        assert report[source]["impressions"] is None


def test_nonfinite_provider_values_are_not_converted_to_zero():
    from app.seo.search_metrics import _number
    assert _number(0) == 0
    assert _number(2.5) == 2.5
    for value in (float("nan"), float("inf"), float("-inf"), -1):
        with pytest.raises(ValueError, match="Invalid search metric"):
            _number(value)


def test_indexnow_local_receipts_are_servgo_scoped_and_not_indexing(env):
    db, company_id, other_id = env
    assert indexnow_delivery_metrics(db, company_id, env={}) == {
        "status": "not_applicable", "events_total": None,
    }
    servgo = Product(name="ServGo", slug="servgo")
    db.add(servgo)
    db.flush()
    for state in ("pending", "accepted_by_endpoint", "failed_after_retries"):
        db.add(Artifact(product_id=servgo.id, kind="geo_indexnow_outbox",
                        title="indexnow:" + state,
                        content=json.dumps({"state": state,
                                            "url": "https://servgo.ru/blog/example"})))
    # A foreign company's forged outbox event must not appear in ServGo's
    # metrics, and a company must not see the central blog's events.
    db.add(Artifact(product_id=other_id, kind="geo_indexnow_outbox",
                    title="indexnow:foreign",
                    content=json.dumps({"state": "accepted_by_endpoint",
                                        "url": "https://servgo.ru/blog/private"})))
    db.commit()
    own = indexnow_delivery_metrics(db, servgo.id, env={})
    assert own["status"] == "not_configured"
    assert own["events_total"] == 3
    assert own["states"]["accepted_by_endpoint"] == 1
    assert own["states"]["pending"] == 1
    assert own["states"]["failed_after_retries"] == 1
    assert own["indexing_confirmed"] is None
    enabled = indexnow_delivery_metrics(
        db, servgo.id, env={"GEO_INDEXNOW_KEY": "test-key-not-secret"})
    assert enabled["status"] == "configured"
    assert "test-key-not-secret" not in str(enabled)
    assert indexnow_delivery_metrics(db, other_id, env={})["events_total"] is None


@pytest.mark.asyncio
async def test_empty_rows_and_missing_fields_are_not_zero(env):
    db, one, _ = env
    mine = "https://servgo.ru/business/64/blog/main-topic"
    date = datetime.now(timezone.utc).date().isoformat()

    def fake(request):
        if request.url.host == "www.googleapis.com":
            return httpx.Response(200, json={})
        return httpx.Response(200, json={"text_indicator_to_statistics": [
            {"text_indicator": {"type": "URL", "value": mine},
             "statistics": [{"date": date, "field": "IMPRESSIONS", "value": 0}]},
        ]})

    creds = {"SERVGO_GSC_READONLY_TOKEN": "google",
             "SERVGO_GSC_SITE_URL": "sc-domain:servgo.ru",
             "SERVGO_YANDEX_WEBMASTER_TOKEN": "yandex",
             "SERVGO_YANDEX_WEBMASTER_USER_ID": "123",
             "SERVGO_YANDEX_WEBMASTER_HOST_ID": "https:servgo.ru:443"}
    async with httpx.AsyncClient(transport=httpx.MockTransport(fake)) as client:
        report = await company_search_metrics(db, one, client=client, env=creds)
    assert report["google_search_console"]["status"] == "connected"
    assert report["google_search_console"]["clicks"] is None
    assert report["google_search_console"]["impressions"] is None
    assert report["yandex_webmaster"]["impressions"] == 0
    assert report["yandex_webmaster"]["clicks"] is None
    assert report["articles"] == [{
        "url": mine, "title": "main-topic",
        "google_search_console": {"status": "not_reported", "clicks": None, "impressions": None},
        "yandex_webmaster": {"status": "reported", "clicks": None, "impressions": 0},
    }]


def test_studio_links_report_and_inspection_even_without_performance_rows(env, monkeypatch):
    from fastapi.testclient import TestClient

    from app.api import growth_live
    from app.db.session import get_db
    from app.main import app

    db, one, _ = env
    url = f"/studio/products/{one}/seo"

    def session_override():
        yield db

    async def report(session, product_id, *, days):
        assert product_id == one
        assert days == 7
        async def handler(request):
            return httpx.Response(200, json={"rows": []})
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await company_search_metrics(session, product_id, days=days, client=client, env={
                "SERVGO_GSC_READONLY_TOKEN": "google",
                "SERVGO_GSC_SITE_URL": "sc-domain:servgo.ru",
            })

    monkeypatch.setitem(app.dependency_overrides, get_db, session_override)
    monkeypatch.setattr(growth_live, "company_search_metrics", report)
    with TestClient(app) as client:
        entry = client.get(url)
        assert entry.status_code == 200
        assert f'href="{url}/search-metrics"' in entry.text.split("SEO-план и календарь")[0]
        page = client.get(url + "/search-metrics?days=7")
        assert page.status_code == 200
        assert "main-topic" in page.text and "hidden-topic" not in page.text
        assert "other-topic" not in page.text
        assert "Нет строки за выбранный период" in page.text
        assert "Источник пока не подключён" in page.text
        assert "Проверить индекс Google" in page.text
        assert f'action="{url}/inspect"' in page.text
        assert "поисковый клик не означает заявку" in page.text
        api = client.get(url + "/search-metrics.json?days=7")
        assert api.headers["Cache-Control"] == "private, no-store"
        assert api.json()["articles"][0]["google_search_console"]["clicks"] is None
