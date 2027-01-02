#!/usr/bin/env python3
"""Offline evaluation harness for deterministic clip selection (no AI).

Usage:
    python -m clips_catalog.eval_clip_selection
    python clips_catalog/eval_clip_selection.py --golden path.json --json

Runs the deterministic Resolve-plan matcher over a golden set of labeled
beats (default: eval_golden.json next to this file) and reports top-1
subject accuracy, AI-shortlist (top-20) subject coverage, placeholder
detection precision/recall, trophy moment-type alternation compliance,
tone accuracy, and visual-intent accuracy. Golden format: {"catalog": [catalog records...],
"sections": [{"name": ..., "beats": [{"text": ..., "expected_subject":
slug-or-null, "expected_placeholder": kind-or-null, "expected_moment_type":
optional, "expected_tone": optional, "expected_visual_intent": optional}]}]}. To label a real held-out video or
Don's QA swaps, add sections in that shape with the catalog records for the
clips that were available; keep beat text to short excerpts.
"""

import argparse
import json
import sys
import tempfile
from pathlib import Path

if __package__:
    from . import match_timeline as mt
else:
    import match_timeline as mt

DEFAULT_GOLDEN = Path(__file__).with_name("eval_golden.json")
SHORTLIST_SIZE = 20  # ai_section_review.TOP_CANDIDATES_PER_BEAT


def _ratio(numerator: int, denominator: int):
    return round(numerator / denominator, 3) if denominator else None


def evaluate(golden: dict) -> dict:
    sections = golden["sections"]
    labeled = [beat for section in sections for beat in section["beats"]]
    script_text = "\n\n".join(
        f"# {section['name']}\n" + " ".join(beat["text"] for beat in section["beats"])
        for section in sections
    )
    with tempfile.TemporaryDirectory() as temp_dir:
        root = Path(temp_dir)
        media_root = root / "media"
        media_root.mkdir()
        records = []
        for record in golden["catalog"]:
            filename = f"{record['clip_id']}.mp4"
            (media_root / filename).touch()
            records.append({**record, "relative_path": filename})
        catalog_path = root / "catalog.json"
        catalog_path.write_text(json.dumps({"clips": records}), encoding="utf-8")
        candidates, missing = mt.load_resolve_candidates(catalog_path, media_root, "all")
        plan = mt.build_resolve_plan(
            script_text, candidates, missing, root / "script.md", media_root, "all",
        )
    rows = plan["beats"]
    if len(rows) != len(labeled):
        raise ValueError(
            f"Golden set has {len(labeled)} labeled beats but the matcher produced "
            f"{len(rows)} rows; beat grouping/splitting changed alignment."
        )
    by_id = {candidate["clip_id"]: candidate for candidate in candidates}

    subject_total = subject_correct = 0
    shortlist_total = shortlist_covered = 0
    placeholder_tp = placeholder_fp = placeholder_fn = 0
    tone_total = tone_correct = 0
    intent_total = intent_correct = 0
    moment_total = moment_correct = 0
    trophy_moment_sequence = []
    history = []
    details = []
    for label, row in zip(labeled, rows):
        expected_placeholder = label.get("expected_placeholder")
        actual_placeholder = row.get("placeholder")
        if expected_placeholder and actual_placeholder == expected_placeholder:
            placeholder_tp += 1
        elif actual_placeholder and not expected_placeholder:
            placeholder_fp += 1
        elif expected_placeholder:
            placeholder_fn += 1
        chosen_clips = [
            by_id[clip["clip_id"]] for clip in row.get("clips") or []
            if clip["clip_id"] in by_id
        ] or ([by_id[row["clip_id"]]] if row["clip_id"] in by_id else [])
        chosen = chosen_clips[0] if chosen_clips else None
        expected_subject = label.get("expected_subject")
        if expected_subject and not expected_placeholder:
            subject_total += 1
            if any(expected_subject in clip["players"] for clip in chosen_clips):
                subject_correct += 1
            ranked = mt._rank_resolve_candidates(
                row["beat_text"], candidates, history,
                is_hook=row["beat_index"] == 1, allow_previous=True,
                subject=row.get("intended_subject"),
            )
            shortlist_total += 1
            if any(
                expected_subject in item["candidate"]["players"]
                for item in ranked[:SHORTLIST_SIZE]
            ):
                shortlist_covered += 1
        if label.get("expected_visual_intent"):
            intent_total += 1
            if row.get("visual_intent") == label["expected_visual_intent"]:
                intent_correct += 1
        if label.get("expected_tone") and chosen_clips:
            tone_total += 1
            if any(label["expected_tone"] in clip.get("tones", set())
                   for clip in chosen_clips):
                tone_correct += 1
        if label.get("expected_moment_type"):
            moment_total += 1
            chosen_moments = set().union(
                *(clip.get("moment_types", set()) for clip in chosen_clips)
            ) if chosen_clips else set()
            if label["expected_moment_type"] in chosen_moments:
                moment_correct += 1
            trophy_moment_sequence.append(chosen_moments)
        details.append({
            "beat_index": row["beat_index"],
            "text": row["beat_text"],
            "expected_subject": expected_subject,
            "intended_subject": row.get("intended_subject"),
            "chosen_clip_id": row["clip_id"],
            "expected_placeholder": expected_placeholder,
            "actual_placeholder": actual_placeholder,
            "expected_visual_intent": label.get("expected_visual_intent"),
            "actual_visual_intent": row.get("visual_intent"),
        })
        history.extend(chosen_clips)
    alternation_pairs = alternation_ok = 0
    for first, second in zip(trophy_moment_sequence, trophy_moment_sequence[1:]):
        if first and second:
            alternation_pairs += 1
            if first != second:
                alternation_ok += 1
    return {
        "beats": len(labeled),
        "top1_subject_accuracy": _ratio(subject_correct, subject_total),
        "shortlist_subject_coverage": _ratio(shortlist_covered, shortlist_total),
        "placeholder_precision": _ratio(placeholder_tp, placeholder_tp + placeholder_fp),
        "placeholder_recall": _ratio(placeholder_tp, placeholder_tp + placeholder_fn),
        "moment_type_accuracy": _ratio(moment_correct, moment_total),
        "moment_alternation_compliance": _ratio(alternation_ok, alternation_pairs),
        "tone_accuracy": _ratio(tone_correct, tone_total),
        "visual_intent_accuracy": _ratio(intent_correct, intent_total),
        "details": details,
    }


def format_report(metrics: dict) -> str:
    lines = [f"Clip selection eval: {metrics['beats']} labeled beat(s), deterministic only"]
    for key in (
        "top1_subject_accuracy", "shortlist_subject_coverage",
        "placeholder_precision", "placeholder_recall",
        "moment_type_accuracy", "moment_alternation_compliance", "tone_accuracy",
        "visual_intent_accuracy",
    ):
        value = metrics[key]
        lines.append(f"  {key:<34} {'n/a' if value is None else f'{value:.3f}'}")
    return "\n".join(lines)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Evaluate deterministic clip selection.")
    parser.add_argument("--golden", default=str(DEFAULT_GOLDEN), help="Golden set JSON.")
    parser.add_argument("--json", action="store_true", help="Emit JSON instead of text.")
    args = parser.parse_args(argv)
    try:
        golden = json.loads(Path(args.golden).expanduser().read_text(encoding="utf-8"))
        metrics = evaluate(golden)
    except (OSError, json.JSONDecodeError, KeyError, ValueError) as error:
        print(f"Eval failed: {error}", file=sys.stderr)
        return 2
    print(json.dumps(metrics, indent=2) if args.json else format_report(metrics))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
