"""Task T14: chatbot settings are validated at start-up and the effective switches are logged."""

from __future__ import annotations

import logging
from dataclasses import replace

import pytest
from fastapi import FastAPI

from app.chatbot.config import load_settings
from app.chatbot.main import mount_chatbot


def test_defaults() -> None:
    s = load_settings()
    assert (s.report_chunk_strategy, s.report_chunk_size, s.report_chunk_overlap) == ("recursive", 800, 100)
    assert s.report_claim_check == "off" and s.warmup is False  # tests switch warm-up off (tests/conftest.py)


def test_environment_overrides(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, value in {"REPORT_CHUNK_SIZE": "500", "REPORT_CHUNK_OVERLAP": "50", "REPORT_CLAIM_CHECK": "strip",
                        "REPORT_CHUNK_STRATEGY": " Paragraph ", "CHATBOT_WARMUP": "true"}.items():
        monkeypatch.setenv(name, value)
    s = load_settings()
    assert (s.report_chunk_size, s.report_chunk_overlap, s.report_claim_check) == (500, 50, "strip")
    assert s.report_chunk_strategy == "paragraph" and s.warmup is True


@pytest.mark.parametrize(
    ("env", "message"),
    [
        ({"REPORT_CHUNK_SIZE": "0"}, "REPORT_CHUNK_SIZE must be greater than 0"),
        ({"REPORT_CHUNK_SIZE": "-10"}, "REPORT_CHUNK_SIZE must be greater than 0"),
        ({"REPORT_CHUNK_OVERLAP": "-1"}, "REPORT_CHUNK_OVERLAP must be 0 or more"),
        ({"REPORT_CHUNK_SIZE": "100", "REPORT_CHUNK_OVERLAP": "100"}, "must be smaller than REPORT_CHUNK_SIZE"),
        ({"REPORT_CHUNK_SIZE": "100", "REPORT_CHUNK_OVERLAP": "300"}, "must be smaller than REPORT_CHUNK_SIZE"),
        ({"REPORT_CHUNK_STRATEGY": "  "}, "REPORT_CHUNK_STRATEGY must not be empty"),
    ],
)
def test_bad_chunk_settings_fail_with_the_variable_name(
    monkeypatch: pytest.MonkeyPatch, env: dict[str, str], message: str
) -> None:
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    with pytest.raises(ValueError, match=message):
        load_settings()


def test_an_invalid_claim_check_falls_back_to_off_with_a_warning(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv("REPORT_CLAIM_CHECK", "always")
    with caplog.at_level(logging.WARNING):
        assert load_settings().report_claim_check == "off"
    assert "REPORT_CLAIM_CHECK" in caplog.text


def test_mounting_logs_the_effective_switches(caplog: pytest.LogCaptureFixture, tmp_path) -> None:  # noqa: ANN001
    settings = replace(
        load_settings(), data_dir=tmp_path, graph_router=True, guardrail="warn", report_claim_check="warn"
    )
    with caplog.at_level(logging.INFO, logger="app.chatbot.main"):
        mount_chatbot(FastAPI(), settings, share_components=False)
    line = next(r.getMessage() for r in caplog.records if r.getMessage().startswith("Chatbot settings:"))
    assert "router=True" in line and "guardrail=warn" in line and "claim_check=warn" in line and "rerank=True" in line
    assert "GRAPH_ROUTER is off" not in caplog.text


def test_a_warning_when_the_router_is_off(caplog: pytest.LogCaptureFixture, tmp_path) -> None:  # noqa: ANN001
    settings = replace(load_settings(), data_dir=tmp_path, graph_router=False)
    with caplog.at_level(logging.WARNING, logger="app.chatbot.main"):
        mount_chatbot(FastAPI(), settings, share_components=False)
    assert "GRAPH_ROUTER is off" in caplog.text
