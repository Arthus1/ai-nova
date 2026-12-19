"""The shelf of models NOVA can think with.

Three endpoints: Ollama (every installed model, on this machine), a llama.cpp server
(optional; it runs models Ollama cannot load yet) and Claude (the Claude Code CLI on the
owner's subscription, in the cloud).
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

import httpx

from .config import Config, split_brain_id
from .net import Outbound, is_loopback

CLAUDE_API = "https://api.anthropic.com"
# Without these the CLI talks to Anthropic with the subscription login. A local-model run sets them
# to point Claude Code at Ollama; that must never leak into a "cloud" brain.
CLAUDE_ENV_DROP = ("ANTHROPIC_BASE_URL", "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")
STREAM_LINE_LIMIT = 1 << 20


@dataclass(frozen=True)
class BrainStats:
    model: str
    prompt_tokens: int
    output_tokens: int
    load_ms: int


class BrainError(Exception):
    """A model call failed. The message is a plain sentence that is safe to show."""


class Brain(Protocol):
    id: str
    provider: str
    model: str
    where: str  # local | network | cloud
    num_predict: int

    def stream(self, messages: list[dict], num_predict: int) -> AsyncIterator[str | BrainStats]: ...

    async def status(self) -> dict: ...

    async def load(self) -> None: ...


def _same_model(tag: str, name: str) -> bool:
    return name == tag or name == f"{tag}:latest" or f"{name}:latest" == tag


async def ollama_models(url: str, outbound: Outbound) -> list[str] | None:
    """Installed model tags, or None when Ollama does not answer."""
    try:
        response = await outbound.request("GET", f"{url}/api/tags", reason="brain.status")
        return [m["name"] for m in response.json().get("models", []) if m.get("name")]
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        return None


class OllamaBrain:
    provider = "ollama"

    def __init__(self, model: str, url: str, num_predict: int, outbound: Outbound):
        self.id = f"ollama:{model}"
        self.model = model
        self.url = url
        self.num_predict = num_predict
        self.outbound = outbound
        self.where = "local" if is_loopback(httpx.URL(url).host) else "network"

    def _unreachable(self, exc: Exception) -> BrainError:
        return BrainError(
            f"Ollama is not answering at {self.url} ({type(exc).__name__}). Is it running?"
        )

    async def stream(self, messages: list[dict], num_predict: int) -> AsyncIterator[str | BrainStats]:
        body = {
            "model": self.model,
            "messages": messages,
            "stream": True,
            # a small model can spend its whole budget thinking silently
            "think": False,
            "options": {"num_predict": num_predict},
        }
        try:
            async with self.outbound.stream(
                "POST", f"{self.url}/api/chat", reason="brain.chat", json=body
            ) as response:
                if response.status_code != 200:
                    text = (await response.aread()).decode(errors="replace")
                    if response.status_code == 404 and "not found" in text:
                        raise BrainError(
                            f"The model {self.model} is not installed. Run: ollama pull {self.model}"
                        )
                    raise BrainError(f"Ollama answered {response.status_code}: {text[:200]}")
                async for line in response.aiter_lines():
                    if not line.strip():
                        continue
                    try:
                        data = json.loads(line)
                    except ValueError:
                        raise BrainError("Ollama sent a reply NOVA could not read.") from None
                    if data.get("error"):
                        raise BrainError(f"Ollama reported an error: {data['error']}")
                    delta = (data.get("message") or {}).get("content") or ""
                    if delta:
                        yield delta
                    if data.get("done"):
                        yield BrainStats(
                            model=self.model,
                            prompt_tokens=int(data.get("prompt_eval_count") or 0),
                            output_tokens=int(data.get("eval_count") or 0),
                            load_ms=int((data.get("load_duration") or 0) / 1_000_000),
                        )
                        return
        except httpx.HTTPError as exc:
            raise self._unreachable(exc) from None

    async def status(self) -> dict:
        installed = await ollama_models(self.url, self.outbound)
        if installed is None:
            return {"reachable": False, "present": False, "loaded": False}
        try:
            running = await self.outbound.request("GET", f"{self.url}/api/ps", reason="brain.status")
            loaded = [m.get("name", "") for m in running.json().get("models", [])]
        except (httpx.HTTPError, ValueError):
            loaded = []
        return {
            "reachable": True,
            "present": any(_same_model(self.model, name) for name in installed),
            "loaded": any(_same_model(self.model, name) for name in loaded),
        }

    async def load(self) -> None:
        """Load the model into memory. An empty chat is Ollama's way to do that."""
        try:
            response = await self.outbound.request(
                "POST", f"{self.url}/api/chat", reason="brain.load",
                json={"model": self.model, "messages": [], "stream": False},
            )
        except httpx.HTTPError as exc:
            raise self._unreachable(exc) from None
        if response.status_code == 404:
            raise BrainError(f"The model {self.model} is not installed. Run: ollama pull {self.model}")
        if response.status_code != 200:
            raise BrainError(f"Ollama answered {response.status_code} while loading {self.model}.")


async def llamacpp_models(url: str, outbound: Outbound) -> list[str] | None:
    """The models a llama.cpp server serves, or None when it does not answer."""
    try:
        response = await outbound.request("GET", f"{url}/v1/models", reason="brain.status")
        return [m["id"] for m in response.json().get("data", []) if m.get("id")]
    except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError):
        return None


class LlamaCppBrain:
    """A model behind llama.cpp's server (llama-server, also what ramalama starts): the OpenAI-style API."""

    provider = "llamacpp"

    def __init__(self, model: str, url: str, num_predict: int, outbound: Outbound):
        self.id = f"llamacpp:{model}"
        self.model = model
        self.url = url
        self.num_predict = num_predict
        self.outbound = outbound
        self.where = "local" if is_loopback(httpx.URL(url).host) else "network"

    def _unreachable(self, exc: Exception) -> BrainError:
        return BrainError(
            f"The llama.cpp server is not answering at {self.url} ({type(exc).__name__}). Is it running?"
        )

    async def stream(self, messages: list[dict], num_predict: int) -> AsyncIterator[str | BrainStats]:
        body = {
            "model": self.model,
            "messages": messages,
            "stream": True,
            "max_tokens": num_predict,
            "stream_options": {"include_usage": True},
            # as with Ollama's think=False: silent thinking would spend the whole answer budget
            "chat_template_kwargs": {"enable_thinking": False},
        }
        usage: dict = {}
        try:
            async with self.outbound.stream(
                "POST", f"{self.url}/v1/chat/completions", reason="brain.chat", json=body
            ) as response:
                if response.status_code != 200:
                    text = (await response.aread()).decode(errors="replace")
                    raise BrainError(f"The llama.cpp server answered {response.status_code}: {text[:200]}")
                async for line in response.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    payload = line.removeprefix("data:").strip()
                    if payload == "[DONE]":
                        yield BrainStats(
                            model=self.model,
                            prompt_tokens=int(usage.get("prompt_tokens") or 0),
                            output_tokens=int(usage.get("completion_tokens") or 0),
                            load_ms=0,  # the server keeps its model loaded
                        )
                        return
                    try:
                        data = json.loads(payload)
                    except ValueError:
                        raise BrainError("The llama.cpp server sent a reply NOVA could not read.") from None
                    if not isinstance(data, dict):
                        raise BrainError("The llama.cpp server sent a reply NOVA could not read.")
                    if data.get("error"):
                        raise BrainError(f"The llama.cpp server reported an error: {str(data['error'])[:200]}")
                    usage = data.get("usage") or usage
                    for choice in data.get("choices") or []:
                        delta = (choice.get("delta") or {}).get("content") or ""
                        if delta:
                            yield delta
        except httpx.HTTPError as exc:
            raise self._unreachable(exc) from None
        raise BrainError("The llama.cpp server stopped before the answer was complete.")

    async def status(self) -> dict:
        served = await llamacpp_models(self.url, self.outbound)
        if served is None:
            return {"reachable": False, "present": False, "loaded": False}
        present = self.model in served
        return {"reachable": True, "present": present, "loaded": present}

    async def load(self) -> None:
        """Nothing to load (the server holds its model in memory): only check that it is the one asked for."""
        try:
            response = await self.outbound.request("GET", f"{self.url}/v1/models", reason="brain.load")
            served = [m.get("id") for m in response.json().get("data", [])]
        except httpx.HTTPError as exc:
            raise self._unreachable(exc) from None
        except (ValueError, AttributeError):
            raise BrainError("The llama.cpp server sent a reply NOVA could not read.") from None
        if self.model not in served:
            raise BrainError(
                f"The llama.cpp server at {self.url} serves {', '.join(map(str, served)) or 'no model'}, "
                f"not {self.model}."
            )


def render_prompt(messages: list[dict]) -> tuple[str, str]:
    """Split chat messages into (system prompt, one prompt text) for a one-shot CLI call."""
    system = "\n\n".join(m["content"] for m in messages if m["role"] == "system")
    turns = [m for m in messages if m["role"] != "system"]
    if not turns:
        return system, ""
    *earlier, last = turns
    if not earlier:
        return system, last["content"]
    lines = ["Earlier in this conversation:"]
    for message in earlier:
        speaker = "Owner" if message["role"] == "user" else "NOVA"
        lines.append(f"{speaker}: {message['content']}")
    return system, "\n".join(lines) + "\n\n" + last["content"]


class ClaudeBrain:
    """Claude through `claude -p`: the subscription login, no tools, no hooks, no MCP."""

    provider = "claude"
    where = "cloud"

    def __init__(self, model: str, bin: str, cwd: Path, outbound: Outbound, spawn=None):
        self.id = f"claude:{model}"
        self.model = model
        self.bin = bin
        self.cwd = cwd
        self.outbound = outbound
        self.num_predict = 300  # not used by the CLI; kept so every brain has the same shape
        self._spawn = spawn or asyncio.create_subprocess_exec

    def _argv(self, system: str) -> list[str]:
        return [
            self.bin, "-p",
            "--model", self.model,
            "--system-prompt", system,
            "--tools", "",               # a chat brain acts on nothing
            "--strict-mcp-config",       # no MCP servers
            "--setting-sources", "",     # no user or project settings: no hooks, no rules
            "--disable-slash-commands",
            "--no-session-persistence",
            "--output-format", "stream-json",
            "--include-partial-messages",
            "--verbose",
        ]

    async def stream(self, messages: list[dict], num_predict: int) -> AsyncIterator[str | BrainStats]:
        system, prompt = render_prompt(messages)
        env = {k: v for k, v in os.environ.items() if k not in CLAUDE_ENV_DROP}
        # the CLI opens this connection, not NOVA; it is logged so the drill stays honest
        self.outbound.note(CLAUDE_API, "brain.claude")
        self.cwd.mkdir(parents=True, exist_ok=True)
        try:
            proc = await self._spawn(
                *self._argv(system),
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE, cwd=self.cwd, env=env, limit=STREAM_LINE_LIMIT,
            )
        except OSError:
            raise BrainError(
                f"The Claude Code CLI was not found at {self.bin!r}. Install it or set [claude] bin."
            ) from None

        finished = False
        try:
            proc.stdin.write(prompt.encode())
            await proc.stdin.drain()
            proc.stdin.close()
            served = self.model
            async for raw in proc.stdout:
                try:
                    data = json.loads(raw)
                except ValueError:
                    continue
                kind = data.get("type")
                if kind == "system" and data.get("subtype") == "init":
                    served = data.get("model") or served
                elif kind == "stream_event":
                    event = data.get("event") or {}
                    delta = event.get("delta") or {}
                    if event.get("type") == "content_block_delta" and delta.get("type") == "text_delta":
                        if delta.get("text"):
                            yield delta["text"]
                elif kind == "result":
                    if data.get("is_error"):
                        said = str(data.get("result") or "an error with no text").strip()
                        raise BrainError(
                            f"Claude said: {said} Switch to a local brain to keep going."
                        )
                    usage = data.get("usage") or {}
                    yield BrainStats(
                        model=served,
                        prompt_tokens=sum(int(usage.get(key) or 0) for key in (
                            "input_tokens", "cache_creation_input_tokens",
                            "cache_read_input_tokens")),
                        output_tokens=int(usage.get("output_tokens") or 0),
                        load_ms=0,
                    )
                    finished = True
                    await proc.wait()
                    return
            code = await proc.wait()
            finished = True
            detail = (await proc.stderr.read()).decode(errors="replace").strip()[-300:]
            raise BrainError(
                f"The Claude Code CLI stopped without an answer (exit {code})"
                + (f": {detail}" if detail else ".")
            )
        finally:
            if not finished and proc.returncode is None:
                # the reader left, or something failed: do not leave the CLI running
                proc.terminate()

    async def status(self) -> dict:
        found = shutil.which(self.bin) is not None
        # nothing to load: a cloud brain is ready whenever the CLI exists
        return {"reachable": found, "present": found, "loaded": found}

    async def load(self) -> None:
        return None


class Shelf:
    def __init__(self, cfg: Config, outbound: Outbound):
        self.cfg = cfg
        self.outbound = outbound
        self.live = cfg.boot_brain

    def _make(self, brain_id: str) -> Brain:
        provider, model = split_brain_id(brain_id)
        if provider == "claude":
            return ClaudeBrain(model, self.cfg.claude_bin, self.cfg.data_dir / "claude",
                               self.outbound)
        if provider == "llamacpp":
            return LlamaCppBrain(model, self.cfg.llamacpp_url, self.cfg.num_predict, self.outbound)
        return OllamaBrain(model, self.cfg.ollama_url, self.cfg.num_predict, self.outbound)

    def get(self) -> Brain:
        return self._make(self.live)

    async def options(self) -> list[dict]:
        """Every brain on offer right now: installed Ollama models, a llama.cpp server's, then Claude models."""
        options: list[dict] = []
        probe = OllamaBrain("-", self.cfg.ollama_url, self.cfg.num_predict, self.outbound)
        for name in await ollama_models(self.cfg.ollama_url, self.outbound) or []:
            options.append({"id": f"ollama:{name}", "provider": "ollama", "model": name,
                            "where": probe.where})
        if self.cfg.llamacpp_url:
            where = LlamaCppBrain("-", self.cfg.llamacpp_url, self.cfg.num_predict, self.outbound).where
            for name in await llamacpp_models(self.cfg.llamacpp_url, self.outbound) or []:
                try:
                    split_brain_id(f"llamacpp:{name}")
                except ValueError:
                    continue  # a served name (a path with spaces, say) that a brain id may not carry
                options.append({"id": f"llamacpp:{name}", "provider": "llamacpp", "model": name,
                                "where": where})
        if shutil.which(self.cfg.claude_bin):
            for name in self.cfg.claude_models:
                options.append({"id": f"claude:{name}", "provider": "claude", "model": name,
                                "where": "cloud"})
        return options

    async def switch(self, brain_id: str) -> None:
        """Runtime only: a restart boots the configured brain again."""
        if brain_id not in {option["id"] for option in await self.options()}:
            raise KeyError(brain_id)
        self.live = brain_id

    async def describe(self) -> dict:
        brain = self.get()
        return {
            "live": brain.id,
            "provider": brain.provider,
            "model": brain.model,
            "where": brain.where,
            **await brain.status(),
            "options": await self.options(),
        }
