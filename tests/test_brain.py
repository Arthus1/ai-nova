import json
import sys
from dataclasses import replace

import httpx
import pytest

from nova.brain import BrainError, BrainStats, ClaudeBrain, LlamaCppBrain, OllamaBrain, Shelf, render_prompt
from nova.config import Config
from nova.net import Outbound

URL = "http://127.0.0.1:11434"
LINES = [
    {"message": {"content": "Hel"}},
    {"message": {"content": ""}},
    {"message": {"content": "lo"}},
    {"done": True, "message": {"content": ""}, "prompt_eval_count": 47, "eval_count": 2,
     "load_duration": 4_030_000_000},
]


def ndjson(lines):
    return ("\n".join(json.dumps(line) for line in lines) + "\n").encode()


def ollama_with(handler):
    return OllamaBrain("qwen3.5:9b", URL, 300, Outbound(httpx.MockTransport(handler)))


async def collect(gen):
    return [item async for item in gen]


# -- Ollama ---------------------------------------------------------------

def test_ollama_identity():
    brain = ollama_with(lambda r: httpx.Response(200))
    assert (brain.id, brain.provider, brain.model, brain.where) == (
        "ollama:qwen3.5:9b", "ollama", "qwen3.5:9b", "local")
    remote = OllamaBrain("m", "http://nova-host:11434", 300, Outbound())
    assert remote.where == "network"


async def test_stream_yields_deltas_then_stats():
    brain = ollama_with(lambda request: httpx.Response(200, content=ndjson(LINES)))
    items = await collect(brain.stream([{"role": "user", "content": "hi"}], 300))
    assert items == ["Hel", "lo", BrainStats(model="qwen3.5:9b", prompt_tokens=47,
                                             output_tokens=2, load_ms=4030)]


async def test_request_body():
    seen = {}

    def handler(request):
        seen["url"] = str(request.url)
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, content=ndjson(LINES))

    messages = [{"role": "system", "content": "p"}, {"role": "user", "content": "hi"}]
    await collect(ollama_with(handler).stream(messages, 300))
    assert seen["url"] == f"{URL}/api/chat"
    assert seen["body"]["model"] == "qwen3.5:9b"
    assert seen["body"]["think"] is False
    assert seen["body"]["stream"] is True
    assert seen["body"]["options"]["num_predict"] == 300
    assert seen["body"]["messages"] == messages


async def test_connection_refused_is_a_plain_error():
    def handler(request):
        raise httpx.ConnectError("refused")

    with pytest.raises(BrainError) as err:
        await collect(ollama_with(handler).stream([], 300))
    assert "Ollama" in str(err.value) and "127.0.0.1:11434" in str(err.value)


async def test_missing_model_names_the_pull_command():
    brain = ollama_with(lambda request: httpx.Response(404, json={"error": "model 'qwen3.5:9b' not found"}))
    with pytest.raises(BrainError, match="ollama pull qwen3.5:9b"):
        await collect(brain.stream([], 300))


async def test_error_line_in_stream():
    brain = ollama_with(lambda request: httpx.Response(200, content=ndjson([{"error": "out of memory"}])))
    with pytest.raises(BrainError, match="out of memory"):
        await collect(brain.stream([], 300))


async def test_garbage_line_is_a_plain_error():
    brain = ollama_with(lambda request: httpx.Response(200, content=b"<html>not json</html>\n"))
    with pytest.raises(BrainError):
        await collect(brain.stream([], 300))


def tags_handler(installed=("qwen3.5:9b", "gemma4:12b"), loaded=()):
    def handler(request):
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": n} for n in installed]})
        if request.url.path == "/api/ps":
            return httpx.Response(200, json={"models": [{"name": n} for n in loaded]})
        return httpx.Response(200, json={"done": True})
    return handler


async def test_status():
    assert await ollama_with(tags_handler()).status() == {
        "reachable": True, "present": True, "loaded": False}


async def test_status_when_ollama_is_down():
    def handler(request):
        raise httpx.ConnectError("refused")

    assert await ollama_with(handler).status() == {"reachable": False, "present": False, "loaded": False}


async def test_load_posts_an_empty_chat():
    seen = {}

    def handler(request):
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"done": True, "done_reason": "load"})

    await ollama_with(handler).load()
    assert seen["body"]["model"] == "qwen3.5:9b" and seen["body"]["messages"] == []


class TrackedStream(httpx.AsyncByteStream):
    def __init__(self):
        self.closed = False

    async def __aiter__(self):
        yield ndjson(LINES[:1])
        yield ndjson(LINES[2:])

    async def aclose(self):
        self.closed = True


async def test_closing_generator_closes_stream():
    stream = TrackedStream()
    brain = ollama_with(lambda request: httpx.Response(200, stream=stream))
    gen = brain.stream([], 300)
    assert await gen.__anext__() == "Hel"
    await gen.aclose()
    assert stream.closed is True


# -- Claude (the Claude Code CLI on the subscription) ----------------------

def delta(text):
    return {"type": "stream_event", "event": {"type": "content_block_delta",
                                               "delta": {"type": "text_delta", "text": text}}}


CLAUDE_LINES = [
    {"type": "system", "subtype": "init", "model": "claude-haiku-5-5", "tools": []},
    delta("Hel"),
    {"type": "stream_event", "event": {"type": "content_block_delta",
                                       "delta": {"type": "thinking_delta", "thinking": "hmm"}}},
    delta("lo"),
    {"type": "assistant", "message": {"content": [{"type": "text", "text": "Hello"}]}},
    {"type": "result", "subtype": "success", "is_error": False, "result": "Hello",
     "usage": {"input_tokens": 2, "cache_creation_input_tokens": 661,
               "cache_read_input_tokens": 10, "output_tokens": 39}},
]


class FakeStdin:
    def __init__(self):
        self.data = b""
        self.closed = False

    def write(self, data):
        self.data += data

    async def drain(self):
        pass

    def close(self):
        self.closed = True


class FakeReader:
    def __init__(self, chunks):
        self.chunks = list(chunks)

    def __aiter__(self):
        return self

    async def __anext__(self):
        if not self.chunks:
            raise StopAsyncIteration
        return self.chunks.pop(0)

    async def read(self):
        data = b"".join(self.chunks)
        self.chunks = []
        return data


class FakeProc:
    def __init__(self, lines, returncode=0, stderr=b""):
        self.stdin = FakeStdin()
        self.stdout = FakeReader((json.dumps(line) + "\n").encode() for line in lines)
        self.stderr = FakeReader([stderr])
        self.returncode = None
        self._returncode = returncode
        self.terminated = False

    async def wait(self):
        self.returncode = self._returncode
        return self.returncode

    def terminate(self):
        self.terminated = True


class Spawner:
    def __init__(self, proc=None, error=None):
        self.proc = proc
        self.error = error
        self.calls = []

    async def __call__(self, *argv, **kw):
        self.calls.append((list(argv), kw))
        if self.error:
            raise self.error
        return self.proc


MESSAGES = [
    {"role": "system", "content": "PERSONA"},
    {"role": "user", "content": "first question"},
    {"role": "assistant", "content": "first answer"},
    {"role": "user", "content": "Notes:\n<<<a>>>\nb\n\nQuestion: second?"},
]


def claude_with(tmp_path, spawner, outbound=None):
    return ClaudeBrain("haiku", "claude", tmp_path, outbound or Outbound(), spawn=spawner)


def test_claude_identity(tmp_path):
    brain = claude_with(tmp_path, Spawner())
    assert (brain.id, brain.provider, brain.model, brain.where) == (
        "claude:haiku", "claude", "haiku", "cloud")


def test_render_prompt():
    system, prompt = render_prompt(MESSAGES)
    assert system == "PERSONA"
    assert prompt.index("first question") < prompt.index("first answer") < prompt.index("Question: second?")
    assert prompt.rstrip().endswith("Question: second?")
    assert render_prompt([{"role": "system", "content": "P"}, {"role": "user", "content": "hi"}]) == ("P", "hi")


async def test_claude_stream_yields_text_then_stats(tmp_path):
    brain = claude_with(tmp_path, Spawner(FakeProc(CLAUDE_LINES)))
    items = await collect(brain.stream(MESSAGES, 300))
    assert items == ["Hel", "lo", BrainStats(model="claude-haiku-5-5", prompt_tokens=673,
                                             output_tokens=39, load_ms=0)]


async def test_claude_command_line_and_prompt(tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "http://127.0.0.1:11434")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-should-not-be-used")
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "ollama")
    proc = FakeProc(CLAUDE_LINES)
    spawner = Spawner(proc)
    await collect(claude_with(tmp_path, spawner).stream(MESSAGES, 300))
    argv, kw = spawner.calls[0]
    assert argv[:2] == ["claude", "-p"]

    def after(flag):
        return argv[argv.index(flag) + 1]

    assert after("--model") == "haiku"
    assert after("--system-prompt") == "PERSONA"
    assert after("--tools") == ""            # no tools at all
    assert after("--setting-sources") == ""  # no hooks, no rules
    for flag in ("--strict-mcp-config", "--disable-slash-commands", "--no-session-persistence"):
        assert flag in argv
    assert after("--output-format") == "stream-json"
    assert kw["cwd"] == tmp_path
    for name in ("ANTHROPIC_BASE_URL", "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"):
        assert name not in kw["env"]
    assert "PATH" in kw["env"]
    sent = proc.stdin.data.decode()
    assert "first question" in sent and sent.rstrip().endswith("Question: second?")
    assert "PERSONA" not in sent and proc.stdin.closed


async def test_claude_logs_the_cloud_host(tmp_path):
    outbound = Outbound()
    await collect(claude_with(tmp_path, Spawner(FakeProc(CLAUDE_LINES)), outbound).stream(MESSAGES, 300))
    assert outbound.connections() == [
        {"host": "api.anthropic.com", "reason": "brain.claude", "loopback": False}]


async def test_claude_usage_limit_is_a_plain_error(tmp_path):
    lines = [{"type": "result", "subtype": "success", "is_error": True,
              "result": "You've hit your 5-hour limit · resets 3pm"}]
    with pytest.raises(BrainError) as err:
        await collect(claude_with(tmp_path, Spawner(FakeProc(lines, returncode=1))).stream(MESSAGES, 300))
    assert "You've hit your 5-hour limit" in str(err.value)
    assert "local" in str(err.value)


async def test_claude_missing_binary(tmp_path):
    spawner = Spawner(error=FileNotFoundError("claude"))
    with pytest.raises(BrainError, match="Claude Code CLI"):
        await collect(claude_with(tmp_path, spawner).stream(MESSAGES, 300))


async def test_claude_exit_without_result(tmp_path):
    proc = FakeProc([], returncode=1, stderr=b"Error: not logged in\n")
    with pytest.raises(BrainError, match="not logged in"):
        await collect(claude_with(tmp_path, Spawner(proc)).stream(MESSAGES, 300))


async def test_closing_generator_stops_the_cli(tmp_path):
    proc = FakeProc(CLAUDE_LINES)
    gen = claude_with(tmp_path, Spawner(proc)).stream(MESSAGES, 300)
    assert await gen.__anext__() == "Hel"
    await gen.aclose()
    assert proc.terminated is True


async def test_claude_status(tmp_path):
    found = ClaudeBrain("haiku", sys.executable, tmp_path, Outbound())
    missing = ClaudeBrain("haiku", "/nonexistent/claude", tmp_path, Outbound())
    assert await found.status() == {"reachable": True, "present": True, "loaded": True}
    assert await missing.status() == {"reachable": False, "present": False, "loaded": False}


# -- the shelf --------------------------------------------------------------

def shelf_with(tmp_path, handler=None, **changes):
    cfg = replace(Config(data_dir=tmp_path, claude_bin=sys.executable), **changes)
    return Shelf(cfg, Outbound(httpx.MockTransport(handler or tags_handler())))


def test_shelf_boots_on_the_configured_brain(tmp_path):
    shelf = shelf_with(tmp_path)
    assert shelf.live == "ollama:qwen3.5:9b"
    assert isinstance(shelf.get(), OllamaBrain) and shelf.get().model == "qwen3.5:9b"
    cloud = shelf_with(tmp_path, boot_brain="claude:sonnet")
    assert isinstance(cloud.get(), ClaudeBrain) and cloud.get().model == "sonnet"


async def test_shelf_options_come_from_both_endpoints(tmp_path):
    options = await shelf_with(tmp_path).options()
    assert options == [
        {"id": "ollama:qwen3.5:9b", "provider": "ollama", "model": "qwen3.5:9b", "where": "local"},
        {"id": "ollama:gemma4:12b", "provider": "ollama", "model": "gemma4:12b", "where": "local"},
        {"id": "claude:haiku", "provider": "claude", "model": "haiku", "where": "cloud"},
        {"id": "claude:sonnet", "provider": "claude", "model": "sonnet", "where": "cloud"},
        {"id": "claude:opus", "provider": "claude", "model": "opus", "where": "cloud"},
        {"id": "claude:fable", "provider": "claude", "model": "fable", "where": "cloud"},
    ]


async def test_shelf_options_without_ollama_or_claude(tmp_path):
    def down(request):
        raise httpx.ConnectError("refused")

    assert await shelf_with(tmp_path, down, claude_bin="/nonexistent/claude").options() == []


async def test_shelf_switch(tmp_path):
    shelf = shelf_with(tmp_path)
    await shelf.switch("ollama:gemma4:12b")
    assert shelf.live == "ollama:gemma4:12b" and shelf.get().model == "gemma4:12b"
    await shelf.switch("claude:haiku")
    assert shelf.live == "claude:haiku" and shelf.get().where == "cloud"


@pytest.mark.parametrize("brain_id", ["ollama:not-installed", "claude:nope", "nope", "claude:--help", ""])
async def test_shelf_switch_refuses_what_is_not_on_offer(tmp_path, brain_id):
    shelf = shelf_with(tmp_path)
    with pytest.raises(KeyError):
        await shelf.switch(brain_id)
    assert shelf.live == "ollama:qwen3.5:9b"


async def test_shelf_describe(tmp_path):
    info = await shelf_with(tmp_path, tags_handler(loaded=("qwen3.5:9b",))).describe()
    assert info["live"] == "ollama:qwen3.5:9b"
    assert (info["provider"], info["model"], info["where"]) == ("ollama", "qwen3.5:9b", "local")
    assert (info["reachable"], info["present"], info["loaded"]) == (True, True, True)
    assert [o["id"] for o in info["options"]][:1] == ["ollama:qwen3.5:9b"] and len(info["options"]) == 6


# -- llama.cpp server -------------------------------------------------------

LLAMA_URL = "http://127.0.0.1:8092"
SSE = [
    {"choices": [{"delta": {"role": "assistant", "content": None}}]},
    {"choices": [{"delta": {"content": "Hel"}}]},
    {"choices": [{"delta": {"reasoning_content": "hm"}}]},
    {"choices": [{"delta": {"content": "lo"}}]},
    {"choices": [{"delta": {}, "finish_reason": "stop"}]},
    {"choices": [], "usage": {"prompt_tokens": 47, "completion_tokens": 2}},
]


def sse(chunks):
    return ("".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n").encode()


def llamacpp_with(handler):
    return LlamaCppBrain("qwen4", LLAMA_URL, 300, Outbound(httpx.MockTransport(handler)))


def test_llamacpp_identity():
    brain = llamacpp_with(lambda r: httpx.Response(200))
    assert (brain.id, brain.provider, brain.model, brain.where) == (
        "llamacpp:qwen4", "llamacpp", "qwen4", "local")
    assert LlamaCppBrain("m", "http://nova-host:8092", 300, Outbound()).where == "network"


async def test_llamacpp_stream_yields_deltas_then_stats():
    seen = {}

    def handler(request):
        seen["url"] = str(request.url)
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, content=sse(SSE))

    messages = [{"role": "system", "content": "p"}, {"role": "user", "content": "hi"}]
    items = await collect(llamacpp_with(handler).stream(messages, 300))
    assert items == ["Hel", "lo", BrainStats(model="qwen4", prompt_tokens=47, output_tokens=2, load_ms=0)]
    assert seen["url"] == f"{LLAMA_URL}/v1/chat/completions"
    body = seen["body"]
    assert (body["model"], body["messages"], body["stream"], body["max_tokens"]) == ("qwen4", messages, True, 300)
    assert body["chat_template_kwargs"] == {"enable_thinking": False}  # thinking would eat the budget
    assert body["stream_options"] == {"include_usage": True}


async def test_llamacpp_errors_are_plain_sentences():
    def refused(request):
        raise httpx.ConnectError("refused")

    with pytest.raises(BrainError, match="llama.cpp server is not answering at http://127.0.0.1:8092"):
        await collect(llamacpp_with(refused).stream([], 300))
    with pytest.raises(BrainError, match="answered 500: boom"):
        await collect(llamacpp_with(lambda r: httpx.Response(500, text="boom")).stream([], 300))
    with pytest.raises(BrainError, match="could not read"):
        await collect(llamacpp_with(lambda r: httpx.Response(200, content=b"data: {nope\n\n")).stream([], 300))
    with pytest.raises(BrainError, match="could not read"):
        await collect(llamacpp_with(lambda r: httpx.Response(200, content=b"data: [1]\n\n")).stream([], 300))
    with pytest.raises(BrainError, match="reported an error: e{200}$"):
        await collect(llamacpp_with(lambda r: httpx.Response(
            200, content=b'data: {"error": "' + b"e" * 500 + b'"}\n\n')).stream([], 300))
    cut = sse(SSE[:2]).replace(b"data: [DONE]\n\n", b"")
    with pytest.raises(BrainError, match="stopped before the answer was complete"):
        await collect(llamacpp_with(lambda r: httpx.Response(200, content=cut)).stream([], 300))


async def test_llamacpp_status_and_load():
    served = lambda r: httpx.Response(200, json={"data": [{"id": "qwen4"}]})  # noqa: E731
    assert await llamacpp_with(served).status() == {"reachable": True, "present": True, "loaded": True}
    await llamacpp_with(served).load()
    other = lambda r: httpx.Response(200, json={"data": [{"id": "other"}]})  # noqa: E731
    assert await llamacpp_with(other).status() == {"reachable": True, "present": False, "loaded": False}
    with pytest.raises(BrainError, match="serves other, not qwen4"):
        await llamacpp_with(other).load()

    def refused(request):
        raise httpx.ConnectError("refused")

    assert await llamacpp_with(refused).status() == {"reachable": False, "present": False, "loaded": False}
    with pytest.raises(BrainError, match="not answering"):
        await llamacpp_with(refused).load()


async def test_shelf_offers_llamacpp_models_only_when_a_server_is_set(tmp_path):
    def handler(request):
        if request.url.port == 8092:
            return httpx.Response(200, json={"data": [{"id": "qwen4"}, {"id": "bad name"}]})
        return httpx.Response(200, json={"models": [{"name": "qwen3.5:9b"}]})

    outbound = Outbound(httpx.MockTransport(handler))
    base = Config(data_dir=tmp_path, claude_bin="/nonexistent/claude")
    assert [o["id"] for o in await Shelf(base, outbound).options()] == ["ollama:qwen3.5:9b"]
    shelf = Shelf(replace(base, llamacpp_url=LLAMA_URL), outbound)
    options = await shelf.options()
    assert [o["id"] for o in options] == ["ollama:qwen3.5:9b", "llamacpp:qwen4"]
    assert options[1] == {"id": "llamacpp:qwen4", "provider": "llamacpp", "model": "qwen4", "where": "local"}
    await shelf.switch("llamacpp:qwen4")
    assert isinstance(shelf.get(), LlamaCppBrain) and shelf.get().url == LLAMA_URL
