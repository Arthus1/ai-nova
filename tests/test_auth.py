import json
import stat

import pytest

from nova import auth
from nova.config import Config


@pytest.fixture
def cfg(tmp_path):
    return Config(data_dir=tmp_path / "data")


def test_password_is_stored_as_a_private_scrypt_hash(cfg):
    assert not auth.has_password(cfg)
    auth.set_password(cfg, "correct horse battery")
    path = cfg.data_dir / "auth.json"
    data = json.loads(path.read_text())
    assert "correct horse" not in path.read_text() and data["kdf"] == "scrypt"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert auth.has_password(cfg)
    assert auth.check_password(cfg, "correct horse battery")
    assert not auth.check_password(cfg, "correct horse battery ")
    assert not auth.check_password(cfg, "")


def test_a_short_password_is_refused(cfg):
    with pytest.raises(ValueError, match="at least 10"):
        auth.set_password(cfg, "short")
    assert not auth.check_password(cfg, "anything at all")  # no password set: nothing passes


def test_sessions(cfg):
    sessions = auth.Sessions(cfg, now=lambda: 1000.0)
    token = sessions.create("phone", "192.0.2.20")
    assert len(token) >= 40 and sessions.valid(token)
    assert token not in (cfg.data_dir / "auth.db").read_bytes().decode("latin-1")  # only a hash is kept
    assert not sessions.valid("nope") and not sessions.valid("")
    sessions.end(token)
    assert not sessions.valid(token)


def test_sessions_expire_and_end_together(cfg):
    clock = [1000.0]
    sessions = auth.Sessions(cfg, days=30, now=lambda: clock[0])
    a, b = sessions.create("a", "1"), sessions.create("b", "2")
    clock[0] += 29 * 86400
    assert sessions.valid(a)
    clock[0] += 2 * 86400
    assert not sessions.valid(a)
    assert sessions.valid(b) is False  # same age
    c = sessions.create("c", "3")
    sessions.end_all()
    assert not sessions.valid(c)


def test_the_limiter_locks_an_address_after_five_failures():
    clock = [0.0]
    limiter = auth.Limiter(now=lambda: clock[0])
    for _ in range(5):
        assert limiter.allowed("1.2.3.4")
        limiter.failed("1.2.3.4")
    assert not limiter.allowed("1.2.3.4")
    assert limiter.allowed("5.6.7.8")  # another address is not affected
    clock[0] += 15 * 60 + 1
    assert limiter.allowed("1.2.3.4")
    limiter.failed("1.2.3.4")
    limiter.succeeded("1.2.3.4")
    assert limiter.allowed("1.2.3.4") and limiter.fails("1.2.3.4") == 0


def test_changing_the_password_ends_every_session(cfg):
    auth.set_password(cfg, "first password!")
    sessions = auth.Sessions(cfg)
    token = sessions.create("a", "1")
    auth.set_password(cfg, "second password!")
    assert not auth.Sessions(cfg).valid(token)
