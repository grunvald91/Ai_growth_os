"""Presentation-only labels for stored video formats and legacy video titles."""
from __future__ import annotations

import re

LABELS = {"whiteboard_marker": "Простое видео", "motion_lite": "Анимационное видео"}
_FORMAT = re.compile(r"^(рисованное|простое|анимационное)\s+видео(?:\s+готово)?(?:\s*:|$)", re.I)
_PREFIX = re.compile(r"^(?:(?:рисованное|простое|анимационное)\s+)?видео(?:\s+готово)?\s*:\s*|^готов\s+mp4\s*:\s*", re.I)
_TECHNICAL = re.compile(r"^(?:WHITEBOARD-(?:JOB|VISUAL-REPAIR):\s*)?[0-9a-f-]{20,}$", re.I)


def video_format(*titles: str | None) -> str | None:
    """The worker stores the selected format in the result and task titles."""
    for title in titles:
        match = _FORMAT.match(str(title or "").strip())
        if match:
            return "motion_lite" if match.group(1).casefold() == "анимационное" else "whiteboard_marker"
    return None


def video_label(format_key: str | None) -> str:
    return LABELS.get(format_key, "Видео")


def video_topic(title: str | None) -> str:
    value = str(title or "").strip()
    while _PREFIX.match(value):
        value = _PREFIX.sub("", value, count=1).strip()
    if not value or _TECHNICAL.fullmatch(value.rstrip(".! ")):
        return "Видео без названия"
    return value
