"""Read-only semantic booking draft; existing CRM and booking tools remain authoritative."""
import asyncio
from datetime import datetime
from zoneinfo import ZoneInfo

from app.dispatcher.booking_confirm import _scope
from app.dispatcher.booking_options import read_booking_options
from app.dispatcher.booking_contacts import _fetch as fetch_contacts
from app.dispatcher.outcome import Outcome


async def prepare_admin_booking_draft(ctx, params):
    scope = _scope(ctx)
    if ctx.admin_schedule is None or not scope:
        return Outcome("Черновик доступен только администратору в расписании.", ok=False)
    user_id, business_id = scope
    raw = params.model_dump(mode="json", exclude_none=True)
    raw = {k: str(v) for k, v in raw.items() if v != ""}
    # Never present a model-produced name as a verified CRM contact.
    contacts = []
    query = {"contact_key": params.contact_key} if params.contact_key else (
        {"q": params.phone_hint or params.client_name} if params.phone_hint or len(params.client_name) >= 2 else {})
    if query:
        code, result = await asyncio.to_thread(fetch_contacts, ctx.settings, user_id, business_id, query)
        if code != 200 or result is None or result.business_id != business_id:
            return Outcome("Не удалось проверить клиента в CRM. Запись не создана.", ok=False)
        contacts = [r.model_dump(mode="json") for r in result.contacts]
        if params.contact_key and (result.has_more or len(contacts) != 1 or contacts[0]["key"] != params.contact_key):
            return Outcome("Выбранный клиент недоступен. Выберите клиента заново.", ok=False)
        if params.contact_key:
            raw["client_name"] = contacts[0]["name"]
            raw.pop("phone_hint", None)
            if contacts[0]["phone_hint"]:
                raw["phone_hint"] = contacts[0]["phone_hint"][-4:]
    # Read live catalogue once. Resolve unique name matches without inventing IDs.
    try:
        catalogue = await read_booking_options(ctx.db, ctx.settings, ctx.product.id, f"servgo:{user_id}")
    except ValueError:
        return Outcome("Не удалось проверить услуги и мастеров. Запись не создана.", ok=False)
    services = [s.model_dump(mode="json") for s in catalogue.services]
    resources = [r.model_dump(mode="json") for r in catalogue.resources]
    for kind, choices in (("service", services), ("resource", resources)):
        key, qkey = kind + "_id", kind + "_query"
        selected = raw.get(key)
        query_name = raw.get(qkey, "").casefold().strip()
        if selected:
            matches = [v for v in choices if str(v["id"]) == selected]
        elif query_name:
            exact = [v for v in choices if v["name"].casefold() == query_name]
            matches = exact or [v for v in choices if query_name in v["name"].casefold()]
        else:
            matches = []
        raw.pop(key, None)
        if len(matches) == 1:
            raw[key] = str(matches[0]["id"])
            raw[qkey] = matches[0]["name"]
    if params.day and params.day < datetime.now(ZoneInfo("Europe/Moscow")).date():
        raw.pop("day", None)
    missing = [k for k in ("contact_key", "service_id", "resource_id", "day", "time") if not raw.get(k)]
    block = {"type":"admin_booking_draft", "params":raw, "contacts":contacts,
             "services":services, "resources":resources, "missing":missing}
    chips = []
    if not missing:
        chips.append({"label":"Проверить время и подготовить запись","capability":"create_booking",
            "params":{"contact_key":raw["contact_key"],"service_id":raw["service_id"],
                      "resource_id":raw["resource_id"],"day":raw["day"],"time":raw["time"]}})
    return Outcome("Проверьте карточку. Запись ещё не создана.", blocks=[block] + (
        [{"type":"chips","items":chips}] if chips else []))
