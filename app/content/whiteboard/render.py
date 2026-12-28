"""Independent CPU marker-sweep pilot; no upstream Animator code/weights.

Reveals rectangular regions in horizontal strokes during measured audio beats.
This is not contour tracing or handwriting reconstruction. No provider calls.
"""
from __future__ import annotations

import asyncio
import bisect
import hashlib
import io
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
from functools import lru_cache

from PIL import Image, ImageDraw, ImageFont

from .contracts import (DEFAULT_CALL_TO_ACTION, DEFAULT_MIDDLE_CALL_TO_ACTION,
                        WhiteboardRequest, WhiteboardSceneAssets)

SAMPLE_RATE = 24000
MAX_IMAGE_BYTES = 12_000_000
# Speech models do not obey a time budget; longer narration lengthens the video.
MAX_VIDEO_SECONDS = 60
# The same rule for the one-minute video: it may run to twice its target.
MAX_LONG_VIDEO_SECONDS = 120


def max_video_seconds(request) -> int:
    return MAX_VIDEO_SECONDS if request.duration_seconds == 30 else MAX_LONG_VIDEO_SECONDS


def _run(args: list[str], *, timeout: int = 30) -> bytes:
    try:
        result = subprocess.run(args, capture_output=True, timeout=timeout, check=True)
    except (OSError, subprocess.SubprocessError) as exc:
        raise RuntimeError("Local media command failed") from exc
    return result.stdout


def _timestamp(seconds: float) -> str:
    milliseconds = round(seconds * 1000)
    seconds, ms = divmod(milliseconds, 1000)
    minutes, sec = divmod(seconds, 60)
    hour, minute = divmod(minutes, 60)
    return f"{hour:02}:{minute:02}:{sec:02},{ms:03}"


def _validate_regions(assets: WhiteboardSceneAssets) -> None:
    regions = assets.regions.regions
    for i, first in enumerate(regions):
        for second in regions[i + 1:]:
            if first.beat_index == second.beat_index:
                continue
            a, b = first.box, second.box
            if max(a[0], b[0]) < min(a[2], b[2]) and max(a[1], b[1]) < min(a[3], b[3]):
                raise ValueError("Regions from different beats must not overlap")


@lru_cache(maxsize=32)
def _font(size: int):
    # Existing production Dockerfile installs fonts-dejavu-core.
    return ImageFont.truetype("DejaVuSans-Bold.ttf", size)


def _fit_label(draw, label, width, max_size):
    # Labels already have a validated 60-character limit. Fit or truncate by
    # actual glyph width, never draw outside the reserved area.
    for size in range(max_size, max(8, max_size // 2) - 1, -1):
        font = _font(size)
        if draw.textlength(label, font=font) <= width:
            return label, font
    font = _font(max(8, max_size // 2))
    suffix = "…"
    while label and draw.textlength(label + suffix, font=font) > width:
        label = label[:-1]
    return (label + suffix if label else ""), font


def draw_opening_caption(draw, label: str, width: int, top: int, height: int):
    available = round(width * .86)
    words = label.split()
    candidates = [label] + ["\n".join((" ".join(words[:i]), " ".join(words[i:])))
                            for i in range(1, len(words))]
    for size in range(max(8, width // 13), 7, -1):
        font = _font(size)
        fitting = []
        for candidate in candidates:
            spacing = max(1, size // 5)
            bounds = draw.multiline_textbbox((0, 0), candidate, font=font, spacing=spacing)
            if bounds[2]-bounds[0] <= available and bounds[3]-bounds[1] <= height * .8:
                fitting.append((candidate.count("\n"), bounds[2]-bounds[0], candidate, bounds))
        if fitting:
            _, _, candidate, bounds = min(fitting)
            x = (width - (bounds[2]-bounds[0]))/2 - bounds[0]
            y = top + (height - (bounds[3]-bounds[1]))/2 - bounds[1]
            draw.multiline_text((x, y), candidate, font=font, spacing=spacing,
                                fill=(244, 249, 253), align="center")
            return
    # Pathological long unbroken words at minimum test dimensions: fit safely.
    label, font = _fit_label(draw, label, available, 8)
    draw.text((width//2, top+height//2), label, font=font, fill=(244, 249, 253), anchor="mm")


def measured_cta_timing(scenes, timeline, request):
    """Report actual audio cut separately from the approved position and scene count."""
    position = request.cta_position
    if position == "off":
        return {"position": position, "status": "off"}
    n = len(scenes)
    index = {"start": 1, "middle": n, "end": 2*n}[position]
    beats = [b for item in scenes for b in item.scene.beats]
    # Do not infer CTA timing for historical or synthetic stories lacking the
    # expected local beat, or claim a time based on the configured scene index.
    expected = ({request.call_to_action} if request.call_to_action else
                {DEFAULT_CALL_TO_ACTION, DEFAULT_MIDDLE_CALL_TO_ACTION})
    if len(beats) != 2*n+1 or len(timeline) != len(beats) or beats[index].narration not in expected:
        return {"position": position, "status": "unavailable"}
    start, end = timeline[index]["start"], timeline[index]["end"]
    content_seconds = timeline[-1]["end"] - (end-start)
    if content_seconds <= 0:
        return {"position": position, "status": "unavailable"}
    fraction = start/content_seconds
    return {"position": position, "status": "measured", "start_seconds": start,
            "end_seconds": end, "content_fraction": fraction,
            "advisory": ("CTA_OUTSIDE_MIDDLE_RANGE"
                         if position == "middle" and not .4 <= fraction <= .6 else None)}


class MarkerSweepRenderer:
    """Stream RGB frames to FFmpeg, retaining only current images and PCM.

    Speech is never sped up or cut to fit. Legacy fixed-duration requests
    hold the final frame until the selected target. Auto and quality-v2
    requests finish after the narration plus a short tail (or logo card),
    bounded by the existing duration limit.
    The async entry point uses a thread; it is not a cancelable job worker.
    """

    renderer_id = "independent_marker_sweep_v2"
    completion_policy = "full_canvas_during_final_beat"

    def __init__(self, *, width: int = 720, height: int = 1280, fps: int = 20, timeout: int = 180):
        if not (90 <= width <= 1080 and height * 9 == width * 16 and width % 2 == height % 2 == 0):
            raise ValueError("Even 9:16 dimensions required, width 90..1080")
        if not 5 <= fps <= 30 or not 10 <= timeout <= 600:
            raise ValueError("Invalid renderer resource limits")
        self.size, self.fps, self.timeout = (width, height), fps, timeout
        self.logo_bytes: bytes | None = None
        self.science_notice: str | None = None

    async def render(self, scenes: tuple[WhiteboardSceneAssets, ...], destination: Path, request: WhiteboardRequest) -> float:
        return await asyncio.to_thread(self.render_sync, scenes, destination, request)

    def science_notice_frame(self, artwork):
        """Show a short factual-status banner, without covering the illustration."""
        if not self.science_notice:
            return artwork
        w,h=artwork.size
        top=max(18,round(h*.075));content=h-top;scaled=max(1,round(w*content/h))
        canvas=Image.new('RGB',artwork.size,'white')
        canvas.paste(artwork.resize((scaled,content),Image.Resampling.BILINEAR),((w-scaled)//2,top))
        draw=ImageDraw.Draw(canvas);draw.rectangle((0,0,w-1,top-1),fill=(18,35,54))
        label,font=_fit_label(draw,self.science_notice,round(w*.94),max(10,round(w*.037)))
        draw.text((w//2,top//2),label,font=font,fill=(244,249,253),anchor='mm')
        return canvas

    def frame(self, image: Image.Image, assets: WhiteboardSceneAssets, durations: tuple[float, ...], elapsed: float, *, opening=False) -> Image.Image:
        boundaries = [0.0]
        for duration in durations:
            boundaries.append(boundaries[-1] + duration)
        if elapsed >= boundaries[-1]:
            return image.copy()
        beat = max(0, bisect.bisect_right(boundaries, max(0.0, elapsed)) - 1)
        progress = min(1.0, max(0.0, (elapsed - boundaries[beat]) / durations[beat]) / 0.85)
        # Only the first beat of the video starts fully revealed. Subsequent beats
        # retain their original timing; never show a future diagram as a teaser.
        if opening and beat == 0:
            progress = 1.0
        mask = Image.new("L", image.size, 0)
        draw = ImageDraw.Draw(mask)
        w, h = image.size
        boxes = [(region.beat_index, region.box) for region in assets.regions.regions]
        # A detector can label only captions and omit the actual illustration.
        # Reveal the remaining canvas during the final beat, before the scene
        # switch; the post-narration full frame is not sampled for earlier scenes.
        if beat == len(durations) - 1:
            boxes.append((beat, (0, 0, 1000, 1000)))
        for region_beat, box in boxes:
            if region_beat > beat:
                continue
            x1, y1, x2, y2 = box
            left, top = x1 * w // 1000, y1 * h // 1000
            right, bottom = math.ceil(x2 * w / 1000), math.ceil(y2 * h / 1000)
            amount = 1.0 if region_beat < beat else progress
            stripe = max(2, (bottom - top) // 24)
            rows = math.ceil((bottom - top) / stripe)
            stroke = amount * rows
            for row in range(rows):
                fraction = min(1.0, max(0.0, stroke - row))
                span = round((right - left) * fraction)
                if not span:
                    continue
                y = top + row * stripe
                xl = left if row % 2 == 0 else right - span
                draw.rectangle((xl, y, xl + span - 1, min(bottom, y + stripe) - 1), fill=255)
        return Image.composite(image, Image.new("RGB", image.size, "white"), mask)

    def opening_card(self, artwork: Image.Image, assets: WhiteboardSceneAssets) -> Image.Image:
        """Reserve a readable local caption without covering or exposing diagrams."""
        w, h = artwork.size
        footer = round(h * 0.18)
        content_h = h - footer
        width = round(w * content_h / h)
        canvas = Image.new("RGB", artwork.size, "white")
        canvas.paste(artwork.resize((width, content_h), Image.Resampling.BILINEAR),
                     ((w - width) // 2, 0))
        draw = ImageDraw.Draw(canvas)
        draw.rectangle((0, content_h, w - 1, h - 1), fill=(18, 35, 54))
        draw_opening_caption(draw, assets.scene.beats[0].label, w, content_h, footer)
        return canvas

    def _opening_label_frame(self, assets: WhiteboardSceneAssets) -> Image.Image:
        """Local fallback if the first assigned drawing is missing; no later beat is exposed."""
        canvas = Image.new("RGB", self.size, "white")
        draw = ImageDraw.Draw(canvas)
        w, h = self.size
        label, font = _fit_label(draw, assets.scene.beats[0].label, round(w * .86), max(10, w // 12))
        draw.text((w // 2, h // 2), label, font=font, fill=(18, 35, 54), anchor="mm")
        return canvas

    def complete_frame(self, image: Image.Image, assets: WhiteboardSceneAssets) -> Image.Image:
        """Frame at scene boundary; legacy output stays identical."""
        return image

    def _prepare_logo(self, request: WhiteboardRequest):
        if request.logo_position == "off":
            return None, None
        if not self.logo_bytes or hashlib.sha256(self.logo_bytes).hexdigest() != request.logo_sha256:
            raise ValueError("Pinned logo is missing or changed")
        with Image.open(io.BytesIO(self.logo_bytes)) as source:
            logo = source.convert("RGBA")
        bbox = logo.getbbox()
        if bbox is None:
            raise ValueError("Logo is fully transparent")
        logo = logo.crop(bbox)
        w, h = self.size
        stamp = logo.copy()
        stamp.thumbnail((max(1, int(w*.22)), max(1, int(h*.09))), Image.Resampling.LANCZOS)
        card_logo = logo.copy()
        card_logo.thumbnail((int(w*.64), int(h*.26)), Image.Resampling.LANCZOS)
        card = Image.new("RGB", self.size, "white")
        card.paste(card_logo, ((w-card_logo.width)//2, (h-card_logo.height)//2), card_logo)
        return stamp, card

    def _stamp_logo(self, frame: Image.Image, stamp: Image.Image) -> Image.Image:
        result = frame.copy()
        w, h = self.size
        x, y = int(w*.05), int(h*.76)
        pad = max(2, int(w*.012))
        ImageDraw.Draw(result).rounded_rectangle(
            (x-pad, y-pad, x+stamp.width+pad, y+stamp.height+pad), radius=pad, fill="white")
        result.paste(stamp, (x, y), stamp)
        return result

    def render_sync(self, scenes: tuple[WhiteboardSceneAssets, ...], destination: Path, request: WhiteboardRequest) -> float:
        destination = Path(destination)
        if destination.suffix.lower() != ".mp4" or not destination.parent.is_dir():
            raise ValueError("Existing directory and MP4 destination required")
        targets = [destination, destination.with_suffix(".srt"), destination.with_suffix(".png"), destination.with_suffix(".json")]
        if any(path.exists() or path.is_symlink() for path in targets):
            raise FileExistsError("Output bundle already exists")
        if not request.accepts_scene_count(len(scenes)):
            raise ValueError("Scene count mismatch")
        if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
            raise RuntimeError("FFmpeg and FFprobe are required")
        limit_seconds = max_video_seconds(request)
        stamp, card = self._prepare_logo(request)
        images = []
        for assets in scenes:
            assets.validate()
            _validate_regions(assets)
            if len(assets.image_png) > MAX_IMAGE_BYTES:
                raise ValueError("Image exceeds size limit")
            with Image.open(io.BytesIO(assets.image_png)) as source:
                w, h = source.size
                if source.format != "PNG" or w * h > 10_000_000 or abs(w / h - 9 / 16) > 0.01:
                    raise ValueError("Valid bounded 9:16 PNG required")
                rgba = source.convert("RGBA")
                background = Image.new("RGBA", source.size, "white")
                background.alpha_composite(rgba)
                images.append(background.convert("RGB").resize(self.size, Image.Resampling.LANCZOS))
        published = []
        with tempfile.TemporaryDirectory(prefix=".whiteboard-", dir=destination.parent) as root:
            root = Path(root)
            durations, chunks, subtitles, ends, timeline = [], [], [], [], []
            total_samples = 0
            for scene_index, assets in enumerate(scenes):
                scene_durations = []
                for beat_index, (beat, encoded) in enumerate(zip(assets.scene.beats, assets.narration_chunks, strict=True)):
                    if len(encoded) > 10_000_000:
                        raise ValueError("Audio exceeds size limit")
                    source = root / f"{scene_index}-{beat_index}.mp3"
                    source.write_bytes(encoded)
                    pcm = _run(["ffmpeg", "-v", "error", "-i", str(source), "-t", str(limit_seconds + 1), "-ac", "1", "-ar", str(SAMPLE_RATE), "-f", "s16le", "pipe:1"])
                    samples = len(pcm) // 2
                    if not samples or len(pcm) % 2:
                        raise ValueError("Decoded audio is empty or malformed")
                    start = total_samples / SAMPLE_RATE
                    total_samples += samples
                    end = total_samples / SAMPLE_RATE
                    if end > limit_seconds:
                        raise ValueError(f"Narration exceeds {limit_seconds} seconds; shorten the script")
                    subtitles.append(f"{len(subtitles) + 1}\n{_timestamp(start)} --> {_timestamp(end)}\n{beat.narration}\n")
                    timeline.append({"scene": scene_index, "beat": beat_index, "start": start, "end": end})
                    scene_durations.append(samples / SAMPLE_RATE)
                    chunks.append(pcm)
                durations.append(tuple(scene_durations))
                ends.append(total_samples / SAMPLE_RATE)
            # Inspect the actual opening region, not the complete illustration or styled footer.
            # A structurally valid but empty region must not leave the video starting in white.
            opening_art = MarkerSweepRenderer.frame(self, images[0], scenes[0], durations[0], 0.0, opening=True)
            opening_missing = opening_art.convert("L").point(lambda value: 255 if value < 245 else 0).getbbox() is None
            opening_frame = (self._opening_label_frame(scenes[0]) if opening_missing else
                             self.frame(images[0], scenes[0], durations[0], 0.0, opening=True))
            if not opening_missing:
                opening_frame = self.opening_card(opening_frame, scenes[0])
            opening_end = durations[0][0]
            narration = total_samples / SAMPLE_RATE
            card_enabled = request.logo_position == "end_card" and narration <= limit_seconds - 2
            tail = 2 if card_enabled else 0.5
            if request.duration_seconds == "auto" or request.quality_policy_version == 2:
                # The preset guides script length, not silent padding, for new jobs.
                frame_count = min(limit_seconds * self.fps, math.ceil((narration + tail) * self.fps))
                seconds = frame_count / self.fps
            else:
                seconds = max(request.duration_seconds, min(limit_seconds, math.ceil(narration + tail)))
                frame_count = seconds * self.fps
            card_start = seconds - 2 if card_enabled else None
            card_bytes = card.tobytes() if card_enabled else None
            pcm_path = root / "narration.pcm"
            pcm_path.write_bytes(b"".join(chunks) + b"\0\0" * (round(seconds * SAMPLE_RATE) - total_samples))
            rendered = root / "video.mp4"
            args = ["ffmpeg", "-v", "error", "-nostdin", "-f", "rawvideo", "-pixel_format", "rgb24", "-video_size", f"{self.size[0]}x{self.size[1]}", "-framerate", str(self.fps), "-i", "pipe:0", "-f", "s16le", "-ar", str(SAMPLE_RATE), "-ac", "1", "-i", str(pcm_path), "-map", "0:v:0", "-map", "1:a:0", "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-pix_fmt", "yuv420p", "-threads", "2", "-c:a", "aac", "-b:a", "96k", "-t", str(seconds), "-movflags", "+faststart", str(rendered)]
            with (root / "ffmpeg.log").open("wb") as log:
                process = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=log)
                watchdog = threading.Timer(self.timeout, process.kill)
                watchdog.start()
                try:
                    # At most one immutable RGB frame in memory. Long silent
                    # tails do not need repeated resize, typography or conversion.
                    held_scene = -1
                    held_bytes = b""
                    held_logo = False
                    held_notice = False
                    for index in range(frame_count):
                        elapsed = index / self.fps
                        show_notice=bool(self.science_notice and elapsed<3)
                        if card_enabled and elapsed >= card_start:
                            process.stdin.write(card_bytes)
                            continue
                        show_logo = stamp is not None and (
                            request.logo_position == "throughout" or
                            (request.logo_position == "start" and elapsed < 3) or
                            (request.logo_position in ("end", "end_card") and not card_enabled and elapsed >= seconds - 3))
                        scene_index = min(bisect.bisect_right(ends, elapsed), len(scenes) - 1)
                        offset = ends[scene_index - 1] if scene_index else 0.0
                        # Even an exceptionally short opening must not bypass frame zero.
                        if index == 0 or (opening_missing and elapsed < opening_end):
                            frame=self._stamp_logo(opening_frame,stamp) if show_logo else opening_frame
                            process.stdin.write((self.science_notice_frame(frame) if show_notice else frame).tobytes())
                            continue
                        # Frame sampling can skip the final 15% of a short beat.
                        # Keep one complete frame immediately before each switch.
                        # Do not reveal a future final diagram during a preceding beat.
                        final_beat_start = ends[scene_index] - durations[scene_index][-1]
                        if elapsed >= final_beat_start and elapsed + 1 / self.fps >= ends[scene_index]:
                            if held_scene != scene_index or held_logo != show_logo or held_notice != show_notice:
                                frame = self.complete_frame(images[scene_index], scenes[scene_index])
                                frame=self._stamp_logo(frame,stamp) if show_logo else frame
                                held_bytes=(self.science_notice_frame(frame) if show_notice else frame).tobytes()
                                held_scene = scene_index
                                held_logo = show_logo
                                held_notice = show_notice
                            process.stdin.write(held_bytes)
                        else:
                            held_bytes = b""
                            held_scene = -1
                            frame = self.frame(images[scene_index], scenes[scene_index], durations[scene_index],
                                               elapsed - offset, opening=scene_index == 0)
                            if scene_index == 0 and elapsed < opening_end:
                                frame = self.opening_card(frame, scenes[0])
                            frame=self._stamp_logo(frame,stamp) if show_logo else frame
                            process.stdin.write((self.science_notice_frame(frame) if show_notice else frame).tobytes())
                    process.stdin.close()
                    if process.wait(timeout=10) != 0:
                        raise RuntimeError("Video encoding failed or timed out")
                except (BrokenPipeError, subprocess.SubprocessError) as exc:
                    raise RuntimeError("Video encoding failed or timed out") from exc
                finally:
                    watchdog.cancel()
                    if process.poll() is None:
                        process.kill()
                    process.wait()
                    if not process.stdin.closed:
                        process.stdin.close()
            probe = json.loads(_run(["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(rendered)]))
            video = next((s for s in probe["streams"] if s["codec_type"] == "video"), None)
            audio = next((s for s in probe["streams"] if s["codec_type"] == "audio"), None)
            duration = float(probe["format"]["duration"])
            if not video or not audio or (video["width"], video["height"]) != self.size or abs(duration - seconds) > 0.1:
                raise RuntimeError("Encoded video failed media verification")
            srt, cover, manifest = root / "captions.srt", root / "cover.png", root / "manifest.json"
            srt.write_text("\n".join(subtitles), encoding="utf-8")
            # Match the actual frame-zero composition, including the empty-region
            # fallback. A full first-scene canvas can expose the answer too early.
            logo_at_zero = stamp is not None and (
                request.logo_position in ("start", "throughout") or
                (request.logo_position in ("end", "end_card") and not card_enabled and seconds <= 3))
            first = self._stamp_logo(opening_frame, stamp) if logo_at_zero else opening_frame
            self.science_notice_frame(first).save(cover, format="PNG")
            manifest.write_text(json.dumps({"renderer": self.renderer_id, "completion_policy": self.completion_policy, "opening_policy": "first_beat_visible_from_frame_zero_v1", "opening_fallback": "label_only" if opening_missing else None, **({"duration_mode": "auto", "scene_count": len(scenes)} if request.duration_seconds == "auto" else {}), "product_id": str(request.product_id), "duration_seconds": duration, "narration_seconds": total_samples / SAMPLE_RATE, "width": self.size[0], "height": self.size[1], "fps": self.fps, "beats": timeline, "cta_timing": measured_cta_timing(scenes, timeline, request), **({"logo_position": request.logo_position, "logo_sha256": request.logo_sha256, "logo_end_card": card_enabled} if stamp is not None else {}), **({"science_notice":self.science_notice} if self.science_notice else {}), "video_sha256": hashlib.sha256(rendered.read_bytes()).hexdigest()}, ensure_ascii=False, indent=2), encoding="utf-8")
            try:
                # Same-filesystem hard links publish complete files without overwrite.
                for source, target in zip((rendered, srt, cover, manifest), targets, strict=True):
                    os.link(source, target)
                    published.append(target)
            except OSError:
                for path in published:
                    path.unlink()
                raise
            return duration
