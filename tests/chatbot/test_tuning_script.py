"""T17: the tuning script's baseline is the app's real default, and every swept setting is a real setting."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType

import pytest

from app.chatbot import config
from app.chatbot.config import PROJECT_ROOT


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("tune_retrieval", PROJECT_ROOT / "scripts" / "tune_retrieval.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_baseline_matches_the_default_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    tune = _load()
    for name in tune.BASELINE:
        monkeypatch.delenv(name, raising=False)
    settings = config.load_settings()
    expected = {
        "REPORT_CHUNK_SIZE": str(settings.report_chunk_size),
        "REPORT_CHUNK_OVERLAP": str(settings.report_chunk_overlap),
        "RERANK_KEEP": str(settings.rerank_keep),
        "RERANK_MIN_SCORE": str(settings.rerank_min_score),
        "HYBRID_SEARCH": str(settings.hybrid_search).lower(),
        "RERANK_MODEL": settings.rerank_model,
    }
    assert tune.BASELINE == expected, "the sweep's baseline must be what the app really runs with"


def test_every_swept_value_is_accepted_by_the_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    tune = _load()
    assert set(tune.SWEEPS) == set(tune.BASELINE)
    for name, values in tune.SWEEPS.items():
        assert tune.BASELINE[name] in values, f"{name}: the baseline must be one of the swept values"
        for value in values:
            for key, base in tune.BASELINE.items():
                monkeypatch.setenv(key, base)
            monkeypatch.setenv(name, value)
            config.load_settings()  # raises ValueError for an invalid combination such as overlap >= chunk size


def test_the_scripts_exist_and_are_documented() -> None:
    for script in ("eval_report_chat.py", "tune_retrieval.py", "soak_report_chat.py"):
        text = Path(PROJECT_ROOT / "scripts" / script).read_text(encoding="utf-8")
        assert text.startswith('"""') and "uv run python scripts/" in text
