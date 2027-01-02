#!/usr/bin/env python3
"""Match scripted tennis beats to local clips and produce QA plans or FCPXML."""

import argparse
import itertools
import importlib
import json
import math
import os
import hashlib
import re
import subprocess
import sys
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Callable, Optional

if __package__:
    from . import ai_section_review, clip_intent, clip_style, player_names
else:
    import ai_section_review
    import clip_intent
    import clip_style
    import player_names


DEFAULT_CATALOG = "clips_catalog/catalog.json"
DEFAULT_MEDIA_ROOT = "/Users/donhoang/02_Cataloged"
DEFAULT_LUA_OUT = (
    "~/Library/Application Support/Blackmagic Design/DaVinci Resolve/"
    "Fusion/Scripts/Utility/build_tennis_timeline.lua"
)
SAMPLE_CLIP_IDS = (
    "TEN-000014",
    "TEN-000011",
    "TEN-000003",
    "TEN-000013",
    "TEN-000016",
    "TEN-000018",
)
RESOLVE_PLAN_FIELDS = (
    "beat_index",
    "beat_text",
    "clip_id",
    "resolved_path",
    "player",
    "stroke",
    "tournament",
    "surface",
    "duration_sec",
    "target_duration_sec",
    "match_score",
    "penalties_applied",
    "exists_on_disk",
    "description",
    "placeholder",
    "placeholder_reason",
    "intended_subject",
    "visual_intent",
    "clips",
    "section_role",
    "available_duration_sec",
    "planned_start_sec",
    "planned_duration_sec",
    "gap_sec",
    "overrun_sec",
    "placeholder_group",
)
# Intentional empty slots (see clip_selection_rules.md). A placeholder row has
# clip_id/resolved_path null until Don fills it manually in the QA plan.
PLACEHOLDER_KINDS = (
    "chart", "injury", "historical", "blind_hook", "named_match",
    "sequence_missing", "manual",
)
# Rationale flag vocabulary (not placeholder kinds): a beat whose pronoun
# antecedent is genuinely ambiguous still gets footage of the section
# subject; Gemini flags it in the rationale instead of leaving a gap.
RATIONALE_FLAGS = ("ambiguous_pronoun",)
# Non-B-roll assets (branding/audio) are never selection candidates, even
# if they leak into the catalog or a candidate list.
_NON_BROLL = re.compile(
    r"(?:^|[-_/ ])(?:logo|watermark|static[-_ ]card|title[-_ ]card|"
    r"end[-_ ]card|audio[-_ ]stem|stem|sfx|sound[-_ ]effect)(?:$|[-_/ .])",
    re.IGNORECASE,
)


def is_non_broll(*texts) -> bool:
    """True when filename/tag text marks a logo/watermark/card/audio asset."""
    haystack = " ".join(str(text) for text in texts if text)
    return bool(_NON_BROLL.search(haystack.replace("\\", "/")))


def candidate_full_point_sequence(candidate: dict) -> bool:
    """Optional catalog flag: clip contains a full sequence from one point.

    Read from a structured ``full_point_sequence`` field or a
    ``full-point-sequence`` keyword/tag. Absence means unknown, not
    ineligible: the current catalog carries no sequence tagging.
    """
    if candidate.get("full_point_sequence") is True:
        return True
    tags = {str(tag).casefold().replace("_", "-") for tag in candidate.get("tags", ())}
    return "full-point-sequence" in tags
# Debugging/explanatory only (see clip_intent.classify_visual_intent): what a
# beat's visual is for. Never feeds scoring, shortlists, or AI acceptance.
VISUAL_INTENTS = clip_intent.VISUAL_INTENTS
NEW_PLAN_FIELDS = ("placeholder", "placeholder_reason", "intended_subject", "visual_intent")
MULTI_CLIP_FIELDS = (
    "clips", "section_role", "available_duration_sec", "planned_start_sec",
    "planned_duration_sec", "gap_sec", "overrun_sec", "placeholder_group",
)
# Multi-clip beat matching (Copilot design, catalog-validated): catalog clips
# are pre-cut segments with natural lengths and are never trimmed; a beat
# uses the best combination of 1-3 clips whose total duration fits the
# narration estimate, with at most ~1s overrun carried into the next beat.
NARRATION_WPM = 162
MAX_CLIPS_PER_BEAT = 3
MAX_OVERRUN_SEC = 1.0
GAP_WARN_SEC = 1.5
COMBINATION_SHORTLIST = 20
# Soft pacing preference by section role (seconds per shot). Hard windows
# fail against the real catalog, so this only nudges combination scoring.
PACING_RANGES = {"hook": (1.5, 2.0), "analysis": (3.0, 4.0), "final": (2.0, 3.0)}


def section_role(index: int, count: int) -> str:
    """First section hooks, last closes, middle analyzes; one section hooks."""
    if count <= 1 or index == 0:
        return "hook"
    if index == count - 1:
        return "final"
    return "analysis"
# Plans written before `description`/placeholder fields existed remain valid
# input for --from-plan; these legacy shapes exclude the newer fields.
LEGACY_RESOLVE_PLAN_FIELDS = tuple(
    f for f in RESOLVE_PLAN_FIELDS
    if f not in {"description", "target_duration_sec", *NEW_PLAN_FIELDS, *MULTI_CLIP_FIELDS}
)
PRE_DURATION_PLAN_FIELDS = tuple(
    f for f in RESOLVE_PLAN_FIELDS
    if f != "target_duration_sec" and f not in NEW_PLAN_FIELDS and f not in MULTI_CLIP_FIELDS
)
PRE_DESCRIPTION_PLAN_FIELDS = tuple(
    f for f in RESOLVE_PLAN_FIELDS
    if f != "description" and f not in NEW_PLAN_FIELDS and f not in MULTI_CLIP_FIELDS
)
# One-clip plans written before multi-clip matching (all then-current fields).
PRE_MULTI_CLIP_FIELDS = tuple(f for f in RESOLVE_PLAN_FIELDS if f not in MULTI_CLIP_FIELDS)
SLAM_TERMS = {
    "slam-australian-open": ("australian open", "australia open"),
    "slam-french-open": ("french open", "roland garros"),
    "slam-wimbledon": ("wimbledon",),
    "slam-us-open": ("us open", "u.s. open"),
}
ACTION_TERMS = {
    "shot-forehand": ("forehand",),
    "shot-backhand": ("backhand",),
    "shot-serve": ("serve", "serves", "serving"),
    "shot-return": ("return", "returns", "returning"),
    "shot-drop-shot": ("drop shot", "dropshot"),
    "shot-volley": ("volley", "volleys", "volleying"),
    "rally": ("rally", "rallies", "exchange"),
    "celebration": ("celebrate", "celebrates", "celebration", "triumph"),
    "frustration": ("frustrated", "frustration", "angry"),
    "trophy": ("trophy", "champion", "title"),
    "handshake": ("handshake", "shakes hands"),
    "interview": ("interview", "press conference"),
}
CUE_TERMS = {
    "wide-shot": ("wide", "wide shot"),
    "close-up": ("close-up", "close up", "closeup"),
    "cinematic": ("cinematic", "dramatic", "film-like"),
    "hero-shot": ("hero", "heroic", "hero shot"),
    "slowmo": ("slow motion", "slow-mo", "slowmo"),
    "court-clay": ("clay",),
    "court-grass": ("grass",),
    "court-hard": ("hard court",),
    "court-indoor": ("indoor",),
    "court-outdoor": ("outdoor",),
    "high-energy": ("high-energy", "energetic", "intense"),
    "calm": ("calm", "composed", "measured"),
    "emotional": ("emotional", "moving", "poignant"),
    "focused": ("focused", "concentrated"),
    "joyful": ("joyful", "joy", "elated"),
}
STOP_WORDS = {
    "a", "an", "and", "are", "as", "at", "be", "been", "but", "by", "for",
    "from", "he", "her", "his", "in", "into", "is", "it", "its", "of", "on",
    "or", "she", "that", "the", "their", "they", "this", "to", "was", "with",
}
NUMBER_PREFIX = re.compile(r"^\s*(\d+)(?:\D|$)")
TOKEN = re.compile(r"[a-z0-9]+")
BEAT_SPLIT = re.compile(
    r"(?<=[.!?;])\s+|(?<=,)\s+(?=(?:and|but|while|whereas|because|so|yet)\b)",
    re.IGNORECASE,
)


@dataclass
class Section:
    section_id: str
    name: str
    text: str
    prefix: Optional[int]
    audio_path: Optional[Path] = None
    audio_duration_sec: Optional[float] = None
    start_frame: int = 0
    end_frame: int = 0
    duration_frames: int = 0


def parse_args(argv=None):
    parser = argparse.ArgumentParser(
        description="Match script beats to local tennis clips and generate a QA plan and Resolve Lua timeline."
    )
    parser.add_argument("--catalog", default=None, help=f"Clip catalog JSON (default: {DEFAULT_CATALOG}; --ai-review-plan defaults to the catalog recorded in the plan).")
    parser.add_argument("--script", help="UTF-8 .txt or .md script; required unless --from-plan is used.")
    parser.add_argument("--audio-dir", help="Optional legacy FCPXML mode: directory containing section WAV voiceovers.")
    parser.add_argument("--output-fcpxml", default="draft_timeline.fcpxml", help="FCPXML output path.")
    parser.add_argument("--output-shotlist", default="shot_list.md", help="Markdown shot-list output path.")
    parser.add_argument("--draft-json", default="draft_matches.json", help="Machine-readable matching plan path.")
    parser.add_argument("--plan-out", default="timeline_plan.json", help="QA plan JSON output path.")
    parser.add_argument("--lua-out", default=DEFAULT_LUA_OUT, help=f"Resolve Lua output path (default: {DEFAULT_LUA_OUT}).")
    parser.add_argument(
        "--media-root",
        default=None,
        help=f"Root containing cataloged media (default: {DEFAULT_MEDIA_ROOT}).",
    )
    parser.add_argument(
        "--ai-review-plan",
        help="Rerun the AI section review for a saved plan: rebuilds a fresh deterministic baseline "
        "from the plan's source script and the current catalog, then reviews it.",
    )
    parser.add_argument("--from-plan", help="Generate Lua from a QA-approved timeline plan without scoring.")
    selection = parser.add_mutually_exclusive_group()
    selection.add_argument(
        "--sample",
        dest="candidate_mode",
        action="store_const",
        const="sample",
        help="Use the fixed six-clip sample: TEN-000014, TEN-000011, TEN-000003, TEN-000013, TEN-000016, TEN-000018.",
    )
    selection.add_argument(
        "--all",
        dest="candidate_mode",
        action="store_const",
        const="all",
        help="Use all usable catalog clips (the default).",
    )
    parser.add_argument("--review", action="store_true", help="Ask a configured reviewer to review each beat.")
    parser.add_argument("--reviewer-model", help="Reviewer model ID, passed to the configured provider hook.")
    parser.add_argument("--fps", type=int, default=24, help="Timeline frame rate (positive integer, default: 24).")
    parser.add_argument(
        "--include-audio",
        action="store_true",
        help="Add section WAV voiceovers as connected audio clips in the FCPXML.",
    )
    args = parser.parse_args(argv)
    args.catalog_explicit = args.catalog is not None
    if args.catalog is None:
        args.catalog = DEFAULT_CATALOG
    args.media_root_explicit = args.media_root is not None
    args.media_root = args.media_root or DEFAULT_MEDIA_ROOT
    if args.fps <= 0:
        parser.error("--fps must be a positive integer.")
    if args.script and Path(args.script).suffix.lower() not in {".txt", ".md"}:
        parser.error("--script must be a .txt or .md file.")
    if args.ai_review_plan:
        if args.from_plan or args.script or args.audio_dir or args.review or args.include_audio:
            parser.error("--ai-review-plan cannot be combined with --from-plan, --script or FCPXML/audio/review options.")
    elif args.from_plan:
        if args.script:
            parser.error("--from-plan cannot be combined with --script; the approved plan is used directly.")
        if args.audio_dir or args.review or args.include_audio:
            parser.error("--from-plan cannot be combined with FCPXML/audio/review options.")
        if args.candidate_mode is not None:
            parser.error("--from-plan cannot be combined with --sample or --all.")
    elif not args.script:
        parser.error("--script is required unless --from-plan is used.")
    elif args.candidate_mode is None:
        args.candidate_mode = "all"
    if not args.from_plan and not args.audio_dir and (args.review or args.include_audio):
        parser.error("--review and --include-audio require --audio-dir (FCPXML mode).")
    return args


def leading_number(value: str) -> Optional[int]:
    match = NUMBER_PREFIX.match(value)
    return int(match.group(1)) if match else None


def _section(name: str, text: str, index: int) -> Optional[Section]:
    body = text.strip()
    if not body:
        return None
    prefix = leading_number(name)
    if prefix is None:
        prefix = leading_number(body)
    return Section(f"section-{index:03d}", name.strip() or f"Section {index}", body, prefix)


def parse_script(text: str) -> list[Section]:
    text = text.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    lines = text.splitlines()
    sections: list[Section] = []
    heading_re = re.compile(r"^\s{0,3}#{1,6}\s+(.+?)\s*#*\s*$")
    if any(heading_re.match(line) for line in lines):
        current_name = ""
        current_lines: list[str] = []
        for line in lines:
            heading = heading_re.match(line)
            if heading:
                item = _section(current_name, "\n".join(current_lines), len(sections) + 1)
                if item:
                    sections.append(item)
                current_name = heading.group(1).strip()
                current_lines = []
            else:
                current_lines.append(line)
        item = _section(current_name, "\n".join(current_lines), len(sections) + 1)
        if item:
            sections.append(item)
    else:
        for paragraph in re.split(r"\n\s*\n", text):
            item = _section("", paragraph, len(sections) + 1)
            if item:
                sections.append(item)
    if not sections:
        raise ValueError("The script contains no non-empty sections or blocks.")
    return sections


# Concrete visual subjects that make even a very short sentence its own beat
# ("The crowd erupts.", "A forehand winner."). Abstract/rhetorical fragments
# without one ("Six.", "Systemic.", "Aces are the headline.") group with a
# neighbor instead of forcing a clip cut.
_FRAGMENT_VISUAL_TERMS = (
    "crowd", "fans", "stadium", "trophy", "forehand", "backhand", "volley",
    "rally", "handshake", "interview", "winner", "drop shot", "smash",
)


def _is_fragment(beat: str) -> bool:
    words = TOKEN.findall(beat)
    if len(words) > 4:
        return False
    if _known_entities(beat):
        return False
    lowered = beat.casefold()
    return not any(term in lowered for term in _FRAGMENT_VISUAL_TERMS)


def group_fragments(beats: list[str]) -> list[str]:
    """Group rhetorical fragment sentences under a neighboring beat's clip.

    A fragment (<=4 words, no named player, no concrete visual subject)
    merges into the previous beat; a leading fragment merges into the next
    beat. List sentences are single beats already and are never split here.
    """
    grouped: list[str] = []
    pending: list[str] = []
    for beat in beats:
        if _is_fragment(beat):
            if grouped:
                grouped[-1] = f"{grouped[-1]} {beat}"
            else:
                pending.append(beat)
            continue
        if pending:
            beat = " ".join([*pending, beat])
            pending = []
        grouped.append(beat)
    if pending:
        grouped.append(" ".join(pending))
    return grouped


def _named_player_list_items(beat: str) -> Optional[list[str]]:
    """Split a list naming several players into per-item beats.

    Finished edits cut per item when list items are named players with era
    footage (Zverev benchmark montage); other lists hold one clip. Only a
    comma list with at least two known players and short items splits.
    """
    if beat.count(",") < 2 or len(_known_entities_ordered(beat)) < 2:
        return None
    items = [item.strip(" .") for item in re.split(r",|\band\b", beat) if item.strip(" .")]
    if len(items) < 3 or any(len(TOKEN.findall(item)) > 8 for item in items):
        return None
    if sum(1 for item in items if _known_entities(item)) < 2:
        return None
    return items


def split_beats(text: str, group: bool = True) -> list[str]:
    protected = re.sub(
        r"\bu\.\s*s\.",
        lambda match: match.group(0).replace(".", "\ue000"),
        text,
        flags=re.IGNORECASE,
    )
    # Clause splits on ", and/but/..." are skipped inside comma lists
    # ("Indian Wells, Miami, Monte-Carlo, and Shanghai"): a list sentence is
    # one beat held under one clip, never cut per item.
    beats = []
    start = 0
    for match in BEAT_SPLIT.finditer(protected):
        segment = protected[start:match.start()]
        if match.start() > 0 and protected[match.start() - 1] == "," and segment.count(",") >= 2:
            continue
        beats.append(segment)
        start = match.end()
    beats.append(protected[start:])
    beats = [part.replace("\ue000", ".").strip() for part in beats if part.strip()]
    expanded: list[str] = []
    for beat in beats:
        items = _named_player_list_items(beat)
        expanded.extend(items if items else [beat])
    # Fragment grouping is a body/graphic rule: hook fragments may take
    # their own quick cut, so the hook section passes group=False.
    if group:
        expanded = group_fragments(expanded)
    return expanded or [text.strip()]


def probe_duration_sec(path: Path) -> float:
    if not path.is_file():
        raise ValueError(f"Media file does not exist or is not a file: {path}")
    try:
        result = subprocess.run(
            [
                "ffprobe", "-v", "error", "-show_entries", "format=duration",
                "-of", "default=noprint_wrappers=1:nokey=1", str(path),
            ],
            capture_output=True,
            text=True,
            check=True,
        )
    except FileNotFoundError as error:
        raise RuntimeError("ffprobe is required but was not found on PATH; install FFmpeg.") from error
    except subprocess.CalledProcessError as error:
        detail = error.stderr.strip() or f"ffprobe exited with status {error.returncode}"
        raise RuntimeError(f"ffprobe could not read {path}: {detail}") from error
    try:
        duration = float(result.stdout.strip())
    except (TypeError, ValueError) as error:
        raise ValueError(f"ffprobe returned an invalid duration for {path}: {result.stdout!r}") from error
    if not math.isfinite(duration) or duration <= 0:
        raise ValueError(f"ffprobe returned a non-positive duration for {path}: {duration!r}")
    return duration


def pair_sections_and_audio(sections: list[Section], audio_dir: Path) -> list[Section]:
    if not audio_dir.is_dir():
        raise ValueError(f"Audio directory does not exist: {audio_dir}")
    audio_paths = sorted(
        (path for path in audio_dir.iterdir() if path.is_file() and path.suffix.lower() == ".wav"),
        key=lambda path: path.name.casefold(),
    )
    if not audio_paths:
        raise ValueError(f"No .wav voiceovers found in audio directory: {audio_dir}")

    section_by_number: dict[int, Section] = {}
    audio_by_number: dict[int, Path] = {}
    for section in sections:
        if section.prefix is not None:
            if section.prefix in section_by_number:
                raise ValueError(f"Duplicate numeric section prefix {section.prefix}.")
            section_by_number[section.prefix] = section
    for path in audio_paths:
        number = leading_number(path.name)
        if number is not None:
            if number in audio_by_number:
                raise ValueError(f"Duplicate numeric audio prefix {number} in {audio_dir}.")
            audio_by_number[number] = path

    unmatched_sections = list(sections)
    unmatched_audio = list(audio_paths)
    for number in sorted(section_by_number.keys() & audio_by_number.keys()):
        section = section_by_number[number]
        audio = audio_by_number[number]
        section.audio_path = audio
        unmatched_sections.remove(section)
        unmatched_audio.remove(audio)
    for section, audio in zip(unmatched_sections, unmatched_audio):
        section.audio_path = audio

    if len(sections) != len(audio_paths):
        unpaired_sections = unmatched_sections[len(unmatched_audio):]
        unpaired_audio = unmatched_audio[len(unmatched_sections):]
        print(
            f"warning: found {len(sections)} script section(s) and {len(audio_paths)} WAV(s); "
            f"unpaired section(s): {[s.name or s.section_id for s in unpaired_sections]}; "
            f"unpaired WAV(s): {[p.name for p in unpaired_audio]}.",
            file=sys.stderr,
        )
        raise ValueError(
            "Section/audio counts differ; no outputs were written so no script or voiceover was discarded."
        )

    for section in sections:
        if section.audio_path is None:
            raise ValueError(f"No WAV could be paired with script section {section.name!r}.")
        section.audio_duration_sec = probe_duration_sec(section.audio_path)
    return sections


def _metadata(record: dict) -> dict:
    value = record.get("metadata")
    return value if isinstance(value, dict) else {}


def _record_value(record: dict, key: str, default=None):
    metadata = _metadata(record)
    return record.get(key, metadata.get(key, default))


def _valid_duration(value) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    value = float(value)
    return value if math.isfinite(value) and value > 0 else None


def load_clips(catalog_path: Path, fps: int) -> list[dict]:
    try:
        catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    except FileNotFoundError as error:
        raise ValueError(f"Catalog file does not exist: {catalog_path}") from error
    except (OSError, json.JSONDecodeError) as error:
        raise ValueError(f"Could not read catalog {catalog_path}: {error}") from error
    if not isinstance(catalog, dict) or not isinstance(catalog.get("clips"), list):
        raise ValueError(f"{catalog_path} must be a JSON object with a 'clips' list.")
    clips = []
    invalid = []
    for index, record in enumerate(catalog["clips"], 1):
        if not isinstance(record, dict):
            invalid.append(f"entry {index} is not an object")
            continue
        if record.get("discarded") is True:
            continue
        raw_path = record.get("relative_path") or record.get("file_path")
        if not isinstance(raw_path, str) or not raw_path.strip():
            invalid.append(f"entry {record.get('clip_id', index)} has no relative_path/file_path")
            continue
        if is_non_broll(raw_path, " ".join(_record_text_values(record, "keywords"))):
            invalid.append(
                f"entry {record.get('clip_id', index)} is a non-B-roll asset "
                "(logo/watermark/card/audio), excluded"
            )
            continue
        media_path = Path(raw_path).expanduser()
        if not media_path.is_absolute():
            media_path = catalog_path.parent / media_path
        media_path = media_path.resolve()
        if not media_path.is_file():
            invalid.append(f"entry {record.get('clip_id', index)} media file is missing: {media_path}")
            continue
        duration = _valid_duration(record.get("duration_sec"))
        if duration is None:
            duration = probe_duration_sec(media_path)
        source_frames = math.floor(duration * fps + 1e-9)
        if source_frames <= 0:
            invalid.append(f"entry {record.get('clip_id', index)} is shorter than one {fps} fps frame")
            continue
        keywords = _record_value(record, "keywords", [])
        if isinstance(keywords, str):
            keywords = [part.strip() for part in keywords.split(",")]
        if not isinstance(keywords, list):
            keywords = []
        players = _record_value(record, "players", [])
        if not isinstance(players, list):
            players = []
        description = _record_value(record, "description", "")
        if not isinstance(description, str):
            description = ""
        year = _record_value(record, "year")
        slam = _record_value(record, "grand_slam")
        clip = {
            "clip_id": str(record.get("clip_id", f"clip-{index}")),
            "file_path": str(media_path),
            "duration_sec": duration,
            "source_frames": source_frames,
            "description": description,
            "keywords": [str(item) for item in keywords if isinstance(item, str)],
            "year": year if isinstance(year, int) and not isinstance(year, bool) else None,
            "grand_slam": slam if isinstance(slam, str) else None,
            "players": [str(item) for item in players if isinstance(item, str)],
            "actions": _record_text_values(record, "actions"),
            "full_point_sequence": _record_value(record, "full_point_sequence") is True,
        }
        scoring_record = {**record, "relative_path": str(media_path)}
        clip["_scoring_candidate"], _ = _resolve_candidate(scoring_record, index, media_path.parent)
        if clip["_scoring_candidate"] is not None:
            clip["_scoring_candidate"]["duration_sec"] = duration
        clip["features"] = clip_features(clip)
        clips.append(clip)
    for item in invalid:
        print(f"warning: excluding unusable catalog clip: {item}", file=sys.stderr)
    if not clips:
        raise ValueError(
            f"Catalog {catalog_path} contains no usable existing clip paths; add valid local media paths."
        )
    return clips


def _normalize_slug(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", value.casefold()).strip("-")
    return player_names.aliases().get(slug, slug)


def _known_entities_ordered(text: str) -> list[str]:
    """Known players named in text, in order of first mention."""
    lowered = text.casefold()
    first_at = {}
    aliases = sorted(player_names.aliases().items(), key=lambda item: -len(item[0]))
    for alias, full_name in aliases:
        pattern = r"[\s-]+".join(re.escape(part) for part in alias.split("-"))
        match = re.search(rf"(?<![a-z]){pattern}(?![a-z])", lowered)
        if match and (full_name not in first_at or match.start() < first_at[full_name]):
            first_at[full_name] = match.start()
    return [name for name, _ in sorted(first_at.items(), key=lambda item: item[1])]


def _known_entities(text: str) -> set[str]:
    return set(_known_entities_ordered(text))


def _text_features(text: str) -> dict:
    lowered = text.casefold()
    slam = {
        name for name, terms in SLAM_TERMS.items()
        if name in lowered or any(term in lowered for term in terms)
    }
    years = {int(year) for year in re.findall(r"\b(?:19|20)\d{2}\b", text)}
    actions = {name for name, terms in ACTION_TERMS.items() if any(term in lowered for term in terms)}
    cues = {name for name, terms in CUE_TERMS.items() if any(term in lowered for term in terms)}
    tokens = {word for word in TOKEN.findall(lowered) if word not in STOP_WORDS and len(word) > 2}
    return {"entities": _known_entities(text), "slams": slam, "years": years, "actions": actions, "cues": cues, "tokens": tokens}


def clip_features(clip: dict) -> dict:
    text = " ".join(
        [clip.get("description", ""), *clip.get("keywords", []), *clip.get("players", [])]
    )
    features = _text_features(text)
    features["actions"] = {action for action in features["actions"] if not action.startswith("shot-")}
    features["actions"].update(
        "shot-" + stroke for stroke in _stroke_tags(clip.get("actions", []))
    )
    for player in clip.get("players", []):
        features["entities"].add(_normalize_slug(player))
    if clip.get("year"):
        features["years"].add(clip["year"])
    if clip.get("grand_slam"):
        features["slams"].add(clip["grand_slam"])
    features.update(clip_style.infer_style(
        text,
        moment=clip.get("moment_type") or clip.get("moment_types") or (),
        shot=clip.get("shot_type") or clip.get("shot_types") or clip.get("framing") or (),
        tone=clip.get("tone") or clip.get("tones") or clip.get("mood") or (),
        actions=clip.get("actions", ()),
    ))
    return features


def beat_features(text: str) -> dict:
    return _text_features(text)


class SubjectTracker:
    """Resolve who an unnamed (pronoun) beat is about, section by section.

    Heuristic, deliberately simple: a section's subjects are its most-mentioned
    known players. Two subjects each mentioned at least twice, with the second
    at least 40% as often as the first, make a comparison section whose unnamed
    beats alternate between them. Otherwise the top-mentioned player is the
    subject. A player mentioned only once in a section (a benchmark cutaway)
    is that beat's subject but never replaces the tracked subject; a player
    mentioned repeatedly does. Sections naming nobody inherit the previous
    section's subject.
    """

    def __init__(self):
        self.current = None
        self.pair = ()
        self.subjects = ()
        self.counts = {}
        self._alternate_next = None

    def start_section(self, beat_texts: list[str]) -> None:
        counts: dict[str, int] = {}
        order: list[str] = []
        for text in beat_texts:
            for name in _known_entities_ordered(text):
                if name not in counts:
                    order.append(name)
                counts[name] = counts.get(name, 0) + 1
        ranked = sorted(order, key=lambda name: (-counts[name], order.index(name)))
        self.counts = counts
        self.pair = ()
        self._alternate_next = None
        if len(ranked) >= 2 and counts[ranked[1]] >= 2 and counts[ranked[1]] >= 0.4 * counts[ranked[0]]:
            self.pair = (ranked[0], ranked[1])
            self.subjects = self.pair
            self.current = ranked[0]
        elif ranked:
            self.subjects = (ranked[0],)
            self.current = ranked[0]
        else:
            self.subjects = (self.current,) if self.current else ()

    def intended_subject(self, text: str) -> Optional[str]:
        named = _known_entities_ordered(text)
        if named:
            subject = named[0]
            if subject in self.subjects or self.counts.get(subject, 0) >= 2:
                self.current = subject
                if self.pair:
                    self._alternate_next = self.pair[1] if subject == self.pair[0] else self.pair[0]
            # A single-mention benchmark is a cutaway: show them on this beat,
            # but do not flip the tracked subject or the alternation.
            return subject
        if self.pair:
            subject = self._alternate_next or self.current or self.pair[0]
            self._alternate_next = self.pair[1] if subject == self.pair[0] else self.pair[0]
            self.current = subject
            return subject
        return self.current


_CHART_CUE = re.compile(
    r"\b(?:chart|graph|graphic|column|axis|scatter\s*plot|bar\s+chart|line\s+chart)\b",
    re.IGNORECASE,
)
_INJURY_CUE = re.compile(
    r"\b(?:sidelined|injured|injury|recovering|rehab(?:ilitation)?|surgery|ruled\s+out|"
    r"out\s+due\s+to|will\s+miss|missed\s+the|withdrawn|withdrawal|absent|absence)\b",
    re.IGNORECASE,
)
_BLIND_HOOK_CUE = re.compile(r"\bplayer\s+[ab]\b|\bblind[- ](?:test|hook)\b", re.IGNORECASE)
_NAMED_MATCH_ROUND = re.compile(
    r"\b(?:final|semi-?final|quarter-?final|match\s+point)\b", re.IGNORECASE
)


def detect_placeholder(text: str, catalog_players: set, catalog_slams: set,
                       is_first_beat: bool = False) -> Optional[tuple[str, str]]:
    """Conservative empty-slot detection per clip_selection_rules.md.

    Returns (kind, reason) or None. When in doubt, returns None and the beat
    is matched normally; Gemini can still propose a placeholder in review.
    """
    if is_first_beat and _BLIND_HOOK_CUE.search(text):
        return "blind_hook", "blind-test hook hides identities; leave empty for manual editing"
    if _CHART_CUE.search(text):
        return "chart", "chart/graphic beat; the graphic is the full-screen visual"
    if _INJURY_CUE.search(text):
        return "injury", "injury/absence beat; leave empty for manual footage"
    features = beat_features(text)
    named = _known_entities_ordered(text)
    old_years = {year for year in features["years"] if year <= 2019}
    if old_years and named and not (set(named) & catalog_players):
        return (
            "historical",
            f"historical benchmark ({', '.join(named)}, {min(old_years)}) with no catalog footage",
        )
    if features["slams"] and _NAMED_MATCH_ROUND.search(text) and not (features["slams"] & catalog_slams):
        return (
            "named_match",
            "named-match beat with no footage from that tournament in the catalog",
        )
    return None


def sequence_missing_placeholder(text: str, candidates: list[dict],
                                 subject: Optional[str] = None) -> Optional[tuple[str, str]]:
    """Conservative sequence_missing detection.

    Only fires when the catalog actually uses ``full_point_sequence``
    tagging (some clip is flagged) and no flagged clip fits the beat's
    subject. With no sequence tagging at all, sequence beats match
    normally and Gemini may still propose the placeholder in review;
    unflagged clips are never made ineligible by absence of the flag.
    """
    if "serve-plus-one" not in clip_style.beat_actions(text):
        return None
    flagged = [item for item in candidates if candidate_full_point_sequence(item)]
    if not flagged:
        return None
    if any(not subject or subject in item.get("players", ()) for item in flagged):
        return None
    return (
        "sequence_missing",
        "sequence beat with no full-point-sequence clip for the subject; "
        "leave empty for manual editing",
    )


def visual_intent_for(text: str, placeholder: Optional[str] = None,
                      section_text: Optional[str] = None) -> str:
    """Deterministic visual-intent label for a beat (debugging only)."""
    return clip_intent.classify_visual_intent(
        text,
        placeholder=placeholder,
        named_player_count=len(_known_entities_ordered(text)),
        section_text=section_text,
    )


def _entity_mismatches(beat: dict, players: set, surfaces: set, slams: set, years: set) -> list:
    mismatches = []
    for label, expected, actual, penalty in (
        ("player", beat["entities"], players, 35),
        ("surface", beat["cues"] & {"court-clay", "court-grass", "court-hard"}, surfaces, 15),
        ("tournament", beat["slams"], slams, 20),
        ("year", beat["years"], years, 15),
    ):
        if expected and actual and not expected & actual:
            mismatches.append((label, penalty))
    return mismatches


def allocate_frames(beats: list[str], duration_sec: float, fps: int) -> list[int]:
    total_frames = math.floor(duration_sec * fps + 0.5)
    if total_frames < len(beats):
        raise ValueError(
            f"Section duration rounds to {total_frames} frame(s) at {fps} fps, "
            f"but has {len(beats)} beat(s); cannot assign every beat a positive duration."
        )
    weights = [max(1, len(TOKEN.findall(beat))) for beat in beats]
    remaining = total_frames - len(beats)
    weight_sum = sum(weights)
    exact = [remaining * weight / weight_sum for weight in weights]
    frames = [1 + math.floor(value) for value in exact]
    leftover = total_frames - sum(frames)
    order = sorted(range(len(beats)), key=lambda index: (-(exact[index] - math.floor(exact[index])), index))
    for index in order[:leftover]:
        frames[index] += 1
    return frames


def _rationale(features: dict, clip: dict, repeat_penalty: bool, fallback: bool) -> list[str]:
    candidate = clip["features"]
    reasons = []
    players = (clip.get("_scoring_candidate") or {}).get(
        "players", {_normalize_slug(player) for player in clip.get("players", [])}
    )
    if features["entities"] & players:
        reasons.append("player/entity alignment")
    if features["slams"] & candidate["slams"]:
        reasons.append("Grand Slam alignment")
    if features["years"] & candidate["years"]:
        reasons.append("exact year alignment")
    if features["actions"] & candidate["actions"]:
        reasons.append("action cue alignment")
    shared = features["tokens"] & candidate["tokens"]
    if shared:
        reasons.append("description/keyword overlap: " + ", ".join(sorted(shared)[:5]))
    target_duration = clip.get("target_duration_sec")
    if target_duration is not None:
        if clip["duration_sec"] >= target_duration:
            reasons.append("clip has enough source duration")
        else:
            reasons.append("source clip will repeat to cover the beat")
    if fallback:
        reasons.append("general tennis/cinematic fallback")
    if repeat_penalty:
        reasons.append("repeat penalized while unused clips remain")
    return reasons or [
        "best available semantic and duration fit" if target_duration is not None
        else "best available semantic fit"
    ]


def score_candidates(text: str, target_duration_sec: Optional[float], clips: list[dict], usage: dict,
                     subject: Optional[str] = None, history: Optional[list[dict]] = None,
                     is_hook: bool = False, section_text: Optional[str] = None) -> list[dict]:
    features = beat_features(text)
    if subject:
        features = {**features, "entities": features["entities"] | {subject}}
    unused_exists = any(usage.get(clip["file_path"], 0) == 0 for clip in clips)
    adapted = []
    for clip in clips:
        data = clip["features"]
        if clip.get("_scoring_candidate") is not None:
            adapted.append({
                **clip["_scoring_candidate"], "clip_id": clip["file_path"],
                "resolved_path": clip["file_path"], "_clip": clip,
            })
            continue
        players = {_normalize_slug(player) for player in clip.get("players", [])}
        strokes = {action.removeprefix("shot-") for action in data["actions"] if action.startswith("shot-")}
        surfaces = sorted(data["cues"] & {"court-clay", "court-grass", "court-hard"})
        adapted.append({
            "clip_id": clip["file_path"], "resolved_path": clip["file_path"],
            "player": next(iter(sorted(players)), None), "players": players,
            "stroke": next(iter(sorted(strokes)), None), "strokes": strokes,
            "tournament": clip.get("grand_slam"), "year": clip.get("year"),
            "surface": surfaces[0] if surfaces else None, "duration_sec": clip["duration_sec"],
            "description": clip.get("description", ""), "tokens": data["tokens"],
            "angles": data["cues"] & set(ANGLE_TAGS),
            "tags": set(clip.get("keywords", ())) | data["cues"],
            "moment_types": data.get("moment_types", set()),
            "shot_types": data.get("shot_types", set()),
            "tones": data.get("tones", set()),
            "style_actions": data.get("style_actions", set()),
            "full_point_sequence": bool(
                clip.get("full_point_sequence")
                or "full-point-sequence" in {
                    str(tag).casefold().replace("_", "-")
                    for tag in clip.get("keywords", ())
                }
            ),
            "_clip": clip,
        })
    ranked = _rank_resolve_candidates(
        text, adapted, history or [], target_duration_sec=target_duration_sec,
        score_duration=target_duration_sec is not None, subject=subject,
        is_hook=is_hook, section_text=section_text, allow_previous=True,
    )
    raw_scores = []
    for item in ranked:
        clip = item["candidate"]["_clip"]
        repeated = usage.get(clip["file_path"], 0) > 0 and unused_exists
        score = item["score"] - (30 if repeated else 0)
        raw_scores.append((score, clip, repeated, False))
    raw_scores.sort(key=lambda item: (-item[0], item[1]["file_path"]))
    result = []
    for score, clip, repeated, fallback in raw_scores:
        players = (clip.get("_scoring_candidate") or {}).get(
            "players", {_normalize_slug(player) for player in clip.get("players", [])}
        )
        result.append({
            "file_path": clip["file_path"],
            "duration_sec": clip["duration_sec"],
            "description": clip["description"],
            "keywords": clip["keywords"],
            "year": clip["year"],
            "grand_slam": clip["grand_slam"],
            "source_frames": clip["source_frames"],
            "score": round(score, 3),
            "rationale": _rationale(features, {**clip, "target_duration_sec": target_duration_sec}, repeated, fallback),
            "context": {
                "matched_entities": sorted(features["entities"] & players),
                "matched_years": sorted(features["years"] & clip["features"]["years"]),
                "matched_grand_slams": sorted(features["slams"] & clip["features"]["slams"]),
                "matched_actions": sorted(features["actions"] & clip["features"]["actions"]),
            },
            "moment_types": sorted(
                (clip.get("_scoring_candidate") or {}).get("moment_types")
                or clip["features"].get("moment_types", ())
            ),
            "shot_types": sorted(
                (clip.get("_scoring_candidate") or {}).get("shot_types")
                or clip["features"].get("shot_types", ())
            ),
            "tones": sorted(
                (clip.get("_scoring_candidate") or {}).get("tones")
                or clip["features"].get("tones", ())
            ),
            "_repeat_penalty": repeated,
            "_fallback": fallback,
        })
    return result


def _public_candidate(candidate: dict) -> dict:
    return {key: value for key, value in candidate.items() if not key.startswith("_")}


def match_beats(sections: list[Section], clips: list[dict], fps: int) -> tuple[list[dict], int]:
    """FCPXML-mode matching: 1-3 untrimmed clips per beat, gaps explicit.

    Beat target comes from the section voiceover allocation; overrun is
    carried into the next beat's available time within the section, short
    combinations leave a gap element, and consecutive chart beats merge
    into one placeholder gap.
    """
    beats = []
    timeline_frame = 0
    usage: dict[str, int] = {}
    history: list[dict] = []
    tracker = SubjectTracker()
    catalog_players = set()
    catalog_slams = set()
    for clip in clips:
        catalog_players |= {_normalize_slug(player) for player in clip.get("players", [])}
        catalog_slams |= clip["features"]["slams"]
    by_path = {clip["file_path"]: clip for clip in clips}
    beat_number = 0
    for section_index, section in enumerate(sections):
        role = section_role(section_index, len(sections))
        section_beats = split_beats(section.text, group=section_index != 0)
        tracker.start_section(section_beats)
        frame_lengths = allocate_frames(section_beats, section.audio_duration_sec, fps)
        placeholders = []
        subjects = []
        for text in section_beats:
            subjects.append(tracker.intended_subject(text))
            placeholders.append(detect_placeholder(
                text, catalog_players, catalog_slams,
                is_first_beat=beat_number + len(placeholders) + 1 == 1,
            ))
        groups: list[Optional[str]] = [None] * len(section_beats)
        index = 0
        while index < len(section_beats):
            if placeholders[index] and placeholders[index][0] == "chart":
                end = index
                while end + 1 < len(section_beats) and placeholders[end + 1] \
                        and placeholders[end + 1][0] == "chart":
                    end += 1
                if end > index:
                    for member in range(index, end + 1):
                        groups[member] = f"chart-group-{section_index}-{index}"
                index = end + 1
            else:
                index += 1
        section_start = timeline_frame
        narration_frames = 0
        planned_frames = 0
        for index, (text, frame_length) in enumerate(zip(section_beats, frame_lengths), 1):
            beat_number += 1
            target_duration = frame_length / fps
            available = max(0.5, target_duration - (planned_frames - narration_frames) / fps)
            subject = subjects[index - 1]
            placeholder = placeholders[index - 1]
            chosen_clips: list[dict] = []
            ranked: list[dict] = []
            gap_sec = 0.0
            overrun_sec = 0.0
            if placeholder:
                planned_duration = available
                gap_sec = available
            else:
                ranked = score_candidates(
                    text, None, clips, usage, subject=subject,
                    history=history, is_hook=beat_number == 1,
                    section_text=section.name,
                )
                # score_candidates ranks by relevance; combination choice
                # owns duration fit. Adapt to ranked-item shape.
                items = [{
                    "candidate": {
                        "clip_id": item["file_path"], "resolved_path": item["file_path"],
                        "duration_sec": item["duration_sec"],
                        "players": {_normalize_slug(player) for player in
                                    by_path[item["file_path"]].get("players", [])},
                        "_public": item,
                    },
                    "score": item["score"], "penalties": [],
                } for item in ranked]
                combination = choose_combination(
                    items, available, role=role, subject=subject, beat_text=text,
                    previous_clip_id=_history_clip_id(history[-1]) if history else None,
                )
                if combination is None:
                    placeholder = ("manual", "no usable catalog clips for this beat")
                    planned_duration = available
                    gap_sec = available
                else:
                    chosen_clips = [item["candidate"]["_public"] for item in combination["items"]]
                    for chosen in chosen_clips:
                        usage[chosen["file_path"]] = usage.get(chosen["file_path"], 0) + 1
                        history.append({"clip_id": chosen["file_path"], **chosen})
                    gap_sec = combination["gap_sec"]
                    overrun_sec = combination["overrun_sec"]
                    planned_duration = combination["total_duration_sec"] + gap_sec
            planned_frame_length = max(1, round(planned_duration * fps))
            start = timeline_frame
            timeline_frame += planned_frame_length
            narration_frames += frame_length
            planned_frames += planned_frame_length
            chosen = chosen_clips[0] if chosen_clips else None
            segments = [{
                "file_path": item["file_path"],
                "duration_frames": max(1, round(item["duration_sec"] * fps)),
                "duration_sec": item["duration_sec"],
            } for item in chosen_clips]
            beats.append({
                "beat_id": f"{section.section_id}-beat-{index:03d}",
                "section_id": section.section_id,
                "section_name": section.name,
                "section_role": role,
                "audio_path": str(section.audio_path),
                "script_text": text,
                "duration_frames": planned_frame_length,
                "duration_sec": planned_duration,
                "target_duration_sec": target_duration,
                "available_duration_sec": available,
                "gap_sec": gap_sec,
                "overrun_sec": overrun_sec,
                "start_frame": start,
                "end_frame": timeline_frame,
                "start_sec": start / fps,
                "end_sec": timeline_frame / fps,
                "chosen": _public_candidate(chosen) if chosen else None,
                "chosen_clips": [_public_candidate(item) for item in chosen_clips],
                "placeholder": placeholder[0] if placeholder else None,
                "placeholder_reason": placeholder[1] if placeholder else None,
                "placeholder_group": groups[index - 1],
                "intended_subject": subject,
                "visual_intent": visual_intent_for(
                    text, placeholder[0] if placeholder else None, section.name,
                ),
                "in_sec": 0,
                "out_sec": chosen["duration_sec"] if chosen else target_duration,
                "source_frames": chosen["source_frames"] if chosen else 0,
                "segments": segments,
                "runner_ups": [
                    _public_candidate(candidate) for candidate in ranked
                    if candidate not in chosen_clips
                ][:3],
                "review_notes": [],
                "review_flags": [],
            })
        section.start_frame = section_start
        section.end_frame = timeline_frame
        section.duration_frames = timeline_frame - section_start
    return beats, timeline_frame


def reviewer_hook_spec(args) -> tuple[Optional[Callable], Optional[str]]:
    configured = os.environ.get("TIMELINE_REVIEWER")
    model = args.reviewer_model
    if model and ":" in model and configured is None:
        configured, model = model, None
    if not configured:
        return None, model
    if ":" not in configured:
        raise ValueError("TIMELINE_REVIEWER must be a Python hook in 'module:callable' form.")
    module_name, function_name = configured.split(":", 1)
    try:
        provider = getattr(importlib.import_module(module_name), function_name)
    except (ImportError, AttributeError) as error:
        raise RuntimeError(f"Could not load reviewer hook {configured!r}: {error}") from error
    if not callable(provider):
        raise ValueError(f"Reviewer hook {configured!r} is not callable.")
    return provider, model


def review_payload(beat: dict, prior_paths: list[str]) -> dict:
    return {
        "review_instructions": (
            "Check tone, era, repetition, and source-duration fit. Return flags for any "
            "mismatch and suggest a swap only to a provided runner-up."
        ),
        "beat_text": beat["script_text"],
        "duration_sec": beat["duration_sec"],
        "chosen": _public_candidate(beat["chosen"]) if beat.get("chosen") else None,
        "placeholder": beat.get("placeholder"),
        "intended_subject": beat.get("intended_subject"),
        "visual_intent": beat.get("visual_intent"),
        "runner_ups": [_public_candidate(item) for item in beat["runner_ups"]],
        "previously_selected_file_paths": prior_paths,
    }


def apply_review_response(beat: dict, response) -> None:
    if not isinstance(response, dict):
        raise ValueError(f"Reviewer response for {beat['beat_id']} must be a JSON object.")
    flags = response.get("flags", [])
    if isinstance(flags, str):
        flags = [flags]
    if not isinstance(flags, list) or not all(isinstance(item, str) for item in flags):
        raise ValueError(f"Reviewer flags for {beat['beat_id']} must be a list of strings.")
    notes = response.get("notes", [])
    if isinstance(notes, str):
        notes = [notes] if notes else []
    if not isinstance(notes, list) or not all(isinstance(item, str) for item in notes):
        raise ValueError(f"Reviewer notes for {beat['beat_id']} must be a list of strings.")
    beat["review_flags"] = flags
    beat["review_notes"] = notes
    # Optional visual-intent correction: explanatory only, a bad or missing
    # value is ignored and never affects clip acceptance.
    corrected_intent = response.get("visual_intent")
    if corrected_intent in VISUAL_INTENTS:
        beat["visual_intent"] = corrected_intent
    swap_to = response.get("swap_to")
    if swap_to is None:
        return
    allowed = {item["file_path"]: item for item in beat["runner_ups"]}
    if swap_to not in allowed:
        beat["review_notes"].append(
            f"Rejected reviewer swap to {swap_to!r}: it was not one of this beat's provided runner-ups."
        )
        return
    previous = beat["chosen"]
    beat["chosen"] = allowed[swap_to]
    beat["runner_ups"] = [
        previous,
        *[item for item in beat["runner_ups"] if item["file_path"] != swap_to],
    ][:3]
    beat["in_sec"] = 0
    beat["out_sec"] = beat["chosen"]["duration_sec"]
    beat["source_frames"] = beat["chosen"]["source_frames"]
    beat["chosen_clips"] = [beat["chosen"]]
    beat["segments"] = [{
        "file_path": beat["chosen"]["file_path"],
        "duration_frames": beat["source_frames"],
        "duration_sec": beat["chosen"]["duration_sec"],
    }]


def run_review(beats: list[dict], provider: Optional[Callable], model: Optional[str]) -> dict:
    if provider is None:
        return {
            "status": "skipped",
            "notes": ["Review requested but no provider is configured; no model review was performed."],
            "reviewer_model": model,
        }
    prior_paths = []
    for beat in beats:
        payload = review_payload(beat, prior_paths)
        response = provider(payload, model=model)
        apply_review_response(beat, response)
        if beat.get("chosen"):
            prior_paths.append(beat["chosen"]["file_path"])
    return {
        "status": "completed",
        "notes": ["Configured reviewer hook processed every beat; valid swaps were limited to provided runner-ups."],
        "reviewer_model": model,
    }


def _time(frames: int, fps: int) -> str:
    return f"{frames}/{fps}s"


def _file_url(path: str) -> str:
    return Path(path).resolve().as_uri()


def build_fcpxml(beats: list[dict], sections: list[Section], total_frames: int, fps: int, include_audio: bool) -> str:
    root = ET.Element("fcpxml", {"version": "1.10"})
    resources = ET.SubElement(root, "resources")
    format_id = "r-format"
    ET.SubElement(resources, "format", {
        "id": format_id,
        "name": f"FFVideoFormat1080p{fps}",
        "frameDuration": f"1/{fps}s",
        "width": "1920",
        "height": "1080",
    })
    asset_ids = {}
    media_specs = [
        (clip["file_path"], False)
        for beat in beats for clip in (beat.get("chosen_clips") or
                                      ([beat["chosen"]] if beat.get("chosen") else []))
    ]
    if include_audio:
        media_specs.extend((str(section.audio_path), True) for section in sections)
    for index, (path, is_audio) in enumerate(dict.fromkeys(media_specs), 1):
        asset_id = f"r{index}"
        asset_ids[(path, is_audio)] = asset_id
        asset = ET.SubElement(resources, "asset", {
            "id": asset_id,
            "name": Path(path).name,
            "start": "0s",
            "duration": _time(
                math.floor(
                    (next(
                        (clip["duration_sec"] for beat in beats
                         for clip in (beat.get("chosen_clips") or
                                      ([beat["chosen"]] if beat.get("chosen") else []))
                         if clip["file_path"] == path),
                        next((section.audio_duration_sec for section in sections if str(section.audio_path) == path), 1),
                    ) * fps) + 1e-9
                ),
                fps,
            ),
        })
        asset.set("hasVideo", "0" if is_audio else "1")
        asset.set("hasAudio", "1" if is_audio else "0")
        if not is_audio:
            asset.set("format", format_id)
            asset.set("videoSources", "1")
        else:
            asset.set("audioSources", "1")
            asset.set("audioChannels", "2")
            asset.set("audioRate", "48k")
        ET.SubElement(asset, "media-rep", {"kind": "original-media", "src": _file_url(path)})

    library = ET.SubElement(root, "library")
    event = ET.SubElement(library, "event", {"name": "Timeline"})
    project = ET.SubElement(event, "project", {"name": "Draft timeline"})
    sequence = ET.SubElement(project, "sequence", {
        "format": format_id,
        "duration": _time(total_frames, fps),
        "tcStart": "0s",
        "tcFormat": "NDF",
        "audioLayout": "stereo",
        "audioRate": "48k",
    })
    spine = ET.SubElement(sequence, "spine")
    timeline = ET.SubElement(spine, "gap", {
        "name": "Timeline",
        "offset": "0s",
        "duration": _time(total_frames, fps),
    })
    seen_groups = set()
    for beat in beats:
        if not beat.get("chosen"):
            group = beat.get("placeholder_group")
            if group and group in seen_groups:
                continue  # merged into the chart group's single gap
            if group:
                seen_groups.add(group)
                duration = sum(
                    other["duration_frames"] for other in beats
                    if other.get("placeholder_group") == group
                )
            else:
                duration = beat["duration_frames"]
            ET.SubElement(timeline, "gap", {
                "name": f"PLACEHOLDER ({beat.get('placeholder') or 'manual'}): {beat['script_text']}",
                "lane": "1",
                "offset": _time(beat["start_frame"], fps),
                "duration": _time(duration, fps),
            })
            continue
        offset = beat["start_frame"]
        segments = beat.get("segments") or [{
            "file_path": beat["chosen"]["file_path"],
            "duration_frames": beat["duration_frames"],
        }]
        for segment in segments:
            ET.SubElement(timeline, "asset-clip", {
                "name": Path(segment["file_path"]).name,
                "ref": asset_ids[(segment["file_path"], False)],
                "lane": "1",
                "offset": _time(offset, fps),
                "start": "0s",
                "duration": _time(segment["duration_frames"], fps),
            })
            offset += segment["duration_frames"]
        gap_frames = beat["duration_frames"] - sum(
            segment["duration_frames"] for segment in segments
        )
        if gap_frames > 0:
            ET.SubElement(timeline, "gap", {
                "name": f"GAP: {beat['script_text']}",
                "lane": "1",
                "offset": _time(offset, fps),
                "duration": _time(gap_frames, fps),
            })
    if include_audio:
        for section in sections:
            ET.SubElement(timeline, "asset-clip", {
                "name": Path(section.audio_path).name,
                "ref": asset_ids[(str(section.audio_path), True)],
                "lane": "2",
                "offset": _time(section.start_frame, fps),
                "start": "0s",
                "duration": _time(section.duration_frames, fps),
            })
    return ET.tostring(root, encoding="unicode", xml_declaration=True)


def write_shot_list(beats: list[dict], review: dict, fps: int) -> str:
    lines = [
        "# Draft shot list",
        "",
        f"Timeline frame rate: {fps} fps",
        f"Review status: **{review['status']}**",
    ]
    for note in review["notes"]:
        lines.append(f"- {note}")
    placeholders = [beat for beat in beats if not beat.get("chosen")]
    if placeholders:
        lines.extend(["", "## Placeholders needing manual footage", ""])
        lines.extend(
            f"- {beat['beat_id']} ({beat.get('placeholder') or 'manual'}): {beat['script_text']}"
            for beat in placeholders
        )
    lines.append("")
    for beat in beats:
        lines.extend([
            f"## {beat['beat_id']} · {beat['start_sec']:.3f}s–{beat['end_sec']:.3f}s",
            "",
            f"**Script:** {beat['script_text']}",
        ])
        if beat.get("chosen"):
            chosen_clips = beat.get("chosen_clips") or [beat["chosen"]]
            lines.append(
                "**Chosen clips (untrimmed):** "
                + ", ".join(
                    f"`{clip['file_path']}` ({clip['duration_sec']:.3f}s)"
                    for clip in chosen_clips
                )
                + (f"; gap {beat['gap_sec']:.3f}s" if beat.get("gap_sec") else "")
                + (f"; overrun {beat['overrun_sec']:.3f}s" if beat.get("overrun_sec") else "")
            )
        else:
            lines.append(
                f"**PLACEHOLDER ({beat.get('placeholder') or 'manual'}):** needs manual footage"
                + (f" — {beat['placeholder_reason']}" if beat.get("placeholder_reason") else "")
            )
        if beat.get("intended_subject"):
            lines.append(f"**Intended subject:** {beat['intended_subject']}")
        if beat.get("visual_intent"):
            lines.append(f"**Visual intent:** {beat['visual_intent']}")
        if beat["runner_ups"]:
            lines.append("**Alternatives:**")
            lines.extend(
                f"- `{item['file_path']}` — {item['description'] or 'No description'} "
                f"(score {item['score']})"
                for item in beat["runner_ups"]
            )
        if beat["review_flags"]:
            lines.append("**Review flags:** " + "; ".join(beat["review_flags"]))
        if beat["review_notes"]:
            lines.extend(["**Review notes:**", *[f"- {note}" for note in beat["review_notes"]]])
        lines.append("")
    return "\n".join(lines)


def _write_text(path: Path, text: str):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as output:
        output.write(text)


def create_plan(args, reviewer_provider=None) -> tuple[dict, list[Section]]:
    script_path = Path(args.script)
    if not script_path.is_file():
        raise ValueError(f"Script file does not exist: {script_path}")
    try:
        script_text = script_path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as error:
        raise ValueError(f"Could not read script {script_path}: {error}") from error
    sections = parse_script(script_text)
    pair_sections_and_audio(sections, Path(args.audio_dir))
    clips = load_clips(Path(args.catalog), args.fps)
    beats, total_frames = match_beats(sections, clips, args.fps)
    if args.review:
        provider = reviewer_provider
        model = args.reviewer_model
        if provider is None:
            provider, model = reviewer_hook_spec(args)
        review = run_review(beats, provider, model)
    else:
        review = {"status": "not_requested", "notes": [], "reviewer_model": None}
    return {
        "fps": args.fps,
        "total_frames": total_frames,
        "duration_sec": total_frames / args.fps,
        "sections": [
            {
                "section_id": section.section_id,
                "name": section.name,
                "script_text": section.text,
                "audio_path": str(section.audio_path),
                "audio_duration_sec": section.audio_duration_sec,
                "start_frame": section.start_frame,
                "end_frame": section.end_frame,
                "duration_frames": section.duration_frames,
            }
            for section in sections
        ],
        "beats": beats,
        "review": review,
        "qa_corrections": [],
    }, sections


def _record_text_values(record: dict, key: str) -> list[str]:
    metadata = _metadata(record)
    value = record.get(key, metadata.get(key, []))
    if isinstance(value, str):
        return [value]
    if isinstance(value, (list, tuple, set)):
        return [str(item) for item in value if isinstance(item, (str, int, float))]
    return []


def _resolve_media_under_root(raw_path: str, media_root: Path) -> Path:
    root = media_root.expanduser().resolve()
    normalized = raw_path.replace("\\", "/")
    posix_path = PurePosixPath(normalized)
    if posix_path.is_absolute():
        resolved = Path(normalized).expanduser().resolve()
    else:
        if ".." in posix_path.parts:
            raise ValueError(f"unsafe relative media path: {raw_path}")
        parts = posix_path.parts
        if parts and parts[0] == "02_Cataloged":
            parts = parts[1:]
        if not parts:
            raise ValueError(f"media path does not name a file: {raw_path}")
        resolved = root.joinpath(*parts).resolve()
    try:
        resolved.relative_to(root)
    except ValueError as error:
        raise ValueError(f"media path escapes media root {root}: {raw_path}") from error
    return resolved


def _first_metadata_text(record: dict, *keys: str) -> Optional[str]:
    metadata = _metadata(record)
    for key in keys:
        value = record.get(key, metadata.get(key))
        if isinstance(value, str) and value.strip():
            return value.strip()
        if isinstance(value, list):
            for item in value:
                if isinstance(item, str) and item.strip():
                    return item.strip()
    return None


def _stroke_tags(actions: list[str]) -> list[str]:
    known = {"backhand", "forehand", "serve", "return", "drop-shot", "volley"}
    strokes = [action.casefold().replace("_", "-").removeprefix("shot-") for action in actions]
    return [stroke for stroke in strokes if stroke in known]


ANGLE_TAGS = ("wide-shot", "close-up", "medium-shot", "overhead", "high-angle", "low-angle", "court-level")


def _resolve_candidate(record: dict, index: int, media_root: Path) -> tuple[Optional[dict], Optional[dict]]:
    clip_id = str(record.get("clip_id", f"clip-{index}"))
    raw_path = record.get("relative_path") or record.get("file_path")
    if not isinstance(raw_path, str) or not raw_path.strip():
        return None, {
            "clip_id": clip_id,
            "source_path": raw_path if isinstance(raw_path, str) else None,
            "resolved_path": None,
            "exists_on_disk": False,
            "reason": "missing relative_path/file_path",
        }
    try:
        resolved = _resolve_media_under_root(raw_path, media_root)
    except (OSError, ValueError) as error:
        return None, {
            "clip_id": clip_id,
            "source_path": raw_path,
            "resolved_path": None,
            "exists_on_disk": False,
            "reason": str(error),
        }
    if not resolved.is_file():
        return None, {
            "clip_id": clip_id,
            "source_path": raw_path,
            "resolved_path": str(resolved),
            "exists_on_disk": False,
            "reason": "media file does not exist",
        }

    players = _record_text_values(record, "players")
    if not players:
        player = _first_metadata_text(record, "player")
        if player:
            players = [player]
    tags = []
    for key in (
        "keywords", "tags", "actions", "framing", "angle", "camera_angle",
        "setting", "court_surface", "format", "pacing",
        "moment_type", "moment_types", "shot_type", "shot_types",
        "tone", "tones", "mood",
    ):
        tags.extend(_record_text_values(record, key))
    description = _first_metadata_text(record, "description") or ""
    if is_non_broll(raw_path, " ".join(tags)):
        return None, {
            "clip_id": clip_id,
            "source_path": raw_path,
            "resolved_path": str(resolved),
            "exists_on_disk": True,
            "reason": "non-B-roll asset (logo/watermark/card/audio) excluded",
        }
    searchable_text = " ".join([description, *players, *tags, resolved.name])
    text_features = _text_features(searchable_text)
    normalized_players = {_normalize_slug(player) for player in players}
    strokes = _stroke_tags(_record_text_values(record, "actions"))
    surface = _first_metadata_text(record, "surface")
    if not surface or surface.casefold() in {"court-indoor", "court-outdoor", "indoor", "outdoor"}:
        surface = next(
            (tag for tag in _record_text_values(record, "court_surface")
             if tag.casefold() not in {"court-indoor", "court-outdoor", "indoor", "outdoor"}),
            None,
        )
    if not surface:
        surface = next((tag for tag in tags if tag.casefold() in {"court-clay", "court-grass", "court-hard"}), None)
    duration = _valid_duration(record.get("duration_sec"))
    metadata = _metadata(record)
    duration = duration or _valid_duration(metadata.get("duration_sec"))
    candidate = {
        "clip_id": clip_id,
        "resolved_path": str(resolved),
        "player": players[0] if players else (sorted(normalized_players)[0] if normalized_players else None),
        "players": normalized_players,
        "stroke": strokes[0] if strokes else None,
        "strokes": set(strokes),
        "tournament": _first_metadata_text(record, "tournament", "grand_slam"),
        "year": _record_value(record, "year"),
        "confidence": _record_value(record, "confidence"),
        "needs_review": _record_value(record, "needs_review", False),
        "cinematic": _record_value(record, "cinematic", False),
        "hero_shot": _record_value(record, "hero_shot", False),
        "pacing": _record_value(record, "pacing"),
        "is_quick_cuts": _record_value(record, "is_quick_cuts", False),
        "description": description or None,
        "surface": surface,
        "duration_sec": duration,
        "tokens": text_features["tokens"],
        "angles": {
            angle for angle in ANGLE_TAGS
            if angle in searchable_text.casefold().replace("_", "-")
        },
        "tags": {tag.casefold().replace("_", "-") for tag in tags},
        "full_point_sequence": (
            _record_value(record, "full_point_sequence") is True
            or any(tag.casefold().replace("_", "-") == "full-point-sequence"
                   for tag in tags)
        ),
    }
    candidate.update(clip_style.infer_style(
        searchable_text,
        moment=_record_text_values(record, "moment_type") + _record_text_values(record, "moment_types"),
        shot=(_record_text_values(record, "shot_type") + _record_text_values(record, "shot_types")
              + _record_text_values(record, "framing")),
        tone=(_record_text_values(record, "tone") + _record_text_values(record, "tones")
              + _record_text_values(record, "mood")),
        actions=_record_text_values(record, "actions"),
    ))
    return candidate, None


def load_resolve_candidates(catalog_path: Path, media_root: Path, candidate_mode: str) -> tuple[list[dict], list[dict]]:
    catalog_path = catalog_path.expanduser()
    try:
        catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    except FileNotFoundError as error:
        raise ValueError(f"Catalog file does not exist: {catalog_path}") from error
    except (OSError, json.JSONDecodeError) as error:
        raise ValueError(f"Could not read catalog {catalog_path}: {error}") from error
    if not isinstance(catalog, dict) or not isinstance(catalog.get("clips"), list):
        raise ValueError(f"{catalog_path} must be a JSON object with a 'clips' list.")
    if candidate_mode == "sample":
        wanted = set(SAMPLE_CLIP_IDS)
    else:
        wanted = None

    candidates = []
    missing = []
    for index, record in enumerate(catalog["clips"], 1):
        if not isinstance(record, dict):
            missing.append({
                "clip_id": f"entry-{index}",
                "source_path": None,
                "resolved_path": None,
                "exists_on_disk": False,
                "reason": "catalog entry is not an object",
            })
            continue
        if record.get("discarded") is True:
            continue
        clip_id = str(record.get("clip_id", f"clip-{index}"))
        candidate, audit = _resolve_candidate(record, index, media_root)
        if candidate:
            if wanted is None or clip_id in wanted:
                candidates.append(candidate)
        elif audit:
            missing.append(audit)
    if wanted is not None:
        present_ids = {candidate["clip_id"] for candidate in candidates}
        audited_ids = {item["clip_id"] for item in missing}
        for clip_id in SAMPLE_CLIP_IDS:
            if clip_id not in present_ids and clip_id not in audited_ids:
                missing.append({
                    "clip_id": clip_id,
                    "source_path": None,
                    "resolved_path": None,
                    "exists_on_disk": False,
                    "reason": "sample clip ID is not present in the catalog",
                })
        order = {clip_id: index for index, clip_id in enumerate(SAMPLE_CLIP_IDS)}
        candidates.sort(key=lambda item: order[item["clip_id"]])
    return candidates, missing


def _candidate_match_score(beat_text: str, candidate: dict, subject: Optional[str] = None) -> tuple[float, set[str], set[str], set[str]]:
    features = beat_features(beat_text)
    if subject:
        # Pronoun beat: the resolved subject counts as named (see SubjectTracker).
        features = {**features, "entities": features["entities"] | {subject}}
    player_matches = features["entities"] & candidate["players"]
    stroke_matches = features["actions"] & {
        f"shot-{stroke}" for stroke in candidate["strokes"]
    }
    tournament_tokens = _text_features(candidate["tournament"] or "")["tokens"]
    surface_tokens = _text_features(candidate["surface"] or "")["tokens"]
    tournament_matches = features["slams"] & _text_features(candidate["tournament"] or "")["slams"]
    shared = features["tokens"] & candidate["tokens"]
    score = 14 * len(player_matches)
    score += 9 * len(stroke_matches)
    score += 9 * len(tournament_matches)
    score += 4 * len(features["tokens"] & tournament_tokens)
    score += 3 * len(features["tokens"] & surface_tokens)
    score += min(10, len(shared) * 2)
    return score, player_matches, stroke_matches, shared


def _intent_adjustment(beat_text: str, candidate: dict) -> tuple[float, list[str]]:
    intent = clip_intent.extract_intent(beat_text)
    tags = set(candidate.get("tags", ()))
    description = (candidate.get("description") or "").casefold().replace("_", "-")
    delta = 0.0
    notes = []
    for term in sorted(intent["positive"]):
        if term in tags or f"shot-{term}" in tags:
            delta += clip_intent.POSITIVE_KEYWORD
        elif any(re.search(r"\b" + re.escape(trigger), description) for trigger in clip_intent.INTENT_TERMS[term]):
            delta += clip_intent.POSITIVE_DESCRIPTION
    for term in sorted(intent["negative"]):
        if term in tags or term in candidate.get("angles", ()):
            delta -= clip_intent.NEGATIVE_PENALTY
            notes.append(f"intent mismatch (script excludes {term}): -{clip_intent.NEGATIVE_PENALTY}")
    if intent["category"] in {"statistic", "transition"} and tags and tags <= {"reaction", "close-up"}:
        delta -= clip_intent.MISMATCH_PENALTY
        notes.append(
            f"intent mismatch ({intent['category']} beat on reaction/close-up clip): -{clip_intent.MISMATCH_PENALTY}"
        )
    return delta, notes


def _target_duration_sec(beat_text: str) -> float:
    # 162 wpm: mean narration pace across Don's three finished timelines
    # (153-168 wpm), replacing the old 150 wpm assumption.
    return max(1.0, len(TOKEN.findall(beat_text)) * 60.0 / NARRATION_WPM)


# Style scoring weights (clip_style vocabulary), in line with existing
# magnitudes: player match +14, stroke/tournament +9, hook cinematic +4,
# mismatches -15..-35. Style never overrides wrong-player penalties.
STYLE_TROPHY_BONUS = 10          # winning-moment / trophy-lift on a trophy beat
STYLE_TROPHY_REPEAT_PENALTY = 6  # same moment type as previous trophy clip
STYLE_CLOSEUP_BONUS = 4         # close-up/reaction on hook or pressure beats
STYLE_TONE_BONUS = 6            # archetype tone match (capped)
STYLE_TONE_OPPOSITE_PENALTY = 3
STYLE_ACTION_BONUS = 5          # shot-topic action match (serve, return, ...)
STYLE_SPECIFIC_ACTION_PENALTY = 4  # beat names serve-plus-one/double-fault, clip lacks it
STYLE_SEQUENCE_BONUS = 8         # full_point_sequence clip on a sequence beat
# Reuse: a catalog clip is a pre-cut segment, so clip identity is moment
# identity. Finished edits reuse sources constantly but never the same
# moment, so only exact-clip reuse is penalized (flat per previous use,
# capped below player identity); there is no source cooldown window.
# Adjacent exact repeats are hard-blocked separately.
REUSE_PER_USE_PENALTY = 10
REUSE_CAP = 12  # never outweighs player identity (+14) on its own


def _history_clip_id(item: dict):
    return item.get("clip_id") or item.get("file_path")


def _rank_resolve_candidates(beat_text: str, candidates: list[dict], history: list[dict],
                             is_hook: bool = False, allow_previous: bool = False,
                             target_duration_sec: Optional[float] = None,
                             score_duration: bool = True,
                             subject: Optional[str] = None,
                             section_text: Optional[str] = None) -> list[dict]:
    previous = history[-1] if history else None
    available = [
        candidate for candidate in candidates
        if not is_non_broll(candidate.get("resolved_path"),
                            " ".join(sorted(candidate.get("tags", ()))))
        and (allow_previous or previous is None
             or candidate["clip_id"] != _history_clip_id(previous))
    ]
    ranked = []
    trophy_beat = clip_style.is_trophy_beat(beat_text)
    pressure_beat = is_hook or clip_style.is_pressure_beat(beat_text)
    desired_tones = clip_style.beat_tones(beat_text) | clip_style.beat_tones(section_text or "")
    wanted_actions = clip_style.beat_actions(beat_text)
    previous_moment_types = set()
    for item in reversed(history):
        if item.get("moment_types"):
            previous_moment_types = set(item["moment_types"])
            break
    last_two_surfaces = [item["surface"] for item in history[-2:] if item.get("surface")]
    previous_tournament = previous.get("tournament") if previous else None
    previous_stroke = previous.get("stroke") if previous else None
    previous_angles = previous.get("angles", set()) if previous else set()
    beat = beat_features(beat_text)
    if subject:
        beat = {**beat, "entities": beat["entities"] | {subject}}
    for candidate in available:
        score, player_matches, stroke_matches, shared = _candidate_match_score(beat_text, candidate, subject)
        penalties = []
        candidate_surfaces = _text_features(candidate.get("surface") or "")["cues"] & {
            "court-clay", "court-grass", "court-hard"
        }
        slams = _text_features(candidate.get("tournament") or "")["slams"]
        year = candidate.get("year")
        years = {year} if isinstance(year, int) and not isinstance(year, bool) else set()
        mismatches = _entity_mismatches(beat, candidate["players"], candidate_surfaces, slams, years)
        if beat["years"] & years:
            score += 6
        if candidate.get("needs_review") is True:
            mismatches.append(("needs review", 8))
        if candidate.get("confidence") == "low":
            mismatches.append(("low confidence", 5))
        if is_hook and (
            candidate.get("cinematic") is True or candidate.get("hero_shot") is True
            or candidate.get("tags", set()) & {"cinematic", "hero-shot"}
        ):
            score += 4
        if "high-energy" in beat["cues"]:
            if candidate.get("pacing") == "fast-pace":
                score += 3
            if candidate.get("is_quick_cuts") is True:
                score += 1
        if "calm" in beat["cues"] and candidate.get("pacing") == "calm-pace":
            score += 3
        if "slowmo" in beat["cues"] and "slowmo" in candidate.get("tags", set()):
            score += 3
        for label, penalty in mismatches:
            score -= penalty
            penalties.append(f"{label} mismatch: -{penalty}")
        duration = candidate.get("duration_sec")
        target = target_duration_sec if target_duration_sec is not None else _target_duration_sec(beat_text)
        if score_duration and duration:
            if duration < target:
                penalty = 12 * (target - duration) / target
                score -= penalty
                penalties.append(f"clip shorter than estimated beat: -{penalty:.2f}")
            elif duration > target * 2:
                penalty = min(6, (duration / target - 2) * 2)
                score -= penalty
                penalties.append(f"clip much longer than estimated beat: -{penalty:.2f}")
        elif score_duration:
            score -= 2
            penalties.append("unknown source duration: -2")
        intent_delta, intent_notes = _intent_adjustment(beat_text, candidate)
        score += intent_delta
        penalties.extend(intent_notes)
        moment_types = set(candidate.get("moment_types") or ())
        # No moment reservation: title-centric edits saturate trophy/ceremony
        # B-roll in every section, so moment footage is not penalized off
        # trophy beats; trophy beats still bonus + alternate moment types.
        if trophy_beat and moment_types:
            score += STYLE_TROPHY_BONUS
            # Alternate winning moment / trophy lift across trophy beats:
            # repeating the previous trophy clip's only moment type loses
            # the bonus and takes a penalty, so the other type wins ties.
            if previous_moment_types and moment_types <= previous_moment_types:
                score -= STYLE_TROPHY_BONUS + STYLE_TROPHY_REPEAT_PENALTY
                penalties.append(
                    "same trophy moment type as previous trophy clip "
                    f"({', '.join(sorted(moment_types))}): "
                    f"-{STYLE_TROPHY_BONUS + STYLE_TROPHY_REPEAT_PENALTY}"
                )
        if pressure_beat and set(candidate.get("shot_types") or ()) & {"close-up", "reaction"}:
            score += STYLE_CLOSEUP_BONUS
        candidate_tones = set(candidate.get("tones") or ())
        if desired_tones and candidate_tones:
            if desired_tones & candidate_tones:
                score += STYLE_TONE_BONUS
            elif any(
                candidate_tones & clip_style.OPPOSITE_TONES.get(tone, set())
                for tone in desired_tones
            ):
                score -= STYLE_TONE_OPPOSITE_PENALTY
                penalties.append(
                    f"tone mismatch (beat wants {', '.join(sorted(desired_tones))}, "
                    f"clip is {', '.join(sorted(candidate_tones))}): "
                    f"-{STYLE_TONE_OPPOSITE_PENALTY}"
                )
        candidate_actions = set(candidate.get("style_actions") or ())
        if "serve-plus-one" in wanted_actions and candidate_full_point_sequence(candidate):
            # Strong preference, not an eligibility gate: unflagged clips
            # stay eligible (the catalog may carry no sequence tagging).
            score += STYLE_SEQUENCE_BONUS
            candidate_actions |= {"serve-plus-one", "serve"}
        if wanted_actions and candidate_actions:
            score += STYLE_ACTION_BONUS * len(wanted_actions & candidate_actions)
            specific = wanted_actions & {"serve-plus-one", "double-fault"}
            if specific and not specific & candidate_actions:
                score -= STYLE_SPECIFIC_ACTION_PENALTY
                penalties.append(
                    f"beat names {', '.join(sorted(specific))} but clip does not show it: "
                    f"-{STYLE_SPECIFIC_ACTION_PENALTY}"
                )
        recent_players = [item.get("player") for item in history[-2:]]
        if (
            len(recent_players) == 2
            and candidate["player"]
            and recent_players[0] == recent_players[1] == candidate["player"]
            and not (candidate["players"] & beat["entities"])
        ):
            score -= clip_intent.SAME_PLAYER_STREAK_PENALTY
            penalties.append(
                f"same-player streak (3rd consecutive clip, player not named): -{clip_intent.SAME_PLAYER_STREAK_PENALTY}"
            )
        previous_uses = sum(
            _history_clip_id(item) == candidate["clip_id"] for item in history
        )
        if previous_uses:
            penalty = min(REUSE_CAP, previous_uses * REUSE_PER_USE_PENALTY)
            score -= penalty
            penalties.append(f"exact clip reuse ({previous_uses} previous): -{penalty}")
        if candidate["surface"] and len(last_two_surfaces) == 2 and len(set(last_two_surfaces)) == 1:
            alternatives = any(
                item["surface"] and item["surface"] != candidate["surface"]
                for item in available
            )
            if candidate["surface"] == last_two_surfaces[-1] and alternatives:
                score -= 5
                penalties.append("surface streak (3+ same surface while alternatives exist): -5")
        if candidate["tournament"] and previous_tournament:
            alternatives = any(
                item["tournament"] and item["tournament"] != candidate["tournament"]
                for item in available
            )
            if candidate["tournament"] == previous_tournament and alternatives:
                score -= 4
                penalties.append("tournament streak (2+ same tournament while alternatives exist): -4")
        if candidate["stroke"] and candidate["stroke"] == previous_stroke:
            score -= 2
            penalties.append("identical consecutive stroke tag: -2")
        shared_angles = candidate["angles"] & previous_angles
        if shared_angles:
            score -= 2
            penalties.append(f"identical consecutive angle tag ({', '.join(sorted(shared_angles))}): -2")
        ranked.append({
            "candidate": candidate,
            "score": score,
            "penalties": penalties,
            "player_matches": player_matches,
            "stroke_matches": stroke_matches,
            "shared_tokens": shared,
        })
    ranked.sort(key=lambda item: (-item["score"], item["candidate"]["clip_id"], item["candidate"]["resolved_path"]))
    return ranked


def _pacing_penalty(duration: float, role: str) -> float:
    low, high = PACING_RANGES.get(role, PACING_RANGES["analysis"])
    if duration < low:
        return (low - duration) * 3.0
    if duration > high:
        return (duration - high) * 3.0
    return 0.0


def choose_combination(ranked: list[dict], available_sec: float, role: str = "analysis",
                       subject: Optional[str] = None, beat_text: str = "",
                       previous_clip_id=None) -> Optional[dict]:
    """Best 1-3 clip combination for a beat; clips are never trimmed.

    Evaluates combinations from the bounded top-candidate shortlist.
    Duration fit is scored hard (a single long clip must not swallow a beat
    that should cut), pacing is a soft per-shot preference, relevance is the
    mean candidate score so adding clips is not free, and same-subject
    coherence is bonused. Combinations overrunning the available narration
    time by more than MAX_OVERRUN_SEC are rejected when any valid
    combination exists.
    """
    # Unknown durations use the catalog median (~3s) as an effective length
    # for fit purposes; the clip still plays in full in the timeline.
    shortlist = list(ranked[:COMBINATION_SHORTLIST])
    if not shortlist:
        return None
    named = set(_known_entities_ordered(beat_text))
    best = None
    best_valid = None
    for size in range(1, MAX_CLIPS_PER_BEAT + 1):
        for combo in itertools.combinations(shortlist, size):
            ids = [item["candidate"]["clip_id"] for item in combo]
            if len(set(ids)) != size:
                continue
            if previous_clip_id is not None and ids[0] == previous_clip_id:
                continue
            durations = [
                float(item["candidate"].get("duration_sec") or 3.0) for item in combo
            ]
            total = sum(durations)
            overrun = max(0.0, total - available_sec)
            gap = max(0.0, available_sec - total)
            relevance = sum(item["score"] for item in combo) / size
            score = relevance
            score -= 10.0 * abs(total - available_sec)
            score -= sum(_pacing_penalty(duration, role) for duration in durations)
            if subject:
                on_subject = sum(
                    1 for item in combo if subject in item["candidate"].get("players", ())
                )
                score += 2.0 * on_subject / size
            if len(named) >= 2:
                covered = set()
                for item in combo:
                    covered |= named & set(item["candidate"].get("players", ()))
                score += 2.0 * len(covered)
            result = {
                "items": list(combo), "total_duration_sec": total,
                "gap_sec": gap, "overrun_sec": overrun, "score": score,
            }
            if best is None or score > best["score"]:
                best = result
            if overrun <= MAX_OVERRUN_SEC and (
                best_valid is None or score > best_valid["score"]
            ):
                best_valid = result
    return best_valid or best


def _clip_entry(candidate: dict) -> dict:
    return {
        "clip_id": candidate["clip_id"],
        "resolved_path": candidate["resolved_path"],
        "duration_sec": candidate.get("duration_sec"),
        "player": candidate.get("player"),
        "stroke": candidate.get("stroke"),
        "tournament": candidate.get("tournament"),
        "surface": candidate.get("surface"),
        "description": candidate.get("description"),
    }


def _row_from_choice(index: int, text: str, choice: dict, subject: Optional[str] = None,
                     visual_intent: Optional[str] = None,
                     section_text: Optional[str] = None, role: str = "analysis",
                     available_sec: Optional[float] = None) -> dict:
    """Plan row for a beat; `choice` is a ranked item or a combination.

    clip_id/resolved_path mirror the first clip for backward compatibility;
    `clips` records every clip in order with its full (untrimmed) duration.
    """
    items = choice["items"] if "items" in choice else [choice]
    candidate = items[0]["candidate"]
    clips = [_clip_entry(item["candidate"]) for item in items]
    total = sum(float(clip["duration_sec"] or 0) for clip in clips)
    target = _target_duration_sec(text)
    available = available_sec if available_sec is not None else target
    gap = max(0.0, available - total)
    overrun = max(0.0, total - available)
    penalties = [penalty for item in items for penalty in item["penalties"]]
    if gap > GAP_WARN_SEC:
        penalties.append(
            f"gap of {gap:.2f}s after clips end (>{GAP_WARN_SEC}s): "
            "possible missing footage"
        )
    score = choice["score"] if "items" in choice else items[0]["score"]
    return {
        "beat_index": index,
        "beat_text": text.strip(),
        "clip_id": candidate["clip_id"],
        "resolved_path": candidate["resolved_path"],
        "player": candidate["player"],
        "stroke": candidate["stroke"],
        "tournament": candidate["tournament"],
        "surface": candidate["surface"],
        "duration_sec": round(total, 3),
        "target_duration_sec": target,
        "match_score": round(score, 3),
        "penalties_applied": [
            *penalties,
            *(["no good match — needs a clip or a script tweak"] if score < 6 else []),
        ],
        "exists_on_disk": all(Path(clip["resolved_path"]).is_file() for clip in clips),
        "description": candidate.get("description"),
        "placeholder": None,
        "placeholder_reason": None,
        "intended_subject": subject,
        "visual_intent": visual_intent or visual_intent_for(text, section_text=section_text),
        "clips": clips,
        "section_role": role,
        "available_duration_sec": round(available, 3),
        "planned_start_sec": 0.0,
        "planned_duration_sec": round(total + gap, 3),
        "gap_sec": round(gap, 3),
        "overrun_sec": round(overrun, 3),
        "placeholder_group": None,
    }


def apply_planned_timing(rows: list[dict]) -> None:
    """Assign planned start/duration/gap/overrun across rows in order.

    Narration time accumulates by target duration; planned time by clips
    plus any short gap (gap resyncs to narration) or overrun (carried into
    the next beat's available time, so cumulative drift stays <= ~1s).
    Consecutive chart placeholders sharing a placeholder_group occupy one
    merged gap: only the first row carries the group duration.
    """
    narration = 0.0
    planned = 0.0
    seen_groups = set()
    for row in rows:
        target = row.get("target_duration_sec") or _target_duration_sec(row["beat_text"])
        drift = planned - narration
        available = max(0.5, target - drift)
        row["available_duration_sec"] = round(available, 3)
        row["planned_start_sec"] = round(planned, 3)
        group = row.get("placeholder_group")
        if row.get("placeholder") and not row.get("clip_id"):
            if group is not None and group in seen_groups:
                row["planned_duration_sec"] = 0.0
                row["gap_sec"] = 0.0
                row["overrun_sec"] = 0.0
                narration += target
                continue
            if group is not None:
                seen_groups.add(group)
                span = sum(
                    (other.get("target_duration_sec") or _target_duration_sec(other["beat_text"]))
                    for other in rows if other.get("placeholder_group") == group
                )
                duration = max(0.5, span - drift)
                row["planned_duration_sec"] = round(duration, 3)
                row["gap_sec"] = round(duration, 3)
                row["overrun_sec"] = 0.0
                planned += duration
                narration += target
                continue
            duration = available
            row["planned_duration_sec"] = round(duration, 3)
            row["gap_sec"] = round(duration, 3)
            row["overrun_sec"] = 0.0
            planned += duration
            narration += target
            continue
        clips = row.get("clips") or []
        total = sum(float(clip.get("duration_sec") or 0) for clip in clips)
        if not clips:
            total = float(row.get("duration_sec") or 0)
        gap = max(0.0, available - total)
        overrun = max(0.0, total - available)
        row["gap_sec"] = round(gap, 3)
        row["overrun_sec"] = round(overrun, 3)
        row["planned_duration_sec"] = round(total + gap, 3)
        planned += total + gap
        narration += target


def _section_beats(script_text: str) -> list[tuple[object, list[str]]]:
    """Sections with their beats; hook fragments keep their own quick cut."""
    sections = parse_script(script_text)
    return [
        (section, [beat.strip() for beat in split_beats(section.text, group=index != 0)
                   if beat.strip()])
        for index, section in enumerate(sections)
    ]


def build_section_map(script_text: str) -> list[dict]:
    """Section ranges using the same beat indexes as build_resolve_plan rows."""
    result = []
    index = 0
    grouped = _section_beats(script_text)
    for position, (section, beats) in enumerate(grouped):
        if not beats:
            continue
        result.append({
            "section_id": section.section_id,
            "section_name": section.name,
            "first_beat_index": index + 1,
            "last_beat_index": index + len(beats),
        })
        index += len(beats)
    return result


def score_clip_for_beat(beat_text: str, clip_id: str, candidates: list[dict], history: list[dict],
                        is_hook: bool = False, subject: Optional[str] = None) -> Optional[dict]:
    for item in _rank_resolve_candidates(beat_text, candidates, history, is_hook=is_hook, subject=subject):
        if item["candidate"]["clip_id"] == clip_id:
            return item
    return None


def _empty_plan_row(index: int, text: str, reason: str, placeholder: Optional[str] = None,
                    subject: Optional[str] = None,
                    visual_intent: Optional[str] = None,
                    section_text: Optional[str] = None, role: str = "analysis") -> dict:
    return {
        "beat_index": index,
        "beat_text": text,
        "clip_id": None,
        "resolved_path": None,
        "player": None,
        "stroke": None,
        "tournament": None,
        "surface": None,
        "duration_sec": None,
        "target_duration_sec": _target_duration_sec(text),
        "match_score": 0,
        "penalties_applied": [reason],
        "exists_on_disk": False,
        "description": None,
        "placeholder": placeholder,
        "placeholder_reason": reason if placeholder else None,
        "intended_subject": subject,
        "visual_intent": visual_intent or visual_intent_for(
            text, placeholder, section_text,
        ),
        "clips": [],
        "section_role": role,
        "available_duration_sec": _target_duration_sec(text),
        "planned_start_sec": 0.0,
        "planned_duration_sec": _target_duration_sec(text),
        "gap_sec": _target_duration_sec(text),
        "overrun_sec": 0.0,
        "placeholder_group": None,
    }


def build_resolve_plan(script_text: str, candidates: list[dict], missing: list[dict],
                       script_path: Path, media_root: Path, candidate_mode: str) -> dict:
    grouped = _section_beats(script_text)
    section_beats = [beats for _, beats in grouped]
    beats = [beat for group in section_beats for beat in group]
    beat_sections = [
        section.name for section, group in grouped for _ in group
    ]
    beat_roles = [
        section_role(position, len(grouped))
        for position, group in enumerate(section_beats) for _ in group
    ]
    beat_section_index = [
        position for position, group in enumerate(section_beats) for _ in group
    ]
    if not beats:
        raise ValueError("The script contains no non-empty beats.")
    tracker = SubjectTracker()
    subjects: list[Optional[str]] = []
    for group in section_beats:
        tracker.start_section(group)
        subjects.extend(tracker.intended_subject(text) for text in group)
    catalog_players = set().union(*(item["players"] for item in candidates)) if candidates else set()
    catalog_slams = set()
    for item in candidates:
        catalog_slams |= _text_features(item.get("tournament") or "")["slams"]
    placeholders = [
        detect_placeholder(text, catalog_players, catalog_slams, is_first_beat=index == 1)
        or sequence_missing_placeholder(text, candidates, subjects[index - 1])
        for index, text in enumerate(beats, 1)
    ]
    # Graphic unit is the section span, not the beat: consecutive chart
    # beats in one section merge into one placeholder gap (one infographic
    # covers a whole argument lens in finished edits).
    placeholder_groups: list[Optional[str]] = [None] * len(beats)
    group_number = 0
    index = 0
    while index < len(beats):
        if placeholders[index] and placeholders[index][0] == "chart":
            end = index
            while (
                end + 1 < len(beats)
                and placeholders[end + 1] and placeholders[end + 1][0] == "chart"
                and beat_section_index[end + 1] == beat_section_index[index]
            ):
                end += 1
            if end > index:
                group_number += 1
                for member in range(index, end + 1):
                    placeholder_groups[member] = f"chart-group-{group_number}"
            index = end + 1
        else:
            index += 1
    scarce = []
    for text, placeholder in zip(beats, placeholders):
        if placeholder:
            scarce.append(None)
            continue
        features = beat_features(text)
        strokes = {action.removeprefix("shot-") for action in features["actions"] if action.startswith("shot-")}
        matching = [
            item["clip_id"] for item in candidates
            if features["entities"] and strokes
            and features["entities"] & item["players"] and strokes & item["strokes"]
        ]
        scarce.append(matching[0] if len(matching) == 1 else None)
    rows = []
    history = []
    narration = 0.0
    planned = 0.0
    for index, text in enumerate(beats, 1):
        subject = subjects[index - 1]
        role = beat_roles[index - 1]
        placeholder = placeholders[index - 1]
        target = _target_duration_sec(text)
        available = max(0.5, target - (planned - narration))
        if placeholder:
            row = _empty_plan_row(
                index, text, placeholder[1], placeholder=placeholder[0], subject=subject,
                section_text=beat_sections[index - 1], role=role,
            )
            row["placeholder_group"] = placeholder_groups[index - 1]
            rows.append(row)
            narration += target
            planned += available
            continue
        ranked = _rank_resolve_candidates(
            text, candidates, history, is_hook=index == 1, subject=subject,
            section_text=beat_sections[index - 1],
        ) if candidates else []
        combination = choose_combination(
            ranked, available, role=role, subject=subject, beat_text=text,
            previous_clip_id=_history_clip_id(history[-1]) if history else None,
        ) if ranked else None
        if combination is None:
            reason = (
                "no usable catalog media candidates"
                if not candidates
                else "hard no-back-to-back rule leaves no alternative clip ID"
            )
            rows.append(_empty_plan_row(
                index, text, reason, subject=subject,
                section_text=beat_sections[index - 1], role=role,
            ))
            narration += target
            planned += available
            continue
        reserved = set(scarce[index:]) - {None}
        chosen_ids = {item["candidate"]["clip_id"] for item in combination["items"]}
        if chosen_ids & reserved:
            filtered = [item for item in ranked if item["candidate"]["clip_id"] not in reserved]
            alternative = choose_combination(
                filtered, available, role=role, subject=subject, beat_text=text,
                previous_clip_id=_history_clip_id(history[-1]) if history else None,
            )
            if alternative and alternative["score"] >= combination["score"] - 8:
                combination = alternative
        row = _row_from_choice(
            index, text, combination, subject=subject,
            section_text=beat_sections[index - 1], role=role, available_sec=available,
        )
        rows.append(row)
        history.extend(item["candidate"] for item in combination["items"])
        narration += target
        planned += row["planned_duration_sec"]
    apply_planned_timing(rows)
    warnings = [
        f"beat {row['beat_index']}: gap of {row['gap_sec']:.2f}s after clips end "
        f"(>{GAP_WARN_SEC}s) — possible missing footage"
        for row in rows
        if not row.get("placeholder") and row.get("gap_sec", 0) > GAP_WARN_SEC
    ]
    return {
        "version": 2,
        "source_script": str(script_path.expanduser()),
        "media_root": str(media_root.expanduser().resolve()),
        "selection_mode": candidate_mode,
        "beats": rows,
        "missing_candidates": missing,
        "qa_corrections": [],
        "warnings": warnings,
    }


def _validate_plan_row(row, index: int) -> dict:
    # Current rows carry every field; older one-clip rows may omit any of
    # the later additions (description, target_duration_sec, placeholder/
    # subject/visual_intent, and the multi-clip fields). Accept any row
    # with the core fields and no unknown fields.
    core_fields = {
        "beat_index", "beat_text", "clip_id", "resolved_path", "player",
        "stroke", "tournament", "surface", "duration_sec", "match_score",
        "penalties_applied", "exists_on_disk",
    }
    if not isinstance(row, dict) or not core_fields <= set(row) <= set(RESOLVE_PLAN_FIELDS):
        raise ValueError(
            f"Plan row {index} must be an object with exactly these fields: "
            + ", ".join(RESOLVE_PLAN_FIELDS)
        )
    if isinstance(row["beat_index"], bool) or not isinstance(row["beat_index"], int) or row["beat_index"] < 1:
        raise ValueError(f"Plan row {index} has an invalid beat_index.")
    if not isinstance(row["beat_text"], str) or not row["beat_text"].strip():
        raise ValueError(f"Plan row {index} has an empty beat_text.")
    placeholder = row.get("placeholder")
    if placeholder is not None and placeholder not in PLACEHOLDER_KINDS:
        raise ValueError(f"Plan row {index} has an invalid placeholder kind.")
    if row.get("placeholder_reason") is not None and not isinstance(row["placeholder_reason"], str):
        raise ValueError(f"Plan row {index} has an invalid placeholder_reason.")
    if row.get("intended_subject") is not None and not isinstance(row["intended_subject"], str):
        raise ValueError(f"Plan row {index} has an invalid intended_subject.")
    if row.get("visual_intent") is not None and row["visual_intent"] not in VISUAL_INTENTS:
        raise ValueError(f"Plan row {index} has an invalid visual_intent.")
    # An unfilled placeholder legitimately has no clip yet; a filled one
    # (Don added clip_id/resolved_path by hand) validates like a normal row.
    unfilled_placeholder = placeholder is not None and row["clip_id"] is None and row["resolved_path"] is None
    if not unfilled_placeholder:
        if not isinstance(row["clip_id"], str) or not row["clip_id"].strip():
            raise ValueError(f"Plan row {index} has an invalid clip_id.")
        if not isinstance(row["resolved_path"], str) or not row["resolved_path"].strip():
            raise ValueError(f"Plan row {index} has an invalid resolved_path.")
    if row["player"] is not None and not isinstance(row["player"], str):
        raise ValueError(f"Plan row {index} has an invalid player.")
    if row["stroke"] is not None and not isinstance(row["stroke"], str):
        raise ValueError(f"Plan row {index} has an invalid stroke.")
    if row["tournament"] is not None and not isinstance(row["tournament"], str):
        raise ValueError(f"Plan row {index} has an invalid tournament.")
    if row["surface"] is not None and not isinstance(row["surface"], str):
        raise ValueError(f"Plan row {index} has an invalid surface.")
    duration = row["duration_sec"]
    if duration is not None and _valid_duration(duration) is None:
        raise ValueError(f"Plan row {index} has an invalid duration_sec.")
    if "target_duration_sec" in row and _valid_duration(row["target_duration_sec"]) is None:
        raise ValueError(f"Plan row {index} has an invalid target_duration_sec.")
    score = row["match_score"]
    if isinstance(score, bool) or not isinstance(score, (int, float)) or not math.isfinite(score):
        raise ValueError(f"Plan row {index} has an invalid match_score.")
    if not isinstance(row["penalties_applied"], list) or not all(
        isinstance(item, str) for item in row["penalties_applied"]
    ):
        raise ValueError(f"Plan row {index} has invalid penalties_applied.")
    if not isinstance(row["exists_on_disk"], bool):
        raise ValueError(f"Plan row {index} has an invalid exists_on_disk.")
    if row.get("description") is not None and not isinstance(row["description"], str):
        raise ValueError(f"Plan row {index} has an invalid description.")
    clips = row.get("clips")
    if clips is not None:
        if not isinstance(clips, list) or len(clips) > MAX_CLIPS_PER_BEAT:
            raise ValueError(f"Plan row {index} has an invalid clips list.")
        for clip in clips:
            if not isinstance(clip, dict) or not isinstance(clip.get("clip_id"), str) \
                    or not isinstance(clip.get("resolved_path"), str):
                raise ValueError(f"Plan row {index} has an invalid clip entry.")
            if clip.get("duration_sec") is not None \
                    and _valid_duration(clip["duration_sec"]) is None:
                raise ValueError(f"Plan row {index} has an invalid clip duration_sec.")
    if row.get("section_role") is not None and row["section_role"] not in PACING_RANGES:
        raise ValueError(f"Plan row {index} has an invalid section_role.")
    for field in ("available_duration_sec", "planned_start_sec",
                  "planned_duration_sec", "gap_sec", "overrun_sec"):
        value = row.get(field)
        if value is not None and (isinstance(value, bool)
                                  or not isinstance(value, (int, float))
                                  or not math.isfinite(value) or value < 0):
            raise ValueError(f"Plan row {index} has an invalid {field}.")
    if row.get("placeholder_group") is not None \
            and not isinstance(row["placeholder_group"], str):
        raise ValueError(f"Plan row {index} has an invalid placeholder_group.")
    return row


def load_approved_plan(plan_path: Path, media_root: Path) -> tuple[list[dict], list[str]]:
    try:
        plan = json.loads(plan_path.expanduser().read_text(encoding="utf-8"))
    except FileNotFoundError as error:
        raise ValueError(f"Plan file does not exist: {plan_path}") from error
    except (OSError, json.JSONDecodeError) as error:
        raise ValueError(f"Could not read plan {plan_path}: {error}") from error
    rows = plan.get("beats") if isinstance(plan, dict) else None
    if not isinstance(rows, list) or not rows:
        raise ValueError(f"{plan_path} must contain a non-empty 'beats' list.")
    validated = [_validate_plan_row(raw_row, index) for index, raw_row in enumerate(rows, 1)]
    # Merged chart groups: the first row carries the whole span duration.
    group_spans: dict[str, float] = {}
    for row in validated:
        group = row.get("placeholder_group")
        if group:
            group_spans[group] = group_spans.get(group, 0.0) + (
                row.get("planned_duration_sec")
                or row.get("target_duration_sec")
                or _target_duration_sec(row["beat_text"])
            )
    usable = []
    warnings = []
    seen_groups = set()
    for index, row in enumerate(validated, 1):
        if row.get("placeholder") and row["clip_id"] is None:
            group = row.get("placeholder_group")
            if group and group in seen_groups:
                continue  # merged into the group's single gap
            if group:
                seen_groups.add(group)
            usable.append({
                "clip_id": None, "file_path": None,
                "duration_sec": row["duration_sec"],
                "target_duration_sec": (
                    group_spans[group] if group
                    else row.get("planned_duration_sec") or row.get("target_duration_sec")
                ),
                "placeholder": row["placeholder"],
                "placeholder_reason": row.get("placeholder_reason"),
                "beat_index": row["beat_index"], "beat_text": row["beat_text"],
                "visual_intent": row.get("visual_intent"),
            })
            continue
        entries = row.get("clips") or [{
            "clip_id": row["clip_id"], "resolved_path": row["resolved_path"],
            "duration_sec": row["duration_sec"],
        }]
        beat_clips = []
        for entry in entries:
            try:
                path = _resolve_media_under_root(entry["resolved_path"], media_root)
            except (OSError, ValueError) as error:
                warnings.append(f"skipping plan row {index} ({entry['clip_id']}): {error}")
                continue
            if not path.is_file():
                warnings.append(
                    f"skipping plan row {index} ({entry['clip_id']}): media file is missing: {path}"
                )
                continue
            beat_clips.append({
                "clip_id": entry["clip_id"], "file_path": str(path),
                "duration_sec": entry.get("duration_sec"),
                "visual_intent": row.get("visual_intent"),
            })
        usable.extend(beat_clips)
        gap = row.get("gap_sec") or 0
        if beat_clips and gap > 0:
            usable.append({"gap_sec": gap, "beat_index": row["beat_index"],
                           "beat_text": row["beat_text"]})
    if not usable:
        raise ValueError("The approved plan has no rows referencing existing media files or placeholders.")
    return usable, warnings


def write_resolve_lua(rows: list[dict], lua_path: Path) -> None:
    # Reuse the established Lua writer so Resolve setup and import behavior stay unchanged.
    if __package__:
        from .generate_resolve_timeline import render_lua
    else:
        from generate_resolve_timeline import render_lua
    matches = []
    seen_groups = set()
    for row in rows:
        if row.get("gap_sec") and not row.get("clip_id") and not row.get("placeholder"):
            matches.append({"gap": {"duration_sec": row["gap_sec"],
                                    "beat_text": row.get("beat_text")}})
        elif row.get("placeholder") and not row.get("clip_id"):
            group = row.get("placeholder_group")
            if group and group in seen_groups:
                continue  # one merged gap per chart group
            if group:
                seen_groups.add(group)
                span = sum(
                    (other.get("planned_duration_sec")
                     or other.get("target_duration_sec")
                     or _target_duration_sec(other["beat_text"]))
                    for other in rows if other.get("placeholder_group") == group
                )
            else:
                span = row.get("planned_duration_sec") or row.get("target_duration_sec")
            matches.append({"placeholder": {
                "kind": row["placeholder"],
                "reason": row.get("placeholder_reason"),
                "beat_index": row.get("beat_index"),
                "beat_text": row.get("beat_text"),
                "target_duration_sec": span,
            }})
        elif row.get("clips"):
            for clip in row["clips"]:
                matches.append({"clip": {
                    "clip_id": clip["clip_id"], "file_path": clip["resolved_path"],
                    "duration_sec": clip.get("duration_sec"),
                }, "beat_text": row.get("beat_text")})
            if row.get("gap_sec"):
                matches.append({"gap": {"duration_sec": row["gap_sec"],
                                        "beat_text": row.get("beat_text")}})
        elif "resolved_path" in row:
            matches.append({"clip": {
                "clip_id": row["clip_id"], "file_path": row["resolved_path"],
                "duration_sec": row.get("duration_sec"),
            }, "beat_text": row.get("beat_text")})
            if row.get("gap_sec"):
                matches.append({"gap": {"duration_sec": row["gap_sec"],
                                        "beat_text": row.get("beat_text")}})
        else:
            matches.append({"clip": row})
    lua_path = lua_path.expanduser()
    lua_path.parent.mkdir(parents=True, exist_ok=True)
    lua_path.write_text(render_lua(matches), encoding="utf-8")


def _main_fcpxml(args, reviewer_provider=None) -> int:
    if not args.audio_dir:
        raise ValueError("--audio-dir is required for the legacy FCPXML workflow.")
    plan, sections = create_plan(args, reviewer_provider=reviewer_provider)
    xml = build_fcpxml(
        plan["beats"], sections, plan["total_frames"], args.fps, args.include_audio
    )
    shot_list = write_shot_list(plan["beats"], plan["review"], args.fps)
    for path in (Path(args.output_fcpxml), Path(args.output_shotlist), Path(args.draft_json)):
        path.parent.mkdir(parents=True, exist_ok=True)
    _write_text(Path(args.output_fcpxml), xml)
    _write_text(Path(args.output_shotlist), shot_list)
    _write_text(Path(args.draft_json), json.dumps(plan, ensure_ascii=False, indent=2) + "\n")
    print(
        f"Wrote {len(plan['beats'])} beat(s), {plan['total_frames']} frame(s) "
        f"({plan['duration_sec']:.3f}s) to {args.output_fcpxml}"
    )
    return 0


def _build_and_review(script_path: Path, script_text: str, catalog: Path, media_root: Path,
                      candidate_mode: str, ai_hook=None) -> tuple[dict, list[dict]]:
    """Deterministic baseline plus the required AI section-review phase (never raises on AI failure)."""
    candidates, missing = load_resolve_candidates(catalog, media_root, candidate_mode)
    plan = build_resolve_plan(script_text, candidates, missing, script_path, media_root, candidate_mode)
    plan["catalog"] = str(catalog.expanduser().resolve())
    audit = ai_section_review.review_plan(
        plan, script_text, candidates, media_root, ai_hook or ai_section_review.gemini_hook,
        Path(__file__).resolve().parents[1],
    )
    reasons = sorted({
        item["error_category"] or item["fallback_reason"]
        for item in audit["sections"] if item["status"] != "ai_applied" and (item["error_category"] or item["fallback_reason"])
    })
    print(
        f"AI section review: {audit['status']} "
        f"({sum(item['status'] == 'ai_applied' for item in audit['sections'])}/{len(audit['sections'])} sections applied)"
        + (f"; fallback reasons: {', '.join(reasons)}" if reasons else ""),
        file=sys.stderr,
    )
    if audit["status"] != "applied":
        print(
            f"WARNING: AI review {audit['status']}; deterministic choices retained for "
            f"{sum(item['status'] != 'ai_applied' for item in audit['sections'])} section(s)"
            + (f" ({', '.join(reasons)})" if reasons else "") + "."
        )
    return plan, missing


def _write_plan_and_lua(plan: dict, missing: list[dict], plan_path: Path, lua_path: Path) -> int:
    plan_path = plan_path.expanduser()
    lua_path = lua_path.expanduser()
    if plan_path.resolve() == lua_path.resolve():
        raise ValueError("--plan-out and --lua-out must be different files.")
    plan_path.parent.mkdir(parents=True, exist_ok=True)
    plan_path.write_text(json.dumps(plan, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    for candidate in missing:
        print(
            f"warning: missing/unusable candidate {candidate['clip_id']}: {candidate['reason']}",
            file=sys.stderr,
        )
    unresolved = [
        row for row in plan["beats"] if not row["exists_on_disk"] and not row.get("placeholder")
    ]
    if unresolved:
        raise ValueError(
            f"Wrote QA plan to {plan_path}, but {len(unresolved)} beat(s) have no usable selection; "
            "no Lua was written."
        )
    placeholders = [row for row in plan["beats"] if row.get("placeholder") and not row.get("clip_id")]
    if placeholders:
        print(
            "Placeholders needing manual footage: "
            + ", ".join(f"beat {row['beat_index']} ({row['placeholder']})" for row in placeholders)
        )
    write_resolve_lua(plan["beats"], lua_path)
    print(
        f"Wrote QA plan for {len(plan['beats'])} beat(s) to {plan_path} before "
        f"writing Resolve Lua to {lua_path}"
    )
    return 0


def _main_ai_review_plan(args, ai_hook=None) -> int:
    plan_input = Path(args.ai_review_plan).expanduser()
    try:
        saved = json.loads(plan_input.read_text(encoding="utf-8"))
    except FileNotFoundError as error:
        raise ValueError(f"Plan file does not exist: {plan_input}") from error
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise ValueError(f"Could not read plan {plan_input}: {error}") from error
    if not isinstance(saved, dict) or not isinstance(saved.get("source_script"), str):
        raise ValueError(f"{plan_input} does not identify its source_script.")
    script_path = Path(saved["source_script"]).expanduser()
    try:
        script_text = script_path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as error:
        raise ValueError(f"Could not read the plan's source script {script_path}: {error}") from error
    saved_hash = (saved.get("ai_review") or {}).get("source_script_sha256") if isinstance(saved.get("ai_review"), dict) else None
    if saved_hash and saved_hash != hashlib.sha256(script_text.encode("utf-8")).hexdigest():
        raise ValueError(
            f"Source script {script_path} changed since the plan was reviewed; "
            "regenerate the plan with --script instead."
        )
    media_root = args.media_root if args.media_root_explicit else saved.get("media_root")
    if not isinstance(media_root, str) or not media_root.strip():
        raise ValueError("The plan does not identify a media_root; pass --media-root.")
    if args.catalog_explicit:
        catalog = args.catalog
    else:
        catalog = saved.get("catalog")
        if not isinstance(catalog, str) or not catalog.strip():
            raise ValueError("The plan does not record its catalog; pass --catalog explicitly.")
    mode = args.candidate_mode or saved.get("selection_mode")
    if mode not in {"sample", "all"}:
        raise ValueError("The plan does not identify a valid selection_mode; pass --sample or --all.")
    plan, missing = _build_and_review(
        script_path, script_text, Path(catalog), Path(media_root), mode, ai_hook
    )
    if isinstance(saved.get("qa_corrections"), list):
        plan["qa_corrections"] = saved["qa_corrections"]
    return _write_plan_and_lua(plan, missing, Path(args.plan_out), Path(args.lua_out))


def main(argv=None, reviewer_provider=None, ai_hook=None) -> int:
    try:
        args = parse_args(argv)
        if args.ai_review_plan:
            return _main_ai_review_plan(args, ai_hook=ai_hook)
        if args.from_plan:
            plan_input = Path(args.from_plan).expanduser()
            lua_output = Path(args.lua_out).expanduser()
            if plan_input.resolve() == lua_output.resolve():
                raise ValueError("--from-plan and --lua-out must be different files.")
            rows, warnings = load_approved_plan(Path(args.from_plan), Path(args.media_root))
            for warning in warnings:
                print(f"warning: {warning}", file=sys.stderr)
            write_resolve_lua(
                rows,
                Path(args.lua_out),
            )
            print(f"Wrote Lua timeline with {len(rows)} plan row(s) to {Path(args.lua_out).expanduser()}")
            return 0
        if args.audio_dir:
            return _main_fcpxml(args, reviewer_provider=reviewer_provider)

        script_path = Path(args.script).expanduser()
        try:
            script_text = script_path.read_text(encoding="utf-8")
        except (OSError, UnicodeError) as error:
            raise ValueError(f"Could not read script {script_path}: {error}") from error
        plan, missing = _build_and_review(
            script_path, script_text, Path(args.catalog), Path(args.media_root), args.candidate_mode, ai_hook
        )
        return _write_plan_and_lua(plan, missing, Path(args.plan_out), Path(args.lua_out))
    except (OSError, RuntimeError, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
