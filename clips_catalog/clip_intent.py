"""Pure, offline beat-intent classification used by the deterministic clip ranking."""

import re

INTENT_TERMS = {
    "crowd": ("crowd", "fans", "stands"),
    "trophy": ("trophy", "title", "champion"),
    "stadium": ("stadium", "arena", "center court", "centre court"),
    "serve": ("serve", "serves", "serving", "ace"),
    "rally": ("rally", "rallies", "baseline"),
    "celebration": ("celebrat", "erupt", "lifts", "roar"),
    "cinematic": ("cinematic", "dramatic"),
    "close-up": ("close-up", "closeup", "close up"),
    "wide-shot": ("wide shot", "wide-shot", "court-wide", "wide view"),
}
POSITIVE_KEYWORD = 4
POSITIVE_DESCRIPTION = 2
NEGATIVE_PENALTY = 6
MISMATCH_PENALTY = 3
SAME_PLAYER_STREAK_PENALTY = 3

CATEGORIES = ("literal", "player_action", "statistic", "emotional", "transition", "abstract")

_NEGATION = r"(?:not|no|without|instead of)\s+(?:a|an|the)?\s*"
_TRANSITION = re.compile(r"\b(?:meanwhile|later|afterwards?|back in)\b|^\s*then\b", re.IGNORECASE)
_STATISTIC = re.compile(
    r"\b(?!(?:19|20)\d{2}\b)\d+(?:[.,]\d+)?\b|\bpercent\b|\brecords?\b|\btitles\b|%",
    re.IGNORECASE,
)
_EMOTIONAL = re.compile(r"\b(?:tears?|emotions?|emotional|erupts?|joy|cry|cries|heartbreak)\b", re.IGNORECASE)
_ACTION = re.compile(
    r"\b(?:serves?|serving|aces?|forehands?|backhands?|volleys?|returns?|rallies|rally|"
    r"drop shots?|smash(?:es)?|hits?|lobs?|slices?)\b",
    re.IGNORECASE,
)
_NOT_NAMES = {
    "the", "a", "an", "he", "she", "it", "they", "this", "that", "his", "her", "as", "in",
    "at", "on", "but", "and", "so", "when", "while", "then", "meanwhile", "later",
}
_CAPITALIZED = re.compile(r"\b[A-Z][a-z]{2,}\b")


def classify_beat(text: str) -> str:
    text = text or ""
    if not text.strip():
        return "abstract"
    if _TRANSITION.search(text):
        return "transition"
    if _STATISTIC.search(text):
        return "statistic"
    if _EMOTIONAL.search(text):
        return "emotional"
    has_action = bool(_ACTION.search(text))
    has_name = any(word.casefold() not in _NOT_NAMES for word in _CAPITALIZED.findall(text))
    if has_action and has_name:
        return "player_action"
    if has_action:
        return "literal"
    return "abstract"


def extract_intent(text: str) -> dict:
    lowered = (text or "").casefold()
    positive: set[str] = set()
    negative: set[str] = set()
    for term, triggers in INTENT_TERMS.items():
        for trigger in triggers:
            for match in re.finditer(r"\b" + re.escape(trigger), lowered):
                prefix = lowered[:match.start()]
                if re.search(_NEGATION + r"$", prefix):
                    negative.add(term)
                else:
                    positive.add(term)
    negative -= positive
    return {"category": classify_beat(text), "positive": positive, "negative": negative}
