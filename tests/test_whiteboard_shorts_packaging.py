"""Offline checks for the selected opening and backward-compatible metadata."""
import json
from typing import get_args

import pytest

from app.content.whiteboard.adapters import LLMStoryboardProvider
from app.content.whiteboard.contracts import ShortsPackaging
from app.content.whiteboard.motion_direction import MotionStoryboardProvider
from app.content.whiteboard.shorts import FORMULAS, FormulaId, opening_issues, title_within_limit
from app.llm.schemas import LLMResponse
from test_whiteboard_length_and_cta import long_request, story


PACKAGING = {
    "formula": "F07",
    "central_question": "Почему стальной корабль плавает?",
    "central_answer": "Форма позволяет вытеснить достаточную массу воды.",
    "visual_payoff": "Сравнение бруска и лодочки с одинаковой массой.",
    "youtube_title": "Почему стальной корабль не тонет?",
}


def test_registry_and_title():
    assert set(FORMULAS) == set(get_args(FormulaId))
    assert len(FORMULAS) == 8
    title = "Почему большой стальной корабль остаётся на поверхности воды?"
    assert len(title_within_limit(title)) <= 55
    assert title.startswith(title_within_limit(title))
    assert title[len(title_within_limit(title))] == " "
    assert opening_issues("Почему корабль плавает?", "Почему корабль плавает?!",
                          "ПОЧЕМУ КОРАБЛЬ ПЛАВАЕТ") == (
        "VOICE_LENGTH", "DUPLICATE_CARD_VOICE", "DUPLICATE_CARD_TITLE", "DUPLICATE_VOICE_TITLE")


@pytest.mark.asyncio
@pytest.mark.parametrize("motion", [False, True])
@pytest.mark.parametrize("cta", ["start", "middle", "end", "off"])
@pytest.mark.parametrize("legacy", [False, True])
async def test_packaging_survives_writer_editor_and_cta(motion, cta, legacy):
    seen = []
    raw = story(3).model_dump()
    if not legacy:
        raw["packaging"] = PACKAGING
    if motion:
        for scene in raw["scenes"]:
            for beat in scene["beats"]:
                beat["motion"] = "fade"

    class Service:
        async def generate(self, call, **kwargs):
            seen.append(call)
            return LLMResponse(model="fixture", content=json.dumps(raw))

    req = long_request(duration_seconds=30, scenes=3, cta_position=cta,
                       visual_style="motion_lite" if motion else "whiteboard_marker")
    planner = (MotionStoryboardProvider if motion else LLMStoryboardProvider)(Service(), model="test")
    draft = await planner.plan(req)
    reviewed = await planner.review(draft, req)
    assert reviewed == draft
    assert len(seen) == 2
    assert "packaging" in seen[0].response_schema["required"]
    assert seen[0].response_schema["$defs"]["ShortsPackaging"]["properties"]["formula"]["enum"] == list(FORMULAS)
    assert all(key in seen[0].system_prompt for key in FORMULAS)
    assert ("packaging" in reviewed.model_dump()) == (not legacy)
    assert type(reviewed).model_validate_json(reviewed.model_dump_json()) == reviewed
    if legacy:
        assert reviewed.packaging is None
    else:
        assert reviewed.packaging == ShortsPackaging.model_validate(PACKAGING)
        assert reviewed.suggested_title() == PACKAGING["youtube_title"]
        assert reviewed.scenes[0].title != reviewed.suggested_title()
        assert json.loads(seen[1].messages[0].content)["draft"]["packaging"] == PACKAGING
