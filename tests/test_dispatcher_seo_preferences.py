import pytest
from sqlalchemy import select

from app.core.config import Settings
from app.dispatcher import service, seo_preferences
from app.dispatcher.outcome import Context
from app.models.domain import Product, Task, TaskStatus
from app.seo.activation import SeoFactoryActivation, set_enabled, editorial_preferences


@pytest.mark.asyncio
async def test_preferences_preserve_other_defaults_and_queue(db):
    p = Product(name="Settings", slug="seo-dispatcher-prefs")
    q = Product(name="Other", slug="seo-dispatcher-prefs-other")
    db.add_all([p, q])
    db.commit()
    set_enabled(db, p.id, enabled=True, actor="owner")
    task = Task(product_id=p.id, title="SEO", assigned_agent="seo_factory", status=TaskStatus.QUEUED)
    db.add(task)
    db.commit()
    ctx = Context(db=db, product=p, settings=Settings(_env_file=None), account="owner", studio_role="owner")
    _, card, _ = await service.act(ctx, "change_seo_preferences", {"publications_per_day": "5"})
    assert card is not None
    assert not (await seo_preferences.confirm_change(ctx, card.params, "voice")).ok
    ctx.studio_role = "administrator"
    assert not (await seo_preferences.confirm_change(ctx, card.params, "button")).ok
    ctx.studio_role = "owner"
    assert (await seo_preferences.confirm_change(ctx, card.params, "button")).ok
    row = db.get(SeoFactoryActivation, p.id)
    assert row.enabled and row.publications_per_day == 5 and row.articles_per_day is None
    assert task.status == TaskStatus.QUEUED and db.get(SeoFactoryActivation, q.id) is None
    assert not (await seo_preferences.confirm_change(ctx, card.params, "button")).ok
    _, card, _ = await service.act(ctx, "change_seo_preferences", {"autorun_horizon_days": "30"})
    assert card is not None
    response = await service.handle_message(db, ctx, None, text="Горизонт", client_key="seo-prefs-card",
        mode="chip", chip={"label": "Горизонт", "capability": "change_seo_preferences",
                           "params": {"autorun_horizon_days": "30"}})
    block = next(b for b in response["messages"][-1]["blocks"] if b["type"] == "confirm")
    with pytest.raises(PermissionError):
        await service.confirm(db, ctx, block["confirmation_id"], accept=True, via="voice")
    result = await service.confirm(db, ctx, block["confirmation_id"], accept=True, via="button")
    assert not result["replayed"] and editorial_preferences(db, p.id).autorun_horizon_days == 30
    assert (await service.confirm(db, ctx, block["confirmation_id"], accept=True))["replayed"]
    _, invalid, _ = await service.act(ctx, "change_seo_preferences", {"publications_per_day": "31"})
    assert invalid is None


@pytest.mark.asyncio
async def test_metrics_unknown_not_zero_and_period(db, monkeypatch):
    p = Product(name="Metrics", slug="seo-dispatcher-metrics")
    db.add(p)
    db.commit()
    ctx = Context(db=db, product=p, settings=Settings(_env_file=None), account="owner", studio_role="owner")
    async def fake(session, product_id, *, days):
        assert product_id == p.id and days == 28
        return {"published_url_count": 2,
                "google_search_console": {"status": "connected", "period_days": 28,
                    "clicks": 0, "impressions": 12},
                "yandex_webmaster": {"status": "provider_unavailable", "period_days": 14,
                    "clicks": None, "impressions": None},
                "indexnow_delivery": {"status": "not_applicable", "events_total": None}}
    monkeypatch.setattr(seo_preferences, "company_search_metrics", fake)
    result, _, _ = await service.act(ctx, "show_seo_metrics", {"days": "28"})
    assert result.ok
    rows = result.blocks[0]["rows"]
    assert rows[0][-2:] == ["0", "12"]
    assert rows[1][1] == "14" and rows[1][-2:] == ["Нет данных", "Нет данных"]


@pytest.mark.asyncio
async def test_seo_readonly_chain_never_mutates(db, monkeypatch):
    from app.dispatcher.decision import PlannedStep
    from app.dispatcher.investigation import read_params, run_investigation, NextRead
    from app.dispatcher.blocks import clean_blocks
    p = Product(name="Chain", slug="seo-dispatcher-chain")
    db.add(p)
    db.commit()
    ctx = Context(db=db, product=p, settings=Settings(_env_file=None), account="owner", studio_role="owner")
    steps = [PlannedStep(capability="show_seo_status"), PlannedStep(capability="show_seo_preferences"),
             PlannedStep(capability="show_seo_runs")]
    result = await service.run_readonly_plan(ctx, steps)
    assert result.ok and clean_blocks(result.blocks)
    assert [s["status"] for s in result.blocks[0]["steps"]] == ["no_data", "completed", "no_data"]
    mutation = PlannedStep(capability="change_seo_preferences", params={"publications_per_day": "5"})
    rejected = await service.run_readonly_plan(ctx, [steps[0], mutation])
    assert not rejected.ok and not rejected.blocks
    with pytest.raises(ValueError):
        read_params(mutation)
    with pytest.raises(ValueError):
        read_params(PlannedStep(capability="show_seo_metrics"))
    async def next_read(observations):
        if len(observations) == 1:
            return NextRead(next_step=steps[1])
        return NextRead(conclusion="Настройки прочитаны; SEO выключен.")
    investigation = await run_investigation(ctx, steps[0], act=service.act, next_read=next_read)
    assert investigation.ok
    assert db.get(SeoFactoryActivation, p.id) is None
    assert not list(db.scalars(select(Task).where(Task.product_id == p.id)))
