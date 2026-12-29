"""Shared canonical player aliases, including locally learned aliases."""

import json
import sys
from functools import lru_cache
from pathlib import Path

ALIASES_PATH = Path(__file__).with_name("player_aliases.json")
PLAYER_ALIASES = {
    "sinner": "jannik-sinner",
    "alcaraz": "carlos-alcaraz",
    "djokovic": "novak-djokovic",
    "zverev": "alexander-zverev",
    "nadal": "rafael-nadal",
    "federer": "roger-federer",
    "fritz": "taylor-fritz",
    "mensik": "jakub-mensik",
    "medvedev": "daniil-medvedev",
    "rublev": "andrey-rublev",
    "tsitsipas": "stefanos-tsitsipas",
    "ruud": "casper-ruud",
    "draper": "jack-draper",
    "shelton": "ben-shelton",
    "tiafoe": "frances-tiafoe",
    "de-minaur": "alex-de-minaur",
    "deminaur": "alex-de-minaur",
    "musetti": "lorenzo-musetti",
    "rune": "holger-rune",
    "fonseca": "joao-fonseca",
    "swiatek": "iga-swiatek",
    "sabalenka": "aryna-sabalenka",
    "gauff": "coco-gauff",
    "rybakina": "elena-rybakina",
    # Historical benchmark players named in long-form scripts; recognizing them
    # lets era beats become placeholders when the catalog has no footage.
    "sampras": "pete-sampras",
    "agassi": "andre-agassi",
    "wilander": "mats-wilander",
    "edberg": "stefan-edberg",
    "roddick": "andy-roddick",
    "isner": "john-isner",
    "ivanisevic": "goran-ivanisevic",
    "ivaniševič": "goran-ivanisevic",
    "opelka": "reilly-opelka",
}


@lru_cache(maxsize=8)
def _read_aliases(path: Path, modified_ns: int, size: int) -> dict[str, str]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        print(f"warning: could not read learned aliases {path}: {error}; using built-in aliases", file=sys.stderr)
        return {}
    aliases = data.get("aliases") if isinstance(data, dict) else None
    if not isinstance(aliases, dict) or any(
        not isinstance(key, str) or not isinstance(value, str) or not key or not value
        for key, value in aliases.items()
    ):
        print(f"warning: invalid learned aliases in {path}; using built-in aliases", file=sys.stderr)
        return {}
    return aliases


def aliases() -> dict[str, str]:
    try:
        stat = ALIASES_PATH.stat()
    except FileNotFoundError:
        return dict(PLAYER_ALIASES)
    except OSError as error:
        print(f"warning: could not access learned aliases {ALIASES_PATH}: {error}; using built-in aliases", file=sys.stderr)
        return dict(PLAYER_ALIASES)
    return {**PLAYER_ALIASES, **_read_aliases(ALIASES_PATH, stat.st_mtime_ns, stat.st_size)}
