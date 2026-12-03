"""Recognize narrow, explicit model changes against a pending video confirmation."""
from __future__ import annotations

import re

_IMAGE = r"(?:рисунк\w*|картинк\w*|изображени\w*|иллюстраци\w*)"
_CHATGPT = r"(?:chat\s*gpt|gpt[-\s]*image(?:[-\s]*2\.5(?:[-\s]*sunburst)?)?|чат\s*гпт)"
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
    choices = []
    for model, alias in (
        ("gpt-image-2.5-sunburst", _CHATGPT), ("gemini-3.1-flash-image", _GEMINI)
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
