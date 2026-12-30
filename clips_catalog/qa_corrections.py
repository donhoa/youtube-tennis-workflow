#!/usr/bin/env python3
"""Record manual QA replacements in a timeline plan, with reasons.

Usage:
    python -m clips_catalog.qa_corrections add --plan timeline_plan.json \
        --beat 12 --category wrong_tone [--replacement-clip-id TEN-000123] \
        [--replacement-path /path/to/clip.mp4] [--note "too celebratory"]
    python -m clips_catalog.qa_corrections list --plan timeline_plan.json [--json]
    python -m clips_catalog.qa_corrections summary --plan timeline_plan.json [--json]

Corrections are appended to the plan's top-level ``qa_corrections`` list
(created when absent, so older plans work). Each entry snapshots what was
replaced (clip/placeholder, intended subject, visual intent) and, when the
plan's ``ai_review`` block shows the replaced clip was Gemini's choice, that
fact plus its deterministic score delta — so a production run reveals
whether Gemini's lower-ranked picks survive human QA. This tool only logs;
it never changes beat rows or selection.
"""

import argparse
import json
import os
import sys
import tempfile
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

# Fixed failure vocabulary: why a clip/placeholder was replaced in QA.
QA_CATEGORIES = (
    "wrong_player",
    "wrong_match_or_era",
    "wrong_action",
    "wrong_tone",
    "poor_quality",
    "doesnt_communicate",
    "repetitive",
    "missing_footage",
    "incorrect_placeholder",
)


def load_plan(plan_path: Path) -> dict:
    try:
        plan = json.loads(Path(plan_path).expanduser().read_text(encoding="utf-8"))
    except FileNotFoundError as error:
        raise ValueError(f"Plan file does not exist: {plan_path}") from error
    except (OSError, json.JSONDecodeError) as error:
        raise ValueError(f"Could not read plan {plan_path}: {error}") from error
    if not isinstance(plan, dict) or not isinstance(plan.get("beats"), list):
        raise ValueError(f"{plan_path} must be a JSON object with a 'beats' list.")
    return plan


def _ai_choice_info(plan: dict, row: dict) -> tuple[bool, Optional[float]]:
    """Was the row's clip Gemini's choice, and its deterministic score delta?

    Reachable only when the plan carries an applied ``ai_review`` section
    covering the beat whose recorded AI choice matches the row's current
    clip/placeholder. Otherwise (deterministic plan, AI fallback/rejection,
    or the row was already hand-edited) returns (False, None).
    """
    audit = plan.get("ai_review")
    if not isinstance(audit, dict):
        return False, None
    for section in audit.get("sections") or []:
        if not isinstance(section, dict) or section.get("status") != "ai_applied":
            continue
        for choice in section.get("ai_choices") or []:
            if not isinstance(choice, dict) or choice.get("beat_index") != row.get("beat_index"):
                continue
            if choice.get("clip_id") != row.get("clip_id"):
                return False, None
            if choice.get("placeholder") != row.get("placeholder"):
                return False, None
            delta = (section.get("score_delta") or {}).get(str(row["beat_index"]))
            if isinstance(delta, bool) or not isinstance(delta, (int, float)):
                delta = None
            return True, delta
    return False, None


def build_correction(plan: dict, beat_index: int, category: str,
                     replacement_clip_id: Optional[str] = None,
                     replacement_path: Optional[str] = None,
                     note: Optional[str] = None,
                     timestamp: Optional[str] = None) -> dict:
    """One validated correction entry for a plan beat (does not mutate plan)."""
    if category not in QA_CATEGORIES:
        raise ValueError(
            f"Invalid QA category {category!r}; expected one of: "
            + ", ".join(QA_CATEGORIES)
        )
    if isinstance(beat_index, bool) or not isinstance(beat_index, int):
        raise ValueError(f"Invalid beat index {beat_index!r}.")
    for label, value in (
        ("replacement_clip_id", replacement_clip_id),
        ("replacement_path", replacement_path),
        ("note", note),
    ):
        if value is not None and (not isinstance(value, str) or not value.strip()):
            raise ValueError(f"Invalid {label}: {value!r}.")
    row = next(
        (beat for beat in plan["beats"]
         if isinstance(beat, dict) and beat.get("beat_index") == beat_index),
        None,
    )
    if row is None:
        raise ValueError(f"Plan has no beat with beat_index {beat_index}.")
    was_ai_choice, ai_score_delta = _ai_choice_info(plan, row)
    return {
        "beat_index": beat_index,
        "beat_text": row.get("beat_text"),
        "original_clip_id": row.get("clip_id"),
        "original_placeholder": row.get("placeholder"),
        "intended_subject": row.get("intended_subject"),
        "visual_intent": row.get("visual_intent"),
        "category": category,
        "replacement_clip_id": replacement_clip_id,
        "replacement_path": replacement_path,
        "note": note,
        "was_ai_choice": was_ai_choice,
        "ai_score_delta": ai_score_delta,
        "timestamp": timestamp or datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }


def append_correction(plan_path: Path, beat_index: int, category: str,
                      replacement_clip_id: Optional[str] = None,
                      replacement_path: Optional[str] = None,
                      note: Optional[str] = None,
                      timestamp: Optional[str] = None) -> dict:
    """Append one correction to the plan file (atomic rewrite); returns it."""
    plan_path = Path(plan_path).expanduser()
    plan = load_plan(plan_path)
    corrections = plan.get("qa_corrections", [])
    if not isinstance(corrections, list):
        raise ValueError(f"{plan_path} has a non-list 'qa_corrections' value.")
    entry = build_correction(
        plan, beat_index, category,
        replacement_clip_id=replacement_clip_id,
        replacement_path=replacement_path, note=note, timestamp=timestamp,
    )
    plan["qa_corrections"] = [*corrections, entry]
    _write_plan(plan_path, plan)
    return entry


def _write_plan(plan_path: Path, plan: dict) -> None:
    text = json.dumps(plan, ensure_ascii=False, indent=2) + "\n"
    handle, temp_name = tempfile.mkstemp(
        dir=str(plan_path.parent), prefix=plan_path.name + ".", suffix=".tmp",
    )
    try:
        with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as output:
            output.write(text)
        os.replace(temp_name, plan_path)
    except BaseException:
        try:
            os.unlink(temp_name)
        except OSError:
            pass
        raise


def list_corrections(plan: dict) -> list:
    corrections = plan.get("qa_corrections", [])
    if not isinstance(corrections, list):
        raise ValueError("Plan has a non-list 'qa_corrections' value.")
    return corrections


def summarize_corrections(plan: dict) -> dict:
    corrections = [c for c in list_corrections(plan) if isinstance(c, dict)]
    counts = Counter(c.get("category") for c in corrections)
    ai_corrections = [c for c in corrections if c.get("was_ai_choice")]
    return {
        "total": len(corrections),
        "by_category": {category: counts.get(category, 0) for category in QA_CATEGORIES},
        "ai_choice_corrections": len(ai_corrections),
        "ai_lower_ranked_corrections": sum(
            1 for c in ai_corrections
            if isinstance(c.get("ai_score_delta"), (int, float))
            and not isinstance(c.get("ai_score_delta"), bool)
            and c["ai_score_delta"] < 0
        ),
    }


def format_summary(summary: dict) -> str:
    lines = [f"QA corrections: {summary['total']} total"]
    for category, count in summary["by_category"].items():
        if count:
            lines.append(f"  {category:<24} {count}")
    lines.append(f"  replaced AI choices: {summary['ai_choice_corrections']}")
    lines.append(
        f"  of those, lower-ranked than deterministic: "
        f"{summary['ai_lower_ranked_corrections']}"
    )
    return "\n".join(lines)


def format_list(corrections: list) -> str:
    if not corrections:
        return "No QA corrections recorded."
    lines = []
    for entry in corrections:
        if not isinstance(entry, dict):
            continue
        replacement = entry.get("replacement_clip_id") or entry.get("replacement_path") or "-"
        lines.append(
            f"beat {entry.get('beat_index')}: {entry.get('category')} "
            f"({entry.get('original_clip_id') or entry.get('original_placeholder') or 'empty'}"
            f" -> {replacement})"
            + (f" — {entry['note']}" if entry.get("note") else "")
        )
    return "\n".join(lines)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Log manual QA corrections in a timeline plan.")
    subparsers = parser.add_subparsers(dest="command", required=True)
    add = subparsers.add_parser("add", help="Append one correction to a plan.")
    add.add_argument("--plan", required=True, help="Timeline plan JSON.")
    add.add_argument("--beat", required=True, type=int, help="Beat index being corrected.")
    add.add_argument("--category", required=True, choices=QA_CATEGORIES,
                     help="Why the clip/placeholder was replaced.")
    add.add_argument("--replacement-clip-id", help="Clip ID Don replaced it with.")
    add.add_argument("--replacement-path", help="Path of the replacement footage/graphic.")
    add.add_argument("--note", help="Free-text detail.")
    for name, help_text in (
        ("list", "List recorded corrections."),
        ("summary", "Count corrections by category."),
    ):
        sub = subparsers.add_parser(name, help=help_text)
        sub.add_argument("--plan", required=True, help="Timeline plan JSON.")
        sub.add_argument("--json", action="store_true", help="Emit JSON instead of text.")
    args = parser.parse_args(argv)
    try:
        if args.command == "add":
            entry = append_correction(
                Path(args.plan), args.beat, args.category,
                replacement_clip_id=args.replacement_clip_id,
                replacement_path=args.replacement_path, note=args.note,
            )
            print(
                f"Recorded QA correction for beat {entry['beat_index']} "
                f"({entry['category']}) in {args.plan}."
            )
        elif args.command == "list":
            corrections = list_corrections(load_plan(Path(args.plan)))
            print(json.dumps(corrections, indent=2) if args.json else format_list(corrections))
        else:
            summary = summarize_corrections(load_plan(Path(args.plan)))
            print(json.dumps(summary, indent=2) if args.json else format_summary(summary))
    except (OSError, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
