"""Opt-in visual direction in the existing single storyboard call.

No production routing yet. Separate strict schema preserves legacy request,
storyboard serialization, checkpoint stage names and provider behavior.
"""
from __future__ import annotations

import json
from typing import Literal

from pydantic import Field

from .adapters import LLMStoryboardProvider, closing_beat
from .motion_infographics import INFOGRAPHIC_EFFECTS, supplied_infographic
from .contracts import WhiteboardBeat, WhiteboardRequest, WhiteboardScene, WhiteboardStoryboard


MotionEffect = Literal["fade", "camera", "focus", "pointer", "layer", "layer_focus", "layer_pointer", "camera_focus", "flow", "metric", "bars", "type_rise", "type_words", "type_accent", "parallax"]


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
    # A model cannot authorize quantitative artwork: verify complete labels
    # against the immutable source, otherwise retain a non-numeric fade.
    storyboard = MotionStoryboard(scenes=[
        scene.model_copy(update={"beats": [
            beat.model_copy(update={"motion": "fade", "label": "Ключевой показатель" if beat.motion == "metric" else "Сравнение"})
            if beat.motion in INFOGRAPHIC_EFFECTS and not supplied_infographic(beat.motion, beat.label, request)
            else beat for beat in scene.beats]})
        for scene in storyboard.scenes
    ])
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
        "For each narration beat select one motion preset: fade (gradual reveal for a new concept), "
        "camera (gentle non-cropping movement toward a detail), focus (outline emphasizing a region), pointer (a locator pointing to the current detail, not a process arrow), layer (gently move one isolated illustration region), layer_focus (independent region entrance with focus), layer_pointer (independent region entrance with locator), camera_focus (camera motion with focus), or flow (a progressive arrow from the previous beat to the current beat). "
        "Choose motion to support the spoken meaning; prefer compound presets for meaningful emphasis or isolated-object entrance when appropriate. Vary effects across the video; use fade alone when the content needs stillness. "
        "Use layer presets only for isolated icons or self-contained diagrams surrounded by white space. Do not animate parts of connected mechanisms or imply physical movement, rotation or causality. Each scene is a flat image; the renderer extracts only isolated regions. "
        "Select flow only on the second beat when the narration and supplied facts explicitly describe a directed process from the first concept to the second. Never use flow for comparison, mere association, or unsupported causal claims. Describe one distinct region per beat, aligned horizontally or vertically with a generous empty corridor; no arrow in the generated image. "
        "Two optional numeric presets: metric (one exact number) and bars (two or three comparable nonnegative quantities with the same unit). Use them ONLY when the owner supplied a complete standalone line in existing_script, additional_context or reference_materials_unverified in the form Name = 42% or A = 12 шт; B = 20 шт. Copy the entire line verbatim into label, maximum 60 characters; never infer or calculate values, never extract isolated digits. Use other motion if no such line exists. The renderer draws the numbers and bars in a separate panel; describe complementary non-numeric artwork without charts or numeric text. "
        "For short meaningful labels (ideally two to six words), use type_rise for a rising headline, type_words for staggered word reveal, or type_accent for an emphasized final word. Keep the existing label as the only animated text, place the key term last for type_accent, and never invent claims or figures to make a headline dramatic. These are beat-timed visual captions, not word-synchronized subtitles. Prefer a different preset if the illustration itself needs motion. "
        "Use parallax only on the second beat of an editorial scene explicitly depicting two separate foreground/background icons or independent visual planes, never a connected mechanism. The first beat is the rear plane and the second the front plane. Leave generous pure-white horizontal clearance around both; no overlap, shadows crossing regions, or simulated physical motion. "
        "No coordinates, executable code, external assets, or arbitrary animation instructions in motion. "
        "Use a clean illustration with separated readable regions and safe margins. "
    )

    def response_schema(self, scenes: int) -> dict:
        return motion_storyboard_schema(scenes)

    def decode(self, content: str, request: WhiteboardRequest) -> MotionStoryboard:
        return parse_motion_storyboard(content, request)
