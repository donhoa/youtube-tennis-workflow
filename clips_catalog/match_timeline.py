#!/usr/bin/env python3
"""Match scripted voiceover beats to local tennis clips and export FCPXML."""

import argparse
import importlib
import json
import math
import os
import re
import subprocess
import sys
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional


DEFAULT_CATALOG = "clips_catalog/catalog.json"
PLAYER_ALIASES = {
    "sinner": "jannik-sinner",
    "alcaraz": "carlos-alcaraz",
    "djokovic": "novak-djokovic",
    "zverev": "alexander-zverev",
    "nadal": "rafael-nadal",
    "federer": "roger-federer",
    "fritz": "taylor-fritz",
    "mensik": "jakub-mensik",
    "medvedev": "daniil-medvedev",
    "rublev": "andrey-rublev",
    "tsitsipas": "stefanos-tsitsipas",
    "ruud": "casper-ruud",
    "draper": "jack-draper",
    "shelton": "ben-shelton",
    "tiafoe": "frances-tiafoe",
    "de-minaur": "alex-de-minaur",
    "deminaur": "alex-de-minaur",
    "musetti": "lorenzo-musetti",
    "rune": "holger-rune",
    "fonseca": "joao-fonseca",
    "swiatek": "iga-swiatek",
    "sabalenka": "aryna-sabalenka",
    "gauff": "coco-gauff",
    "rybakina": "elena-rybakina",
}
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
        description="Match script beats to catalog clips and export a Resolve FCPXML timeline."
    )
    parser.add_argument("--catalog", default=DEFAULT_CATALOG, help=f"Clip catalog JSON (default: {DEFAULT_CATALOG}).")
    parser.add_argument("--script", required=True, help="UTF-8 .txt or .md section/block script.")
    parser.add_argument("--audio-dir", required=True, help="Directory containing section WAV voiceovers.")
    parser.add_argument("--output-fcpxml", default="draft_timeline.fcpxml", help="FCPXML output path.")
    parser.add_argument("--output-shotlist", default="shot_list.md", help="Markdown shot-list output path.")
    parser.add_argument("--draft-json", default="draft_matches.json", help="Machine-readable matching plan path.")
    parser.add_argument("--review", action="store_true", help="Ask a configured reviewer to review each beat.")
    parser.add_argument("--reviewer-model", help="Reviewer model ID, passed to the configured provider hook.")
    parser.add_argument("--fps", type=int, default=24, help="Timeline frame rate (positive integer, default: 24).")
    parser.add_argument(
        "--include-audio",
        action="store_true",
        help="Add section WAV voiceovers as connected audio clips in the FCPXML.",
    )
    args = parser.parse_args(argv)
    if args.fps <= 0:
        parser.error("--fps must be a positive integer.")
    if Path(args.script).suffix.lower() not in {".txt", ".md"}:
        parser.error("--script must be a .txt or .md file.")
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


def split_beats(text: str) -> list[str]:
    protected = re.sub(
        r"\bu\.\s*s\.",
        lambda match: match.group(0).replace(".", "\ue000"),
        text,
        flags=re.IGNORECASE,
    )
    beats = [
        part.replace("\ue000", ".").strip()
        for part in BEAT_SPLIT.split(protected)
        if part.strip()
    ]
    return beats or [text.strip()]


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
        raw_path = record.get("relative_path") or record.get("file_path")
        if not isinstance(raw_path, str) or not raw_path.strip():
            invalid.append(f"entry {record.get('clip_id', index)} has no relative_path/file_path")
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
        }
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
    return PLAYER_ALIASES.get(slug, slug)


def _known_entities(text: str) -> set[str]:
    lowered = text.casefold()
    found = set()
    aliases = sorted(PLAYER_ALIASES.items(), key=lambda item: -len(item[0]))
    for alias, full_name in aliases:
        if re.search(rf"(?<![a-z]){re.escape(alias)}(?![a-z])", lowered):
            found.add(full_name)
    return found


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
    for player in clip.get("players", []):
        features["entities"].add(_normalize_slug(player))
    if clip.get("year"):
        features["years"].add(clip["year"])
    if clip.get("grand_slam"):
        features["slams"].add(clip["grand_slam"])
    return features


def beat_features(text: str) -> dict:
    return _text_features(text)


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
    if features["entities"] & candidate["entities"]:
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
    if clip["duration_sec"] >= clip.get("target_duration_sec", 0):
        reasons.append("clip has enough source duration")
    else:
        reasons.append("source clip will repeat to cover the beat")
    if fallback:
        reasons.append("general tennis/cinematic fallback")
    if repeat_penalty:
        reasons.append("repeat penalized while unused clips remain")
    return reasons or ["best available semantic and duration fit"]


def score_candidates(text: str, target_duration_sec: float, clips: list[dict], usage: dict) -> list[dict]:
    features = beat_features(text)
    unused_exists = any(usage.get(clip["file_path"], 0) == 0 for clip in clips)
    raw_scores = []
    for clip in clips:
        candidate = clip["features"]
        score = 0.0
        common_entities = features["entities"] & candidate["entities"]
        common_slams = features["slams"] & candidate["slams"]
        common_years = features["years"] & candidate["years"]
        common_actions = features["actions"] & candidate["actions"]
        common_cues = features["cues"] & candidate["cues"]
        score += 12 * len(common_entities)
        score += 8 * len(common_slams)
        score += 6 * len(common_years)
        score += 3 * len(common_actions)
        score += 2 * len(common_cues)
        shared_tokens = features["tokens"] & candidate["tokens"]
        score += min(8, len(shared_tokens) * 1.5)
        if common_years == set() and features["years"] and candidate["years"]:
            score -= min(5, min(abs(a - b) for a in features["years"] for b in candidate["years"]) / 5)
        if common_slams == set() and features["slams"] and candidate["slams"]:
            score -= 3
        clip["target_duration_sec"] = target_duration_sec
        if clip["duration_sec"] >= target_duration_sec:
            score += 4
        else:
            score -= min(5, (target_duration_sec - clip["duration_sec"]) / max(clip["duration_sec"], 0.1))
        is_general = any(
            cue in candidate["cues"] for cue in ("cinematic", "hero-shot", "court-clay", "court-grass", "court-hard")
        ) or bool(candidate["actions"])
        fallback = score < 2 and is_general
        if fallback:
            score += 2
        repeated = usage.get(clip["file_path"], 0) > 0 and unused_exists
        if repeated:
            score -= 30
        raw_scores.append((score, clip, repeated, fallback))
    raw_scores.sort(key=lambda item: (-item[0], item[1]["file_path"]))
    result = []
    for score, clip, repeated, fallback in raw_scores:
        result.append({
            "file_path": clip["file_path"],
            "duration_sec": clip["duration_sec"],
            "description": clip["description"],
            "keywords": clip["keywords"],
            "year": clip["year"],
            "grand_slam": clip["grand_slam"],
            "source_frames": clip["source_frames"],
            "score": round(score, 3),
            "rationale": _rationale(features, clip, repeated, fallback),
            "context": {
                "matched_entities": sorted(features["entities"] & clip["features"]["entities"]),
                "matched_years": sorted(features["years"] & clip["features"]["years"]),
                "matched_grand_slams": sorted(features["slams"] & clip["features"]["slams"]),
                "matched_actions": sorted(features["actions"] & clip["features"]["actions"]),
            },
            "_repeat_penalty": repeated,
            "_fallback": fallback,
        })
    return result


def _public_candidate(candidate: dict) -> dict:
    return {key: value for key, value in candidate.items() if not key.startswith("_")}


def match_beats(sections: list[Section], clips: list[dict], fps: int) -> tuple[list[dict], int]:
    beats = []
    timeline_frame = 0
    usage: dict[str, int] = {}
    for section in sections:
        section_beats = split_beats(section.text)
        frame_lengths = allocate_frames(section_beats, section.audio_duration_sec, fps)
        section_start = timeline_frame
        for index, (text, frame_length) in enumerate(zip(section_beats, frame_lengths), 1):
            target_duration = frame_length / fps
            ranked = score_candidates(text, target_duration, clips, usage)
            chosen = ranked[0]
            usage[chosen["file_path"]] = usage.get(chosen["file_path"], 0) + 1
            source_frames = next(
                item["source_frames"] for item in clips if item["file_path"] == chosen["file_path"]
            )
            full_segments, remainder = divmod(frame_length, source_frames)
            segments = [{"in_frame": 0, "duration_frames": source_frames} for _ in range(full_segments)]
            if remainder:
                segments.append({"in_frame": 0, "duration_frames": remainder})
            if not segments:
                segments = [{"in_frame": 0, "duration_frames": frame_length}]
            start = timeline_frame
            timeline_frame += frame_length
            beats.append({
                "beat_id": f"{section.section_id}-beat-{index:03d}",
                "section_id": section.section_id,
                "section_name": section.name,
                "audio_path": str(section.audio_path),
                "script_text": text,
                "duration_frames": frame_length,
                "duration_sec": target_duration,
                "start_frame": start,
                "end_frame": timeline_frame,
                "start_sec": start / fps,
                "end_sec": timeline_frame / fps,
                "chosen": _public_candidate(chosen),
                "in_sec": 0,
                "out_sec": min(frame_length, source_frames) / fps,
                "source_frames": source_frames,
                "segments": segments,
                "runner_ups": [_public_candidate(candidate) for candidate in ranked[1:4]],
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
        "chosen": _public_candidate(beat["chosen"]),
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
    beat["out_sec"] = min(beat["duration_sec"], beat["chosen"]["duration_sec"])
    beat["source_frames"] = beat["chosen"]["source_frames"]
    full_segments, remainder = divmod(beat["duration_frames"], beat["source_frames"])
    beat["segments"] = [
        *[{"in_frame": 0, "duration_frames": beat["source_frames"]} for _ in range(full_segments)],
        *([{"in_frame": 0, "duration_frames": remainder}] if remainder else []),
    ]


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
    media_specs = [(beat["chosen"]["file_path"], False) for beat in beats]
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
                        (beat["chosen"]["duration_sec"] for beat in beats if beat["chosen"]["file_path"] == path),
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
    for beat in beats:
        offset = beat["start_frame"]
        remaining = beat["duration_frames"]
        while remaining:
            segment_frames = min(beat["source_frames"], remaining)
            ET.SubElement(timeline, "asset-clip", {
                "name": Path(beat["chosen"]["file_path"]).name,
                "ref": asset_ids[(beat["chosen"]["file_path"], False)],
                "lane": "1",
                "offset": _time(offset, fps),
                "start": "0s",
                "duration": _time(segment_frames, fps),
            })
            offset += segment_frames
            remaining -= segment_frames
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
    lines.append("")
    for beat in beats:
        lines.extend([
            f"## {beat['beat_id']} · {beat['start_sec']:.3f}s–{beat['end_sec']:.3f}s",
            "",
            f"**Script:** {beat['script_text']}",
            f"**Chosen clip:** `{beat['chosen']['file_path']}` "
            f"({beat['duration_sec']:.3f}s; source in/out {beat['in_sec']:.3f}–{beat['out_sec']:.3f}s)",
        ])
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
    }, sections


def main(argv=None, reviewer_provider=None) -> int:
    try:
        args = parse_args(argv)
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
    except (OSError, RuntimeError, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
