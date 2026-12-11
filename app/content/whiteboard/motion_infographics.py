"""Deterministic infographic grammar and rendering; no generated numeric data."""
from __future__ import annotations

from decimal import Decimal
import re
from functools import lru_cache

from PIL import ImageDraw, ImageFont

INFOGRAPHIC_EFFECTS = frozenset(("metric", "bars"))
# A deliberately small grammar: nonnegative, finite decimals, explicit
# categories and a shared unit. No implied totals, percentages or conversion.
_ITEM = re.compile(r"(?P<label>[^=;\r\n]{1,28}?)\s*=\s*(?P<number>[0-9]{1,9}(?:[.,][0-9]{1,3})?)(?:\s*(?P<unit>%|₽|шт\.?|чел\.?|мин|с|ч|кг|км|м))?\Z")


def parse_infographic(effect, label):
    if effect not in INFOGRAPHIC_EFFECTS or len(label) > 60:
        return None
    parts = label.split(";")
    if len(parts) not in ((1,) if effect == "metric" else (2, 3)):
        return None
    rows = []
    units = set()
    for part in parts:
        match = _ITEM.fullmatch(part.strip())
        if not match:
            return None
        name = match["label"].strip()
        if not name or not any(c.isalpha() for c in name):
            return None
        number = match["number"]
        unit = match["unit"] or ""
        value = Decimal(number.replace(",", "."))
        if unit == "%" and value > 100:
            return None
        units.add(unit)
        rows.append((name, number + (" " + unit if unit else ""), value))
    if len(units) != 1 or len({name.casefold() for name, _, _ in rows}) != len(rows):
        return None
    if effect == "bars" and not any(value > 0 for _, _, value in rows):
        return None
    return tuple(rows)


def supplied_infographic(effect, label, request):
    """Match the entire category/value statement to an owner-supplied line.

    This proves provenance, not factual accuracy. Do not recover numbers from
    arbitrary prose or match digits independently of their categories.
    """
    rows = parse_infographic(effect, label)
    if rows is None:
        return False
    wanted = " ".join(label.split())
    for source in (request.source_script, request.background_notes, request.reference_materials):
        for line in source.splitlines():
            if " ".join(line.split()) == wanted:
                return True
    return False


@lru_cache(maxsize=32)
def _font(size):
    return ImageFont.truetype("DejaVuSans-Bold.ttf", size)


def _fit(draw, text, width, max_size, *, exact=False):
    for size in range(max_size, 7, -1):
        font = _font(size)
        if draw.textlength(text, font=font) <= width:
            return text, font
    if exact:
        return None, None
    font = _font(8)
    while text and draw.textlength(text + "…", font=font) > width:
        text = text[:-1]
    return (text + "…" if text else ""), font


def draw_infographic(canvas, top, rows, effect, progress):
    """Draw only inside the reserved footer, on a stable scene layout."""
    w, h = canvas.size
    area = h - top
    if w < 100 or area < 70:
        return False
    p = max(0.0, min(1.0, progress))
    p = p * p * (3 - 2 * p)
    draw = ImageDraw.Draw(canvas)
    pad = max(8, w // 18)
    fg = (244, 249, 253)
    bg = (18, 35, 54)
    teal = (45, 212, 191)
    if effect == "metric":
        name, display, _ = rows[0]
        name, nf = _fit(draw, name, w - 2 * pad, max(10, min(w // 17, area // 5)))
        display, vf = _fit(draw, display, w - 2 * pad, max(12, min(w // 7, area // 3)), exact=True)
        if vf is None:
            return False
        color = tuple(round(a + (b - a) * p) for a, b in zip(bg, fg, strict=True))
        number_color = tuple(round(a + (b - a) * p) for a, b in zip(bg, teal, strict=True))
        draw.text((w // 2, top + area // 4), name, font=nf, fill=color, anchor="mm")
        draw.text((w // 2, top + area * 2 // 3 + round((1-p) * area / 12)),
                  display, font=vf, fill=number_color, anchor="mm")
        return True
    # True zero-based bars, normalized to the largest supplied value.
    maximum = max(value for _, _, value in rows)
    row_h = (area - 2 * pad) // len(rows)
    if row_h < 18:
        return False
    bar_w = w - 2 * pad
    for index, (name, display, value) in enumerate(rows):
        y = top + pad + index * row_h
        # Reserve separate label/value columns; preserve exact numeric value.
        display, vf = _fit(draw, display, bar_w * 3 // 5, max(8, min(w // 22, row_h // 3)), exact=True)
        if vf is None:
            return False
        available = max(8, bar_w - round(draw.textlength(display, font=vf)) - 6)
        name, nf = _fit(draw, name, available, max(8, min(w // 22, row_h // 3)))
        draw.text((pad, y), name, font=nf, fill=fg, anchor="lt")
        draw.text((w-pad, y), display, font=vf, fill=fg, anchor="rt")
        bar_top = y + row_h // 2
        bar_bottom = min(h - 2, bar_top + max(3, row_h // 4))
        draw.rectangle((pad, bar_top, w-pad-1, bar_bottom), fill=(42, 63, 81))
        length = round(bar_w * float(value / maximum) * p)
        if length > 0:
            draw.rectangle((pad, bar_top, min(w-pad-1, pad+length-1), bar_bottom), fill=teal)
    return True
