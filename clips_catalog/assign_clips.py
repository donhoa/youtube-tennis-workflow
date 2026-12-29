#!/usr/bin/env python3
"""Interactively review clips in 02_Cataloged/_unassigned/.

For each unreviewed clip, assign the players (moving the file into the player's
folder) or tag it with a generic content category (stadium, crowd, ...).
"""

import argparse
import copy
import json
import re
import shutil
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional

try:
    from clips_catalog.tag_clips import (
        PLAYER_ALIASES,
        PLAYER_NAME_PATTERN,
        atomic_write_json,
        export_metadata,
        load_catalog,
        metadata_for,
        normalize_player_slug,
        populate_clip_durations,
        rebuild_keywords_from_record,
    )
except ImportError:  # run as a script: python clips_catalog/assign_clips.py
    from tag_clips import (
        PLAYER_ALIASES,
        PLAYER_NAME_PATTERN,
        atomic_write_json,
        export_metadata,
        load_catalog,
        metadata_for,
        normalize_player_slug,
        populate_clip_durations,
        rebuild_keywords_from_record,
    )

CONTENT_TAGS = ["stadium", "crowd", "empty-court", "trophy-ceremony", "other"]
COMMANDS = {"g", "s", "u", "q", "x"}
TRASH_DIR = "_trash"
UNASSIGNED = "_unassigned"
ALIASES_PATH = Path(__file__).with_name("player_aliases.json")
DEFAULT_DISPLAY_NAMES = {"alex-de-minaur": "Alex de Minaur"}

_PLURAL_SUBJECTS = r"(?:the\s+)?(?:two|both|2)\s+(?:tennis\s+)?players|the\s+players|players"
_SINGULAR_SUBJECTS = (
    r"(?:a|an|the)\s+(?:(?:male|female|tennis)\s+)?(?:player|athlete)"
    r"|(?:a|the)\s+(?:man|woman)"
)
_PLURAL_RE = re.compile(rf"\b(?:{_PLURAL_SUBJECTS})\b", re.IGNORECASE)
_SINGULAR_RE = re.compile(rf"\b(?:{_SINGULAR_SUBJECTS})\b", re.IGNORECASE)


class AliasStore:
    """Learned player aliases and display names, persisted outside the source."""

    def __init__(self, path: Path = ALIASES_PATH):
        self.path = path
        self.learned: dict[str, str] = {}
        self.display_names: dict[str, str] = dict(DEFAULT_DISPLAY_NAMES)
        if path.exists():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as error:
                raise RuntimeError(f"Could not read {path}: {error}") from error
            for key, store in (("aliases", self.learned), ("display_names", self.display_names)):
                values = data.get(key, {}) if isinstance(data, dict) else {}
                store.update({k: v for k, v in values.items() if isinstance(k, str) and isinstance(v, str)})

    @property
    def aliases(self) -> dict[str, str]:
        return {**PLAYER_ALIASES, **self.learned}

    def remember(self, alias: str, slug: str) -> None:
        self.learned[alias] = slug
        self.path.write_text(
            json.dumps(
                {"aliases": self.learned, "display_names": self.display_names},
                indent=2,
                sort_keys=True,
            )
            + "\n",
            encoding="utf-8",
        )

    def display_name(self, slug: str) -> str:
        return self.display_names.get(slug) or slug.replace("-", " ").title()


def slugify(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.strip().lower()).strip("-")


def resolve_players(text: str, store: AliasStore) -> tuple[list[str], dict[str, str]]:
    """Return (player slugs, new {alias: slug} suggestions). Raises ValueError on bad input."""
    aliases = store.aliases
    known = set(aliases.values())
    slugs: list[str] = []
    suggestions: dict[str, str] = {}
    tokens = [token.strip() for token in text.split(",")]
    if not any(tokens):
        raise ValueError("Enter at least one player.")
    for token in tokens:
        if not token:
            raise ValueError("Empty player name in list.")
        if token.lower() in COMMANDS:
            raise ValueError(f"'{token}' is a command and can't be mixed with player names.")
        slug = slugify(token)
        if slug in aliases:
            slug = aliases[slug]
        elif slug not in known:
            if "-" not in slug:
                raise ValueError(
                    f"Unknown name '{token}': type the full name (e.g. brandon nakashima)."
                )
            if not PLAYER_NAME_PATTERN.fullmatch(slug.replace("-", " ")):
                raise ValueError(f"Invalid player name '{token}'.")
            suggestions[slug.rsplit("-", 1)[-1]] = slug
        if slug not in slugs:
            slugs.append(slug)
    return slugs, suggestions


def match_players_in_filename(filename: str, store: AliasStore) -> list[str]:
    """Distinct player slugs whose alias or full name appears in the filename on token boundaries."""
    stem = Path(filename).stem
    tokens = [t for t in re.split(r"[^a-z0-9]+", stem.lower()) if t]
    aliases = store.aliases
    found: list[str] = []
    for key, slug in {**aliases, **{v: v for v in aliases.values()}}.items():
        words = [w for w in key.split("-") if w]
        if not words or slug in found:
            continue
        size = len(words)
        if any(tokens[i : i + size] == words for i in range(len(tokens) - size + 1)):
            found.append(slug)
    return found


def join_names(names: list[str]) -> str:
    if len(names) <= 1:
        return "".join(names)
    return ", ".join(names[:-1]) + " and " + names[-1]


def rewrite_description(description: str, names: list[str]) -> str:
    """Swap generic subjects for the player names, or prefix them if none can be replaced."""
    joined = join_names(names)
    patterns = [_PLURAL_RE, _SINGULAR_RE] if len(names) > 1 else [_SINGULAR_RE, _PLURAL_RE]
    result = description
    for pattern in patterns:
        result, count = pattern.subn(joined, description, count=1)
        if count:
            break
    else:
        result = f"{joined}: {description}"
    if not all(name in result for name in names):
        result = f"{joined}: {description}"
    return result


def _restore(rec: dict, previous: dict) -> None:
    rec.clear()
    rec.update(copy.deepcopy(previous))


def _remove_dir_if_empty(directory: Optional[Path]) -> None:
    if directory is not None:
        try:
            directory.rmdir()
        except OSError:
            pass


class Assignment:
    """One applied change, kept so it can be undone."""

    def __init__(self, rec, previous, moved_from=None, moved_to=None, created_dir=None, kind="players"):
        self.kind = kind
        self.rec = rec
        self.previous = previous
        self.moved_from = moved_from
        self.moved_to = moved_to
        self.created_dir = created_dir


class Reviewer:
    def __init__(self, library_dir: Path, store: AliasStore, input_fn=input, out=print, open_clips=True):
        self.library_dir = library_dir
        self.store = store
        self.input = input_fn
        self.out = out
        self.open_clips = open_clips
        self.catalog_path = library_dir / "catalog.json"
        self.catalog = load_catalog(self.catalog_path)
        self.last: Optional[Assignment] = None

    def save(self) -> None:
        atomic_write_json(self.catalog_path, self.catalog)

    def candidates(self) -> list[dict]:
        found = []
        for rec in self.catalog["clips"]:
            relative = rec.get("relative_path") if isinstance(rec, dict) else None
            if not isinstance(relative, str):
                continue
            parts = Path(relative).parts
            if len(parts) < 3 or parts[:2] != ("02_Cataloged", UNASSIGNED) or rec.get("reviewed") is True or rec.get("discarded") is True:
                continue
            if not (self.library_dir / relative).is_file():
                self.out(f"Warning: skipping {rec.get('clip_id', '?')}: file not found at {relative}")
                continue
            found.append(rec)
        return found

    def apply_players(self, rec: dict, slugs: list[str]) -> Assignment:
        previous = copy.deepcopy(rec)
        names = [self.store.display_name(slug) for slug in slugs]
        metadata = rec.get("metadata")
        if not isinstance(metadata, dict):
            raise ValueError(f"{rec.get('clip_id')} has no metadata object.")
        description = rewrite_description(str(metadata.get("description", "")), names)
        if "shot-return" in (metadata.get("actions") or []) and "return of serve" not in description.lower():
            description = f"Return of serve: {description}"

        source = self.library_dir / rec["relative_path"]
        destination = self.library_dir / "02_Cataloged" / slugs[0] / rec["clip_name"]
        if destination.exists():
            raise FileExistsError(f"Refusing to overwrite existing clip: {destination}")

        metadata["players"] = list(slugs)
        metadata["description"] = description
        if "players" in rec:
            rec["players"] = list(slugs)
        if "description" in rec:
            rec["description"] = description
        rec["relative_path"] = destination.relative_to(self.library_dir).as_posix()
        rec["reviewed"] = True
        try:
            metadata_for(rec)
            rec["keywords"] = rebuild_keywords_from_record(rec)
        except Exception:
            _restore(rec, previous)
            raise

        created_dir = None if destination.parent.exists() else destination.parent
        try:
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(source), str(destination))
        except Exception:
            _restore(rec, previous)
            _remove_dir_if_empty(created_dir)
            raise
        assignment = Assignment(rec, previous, source, destination, created_dir)
        self._save_or_rollback(assignment)
        return assignment

    def apply_discard(self, rec: dict) -> Assignment:
        """Move the clip to <library>/_trash/ and flag the record; nothing is ever deleted."""
        previous = copy.deepcopy(rec)
        source = self.library_dir / rec["relative_path"]
        destination = self.library_dir / TRASH_DIR / rec["clip_name"]
        if destination.exists():
            raise FileExistsError(f"Refusing to overwrite existing clip: {destination}")
        rec["discarded"] = True
        rec["reviewed"] = True
        rec["relative_path"] = destination.relative_to(self.library_dir).as_posix()
        created_dir = None if destination.parent.exists() else destination.parent
        try:
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(source), str(destination))
        except Exception:
            _restore(rec, previous)
            _remove_dir_if_empty(created_dir)
            raise
        assignment = Assignment(rec, previous, source, destination, created_dir, kind="trashed")
        self._save_or_rollback(assignment)
        return assignment

    def apply_generic(self, rec: dict, tags: list[str]) -> Assignment:
        previous = copy.deepcopy(rec)
        rec["content_tags"] = list(tags)
        rec["reviewed"] = True
        rec["keywords"] = rebuild_keywords_from_record(rec)
        assignment = Assignment(rec, previous, kind="generic")
        self._save_or_rollback(assignment)
        return assignment

    def _save_or_rollback(self, assignment: Assignment) -> None:
        try:
            self.save()
        except Exception:
            self._revert(assignment)
            raise

    def _revert(self, assignment: Assignment) -> None:
        if assignment.moved_to is not None and assignment.moved_to.exists():
            shutil.move(str(assignment.moved_to), str(assignment.moved_from))
        _restore(assignment.rec, assignment.previous)
        _remove_dir_if_empty(assignment.created_dir)

    def undo(self) -> bool:
        if self.last is None:
            self.out("Nothing to undo.")
            return False
        assignment, self.last = self.last, None
        self._revert(assignment)
        self.save()
        self.out(f"Undid assignment for {assignment.rec.get('clip_id', '?')}.")
        return True

    def prompt_generic_tags(self) -> Optional[list[str]]:
        options = ", ".join(f"{i}={tag}" for i, tag in enumerate(CONTENT_TAGS, start=1))
        while True:
            raw = self.input(f"Generic tags ({options}; comma-separated, blank to cancel): ").strip().lower()
            if not raw:
                return None
            tags: list[str] = []
            for token in (part.strip() for part in raw.split(",")):
                if token.isdigit() and 1 <= int(token) <= len(CONTENT_TAGS):
                    token = CONTENT_TAGS[int(token) - 1]
                if token not in CONTENT_TAGS:
                    self.out(f"Invalid tag '{token}'.")
                    break
                if token not in tags:
                    tags.append(token)
            else:
                return tags

    def confirm_aliases(self, suggestions: dict[str, str]) -> None:
        for alias, slug in suggestions.items():
            existing = self.store.aliases.get(alias)
            if existing == slug:
                continue
            if existing:
                question = f"'{alias}' already maps to {existing}; override with {slug}? [y/N] "
            else:
                question = f"Remember '{alias}' -> {slug}? [y/N] "
            if self.input(question).strip().lower() == "y":
                self.store.remember(alias, slug)

    def show(self, rec: dict, position: int, total: int) -> None:
        metadata = rec.get("metadata") or {}
        self.out(f"\n[{position}/{total}] {rec.get('clip_name')}")
        self.out(f"  {metadata.get('description', '')}")
        self.out(f"  tags: {', '.join(rec.get('keywords') or [])}")
        if self.open_clips:
            try:
                subprocess.run(["open", str(self.library_dir / rec["relative_path"])], check=False)
            except OSError as error:
                self.out(f"  (could not open clip: {error})")

    def run(self) -> dict:
        stats = {"players": 0, "generic": 0, "trashed": 0, "skipped": 0}
        queue = self.candidates()
        total = len(queue)
        if not total:
            self.out("No unreviewed clips in _unassigned.")
        index = 0
        while True:
            if index >= total:
                if self.last is None:
                    break
                try:
                    answer = self.input("End of list. u=undo last, anything else to finish > ")
                except EOFError:
                    break
                if answer.strip().lower() != "u":
                    break
                previous = self.last
                if self.undo():
                    stats[previous.kind] -= 1
                    index = queue.index(previous.rec)
                continue
            rec = queue[index]
            self.show(rec, index + 1, total)
            try:
                raw = self.input("players / g=generic / x=trash / s=skip / u=undo / q=quit > ").strip()
            except EOFError:
                break
            command = raw.lower()
            if command == "q":
                break
            if command == "s":
                self.last = None
                stats["skipped"] += 1
                index += 1
                continue
            if command == "u":
                previous = self.last
                if self.undo() and previous is not None:
                    stats[previous.kind] -= 1
                    index = queue.index(previous.rec) if previous.rec in queue else index
                continue
            try:
                if command == "x":
                    self.last = self.apply_discard(rec)
                    stats["trashed"] += 1
                elif command == "g":
                    tags = self.prompt_generic_tags()
                    if tags is None:
                        continue
                    self.last = self.apply_generic(rec, tags)
                    stats["generic"] += 1
                else:
                    slugs, suggestions = resolve_players(raw, self.store)
                    self.last = self.apply_players(rec, slugs)
                    stats["players"] += 1
                    self.confirm_aliases(suggestions)
            except (ValueError, OSError) as error:
                self.out(f"Error: {error}")
                continue
            index += 1
        return stats


def assign_from_filenames(
    library_dir: Path,
    store: Optional[AliasStore] = None,
    out: Callable[[str], None] = print,
) -> dict:
    """Non-interactive: assign unreviewed _unassigned clips whose filename names exactly one player."""
    library_dir = library_dir.expanduser().resolve()
    catalog_path = library_dir / "catalog.json"
    if not catalog_path.is_file():
        raise FileNotFoundError(f"Catalog not found: {catalog_path}")
    backup = backup_catalog(catalog_path)
    if backup:
        out(f"Backed up catalog to {backup.name}")
    store = store or AliasStore()
    reviewer = Reviewer(library_dir, store, input, out, open_clips=False)
    assigned: list[tuple[str, str]] = []
    unmatched: list[str] = []
    ambiguous: list[str] = []
    failed: list[tuple[str, str]] = []
    try:
        for rec in reviewer.candidates():
            name = rec.get("clip_name") or Path(rec["relative_path"]).name
            slugs = match_players_in_filename(name, store)
            if not slugs:
                unmatched.append(name)
            elif len(slugs) > 1:
                ambiguous.append(name)
            else:
                try:
                    reviewer.apply_players(rec, slugs)
                    assigned.append((name, slugs[0]))
                except Exception as error:
                    failed.append((name, str(error)))
    finally:
        if populate_clip_durations(reviewer.catalog, library_dir):
            reviewer.save()
        export_metadata(reviewer.catalog, library_dir / "metadata.csv")
    for name, slug in assigned:
        out(f"  {name} -> {slug}")
    for name, error in failed:
        out(f"  FAILED {name}: {error}")
    out(
        f"\nAssigned {len(assigned)} by filename. Left for review: {len(unmatched)} with no player match, "
        f"{len(ambiguous)} matching several players; {len(failed)} failed (left untouched). "
        "Run without --from-filenames to review the rest."
    )
    return {"assigned": assigned, "unmatched": unmatched, "ambiguous": ambiguous, "failed": failed}


def backup_catalog(catalog_path: Path) -> Optional[Path]:
    if not catalog_path.exists():
        return None
    backup = catalog_path.with_name(f"catalog.json.bak-{datetime.now():%Y%m%d-%H%M%S}")
    shutil.copy2(catalog_path, backup)
    return backup


def review_library(
    library_dir: Path,
    store: Optional[AliasStore] = None,
    input_fn: Callable[[str], str] = input,
    out: Callable[[str], None] = print,
    open_clips: bool = True,
) -> dict:
    library_dir = library_dir.expanduser().resolve()
    catalog_path = library_dir / "catalog.json"
    if not catalog_path.is_file():
        raise FileNotFoundError(f"Catalog not found: {catalog_path}")
    backup = backup_catalog(catalog_path)
    if backup:
        out(f"Backed up catalog to {backup.name}")
    reviewer = Reviewer(library_dir, store or AliasStore(), input_fn, out, open_clips)
    try:
        stats = reviewer.run()
    finally:
        if populate_clip_durations(reviewer.catalog, library_dir):
            reviewer.save()
        export_metadata(reviewer.catalog, library_dir / "metadata.csv")
    out(
        f"\nDone: {stats['players']} assigned to players, {stats['generic']} tagged generic, "
        f"{stats['trashed']} moved to {TRASH_DIR}, "
        f"{stats['skipped']} skipped. metadata.csv updated."
    )
    return stats


def main() -> None:
    parser = argparse.ArgumentParser(description="Review and assign clips in 02_Cataloged/_unassigned/.")
    parser.add_argument("--library-dir", required=True, type=Path)
    parser.add_argument("--no-open", action="store_true", help="Don't open each clip with `open`.")
    parser.add_argument(
        "--from-filenames",
        action="store_true",
        help="Non-interactively assign clips whose filename names exactly one player.",
    )
    args = parser.parse_args()
    if args.from_filenames:
        assign_from_filenames(args.library_dir)
        return
    review_library(args.library_dir, open_clips=not args.no_open)


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        raise SystemExit(f"Error: {error}") from error
