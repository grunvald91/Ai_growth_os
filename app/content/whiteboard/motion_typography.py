"""Kinetic captions confined to the existing presentation footer.

Only the authored label is animated. Timing is relative to the measured
narration beat, not claimed to be word-level forced audio alignment.
"""
from functools import lru_cache

from PIL import Image, ImageDraw, ImageFont

TYPE_EFFECTS = frozenset(("type_rise", "type_words", "type_accent"))
BG = (18, 35, 54)
FG = (244, 249, 253)
ACCENT = (45, 212, 191)


def _ease(value):
    x = max(0.0, min(1.0, value))
    return x * x * (3 - 2 * x)


def _color(target, alpha):
    return tuple(round(a + (b - a) * alpha) for a, b in zip(BG, target, strict=True))


@lru_cache(maxsize=32)
def _font(size):
    return ImageFont.truetype("DejaVuSans-Bold.ttf", size)


@lru_cache(maxsize=128)
def _layout(label, width, height):
    words = label.split()
    if not words or len(words) > 12 or width < 48 or height < 22:
        return None
    draw = ImageDraw.Draw(Image.new("RGB", (1, 1)))
    # Fit the entire phrase at a stable size. Never clip or split a word.
    for size in range(min(width // 9, height // 3), 9, -1):
        font = _font(size)
        space = draw.textlength(" ", font=font)
        widths = [draw.textlength(word, font=font) for word in words]
        if max(widths) > width:
            continue
        lines = [[]]
        occupied = 0.0
        for word, word_width in zip(words, widths, strict=True):
            extra = space if lines[-1] else 0
            if occupied + extra + word_width > width:
                lines.append([])
                occupied = 0.0
                extra = 0
            lines[-1].append((word, word_width))
            occupied += extra + word_width
        line_h = size + max(3, size // 5)
        if len(lines) > 2 or len(lines) * line_h + 8 > height:
            continue
        positioned = []
        for line_index, line in enumerate(lines):
            full = sum(v for _, v in line) + space * (len(line) - 1)
            x = (width - full) / 2
            y = (height - len(lines) * line_h) / 2 + line_index * line_h
            for word, word_width in line:
                positioned.append((word, x, y, word_width))
                x += word_width + space
        return font, tuple(positioned), size
    return None


def draw_kinetic(canvas, top, label, effect, progress):
    if effect not in TYPE_EFFECTS:
        return False
    w, h = canvas.size
    # Draw on a clipped, independent panel, not on the original artwork.
    pad = max(6, w // 18)
    panel_h = h - top - 4
    layout = _layout(label, w - 2 * pad, panel_h)
    if layout is None:
        return False
    font, words, size = layout
    p = max(0.0, min(1.0, progress))
    panel = Image.new("RGB", (w, panel_h), BG)
    draw = ImageDraw.Draw(panel)
    for i, (word, x, y, word_width) in enumerate(words):
        if effect == "type_words":
            delay = 0.48 * i / max(1, len(words) - 1)
            alpha = _ease((p - delay) / 0.32)
        else:
            alpha = _ease(p / 0.48)
        offset = round((1 - alpha) * min(12, size // 4))
        draw.text((pad + x, y + offset), word, font=font, anchor="lt",
                  fill=_color(FG, alpha))
        if effect == "type_accent" and i == len(words) - 1:
            emphasis = _ease((p - 0.35) / 0.4)
            # A final word underline is a stylistic cue, never new content.
            if emphasis > 0:
                draw.text((pad + x, y + offset), word, font=font, anchor="lt",
                          fill=_color(ACCENT, emphasis))
                bottom = y + offset + draw.textbbox((0, 0), word, font=font, anchor="lt")[3] + 2
                draw.line((pad+x, bottom, pad+x+word_width*emphasis, bottom),
                          fill=ACCENT, width=max(1, size // 12))
    canvas.paste(panel, (0, top + 4))
    return True
