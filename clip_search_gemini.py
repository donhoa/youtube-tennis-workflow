#!/usr/bin/env python3
"""
Tennis Clip Search — Gemini Edition
--------------------------------------
Search your tagged clip library using natural language or field filters.
Uses Google Gemini for semantic search.

Usage:
    python clip_search_gemini.py --folder /path/to/clips --query "Alcaraz forehand winner"
    python clip_search_gemini.py --folder /path/to/clips --query "Sinner frustration clay"
    python clip_search_gemini.py --folder /path/to/clips --list
    python clip_search_gemini.py --folder /path/to/clips --player "Carlos Alcaraz"

Requires:
    pip install google-genai python-dotenv
    export GEMINI_API_KEY="your-key-here"
"""

import os
import sys
import json
import argparse
from pathlib import Path

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

LIBRARY_FILENAME = "clip_library.json"
MODEL = "gemini-2.5-flash"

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

SEARCH_PROMPT = """You are a tennis video clip librarian.

Here is a JSON library of tagged tennis clips:
{library}

The user is looking for clips matching this query: "{query}"

Return ONLY a JSON array of matching filenames, ranked best match first.
Include clips that are relevant even if not a perfect match.
Return at most 10 results.
Return an empty array [] if nothing matches.
No explanation, no markdown — just the JSON array.

Example: ["clip_001.mp4", "clip_047.mp4"]
"""

def load_library(folder: Path) -> dict:
    library_path = folder / LIBRARY_FILENAME
    if not library_path.exists():
        print(f"❌ No clip library found at {library_path}")
        print("   Run clip_tagger_gemini.py first to tag your clips.")
        sys.exit(1)
    with open(library_path) as f:
        return json.load(f)

def search_library(library: dict, query: str) -> list[str]:
    """Use Gemini to semantically search the clip library."""

    slim = {}
    for filename, meta in library.items():
        slim[filename] = {k: v for k, v in meta.items()
                          if k not in ("tagged_at", "tagged_by", "raw", "filename") and v is not None}

    client = get_client()
    from google.genai import types

    response = client.models.generate_content(
        model=MODEL,
        contents=SEARCH_PROMPT.format(
            library=json.dumps(slim, indent=2),
            query=query
        ),
        config=types.GenerateContentConfig(
            max_output_tokens=500,
            temperature=0.1,
        )
    )

    raw = response.text.strip()
    if raw.startswith("```"):
        raw = raw.split("```")[1]
        if raw.startswith("json"):
            raw = raw[4:]
    raw = raw.strip()

    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return []

def print_clip(filename: str, meta: dict, rank: int):
    clip_type = meta.get("clip_type", "?").upper()
    player = meta.get("player") or "?"
    opponent = meta.get("opponent")
    shot = meta.get("shot_type")
    emotion = meta.get("emotion")
    situation = meta.get("situation")
    surface = meta.get("surface")
    tournament = meta.get("tournament")
    mood = meta.get("mood_pace")
    notes = meta.get("notes")
    tagged_by = meta.get("tagged_by", "")

    print(f"\n  #{rank}  {filename}")
    print(f"       Type       : {clip_type}" + (f"  [{tagged_by}]" if tagged_by else ""))
    print(f"       Player     : {player}" + (f"  vs  {opponent}" if opponent else ""))
    if shot:
        print(f"       Shot       : {shot}")
    if emotion:
        print(f"       Emotion    : {emotion}")
    if situation:
        print(f"       Situation  : {situation}")
    if surface or tournament:
        print(f"       Context    : {' · '.join(filter(None, [surface, tournament]))}")
    if mood:
        print(f"       Mood       : {mood}")
    if notes:
        print(f"       Notes      : {notes}")

def main():
    parser = argparse.ArgumentParser(
        description="Search your tagged tennis clip library using Gemini."
    )
    parser.add_argument("--folder", required=True, help="Path to folder containing clips and library")
    parser.add_argument("--query", default="", help="Natural language search query")
    parser.add_argument("--player", default="", help="Filter by player name")
    parser.add_argument("--list", action="store_true", help="List all clips in the library")
    args = parser.parse_args()

    folder = Path(args.folder)
    library = load_library(folder)

    print(f"\n🎾 Tennis Clip Search — Gemini Edition  ({len(library)} clips in library)")

    if args.list:
        for i, (filename, meta) in enumerate(library.items(), 1):
            print_clip(filename, meta, i)
        return

    if args.player and not args.query:
        matches = {
            f: m for f, m in library.items()
            if args.player.lower() in (m.get("player") or "").lower()
        }
        if not matches:
            print(f"\n   No clips found for player: {args.player}")
        else:
            print(f"\n   Found {len(matches)} clips for: {args.player}")
            for i, (filename, meta) in enumerate(matches.items(), 1):
                print_clip(filename, meta, i)
        return

    if args.query:
        query = args.query
        if args.player:
            query = f"{args.player} {query}"

        print(f"   Searching for: \"{query}\" ...\n")
        results = search_library(library, query)

        if not results:
            print("   No matching clips found.")
            return

        print(f"   Found {len(results)} match(es):\n")
        for i, filename in enumerate(results, 1):
            meta = library.get(filename, {})
            print_clip(filename, meta, i)
        return

    parser.print_help()

if __name__ == "__main__":
    main()
