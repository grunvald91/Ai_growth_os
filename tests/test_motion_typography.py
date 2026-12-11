"""Kinetic type is beat-timed, deterministic and constrained to the footer."""
from dataclasses import replace
import io

import pytest
from PIL import Image, ImageChops

from app.content.whiteboard.motion_direction import MotionScene
from app.content.whiteboard.motion_typography import BG, FG, ACCENT, draw_kinetic
from app.content.whiteboard.motion_style import MotionStyledRenderer
from app.content.whiteboard.motion import MotionLiteRenderer
from test_whiteboard_render import assets, req, tone


def directed(item, effect, label="Умная запись"):
    data = item.scene.model_dump()
    for beat in data["beats"]:
        beat.update(motion=effect, label=label)
    return replace(item, scene=MotionScene.model_validate(data))


@pytest.mark.parametrize("effect", ["type_rise", "type_words", "type_accent"])
def test_footer_only_and_end_frame(effect):
    item = directed(assets(), effect)
    plain = directed(assets(), "fade")
    renderer = MotionStyledRenderer(width=180, height=320, fps=5)
    raw = MotionLiteRenderer(width=180, height=320, fps=5)
    with Image.open(io.BytesIO(item.image_png)) as image:
        for elapsed in (0.0, 0.3, 0.55, 0.95, 1.3, 1.95):
            assert raw.frame(image, item, (1.0, 1.0), elapsed).tobytes() == raw.frame(
                image, plain, (1.0, 1.0), elapsed).tobytes()
            a = renderer.frame(image, item, (1.0, 1.0), elapsed)
            b = renderer.frame(image, plain, (1.0, 1.0), elapsed)
            assert a.crop((0, 0, 180, 278)).tobytes() == b.crop((0, 0, 180, 278)).tobytes()
        assert renderer.frame(image, item, (1.0, 1.0), 1.95).tobytes() == renderer.complete_frame(
            image, item).tobytes()


def panel(effect, progress, label="Умная запись"):
    image = Image.new("RGB", (720, 1280), BG)
    assert draw_kinetic(image, 1114, label, effect, progress)
    return image.crop((0, 1118, 720, 1280))


def test_words_reveal_and_accent():
    initial = panel("type_words", 0)
    middle = panel("type_words", 0.4)
    full = panel("type_words", 1)
    assert initial.getbbox()  # opaque background
    assert len(set(initial.getdata())) == 1
    assert 0 < list(middle.getdata()).count(FG) < list(full.getdata()).count(FG)
    assert panel("type_words", 1).tobytes() == panel("type_rise", 1).tobytes()
    accent = panel("type_accent", 1)
    assert ACCENT in set(accent.getdata())
    assert ImageChops.difference(full, accent).getbbox()


def test_long_phrase_fallback_and_no_artwork_change():
    image = Image.new("RGB", (180, 320), BG)
    assert not draw_kinetic(image, 278, "Щ" * 60, "type_words", 0.5)
    assert image.tobytes() == Image.new("RGB", image.size, BG).tobytes()
    assert not draw_kinetic(image, 318, "Текст", "type_rise", 1)


def test_kinetic_mp4(tmp_path, tone):
    item = directed(assets(tone), "type_words")
    renderer = MotionStyledRenderer(width=180, height=320, fps=5)
    out = tmp_path / "kinetic.mp4"
    assert abs(renderer.render_sync((item,) * 3, out, req()) - 30) < 0.1
    assert out.stat().st_size > 0
