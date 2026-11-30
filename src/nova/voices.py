"""The voices NOVA can speak with, and the one chosen (Settings → Voice). NOVA speaks English only
(Polish was dropped so Whisper never guesses the language of accented English).

All piper voices from rhasspy/piper-voices v1.0.0. Gender was checked by measuring each voice's speaking
pitch (2026-11-24): female voices sit at 188–251 Hz.
The choice lives in <data_dir>/voice/voices.json as {"en": <id>} (an old "pl" key is ignored); without it
the config's [voice] en applies.
"""

from __future__ import annotations

import json

from .config import Config


def _voice(lang: str, region: str, name: str, quality: str, label: str, gender: str = "female",
           note: str = "") -> dict:
    vid = f"{region}-{name}-{quality}"
    return {"id": vid, "path": f"{lang}/{region}/{name}/{quality}/{vid}", "name": label, "gender": gender,
            "note": note}


CATALOG: dict[str, list[dict]] = {
    "en": [
        _voice("en", "en_US", "lessac", "medium", "Lessac (US)", note="clear, even"),
        _voice("en", "en_US", "amy", "medium", "Amy (US)", note="warm"),
        _voice("en", "en_US", "ljspeech", "medium", "Linda (US)", note="audiobook reader"),
        _voice("en", "en_US", "hfc_female", "medium", "Hi-Fi (US)", note="higher, bright"),
    ],
}
SAMPLE = {"en": "Hello, I am NOVA. This is how I sound."}


def find(lang: str, voice_id: str) -> dict | None:
    return next((v for v in CATALOG.get(lang, []) if v["id"] == voice_id), None)


def _file(cfg: Config):
    return cfg.voice_dir / "voices.json"


def chosen(cfg: Config) -> dict[str, str]:
    """The voice id per language ({"en": id}): the saved choice, else the config's [voice] en."""
    picked = {"en": cfg.voice_en.rsplit("/", 1)[-1]}
    try:
        saved = json.loads(_file(cfg).read_text())
    except (OSError, ValueError):
        saved = {}
    for lang in picked:
        if isinstance(saved, dict) and find(lang, saved.get(lang)):
            picked[lang] = saved[lang]
    return picked


def path(cfg: Config) -> str:
    """The voice path the worker downloads and loads."""
    found = find("en", chosen(cfg)["en"])
    return found["path"] if found else cfg.voice_en


def save(cfg: Config, changes: dict) -> dict[str, str]:
    """Change the voice; raises ValueError for anything not in the catalogue."""
    picked = chosen(cfg)
    for lang, voice_id in changes.items():
        if lang not in CATALOG or not isinstance(voice_id, str) or not find(lang, voice_id):
            raise ValueError(f"There is no {lang!r} voice called {voice_id!r}.")
        picked[lang] = voice_id
    cfg.voice_dir.mkdir(parents=True, exist_ok=True)
    tmp = _file(cfg).with_suffix(".tmp")
    tmp.write_text(json.dumps(picked))
    tmp.replace(_file(cfg))
    return picked
