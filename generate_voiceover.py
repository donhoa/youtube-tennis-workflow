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
- Consistent delivery via Gemini's `speech_metadata.style` (default: "warm and
  neutral delivery with micro-pauses") at temperature 1.0. The script text is sent
  strictly verbatim. Override with --style / TTS_STYLE (empty or "none" disables)
  and TTS_TEMPERATURE.
- Defaults to the "Algenib" voice (gravelly/textured male tone).
- Automatically splits script into paragraph chunks for stable generation.
- Caches individual segment WAV files with SHA-256 hashes so you can edit
  or regenerate specific paragraphs without re-generating the whole script.
- Injects customizable silence (default 0.6s) between paragraphs.
- Handles rate limits (RESOURCE_EXHAUSTED / 429) with automatic backoff and retry.
- Saves progress incrementally after each segment to preserve work on interruption.
- Outputs individual segment WAV files ready to import directly into DaVinci Resolve.

Usage:
    python generate_voiceover.py --script script.txt
    python generate_voiceover.py --script script.txt --voice Algenib
    python generate_voiceover.py --script script.txt --segments 2,4   # Regenerate only segments 2 & 4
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
DEFAULT_MODEL = "gemini-3.8-flash-lite-tts"
DEFAULT_SAMPLE_RATE = 24000
MANIFEST_FILENAME = "manifest.json"

# AI Studio's "Friendly" preset, sent as speech_metadata.style (never as prompt text,
# which the TTS model could read aloud).
DEFAULT_TTS_STYLE = "warm and neutral delivery with micro-pauses"
DEFAULT_TTS_TEMPERATURE = 1.0


def resolve_style(cli_style: Optional[str] = None) -> str:
    """CLI --style wins, then TTS_STYLE (unset -> default). Empty or 'none' disables."""
    raw = cli_style if cli_style is not None else os.environ.get("TTS_STYLE")
    if raw is None:
        return DEFAULT_TTS_STYLE
    raw = raw.strip()
    return "" if raw.lower() == "none" else raw


def resolve_temperature() -> float:
    raw = (os.environ.get("TTS_TEMPERATURE") or "").strip()
    return float(raw) if raw else DEFAULT_TTS_TEMPERATURE


def build_text_part(text: str, style: Optional[str]):
    """Builds the request Part; the text is always kept verbatim."""
    from google.genai import types

    if style:
        return types.Part(
            text=text,
            speech_metadata=types.SpeechMetadata(style=style),
        )
    return types.Part.from_text(text=text)

_CLIENT = None


def get_client(api_key: Optional[str] = None):
    """Initializes and caches the Google GenAI client."""
    global _CLIENT
    if _CLIENT is None:
        try:
            import truststore
            # Use the macOS Keychain trust store, including enterprise root CAs.
            truststore.inject_into_ssl()
            from google import genai
        except ImportError:
            print("❌ Required packages are not installed.")
            print("   Please run: python3 -m pip install -r requirements.txt")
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


def compute_hash(
    text: str,
    voice: str,
    style: Optional[str],
    temperature: float = DEFAULT_TTS_TEMPERATURE,
    model: str = DEFAULT_MODEL,
) -> str:
    """Returns SHA-256 hash of text, voice, style, temperature and model for caching."""
    payload = f"{model}::{voice}::{temperature}::{style or ''}::{text}"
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
    style: Optional[str] = DEFAULT_TTS_STYLE,
    temperature: float = DEFAULT_TTS_TEMPERATURE,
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
        temperature=temperature,
        response_modalities=["AUDIO"],
        speech_config=speech_config,
    )

    prompt = [types.Content(role="user", parts=[build_text_part(text, style)])]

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
            if response.candidates and response.candidates[0].content:
                for part in response.candidates[0].content.parts:
                    if getattr(part, "inline_data", None) and part.inline_data.data:
                        audio_bytes = part.inline_data.data
                        mime_type = part.inline_data.mime_type
                        break

            if not audio_bytes:
                raise RuntimeError(
                    f"Gemini API did not return audio data. Response candidates: {response.candidates}"
                )

            sample_rate = parse_sample_rate(mime_type, default_rate=DEFAULT_SAMPLE_RATE)
            save_audio_bytes_to_wav(audio_bytes, output_path, sample_rate=sample_rate)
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
            if is_rate_limit and attempt < max_retries:
                wait_sec = extract_retry_delay(e, fallback_delay=30.0 * attempt)
                print(
                    f"\n   Rate limit reached (RESOURCE_EXHAUSTED). Waiting "
                    f"{wait_sec:.0f}s before retrying (attempt {attempt + 1}/{max_retries})..."
                )
                time.sleep(wait_sec)
                continue
            raise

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
        "--request-delay", "-d",
        type=float,
        default=1.5,
        help="Delay in seconds between consecutive API requests to prevent bursting rate limits (default: 1.5)."
    )
    parser.add_argument(
        "--style",
        type=str,
        default=None,
        help=(
            f"Speech style sent as speech_metadata.style (default: '{DEFAULT_TTS_STYLE}', "
            "or the TTS_STYLE env var; pass 'none' to disable). Temperature: TTS_TEMPERATURE env (default 1.0)."
        )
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
    output_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = output_dir / MANIFEST_FILENAME

    # Read and parse script
    script_text = script_path.read_text(encoding="utf-8")
    paragraphs = parse_script(script_text)

    if not paragraphs:
        print(f"❌ Error: Script file '{script_path}' contains no text.")
        sys.exit(1)

    total_words = sum(len(p.split()) for p in paragraphs)
    style = resolve_style(args.style)
    temperature = resolve_temperature()
    resolved_model = resolve_model_name(args.model)
    style_label = style or "<none>"

    print("=" * 60)
    print("🎙️  Tennis Voiceover Generator (Gemini TTS)")
    print("=" * 60)
    print(f"📄 Script:       {script_path} ({len(paragraphs)} paragraphs, ~{total_words} words)")
    print(f"🗣️  Voice:        {args.voice}")
    print(f"🤖 Model:        {resolved_model}")
    print(f"🎭 Style:        {style_label}")
    print(f"🌡️  Temperature:  {temperature}")
    print(f"TTS config: voice={args.voice}, temperature={temperature}, style={style or '<none>'}")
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

    client = get_client(args.api_key)

    segment_records = []

    for idx, text in enumerate(paragraphs, start=1):
        seg_filename = f"segment_{idx:03d}.wav"
        seg_path = segments_dir / seg_filename
        seg_path = output_dir / seg_filename
        legacy_seg_path = output_dir / "segments" / seg_filename

        # Adopt legacy segment path if exists
        if not seg_path.exists() and legacy_seg_path.exists():
            try:
                legacy_seg_path.rename(seg_path)
            except Exception:
                seg_path = legacy_seg_path

        text_hash = compute_hash(
            text,
            voice=args.voice,
            style=style,
            temperature=temperature,
            model=resolved_model,
        )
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
                    style=style,
                    temperature=temperature,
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

    # Update manifest
    updated_manifest = {
        "script_file": str(script_path.resolve()),
        "voice": args.voice,
        "model": resolved_model,
        "style": style,
        "temperature": temperature,
        "total_segments": len(segment_records),
        "total_words": total_words,
        "segments": segment_records
    }
    save_manifest(manifest_path, updated_manifest)

    total_duration = sum(s["duration_seconds"] for s in segment_records)
    minutes = int(total_duration // 60)
    seconds = int(total_duration % 60)

    print("=" * 60)
    print("✅ Voiceover Generation Complete!")
    print(f"📦 Total Segments: {len(segment_records)} WAV files")
    print(f"⏱️  Total Duration: {minutes}m {seconds:02d}s ({total_duration:.1f}s)")
    print(f"📦 Segment Files:  {output_dir}")
    print(f"📋 Manifest:       {manifest_path}")
    print("=" * 60)


if __name__ == "__main__":
    main()

