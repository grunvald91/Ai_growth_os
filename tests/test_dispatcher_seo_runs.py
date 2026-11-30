import json
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app.core.config import Settings
from app.dispatcher import service
from app.dispatcher.outcome import Context
from app.models.domain import Product, Task, TaskStatus, Artifact, ToolCall
from app.seo.activation import set_enabled
from app.seo.control import create_seo_run


@pytest.mark.asyncio
async def test_seo_run_list_and_exact_older_run_are_scoped_and_read_only(db):
    p=Product(name="First",slug="seo-runs-first")
    other=Product(name="Other",slug="seo-runs-other")
    db.add_all([p,other])
    db.commit()
    for product in (p,other):
        set_enabled(db,product.id,enabled=True,actor="owner")
    first=create_seo_run(db,product_id=p.id)
    first.status=TaskStatus.FAILED
    first.created_at=datetime.now(timezone.utc)-timedelta(days=60)
    db.add(Artifact(product_id=p.id,task_id=first.id,kind="seo_factory_report",
        title="Failure",content=json.dumps({"error":"private upstream failure"})))
    db.commit()
    second=create_seo_run(db,product_id=p.id)
    foreign=create_seo_run(db,product_id=other.id)
    db.commit()
    ctx=Context(db=db,product=p,settings=Settings(_env_file=None),account="owner")
    listed,card,_=await service.act(ctx,"show_seo_runs",{"status":"failed"})
    assert listed.ok and card is None
    assert [i["params"]["task_id"] for i in listed.blocks[1]["items"]]==[str(first.id)]
    selected,card,_=await service.act(ctx,"show_seo_run",{"task_id":str(first.id)})
    assert selected.ok and card is None
    assert ["Ошибка запуска","Сохранена в отчёте"] in selected.blocks[0]["rows"]
    assert "private upstream failure" not in str(selected.blocks)
    assert ["Статей поставлено","Нет данных"] in selected.blocks[0]["rows"]
    refused,_,_=await service.act(ctx,"show_seo_run",{"task_id":str(foreign.id)})
    assert refused.no_data and not refused.blocks
    invalid,_,_=await service.act(ctx,"show_seo_runs",{"product_id":str(other.id)})
    assert not invalid.ok
    assert not list(db.scalars(select(ToolCall)))
    assert len(list(db.scalars(select(Task))))==3
    db.refresh(first)
    db.refresh(second)
    assert first.status==TaskStatus.FAILED and second.status==TaskStatus.QUEUED
