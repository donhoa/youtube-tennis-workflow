# Clip selection rules

Preferences sent to Gemini during the AI section-review phase of `clips_catalog/match_timeline.py`.
They guide the AI prompt only. The one exception is the hook preference: cinematic clips for the
first beat of the first section are also favored by deterministic scoring.

Long-form only.

## Empty slots are editorial instructions

Some rules below say to leave a beat's footage slot empty. The pipeline supports this as a
first-class placeholder row (`placeholder` kind plus `placeholder_reason`, with `clip_id` and
`resolved_path` null): deterministic matching proposes placeholders for chart/graphic,
injury/absence, blind-test-hook, historical-benchmark (no catalog footage), and named-match
(no footage from that tournament) beats, and the AI review may confirm a placeholder or
propose one instead of a clip ID. Unfilled placeholders appear as timed blank gaps in the Resolve
Lua and FCPXML outputs, never as substituted clips; fill one by editing its `clip_id` and
`resolved_path` in the QA plan.

## Who is on screen

- A beat that names a player shows that player. A beat that uses a pronoun ("he", "his") shows
  the player the pronoun refers to — resolve it from the surrounding script and treat the beat
  as naming that player. Never show a different player on a pronoun beat.
- In comparison sections, alternate the two players across consecutive beats rather than
  staying on one side.
- A benchmark or cautionary player mentioned briefly inside another player's section is a
  brief cutaway, not a subject change; return to the section subject on the next beat. If no
  footage of a briefly mentioned current player is available, stay with the section's main
  player. Historical-era benchmarks are different: see rule 9.

## Rules

1. **Opening hooks.** Favor a cinematic close-up or reaction shot of the right player, even
   from another match, as long as it cannot be mistaken for footage of the specific point or
   match being discussed. This is a teaser exception only; it does not apply when a point is
   analyzed later.
   - Blind-test hooks that intentionally hide identities: leave the slot empty for manual
     editing. Do not reveal the players early.
2. **Named-match specifics.** When analyzing a specific point from a named match, use footage
   of that point or leave the slot empty for the editor to source. For stats or a summary
   about a named match, use footage from that match or leave it empty. No other-match or
   generic substitutes. Judge only from what the catalog metadata (descriptions, keywords,
   tournament fields) actually confirms: if it cannot confirm the specific match, treat the
   footage as unavailable and leave the slot empty.
3. **Charts and graphics.** Leave beats devoted to explaining a chart or graphic empty; the
   graphic is the visual, always full-screen — never an overlay, and never footage playing underneath it.
4. **Aggregate stats and trends.** Prefer the named player doing the relevant action (e.g.
   serving for an ace-rate stat). Representative footage is acceptable for stats spanning
   many matches.
5. **Sequences stay in one point.** A serve-plus-one or similar sequence must be one clip
   containing the full sequence from a single point. Never splice clips from different points
   to fake a sequence; if no single clip contains it, leave the slot empty for manual editing.
6. **Pressure or momentum without a specific point.** Prefer a reaction or close-up of the
   player the narration is about.
7. **Trophy and title beats.** Alternate winning moments and trophy lift/celebration shots
   across beats; do not use the same type every time.
8. **List sentences.** When one sentence names several tournaments or opponents, hold one
   clip across the whole list; do not cut per item.
9. **Historical benchmarks.** Use era footage if it exists in the catalog. If it does not,
   leave the slot empty for manual editing; never substitute a current clip of a different
   player or era.
10. **Injury and absence.** When the narration is about a player being sidelined, recovering,
   or missing an event, leave the slot empty for manual editing. Never show the absent player
   in triumphant action, and do not substitute a generic clip.
11. **Closing.** End on the main player in a shot that reflects the outcome, triumphant or
    reflective (e.g. a fist pump after a win, a quiet walk off after a loss).

## Tone, variety, and priorities

- Match the section's archetype and emotional register (e.g. relentless, systemic,
  safe/methodical, volatile/chaotic; prosecution vs defense), even when a tonally-off clip
  matches the named entities slightly better.
- Prefer a fresh clip over reusing a clip from earlier in the video, even if the repeat is
  the better match. Adjacent repeats are never acceptable.
- Fragment sentences ("Aces are the headline." "Six.") are rhetorical beats, not clip beats;
  they are grouped into the neighboring beat before matching. If one reaches you as its own
  beat, do not spend a distinctive clip on it, and never repeat the adjacent beat's clip.
- Priority order: player identity first; tone outweighs small event/context advantages but
  never a wrong player or a named-match requirement. Stroke and
  surface matter only when the beat or the video's topic is about a shot (e.g. a serve video:
  serve, serve-plus-one, double fault, and return footage are distinct and should match
  literally).
- When no good match exists for an ordinary beat, prefer a subject close-up/reaction over a
  wrong-player or wrong-era action clip, and flag it in your rationale for that beat
  (e.g. "no good match; stand-in close-up") rather than silently filling it. Reserve empty
  placeholder slots for the beat types above; when you return a placeholder, put the reason
  in your rationale — it is recorded as the beat's `placeholder_reason`.
