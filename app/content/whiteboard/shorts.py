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


BeatRole = Literal["HOOK", "QUESTION", "CLUE", "TENSION", "MECHANISM", "REVEAL", "PAYOFF", "ENDING"]

# These are instructions for a semantic editorial review, not assertions that
# deterministic text matching can detect every conceptual error.
STORY_REVIEW_RULES = (
    "Assign packaging.roles one role per authored beat in flattened scene order; CTA is inserted by code "
    "and must never have a role in this list. Rebuild roles after every edit. HOOK or QUESTION opens; "
    "CLUE and TENSION advance the open question; MECHANISM supplies necessary causality; "
    "REVEAL states the single answer; PAYOFF demonstrates it without repeating the explanation; "
    "ENDING is optional. For a very short story the REVEAL beat can itself demonstrate the answer. "
    "Check the actual words and visuals, not only the role names. Review for EARLY_REVEAL (before middle/start CTA), "
    "DUPLICATE_ANSWER (including paraphrases), VISUAL_SPOILER, FALSE_ENDING, RESTART_AFTER_CTA, WEAK_TRANSITION, "
    "UNRELATED_FACT and MISSING_PAYOFF. Every fact must contribute a necessary premise, causal link, "
    "or demonstration of the same question. Remove tangents even if interesting or true. "
    "Do not replace an unsupported causal link with an invented one. Correct material errors in one pass. "
    "No DUPLICATE_CTA: no extra subscription/like request in authored narration. "
)


def story_issues(beats, packaging, *, position: str, cut: int | None, owner_cta: str) -> tuple[str, ...]:
    """Advisory findings from ordered authored beats, never a semantic certification."""
    issues = []
    lines = [normalize(b.narration) for b in beats]
    if len(set(lines)) != len(lines):
        issues.append("REPEATED_NARRATION")
    if position != "off" and owner_cta and normalize(owner_cta) in lines:
        issues.append("DUPLICATE_CTA")
    if packaging is None:
        return tuple(issues)
    roles = packaging.roles
    if roles is None:
        issues.append("ROLES_MISSING")
    elif len(roles) != len(beats):
        issues.append("ROLE_COUNT")
    else:
        if roles[0] not in ("HOOK", "QUESTION"):
            issues.append("OPENING_ROLE")
        if roles.count("REVEAL") > 1:
            issues.append("DUPLICATE_ANSWER")
        if "REVEAL" not in roles:
            issues.append("MISSING_PAYOFF")
        if position in ("start", "middle") and cut is not None:
            if any(role in ("REVEAL", "PAYOFF") for role in roles[:cut]):
                issues.append("EARLY_REVEAL")
            if "ENDING" in roles[:cut]:
                issues.append("FALSE_ENDING")
            if cut < len(roles) and roles[cut] == "HOOK":
                issues.append("RESTART_AFTER_CTA")
    # Only detect a literal multiword answer. Semantic equivalents and visuals
    # require the existing editor; an absent finding is not proof of quality.
    answer = normalize(packaging.central_answer)
    if len(answer.split()) >= 3 and position in ("middle", "start") and cut is not None:
        for beat in beats[:cut]:
            if any(f" {answer} " in f" {normalize(value)} " for value in (beat.narration, beat.label, beat.visual)):
                issues.append("EARLY_ANSWER_LITERAL")
                break
    return tuple(dict.fromkeys(issues))
