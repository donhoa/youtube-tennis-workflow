"""Gemini section-by-section review of a deterministic timeline plan.

The deterministic plan is always the fallback: any API, parsing or validation
failure keeps the deterministic choices for the affected section and is recorded
in the plan's top-level ``ai_review`` block.
"""

import hashlib
import json
import os
import sys
import time
from pathlib import Path
from typing import Callable, Optional

MAX_CATALOG_CLIPS = 400
TOP_CANDIDATES_PER_BEAT = 20
MAX_PAYLOAD_BYTES = 300_000
MAX_ATTEMPTS = 3
TIMEOUT_SEC = 60
RETRY_DELAYS = (2, 4)
RULES_FILENAME = "clip_selection_rules.md"
DEFAULT_MODEL = "gemini-3.5-flash-lite"

CATEGORIES = (
    "missing_credentials", "transport", "timeout", "rate_limit", "server",
    "bad_response", "catalog_too_large",
)


class AiReviewError(Exception):
    def __init__(self, message: str, category: str, retryable: bool = False, attempts: int = 0):
        super().__init__(message)
        self.category = category
        self.retryable = retryable
        self.attempts = attempts


def _matcher():
    if __package__:
        from . import match_timeline
    else:
        import match_timeline
    return match_timeline


def load_rules(root: Path) -> tuple[Optional[str], str]:
    path = Path(root) / RULES_FILENAME
    if not path.exists():
        return None, "not_found"
    try:
        return path.read_text(encoding="utf-8"), "loaded"
    except (OSError, UnicodeError) as error:
        return None, f"read_error: {error}"


def _catalog_entry(candidate: dict) -> dict:
    return {
        "clip_id": candidate["clip_id"],
        "description": candidate.get("description"),
        "keywords": sorted(candidate.get("tags", ())),
        "player": candidate.get("player"),
        "stroke": candidate.get("stroke"),
        "tournament": candidate.get("tournament"),
        "surface": candidate.get("surface"),
        "duration_sec": candidate.get("duration_sec"),
    }


def build_section_payload(script_text, section, sections, plan_rows, candidates, rules, final_choices,
                          shortlists=None) -> dict:
    if len(candidates) > MAX_CATALOG_CLIPS:
        raise AiReviewError(
            f"eligible catalog has {len(candidates)} clips; limit is {MAX_CATALOG_CLIPS}",
            "catalog_too_large",
        )
    by_index = {row["beat_index"]: row for row in plan_rows}

    def beats_of(item, with_clip):
        result = []
        for index in range(item["first_beat_index"], item["last_beat_index"] + 1):
            row = by_index.get(index)
            if row is None:
                continue
            entry = {"beat_index": index, "beat_text": row["beat_text"]}
            if with_clip:
                entry["current_clip_id"] = row["clip_id"]
                entry["current_clip_ids"] = [
                    clip["clip_id"] for clip in row.get("clips") or []
                ] or ([row["clip_id"]] if row["clip_id"] else [])
                entry["target_duration_sec"] = row.get("target_duration_sec")
                entry["available_duration_sec"] = row.get("available_duration_sec")
                entry["section_role"] = row.get("section_role")
                entry["placeholder"] = row.get("placeholder")
                entry["intended_subject"] = row.get("intended_subject")
                entry["visual_intent"] = row.get("visual_intent")
                if shortlists is not None:
                    entry["candidate_clip_ids"] = shortlists[index]
            result.append(entry)
        return result

    payload = {
        "instructions": (
            "Rebuild ONLY the target section. Use the full script for story and pacing context. "
            "For each beat choose an ordered list of 1-3 clip_ids from that beat's "
            "`candidate_clip_ids` in `catalog` (a single `clip_id` is also accepted). Clips are "
            "pre-cut segments and are never trimmed: the sum of their `duration_sec` values must "
            "fit the beat's `available_duration_sec` with at most 1 second of overrun (overrun is "
            "carried into the next beat); coming up short leaves a short empty gap, which is "
            "acceptable. Prefer shot lengths by `section_role`: hook 1.5-2s, analysis 3-4s, "
            "final 2-3s (soft preference). Logos, watermarks, static cards, and audio "
            "stems/SFX are never B-roll candidates, even if they appear in a candidate "
            "list. The stand-in close-up/reaction fallback applies ONLY to ordinary "
            "beats, never to named-match, historical, injury, or blind-hook beats. "
            "Resolve pronoun antecedents from context; if genuinely ambiguous in a "
            "multi-player sentence, default to the beat's `intended_subject`, flag "
            "`ambiguous_pronoun` in the rationale, and do not guess a different player "
            "or leave a placeholder for ambiguity alone. In the final section, the "
            "closing shot matches the script's verdict subject; any end-screen tease "
            "is manual and not a selection target. Do not invent clips, do not repeat a clip within a "
            "beat or in adjacent beats (including the last clip of the previous section and the "
            "first clip of the next section), and do not change beat text. Treat `rules` as "
            "preferences, not hard constraints. Empty-slot exception: for a beat the rules say to "
            "leave empty (chart/graphic, injury/absence, historical era with no footage, blind-test "
            "hook, named match with no footage from that match, or a sequence beat with no "
            "single clip containing the full sequence from one point), return "
            '{"beat_index": int, "placeholder": "chart"|"injury"|"historical"|"blind_hook"|'
            '"named_match"|"sequence_missing"|"manual", "rationale": str} instead of a clip_id. '
            "An empty chart/blind-hook slot reserves space for the full-screen graphic/"
            "Remotion render (pre-rendered or to be rendered); never layer B-roll under "
            "a graphic. Confirm a beat that "
            "already has a `placeholder`: intentional empty slots are preserved. "
            "Each beat also carries a deterministic `visual_intent` label (evidence, illustration, "
            "technical, comparison, graphic, or emotional) describing what the visual is for; it is "
            "explanatory only and must not change which clip you choose. If it is wrong, you may "
            "return a corrected \"visual_intent\" for that beat; corrections are recorded for "
            "debugging and never affect acceptance. "
            "Reply with JSON: "
            '{"section_id": str, "beats": [{"beat_index": int, "clip_ids": [str], "rationale": str}], '
            '"rules_report": [{"rule": str, "applied": bool, "reason": str}]}.'
        ),
        "script": script_text,
        "sections": [
            {**{k: item[k] for k in ("section_id", "section_name", "first_beat_index", "last_beat_index")},
             "beats": beats_of(item, False)}
            for item in sections
        ],
        "target_section": {
            **{k: section[k] for k in ("section_id", "section_name", "first_beat_index", "last_beat_index")},
            "beats": beats_of(section, True),
        },
        "prior_final_choices": {str(k): v for k, v in sorted(final_choices.items())},
        "later_baseline_choices": {
            str(index): row["clip_id"] for index, row in sorted(by_index.items())
            if index > section["last_beat_index"]
        },
        "rules": rules,
        "catalog": [_catalog_entry(candidate) for candidate in candidates],
    }
    size = len(json.dumps(payload, ensure_ascii=False).encode("utf-8"))
    if size > MAX_PAYLOAD_BYTES:
        raise AiReviewError(
            f"payload is {size} bytes; limit is {MAX_PAYLOAD_BYTES}", "catalog_too_large"
        )
    return payload


def gemini_hook(payload: dict, model: Optional[str] = None, timeout: float = TIMEOUT_SEC) -> dict:
    api_key = os.environ.get("GEMINI_API_KEY")
    if not api_key:
        raise AiReviewError("GEMINI_API_KEY is not set", "missing_credentials")
    try:
        from google import genai
        from google.genai import types
    except ImportError as error:
        raise AiReviewError("google-genai is not installed", "missing_credentials") from error
    model = model or os.environ.get("TIMELINE_AI_MODEL") or DEFAULT_MODEL
    try:
        client = genai.Client(
            api_key=api_key, http_options=types.HttpOptions(timeout=int(timeout * 1000))
        )
        response = client.models.generate_content(
            model=model,
            contents=json.dumps(payload, ensure_ascii=False),
            config=types.GenerateContentConfig(
                response_mime_type="application/json", temperature=0.2
            ),
        )
        text = response.text
    except Exception as error:  # map every SDK/transport failure to a safe category
        raise _map_exception(error) from None
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        raise AiReviewError("model did not return valid JSON", "bad_response", retryable=True) from None


def _map_exception(error: Exception) -> AiReviewError:
    code = getattr(error, "code", None)
    name = type(error).__name__.casefold()
    if isinstance(error, TimeoutError) or "timeout" in name:
        return AiReviewError("request timed out", "timeout", retryable=True)
    if code == 429:
        return AiReviewError("rate limited", "rate_limit", retryable=True)
    if isinstance(code, int) and code >= 500:
        return AiReviewError(f"server error {code}", "server", retryable=True)
    if isinstance(code, int):
        return AiReviewError(f"request rejected ({code})", "bad_response", retryable=False)
    return AiReviewError(f"transport error ({type(error).__name__})", "transport", retryable=True)


def call_with_retries(hook: Callable, payload: dict, model: Optional[str], sleep=None) -> tuple[dict, int]:
    sleep = sleep or time.sleep
    last: Optional[AiReviewError] = None
    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            response = hook(payload, model)
            if not isinstance(response, dict):
                raise AiReviewError("model response is not a JSON object", "bad_response", retryable=True)
            return response, attempt
        except AiReviewError as error:
            error.attempts = attempt
            last = error
        except Exception as error:  # a custom hook failing is a transport-level problem
            last = AiReviewError(f"hook failed ({type(error).__name__})", "transport", retryable=True, attempts=attempt)
        if not last.retryable or attempt == MAX_ATTEMPTS:
            raise last
        sleep(RETRY_DELAYS[min(attempt - 1, len(RETRY_DELAYS) - 1)])
    raise last  # pragma: no cover


def validate_proposal(proposal, section, rows, candidates, media_root, prev_choice, next_baseline,
                      shortlists=None) -> dict:
    """Validate a Gemini section proposal under multi-clip rules.

    Each beat proposes 1-3 ordered clip_ids (legacy single clip_id accepted)
    from its shortlist, or a placeholder. Intentional placeholder slots are
    preserved. Total clip duration must fit the beat's available narration
    time with at most MAX_OVERRUN_SEC overrun. No clip repeats within a
    beat or across adjacent beats/boundaries.
    """
    mt = _matcher()

    def fail(reason):
        return {"ok": False, "reason": reason, "choices": {}}

    if not isinstance(proposal, dict) or not isinstance(proposal.get("beats"), list):
        return fail("malformed")
    if proposal.get("section_id") != section["section_id"]:
        return fail("wrong_section")
    expected = {row["beat_index"]: row for row in rows}
    by_id = {candidate["clip_id"]: candidate for candidate in candidates}
    choices: dict[int, Optional[list]] = {}
    placeholders: dict[int, str] = {}
    rationales: dict[int, str] = {}
    visual_intents: dict[int, str] = {}
    ignored_visual_intents: list[dict] = []
    for entry in proposal["beats"]:
        if not isinstance(entry, dict) or isinstance(entry.get("beat_index"), bool) \
                or not isinstance(entry.get("beat_index"), int):
            return fail("malformed")
        index = entry["beat_index"]
        if index in choices:
            return fail("duplicate_beat")
        if index not in expected:
            return fail("extra_beat")
        if "beat_text" in entry and entry["beat_text"] != expected[index]["beat_text"]:
            return fail("beat_text_changed")
        rationale = entry.get("rationale")
        if isinstance(rationale, str) and rationale.strip():
            rationales[index] = rationale.strip()
        if "visual_intent" in entry and entry["visual_intent"] is not None:
            if entry["visual_intent"] in mt.VISUAL_INTENTS:
                visual_intents[index] = entry["visual_intent"]
            else:
                ignored_visual_intents.append(
                    {"beat_index": index, "visual_intent": entry["visual_intent"]}
                )
        if entry.get("placeholder") is not None:
            if entry["placeholder"] not in mt.PLACEHOLDER_KINDS:
                return fail("bad_placeholder")
            placeholders[index] = entry["placeholder"]
            choices[index] = None
            continue
        clip_ids = entry.get("clip_ids")
        if clip_ids is None and isinstance(entry.get("clip_id"), str):
            clip_ids = [entry["clip_id"]]
        if not isinstance(clip_ids, list) or not 1 <= len(clip_ids) <= mt.MAX_CLIPS_PER_BEAT \
                or not all(isinstance(clip_id, str) for clip_id in clip_ids):
            return fail("malformed")
        if len(set(clip_ids)) != len(clip_ids):
            return fail("duplicate_clip_in_beat")
        if expected[index].get("placeholder"):
            return fail("placeholder_not_preserved")
        if shortlists is not None and any(
            clip_id not in shortlists[index] for clip_id in clip_ids
        ):
            return fail("not_shortlisted")
        choices[index] = list(clip_ids)
    if set(choices) != set(expected):
        return fail("missing_beat")
    media = mt._resolve_media_under_root
    for index in sorted(choices):
        if choices[index] is None:
            continue
        total = 0.0
        for clip_id in choices[index]:
            candidate = by_id.get(clip_id)
            if candidate is None:
                return fail("unknown_clip")
            try:
                path = media(candidate["resolved_path"], Path(media_root))
            except (OSError, ValueError):
                return fail("unsafe_path")
            if not path.is_file():
                return fail("missing_media")
            total += float(candidate.get("duration_sec") or 3.0)
        row = expected[index]
        available = row.get("available_duration_sec") or row.get("target_duration_sec") \
            or mt._target_duration_sec(row["beat_text"])
        deterministic_total = sum(
            float(clip.get("duration_sec") or 0) for clip in row.get("clips") or []
        ) or float(row.get("duration_sec") or 0)
        if total - available > mt.MAX_OVERRUN_SEC + 1e-9 \
                and deterministic_total - available <= mt.MAX_OVERRUN_SEC + 1e-9:
            # Reject only when a within-limit option demonstrably existed
            # (the deterministic choice); otherwise every clip is too long
            # for this beat and the AI pick is no worse.
            return fail("overrun_too_large")
    ordered = [
        clip_id for index in sorted(choices) if choices[index]
        for clip_id in choices[index]
    ]
    # Adjacent exact repeat across beat boundaries within the section.
    beat_lists = [choices[index] for index in sorted(choices)]
    for first, second in zip(beat_lists, beat_lists[1:]):
        if first and second and first[-1] == second[0]:
            return fail("adjacent_repeat")
    if prev_choice is not None and ordered and ordered[0] == prev_choice:
        return fail("boundary_repeat")
    if next_baseline is not None and ordered and ordered[-1] == next_baseline:
        return fail("boundary_repeat")
    return {"ok": True, "reason": "", "choices": choices, "placeholders": placeholders,
            "rationales": rationales, "visual_intents": visual_intents,
            "ignored_visual_intents": ignored_visual_intents}


def _choice_summary(rows):
    return [
        {"beat_index": row["beat_index"], "clip_id": row["clip_id"],
         "clip_ids": [clip["clip_id"] for clip in row.get("clips") or []]
         or ([row["clip_id"]] if row["clip_id"] else []),
         "score": row["match_score"],
         "placeholder": row.get("placeholder"), "visual_intent": row.get("visual_intent")}
        for row in rows
    ]


def _top_status(statuses: list[str]) -> str:
    applied = statuses.count("ai_applied")
    if statuses and applied == len(statuses):
        return "applied"
    if applied:
        return "partial"
    if statuses and all(status == "skipped" for status in statuses):
        return "skipped"
    return "failed"


def _section_shortlists(rows, section_rows, candidates, by_id):
    mt = _matcher()
    if not section_rows or len(section_rows) > MAX_CATALOG_CLIPS:
        raise AiReviewError("too many beats for a bounded section shortlist", "catalog_too_large")
    limit = min(TOP_CANDIDATES_PER_BEAT, MAX_CATALOG_CLIPS // len(section_rows))
    shortlists = {}
    for row in section_rows:
        index = row["beat_index"]
        history = [
            by_id[clip_id] for prior in rows if prior["beat_index"] < index
            for clip_id in ([clip["clip_id"] for clip in prior.get("clips") or []]
                            or ([prior["clip_id"]] if prior["clip_id"] else []))
            if clip_id in by_id
        ]
        ranked = mt._rank_resolve_candidates(
            row["beat_text"], candidates, history, is_hook=index == 1, allow_previous=True,
            subject=row.get("intended_subject"),
        )
        ids = [item["candidate"]["clip_id"] for item in ranked[:limit]]
        current_ids = [clip["clip_id"] for clip in row.get("clips") or []] \
            or ([row["clip_id"]] if row["clip_id"] else [])
        for current in reversed(current_ids):
            if current in by_id and current not in ids:
                ids = [current, *ids[:limit - 1]]
        shortlists[index] = ids
    selected = {clip_id for ids in shortlists.values() for clip_id in ids}
    return shortlists, [candidate for candidate in candidates if candidate["clip_id"] in selected]


def review_plan(plan, script_text, candidates, media_root, hook, rules_root, model=None, sleep=None) -> dict:
    mt = _matcher()
    model = model or os.environ.get("TIMELINE_AI_MODEL") or DEFAULT_MODEL
    sections = mt.build_section_map(script_text)
    rows = plan["beats"]
    rules, rules_status = load_rules(Path(rules_root))
    by_id = {candidate["clip_id"]: candidate for candidate in candidates}
    audit = {
        "status": "failed",
        "model": model,
        "rules_file": rules_status,
        "source_script_sha256": hashlib.sha256(script_text.encode("utf-8")).hexdigest(),
        "sections": [],
    }
    plan["ai_review"] = audit
    rules_unreadable = rules_status.startswith("read_error")

    for section in sections:
        first, last = section["first_beat_index"], section["last_beat_index"]
        section_rows = [row for row in rows if first <= row["beat_index"] <= last]
        record = {
            **section,
            "status": "deterministic",
            "attempts": 0,
            "error_category": None,
            "fallback_reason": None,
            "deterministic_choices": _choice_summary(section_rows),
            "ai_choices": [],
            "score_delta": {},
            "visual_intent_corrections": [],
            "rules_report": [],
        }
        audit["sections"].append(record)
        if rules_unreadable:
            record.update(status="skipped", fallback_reason="rules_read_error")
            continue
        final_choices = {row["beat_index"]: row["clip_id"] for row in rows if row["beat_index"] < first}
        try:
            shortlists, shortlisted_candidates = _section_shortlists(rows, section_rows, candidates, by_id)
            payload = build_section_payload(
                script_text, section, sections, rows, shortlisted_candidates, rules, final_choices, shortlists
            )
            response, attempts = call_with_retries(hook, payload, model, sleep=sleep)
        except AiReviewError as error:
            skipped = error.category == "catalog_too_large"
            record.update(
                status="skipped" if skipped else "failed",
                attempts=error.attempts,
                error_category=error.category,
                fallback_reason=str(error),
            )
            continue
        record["attempts"] = attempts
        def _beat_clip_ids(row):
            return [clip["clip_id"] for clip in row.get("clips") or []] \
                or ([row["clip_id"]] if row["clip_id"] else [])
        prev_row = next((row for row in rows if row["beat_index"] == first - 1), None)
        next_row = next((row for row in rows if row["beat_index"] == last + 1), None)
        prev_choice = _beat_clip_ids(prev_row)[-1] if prev_row and _beat_clip_ids(prev_row) else None
        next_baseline = _beat_clip_ids(next_row)[0] if next_row and _beat_clip_ids(next_row) else None
        verdict = validate_proposal(
            response, section, section_rows, shortlisted_candidates, media_root, prev_choice, next_baseline,
            shortlists
        )
        if not verdict["ok"]:
            record.update(status="ai_rejected", fallback_reason=verdict["reason"])
            continue
        history = [
            by_id[clip_id] for row in rows if row["beat_index"] < first
            for clip_id in _beat_clip_ids(row) if clip_id in by_id
        ]
        new_rows = []
        rejected = None
        for row in section_rows:
            choice = verdict["choices"][row["beat_index"]]
            if choice is None:
                kind = verdict.get("placeholders", {}).get(row["beat_index"], "manual")
                reason = (
                    verdict.get("rationales", {}).get(row["beat_index"])
                    or row.get("placeholder_reason")
                    or f"AI review left this beat empty ({kind})"
                )
                empty = mt._empty_plan_row(
                    row["beat_index"], row["beat_text"], reason,
                    placeholder=kind, subject=row.get("intended_subject"),
                    visual_intent=verdict.get("visual_intents", {}).get(
                        row["beat_index"], row.get("visual_intent")
                    ),
                    role=row.get("section_role") or "analysis",
                )
                empty["placeholder_group"] = row.get("placeholder_group")
                new_rows.append(empty)
                continue
            items = []
            for clip_id in choice:
                item = mt.score_clip_for_beat(
                    row["beat_text"], clip_id, candidates, history,
                    is_hook=row["beat_index"] == 1, subject=row.get("intended_subject"),
                )
                if item is None:
                    rejected = "adjacent_repeat"
                    break
                items.append(item)
                history.append(item["candidate"])
            if rejected:
                break
            total = sum(float(item["candidate"].get("duration_sec") or 0) for item in items)
            available = row.get("available_duration_sec") or row.get("target_duration_sec")
            combination = {
                "items": items, "total_duration_sec": total,
                "gap_sec": max(0.0, (available or total) - total),
                "overrun_sec": max(0.0, total - (available or total)),
                "score": sum(item["score"] for item in items) / len(items),
            }
            new_rows.append(mt._row_from_choice(
                row["beat_index"], row["beat_text"], combination,
                subject=row.get("intended_subject"),
                visual_intent=verdict.get("visual_intents", {}).get(
                    row["beat_index"], row.get("visual_intent")
                ),
                role=row.get("section_role") or "analysis",
                available_sec=available,
            ))
        if rejected:
            record.update(status="ai_rejected", fallback_reason=rejected)
            continue
        rationales = {
            entry["beat_index"]: entry.get("rationale") for entry in response["beats"]
        }
        deltas = {
            str(old["beat_index"]): round(new["match_score"] - old["match_score"], 3)
            for old, new in zip(section_rows, new_rows)
        }
        for old, new in zip(section_rows, new_rows):
            rows[rows.index(old)] = new
        mt.apply_planned_timing(rows)
        corrections = [
            {"beat_index": old["beat_index"], "from": old.get("visual_intent"),
             "to": new.get("visual_intent")}
            for old, new in zip(section_rows, new_rows)
            if new.get("visual_intent") != old.get("visual_intent")
        ]
        corrections.extend(
            {**ignored, "ignored": True}
            for ignored in verdict.get("ignored_visual_intents", [])
        )
        record.update(
            status="ai_applied",
            visual_intent_corrections=corrections,
            ai_choices=[
                {**summary, "rationale": rationales.get(summary["beat_index"])}
                for summary in _choice_summary(new_rows)
            ],
            score_delta=deltas,
            rules_report=response.get("rules_report") if isinstance(response.get("rules_report"), list) else [],
        )
    audit["status"] = _top_status([item["status"] for item in audit["sections"]])
    return audit
