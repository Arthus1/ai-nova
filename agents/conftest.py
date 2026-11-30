"""The agent scripts' tests never read the owner's NOVA config, env file or data folder."""
import pytest


@pytest.fixture(autouse=True)
def _isolated_nova(tmp_path, monkeypatch):
    monkeypatch.setenv("NOVA_CONFIG", str(tmp_path / "no-nova.toml"))
    monkeypatch.setenv("NOVA_DATA_DIR", str(tmp_path / "nova-data"))
    monkeypatch.setenv("NOVA_ENV_FILE", str(tmp_path / "no-env-file"))
    for name in ("NOVA_URL", "NOVA_TOKEN", "NOVA_RUN_ID", "MEMORY_DB", "KB_DIR", "BRAIN_GATE_MODE",
                 "JEV_TURN", "JEV_GATE", "JEV_MEMORY", "JEV_REVIEW", "NOVA_SKILL_GATE"):
        monkeypatch.delenv(name, raising=False)
