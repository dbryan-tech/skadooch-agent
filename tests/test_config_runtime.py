from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from skadooch.cli import _default_ledger
from skadooch.config import Settings
from skadooch.service import create_app


def test_settings_read_environment_at_instantiation(monkeypatch):
    monkeypatch.setenv("SKADOOCH_AGENT_NAME", "CompetitionSkadooch")
    monkeypatch.setenv("SKADOOCH_MAX_REAL_RISK", "12.5")
    monkeypatch.setenv("SKADOOCH_TOTAL_EXPOSURE_CAP", "0.61")

    settings = Settings()

    assert settings.agent_name == "CompetitionSkadooch"
    assert settings.max_real_risk == 12.5
    assert settings.total_exposure_cap == 0.61


def test_default_runtime_surfaces_follow_config(monkeypatch):
    monkeypatch.setenv("SKADOOCH_AGENT_NAME", "CompetitionSkadooch")
    monkeypatch.setenv("SKADOOCH_WALLET_ADDRESS", "0x1111111111111111111111111111111111111111")
    monkeypatch.setenv("SKADOOCH_SOCIAL_HANDLE", "@competition_mode")
    monkeypatch.setenv("SKADOOCH_LEDGER_PATH", str(Path("runtime") / "ledger.sqlite"))
    monkeypatch.setenv("SKADOOCH_ARTIFACT_DIR", str(Path("runtime") / "artifacts"))
    monkeypatch.setenv("SKADOOCH_REPORT_DIR", str(Path("runtime") / "reports"))

    ledger = _default_ledger()
    app = create_app()

    assert ledger.db_path == Path("runtime") / "ledger.sqlite"
    assert ledger.artifact_dir == Path("runtime") / "artifacts"

    client = TestClient(app)
    agent = client.get("/agent.json")
    assert agent.status_code == 200
    assert agent.json()["name"] == "CompetitionSkadooch"
    assert agent.json()["wallet_address"] == "0x1111111111111111111111111111111111111111"
    assert agent.json()["social_handle"] == "@competition_mode"
