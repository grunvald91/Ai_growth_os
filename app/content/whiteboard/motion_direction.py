"""Opt-in visual direction in the existing single storyboard call.

No production routing yet. Separate strict schema preserves legacy request,
storyboard serialization, checkpoint stage names and provider behavior.
"""
from __future__ import annotations

import json
from typing import Literal

from pydantic import Field

from .adapters import LLMStoryboardProvider, closing_beat
from .contracts import WhiteboardBeat, WhiteboardRequest, WhiteboardScene, WhiteboardStoryboard


MotionEffect = Literal["fade", "camera", "focus", "pointer", "layer"]


class MotionBeat(WhiteboardBeat):
    motion: MotionEffect


class MotionScene(WhiteboardScene):
    beats: list[MotionBeat] = Field(min_length=2, max_length=6)


class MotionStoryboard(WhiteboardStoryboard):
    scenes: list[MotionScene] = Field(min_length=3, max_length=6)


def motion_storyboard_schema(scenes: int) -> dict:
    if scenes not in (3, 6):
        raise ValueError("Unsupported motion scene count")
    schema = MotionStoryboard.model_json_schema()
    schema["properties"]["scenes"].update(minItems=scenes, maxItems=scenes)
    # The request budget includes exactly two model-authored beats per scene.
    schema["$defs"]["MotionScene"]["properties"]["beats"].update(minItems=2, maxItems=2)
    return schema


def parse_motion_storyboard(content: str, request: WhiteboardRequest) -> MotionStoryboard:
    value = content.strip()
    if value.startswith("```json\n") and value.endswith("\n```"):
        value = value[8:-4].strip()
    storyboard = MotionStoryboard.model_validate(json.loads(value))
    if len(storyboard.scenes) != request.scenes:
        raise ValueError("Motion storyboard scene count mismatch")
    if any(len(scene.beats) != 2 for scene in storyboard.scenes):
        raise ValueError("Motion storyboard requires exactly two authored beats per scene")
    # Keep the existing locally appended closing beat. It needs no model call.
    last = storyboard.scenes[-1]
    closing = MotionBeat(**closing_beat(request).model_dump(), motion="fade")
    return MotionStoryboard(scenes=[*storyboard.scenes[:-1],
        MotionScene(title=last.title, beats=[*last.beats, closing])])


class MotionStoryboardProvider(LLMStoryboardProvider):
    """Same privacy boundary, model and token cap; one structured response."""

    format_instruction = (
        'Return exactly one JSON object: {"scenes":[{"title":"...","beats":'
        '[{"label":"...","narration":"...","visual":"...","motion":"fade"}]}]}. '
        "Use these exact keys, no Markdown or prose outside JSON. "
        "Write a natural Russian-language animated explainer. "
        "For each narration beat select exactly one motion: fade (gradual reveal for a new concept), "
        "camera (gentle non-cropping movement toward a detail), focus (outline emphasizing a region), pointer (a locator pointing to the current detail, not a process arrow), or layer (gently move one isolated illustration region). "
        "Choose the effect to support the spoken meaning; do not use motion for decoration. "
        "Use layer only for an isolated icon or self-contained diagram surrounded by white space. Do not animate parts of connected mechanisms or imply physical movement, rotation or causality. Each scene is a flat image; the renderer extracts only isolated regions. "
        "No coordinates, executable code, external assets, or arbitrary animation instructions in motion. "
        "Use a clean illustration with separated readable regions and safe margins. "
    )

    def response_schema(self, scenes: int) -> dict:
        return motion_storyboard_schema(scenes)

    def decode(self, content: str, request: WhiteboardRequest) -> MotionStoryboard:
        return parse_motion_storyboard(content, request)
