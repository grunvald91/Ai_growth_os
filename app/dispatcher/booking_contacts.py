"""Limited CRM choices for booking; no contact mutations or booking writes."""
import asyncio

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.dispatcher.outcome import Context, Outcome
from app.sso import access


class ContactChoice(BaseModel):
    model_config = ConfigDict(extra="ignore", strict=True)
    key: str = Field(pattern=r"^[um]:[1-9][0-9]{0,17}$")
    name: str = Field(min_length=1,max_length=160)
    phone_hint: str | None = Field(default=None,pattern=r"^•••• [0-9]{4}$")
    has_phone: bool
    stage: str


class ContactPage(BaseModel):
    model_config = ConfigDict(extra="ignore",strict=True)
    business_id: int
    page: int
    has_more: bool
    contacts: list[ContactChoice] = Field(max_length=10)


def _fetch(settings,user_id,business_id,params):
    if settings.servgo_booking_read_transport == "mcp":
        from app.dispatcher.booking_mcp_client import read_tool_sync
        code, data = read_tool_sync(settings, user_id, business_id, "find_contacts", params)
        try:
            return code, ContactPage.model_validate(data) if code == 200 else None
        except ValidationError:
            return 503, None
    key=settings.servgo_internal_key or ""
    if len(key)<32:
        return None,None
    try:
        with access.http_client(15.0) as client:
            response=client.get(settings.servgo_api_url.rstrip("/")+"/internal/studio/booking-contacts",
                params={**params,"user_id":user_id,"business_id":business_id},
                headers={"X-Studio-Key":key})
        return response.status_code,ContactPage.model_validate(response.json()) if response.status_code==200 else None
    except (httpx.HTTPError,ValueError,ValidationError):
        return None,None


async def find_booking_contacts(ctx: Context,params):
    from app.dispatcher.booking_confirm import _scope
    scope=_scope(ctx)
    if not scope:
        return Outcome("Для выбора клиента нужен вход через ServGo и одна связанная организация.",ok=False)
    ids=[scope[1]]
    query=params.model_dump(mode="json",exclude_none=True)
    code,data=await asyncio.to_thread(_fetch,ctx.settings,scope[0],scope[1],query)
    if code==403:
        return Outcome("ServGo не подтвердил право просмотра контактов этой организации.",ok=False)
    if code==404:
        return Outcome("Контакт в этой организации не найден. Повторите поиск.",ok=False)
    if code!=200 or data is None:
        return Outcome("Не удалось прочитать CRM. Запись не создана.",ok=False)
    if (data.business_id!=ids[0] or data.page!=params.page
            or len({r.key for r in data.contacts})!=len(data.contacts)
            or (params.contact_key and (data.has_more or [r.key for r in data.contacts]!=[params.contact_key]))):
        return Outcome("Не удалось проверить принадлежность контактов выбранной организации.",ok=False)
    if not data.contacts:
        return Outcome("В CRM этой организации подходящий клиент не найден. "
                       "Проверьте имя или номер либо добавьте новый контакт в приватной форме.",
                       blocks=[{"type":"chips","items":[{"label":"Новый клиент","capability":"open_new_booking_contact","params":{}}]}],no_data=True)
    if params.contact_key:
        row=data.contacts[0]
        # Exact contact reference only. No full contact details in the conversation.
        return Outcome("Выбран клиент: "+row.name+
            (" · "+row.phone_hint if row.phone_hint else " · телефон не отображается")+
            ". Запись ещё не создана. Для продолжения потребуется подтверждение записи.",
            blocks=[{"type":"table","columns":["Клиент","Телефон","Ключ CRM"],
                      "rows":[[row.name,row.phone_hint or "—",row.key]]},
                    *([{"type":"chips","items":[{"label":"Подобрать услугу и время",
                        "capability":"find_booking_options","params":{"contact_key":row.key}}]}]
                      if row.key.startswith(("u:","m:")) else [])])
    rows=[[r.name,r.phone_hint or "—","Да" if r.has_phone else "Нет"] for r in data.contacts]
    chips=[{"label":("Выбрать: "+r.name+(" · "+r.phone_hint if r.phone_hint else ""))[:80],
            "capability":"find_booking_contacts","params":{"contact_key":r.key}} for r in data.contacts]
    note=" Найдено больше вариантов: уточните имя или последние цифры телефона." if data.has_more else ""
    return Outcome("Выберите клиента из CRM. Запись не создаётся."+note,
                   blocks=[{"type":"table","columns":["Клиент","Телефон","Телефон указан"],"rows":rows},
                           {"type":"chips","items":chips}])


async def open_new_booking_contact(ctx: Context,params):
    from app.dispatcher.booking_confirm import _scope
    if not _scope(ctx):
        return Outcome("Для нового клиента нужен доступ администратора ServGo.",ok=False)
    return Outcome("Введите имя и телефон в приватной форме. Сохранение создаёт контакт в CRM, не запись.",
                   blocks=[{"type":"new_booking_contact"}])
