"""Player API: what is playing, and the buttons of the now-playing line."""

from __future__ import annotations

import unicodedata

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from .player import MAX_WORDS, Player
from .voiceapi import MAX_JSON, _body, _error

ACTIONS = ("play", "pause", "resume", "stop", "next", "previous", "volume")
OFF = "The player is switched off ([player] enabled in nova.toml)."


def router(player: Player, enabled: bool = True) -> APIRouter:
    api = APIRouter()

    @api.get("/api/player")
    async def state():
        return await player.status()

    @api.post("/api/player")
    async def act(request: Request):
        body = await _body(request, MAX_JSON)
        if isinstance(body, JSONResponse):
            return body
        action, value = (body or {}).get("action"), (body or {}).get("value")
        if action not in ACTIONS:
            return _error(400, f"Send {{action}}: one of {', '.join(ACTIONS)}.")
        if not enabled:
            return _error(409, OFF)
        if action == "volume" and (type(value) is not int or not 0 <= value <= 100):
            return _error(400, 'Send {"action": "volume", "value": 0 to 100}.')
        if action == "play":  # for agents (bin/nova-mcp.py): the same search and load as a chat sentence
            words, video = body.get("words"), body.get("video", False)
            if (not isinstance(words, str) or not words.strip() or len(words) > MAX_WORDS or type(video) is not bool
                    or any(unicodedata.category(c) == "Cc" for c in words)):
                return _error(400, f'Send {{"action": "play", "words": 1 to {MAX_WORDS} printable characters, '
                                   '"video": true or false}.')
            did = await player.play(words.strip(), video)
        else:
            did = await player.control(action, value)
        return {**await player.status(), "answer": did.answer}

    return api
