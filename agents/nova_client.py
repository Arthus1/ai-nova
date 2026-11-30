"""NOVA's memory API for scripts (standard library only): search and store facts, read the user model.

    import nova_client
    hits = nova_client.memory_search("podman", limit=3)
"""
from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request

import nova_settings


class NovaError(Exception):
    pass


def _send(method: str, path: str, body: dict | None = None, params: dict | None = None):
    url = nova_settings.nova_url() + path
    if params:
        url += "?" + urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
    headers = {"X-Nova-Token": nova_settings.token()}
    data = None
    if body is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(body).encode()
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            raw = response.read()
    except urllib.error.HTTPError as exc:
        raise NovaError(f"HTTP {exc.code}: {exc.read().decode(errors='replace')[:200]}") from exc
    except urllib.error.URLError as exc:
        raise NovaError(f"NOVA did not answer at {nova_settings.nova_url()}: {exc.reason}") from exc
    try:
        return json.loads(raw)
    except ValueError:
        raise NovaError(f"Invalid JSON from NOVA: {raw[:200].decode(errors='replace')}") from None


def memory_search(query: str, limit: int = 10) -> list[dict]:
    return _send("GET", "/api/memory/search", params={"q": query, "limit": limit}).get("results", [])


def memory_store(content: str, tags: list[str] | None = None, session_id: str | None = None) -> str:
    body: dict = {"content": content}
    if tags is not None:
        body["tags"] = tags
    if session_id is not None:
        body["session_id"] = session_id
    return _send("POST", "/api/memory/store", body=body)["id"]


def memory_get_user_model() -> str:
    return _send("GET", "/api/memory/user-model")["user_model"]


def trigger(body: dict, timeout: float = 30) -> str:
    """Queue a run by skill (POST /api/agent/trigger); the run id, or "queued"."""
    import re
    request = urllib.request.Request(nova_settings.nova_url() + "/api/agent/trigger", json.dumps(body).encode(),
                                     {"Content-Type": "application/json", "X-Nova-Token": nova_settings.token()})
    with urllib.request.urlopen(request, timeout=timeout) as response:  # one SSE event with the run id
        first = response.read1(4096).decode(errors="replace")
    found = re.search(r'"(?:id|runId)"\s*:\s*"([^"]+)"', first)
    return found.group(1) if found else "queued"
