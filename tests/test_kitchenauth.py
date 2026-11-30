import asyncio
import json
import stat
from contextlib import asynccontextmanager

import pytest

from nova import kitchenauth
from nova.kitchenauth import Session, discover, login_interactive, scrub_har
from nova.kitchenhttp import KitchenError

SECRET = "SECRET123"


class FakePage:
    def __init__(self, url="about:blank"):
        self.url = url
        self.closed = False
        self.main_frame = object()

    def on(self, *a):
        pass

    def is_closed(self):
        return self.closed

    async def goto(self, url, **kw):
        self.url = url

    async def evaluate(self, js):
        return "Log in"


class FakeContext:
    def __init__(self, cookies, kw):
        self._cookies = list(cookies)
        self.kw = kw
        self.page = FakePage()
        self.pages = [self.page]
        self.handlers = {}
        self.cleared = []
        self.closed = False

    def on(self, event, fn):
        self.handlers.setdefault(event, []).append(fn)

    def emit(self, event, *args):
        for fn in self.handlers.get(event, []):
            fn(*args)

    async def cookies(self):
        return list(self._cookies)

    async def clear_cookies(self, name=None, domain=None):
        self.cleared.append(name)
        self._cookies = [c for c in self._cookies if c["name"] != name]

    async def new_page(self):
        return self.page

    async def storage_state(self, path):
        with open(path, "w") as f:
            json.dump({"cookies": self._cookies, "origins": []}, f)

    async def close(self):
        if self.closed:
            return
        self.closed = True
        self.page.closed = True
        self.emit("close", self)


class FakeResponse:
    def __init__(self, status=200, headers=None, body=""):
        self.status, self.status_text, self.headers, self._body = status, "OK", headers or {}, body

    async def text(self):
        return self._body


class FakeRequest:
    def __init__(self, url, method="GET", headers=None, post_data=None, response=None):
        self.url, self.method, self.headers, self.post_data = url, method, headers or {}, post_data
        self._response = response
        self.timing = {"startTime": 1_700_000_000_000, "responseEnd": 42}

    async def response(self):
        return self._response


def cookie(name, domain=".monsieur-cuisine.com", value=SECRET):
    return {"name": name, "value": value, "domain": domain, "path": "/"}


class FakePlaywright:
    """Scripts what the browser does: `initial` cookies at launch, `after_goto` cookies once the page opened."""

    def __init__(self, initial=(), after_goto=(), chrome_missing=False, close_on_goto=False, requests=()):
        self.requests = list(requests)
        self.initial, self.after_goto = list(initial), list(after_goto)
        self.chrome_missing, self.close_on_goto = chrome_missing, close_on_goto
        self.launches: list[dict] = []
        self.launch_error = None  # callable(kw) -> exception, or None
        self.context: FakeContext | None = None
        self.chromium = self

    async def launch_persistent_context(self, **kw):
        self.launches.append(kw)
        if self.launch_error is not None:
            raise self.launch_error(kw)
        if kw.get("channel") == "chrome" and self.chrome_missing:
            raise RuntimeError("Chromium distribution 'chrome' is not found")
        self.context = FakeContext(self.initial, kw)
        page = self.context.page
        fake = self

        async def goto(url, **k):
            page.url = url
            fake.context._cookies += fake.after_goto
            for r in fake.requests:
                fake.context.emit("requestfinished", r)
            if fake.close_on_goto:
                await asyncio.sleep(0)
                await fake.context.close()

        page.goto = goto
        return self.context

    def factory(self):
        @asynccontextmanager
        async def f():
            yield self
        return f


def mode(path):
    return stat.S_IMODE(path.stat().st_mode)


def test_status_never_without_file(cfg):
    s = Session(cfg)
    assert not s.has_saved()
    assert s.status() == {"state": "never", "checked_at": None, "login_running": False}


def test_status_mark_roundtrip_and_needs_check(cfg):
    now = [1000.0]
    s = Session(cfg, clock=lambda: now[0])
    cfg.kitchen_dir.mkdir(parents=True)
    (cfg.kitchen_dir / "storage_state.json").write_text(json.dumps({"cookies": [cookie("wordpress_logged_in_x")]}))
    assert s.status()["state"] == "unknown" and s.needs_check()
    s.mark("logged_in")
    assert Session(cfg, clock=lambda: now[0]).status()["state"] == "logged_in"
    assert not s.needs_check()
    now[0] += 601
    assert s.needs_check()


async def test_login_saves_state_0600_and_profile_0700(cfg):
    fake = FakePlaywright(after_goto=[cookie("wordpress_logged_in_abc")])
    await login_interactive(cfg, playwright_factory=fake.factory(), poll_s=0.001, timeout_s=5)
    s = Session(cfg)
    assert mode(s.state_path) == 0o600
    assert mode(s.profile_dir) == 0o700
    kw = fake.launches[0]
    assert kw["channel"] == "chrome" and kw["locale"] == "pl-PL" and kw["headless"] is False
    assert "--disable-blink-features=AutomationControlled" in kw["args"]
    assert fake.context.page.url == "https://www.monsieur-cuisine.com/pl/require-login"
    assert s.cookies()["wordpress_logged_in_abc"] == SECRET
    assert s.status()["state"] == "logged_in"


async def test_login_clears_stale_session_cookies(cfg):
    fake = FakePlaywright(initial=[cookie("wordpress_logged_in_old"), cookie("keepme", ".accounts.lidl.com")],
                          after_goto=[cookie("lidl_sso_id_token")])
    await login_interactive(cfg, playwright_factory=fake.factory(), poll_s=0.001, timeout_s=5)
    assert fake.context.cleared == ["wordpress_logged_in_old"]


async def test_login_prefers_chrome_then_chromium(cfg):
    fake = FakePlaywright(after_goto=[cookie("wordpress_logged_in_abc")], chrome_missing=True)
    await login_interactive(cfg, playwright_factory=fake.factory(), poll_s=0.001, timeout_s=5)
    assert [kw.get("channel") for kw in fake.launches] == ["chrome", None]


async def test_login_timeout_writes_log_without_secrets(cfg):
    fake = FakePlaywright(initial=[cookie("other", value=SECRET)])
    with pytest.raises(kitchenauth.LoginFailedError) as e:
        await login_interactive(cfg, playwright_factory=fake.factory(), poll_s=0.001, timeout_s=0.02)
    log = cfg.kitchen_dir / "last-login.log"
    assert log.exists() and mode(log) == 0o600
    assert SECRET not in log.read_text() and SECRET not in str(e.value)
    assert not (cfg.kitchen_dir / "storage_state.json").exists()
    assert fake.context.closed


async def test_login_window_closed_early(cfg):
    fake = FakePlaywright()
    orig = fake.launch_persistent_context

    async def launch(**kw):
        ctx = await orig(**kw)
        ctx.page.closed = True
        return ctx

    fake.launch_persistent_context = launch
    with pytest.raises(kitchenauth.LoginFailedError, match="closed"):
        await login_interactive(cfg, playwright_factory=fake.factory(), poll_s=0.001, timeout_s=5)


def test_cookies_only_mc_domain(cfg):
    cfg.kitchen_dir.mkdir(parents=True)
    (cfg.kitchen_dir / "storage_state.json").write_text(json.dumps({"cookies": [
        cookie("wordpress_logged_in_a", ".monsieur-cuisine.com", "v1"),
        cookie("lidl", "accounts.lidl.com", "v2"),
        cookie("plain", "www.monsieur-cuisine.com", "v3")]}))
    assert Session(cfg).cookies() == {"wordpress_logged_in_a": "v1", "plain": "v3"}


def test_cookies_raises_when_not_logged_in(cfg):
    with pytest.raises(KitchenError) as e:
        Session(cfg).cookies()
    assert e.value.status == 403 and e.value.login_needed
    assert e.value.message == "Not logged in to Monsieur Cuisine; log in first."


def test_status_and_errors_never_contain_cookie_values(cfg):
    cfg.kitchen_dir.mkdir(parents=True)
    (cfg.kitchen_dir / "storage_state.json").write_text(json.dumps({"cookies": [cookie("wordpress_logged_in_a")]}))
    s = Session(cfg)
    s.mark("expired")
    assert SECRET not in json.dumps(s.status())
    assert SECRET not in (cfg.kitchen_dir / "session.json").read_text()
    s2 = Session(cfg)
    (cfg.kitchen_dir / "storage_state.json").unlink()
    with pytest.raises(KitchenError) as e:
        s2.cookies()
    assert SECRET not in str(e.value)


def test_scrub_har_removes_secrets(tmp_path):
    hdr = lambda n: {"name": n, "value": SECRET}  # noqa: E731
    har = {"log": {"entries": [
        {"request": {"url": f"https://accounts.lidl.com/Account/Login?ReturnUrl=x&code={SECRET}", "method": "POST",
                     "headers": [hdr("Cookie"), hdr("Authorization"), hdr("X-CSRF-Token"), hdr("X-XSRF-TOKEN"),
                                 {"name": "Accept", "value": "x"}],
                     "queryString": [{"name": "code", "value": SECRET}],
                     "cookies": [hdr("a")], "postData": {"text": f"password={SECRET}"}},
         "response": {"status": 302, "headers": [hdr("Set-Cookie"),
                                                 {"name": "LOCATION", "value": f"https://www.monsieur-cuisine.com/pl/?code={SECRET}"}],
                      "cookies": [hdr("b")], "content": {"text": f"<html>{SECRET}</html>"}}},
        {"request": {"url": "https://other.example.com/x?t=" + SECRET, "method": "GET", "headers": [],
                     "queryString": [{"name": "t", "value": SECRET}], "cookies": []},
         "response": {"status": 200, "headers": [], "cookies": [], "content": {"text": SECRET}}},
        {"request": {"url": f"https://www.monsieur-cuisine.com/proxy-api/x?session_id={SECRET}&page=2", "method": "POST",
                     "headers": [], "queryString": [{"name": "session_id", "value": SECRET}, {"name": "page", "value": "2"}],
                     "cookies": [],
                     "postData": {"text": json.dumps({"title": "keep", "user": {"email": SECRET, "n": 3}, "tags": [{"accessToken": SECRET}]})}},
         "response": {"status": 200, "headers": [], "cookies": [],
                      "content": {"text": json.dumps({"recipes": [{"id": 1, "phoneNumber": SECRET}], "ok": True})}}},
        {"request": {"url": "https://api.tecpal.com/v1/y", "method": "GET", "headers": [], "cookies": []},
         "response": {"status": 200, "headers": [], "cookies": [], "content": {"text": f"<html>{SECRET}</html>"}}}]}}
    src, dst = tmp_path / "raw.har", tmp_path / "out.har"
    src.write_text(json.dumps(har))
    scrub_har(src, dst)
    text = dst.read_text()
    assert SECRET not in text
    out = json.loads(text)["log"]["entries"]
    assert [h["name"] for h in out[0]["request"]["headers"]] == ["Accept"]
    assert out[0]["request"]["url"] == "https://accounts.lidl.com/Account/Login"
    assert out[0]["request"]["queryString"] == [] and "postData" not in out[0]["request"]
    assert "text" not in out[0]["response"]["content"]
    assert out[0]["response"]["headers"] == [{"name": "LOCATION", "value": "https://www.monsieur-cuisine.com/pl/"}]
    assert out[0]["request"]["cookies"] == [] and out[0]["response"]["cookies"] == []
    assert out[1]["request"]["url"] == "https://other.example.com/x" and "text" not in out[1]["response"]["content"]
    post = json.loads(out[2]["request"]["postData"]["text"])
    assert post == {"title": "keep", "user": {"email": "<redacted>", "n": 3}, "tags": [{"accessToken": "<redacted>"}]}
    assert json.loads(out[2]["response"]["content"]["text"]) == {"recipes": [{"id": 1, "phoneNumber": "<redacted>"}], "ok": True}
    assert "page=2" in out[2]["request"]["url"] and "session_id=%3Credacted%3E" in out[2]["request"]["url"]
    assert "text" not in out[3]["response"]["content"]
    assert mode(dst) == 0o600


async def test_discover_records_har_scrubs_and_deletes_raw(cfg):
    fake = FakePlaywright(close_on_goto=True, requests=[FakeRequest("https://www.monsieur-cuisine.com/a")])
    out = await discover(cfg, playwright_factory=fake.factory())
    assert out == cfg.kitchen_dir / "discovery.har" and out.exists() and mode(out) == 0o600
    assert not (cfg.kitchen_dir / "discovery-raw.har").exists()
    kw = fake.launches[0]
    assert "record_har_path" not in kw and kw["headless"] is False


class _Exe(Exception):
    pass


async def test_login_no_browser_found_writes_log(cfg):
    fake = FakePlaywright()
    fake.launch_error = lambda kw: RuntimeError("Executable doesn't exist at /x")
    with pytest.raises(kitchenauth.LoginFailedError, match="No browser found: install Google Chrome, or run"):
        await login_interactive(cfg, playwright_factory=fake.factory(), poll_s=0.001, timeout_s=1)
    assert [kw.get("channel") for kw in fake.launches] == ["chrome", None]
    assert "No browser found" in (cfg.kitchen_dir / "last-login.log").read_text()


async def test_other_launch_error_does_not_fall_back(cfg):
    fake = FakePlaywright()
    fake.launch_error = lambda kw: TimeoutError("profile locked")
    with pytest.raises(kitchenauth.LoginFailedError, match="TimeoutError"):
        await login_interactive(cfg, playwright_factory=fake.factory(), poll_s=0.001, timeout_s=1)
    assert len(fake.launches) == 1


async def test_falls_back_to_newest_cached_chromium(cfg):
    from pathlib import Path
    for rev in ("1247", "1250", "999"):
        exe = Path.home() / ".cache" / "ms-playwright" / f"chromium-{rev}" / "chrome-linux64" / "chrome"
        exe.parent.mkdir(parents=True)
        exe.write_text("")
    fake = FakePlaywright(after_goto=[cookie("wordpress_logged_in_abc")])
    fake.launch_error = lambda kw: (RuntimeError("Executable doesn't exist") if "executable_path" not in kw else None)

    orig = fake.launch_persistent_context

    async def launch(**kw):
        err = fake.launch_error(kw)
        fake.launch_error = None
        if err is None:
            return await orig(**kw)
        fake.launches.append(kw)
        fake.launch_error = lambda k: (RuntimeError("Executable doesn't exist") if "executable_path" not in k else None)
        raise err

    fake.launch_persistent_context = launch
    await login_interactive(cfg, playwright_factory=fake.factory(), poll_s=0.001, timeout_s=5)
    assert fake.launches[-1]["executable_path"].endswith("chromium-1250/chrome-linux64/chrome")
    assert "channel" not in fake.launches[-1]


async def test_failed_login_deletes_old_session(cfg):
    cfg.kitchen_dir.mkdir(parents=True)
    (cfg.kitchen_dir / "storage_state.json").write_text("{}")
    fake = FakePlaywright()
    with pytest.raises(kitchenauth.LoginFailedError):
        await login_interactive(cfg, playwright_factory=fake.factory(), poll_s=0.001, timeout_s=0.01)
    assert Session(cfg).status()["state"] == "never"


async def test_discover_launch_failure_leaves_nothing(cfg):
    fake = FakePlaywright()
    fake.launch_error = lambda kw: RuntimeError("Executable doesn't exist")
    with pytest.raises(kitchenauth.LoginFailedError, match="No browser found"):
        await discover(cfg, playwright_factory=fake.factory())
    assert not (cfg.kitchen_dir / "discovery-raw.har").exists()


async def test_discover_scrub_failure_deletes_raw(cfg, monkeypatch):
    fake = FakePlaywright(close_on_goto=True, requests=[FakeRequest("https://www.monsieur-cuisine.com/a")])

    def boom(src, dst):
        raise ValueError(SECRET)

    monkeypatch.setattr(kitchenauth, "scrub_har", boom)
    with pytest.raises(kitchenauth.LoginFailedError, match="could not be cleaned") as e:
        await discover(cfg, playwright_factory=fake.factory())
    assert SECRET not in str(e.value)
    assert not (cfg.kitchen_dir / "discovery-raw.har").exists()
    assert not (cfg.kitchen_dir / "discovery.har").exists()


async def test_discover_goto_failure_and_missing_raw(cfg):
    fake = FakePlaywright()
    orig = fake.launch_persistent_context

    async def launch(**kw):
        ctx = await orig(**kw)

        async def goto(url, **k):
            raise TimeoutError("nav")
        ctx.page.goto = goto
        ctx.close = lambda: asyncio.sleep(0)
        return ctx

    fake.launch_persistent_context = launch
    with pytest.raises(kitchenauth.LoginFailedError, match="TimeoutError"):
        await discover(cfg, playwright_factory=fake.factory())
    assert not (cfg.kitchen_dir / "discovery-raw.har").exists()


async def test_discover_empty_recording_is_friendly(cfg):
    fake = FakePlaywright(close_on_goto=True)
    with pytest.raises(kitchenauth.LoginFailedError, match="no recording"):
        await discover(cfg, playwright_factory=fake.factory())
    assert not (cfg.kitchen_dir / "discovery-raw.har").exists()


async def test_discover_records_when_user_closes_window(cfg):
    json_resp = FakeResponse(200, {"content-type": "application/json"}, json.dumps({"email": SECRET, "n": 1}))
    fake = FakePlaywright(requests=[
        FakeRequest("https://www.monsieur-cuisine.com/api/me?x=1", headers={"cookie": f"s={SECRET}"}, response=json_resp),
        FakeRequest("https://accounts.lidl.com/login?code=" + SECRET, response=FakeResponse(302, {"location": "/x?code=" + SECRET})),
    ])
    orig = fake.launch_persistent_context

    async def launch(**kw):
        ctx = await orig(**kw)
        goto = ctx.page.goto

        async def goto2(url, **k):
            await goto(url, **k)
            asyncio.get_running_loop().call_later(0.01, lambda: ctx.emit("close", ctx))  # window closed, no tool close

        ctx.page.goto = goto2
        return ctx

    fake.launch_persistent_context = launch
    out = await discover(cfg, playwright_factory=fake.factory())
    har = json.loads(out.read_text())
    assert len(har["log"]["entries"]) == 2 and har["log"]["version"] == "1.2"
    assert SECRET not in out.read_text()
    assert not (cfg.kitchen_dir / "discovery-raw.har").exists()


async def test_discover_finishes_on_enter(cfg):
    fake = FakePlaywright(requests=[FakeRequest("https://www.monsieur-cuisine.com/a", response=FakeResponse())])
    done = asyncio.get_running_loop().create_future()
    asyncio.get_running_loop().call_later(0.01, done.set_result, None)
    out = await discover(cfg, playwright_factory=fake.factory(), done=done)
    assert fake.context.closed and out.exists()
    assert len(json.loads(out.read_text())["log"]["entries"]) == 1


def test_domain_check_is_exact():
    assert kitchenauth._in_mc("monsieur-cuisine.com") and kitchenauth._in_mc(".monsieur-cuisine.com")
    assert not kitchenauth._in_mc("evilmonsieur-cuisine.com")


def test_recorder_strips_queries():
    rec = kitchenauth._Recorder()

    class R:
        url = f"https://accounts.lidl.com/x?code={SECRET}"
        status = 500

        class request:
            method = "POST"

    rec._on_response(R)
    assert SECRET not in "".join(rec.responses)


def _har_entry(url, **req):
    return {"log": {"entries": [{"request": {"url": url, "method": "GET", "headers": [], "cookies": [], **req},
                                 "response": {"status": 200, "headers": [], "cookies": [], "content": {}}}]}}


def _scrub(tmp_path, har):
    src, dst = tmp_path / "r.har", tmp_path / "o.har"
    src.write_text(json.dumps(har))
    scrub_har(src, dst)
    return json.loads(dst.read_text())["log"]["entries"]


def test_scrub_redacts_sensitive_keys_of_any_type(tmp_path):
    body = {"address": {"street": SECRET}, "phone": 491234, "emails": [SECRET, "b@x"],
            "session": {"id": SECRET}, "nullable_token": None, "name": "keep"}
    har = _har_entry("https://www.monsieur-cuisine.com/x")
    har["log"]["entries"][0]["response"]["content"] = {"text": json.dumps(body)}
    out = _scrub(tmp_path, har)
    assert json.loads(out[0]["response"]["content"]["text"]) == {
        "address": "<redacted>", "phone": "<redacted>", "emails": "<redacted>", "session": "<redacted>",
        "nullable_token": None, "name": "keep"}


def test_scrub_strips_referer_on_every_host(tmp_path):
    har = _har_entry("https://www.monsieur-cuisine.com/x",
                     headers=[{"name": "Referer", "value": f"https://accounts.lidl.com/a?code={SECRET}"}])
    har["log"]["entries"].append({"request": {"url": "https://other.example.com/", "method": "GET", "cookies": [],
                                              "headers": [{"name": "referer", "value": f"https://a.example.com/?t={SECRET}"}]},
                                  "response": {"status": 200, "headers": [], "cookies": [], "content": {}}})
    out = _scrub(tmp_path, har)
    assert out[0]["request"]["headers"] == [{"name": "Referer", "value": "https://accounts.lidl.com/a"}]
    assert out[1]["request"]["headers"] == [{"name": "referer", "value": "https://a.example.com/"}]


def test_scrub_redacts_oauth_query_params_on_trusted_hosts(tmp_path):
    url = f"https://www.monsieur-cuisine.com/cb?code={SECRET}&state={SECRET}&nonce={SECRET}&id_token={SECRET}&access_token={SECRET}&page=2"
    qs = [{"name": n, "value": SECRET} for n in ("code", "state", "nonce", "id_token", "access_token")]
    out = _scrub(tmp_path, _har_entry(url, queryString=qs + [{"name": "page", "value": "2"}]))
    assert SECRET not in json.dumps(out)
    assert "page=2" in out[0]["request"]["url"]


def test_scrub_drops_custom_secret_headers(tmp_path):
    names = ["X-Auth-Token", "X-Api-Key", "apikey", "X-Session-Id", "Proxy-Authorization", "Accept"]
    out = _scrub(tmp_path, _har_entry("https://www.monsieur-cuisine.com/x",
                                      headers=[{"name": n, "value": SECRET} for n in names]))
    assert out[0]["request"]["headers"] == [{"name": "Accept", "value": SECRET}]  # kept: only the name is judged


async def test_discover_removes_stale_raw_file(cfg):
    cfg.kitchen_dir.mkdir(parents=True)
    (cfg.kitchen_dir / "discovery-raw.har").write_text('{"log": {"entries": [{"stale": 1}]}}')
    fake = FakePlaywright(close_on_goto=True)
    with pytest.raises(kitchenauth.LoginFailedError, match="no recording"):
        await discover(cfg, playwright_factory=fake.factory())


async def test_discover_keeps_entry_when_response_fails_and_sorts(cfg):
    class Boom(FakeRequest):
        async def response(self):
            raise RuntimeError("browser gone")

    late = FakeRequest("https://www.monsieur-cuisine.com/late")
    late.timing = {"startTime": 1_700_000_100_000, "responseEnd": 1}
    early = Boom("https://www.monsieur-cuisine.com/early")
    fake = FakePlaywright(close_on_goto=True, requests=[late, early])
    out = await discover(cfg, playwright_factory=fake.factory())
    entries = json.loads(out.read_text())["log"]["entries"]
    assert [e["request"]["url"].rsplit("/", 1)[1] for e in entries] == ["early", "late"]
    assert entries[0]["response"]["status"] == 0


async def test_discover_does_not_cancel_callers_done(cfg):
    fake = FakePlaywright(close_on_goto=True, requests=[FakeRequest("https://www.monsieur-cuisine.com/a")])
    done = asyncio.get_running_loop().create_future()
    await discover(cfg, playwright_factory=fake.factory(), done=done)
    assert not done.cancelled() and not done.done()


async def test_cli_enter_helper_ignores_eof_and_resolves_on_line(monkeypatch):
    import io
    from nova.cli import _discover_until_enter

    seen = {}

    async def fake_discover(cfg, done):
        await asyncio.sleep(0.1)
        seen["done"] = done.done()

    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    await _discover_until_enter(None, fake_discover)
    assert seen["done"] is False
    monkeypatch.setattr("sys.stdin", io.StringIO("\n"))
    await _discover_until_enter(None, fake_discover)
    assert seen["done"] is True
