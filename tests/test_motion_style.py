"""Offline visual style and safe typography, zero provider calls."""
import base64
import io
import json
from dataclasses import replace

import httpx
from PIL import Image, ImageChops
import pytest

from app.content.whiteboard.adapters import ClaudeHubGeminiImageProvider
from app.content.whiteboard.motion_direction import MotionScene
from app.content.whiteboard.motion import MotionLiteRenderer
from app.content.whiteboard.motion_style import MotionStyledRenderer
from test_whiteboard_render import assets, req, tone


def directed(item, effect="pointer"):
    scene = MotionScene.model_validate({"title": item.scene.title, "beats": [
        {**beat.model_dump(), "motion": effect} for beat in item.scene.beats
    ]})
    return replace(item, scene=scene)


@pytest.mark.asyncio
async def test_styled_prompt_without_changing_transport():
    item = assets()
    bodies = []
    def handler(request):
        bodies.append(json.loads(request.content))
        return httpx.Response(200, json={"data": [{"b64_json": base64.b64encode(item.image_png).decode()}]})
    async with httpx.AsyncClient(base_url="https://api.claudehub.fun/v1/", transport=httpx.MockTransport(handler)) as client:
        provider = ClaudeHubGeminiImageProvider(api_key="test-key", base_url="https://api.claudehub.fun/v1", client=client)
        await provider.generate(item.scene, req())
        await provider.generate(directed(item).scene, req())
    assert len(bodies) == 2
    assert "whiteboard explainer" in bodies[0]["prompt"]
    assert "Modern editorial educational illustration" in bodies[1]["prompt"]
    assert "side by side or as two wide horizontal bands" in bodies[1]["prompt"]
    assert "never split a single mechanism" in bodies[1]["prompt"]
    assert item.scene.beats[0].narration in bodies[1]["prompt"]
    assert {k: v for k, v in bodies[0].items() if k != "prompt"} == {k: v for k, v in bodies[1].items() if k != "prompt"}


def test_pointer_and_footer_are_bounded():
    item = directed(assets())
    plain = directed(assets(), "fade")
    renderer = MotionLiteRenderer(width=180, height=320, fps=5)
    styled = MotionStyledRenderer(width=180, height=320, fps=5)
    with Image.open(io.BytesIO(item.image_png)) as image:
        pointer = renderer.frame(image, item, (1.0, 1.0), 0.5)
        fade = renderer.frame(image, plain, (1.0, 1.0), 0.5)
        assert ImageChops.difference(pointer, fade).getbbox()
        assert pointer.getpixel((130, 230)) == (255, 255, 255)
        first = styled.frame(image, item, (1.0, 1.0), 0.5)
        final = styled.complete_frame(image, item)
        assert first.size == final.size == image.size
        assert final.getpixel((0, 319)) == (18, 35, 54)
        assert ImageChops.difference(first, final).getbbox()
        long = styled._compose(image, "Щ" * 60)
        assert long.size == image.size
        # The artwork is independent of footer text.
        assert ImageChops.difference(long.crop((0, 0, 180, 278)), final.crop((0, 0, 180, 278))).getbbox() is None


def test_styled_mp4(tmp_path, tone):
    item = directed(assets(tone))
    out = tmp_path / "styled.mp4"
    renderer = MotionStyledRenderer(width=180, height=320, fps=5)
    assert abs(renderer.render_sync((item,) * 3, out, req()) - 30) < 0.1
    metadata = json.loads(out.with_suffix(".json").read_text())
    assert metadata["renderer"] == "motion_lite_styled_v1"
    assert metadata["completion_policy"] == "full_artwork_with_label_at_scene_boundary"

def test_held_frame_is_composed_once_per_scene(tmp_path, tone):
    class CountedRenderer(MotionStyledRenderer):
        def __init__(self):
            super().__init__(width=180, height=320, fps=5)
            self.completed = 0

        def complete_frame(self, image, item):
            self.completed += 1
            return super().complete_frame(image, item)

    renderer = CountedRenderer()
    item = directed(assets(tone))
    out = tmp_path / "cached-tail.mp4"
    assert renderer.render_sync((item,) * 3, out, req()) == 30
    assert renderer.completed == 3
