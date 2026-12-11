"""Bounded vector connector for explicitly directed storyboard flow.

Only a clear, white corridor between already revealed regions is eligible.
No generated code, inference from spatial proximity, or new provider calls.
"""
from __future__ import annotations

from PIL import ImageDraw


def _corridor(source, target, w, h):
    # Inclusive boxes. Require an overlapping orthogonal span and a visible gap.
    sx1, sy1, sx2, sy2 = source
    tx1, ty1, tx2, ty2 = target
    margin = max(3, min(w, h) // 90)
    radius = max(4, min(w, h) // 55)
    min_length = 4 * radius
    low, high = max(sy1, ty1), min(sy2, ty2)
    if high - low >= 2 * radius:
        y = (low + high) // 2
        if tx1 - sx2 >= min_length + 2 * margin:
            return (sx2 + margin, y), (tx1 - margin, y), radius
        if sx1 - tx2 >= min_length + 2 * margin:
            return (sx1 - margin, y), (tx2 + margin, y), radius
    low, high = max(sx1, tx1), min(sx2, tx2)
    if high - low >= 2 * radius:
        x = (low + high) // 2
        if ty1 - sy2 >= min_length + 2 * margin:
            return (x, sy2 + margin), (x, ty1 - margin), radius
        if sy1 - ty2 >= min_length + 2 * margin:
            return (x, sy1 - margin), (x, ty2 + margin), radius
    return None


def draw_flow(image, canvas, source, target, progress):
    """Grow a vector arrow in a verified clear corridor; otherwise keep fade."""
    w, h = image.size
    route = _corridor(source, target, w, h)
    if route is None or progress <= 0:
        return canvas
    (x1, y1), (x2, y2), radius = route
    horizontal = y1 == y2
    # Reserve the full shaft and head footprint; do not paint over other
    # illustration content, even if it is still hidden by the reveal mask.
    if horizontal:
        bounds = (min(x1, x2), y1 - radius, max(x1, x2) + 1, y1 + radius + 1)
    else:
        bounds = (x1 - radius, min(y1, y2), x1 + radius + 1, max(y1, y2) + 1)
    if not (0 <= bounds[0] < bounds[2] <= w and 0 <= bounds[1] < bounds[3] <= h):
        return canvas
    if any(low < 250 for low, _ in image.crop(bounds).convert("RGB").getextrema()):
        return canvas
    # Start with a visible shaft, add the head only once it fits. The entire
    # vector stays inside the verified corridor, including reverse directions.
    length = abs(x2 - x1) + abs(y2 - y1)
    fraction = min(1.0, max(0.0, progress))
    distance = round(length * fraction)
    dx = (x2 > x1) - (x2 < x1)
    dy = (y2 > y1) - (y2 < y1)
    tip = (x1 + dx * distance, y1 + dy * distance)
    width = max(2, radius // 3)
    if distance < width:
        return canvas
    draw = ImageDraw.Draw(canvas)
    color = (15, 118, 110)
    # Keep line caps within the route by starting a half-width inward.
    start = (x1 + dx * (width // 2), y1 + dy * (width // 2))
    if distance >= 2 * radius:
        back = (tip[0] - dx * radius, tip[1] - dy * radius)
        draw.line((start, back), fill=color, width=width)
        draw.polygon([tip, (back[0] - dy * radius, back[1] + dx * radius),
                      (back[0] + dy * radius, back[1] - dx * radius)], fill=color)
    else:
        draw.line((start, tip), fill=color, width=width)
    return canvas
