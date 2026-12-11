"""Conservative 2.5D parallax for two already authored, isolated diagrams.

No depth inference, inpainting, segmentation provider or synthesized pixels.
Both crops remain within their original disjoint regions; future beats are
never sampled from the original artwork into a rendered frame.
"""
from __future__ import annotations

import math
from PIL import Image, ImageChops

from .motion_layers import _pixel_box, _overlap, _white_perimeter


def _isolated_crop(image, box, all_boxes):
    w, h = image.size
    x1, y1, x2, y2 = box
    rw, rh = x2 - x1, y2 - y1
    if not (0 <= x1 < x2 <= w and 0 <= y1 < y2 <= h):
        return None
    if min(rw, rh) < 24 or rw * rh > w * h // 2:
        return None
    if any(_overlap(box, other) for other in all_boxes if other is not box):
        return None
    if not _white_perimeter(image, box):
        return None
    crop = image.crop(box)
    # Exact white is intentional: a textured or off-white field needs real
    # segmentation/inpainting, not a rectangular cutout.
    ink = ImageChops.difference(crop, Image.new("RGB", crop.size, "white")).getbbox()
    if ink is None:
        return None
    left, top, right, bottom = ink
    room = min(left, rw - right) - 2
    if room < 2:
        return None
    return (x1 + left, y1 + top, x1 + right, y1 + bottom), room


def draw_parallax(image, canvas, assets, beat, progress):
    """Move rear and front at different amplitudes, preserving the reveal."""
    if beat != 1 or image.mode != "RGB":
        return canvas
    # Skip stationary frames before inspecting any image pixels.
    p = max(0.0, min(1.0, progress))
    phase = math.sin(2 * math.pi * p) * math.sin(math.pi * p)
    if abs(phase) < 1e-6:
        return canvas
    w, h = image.size
    entries = [(r, _pixel_box(r.box, w, h)) for r in assets.regions.regions]
    rear = [box for r, box in entries if r.beat_index == 0 and r.box[3] > 150]
    front = [box for r, box in entries if r.beat_index == 1]
    if len(rear) != 1 or len(front) != 1:
        return canvas
    boxes = [box for _, box in entries]
    if sum((b[2]-b[0])*(b[3]-b[1]) for b in (rear[0], front[0])) > w*h//2:
        return canvas
    a = _isolated_crop(image, rear[0], boxes)
    b = _isolated_crop(image, front[0], boxes)
    if a is None or b is None:
        return canvas
    # A virtual camera sweep: the foreground travels farther in the same
    # direction. Both return to their exact original position at boundaries.
    far = min(a[1], max(2, round(w * 0.012)), b[1] // 2)
    near = min(b[1], max(4, round(w * 0.045)))
    if far < 1 or near <= far:
        return canvas
    result = canvas.copy()
    for (ink, _), amplitude in ((a, far), (b, near)):
        shift = round(phase * amplitude)
        if not shift:
            continue
        x1, y1, x2, y2 = ink
        layer = canvas.crop(ink)
        result.paste((255, 255, 255), ink)
        result.paste(layer, (x1 + shift, y1))
    return result
