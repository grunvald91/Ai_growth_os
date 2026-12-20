"""Offline writer/editor contracts. No live model traffic."""
import json

import pytest

from app.content.whiteboard.adapters import LLMStoryboardProvider, closing_beat, story_direction
from app.content.whiteboard.contracts import DEFAULT_CALL_TO_ACTION, factual_narrations
from app.content.whiteboard.motion_direction import MotionStoryboardProvider
from app.llm.schemas import LLMResponse
from test_whiteboard_length_and_cta import long_request, story


@pytest.mark.asyncio
@pytest.mark.parametrize("motion", [False, True])
@pytest.mark.parametrize("duration,count,final", [
    (30, 3, 3), (60, 6, 6), ("auto", 6, 3), ("auto", 3, 2), ("auto", 2, 1),
])
async def test_writer_and_editor_know_the_real_cut(motion, duration, count, final):
    seen = []
    answer = "Вода вытесняет воздух из трубки."
    owner = "Подпишитесь и поставьте лайк!"
    req = long_request(duration_seconds=duration, scenes=3 if duration == 30 else 6,
                       visual_style="motion_lite" if motion else "whiteboard_marker",
                       cta_position="middle", call_to_action=owner)

    class Service:
        async def generate(self, call, **kwargs):
            seen.append(call)
            raw = story(count if len(seen) == 1 else final).model_dump()
            beats = [b for scene in raw["scenes"] for b in scene["beats"]]
            if motion:
                for beat in beats:
                    beat["motion"] = "fade"
            if len(seen) == 1:
                beats[count - 1]["narration"] = answer.upper().rstrip(".") + "!"
            beats[-1]["narration"] = answer
            return LLMResponse(model="test-model", content=json.dumps(raw))

    provider = (MotionStoryboardProvider if motion else LLMStoryboardProvider)(Service(), model="test-model")
    draft = await provider.plan(req)
    result = await provider.review(draft, req)
    assert len(seen) == 2
    assert "three distinct openings" in seen[0].system_prompt
    assert "Repeated narration detected" in seen[1].system_prompt
    assert f"in this draft it follows beat {count}." in seen[1].system_prompt
    for call in seen:
        assert "exactly once after the CTA" in call.system_prompt
        assert "early partial answer" not in call.system_prompt
        assert "labels or drawings" in call.system_prompt
        if duration == "auto":
            assert "Recalculate N after shortening" in call.system_prompt
        else:
            assert f"after beat {count} of {2 * count}" in call.system_prompt
    clean = json.loads(seen[1].messages[0].content)["draft"]
    assert all(len(s["beats"]) == 2 for s in clean["scenes"])
    lines = [b.narration for s in result.scenes for b in s.beats]
    assert lines.count(owner) == 1 and lines[final] == owner
    assert lines == factual_narrations(result, req)[:final] + [owner] + factual_narrations(result, req)[final:]
    assert lines.count(answer) == 1 and lines.index(answer) > final


@pytest.mark.parametrize("position", ["off", "end", "start", "middle"])
def test_middle_rules_and_default_are_scoped(position):
    req = long_request(cta_position=position)
    assert ("Middle CTA:" in story_direction(req)) == (position == "middle")
    assert closing_beat(req).narration == (
        "Подпишитесь на канал и поставьте лайк!" if position == "middle" else DEFAULT_CALL_TO_ACTION)


def test_explicit_roles_flag_an_unresolved_editor_defect_without_blocking():
    from app.content.whiteboard.contracts import ShortsPackaging
    from app.content.whiteboard.shorts import story_issues
    draft = story(2)
    beats = [b for scene in draft.scenes for b in scene.beats]
    answer = "Вода вытесняет воздух из трубки."
    beats[1] = beats[1].model_copy(update={"narration": answer})
    beats[3] = beats[3].model_copy(update={"narration": answer})
    packaging = ShortsPackaging(formula="F07", central_question="Почему вода движется?",
        central_answer=answer, visual_payoff="Схема движения воды.", youtube_title="Почему вода движется?",
        roles=["HOOK", "REVEAL", "HOOK", "REVEAL"])
    issues = story_issues(beats, packaging, position="middle", cut=2, owner_cta="Подпишитесь на канал!")
    assert set(issues) == {"REPEATED_NARRATION", "DUPLICATE_ANSWER", "EARLY_REVEAL",
                           "RESTART_AFTER_CTA", "EARLY_ANSWER_LITERAL"}
    assert "ROLE_COUNT" in story_issues(beats, packaging.model_copy(update={"roles": ["HOOK"]}),
                                       position="middle", cut=2, owner_cta="")
    assert story_issues(beats, None, position="off", cut=None, owner_cta="") == ("REPEATED_NARRATION",)


@pytest.mark.asyncio
@pytest.mark.parametrize("motion", [False, True])
async def test_editor_receives_role_defects_and_rebuilds_after_auto_shortening(motion):
    seen = []
    req = long_request(duration_seconds="auto", scenes=6, cta_position="middle",
                       visual_style="motion_lite" if motion else "whiteboard_marker")
    meta = {"formula": "F07", "central_question": "Почему вода движется?",
            "central_answer": "Вода вытесняет воздух из трубки.",
            "visual_payoff": "Схема движения воды.", "youtube_title": "Почему вода движется?"}

    class Service:
        async def generate(self, call, **kwargs):
            seen.append(call)
            raw = story(2 if len(seen) == 1 else 1).model_dump()
            raw["packaging"] = meta | {"roles": (["HOOK", "REVEAL", "CLUE", "REVEAL"]
                                                     if len(seen) == 1 else ["HOOK", "REVEAL"])}
            if motion:
                for scene in raw["scenes"]:
                    for beat in scene["beats"]:
                        beat["motion"] = "fade"
            return LLMResponse(model="fixture", content=json.dumps(raw))

    provider = (MotionStoryboardProvider if motion else LLMStoryboardProvider)(Service(), model="test")
    draft = await provider.plan(req)
    reviewed = await provider.review(draft, req)
    assert "Advisory story checks: " in seen[1].system_prompt
    assert "DUPLICATE_ANSWER, EARLY_REVEAL" in seen[1].system_prompt
    assert "roles" in seen[0].response_schema["$defs"]["ShortsPackaging"]["required"]
    assert reviewed.packaging.roles == ["HOOK", "REVEAL"]
    assert len(reviewed.scenes) == 1 and len(reviewed.scenes[0].beats) == 3
    assert reviewed.scenes[0].beats[1].narration == closing_beat(req).narration
    assert len(seen) == 2
