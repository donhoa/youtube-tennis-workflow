"""Shared canonical player aliases, including locally learned aliases."""

import json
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
}


@lru_cache(maxsize=8)
def _read_aliases(path: Path, modified_ns: int, size: int) -> dict[str, str]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise RuntimeError(f"Could not read {path}: {error}") from error
    aliases = data.get("aliases", {}) if isinstance(data, dict) else {}
    if not isinstance(aliases, dict):
        raise RuntimeError(f"Invalid aliases in {path}")
    return {key: value for key, value in aliases.items() if isinstance(key, str) and isinstance(value, str)}


def aliases() -> dict[str, str]:
    try:
        stat = ALIASES_PATH.stat()
    except FileNotFoundError:
        return dict(PLAYER_ALIASES)
    return {**PLAYER_ALIASES, **_read_aliases(ALIASES_PATH, stat.st_mtime_ns, stat.st_size)}
