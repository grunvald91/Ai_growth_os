"""Real local media acceptance tests. Synthetic tones, no paid AI calls."""
import io
import json
import math
from pathlib import Path
import shutil
import subprocess
from uuid import uuid4

from PIL import Image, ImageDraw, ImageChops
import pytest

from app.content.whiteboard.contracts import (
    WhiteboardBeat, WhiteboardRegion, WhiteboardRegionPlan, WhiteboardRequest,
    WhiteboardScene, WhiteboardSceneAssets, WhiteboardStoryboard,
)
from app.content.whiteboard.pipeline import WhiteboardPipeline
from app.content.whiteboard.render import MarkerSweepRenderer
from app.privacy import PrivacyGateway


@pytest.fixture
def tone():
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("Local FFmpeg/FFprobe required")
    return subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=24000", "-t", "0.4", "-c:a", "libmp3lame", "-f", "mp3", "pipe:1"], capture_output=True, check=True).stdout


def assets(audio=b"ID3fixture"):
    scene = WhiteboardScene(title="Техническая проверка", beats=[
        WhiteboardBeat(label="Первый", narration="Это тестовый первый рисунок.", visual="Красный квадрат в верхней части"),
        WhiteboardBeat(label="Второй", narration="Это тестовый второй рисунок.", visual="Синий квадрат в нижней части"),
    ])
    image = Image.new("RGB", (180, 320), "white")
    draw = ImageDraw.Draw(image)
    draw.rectangle((25, 25, 65, 80), fill="red")
    draw.rectangle((110, 210, 150, 270), fill="blue")
    out = io.BytesIO()
    image.save(out, format="PNG")
    regions = WhiteboardRegionPlan(regions=[
        WhiteboardRegion(beat_index=0, box=(100, 50, 450, 300)),
        WhiteboardRegion(beat_index=1, box=(550, 600, 900, 950)),
    ])
    return WhiteboardSceneAssets(scene, out.getvalue(), (audio, audio), regions)


def req():
    return WhiteboardRequest(product_id=uuid4(), topic="Проверка синхронизации рисунков", request_generation=True)


def test_future_beat_is_hidden_and_previous_beat_remains_visible():
    item = assets()
    renderer = MarkerSweepRenderer(width=180, height=320, fps=5)
    with Image.open(io.BytesIO(item.image_png)) as image:
        first = renderer.frame(image, item, (1.0, 1.0), 0.9)
        second = renderer.frame(image, item, (1.0, 1.0), 1.9)
        assert first.getpixel((40, 40)) == (255, 0, 0)
        assert first.getpixel((130, 230)) == (255, 255, 255)
        assert second.getpixel((40, 40)) == (255, 0, 0)
        assert second.getpixel((130, 230)) == (0, 0, 255)


def incomplete_assets(audio=b"ID3fixture"):
    item = assets(audio)
    # Structurally valid detector output, but neither box contains the drawing.
    plan = WhiteboardRegionPlan(regions=[
        WhiteboardRegion(beat_index=0, box=(0, 0, 100, 50)),
        WhiteboardRegion(beat_index=1, box=(900, 950, 1000, 1000)),
    ])
    return WhiteboardSceneAssets(item.scene, item.image_png, item.narration_chunks, plan)


def test_omitted_drawing_is_swept_in_final_beat_before_scene_boundary():
    item = incomplete_assets()
    renderer = MarkerSweepRenderer(width=180, height=320, fps=5)
    with Image.open(io.BytesIO(item.image_png)) as image:
        early = renderer.frame(image, item, (1.0, 1.0), 0.9)
        middle = renderer.frame(image, item, (1.0, 1.0), 1.4)
        complete = renderer.frame(image, item, (1.0, 1.0), 1.9)
        assert early.getpixel((40, 40)) == (255, 255, 255)
        assert middle.getpixel((40, 40)) == (255, 0, 0)
        assert middle.getpixel((130, 230)) == (255, 255, 255)
        assert ImageChops.difference(complete, image).getbbox() is None


def test_completion_does_not_reveal_canvas_in_a_middle_beat():
    item = assets()
    scene = WhiteboardScene(title=item.scene.title, beats=[*item.scene.beats, item.scene.beats[-1]])
    regions = WhiteboardRegionPlan(regions=[*item.regions.regions,
        WhiteboardRegion(beat_index=2, box=(0, 950, 100, 1000))])
    extended = WhiteboardSceneAssets(scene, item.image_png, (b"audio",) * 3, regions)
    renderer = MarkerSweepRenderer(width=180, height=320, fps=5)
    image = Image.new("RGB", (180, 320), "black")
    middle = renderer.frame(image, extended, (1.0, 1.0, 1.0), 1.9)
    assert middle.getpixel((90, 160)) == (255, 255, 255)
    final = renderer.frame(image, extended, (1.0, 1.0, 1.0), 2.9)
    assert ImageChops.difference(final, image).getbbox() is None


def test_encoded_first_two_scenes_finish_drawing_even_with_incomplete_regions(tmp_path, tone):
    item = incomplete_assets(tone)
    renderer = MarkerSweepRenderer(width=180, height=320, fps=5)
    destination = tmp_path / "incomplete.mp4"
    renderer.render_sync((item,) * 3, destination, req())
    manifest = json.loads(destination.with_suffix(".json").read_text())
    assert manifest["completion_policy"] == "full_canvas_during_final_beat"
    ends = [beat["end"] for beat in manifest["beats"] if beat["beat"] == 1]
    indices = [math.ceil(end * renderer.fps) - 1 for end in ends]
    selection = "+".join(f"eq(n,{index})" for index in indices)
    frames = subprocess.run(["ffmpeg", "-v", "error", "-i", str(destination),
        "-vf", f"select='{selection}'", "-vsync", "0", "-f", "rawvideo",
        "-pix_fmt", "rgb24", "pipe:1"], capture_output=True, check=True).stdout
    frame_bytes = 180 * 320 * 3
    assert len(frames) == 3 * frame_bytes
    for index in range(3):
        image = Image.frombytes("RGB", (180, 320), frames[index * frame_bytes:(index + 1) * frame_bytes])
        red, green, blue = image.getpixel((40, 40))
        assert red > 200 and green < 50 and blue < 50
        red, green, blue = image.getpixel((130, 230))
        assert blue > 200 and red < 50 and green < 50


@pytest.mark.asyncio
async def test_pipeline_produces_real_vertical_mp4_audio_subtitles_cover_and_timeline(tmp_path, tone):
    item = assets(tone)
    class Planner:
        async def plan(self, request):
            return WhiteboardStoryboard(scenes=[item.scene] * 3)
    class Images:
        async def generate(self, scene, request):
            return item.image_png
    class Speech:
        async def synthesize(self, text, **kwargs):
            return tone
    class Regions:
        async def detect(self, scene, image_png):
            return item.regions
    pipeline = WhiteboardPipeline(storyboard=Planner(), images=Images(), speech=Speech(),
        regions=Regions(), renderer=MarkerSweepRenderer(width=180, height=320, fps=5), sanitizer=PrivacyGateway())
    destination = tmp_path / "pilot.mp4"
    result = await pipeline.produce(req(), destination, approval_verified=True)
    assert result.scene_count == 3 and abs(result.duration_seconds - 30) < 0.1
    probe = json.loads(subprocess.run(["ffprobe", "-v", "error", "-show_streams", "-of", "json", str(destination)], capture_output=True, check=True).stdout)
    assert {s["codec_name"] for s in probe["streams"]} == {"h264", "aac"}
    video = next(s for s in probe["streams"] if s["codec_type"] == "video")
    assert (video["width"], video["height"]) == (180, 320)
    manifest = json.loads(destination.with_suffix(".json").read_text())
    assert len(manifest["beats"]) == 6
    assert 0 < manifest["narration_seconds"] < 30
    assert all(b["end"] == a["start"] for b, a in zip(manifest["beats"], manifest["beats"][1:]))
    assert "Это тестовый первый рисунок." in destination.with_suffix(".srt").read_text()
    with Image.open(destination.with_suffix(".png")) as cover:
        assert cover.size == (180, 320)
    assert not list(tmp_path.glob(".whiteboard-*"))
    original = destination.read_bytes()
    with pytest.raises(FileExistsError):
        await pipeline.produce(req(), destination, approval_verified=True)
    assert destination.read_bytes() == original


def test_overlap_and_corrupt_audio_fail_without_publishing(tmp_path, tone):
    item = assets(tone)
    overlap = WhiteboardRegionPlan(regions=[
        WhiteboardRegion(beat_index=0, box=(0, 0, 700, 700)),
        WhiteboardRegion(beat_index=1, box=(500, 500, 1000, 1000)),
    ])
    renderer = MarkerSweepRenderer(width=180, height=320, fps=5)
    invalid = WhiteboardSceneAssets(item.scene, item.image_png, item.narration_chunks, overlap)
    with pytest.raises(ValueError, match="overlap"):
        renderer.render_sync((invalid,) * 3, tmp_path / "overlap.mp4", req())
    with pytest.raises(RuntimeError, match="media command"):
        renderer.render_sync((assets(b"broken audio"),) * 3, tmp_path / "broken.mp4", req())
    assert list(tmp_path.iterdir()) == []


def test_long_narration_is_not_truncated_or_sped_up(tmp_path, tone):
    long_audio = subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=24000", "-t", "6", "-c:a", "libmp3lame", "-f", "mp3", "pipe:1"], capture_output=True, check=True).stdout
    renderer = MarkerSweepRenderer(width=180, height=320, fps=5)
    # 6 beats x 6 s = 36 s of speech: the video grows to fit, nothing is cut.
    duration = renderer.render_sync((assets(long_audio),) * 3, tmp_path / "long.mp4", req())
    assert abs(duration - 37) < 0.1
    manifest = json.loads((tmp_path / "long.json").read_text())
    assert manifest["narration_seconds"] > 35.5 and manifest["beats"][-1]["end"] > 35.5
    too_long = subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=24000", "-t", "11", "-c:a", "libmp3lame", "-f", "mp3", "pipe:1"], capture_output=True, check=True).stdout
    with pytest.raises(ValueError, match="exceeds 60 seconds"):
        renderer.render_sync((assets(too_long),) * 3, tmp_path / "too-long.mp4", req())
    assert not (tmp_path / "too-long.mp4").exists()

def test_ease_is_bounded():
    from app.content.whiteboard.motion import ease
    assert ease(-1) == 0
    assert ease(2) == 1
    assert ease(0.5) == 0.5


def test_motion_frames_preserve_order_and_complete_image():
    from app.content.whiteboard.motion import MotionLiteRenderer
    item = assets()
    renderer = MotionLiteRenderer(width=180, height=320, fps=5)
    with Image.open(io.BytesIO(item.image_png)) as image:
        first = renderer.frame(image, item, (1.0, 1.0), 0.99)
        final = renderer.frame(image, item, (1.0, 1.0), 2.0)
        assert first.getpixel((40, 40)) == (255, 0, 0)
        assert first.getpixel((130, 230)) == (255, 255, 255)
        assert ImageChops.difference(final, image).getbbox() is None
        a = renderer.frame(image, item, (1.0, 1.0), 0.2)
        b = renderer.frame(image, item, (1.0, 1.0), 0.5)
        assert ImageChops.difference(a, b).getbbox() is not None
        assert a.size == b.size == image.size


def test_motion_uses_existing_mp4_pipeline(tmp_path, tone):
    from app.content.whiteboard.motion import MotionLiteRenderer
    item = assets(tone)
    destination = tmp_path / "motion.mp4"
    renderer = MotionLiteRenderer(width=180, height=320, fps=5)
    assert abs(renderer.render_sync((item,) * 3, destination, req()) - 30) < 0.1
    manifest = json.loads(destination.with_suffix(".json").read_text())
    assert manifest["renderer"] == "motion_lite_v1"
    assert manifest["completion_policy"] == "full_canvas_at_scene_boundary"
    assert len(manifest["beats"]) == 6
    assert all(destination.with_suffix(suffix).is_file() for suffix in (".mp4", ".json", ".png", ".srt"))


@pytest.mark.parametrize("motion", [False, True])
def test_video_brand_logo_and_end_card_are_rendered_without_provider(tmp_path, tone, motion):
    import hashlib
    from app.content.whiteboard.motion_style import MotionStyledRenderer
    out = io.BytesIO()
    Image.new("RGBA", (90, 50), (255, 0, 0, 255)).save(out, format="PNG")
    logo = out.getvalue()
    request = req().model_copy(update={"logo_position":"end_card", "logo_asset_id":uuid4(),
                                     "logo_sha256":hashlib.sha256(logo).hexdigest(),
                                     "visual_style":"motion_lite" if motion else "whiteboard_marker"})
    renderer = (MotionStyledRenderer if motion else MarkerSweepRenderer)(width=180,height=320,fps=5)
    renderer.logo_bytes = logo
    path = tmp_path / "brand.mp4"
    assert renderer.render_sync((assets(tone),)*3,path,request) == 30
    metadata = json.loads(path.with_suffix(".json").read_text())
    assert metadata["logo_sha256"] == request.logo_sha256 and metadata["logo_end_card"] is True
    frame = subprocess.check_output(["ffmpeg","-v","error","-ss","29","-i",str(path),"-frames:v","1","-f","image2pipe","-vcodec","png","pipe:1"])
    rgb = Image.open(io.BytesIO(frame)).convert("RGB")
    r,g,b = rgb.getpixel((90,160))
    assert r > 200 and g < 40 and b < 40
    renderer.logo_bytes = b"wrong"
    with pytest.raises(ValueError,match="Pinned logo"):
        renderer.render_sync((assets(tone),)*3,tmp_path/"bad.mp4",request)
    assert not (tmp_path/"bad.mp4").exists()


@pytest.mark.parametrize("kind", ["marker", "motion", "styled"])
def test_opening_hook_reveals_only_first_beat_without_changing_later_beats(kind):
    from app.content.whiteboard.motion import MotionLiteRenderer
    from app.content.whiteboard.motion_style import MotionStyledRenderer
    item = assets()
    renderer = {"marker": MarkerSweepRenderer, "motion": MotionLiteRenderer,
                "styled": MotionStyledRenderer}[kind](width=180, height=320, fps=5)
    with Image.open(io.BytesIO(item.image_png)) as image:
        first = renderer.frame(image, item, (4.0, 4.0), 0.0, opening=True)
        old_first = renderer.frame(image, item, (4.0, 4.0), 0.0)
        red, blue = ((46, 35), (125, 200)) if kind == "styled" else ((40, 40), (130, 230))
        assert first.getpixel(red) == (255, 0, 0)
        assert first.getpixel(blue) == (255, 255, 255)
        assert old_first.getpixel(red) == (255, 255, 255)
        for elapsed in (4.0, 5.0, 7.9):
            normal = renderer.frame(image, item, (4.0, 4.0), elapsed)
            opening = renderer.frame(image, item, (4.0, 4.0), elapsed, opening=True)
            assert normal.tobytes() == opening.tobytes()
        if kind == "styled":
            # The first label is already visible at t=0, not fading from navy.
            assert first.crop((0, 280, 180, 320)).tobytes() != old_first.crop((0, 280, 180, 320)).tobytes()


@pytest.mark.parametrize("kind", ["marker", "styled"])
def test_encoded_mp4_starts_with_visible_hook_and_no_future_diagram(tmp_path, tone, kind):
    from app.content.whiteboard.motion_style import MotionStyledRenderer
    renderer = (MarkerSweepRenderer if kind == "marker" else MotionStyledRenderer)(
        width=180, height=320, fps=5)
    item = assets(tone)
    destination = tmp_path / "opening.mp4"
    assert renderer.render_sync((item,) * 3, destination, req()) == 30
    frame = subprocess.run(["ffmpeg", "-v", "error", "-i", str(destination),
        "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1"],
        capture_output=True, check=True).stdout
    first = Image.frombytes("RGB", (180, 320), frame)
    red = sum(r > 180 and g < 80 and b < 80 for r, g, b in first.getdata())
    blue = sum(b > 180 and r < 80 and g < 80 for r, g, b in first.getdata())
    assert red > 200
    assert blue < 10
    manifest = json.loads(destination.with_suffix(".json").read_text())
    assert manifest["opening_policy"] == "first_beat_visible_from_frame_zero_v1"
    assert manifest["opening_fallback"] is None
    assert manifest["beats"][0]["start"] == 0
    assert len(manifest["beats"]) == 6


@pytest.mark.parametrize("kind", ["marker", "styled"])
def test_empty_opening_region_uses_existing_label_without_showing_future(tmp_path, tone, kind):
    from app.content.whiteboard.motion_style import MotionStyledRenderer
    renderer = (MarkerSweepRenderer if kind == "marker" else MotionStyledRenderer)(
        width=180, height=320, fps=5)
    item = incomplete_assets(tone)
    destination = tmp_path / "empty-opening.mp4"
    assert renderer.render_sync((item,) * 3, destination, req()) == 30
    frame = subprocess.check_output(["ffmpeg", "-v", "error", "-i", str(destination),
        "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1"])
    first = Image.frombytes("RGB", (180, 320), frame)
    # The fallback shows only the existing first label, not unrelated artwork.
    assert first.crop((10, 125, 170, 195)).convert("L").point(
        lambda value: 255 if value < 100 else 0).getbbox() is not None
    assert first.getpixel((40, 40)) == (255, 255, 255)
    assert first.getpixel((130, 230)) == (255, 255, 255)
    manifest = json.loads(destination.with_suffix(".json").read_text())
    assert manifest["opening_fallback"] == "label_only"
    assert len(manifest["beats"]) == 6



@pytest.mark.parametrize("kind", ["marker", "styled"])
def test_opening_cover_and_middle_cta_never_show_future_art(tmp_path, kind, tone):
    from app.content.whiteboard.motion_style import MotionStyledRenderer
    renderer = (MarkerSweepRenderer if kind == "marker" else MotionStyledRenderer)(
        width=180, height=320, fps=10)
    long_tone = subprocess.check_output(["ffmpeg", "-v", "error", "-f", "lavfi",
        "-i", "sine=frequency=440:sample_rate=24000", "-t", "2.5", "-c:a", "libmp3lame",
        "-f", "mp3", "pipe:1"])
    scene = WhiteboardScene(title="Почему корабль плавает?", beats=[
        WhiteboardBeat(label="Сталь тонет. Корабль плавает?", narration="Масса большая, а корабль плавает.", visual="Красный квадрат"),
        WhiteboardBeat(label="Подписка и лайк", narration="Подпишитесь и поставьте лайк!", visual="Зелёный квадрат"),
        WhiteboardBeat(label="Ответ", narration="Корабль вытесняет достаточно воды.", visual="Синий квадрат"),
    ])
    image = Image.new("RGB", (180, 320), "white")
    draw = ImageDraw.Draw(image)
    draw.rectangle((30, 25, 100, 75), fill="red")
    draw.rectangle((30, 115, 100, 165), fill="green")
    draw.rectangle((30, 225, 100, 275), fill="blue")
    out = io.BytesIO()
    image.save(out, format="PNG")
    regions = WhiteboardRegionPlan(regions=[
        WhiteboardRegion(beat_index=0, box=(0, 0, 1000, 300)),
        WhiteboardRegion(beat_index=1, box=(0, 350, 1000, 600)),
        WhiteboardRegion(beat_index=2, box=(0, 650, 1000, 1000)),
    ])
    item = WhiteboardSceneAssets(scene, out.getvalue(), (long_tone, tone, tone), regions)
    request = WhiteboardRequest(product_id=uuid4(), topic="Почему корабль плавает?",
        duration_seconds="auto", scenes=6, cta_position="middle",
        call_to_action="Подпишитесь и поставьте лайк!",
        visual_style="motion_lite" if kind == "styled" else "whiteboard_marker")
    path = tmp_path / "middle.mp4"
    renderer.render_sync((item,), path, request)
    metadata = json.loads(path.with_suffix(".json").read_text())
    cta = metadata["cta_timing"]
    assert cta["status"] == "measured"
    assert cta["start_seconds"] == metadata["beats"][1]["start"]
    assert cta["end_seconds"] == metadata["beats"][1]["end"]
    assert cta["advisory"] == "CTA_OUTSIDE_MIDDLE_RANGE"
    def blue(frame):
        return sum(b > 180 and r < 80 and g < 80 for r, g, b in frame.getdata())
    def read_at(t):
        data = subprocess.check_output(["ffmpeg", "-v", "error", "-ss", str(t),
            "-i", str(path), "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1"])
        return Image.frombytes("RGB", (180, 320), data)
    with Image.open(path.with_suffix(".png")) as cover:
        assert blue(cover.convert("RGB")) == 0
        assert sum(r > 180 and g < 80 and b < 80 for r,g,b in cover.convert("RGB").getdata()) > 200
        assert cover.getpixel((0, 319)) == (18, 35, 54)
    for t in (0, .5, 1, 2, metadata["beats"][1]["start"] + .1):
        assert blue(read_at(t)) < 10
    assert blue(read_at(metadata["beats"][2]["end"] + .1)) > 200


@pytest.mark.parametrize("kind", ["marker", "styled"])
def test_subframe_final_beat_does_not_spoil_answer_before_cta_ends(tmp_path, tone, kind):
    from app.content.whiteboard.motion_style import MotionStyledRenderer
    import wave
    renderer = (MarkerSweepRenderer if kind == "marker" else MotionStyledRenderer)(
        width=180, height=320, fps=5)
    # Exact decoded durations: CTA ends at 2.05s, the answer at 2.1s.
    def audio(samples):
        out = io.BytesIO()
        with wave.open(out, "wb") as stream:
            stream.setnchannels(1)
            stream.setsampwidth(2)
            stream.setframerate(24000)
            stream.writeframes(b"\x00\x00" * samples)
        return out.getvalue()
    item = assets(tone)
    scene = WhiteboardScene(title=item.scene.title, beats=[item.scene.beats[0],
        WhiteboardBeat(label="Подписка и лайк", narration="Подпишитесь и поставьте лайк!", visual="Белая область"),
        item.scene.beats[1]])
    plan = WhiteboardRegionPlan(regions=[item.regions.regions[0],
        WhiteboardRegion(beat_index=1, box=(0, 320, 1000, 550)),
        WhiteboardRegion(beat_index=2, box=item.regions.regions[1].box)])
    extended = WhiteboardSceneAssets(scene, item.image_png,
        (audio(24000), audio(25200), audio(1200)), plan)
    request = WhiteboardRequest(product_id=uuid4(), topic="Проверка короткой разгадки",
        duration_seconds="auto", scenes=6, cta_position="middle",
        call_to_action="Подпишитесь и поставьте лайк!")
    path = tmp_path / "subframe.mp4"
    renderer.render_sync((extended,), path, request)
    metadata = json.loads(path.with_suffix(".json").read_text())
    assert metadata["cta_timing"]["end_seconds"] == pytest.approx(2.05)
    data = subprocess.check_output(["ffmpeg", "-v", "error", "-i", str(path),
        "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1"])
    frame_bytes = 180 * 320 * 3
    def blue(index):
        frame = Image.frombytes("RGB", (180, 320), data[index*frame_bytes:(index+1)*frame_bytes])
        return sum(b > 180 and r < 80 and g < 80 for r, g, b in frame.getdata())
    assert blue(10) < 10  # t=2.0, still CTA
    assert blue(11) > 200  # t=2.2, answer visible in final hold


@pytest.mark.parametrize("kind", ["marker", "styled"])
@pytest.mark.parametrize("target,scene_count", [(30, 3), (60, 6), ("auto", 3)])
def test_quality_v2_finishes_after_narration_not_preset(tmp_path, tone, kind, target, scene_count):
    from app.content.whiteboard.motion_style import MotionStyledRenderer
    renderer = (MotionStyledRenderer if kind == "styled" else MarkerSweepRenderer)(
        width=180, height=320, fps=5)
    request = req().model_copy(update={
        "duration_seconds": target, "scenes": 6 if target == "auto" else scene_count,
        "quality_policy_version": 2,
        "visual_style": "motion_lite" if kind == "styled" else "whiteboard_marker",
    })
    path = tmp_path / "short.mp4"
    renderer.render_sync((assets(tone),) * scene_count, path, request)
    metadata = json.loads(path.with_suffix(".json").read_text())
    narration = metadata["narration_seconds"]
    tail = metadata["duration_seconds"] - narration
    assert 0.49 <= tail <= 0.5 + 1 / renderer.fps + 0.02
    assert metadata["beats"][-1]["end"] == narration
    assert metadata["duration_seconds"] < 30
    assert path.with_suffix(".srt").is_file()


@pytest.mark.parametrize("kind", ["marker", "styled"])
def test_quality_v2_preserves_two_second_logo_card(tmp_path, tone, kind):
    import hashlib
    from app.content.whiteboard.motion_style import MotionStyledRenderer
    renderer = (MotionStyledRenderer if kind == "styled" else MarkerSweepRenderer)(
        width=180, height=320, fps=5)
    out = io.BytesIO()
    Image.new("RGBA", (90, 50), (255, 0, 0, 255)).save(out, format="PNG")
    logo = out.getvalue()
    renderer.logo_bytes = logo
    request = req().model_copy(update={
        "quality_policy_version": 2, "logo_position": "end_card",
        "logo_asset_id": uuid4(), "logo_sha256": hashlib.sha256(logo).hexdigest(),
        "visual_style": "motion_lite" if kind == "styled" else "whiteboard_marker",
    })
    path = tmp_path / "card.mp4"
    renderer.render_sync((assets(tone),) * 3, path, request)
    metadata = json.loads(path.with_suffix(".json").read_text())
    assert metadata["logo_end_card"] is True
    assert 1.99 <= metadata["duration_seconds"] - metadata["narration_seconds"] <= 2.22
    frame = subprocess.check_output(["ffmpeg", "-v", "error", "-ss",
        str(metadata["duration_seconds"] - 0.5), "-i", str(path),
        "-frames:v", "1", "-f", "image2pipe", "-vcodec", "png", "pipe:1"])
    r, g, b = Image.open(io.BytesIO(frame)).convert("RGB").getpixel((90, 160))
    assert r > 200 and g < 40 and b < 40
