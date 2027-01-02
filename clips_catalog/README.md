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

Tagging runs in batches: `--batch-size N` (default **50**, `0` = no limit) tags at most N clips per run, in sorted filename order, then runs the normal duration fill and `metadata.csv` sync and prints how many clips were processed and how many remain in `01_Unprocessed/`. Rerun the same command for the next batch. **Behavior change:** earlier versions processed every clip in one run; pass `--batch-size 0` to restore that. A clip that fails (after retries) aborts the run with an error and stays in `01_Unprocessed/`; it is not skipped, so a rerun hits it first and fails loudly again until it is fixed or removed. `--sync-only` ignores `--batch-size`.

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

At the end of each tagging run and during `--sync-only`, the script automatically checks cataloged clips with
`ffprobe` and fills missing `duration_sec` values from each record's library-relative `relative_path`. Durations
are rounded to hundredths of a second; existing numeric values are left unchanged unless `--force-durations` is
provided. Install `ffprobe` (included with FFmpeg) for duration metadata. Missing `ffprobe`, unreadable files, and
invalid media leave unavailable durations blank in the CSV without stopping the run. The catalog is atomically
checkpointed when a duration changes. `metadata.csv` uses the headers `Clip Name`, `Keywords`, `Description`,
`Duration (s)`, and `Year`.

## Reviewing `_unassigned` clips

```bash
python clips_catalog/assign_clips.py --library-dir <library> [--no-open]
```

Steps through catalog clips in `02_Cataloged/_unassigned/` that are not yet `reviewed`, opening each with macOS `open` (skip with `--no-open`). Per clip, enter one of:

- **Player names**, comma-separated (`sinner, alcaraz`). Known last names expand via `PLAYER_ALIASES` plus learned aliases in `clips_catalog/player_aliases.json`; an unknown player must be typed in full (`brandon nakashima`) and you are asked whether to remember the last name. The description is rewritten locally to name the players, the file moves to `02_Cataloged/<first-player>/`, keywords are rebuilt, and `reviewed` is set.
- **`g`**: generic content. Pick one or more of `stadium`, `crowd`, `empty-court`, `trophy-ceremony`, `other` (names or numbers). Stored as `content_tags` and emitted as plain keywords (also preserved by `--sync-only`); the file stays in `_unassigned/` and `reviewed` is set.
- **`x`**: trash a low-quality clip. The file moves to `<library>/_trash/` (never deleted) and the record is kept with `discarded: true`, `reviewed: true`. Trashed clips are omitted from `metadata.csv` (and so from the Resolve import) and are ignored by `--sync-only` duration fill; delete `_trash/` yourself when ready.
- **`s`** skip (shown again next run), **`u`** undo the last assignment only (including a trash), **`q`** save and quit.

**Batch by filename:** `python clips_catalog/assign_clips.py --library-dir <library> --from-filenames` applies immediately, with no preview or prompts. Every unreviewed `_unassigned` clip whose filename contains exactly one known player (alias or full name, case-insensitive, whole tokens only, e.g. `08_sinner_serve.mp4`) is assigned the same way as the interactive player flow (file moved, `relative_path`, `metadata.players`, description, keywords updated). Clips with no match or several different players are left untouched for normal review. Existing destination files are never overwritten; a clip that fails is reported and skipped. The catalog is backed up first, and a summary lists what was assigned and what is left.

`catalog.json` is backed up (`catalog.json.bak-<timestamp>`) at the start of each run and written atomically after every clip. On exit, missing durations are filled and `metadata.csv` is rebuilt. Optional record fields `content_tags` and `reviewed` are only used by this tool and `--sync-only` keyword rebuilding.

## DaVinci Resolve

Import the generated CSV with **File > Import Metadata TO > Media Pool**. Import the clips from `02_Cataloged/` into the Media Pool, then select the matching folder or clips for the metadata import. Keywords are comma-separated in the CSV cell.

## QA plan and DaVinci Resolve Lua timeline

`match_timeline.py` can create an auditable, ordered `timeline_plan.json` and a DaVinci Resolve Lua script from the same script and catalog. The catalog default is `clips_catalog/catalog.json` to match this repository's layout; the media root defaults to `/Users/donhoang/02_Cataloged`. Relative paths are rooted there, and a leading `02_Cataloged/` is removed before resolution. Use `--media-root` for another library.

```bash
python3 clips_catalog/match_timeline.py \
  --script /path/to/script.md \
  --catalog /path/to/tennis-library/catalog.json \
  --media-root /path/to/tennis-library/02_Cataloged \
  --plan-out timeline_plan.json \
  --lua-out /tmp/build_tennis_timeline.lua \
  --sample
```

By default, or with `--all`, matching uses every usable, non-discarded catalog clip. `--sample` selects the stable IDs `TEN-000014`, `TEN-000011`, `TEN-000003`, `TEN-000013`, `TEN-000016`, and `TEN-000018` in that order. Missing IDs and files are recorded in the plan audit; no other clips are substituted into the sample. Matching uses the shared built-in and learned player aliases, structured actions for strokes, tournament, surface, year, quality flags, pacing and keyword overlap. Player conflicts use structured player metadata, not names mentioned in descriptions. Explicit player, surface, tournament and year conflicts are penalized; unknown metadata is not treated as a conflict. If learned aliases cannot be read, a warning is emitted and built-in aliases are used. The documented cinematic-hook preference is applied to the first beat.

**Multi-clip beats.** Catalog clips are pre-cut segments and are never trimmed. Each beat uses the best combination of 1–3 clips (from the top-20 shortlist) whose total duration fits the narration estimate at 162 wpm with at most ~1s overrun; overrun is carried into the next beat's available time (cumulative drift stays ≤ ~1s), and a short combination leaves a short empty gap (gaps over 1.5s warn as possible missing footage). Duration fit is scored hard so one long clip does not swallow a beat that should cut; shot-length pacing is a soft preference by section role (first section hook 1.5–2s, middle analysis 3–4s, last final 2–3s; a single section is the hook). Clips within a beat prefer the intended subject. Repeating a `clip_id` in adjacent beats is blocked; exact-clip reuse (clip identity = moment identity) costs 10 per previous use capped at 12, with no source cooldown — a fresh mediocre clip beats reusing a perfect repeat. Surface and tournament streaks and identical consecutive stroke/angle tags are also penalized. When there is a comparably scored alternative, a clip uniquely matching a later player-and-stroke beat is reserved. A selection scoring below 6 is explicitly flagged in `penalties_applied` as "no good match — needs a clip or a script tweak", rather than silently preferring generic footage.

The plan is written before the Lua output and is the QA handoff. Each beat row contains `beat_index`, `beat_text`, `clip_id`/`resolved_path` (first clip, for compatibility), `clips` (all 1–3 clips in order with full durations), `player`, `stroke`, `tournament`, `surface`, `duration_sec` (total clip duration), `target_duration_sec`, `section_role`, `available_duration_sec`, `planned_start_sec`, `planned_duration_sec`, `gap_sec`, `overrun_sec`, `placeholder_group`, `match_score`, `penalties_applied`, `exists_on_disk`, `description`, `placeholder`, `placeholder_reason`, `intended_subject`, and `visual_intent`; plan `version` is 2 and top-level `warnings` lists long gaps; missing catalog entries are listed separately under `missing_candidates`.

**Placeholder rows (intentional empty slots).** Beats the style rules say to leave empty become placeholder rows instead of forced clip picks: `placeholder` is one of `chart`, `injury`, `historical`, `blind_hook`, `named_match`, `sequence_missing`, or `manual`, `placeholder_reason` explains why, and `clip_id`/`resolved_path` are `null`. Deterministic detection is conservative: explicit chart/graphic language; injury/absence language (sidelined, recovering, surgery, will miss, …); a first beat naming "Player A/B" or a blind test; a pre-2020 benchmark year naming a player with no catalog footage; a Grand Slam final/semifinal/match-point beat when the catalog has no footage from that tournament; or a serve-plus-one sequence beat when the catalog uses `full_point_sequence` tagging but no flagged clip fits the subject (`sequence_missing` — with no sequence tagging at all, sequence beats match normally and Gemini may still propose the placeholder). Empty chart/blind-hook slots reserve space for the full-screen graphic/Remotion render (pre-rendered or to be rendered); B-roll is never layered under a graphic. The stand-in close-up/reaction fallback applies only to ordinary beats, never to named-match, historical, injury, or blind-hook beats. Logos, watermarks, static cards, and audio stems/SFX are excluded from candidates as non-B-roll. An optional catalog `full_point_sequence` flag (structured field, top-level or in `metadata`, or a `full-point-sequence` keyword) marks clips containing a full sequence from one point and is a strong preference on sequence beats; unflagged clips remain eligible. Genuinely ambiguous pronoun antecedents default to the section subject and are flagged `ambiguous_pronoun` in the AI rationale (a rationale flag, not a placeholder kind). The closing shot matches the script's verdict subject; the end-screen tease is manual. Anything else is matched normally, and Gemini may still propose a placeholder in AI review. Consecutive chart beats in one section merge into one placeholder gap spanning the section (`placeholder_group`; one infographic covers a whole argument lens), in both Lua and FCPXML. Unfilled placeholders are listed in the run output, render in the Resolve Lua as a timed blank gap on the video track, sized to the beat's `target_duration_sec` (the Lua places clips by absolute `recordFrame` from the timeline start and advances its cursor past placeholders without appending), ready for the manual footage/graphic and as gap elements in FCPXML. To fill one, edit its `clip_id` and `resolved_path` in the plan (keep the `placeholder` kind); `--from-plan` then treats it as a normal row. Older plans without the placeholder/subject fields (or without `visual_intent`) remain valid.

**Subject inheritance.** Pronoun beats ("his serve is carrying him") are ranked as if they named the resolved subject: each section's most-mentioned player is its subject, comparison sections (two recurring subjects) alternate across consecutive unnamed beats, and a player mentioned only once in a section is a benchmark cutaway who does not replace the tracked subject. The resolved player is recorded per row as `intended_subject` and feeds deterministic ranking, AI shortlists, and wrong-player penalties. `description` is the selected catalog clip's description (JSON `null` when missing or empty, and on unresolved rows); it is used for text and intent matching and appears in the plan, but is not written to Lua or changed in the catalog. If a beat has no usable selection, the plan is still written with an unresolved row and no Lua file is generated. The default Lua destination is `~/Library/Application Support/Blackmagic Design/DaVinci Resolve/Fusion/Scripts/Utility/build_tennis_timeline.lua`.

**Visual intent (debugging label).** Every plan row (and FCPXML/standalone match) carries `visual_intent`: what the beat's visual is *for*, from a fixed vocabulary — `evidence` (prove a specific event/claim), `illustration` (make a general statement tangible), `technical` (shot mechanics/sequence, e.g. serve-plus-one), `comparison` (two-player contrast), `graphic` (chart/full-screen graphic), `emotional` (celebration/reaction/pressure). A deterministic keyword classifier proposes it; precedence when several apply is graphic > comparison > technical > emotional > evidence > illustration (a chart beat naming two players is still a graphic; "lifting the trophy" is emotional while "won two titles" is evidence). It is explanatory only: it never feeds scoring, shortlists, or AI acceptance. Gemini sees it in the review payload and may return a corrected `visual_intent` per beat; valid corrections are recorded on the row and in the review record, invalid values are ignored, and neither affects clip acceptance. Legacy rows without the field load with it absent (treated as `null`, not reclassified). The shot list shows it per beat. Its purpose is QA diagnosis: distinguishing "system misunderstood the narration" from "system understood but found no suitable footage".

**Beat grouping.** Rhetorical fragment sentences (four words or fewer, no named player, no concrete visual subject — "Six.", "Systemic.", "Aces are the headline.") group under the neighboring beat's clip in body/graphic sections; hook fragments may take their own quick cut. Short concrete beats ("The crowd erupts.") stay separate. Named-player list sentences split per item; other list sentences ("Indian Wells, Miami, Monte-Carlo, and Shanghai") are one beat held under one clip.

**Style metadata (moment, shot, tone).** Clips carry style sets inferred by keyword from description/keywords/tags, with structured catalog fields taking precedence per category when present (`moment_type`, `shot_type`/`framing`, `tone`/`mood`, `actions`). Vocabulary: moment types `winning-moment` / `trophy-lift`; shot types `close-up` / `reaction` / `wide-rally`; tones `relentless`, `controlled`, `explosive`, `volatile`, `dejected`, `triumphant`, `reflective`; shot-topic actions `serve`, `serve-plus-one`, `double-fault`, `return`. Scoring: trophy/title beats prefer moment footage (+10) and alternate winning moment vs trophy lift (repeating the previous trophy clip's moment type costs 16); moment footage is not penalized on non-trophy beats (title-centric edits saturate trophy B-roll); hook and pressure/momentum beats prefer close-up/reaction (+4); beats or section names signalling an archetype register (relentless, methodical/safe hold machine, volatile chaos engine, …) prefer matching tone (+6) and penalize the opposite register (−3); shot-topic action matches add +5, and a beat naming serve-plus-one/double-fault penalizes clips that do not show it (−4). Style weights sit below player identity (+14) and wrong-player penalties, so tone never overrides showing the right player.

**QA correction log.** During manual QA, record every replacement *and why* in the plan's top-level `qa_corrections` list (empty by default; created on first use, so older plans work):

```bash
python3 -m clips_catalog.qa_corrections add --plan timeline_plan.json \
  --beat 12 --category wrong_tone \
  [--replacement-clip-id TEN-000123] [--replacement-path /path/to/clip.mp4] \
  [--note "too celebratory for the prosecution section"]
python3 -m clips_catalog.qa_corrections list --plan timeline_plan.json [--json]
python3 -m clips_catalog.qa_corrections summary --plan timeline_plan.json [--json]
```

Categories are fixed: `wrong_player`, `wrong_match_or_era`, `wrong_action`, `wrong_tone`, `poor_quality`, `doesnt_communicate`, `repetitive`, `missing_footage`, `incorrect_placeholder`. Each entry snapshots the beat text, original clip/placeholder, `intended_subject`, and `visual_intent`, plus replacement, note, and timestamp. When the plan's `ai_review` block shows the replaced clip was Gemini's applied choice, the entry also records `was_ai_choice` and its deterministic `ai_score_delta` (negative = Gemini picked a lower-ranked candidate), so a production run shows whether Gemini's lower-ranked picks survive QA; the summary counts those separately. The tool only logs — it never edits beat rows. Corrections survive an `--ai-review-plan` rerun. These labeled corrections are the future eval/candidate-recall data; log the reason, not just the swap.

**Production validation checklist.** On the next real run, before adding rules: verify `intended_subject` against the narration on sampled beats; check named-match requirements are respected; confirm graphics produce correctly timed blank gaps in Resolve and subsequent clips land after them; check continuous technical sequences (serve-plus-one) are one clip from one point; review tone/shot-type appropriateness; inspect catalog audit warnings; and record every manual QA replacement with its category (above).

**Catalog audit.** Report metadata coverage (structured players, duration, tournament, moment/shot/tone) without needing media files:

```bash
python3 -m clips_catalog.audit_catalog --catalog clips_catalog/catalog.json [--json]
```

**Evaluation harness.** Deterministic matching (no AI) over a labeled golden set (`clips_catalog/eval_golden.json`: synthetic beats modeled on the long-form scripts, no script text reproduced) reporting top-1 subject accuracy, top-20 shortlist subject coverage, placeholder precision/recall, trophy moment-type accuracy and alternation compliance, tone accuracy, and visual-intent accuracy:

```bash
python3 -m clips_catalog.eval_clip_selection [--golden path.json] [--json]
```

To label a real held-out video or QA swaps, add sections to the golden file in the same shape: `{"name": ..., "beats": [{"text": short excerpt, "expected_subject": slug-or-null, "expected_placeholder": kind-or-null, "expected_moment_type": optional, "expected_tone": optional, "expected_visual_intent": optional}]}` plus the catalog records that were available. Beat counts must match what the splitter produces (fragments group), or the harness fails loudly on alignment.

Resolve beat duration is estimated from word count at 162 words per minute (mean narration pace across finished timelines), with a one-second minimum; it is not synchronized to voiceover timestamps. Clips are appended in full and never trimmed; combinations that come up short leave an empty gap, and overrun carries into the next beat. Unknown source duration uses a ~3s effective length for fit scoring and a modest ranking penalty. Verify timing in Resolve, particularly with mixed frame rates. When manually swapping clips in the plan, also update `clips` and `duration_sec`.

After reviewing or swapping clip IDs and paths in the plan, regenerate Lua without reading the script or rerunning matching:

```bash
python3 clips_catalog/match_timeline.py \
  --from-plan timeline_plan.json \
  --media-root /path/to/tennis-library/02_Cataloged \
  --lua-out /tmp/approved_tennis_timeline.lua
```

`--from-plan` accepts older one-clip plans without `description`, `target_duration_sec`, the placeholder/subject fields, `visual_intent`, or the multi-clip fields; clips are appended untrimmed and recorded gaps render as blank space. Unfilled placeholder rows are accepted and render as timed blank gaps in the Lua timeline (legacy rows without `target_duration_sec` use the 162 wpm beat-text estimate; merged chart groups render as one gap). If present, `description` must be a string or `null`, `target_duration_sec` must be positive, and any other unexpected field is rejected. It validates every row and checks media paths against the selected media root. Missing files are explicitly warned about and excluded; no Lua is written if none of the approved rows points to an existing file. The Lua writer keeps the 24 fps, 1920x1080 Resolve setup, creates a new timeline, imports and appends clips, and logs import/append failures as `FAILED:`.

### AI section review (second phase)

After deterministic matching, every normal run (`--script`) sends the full script as pacing/story context plus one section at a time to Gemini, which proposes an ordered list of 1–3 `clip_ids` per beat from each beat's deterministic shortlist (a single `clip_id` is also accepted). Proposals are validated (same section, every beat once with unchanged text, clips shortlisted for that beat, safe paths inside the media root, files exist, no repeats within a beat or across adjacent beats/section boundaries, total duration within the beat's available time plus ~1s overrun, intentional placeholders preserved). Instead of clips, a beat may return a `placeholder` kind (see placeholder rows above) to leave the slot empty, and may return a corrected `visual_intent` label (recorded for debugging; never affects acceptance); deterministic placeholders are preserved when AI review fails or is rejected. A valid proposal is accepted even when its deterministic score is lower; the rescored delta is recorded. An invalid proposal, API failure, or a missing `GEMINI_API_KEY` keeps that section's deterministic rows, prints a prominent warning, and the run still exits 0. There is no opt-out flag.

- Model: `gemini-3.5-flash-lite` (override with `TIMELINE_AI_MODEL`); key from `GEMINI_API_KEY`.
- Bounds: up to 20 candidates per beat, reduced for large sections to keep the union within 400 clips; the deterministic choice is retained in each shortlist. The complete payload is limited to 300 KB; sections exceeding that or 400 beats fall back. The full catalog may exceed 400 clips. There are up to 3 attempts, 60 s timeout each, with 2 s then 4 s backoff. No video bytes are sent.
- Preferences live in the project-root `clip_selection_rules.md` (not overridable) and feed the AI prompt; the documented cinematic-hook preference is also reflected in deterministic scoring.
- The plan gets a top-level `ai_review` block (status, model, per-section status, fallback reasons, deterministic scores and deltas, source script SHA-256). AI-selected beats use the same row schema, `--from-plan` ignores `ai_review`, and Lua never contains AI metadata.

Re-run only the AI phase for a saved plan:

```bash
python3 clips_catalog/match_timeline.py --ai-review-plan timeline_plan.json \
  --plan-out timeline_plan.json --lua-out /tmp/build_tennis_timeline.lua
```

`--ai-review-plan` reads the plan's `source_script` (it must exist and match the recorded hash), rebuilds a fresh deterministic baseline from that script and the current catalog (never from previously AI-applied rows), then runs AI and writes the plan and Lua. The plan records its `catalog` path (top-level, like `media_root`) and the rerun defaults to it; plans without one require an explicit `--catalog`, and an explicit `--catalog` always wins. The plan's media root and selection mode are used unless `--media-root` / `--sample` / `--all` is given. It cannot be combined with `--from-plan`, `--script`, `--audio-dir`, `--review` or `--include-audio`.

Deterministic ranking also uses beat intent (cinematic, trophy, close-up, statistics, negations such as "not a close-up") against clip keywords and descriptions, and penalizes a third consecutive clip of the same player when the beat does not name them. The QA plan, FCPXML and standalone Resolve workflows share the scoring core; their duration, reuse and output policies remain specific to each workflow.

## FCPXML draft timeline matching

The earlier voiceover/FCPXML workflow remains available by supplying `--audio-dir`. WAVs are paired to script sections by leading numeric prefixes when possible, then by sorted order. A section/audio count mismatch is reported and stops output generation so content cannot be silently dropped. WAV durations are read locally with `ffprobe`; install FFmpeg before running.

```bash
python3 clips_catalog/match_timeline.py \
  --catalog /path/to/tennis-library/catalog.json \
  --script /path/to/script.md \
  --audio-dir /path/to/voiceovers \
  --output-fcpxml draft_timeline.fcpxml \
  --output-shotlist shot_list.md \
  --draft-json draft_matches.json \
  --fps 30 \
  --include-audio
```

Scripts may use Markdown headings with body text or blank-line-separated blocks. Use matching leading numbers in section headings and WAV filenames, such as `## 2 Finals` and `02_finals.wav`. In FCPXML mode, the catalog's `relative_path` values resolve from the catalog file's directory; `file_path` is also accepted. The matcher records selected paths (1–3 untrimmed clips per beat), alternatives, scoring context, and frame-aligned timing including gaps/overrun in its draft JSON; FCPXML places clips back-to-back at full length with explicit gap elements.

Review is opt-in. The script does not call a model by itself: `--review` without a configured provider records a transparent `skipped` status and note. To enable review, set `TIMELINE_REVIEWER=package.module:function` to a Python callable accepting `(payload, model=...)`; `--reviewer-model` supplies its model identifier (or may itself be `module:function`). For each beat, the hook receives script text and duration, the chosen candidate, runner-ups, and prior selected file paths—not media bytes—and returns a mapping with optional `flags`, `notes`, and `swap_to`. Swaps are applied only when `swap_to` is one of that beat's supplied runner-ups. No network/model dependency is added by this script.

## DaVinci Resolve Lua timeline generator

`generate_resolve_timeline.py` is a separate, script-driven alternative to the FCPXML exporter above; it does not replace or remove the FCPXML matching workflow. It reads a plain-text or Markdown script, splits its lines into sentence beats, and matches them against existing catalog media using player names, tournament and year cues, shot/action tags, descriptions, filenames, and paths. Reused clips are skipped while unused alternatives are available, and adjacent beats use different clips whenever more than one candidate exists. Missing or unsafe paths are reported and excluded; generation stops if no usable media remains.

This workflow uses the same multi-clip combination matching (1–3 untrimmed clips per beat, gaps explicit, consecutive chart beats merged) and appends clips in full.

The default catalog is `clips_catalog/catalog.json`, the default media root is `/Users/donhoang/02_Cataloged`, and the default generated Lua file is `~/Library/Application Support/Blackmagic Design/DaVinci Resolve/Fusion/Scripts/Utility/build_tennis_timeline.lua`. Use `--media-root` and `--output` to override those locations. By default all usable catalog clips are candidates; `--sample` uses a deterministic sample of 20 clips, or pass a count such as `--sample 8`. `--all` explicitly selects the full catalog.

```bash
python3 clips_catalog/generate_resolve_timeline.py \
  --catalog /path/to/tennis-library/catalog.json \
  --script /path/to/script.md
```

For a quick subset or alternate output path:

```bash
python3 clips_catalog/generate_resolve_timeline.py \
  --catalog /path/to/tennis-library/catalog.json \
  --script /path/to/script.md \
  --media-root /Users/donhoang/02_Cataloged \
  --sample 8 \
  --output /tmp/build_tennis_timeline.lua
```

The command prints the number of matched beats and writes a Lua script that sets the active project's timeline to 24 fps and 1920x1080, creates a new timeline, then imports and appends every matched existing clip. It logs import and append errors as `FAILED:`. The script does not delete or replace timelines. To run it, open the target project in DaVinci Resolve and choose **Workspace > Scripts > Utility > build_tennis_timeline**. The generated script is installed in Resolve's user `Fusion/Scripts/Utility` folder by default. This workflow does not use WAV voiceovers and does not alter the FCPXML exporter.

Smart Bin keyword conventions are intentionally distinct:

- Players: `player-<full-name-slug>` (for example, `player-jannik-sinner`, `player-carlos-alcaraz`)
- Court surfaces/locations: `court-clay`, `court-grass`, `court-hard`, `court-indoor`, or `court-outdoor`
- Shot actions: `shot-forehand`, `shot-backhand`, `shot-serve`, `shot-return`, `shot-drop-shot`, or `shot-volley`

Other action tags such as rally, celebration, or interview are included in generated keywords. Grand Slam
tournaments use `slam-australian-open`, `slam-french-open`, `slam-wimbledon`, or `slam-us-open` when clearly
identified. All identified players are retained in the catalog and CSV keywords; the first player determines
the destination folder.
