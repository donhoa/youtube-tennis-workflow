#!/usr/bin/env python3
"""
Tennis Clip Tagger — Gemini Edition
-------------------------------------
Processes video clips in a folder, sends them to Google Gemini (gemini-3.8-flash)
for AI-powered native video recognition and metadata tagging, and saves results to a JSON library.

Uses the current Google Gen AI SDK (google-genai), NOT the deprecated google-generativeai.

Usage:
    python clip_tagger_gemini.py --folder /path/to/clips
    python clip_tagger_gemini.py --folder /path/to/clips --tournament "Roland Garros 2024"
    python clip_tagger_gemini.py --folder /path/to/clips --player "Carlos Alcaraz"
    python clip_tagger_gemini.py --folder /path/to/clips --surface "Clay"
    python clip_tagger_gemini.py --folder /path/to/clips --retag         # re-tag already tagged clips
    python clip_tagger_gemini.py --folder /path/to/clips --use-frames   # fallback to ffmpeg frame extraction

Requires:
    pip install google-genai python-dotenv
    export GEMINI_API_KEY="your-key-here"   (get one free at https://aistudio.google.com/apikey)
"""

import os
import sys
import json
import time
import re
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

SUPPORTED_EXTENSIONS = {".mp4", ".mov", ".mkv", ".avi", ".m4v", ".webm"}
LIBRARY_FILENAME = "clip_library.json"
MODEL = "gemini-3.8-flash"   # high-speed native video & vision understanding
FRAMES_TO_EXTRACT = 4
DEFAULT_MAX_RETRIES = 5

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

TAGGING_PROMPT = """You are an expert tennis analyst. Analyze this tennis video clip and return a JSON metadata object.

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

def parse_metadata_response(raw: str) -> dict:
    if not raw or not raw.strip():
        return {"error": "Empty response from Gemini"}

    clean = raw.strip()

    # 1. Strip markdown code fences if present
    match = re.search(r"```(?:json)?\s*(.*?)\s*```", clean, re.DOTALL)
    if match:
        clean = match.group(1).strip()
    elif clean.startswith("```"):
        clean = clean.split("```")[1]
        if clean.startswith("json"):
            clean = clean[4:]
        clean = clean.strip()

    # 2. Try direct json parsing
    try:
        return json.loads(clean)
    except json.JSONDecodeError:
        pass

    # 3. Find outermost { and } in case model prepended/appended text
    start_idx = clean.find("{")
    end_idx = clean.rfind("}")
    if start_idx != -1 and end_idx != -1 and end_idx > start_idx:
        candidate = clean[start_idx:end_idx + 1]
        try:
            return json.loads(candidate)
        except json.JSONDecodeError:
            # 4. Remove trailing commas before } or ]
            fixed = re.sub(r",\s*([}\]])", r"\1", candidate)
            try:
                return json.loads(fixed)
            except json.JSONDecodeError:
                pass

    return {"error": "Could not parse Gemini response", "raw": raw}


def extract_retry_delay(error: Exception, default_delay: float) -> float:
    """Attempts to extract retry delay from Gemini rate limit / 503 error details."""
    err_str = str(error)
    match = re.search(r"retryDelay['\"]?:\s*['\"]?(\d+(?:\.\d+)?)s?", err_str, re.IGNORECASE)
    if match:
        return max(5.0, float(match.group(1)) + 2.0)
    match2 = re.search(r"retry after (\d+(?:\.\d+)?)", err_str, re.IGNORECASE)
    if match2:
        return max(5.0, float(match2.group(1)) + 2.0)
    return default_delay


def is_transient_error(e: Exception) -> bool:
    """Check if an error is temporary and safe to retry (503 spikes, rate limits, network drops)."""
    err_str = str(e).lower()
    return any(indicator in err_str for indicator in [
        "503",
        "unavailable",
        "high demand",
        "spikes in demand",
        "overloaded",
        "429",
        "resource_exhausted",
        "quota",
        "rate limit",
        "rate_limit",
        "500",
        "internal error",
        "connection reset",
        "remotedisconnected",
        "timed out",
        "timeout",
    ])


def call_gemini_with_retry(client, model_name: str, contents: list, config, max_retries: int = DEFAULT_MAX_RETRIES):
    """
    Call Gemini generate_content with exponential backoff for transient spikes (503/429/timeout).
    Retries up to max_retries times with backoff: 5s, 10s, 20s, 40s, 60s.
    """
    for attempt in range(1, max_retries + 1):
        try:
            return client.models.generate_content(
                model=model_name,
                contents=contents,
                config=config,
            )
        except Exception as e:
            if is_transient_error(e) and attempt < max_retries:
                default_delay = min(5 * (2 ** (attempt - 1)), 60)
                wait_sec = extract_retry_delay(e, default_delay)
                err_str = str(e)
                reason = "Demand spike (503)" if ("503" in err_str or "demand" in err_str.lower()) else "Rate limit / capacity"
                print(f"\n     ⏳ [{reason}] Waiting {wait_sec:.0f}s before retry ({attempt}/{max_retries})...", end="", flush=True)
                time.sleep(wait_sec)
                print(" Retrying...", end="", flush=True)
            else:
                raise


def upload_file_with_retry(client, file_path: str, max_retries: int = DEFAULT_MAX_RETRIES):
    """Upload a file with retry for transient network / capacity errors."""
    for attempt in range(1, max_retries + 1):
        try:
            return client.files.upload(file=file_path)
        except Exception as e:
            if is_transient_error(e) and attempt < max_retries:
                wait_sec = min(5 * (2 ** (attempt - 1)), 30)
                print(f"\n     ⏳ [Upload hiccup] Waiting {wait_sec:.0f}s before retry ({attempt}/{max_retries})...", end="", flush=True)
                time.sleep(wait_sec)
                print(" Retrying upload...", end="", flush=True)
            else:
                raise


def tag_clip_video(video_path: Path, hints: dict, model_name: str = MODEL, max_retries: int = DEFAULT_MAX_RETRIES) -> dict:
    """
    Upload full video clip to Gemini Files API and return structured metadata.
    Automatically deletes the uploaded file after inference.
    """
    client = get_client()
    from google.genai import types

    hints_str = "\n".join(
        f"- {k}: {v}" for k, v in hints.items() if v
    ) or "None provided."
    prompt = TAGGING_PROMPT.format(hints=hints_str)

    video_file = None
    try:
        video_file = upload_file_with_retry(client, str(video_path), max_retries=max_retries)
        while video_file.state.name == "PROCESSING":
            time.sleep(1)
            try:
                video_file = client.files.get(name=video_file.name)
            except Exception as e:
                if is_transient_error(e):
                    time.sleep(2)
                    continue
                raise

        if video_file.state.name == "FAILED":
            return {"error": f"Gemini video processing failed: {getattr(video_file, 'error', 'Unknown error')}"}

        response = call_gemini_with_retry(
            client=client,
            model_name=model_name,
            contents=[video_file, prompt],
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                max_output_tokens=2048,
                temperature=0.1,
            ),
            max_retries=max_retries,
        )
        return parse_metadata_response(response.text)
    finally:
        if video_file is not None:
            try:
                client.files.delete(name=video_file.name)
            except Exception:
                pass


def tag_clip_frames(video_path: Path, hints: dict, model_name: str = MODEL, max_retries: int = DEFAULT_MAX_RETRIES) -> dict:
    """
    Fallback method: Extract evenly spaced frames from video using ffmpeg
    and send JPEG frames to Gemini vision.
    """
    frame_bytes_list = extract_frames(video_path)

    if not frame_bytes_list:
        return {"error": "Could not extract frames from clip"}

    hints_str = "\n".join(
        f"- {k}: {v}" for k, v in hints.items() if v
    ) or "None provided."

    from google.genai import types

    contents = []
    for frame_bytes in frame_bytes_list:
        contents.append(
            types.Part.from_bytes(data=frame_bytes, mime_type="image/jpeg")
        )
    contents.append(TAGGING_PROMPT.format(hints=hints_str))

    client = get_client()
    response = call_gemini_with_retry(
        client=client,
        model_name=model_name,
        contents=contents,
        config=types.GenerateContentConfig(
            response_mime_type="application/json",
            max_output_tokens=2048,
            temperature=0.1,
        ),
        max_retries=max_retries,
    )
    return parse_metadata_response(response.text)


def tag_clip(video_path: Path, hints: dict, model_name: str = MODEL, use_frames: bool = False, max_retries: int = DEFAULT_MAX_RETRIES) -> dict:
    """
    Tag clip using Gemini. Defaults to native video processing (Gemini 3.8 Flash).
    Falls back to frame extraction if requested via --use-frames or if video upload fails.
    """
    if use_frames:
        return tag_clip_frames(video_path, hints, model_name=model_name, max_retries=max_retries)
    try:
        res = tag_clip_video(video_path, hints, model_name=model_name, max_retries=max_retries)
        if "error" not in res:
            return res
        print(f"\n     ⚠️  Native video failed ({res['error']}). Falling back to ffmpeg frame extraction...", flush=True)
        return tag_clip_frames(video_path, hints, model_name=model_name, max_retries=max_retries)
    except Exception as e:
        print(f"\n     ⚠️  Native video error ({e}). Falling back to ffmpeg frame extraction...", flush=True)
        return tag_clip_frames(video_path, hints, model_name=model_name, max_retries=max_retries)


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
    parser.add_argument("--use-frames", action="store_true", help="Fallback to ffmpeg frame extraction instead of native video recognition")
    parser.add_argument("--model", default=MODEL, help=f"Gemini model to use (default: {MODEL})")
    parser.add_argument("--max-retries", type=int, default=DEFAULT_MAX_RETRIES, help=f"Max retry attempts on API rate limits or 503 demand spikes (default: {DEFAULT_MAX_RETRIES})")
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
    print(f"   Mode      : {'Frames (ffmpeg)' if args.use_frames else 'Native Video'}")
    print(f"   Retries   : {args.max_retries} max attempts (exponential backoff)")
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
            metadata = tag_clip(
                clip_path,
                hints,
                model_name=args.model,
                use_frames=args.use_frames,
                max_retries=args.max_retries
            )
            metadata["filename"] = clip_key
            metadata["tagged_at"] = datetime.now().isoformat()
            metadata["tagged_by"] = f"gemini/{args.model}" + (" (frames)" if args.use_frames else " (native video)")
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
