"""Conservative, deterministic pre-media text checks.

These checks reject provably malformed language, placeholders and destructive
rewrites. They are not a semantic or scientific certification: the existing
editor and independent fact check must still verify the actual causal chain.
Only stable reason codes (never owner content) leave this module.
"""
from __future__ import annotations

from dataclasses import dataclass
import re

from .contracts import WhiteboardRequest, WhiteboardStoryboard, cta_location, factual_beats

_WORDS = re.compile(r"[^\W_]+(?:[-‐‑][^\W_]+)*", re.UNICODE)
_CYRILLIC = re.compile(r"[А-Яа-яЁё]")
_LATIN = re.compile(r"[A-Za-z]")
# A short technical identifier is allowed inside a Russian explanation and
# may stand alone as a diagram label. Never treat ordinary English sentences
# as technical identifiers merely because they contain one acronym.
_TECH = re.compile(
    r"(?:[A-Z0-9]{2,12}(?:[-_][A-Z0-9]{1,12})*|"
    r"(?:[A-Z][a-z]?[0-9]*){2,}|"
    r"[A-Za-z]+[0-9][A-Za-z0-9.-]*|"
    r"[A-Za-z]+[A-Z][A-Za-z0-9]*|"
    r"pH|Wi-Fi|Bluetooth|YouTube|ChatGPT|NaCl|H2O|CO2|Na|Cl|Fe|O|H|C)"
)
# A narrow list of common English predicates catches compact mixed-language
# fragments without treating technical product names as erroneous speech.
_FOREIGN_PREDICATE = re.compile(
    r"(?:melts?|freezes?|boils?|flows?|works?|moves?|falls?|lands?|pulls?|"
    r"pushes?|turns?|forms?|creates?|breaks?|causes?|makes?|becomes?|"
    r"remains?|allows?|stops?|starts?|is|are|was|were|has|have|does|"
    r"do|can|will|must|should)", re.IGNORECASE,
)
_PLACEHOLDER = re.compile(
    r"^(?:tbd|todo|placeholder|lorem ipsum|insert text|"
    r"заглушка|текст здесь|вставить текст|"
    r"продолжение следует|дописать|уточнить|исправить)(?:[\s.!?…:;—-]*)$",
    re.IGNORECASE,
)
_GENERIC_VISUAL = re.compile(
    r"^(?:diagram|chart|image|picture|visual|macro|close-up|"
    r"схема|график|картинка|рисунок|визуал|макро)(?:[\s.!?…:;—-]*)$",
    re.IGNORECASE,
)


def _words(text: str) -> list[str]:
    return [token for token in _WORDS.findall(text) if any(c.isalpha() for c in token)]


def _technical(token: str) -> bool:
    return bool(_TECH.fullmatch(token))


def _language_issue(text: str, *, technical_label: bool = False) -> bool:
    tokens = _words(text)
    ru = sum(bool(_CYRILLIC.search(t)) for t in tokens)
    foreign = sum(
        bool(_LATIN.search(t)) and not _CYRILLIC.search(t) and not _technical(t)
        for t in tokens
    )
    # A formula or abbreviation can be the entire label but not an authored
    # spoken statement. A technical name in prose is not a language switch.
    if not ru:
        return not (technical_label and foreign == 0 and (bool(tokens) or any(c.isdigit() for c in text)))
    mixed_predicate = any(
        _LATIN.search(token) and not _CYRILLIC.search(token) and not _technical(token)
        and _FOREIGN_PREDICATE.fullmatch(token) for token in tokens
    )
    return (foreign >= 2 and foreign > ru / 2
            or bool(mixed_predicate and ru <= 4))


def _placeholder(text: str) -> bool:
    stripped = text.strip()
    if not stripped or (not _words(stripped) and not any(c.isdigit() for c in stripped)) or _PLACEHOLDER.fullmatch(stripped):
        return True
    # Ellipses are permitted in a genuine sentence, but a short isolated
    # fragment bracketed by dots is not a spoken explanation.
    return (len(_words(stripped)) <= 4
            and (stripped.startswith(("...", "…")) or stripped.endswith(("...", "…"))))


def _isolated_word_list(text: str) -> bool:
    # Several isolated nouns separated by full stops are not a causal
    # utterance. Do not reject natural short questions or a short hook
    # followed by a substantive sentence.
    if "?" in text or "!" in text:
        return False
    parts = [part.strip() for part in re.split(r"\.(?!\d)", text) if part.strip()]
    return len(parts) >= 2 and all(len(_words(part)) == 1 for part in parts)


def factual_text_issues(narration: str) -> tuple[str, ...]:
    """Check an authored utterance regardless of its eventual fact verdict."""
    issues: list[str] = []
    if _language_issue(narration):
        issues.append("NARRATION_LANGUAGE")
    if _placeholder(narration) or len(_words(narration)) < 2 or _isolated_word_list(narration):
        issues.append("NARRATION_FRAGMENT")
    return tuple(issues)


@dataclass(frozen=True)
class StoryTextMetrics:
    factual_words: int
    cta_words: int
    factual_beats: int
    scenes: int

    @property
    def cta_share(self) -> float:
        total = self.factual_words + self.cta_words
        return self.cta_words / total if total else 0.0


def story_text_metrics(storyboard: WhiteboardStoryboard, request: WhiteboardRequest) -> StoryTextMetrics:
    factual = factual_beats(storyboard, request)
    location = cta_location(storyboard, request.cta_position)
    cta_words = 0
    if location is not None:
        scene_index, beat_index = location
        beats = storyboard.scenes[scene_index].beats
        index = len(beats) - 1 if beat_index is None else beat_index
        if index < len(beats):
            cta_words = len(_words(beats[index].narration))
    return StoryTextMetrics(sum(len(_words(beat.narration)) for _, beat in factual),
                            cta_words, len(factual), len(storyboard.scenes))


def story_text_issues(storyboard: WhiteboardStoryboard, request: WhiteboardRequest) -> tuple[str, ...]:
    """Pre-media readiness checks for Russian authored content, excluding user CTA."""
    issues: list[str] = []
    factual = factual_beats(storyboard, request)
    for scene in storyboard.scenes:
        if _language_issue(scene.title, technical_label=True):
            issues.append("TITLE_LANGUAGE")
        if _placeholder(scene.title):
            issues.append("TITLE_FRAGMENT")
    for _, beat in factual:
        issues.extend(factual_text_issues(beat.narration))
        if _language_issue(beat.label, technical_label=True):
            issues.append("LABEL_LANGUAGE")
        if _placeholder(beat.label):
            issues.append("LABEL_FRAGMENT")
        if _placeholder(beat.visual) or _GENERIC_VISUAL.fullmatch(beat.visual.strip()):
            issues.append("VISUAL_FRAGMENT")
    metrics = story_text_metrics(storyboard, request)
    # This is a minimal completeness floor, not a duration target. A genuinely
    # short two-beat explanation can pass; never demand a fixed 60 s in Auto.
    if metrics.factual_beats < 2 or metrics.factual_words < 12:
        issues.append("EXPLANATION_TOO_SHORT")
    # An exact owner-authored CTA is immutable and can legitimately be long.
    # Do not reject it purely because of word share; retain metrics for the
    # downstream duration check. The default CTA must not dominate content.
    if not request.call_to_action and metrics.cta_share > 0.40:
        issues.append("CTA_DOMINATES")
    packaging = storyboard.packaging
    if packaging is not None:
        if packaging.roles is not None and (len(packaging.roles) != metrics.factual_beats or 'REVEAL' not in packaging.roles):
            issues.append('PACKAGING_COVERAGE')
        if len(_words(packaging.central_answer)) < 2:
            issues.append('ANSWER_FRAGMENT')
        for text in (packaging.central_question, packaging.central_answer,
                     packaging.youtube_title):
            if _language_issue(text, technical_label=True):
                issues.append("PACKAGING_LANGUAGE")
            if _placeholder(text):
                issues.append("PACKAGING_FRAGMENT")
        if _placeholder(packaging.visual_payoff) or _GENERIC_VISUAL.fullmatch(packaging.visual_payoff.strip()):
            issues.append("VISUAL_FRAGMENT")
    return tuple(dict.fromkeys(issues))


def rewrite_text_issues(original: WhiteboardStoryboard, candidate: WhiteboardStoryboard,
                        request: WhiteboardRequest) -> tuple[str, ...]:
    """Reject major content loss without preventing legitimate Auto trimming.

    The original is a baseline for editorial scope, not a truth source.
    Actual evidence, coverage and semantic validation remain mandatory.
    """
    issues = list(story_text_issues(candidate, request))
    before, after = story_text_metrics(original, request), story_text_metrics(candidate, request)
    # Losing >40% of substantive narration is a destructive rewrite, not
    # ordinary de-duplication. Ignore small originals: absolute readiness
    # checks cover those without unstable relative ratios.
    if before.factual_words >= 24 and after.factual_words * 5 < before.factual_words * 3:
        issues.append("REWRITE_TEXT_LOSS")
    if (after.factual_beats * 2 < before.factual_beats
            and after.factual_words * 5 < before.factual_words * 4):
        issues.append("REWRITE_SCOPE_LOSS")
    # Scope-preserving revisions cannot replace a substantive utterance with
    # a tiny fragment while keeping totals high by expanding unrelated beats.
    old_beats, new_beats = factual_beats(original, request), factual_beats(candidate, request)
    if len(old_beats) == len(new_beats):
        for (_, old), (_, new) in zip(old_beats, new_beats, strict=True):
            old_count, new_count = len(_words(old.narration)), len(_words(new.narration))
            if old_count >= 8 and new_count <= 3:
                issues.append("REWRITE_BEAT_TRUNCATED")
                break
    return tuple(dict.fromkeys(issues))
