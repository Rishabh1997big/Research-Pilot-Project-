import os
import tempfile

# Tests must not send traces to LangSmith. Set before app.config loads .env (load_dotenv never overrides
# variables that are already set).
os.environ["LANGSMITH_TRACING"] = "false"

# The chatbot's optional extras are switched on in the real .env; tests always start from the classic setup and
# switch an extra on themselves, with temporary folders (see tests/chatbot/conftest.py).
for _name, _value in {
    "LANGCHAIN_TRACING_V2": "false", "CHECKPOINTING": "off", "MEMORY_SUMMARY": "false", "MEMORY_FACTS": "false",
    "GRAPH_ROUTER": "false", "TOOL_APPROVAL": "", "GUARDRAIL": "off", "CHATBOT_WARMUP": "false",
}.items():
    os.environ[_name] = _value

# Importing app.api.main mounts the chatbot, which creates its data folders: keep them out of the repository in tests.
os.environ.setdefault("CHATBOT_DATA_DIR", tempfile.mkdtemp(prefix="researchpilot-chatbot-tests-"))
# Analyses (D7) are saved under ANALYSIS_DIR: a temporary folder in tests, never data/analysis/.
os.environ.setdefault("ANALYSIS_DIR", tempfile.mkdtemp(prefix="researchpilot-analysis-tests-"))


import pytest  # noqa: E402 (after the environment set-up above)


@pytest.fixture(autouse=True)
def _fresh_provider_health():
    """Every test starts with no remembered AI failures (app.llm.health is shared by the whole process)."""
    from app.llm.health import HEALTH
    from app.llm.pacing import PACER

    HEALTH.reset()
    PACER.reset()
    real_limits = PACER._limits
    PACER._limits = lambda key: (0, 0)  # no pacing (and no waiting) unless a test sets its own limits
    yield
    PACER._limits = real_limits
    HEALTH.reset()
    PACER.reset()
