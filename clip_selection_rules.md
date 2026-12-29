# Clip selection rules

Preferences sent to Gemini during the AI section-review phase of `clips_catalog/match_timeline.py`.
They guide the AI prompt only. The one exception is the hook preference: cinematic clips for the
first beat of the first section are also favored by deterministic scoring.

## Empty slots are editorial instructions

Some rules below say to leave a beat's footage slot empty. Today that is an instruction to the
editor, handled as a manual edit: the current AI review always expects a clip ID, and pipeline
support for intentional gaps has been deferred. Treat any clip the pipeline places in such a beat
as a placeholder to clear or replace by hand.

## Rules

1. **Opening hooks.** Favor a cinematic shot of the right player, even from another match, as long
   as it cannot be mistaken for footage of the specific point or match being discussed. This is a
   teaser exception only; it does not apply when a point is analyzed later.
   - Blind-test hooks that intentionally hide identities: leave the slot empty for manual editing.
     Do not reveal the players early.
2. **Named-match specifics.** When analyzing a specific point from a named match, use footage of
   that point or leave the slot empty for the editor to source. For stats or a summary about a
   named match, use footage from that match or leave it empty. No other-match or generic
   substitutes.
3. **Charts and graphics.** Leave beats devoted to explaining a chart or graphic empty; the
   graphic is the visual.
4. **Aggregate stats and trends.** Prefer the named player doing the relevant action (e.g. serving
   for an ace-rate stat). Representative footage is acceptable for stats spanning many matches.
5. **Brief comparisons.** When another player is mentioned briefly, show that player if footage is
   available; otherwise stay with the section's main player.
6. **Pressure or momentum without a specific point.** Prefer a reaction or close-up of the player
   the narration is about.
7. **Closing.** End on the main player in a shot that reflects the outcome, triumphant or
   reflective (e.g. a fist pump after a win, a quiet walk off after a loss).
