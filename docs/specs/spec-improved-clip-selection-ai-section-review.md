# Improved clip selection with AI section review

Status: draft, awaiting user approval. No ticket (user asked for none). Scope: `clips_catalog/match_timeline.py`, a new AI review module, tests, `clips_catalog/README.md`, and a new root-level `clip_selection_rules.md` template. Source design: `design-improved-clip-selection.md` (approved).

## Goal
Choose clips from the script's meaning and story rather than keyword overlap alone. A deterministic pass stays the reliable, offline base. A Gemini pass then rebuilds each script section for pacing and story coherence, following user preferences such as "prefer cinematic clips for the hook".

## Current behavior (baseline to preserve)
- `parse_script` splits the script into `Section`s; `split_beats` splits sections into beats; `match_beats` walks sections and beats in order and calls `score_candidates` with a running `usage` map.
- `score_candidates` scores on entities, grand slams, years, actions, cues, shared tokens, duration fit, a small generic fallback bonus, and a -30 repeat penalty when an unused clip exists. It returns a sorted list; the chosen clip plus up to three runner-ups are kept per beat.
- `--review` calls an optional `TIMELINE_REVIEWER` `module:callable` hook per beat; swaps are limited to that beat's runner-ups (`apply_review_response`, `run_review`).
- `timeline_plan.json` rows use `RESOLVE_PLAN_FIELDS` (including the DON-1 `description`); `--from-plan` validates rows exactly and generates Lua without scoring. Legacy plans without `description` remain valid.
- Candidate pools: `--sample` (fixed six clips) or `--all`.
- Catalog and media files are never modified.

## Contract

### 1. Two-phase flow
1. Parse script into sections and beats (unchanged); flatten to the existing plan rows (`build_resolve_plan`).
2. Deterministic rank per beat (`_rank_resolve_candidates`), giving the deterministic baseline plan with runner-ups.
3. AI section rebuild is a required second phase of every normal run. There is no opt-out flag. Failure or missing credentials never blocks output (see 5).
4. Sections are processed sequentially in script order; each is validated before the next is sent (see 4).
5. Write `timeline_plan.json` (with the top-level AI audit block), then Lua. The plan is written before Lua, as today.
Deterministic matching itself needs no credentials or network.

### 2. Deterministic phase additions
Keep every existing signal, repeat/streak safeguard, and the hard rules (no clip in adjacent beats, missing media unusable, no unsafe path). Add:
1. Beat intent classification: literal, player/action-specific, statistic/context, emotional, transition, abstract/generic.
2. Positive intent signals: player, shot, tournament, surface, angle, occasion, crowd, trophy, stadium, serve, rally, celebration.
3. Negative intent where the script clearly excludes a type or context (e.g. close-up vs court-wide view).
4. Catalog descriptions and keywords as weighted evidence rather than exact string matches.
5. Penalties for clip/context mismatch, excessive repetition, and poor section pacing.
6. Ranked list per beat with runner-ups in the plan.
`clip_selection_rules.md` never influences these scores.

### 3. AI section rebuild
- **Full-script context, section-level proposals.** Every request carries the full script (all sections and beats, for story and pacing context) but asks Gemini to rebuild exactly one target section. The user chose section rebuild over full-timeline review; this is the resolution.
- **Order.** Sections go in script order. Section N's request includes the already-final choices of sections 1..N-1 (AI-accepted or deterministic fallback) and the deterministic choices for N+1.. as context.
- **Eligible catalog payload.** Each request includes metadata for every usable catalog clip in the active candidate pool (`--sample` or `--all`, same pool as the deterministic pass): clip ID, description, keywords, player, stroke, tournament, surface, duration. No media bytes or frames. Default payload cap: 400 clips and about 300 KB of JSON per request (constants; values are a builder default, adjustable in code). If the eligible pool exceeds the cap, the AI review for that section is skipped, the limit is recorded, and the deterministic section is kept; clips are never silently truncated.
- **Rules file.** The project-root `clip_selection_rules.md` (fixed path, not overridable) is sent as user preferences, not hard constraints.
- The model may reassign any beat in the target section to any eligible catalog clip. It may not invent a clip or path, pick a missing/unusable file, repeat a clip in adjacent beats, drop or duplicate a beat, produce unsafe paths, or change beat text.
- **Output** (structured JSON): `section_id`, and per beat `beat_index`, `clip_id`, optional `rationale`; plus `rules_report`: list of `{rule, applied: bool, reason}`.
- **Hook.** Gemini is called through a high-level hook following the `TIMELINE_REVIEWER` convention: a callable taking a payload dict and model and returning a parsed JSON dict. The default implementation uses `google-genai` with `GEMINI_API_KEY` and `MODEL = "gemini-3.5-flash-lite"` (same as `tag_clips.py`; model override via env var such as `TIMELINE_AI_MODEL`). Tests inject a fake hook; no network in tests.
- **Bounds.** 1 attempt + 2 retries, per-attempt timeout 60 s, exponential delay 2 s then 4 s (bounded, no loop). Retry only on transport/timeout/rate-limit/5xx errors and malformed JSON; validation failures (section 4) are not retried.

### 4. Validation and fallback
Each section proposal is checked as a whole before being merged; rejected proposals are never partially merged and the section keeps its current deterministic choices.
- Every beat of the target section present exactly once; no extra beats; beat text unchanged.
- Every `clip_id` exists in the eligible catalog pool and resolves to a media path under the configured media root (`_resolve_media_under_root`), is a file, and is safe.
- No adjacent repeat inside the section and across both section boundaries (previous section's final choice; next section's baseline first choice). Because sections are validated sequentially, a later boundary conflict rejects that later proposal, not earlier accepted ones.
- A passing proposal is accepted even if its deterministic score is lower; the score difference is recorded, not used as a veto.
- Rejected sections record `fallback_reason`.
- Accepted rows keep the existing row schema: `clip_id`, `resolved_path`, player/stroke/tournament/surface/duration/description from the chosen record, `match_score` recomputed deterministically for the new clip (so scores stay comparable), `penalties_applied` recomputed, `exists_on_disk` true.

### 5. API failure handling
After exhausting attempts, or with no `GEMINI_API_KEY`/`google-genai`, keep the deterministic section, record status `failed`, attempts, error category (`missing_credentials`, `transport`, `timeout`, `rate_limit`, `server`, `bad_response`, `catalog_too_large`) and a safe note (no key, no raw payload). Sections already accepted stay accepted. The run exits successfully if output was written.

### 6. `clip_selection_rules.md`
Fixed path: project-root `clip_selection_rules.md`. Free-form Markdown preferences, e.g. `- Prefer cinematic clips for the first beat of the first section (the hook).` Missing file: run AI review without preferences and record `rules_file: "not_found"`. Read error: report explicitly in the audit block and skip AI review for the run, keeping the deterministic plan. Rules affect only the AI prompt, never deterministic scores.

### 7. Plan compatibility and audit fields
- Row schema, `RESOLVE_PLAN_FIELDS`, legacy-plan acceptance and exact-field row validation are unchanged. Rows contain no AI fields.
- AI provenance lives only in a new optional top-level `ai_review` object next to `version`, `beats`, `missing_candidates`. `load_approved_plan` already reads only `beats`, so plan->Lua ignores it and old plans without it stay valid. `version` stays 1.
- `ai_review` contains: `status` (`applied`, `partial`, `failed`, `skipped`), `model`, `rules_file` status, `source_script_sha256`, and a `sections` list with per section: `section_id`, `section_name`, `first_beat_index`, `last_beat_index`, `status` (`deterministic`, `ai_applied`, `ai_rejected`, `failed`, `skipped`), `attempts`, `error_category`, `fallback_reason`, `deterministic_choices` (clip IDs and scores), `ai_choices` (clip IDs, scores, per-beat rationale), `score_delta` per beat, `rules_report`.
- The section map is recorded here because rows carry no section field.
- Rerun command: new flag `--ai-review-plan PLAN.json` reruns the AI phase for a saved plan. It never treats the saved rows as the baseline:
  1. Read the plan's `source_script` (it must exist, and its hash must match `ai_review.source_script_sha256` when present; plans without `ai_review` are accepted with the hash check skipped) and `media_root`/`selection_mode`.
  2. Rebuild a fresh deterministic baseline from that script and the current catalog (`--catalog`, default unchanged) with the plan's media root and selection mode, via the same code path as a normal run. `--media-root`/`--all`/`--sample`, if given, override the plan's values and are recorded.
  3. Run the AI phase on that fresh baseline exactly as in a normal run. Previously AI-accepted rows are never used as the deterministic fallback; if AI fails, the fresh deterministic baseline is written and the failure recorded.
  4. Write the new plan to `--plan-out` (default `timeline_plan.json`; the input plan is overwritten only if the same path is given) and then Lua to `--lua-out`.
  If the source script is missing or changed, or the media root cannot be identified, the command stops with a clear error and writes nothing.
- Resolve Lua never contains descriptions or AI text.

### 8. Preserved behavior
`--sample`/`--all`, `--review` runner-up hook, FCPXML/shot list/draft JSON outputs, DON-1 description field, offline determinism, and no catalog/media mutation.

## Acceptance criteria / tests
1. Intent classification for literal, statistic, emotional, transition and abstract beats.
2. Positive/negative intent weighting; description/keyword weighting; mismatch penalties.
3. Same-player and adjacent-repeat prevention; section pacing/diversity; stable runner-up ordering.
4. A valid AI proposal applies all swaps for the section at once.
5. Invalid proposal (missing/duplicate beat, unknown ID, missing/unsafe path, adjacent repeat incl. section boundary) falls back wholly to the deterministic section.
6. API failure makes 1 + 2 attempts then deterministic fallback, with status recorded; no key means fallback without a call. Sections are sent in order with full-script context; a later cross-boundary conflict rejects only the later section. `--ai-review-plan` rebuilds a fresh deterministic baseline from the plan's source script and current catalog, never uses previously AI-accepted rows as fallback (test: saved plan containing AI choices, AI down, output equals fresh deterministic rows), and refuses a missing or changed source script. Old plans and plans with `ai_review` both pass `--from-plan`.
7. AI never changes beat text or catalog data.
8. Rules file affects only the AI prompt, not deterministic scores; missing file recorded; read error reported with deterministic fallback.
9. Accepting a lower-scoring valid AI choice records the score difference.
10. Legacy and current plans still pass `--from-plan`; Lua has no AI text.
11. Whole existing suite stays green; tests use a fake Gemini client (no network).

## Documentation
`clips_catalog/README.md` documents: the required AI phase and fallback, `GEMINI_API_KEY`, `clip_selection_rules.md`, the `ai_review` block, and `--ai-review-plan` (fresh deterministic baseline from the plan's source script, current catalog and media root; not a Lua-only operation; `--from-plan` remains AI-free).

## Out of scope
Pixel/frame review, editing catalog records or moving clips, live Resolve control, any API call required for basic matching.

## Builder defaults chosen (change only if the user objects)
Model `gemini-3.5-flash-lite` (env override `TIMELINE_AI_MODEL`); 3 attempts total, 60 s timeout, 2 s/4 s delay; payload cap 400 clips / about 300 KB; new module `clips_catalog/ai_section_review.py`; `google-genai` already pinned in `clips_catalog/requirements.txt` (verify); AI sees the same candidate pool as the deterministic pass; match_score for AI choices recomputed by the deterministic scorer.

## Open decisions
User-only: none blocking. Optional for the user: (a) whether a hard cost/size cap on very large catalogs should abort rather than skip AI (default: skip and record); (b) intent-signal weights are tuned during implementation with tests, not fixed here.
