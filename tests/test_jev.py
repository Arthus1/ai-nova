import json
import time
from dataclasses import replace
from datetime import datetime

import httpx
import pytest

from nova import jev
from nova.config import Config, load_config
from nova.net import Outbound


def lane_answers(choice="small", conf=0.9, security=0.05, vague=0.1):
    return {"lane": {"choice": choice, "confidence": conf},
            "security_sensitive": {"noul": security}, "underspecified": {"noul": vague}}


@pytest.mark.parametrize("answers,lane", [
    (lane_answers("small", 0.9), "small"),
    (lane_answers("medium", 0.8), "small"),          # ordinary work: the default model
    (lane_answers("medium", 0.41), "keep_current"),  # unsure: keep the default
    (lane_answers("high", 0.82), "high"),
    (lane_answers("high", 0.5), "medium"),            # leans hard but unsure
    (lane_answers("escalate", 0.75), "escalate"),
    (lane_answers("small", 0.9, security=0.8), "high"),
    (lane_answers("other", 0.6), "keep_current"),
    (lane_answers("small", 0.9, vague=0.6), "keep_current"),
])
def test_decide_picks_the_lane(answers, lane):
    assert jev.decide(answers) == lane


@pytest.mark.parametrize("lane,plan", [
    ("small", (None, None)), ("keep_current", (None, None)),
    ("medium", (None, "sonnet")), ("high", ("sonnet", None)), ("escalate", ("opus", None)),
])
def test_plan_for_each_lane(lane, plan):
    assert jev.plan(lane) == plan


def test_alerts():
    quiet = {"waiting_for_person": {"noul": 0.1}, "stuck": {"noul": 0.2}, "out_of_depth": {"noul": 0.1}}
    assert jev.alerts_for(quiet, "haiku") == []
    loud = {"waiting_for_person": {"noul": 0.8}, "stuck": {"noul": 0.8}, "out_of_depth": {"noul": 0.9}}
    kinds = [k for k, _ in jev.alerts_for(loud, "haiku")]
    assert kinds == ["needs_you", "stuck", "escalate"]
    assert "re-running it on sonnet" in jev.alerts_for(loud, "haiku")[2][1]
    assert [k for k, _ in jev.alerts_for(loud, "opus")] == ["needs_you", "stuck"]  # nothing stronger
    free = [t for k, t in jev.alerts_for(loud, "opencode/deepseek-v4.1-flash-free") if k == "escalate"]
    assert free and "Claude sonnet" in free[0]


def test_redact_masks_secrets_and_contacts():
    text = "token: abc123secret mail me@example.com key " + "a" * 40 + " call +48 600 700 800"
    out = jev.redact(text)
    assert "abc123secret" not in out and "me@example.com" not in out and "a" * 40 not in out
    assert "600 700 800" not in out


def test_config(tmp_path):
    cfg = load_config(tmp_path / "none.toml")
    assert (cfg.jev_lanes, cfg.jev_supervise, cfg.jev_supervise_every_s) == ("on", "on", 300)
    f = tmp_path / "nova.toml"
    f.write_text('[jev]\nlanes = "shadow"\nsupervise = "off"\nsupervise_every_s = 120\n')
    cfg = load_config(f)
    assert (cfg.jev_lanes, cfg.jev_supervise, cfg.jev_supervise_every_s) == ("shadow", "off", 120)
    f.write_text('[jev]\nlanes = "maybe"\n')
    with pytest.raises(ValueError):
        load_config(f)


# -- the client ---------------------------------------------------------------

class FakeTypeSafe:
    def __init__(self, answers=None, status=200, delay=0.0):
        self.answers, self.status, self.delay, self.calls = answers, status, delay, []

    def handler(self, request: httpx.Request):
        body = json.loads(request.content)
        self.calls.append({"auth": request.headers.get("authorization"), "body": body})
        if self.status != 200:
            return httpx.Response(self.status, json={"error": "nope"})
        answers = self.answers or {name: ({"choice": "small", "confidence": 0.9} if q["type"] == "choice"
                                          else {"noul": 0.05}) for name, q in body["questions"].items()}
        return httpx.Response(200, json={"answers": answers, "usage": {"input_tokens": 321}})


def client(tmp_path, fake, **cfg_changes):
    cfg = replace(Config(data_dir=tmp_path / "data"), **cfg_changes)
    outbound = Outbound(transport=httpx.MockTransport(fake.handler))
    return jev.Jev(cfg, outbound, key="test-key"), cfg, outbound


def run(**over):
    base = dict(id="r-1", prompt="Fix the typo in README.md", skill=None, backend_choice="auto",
                model_choice=None, session_id=None)
    base.update(over)
    return type("Run", (), base)()


async def test_lane_asks_once_and_logs_without_the_prompt(tmp_path):
    fake = FakeTypeSafe(lane_answers("high", 0.82))
    j, cfg, outbound = client(tmp_path, fake)
    decision = await j.lane(run(prompt="Redesign the token store; my key is sk-" + "x" * 40))
    assert (decision.lane, decision.start_model, decision.fallback_model) == ("high", "sonnet", None)
    assert decision.confidence == 0.82
    call = fake.calls[0]
    assert call["auth"] == "Bearer test-key" and call["body"]["model"] == "jev-latest"
    assert "x" * 40 not in call["body"]["state"]["task"]
    assert outbound.connections()[0]["reason"] == "jev.decide"
    log = (cfg.data_dir / "jev" / "lanes.jsonl").read_text()
    assert '"lane": "high"' in log and "Redesign" not in log and "README" not in log


@pytest.mark.parametrize("over", [
    {"model_choice": "opus"}, {"backend_choice": "claude"}, {"session_id": "abc"}, {"prompt": "  "},
    {"model_choice": "local/ollama"},
])
async def test_lane_is_not_asked_when_the_run_is_already_decided(tmp_path, over):
    fake = FakeTypeSafe()
    j, _, _ = client(tmp_path, fake)
    assert await j.lane(run(**over)) is None
    assert fake.calls == []


async def test_lane_fails_open(tmp_path):
    j, _, _ = client(tmp_path, FakeTypeSafe(status=500))
    assert await j.lane(run()) is None
    j, cfg, _ = client(tmp_path, FakeTypeSafe(), jev_lanes="off")
    assert await j.lane(run()) is None
    no_key = jev.Jev(Config(data_dir=tmp_path / "d2"), Outbound(transport=httpx.MockTransport(FakeTypeSafe().handler)),
                     key="")
    assert await no_key.lane(run()) is None


async def test_shadow_logs_but_decides_nothing(tmp_path):
    fake = FakeTypeSafe(lane_answers("high", 0.9))
    j, cfg, _ = client(tmp_path, fake, jev_lanes="shadow")
    assert await j.lane(run()) is None
    assert len(fake.calls) == 1 and '"lane": "high"' in (cfg.data_dir / "jev" / "lanes.jsonl").read_text()


async def test_daily_cap(tmp_path):
    fake = FakeTypeSafe()
    j, cfg, _ = client(tmp_path, fake, jev_lanes_daily_max=2)
    for _ in range(3):
        await j.lane(run())
    assert len(fake.calls) == 2


async def test_watch_reports_alerts(tmp_path):
    fake = FakeTypeSafe({"waiting_for_person": {"noul": 0.85}, "stuck": {"noul": 0.1}, "out_of_depth": {"noul": 0.2}})
    j, cfg, _ = client(tmp_path, fake)
    alerts = await j.watch(run(model_choice=None), "Should I delete the old branch? Please confirm.", 7, "haiku")
    assert [a.kind for a in alerts] == ["needs_you"]
    state = fake.calls[0]["body"]["state"]
    assert state["minutes_running"] == 7 and state["model"] == "haiku"
    assert "confirm" not in (cfg.data_dir / "jev" / "supervise.jsonl").read_text()
    assert await j.watch(run(), "", 7, "haiku") == []  # nothing to read yet


# -- Claude's usage limit -------------------------------------------------------

def test_limit_marker(tmp_path):
    cfg = Config(data_dir=tmp_path / "data")
    assert jev.claude_limited(cfg) is None
    now = datetime(2026, 11, 18, 14, 0)
    until = jev.record_limit(cfg, "You've hit your session limit · resets 6pm", now)
    assert datetime.fromtimestamp(until) == datetime(2026, 11, 18, 18, 0)
    assert jev.reset_epoch("Claude AI usage limit reached|1795000000", now) == 1795000000
    assert jev.reset_epoch("limit, no time given", now) == int(now.timestamp()) + 3600
    (cfg.data_dir / "claude-limit-until").write_text(str(int(time.time()) + 600))
    assert jev.claude_limited(cfg) > time.time()
    (cfg.data_dir / "claude-limit-until").write_text(str(int(time.time()) - 5))
    assert jev.claude_limited(cfg) is None
