"""Validated, company-scoped edits for a still-pending content creation confirmation.

Edits only change the pending request. They do not queue jobs or publish material.
"""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.dispatcher.registry import CreativeParams, PackageParams, PostParams, POST_CHANNELS, VideoSettings
from app.content.creative import CREATIVE_PLATFORMS

FORMATS = ("post", "story", "short_video", "static_image", "package")
FORMAT_NAMES = {
    "post": "Пост", "story": "Stories", "short_video": "Видеосценарий",
    "static_image": "Изображение", "package": "Полный пакет",
}
DEFAULT_PLATFORMS = {
    "post": "telegram", "story": "telegram", "short_video": "youtube_shorts",
    "static_image": "telegram", "package": None,
}
CHANNELS = {
    "post": POST_CHANNELS,
    "story": ("telegram", "vk", "instagram_reels"),
    "short_video": ("youtube_shorts", "instagram_reels", "vk_clips"),
    "static_image": ("telegram", "vk", "dzen", "vc_ru", "tenchat", "instagram_reels"),
    "package": (),
}
EDITABLE_CAPABILITIES = frozenset(("create_post", "create_creative", "create_package"))


class EditCreation(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    confirmation_id: str = Field(min_length=1, max_length=64)
    revision: int = Field(ge=0)
    format: Literal["post", "story", "short_video", "static_image", "package"]
    topic: str = Field(min_length=3, max_length=300)
    frame_count: int | None = Field(default=None, ge=3, le=10)
    platform: str | None = Field(default=None, max_length=40)
    audience: str | None = Field(default=None, max_length=300)
    editorial_brief: str | None = Field(default=None, max_length=3500)
    image_model: Literal["none", "auto", "gemini", "openai"] | None = None
    aspect_ratio: Literal["9:16", "4:5", "1:1", "16:9"] | None = None

    @model_validator(mode="after")
    def valid_combination(self):
        if self.format != "story" and self.frame_count is not None:
            raise ValueError("Количество экранов можно указывать только для Stories")
        if self.format == "package" and self.platform is not None:
            raise ValueError("У полного пакета площадка не задаётся")
        if self.platform is not None and self.platform not in CHANNELS[self.format]:
            raise ValueError("Эта площадка не подходит для выбранного формата")
        if self.image_model not in (None, "none") and self.format not in {"story", "static_image", "post"}:
            raise ValueError("Model selection only applies to images")
        if self.aspect_ratio is not None and self.format not in {"story", "static_image", "post"}:
            raise ValueError("Aspect ratio only applies to images")
        if self.format == "post":
            if self.image_model not in (None, "none") and self.platform != "vk":
                raise ValueError("Пост с иллюстрацией пока доступен только ВКонтакте")
            if self.aspect_ratio not in (None, "4:5", "1:1"):
                raise ValueError("Пост ВКонтакте: только 4:5 или 1:1")
        if self.format == "story" and self.aspect_ratio not in (None, "9:16"):
            raise ValueError("Stories must be vertical 9:16")
        return self


class CreateHints(BaseModel):
    """Explicit Create-page selection; only an owner launch action can start video."""
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    format: Literal["post", "story", "short_video", "static_image", "whiteboard", "motion_lite", "package"] | None = None
    # The Create page explicitly asks for a topic. Sending that topic separately
    # prevents the LLM classifier from rejecting an already selected capability.
    topic: str | None = Field(default=None, min_length=3, max_length=300)
    platform: str | None = Field(default=None, max_length=40)
    frame_count: int | None = Field(default=None, ge=3, le=10)
    audience: str | None = Field(default=None, max_length=300)
    editorial_brief: str | None = Field(default=None, max_length=3500)
    image_model: Literal["none", "auto", "gemini", "openai"] | None = None
    aspect_ratio: Literal["9:16", "4:5", "1:1", "16:9"] | None = None
    video: VideoSettings | None = None
    direct_video_launch: bool = False

    @model_validator(mode="after")
    def valid_combination(self):
        if self.direct_video_launch and (self.format not in ("whiteboard", "motion_lite")
                                         or self.topic is None or self.video is None):
            raise ValueError("Прямой запуск требует тему, формат и параметры видео")
        if self.video is not None and self.format not in ("whiteboard", "motion_lite"):
            raise ValueError("Video settings require simple video format")
        if self.format in ("whiteboard", "motion_lite") and self.topic and len(self.topic) < 8:
            raise ValueError("Для простого видео уточните тему: минимум 8 символов")
        if self.format is None:
            if self.topic or self.platform or self.frame_count is not None or self.aspect_ratio is not None:
                raise ValueError("Тема, площадка, пропорции и количество требуют выбранного формата")
        elif self.format != "story" and self.frame_count is not None:
            raise ValueError("Количество экранов можно задавать только для Stories")
        if self.format in ("package", "whiteboard", "motion_lite") and self.platform:
            raise ValueError("Для пакета и простого видео площадка здесь не выбирается")
        if self.platform and self.platform not in CHANNELS[self.format]:
            raise ValueError("Несовместимая площадка и формат")
        if self.image_model not in (None, "none") and self.format not in {"story", "static_image", "post", None}:
            raise ValueError("Model selection only applies to images")
        if self.aspect_ratio is not None and self.format not in {"story", "static_image", "post", None}:
            raise ValueError("Aspect ratio only applies to images")
        if self.format == "post":
            if self.image_model not in (None, "none") and self.platform != "vk":
                raise ValueError("Картинка пока доступна только для постов ВКонтакте")
            if self.aspect_ratio not in (None, "4:5", "1:1"):
                raise ValueError("Для поста выберите 4:5 или 1:1")
        if self.format in ("whiteboard", "motion_lite") and (self.frame_count is not None
                                            or self.image_model not in (None, "none")
                                            or self.aspect_ratio is not None):
            raise ValueError("Настройки изображений и Stories не применяются к простому видео")
        if self.format == "story" and self.aspect_ratio not in (None, "9:16"):
            raise ValueError("Stories must be vertical 9:16")
        return self


def draft_view(capability_id: str | None, params: dict) -> dict | None:
    """Fields the browser can edit. Stored server-side params remain authoritative."""
    if capability_id not in EDITABLE_CAPABILITIES:
        return None
    if capability_id == "create_post":
        fmt = "post"
        platform = params.get("channel", "telegram")
    elif capability_id == "create_package":
        fmt, platform = "package", None
    else:
        fmt = params.get("format")
        platform = params.get("platform") or DEFAULT_PLATFORMS.get(fmt)
    if fmt not in FORMATS:
        return None
    return {
        "format": fmt, "topic": params.get("topic", ""),
        "frame_count": params.get("frame_count") if fmt == "story" else None,
        "platform": platform, "formats": list(FORMATS),
        "audience": params.get("audience") or "",
        "editorial_brief": params.get("editorial_brief") or "",
        "image_model": (params.get("image_model") or
                        ("auto" if fmt in {"story", "static_image"} else "none")),
        # None means "according to platform"; preserve it as an automatic choice
        # rather than freezing the previously displayed default on later edits.
        "aspect_ratio": ("9:16" if fmt == "story" else
                         params.get("image_ratio") if fmt == "post" else
                         params.get("aspect_ratio")),
    }


def target_for_edit(edit: EditCreation, existing: dict | None = None):
    """Produce a validated executor request, keeping context the user did not edit."""
    existing = existing or {}
    audience = edit.audience if edit.audience is not None else existing.get("audience")
    editorial_brief = (edit.editorial_brief if edit.editorial_brief is not None
                       else existing.get("editorial_brief"))
    audience = audience or None
    editorial_brief = editorial_brief or None
    if edit.format == "post":
        return "create_post", PostParams(topic=edit.topic,
            channel=edit.platform or "telegram", audience=audience,
            editorial_brief=editorial_brief, image_model=edit.image_model or "none",
            image_ratio=edit.aspect_ratio or "4:5")
    if edit.format == "package":
        return "create_package", PackageParams(
            topic=edit.topic, audience=audience, editorial_brief=editorial_brief)
    return "create_creative", CreativeParams(
        topic=edit.topic, format=edit.format,
        platform=edit.platform or DEFAULT_PLATFORMS[edit.format],
        frame_count=edit.frame_count if edit.format == "story" else None,
        audience=audience, editorial_brief=editorial_brief,
        image_model=(edit.image_model or
                     ("auto" if edit.format in {"story", "static_image"} else "none")),
        aspect_ratio=("9:16" if edit.format == "story" else edit.aspect_ratio),
    )
