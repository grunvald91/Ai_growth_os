"""Optional Motion Lite presentation layer, no additional model calls or assets.

The illustration is fit without cropping into the upper canvas. A separate
footer displays the current existing beat label. It cannot cover the artwork.
No inferred numeric data or fabricated chart values.
"""
from __future__ import annotations

import bisect
from PIL import Image, ImageDraw

from .contracts import WhiteboardSceneAssets
from .motion import MotionLiteRenderer, ease
from .render import _fit_label, draw_opening_caption


class MotionStyledRenderer(MotionLiteRenderer):
    renderer_id = "motion_lite_styled_v1"
    completion_policy = "full_artwork_with_label_at_scene_boundary"

    def _compose(self, artwork, label, opacity=1.0, *, opening=False):
        w, h = artwork.size
        footer = max(18, round(h * (0.18 if opening else 0.13)))
        content_h = h - footer
        canvas = Image.new("RGB", artwork.size, "white")
        width = max(1, round(w * content_h / h))
        resized = artwork.resize((width, content_h), Image.Resampling.BILINEAR)
        canvas.paste(resized, ((w - width) // 2, 0))
        draw = ImageDraw.Draw(canvas)
        draw.rectangle((0, content_h, w - 1, h - 1), fill=(18, 35, 54))
        draw.rectangle((0, content_h, w - 1, content_h + max(1, h // 320)), fill=(20, 184, 166))
        if opening:
            draw_opening_caption(draw, label, w, content_h, footer)
            return canvas
        pad = max(6, w // 18)
        label, font = _fit_label(draw, label, w - 2 * pad, max(10, w // 18))
        # Fade from background to readable high-contrast text.
        color = tuple(round(bg + (fg - bg) * opacity) for bg, fg in
                      zip((18, 35, 54), (244, 249, 253), strict=True))
        draw.text((w // 2, content_h + footer // 2), label,
                  font=font, fill=color, anchor="mm")
        return canvas

    def frame(self, image, assets: WhiteboardSceneAssets, durations, elapsed, *, opening=False):
        artwork = super().frame(image, assets, durations, elapsed, opening=opening)
        boundaries = [0.0]
        for duration in durations:
            boundaries.append(boundaries[-1] + duration)
        beat = min(len(durations) - 1, max(0, bisect.bisect_right(boundaries, max(0, elapsed)) - 1))
        progress = (elapsed - boundaries[beat]) / durations[beat]
        opacity = 1.0 if opening and beat == 0 else ease(progress / 0.22)
        return self._compose(artwork, assets.scene.beats[beat].label, opacity, opening=opening and beat == 0)

    def opening_card(self, artwork, assets):
        # The styled renderer already reserves its own caption footer.
        return artwork

    def complete_frame(self, image, assets):
        return self._compose(image, assets.scene.beats[-1].label)
