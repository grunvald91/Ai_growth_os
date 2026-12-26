"""Offline media readiness tests: synthetic inputs only, no model calls."""
from array import array
import hashlib
import io
import wave
import json
from pathlib import Path
import shutil
import subprocess
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.content.whiteboard.contracts import (
    DEFAULT_CALL_TO_ACTION, WhiteboardRequest,
)
from app.content.whiteboard.media_validation import (
    MediaReadinessError, SAMPLE_RATE, validate_media_readiness, validate_media_report,
    validate_speech_clip,
)


def _stamp(seconds):
    ms = round(seconds * 1000)
    return f"{ms // 3600000:02}:{ms // 60000 % 60:02}:{ms // 1000 % 60:02},{ms % 1000:03}"


def _fixture(*, content=None, times=None, cta=DEFAULT_CALL_TO_ACTION, custom=False, position="end"):
    content = content or ["Вода испаряется и переходит в газ.", "При охлаждении пар снова становится водой.",
                          "Охлаждение уменьшает скорость движения молекул.", "Поэтому образуются мелкие капли воды."]
    n = len(content) // 2
    request = WhiteboardRequest(product_id=uuid4(), topic="Почему образуется туман?",
                                duration_seconds="auto", scenes=6,
                                quality_policy_version=2, cta_position=position,
                                call_to_action=cta if custom else "")
    beats = [SimpleNamespace(narration=x) for x in content]
    scenes = [SimpleNamespace(scene=SimpleNamespace(beats=beats[i:i + 2]))
              for i in range(0, len(beats), 2)]
    if position == "end":
        scenes[-1].scene.beats.append(SimpleNamespace(narration=cta))
    elif position == "start":
        scenes[0].scene.beats.insert(1, SimpleNamespace(narration=cta))
    elif position == "middle":
        i = (n - 1) // 2
        scenes[i].scene.beats.insert(1 if n % 2 else 2, SimpleNamespace(narration=cta))
    flattened = [(i, j, beat.narration) for i, scene in enumerate(scenes)
                 for j, beat in enumerate(scene.scene.beats)]
    times = times or [3.0] * len(flattened)
    timeline, cues = [], []
    offset = 0.0
    for idx, ((i, j, narration), duration) in enumerate(zip(flattened, times, strict=True), 1):
        end = offset + duration
        timeline.append({"scene": i, "beat": j, "start": offset, "end": end})
        cues.append(f"{idx}\n{_stamp(offset)} --> {_stamp(end)}\n{narration}\n")
        offset = end
    total = offset + 0.5
    manifest = {"product_id": str(request.product_id), "width": 90, "height": 160,
                "duration_seconds": total, "narration_seconds": offset, "beats": timeline}
    probe = {"streams": [
        {"codec_type": "video", "codec_name": "h264", "width": 90, "height": 160,
         "start_time": "0", "duration": str(total)},
        {"codec_type": "audio", "codec_name": "aac", "start_time": "0", "duration": str(total)},
    ], "format": {"duration": str(total)}}
    pcm = array("h", [1000]) * round(offset * SAMPLE_RATE)
    pcm.extend(array("h", [0]) * round(0.5 * SAMPLE_RATE))
    return dict(probe=probe, manifest=manifest, caption_text="\n".join(cues),
                pcm=pcm, scenes=tuple(scenes), request=request, reported_duration=total)


def test_adaptive_answer_is_not_required_to_last_thirty_or_sixty_seconds():
    spec = _fixture()
    report = validate_media_report(**spec)
    assert report["duration_seconds"] == 15.5
    assert report["content_seconds"] == 12
    assert report["caption_count"] == 5
    assert report["cta_fraction"] == 0.2


def test_synthetic_collapsed_scientific_video_rejected_despite_valid_mp4():
    # Reproduces the class of defect: four short incomplete factual fragments,
    # a disproportionate CTA, total MP4 roughly 12s; no customer content.
    spec = _fixture(content=["Tiny drop...", "...gas...", "cold vapor...", "...result..."],
                    times=[1.5, 1.5, 1.6, 2.0, 4.85])
    assert spec["reported_duration"] == pytest.approx(11.95)
    with pytest.raises(MediaReadinessError, match="media_cta_dominates"):
        validate_media_report(**spec)


def test_owner_cta_is_not_silently_changed_or_subject_to_default_share():
    spec = _fixture(cta="Подпишитесь и узнайте больше о наших полезных материалах прямо сейчас.",
                    custom=True, times=[2.5, 2.5, 2.5, 2.5, 7.5])
    report = validate_media_report(**spec)
    assert report["cta_fraction"] > .35
    spec["request"] = spec["request"].model_copy(update={"call_to_action": "Другой призыв владельца."})
    with pytest.raises(MediaReadinessError, match="media_cta_alignment"):
        validate_media_report(**spec)


def test_middle_cta_with_unequal_scene_lengths_preserves_actual_position():
    spec = _fixture(position="middle", cta="Подпишитесь, если интересно.", custom=True,
                    times=[2, 3, 2, 4, 7])
    report = validate_media_report(**spec)
    assert report["cta_start_seconds"] == 5


@pytest.mark.parametrize("defect,code", [
    ("av_sync", "media_av_sync"), ("caption", "caption_alignment"),
    ("cue_time", "caption_alignment"), ("digest", "media_manifest"),
    ("silent", "media_inactive_beat"), ("timeline", "media_timeline"),
])
def test_media_metadata_or_decoded_audio_defects_fail_closed(defect, code):
    spec = _fixture()
    if defect == "av_sync":
        spec["probe"]["streams"][1]["duration"] = "10"
    elif defect == "caption":
        spec["caption_text"] = spec["caption_text"].replace("Вода испаряется", "Вода исчезает")
    elif defect == "cue_time":
        spec["caption_text"] = spec["caption_text"].replace("00:00:03,000", "00:00:02,000", 1)
    elif defect == "digest":
        spec["manifest"]["product_id"] = str(uuid4())
    elif defect == "silent":
        spec["pcm"][:3 * SAMPLE_RATE] = array("h", [0]) * (3 * SAMPLE_RATE)
    elif defect == "timeline":
        spec["manifest"]["beats"][0]["beat"] = 4
    with pytest.raises(MediaReadinessError, match=code):
        validate_media_report(**spec)


@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="local media tools required")
@pytest.mark.parametrize("blank", [False, True])
def test_independent_probe_and_decode_real_encoded_mp4(tmp_path: Path, blank):
    # Use a synthetic test tone, not generated/copyrighted music or provider speech.
    spec = _fixture(content=["Вода меняет своё состояние.", "Охлаждение вызывает появление капель."],
                    times=[2, 2, 2])
    duration = spec["reported_duration"]
    destination = tmp_path / "video.mp4"
    source = "color=s=90x160:r=20:c=white"
    if not blank:
        source += ",drawbox=x=12:y=20:w=55:h=45:color=black:t=fill"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", source,
                    "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=16000",
                    "-t", str(duration), "-c:v", "libx264", "-pix_fmt", "yuv420p",
                    "-c:a", "aac", str(destination)], check=True)
    spec["manifest"]["video_sha256"] = hashlib.sha256(destination.read_bytes()).hexdigest()
    destination.with_suffix(".json").write_text(json.dumps(spec["manifest"]), encoding="utf-8")
    destination.with_suffix(".srt").write_text(spec["caption_text"], encoding="utf-8")
    if blank:
        with pytest.raises(MediaReadinessError, match="media_blank_video"):
            validate_media_readiness(destination, spec["scenes"], spec["request"], duration)
        return
    result = validate_media_readiness(destination, spec["scenes"], spec["request"], duration)
    assert result["duration_seconds"] == pytest.approx(duration, abs=0.18)
    assert result["caption_count"] == 3
    assert result["nonblank_sampled_frames"] == result["sampled_frames"]
    spec["manifest"]["video_sha256"] = "0" * 64
    destination.with_suffix(".json").write_text(json.dumps(spec["manifest"]), encoding="utf-8")
    with pytest.raises(MediaReadinessError, match="media_digest"):
        validate_media_readiness(destination, spec["scenes"], spec["request"], duration)


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="local media tool required")
def test_speech_clip_validation_before_caching_uses_actual_pcm():
    def wav(amplitude, duration):
        buffer = io.BytesIO()
        with wave.open(buffer, "wb") as writer:
            writer.setnchannels(1)
            writer.setsampwidth(2)
            writer.setframerate(SAMPLE_RATE)
            writer.writeframes((array("h", [amplitude]) * round(duration * SAMPLE_RATE)).tobytes())
        return buffer.getvalue()
    narration = "Вода меняет своё состояние при охлаждении."
    result = validate_speech_clip(wav(1000, 2), narration)
    assert result["duration_seconds"] == 2
    with pytest.raises(MediaReadinessError, match="media_speech_inactive_or_truncated"):
        validate_speech_clip(wav(1000, .1), narration)
    with pytest.raises(MediaReadinessError, match="media_speech_inactive_or_truncated"):
        validate_speech_clip(wav(0, 2), narration)
    with pytest.raises(MediaReadinessError, match="media_probe_failed"):
        validate_speech_clip(b"not audio", narration)


def test_frame_sample_validation_rejects_missing_and_blank_but_not_static():
    from app.content.whiteboard.media_validation import (
        FRAME_HEIGHT, FRAME_WIDTH, _validate_frame_samples,
    )
    stride = FRAME_WIDTH * FRAME_HEIGHT
    blank = bytes([240]) * stride
    diagram = bytes([0]) * 100 + bytes([240]) * (stride - 100)
    with pytest.raises(MediaReadinessError, match="media_video_decode"):
        _validate_frame_samples(b"", 2)
    with pytest.raises(MediaReadinessError, match="media_video_frames"):
        _validate_frame_samples(diagram, 8)
    with pytest.raises(MediaReadinessError, match="media_blank_video"):
        _validate_frame_samples(blank * 4, 2)
    assert _validate_frame_samples(diagram * 4, 2)["nonblank_sampled_frames"] == 4


@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="local media tools required")
@pytest.mark.parametrize("style,duration_mode,position,custom,logo,padded", [
    ("whiteboard_marker", "auto", "middle", True, False, False),
    ("motion_lite", "auto", "end", False, False, False),
    ("whiteboard_marker", 30, "off", False, False, True),
    ("motion_lite", 30, "middle", True, True, False),
    ("whiteboard_marker", 60, "end", False, True, False),
    ("motion_lite", 60, "off", False, False, True),
])
def test_protected_media_gate_accepts_actual_marker_and_motion_bundles(
        tmp_path, style, duration_mode, position, custom, logo, padded):
    from PIL import Image, ImageDraw
    from app.content.whiteboard.adapters import with_call_to_action
    from app.content.whiteboard.contracts import (
        WhiteboardBeat, WhiteboardRegion, WhiteboardRegionPlan, WhiteboardScene,
        WhiteboardSceneAssets, WhiteboardStoryboard,
    )
    from app.content.whiteboard.motion_style import MotionStyledRenderer
    from app.content.whiteboard.render import MarkerSweepRenderer

    def tone(seconds):
        return subprocess.check_output([
            "ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=24000",
            "-t", str(seconds), "-c:a", "libmp3lame", "-f", "mp3", "pipe:1",
        ])

    spoken, cta_audio = tone(1.5), tone(2.2)
    scenes_n = 2 if duration_mode == "auto" else 3 if duration_mode == 30 else 6
    kwargs = dict(product_id=uuid4(), topic="Почему образуются капли воды?",
                  duration_seconds=duration_mode, scenes=6 if duration_mode != 30 else 3,
                  quality_policy_version=0 if padded else 2, visual_style=style,
                  cta_position=position,
                  call_to_action="Подпишитесь и задайте вопрос." if custom else "")
    logo_bytes = None
    if logo:
        logo_image = io.BytesIO()
        Image.new("RGBA", (90, 50), (255, 0, 0, 255)).save(logo_image, format="PNG")
        logo_bytes = logo_image.getvalue()
        kwargs.update(logo_position="end_card", logo_asset_id=uuid4(),
                      logo_sha256=hashlib.sha256(logo_bytes).hexdigest())
    request = WhiteboardRequest(**kwargs)
    scene = WhiteboardScene(title="Состояния воды", beats=[
        WhiteboardBeat(label="Испарение", narration="Вода постепенно превращается в пар.",
                       visual="Синяя фигура на светлом фоне."),
        WhiteboardBeat(label="Конденсация", narration="При охлаждении появляются маленькие капли.",
                       visual="Красная фигура на светлом фоне."),
    ])
    story = with_call_to_action(WhiteboardStoryboard(scenes=[scene] * scenes_n), request)
    assets = []
    for item in story.scenes:
        image = Image.new("RGB", (180, 320), "white")
        draw = ImageDraw.Draw(image)
        boxes, chunks = [], []
        for j, beat in enumerate(item.beats):
            x, y = 25, 22 + j * 96
            draw.rectangle((x, y, x + 85, y + 55), fill=("blue", "red", "green")[j])
            boxes.append(WhiteboardRegion(beat_index=j, box=(
                100, int((y - 8) * 1000 / 320), 700, int((y + 65) * 1000 / 320))))
            chunks.append(cta_audio if beat.narration in (
                DEFAULT_CALL_TO_ACTION, "Подпишитесь на канал и поставьте лайк!",
                request.call_to_action) else spoken)
        out = io.BytesIO()
        image.save(out, format="PNG")
        assets.append(WhiteboardSceneAssets(
            item, out.getvalue(), tuple(chunks), WhiteboardRegionPlan(regions=boxes)))
    renderer = (MotionStyledRenderer if style == "motion_lite" else MarkerSweepRenderer)(
        width=180, height=320, fps=5)
    renderer.logo_bytes = logo_bytes
    destination = tmp_path / "protected.mp4"
    duration = renderer.render_sync(tuple(assets), destination, request)
    result = validate_media_readiness(destination, tuple(assets), request, duration)
    assert result["content_beats"] == scenes_n * 2
    assert result["caption_count"] == scenes_n * 2 + (position != "off")
    assert result["nonblank_sampled_frames"] > 0
    if padded:
        assert duration == duration_mode
    elif duration_mode == "auto":
        assert duration < 30
    if position == "off":
        assert result["cta_seconds"] == 0
    if logo:
        manifest = json.loads(destination.with_suffix(".json").read_text())
        assert manifest["logo_end_card"] is True
