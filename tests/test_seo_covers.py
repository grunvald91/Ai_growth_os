"""ServGo-only production SEO covers, explicit spend cap and publication boundaries."""
import io
import json
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from PIL import Image, PngImagePlugin
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app.api import public_blog
from app.core.config import Settings
from app.db.models import Base
from app.db.session import get_db
from app.main import app
from app.models.domain import Artifact, ArtifactStatus, Product, Publication, Task, TaskStatus
from app.seo.activation import set_enabled
from app.seo.covers import KIND, MAX_BYTES, generate_cover_once
from test_articles import SequenceProvider, build_article_production
from test_seo_article import outputs_with_geo, request_for


@pytest.fixture
def env(tmp_path, monkeypatch):
    eng = create_engine(f"sqlite:///{tmp_path / 'test.db'}")
    Base.metadata.create_all(eng)
    session_factory = sessionmaker(eng, expire_on_commit=False)
    monkeypatch.delenv("SEO_SERVGO_COVER_ENABLED", raising=False)
    settings = Settings(_env_file=None, app_env="production", products_root=tmp_path, xai_api_key="not-real")
    monkeypatch.setattr(public_blog, "get_settings", lambda: settings)

    def dependency():
        with session_factory() as db:
            yield db

    app.dependency_overrides[get_db] = dependency
    with session_factory() as db:
        one = Product(name="ServGo", slug="servgo")
        two = Product(name="Other", slug="other")
        db.add_all([one, two])
        db.commit()
        set_enabled(db, one.id, enabled=True, actor="tests")
    try:
        yield session_factory, settings, one.id, two.id
    finally:
        app.dependency_overrides.pop(get_db, None)
        eng.dispose()


@pytest.mark.parametrize(("environment", "flag", "active"), [
    ("production", None, True),
    ("production", "false", False),
    ("production", "true", True),
    ("staging", None, False),
    ("test", None, False),
    ("development", None, False),
    ("development", "true", False),
])
def test_cover_pilot_environment(monkeypatch, environment, flag, active):
    monkeypatch.setenv("APP_ENV", environment)
    if flag is None:
        monkeypatch.delenv("SEO_SERVGO_COVER_ENABLED", raising=False)
    else:
        monkeypatch.setenv("SEO_SERVGO_COVER_ENABLED", flag)
    assert Settings(_env_file=None).seo_servgo_cover_active is active


@pytest.mark.asyncio
@pytest.mark.parametrize(("environment", "flag", "expected"), [
    ("production", None, True),
    ("production", False, False),
    ("production", True, True),
    ("staging", True, False),
])
async def test_worker_starts_cover_loop_only_when_pilot_is_active(
    monkeypatch, environment, flag, expected,
):
    import asyncio

    from app import team_worker

    settings = Settings(
        _env_file=None, app_env=environment, seo_servgo_cover_enabled=flag,
    )
    monkeypatch.setattr(team_worker, "get_settings", lambda: settings)
    original_create_task = asyncio.create_task
    requested = []

    def spy_create_task(coro, *args, **kwargs):
        requested.append(coro.cr_code.co_name)
        return original_create_task(coro, *args, **kwargs)

    async def stop_worker(*args, **kwargs):
        # Stop on entry, before any task can make network or billing calls.
        raise asyncio.CancelledError

    monkeypatch.setattr(team_worker.asyncio, "create_task", spy_create_task)
    monkeypatch.setattr(team_worker, "run_once", stop_worker)
    with pytest.raises(asyncio.CancelledError):
        await team_worker.main()
    assert requested.count("_seo_cover_loop") == int(expected)


NOW = datetime(2026, 12, 6, 13, tzinfo=timezone.utc)


async def published(env, product_id, slug, at=NOW, *, publish=True):
    factory, settings, *_ = env
    with factory() as db:
        product = db.get(Product, product_id)
        res = await build_article_production(db, settings, SequenceProvider(outputs_with_geo())).run(
            request_for(product)
        )
        assert res.status == "completed", res.error
        article_id = res.artifact_ids[0]
        article = db.get(Artifact, article_id)
        task = db.get(Task, article.task_id)
        task.status = TaskStatus.COMPLETED
        task.title = "SEO-ARTICLE:00000000-0000-0000-0000-000000000001:a001"
        task.assigned_agent = "content_factory"
        if publish:
            article.status = ArtifactStatus.PUBLISHED
            db.add(Publication(product_id=product_id, artifact_id=article.id,
                channel="own_site", status="published", external_reference=f"/blog/{slug}", published_at=at))
        db.commit()
        return article_id


class FakeImage:
    def __init__(self, fail=False):
        self.fail = fail
        self.calls = []

    async def __call__(self, settings, model, prompt, ratio, *, preserve_source):
        self.calls.append((prompt, ratio))
        assert preserve_source is True
        if self.fail:
            raise TimeoutError("never log the provider's raw error")
        out = io.BytesIO()
        details = PngImagePlugin.PngInfo()
        details.add_text("untrusted", "strip this metadata")
        Image.new("RGB", (850, 620), "navy").save(out, format="PNG", pnginfo=details)
        return out.getvalue()


@pytest.mark.asyncio
async def test_ready_cover_feed_media_and_unpublish(env):
    factory, settings, company, other = env
    article_id = await published(env, company, "test-article")
    await published(env, other, "test-article")
    fake = FakeImage()
    assert await generate_cover_once(factory, settings, now=NOW, image_request=fake)
    assert len(fake.calls) == 1
    with TestClient(app) as client:
        root = "/public/blog"
        detail = f"{root}/servgo/articles/test-article"
        metadata = client.get(detail).json()
        digest = metadata["cover_version"]
        item = client.get(root+"/servgo/articles").json()["articles"][0]
        assert item["cover_version"] == digest
        assert item["published_at"] == metadata["updated_at"]
        assert "cover_version" not in client.get(f"{root}/other/articles/test-article").json()
        url = f"{detail}/cover/{digest}.webp"
        assert client.get(url.replace("/servgo/", "/other/")).status_code == 404
        assert client.get(url.replace(digest, "1"*64)).status_code == 404
        response = client.get(url)
        assert response.status_code == 200 and response.headers["content-type"] == "image/webp"
        assert len(response.content) < MAX_BYTES
        image = Image.open(io.BytesIO(response.content))
        assert image.size == (1200, 675) and "untrusted" not in image.info
        assert client.head(url).headers["content-length"] == str(len(response.content))
        assert client.head(url).content == b""
        with factory() as db:
            pub = db.scalar(select(Publication).where(Publication.artifact_id == article_id))
            pub.status = "unpublished"
            db.commit()
        assert client.get(url).status_code == 404
        assert client.get(detail).status_code == 404


@pytest.mark.asyncio
async def test_optin_recent_eligible_only_and_no_uncertain_replay(env):
    factory, settings, company, other = env
    fake = FakeImage(fail=True)
    await published(env, company, "yesterday", NOW-timedelta(days=1))
    await published(env, company, "unpublished", publish=False)
    await published(env, other, "other")
    assert not await generate_cover_once(factory, settings, now=NOW, image_request=fake)
    assert not fake.calls
    await published(env, company, "today")
    assert not await generate_cover_once(factory, settings.model_copy(update={"seo_servgo_cover_enabled":False}),
                                        now=NOW, image_request=fake)
    assert not await generate_cover_once(factory, settings.model_copy(update={"xai_api_key":None}),
                                        now=NOW, image_request=fake)
    assert not fake.calls
    assert not await generate_cover_once(factory, settings, now=NOW, image_request=fake)
    await published(env, company, "later", NOW+timedelta(minutes=1))
    assert not await generate_cover_once(factory, settings, now=NOW+timedelta(minutes=2), image_request=fake)
    assert len(fake.calls) == 1
    with factory() as db:
        records = db.scalars(select(Artifact).where(Artifact.kind == KIND)).all()
        assert len(records) == 1 and json.loads(records[0].content)["status"] == "unavailable"
        assert len(db.scalars(select(Publication).where(Publication.status == "published")).all()) == 4


@pytest.mark.asyncio
async def test_modified_or_symlink_cover_never_served(env):
    factory, settings, company, _ = env
    article_id = await published(env, company, "test")
    assert await generate_cover_once(factory, settings, now=NOW, image_request=FakeImage())
    target = next(settings.products_root.glob("_seo_covers/*/*/*.webp"))
    detail = "/public/blog/servgo/articles/test"
    url = f"{detail}/cover/{target.name}"
    with TestClient(app) as client:
        assert client.get(url).status_code == 200
        other = target.parent / "other.webp"
        target.rename(other)
        target.symlink_to(other)
        assert client.get(url).status_code == 404
        assert "cover_version" not in client.get(detail).json()
        target.unlink()
        other.rename(target)
        target.write_bytes(b"not the recorded raster")
        assert client.get(url).status_code == 404
        with factory() as db:
            db.get(Artifact, article_id).version += 1
            db.commit()
        assert "cover_version" not in client.get(detail).json()


@pytest.mark.asyncio
async def test_worker_cancellation_does_not_repeat_billable_attempt(env):
    import asyncio

    factory, settings, company, _ = env
    older = await published(env, company, "older", NOW - timedelta(minutes=5))
    newer = await published(env, company, "latest", NOW)

    async def interrupted(*args, **kwargs):
        raise asyncio.CancelledError()

    with pytest.raises(asyncio.CancelledError):
        await generate_cover_once(factory, settings, now=NOW, image_request=interrupted)
    fake = FakeImage()
    assert not await generate_cover_once(factory, settings, now=NOW, image_request=fake)
    assert not fake.calls
    with factory() as db:
        records = db.scalars(select(Artifact).where(Artifact.kind == KIND)).all()
        assert len(records) == 1 and records[0].title == str(newer)
        assert records[0].title != str(older)
        assert json.loads(records[0].content)["status"] == "claimed"
