# Tennis YouTube Channel — AI Editing Workflow

An automated clip-finding and DaVinci Resolve timeline-population pipeline designed for tennis analysis YouTube channels.

---

## Overview

This pipeline eliminates the manual bottleneck of searching through hours of match footage to find clips that match voiceover scripts:
1. **Phase 1 (Clip Tagger):** Extracts keyframes with `ffmpeg` and uses AI Vision (Gemini / Claude) to catalog shot type, players, camera angles, and emotions into `clip_library.json`.
2. **Phase 1b (Clip Search):** Natural language & player search over your local clip library.
3. **Phase 2 (Voiceover Matcher):** Pulls the written script from Google Docs and matches sentences to optimal clips using Gemini, generating `edit_plan.json`.
4. **Phase 3 (Resolve Timeline Populator):** Connects to DaVinci Resolve via its Python API, aligns clips to voiceover audio using word-level OpenAI Whisper timestamps, and places clips with confidence markers on the timeline.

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
   python3 -m venv venv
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
python clip_tagger_gemini.py --folder /path/to/clips/RolandGarros2024 \
    --tournament "Roland Garros 2024" --surface "Clay"
```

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

### 4. Populate DaVinci Resolve Timeline
```bash
# Timestamp-accurate placement with Whisper:
python resolve_populator_v2.py \
    --plan /path/to/clips/RolandGarros2024/edit_plan.json \
    --clips /path/to/clips/RolandGarros2024 \
    --voiceover /path/to/recordings/voiceover.wav
```

---

## Resolve Marker Guide

- 🟢 **Green**: High confidence clip match
- 🟡 **Yellow**: Medium confidence (quick review recommended)
- 🔴 **Red**: Low confidence / placeholder (replace manually)
- 🔵 **Blue**: Whisper alignment fallback (check timeline position)
