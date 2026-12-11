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


def test_compound_camera_focus_differs_from_each_component():
    item = assets()
    renderer = MotionLiteRenderer(width=180, height=320, fps=5)
    with Image.open(io.BytesIO(item.image_png)) as image:
        frames = {effect: renderer.frame(image, directed(item, effect), (1.0, 1.0), 0.5)
                  for effect in ("fade", "focus", "camera", "camera_focus")}
        for effect in ("fade", "focus", "camera"):
            assert ImageChops.difference(frames["camera_focus"], frames[effect]).getbbox()
        assert frames["camera_focus"].getpixel((130, 230)) == (255, 255, 255)
        assert renderer.frame(image, directed(item, "camera_focus"), (1.0, 1.0), 2.0).tobytes() == image.tobytes()


def test_compound_layer_moves_two_isolated_regions_and_retains_future_region():
    item = replace(assets(), regions=WhiteboardRegionPlan(regions=[
        WhiteboardRegion(beat_index=0, box=(50, 50, 450, 350)),
        WhiteboardRegion(beat_index=0, box=(550, 50, 950, 350)),
        WhiteboardRegion(beat_index=1, box=(50, 600, 950, 950)),
    ]))
    image = Image.new("RGB", (180, 320), "white")
    draw = ImageDraw.Draw(image)
    draw.rectangle((20, 40, 65, 85), fill="red")
    draw.rectangle((110, 40, 155, 85), fill="blue")
    draw.rectangle((30, 210, 150, 280), fill="green")
    renderer = MotionLiteRenderer(width=180, height=320, fps=5)
    frames = {effect: renderer.frame(image, directed(item, effect), (1.0, 1.0), 0.5)
              for effect in ("fade", "layer", "focus", "layer_focus")}
    assert frames["layer"].tobytes() == frames["fade"].tobytes()
    for box in ((20, 40, 65, 85), (110, 40, 155, 85)):
        assert ImageChops.difference(frames["layer_focus"].crop(box),
                                     frames["focus"].crop(box)).getbbox()
    assert frames["layer_focus"].getpixel((90, 250)) == (255, 255, 255)
    assert renderer.frame(image, directed(item, "layer_focus"), (1.0, 1.0), 0.5).tobytes() == frames["layer_focus"].tobytes()
    assert renderer.frame(image, directed(item, "layer_focus"), (1.0, 1.0), 2.0).tobytes() == image.tobytes()


def test_compound_layer_focus_preserves_emphasis_when_layer_unsafe():
    item = assets()
    renderer = MotionLiteRenderer(width=180, height=320, fps=5)
    with Image.open(io.BytesIO(item.image_png)) as image:
        ImageDraw.Draw(image).line((18, 16, 50, 16), fill="black", width=2)
        assert renderer.frame(image, directed(item, "layer_focus"), (1.0, 1.0), 0.5).tobytes() == renderer.frame(
            image, directed(item, "focus"), (1.0, 1.0), 0.5).tobytes()


def test_compound_styled_mp4(tmp_path, tone):
    item = directed(assets(tone), "layer_focus")
    renderer = MotionStyledRenderer(width=180, height=320, fps=5)
    out = tmp_path / "compound.mp4"
    assert abs(renderer.render_sync((item,) * 3, out, req()) - 30) < 0.1
    assert out.stat().st_size > 0
