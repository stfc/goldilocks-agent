"""Provider keys: where each provider's key is read from and saved, never
sent anywhere. File and environment reads only, in a temporary config."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from goldilocks_agent import config
from goldilocks_agent.server import app


@pytest.fixture(autouse=True)
def isolated_config(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(config, "CONFIG_PATH", tmp_path / "config.toml")
    for env_var in config._PROVIDER_ENV_VARS.values():
        monkeypatch.delenv(env_var, raising=False)


def test_opencode_go_key_comes_from_its_own_environment_variable(monkeypatch) -> None:
    monkeypatch.setenv("OPENCODE_GO_API_KEY", "k-env")
    monkeypatch.setenv("OPENAI_API_KEY", "k-openai")

    assert config.get_api_key("opencode_go") == "k-env"
    assert config.get_api_key("openai") == "k-openai"


def test_a_saved_opencode_go_key_is_private_and_the_environment_wins(
    monkeypatch,
) -> None:
    config.write_credential("opencode_go", "k-saved")

    assert config.get_api_key("opencode_go") == "k-saved"
    assert config.CONFIG_PATH.stat().st_mode & 0o777 == 0o600
    monkeypatch.setenv("OPENCODE_GO_API_KEY", "k-env")
    assert config.get_api_key("opencode_go") == "k-env"


def test_configured_providers_reports_opencode_go_by_presence_only() -> None:
    assert config.configured_providers()["opencode_go"] is False

    config.write_credential("opencode_go", "k-saved")

    status = config.configured_providers()
    assert status["opencode_go"] is True
    assert status["anthropic"] is False
    assert "k-saved" not in str(status)


def test_the_credentials_routes_take_an_opencode_go_key() -> None:
    client = TestClient(app)

    saved = client.post(
        "/api/credentials", json={"provider": "opencode_go", "api_key": "k-route"}
    )

    assert saved.status_code == 200
    assert client.get("/api/credentials").json()["opencode_go"] is True
    assert config.get_api_key("opencode_go") == "k-route"
