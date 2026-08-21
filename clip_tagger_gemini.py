#!/usr/bin/env python3
"""
Tennis Clip Tagger — Gemini Edition
-------------------------------------
Processes video clips in a folder, extracts frames, sends them to Google Gemini
for AI-powered metadata tagging, and saves results to a JSON library.

Uses the current Google Gen AI SDK (google-genai), NOT the deprecated google-generativeai.

Usage:
    python clip_tagger_gemini.py --folder /path/to/clips
    python clip_tagger_gemini.py --folder /path/to/clips --tournament "Roland Garros 2024"
    python clip_tagger_gemini.py --folder /path/to/clips --player "Carlos Alcaraz"
    python clip_tagger_gemini.py --folder /path/to/clips --surface "Clay"
    python clip_tagger_gemini.py --folder /path/to/clips --retag   # re-tag already tagged clips

Requires:
    pip install google-genai python-dotenv
    export GEMINI_API_KEY="your-key-here"   (get one free at https://aistudio.google.com/apikey)
"""

import os
import sys
import json
import argparse
import subprocess
import tempfile
from pathlib import Path
from datetime import datetime

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

# ── Config ────────────────────────────────────────────────────────────────────

SUPPORTED_EXTENSIONS = {".mp4", ".mov", ".mkv", ".avi", ".m4v"}
LIBRARY_FILENAME = "clip_library.json"
MODEL = "gemini-2.5-flash"   # best balance of speed, cost, and vision quality
FRAMES_TO_EXTRACT = 4

_CLIENT = None


def get_client():
    global _CLIENT
    if _CLIENT is None:
        try:
            from google import genai
        except ImportError:
            print("❌ google-genai is not installed. Please run: pip install google-genai")
            sys.exit(1)
        api_key = os.getenv("GEMINI_API_KEY")
        if not api_key:
            print("❌ GEMINI_API_KEY environment variable is not set.")
            print("   Add it to your .env file or export GEMINI_API_KEY='your-key'")
            sys.exit(1)
        _CLIENT = genai.Client(api_key=api_key)
    return _CLIENT

# ── Frame extraction ───────────────────────────────────────────────────────────

def extract_frames(video_path: Path, num_frames: int = FRAMES_TO_EXTRACT) -> list[bytes]:
    """
    Extract evenly spaced frames from a video clip using ffmpeg.
    Returns a list of raw JPEG bytes (one per frame).
    """
    frames = []

    # Get video duration
    result = subprocess.run(
        [
            "ffprobe", "-v", "error",
            "-show_entries", "format=duration",
            "-of", "default=noprint_wrappers=1:nokey=1",
            str(video_path)
        ],
        capture_output=True, text=True
    )
    try:
        duration = float(result.stdout.strip())
    except ValueError:
        duration = 5.0

    # Extract frames at evenly spaced intervals, skipping first and last 5%
    start = duration * 0.05
    end = duration * 0.95
    interval = (end - start) / max(num_frames - 1, 1)

    with tempfile.TemporaryDirectory() as tmpdir:
        for i in range(num_frames):
            timestamp = start + i * interval
            frame_path = os.path.join(tmpdir, f"frame_{i:03d}.jpg")

            subprocess.run(
                [
                    "ffmpeg", "-ss", str(timestamp),
                    "-i", str(video_path),
                    "-frames:v", "1",
                    "-q:v", "3",
                    "-vf", "scale=1280:-1",
                    frame_path,
                    "-y", "-loglevel", "error"
                ],
                capture_output=True
            )

            if os.path.exists(frame_path):
                with open(frame_path, "rb") as f:
                    frames.append(f.read())

    return frames


# ── Gemini vision tagging ──────────────────────────────────────────────────────

TAGGING_PROMPT = """You are an expert tennis analyst. Analyze these frames from a tennis video clip and return a JSON metadata object.

Hints provided by the user (trust these if given, use them to fill fields you're less certain about):
{hints}

Return ONLY valid JSON — no markdown, no explanation. Use null for any field you cannot determine.

Required JSON structure:
{{
  "clip_type": "shot" | "reaction" | "social" | "atmosphere",
  "player": "Full name or null",
  "opponent": "Full name or null",
  "shot_type": "e.g. Forehand winner (inside-out) / Backhand slice / Serve (ace) / Volley / etc. — null if not a shot clip",
  "situation": "e.g. Break point saved / Match point / Deuce / After double fault / etc. — null if unclear",
  "emotion": "e.g. Pumped up / Frustrated / Focused / Relieved / Respectful — null if not a reaction clip",
  "surface": "Clay" | "Grass" | "Hard" | null,
  "tournament": "Tournament name and year or null",
  "camera_angle": "e.g. Baseline wide / Close-up / Overhead / Sideline / etc.",
  "mood_pace": "e.g. High intensity / Euphoric / Tense / Calm / Dejected",
  "notes": "Any other relevant detail worth noting — null if nothing to add"
}}

Be specific and accurate. For shot_type, describe the shot as a tennis analyst would.
"""

def tag_clip(video_path: Path, hints: dict, model_name: str = MODEL) -> dict:
    """
    Send extracted frames to Gemini vision and return structured metadata.
    """
    frame_bytes_list = extract_frames(video_path)

    if not frame_bytes_list:
        return {"error": "Could not extract frames from clip"}

    hints_str = "\n".join(
        f"- {k}: {v}" for k, v in hints.items() if v
    ) or "None provided."

    from google.genai import types

    # Build contents list: image parts first, then the text prompt
    contents = []
    for frame_bytes in frame_bytes_list:
        contents.append(
            types.Part.from_bytes(data=frame_bytes, mime_type="image/jpeg")
        )
    contents.append(TAGGING_PROMPT.format(hints=hints_str))

    client = get_client()
    response = client.models.generate_content(
        model=model_name,
        contents=contents,
        config=types.GenerateContentConfig(
            max_output_tokens=800,
            temperature=0.1,   # low temperature for more consistent structured output
        )
    )

    raw = response.text.strip()

    # Strip markdown fences if model adds them despite instructions
    if raw.startswith("```"):
        raw = raw.split("```")[1]
        if raw.startswith("json"):
            raw = raw[4:]
    raw = raw.strip()

    try:
        metadata = json.loads(raw)
    except json.JSONDecodeError:
        metadata = {"error": "Could not parse Gemini response", "raw": raw}

    return metadata


# ── Library management ─────────────────────────────────────────────────────────

def load_library(folder: Path) -> dict:
    library_path = folder / LIBRARY_FILENAME
    if library_path.exists():
        with open(library_path) as f:
            return json.load(f)
    return {}

def save_library(folder: Path, library: dict):
    library_path = folder / LIBRARY_FILENAME
    with open(library_path, "w") as f:
        json.dump(library, f, indent=2)


def get_video_files(folder: Path) -> list[Path]:
    return sorted([
        p for p in folder.iterdir()
        if p.suffix.lower() in SUPPORTED_EXTENSIONS
    ])


# ── Main ───────────────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(
        description="AI-powered tennis clip tagger using Google Gemini vision."
    )
    parser.add_argument("--folder", required=True, help="Path to folder containing clips")
    parser.add_argument("--tournament", default="", help="Hint: tournament name and year (e.g. 'Roland Garros 2024')")
    parser.add_argument("--player", default="", help="Hint: primary player in the clips")
    parser.add_argument("--surface", default="", help="Hint: surface (Clay / Grass / Hard)")
    parser.add_argument("--retag", action="store_true", help="Re-tag clips that are already in the library")
    parser.add_argument("--model", default=MODEL, help=f"Gemini model to use (default: {MODEL})")
    args = parser.parse_args()

    folder = Path(args.folder)
    if not folder.is_dir():
        print(f"❌ Folder not found: {folder}")
        sys.exit(1)

    hints = {
        "tournament": args.tournament,
        "player": args.player,
        "surface": args.surface
    }

    video_files = get_video_files(folder)
    if not video_files:
        print(f"❌ No video files found in: {folder}")
        sys.exit(1)

    library = load_library(folder)

    print(f"\n🎾 Tennis Clip Tagger — Gemini Edition")
    print(f"   Model     : {args.model}")
    print(f"   Folder    : {folder}")
    print(f"   Clips found: {len(video_files)}")
    if any(hints.values()):
        print(f"   Hints     : {', '.join(f'{k}={v}' for k, v in hints.items() if v)}")
    print()

    tagged = 0
    skipped = 0
    errors = 0

    for i, clip_path in enumerate(video_files, 1):
        clip_key = clip_path.name
        already_tagged = clip_key in library

        if already_tagged and not args.retag:
            print(f"  [{i}/{len(video_files)}] ⏭  Skipping (already tagged): {clip_key}")
            skipped += 1
            continue

        print(f"  [{i}/{len(video_files)}] 🔍 Tagging: {clip_key} ...", end=" ", flush=True)

        try:
            metadata = tag_clip(clip_path, hints, model_name=args.model)
            metadata["filename"] = clip_key
            metadata["tagged_at"] = datetime.now().isoformat()
            metadata["tagged_by"] = f"gemini/{args.model}"
            library[clip_key] = metadata

            if "error" in metadata:
                print(f"⚠️  {metadata['error']}")
                errors += 1
            else:
                clip_type = metadata.get("clip_type", "?")
                player = metadata.get("player") or "Unknown player"
                detail = metadata.get("shot_type") or metadata.get("emotion") or metadata.get("mood_pace") or ""
                print(f"✅ [{clip_type}] {player} — {detail}")
                tagged += 1

        except Exception as e:
            print(f"❌ Error: {e}")
            errors += 1

        # Save after each clip so progress isn't lost on interruption
        save_library(folder, library)

    print(f"\n── Summary ──────────────────────────────")
    print(f"   Tagged  : {tagged}")
    print(f"   Skipped : {skipped}")
    print(f"   Errors  : {errors}")
    print(f"   Library : {folder / LIBRARY_FILENAME}")


if __name__ == "__main__":
    main()
