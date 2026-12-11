"""Parallax uses two isolated regions; no hidden pixels or extra providers."""
from dataclasses import replace
import io

import pytest
from PIL import Image, ImageChops, ImageDraw

from app.content.whiteboard.contracts import WhiteboardRegion, WhiteboardRegionPlan
from app.content.whiteboard.motion_direction import MotionScene
from app.content.whiteboard.motion import MotionLiteRenderer
from app.content.whiteboard.motion_style import MotionStyledRenderer
from test_whiteboard_render import assets, req, tone


def directed(item, effect):
    value = item.scene.model_dump()
    for beat in value["beats"]:
        beat["motion"] = "fade"
    value["beats"][1]["motion"] = effect
    return replace(item, scene=MotionScene.model_validate(value))


def fixture(audio=None, extra=False):
    item = assets(audio) if audio is not None else assets()
    image = Image.new("RGB", (180, 320), "white")
    draw = ImageDraw.Draw(image)
    draw.rectangle((50, 8, 130, 20), fill="black")
    draw.rectangle((22, 75, 58, 110), fill="red")
    draw.rectangle((120, 75, 155, 110), fill="blue")
    regions = [
        WhiteboardRegion(beat_index=0, box=(250, 10, 750, 100)),
        WhiteboardRegion(beat_index=0, box=(30, 200, 470, 450)),
        WhiteboardRegion(beat_index=1, box=(530, 200, 980, 450)),
    ]
    if extra:
        draw.rectangle((30, 200, 150, 280), fill="green")
        regions.append(WhiteboardRegion(beat_index=2, box=(50, 600, 950, 950)))
    buf = io.BytesIO()
    image.save(buf, format="PNG")
    if extra:
        scene = item.scene.model_copy(update={"beats": [*item.scene.beats, item.scene.beats[-1]]})
        item = replace(item, scene=scene, narration_chunks=(*item.narration_chunks, item.narration_chunks[-1]))
    return image, replace(item, image_png=buf.getvalue(), regions=WhiteboardRegionPlan(regions=regions))


def colored_bbox(image, box, color):
    crop = image.crop(box)
    # Detect faded artwork as well as fully revealed artwork by dominant channel.
    mask = Image.new("L", crop.size)
    mask.putdata([255 if pixel[color] > min(pixel) + 10 and
                  pixel[color] == max(pixel) else 0 for pixel in crop.getdata()])
    return mask.getbbox()


@pytest.mark.parametrize("elapsed,sign", [(1.25, 1), (1.75, -1)])
def test_two_planes_move_differentially_and_never_expose_future(elapsed, sign):
    image, item = fixture(extra=True)
    renderer = MotionLiteRenderer(width=180, height=320, fps=5)
    moving = renderer.frame(image, directed(item, "parallax"), (1., 1., 1.), elapsed)
    still = renderer.frame(image, directed(item, "fade"), (1., 1., 1.), elapsed)
    shifts = []
    for box, color in (((0, 60, 85, 145), 0), ((95, 60, 180, 145), 2)):
        original = colored_bbox(still, box, color)
        shifted = colored_bbox(moving, box, color)
        assert original is not None and shifted is not None
        shifts.append(shifted[0] - original[0])
        assert shifted[2] - original[2] == shifts[-1]
    assert 0 < sign * shifts[0] < sign * shifts[1]
    assert moving.getpixel((90, 250)) == (255, 255, 255)
    assert moving.crop((0, 0, 180, 40)).tobytes() == still.crop((0, 0, 180, 40)).tobytes()
    assert moving.tobytes() == renderer.frame(image, directed(item, "parallax"), (1., 1., 1.), elapsed).tobytes()


def test_parallax_returns_to_original_and_falls_back_atomically():
    image, item = fixture()
    renderer = MotionLiteRenderer(width=180, height=320, fps=5)
    for elapsed in (0.5, 1.0, 1.5, 2.0):
        assert renderer.frame(image, directed(item, "parallax"), (1., 1.), elapsed).tobytes() == renderer.frame(
            image, directed(item, "fade"), (1., 1.), elapsed).tobytes()
    ImageDraw.Draw(image).line((95, 64, 130, 64), fill="black", width=2)
    assert renderer.frame(image, directed(item, "parallax"), (1., 1.), 1.75).tobytes() == renderer.frame(
        image, directed(item, "fade"), (1., 1.), 1.75).tobytes()


def test_parallax_mp4(tmp_path, tone):
    _, item = fixture(tone)
    renderer = MotionStyledRenderer(width=180, height=320, fps=5)
    out = tmp_path / "parallax.mp4"
    assert abs(renderer.render_sync((directed(item, "parallax"),) * 3, out, req()) - 30) < 0.1
    assert out.stat().st_size > 0
