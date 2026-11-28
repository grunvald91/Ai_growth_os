from pathlib import Path

import pytest
from sqlalchemy import select

from app.core.config import Settings
from app.dispatcher import service, organization_search
from app.dispatcher.blocks import clean_blocks
from app.dispatcher.decision import PlannedStep
from app.dispatcher.outcome import Context
from app.dispatcher.registry import OrganizationSearchParams
from app.models.domain import Product, Task, Artifact


@pytest.mark.asyncio
async def test_search_confirmed_once_and_scoped(db, tmp_path, monkeypatch):
    p = Product(name="Company", slug="search-company")
    db.add(p)
    db.commit()
    ctx = Context(db=db, product=p, account="owner", settings=Settings(_env_file=None, products_root=tmp_path))
    calls = []
    monkeypatch.setattr(organization_search.yandex, "capability", lambda: {"enabled": True})
    async def lookup(query, city, **kwargs):
        calls.append((query, city, kwargs))
        return {"organizations": [{"name":"Пример", "address":"Адрес", "categories":["Салон"],
                                   "website":"https://example.org", "email":"SECRET_EMAIL", "phones":["SECRET_PHONE"]}]}
    monkeypatch.setattr(organization_search.yandex, "search", lookup)
    outcome, card, _ = await service.act(ctx, "search_organizations", {"query":"салон", "city":"Сочи"})
    assert card and card.paid and not calls
    answer = await organization_search.confirm_search_organizations(ctx, card.params, "button")
    assert answer.ok and len(calls) == 1
    assert calls[0][2]["quota_path"] == Path(tmp_path) / "_integrations" / "yandex_ppo_usage.sqlite"
    blocks = clean_blocks(answer.blocks)
    assert blocks[0]["rows"][0][0] == "Пример"
    assert "SECRET" not in str(blocks)
    assert all("/mail" not in item["href"] for block in blocks if block["type"] == "links" for item in block["items"])
    assert not (await service.act(ctx, "go_to", {"target": "mail"}))[0].ok
    assert not list(db.scalars(select(Task))) and not list(db.scalars(select(Artifact)))
    ctx.studio_role = "administrator"
    assert not (await organization_search.confirm_search_organizations(ctx, card.params, "button")).ok
    assert len(calls) == 1
    assert (await service.act(ctx, "search_organizations", {"query":"салон"}))[1] is None
    parsed, error = service._preflight_readonly_plan([PlannedStep(capability="search_organizations",
        params={"query":"салон","city":"Сочи"}), PlannedStep(capability="show_work")])
    assert error and not parsed
