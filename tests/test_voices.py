"""Choosing the speaking voice: an English catalogue, the choice kept in NOVA's data folder."""
import asyncio
import os
import sys
from dataclasses import replace
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from nova import voices
from nova.api import create_app
from nova.voice import Voice

from test_voice import deaf

FAKE = [sys.executable, str(Path(__file__).parent / "fake_voice_worker.py")]


def test_the_default_is_female_and_english_only(cfg):
    chosen = voices.chosen(cfg)
    assert chosen == {"en": "en_US-lessac-medium"} and list(voices.CATALOG) == ["en"] and list(voices.SAMPLE) == ["en"]
    for lang, vid in chosen.items():
        assert voices.find(lang, vid)["gender"] == "female"


def test_every_catalogue_voice_is_female_or_marked_unconfirmed():
    for lang, entries in voices.CATALOG.items():
        assert len(entries) >= 2, lang
        for v in entries:
            assert v["gender"] in ("female", "unconfirmed") and v["path"].endswith(v["id"])


def test_choice_is_saved_and_validated(cfg):
    voices.save(cfg, {"en": "en_US-amy-medium"})
    assert voices.chosen(cfg) == {"en": "en_US-amy-medium"}
    with pytest.raises(ValueError):
        voices.save(cfg, {"en": "pl_PL-gosia-medium"})  # not in the catalogue
    with pytest.raises(ValueError):
        voices.save(cfg, {"pl": "pl_PL-gosia-medium"})  # no Polish any more
    with pytest.raises(ValueError):
        voices.save(cfg, {"de": "anything"})
    (cfg.voice_dir / "voices.json").write_text("{broken")
    assert voices.chosen(cfg)["en"] == "en_US-lessac-medium"  # an unreadable file means the defaults


def test_the_worker_is_started_with_the_chosen_voices(cfg):
    voices.save(cfg, {"en": "en_US-ljspeech-medium"})
    command = Voice(cfg).command
    assert command[-1] == voices.find("en", "en_US-ljspeech-medium")["path"]
    assert len(command) == 6  # python -m nova.voiceworker <voice_dir> <model> <voice_path>: no Polish voice


def test_an_old_choice_file_with_a_polish_voice_still_loads(cfg):
    cfg.voice_dir.mkdir(parents=True, exist_ok=True)
    (cfg.voice_dir / "voices.json").write_text('{"en": "en_US-amy-medium", "pl": "pl_PL-gosia-medium"}')
    assert voices.chosen(cfg) == {"en": "en_US-amy-medium"}
    assert voices.path(cfg) == voices.find("en", "en_US-amy-medium")["path"]
    voices.save(cfg, {"en": "en_US-lessac-medium"})
    assert "pl" not in (cfg.voice_dir / "voices.json").read_text()  # the next save drops it


def test_api_lists_switches_and_restarts_a_running_worker(cfg):
    voice = Voice(cfg, FAKE)
    app = create_app(cfg, voice=voice, handsfree=deaf(cfg, voice))
    with TestClient(app, base_url="http://127.0.0.1:4700") as client:
        listing = client.get("/api/voice/voices").json()
        assert listing["chosen"] == {"en": "en_US-lessac-medium"} and list(listing["catalog"]) == ["en"]
        assert client.post("/api/voice", json={"enabled": True}).json()["state"] == "ready"
        pid = app.state.voice._proc.pid
        switched = client.post("/api/voice/voices", json={"en": "en_US-amy-medium"}).json()
        assert switched["chosen"]["en"] == "en_US-amy-medium" and switched["status"]["state"] == "ready"
        assert app.state.voice._proc.pid != pid  # restarted with the new voice
        assert client.post("/api/voice/voices", json={"en": "nope"}).status_code == 400
        client.post("/api/voice", json={"enabled": False})
        # while off, a switch only saves the choice
        off = client.post("/api/voice/voices", json={"en": "en_US-hfc_female-medium"}).json()
        assert off["status"]["state"] == "off" and voices.chosen(cfg)["en"] == "en_US-hfc_female-medium"
        assert client.post("/api/voice/voices", json={"pl": "pl_PL-gosia-medium"}).status_code == 400
