#!/usr/bin/env python3
"""
Tennis Voiceover Generator — Gemini TTS Edition
------------------------------------------------
Generates voiceover audio files (.wav) from a text script using Google Gemini's
native Text-to-Speech API.
Generates individual voiceover audio files (.wav) from a text script using
Google Gemini's native Text-to-Speech API.

Features:
- Defaults to the "Algenib" gravelly/textured male voice (ideal for sports commentary).
- Built-in conversational "Director's Note" by default for warm, natural,
  non-robotic delivery.
- Defaults to the "Algenib" voice (gravelly/textured male tone).
- Automatically splits script into paragraph chunks for stable generation.
- Caches individual segment WAV files with SHA-256 hashes so you can edit
  or regenerate specific paragraphs without re-generating the whole script.
- Injects customizable silence (default 0.6s) between paragraphs.
- Stitches segments into a master voiceover.wav ready for DaVinci Resolve & Whisper.
- Handles rate limits (RESOURCE_EXHAUSTED / 429) with automatic backoff and retry.
- Saves progress incrementally after each segment to preserve work on interruption.
- Outputs individual segment WAV files ready to import directly into DaVinci Resolve.

Usage:
    python generate_voiceover.py --script script.txt
    python generate_voiceover.py --script script.txt --voice Algenib --pause 0.6
    python generate_voiceover.py --script script.txt --voice Algenib
    python generate_voiceover.py --script script.txt --segments 2,4   # Regenerate only segments 2 & 4
    python generate_voiceover.py --script script.txt --stitch-only   # Recombine without calling API
    python generate_voiceover.py --script script.txt --style "High energy sports commentator"
    python generate_voiceover.py --list-voices
"""

import os
import re
import sys
import time
import wave
import json
import hashlib
import argparse
from pathlib import Path
from typing import List, Dict, Tuple, Optional

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

# Supported Prebuilt Voices
PREBUILT_VOICES = [
    ("Algenib", "Male", "Gravelly, textured, deep tone (Recommended for sports commentary)"),
    ("Algol", "Male", "Confident, direct"),
    ("Aoede", "Female", "Breezy, natural"),
    ("Autonoe", "Female", "Bright, engaging"),
    ("Callirrhoe", "Female", "Warm, narrative"),
    ("Charon", "Male", "Calm, informative"),
    ("Despina", "Female", "Smooth, professional"),
    ("Elara", "Female", "Gentle, conversational"),
    ("Enceladus", "Male", "Rich, resonant"),
    ("Erinome", "Female", "Expressive, clear"),
    ("Fenrir", "Male", "Excitable, intense"),
    ("Harpalyke", "Female", "Clear, poised"),
    ("Iapetus", "Male", "Dynamic, lively"),
    ("Iocaste", "Female", "Engaging, crisp"),
    ("Kalyke", "Female", "Relaxed, casual"),
    ("Kore", "Female", "Firm, authoritative"),
    ("Larissa", "Female", "Balanced, neutral"),
    ("Leda", "Female", "Expressive, dramatic"),
    ("Meissa", "Male", "Clear, articulate"),
    ("Mintaka", "Male", "Direct, brisk"),
    ("Orthosie", "Female", "Warm, approachable"),
    ("Pasiphae", "Female", "Measured, thoughtful"),
    ("Phoebe", "Female", "Upbeat, energetic"),
    ("Polydeuces", "Male", "Deep, grounded"),
    ("Puck", "Male", "Playful, enthusiastic"),
    ("Sponde", "Male", "Formal, documentary"),
    ("Tarqeq", "Male", "Resonant, deep"),
    ("Telesto", "Male", "Steady, narrator"),
    ("Thrymr", "Male", "Commanding, powerful"),
    ("Zephyr", "Female", "Bright, warm, friendly"),
]

DEFAULT_VOICE = "Algenib"
DEFAULT_MODEL = "gemini-2.5-flash-preview-tts"
DEFAULT_PAUSE_SECONDS = 0.6
DEFAULT_SAMPLE_RATE = 24000
MANIFEST_FILENAME = "manifest.json"

# Default Director's Note to steer Gemini TTS into a friendly, natural delivery
DEFAULT_STYLE_PROMPT = (
    "[Persona: Friendly, engaging YouTube video essayist and tennis commentator]\n"
    "[Tone: Warm, conversational, natural, and authentic]\n"
    "[Pacing: Relaxed with expressive vocal inflections and realistic pauses]\n"
    "[Instruction: Speak directly to the audience like a knowledgeable friend sharing an intriguing story. "
    "Avoid sounding like a robotic announcer or formal news broadcast.]\n\n"
    "Read the following script:"
)

_CLIENT = None


def get_client(api_key: Optional[str] = None):
    """Initializes and caches the Google GenAI client."""
    global _CLIENT
    if _CLIENT is None:
        try:
            from google import genai
        except ImportError:
            print("❌ google-genai is not installed.")
            print("   Please run: pip install google-genai")
            sys.exit(1)

        key = api_key or os.getenv("GEMINI_API_KEY")
        if not key:
            print("❌ GEMINI_API_KEY environment variable is not set.")
            print("   Add it to your .env file or pass --api-key")
            sys.exit(1)

        _CLIENT = genai.Client(api_key=key)
    return _CLIENT


def resolve_model_name(model: str) -> str:
    """Normalizes model names, adding TTS preview suffixes if needed."""
    mapping = {
        "gemini-2.5-flash": "gemini-2.5-flash-preview-tts",
        "gemini-2.5-pro": "gemini-2.5-pro-preview-tts",
        "gemini-3.1-flash": "gemini-3.1-flash-tts-preview",
    }
    return mapping.get(model, model)


def parse_script(content: str) -> List[str]:
    """
    Splits script content into paragraph chunks.
    Filters out empty lines.
    """
    # Normalize line endings
    content = content.replace("\r\n", "\n").replace("\r", "\n")
    # Split by double newline or multiple newlines
    raw_paragraphs = re.split(r"\n\s*\n+", content)
    paragraphs = []
    for p in raw_paragraphs:
        cleaned = p.strip()
        if cleaned:
            paragraphs.append(cleaned)
    return paragraphs


def compute_hash(text: str) -> str:
    """Returns SHA-256 hash of text for caching."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()
def compute_hash(text: str, voice: str, style_prompt: Optional[str]) -> str:
    """Returns SHA-256 hash of text, voice, and style prompt for caching."""
    payload = f"{voice}::{style_prompt or ''}::{text}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def parse_sample_rate(mime_type: Optional[str], default_rate: int = DEFAULT_SAMPLE_RATE) -> int:
    """Extracts sample rate from mime type (e.g., 'audio/L16;rate=24000')."""
    if not mime_type:
        return default_rate
    match = re.search(r"rate=(\d+)", mime_type, re.IGNORECASE)
    if match:
        return int(match.group(1))
    return default_rate


def save_audio_bytes_to_wav(
    audio_bytes: bytes,
    output_path: Path,
    sample_rate: int = DEFAULT_SAMPLE_RATE,
    channels: int = 1,
    sample_width: int = 2
) -> None:
    """
    Saves raw PCM or RIFF WAV audio bytes to a valid WAV file.
    """
    """Saves raw PCM or RIFF WAV audio bytes to a valid WAV file."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    if audio_bytes.startswith(b"RIFF"):
        # Already a valid WAV container
        output_path.write_bytes(audio_bytes)
    else:
        # Raw PCM 16-bit little-endian
        with wave.open(str(output_path), "wb") as wf:
            wf.setnchannels(channels)
            wf.setsampwidth(sample_width)
            wf.setframerate(sample_rate)
            wf.writeframes(audio_bytes)


def get_wav_info(wav_path: Path) -> Tuple[int, int, int, float]:
    """Returns (channels, sample_width, framerate, duration_seconds) for a WAV file."""
    with wave.open(str(wav_path), "rb") as wf:
        channels = wf.getnchannels()
        sampwidth = wf.getsampwidth()
        framerate = wf.getframerate()
        nframes = wf.getnframes()
        duration = nframes / float(framerate) if framerate > 0 else 0.0
    return channels, sampwidth, framerate, duration


def extract_retry_delay(error: Exception, fallback_delay: float = 60.0) -> float:
    """Attempts to extract retry delay from Gemini rate limit error details."""
    err_str = str(error)
    match = re.search(r"retryDelay['\"]?:\s*['\"]?(\d+(?:\.\d+)?)s?", err_str, re.IGNORECASE)
    if match:
        return max(5.0, float(match.group(1)) + 2.0)
    match2 = re.search(r"retry after (\d+(?:\.\d+)?)", err_str, re.IGNORECASE)
    if match2:
        return max(5.0, float(match2.group(1)) + 2.0)
    return fallback_delay


def generate_segment_audio(
    client,
    text: str,
    output_path: Path,
    voice: str = DEFAULT_VOICE,
    model: str = DEFAULT_MODEL,
    style_prompt: Optional[str] = None
    style_prompt: Optional[str] = DEFAULT_STYLE_PROMPT,
    max_retries: int = 5
) -> float:
    """
    Calls Gemini API to generate audio for a single segment and writes it to output_path.
    Automatically retries with backoff on rate limits / RESOURCE_EXHAUSTED.
    Returns duration in seconds.
    """
    from google.genai import types

    resolved_model = resolve_model_name(model)

    speech_config = types.SpeechConfig(
        voice_config=types.VoiceConfig(
            prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=voice)
        )
    )

    config = types.GenerateContentConfig(
        response_modalities=["AUDIO"],
        speech_config=speech_config,
    )

    if style_prompt:
    if style_prompt and style_prompt.strip().lower() != "none":
        prompt = f"{style_prompt}\n\n{text}"
    else:
        prompt = text

    response = client.models.generate_content(
        model=resolved_model,
        contents=prompt,
        config=config,
    )
    last_error = None
    for attempt in range(1, max_retries + 1):
        try:
            response = client.models.generate_content(
                model=resolved_model,
                contents=prompt,
                config=config,
            )

    audio_bytes = None
    mime_type = None
            audio_bytes = None
            mime_type = None

    if response.candidates and response.candidates[0].content:
        for part in response.candidates[0].content.parts:
            if getattr(part, "inline_data", None) and part.inline_data.data:
                audio_bytes = part.inline_data.data
                mime_type = part.inline_data.mime_type
                break
            if response.candidates and response.candidates[0].content:
                for part in response.candidates[0].content.parts:
                    if getattr(part, "inline_data", None) and part.inline_data.data:
                        audio_bytes = part.inline_data.data
                        mime_type = part.inline_data.mime_type
                        break

    if not audio_bytes:
        raise RuntimeError(f"Gemini API did not return audio data. Response candidates: {response.candidates}")
            if not audio_bytes:
                raise RuntimeError(f"Gemini API did not return audio data. Response candidates: {response.candidates}")

    sample_rate = parse_sample_rate(mime_type, default_rate=DEFAULT_SAMPLE_RATE)
    save_audio_bytes_to_wav(audio_bytes, output_path, sample_rate=sample_rate)
            sample_rate = parse_sample_rate(mime_type, default_rate=DEFAULT_SAMPLE_RATE)
            save_audio_bytes_to_wav(audio_bytes, output_path, sample_rate=sample_rate)

    _, _, _, duration = get_wav_info(output_path)
    return duration
            _, _, _, duration = get_wav_info(output_path)
            return duration

        except Exception as e:
            last_error = e
            err_str = str(e)
            is_rate_limit = (
                "429" in err_str
                or "RESOURCE_EXHAUSTED" in err_str
                or "quota" in err_str.lower()
                or "rate limit" in err_str.lower()
            )

def stitch_wav_files(
    segment_paths: List[Path],
    output_path: Path,
    pause_seconds: float = DEFAULT_PAUSE_SECONDS
) -> float:
    """
    Stitches multiple WAV files together with silence frames between them.
    Returns total duration in seconds.
    """
    if not segment_paths:
        raise ValueError("No segment files to stitch.")
            if is_rate_limit and attempt < max_retries:
                wait_sec = extract_retry_delay(e, fallback_delay=30.0 * attempt)
                print(f"\n   ⏳ Rate limit reached (RESOURCE_EXHAUSTED). Waiting {wait_sec:.0f}s before retrying (attempt {attempt + 1}/{max_retries})...")
                time.sleep(wait_sec)
                continue
            else:
                raise last_error

    # Read audio format from the first segment
    first_path = segment_paths[0]
    with wave.open(str(first_path), "rb") as wf:
        channels = wf.getnchannels()
        sampwidth = wf.getsampwidth()
        framerate = wf.getframerate()
    raise last_error

    silence_frames = int(framerate * pause_seconds)
    silence_bytes = b"\x00" * (channels * sampwidth * silence_frames)

    total_frames = 0
    output_path.parent.mkdir(parents=True, exist_ok=True)

    with wave.open(str(output_path), "wb") as out_wf:
        out_wf.setnchannels(channels)
        out_wf.setsampwidth(sampwidth)
        out_wf.setframerate(framerate)

        for i, path in enumerate(segment_paths):
            with wave.open(str(path), "rb") as in_wf:
                in_channels = in_wf.getnchannels()
                in_sampwidth = in_wf.getsampwidth()
                in_framerate = in_wf.getframerate()

                if (in_channels, in_sampwidth, in_framerate) != (channels, sampwidth, framerate):
                    print(f"⚠️ Warning: Segment {path.name} format mismatch: "
                          f"({in_channels}ch, {in_sampwidth}B, {in_framerate}Hz) vs "
                          f"({channels}ch, {sampwidth}B, {framerate}Hz). Stitching directly.")

                frames = in_wf.readframes(in_wf.getnframes())
                out_wf.writeframes(frames)
                total_frames += in_wf.getnframes()

            # Insert pause between segments (except after the final segment)
            if i < len(segment_paths) - 1 and silence_frames > 0:
                out_wf.writeframes(silence_bytes)
                total_frames += silence_frames

    total_duration = total_frames / float(framerate)
    return total_duration


def load_manifest(manifest_path: Path) -> Dict:
    """Loads manifest.json if exists, else empty dict."""
    if manifest_path.exists():
        try:
            return json.loads(manifest_path.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


def save_manifest(manifest_path: Path, manifest: Dict) -> None:
    """Writes manifest.json atomically."""
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")


def print_voices():
    """Prints available prebuilt voices."""
    print("\nAvailable Gemini Prebuilt Voices:")
    print("-" * 75)
    print(f"{'Voice Name':<16} {'Gender':<8} {'Description'}")
    print("-" * 75)
    for name, gender, desc in PREBUILT_VOICES:
        default_tag = " [DEFAULT]" if name == DEFAULT_VOICE else ""
        print(f"{name + default_tag:<16} {gender:<8} {desc}")
    print("-" * 75)


def main():
    parser = argparse.ArgumentParser(
        description="Automate voiceover generation using Gemini Text-to-Speech API."
        description="Automate voiceover segment generation using Gemini Text-to-Speech API."
    )
    parser.add_argument(
        "--script", "-s",
        type=str,
        help="Path to the script text file (.txt or .md)."
    )
    parser.add_argument(
        "--output-dir", "-o",
        type=str,
        default=None,
        help="Directory to save audio files (default: voiceovers/<script_stem>)."
        help="Directory to save segment WAV files (default: voiceovers/<script_stem>)."
    )
    parser.add_argument(
        "--voice", "-v",
        type=str,
        default=DEFAULT_VOICE,
        help=f"Gemini prebuilt voice name (default: {DEFAULT_VOICE})."
    )
    parser.add_argument(
        "--model", "-m",
        type=str,
        default=DEFAULT_MODEL,
        help=f"Gemini model name (default: {DEFAULT_MODEL})."
    )
    parser.add_argument(
        "--pause", "-p",
        "--request-delay", "-d",
        type=float,
        default=DEFAULT_PAUSE_SECONDS,
        help=f"Pause duration (seconds) of silence between paragraphs (default: {DEFAULT_PAUSE_SECONDS})."
        default=1.5,
        help="Delay in seconds between consecutive API requests to prevent bursting rate limits (default: 1.5)."
    )
    parser.add_argument(
        "--style",
        type=str,
        default=None,
        help="Optional prompt style instruction (e.g. 'Energetic tennis match commentator')."
        default=DEFAULT_STYLE_PROMPT,
        help="Director's style instruction prompt. Defaults to a friendly, conversational tone (pass 'none' to disable)."
    )
    parser.add_argument(
        "--segments",
        type=str,
        default=None,
        help="Comma-separated 1-based segment indices to force-regenerate (e.g. '2,4')."
    )
    parser.add_argument(
        "--force", "-f",
        action="store_true",
        help="Force regeneration of all segments, ignoring cache."
    )
    parser.add_argument(
        "--stitch-only",
        action="store_true",
        help="Only stitch existing segment WAVs without calling the Gemini API."
    )
    parser.add_argument(
        "--api-key",
        type=str,
        default=None,
        help="Gemini API key (defaults to GEMINI_API_KEY environment variable)."
    )
    parser.add_argument(
        "--list-voices",
        action="store_true",
        help="List available prebuilt voices and exit."
    )

    args = parser.parse_args()

    if args.list_voices:
        print_voices()
        sys.exit(0)

    if not args.script:
        print("❌ Error: --script is required (or run with --list-voices)")
        sys.exit(1)

    script_path = Path(args.script)
    if not script_path.exists():
        print(f"❌ Error: Script file not found: {script_path}")
        sys.exit(1)

    # Determine output directories
    # Output directory
    if args.output_dir:
        output_dir = Path(args.output_dir)
    else:
        output_dir = Path("voiceovers") / script_path.stem

    segments_dir = output_dir / "segments"
    segments_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = segments_dir / MANIFEST_FILENAME
    master_wav_path = output_dir / "voiceover.wav"
    output_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = output_dir / MANIFEST_FILENAME

    # Read and parse script
    script_text = script_path.read_text(encoding="utf-8")
    paragraphs = parse_script(script_text)

    if not paragraphs:
        print(f"❌ Error: Script file '{script_path}' contains no text.")
        sys.exit(1)

    total_words = sum(len(p.split()) for p in paragraphs)
    has_custom_style = args.style and args.style.strip().lower() != "none"
    style_label = "Conversational (Director's Note active)" if has_custom_style else "Raw recitation (none)"

    print("=" * 60)
    print("🎙️  Tennis Voiceover Generator (Gemini TTS)")
    print("=" * 60)
    print(f"📄 Script:       {script_path} ({len(paragraphs)} paragraphs, ~{total_words} words)")
    print(f"🗣️  Voice:        {args.voice}")
    print(f"🤖 Model:        {resolve_model_name(args.model)}")
    print(f"⏸️  Pause:        {args.pause}s between paragraphs")
    print(f"🎭 Style:        {style_label}")
    print(f"📁 Output Dir:   {output_dir}")
    print("=" * 60)

    # Parse target segments if specified
    target_segments = None
    if args.segments:
        try:
            target_segments = {int(s.strip()) for s in args.segments.split(",") if s.strip()}
        except ValueError:
            print("❌ Error: --segments must be a comma-separated list of numbers (e.g. '2,4')")
            sys.exit(1)
        invalid = [s for s in target_segments if s < 1 or s > len(paragraphs)]
        if invalid:
            print(f"❌ Error: Invalid segment numbers: {invalid}. Script has {len(paragraphs)} segments (1-{len(paragraphs)}).")
            sys.exit(1)
        print(f"🎯 Target Segments: {sorted(target_segments)} (all other segments will be skipped)")

    # Load cache manifest
    # Load cache manifest (checks output_dir/manifest.json, or fallback to output_dir/segments/manifest.json)
    cached_manifest = load_manifest(manifest_path)
    legacy_manifest_path = output_dir / "segments" / MANIFEST_FILENAME
    if not cached_manifest and legacy_manifest_path.exists():
        cached_manifest = load_manifest(legacy_manifest_path)

    cached_segments_map = {}
    if "segments" in cached_manifest:
        for s in cached_manifest["segments"]:
            cached_segments_map[s["index"]] = s

    # Initialize GenAI client if API calls needed
    client = None
    if not args.stitch_only:
        client = get_client(args.api_key)
    # Initialize GenAI client
    client = get_client(args.api_key)

    segment_records = []
    segment_wav_paths = []

    for idx, text in enumerate(paragraphs, start=1):
        seg_filename = f"segment_{idx:03d}.wav"
        seg_path = segments_dir / seg_filename
        text_hash = compute_hash(text)
        seg_path = output_dir / seg_filename
        legacy_seg_path = output_dir / "segments" / seg_filename

        # Adopt legacy segment path if exists
        if not seg_path.exists() and legacy_seg_path.exists():
            try:
                legacy_seg_path.rename(seg_path)
            except Exception:
                seg_path = legacy_seg_path

        text_hash = compute_hash(text, voice=args.voice, style_prompt=args.style)
        word_count = len(text.split())

        is_targeted = target_segments is not None and idx in target_segments
        is_excluded = target_segments is not None and idx not in target_segments

        # If --segments was passed and this segment is NOT targeted, skip API generation completely:
        if is_excluded:
            if seg_path.exists() and seg_path.stat().st_size > 44:
                _, _, _, duration = get_wav_info(seg_path)
                print(f"[{idx}/{len(paragraphs)}] Segment {idx:03d}: [SKIPPED] Reusing existing audio ({duration:.1f}s)")
                old_record = cached_segments_map.get(idx, {})
                segment_records.append({
                    "index": idx,
                    "filename": seg_filename,
                    "text_hash": old_record.get("text_hash", text_hash),
                    "voice": old_record.get("voice", args.voice),
                    "word_count": word_count,
                    "duration_seconds": round(duration, 2),
                    "text": old_record.get("text", text)
                })
                segment_wav_paths.append(seg_path)
            else:
                print(f"[{idx}/{len(paragraphs)}] Segment {idx:03d}: [SKIPPED - NOT TARGETED]")
            continue

        preview_text = (text[:60] + "...") if len(text) > 60 else text
        has_file_on_disk = seg_path.exists() and seg_path.stat().st_size > 44

        # Cache check for normal runs (when --segments was not passed):
        cached_info = cached_segments_map.get(idx)
        has_matching_manifest = (
            cached_info is not None
            and cached_info.get("text_hash") == text_hash
            and cached_info.get("voice") == args.voice
        )

        is_cached = (
            not args.force
            and not is_targeted
            and seg_path.exists()
            and cached_segments_map.get(idx, {}).get("text_hash") == text_hash
            and cached_segments_map.get(idx, {}).get("voice") == args.voice
            and (has_matching_manifest or (cached_info is None and has_file_on_disk))
        )

        preview_text = (text[:60] + "...") if len(text) > 60 else text

        if args.stitch_only:
            if not seg_path.exists():
                print(f"❌ Error: Cannot --stitch-only because {seg_path} is missing.")
                sys.exit(1)
            _, _, _, duration = get_wav_info(seg_path)
            print(f"[{idx}/{len(paragraphs)}] Segment {idx:03d}: reusing existing ({duration:.1f}s)")
        elif is_cached:
            duration = cached_segments_map[idx].get("duration_seconds")
        if is_cached:
            duration = None
            if has_matching_manifest:
                duration = cached_info.get("duration_seconds")
            if duration is None:
                _, _, _, duration = get_wav_info(seg_path)
            print(f"[{idx}/{len(paragraphs)}] Segment {idx:03d}: [CACHE HIT] \"{preview_text}\" ({duration:.1f}s)")
            status = "CACHE HIT" if has_matching_manifest else "RECOVERED FROM DISK"
            print(f"[{idx}/{len(paragraphs)}] Segment {idx:03d}: [{status}] \"{preview_text}\" ({duration:.1f}s)")
        else:
            action = "REGENERATE" if is_targeted else "GENERATE"
            action = "REGENERATE" if (is_targeted or has_file_on_disk) else "GENERATE"
            print(f"[{idx}/{len(paragraphs)}] Segment {idx:03d}: [{action}] \"{preview_text}\"")
            try:
                duration = generate_segment_audio(
                    client=client,
                    text=text,
                    output_path=seg_path,
                    voice=args.voice,
                    model=args.model,
                    style_prompt=args.style
                )
                print(f"     ↳ Saved {seg_filename} ({duration:.1f}s)")
                # Delay between API calls to prevent bursting rate limits
                if args.request_delay > 0 and idx < len(paragraphs):
                    time.sleep(args.request_delay)
            except Exception as e:
                print(f"❌ Failed to generate audio for segment {idx}: {e}")
                print(f"💡 Note: Previous segments remain saved on disk.")
                print(f"   When quota resets, simply re-run the same command to pick up right where you left off!")
                sys.exit(1)

        segment_records.append({
            "index": idx,
            "filename": seg_filename,
            "text_hash": text_hash,
            "voice": args.voice,
            "word_count": word_count,
            "duration_seconds": round(duration, 2),
            "text": text
        })
        segment_wav_paths.append(seg_path)

    # Update manifest
    updated_manifest = {
        "script_file": str(script_path.resolve()),
        "voice": args.voice,
        "model": resolve_model_name(args.model),
        "pause_seconds": args.pause,
        "total_segments": len(segment_records),
        "total_words": total_words,
        "segments": segment_records
    }
    save_manifest(manifest_path, updated_manifest)
        # Save progress incrementally to manifest after each segment
        incremental_manifest = {
            "script_file": str(script_path.resolve()),
            "voice": args.voice,
            "model": resolve_model_name(args.model),
            "style_prompt": args.style,
            "total_segments": len(paragraphs),
            "completed_segments": len(segment_records),
            "total_words": total_words,
            "segments": segment_records
        }
        save_manifest(manifest_path, incremental_manifest)

    # Stitch segments into master file
    print("-" * 60)
    print("🔄 Stitching segments into master voiceover.wav...")
    total_duration = stitch_wav_files(
        segment_paths=segment_wav_paths,
        output_path=master_wav_path,
        pause_seconds=args.pause
    )

    total_duration = sum(s["duration_seconds"] for s in segment_records)
    minutes = int(total_duration // 60)
    seconds = int(total_duration % 60)

    print("=" * 60)
    print("✅ Voiceover Generation Complete!")
    print(f"📦 Total Segments: {len(segment_records)} WAV files")
    print(f"⏱️  Total Duration: {minutes}m {seconds:02d}s ({total_duration:.1f}s)")
    print(f"📁 Master File:    {master_wav_path}")
    print(f"📦 Segments Dir:   {segments_dir}")
    print(f"📁 Output Dir:     {output_dir}")
    print(f"📋 Manifest:       {manifest_path}")
    print("=" * 60)


if __name__ == "__main__":
    main()

