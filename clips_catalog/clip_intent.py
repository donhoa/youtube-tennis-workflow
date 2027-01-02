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


# --- Visual intent (debugging/explanatory only; never affects selection) ---
#
# Fixed vocabulary describing what a beat's visual is *for*, recorded on plan
# rows so QA can tell "system misunderstood the narration" apart from "system
# understood but found no suitable footage". It is not a matching rule: it
# does not feed scoring, shortlists, or AI acceptance, and Gemini may correct
# it without affecting clip choices.
#
# Precedence when several apply (first match wins):
#   graphic > comparison > technical > emotional > evidence > illustration
# Rationale: a chart beat naming two players is still a graphic; an explicit
# two-player contrast outranks the shot mechanics inside it; a named
# technique (serve-plus-one) outranks the emotion around it; explicit
# celebration/reaction/pressure language outranks the factual claim it
# accompanies ("lifting the trophy" is emotional, "won two titles" is
# evidence); anything else factual/event-specific is evidence, and the
# remainder is illustration.
VISUAL_INTENTS = (
    "evidence", "illustration", "technical", "comparison", "graphic",
    "emotional",
)

_GRAPHIC_CUE = re.compile(
    r"\b(?:chart|graph|graphic|column|axis|scatter\s*plot|bar\s+chart|"
    r"line\s+chart|timeline|weighted\s+(?:total|totals|points?|titles?)|"
    r"points?\s+total|look at (?:this|the) (?:chart|graph|column|table)|"
    r"on (?:this|the) (?:chart|graph|table))\b",
    re.IGNORECASE,
)
_COMPARISON_CUE = re.compile(
    r"\b(?:versus|vs\.?|head[- ]to[- ]head|compared?\s+(?:to|with)|"
    r"comparison|whereas|while|leads?|ahead of|behind|gap between|"
    r"differen(?:ce|t)|both of them|each of them|meetings? against|"
    r"record against|edge over|better than|more than|fewer than|"
    r"twice as|half as)\b",
    re.IGNORECASE,
)
_TECHNICAL_CUE = re.compile(
    r"\b(?:serve[- ]plus[- ]one|serve\+1|plus[- ]one|double[- ]faults?|"
    r"follow[- ]up shot|return position|ball toss|contact point|footwork|"
    r"technique|mechanics|serve direction|serve placement|second[- ]serve|"
    r"kick serve|slice serve|topspin|backspin|net clearance|"
    r"tak(?:es|ing) the ball (?:earlier|on the rise)|early ball|"
    r"redirect(?:ed|s|ing)? (?:the )?backhand)\b",
    re.IGNORECASE,
)
_EMOTIONAL_CUE = re.compile(
    r"\b(?:lifts? (?:the )?trophy|lifting (?:the )?trophy|trophy lift|"
    r"celebrat\w*|reactions?|reacts|roars?|screams?|tears?|cries|crying|"
    r"fist pump|head in (?:his|her) hands|falls? to (?:his|her) knees|"
    r"dejected|devastated|heartbreak\w*|frustrat\w*|elated|joy\w*|"
    r"crowd erupts?|pressure|momentum|clutch|nerve|tension|"
    r"on the line|break point|match point|set point|tiebreak|tie-break)\b",
    re.IGNORECASE,
)
_EVIDENCE_CUE = re.compile(
    r"\b(?:won|wins?|winning|beat|beats|beaten|defeated|lost|loses|"
    r"titles?|troph(?:y|ies)|champion\w*|final|semi-?final|quarter-?final|"
    r"grand slam|masters|record|ranked|ranking|world no\.?|number one|"
    r"year[- ]end|meetings?|straight (?:wins|losses|meetings)|"
    r"head[- ]to[- ]head)\b|\b(?:19|20)\d{2}\b|"
    r"\b\d+(?:[.,]\d+)?\s*(?:%|percent|aces?|titles?|wins?|matches|points?)\b|"
    r"\b\d+\s*(?:-|–|—|and)\s*\d+\b",
    re.IGNORECASE,
)
_EVENT_TERMS = (
    "australian open", "french open", "roland garros", "wimbledon",
    "us open", "u.s. open", "indian wells", "miami", "monte-carlo",
    "monte carlo", "madrid", "rome", "cincinnati", "shanghai", "paris",
    "turin", "atp finals", "davis cup", "olympic",
)


def classify_visual_intent(text: str, placeholder: str = None,
                           named_player_count: int = 0,
                           section_text: str = None) -> str:
    """Classify a beat's visual intent (debugging label only).

    ``placeholder`` is the deterministic placeholder kind, if any;
    ``named_player_count`` is how many known players the beat names;
    ``section_text`` is the section name, used only as a weak comparison
    signal ("Alcaraz versus Sinner" sections). Precedence is documented
    above VISUAL_INTENTS. Never raises; empty text is illustration.
    """
    text = text or ""
    if placeholder == "chart" or _GRAPHIC_CUE.search(text):
        return "graphic"
    if placeholder == "blind_hook":
        # Blind-test hooks hide two identities being compared.
        return "comparison"
    section_comparison = bool(
        section_text and re.search(r"\b(?:versus|vs\.?)\b", section_text, re.IGNORECASE)
    )
    if (named_player_count >= 2 and _COMPARISON_CUE.search(text)) or (
        section_comparison and _COMPARISON_CUE.search(text)
    ):
        return "comparison"
    if _TECHNICAL_CUE.search(text):
        return "technical"
    if _EMOTIONAL_CUE.search(text):
        return "emotional"
    lowered = text.casefold()
    if (
        placeholder in {"historical", "named_match", "sequence_missing"}
        or _EVIDENCE_CUE.search(text)
        or any(term in lowered for term in _EVENT_TERMS)
    ):
        return "evidence"
    return "illustration"
