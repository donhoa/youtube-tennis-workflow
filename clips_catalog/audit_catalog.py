#!/usr/bin/env python3
"""Report catalog metadata coverage for clip selection.

Usage:
    python -m clips_catalog.audit_catalog --catalog clips_catalog/catalog.json
    python clips_catalog/audit_catalog.py --catalog catalog.json --json

Reads the catalog JSON only; media files do not need to exist. Coverage is
reported for the fields deterministic scoring depends on: structured
players, duration, tournament, and the style categories (moment type, shot
type, tone) inferred or structured per clip_style. Discarded clips are
excluded, matching the matchers.
"""

import argparse
import json
import sys
from pathlib import Path

if __package__:
    from . import clip_style
    from .match_timeline import _metadata, _record_text_values, _record_value, _valid_duration
else:
    import clip_style
    from match_timeline import _metadata, _record_text_values, _record_value, _valid_duration


def _record_style(record: dict) -> dict:
    description = _record_value(record, "description", "")
    text = " ".join([
        description if isinstance(description, str) else "",
        *_record_text_values(record, "keywords"),
        *_record_text_values(record, "tags"),
        *_record_text_values(record, "actions"),
        *_record_text_values(record, "framing"),
        str(record.get("relative_path") or record.get("file_path") or ""),
    ])
    return clip_style.infer_style(
        text,
        moment=_record_text_values(record, "moment_type") + _record_text_values(record, "moment_types"),
        shot=(_record_text_values(record, "shot_type") + _record_text_values(record, "shot_types")
              + _record_text_values(record, "framing")),
        tone=(_record_text_values(record, "tone") + _record_text_values(record, "tones")
              + _record_text_values(record, "mood")),
        actions=_record_text_values(record, "actions"),
    )


def audit_records(records: list) -> dict:
    """Coverage counts/percentages over non-discarded catalog records."""
    clips = [r for r in records if isinstance(r, dict) and r.get("discarded") is not True]
    total = len(clips)
    present = {
        "players": 0, "duration_sec": 0, "tournament": 0,
        "moment_type": 0, "shot_type": 0, "tone": 0,
    }
    for record in clips:
        players = _record_text_values(record, "players") or _record_text_values(record, "player")
        if players:
            present["players"] += 1
        if _valid_duration(_record_value(record, "duration_sec")) is not None:
            present["duration_sec"] += 1
        tournament = _record_value(record, "tournament") or _record_value(record, "grand_slam")
        if isinstance(tournament, str) and tournament.strip():
            present["tournament"] += 1
        style = _record_style(record)
        if style["moment_types"]:
            present["moment_type"] += 1
        if style["shot_types"]:
            present["shot_type"] += 1
        if style["tones"]:
            present["tone"] += 1
    fields = {}
    for name, count in present.items():
        fields[name] = {
            "present": count,
            "missing": total - count,
            "missing_pct": round(100 * (total - count) / total, 1) if total else 0.0,
        }
    return {"total_clips": total, "fields": fields}


def format_report(audit: dict) -> str:
    lines = [f"Catalog audit: {audit['total_clips']} clip(s) (discarded excluded)"]
    for name, stats in audit["fields"].items():
        lines.append(
            f"  {name:<14} present {stats['present']:>5}  "
            f"missing {stats['missing']:>5} ({stats['missing_pct']:.1f}%)"
        )
    return "\n".join(lines)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Report clip catalog metadata coverage.")
    parser.add_argument("--catalog", required=True, help="Clip catalog JSON.")
    parser.add_argument("--json", action="store_true", help="Emit JSON instead of text.")
    args = parser.parse_args(argv)
    try:
        catalog = json.loads(Path(args.catalog).expanduser().read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        print(f"Could not read catalog {args.catalog}: {error}", file=sys.stderr)
        return 2
    if not isinstance(catalog, dict) or not isinstance(catalog.get("clips"), list):
        print(f"{args.catalog} must be a JSON object with a 'clips' list.", file=sys.stderr)
        return 2
    audit = audit_records(catalog["clips"])
    print(json.dumps(audit, indent=2) if args.json else format_report(audit))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
