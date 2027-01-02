#!/usr/bin/env python3
"""Match script beats to catalog media and generate a DaVinci Resolve Lua script."""

import argparse
import json
import math
import re
import sys
from pathlib import Path, PurePosixPath

if __package__:
    from .match_timeline import (
    SubjectTracker, _normalize_slug, _resolve_candidate, clip_features,
    choose_combination, detect_placeholder, group_fragments, parse_script, score_candidates,
    section_role, split_beats, _history_clip_id, _target_duration_sec, visual_intent_for,
)
else:
    from match_timeline import (
    SubjectTracker, _normalize_slug, _resolve_candidate, clip_features,
    choose_combination, detect_placeholder, group_fragments, parse_script, score_candidates,
    section_role, split_beats, _history_clip_id, _target_duration_sec, visual_intent_for,
)


DEFAULT_CATALOG = "clips_catalog/catalog.json"
DEFAULT_MEDIA_ROOT = "/Users/donhoang/02_Cataloged"
DEFAULT_OUTPUT = (
    "~/Library/Application Support/Blackmagic Design/DaVinci Resolve/"
    "Fusion/Scripts/Utility/build_tennis_timeline.lua"
)
SAMPLE_SIZE = 20
FEATURE_FIELDS = (
    "players",
    "grand_slam",
    "year",
    "keywords",
    "tags",
    "actions",
    "framing",
    "setting",
    "court_surface",
    "format",
    "pacing",
)


def parse_args(argv=None):
    parser = argparse.ArgumentParser(
        description="Match script beats to catalog clips and generate a Resolve Lua timeline script."
    )
    parser.add_argument("--catalog", default=DEFAULT_CATALOG, help="Clip catalog JSON.")
    parser.add_argument("--script", required=True, help="UTF-8 .txt or .md script.")
    parser.add_argument(
        "--media-root",
        default=DEFAULT_MEDIA_ROOT,
        help=f"Root containing cataloged media (default: {DEFAULT_MEDIA_ROOT}).",
    )
    parser.add_argument(
        "--output",
        default=DEFAULT_OUTPUT,
        help=f"Generated Lua output path (default: {DEFAULT_OUTPUT}).",
    )
    selection = parser.add_mutually_exclusive_group()
    selection.add_argument(
        "--sample",
        nargs="?",
        const=SAMPLE_SIZE,
        type=int,
        metavar="COUNT",
        help=f"Use a deterministic subset of catalog clips (default count: {SAMPLE_SIZE}).",
    )
    selection.add_argument(
        "--all",
        action="store_true",
        help="Use every usable catalog clip as a candidate (the default).",
    )
    args = parser.parse_args(argv)
    if args.sample is not None and args.sample < 1:
        parser.error("--sample count must be at least 1.")
    if Path(args.script).suffix.lower() not in {".txt", ".md"}:
        parser.error("--script must be a .txt or .md file.")
    return args


def _record_value(record, metadata, key, default=None):
    if key in record:
        return record[key]
    return metadata.get(key, default)


def _text_values(value):
    if isinstance(value, str):
        return [value]
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return [str(value)]
    if isinstance(value, (list, tuple, set)):
        return [text for item in value for text in _text_values(item)]
    if isinstance(value, dict):
        return [text for item in value.values() for text in _text_values(item)]
    return []


def resolve_media_path(raw_path, media_root):
    """Resolve a catalog path within media_root, rejecting traversal and symlink escapes."""
    root = Path(media_root).expanduser().resolve()
    raw = Path(raw_path).expanduser()
    if raw.is_absolute():
        resolved = raw.resolve()
    else:
        posix_path = PurePosixPath(raw_path)
        if posix_path.is_absolute() or ".." in posix_path.parts:
            raise ValueError(f"unsafe relative media path: {raw_path}")
        parts = posix_path.parts
        if parts and parts[0] == "02_Cataloged":
            parts = parts[1:]
        if not parts:
            raise ValueError(f"media path does not name a file: {raw_path}")
        resolved = (root.joinpath(*parts)).resolve()
    try:
        resolved.relative_to(root)
    except ValueError as error:
        raise ValueError(f"media path escapes media root {root}: {raw_path}") from error
    return resolved


def _candidate_from_record(record, index, media_path):
    metadata = record.get("metadata")
    if not isinstance(metadata, dict):
        metadata = {}
    players = _record_value(record, metadata, "players", [])
    if isinstance(players, str):
        players = [players]
    if not isinstance(players, list):
        players = []

    text_fields = []
    for source in (record, metadata):
        for field in FEATURE_FIELDS:
            text_fields.extend(_text_values(source.get(field)))
    description = _record_value(record, metadata, "description", "")
    text_fields.extend(_text_values(description))
    text_fields.extend((record.get("clip_name", ""), media_path.name, media_path.as_posix()))

    raw_keywords = _record_value(record, metadata, "keywords", [])
    keywords = _text_values(raw_keywords)
    duration = record.get("duration_sec")
    if isinstance(duration, bool) or not isinstance(duration, (int, float)):
        duration = 1.0
    if not math.isfinite(float(duration)) or duration <= 0:
        duration = 1.0
    duration = float(duration)
    slam = _record_value(record, metadata, "grand_slam")
    year = _record_value(record, metadata, "year")
    candidate = {
        "clip_id": str(record.get("clip_id", f"clip-{index}")),
        "file_path": str(media_path),
        "relative_path": str(record.get("relative_path") or record.get("file_path") or media_path.name),
        "duration_sec": duration,
        "source_frames": max(1, round(duration * 24)),
        "description": str(description) if isinstance(description, str) else "",
        "keywords": keywords,
        "year": year if isinstance(year, int) and not isinstance(year, bool) else None,
        "grand_slam": slam if isinstance(slam, str) else None,
        "players": [str(player) for player in players if isinstance(player, str)],
    }
    scoring_record = {**record, "relative_path": str(media_path)}
    candidate["_scoring_candidate"], _ = _resolve_candidate(scoring_record, index, media_path.parent)
    feature_input = {
        "description": " ".join(text_fields),
        "keywords": [],
        "players": candidate["players"],
        "actions": _text_values(_record_value(record, metadata, "actions", [])),
        "year": candidate["year"],
        "grand_slam": candidate["grand_slam"],
    }
    candidate["features"] = clip_features(feature_input)
    return candidate


def load_candidates(catalog_path, media_root):
    catalog_path = Path(catalog_path).expanduser()
    try:
        catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    except FileNotFoundError as error:
        raise ValueError(f"Catalog file does not exist: {catalog_path}") from error
    except (OSError, json.JSONDecodeError) as error:
        raise ValueError(f"Could not read catalog {catalog_path}: {error}") from error
    if not isinstance(catalog, dict) or not isinstance(catalog.get("clips"), list):
        raise ValueError(f"{catalog_path} must be a JSON object with a 'clips' list.")
    root = Path(media_root).expanduser().resolve()
    if not root.is_dir():
        raise ValueError(f"Media root directory does not exist: {root}")

    candidates = []
    invalid = []
    seen_paths = set()
    for index, record in enumerate(catalog["clips"], 1):
        if not isinstance(record, dict):
            invalid.append(f"entry {index} is not an object")
            continue
        if record.get("discarded") is True:
            continue
        raw_path = record.get("relative_path") or record.get("file_path")
        clip_id = record.get("clip_id", index)
        if not isinstance(raw_path, str) or not raw_path.strip():
            invalid.append(f"entry {clip_id} has no relative_path/file_path")
            continue
        try:
            media_path = resolve_media_path(raw_path, root)
        except (OSError, ValueError) as error:
            invalid.append(f"entry {clip_id}: {error}")
            continue
        if not media_path.is_file():
            invalid.append(f"entry {clip_id} media file does not exist: {media_path}")
            continue
        if media_path in seen_paths:
            invalid.append(f"entry {clip_id} duplicates media path: {media_path}")
            continue
        seen_paths.add(media_path)
        candidates.append(_candidate_from_record(record, index, media_path))
    for item in invalid:
        print(f"warning: excluding unusable catalog clip: {item}", file=sys.stderr)
    if not candidates:
        raise ValueError(
            f"Catalog {catalog_path} contains no usable existing media files under {root}."
        )
    return candidates


def select_candidates(candidates, sample_count=None):
    if sample_count is None or sample_count >= len(candidates):
        return list(candidates)
    if sample_count < 1:
        raise ValueError("Sample count must be at least 1.")
    if sample_count == 1:
        return [candidates[0]]
    last_index = len(candidates) - 1
    indices = [
        math.floor(index * last_index / (sample_count - 1) + 0.5)
        for index in range(sample_count)
    ]
    return [candidates[index] for index in indices]


def parse_beats(script_text):
    beats = []
    sections = parse_script(script_text)
    for position, section in enumerate(sections):
        section_beats = []
        for line in section.text.splitlines():
            section_beats.extend(
                text.strip() for text in split_beats(line, group=False) if text.strip()
            )
        # Fragments on their own line still group with a neighboring beat,
        # except in the hook, where they may take their own quick cut.
        if position != 0:
            section_beats = group_fragments(section_beats)
        role = section_role(position, len(sections))
        for text in section_beats:
            beats.append({"section": section.name, "section_role": role, "text": text})
    if not beats:
        raise ValueError("The script contains no non-empty lines or beats.")
    return beats


def match_beats(beats, candidates):
    """1-3 untrimmed clips per beat; short combinations leave a gap entry."""
    if not candidates:
        raise ValueError("No usable catalog candidates are available.")
    usage = {}
    history = []
    matches = []
    by_path = {candidate["file_path"]: candidate for candidate in candidates}
    tracker = SubjectTracker()
    catalog_players = set()
    catalog_slams = set()
    for candidate in candidates:
        catalog_players |= {_normalize_slug(player) for player in candidate.get("players", [])}
        catalog_slams |= candidate["features"]["slams"]
    section_texts: dict[str, list[str]] = {}
    for beat in beats:
        section_texts.setdefault(beat["section"], []).append(beat["text"])
    current_section = None
    narration = 0.0
    planned = 0.0
    chart_run: list[dict] = []

    def flush_chart_run():
        # Consecutive chart beats merge into one placeholder gap.
        if not chart_run:
            return
        total = sum(item["placeholder"]["target_duration_sec"] for item in chart_run)
        first = chart_run[0]
        first["placeholder"]["target_duration_sec"] = total
        matches.append(first)
        chart_run.clear()

    for number, beat in enumerate(beats, 1):
        if beat["section"] != current_section:
            flush_chart_run()
            current_section = beat["section"]
            tracker.start_section(section_texts[current_section])
        subject = tracker.intended_subject(beat["text"])
        target = _target_duration_sec(beat["text"])
        available = max(0.5, target - (planned - narration))
        placeholder = detect_placeholder(
            beat["text"], catalog_players, catalog_slams, is_first_beat=number == 1,
        )
        if placeholder:
            entry = {
                "beat": beat, "clip": None, "intended_subject": subject,
                "visual_intent": visual_intent_for(beat["text"], placeholder[0], beat["section"]),
                "placeholder": {"kind": placeholder[0], "reason": placeholder[1],
                                "beat_index": number, "beat_text": beat["text"],
                                "target_duration_sec": available},
            }
            if placeholder[0] == "chart":
                chart_run.append(entry)
            else:
                flush_chart_run()
                matches.append(entry)
            narration += target
            planned += available
            continue
        flush_chart_run()
        query = "\n".join(part for part in (beat["section"], beat["text"]) if part)
        ranked = score_candidates(
            query, None, candidates, usage, subject=subject, history=history,
            is_hook=number == 1, section_text=beat["section"],
        )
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
            items, available, role=beat.get("section_role", "analysis"),
            subject=subject, beat_text=beat["text"],
            previous_clip_id=_history_clip_id(history[-1]) if history else None,
        )
        chosen = [by_path[item["candidate"]["_public"]["file_path"]]
                  for item in combination["items"]]
        for clip in chosen:
            usage[clip["file_path"]] = usage.get(clip["file_path"], 0) + 1
            history.append({"clip_id": clip["file_path"]})
            matches.append({
                "beat": beat, "clip": clip, "intended_subject": subject,
                "visual_intent": visual_intent_for(beat["text"], section_text=beat["section"]),
            })
        if combination["gap_sec"] > 0:
            matches.append({
                "beat": beat, "clip": None, "intended_subject": subject,
                "visual_intent": visual_intent_for(beat["text"], section_text=beat["section"]),
                "gap": {"duration_sec": combination["gap_sec"], "beat_text": beat["text"]},
            })
        narration += target
        planned += combination["total_duration_sec"] + combination["gap_sec"]
    flush_chart_run()
    return matches


def lua_quote(value):
    escaped = []
    for char in str(value):
        code = ord(char)
        if char == "\\":
            escaped.append("\\\\")
        elif char == '"':
            escaped.append('\\"')
        elif char == "\n":
            escaped.append("\\n")
        elif char == "\r":
            escaped.append("\\r")
        elif char == "\t":
            escaped.append("\\t")
        elif code < 32 or code == 127:
            escaped.append(f"\\{code:03d}")
        else:
            escaped.append(char)
    return '"' + "".join(escaped) + '"'


def render_lua(matches):
    def _duration(value, beat_text=None):
        if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
            return float(value)
        # Legacy rows may lack target_duration_sec; estimate from beat text
        # at the 162 wpm convention (see _target_duration_sec).
        return _target_duration_sec(beat_text) if beat_text else None

    def timing(match):
        # Clips are never trimmed: only the full source duration is recorded
        # (for cursor advance on failure); no target duration is emitted.
        clip = match["clip"]
        if clip.get("duration_sec") is not None:
            return f", sourceDuration = {clip['duration_sec']}"
        return ""

    def entry(match):
        gap = match.get("gap")
        if gap:
            # Short combination: empty space until the next beat.
            return "    { gap = %s, beat = %s }," % (
                gap["duration_sec"], lua_quote(gap.get("beat_text") or ""),
            )
        placeholder = match.get("placeholder")
        if placeholder:
            # Intentional empty slot: never a substitute clip. The Lua loop
            # advances its recordFrame cursor by targetDuration without
            # appending, leaving a timed blank gap on the video track for
            # Don's pre-planned graphic/manual footage.
            target = _duration(placeholder.get("target_duration_sec"),
                               placeholder.get("beat_text"))
            fields = f", targetDuration = {target}" if target is not None else ""
            label = placeholder.get("beat_text") or placeholder.get("reason") or ""
            return "    { placeholder = %s, beat = %s%s }," % (
                lua_quote(placeholder["kind"]), lua_quote(label), fields,
            )
        return "    { id = %s, path = %s%s }," % (
            lua_quote(match["clip"]["clip_id"]),
            lua_quote(match["clip"]["file_path"]),
            timing(match),
        )

    clips = "\n".join(entry(match) for match in matches)
    return f'''-- Generated by clips_catalog/generate_resolve_timeline.py.
-- Creates a new timeline in the currently open Resolve project; existing timelines are untouched.
local resolve = bmd.scriptapp("Resolve")
if not resolve then
    print("FAILED: DaVinci Resolve scripting API is unavailable")
    return
end

local projectManager = resolve:GetProjectManager()
local project = projectManager and projectManager:GetCurrentProject()
if not project then
    print("FAILED: no current Resolve project is open")
    return
end

local settings = {{
    timelineFrameRate = "24",
    timelineResolutionWidth = "1920",
    timelineResolutionHeight = "1080",
}}
for key, value in pairs(settings) do
    if not project:SetSetting(key, value) then
        print("FAILED: could not set project setting " .. key)
        return
    end
end

local pool = project:GetMediaPool()
if not pool then
    print("FAILED: current project has no media pool")
    return
end
local timelineName = "Tennis Script Timeline " .. os.date("%Y%m%d_%H%M%S")
local timeline = pool:CreateEmptyTimeline(timelineName)
if not timeline then
    print("FAILED: could not create a new timeline")
    return
end
if not project:SetCurrentTimeline(timeline) then
    print("FAILED: could not activate the new timeline")
    return
end

local clips = {{
{clips}
}}
-- Timed placement: recordFrame is an absolute timeline frame (timelines often
-- start at 01:00:00:00), so the cursor is based on GetStartFrame(), never 0.
-- Placeholder entries advance the cursor without appending, leaving a timed
-- blank gap on the video track sized to the beat.
local timelineFps = tonumber(project:GetSetting("timelineFrameRate")) or 24
if timelineFps <= 0 then timelineFps = 24 end
local cursor = timeline:GetStartFrame() or 0
local function advanceBy(seconds)
    if seconds and seconds > 0 then
        cursor = cursor + math.max(1, math.floor(seconds * timelineFps + 0.5))
    end
end
for _, clip in ipairs(clips) do
    if clip.gap then
        local gapFrames = math.max(1, math.floor(clip.gap * timelineFps + 0.5))
        print("GAP: blank space of " .. gapFrames .. " frames -- " .. clip.beat)
        cursor = cursor + gapFrames
    elseif clip.placeholder then
        local gapFrames = math.max(1, math.floor((clip.targetDuration or 1) * timelineFps + 0.5))
        print("PLACEHOLDER (" .. clip.placeholder .. "): blank gap of " .. gapFrames ..
              " frames for manual footage/graphic -- " .. clip.beat)
        cursor = cursor + gapFrames
    else
    local imported = pool:ImportMedia({{clip.path}})
    if not imported or not imported[1] then
        print("FAILED: import " .. clip.path)
        advanceBy(clip.sourceDuration)
    else
        -- Clips play in full; never trimmed to the beat.
        local appended = pool:AppendToTimeline({{mediaPoolItem = imported[1], recordFrame = cursor}})
        if not appended or (type(appended) == "table" and #appended == 0) then
            print("FAILED: append " .. clip.path)
            advanceBy(clip.sourceDuration)
        else
            local item = type(appended) == "table" and appended[1] or appended
            local itemEnd = item and item.GetEnd and item:GetEnd()
            if itemEnd and itemEnd > cursor then
                cursor = itemEnd
            else
                advanceBy(clip.sourceDuration)
            end
        end
    end
    end
end
'''


def default_output_path():
    return Path(DEFAULT_OUTPUT).expanduser()


def main(argv=None):
    try:
        args = parse_args(argv)
        catalog_path = Path(args.catalog).expanduser()
        media_root = Path(args.media_root).expanduser()
        script_path = Path(args.script).expanduser()
        try:
            script_text = script_path.read_text(encoding="utf-8")
        except FileNotFoundError as error:
            raise ValueError(f"Script file does not exist: {script_path}") from error
        beats = parse_beats(script_text)
        candidates = load_candidates(catalog_path, media_root)
        selected = select_candidates(candidates, args.sample)
        matches = match_beats(beats, selected)
        output_path = Path(args.output).expanduser()
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(render_lua(matches), encoding="utf-8")
        unique_clips = len({match["clip"]["file_path"] for match in matches if match.get("clip")})
        placeholders = [match for match in matches if match.get("placeholder")]
        if placeholders:
            print(
                "Placeholders needing manual footage: "
                + ", ".join(
                    f"beat {match['placeholder']['beat_index']} ({match['placeholder']['kind']})"
                    for match in placeholders
                )
            )
        mode = f"sample of {len(selected)}/{len(candidates)} catalog clips" if args.sample else "full catalog"
        print(
            f"Matched {len(matches)} script beat(s) using {unique_clips} unique clip(s) "
            f"from the {mode}; wrote {output_path}"
        )
        return 0
    except (OSError, RuntimeError, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
