from __future__ import annotations

import os

# .env switches LangSmith tracing on for the real app. Tests must never send runs to your real account (it uses up
# the monthly allowance and fills the project with test data). This runs before anything else is imported. Tests that
# check tracing pass their own fake client, which works regardless of this setting.
os.environ["LANGSMITH_TRACING"] = "false"
os.environ["LANGCHAIN_TRACING_V2"] = "false"

# The same goes for the optional LangGraph extras: a developer may switch them on in `.env` for the real app, and tests
# that build the app's components would then open (and create) files such as data/memory.sqlite in the real data
# folder, or change how the engine behaves. Tests always start from the classic setup and switch an extra on
# themselves, with temporary folders, when they test it.
os.environ["CHECKPOINTING"] = "off"
os.environ["MEMORY_SUMMARY"] = "false"
os.environ["MEMORY_FACTS"] = "false"
os.environ["GRAPH_ROUTER"] = "false"
os.environ["TOOL_APPROVAL"] = ""
os.environ["GUARDRAIL"] = "off"

from collections.abc import Iterator  # noqa: E402
from dataclasses import replace
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.chatbot.config import PROJECT_ROOT, Settings, load_settings
from app.chatbot.main import create_app
from app.chatbot.vectordb.store import get_vector_store

SAMPLE_DOCS = PROJECT_ROOT / "data" / "chatbot" / "documents"


@pytest.fixture()
def settings(tmp_path: Path) -> Settings:
    """Settings pointing every folder at a fresh temp dir."""
    return replace(
        load_settings(),
        data_dir=tmp_path,
        sessions_dir=tmp_path / "sessions",
        documents_dir=tmp_path / "documents",
        vector_dir=tmp_path / "vectorstore",
    )


@pytest.fixture()
def client(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    # build_components() opens the default vector store; point it at the temp folder so tests never touch real data
    monkeypatch.setattr("app.chatbot.deps.get_vector_store", lambda: get_vector_store(settings.vector_dir))
    with TestClient(create_app(settings)) as test_client:
        yield test_client
