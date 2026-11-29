"""BookingBot catalog access tests, using the existing internal transport."""
import json
from uuid import uuid4

import httpx
import pytest

from app.core.config import Settings
from app.models.domain import Product
from app.sso import access
from app.sso.models import StudioBusinessLink
from app.vk_booking_context import booking_context, public_catalog


def test_catalog_allowlist_and_bounds():
    data = {"name":"Salon", "phone":"private-phone", "bookings":["secret"],
            "services":[{"name":"Haircut","price":1200,"duration_minutes":45,
                         "client_id":999,"per_person":True} for _ in range(51)],
            "resources":[{"name":"Hall","capacity":10,"client_phone":"private"}]}
    result = public_catalog(data)
    assert len(result["services"]) == 50 and result["complete"] is False
    assert result["services"][0]["catalog_price_rub"] == 1200
    assert result["services"][0]["per_person"] is True
    assert "private" not in json.dumps(result) and "client_id" not in json.dumps(result)
    assert "bookings" not in result


@pytest.mark.asyncio
async def test_booking_catalog_requires_exact_link_and_central_account(db, tmp_path, monkeypatch):
    settings = Settings(products_root=tmp_path, servgo_internal_key="k"*40,
                        servgo_api_url="https://servgo.test/api")
    product = Product(name="Salon", slug="vk-catalog")
    db.add(product)
    db.commit()
    calls = []
    def handler(req):
        calls.append(req)
        assert req.method == "GET"
        assert req.url.path.endswith("/internal/studio/business")
        assert req.url.params["user_id"] == "7" and req.url.params["business_id"] == "17"
        assert req.headers["X-Studio-Key"] == "k"*40
        return httpx.Response(200,json={"name":"Salon","services":[{"name":"Haircut","price":1200}]})
    monkeypatch.setattr(access, "_transport", httpx.MockTransport(handler))
    status, fact = await booking_context(db, settings, product.id, "servgo:7")
    assert status["status"] == "not_linked" and fact is None
    db.add(StudioBusinessLink(product_id=product.id, servgo_business_id=17))
    db.commit()
    status, fact = await booking_context(db, settings, product.id, "legacy-owner")
    assert status["status"] == "unavailable" and fact is None and not calls
    status, fact = await booking_context(db, settings, product.id, "servgo:7")
    assert status["status"] == "verified" and fact["id"] == "booking.live_catalog"
    assert json.loads(fact["text"])["services"][0]["catalog_price_rub"] == 1200
    db.add(StudioBusinessLink(product_id=product.id, servgo_business_id=18))
    db.commit()
    status, fact = await booking_context(db, settings, product.id, "servgo:7")
    assert status["status"] == "unavailable" and fact is None and len(calls) == 1
