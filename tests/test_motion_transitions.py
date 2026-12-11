"""Scene-entry transition preserves the existing media and beat timeline."""
from dataclasses import replace
import io
import json
import subprocess

from PIL import Image, ImageDraw
import pytest

from app.content.whiteboard.motion_style import MotionStyledRenderer
from app.content.whiteboard.render import MarkerSweepRenderer
from test_motion_style import directed
from test_whiteboard_render import assets, req, tone


def test_cross_dissolve_is_bounded_and_has_exact_endpoints():
    renderer = MotionStyledRenderer(width=180, height=320, fps=20)
    old = Image.new("RGB", (180, 320), (255, 0, 0))
    new = Image.new("RGB", (180, 320), (0, 0, 255))
    assert renderer.scene_entry_seconds(2.0) == 0.35
    assert renderer.scene_entry_seconds(0.8) == 0.2
    assert renderer.scene_entry_seconds(0.2) == 0
    assert MarkerSweepRenderer().scene_entry_seconds(2.0) == 0
    assert renderer.scene_entry_frame(old, new, -1).tobytes() == old.tobytes()
    assert renderer.scene_entry_frame(old, new, 2).tobytes() == new.tobytes()
    assert renderer.scene_entry_frame(old, new, 0.5).getpixel((90, 160)) == (127, 0, 127)


def test_transition_does_not_expose_future_beat():
    item = directed(assets(), "fade")
    renderer = MotionStyledRenderer(width=180, height=320, fps=20)
    with Image.open(io.BytesIO(item.image_png)) as image:
        current = renderer.frame(image, item, (1., 1.), 0.15)
        old = Image.new("RGB", current.size, "white")
        result = renderer.scene_entry_frame(old, current, 0.5)
        # Second diagram is still hidden even during cross-dissolve.
        assert current.getpixel((125, 210)) == (255, 255, 255)
        assert result.getpixel((125, 210)) == (255, 255, 255)
        assert current.tobytes() != result.tobytes()


def test_encoded_transition_runs_only_at_scene_entries_and_preserves_audio(tmp_path, tone):
    class Spy(MotionStyledRenderer):
        def __init__(self):
            super().__init__(width=180, height=320, fps=10)
            self.calls = []
            self.completed = 0

        def scene_entry_frame(self, previous, current, progress):
            self.calls.append(progress)
            return super().scene_entry_frame(previous, current, progress)

        def complete_frame(self, image, item):
            self.completed += 1
            return super().complete_frame(image, item)

    class WithoutTransition(MotionStyledRenderer):
        def scene_entry_seconds(self, first_beat_seconds):
            return 0.0

    audio = subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
        "sine=frequency=440:sample_rate=24000", "-t", "1.6", "-c:a", "libmp3lame",
        "-f", "mp3", "pipe:1"], capture_output=True, check=True).stdout
    item = directed(assets(audio), "fade")
    image = Image.new("RGB", (180, 320), "white")
    draw = ImageDraw.Draw(image)
    draw.rectangle((25, 25, 65, 80), fill="green")
    draw.rectangle((110, 210, 150, 270), fill="orange")
    buf = io.BytesIO()
    image.save(buf, format="PNG")
    other = replace(item, image_png=buf.getvalue())
    scenes = (item, other, item)
    request = req()
    old, new = tmp_path / "without.mp4", tmp_path / "transition.mp4"
    renderer = Spy()
    assert renderer.render_sync(scenes, new, request) == 30
    assert WithoutTransition(width=180, height=320, fps=10).render_sync(scenes, old, request) == 30
    assert 4 <= len(renderer.calls) <= 8
    assert all(0 <= p < 1 for p in renderer.calls)
    assert renderer.completed == 3
    assert old.with_suffix(".srt").read_bytes() == new.with_suffix(".srt").read_bytes()
    a, b = [json.loads(p.with_suffix(".json").read_text()) for p in (old, new)]
    assert a["beats"] == b["beats"]
    assert a["narration_seconds"] == b["narration_seconds"]
    assert a["video_sha256"] != b["video_sha256"]
    def decoded_audio(path):
        return subprocess.run(["ffmpeg", "-v", "error", "-i", str(path),
            "-map", "0:a:0", "-f", "s16le", "pipe:1"], capture_output=True, check=True).stdout
    assert decoded_audio(old) == decoded_audio(new)
