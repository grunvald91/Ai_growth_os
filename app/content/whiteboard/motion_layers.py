"""CPU-only regional layers extracted from an existing white-background picture.

No segmentation model, network request, background inpainting or new image.
Only an isolated complete diagram may move; the stationary artwork is unchanged.
"""
from __future__ import annotations

import math

from PIL import Image, ImageDraw


def _pixel_box(box, w, h):
    x1, y1, x2, y2 = box
    return (x1 * w // 1000, y1 * h // 1000,
            math.ceil(x2 * w / 1000), math.ceil(y2 * h / 1000))


def _overlap(a, b):
    return max(a[0], b[0]) < min(a[2], b[2]) and max(a[1], b[1]) < min(a[3], b[3])


def _white_perimeter(image, box):
    left, top, right, bottom = box
    # Inspect only narrow strips of the ORIGINAL artwork; a faded mask could
    # otherwise hide a cut-through object. Require near-white in all channels.
    band = max(1, min(4, min(right - left, bottom - top) // 20))
    strips = (
        (left, top, right, top + band),
        (left, bottom - band, right, bottom),
        (left, top, left + band, bottom),
        (right - band, top, right, bottom),
    )
    return all(min(channel[0] for channel in image.crop(strip).getextrema()) >= 250
               for strip in strips)


def move_isolated_region(image, canvas, assets, beat, inclusive_box, phase, *, strength=0.14):
    """Modify only the active region of a fresh RGB frame; else return the fade.

    A bounded shrink/lift within the original box makes the region a composited
    layer. It never covers a neighboring region, moves a cropped object, or
    changes the relationships inside a connected diagram. No persistent cache.
    """
    w, h = image.size
    x1, y1, x2, y2 = inclusive_box
    box = (x1, y1, x2 + 1, y2 + 1)
    rw, rh = box[2] - x1, box[3] - y1
    # Limit per-frame resampling to at most half the canvas, and never crop
    # outside the original image. Large or crowded scenes simply fade.
    if image.mode != "RGB" or not (0 <= x1 < box[2] <= w and 0 <= y1 < box[3] <= h):
        return canvas
    if min(rw, rh) < 24 or rw * rh > w * h // 2:
        return canvas
    for region in assets.regions.regions:
        other = _pixel_box(region.box, w, h)
        if region.beat_index == beat and other == box:
            continue
        if _overlap(box, other):
            return canvas
    if not _white_perimeter(image, box):
        return canvas
    phase = max(0.0, min(1.0, phase))
    scale = 1.0 - max(0.0, min(0.28, strength)) * phase
    width, height = max(1, round(rw * scale)), max(1, round(rh * scale))
    if (width, height) == (rw, rh):
        return canvas
    # Existing reveal opacity is preserved. Never read unmasked source pixels
    # into the moving layer or expose material belonging to later beats.
    layer = canvas.crop(box).resize((width, height), Image.Resampling.BILINEAR)
    ImageDraw.Draw(canvas).rectangle((x1, y1, x2, y2), fill="white")
    canvas.paste(layer, (x1 + (rw - width) // 2, y1 + (rh - height) // 4))
    return canvas
