# Tennis YouTube Channel — AI Editing Workflow

A collection of tools for tennis clip cataloging, voiceover generation, and short-form video production.

## Overview

- **Current tennis cataloger:** `clips_catalog/tag_clips.py` organizes clips and exports structured DaVinci Resolve metadata. See the [cataloger guide](clips_catalog/README.md).
- **Voiceover generator:** `generate_voiceover.py` creates cached audio segments using Gemini TTS.
- **Short-form video workflow:** see [`shorts-pipeline/README.md`](shorts-pipeline/README.md).

---

## Prerequisites

- Python 3.10–3.12
- A `GEMINI_API_KEY` for the cataloger and voiceover generator
- DaVinci Resolve to import the cataloger's generated metadata CSV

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

3. **Install the dependencies for the tool you plan to use:**
   ```bash
   pip install -r clips_catalog/requirements.txt  # Tennis clip cataloger
   pip install -r requirements.txt                # Voiceover generator
   ```

4. **Set your Gemini API key:**
   ```bash
   export GEMINI_API_KEY="your-api-key"
   ```

---

## Usage

### Tennis clip cataloger

Set the library directory outside the repository. The cataloger creates this layout:

```text
tennis-library/
├── 01_Unprocessed/       # Add raw video files here
├── 02_Cataloged/         # Processed files, grouped by the first player slug
├── catalog.json          # Resumable catalog and source of truth
└── metadata.csv          # DaVinci Resolve metadata export
```

```bash
# Catalog clips from 01_Unprocessed/ using gemini-3.5-flash-lite by default.
python clips_catalog/tag_clips.py --library-dir /path/to/tennis-library

# Rebuild keywords and metadata.csv from catalog.json without calling Gemini.
python clips_catalog/tag_clips.py --library-dir /path/to/tennis-library --sync-only
```

The default model is `gemini-3.5-flash-lite`. Descriptions name every identified player, and
specific Grand Slam tournaments are tagged when visually identifiable. `--sync-only` rebuilds
keywords from the structured catalog and regenerates the CSV without Gemini. Follow the
[cataloger guide](clips_catalog/README.md) for dependencies, detailed library behavior, and
DaVinci Resolve import instructions.

### Generate voiceover audio (Gemini TTS)

Install the root `requirements.txt` dependencies before using this script.

```bash
# Generate individual segment WAV files; script text is sent verbatim.
python generate_voiceover.py --script /path/to/script.txt

# Customize voice or style.
python generate_voiceover.py --script /path/to/script.txt --voice Puck
python generate_voiceover.py --script /path/to/script.txt --style "High-energy match commentator"

# Regenerate specific paragraphs only (e.g. segments 2 and 4).
python generate_voiceover.py --script /path/to/script.txt --segments 2,4

# Preview available voices.
python generate_voiceover.py --list-voices
```

