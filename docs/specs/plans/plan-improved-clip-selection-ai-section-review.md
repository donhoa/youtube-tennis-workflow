# Plan: Improved clip selection with AI section review

Spec: `docs/specs/spec-improved-clip-selection-ai-section-review.md` (approved; unticketed by user request).
Risk: HIGH (deterministic scoring redesign + Gemini API integration).
Branch: `feature/improved-clip-selection-ai-section-review-phase1`.

> **Required sub-skill:** implement task-by-task with `/eq-forge:test-driven-development`; finish with `/eq-forge:finishing-a-development-branch` (Option 1, push-only). Steps use checkbox (`- [ ]`) syntax. Do NOT open a PR; the final task drafts a PR summary for the user.

## Goal
Choose clips from script meaning and story: richer deterministic scoring, then a required, fail-safe Gemini section-by-section rebuild with full-script context, validated and audited in a top-level `ai_review` block of `timeline_plan.json`. Old plans and `--from-plan` stay unchanged.

## Architecture
```text
script -> parse_script/split_beats -> build_resolve_plan (deterministic rank, NEW intent signals)
       -> section_map (section_id, first/last beat)
       -> ai_section_review.review_plan(): for each section in order
            payload(full script + catalog + rules + final prior choices) -> hook (3 attempts)
            -> validate_proposal -> accept (rescore) | fall back (record)
       -> plan["ai_review"] -> timeline_plan.json -> Lua (rows only)
--ai-review-plan PLAN.json: re-derive from plan source_script + current catalog (fresh baseline) -> same AI phase.
--from-plan: unchanged (reads only "beats").
```
New module `clips_catalog/clip_intent.py` (intent classification, pure) and `clips_catalog/ai_section_review.py` (payload, hook, validation, orchestration). `match_timeline.py` gains scoring hooks, section map, CLI wiring. No dependency or schema change to row fields.

## Tech stack (detected)
- Python 3; deps by `clips_catalog/requirements.txt` (`google-genai>=2.33.0`, `pydantic>=2.0.0`); no lockfile. Use `venv/bin/python`.
- Test runner: stdlib `unittest`. `unittest discover` finds nothing; always list modules explicitly.
- **Full suite (run after every task):**
  `FULL="venv/bin/python -m unittest clips_catalog.test_match_timeline clips_catalog.test_generate_resolve_timeline clips_catalog.test_tag_clips clips_catalog.test_assign_clips clips_catalog.test_clip_intent clips_catalog.test_ai_section_review"`
  (Task 2 creates `test_clip_intent`, Task 5 creates `test_ai_section_review`; until they exist, omit them.) Baseline before this work: `Ran 85 tests ... OK`.
- Gates that exist: the test suite and `venv/bin/python -m py_compile`. No linter or build config exists in the repo; none is planned.
- VCS: git, origin `donhoa/youtube-tennis-workflow`. Commit with trailer `Co-authored-by: Copilot App <223556219+Copilot@users.noreply.github.com>`. A preToolUse hook may deny `git commit`; never bypass it: leave changes uncommitted, list the files, report. Never commit `.venv310/`, `script.md`, `timeline_plan.json` (unrelated untracked root files; do not modify or delete). Never use `git add -A`; add explicit paths.
- Tests never call the network: inject a fake hook and patch `time.sleep`.

## Traceability IDs
Spec Contract sections: **C1** Two-phase flow, **C2** Deterministic phase additions, **C3** AI section rebuild, **C4** Validation and fallback, **C5** API failure handling, **C6** `clip_selection_rules.md`, **C7** Plan compatibility and audit fields (incl. `--ai-review-plan`), **C8** Preserved behavior.
Spec acceptance criteria 1-11 = **A1-A11**: A1 intent classification; A2 intent weighting, evidence weighting, mismatch penalties; A3 repeats, pacing, diversity, runner-up ordering; A4 valid proposal applies all swaps at once; A5 invalid proposal falls back wholly; A6 API failure, 1+2 attempts, ordering, rerun; A7 AI never changes beat text or catalog; A8 rules file only in the AI prompt, missing/read-error handling; A9 score difference recorded; A10 legacy and current plans pass `--from-plan`, no AI text in Lua; A11 suite green with a fake Gemini client.

| Contract | Tasks | Assertion | Tasks |
|---|---|---|---|
| C1 | 3, 8, 9 | A1 | 2 |
| C2 | 2, 3, 4 | A2 | 3 |
| C3 | 5, 6, 8 | A3 | 4 |
| C4 | 7, 8 | A4 | 8 |
| C5 | 6, 8 | A5 | 7, 8 |
| C6 | 5 | A6 | 6, 8, 9, 10 |
| C7 | 3, 9, 10, 11 | A7 | 7, 8 |
| C8 | 11 | A8 | 5 |
| | | A9 | 8 |
| | | A10 | 11 |
| | | A11 | 6, 12 |

## Pinned interfaces (defined here so tasks stay consistent)
- `clip_intent.classify_beat(text) -> str` in `{"literal","player_action","statistic","emotional","transition","abstract"}`.
- `clip_intent.extract_intent(text) -> {"category": str, "positive": set[str], "negative": set[str]}`; vocabulary `INTENT_TERMS` (term -> trigger words): crowd, trophy, stadium, serve, rally, celebration, cinematic, close-up, wide-shot.
- `match_timeline._intent_adjustment(beat_text, candidate) -> tuple[float, list[str]]` (penalty strings use the existing `penalties_applied` style).
- Initial weights (constants in `clip_intent.py`): `POSITIVE_KEYWORD=4`, `POSITIVE_DESCRIPTION=2`, `NEGATIVE_PENALTY=6`, `MISMATCH_PENALTY=3` (statistic/transition beat on a clip whose tags are only close-up/reaction), `SAME_PLAYER_STREAK_PENALTY=3` (third consecutive clip of the same player when the beat does not name that player). If an existing test breaks, adjust these constants, never the existing test; if an existing test asserts an exact score that cannot hold, STOP and report.
- `match_timeline.build_section_map(script_text) -> list[dict]` items `{"section_id","section_name","first_beat_index","last_beat_index"}`; beat indexes match `build_resolve_plan` row `beat_index` (blank beats skipped identically).
- `match_timeline.score_clip_for_beat(beat_text, clip_id, candidates, history) -> Optional[dict]` returns the `_rank_resolve_candidates` item for that clip, or `None` if excluded (adjacent repeat).
- `ai_section_review` public API:
  - constants `MAX_CATALOG_CLIPS=400`, `MAX_PAYLOAD_BYTES=300_000`, `MAX_ATTEMPTS=3`, `TIMEOUT_SEC=60`, `RETRY_DELAYS=(2, 4)`, `RULES_FILENAME="clip_selection_rules.md"`, `DEFAULT_MODEL="gemini-3.5-flash-lite"`.
  - `class AiReviewError(Exception)` with `.category` in `{"missing_credentials","transport","timeout","rate_limit","server","bad_response","catalog_too_large"}`, `.retryable: bool`, `.attempts: int`.
  - `load_rules(root: Path) -> tuple[Optional[str], str]`, status `"loaded" | "not_found" | "read_error: <msg>"`.
  - `build_section_payload(script_text, section, sections, plan_rows, candidates, rules, final_choices) -> dict` (raises `AiReviewError("catalog_too_large")`).
  - `gemini_hook(payload, model=None, timeout=TIMEOUT_SEC) -> dict` (default `google-genai`, `GEMINI_API_KEY`, model from `TIMELINE_AI_MODEL` else `DEFAULT_MODEL`).
  - `call_with_retries(hook, payload, model, sleep=time.sleep) -> tuple[dict, int]` returns `(response, attempts)` or raises `AiReviewError` with `.attempts`.
  - `validate_proposal(proposal, section, rows, candidates, media_root, prev_choice, next_baseline) -> dict` returns `{"ok": bool, "reason": str, "choices": {beat_index: clip_id}}`.
  - `review_plan(plan, script_text, candidates, media_root, hook, rules_root, model=None, sleep=time.sleep) -> dict` mutates `plan["beats"]` only for accepted sections and sets `plan["ai_review"]`.
- Proposal JSON: `{"section_id": str, "beats": [{"beat_index": int, "clip_id": str, "rationale": str?}], "rules_report": [{"rule": str, "applied": bool, "reason": str}]}`.
- `plan["ai_review"]` keys per spec C7: `status`, `model`, `rules_file`, `source_script_sha256`, `sections[]`, each with `section_id, section_name, first_beat_index, last_beat_index, status, attempts, error_category, fallback_reason, deterministic_choices, ai_choices, score_delta, rules_report`. Section status: `deterministic|ai_applied|ai_rejected|failed|skipped`; top status: `applied|partial|failed|skipped`.
- CLI: `--ai-review-plan PLAN.json`. `main(argv=None, reviewer_provider=None, ai_hook=None)`; `ai_hook=None` means the default `gemini_hook`.

---

### Task 1: Feature branch
**Files:** none.
**Contracts:** none.
**Assertions:** none.
**Test:** none (branch bookkeeping).
**Done when:** on branch `feature/improved-clip-selection-ai-section-review-phase1` with the baseline suite green.

Steps:
1. [ ] `git status --short` — Expected output: only `?? .venv310/`, `?? docs/`, `?? script.md`, `?? timeline_plan.json` (docs holds the spec and this plan).
2. [ ] `git fetch origin` — if it fails (`Repository not found`), note it and continue; do not change the remote.
3. [ ] `git switch -c feature/improved-clip-selection-ai-section-review-phase1` from current `main` (use `origin/main` only if fetch succeeded and main is not ahead).
4. [ ] `venv/bin/python -m unittest clips_catalog.test_match_timeline clips_catalog.test_generate_resolve_timeline clips_catalog.test_tag_clips clips_catalog.test_assign_clips` — Expected output: `Ran 85 tests` ... `OK`.
5. [ ] `git add docs/specs/spec-improved-clip-selection-ai-section-review.md docs/specs/plans/plan-improved-clip-selection-ai-section-review.md && git commit -m "chore: start feature/improved-clip-selection-ai-section-review-phase1"` (+ trailer). Expected output: commit created containing only those two paths.

### Task 2: Beat intent classification (pure module)
**Files:** Create `clips_catalog/clip_intent.py`, `clips_catalog/test_clip_intent.py`.
**Contracts:** C2.
**Assertions:** A1.
**Test:** `clips_catalog/test_clip_intent.py`.
**Done when:** `test_clip_intent` passes and the full suite is green.

Steps:
1. [ ] Create `test_clip_intent.py` (unittest) with these cases:
   - `classify_beat("Sinner serves at Wimbledon in 2024")` == `"player_action"`.
   - `classify_beat("He won 14 titles and 70 percent of matches")` == `"statistic"`.
   - `classify_beat("The crowd erupts as he lifts the trophy in tears")` == `"emotional"`.
   - `classify_beat("Meanwhile, back in the locker room")` == `"transition"`.
   - `classify_beat("Greatness is a state of mind")` == `"abstract"`.
   - `classify_beat("A forehand winner down the line")` == `"literal"`.
   - `extract_intent("Show the trophy and the crowd")["positive"] >= {"trophy","crowd"}`.
   - `extract_intent("A wide shot, not a close-up")` has `negative == {"close-up"}` and `"wide-shot"` in `positive`.
   - `extract_intent("")` returns category `"abstract"` with empty sets.
2. [ ] Run `venv/bin/python -m unittest clips_catalog.test_clip_intent` — Expected output: `ModuleNotFoundError: No module named 'clips_catalog.clip_intent'` (ERROR; the test is real).
3. [ ] Implement `clip_intent.py`: `INTENT_TERMS` (e.g. `"crowd": ("crowd","fans","stands")`, `"trophy": ("trophy","title","champion")`, `"stadium": ("stadium","arena","center court")`, `"serve": ("serve","ace")`, `"rally": ("rally","baseline")`, `"celebration": ("celebrat","erupt","lifts","roar")`, `"cinematic": ("cinematic","dramatic")`, `"close-up": ("close-up","closeup","close up")`, `"wide-shot": ("wide shot","wide-shot","court-wide","wide view")`); negation regex `\b(?:not|no|without|instead of)\s+(?:a|an|the)?\s*<trigger>`; category priority: transition cue words (`meanwhile`, `later`, `then`, `back in`) → statistic (digits, `percent`, `titles`, `record`) → emotional (`tears`, `emotion`, `erupts`, `joy`) → player_action (capitalized name token plus an action word) → literal (any stroke/action word) → abstract. Constants per "Pinned interfaces". Keep it pure: no imports from `match_timeline` (avoids cycles).
4. [ ] Re-run step 2 — Expected output: `Ran 9 tests ... OK` (tune rules until exactly these cases pass).
5. [ ] Run `$FULL` including `test_clip_intent` — Expected output: `Ran 94 tests ... OK`.
6. [ ] `git add clips_catalog/clip_intent.py clips_catalog/test_clip_intent.py && git commit -m "feat(clips): add beat intent classification"` (+ trailer).

### Task 3: Intent and catalog-quality signals in deterministic ranking
**Files:** Modify `clips_catalog/match_timeline.py`, `clips_catalog/test_match_timeline.py`.
**Contracts:** C1, C2, C7 (row schema unchanged).
**Assertions:** A2.
**Test:** new `TimelineMatcherTests` methods in `test_match_timeline.py`.
**Done when:** weighting tests pass and all pre-existing tests pass untouched.

Steps:
1. [ ] Append tests using candidate dicts shaped like `_resolve_candidate` output (keys `clip_id, resolved_path, player, players, stroke, strokes, tournament, description, surface, duration_sec, tokens, angles, tags`):
   - `test_positive_intent_prefers_matching_keyword`: beat "Show the trophy ceremony"; candidate A tags `{"trophy"}`, candidate B tags `{"forehand"}` → `_rank_resolve_candidates` ranks A first, and A's score exceeds B's by at least `POSITIVE_KEYWORD`.
   - `test_description_evidence_weaker_than_keyword`: a description-only match scores `POSITIVE_DESCRIPTION`, lower than a keyword match.
   - `test_negative_intent_penalizes_excluded_type`: beat "A wide shot, not a close-up"; a candidate tagged `close-up` carries a penalty string containing `intent mismatch` and its score is lowered by `NEGATIVE_PENALTY`.
   - `test_statistic_beat_avoids_reaction_only_clip`: statistic beat vs clip with tags `{"reaction","close-up"}` gets `MISMATCH_PENALTY`.
   - `test_intent_signals_are_deterministic_and_offline`: ranking twice returns identical order with `os.environ` patched to `{}`.
   - `test_row_schema_unchanged`: `build_resolve_plan(...)` rows satisfy `set(row) == set(RESOLVE_PLAN_FIELDS)`.
2. [ ] Run `venv/bin/python -m unittest clips_catalog.test_match_timeline` — Expected output: 5 failures (the new weighting tests); `test_row_schema_unchanged` passes immediately; all 23 pre-existing tests OK.
3. [ ] Implement `_intent_adjustment` in `match_timeline.py` (dual-import `.clip_intent` with the same `if __package__` pattern used for `generate_resolve_timeline`) and call it in `_rank_resolve_candidates` right after `_candidate_match_score`: `score += delta; penalties.extend(notes)`. Keep every existing rule and the fallback-preference block.
4. [ ] Re-run step 2 — Expected output: `Ran 29 tests ... OK`.
5. [ ] Run `$FULL` — Expected output: `Ran 100 tests ... OK`.
6. [ ] `git add clips_catalog/match_timeline.py clips_catalog/test_match_timeline.py && git commit -m "feat(clips): weight script intent and catalog evidence in ranking"` (+ trailer).

### Task 4: Pacing, diversity and stable runner-up ordering
**Files:** Modify `clips_catalog/match_timeline.py`, `clips_catalog/test_match_timeline.py`.
**Contracts:** C2.
**Assertions:** A3.
**Test:** new tests in `test_match_timeline.py`.
**Done when:** repeat, pacing and ordering tests pass; full suite green.

Steps:
1. [ ] Add tests:
   - `test_no_adjacent_repeat_across_plan`: 8-beat plan from a 3-clip fixture; no two adjacent rows share a `clip_id`.
   - `test_same_player_streak_penalty`: history of two same-player clips and a beat naming no player → the third same-player candidate carries a penalty containing `same-player streak` worth `SAME_PLAYER_STREAK_PENALTY`.
   - `test_same_player_streak_not_applied_when_named`: beat names that player → no such penalty.
   - `test_runner_up_order_is_stable`: two equal-score candidates ordered by `(-score, clip_id, resolved_path)`; repeated calls identical.
   - `test_section_diversity`: in a 6-beat section built from a fixture with 3 players, no player supplies more than 3 consecutive beats when alternatives exist.
2. [ ] Run `venv/bin/python -m unittest clips_catalog.test_match_timeline` — Expected output: failures only in the streak and diversity tests.
3. [ ] Implement the streak penalty inside `_rank_resolve_candidates` using `history[-2:]` players (compare `candidate["player"]`; skip when `candidate["players"] & features["entities"]`). Keep the sort key unchanged.
4. [ ] Re-run step 2 — Expected output: `Ran 34 tests ... OK`.
5. [ ] Run `$FULL` — Expected output: `Ran 105 tests ... OK`.
6. [ ] `git add clips_catalog/match_timeline.py clips_catalog/test_match_timeline.py && git commit -m "feat(clips): add pacing and diversity signals"` (+ trailer).

### Task 5: Section map, rules loader, AI payload builder and catalog cap
**Files:** Modify `clips_catalog/match_timeline.py`, `clips_catalog/test_match_timeline.py`; Create `clips_catalog/ai_section_review.py`, `clips_catalog/test_ai_section_review.py`.
**Contracts:** C3, C6.
**Assertions:** A8.
**Test:** `test_ai_section_review.py` (created here) and one section-map test in `test_match_timeline.py`.
**Done when:** payload, rules and section-map tests pass; suite green.

Steps:
1. [ ] In `test_match_timeline.py` add `test_build_section_map_matches_plan_indexes`: a script with two `## Section` headers (3 beats then 2 beats, one blank beat skipped) gives ranges `(1,3)` and `(4,5)` equal to `build_resolve_plan` beat indexes.
2. [ ] In `test_ai_section_review.py` add tests:
   - `load_rules` returns `(text,"loaded")`, `(None,"not_found")` for a missing file, and `(None,"read_error: ...")` when the path is a directory.
   - `build_section_payload` includes the full script text, every section's beats, the target section id, current deterministic choices for the target and later sections, final prior choices, each eligible clip's `clip_id/description/keywords/player/stroke/tournament/surface/duration_sec`, and the rules text; it contains no video/media bytes keys; `json.dumps(payload)` works.
   - It raises `AiReviewError` with `category == "catalog_too_large"` when `len(candidates) > MAX_CATALOG_CLIPS` (patch the constant to 2) or the JSON exceeds `MAX_PAYLOAD_BYTES`.
   - Rules text never changes `_rank_resolve_candidates` scores (A8).
3. [ ] Run `venv/bin/python -m unittest clips_catalog.test_match_timeline clips_catalog.test_ai_section_review` — Expected output: import errors for `clips_catalog.ai_section_review` / `build_section_map` (red).
4. [ ] Implement `build_section_map` in `match_timeline.py` (reuse `parse_script`, `split_beats` and the same blank-skip as `build_resolve_plan`) and `ai_section_review.py` with the constants, `AiReviewError`, `load_rules`, `build_section_payload`.
5. [ ] Re-run step 3 — Expected output: all tests OK, zero failures.
6. [ ] Add `clips_catalog.test_ai_section_review` to `$FULL`; run it — Expected output: `OK`, no failures.
7. [ ] `git add clips_catalog/match_timeline.py clips_catalog/test_match_timeline.py clips_catalog/ai_section_review.py clips_catalog/test_ai_section_review.py && git commit -m "feat(clips): add section map, rules loader and AI payload builder"` (+ trailer).

### Task 6: Gemini hook and bounded retries
**Files:** Modify `clips_catalog/ai_section_review.py`, `clips_catalog/test_ai_section_review.py`.
**Contracts:** C3, C5.
**Assertions:** A6, A11.
**Test:** retry and hook tests with fakes.
**Done when:** retry semantics are proven offline.

Steps:
1. [ ] Tests (fake hooks, patched sleep list, no network):
   - success on the first call → `(response, 1)`, sleep not called.
   - retryable `AiReviewError("transport")` twice then success → attempts 3, sleeps `[2, 4]`.
   - always failing retryable → raises `AiReviewError` with `attempts == 3`, category preserved, hook called exactly 3 times.
   - malformed JSON (`bad_response`, retryable) is retried; `missing_credentials` (non-retryable) stops after 1 attempt.
   - `gemini_hook` with `GEMINI_API_KEY` unset raises `missing_credentials` without importing `google.genai` (patch `os.environ`).
   - `gemini_hook` with a fake `google.genai` module injected via `patch.dict(sys.modules, ...)` returns a parsed dict, uses `TIMELINE_AI_MODEL`, applies `TIMEOUT_SEC`, and sends text only (assert no `Part.from_bytes` or file upload call).
2. [ ] Run `venv/bin/python -m unittest clips_catalog.test_ai_section_review` — Expected output: `AttributeError` failures for `call_with_retries` / `gemini_hook`.
3. [ ] Implement `call_with_retries` (3 attempts, delays `RETRY_DELAYS`, retry only when `retryable`, attach `.attempts`) and `gemini_hook` (lazy import as in `tag_clips.py`; JSON response mime type; map exceptions: timeout→`timeout`, 429→`rate_limit`, 5xx→`server`, connection errors→`transport`, JSON decode→`bad_response`, all retryable; missing key/package→`missing_credentials`, not retryable).
4. [ ] Re-run step 2 — Expected output: all tests in the module OK.
5. [ ] Run `$FULL` — Expected output: OK; no network access attempted.
6. [ ] `git add clips_catalog/ai_section_review.py clips_catalog/test_ai_section_review.py && git commit -m "feat(clips): add Gemini hook with bounded retries"` (+ trailer).

### Task 7: Section proposal validation
**Files:** Modify `clips_catalog/ai_section_review.py`, `clips_catalog/test_ai_section_review.py`.
**Contracts:** C4.
**Assertions:** A5, A7.
**Test:** table-driven validation tests.
**Done when:** every rejection class rejects the whole proposal.

Steps:
1. [ ] Tests using 3 sections (beats 1-3, 4-5, 6-7) and 5 candidates with media files in a temp media root. A good proposal returns `ok True`. Each of these returns `ok False` with the matching `reason`: missing beat, duplicated beat, extra beat, unknown `clip_id`, media deleted after load, `resolved_path` outside the media root (`..` or symlink escape), adjacent repeat inside the section, repeat against `prev_choice`, repeat against `next_baseline`, wrong `section_id`, proposal carrying a different `beat_text`. Validation must not mutate rows or candidates (deep-copy compare, A7).
2. [ ] Run the module — Expected output: failures `AttributeError: validate_proposal`.
3. [ ] Implement `validate_proposal` using `_resolve_media_under_root` (dual import); reasons come from the closed set `missing_beat, duplicate_beat, extra_beat, unknown_clip, missing_media, unsafe_path, adjacent_repeat, boundary_repeat, wrong_section, beat_text_changed, malformed`.
4. [ ] Re-run — Expected output: OK.
5. [ ] Run `$FULL` — Expected output: OK.
6. [ ] `git add clips_catalog/ai_section_review.py clips_catalog/test_ai_section_review.py && git commit -m "feat(clips): validate AI section proposals"` (+ trailer).

### Task 8: Sequential section orchestrator and audit block
**Files:** Modify `clips_catalog/ai_section_review.py`, `clips_catalog/match_timeline.py` (add `score_clip_for_beat`), `clips_catalog/test_ai_section_review.py`.
**Contracts:** C1, C3, C4, C5.
**Assertions:** A4, A5, A6, A7, A9.
**Test:** orchestrator tests using a fake hook and a temp catalog/media tree.
**Done when:** accept, reject and fail paths and all audit fields are verified.

Steps:
1. [ ] Tests (fake hook records payload and call order):
   - `test_valid_proposal_applies_all_swaps_at_once`: all beats of section 1 change in one step; rows take the chosen record's `player/stroke/tournament/surface/duration_sec/description`, `exists_on_disk True`, recomputed `match_score`/`penalties_applied`; row keys still equal `RESOLVE_PLAN_FIELDS`.
   - `test_invalid_proposal_keeps_whole_deterministic_section`: rows identical to baseline, section `ai_rejected` with `fallback_reason` set, hook called once (validation failures are not retried).
   - `test_sections_processed_in_order_with_full_script_context`: payload sequence `section-001, section-002, ...`; every payload has the full script; section 2's `final_choices` equals section 1's final choices.
   - `test_later_boundary_conflict_rejects_only_later_section`.
   - `test_api_failure_after_retries_falls_back`: hook always raises `transport` → 3 calls per section, sleeps `[2,4]`, section `failed`, `attempts 3`, `error_category "transport"`, rows unchanged, top status `failed`.
   - `test_missing_credentials_no_retry`: 1 attempt per section, `missing_credentials`.
   - `test_catalog_too_large_skips_section`: status `skipped`, category `catalog_too_large`, limit recorded, no hook call.
   - `test_score_delta_recorded_for_lower_scoring_choice`: accepted despite lower deterministic score; `score_delta` per beat negative; `deterministic_choices` and `ai_choices` list ids and scores.
   - `test_ai_never_changes_beat_text_or_catalog`: `beat_text` unchanged; catalog file hash unchanged.
   - `test_audit_block_keys`: `ai_review` has `status, model, rules_file, source_script_sha256, sections`, each section has every key in the pinned list, plus `rules_report`.
2. [ ] Run the module — Expected output: `AttributeError: review_plan` / `score_clip_for_beat` failures.
3. [ ] Implement `score_clip_for_beat` (`_rank_resolve_candidates(beat_text, candidates, history)` then pick the item whose `candidate["clip_id"] == clip_id`) and `review_plan` per the pinned interfaces. Rescoring history = final candidate dicts so far (earlier sections plus earlier beats in this section). `source_script_sha256` = SHA-256 of the script UTF-8 bytes. A non-dict hook response is `bad_response`.
4. [ ] Re-run the module — Expected output: all OK.
5. [ ] Run `$FULL` — Expected output: OK.
6. [ ] `git add clips_catalog/ai_section_review.py clips_catalog/match_timeline.py clips_catalog/test_ai_section_review.py && git commit -m "feat(clips): sequential AI section review with audit block"` (+ trailer).

### Task 9: Wire the required AI phase into the normal run
**Files:** Modify `clips_catalog/match_timeline.py`, `clips_catalog/test_match_timeline.py`.
**Contracts:** C1, C7.
**Assertions:** A6.
**Test:** `main()` tests with an injected `ai_hook`.
**Done when:** the normal run writes the plan with `ai_review` before Lua, and AI failure still exits 0 with deterministic output.

Steps:
1. [ ] Tests: (a) `main([... --script ... --catalog ... --media-root ...], ai_hook=fake)` writes `timeline_plan.json` with `ai_review`, and the plan file already exists when `write_resolve_lua` is called (patch to assert); (b) failing hook → return 0, rows equal a deterministic-only run, `ai_review.status == "failed"`; (c) unresolved-beat behavior unchanged (error, plan written, no Lua); (d) no `GEMINI_API_KEY` and no injected hook → return 0 with `missing_credentials`; (e) no opt-out: `parse_args(["--no-ai"])` raises `SystemExit`; (f) legacy `--audio-dir` FCPXML path unaffected.
2. [ ] Run `venv/bin/python -m unittest clips_catalog.test_match_timeline` — Expected output: failures for the new tests only.
3. [ ] Implement: add `ai_hook` to `main`; after `build_resolve_plan` and before writing the plan call `review_plan` (rules root `Path(__file__).resolve().parents[1]`; `candidates` from `load_resolve_candidates`); `review_plan` handles AI errors internally so none escape; existing write order remains. Print one AI status line to stderr via a shared helper `_build_and_review(...)` (reused by Task 10).
4. [ ] Re-run step 2 — Expected output: OK.
5. [ ] Run `$FULL` — Expected output: OK.
6. [ ] `git add clips_catalog/match_timeline.py clips_catalog/test_match_timeline.py && git commit -m "feat(clips): run AI section review in the normal timeline flow"` (+ trailer).

### Task 10: `--ai-review-plan` rerun with a fresh deterministic baseline
**Files:** Modify `clips_catalog/match_timeline.py`, `clips_catalog/test_match_timeline.py`.
**Contracts:** C7.
**Assertions:** A6.
**Test:** rerun tests.
**Done when:** the rerun never uses previously AI-accepted rows and refuses a changed or missing script.

Steps:
1. [ ] Tests: (a) saved plan with AI-picked rows and `ai_review`, hook always failing → output rows equal fresh deterministic rows from the current script and catalog (not the saved rows); (b) successful hook → new `ai_review`, Lua written after the plan; (c) edited source script (hash mismatch) → exit 2, no plan or Lua written; (d) missing `source_script` file → exit 2, nothing written; (e) plan without `ai_review` accepted, hash check skipped; (f) `--media-root`/`--all`/`--sample` overrides honored and recorded, otherwise the plan's `media_root`/`selection_mode` are used; (g) input plan overwritten only when `--plan-out` equals it; (h) `--ai-review-plan` together with `--from-plan` is an error.
2. [ ] Run matcher tests — Expected output: failures for the new tests only.
3. [ ] Implement `--ai-review-plan` by reading the plan, verifying the hash, then calling `_build_and_review(script_path, catalog, media_root, mode, ai_hook)` (same code path as Task 9) and writing plan then Lua. Errors return 2 using the existing `error: ...` style.
4. [ ] Re-run — Expected output: OK.
5. [ ] Run `$FULL` — Expected output: OK.
6. [ ] `git add clips_catalog/match_timeline.py clips_catalog/test_match_timeline.py && git commit -m "feat(clips): add --ai-review-plan rerun from a fresh deterministic baseline"` (+ trailer).

### Task 11: Compatibility and preserved behavior
**Files:** Modify `clips_catalog/test_match_timeline.py` (tests only, unless a gap is found).
**Contracts:** C7, C8.
**Assertions:** A10.
**Test:** compatibility tests.
**Done when:** `--from-plan` and Lua output are verified for old and new plans.

Steps:
1. [ ] Tests: legacy plan (no `description`, no `ai_review`) → `--from-plan` writes Lua; current plan with `ai_review` → identical Lua bytes to the same plan without the block; generated Lua contains no sentinel strings from `ai_review`, rationale, description or rules text; `RESOLVE_PLAN_FIELDS` equals the literal pre-change tuple; `--sample`/`--all` still accepted; `--review` hook and legacy FCPXML tests pass unchanged; DON-1 `description` still present.
2. [ ] Run matcher tests — Expected output: pass immediately if Tasks 3-10 preserved behavior; if any fail, fix production code (never the pre-existing tests) and note the cause in the commit body.
3. [ ] Run `$FULL` — Expected output: OK.
4. [ ] `git add clips_catalog/test_match_timeline.py` (plus any fixed production file) `&& git commit -m "test(clips): cover plan and Lua compatibility with AI review"` (+ trailer).

### Task 12: README, rules template and full gate
**Files:** Modify `clips_catalog/README.md`; Create `clip_selection_rules.md`.
**Contracts:** C6, C7, C8.
**Assertions:** A11.
**Test:** the whole suite plus `py_compile`.
**Done when:** the README matches the spec's Documentation section and every gate passes.

Steps:
1. [ ] Edit the README QA-plan section: required AI phase and fallback, `GEMINI_API_KEY`, `TIMELINE_AI_MODEL`, 3 attempts / 60 s / 2 s and 4 s delays, payload cap, fixed-path `clip_selection_rules.md` (user-edited), the top-level `ai_review` block and fields, `--ai-review-plan` (fresh deterministic baseline from the plan's source script, current catalog and media root; not Lua-only), `--from-plan` stays AI-free, no media bytes sent.
2. [ ] Create `clip_selection_rules.md` at the project root with a heading and the single example preference (`Prefer cinematic clips for the first beat of the first section (the hook).`).
3. [ ] `venv/bin/python -m py_compile clips_catalog/*.py` — Expected output: no output, exit code 0.
4. [ ] Run `$FULL` fresh; record the exact `Ran N tests ... OK` line (N >= 85 plus all new tests; zero failures/errors).
5. [ ] No linter or build config exists in the repo; record "no lint/build gate available" in the report.
6. [ ] `git add clips_catalog/README.md clip_selection_rules.md && git commit -m "docs(clips): document AI section review"` (+ trailer).

### Task 13: Push branch and draft PR summary (do not open the PR)
**Files:** none.
**Contracts:** none.
**Assertions:** none.
**Test:** none.
**Done when:** the branch is pushed (or the exact push failure is reported) and a PR draft is printed for the user.

Steps:
1. [ ] `git status --short` — Expected output: only `.venv310/`, `script.md`, `timeline_plan.json` untracked.
2. [ ] `git push -u origin feature/improved-clip-selection-ai-section-review-phase1` — if the remote is unavailable or a hook blocks, do not retry creatively or change the remote; report the exact error (the user pushes from their own terminal).
3. [ ] Print the draft PR title and body: summary, risk HIGH, spec and plan file names, verification evidence (exact full-suite line, `py_compile` result), the default-behavior change (a normal run now attempts AI review and records fallback), and review verdicts if any were run.
4. [ ] STOP. The developer opens the PR. Finish with `/eq-forge:finishing-a-development-branch` Option 1 (push-only). No `gh pr create`, no merge, no auto-merge, no tag.

---

## Self-review notes (plan vs spec)
- Every spec contract C1-C8 and acceptance A1-A11 appears in the table and in at least one task's Contracts/Assertions fields.
- `--ai-review-plan` rebuilds a fresh baseline (Task 10), never from previously AI-accepted rows.
- Row schema is untouched; AI audit is top-level only (Tasks 8, 9, 11).
- Validation is whole-section with no partial merge and cross-boundary adjacency (Tasks 7, 8).
- Spec builder defaults are the constants under "Pinned interfaces". Intent weights are initial values to tune with tests (spec open item).
- `clip_selection_rules.md` is read-only input for the AI and never affects scores (Task 5 test).

## Files Created/Modified
| File | Action | Task |
|---|---|---|
| `clips_catalog/clip_intent.py` | Create | 2 |
| `clips_catalog/test_clip_intent.py` | Create | 2 |
| `clips_catalog/ai_section_review.py` | Create | 5-8 |
| `clips_catalog/test_ai_section_review.py` | Create | 5-8 |
| `clips_catalog/match_timeline.py` | Modify | 3-5, 8-10 |
| `clips_catalog/test_match_timeline.py` | Modify | 3-5, 9-11 |
| `clips_catalog/README.md` | Modify | 12 |
| `clip_selection_rules.md` | Create | 12 |
| `docs/specs/plans/plan-improved-clip-selection-ai-section-review.md` | Create (this plan) | committed in 1 |
| `.venv310/`, `script.md`, `timeline_plan.json` | Not modified | n/a |
