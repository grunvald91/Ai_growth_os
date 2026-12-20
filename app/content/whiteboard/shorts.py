"""Small shared contract for choosing and retaining one Shorts opening."""
from __future__ import annotations

import re
from typing import Literal

FormulaId = Literal["F01", "F02", "F03", "F04", "F05", "F06", "F07", "F08"]
FORMULAS = {
    "F01": ("overlooked purpose", "a hole in a pen cap", "do not invent a hidden function"),
    "F02": ("real stakes", "rounded aircraft windows", "no unsupported disasters, danger or savings"),
    "F03": ("counterintuitive observation", "a truck with a raised axle", "do not imply a fault"),
    "F04": ("behavioral effect", "a mirror in a lift", "no invented motives or manipulation"),
    "F05": ("simple analogy", "a bird on a wire", "preserve causal and safety qualifications"),
    "F06": ("what-if", "what if a wheel had no tyre", "label hypotheses; respect assumptions"),
    "F07": ("visual paradox", "steel block and steel ship", "resolve the apparent contradiction"),
    "F08": ("comparison", "two different plug connectors", "compare equivalent viewpoints"),
}


def formula_guidance() -> str:
    return " ".join(
        f"{key}: {purpose} (example: {example}; {limit})."
        for key, (purpose, example, limit) in FORMULAS.items()
    ) + " "


def normalize(text: str) -> str:
    return " ".join(re.sub(r"[^\w]+", " ", text.casefold()).split())


def title_within_limit(title: str, limit: int = 55) -> str:
    title = " ".join(title.split())
    if len(title) <= limit:
        return title
    prefix = title[:limit + 1]
    if " " in prefix:
        return prefix.rsplit(" ", 1)[0].rstrip(" ,:;–—")
    # Do not silently chop an unbroken word; keep it intact for owner review.
    return title


def opening_issues(label: str, narration: str, title: str) -> tuple[str, ...]:
    values = (label, narration, title)
    normalized = [normalize(value) for value in values]
    issues = []
    if not 3 <= len(normalized[0].split()) <= 7:
        issues.append("CARD_LENGTH")
    if not 4 <= len(normalized[1].split()) <= 9:
        issues.append("VOICE_LENGTH")
    if len(title) > 55:
        issues.append("TITLE_LENGTH")
    for a, b, name in ((0, 1, "CARD_VOICE"), (0, 2, "CARD_TITLE"), (1, 2, "VOICE_TITLE")):
        if normalized[a] and normalized[a] == normalized[b]:
            issues.append("DUPLICATE_" + name)
    return tuple(issues)
