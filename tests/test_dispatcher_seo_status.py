from datetime import datetime, timezone

import pytest
from sqlalchemy import select

from app.core.config import Settings
from app.dispatcher import service
from app.dispatcher.decision import PlannedStep
from app.dispatcher.investigation import read_params
from app.dispatcher.outcome import Context
from app.dispatcher.specialist_evidence import preflight
from app.models.domain import Product, Task, Artifact, ToolCall
from app.seo.activation import SeoFactoryActivation


@pytest.mark.asyncio
async def test_seo_status_reads_only_selected_company(db, monkeypatch):
    from app.dispatcher import seo_status
    p = Product(name="Selected", slug="selected-seo")
    foreign = Product(name="Foreign", slug="foreign-seo")
    db.add_all([p, foreign])
    db.flush()
    db.add(SeoFactoryActivation(product_id=foreign.id, enabled=True,
        changed_at=datetime.now(timezone.utc), changed_by="owner"))
    db.commit()
    settings = Settings(_env_file=None, seo_autorun_enabled=True, seo_watchdog_enabled=True,
                        seo_reserve_enabled=True)
    ctx = Context(db=db, product=p, settings=settings, account="owner")
    calls = []
    def observe(db, product, activation, settings, now):
        calls.append(product.id)
        assert activation.product_id == p.id == product.id
        return {"generation_failed": 2, "reserve_shortage": 7}
    monkeypatch.setattr(seo_status, "observe", observe)
    off, confirmation, _ = await service.act(ctx, "show_seo_status", {})
    assert off.no_data and confirmation is None and not calls
    db.add(SeoFactoryActivation(product_id=p.id, enabled=True,
        changed_at=datetime.now(timezone.utc), changed_by="owner"))
    db.commit()
    actual, confirmation, _ = await service.act(ctx, "show_seo_status", {})
    assert actual.ok and confirmation is None and calls == [p.id]
    assert ["Сохраняются ошибки генерации", "2"] in actual.specialist_facts["rows"]
    assert actual.specialist_facts["rows"] == actual.blocks[0]["rows"]
    assert not list(db.scalars(select(Task))) and not list(db.scalars(select(Artifact)))
    assert not list(db.scalars(select(ToolCall)))
    assert not (await service.act(ctx, "show_seo_status", {"product_id": str(foreign.id)}))[0].ok


def test_seo_diagnostics_allowed_in_read_paths_not_generation():
    step = PlannedStep(capability="show_seo_status")
    assert read_params(step).model_dump() == {}
    assert preflight([step]) == [("show_seo_status", {})]
    parsed, error = service._preflight_readonly_plan([step, PlannedStep(capability="show_work")])
    assert not error and len(parsed) == 2
    with pytest.raises(ValueError):
        read_params(PlannedStep(capability="seo_factory"))
