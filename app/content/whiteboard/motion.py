"""Experimental CPU-only motion renderer; not registered with production jobs.

The shared encoder, audio timeline, input validation and atomic output bundle are
inherited unchanged. Only the frame composition changes. No AI or network calls.
"""
from __future__ import annotations

import bisect
import math

from PIL import Image, ImageDraw

from .contracts import WhiteboardSceneAssets
from .render import MarkerSweepRenderer
from .motion_layers import move_isolated_region
from .motion_flow import draw_flow
from .motion_infographics import INFOGRAPHIC_EFFECTS
from .motion_typography import TYPE_EFFECTS
from .motion_parallax import draw_parallax


def ease(value: float) -> float:
    x = max(0.0, min(1.0, value))
    return x * x * (3.0 - 2.0 * x)


class MotionLiteRenderer(MarkerSweepRenderer):
    """Gentle region fade, focus overlay and bounded camera motion.

    The first version uses the original flattened image, not separate object
    layers. It preserves complete illustrations at scene boundaries. All visual
    effects are deterministic and synchronized to measured audio beat durations.
    """
    renderer_id = "motion_lite_v1"
    completion_policy = "full_canvas_at_scene_boundary"

    def frame(self, image: Image.Image, assets: WhiteboardSceneAssets,
              durations: tuple[float, ...], elapsed: float) -> Image.Image:
        boundaries = [0.0]
        for duration in durations:
            boundaries.append(boundaries[-1] + duration)
        if elapsed >= boundaries[-1]:
            return image.copy()
        beat = max(0, bisect.bisect_right(boundaries, max(0.0, elapsed)) - 1)
        progress = max(0.0, (elapsed - boundaries[beat]) / durations[beat])
        w, h = image.size
        # The final beat fades in the rest of the artwork, retaining all prior
        # regions. Unlike the marker renderer there is no horizontal sweep.
        reveal = ease(progress / 0.6)
        is_final = beat == len(durations) - 1
        mask = Image.new("L", image.size, round(255 * reveal) if is_final else 0)
        draw = ImageDraw.Draw(mask)
        active = []
        # Adjacent normalized boxes can share one rounded output pixel.
        # Paint current regions first, then completed ones so their edge never dims.
        for region in sorted(assets.regions.regions, key=lambda r: r.beat_index, reverse=True):
            if region.beat_index > beat:
                continue
            x1, y1, x2, y2 = region.box
            box = (x1 * w // 1000, y1 * h // 1000,
                   max(0, math.ceil(x2 * w / 1000) - 1),
                   max(0, math.ceil(y2 * h / 1000) - 1))
            opacity = 255 if region.beat_index < beat else round(255 * reveal)
            draw.rectangle(box, fill=opacity)
            if region.beat_index == beat:
                active.append(box)
        canvas = Image.composite(image, Image.new("RGB", image.size, "white"), mask)
        # Subtle camera move within the full image; no crop at beat boundaries.
        # The target is the first active region. Never expose a future beat.
        phase = math.sin(math.pi * min(1.0, progress)) ** 2
        effect = getattr(assets.scene.beats[beat], 'motion', 'camera')
        if effect in INFOGRAPHIC_EFFECTS or effect in TYPE_EFFECTS:
            return canvas  # Numeric artwork and kinetic labels use the styled footer.
        if effect == 'parallax':
            return draw_parallax(image, canvas, assets, beat, progress)
        if effect == 'flow':
            # Direction is explicitly authored by the director. Never guess
            # among multiple boxes or connect content from a future beat.
            # The vision provider separately assigns the scene heading to beat 0.
            # Never mistake a top-margin heading for the source diagram.
            previous = [r for r in assets.regions.regions
                        if r.beat_index == beat - 1 and not (beat == 1 and r.box[3] <= 150)]
            if beat > 0 and len(previous) == len(active) == 1:
                x1, y1, x2, y2 = previous[0].box
                source = (x1 * w // 1000, y1 * h // 1000,
                          math.ceil(x2 * w / 1000) - 1,
                          math.ceil(y2 * h / 1000) - 1)
                return draw_flow(image, canvas, source, active[0],
                                 ease((progress - 0.15) / 0.55))
            return canvas
        if not active or phase < 0.01:
            return canvas
        presets = {
            'fade': (), 'camera': ('camera',), 'focus': ('focus',),
            'pointer': ('pointer',), 'layer': ('layer',),
            'layer_focus': ('layer', 'focus'),
            'layer_pointer': ('layer', 'pointer'),
            'camera_focus': ('focus', 'camera'),
        }
        if effect not in presets:
            raise ValueError('Unsupported motion effect')
        effects = presets[effect]
        compound = len(effects) > 1
        if 'layer' in effects:
            if compound:
                # Bound total resampling work even for crowded vision plans.
                total_area = sum((x2 - x1 + 1) * (y2 - y1 + 1)
                                 for x1, y1, x2, y2 in active)
                if len(active) <= 2 and total_area <= w * h // 2:
                    for index, box in enumerate(sorted(active)):
                        # Independent timing; both return to rest at boundaries.
                        local = phase if index == 0 else phase ** 2
                        canvas = move_isolated_region(
                            image, canvas, assets, beat, box, local, strength=0.28)
            elif len(active) == 1:
                return move_isolated_region(image, canvas, assets, beat, active[0], phase)
        if 'focus' in effects:
            # One bounded outline around the first active region; no new assets.
            x1, y1, x2, y2 = active[0]
            pad = max(2, w // 100)
            bounds = (max(0, x1 - pad), max(0, y1 - pad),
                      min(w - 1, x2 + pad), min(h - 1, y2 + pad))
            ImageDraw.Draw(canvas, 'RGBA').rounded_rectangle(
                bounds, radius=pad, outline=(20, 118, 180, round(210 * phase * reveal)),
                width=max(1, w // 240))
        if 'pointer' in effects:
            # A visual locator, not a directional/causal claim about the diagram.
            x1, y1, x2, y2 = active[0]
            target_x = (x1 + x2) // 2
            target_y = y1
            length = min(max(4, h // 18), target_y)
            if length < 4:
                return canvas
            tip = target_y - round((1 - phase) * length * 0.4)
            start = max(0, tip - length)
            half = max(2, w // 55)
            draw = ImageDraw.Draw(canvas, 'RGBA')
            color = (15, 118, 110, round(230 * phase * reveal))
            draw.line((target_x, start, target_x, tip - half),
                      fill=color, width=max(1, w // 180))
            draw.polygon([(target_x, tip), (max(0, target_x - half), max(0, tip - half)),
                          (min(w - 1, target_x + half), max(0, tip - half))], fill=color)
            return canvas
        if 'camera' not in effects:
            return canvas
        # Zoom OUT into a small white margin, rather than crop illustration
        # edges. It also permits a small pan towards the current region.
        scale = 1.0 - (0.10 if compound else 0.045) * phase
        size = (max(1, round(w * scale)), max(1, round(h * scale)))
        x1, y1, x2, y2 = active[0]
        center_x, center_y = (x1 + x2) / 2, (y1 + y2) / 2
        slack_x, slack_y = w - size[0], h - size[1]
        left = round(slack_x * (1.0 - center_x / max(1, w)))
        top = round(slack_y * (1.0 - center_y / max(1, h)))
        composed = Image.new("RGB", image.size, "white")
        composed.paste(canvas.resize(size, Image.Resampling.BILINEAR), (left, top))
        return composed
