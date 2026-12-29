"""Pure, offline style metadata: moment type, shot type, tone, shot actions.

Catalog records may carry structured fields (``moment_type``, ``shot_type`` /
``framing``, ``tone`` / ``mood``, ``actions``); when present they take
precedence per category. Otherwise style is inferred by keyword from the
description, keywords/tags, and filename text. Inference is deliberately
conservative: a clip with no style signal simply has empty style sets and
scoring treats it neutrally.

Vocabulary (see clip_selection_rules.md):
- moment types: ``winning-moment``, ``trophy-lift``
- shot types: ``close-up``, ``reaction``, ``wide-rally``
- tones: ``relentless``, ``controlled``, ``explosive``, ``volatile``,
  ``dejected``, ``triumphant``, ``reflective``
- shot-topic actions: ``serve``, ``serve-plus-one``, ``double-fault``,
  ``return``
"""

import re

MOMENT_TERMS = {
    "winning-moment": (
        "winning moment", "match point", "championship point", "match-winning",
        "winning point", "clinches", "clinched", "wins the title",
        "wins the match", "falls to his knees", "falls to her knees",
        "drops to the court", "moment of victory",
    ),
    "trophy-lift": (
        "trophy lift", "lifts the trophy", "lifting the trophy",
        "holds the trophy", "holding the trophy", "kisses the trophy",
        "trophy ceremony", "trophy presentation", "raises the trophy",
        "champion's trophy", "trophy-ceremony",
    ),
}
SHOT_TERMS = {
    "close-up": ("close-up", "close up", "closeup", "tight shot", "face shot"),
    "reaction": (
        "reaction", "reacts", "fist pump", "fist-pump", "roars", "screams",
        "head in hands", "looks to his box", "looks to her box",
    ),
    "wide-rally": (
        "wide shot", "wide-shot", "wide rally", "baseline rally",
        "full court", "court-wide", "wide view", "rally",
    ),
}
TONE_TERMS = {
    "relentless": (
        "relentless", "nonstop", "non-stop", "suffocating", "pressure",
        "never lets up", "wave after wave",
    ),
    "controlled": (
        "controlled", "methodical", "composed", "calm", "measured",
        "clinical", "safe", "steady", "disciplined",
    ),
    "explosive": (
        "explosive", "booming", "thunderous", "huge serve", "blistering",
        "rocket", "powerful",
    ),
    "volatile": (
        "volatile", "chaos", "chaotic", "erratic", "boom-or-bust",
        "boom or bust", "unpredictable", "wild",
    ),
    "dejected": (
        "dejected", "disappointed", "head down", "slumped", "devastated",
        "heartbroken", "in tears",
    ),
    "triumphant": (
        "triumphant", "celebrating", "celebration", "celebrates",
        "fist pump", "fist-pump", "roars", "elated", "joyful",
    ),
    "reflective": (
        "reflective", "quiet", "pensive", "walk off", "walks off",
        "contemplative", "somber", "sombre",
    ),
}
ACTION_TERMS = {
    "serve-plus-one": (
        "serve-plus-one", "serve plus one", "serve+1", "plus-one",
        "plus one winner",
    ),
    "double-fault": ("double fault", "double-fault", "double faults"),
    "serve": ("serve", "serves", "serving", "ace", "aces"),
    "return": ("return", "returns", "returning", "return winner"),
}

# Beat/section archetype language -> desired clip tone. Don's section
# registers: relentless volume, systemic/solved, safe hold machine,
# volatile chaos engine, prosecution vs defense.
BEAT_TONE_TERMS = {
    "relentless": (
        "relentless", "volume king", "never-let-you-breathe", "suffocating",
        "prosecution", "relentlessly",
    ),
    "controlled": (
        "methodical", "safe", "hold machine", "systemic", "solved equation",
        "controlled", "composed", "defense", "high-percentage",
        "high percentage", "shield",
    ),
    "explosive": ("explosive", "booming", "blast", "huge serve", "power"),
    "volatile": (
        "volatile", "chaos", "chaotic", "boom-or-bust", "boom or bust",
        "high-variance", "high variance", "unpredictable",
    ),
    "dejected": ("dejected", "heartbreak", "devastated", "crushing loss"),
    "triumphant": ("triumphant", "triumph", "celebrat"),
    "reflective": ("reflective", "quiet walk", "somber", "sombre"),
}
OPPOSITE_TONES = {
    "relentless": {"controlled", "reflective"},
    "controlled": {"volatile", "explosive"},
    "explosive": {"controlled", "reflective"},
    "volatile": {"controlled"},
    "dejected": {"triumphant"},
    "triumphant": {"dejected"},
    "reflective": {"explosive", "volatile"},
}

_TROPHY_BEAT = re.compile(
    r"\b(?:troph(?:y|ies)|titles?|champion|championship|crowned|lifted the)\b",
    re.IGNORECASE,
)
_PRESSURE_BEAT = re.compile(
    r"\b(?:pressure|momentum|break point|match point|set point|tiebreak|"
    r"tie-break|clutch|nerve|tension|on the line)\b",
    re.IGNORECASE,
)


def _normalize(value: str) -> str:
    return re.sub(r"[^a-z0-9+]+", "-", value.casefold()).strip("-")


def _match_terms(text: str, terms_by_label: dict) -> set:
    found = set()
    lowered = " " + text.casefold().replace("_", "-") + " "
    for label, terms in terms_by_label.items():
        for term in terms:
            if term in lowered:
                found.add(label)
                break
    return found


def _structured_labels(values, vocabulary: dict) -> set:
    """Map structured field values onto the vocabulary (exact or synonym)."""
    if isinstance(values, str):
        values = [values]
    labels = set()
    for value in values or ():
        if not isinstance(value, str):
            continue
        slug = _normalize(value)
        if slug in vocabulary:
            labels.add(slug)
            continue
        labels |= _match_terms(value, vocabulary)
    return labels


def infer_style(text: str = "", *, moment=(), shot=(), tone=(), actions=()) -> dict:
    """Style sets for a clip; structured values win per category."""
    moment_types = _structured_labels(moment, MOMENT_TERMS) or _match_terms(text, MOMENT_TERMS)
    shot_types = _structured_labels(shot, SHOT_TERMS) or _match_terms(text, SHOT_TERMS)
    tones = _structured_labels(tone, TONE_TERMS) or _match_terms(text, TONE_TERMS)
    style_actions = _structured_labels(actions, ACTION_TERMS) or _match_terms(text, ACTION_TERMS)
    # A serve-plus-one clip is also a serve clip for matching purposes.
    if "serve-plus-one" in style_actions:
        style_actions.add("serve")
    return {
        "moment_types": moment_types,
        "shot_types": shot_types,
        "tones": tones,
        "style_actions": style_actions,
    }


def beat_tones(text: str) -> set:
    """Desired clip tones signalled by beat/section archetype language."""
    return _match_terms(text or "", BEAT_TONE_TERMS)


def beat_actions(text: str) -> set:
    """Shot-topic actions named by a beat (serve, double fault, ...)."""
    found = _match_terms(text or "", ACTION_TERMS)
    if "serve-plus-one" in found:
        found.discard("serve")
    return found


def is_trophy_beat(text: str) -> bool:
    return bool(_TROPHY_BEAT.search(text or ""))


def is_pressure_beat(text: str) -> bool:
    return bool(_PRESSURE_BEAT.search(text or ""))
