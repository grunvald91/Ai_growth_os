"""Adaptive video length: real local MP4, deterministic provider fixtures, no paid calls."""
import json
from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.api import whiteboard as api
from app.content.whiteboard.adapters import LLMStoryboardProvider, storyboard_schema
from app.content.whiteboard.contracts import WhiteboardRequest, WhiteboardStoryboard
from app.content.whiteboard.jobs import required_calls, records
from app.content.whiteboard.motion_direction import MotionStoryboardProvider, motion_storyboard_schema
from app.content.whiteboard.motion_style import MotionStyledRenderer
from app.content.whiteboard.render import MarkerSweepRenderer
from app.content.whiteboard.review import VisualReview
from app.content.whiteboard.worker import run_whiteboard_once
from app.dispatcher.registry import VideoSettings
from app.llm.schemas import LLMResponse
from app.llm.service import LLMService
from app.models.domain import Product, Task, TaskStatus
from app.privacy import PrivacyGateway
from test_whiteboard_length_and_cta import story
from test_whiteboard_jobs import environment, approve, fake_factory, ready, client
from test_whiteboard_render import assets, tone


def request(**changes):
    values = dict(product_id=uuid4(), topic="Почему лёд плавает?", duration_seconds="auto",
                  scenes=6, cta_position="off", request_generation=True)
    return WhiteboardRequest(**(values | changes))


def test_adaptive_request_uses_ceiling_not_fixed_scene_count():
    req = request(quality_policy_version=1)
    assert req.accepts_scene_count(1) and req.accepts_scene_count(6)
    assert not req.accepts_scene_count(0) and not req.accepts_scene_count(7)
    assert required_calls(req) == 26 and required_calls(req, visual_review=True) == 34
    assert WhiteboardRequest.model_validate_json(req.model_dump_json()) == req
    with pytest.raises(ValidationError):
        request(scenes=3)
    assert not request(duration_seconds=60).accepts_scene_count(1)
    assert request(duration_seconds=30, scenes=3).accepts_scene_count(3)
    assert VideoSettings(length="auto").length == "auto"
    assert VisualReview(checked_scenes=[0]).check_for(story(1)) is None
    with pytest.raises(ValueError):
        VisualReview(checked_scenes=[0]).check_for(story(2))


@pytest.mark.asyncio
@pytest.mark.parametrize("motion", [False, True])
async def test_auto_writer_and_editor_choose_fewer_scenes_without_extra_call(motion):
    calls = []
    raw = story(2).model_dump()
    if motion:
        for scene in raw["scenes"]:
            for beat in scene["beats"]:
                beat["motion"] = "fade"

    class Provider:
        async def generate(self, req):
            calls.append(req)
            value = raw if len(calls) == 1 else {"scenes": raw["scenes"][:1]}
            return LLMResponse(model="test-model", content=json.dumps(value))

    planner = (MotionStoryboardProvider if motion else LLMStoryboardProvider)(
        LLMService(privacy_gateway=PrivacyGateway(), provider=Provider()), model="test-model")
    req = request(visual_style="motion_lite" if motion else "whiteboard_marker",
                  cta_position="end", call_to_action="Посмотрите следующее объяснение")
    draft = await planner.plan(req)
    result = await planner.review(draft, req)
    assert len(calls) == 2
    assert len(draft.scenes) == 2 and len(result.scenes) == 1
    assert result.scenes[-1].beats[-1].narration == req.call_to_action
    assert len(result.scenes[-1].beats) == 3
    assert calls[0].response_schema["properties"]["scenes"]["minItems"] == 1
    assert calls[0].response_schema["properties"]["scenes"]["maxItems"] == 6
    assert calls[1].response_schema["properties"]["scenes"]["maxItems"] == 2
    assert "NO minimum duration" in calls[0].system_prompt
    assert "Remove redundant scenes" in calls[1].system_prompt
    assert storyboard_schema(3)["properties"]["scenes"]["minItems"] == 3
    assert motion_storyboard_schema(6)["properties"]["scenes"]["minItems"] == 6


@pytest.mark.asyncio
@pytest.mark.parametrize("prior_attempts", [0, 1, 15])
async def test_worker_uses_actual_scene_count_and_keeps_approved_ceiling(environment, prior_attempts, monkeypatch):
    # This historic budget/editor test deliberately uses fake ID3/MP4 bytes.
    # Real media readiness is independently exercised by protected renderer tests.
    from app.content.whiteboard import media_validation
    monkeypatch.setattr(media_validation, 'validate_speech_clip', lambda *_: {})
    monkeypatch.setattr(media_validation, 'validate_media_readiness', lambda *_: {})
    factory, settings, product_id, _ = environment
    with factory() as db:
        task = api._queue(db, db.get(Product, product_id), api.CreateJob(
            topic="Почему лёд плавает?", duration_seconds="auto", cta_position="off",
            visual_review=False), settings)
        task_id = task.id
        assert records(db, task)[3].max_api_calls == 26
    approve(environment, task_id)
    if prior_attempts:
        # A previous paid attempt may leave less than the six-scene reserve,
        # while still leaving ample room for the two-scene draft and editor.
        with factory() as db:
            _, saved, _, _ = records(db, db.get(Task, task_id))
            value = json.loads(saved.content)
            value.update(calls=prior_attempts, attempts_started=prior_attempts)
            saved.content = json.dumps(value)
            db.commit()

    # A genuine short explanation may remove redundant scenes in Auto.
    # The previous fixture consisted solely of placeholder-like three-word
    # "first/second line" strings, which is intentionally no longer accepted.
    original = story(2)
    texts = [
        ('Плотность', 'Лёд плавает, потому что его плотность меньше плотности жидкой воды.',
         'Сравни одинаковые объёмы льда и воды, покажи лёд на поверхности.'),
        ('Структура', 'При замерзании молекулы образуют более разреженную структуру, поэтому одинаковая масса занимает больший объём.',
         'Сравни расположение молекул в жидкой воде и кристалле льда.'),
        ('Объём', 'Лёд занимает больше места.', 'Покажи увеличенный объём при замерзании.'),
        ('Вывод', 'Поэтому он не тонет.', 'Покажи плавающий лёд на поверхности воды.'),
    ]
    original = original.model_copy(update={'scenes': [
        scene.model_copy(update={'beats': [
            beat.model_copy(update={'label':texts[2*i+j][0], 'narration':texts[2*i+j][1],
                                    'visual':texts[2*i+j][2]})
            for j,beat in enumerate(scene.beats)]})
        for i,scene in enumerate(original.scenes)]})
    short = original.model_copy(update={'scenes':[original.scenes[0]]})
    def build(settings, payload, store):
        pipe = fake_factory(settings, payload, store)

        class Planner:
            async def plan(self, req):
                return original

            async def review(self, draft, req):
                return short

        pipe.storyboard = Planner()
        pipe.quality_reviewer = Planner()
        return pipe

    await run_whiteboard_once(factory, settings, factory=build, readiness=ready)
    with factory() as db:
        task = db.get(Task, task_id)
        assert task.status == TaskStatus.COMPLETED
        _, saved, _, payload = records(db, task)
        state = json.loads(saved.content)
        assert state["calls"] == prior_attempts + 6  # draft, editor, image, regions, two speech clips
        assert state["actual_scene_count"] == 1
        assert state["suggested_youtube_title"] == short.suggested_title()
        public_state = api.job_state(db, product_id, task_id)
        assert public_state["suggested_youtube_title"] == state["suggested_youtube_title"]
        assert "Заголовок для YouTube" in api.job_html(public_state, product_id)
        public_state["suggested_youtube_title"] = "<script>alert(1)</script>"
        assert "<script>alert(1)</script>" not in api.job_html(public_state, product_id)
        assert state["storyboard_quality_result"]["status"] == "revised"
        assert payload.request.scenes == 6 and payload.max_api_calls == 26


@pytest.mark.parametrize("renderer", [MarkerSweepRenderer, MotionStyledRenderer])
@pytest.mark.parametrize("count", [1, 2, 6])
def test_auto_mp4_ends_after_actual_audio_not_preset(tmp_path, tone, renderer, count):
    path = tmp_path / "adaptive.mp4"
    out = renderer(width=180, height=320, fps=5).render_sync((assets(tone),) * count,
                                                           path, request())
    meta = json.loads(path.with_suffix(".json").read_text())
    assert meta["duration_mode"] == "auto" and meta["scene_count"] == count
    assert len(meta["beats"]) == 2 * count
    assert 0.4 <= out - meta["narration_seconds"] <= 0.8
    assert out < 30 and path.is_file()


def test_studio_quote_and_form_accept_auto(environment):
    _, _, product_id, _ = environment
    with client() as browser:
        base = f"/studio/products/{product_id}/whiteboard"
        quote = browser.post(base + "/quote.json", data={
            "topic": "Почему лёд плавает?", "duration_seconds": "auto",
            "visual_review": "off", "max_api_calls": "auto",
        })
        assert quote.status_code == 200 and quote.json()["limit"] == 27
        assert quote.json()["allowed"]
        assert 'value="auto"' in browser.get(base).text
