"""The local pre-pass keeps a fact only when its quote is really in the transcript (no model is called)."""
import importlib.util
import json
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
_spec = importlib.util.spec_from_file_location("local_memory_agent", HERE / "local_memory_agent.py")
lma = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(lma)

TEXT = "USER: please use uv, not pip, for every\nPython project here.\nASSISTANT: ok"


def fact(**over):
    return {"content": "The user wants uv instead of pip for Python projects.", "kind": "preference",
            "domain": "python", "confidence": 0.9, "quote": "use uv, not pip", **over}


def test_a_real_quote_passes_and_is_not_stored():
    facts, dropped = lma.clean_facts([fact()], TEXT)
    assert [f["content"] for f in facts] == [fact()["content"]] and dropped == 0
    assert "quote" not in facts[0]


def test_whitespace_and_case_do_not_matter():
    assert lma.clean_facts([fact(quote="USE UV,  NOT PIP, for every python project")], TEXT)[1] == 0


def test_an_invented_quote_is_dropped_and_counted():
    assert lma.clean_facts([fact(quote="always run the linter before committing")], TEXT) == ([], 1)


def test_missing_short_or_odd_quotes_are_dropped():
    bad = [{k: v for k, v in fact().items() if k != "quote"}, fact(quote="use uv"), fact(quote=None), fact(quote=7)]
    assert lma.clean_facts(bad, TEXT) == ([], 4)


def test_the_prompt_asks_for_a_quote():
    assert '"quote"' in lma.PROMPT


class FakeReply:
    def __init__(self, payload):
        self.payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self, *args):
        return json.dumps(self.payload).encode()


def llamacpp_server(monkeypatch, replies):
    """Fake urlopen: records each request body and answers with the next reply (an HTTP error code or a dict)."""
    sent = []

    def urlopen(req, timeout=None):
        sent.append((req.full_url, json.loads(req.data)))
        reply = replies.pop(0)
        if isinstance(reply, int):
            raise lma.urllib.error.HTTPError(req.full_url, reply, "boom", {}, None)
        return FakeReply({"choices": [{"message": {"role": "assistant", "content": json.dumps(reply)}}]})

    monkeypatch.setattr(lma, "LLAMACPP_URL", "http://127.0.0.1:8092")
    monkeypatch.setattr(lma, "MODEL", "qwen4")
    monkeypatch.setattr(lma.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(lma.time, "sleep", lambda s: None)
    return sent


def test_the_llamacpp_server_gets_a_chat_request_and_the_conversation_continues(monkeypatch):
    sent = llamacpp_server(monkeypatch, [{"facts": [{"content": "x"}]}, {"keep": [0]}])
    data, context = lma._generate("first")
    assert data == {"facts": [{"content": "x"}]}
    url, body = sent[0]
    assert url == "http://127.0.0.1:8092/v1/chat/completions"
    assert body == {"model": "qwen4", "messages": [{"role": "user", "content": "first"}], "temperature": 0.1,
                    "response_format": {"type": "json_object"}, "chat_template_kwargs": {"enable_thinking": False}}
    assert [m["role"] for m in context] == ["user", "assistant"]
    verdict, _ = lma._generate("second", context)
    assert verdict == {"keep": [0]}
    assert [m["role"] for m in sent[1][1]["messages"]] == ["user", "assistant", "user"]


def test_the_llamacpp_path_retries_a_server_error_three_times(monkeypatch):
    sent = llamacpp_server(monkeypatch, [503, 500, {"substantive": False}])
    assert lma._generate("x")[0] == {"substantive": False} and len(sent) == 3
    llamacpp_server(monkeypatch, [500, 500, 500])
    with pytest.raises(lma.urllib.error.HTTPError):
        lma._generate("x")


def test_a_llamacpp_reply_without_a_message_is_an_empty_answer(monkeypatch):
    def urlopen(req, timeout=None):
        return FakeReply({"choices": []})

    monkeypatch.setattr(lma, "LLAMACPP_URL", "http://127.0.0.1:8092")
    monkeypatch.setattr(lma.urllib.request, "urlopen", urlopen)
    data, context = lma._generate("x")
    assert data == {} and context == [{"role": "user", "content": "x"}]
