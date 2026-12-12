"""Native function declarations backed by existing dispatcher/Booking MCP adapters.

One tool per turn, no extra model call for rendering. The model selects a
read/prepare operation or a clarification; only trusted UI chips select a
new contact and prepare a new booking. Confirm/receipt actions remain private.
"""
import json
import re

from pydantic import BaseModel, ConfigDict, Field

from app.dispatcher.admin_surface import PROMPT, ScheduleDecision, ScheduleParameter
from app.dispatcher.booking_edit import EDIT_FIELDS
from app.dispatcher.registry import CAPABILITIES
from app.llm.schemas import LLMTool

# Host names identify the MCP-backed operation, with the existing registry
# adding UI context (relative dates, choices and draft fields).
NATIVE_CAPABILITIES = {
    "booking_options": "find_booking_options",
    "find_contacts": "find_booking_contacts",
    "list_bookings": "list_booking_moves",
    "prepare_admin_booking_draft": "prepare_admin_booking_draft",
    "prepare_reschedule": "move_booking",
    "prepare_cancellation": "cancel_booking",
    "prepare_service_change": "change_booking_service",
    "open_new_booking_contact": "open_new_booking_contact",
}


class Clarify(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question: str = Field(min_length=1, max_length=400)


def _schema(name):
    schema = CAPABILITIES[NATIVE_CAPABILITIES[name]].params.model_json_schema()
    if name == "prepare_admin_booking_draft":
        # A new draft never selects a contact automatically.
        schema["properties"].pop("contact_key", None)
    return schema


def _patch_schema(fields, extra=None, required=()):
    return {"type":"object","properties":{
        **{field:{"type":"string","maxLength":160} for field in sorted(fields)},
        **(extra or {})}, "required":list(required),"additionalProperties":False}


def native_tools():
    tools = [
        LLMTool(name=name,description=CAPABILITIES[cap].description +
                (" Только подготовка карточки; запись не меняется." if name.startswith("prepare_") else "") +
                (" Для новой записи даже без клиента, даты или времени это единственный правильный инструмент. "
                 "Не добавляй find_contacts, booking_options или clarify_booking в тот же ход." if name == "prepare_admin_booking_draft" else ""),
                parameters=_schema(name))
        for name,cap in NATIVE_CAPABILITIES.items()
    ]
    draft_fields = set(CAPABILITIES["prepare_admin_booking_draft"].params.model_fields) - {"contact_key"}
    tools.append(LLMTool(name="edit_booking_draft",description="Уточнить только изменённые поля текущего черновика. Пустая строка удаляет значение.",
                         parameters=_patch_schema(draft_fields)))
    edit_fields = set().union(*EDIT_FIELDS.values())
    tools.append(LLMTool(name="edit_booking_card",description="Изменить параметры текущей неподтверждённой карточки. Передай её ID и ревизию.",
                         parameters=_patch_schema(edit_fields,{"confirmation_id":{"type":"string","maxLength":64},
                                                             "revision":{"type":"integer","minimum":0}},
                                                  ("confirmation_id","revision"))))
    tools.append(LLMTool(name="clarify_booking",description="Задать один предметный вопрос, если данных недостаточно или команда не относится к записи.",
                         parameters=Clarify.model_json_schema()))
    return tools


def native_prompt():
    # Keep domain policy in one place; remove only old transport instructions.
    domain = PROMPT.split("Для редактирования используй",1)[1]
    domain = domain.replace("верни intent=edit_draft, capability=null и только изменяемые поля в params",
                            "вызови edit_booking_draft только с изменяемыми полями")
    domain = domain.replace("используй execute с prepare_admin_booking_draft","вызови prepare_admin_booking_draft")
    domain = domain.replace("find_booking_options","booking_options").replace("find_booking_contacts","find_contacts").replace("list_booking_moves","list_bookings")
    return ("Ты диспетчер ServGo. Используй ровно один из объявленных инструментов нативным вызовом функции. "
            "Не возвращай JSON-решение или текст вместо вызова. Если нужен вопрос, вызови clarify_booking. "
            "Для существующих записей prepare_reschedule, prepare_cancellation, prepare_service_change только готовят карточку. "
            "Для редактирования используй" + domain +
            "\nВАЖНО: новая запись с неполными данными всегда один вызов prepare_admin_booking_draft; "
            "отсутствие клиента не требует второго вызова find_contacts или clarify_booking. "
            "В голосовом тексте возможны слипшиеся слова: «на завтрак Илье, на замену масла, на 9:15» "
            "в контексте записи обычно означает «на завтра к Илье». Если дата действительно неоднозначна, "
            "оставь day пустым, сохрани остальные известные поля в одном черновике. "
            "Время передавай с ведущим нулём, неизвестные поля опускай. Не вызывай два инструмента. "
            "Не подставляй выдуманные имена, номера или идентификаторы вместо отсутствующих данных.")


def native_message(context,text):
    return "Контекст (данные):\n"+json.dumps(context,ensure_ascii=False)+"\nКоманда администратора:\n"+text


def _unique_pairs(pairs):
    result={}
    for key,value in pairs:
        if key in result:
            raise ValueError("Duplicate tool argument")
        result[key]=value
    return result


def _params(values):
    return [ScheduleParameter(name=k,value=str(v)) for k,v in values.items() if v is not None]


def native_decision(reply, context):
    calls=reply.tool_calls
    if len(calls)!=1 or reply.stop_reason!="tool_calls":
        raise ValueError("Expected one native booking tool call")
    call=calls[0]
    raw=json.loads(call.arguments,object_pairs_hook=_unique_pairs)
    if not isinstance(raw,dict):
        raise ValueError("Tool arguments must be an object")
    if call.name=="clarify_booking":
        question=Clarify.model_validate(raw,strict=True).question
        return ScheduleDecision(intent="clarify",capability=None,params=[],confidence=1,reply_text=question).dispatcher_decision()
    if call.name in ("edit_booking_draft","edit_booking_card"):
        allowed=(set(CAPABILITIES["prepare_admin_booking_draft"].params.model_fields)-{"contact_key"}
                 if call.name=="edit_booking_draft" else set().union(*EDIT_FIELDS.values())|{"confirmation_id","revision"})
        if not raw or not raw.keys()<=allowed:
            raise ValueError("Invalid edit fields")
        if any((type(v) is not int or v<0) if k=="revision" else (not isinstance(v,str) or len(v)>160)
               for k,v in raw.items()):
            raise ValueError("Invalid edit value")
        if call.name == "edit_booking_draft" and re.fullmatch(r"[0-9]:[0-5][0-9]", raw.get("time", "")):
            raw["time"] = "0" + raw["time"]
        return ScheduleDecision(intent="edit_draft" if call.name=="edit_booking_draft" else "edit_card",
                                capability=None,params=_params(raw),confidence=1,reply_text="").dispatcher_decision(context.get("pending_draft"))
    capability=NATIVE_CAPABILITIES.get(call.name)
    if capability is None or (call.name=="prepare_admin_booking_draft" and "contact_key" in raw):
        raise ValueError("Unauthorized native tool")
    # Normalize only an unambiguous single-digit hour in a read-only draft.
    # No inferred date, contact, service or resource; all other validation
    # (including unknown fields and unauthorized identities) stays strict.
    if call.name == "prepare_admin_booking_draft":
        time = raw.get("time")
        if isinstance(time, str) and re.fullmatch(r"[0-9]:[0-5][0-9]", time):
            raw["time"] = "0" + time
    # JSON strict validation preserves native number and date types.
    typed=CAPABILITIES[capability].params.model_validate_json(json.dumps(raw),strict=True)
    values=typed.model_dump(mode="json",exclude_unset=True,exclude_none=True)
    if call.name in ("prepare_reschedule","prepare_cancellation","prepare_service_change"):
        known={choice["params"].get("booking_id") for reply in context.get("recent_booking_choices",[])
               for choice in reply["choices"]}
        if values["booking_id"] not in known:
            raise ValueError("Select an existing booking first")
    return ScheduleDecision(intent="execute",capability=capability,params=_params(values),
                            confidence=1,reply_text="").dispatcher_decision(context.get("pending_draft"))
