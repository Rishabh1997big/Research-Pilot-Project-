"""GET /health/ai: which AI services are set up and which models are being skipped right now (no keys shown)."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.api import main
from app.config import Settings
from app.llm.health import HEALTH


def settings_with(**values) -> Settings:
    base = {"llm_provider": "groq", "groq_api_key": "", "groq_model": "", "gemini_api_key": "", "gemini_model": ""}
    return Settings(_env_file=None, **{**base, **values})


BOTH = {"groq_api_key": "secret-groq-key", "groq_model": "g-model", "gemini_api_key": "secret-gemini-key",
        "gemini_model": "m-model"}  # fmt: skip


@pytest.fixture
def client() -> TestClient:
    return TestClient(main.app)


def test_both_services_working(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(main, "settings", settings_with(**BOTH))
    body = client.get("/health/ai").json()
    assert body["primary"] == "groq" and body["spare_configured"] is True and body["skipped_models"] == {}
    assert [(p["provider"], p["status"], p["primary"]) for p in body["providers"]] == [
        ("groq", "ok", True),
        ("gemini", "ok", False),
    ]
    assert body["providers"][0]["model"] == "groq/g-model"


def test_a_skipped_model_is_shown_with_its_wait(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(main, "settings", settings_with(**BOTH))
    HEALTH.record_failure("groq/g-model", TimeoutError())
    HEALTH.record_failure("groq/g-model", TimeoutError())
    body = client.get("/health/ai").json()
    groq = body["providers"][0]
    assert groq["status"] == "skipped" and 0 < groq["retry_in_s"] <= 120
    assert "groq/g-model" in body["skipped_models"]
    assert body["providers"][1]["status"] == "ok"


def test_a_missing_service_and_no_keys_in_the_answer(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(main, "settings", settings_with(groq_api_key="secret-groq-key", groq_model="g-model"))
    response = client.get("/health/ai")
    body = response.json()
    assert body["spare_configured"] is False
    assert body["providers"][1] == {"provider": "gemini", "configured": False, "status": "not_configured"}
    assert "secret" not in response.text


def test_the_old_health_route_is_unchanged(client: TestClient) -> None:
    body = client.get("/health").json()
    assert set(body) == {"status", "llm_provider"} and body["status"] == "ok"
