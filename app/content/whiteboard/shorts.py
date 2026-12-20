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


EndingType = Literal["demonstration", "visual_return", "question"]

ENDING_GUIDANCE = (
    "Set packaging.ending to exactly one ending type: demonstration (show the causal effect), "
    "visual_return (revisit the opening object or comparison with the now-explained detail; no repeated "
    "opening audio and no extra image or loop asset), or question (one brief relevant question after the answer). "
    "Choose demonstration for physical mechanisms by default; visual_return is useful when the opening "
    "puzzle is visibly resolved. A question is allowed only with CTA off and only if enough content fits "
    "naturally. Never ask for likes, subscriptions or comments when CTA is off. "
    "With any scheduled CTA, use demonstration or visual_return; the exact owner CTA is inserted separately. "
    "For one scene prefer a single demonstrated REVEAL rather than spending a beat on an extra ending. "
    "Answer the central question once; do not conclude, add a tangent and conclude again. "
    "Do not repeat the opening question or mechanism as a recap. The final visual must show the answer "
    "using the same objects and relationships as the opening. The final narrated beat should finish "
    "the explanation, not introduce new causes, fresh claims or a generic sign-off. "
    "The Auto mode should remove redundant ending beats/scenes when the explanation remains complete; "
    "preserve exactly two authored beats per remaining scene, no extra model calls or media assets. "
    "For fixed lengths preserve the approved scene count; use substantive steps of the same mechanism "
    "instead of filler. Recheck ending and roles after any edit. "
)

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
    if packaging.ending is not None:
        if packaging.ending == "question":
            if position != "off":
                issues.append("QUESTION_WITH_CTA")
            if not beats[-1].narration.rstrip().endswith("?"):
                issues.append("ENDING_QUESTION_MISSING")
            if roles is not None and len(roles) == len(beats) and roles[-1] != "ENDING":
                issues.append("ENDING_ROLE")
        elif roles is not None and len(roles) == len(beats) and roles[-1] not in ("REVEAL", "PAYOFF"):
            issues.append("ENDING_ROLE")
        if roles is not None and len(roles) == len(beats) and "REVEAL" in roles:
            reveal_at = roles.index("REVEAL")
            if any(role in ("HOOK", "QUESTION", "CLUE", "TENSION", "MECHANISM", "ENDING") for role in roles[reveal_at+1:-1]):
                issues.append("POST_REVEAL_TANGENT")
            if roles[-1] in ("HOOK", "QUESTION", "CLUE", "TENSION", "MECHANISM"):
                issues.append("POST_REVEAL_TANGENT")
        if packaging.ending is not None and packaging.ending != "question" and beats[-1].narration.rstrip().endswith("?"):
            issues.append("UNRESOLVED_FINAL_QUESTION")
    # Only detect a literal multiword answer. Semantic equivalents and visuals
    # require the existing editor; an absent finding is not proof of quality.
    answer = normalize(packaging.central_answer)
    if len(answer.split()) >= 3 and position in ("middle", "start") and cut is not None:
        for beat in beats[:cut]:
            if any(f" {answer} " in f" {normalize(value)} " for value in (beat.narration, beat.label, beat.visual)):
                issues.append("EARLY_ANSWER_LITERAL")
                break
    return tuple(dict.fromkeys(issues))


def blocking_story_issues(beats, packaging, *, position: str, cut: int | None,
                          owner_cta: str) -> tuple[str, ...]:
    """Narrow literal checks only; metadata roles and semantic hints stay advisory."""
    issues = []
    lines = [normalize(b.narration) for b in beats]
    if position != "off" and owner_cta and normalize(owner_cta) in lines:
        issues.append("DUPLICATE_CTA")
    if packaging is not None and position in ("start", "middle") and cut is not None:
        answer = normalize(packaging.central_answer)
        if len(answer.split()) >= 3:
            # Require exact *whole spoken statements* on both sides, not keyword
            # matches in a question, visual, analogy or a predicted role.
            statements = [normalize(b.narration) if not b.narration.rstrip().endswith("?") else ""
                          for b in beats]
            if answer in statements[:cut] and answer in statements[cut:]:
                issues.append("REPEATED_ANSWER_ACROSS_CTA")
    return tuple(issues)
