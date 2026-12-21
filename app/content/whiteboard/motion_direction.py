"""Opt-in visual direction in the existing single storyboard call.

No production routing yet. Separate strict schema preserves legacy request,
storyboard serialization, checkpoint stage names and provider behavior.
"""
from __future__ import annotations

import json
from typing import Literal

from pydantic import Field

from .adapters import LLMStoryboardProvider, closing_beat
from .contracts import WhiteboardBeat, WhiteboardRequest, WhiteboardScene, WhiteboardStoryboard, cta_location, require_packaging


MotionEffect = Literal["fade", "camera", "focus", "pointer", "layer"]


class MotionBeat(WhiteboardBeat):
    motion: MotionEffect


class MotionScene(WhiteboardScene):
    beats: list[MotionBeat] = Field(min_length=2, max_length=6)


class MotionStoryboard(WhiteboardStoryboard):
    scenes: list[MotionScene] = Field(min_length=1, max_length=6)


def motion_storyboard_schema(scenes: int, *, adaptive: bool = False) -> dict:
    if not (1 <= scenes <= 6 if adaptive else scenes in (3, 6)):
        raise ValueError("Unsupported motion scene count")
    schema = MotionStoryboard.model_json_schema()
    schema["properties"]["scenes"].update(minItems=1 if adaptive else scenes, maxItems=scenes)
    # The request budget includes exactly two model-authored beats per scene.
    schema["$defs"]["MotionScene"]["properties"]["beats"].update(minItems=2, maxItems=2)
    return require_packaging(schema, scenes=scenes, adaptive=adaptive)


def parse_motion_storyboard(content: str, request: WhiteboardRequest) -> MotionStoryboard:
    value = content.strip()
    if value.startswith("```json\n") and value.endswith("\n```"):
        value = value[8:-4].strip()
    storyboard = MotionStoryboard.model_validate(json.loads(value))
    if not request.accepts_scene_count(len(storyboard.scenes)):
        raise ValueError("Motion storyboard scene count mismatch")
    if any(len(scene.beats) != 2 for scene in storyboard.scenes):
        raise ValueError("Motion storyboard requires exactly two authored beats per scene")
    # Use the same placement rules as simple video without another model call.
    location = cta_location(storyboard, request.cta_position)
    if location is None:
        return storyboard
    index, insert_at = location
    scenes = list(storyboard.scenes)
    scene = scenes[index]
    beats = list(scene.beats)
    beats.insert(len(beats) if insert_at is None else insert_at,
                 MotionBeat(**closing_beat(request).model_dump(), motion="fade"))
    scenes[index] = MotionScene(title=scene.title, beats=beats)
    return storyboard.model_copy(update={"scenes": scenes})


class MotionStoryboardProvider(LLMStoryboardProvider):
    """Same privacy boundary, model and token cap; one structured response."""

    format_instruction = (
        "Return exactly one JSON object matching the supplied response schema. "
        "Required top-level keys: packaging and scenes. Packaging contains formula, central_question, "
        "central_answer, visual_payoff, youtube_title, roles and ending. Each scene contains title and beats; "
        "each beat contains label, narration, visual and motion. Fill every field with final topic-specific "
        "content; never output ellipsis placeholders, field names as values, or unfinished instructions. "
        "Select the actual formula, role sequence and ending from the allowed values. "
        "No Markdown or prose outside JSON. "
        "Write a natural Russian-language animated explainer. "
        "For each narration beat select exactly one motion: fade (gradual reveal for a new concept), "
        "camera (gentle non-cropping movement toward a detail), focus (outline emphasizing a region), pointer (a locator pointing to the current detail, not a process arrow), or layer (gently move one isolated illustration region). "
        "Choose the effect to support the spoken meaning; do not use motion for decoration. "
        "The first beat is visible from the first frame; choose a complete hook illustration and use motion only to focus attention. "
        "Build the payoff from accurate successive diagrams or a clear visual comparison rather than decorative animation. "
        "Use layer only for an isolated icon or self-contained diagram surrounded by white space. Do not animate parts of connected mechanisms or imply physical movement, rotation or causality. Each scene is a flat image; the renderer extracts only isolated regions. "
        "No coordinates, executable code, external assets, or arbitrary animation instructions in motion. "
        "Use a clean illustration with readable regions and safe margins. A region can contain a complete multi-object mechanism or comparison; never separate its interacting parts merely to animate them. "
    )

    def response_schema(self, scenes: int, *, adaptive: bool = False) -> dict:
        return motion_storyboard_schema(scenes, adaptive=adaptive)

    def decode(self, content: str, request: WhiteboardRequest) -> MotionStoryboard:
        return parse_motion_storyboard(content, request)
