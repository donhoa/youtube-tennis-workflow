#!/usr/bin/env python3
"""Catalog raw tennis clips with Gemini and export Resolve metadata."""

import argparse
import csv
import hashlib
import json
import math
import os
import random
import re
import shutil
import subprocess
import time
from enum import Enum
from pathlib import Path
from typing import List, Optional

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator


MODEL = "gemini-3.5-flash-lite"
CSV_HEADERS = ["Clip Name", "Keywords", "Description", "Duration (s)", "Year"]
VIDEO_EXTENSIONS = {".avi", ".m4v", ".mkv", ".mov", ".mp4", ".mpeg", ".mpg", ".webm"}
CLIP_ID_PATTERN = re.compile(r"^TEN-(\d{6})$")
PLAYER_NAME_PATTERN = re.compile(r"^[a-z0-9]+(?:[ -][a-z0-9]+)*$")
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


class Pacing(str, Enum):
    FAST = "fast-pace"
    MEDIUM = "medium-pace"
    CALM = "calm-pace"


class ClipFormat(str, Enum):
    SINGLE_SHOT = "single-shot"
    SLOWMO = "slowmo"
    REALTIME = "realtime"


class Framing(str, Enum):
    WIDE = "wide-shot"
    MEDIUM = "medium-shot"
    CLOSE_UP = "close-up"
    CLEAN_SPACE = "clean-space"
    SCOREBUG_HEAVY = "scorebug-heavy"


class CourtSurface(str, Enum):
    CLAY = "court-clay"
    GRASS = "court-grass"
    HARD = "court-hard"
    INDOOR = "court-indoor"
    OUTDOOR = "court-outdoor"


class Setting(str, Enum):
    GRAND_SLAM = "grand-slam"
    MASTERS_1000 = "masters-1000"
    PRESS_ROOM = "press-room"
    ON_COURT = "on-court"
    TUNNEL = "tunnel"


class Action(str, Enum):
    FOREHAND = "shot-forehand"
    BACKHAND = "shot-backhand"
    SERVE = "shot-serve"
    RETURN = "shot-return"
    DROP_SHOT = "shot-drop-shot"
    VOLLEY = "shot-volley"
    RALLY = "rally"
    CELEBRATION = "celebration"
    FRUSTRATION = "frustration"
    TROPHY = "trophy"
    HANDSHAKE = "handshake"
    INTERVIEW = "interview"


class Confidence(str, Enum):
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


class GrandSlam(str, Enum):
    AUSTRALIAN_OPEN = "slam-australian-open"
    FRENCH_OPEN = "slam-french-open"
    WIMBLEDON = "slam-wimbledon"
    US_OPEN = "slam-us-open"


class GeminiClipAnalysis(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    is_quick_cuts: bool = Field(description="Whether the clip uses quick cuts.")
    pacing: Pacing
    format: ClipFormat
    cinematic: bool
    hero_shot: bool
    grand_slam: Optional[GrandSlam] = Field(
        default=None,
        description="Specific Grand Slam tournament (Australian Open, French Open / Roland Garros, Wimbledon, or US Open) if clearly identifiable from court branding, backdrops, towels, or scorebugs; otherwise null.",
    )
    year: Optional[int] = Field(
        default=None,
        ge=1950,
        le=2100,
        description="Four-digit year only if clearly visible on screen, scorebug, court backdrop, or graphics; otherwise null.",
    )
    framing: list[Framing]
    players: list[str] = Field(
        description="Full lowercase player names, for example 'jannik sinner' or 'carlos alcaraz'."
    )
    court_surface: list[CourtSurface]
    setting: list[Setting]
    actions: list[Action]
    description: str = Field(
        min_length=1,
        description=(
            "One or two sentences describing only visible content, for matching "
            "scripts to clips. Explicitly name every player identified in players; "
            "use generic phrasing only when players is empty. Say 'return of serve' "
            "when shot-return applies."
        ),
    )
    confidence: Confidence
    needs_review: bool

    @field_validator("players")
    @classmethod
    def player_names_are_lowercase(cls, players: list[str]) -> list[str]:
        for player in players:
            if not PLAYER_NAME_PATTERN.fullmatch(player):
                raise ValueError("players must be lowercase names using letters, digits, spaces, and hyphens")
        return players

    @model_validator(mode="after")
    def description_matches_actions(self):
        sentences = re.findall(r"[.!?](?=[\"')\]]*(?:\s|$))", self.description.strip())
        if not 1 <= len(sentences) <= 2:
            raise ValueError("description must contain one or two sentences")
        if Action.RETURN in self.actions and "return of serve" not in self.description.lower():
            raise ValueError("description must include 'return of serve' when shot-return applies")
        return self


ClipMetadata = GeminiClipAnalysis


def normalize_player_slug(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.strip().lower()).strip("-")
    return PLAYER_ALIASES.get(slug, slug)


def parse_analysis(data: dict) -> GeminiClipAnalysis:
    """Validate Gemini output, repairing a description that omits the required 'return of serve'."""
    if (
        isinstance(data, dict)
        and isinstance(data.get("description"), str)
        and "shot-return" in (data.get("actions") or [])
        and "return of serve" not in data["description"].lower()
    ):
        data = {**data, "description": f"Return of serve: {data['description'].strip()}"}
    return GeminiClipAnalysis.model_validate_json(json.dumps(data))


def gemini_response_schema() -> dict:
    """Strip Gemini's unsupported keyword while keeping Pydantic validation strict."""
    schema = GeminiClipAnalysis.model_json_schema()

    def remove_additional_properties(value):
        if isinstance(value, dict):
            value.pop("additionalProperties", None)
            for child in value.values():
                remove_additional_properties(child)
        elif isinstance(value, list):
            for child in value:
                remove_additional_properties(child)

    remove_additional_properties(schema)
    return schema


TAGGING_PROMPT = """Analyze this tennis video using only visible content. Do not infer audio, rights,
watermarks, resolution, or other technical video properties.

Return metadata matching the supplied schema exactly. In players, use full lowercase player names,
for example "jannik sinner", "carlos alcaraz", and "novak djokovic".
In the one- or two-sentence description, explicitly name every player identified in players.
Use generic phrasing only when players is empty; do not omit an identified player's name.
When the tournament is clearly identifiable from visual cues such as court branding, backdrops,
towels, or scorebugs, detect the specific Grand Slam: Australian Open, French Open / Roland Garros,
Wimbledon, or US Open. Return grand_slam null when the tournament is uncertain or is not a Grand Slam.
Set year only when a four-digit year is explicitly visible or unmistakable in on-screen text, a
scorebug, court backdrop, or graphics. Return year null when it is uncertain or not shown.
The description must be one or two concise visual sentences that help match a script to the clip.
When the shot-return action applies, include the exact phrase "return of serve" in the description.
Use empty lists when a list field has no confidently applicable values. Set needs_review true and
confidence low when important details are uncertain. Do not add fields outside the schema.
"""


DEFAULT_BATCH_SIZE = 50


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Catalog raw tennis clips with Gemini and export DaVinci Resolve metadata."
    )
    parser.add_argument(
        "--library-dir",
        required=True,
        type=Path,
        help="Library root containing 01_Unprocessed/, 02_Cataloged/, catalog.json, and metadata.csv.",
    )
    parser.add_argument("--model", default=MODEL, help=f"Gemini model (default: {MODEL}).")
    parser.add_argument("--pause", type=float, default=1.5, help="Seconds to pause between clips (default: 1.5).")
    parser.add_argument(
        "--max-retries",
        type=int,
        default=6,
        help="Retries after transient Gemini errors (default: 6).",
    )
    parser.add_argument(
        "--batch-size",
        type=int,
        default=DEFAULT_BATCH_SIZE,
        help=(
            f"Maximum clips to tag per run (default: {DEFAULT_BATCH_SIZE}; 0 = no limit). "
            "Ignored by --sync-only."
        ),
    )
    parser.add_argument(
        "--sync-only",
        action="store_true",
        help="Skip Gemini and regenerate metadata.csv from catalog.json.",
    )
    parser.add_argument(
        "--force-durations",
        action="store_true",
        help="Recompute existing duration_sec values using ffprobe.",
    )
    args = parser.parse_args()
    if args.pause < 0:
        parser.error("--pause must be zero or greater")
    if args.max_retries < 0:
        parser.error("--max-retries must be zero or greater")
    if args.batch_size < 0:
        parser.error("--batch-size must be zero or greater")
    return args


def get_clip_duration_sec(file_path: Path) -> Optional[float]:
    try:
        result = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "default=noprint_wrappers=1:nokey=1",
                str(file_path),
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        if not isinstance(result.stdout, str):
            return None
        duration = float(result.stdout.strip())
        if not math.isfinite(duration) or duration < 0:
            return None
        return round(duration, 2)
    except (OSError, subprocess.SubprocessError, TypeError, ValueError):
        return None


def is_valid_duration(value) -> bool:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return False
    try:
        return math.isfinite(value) and value >= 0
    except OverflowError:
        return False


def is_valid_year(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and 1950 <= value <= 2100


def year_for_record(rec: dict) -> Optional[int]:
    year = rec.get("year")
    metadata = rec.get("metadata")
    if year is None and isinstance(metadata, dict):
        year = metadata.get("year")
    if year is not None and not is_valid_year(year):
        raise ValueError(
            f"Catalog entry {rec.get('clip_id', '<unknown>')} has invalid year; "
            "expected an integer from 1950 to 2100 or null."
        )
    return year


def populate_clip_durations(catalog: dict, library_dir: Path, force: bool = False) -> bool:
    changed = False
    for rec in catalog["clips"]:
        if not isinstance(rec, dict):
            raise ValueError("Every catalog entry must be a JSON object.")
        if rec.get("discarded") is True:
            continue
        if not force and is_valid_duration(rec.get("duration_sec")):
            continue
        relative_path = rec.get("relative_path")
        if not isinstance(relative_path, str) or not relative_path:
            continue
        duration = get_clip_duration_sec(library_dir / relative_path)
        if duration is None and is_valid_duration(rec.get("duration_sec")):
            continue
        if rec.get("duration_sec") != duration or "duration_sec" not in rec:
            rec["duration_sec"] = duration
            changed = True
    return changed


def is_transient_error(error: Exception) -> bool:
    status = getattr(error, "status_code", None)
    if status is None:
        status = getattr(error, "code", None)
    try:
        status_code = int(status)
    except (TypeError, ValueError):
        status_code = None
    if status_code == 429 or (status_code is not None and 500 <= status_code <= 599):
        return True

    message = f"{type(error).__name__} {error}".lower()
    if "resource_exhausted" in message or "429" in message:
        return True
    if re.search(r"\b5\d\d\b", message):
        return True
    return any(token in message for token in ("timeout", "timed out", "deadline exceeded"))


def call_with_retry(operation, max_retries: int):
    for retry_number in range(max_retries + 1):
        try:
            return operation()
        except Exception as error:
            if not is_transient_error(error) or retry_number >= max_retries:
                raise
            ceiling = min(90.0, 3.0 * (2**retry_number))
            delay = min(90.0, random.uniform(ceiling * 0.5, ceiling * 1.5))
            print(
                f"Transient Gemini error ({error}); retrying in {delay:.1f}s "
                f"({retry_number + 1}/{max_retries}).",
                flush=True,
            )
            time.sleep(delay)


def create_client():
    if not os.environ.get("GEMINI_API_KEY"):
        raise RuntimeError("GEMINI_API_KEY is not set; export it before processing clips.")
    try:
        from google import genai
    except ImportError as error:
        raise RuntimeError("google-genai is not installed; run pip install -r clips_catalog/requirements.txt.") from error
    return genai.Client()


def analyze_clip(client, clip_path: Path, model: str, max_retries: int) -> GeminiClipAnalysis:
    from google.genai import types

    uploaded_file = call_with_retry(
        lambda: client.files.upload(file=str(clip_path)),
        max_retries,
    )
    try:
        state = getattr(uploaded_file.state, "name", str(uploaded_file.state)).upper()
        while state == "PROCESSING":
            time.sleep(1)
            uploaded_file = call_with_retry(
                lambda: client.files.get(name=uploaded_file.name),
                max_retries,
            )
            state = getattr(uploaded_file.state, "name", str(uploaded_file.state)).upper()
        if state == "FAILED":
            raise RuntimeError(
                f"Gemini could not process {clip_path.name}: "
                f"{getattr(uploaded_file, 'error', 'unknown processing error')}"
            )

        response = call_with_retry(
            lambda: client.models.generate_content(
                model=model,
                contents=[uploaded_file, TAGGING_PROMPT],
                config=types.GenerateContentConfig(
                    response_mime_type="application/json",
                    response_schema=gemini_response_schema(),
                    temperature=0.1,
                ),
            ),
            max_retries,
        )
        if getattr(response, "parsed", None) is not None:
            parsed = response.parsed
            if isinstance(parsed, GeminiClipAnalysis):
                return parsed
            return parse_analysis(parsed)
        if not getattr(response, "text", None):
            raise RuntimeError(f"Gemini returned no structured response for {clip_path.name}.")
        try:
            return parse_analysis(json.loads(response.text))
        except json.JSONDecodeError:
            return GeminiClipAnalysis.model_validate_json(response.text)
    finally:
        try:
            call_with_retry(
                lambda: client.files.delete(name=uploaded_file.name),
                max_retries,
            )
        except Exception as error:
            print(f"Warning: could not delete Gemini upload {uploaded_file.name}: {error}", flush=True)


def load_catalog(catalog_path: Path) -> dict:
    if not catalog_path.exists():
        return {"version": 1, "clips": []}
    try:
        catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise RuntimeError(f"Could not read catalog {catalog_path}: {error}") from error
    if not isinstance(catalog, dict) or not isinstance(catalog.get("clips"), list):
        raise ValueError(f"{catalog_path} must be a JSON object with a 'clips' list.")
    return catalog


def atomic_write_json(path: Path, data: dict) -> None:
    temp_path = path.with_name(f"{path.name}.{random.getrandbits(64):016x}.tmp")
    created = False
    try:
        with temp_path.open("x", encoding="utf-8", newline="\n") as file:
            created = True
            json.dump(data, file, ensure_ascii=False, indent=2)
            file.write("\n")
        temp_path.replace(path)
    except OSError:
        if created and temp_path.exists():
            temp_path.unlink()
        raise


def metadata_for(entry: dict) -> GeminiClipAnalysis:
    metadata = entry.get("metadata")
    if not isinstance(metadata, dict):
        raise ValueError(f"Catalog entry {entry.get('clip_id', '<unknown>')} has no metadata object.")
    try:
        return GeminiClipAnalysis.model_validate_json(json.dumps(metadata))
    except Exception as error:
        raise ValueError(f"Invalid metadata for {entry.get('clip_id', '<unknown>')}: {error}") from error


def enum_value(value) -> Optional[str]:
    if value is None:
        return None
    return getattr(value, "value", value if isinstance(value, str) else None)


def build_keywords(analysis: GeminiClipAnalysis) -> List[str]:
    if isinstance(analysis, dict):
        analysis = GeminiClipAnalysis.model_validate_json(json.dumps(analysis))
    keywords: list[str] = []
    if analysis.is_quick_cuts:
        keywords.append("quick-cuts")
    keywords.append(analysis.pacing.value)
    keywords.append(analysis.format.value)
    if analysis.cinematic:
        keywords.append("cinematic")
    if analysis.hero_shot:
        keywords.append("hero-shot")
    if analysis.year is not None:
        keywords.append(f"year-{analysis.year}")
    keywords.extend(f"player-{normalize_player_slug(player)}" for player in analysis.players)
    keywords.extend(surface.value for surface in analysis.court_surface)
    keywords.extend(setting.value for setting in analysis.setting)
    if analysis.grand_slam is not None:
        keywords.append(analysis.grand_slam.value)
    keywords.extend(framing.value for framing in analysis.framing)
    keywords.extend(action.value for action in analysis.actions)
    return list(dict.fromkeys(keywords))


def rebuild_keywords_from_record(rec: dict) -> List[str]:
    metadata = rec.get("metadata")
    if not isinstance(metadata, dict):
        metadata = {}

    keywords: list[str] = []
    if rec.get("is_quick_cuts", metadata.get("is_quick_cuts")) is True:
        keywords.append("quick-cuts")

    for key in ("pacing", "format"):
        value = rec.get(key, metadata.get(key))
        value = enum_value(value)
        if value:
            keywords.append(value)

    if rec.get("cinematic", metadata.get("cinematic")) is True:
        keywords.append("cinematic")
    if rec.get("hero_shot", metadata.get("hero_shot")) is True:
        keywords.append("hero-shot")

    year = year_for_record(rec)
    if year is not None:
        keywords.append(f"year-{year}")

    players = rec.get("players", metadata.get("players", []))
    if isinstance(players, list):
        keywords.extend(
            f"player-{normalize_player_slug(player)}"
            for player in players
            if isinstance(player, str)
        )

    for key in ("court_surface", "setting"):
        values = rec.get(key, metadata.get(key, []))
        if isinstance(values, list):
            keywords.extend(value for item in values if (value := enum_value(item)))

    grand_slam = rec.get("grand_slam")
    if grand_slam is None:
        grand_slam = metadata.get("grand_slam")
    grand_slam_value = enum_value(grand_slam)
    if grand_slam_value:
        keywords.append(grand_slam_value)

    for key in ("framing", "actions"):
        values = rec.get(key, metadata.get(key, []))
        if isinstance(values, list):
            keywords.extend(value for item in values if (value := enum_value(item)))

    content_tags = rec.get("content_tags")
    if isinstance(content_tags, list):
        keywords.extend(tag for tag in content_tags if isinstance(tag, str) and tag)

    return list(dict.fromkeys(keywords))


def keywords_for(metadata: GeminiClipAnalysis) -> str:
    return ", ".join(build_keywords(metadata))


def export_metadata(catalog: dict, csv_path: Path) -> None:
    rows = []
    for entry in catalog["clips"]:
        if not isinstance(entry, dict):
            raise ValueError("Every catalog entry must be a JSON object.")
        if entry.get("discarded") is True:
            continue
        metadata = metadata_for(entry)
        clip_name = entry.get("clip_name")
        if not isinstance(clip_name, str) or not clip_name:
            raise ValueError(f"Catalog entry {entry.get('clip_id', '<unknown>')} is missing clip_name.")
        year = year_for_record(entry)
        record_keywords = entry.get("keywords")
        keywords = (
            ", ".join(keyword for keyword in record_keywords if isinstance(keyword, str))
            if isinstance(record_keywords, list)
            else ", ".join(rebuild_keywords_from_record(entry))
        )
        rows.append(
            {
                "Clip Name": clip_name,
                "Keywords": keywords,
                "Description": metadata.description,
                "Duration (s)": (
                    entry.get("duration_sec")
                    if is_valid_duration(entry.get("duration_sec"))
                    else ""
                ),
                "Year": year if year is not None else "",
            }
        )
    with csv_path.open("w", encoding="utf-8", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=CSV_HEADERS, extrasaction="raise")
        writer.writeheader()
        writer.writerows(rows)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as file:
        for block in iter(lambda: file.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def next_clip_id(clips: list[dict]) -> str:
    highest = 0
    for entry in clips:
        clip_id = entry.get("clip_id") if isinstance(entry, dict) else None
        match = CLIP_ID_PATTERN.fullmatch(clip_id) if isinstance(clip_id, str) else None
        if match:
            highest = max(highest, int(match.group(1)))
    return f"TEN-{highest + 1:06d}"


def copy_without_overwrite(source: Path, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    created = False
    try:
        with source.open("rb") as source_file, destination.open("xb") as destination_file:
            created = True
            shutil.copyfileobj(source_file, destination_file)
        shutil.copystat(source, destination)
    except Exception:
        if created and destination.exists():
            destination.unlink()
        raise


def process_library(
    library_dir: Path,
    model: str,
    pause: float,
    max_retries: int,
    force_durations: bool = False,
    batch_size: int = 0,
) -> None:
    """Tag clips from 01_Unprocessed; batch_size 0 means no limit."""
    unprocessed_dir = library_dir / "01_Unprocessed"
    cataloged_dir = library_dir / "02_Cataloged"
    unprocessed_dir.mkdir(parents=True, exist_ok=True)
    cataloged_dir.mkdir(parents=True, exist_ok=True)
    catalog_path = library_dir / "catalog.json"
    csv_path = library_dir / "metadata.csv"
    catalog = load_catalog(catalog_path)
    if not catalog_path.exists():
        atomic_write_json(catalog_path, catalog)

    video_files = sorted(
        path for path in unprocessed_dir.iterdir()
        if path.is_file() and path.suffix.lower() in VIDEO_EXTENSIONS
    )
    if not video_files:
        if populate_clip_durations(catalog, library_dir, force=force_durations):
            atomic_write_json(catalog_path, catalog)
        export_metadata(catalog, csv_path)
        print(f"No unprocessed video clips found. Metadata synced to {csv_path}.")
        return

    client = create_client()

    total_unprocessed = len(video_files)
    if batch_size:
        video_files = video_files[:batch_size]
        print(f"Batch size {batch_size}: tagging {len(video_files)} of {total_unprocessed} clips.")

    failed: list[str] = []
    for index, clip_path in enumerate(video_files, start=1):
        print(f"[{index}/{len(video_files)}] Analyzing {clip_path.name}...", flush=True)
        file_hash = sha256_file(clip_path)

        try:
            metadata = analyze_clip(client, clip_path, model, max_retries)
        except ValidationError as error:
            failed.append(clip_path.name)
            print(f"Skipping {clip_path.name}: Gemini output failed validation: {error}", flush=True)
            continue
        metadata = metadata.model_copy(
            update={"players": [normalize_player_slug(player) for player in metadata.players]}
        )
        clip_id = next_clip_id(catalog["clips"])
        clip_name = f"{clip_id}_{clip_path.name}"
        player_folder = metadata.players[0] if metadata.players else "_unassigned"
        destination = cataloged_dir / player_folder / clip_name
        if destination.exists():
            raise FileExistsError(f"Refusing to overwrite existing clip: {destination}")

        copy_without_overwrite(clip_path, destination)
        relative_path = destination.relative_to(library_dir).as_posix()
        record = {
            "clip_id": clip_id,
            "original_name": clip_path.name,
            "clip_name": clip_name,
            "sha256": file_hash,
            "relative_path": relative_path,
            "grand_slam": metadata.grand_slam.value if metadata.grand_slam else None,
            "year": metadata.year,
            "keywords": [],
            "metadata": metadata.model_dump(mode="json"),
        }
        record["keywords"] = rebuild_keywords_from_record(record)
        catalog["clips"].append(record)
        try:
            atomic_write_json(catalog_path, catalog)
        except Exception:
            destination.unlink()
            raise
        clip_path.unlink()
        export_metadata(catalog, csv_path)
        print(f"Cataloged as {clip_id}: {relative_path}", flush=True)
        if index < len(video_files) and pause:
            time.sleep(pause)

    if populate_clip_durations(catalog, library_dir, force=force_durations):
        atomic_write_json(catalog_path, catalog)
    export_metadata(catalog, csv_path)

    if failed:
        print(f"Failed validation (left in 01_Unprocessed, rerun to retry): {', '.join(failed)}")
    remaining = total_unprocessed - len(video_files) + len(failed)
    print(f"Processed this run: {len(video_files) - len(failed)}. Remaining in 01_Unprocessed: {remaining}.")
    if remaining:
        print("Rerun the same command to tag the next batch.")
    else:
        print("All clips are tagged.")


def main() -> None:
    args = parse_args()
    library_dir = args.library_dir.expanduser().resolve()
    if args.sync_only:
        catalog_path = library_dir / "catalog.json"
        if not catalog_path.is_file():
            raise FileNotFoundError(f"Catalog not found: {catalog_path}")
        catalog = load_catalog(catalog_path)
        for rec in catalog["clips"]:
            if not isinstance(rec, dict):
                raise ValueError("Every catalog entry must be a JSON object.")
            metadata = rec.get("metadata")
            if isinstance(metadata, dict) and isinstance(metadata.get("players"), list):
                metadata["players"] = [
                    normalize_player_slug(player) if isinstance(player, str) else player
                    for player in metadata["players"]
                ]
            rec["year"] = year_for_record(rec)
            if isinstance(rec.get("players"), list):
                rec["players"] = [
                    normalize_player_slug(player) if isinstance(player, str) else player
                    for player in rec["players"]
                ]
            rec["keywords"] = rebuild_keywords_from_record(rec)
        populate_clip_durations(catalog, library_dir, force=args.force_durations)
        atomic_write_json(catalog_path, catalog)
        export_metadata(catalog, library_dir / "metadata.csv")
        print(f"Metadata exported to {library_dir / 'metadata.csv'}.")
        return
    process_library(
        library_dir,
        args.model,
        args.pause,
        args.max_retries,
        force_durations=args.force_durations,
        batch_size=args.batch_size,
    )


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        raise SystemExit(f"Error: {error}") from error
