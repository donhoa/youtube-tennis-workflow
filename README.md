# Tennis YouTube Channel — AI Editing Workflow

An automated clip-finding and DaVinci Resolve timeline-population pipeline designed for tennis analysis YouTube channels.

---

## Overview

This pipeline eliminates the manual bottleneck of searching through hours of match footage to find clips that match voiceover scripts:
1. **Phase 1 (Clip Tagger):** Uses **Gemini 3.8 Flash** with native video recognition (or optional `ffmpeg` frame extraction) to catalog shot type, players, camera angles, and emotions into `clip_library.json`.
2. **Phase 1b (Clip Search):** Natural language & player search over your local clip library.
3. **Phase 2 (Voiceover Matcher):** Pulls the written script from Google Docs and matches sentences to optimal clips using Gemini, generating `edit_plan.json`.
4. **Phase 2b (Voiceover Generator):** Converts written script to individual audio clips using Gemini's native TTS API with segment caching (`generate_voiceover.py`).
5. **Phase 3 (Resolve Timeline Populator):** Connects to DaVinci Resolve via its Python API, aligns clips to voiceover audio using word-level OpenAI Whisper timestamps, and places clips with confidence markers on the timeline.

---

## Prerequisites

- **Python 3.10 - 3.12**
- **ffmpeg** installed on system path (`brew install ffmpeg`)
- **DaVinci Resolve** (Free or Studio) on macOS
  - Enable external scripting: *Resolve Preferences → General → External scripting: Local Network*
- API Keys:
  - `GEMINI_API_KEY` (for Gemini-based scripts)
  - `ANTHROPIC_API_KEY` (for Claude-based scripts)
- Google Cloud OAuth credentials (`credentials.json`) with Google Docs API enabled

---

## Setup

1. **Clone the repository & enter directory:**
   ```bash
   git clone <repo-url>
   cd youtube-tennis-workflow
   ```

2. **Create and activate a virtual environment:**
   ```bash
   python3.10 -m venv venv
   source venv/bin/activate
   ```

3. **Install dependencies:**
   ```bash
   pip install -r requirements.txt
   ```

4. **Configure environment:**
   ```bash
   cp .env.example .env
   # Edit .env and fill in your API keys
   ```

5. **Google Docs OAuth setup (for Phase 2):**
   - In Google Cloud Console, enable **Google Docs API**.
   - Create an OAuth 2.0 Client ID for **Desktop App**.
   - Download the client secret JSON file and save it as `credentials.json` in the project root.

---

## Usage Workflow

### 1. Tag Clips
```bash
# Default: High-speed native video recognition using Gemini 3.8 Flash
python clip_tagger_gemini.py --folder /path/to/clips/RolandGarros2024 \
    --tournament "Roland Garros 2024" --surface "Clay"

# Optional: Fall back to ffmpeg frame extraction
python clip_tagger_gemini.py --folder /path/to/clips/RolandGarros2024 \
    --use-frames

# Optional: Adjust retry attempts (default is 5 with exponential backoff for 503 spikes):
python clip_tagger_gemini.py --folder /path/to/clips/RolandGarros2024 \
    --max-retries 7

# Optional: Switch model if 3.8 is under sustained regional high demand:
python clip_tagger_gemini.py --folder /path/to/clips/RolandGarros2024 \
    --model gemini-2.5-flash
```

### Standalone DaVinci Resolve Catalog

The separate cataloger exports structured metadata and keywords for DaVinci Resolve:

```bash
# Catalog clips from 01_Unprocessed/ in the library directory.
python clips_catalog/tag_clips.py --library-dir /path/to/tennis-library

# After editing catalog.json, rebuild keywords and metadata.csv without Gemini.
python clips_catalog/tag_clips.py --library-dir /path/to/tennis-library --sync-only
```

It defaults to `gemini-3.5-flash-lite`, records a specific Grand Slam when visually identifiable, and requires descriptions to name every identified player. `--sync-only` atomically rebuilds catalog keywords and `metadata.csv`. See [the cataloger guide](clips_catalog/README.md) for setup, library layout, and keyword conventions.

### 2. Search Clips
```bash
python clip_search_gemini.py --folder /path/to/clips/RolandGarros2024 \
    --query "Alcaraz running forehand winner break point"
```

### 3. Match Script to Clips
```bash
python voiceover_matcher.py \
    --doc "https://docs.google.com/document/d/YOUR_DOC_ID/edit" \
    --library /path/to/clips/RolandGarros2024/clip_library.json
```

### 4. Generate Voiceover Audio (Gemini TTS)
```bash
# Generate individual segment WAV files (Algenib voice, gemini-3.8-flash-lite-tts, temperature 1.0,
# speech style "warm and neutral delivery with micro-pauses"; script text is sent verbatim):
python generate_voiceover.py --script /path/to/script.txt

# Customize voice or style (--style none / TTS_STYLE="" disables it; TTS_TEMPERATURE overrides temperature):
python generate_voiceover.py --script /path/to/script.txt --voice Puck
python generate_voiceover.py --script /path/to/script.txt --style "High-energy match commentator"

# Regenerate specific paragraphs only (e.g. segments 2 and 4):
python generate_voiceover.py --script /path/to/script.txt --segments 2,4

# Preview available voices:
python generate_voiceover.py --list-voices
```

### 5. Populate DaVinci Resolve Timeline
```bash
# Timestamp-accurate placement with Whisper:
python resolve_populator_v2.py \
    --plan /path/to/clips/RolandGarros2024/edit_plan.json \
    --clips /path/to/clips/RolandGarros2024 \
    --voiceover voiceovers/script/voiceover.wav
```

---

## Resolve Marker Guide

- 🟢 **Green**: High confidence clip match
- 🟡 **Yellow**: Medium confidence (quick review recommended)
- 🔴 **Red**: Low confidence / placeholder (replace manually)
- 🔵 **Blue**: Whisper alignment fallback (check timeline position)

