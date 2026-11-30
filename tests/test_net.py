import httpx
import pytest

from nova.net import Outbound, is_loopback


def ok_transport():
    return httpx.MockTransport(lambda request: httpx.Response(200, json={"ok": True}))


async def test_logs_host_and_reason():
    out = Outbound(ok_transport())
    await out.request("GET", "http://127.0.0.1:11434/api/tags", reason="brain.status")
    await out.request("POST", "http://example.com/x", reason="brain.chat")
    assert out.connections() == [
        {"host": "127.0.0.1", "reason": "brain.status", "loopback": True},
        {"host": "example.com", "reason": "brain.chat", "loopback": False},
    ]


async def test_stream_is_logged_too():
    out = Outbound(ok_transport())
    async with out.stream("POST", "http://localhost:11434/api/chat", reason="brain.chat") as resp:
        await resp.aread()
    assert out.connections() == [{"host": "localhost", "reason": "brain.chat", "loopback": True}]


async def test_begin_turn_clears():
    out = Outbound(ok_transport())
    await out.request("GET", "http://127.0.0.1:1/x", reason="brain.status")
    out.begin_turn()
    assert out.connections() == []


async def test_unregistered_reason_raises_before_connecting():
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(200)

    out = Outbound(httpx.MockTransport(handler))
    with pytest.raises(ValueError, match="telemetry"):
        await out.request("GET", "http://127.0.0.1:1/x", reason="telemetry")
    assert calls == [] and out.connections() == []


@pytest.mark.parametrize("host", ["127.0.0.1", "127.5.5.5", "localhost", "::1", "LOCALHOST"])
def test_is_loopback_true(host):
    assert is_loopback(host)


@pytest.mark.parametrize("host", ["nova-host", "api.anthropic.com", "192.0.2.5", "0.0.0.0", "", "127.0.0.1.evil.com"])
def test_is_loopback_false(host):
    assert not is_loopback(host)


async def test_note_records_a_child_process_connection():
    out = Outbound(ok_transport())
    out.note("https://api.anthropic.com", "brain.claude")
    assert out.connections() == [{"host": "api.anthropic.com", "reason": "brain.claude", "loopback": False}]
    with pytest.raises(ValueError):
        out.note("https://example.com", "nope")
