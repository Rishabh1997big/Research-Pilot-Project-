"""App settings, read once from the environment and the project's .env file.

Use it anywhere with:  from app.config import settings
"""

from functools import lru_cache
from pathlib import Path
from typing import Literal

from dotenv import load_dotenv
from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT_DIR = Path(__file__).resolve().parent.parent

# Put .env values into os.environ too, so libraries that read env vars directly (LangSmith) see them.
load_dotenv(ROOT_DIR / ".env")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=ROOT_DIR / ".env", env_file_encoding="utf-8", extra="ignore")

    # API keys use Field(repr=False), so printing the settings (logs, test failures, tracebacks) never shows them.

    # LLM
    llm_provider: Literal["groq", "gemini"] = "groq"
    groq_api_key: str = Field("", repr=False)
    groq_model: str = ""
    gemini_api_key: str = Field("", repr=False)
    gemini_model: str = ""
    # gpt-oss models on Groq "think" before answering; those hidden tokens count against the free tier's 8,000 tokens
    # per minute. "low" cut a report's output from ~25,000 tokens and sections failing with 429s (Step 1 measurement).
    # "" = the model's default. Only applied to models that support it (openai/gpt-oss-*).
    groq_reasoning_effort: Literal["", "low", "medium", "high"] = "low"
    # The model for chat answers as "provider/model" (e.g. "groq/openai/gpt-oss-20b"); "" = LLM_PROVIDER's model.
    # The other provider stays the automatic spare. Lets reports and chat use separate free allowances.
    chat_llm: str = ""
    # LLM_SPARE=false: no automatic switch to the other provider when a call fails; the call fails instead. On by
    # default (the app keeps answering when one provider is down). The v1/v2 evaluation turns it off, so one model
    # answers every call of both versions and the run file can say which (PR #30 review).
    llm_spare: bool = True
    # Per-minute limits for pacing AI calls (app/llm/pacing.py; 0 = not paced). Groq's free tier: 8,000 tokens a minute
    # for openai/gpt-oss-120b (from its response headers), so 7,000 leaves room for estimates. Gemini sends no limits.
    groq_rpm: int = 30
    groq_tpm: int = 7000
    gemini_rpm: int = 0
    gemini_tpm: int = 0

    # Search
    search_provider: Literal["ddgs", "tavily"] = "ddgs"
    # Extra free sources searched next to the main provider ("" = none). Wikipedia gives reliable background pages.
    search_extra_sources: str = "wikipedia"
    tavily_api_key: str = Field("", repr=False)
    # Search results and pages are cached by the research agent (RA_CACHE_MODE, app/agents/research/config.py).
    # A contact (email or project URL) the reader adds to its User-Agent, so sites know who is reading their pages.
    # Some sites (Wikipedia) block readers that give none.
    reader_contact: str = Field("", repr=False)

    # LangSmith
    langsmith_tracing: bool = False
    langsmith_api_key: str = Field("", repr=False)
    langsmith_project: str = "researchpilot"
    # Tag on every trace, so runs of different system versions (e.g. v1 without verifier, v2 with) can be compared
    run_version: str = "v1"

    # Storage
    embedding_model: str = "BAAI/bge-small-en-v1.5"
    # Where the embedding model is downloaded to once (about 70 MB), instead of a temp folder that gets cleaned
    embedding_cache_dir: Path = Path("data/models")
    chroma_dir: Path = Path("data/chroma")
    checkpoint_db: Path = Path("data/checkpoints.sqlite")

    # Accounts (app/auth, docs/ACCOUNTS.md): a username and a password, no email. accounts_required (G6/G7): when true,
    # reports and chats need a signed-in account and each person sees only their own; when false (the default) nothing
    # needs an account and the app works exactly as before. A "remember me" sign-in lasts session_days, one without it
    # short_session_hours (its cookie ends when the browser closes); cookie_secure: send the cookie only over https.
    accounts_db: Path = Path("data/accounts.sqlite")
    accounts_required: bool = False
    session_days: float = 30
    short_session_hours: float = 24
    cookie_secure: bool = False
    # The sites allowed to send account forms (forms from any other site are refused)
    allowed_origins: str = "http://localhost:3000,http://127.0.0.1:3000,http://localhost:8000,http://127.0.0.1:8000"

    # App
    api_base_url: str = "http://localhost:8000"

    @field_validator("llm_provider", "search_provider", mode="before")
    @classmethod
    def _lower_case_choice(cls, value: object) -> object:
        # "Gemini " in .env must not stop the whole app with a validation traceback at import time
        return value.strip().lower() if isinstance(value, str) else value

    @field_validator("chroma_dir", "checkpoint_db", "embedding_cache_dir", "accounts_db")
    @classmethod
    def _relative_to_project_root(cls, value: Path) -> Path:
        # Relative paths in .env are taken from the project root, not from wherever the command was run.
        return value if value.is_absolute() else ROOT_DIR / value


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
