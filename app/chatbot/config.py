"""Application settings, read from environment variables (and `.env`).

Every path the app writes to comes from here, so tests and the trainer's
evaluator can point the app at temporary folders without touching your data.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from dotenv import load_dotenv

from app.chatbot.ingest.loaders import SUPPORTED_SUFFIXES

PROJECT_ROOT = Path(__file__).resolve().parents[2]  # the repository root (this file is app/chatbot/config.py)

# Values already set in the real environment win over `.env`.
load_dotenv(PROJECT_ROOT / ".env", override=False)


def _env_path(name: str, default: Path) -> Path:
    value = os.getenv(name)
    return Path(value).expanduser().resolve() if value else default


def _env_float(name: str, default: float) -> float:
    value = os.getenv(name)
    return float(value) if value else default


def _env_bool(name: str, default: bool) -> bool:
    value = os.getenv(name)
    return value.strip().lower() in ("1", "true", "yes", "on") if value else default


def _env_int(name: str, default: int) -> int:
    value = os.getenv(name)
    return int(value) if value else default


def _check_report_chunks(strategy: str, size: int, overlap: int) -> None:
    """Fail at start-up, naming the variable, instead of on the first ingest of a report."""
    if size <= 0:
        raise ValueError(f"REPORT_CHUNK_SIZE must be greater than 0, got {size}")
    if overlap < 0:
        raise ValueError(f"REPORT_CHUNK_OVERLAP must be 0 or more, got {overlap}")
    if overlap >= size:
        raise ValueError(f"REPORT_CHUNK_OVERLAP ({overlap}) must be smaller than REPORT_CHUNK_SIZE ({size})")
    if not strategy:
        raise ValueError("REPORT_CHUNK_STRATEGY must not be empty")


def _claim_check_mode(value: str) -> str:
    """off, warn, strip or block; anything else is "off" (and says so in the log), never a crash."""
    mode = value.strip().lower()
    if mode in ("off", "warn", "strip", "block"):
        return mode
    logging.getLogger(__name__).warning("REPORT_CLAIM_CHECK=%r is not off, warn, strip or block; using off", value)
    return "off"


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    sessions_dir: Path
    documents_dir: Path
    vector_dir: Path
    # --- Chunking (Milestone 3): how documents are cut before they are embedded ---
    chunking_strategy: str = "heading"  # fixed | paragraph | recursive | sentence | heading | auto (by file type)
    chunk_size: int = 400  # target characters per chunk
    chunk_overlap: int = 50  # characters shared by neighbouring chunks (ignored by the heading strategy)
    # --- Retrieval (Milestone 7) ---
    top_k: int = 4  # chunks returned by the BASELINE vector retriever; superseded by rerank_keep when reranking is on
    # Score filters for plain vector search (cosine similarity). Both are bypassed when the retriever filters itself
    # (hybrid / reranking), because those produce scores on a different scale.
    min_score: float = 0.0  # best chunk below this -> send no context at all (0 = off)
    score_margin: float = 0.10  # keep only chunks within this distance of the best one (0 = off)
    # Conversation cost control: the earlier chat is trimmed to roughly this many tokens (0 = send everything).
    history_max_tokens: int = 2000
    # --- Phase 3: better retrieval ---
    hybrid_search: bool = True  # also search by exact words (BM25) and merge with the meaning search
    query_rewrite: bool = False  # rewrite follow-ups into standalone queries (costs one extra model call per turn)
    rerank_model: str = "cross-encoder/ms-marco-MiniLM-L-6-v2"  # empty string disables reranking
    rerank_candidates: int = 10  # how many chunks the search fetches for the reranker to choose from
    rerank_keep: int = 3  # how many of the best-reranked chunks are sent to the AI (and shown as sources)
    rerank_min_score: float = 0.0005  # reranker relevance floor (0..1); best chunk below it -> no context (0 = off)
    # --- LangGraph checkpoints (optional; see docs/DOCS_LANGGRAPH_EXTRA.md) ---
    # off = no snapshots (the normal chatbot); memory = snapshots kept in RAM; sqlite = snapshots kept in a file.
    checkpointing: str = "off"
    checkpoint_db: Path | None = None  # the sqlite file; None means data/checkpoints.sqlite
    checkpoint_keep_days: int = 7  # snapshots of failed or unfinished answers are removed after this many days
    # failed = a FINISHED answer deletes its snapshots (the default); all = they are kept too, so finished answers can
    # be replayed and inspected with the time-travel tool (python -m app.chat.timetravel). Kept ones still expire.
    checkpoint_keep: str = "failed"
    # --- Conversation memory (optional; see docs/DOCS_LANGGRAPH_EXTRA.md). Both off = the classic engine. ---
    # Older messages that no longer fit in HISTORY_MAX_TOKENS are folded into a short summary and/or a list of facts
    # about the user, kept per chat in a LangGraph store. Each part costs one extra AI call when messages drop out.
    memory_summary: bool = False
    memory_facts: bool = False
    memory_db: Path | None = None  # the sqlite file; None means data/memory.sqlite
    # --- Routing (optional; see docs/DOCS_LANGGRAPH_EXTRA.md) ---
    # Sort each message first: small talk and sums skip the document search, and a question the documents cannot answer
    # gets a fixed "I could not find that in the documents" reply instead of an improvised one.
    graph_router: bool = False
    # --- Human in the loop (optional; see docs/DOCS_LANGGRAPH_EXTRA.md) ---
    # Names of tools that must be approved by a person before they run, e.g. ("calculator",). Empty = no approvals.
    tool_approval: tuple[str, ...] = ()
    # --- Guardrails (optional; see docs/DOCS_LANGGRAPH_EXTRA.md) ---
    # off = no check (the default). warn = add a note to an answer whose numbers or sentences are not in the documents.
    # block = replace such an answer with the fixed "could not find that in the documents" reply.
    guardrail: str = "off"
    llm_provider: str = "anthropic"
    llm_model: str = ""
    # Google only: how much the model thinks before answering ("minimal", "low", "medium", "high"). Empty = the model's
    # own default (the default). "minimal" is faster; see docs/DOCS_M1_M2.md.
    llm_thinking: str = ""
    embedding_model: str = ""
    vector_store: str = "chroma"
    max_upload_bytes: int = 5 * 1024 * 1024
    allowed_upload_suffixes: tuple[str, ...] = field(default=SUPPORTED_SUFFIXES)
    # --- ResearchPilot reports (RAGBOT_TASKS.md T2). None = <data_dir>/reports, so a temp data_dir isolates tests.
    reports_dir: Path | None = None
    # Load the models in the background at start-up (T13). CHATBOT_WARMUP=false switches it off (tests do).
    warmup: bool = True
    # Report chats: ask the AI to check each answer sentence against its excerpts (T9): off, warn, strip or block.
    report_claim_check: str = "off"
    # How report sections are cut (T5). "recursive" cuts at paragraph, then line, then SENTENCE, then word, so a fact
    # stays with its [n] marker ("paragraph" would cut long paragraphs mid-sentence). Recursive ignores the overlap.
    report_chunk_strategy: str = "recursive"
    report_chunk_size: int = 800
    report_chunk_overlap: int = 100

    @property
    def reports_path(self) -> Path:
        """Where ReportRegistry keeps report JSON files (REPORTS_DIR, default <data_dir>/reports)."""
        return self.reports_dir if self.reports_dir is not None else self.data_dir / "reports"

    def ensure_dirs(self) -> None:
        for path in (self.sessions_dir, self.documents_dir, self.vector_dir, self.reports_path):
            path.mkdir(parents=True, exist_ok=True)


def load_settings() -> Settings:
    """Build a fresh Settings object from the current environment."""
    # The chatbot keeps its files apart from the research agent's (data/chroma, data/page_cache, ...): data/chatbot.
    data_dir = _env_path("CHATBOT_DATA_DIR", PROJECT_ROOT / "data" / "chatbot")
    settings = Settings(
        data_dir=data_dir,
        sessions_dir=_env_path("SESSIONS_DIR", data_dir / "sessions"),
        documents_dir=_env_path("DOCUMENTS_DIR", data_dir / "documents"),
        vector_dir=_env_path("VECTOR_DIR", data_dir / "vectorstore"),
        chunking_strategy=os.getenv("CHUNKING_STRATEGY", "heading"),
        chunk_size=_env_int("CHUNK_SIZE", 400),
        chunk_overlap=_env_int("CHUNK_OVERLAP", 50),
        top_k=_env_int("TOP_K", 4),
        min_score=_env_float("MIN_SCORE", 0.0),
        score_margin=_env_float("SCORE_MARGIN", 0.10),
        history_max_tokens=_env_int("HISTORY_MAX_TOKENS", 2000),
        hybrid_search=_env_bool("HYBRID_SEARCH", True),
        query_rewrite=_env_bool("QUERY_REWRITE", False),
        rerank_model=os.getenv("RERANK_MODEL", "cross-encoder/ms-marco-MiniLM-L-6-v2"),
        rerank_candidates=_env_int("RERANK_CANDIDATES", 10),
        rerank_keep=_env_int("RERANK_KEEP", 3),
        rerank_min_score=_env_float("RERANK_MIN_SCORE", 0.0005),
        checkpointing=os.getenv("CHECKPOINTING", "off").strip().lower(),
        # CHATBOT_CHECKPOINT_DB, not CHECKPOINT_DB: that one is the research agent's
        checkpoint_db=_env_path("CHATBOT_CHECKPOINT_DB", data_dir / "checkpoints.sqlite"),
        checkpoint_keep_days=_env_int("CHECKPOINT_KEEP_DAYS", 7),
        checkpoint_keep=os.getenv("CHECKPOINT_KEEP", "failed").strip().lower(),
        memory_summary=_env_bool("MEMORY_SUMMARY", False),
        memory_facts=_env_bool("MEMORY_FACTS", False),
        memory_db=_env_path("MEMORY_DB", data_dir / "memory.sqlite"),
        graph_router=_env_bool("GRAPH_ROUTER", False),
        tool_approval=tuple(n.strip() for n in os.getenv("TOOL_APPROVAL", "").split(",") if n.strip()),
        guardrail=os.getenv("GUARDRAIL", "off").strip().lower(),
        llm_provider=os.getenv("LLM_PROVIDER", "anthropic"),
        llm_model=os.getenv("LLM_MODEL", ""),
        llm_thinking=os.getenv("LLM_THINKING", "").strip().lower(),
        embedding_model=os.getenv("EMBEDDING_MODEL", ""),
        vector_store=os.getenv("VECTOR_STORE", "chroma"),
        reports_dir=_env_path("REPORTS_DIR", data_dir / "reports") if os.getenv("REPORTS_DIR") else None,
        warmup=_env_bool("CHATBOT_WARMUP", True),
        report_claim_check=_claim_check_mode(os.getenv("REPORT_CLAIM_CHECK", "off")),
        report_chunk_strategy=os.getenv("REPORT_CHUNK_STRATEGY", "recursive").strip().lower(),
        report_chunk_size=_env_int("REPORT_CHUNK_SIZE", 800),
        report_chunk_overlap=_env_int("REPORT_CHUNK_OVERLAP", 100),
    )
    _check_report_chunks(settings.report_chunk_strategy, settings.report_chunk_size, settings.report_chunk_overlap)
    return settings


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Cached settings for the running app. Call `get_settings.cache_clear()` in tests."""
    return load_settings()
