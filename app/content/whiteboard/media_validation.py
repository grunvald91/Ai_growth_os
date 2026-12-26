"""Deterministic readiness checks for protected video jobs.

This module makes no provider calls and never publishes or modifies artifacts.
It verifies the actual encoded media, captions and the renderer's measured
timeline, not a model's description of the output. Quality/semantic checks
are separate and must run before paid media generation.
"""
from __future__ import annotations

from array import array
import hashlib
import json
import math
from pathlib import Path
import re
import subprocess
import sys

from .contracts import DEFAULT_CALL_TO_ACTION, DEFAULT_MIDDLE_CALL_TO_ACTION

# All production renderers in this pipeline emit vertical MP4 with AAC audio.
# Keep tolerance for frame rounding, AAC priming and SRT millisecond rounding.
MEDIA_TOLERANCE = 0.18
CUE_TOLERANCE = 0.003
SAMPLE_RATE = 16000
WINDOW_SAMPLES = SAMPLE_RATE // 50  # 20 ms
# -50 dBFS absolute floor; conservative, not a voice/language classifier.
SILENCE_RMS = 32768 * 10 ** (-50 / 20)
MAX_DURATION = 180.0
FRAME_SAMPLE_FPS = 2
FRAME_WIDTH, FRAME_HEIGHT = 64, 112


class MediaReadinessError(ValueError):
    """A safe machine-readable error, never embedding private captions or paths."""

    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def _require(condition, code):
    if not condition:
        raise MediaReadinessError(code)


def _number(value):
    try:
        parsed = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return parsed if math.isfinite(parsed) else None


def _near(left, right, tolerance=MEDIA_TOLERANCE):
    left, right = _number(left), _number(right)
    return left is not None and right is not None and abs(left - right) <= tolerance


def _timestamp(value):
    h, m, s, ms = (int(x) for x in re.split(r"[:,]", value))
    _require(m < 60 and s < 60, "caption_timestamp")
    return h * 3600 + m * 60 + s + ms / 1000


_CUE_START = re.compile(
    r"(?m)^(\d+)\n(\d{2}:\d{2}:\d{2},\d{3}) --> (\d{2}:\d{2}:\d{2},\d{3})\n"
)


def _normalized(text):
    return " ".join(text.split())


def _parse_captions(text):
    text = text.replace("\r\n", "\n").replace("\r", "\n").lstrip("\ufeff")
    matches = list(_CUE_START.finditer(text))
    _require(matches and not text[:matches[0].start()].strip(), "caption_structure")
    cues = []
    for i, match in enumerate(matches):
        _require(int(match[1]) == i + 1, "caption_index")
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        cues.append((_timestamp(match[2]), _timestamp(match[3]), _normalized(text[match.end():end])))
    return cues


def _activity(pcm, start, end):
    """Measure non-silent time; do not mistake music/noise for verified speech."""
    begin = max(0, round(start * SAMPLE_RATE))
    stop = min(len(pcm), round(end * SAMPLE_RATE))
    active = 0
    for i in range(begin, stop, WINDOW_SAMPLES):
        samples = pcm[i:min(stop, i + WINDOW_SAMPLES)]
        if samples and math.sqrt(sum(x * x for x in samples) / len(samples)) >= SILENCE_RMS:
            active += len(samples)
    return active / SAMPLE_RATE


def validate_media_report(*, probe, manifest, caption_text, pcm, scenes, request,
                          reported_duration):
    """Pure validation of metadata and independently decoded final audio.

    `pcm` is a signed 16-bit mono sample sequence at SAMPLE_RATE. Return only
    safe numeric metrics, suitable for an owner job's readiness audit.
    """
    _require(isinstance(probe, dict) and isinstance(manifest, dict), "media_metadata")
    streams = probe.get("streams")
    _require(isinstance(streams, list), "media_streams")
    video = [s for s in streams if isinstance(s, dict) and s.get("codec_type") == "video"]
    audio = [s for s in streams if isinstance(s, dict) and s.get("codec_type") == "audio"]
    _require(len(video) == len(audio) == 1, "media_streams")
    video, audio = video[0], audio[0]
    width, height = _number(video.get("width")), _number(video.get("height"))
    _require(video.get("codec_name") == "h264" and audio.get("codec_name") == "aac"
             and width and height and 0 < width <= 1080 and height * 9 == width * 16
             and width % 2 == height % 2 == 0, "media_format")
    fmt = probe.get("format")
    _require(isinstance(fmt, dict), "media_metadata")
    duration = _number(fmt.get("duration"))
    _require(duration is not None and 0 < duration <= MAX_DURATION
             and _near(duration, reported_duration)
             and _near(duration, manifest.get("duration_seconds")), "media_duration")
    _require(_near(video.get("duration"), duration)
             and _near(audio.get("duration"), duration)
             and _near(video.get("start_time", 0), audio.get("start_time", 0))
             and _near(video.get("start_time", 0), 0)
             and _near(len(pcm) / SAMPLE_RATE, duration), "media_av_sync")
    _require(str(manifest.get("product_id")) == str(request.product_id)
             and manifest.get("width") == width and manifest.get("height") == height,
             "media_manifest")
    _require(request.accepts_scene_count(len(scenes)), "media_scene_count")
    # Match the exact ordered narration used for each rendered beat.
    expected = [(i, j, beat.narration) for i, asset in enumerate(scenes)
                for j, beat in enumerate(asset.scene.beats)]
    timeline = manifest.get("beats")
    _require(isinstance(timeline, list) and len(timeline) == len(expected) and expected,
             "media_timeline")
    cues = _parse_captions(caption_text)
    _require(len(cues) == len(expected), "caption_count")

    cta_location = None
    n = len(scenes)
    if request.cta_position == "start":
        cta_location = (0, 1)
    elif request.cta_position == "middle":
        i = (n - 1) // 2
        cta_location = (i, 1 if n % 2 else len(scenes[i].scene.beats) - 1)
    elif request.cta_position == "end":
        cta_location = (n - 1, len(scenes[-1].scene.beats) - 1)
    content_seconds = active_content = cta_seconds = content_words = content_count = 0
    cta_start = None
    previous = 0.0
    for (i, j, narration), beat, (caption_start, caption_end, caption) in zip(expected, timeline, cues, strict=True):
        _require(isinstance(beat, dict) and beat.get("scene") == i and beat.get("beat") == j,
                 "media_timeline")
        start, end = _number(beat.get("start")), _number(beat.get("end"))
        _require(start is not None and end is not None
                 and _near(start, previous, CUE_TOLERANCE) and end > start
                 and end <= duration + MEDIA_TOLERANCE, "media_timeline")
        _require(_near(caption_start, start, CUE_TOLERANCE)
                 and _near(caption_end, end, CUE_TOLERANCE)
                 and caption == _normalized(narration), "caption_alignment")
        previous = end
        active = _activity(pcm, start, end)
        # Detect an empty, inaudible or absurdly truncated clip. A conservative
        # floor permits short legitimate words, pauses, initials and numbers.
        words = len(narration.split())
        _require(active >= min(0.12, (end - start) * 0.35)
                 and end - start >= min(words / 7.0, 0.3), "media_inactive_beat")
        if (i, j) == cta_location:
            expected_cta = (request.call_to_action or
                            (DEFAULT_MIDDLE_CALL_TO_ACTION if request.cta_position == "middle"
                             else DEFAULT_CALL_TO_ACTION))
            _require(narration == expected_cta, "media_cta_alignment")
            cta_seconds, cta_start = end - start, start
        else:
            content_words += words
            content_count += 1
            content_seconds += end - start
            active_content += active
    _require(_near(previous, manifest.get("narration_seconds")), "media_narration_duration")
    if cta_location is not None:
        _require(cta_start is not None and cta_seconds > 0, "media_cta_alignment")
    # The renderer's approved logo end card may be 2s, regular tail .5s.
    # Preserve legacy fixed-duration padding; new/auto jobs should end naturally.
    if request.duration_seconds == "auto" or request.quality_policy_version == 2:
        fps = _number(manifest.get("fps"))
        frame_margin = max(MEDIA_TOLERANCE, 1 / fps + 0.03) if fps is not None and 5 <= fps <= 30 else MEDIA_TOLERANCE
        expected_tail = 2.0 if manifest.get("logo_end_card") and request.logo_position == "end_card" else 0.5
        _require(-MEDIA_TOLERANCE <= duration - previous <= expected_tail + frame_margin, "media_unapproved_tail")
    _require(content_count > 0 and content_seconds > 0
             and active_content >= min(0.65, content_words / 15)
             and active_content / content_seconds >= 0.35
             and content_seconds >= content_words / 6.0, "media_content_duration")
    cta_share = cta_seconds / previous
    # Default CTAs should not dominate a multi-beat explainer. For a genuine
    # short two-beat answer permit a larger share; explicit owner CTA copy is
    # preserved (the actual ratio remains available as an advisory metric).
    if cta_location is not None and not request.call_to_action:
        _require(cta_share <= (0.35 if content_count >= 4 else 0.50), "media_cta_dominates")
    return {
        "duration_seconds": round(duration, 3),
        "narration_seconds": round(previous, 3),
        "content_seconds": round(content_seconds, 3),
        "active_content_seconds": round(active_content, 3),
        "content_active_fraction": round(active_content / content_seconds, 3),
        "cta_seconds": round(cta_seconds, 3),
        "cta_fraction": round(cta_share, 3),
        "cta_start_seconds": None if cta_start is None else round(cta_start, 3),
        "content_beats": content_count,
        "caption_count": len(cues),
    }


def _run(args, *, input_bytes=None):
    try:
        result = subprocess.run(args, input=input_bytes, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                check=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        raise MediaReadinessError("media_probe_failed") from None
    return result.stdout


def _validate_frame_samples(frames, duration):
    """Require decodable frames and some visible structure, not animation.

    A static but readable diagram is valid. Individual blank transition
    frames are allowed; an entirely (or almost entirely) uniform canvas is
    not evidence of a completed visual explainer.
    """
    stride = FRAME_WIDTH * FRAME_HEIGHT
    _require(frames and len(frames) % stride == 0, "media_video_decode")
    count = len(frames) // stride
    _require(abs(count - round(duration * FRAME_SAMPLE_FPS)) <= 2, "media_video_frames")
    nonblank = 0
    for i in range(0, len(frames), stride):
        frame = frames[i:i + stride]
        # Luma histogram, insensitive to repeated/static images. Ignore
        # encoding noise and a few isolated artifacts.
        hist = [0] * 256
        for sample in frame:
            hist[sample] += 1
        dominant = max(range(256), key=hist.__getitem__)
        distinct = sum(hist[j] for j in range(256) if abs(j - dominant) >= 12)
        if distinct >= max(8, stride // 500):
            nonblank += 1
    _require(nonblank >= max(1, math.ceil(count * 0.10)), "media_blank_video")
    return {"sampled_frames": count, "nonblank_sampled_frames": nonblank}


def _pcm_from_bytes(raw):
    _require(raw and len(raw) % 2 == 0, "media_audio_decode")
    pcm = array("h")
    pcm.frombytes(raw)
    if sys.byteorder != "little":
        pcm.byteswap()
    return pcm


def validate_speech_clip(audio: bytes, narration: str):
    """Check one actual TTS response before caching or further paid stages.

    Bounded local ffmpeg decodes directly from memory; no files or private
    text in diagnostics. This detects empty/malformed/near-silent or grossly
    truncated clips, not spoken-language semantics.
    """
    _require(isinstance(audio, bytes) and 0 < len(audio) <= 10_000_000
             and isinstance(narration, str) and narration.strip(), "media_speech_clip")
    raw = _run(["ffmpeg", "-v", "error", "-nostdin", "-i", "pipe:0",
                "-map", "0:a:0", "-t", str(MAX_DURATION + 1), "-ac", "1",
                "-ar", str(SAMPLE_RATE), "-f", "s16le", "pipe:1"], input_bytes=audio)
    pcm = _pcm_from_bytes(raw)
    duration = len(pcm) / SAMPLE_RATE
    _require(0 < duration <= MAX_DURATION, "media_speech_duration")
    active = _activity(pcm, 0, duration)
    words = len(narration.split())
    _require(duration >= max(0.15, words / 7.0)
             and active >= min(0.12, duration * 0.35)
             and active / duration >= 0.2, "media_speech_inactive_or_truncated")
    return {"duration_seconds": round(duration, 3),
            "active_seconds": round(active, 3),
            "active_fraction": round(active / duration, 3)}


def validate_media_readiness(destination: Path, scenes, request, reported_duration):
    """Verify actual published bundle before a protected job becomes complete.

    No writing, no external services; only bounded local ffprobe and ffmpeg.
    Use through asyncio.to_thread from async pipeline after rendering.
    """
    destination = Path(destination)
    captions = destination.with_suffix(".srt")
    meta = destination.with_suffix(".json")
    try:
        for path, limit in ((destination, 256_000_000), (captions, 128_000), (meta, 128_000)):
            _require(not path.is_symlink() and path.is_file() and 0 < path.stat().st_size <= limit,
                     "media_bundle")
        manifest = json.loads(meta.read_text(encoding="utf-8"))
        _require(isinstance(manifest, dict), "media_manifest")
        digest = hashlib.sha256()
        with destination.open("rb") as video:
            for block in iter(lambda: video.read(1024 * 1024), b""):
                digest.update(block)
        _require(manifest.get("video_sha256") == digest.hexdigest(), "media_digest")
        probe = json.loads(_run(["ffprobe", "-v", "error", "-show_streams", "-show_format",
                                 "-of", "json", str(destination)]))
        raw = _run(["ffmpeg", "-v", "error", "-nostdin", "-i", str(destination),
                    "-map", "0:a:0", "-t", str(MAX_DURATION + 1), "-ac", "1",
                    "-ar", str(SAMPLE_RATE), "-f", "s16le", "pipe:1"])
        pcm = _pcm_from_bytes(raw)
        report = validate_media_report(probe=probe, manifest=manifest,
                                       caption_text=captions.read_text(encoding="utf-8"),
                                       pcm=pcm, scenes=scenes, request=request,
                                       reported_duration=reported_duration)
        # Decode the actual video stream, failing on corruption. Downsample
        # to bounded luma frames: this checks blank/missing encoded output,
        # not OCR, animation quality or semantic visual correctness.
        frames = _run(["ffmpeg", "-v", "error", "-xerror", "-nostdin", "-i", str(destination),
                       "-map", "0:v:0", "-t", str(MAX_DURATION + 1),
                       "-vf", f"fps={FRAME_SAMPLE_FPS},scale={FRAME_WIDTH}:{FRAME_HEIGHT}:flags=area,format=gray",
                       "-f", "rawvideo", "pipe:1"])
        report.update(_validate_frame_samples(frames, report["duration_seconds"]))
        return report
    except MediaReadinessError:
        raise
    except (OSError, ValueError, TypeError, OverflowError, UnicodeError):
        raise MediaReadinessError("media_bundle_invalid") from None
