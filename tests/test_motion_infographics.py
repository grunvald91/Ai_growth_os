"""Grounded numeric animation: schema, exact provenance, pixels and MP4."""
from dataclasses import replace
import io
import json

import pytest
from PIL import Image, ImageChops

from app.content.whiteboard.motion_direction import MotionScene, MotionStoryboard, parse_motion_storyboard
from app.content.whiteboard.motion_infographics import parse_infographic, supplied_infographic
from app.content.whiteboard.motion_style import MotionStyledRenderer
from test_motion_direction import payload, request
from test_whiteboard_render import assets, req, tone


@pytest.mark.parametrize("effect,label", [
    ("metric", "Заявки = 42 шт"),
    ("bars", "Январь = 12 шт; Февраль = 20 шт"),
    ("bars", "А = 0%; Б = 25,5%; В = 100%"),
])
def test_exact_source_line_and_checkpoint(effect, label):
    req = request().model_copy(update={"source_script": "Исходные данные:\n" + label})
    data = payload()
    data["scenes"][0]["beats"][0].update(motion=effect, label=label)
    plan = parse_motion_storyboard(json.dumps(data), req)
    assert plan.scenes[0].beats[0].motion == effect
    assert plan.scenes[0].beats[0].label == label
    assert MotionStoryboard.model_validate_json(plan.model_dump_json()) == plan
    # Numbers by themselves and a partial quote do not establish provenance.
    other = req.model_copy(update={"source_script": "Не подтверждено: " + label})
    assert not supplied_infographic(effect, label, other)
    fallback = parse_motion_storyboard(json.dumps(data), other)
    assert fallback.scenes[0].beats[0].motion == "fade"
    assert fallback.scenes[0].beats[0].label != label


@pytest.mark.parametrize("effect,label", [
    ("bars", "А = 12%; Б = 20 шт"),
    ("bars", "А = 12; А = 20"),
    ("bars", "А = 0; Б = 0"),
    ("bars", "А = -1; Б = 20"),
    ("metric", "А = 101%"),
    ("metric", "А = 1e99"),
    ("metric", "А = 10; Б = 20"),
    ("bars", "А = 10"),
])
def test_unsupported_numeric_contract(effect, label):
    assert parse_infographic(effect, label) is None


def directed(item, effect, label):
    data = item.scene.model_dump()
    for beat in data["beats"]:
        beat["motion"] = "fade"
    data["beats"][1].update(motion=effect, label=label)
    return replace(item, scene=MotionScene.model_validate(data))


def test_bar_animation_proportions_and_stable_artwork():
    item = directed(assets(), "bars", "А = 10; Б = 20")
    renderer = MotionStyledRenderer(width=180, height=320, fps=5)
    with Image.open(io.BytesIO(item.image_png)) as image:
        early = renderer.frame(image, item, (1.0, 1.0), 1.1)
        full = renderer.frame(image, item, (1.0, 1.0), 1.9)
        top = 320 - round(320 * 0.36)
        teal = (45, 212, 191)
        assert teal not in list(early.crop((0, top, 180, 320)).getdata())
        assert teal not in list(full.crop((0, 0, 180, top)).getdata())
        def longest(y1, y2):
            return max(sum(full.getpixel((x, y)) == teal for x in range(180))
                       for y in range(y1, y2))
        first = longest(top, top + (320-top)//2)
        second = longest(top + (320-top)//2, 320)
        assert first > 0
        assert abs(second - 2*first) <= 1
        assert ImageChops.difference(full, renderer.complete_frame(image, item)).getbbox() is None


def test_metric_changes_footer_and_preserves_artwork_layout():
    item = directed(assets(), "metric", "Заявки = 42 шт")
    renderer = MotionStyledRenderer(width=180, height=320, fps=5)
    with Image.open(io.BytesIO(item.image_png)) as image:
        early = renderer.frame(image, item, (1.0, 1.0), 1.65)
        late = renderer.frame(image, item, (1.0, 1.0), 1.95)
        top = 320 - round(320 * 0.36)
        assert ImageChops.difference(early.crop((0, 0, 180, top)),
                                    late.crop((0, 0, 180, top))).getbbox() is None
        assert ImageChops.difference(early.crop((0, top, 180, 320)),
                                    late.crop((0, top, 180, 320))).getbbox()


def test_infographic_mp4(tmp_path, tone):
    item = directed(assets(tone), "bars", "А = 10; Б = 20")
    renderer = MotionStyledRenderer(width=180, height=320, fps=5)
    out = tmp_path / "infographic.mp4"
    assert abs(renderer.render_sync((item,) * 3, out, req()) - 30) < 0.1
    assert out.stat().st_size > 0
