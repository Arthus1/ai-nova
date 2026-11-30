"""Tests can never write to the owner's home (a test once rewrote a live config file there, 2026-11-24)."""
from pathlib import Path

from conftest import REAL_HOME
from nova.config import Config


def test_the_owners_home_is_out_of_reach():
    assert REAL_HOME and not str(Path.home()).startswith(REAL_HOME)
    repo = str(Path(__file__).resolve().parents[1]) + "/"  # NOVA's own checkout (ui/dist) is fine
    for value in vars(Config()).values():  # every default path NOVA would read or write
        assert not str(value).startswith(REAL_HOME + "/") or str(value).startswith(repo), value
