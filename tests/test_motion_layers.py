"""Regional motion is deterministic, bounded and needs no paid calls."""
from dataclasses import replace
import io
import json

from PIL import Image, ImageChops, ImageDraw
from app.content.whiteboard.motion import MotionLiteRenderer
from app.content.whiteboard.motion_style import MotionStyledRenderer
from app.content.whiteboard.motion_direction import MotionScene
from app.content.whiteboard.contracts import WhiteboardRegionPlan, WhiteboardRegion
from test_whiteboard_render import assets, req, tone


def directed(item, effect):
    return replace(item, scene=MotionScene.model_validate({
        "title": item.scene.title,
        "beats": [{**beat.model_dump(), "motion": effect} for beat in item.scene.beats],
    }))


def test_layer_moves_only_current_isolated_region():
    item = assets()
    renderer = MotionLiteRenderer(width=180, height=320, fps=5)
    with Image.open(io.BytesIO(item.image_png)) as image:
        for elapsed, box in ((0.5, (18, 16, 81, 96)), (1.5, (99, 192, 162, 304))):
            moving = renderer.frame(image, directed(item, "layer"), (1.0, 1.0), elapsed)
            fade = renderer.frame(image, directed(item, "fade"), (1.0, 1.0), elapsed)
            difference = ImageChops.difference(moving, fade).getbbox()
            assert difference is not None
            assert box[0] <= difference[0] < difference[2] <= box[2]
            assert box[1] <= difference[1] < difference[3] <= box[3]
            assert moving.tobytes() == renderer.frame(image, directed(item, "layer"), (1.0, 1.0), elapsed).tobytes()
        assert ImageChops.difference(renderer.frame(image, directed(item, "layer"),
            (1.0, 1.0), 2.0), image).getbbox() is None


def test_layer_falls_back_on_nonwhite_edge_and_multiple_regions():
    item = assets()
    renderer = MotionLiteRenderer(width=180, height=320, fps=5)
    with Image.open(io.BytesIO(item.image_png)) as image:
        ImageDraw.Draw(image).line((18, 16, 50, 16), fill="black", width=2)
        assert renderer.frame(image, directed(item, "layer"), (1.0, 1.0), 0.5).tobytes() == renderer.frame(
            image, directed(item, "fade"), (1.0, 1.0), 0.5).tobytes()
    multi = replace(item, regions=WhiteboardRegionPlan(regions=[*item.regions.regions,
        WhiteboardRegion(beat_index=0, box=(600, 50, 800, 300))]))
    with Image.open(io.BytesIO(item.image_png)) as image:
        assert renderer.frame(image, directed(multi, "layer"), (1.0, 1.0), 0.5).tobytes() == renderer.frame(
            image, directed(multi, "fade"), (1.0, 1.0), 0.5).tobytes()


def test_layered_styled_mp4(tmp_path, tone):
    item = directed(assets(tone), "layer")
    renderer = MotionStyledRenderer(width=180, height=320, fps=5)
    out = tmp_path / "layered.mp4"
    assert abs(renderer.render_sync((item,) * 3, out, req()) - 30) < 0.1
    assert json.loads(out.with_suffix(".json").read_text())["renderer"] == "motion_lite_styled_v1"

def test_rounding_shared_edge_does_not_dim_previous_beat():
    # Normalized boxes touch but do not overlap. Rounding can share a raster pixel.
    from dataclasses import replace
    from app.content.whiteboard.contracts import WhiteboardRegionPlan, WhiteboardRegion
    item = directed(assets(), "fade")
    item = replace(item, regions=WhiteboardRegionPlan(regions=[
        WhiteboardRegion(beat_index=0, box=(0, 0, 501, 1000)),
        WhiteboardRegion(beat_index=1, box=(501, 0, 1000, 1000)),
    ]))
    image = Image.new("RGB", (180, 320), "red")
    renderer = MotionLiteRenderer(width=180, height=320, fps=5)
    frame = renderer.frame(image, item, (1.0, 1.0), 1.1)
    assert frame.getpixel((90, 100)) == (255, 0, 0)
    assert frame.getpixel((110, 100)) != (255, 0, 0)
