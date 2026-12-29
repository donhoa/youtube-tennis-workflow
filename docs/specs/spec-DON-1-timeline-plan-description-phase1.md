# DON-1: Clip description in `timeline_plan.json` (phase 1)

Status: approved. Scope: `clips_catalog/match_timeline.py`, its tests, and the clips_catalog README.

## Goal
Show the chosen clip's catalog description in each QA plan row so reviewers can judge a match without opening the catalog.

## Contract
- Newly generated resolved beat rows include `description`, copied from the selected catalog record (trimmed). A missing or empty description becomes JSON `null`.
- Unresolved rows include `description: null`.
- `--from-plan` accepts prior rows without `description` and treats it as `null`. If present it must be a string or `null`; any other type is rejected. All other keys keep exact-field validation (unknown or missing fields are rejected).
- The field is informational and appears only in `timeline_plan.json`. It is not embedded in the DaVinci Resolve Lua script, does not affect candidate scoring or selection, and never mutates catalog data.

## Acceptance criteria
1. A generated row for a selected record with a description carries that description.
2. Absent or empty descriptions produce `null`.
3. Unresolved rows contain `description: null`.
4. A legacy plan without `description` generates Lua successfully.
5. `description` of string or `null` is accepted; numbers, lists, objects and booleans are rejected.
6. The generated Lua contains no description text.
7. README documents the plan-only field.
