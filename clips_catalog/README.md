# Tennis clips cataloger

This standalone pipeline labels raw tennis cuts with Gemini, stores a resumable catalog, and exports a DaVinci Resolve metadata CSV. The JSON catalog is the source of truth; the CSV is regenerated from it and should not be edited directly.

## Library layout

Choose a library directory outside the repository so media and generated output stay local:

```text
tennis-library/
├── 01_Unprocessed/       # Add raw video files here
├── 02_Cataloged/         # Processed files, grouped by the first player slug
│   ├── carlos-alcaraz/
│   └── _unassigned/
├── catalog.json          # Catalog and processing checkpoint
└── metadata.csv          # Resolve import generated from catalog.json
```

The script creates the two folders and an initial catalog as needed. Supported input extensions include MP4, MOV, MKV, AVI, M4V, MPEG, MPG, and WebM. Processed names use stable sequential IDs (`TEN-000001_<original-name>`); file hashes are stored before files are moved. Clips without identified players go into `_unassigned`.

## Setup and run

Use Python 3.10-3.12 (Python 3.9 is unsupported), install this pipeline's dependencies, and set a Gemini API key. If an existing `.venv` was made with Python 3.9, create a fresh environment with a supported interpreter:

```bash
python3.10 -m venv .venv310
source .venv310/bin/activate
python -m pip install -r clips_catalog/requirements.txt
export GEMINI_API_KEY="your-api-key"
python clips_catalog/tag_clips.py --library-dir /path/to/tennis-library
```

The default model is `gemini-3.5-flash-lite`; use `--model` only when you want to select a different model. The default pause between clips is 1.5 seconds (`--pause`), and transient 429/RESOURCE_EXHAUSTED, 5xx, and timeout errors are retried up to six times (`--max-retries`) with capped exponential backoff and jitter. Each successful clip is checkpointed to `catalog.json`. Gemini temporary uploads are deleted after each clip.

For a first run, put about 50 representative clips in `01_Unprocessed/` as a pilot. Inspect the resulting tags and edit `catalog.json` if needed. Then run:

```bash
python3 clips_catalog/tag_clips.py --library-dir /path/to/tennis-library --sync-only
```

`--sync-only` skips Gemini and rebuilds `metadata.csv` from the catalog, making it safe to regenerate after manual catalog edits. Keep the JSON structure and strict metadata enums valid.
During `--sync-only`, the script rebuilds each record's `keywords` list from structured metadata and writes the
catalog atomically before regenerating `metadata.csv`. Legacy records without `grand_slam` remain valid and
produce no Grand Slam tag. Generated descriptions must name every identified player; generic phrasing is used
only when no players are identified.
The optional `year` field records a four-digit year only when it is clearly visible in the clip; otherwise it is
null. A manually entered non-null catalog year is retained by `--sync-only`, which also rebuilds its
`year-<YYYY>` keyword. Older records without a year remain valid and export a blank Year value.
Player folders and player keywords use canonical full-name slugs, such as `jannik-sinner` and `carlos-alcaraz`
(`player-jannik-sinner` and `player-carlos-alcaraz` in keywords). During `--sync-only`, legacy last-name player
names in catalog records are normalized to these canonical names and their keywords are rebuilt; existing files
are not moved between folders.

To populate clip durations separately, install `ffprobe` and run:

```bash
python3 clips_catalog/tag_clips.py --library-dir /path/to/tennis-library --populate-durations
```

The duration post-pass reads catalog records, resolves each `relative_path` from the library directory, and stores
the media duration rounded to hundredths of a second as `duration_sec`. Existing numeric values are left unchanged;
add `--force-durations` to recompute them. Missing `ffprobe`, unreadable files, and invalid media leave a blank
duration in the CSV without stopping the pass. The catalog is atomically checkpointed only when durations change.
Duration collection is opt-in and does not run during ordinary tagging or `--sync-only`; the two modes can be
combined explicitly. `metadata.csv` uses the headers `Clip Name`, `Keywords`, `Description`, `Duration (s)`,
and `Year`.

## DaVinci Resolve

Import the generated CSV with **File > Import Metadata TO > Media Pool**. Import the clips from `02_Cataloged/` into the Media Pool, then select the matching folder or clips for the metadata import. Keywords are comma-separated in the CSV cell.

Smart Bin keyword conventions are intentionally distinct:

- Players: `player-<full-name-slug>` (for example, `player-jannik-sinner`, `player-carlos-alcaraz`)
- Court surfaces/locations: `court-clay`, `court-grass`, `court-hard`, `court-indoor`, or `court-outdoor`
- Shot actions: `shot-forehand`, `shot-backhand`, `shot-serve`, `shot-return`, `shot-drop-shot`, or `shot-volley`

Other action tags such as rally, celebration, or interview are included in generated keywords. Grand Slam
tournaments use `slam-australian-open`, `slam-french-open`, `slam-wimbledon`, or `slam-us-open` when clearly
identified. All identified players are retained in the catalog and CSV keywords; the first player determines
the destination folder.
