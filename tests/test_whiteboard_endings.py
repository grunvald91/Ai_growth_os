"""Ending contract and the P0–P4 synthetic configuration matrix."""
import json

import pytest

from app.content.whiteboard.adapters import LLMStoryboardProvider, closing_beat
from app.content.whiteboard.contracts import ShortsPackaging, factual_narrations
from app.content.whiteboard.motion_direction import MotionStoryboardProvider
from app.content.whiteboard.shorts import story_issues
from app.llm.schemas import LLMResponse
from test_whiteboard_length_and_cta import long_request, story


CORE = {
    "formula": "F07",
    "central_question": "Почему стальной корабль плавает?",
    "central_answer": "Форма позволяет вытеснить достаточную массу воды.",
    "visual_payoff": "Сравнение бруска и лодочки с одинаковой массой.",
    "youtube_title": "Почему стальной корабль не тонет?",
}


@pytest.mark.asyncio
@pytest.mark.parametrize("motion", [False, True])
@pytest.mark.parametrize("duration", [30, 60, "auto"])
@pytest.mark.parametrize("position", ["start", "middle", "end", "off"])
@pytest.mark.parametrize("source", ["", "Корабль держится на воде благодаря вытесненной воде."])
@pytest.mark.parametrize("custom", ["", "Загляните в описание ролика."])
async def test_matrix(motion, duration, position, source, custom):
    calls = []
    count = 3 if duration == 30 else 6
    req = long_request(duration_seconds=duration, scenes=count, cta_position=position,
        visual_style="motion_lite" if motion else "whiteboard_marker",
        source_script=source, call_to_action=custom)

    class Service:
        async def generate(self, call, **kwargs):
            calls.append(call)
            n = count if duration != "auto" else (2 if len(calls) == 1 else 1)
            raw = story(n).model_dump()
            beats = [b for scene in raw["scenes"] for b in scene["beats"]]
            # One selected ending; the real model's semantic compliance is a separate acceptance.
            ending = "question" if position == "off" and n > 1 else (
                "visual_return" if position == "middle" else "demonstration")
            roles = ["HOOK"] + ["CLUE"]*(len(beats)-2) + ["REVEAL"]
            if ending == "question":
                roles[-2:] = ["REVEAL", "ENDING"]
                beats[-2]["narration"] = CORE["central_answer"]
                beats[-1]["narration"] = "А вы замечали это раньше?"
            else:
                beats[-1]["narration"] = CORE["central_answer"]
            raw["packaging"] = CORE | {"roles": roles, "ending": ending}
            if motion:
                for beat in beats:
                    beat["motion"] = "fade"
            return LLMResponse(model="fixture", content=json.dumps(raw))

    provider = (MotionStoryboardProvider if motion else LLMStoryboardProvider)(Service(), model="test")
    draft = await provider.plan(req)
    result = await provider.review(draft, req)
    assert len(calls) == 2
    assert len(result.scenes) == (1 if duration == "auto" else count)
    assert result.packaging.ending in ("demonstration", "visual_return", "question")
    assert type(result).model_validate_json(result.model_dump_json()) == result
    assert all("ending" in call.response_schema["$defs"]["ShortsPackaging"]["required"] for call in calls)
    assert all("with CTA off" in call.system_prompt for call in calls)
    assert all(json.loads(call.messages[0].content)["existing_script"] == source for call in calls)
    lines = [b.narration for scene in result.scenes for b in scene.beats]
    assert lines.count(CORE["central_answer"]) == 1
    n = len(result.scenes)
    if position == "off":
        assert len(lines) == 2*n
        assert closing_beat(req).narration not in lines
    else:
        cut = {"start": 1, "middle": n, "end": 2*n}[position]
        assert len(lines) == 2*n+1
        assert lines[cut] == closing_beat(req).narration
        assert lines.count(lines[cut]) == 1
        assert result.packaging.ending != "question"
        if position == "middle":
            assert lines.index(CORE["central_answer"]) > cut
    assert len(factual_narrations(result, req)) == len(result.packaging.roles)


def test_advisory_final_defects():
    draft = story(3)
    beats = [b for scene in draft.scenes for b in scene.beats]
    roles = ["HOOK", "CLUE", "REVEAL", "MECHANISM", "CLUE", "ENDING"]
    packaging = ShortsPackaging.model_validate(CORE | {"roles": roles, "ending": "question"})
    issues = story_issues(beats, packaging, position="middle", cut=3, owner_cta="")
    assert {"EARLY_REVEAL", "QUESTION_WITH_CTA", "ENDING_QUESTION_MISSING", "POST_REVEAL_TANGENT"} <= set(issues)
    packaging = packaging.model_copy(update={"ending": "demonstration"})
    assert "ENDING_ROLE" in story_issues(beats, packaging, position="off", cut=None, owner_cta="")
    # Earlier stored metadata still serializes without an invented ending.
    assert "ending" not in ShortsPackaging.model_validate(CORE).model_dump()


@pytest.mark.parametrize("duration", [30, 60, "auto"])
@pytest.mark.parametrize("motion", [False, True])
def test_provider_cannot_exceed_approved_authored_beat_budget(duration, motion):
    n = 3 if duration == 30 else 6
    req = long_request(duration_seconds=duration, scenes=n,
                       visual_style="motion_lite" if motion else "whiteboard_marker")
    provider = (MotionStoryboardProvider if motion else LLMStoryboardProvider)(None, model="fixture")
    raw = story(n).model_dump()
    if motion:
        for scene in raw["scenes"]:
            for beat in scene["beats"]:
                beat["motion"] = "fade"
    raw["scenes"][0]["beats"].append(dict(raw["scenes"][0]["beats"][-1]))
    with pytest.raises(ValueError, match="exactly two authored beats"):
        provider.decode(json.dumps(raw), req)
    roles = provider.response_schema(n, adaptive=duration == "auto")["$defs"]["ShortsPackaging"]["properties"]["roles"]
    assert roles["minItems"] == (2 if duration == "auto" else 2 * n)
    assert roles["maxItems"] == 2 * n
