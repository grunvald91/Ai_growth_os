"""Vector flow: direction, reveal timing, artwork protection and MP4."""
from dataclasses import replace
import io

import pytest
from PIL import Image, ImageDraw

from app.content.whiteboard.contracts import WhiteboardRegion, WhiteboardRegionPlan
from app.content.whiteboard.motion import MotionLiteRenderer
from app.content.whiteboard.motion_flow import draw_flow
from app.content.whiteboard.motion_style import MotionStyledRenderer
from test_motion_layers import directed
from test_whiteboard_render import assets, req, tone


def fixture(tone_bytes=None):
    item = assets(tone_bytes) if tone_bytes is not None else assets()
    image = Image.new("RGB", (180, 320), "white")
    draw = ImageDraw.Draw(image)
    draw.rectangle((50, 8, 130, 20), fill="black")
    draw.rectangle((20, 72, 55, 116), fill="red")
    draw.rectangle((120, 72, 155, 116), fill="blue")
    buf = io.BytesIO()
    image.save(buf, format="PNG")
    item = replace(item, image_png=buf.getvalue(), regions=WhiteboardRegionPlan(regions=[
        WhiteboardRegion(beat_index=0, box=(250, 10, 750, 100)),
        WhiteboardRegion(beat_index=0, box=(80, 200, 350, 390)),
        WhiteboardRegion(beat_index=1, box=(640, 200, 900, 390)),
    ]))
    return image, item


def test_flow_progress_and_heading_exclusion():
    image, item = fixture()
    renderer = MotionLiteRenderer(width=180, height=320, fps=5)
    flow = directed(item, "flow")
    fade = directed(item, "fade")
    early = renderer.frame(image, flow, (1.0, 1.0), 0.8)
    assert early.tobytes() == renderer.frame(image, fade, (1.0, 1.0), 0.8).tobytes()
    partial = renderer.frame(image, flow, (1.0, 1.0), 1.4)
    full = renderer.frame(image, flow, (1.0, 1.0), 1.8)
    color = (15, 118, 110)
    assert 0 < list(partial.getdata()).count(color) < list(full.getdata()).count(color)
    assert full.getpixel((40, 90)) == (255, 0, 0)
    assert full.getpixel((140, 90)) == (0, 0, 255)
    assert full.getpixel((90, 14)) == (0, 0, 0)
    assert renderer.frame(image, flow, (1.0, 1.0), 2.0).tobytes() == image.tobytes()


@pytest.mark.parametrize("source,target,tip", [
    ((15, 60, 50, 100), (120, 60, 155, 100), (117, 80)),
    ((120, 60, 155, 100), (15, 60, 50, 100), (53, 80)),
    ((60, 25, 100, 70), (60, 180, 100, 220), (80, 177)),
    ((60, 180, 100, 220), (60, 25, 100, 70), (80, 73)),
])
def test_flow_direction_and_obstacle(source, target, tip):
    image = Image.new("RGB", (180, 320), "white")
    frame = draw_flow(image, image.copy(), source, target, 1.0)
    assert frame.getpixel(tip) == (15, 118, 110)
    ImageDraw.Draw(image).point(tip, fill="black")
    assert draw_flow(image, image.copy(), source, target, 1.0).tobytes() == image.tobytes()


def test_flow_fallback_ambiguous_source():
    image, item = fixture()
    item = replace(item, regions=WhiteboardRegionPlan(regions=[
        *item.regions.regions, WhiteboardRegion(beat_index=0, box=(20, 500, 300, 700)),
    ]))
    renderer = MotionLiteRenderer(width=180, height=320, fps=5)
    assert renderer.frame(image, directed(item, "flow"), (1.0, 1.0), 1.7).tobytes() == renderer.frame(
        image, directed(item, "fade"), (1.0, 1.0), 1.7).tobytes()


def test_flow_mp4(tmp_path, tone):
    _, item = fixture(tone)
    renderer = MotionStyledRenderer(width=180, height=320, fps=5)
    out = tmp_path / "flow.mp4"
    assert abs(renderer.render_sync((directed(item, "flow"),) * 3, out, req()) - 30) < 0.1
    assert out.stat().st_size > 0
