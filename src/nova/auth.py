"""The LAN login: one owner's password (scrypt hash), sessions (only their hash stored) and a lockout.

Only the LAN listener asks for this; 127.0.0.1 keeps working without a login (see api.Guard).
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import sqlite3
import time
from collections.abc import Callable
from datetime import datetime

from .config import Config

MIN_PASSWORD = 10
SCRYPT = {"n": 2 ** 15, "r": 8, "p": 1}
MAX_FAILS = 5
LOCK_S = 15 * 60
COOKIE = "nova_session"


def _auth_file(cfg: Config):
    return cfg.data_dir / "auth.json"


def _derive(password: str, salt: bytes, n: int, r: int, p: int) -> bytes:
    return hashlib.scrypt(password.encode("utf-8"), salt=salt, n=n, r=r, p=p, maxmem=128 * 1024 * 1024, dklen=32)


def set_password(cfg: Config, password: str) -> None:
    """Store the owner's password as an scrypt hash (file mode 0600) and end every session."""
    if len(password) < MIN_PASSWORD:
        raise ValueError(f"Use at least {MIN_PASSWORD} characters.")
    salt = secrets.token_bytes(16)
    data = {"kdf": "scrypt", **SCRYPT, "salt": salt.hex(), "hash": _derive(password, salt, **SCRYPT).hex(),
            "set_at": datetime.now().isoformat(timespec="seconds")}
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    path = _auth_file(cfg)
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        json.dump(data, fh)
    os.chmod(tmp, 0o600)
    tmp.replace(path)
    Sessions(cfg).end_all()


def has_password(cfg: Config) -> bool:
    try:
        return bool(json.loads(_auth_file(cfg).read_text()).get("hash"))
    except (OSError, ValueError):
        return False


def check_password(cfg: Config, password: str) -> bool:
    try:
        data = json.loads(_auth_file(cfg).read_text())
        expected = bytes.fromhex(data["hash"])
        given = _derive(password, bytes.fromhex(data["salt"]), int(data["n"]), int(data["r"]), int(data["p"]))
    except (OSError, ValueError, KeyError):
        return False
    return hmac.compare_digest(expected, given)


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class Sessions:
    def __init__(self, cfg: Config, days: int = 30, now: Callable[[], float] = time.time):
        self.days, self.now = days, now
        cfg.data_dir.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(cfg.data_dir / "auth.db", check_same_thread=False)
        self.db.execute("CREATE TABLE IF NOT EXISTS sessions(hash TEXT PRIMARY KEY, created REAL NOT NULL, "
                        "seen REAL NOT NULL, device TEXT, address TEXT)")
        self.db.commit()

    def create(self, device: str, address: str) -> str:
        token = secrets.token_urlsafe(32)
        at = self.now()
        self.db.execute("INSERT INTO sessions VALUES (?,?,?,?,?)", (_hash(token), at, at, device[:200], address))
        self.db.commit()
        return token

    def valid(self, token: str | None) -> bool:
        if not token:
            return False
        row = self.db.execute("SELECT created FROM sessions WHERE hash = ?", (_hash(token),)).fetchone()
        if row is None:
            return False
        if self.now() - row[0] > self.days * 86400:
            self.end(token)
            return False
        self.db.execute("UPDATE sessions SET seen = ? WHERE hash = ?", (self.now(), _hash(token)))
        self.db.commit()
        return True

    def end(self, token: str) -> None:
        self.db.execute("DELETE FROM sessions WHERE hash = ?", (_hash(token),))
        self.db.commit()

    def end_all(self) -> None:
        self.db.execute("DELETE FROM sessions")
        self.db.commit()


class Limiter:
    """MAX_FAILS wrong passwords from one address lock it out for LOCK_S."""

    def __init__(self, now: Callable[[], float] = time.monotonic):
        self.now = now
        self._fails: dict[str, list[float]] = {}

    def _recent(self, address: str) -> list[float]:
        cutoff = self.now() - LOCK_S
        recent = [t for t in self._fails.get(address, []) if t > cutoff]
        self._fails[address] = recent
        return recent

    def fails(self, address: str) -> int:
        return len(self._recent(address))

    def allowed(self, address: str) -> bool:
        return self.fails(address) < MAX_FAILS

    def failed(self, address: str) -> None:
        self._recent(address).append(self.now())

    def succeeded(self, address: str) -> None:
        self._fails.pop(address, None)
