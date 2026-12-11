"""Optional Motion Lite presentation layer, no additional model calls or assets.

The illustration is fit without cropping into the upper canvas. A separate
footer displays the current existing beat label. It cannot cover the artwork.
No inferred numeric data or fabricated chart values.
"""
from __future__ import annotations

import bisect
from functools import lru_cache

from PIL import Image, ImageDraw, ImageFont

from .contracts import WhiteboardSceneAssets
from .motion import MotionLiteRenderer, ease
from .motion_infographics import parse_infographic, draw_infographic
from .motion_typography import draw_kinetic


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


class MotionStyledRenderer(MotionLiteRenderer):
    renderer_id = "motion_lite_styled_v1"
    completion_policy = "full_artwork_with_label_at_scene_boundary"

    def scene_entry_seconds(self, first_beat_seconds):
        # Spend only the opening quarter of the next spoken beat, never add
        # frames, delay speech, or obscure a very short scene.
        seconds = min(0.35, first_beat_seconds * 0.25)
        return seconds if seconds >= 2 / self.fps else 0.0

    def scene_entry_frame(self, previous, current, progress):
        # Cross-dissolve the completed outgoing scene into the already masked
        # incoming frame, never into its unmasked source image.
        alpha = ease(progress)
        if alpha <= 0:
            return previous
        if alpha >= 1:
            return current
        return Image.blend(previous, current, alpha)

    def _compose(self, artwork, label, opacity=1.0, *, large_footer=False, effect=None, progress=1.0):
        w, h = artwork.size
        footer = max(18, round(h * (0.36 if large_footer else 0.13)))
        content_h = h - footer
        canvas = Image.new("RGB", artwork.size, "white")
        width = max(1, round(w * content_h / h))
        resized = artwork.resize((width, content_h), Image.Resampling.BILINEAR)
        canvas.paste(resized, ((w - width) // 2, 0))
        draw = ImageDraw.Draw(canvas)
        draw.rectangle((0, content_h, w - 1, h - 1), fill=(18, 35, 54))
        draw.rectangle((0, content_h, w - 1, content_h + max(1, h // 320)), fill=(20, 184, 166))
        rows = parse_infographic(effect, label)
        if rows:
            if draw_infographic(canvas, content_h, rows, effect, progress):
                return canvas
            # A too-small canvas must not show partially drawn or truncated values.
            draw.rectangle((0, content_h, w - 1, h - 1), fill=(18, 35, 54))
            draw.rectangle((0, content_h, w - 1, content_h + max(1, h // 320)), fill=(20, 184, 166))
            label = "Ключевой показатель" if effect == "metric" else "Сравнение"
        if draw_kinetic(canvas, content_h, label, effect, progress):
            return canvas
        pad = max(6, w // 18)
        label, font = _fit_label(draw, label, w - 2 * pad, max(10, w // 18))
        # Fade from background to readable high-contrast text.
        color = tuple(round(bg + (fg - bg) * opacity) for bg, fg in
                      zip((18, 35, 54), (244, 249, 253), strict=True))
        draw.text((w // 2, content_h + footer // 2), label,
                  font=font, fill=color, anchor="mm")
        return canvas

    def frame(self, image, assets: WhiteboardSceneAssets, durations, elapsed):
        artwork = super().frame(image, assets, durations, elapsed)
        boundaries = [0.0]
        for duration in durations:
            boundaries.append(boundaries[-1] + duration)
        beat = min(len(durations) - 1, max(0, bisect.bisect_right(boundaries, max(0, elapsed)) - 1))
        progress = (elapsed - boundaries[beat]) / durations[beat]
        current = assets.scene.beats[beat]
        return self._compose(artwork, current.label, ease(progress / 0.22),
                             large_footer=self._has_infographic(assets),
                             effect=getattr(current, "motion", None),
                             progress=(progress - 0.12) / 0.65)

    @staticmethod
    def _has_infographic(assets):
        return any(parse_infographic(getattr(beat, "motion", None), beat.label)
                   for beat in assets.scene.beats)

    def complete_frame(self, image, assets):
        last = assets.scene.beats[-1]
        return self._compose(image, last.label,
                             large_footer=self._has_infographic(assets),
                             effect=getattr(last, "motion", None))
