"""Provider-independent contracts for a vertical, Russian whiteboard explainer."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_serializer, model_validator

from .shorts import BeatRole, EndingType, FormulaId, title_within_limit


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


# Video length presets: about 30 seconds = 3 scenes, about a minute = twice as many scenes.
# In adaptive mode scenes is an approved upper bound, not a required count.
VideoDuration = Literal[30, 60, "auto"]
SCENES_FOR_SECONDS = {30: 3, 60: 6, "auto": 6}


def parse_video_duration(value) -> VideoDuration:
    return "auto" if value == "auto" else int(value)

# Spoken when the owner leaves the call-to-action field empty.
DEFAULT_CALL_TO_ACTION = 'Подпишитесь на канал и поставьте лайк, если было интересно!'
DEFAULT_MIDDLE_CALL_TO_ACTION = 'Подпишитесь на канал и поставьте лайк!'
DEFAULT_CALL_TO_ACTION_VISUAL = ('Крупная кнопка «Подписаться» с колокольчиком и рядом большой палец вверх (лайк)')


class WhiteboardRequest(Contract):
    product_id: UUID
    topic: str = Field(min_length=8, max_length=400)
    language: Literal["ru"] = "ru"
    aspect_ratio: Literal["9:16"] = "9:16"
    duration_seconds: VideoDuration = 30
    scenes: Literal[3, 6] = 3
    visual_style: Literal["whiteboard_marker", "motion_lite"] = "whiteboard_marker"
    voice: str = Field(default="default", min_length=1, max_length=80)
    # What the closing beat asks the viewer to do. Empty: subscribe to the channel and like.
    call_to_action: str = Field(default="", max_length=200)
    cta_position: Literal["start", "middle", "end", "off"] = "end"
    logo_position: Literal["off", "start", "end", "throughout", "end_card"] = "off"
    logo_asset_id: UUID | None = None
    logo_sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    # Source material is frozen into the same immutable owner-approved request.
    source_script: str = Field(default="", max_length=12000)
    background_notes: str = Field(default="", max_length=6000)
    reference_materials: str = Field(default="", max_length=6000)
    # Legacy v0/v1 approvals retain their policy; v2 requires explicit opt-in.
    science_mode: Literal["general", "auto", "scientific"] = "general"
    science_policy_version: int = Field(default=0, ge=0, le=2)
    # Opt-in on new approvals; legacy and explicitly tight budgets remain compatible.
    quality_policy_version: Literal[0, 1, 2] = 0
    # Immutable new content/output readiness contract; old approved bytes unchanged.
    content_guard_version: Literal[0, 1] = 0
    # API execution must be manually approved. This is NOT a spending cap.
    request_generation: bool = False

    @model_validator(mode="after")
    def length_matches_scenes(self):
        if SCENES_FOR_SECONDS[self.duration_seconds] != self.scenes:
            raise ValueError("30 seconds means 3 scenes; a minute or auto has a 6-scene limit")
        # It becomes a spoken beat, which needs at least 6 characters (WhiteboardBeat.narration).
        if self.call_to_action and len(self.call_to_action) < 6:
            raise ValueError("The call to action is too short")
        if self.logo_position == "off":
            if self.logo_asset_id is not None or self.logo_sha256 is not None:
                raise ValueError("Disabled logo cannot reference an asset")
        elif self.logo_asset_id is None or self.logo_sha256 is None:
            raise ValueError("A branded video requires a pinned logo asset")
        return self

    def accepts_scene_count(self, count: int) -> bool:
        return 1 <= count <= self.scenes if self.duration_seconds == "auto" else count == self.scenes

    @model_serializer(mode="wrap")
    def _keep_legacy_form(self, handler):
        # An empty call to action is omitted, so requests, digests and checkpoints
        # created before this field existed keep exactly the same serialization.
        data = handler(self)
        for field in ("call_to_action", "source_script", "background_notes", "reference_materials"):
            if not data.get(field):
                data.pop(field, None)
        if data.get("logo_position") == "off":
            for key in ("logo_position", "logo_asset_id", "logo_sha256"):
                data.pop(key, None)
        if data.get("cta_position") == "end":
            data.pop("cta_position", None)
        if data.get("science_mode") == "general":
            data.pop("science_mode", None)
        if not data.get("science_policy_version"):
            data.pop("science_policy_version", None)
        if not data.get("quality_policy_version"):
            data.pop("quality_policy_version", None)
        if not data.get("content_guard_version"):
            data.pop("content_guard_version", None)
        return data


class WhiteboardBeat(Contract):
    label: str = Field(min_length=1, max_length=60)
    narration: str = Field(min_length=6, max_length=320)
    visual: str = Field(min_length=6, max_length=500)


class WhiteboardScene(Contract):
    title: str = Field(min_length=3, max_length=120)
    beats: list[WhiteboardBeat] = Field(min_length=2, max_length=6)


class ShortsPackaging(Contract):
    formula: FormulaId
    central_question: str = Field(min_length=6, max_length=400)
    central_answer: str = Field(min_length=6, max_length=600)
    visual_payoff: str = Field(min_length=6, max_length=500)
    youtube_title: str = Field(min_length=3, max_length=120)
    roles: list[BeatRole] | None = Field(default=None, min_length=1, max_length=12)
    ending: EndingType | None = None

    @model_serializer(mode="wrap")
    def _legacy_packaging(self, handler):
        data = handler(self)
        for field in ("roles", "ending"):
            if data.get(field) is None:
                data.pop(field, None)
        return data


class WhiteboardStoryboard(Contract):
    packaging: ShortsPackaging | None = None
    scenes: list[WhiteboardScene] = Field(min_length=1, max_length=6)


    @model_serializer(mode="wrap")
    def _legacy_storyboard(self, handler):
        data = handler(self)
        if self.packaging is None:
            data.pop("packaging", None)
        return data

    def suggested_title(self) -> str:
        return title_within_limit(self.packaging.youtube_title if self.packaging else self.scenes[0].title)


def require_packaging(schema: dict, *, scenes: int, adaptive: bool) -> dict:
    # Provider emits one complete result; stored legacy checkpoints may omit packaging.
    schema["properties"]["packaging"] = {"$ref": "#/$defs/ShortsPackaging"}
    schema["required"].append("packaging")
    packaging = schema["$defs"]["ShortsPackaging"]
    roles = packaging["properties"]["roles"]
    packaging["properties"]["roles"] = next(option for option in roles["anyOf"] if option.get("type") == "array")
    packaging["properties"]["roles"].update(minItems=2 if adaptive else 2 * scenes, maxItems=2 * scenes)
    packaging["required"].append("roles")
    ending = packaging["properties"]["ending"]
    packaging["properties"]["ending"] = next(option for option in ending["anyOf"] if option.get("type") == "string")
    packaging["required"].append("ending")
    return schema


def cta_location(storyboard: WhiteboardStoryboard, position: str):
    """Scene and insertion index. None means append to the scene."""
    if position == "off":
        return None
    if position == "start":
        return (0, 1)
    if position == "middle":
        count = len(storyboard.scenes)
        return ((count - 1) // 2, 1 if count % 2 else None)
    return (len(storyboard.scenes) - 1, None)


def factual_beats(storyboard: WhiteboardStoryboard, request: WhiteboardRequest):
    """Align narration and its visual context, excluding only the inserted CTA."""
    location = cta_location(storyboard, request.cta_position)
    return [(scene, beat) for i, scene in enumerate(storyboard.scenes)
            for j, beat in enumerate(scene.beats)
            if location is None or i != location[0]
            or j != (len(scene.beats) - 1 if location[1] is None else location[1])]


def factual_narrations(storyboard: WhiteboardStoryboard, request: WhiteboardRequest):
    return [beat.narration for _, beat in factual_beats(storyboard, request)]


class WhiteboardRegion(Contract):
    beat_index: int = Field(ge=0, le=5)
    # x_min, y_min, x_max, y_max in normalized 0..1000 coordinates
    box: tuple[int, int, int, int]

    @model_validator(mode="after")
    def valid_box(self):
        x1, y1, x2, y2 = self.box
        if not (0 <= x1 < x2 <= 1000 and 0 <= y1 < y2 <= 1000):
            raise ValueError("Region box must be inside the image and nonempty")
        return self


class WhiteboardRegionPlan(Contract):
    regions: list[WhiteboardRegion] = Field(min_length=1, max_length=50)

    def check_for(self, scene: WhiteboardScene) -> None:
        indices = {r.beat_index for r in self.regions}
        expected = set(range(len(scene.beats)))
        if indices != expected:
            raise ValueError("Every narration beat must have a matching drawing region")


@dataclass(frozen=True)
class WhiteboardSceneAssets:
    scene: WhiteboardScene
    image_png: bytes
    narration_chunks: tuple[bytes, ...]  # one MP3 chunk per beat, preserves exact ordering
    regions: WhiteboardRegionPlan

    def validate(self) -> None:
        if not self.image_png.startswith(b"\x89PNG\r\n\x1a\n"):
            raise ValueError("Image provider must supply PNG bytes")
        if len(self.narration_chunks) != len(self.scene.beats) or not all(self.narration_chunks):
            raise ValueError("One nonempty speech chunk per beat is required")
        self.regions.check_for(self.scene)


@dataclass(frozen=True)
class WhiteboardOutput:
    video_path: Path
    storyboard: WhiteboardStoryboard
    scene_count: int
    # Only the renderer can determine actual audio/video duration.
    duration_seconds: float
    visual_review: dict | None = None
    science_review: dict | None = None
    storyboard_quality: dict | None = None
