"""Read public booking catalog through the existing authorized ServGo bridge."""
import asyncio
import hashlib
import json
import re
from datetime import datetime, timezone

from app.schedule.source import linked_business_ids
from app.sso import access

MAX_SERVICES = 50
MAX_RESOURCES = 30
FACT_ID = "booking.live_catalog"


def _string(value, limit):
    return value[:limit] if isinstance(value, str) else None


def _integer(value, minimum=0, maximum=10**9):
    return value if type(value) is int and minimum <= value <= maximum else None


def public_catalog(data):
    """Allowlist public fields; never return clients, bookings, phone or raw response."""
    if not isinstance(data, dict) or not isinstance(data.get("name"), str):
        raise ValueError("BookingBot не подтвердил каталог")
    services, resources = data.get("services"), data.get("resources", [])
    if not isinstance(services, list) or not isinstance(resources, list):
        raise ValueError("Некорректный каталог BookingBot")
    rows = []
    for item in services[:MAX_SERVICES]:
        if not isinstance(item, dict) or not isinstance(item.get("name"), str) or not item["name"].strip():
            raise ValueError("Некорректная услуга BookingBot")
        rows.append({"name": _string(item["name"], 200),
                     "description": _string(item.get("description"), 500),
                     "tariff": _string(item.get("tariff"), 300),
                     "duration_minutes": _integer(item.get("duration_minutes"), 1, 1440),
                     "catalog_price_rub": _integer(item.get("price")),
                     "per_person": item.get("per_person") is True})
    halls = []
    for item in resources[:MAX_RESOURCES]:
        if not isinstance(item, dict) or not isinstance(item.get("name"), str):
            raise ValueError("Некорректный ресурс BookingBot")
        halls.append({"name": _string(item["name"], 200),
                      "capacity": _integer(item.get("capacity"), 1, 100000),
                      "description": _string(item.get("description"), 300)})
    return {"name": _string(data["name"], 200),
            "working_hours": _string(data.get("working_hours"), 100),
            "break_hours": _string(data.get("break_hours"), 100),
            "prepayment_percent": _integer(data.get("prepayment_percent"), 0, 100),
            "services": rows, "resources": halls,
            "complete": len(services) <= MAX_SERVICES and len(resources) <= MAX_RESOURCES,
            "checked_at": datetime.now(timezone.utc).isoformat()}


async def booking_context(db, settings, product_id, login):
    ids = linked_business_ids(db, product_id)
    if not ids:
        return {"status": "not_linked"}, None
    match = re.fullmatch(r"servgo:([1-9][0-9]{0,17})", login or "")
    if len(ids) != 1 or not match:
        return {"status": "unavailable"}, None
    business_id = ids[0]
    # The existing /internal/studio/business checks owner/co_owner live.
    data = await asyncio.to_thread(access.servgo_business, settings, int(match.group(1)), business_id)
    if data is None:
        return {"status": "unavailable"}, None
    try:
        catalog = public_catalog(data)
    except ValueError:
        return {"status": "unavailable"}, None
    if linked_business_ids(db, product_id) != [business_id]:
        return {"status": "unavailable"}, None
    return {"status": "verified", "complete": catalog["complete"],
            "checked_at": catalog["checked_at"]}, {
                "id": FACT_ID, "text": json.dumps(catalog, ensure_ascii=False)}


SLOTS_FACT_ID = "booking.live_slots"


async def slot_context(db, settings, product_id, login, service_id, day, resource_id=None):
    """Explicitly selected service/date; shared checked reader, never reserve."""
    from datetime import date
    from app.dispatcher.booking_options import read_booking_options
    if type(service_id) is not int or service_id <= 0 or (resource_id is not None and
            (type(resource_id) is not int or resource_id <= 0)):
        raise ValueError("Выберите услугу и мастера")
    if not isinstance(day, str) or date.fromisoformat(day).isoformat() != day:
        raise ValueError("Выберите дату")
    options = await read_booking_options(db, settings, product_id, login,
                                         service_id=service_id, day=day, resource_id=resource_id)
    names = {resource.id: resource.name for resource in options.resources}
    rows = [{"resource": names[slot.resource_id],
             "times": sorted(set(slot.times))[:12]}
            for slot in options.slots if slot.times]
    payload = {"service": options.services[0].name, "day": day, "timezone": options.timezone,
               "resources": rows, "reserved": False, "partial": any(len(set(s.times)) > 12 for s in options.slots)}
    return {"id": SLOTS_FACT_ID, "text": json.dumps(payload, ensure_ascii=False, sort_keys=True)}


def catalog_revision(status, fact):
    """Stable digest excludes observation time, includes exact local business link."""
    catalog = json.loads(fact["text"]) if fact else None
    if catalog is not None:
        catalog.pop("checked_at", None)
    return hashlib.sha256(json.dumps({"status": status["status"], "catalog": catalog},
                                     sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def booking_receipt(db, product_id, status, fact, selection, slots):
    return {"business_ids": linked_business_ids(db, product_id),
            "catalog": catalog_revision(status, fact), "selection": selection,
            "slots": hashlib.sha256(slots["text"].encode()).hexdigest() if slots else None}


async def verify_booking_receipt(db, settings, product_id, login, receipt):
    if not isinstance(receipt, dict) or linked_business_ids(db, product_id) != receipt.get("business_ids"):
        raise ValueError("Связь с BookingBot изменилась")
    status, fact = await booking_context(db, settings, product_id, login)
    if catalog_revision(status, fact) != receipt.get("catalog"):
        raise ValueError("Каталог BookingBot изменился")
    selection = receipt.get("selection")
    if selection is not None:
        slots = await slot_context(db, settings, product_id, login, **selection)
        if hashlib.sha256(slots["text"].encode()).hexdigest() != receipt.get("slots"):
            raise ValueError("Свободные окна изменились")
    if linked_business_ids(db, product_id) != receipt.get("business_ids"):
        raise ValueError("Связь с BookingBot изменилась")
