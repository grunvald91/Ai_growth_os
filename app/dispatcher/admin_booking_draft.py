"""Read-only semantic booking draft; existing CRM and booking tools remain authoritative."""
import asyncio
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from app.dispatcher.booking_confirm import _scope
from app.dispatcher.booking_options import read_booking_options
from app.dispatcher.booking_contacts import _fetch as fetch_contacts
from app.dispatcher.outcome import Outcome


async def voice_catalogue(ctx):
    scope = _scope(ctx)
    if not scope or ctx.admin_schedule is None:
        return None
    user_id, business_id = scope
    try:
        catalogue = await read_booking_options(
            ctx.db, ctx.settings, ctx.product.id, f"servgo:{user_id}",
            admin_business_id=ctx.admin_business_id)
    except ValueError:
        return None
    return catalogue if catalogue.business_id == business_id else None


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
        if (code != 200 or result is None or result.business_id != business_id
                or result.page != 1 or len({row.key for row in result.contacts}) != len(result.contacts)):
            return Outcome("Не удалось проверить клиента в CRM. Запись не создана.", ok=False)
        contacts = [r.model_dump(mode="json") for r in result.contacts]
        if params.contact_key and (result.has_more or len(contacts) != 1 or contacts[0]["key"] != params.contact_key):
            return Outcome("Выбранный клиент недоступен. Выберите клиента заново.", ok=False)
        if params.contact_key:
            raw["client_name"] = contacts[0]["name"]
            raw.pop("phone_hint", None)
            if contacts[0]["phone_hint"]:
                raw["phone_hint"] = contacts[0]["phone_hint"][-4:]
    # Only the trusted scheduling surface supplies the private context binding.
    binding = {"admin_business_id":ctx.admin_business_id} if ctx.admin_business_id is not None else {}
    # Read live catalogue once. Resolve unique name matches without inventing IDs.
    try:
        catalogue = ctx.voice_catalogue
        if catalogue is None:
            catalogue = await read_booking_options(ctx.db, ctx.settings, ctx.product.id, f"servgo:{user_id}", **binding)
        if catalogue.business_id != business_id:
            raise ValueError("Invalid catalogue scope")
    except ValueError:
        return Outcome("Не удалось проверить услуги и мастеров. Запись не создана.", ok=False)
    services = [s.model_dump(mode="json") for s in catalogue.services]
    resources = [r.model_dump(mode="json") for r in catalogue.resources]
    for kind, choices in (("service", services), ("resource", resources)):
        key, qkey = kind + "_id", kind + "_query"
        selected = raw.get(key)
        query_name = raw.get(qkey, "").casefold().strip()
        if query_name:
            exact = [v for v in choices if v["name"].casefold() == query_name]
            named = exact or [v for v in choices if query_name in v["name"].casefold()]
            # A voice correction may include the old ID and a new name. Never
            # silently retain a conflicting selection. Exact/unique live name wins.
            if len(named) == 1:
                matches = named
            else:
                # Only explicit picker choices may disambiguate a shared name.
                matches = [] if ctx.voice_input else [v for v in named if str(v["id"]) == selected]
        elif selected:
            matches = [v for v in choices if str(v["id"]) == selected]
        else:
            matches = []
        raw.pop(key, None)
        if len(matches) == 1:
            raw[key] = str(matches[0]["id"])
            raw[qkey] = matches[0]["name"]
    today = datetime.now(ZoneInfo("Europe/Moscow")).date()
    if params.day and not today <= params.day <= today + timedelta(days=90):
        raw.pop("day", None)
    missing = [k for k in ("contact_key", "service_id", "resource_id", "day", "time") if not raw.get(k)]
    availability = "incomplete"
    suggested_times = []
    slot_fields = ("service_id", "resource_id", "day")
    ready = all(raw.get(key) for key in slot_fields)
    check_period = ctx.voice_hints.get("check_period") and raw.get("time") == ctx.voice_hints.get("time")
    if ready:
        try:
            live = await read_booking_options(ctx.db, ctx.settings, ctx.product.id, f"servgo:{user_id}",
                service_id=int(raw["service_id"]), resource_id=int(raw["resource_id"]), day=raw["day"], **binding)
            # BookingBot orders preferred calendar-grid suggestions first, then
            # every other permitted manual start. Keep that order when the
            # administrator did not specify a time.
            times = list(dict.fromkeys(slot_time for row in live.slots
                         if row.resource_id == int(raw["resource_id"]) for slot_time in row.times))
            requested = raw.get("time")
            if check_period and requested:
                other = f"{int(requested[:2]) + 12:02d}" + requested[2:]
                if requested not in times or other in times:
                    requested = None
                    raw.pop("time", None)
            def minutes(value):
                hour, minute = map(int, value.split(":"))
                return hour * 60 + minute
            suggested_times = (sorted(times, key=lambda value: (abs(minutes(value) - minutes(requested)), value))[:6]
                               if requested else times[:6])
            availability = ("available" if requested in times else "unavailable" if requested
                            else "choose_time" if times else "unavailable")
        except ValueError:
            availability = "unknown"
    if check_period and (not ready or availability == "unknown"):
        raw.pop("time", None)
    if not raw.get("time") and "time" not in missing:
        missing.append("time")
    block = {"type":"admin_booking_draft", "params":raw, "contacts":contacts,
             "services":services, "resources":resources, "missing":missing,
             "availability":availability, "suggested_times":suggested_times}
    chips = []
    if not missing and availability == "available":
        chips.append({"label":"Проверить время и подготовить запись","capability":"create_booking",
            "params":{"contact_key":raw["contact_key"],"service_id":raw["service_id"],
                      "resource_id":raw["resource_id"],"day":raw["day"],"time":raw["time"]}})
    message = {"unknown":"Не удалось проверить время. Повторите проверку.",
               "unavailable":"Выбранное время недоступно. Выберите другое.",
               "choose_time":"Выберите свободное время."}.get(availability, "Проверьте карточку.")
    if missing == ["contact_key"]:
        message = "Кого записать?" if availability == "available" else message + " Кого записать?"
    return Outcome(message + " Запись ещё не создана.", blocks=[block] + (
        [{"type":"chips","items":chips}] if chips else []))
