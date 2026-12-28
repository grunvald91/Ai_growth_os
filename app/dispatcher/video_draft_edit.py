"""Recognize narrow, explicit model changes against a pending video confirmation."""
from __future__ import annotations

import re

_IMAGE = r"(?:рисунк\w*|картинк\w*|изображени\w*|иллюстраци\w*)"
_GPT_PREFIX = r"(?:chat\s*gpt|gpt[-\s]*image|чат\s*гпт)"
_GPT_26_FLARE = rf"{_GPT_PREFIX}[-\s]*2\.6[-\s]*flare"
_GPT_26_SUNBURST = rf"{_GPT_PREFIX}[-\s]*2\.6[-\s]*sunburst"
_GPT_26 = rf"{_GPT_PREFIX}[-\s]*2\.6(?![-\s]*(?:flare|sunburst)|\.\d)"
_CHATGPT = rf"{_GPT_PREFIX}(?:[-\s]*2\.5(?:[-\s]*sunburst)?)?(?![-\s]*2\.)"
_GEMINI = r"(?:gemini(?:[-\s]*3\.1[-\s]*flash[-\s]*image)?|джемини)"
_CHANGE = r"(?:пусть|замени\w*|поменяй\w*|выбери\w*|используй\w*|поставь\w*|возьми\w*|генерируй\w*|делай\w*|делает|рисуй\w*)"


def image_model_edit(text: str) -> str | None:
    words = text.strip().casefold().replace("ё", "е")
    if len(words) > 250 or "?" in words or not re.search(rf"\b{_IMAGE}\b", words):
        return None
    if re.search(r"\b(?:для\s+(?:другого|нового)|(?:видео|ролик\w*)\s+(?:про|на\s+тему)|"
                 r"(?:создай|сделай|подготовь|сгенерируй)\s+(?:новое\s+)?(?:видео|ролик\w*))\b", words):
        return None
    if not re.search(rf"\b{_CHANGE}\b", words) or re.search(
            r"\b(?:а\s+если|либо|или|сравни\w*|расскажи\w*|покажи\w*|голос\w*|озвуч\w*|"
            r"сценари\w*|полминут\w*|секунд\w*|минут\w*|опублику\w*|запусти\w*|"
            r"не\s+(?:надо|нужно|пусть|выбирай|меняй|используй|делай|делает))\b", words):
        return None
    # The shortcut may handle only a single-field request. Leave the entire
    # utterance to edit_card whenever there are words outside this narrow grammar.
    remainder = re.sub(rf"\b(?:{_GPT_26_FLARE}|{_GPT_26_SUNBURST}|{_GPT_26}|{_CHATGPT}|{_GEMINI}|{_IMAGE}|{_CHANGE}|"
                       r"нет|не|вместо|для|модель|моделью|на|через|пожалуйста|лучше)\b",
                       "", words)
    if re.search(r"\w", remainder):
        return None
    choices = []
    for model, alias in (
        ("gpt-image-2.6-flare", _GPT_26_FLARE), ("gpt-image-2.6-sunburst", _GPT_26_SUNBURST),
        ("gpt-image-2.6", _GPT_26), ("gpt-image-2.5-sunburst", _CHATGPT), ("gemini-3.1-flash-image", _GEMINI)
    ):
        for match in re.finditer(rf"\b{alias}\b", words):
            if not re.search(r"\b(?:не|без|вместо)\s+(?:через\s+)?$", words[:match.start()]):
                choices.append(model)
                break
    if len(choices) != 1:
        return None
    return choices[0]


def focused_pending_video(history):
    """Use a directly preceding video card, otherwise require an unambiguous draft."""
    candidates = []
    nearest = None
    for message in reversed(history):
        if message.role not in {"user", "assistant"} or message.capability == "task_result":
            continue
        if nearest is None:
            nearest = message
        if (message.role == "assistant" and message.confirmation_state == "pending"
                and (message.params or {}).get("_capability", message.capability) == "whiteboard_video"
                and any(b.get("type") == "confirm" and b.get("state") == "pending"
                        and b.get("confirmation_id") == message.confirmation_id for b in message.blocks or [])):
            if message is nearest:
                return message
            candidates.append(message)
    if (nearest is not None and nearest.role == "assistant"
            and any(b.get("type") == "tool_form" or (b.get("type") == "confirm" and b.get("state") == "pending")
                    for b in nearest.blocks or [])):
        return None
    return candidates[0] if len(candidates) == 1 else None


def video_card(message):
    if (message.role != "assistant" or message.confirmation_state != "pending"
            or (message.params or {}).get("_capability", message.capability) != "whiteboard_video"):
        return None
    return next((b for b in message.blocks or [] if b.get("type") == "confirm"
                 and b.get("state") == "pending" and b.get("confirmation_id") == message.confirmation_id), None)


def pending_video_cards(ctx, history):
    """Use the verified task and approved-request digest, not a parsed card caption."""
    import secrets
    from uuid import UUID

    from app.content.whiteboard.jobs import digest, owner_task, records
    from app.content.whiteboard.runtime import ReadinessError
    from app.dispatcher.forms import VIDEO_EDIT_FIELDS
    from app.models.domain import TaskStatus

    result = []
    for message in reversed(history):
        block = video_card(message)
        if block is None:
            continue
        try:
            task = owner_task(ctx.db, ctx.product.id, UUID(message.params["task_id"]))
            source, _, approval, payload = records(ctx.db, task)
            if (task.status != TaskStatus.WAITING_APPROVAL or approval.status != "pending"
                    or payload.visual_repair_from is not None or payload.image_provider != "claudehub"
                    or not secrets.compare_digest(message.params["request_digest"], digest(source.content))):
                continue
        except (ReadinessError, KeyError, TypeError, LookupError, ValueError):
            continue
        result.append({
            "confirmation_id": message.confirmation_id, "revision": block.get("revision", 0),
            "message_id": str(message.id), "editable_fields": sorted(VIDEO_EDIT_FIELDS),
            "topic": payload.request.topic, "length": str(payload.request.duration_seconds),
            "call_to_action": payload.request.call_to_action, "cta_position": payload.request.cta_position,
            "image_model": payload.models.image,
            "speech_model": payload.models.speech, "voice": payload.request.voice,
            "visual_review": payload.visual_review, "science_mode": payload.request.science_mode,
            "max_api_calls": payload.max_api_calls,
        })
        if len(result) == 4:
            break
    return result


class VideoDraftPatchError(ValueError):
    """Safe, owner-facing reason a draft was not modified."""


def parse_video_patch(raw):
    from app.dispatcher.forms import VIDEO_EDIT_FIELDS
    from app.dispatcher.registry import VideoSettings

    if not raw or not raw.keys() <= VIDEO_EDIT_FIELDS:
        raise VideoDraftPatchError("Эти поля нельзя менять в карточке видео. Черновик не изменён.")
    values = dict(raw)
    if "topic" in values:
        values["topic"] = " ".join(values["topic"].split())
        if not 8 <= len(values["topic"]) <= 400:
            raise VideoDraftPatchError("Уточните тему видео. Черновик не изменён.")
    if values.get("call_to_action") == "":
        values["call_to_action"] = None
    if "visual_review" in values and values["visual_review"] not in (True, False, "true", "false"):
        raise VideoDraftPatchError("Уточните, включить или выключить проверку рисунков.")
    if values.get("science_mode") == "auto":
        raise VideoDraftPatchError("Уточните, включить или выключить научную проверку.")
    topic = values.pop("topic", None)
    validated = VideoSettings.model_validate(values).model_dump(exclude_unset=True)
    return {**validated, **({"topic": topic} if topic is not None else {})}


def revised_video(payload, settings, patch, *, owner_workspace=False):
    from app.content.whiteboard.contracts import WhiteboardRequest, SCENES_FOR_SECONDS, parse_video_duration
    from app.content.whiteboard.jobs import JobRequest, required_calls, owner_science_repair_fits
    from app.content.whiteboard.runtime import generation_profile
    from app.privacy import PrivacyGateway

    request = payload.request.model_dump()
    models = payload.models
    for field in ("topic", "call_to_action", "cta_position", "science_mode"):
        if field in patch:
            request[field] = patch[field] or ""
    if "length" in patch:
        seconds = parse_video_duration(patch["length"])
        request.update(duration_seconds=seconds, scenes=SCENES_FOR_SECONDS[seconds])
    if "image_model" in patch:
        models = models.model_copy(update={"image": patch["image_model"]})
    if "profile" in patch:
        try:
            selected, voice = generation_profile(settings, patch["profile"], models.image)
        except ValueError:
            raise VideoDraftPatchError("Выбранная озвучка не настроена. Черновик не изменён.") from None
        models = models.model_copy(update={"speech": selected.speech})
        request["voice"] = voice
    request = WhiteboardRequest.model_validate(request)
    privacy = PrivacyGateway()
    if any(privacy.sanitize_text(text) != text for text in (request.topic, request.call_to_action)):
        raise VideoDraftPatchError("В теме или призыве обнаружены чувствительные данные. Черновик не изменён.")
    visual = patch.get("visual_review", payload.visual_review)
    needed = required_calls(request, visual_review=visual)
    # Advisory quality must never block an otherwise affordable owner edit.
    if needed > payload.max_api_calls and request.quality_policy_version:
        without_quality = request.model_copy(update={'quality_policy_version': 0})
        if required_calls(without_quality, visual_review=visual) <= payload.max_api_calls:
            request = without_quality
            needed = required_calls(request, visual_review=visual)
    if needed > payload.max_api_calls:
        raise VideoDraftPatchError(
            f"Для этих настроек нужно не меньше {needed} вызовов, а в черновике лимит {payload.max_api_calls}. "
            "Откройте настройки видео, если хотите увеличить лимит. Черновик не изменён."
        )
    science_repair = owner_science_repair_fits(request, visual_review=visual,
        owner_workspace=owner_workspace or payload.science_repair, explicit_limit=payload.max_api_calls)
    from app.content.whiteboard import recovery_policy as recovery
    reserves=(recovery.speech_options(settings,models.speech)[:2] if recovery.active(payload) and 'profile' in patch else payload.speech_reserves)
    return JobRequest.model_validate({**payload.model_dump(), 'speech_reserves':reserves, "request": request,
                                     "models": models, "visual_review": visual, "science_repair": science_repair})


def video_change_rows(before, after):
    from app.dispatcher.forms import OPTION_LABELS

    def labels(state):
        request, models = state["request"], state["models"]
        mode = request.get("science_mode", "general")
        return {
            "Тема": request["topic"],
            "Длительность": OPTION_LABELS[str(request["duration_seconds"])],
            "Озвучка": f"{models['speech']} · {request['voice']}",
            "Рисунки": OPTION_LABELS.get(models["image"], models["image"]),
            "Призыв": ("Выключен" if request.get("cta_position") == "off" else
                       {"start": "В начале", "middle": "В середине", "end": "В конце"}[request.get("cta_position", "end")]
                       + ": " + (request.get("call_to_action") or "Обычный призыв")),
            "Проверка рисунков": "Да" if state["visual_review_enabled"] else "Нет",
            "Проверка логики": "Да" if request.get("quality_policy_version") else "Нет",
            "Научная проверка": "Да" if mode == "scientific" else "Нет",
            "Исправление фактов": "Да" if state.get("science_repair_enabled") else "Нет",
        }

    old, new = labels(before), labels(after)
    return [{"label": label, "before": old[label], "after": value}
            for label, value in new.items() if old[label] != value]
