"""Offline visual direction contract and one-call provider tests."""
import io
import json
from dataclasses import replace

from PIL import Image, ImageChops
from pydantic import ValidationError
import pytest

from app.content.whiteboard.adapters import storyboard_schema
from app.content.whiteboard.motion import MotionLiteRenderer
from app.content.whiteboard.motion_direction import (
    MotionStoryboard, MotionStoryboardProvider, MotionScene, parse_motion_storyboard,
    motion_storyboard_schema,
)
from app.content.whiteboard.pipeline import WhiteboardPipeline
from app.content.whiteboard.checkpoints import CheckpointStore
from app.llm.schemas import LLMResponse
from app.llm.service import LLMService
from app.privacy import PrivacyGateway
from test_whiteboard import request, storyboard, FakeImages, FakeSpeech, FakeRegions, FakeRenderer
from test_whiteboard_render import assets


def payload():
    value = storyboard().model_dump()
    for scene in value["scenes"]:
        for beat, effect in zip(scene["beats"], ("camera", "focus"), strict=True):
            beat["motion"] = effect
    return value


def test_motion_schema_is_separate_and_strict():
    legacy = storyboard_schema(3)
    assert "motion" not in legacy["$defs"]["WhiteboardBeat"]["properties"]
    schema = motion_storyboard_schema(3)
    assert schema["properties"]["scenes"]["minItems"] == 3
    assert schema["$defs"]["MotionScene"]["properties"]["beats"]["maxItems"] == 2
    assert schema["$defs"]["MotionBeat"]["properties"]["motion"]["enum"] == ["fade", "camera", "focus", "pointer", "layer",
        "layer_focus", "layer_pointer", "camera_focus", "flow", "metric", "bars", "type_rise", "type_words", "type_accent", "parallax"]
    value = payload()
    value["scenes"][0]["beats"][0]["motion"] = "eval"
    with pytest.raises(ValidationError):
        MotionStoryboard.model_validate(value)
    value = payload()
    value["scenes"][0]["beats"][0]["javascript"] = "arbitrary"
    with pytest.raises(ValidationError):
        MotionStoryboard.model_validate(value)
    value = payload()
    del value["scenes"][0]["beats"][0]["motion"]
    with pytest.raises(ValidationError):
        MotionStoryboard.model_validate(value)


def test_motion_closing_and_checkpoint_roundtrip():
    planned = parse_motion_storyboard(json.dumps(payload()), request())
    assert planned.scenes[0].beats[0].motion == "camera"
    assert planned.scenes[-1].beats[-1].motion == "fade"
    assert MotionStoryboard.model_validate_json(planned.model_dump_json()) == planned
    assert [len(scene.beats) for scene in planned.scenes] == [2, 2, 3]
    value = payload()
    value["scenes"][0]["beats"].append(value["scenes"][0]["beats"][0].copy())
    with pytest.raises(ValueError, match="exactly two"):
        parse_motion_storyboard(json.dumps(value), request())


@pytest.mark.asyncio
async def test_motion_provider_uses_one_call_and_pipeline_keeps_contract(tmp_path):
    class Provider:
        calls = 0

        async def generate(self, req):
            self.calls += 1
            assert req.model == "test-model"
            assert "motion" in req.system_prompt
            assert "MotionBeat" in req.response_schema["$defs"]
            return LLMResponse(model="test-model", content=json.dumps(payload(), ensure_ascii=False))

    # FakeRegions for the final scene must include the locally appended CTA.
    class Regions(FakeRegions):
        async def detect(self, scene, image_png):
            from app.content.whiteboard.contracts import WhiteboardRegion, WhiteboardRegionPlan
            return WhiteboardRegionPlan(regions=[
                WhiteboardRegion(beat_index=i, box=(0, i * 300, 1000, (i + 1) * 300))
                for i in range(len(scene.beats))
            ])

    class Renderer(FakeRenderer):
        async def render(self, scenes, destination, request):
            assert all(isinstance(item.scene, MotionScene) for item in scenes)
            return await super().render(scenes, destination, request)

    provider = Provider()
    service = LLMService(privacy_gateway=PrivacyGateway(), provider=provider)
    planner = MotionStoryboardProvider(service, model="test-model")
    req = request(request_generation=True)
    store = CheckpointStore(tmp_path / "run", req, models={"storyboard": "test-model", "image": "test-image",
        "speech": "test-speech", "regions": "test-vision"})
    pipeline = WhiteboardPipeline(
        storyboard=planner, storyboard_contract=MotionStoryboard, images=FakeImages(),
        speech=FakeSpeech(), regions=Regions(), renderer=Renderer(), sanitizer=PrivacyGateway(),
        checkpoints=store,
    )
    result = await pipeline.produce(req, tmp_path / "test.mp4", approval_verified=True)
    assert provider.calls == 1
    assert isinstance(result.storyboard, MotionStoryboard)
    async def must_not_call():
        pytest.fail("A cached storyboard must not require another paid call")
    cached = await store.json_stage("storyboard", must_not_call, MotionStoryboard)
    assert cached == result.storyboard


def test_direction_changes_frame_without_new_asset():
    item = assets()
    renderer = MotionLiteRenderer(width=180, height=320, fps=5)
    frames = {}
    with Image.open(io.BytesIO(item.image_png)) as image:
        for effect in ("fade", "camera", "focus"):
            scene = MotionScene.model_validate({
                "title": item.scene.title,
                "beats": [{**beat.model_dump(), "motion": effect} for beat in item.scene.beats],
            })
            directed = replace(item, scene=scene)
            frames[effect] = renderer.frame(image, directed, (1.0, 1.0), 0.5)
            assert frames[effect].size == image.size
            assert frames[effect].getpixel((130, 230)) == (255, 255, 255)
            assert ImageChops.difference(renderer.frame(image, directed, (1.0, 1.0), 2.0), image).getbbox() is None
        assert ImageChops.difference(frames["fade"], frames["camera"]).getbbox()
        assert ImageChops.difference(frames["fade"], frames["focus"]).getbbox()


@pytest.mark.parametrize("preset", ["layer_focus", "layer_pointer", "camera_focus", "flow",
    "type_rise", "type_words", "type_accent", "parallax"])
def test_compound_presets_roundtrip_and_keep_closing_fade(preset):
    value = payload()
    value["scenes"][0]["beats"][0]["motion"] = preset
    planned = parse_motion_storyboard(json.dumps(value), request())
    assert planned.scenes[0].beats[0].motion == preset
    assert planned.scenes[-1].beats[-1].motion == "fade"
    assert MotionStoryboard.model_validate_json(planned.model_dump_json()) == planned
