"""Wires your modules into the web app. You should not need to change this file.

`build_components` calls each `get_*` factory. A factory that still raises
NotImplementedError is skipped, so the app keeps running while you work
through the milestones. Tests (and the trainer's evaluator) replace the whole
bundle with `app.dependency_overrides[get_components] = ...`.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, TypeVar

from fastapi import Request

from app.chatbot.chat.checkpoints import build_checkpointer
from app.chatbot.chat.engine import ChatEngine, PlaceholderEngine, get_engine
from app.chatbot.chat.memory import build_memory_store
from app.chatbot.config import get_settings
from app.chatbot.kb.registry import ReportRegistry
from app.chatbot.storage.json_store import SessionStore
from app.chatbot.vectordb.chunking import Chunker, get_chunker
from app.chatbot.vectordb.embeddings import Embedder, get_embedder
from app.chatbot.vectordb.hybrid import with_hybrid
from app.chatbot.vectordb.reranker import with_reranking
from app.chatbot.vectordb.retriever import Retriever, get_retriever
from app.chatbot.vectordb.store import VectorStore, get_vector_store

logger = logging.getLogger(__name__)
T = TypeVar("T")


@dataclass
class Components:
    """Everything the web layer needs, built once and shared by all requests.

    Any part that could not be built is `None` and is explained in `missing` (part name -> reason), so a broken or
    unfinished module degrades the feature that depends on it instead of taking the whole app down.
    """

    engine: ChatEngine
    chunker: Chunker | None = None
    embedder: Embedder | None = None
    store: VectorStore | None = None
    retriever: Retriever | None = None
    # [LangGraph extra] The snapshot saver the engine uses, or None when CHECKPOINTING is off (the default).
    checkpointer: Any = None
    # [Memory] The long-term memory store the engine uses, or None when both memory switches are off (the default).
    memory_store: Any = None
    missing: dict[str, str] = field(default_factory=dict)

    @property
    def can_index(self) -> bool:
        return None not in (self.chunker, self.embedder, self.store)


def _try(name: str, factory: Callable[..., T], missing: dict[str, str], **kwargs: Any) -> T | None:
    try:
        return factory(**kwargs)
    except NotImplementedError as exc:
        missing[name] = str(exc)
    except Exception as exc:  # a broken module must not take the whole app down
        logger.exception("Could not build %s", name)
        missing[name] = f"{type(exc).__name__}: {exc}"
    return None


def build_components() -> Components:
    missing: dict[str, str] = {}
    chunker = _try("chunker", get_chunker, missing)
    embedder = _try("embedder", get_embedder, missing)
    store = _try("vector_store", get_vector_store, missing)
    retriever = None
    if store is not None and embedder is not None:
        # RETRIEVAL PIPELINE (Milestone 7 + Phase 3). The retriever is built in layers, innermost first:
        #
        #   1. VectorRetriever      baseline: search by meaning (retriever.py)
        #   2. HybridRetriever      + search by exact words, merged with Reciprocal Rank Fusion (hybrid.py)
        #   3. RerankingRetriever   + re-score the candidates with a cross-encoder, keep the best few (reranker.py)
        #
        # Each layer implements the same `Retriever` interface, so the chat engine does not know or care how many
        # layers there are. Every layer is optional and fails SOFT: `_try(...) or retriever` means "if this layer
        # cannot be built (switched off in .env, model missing, offline), carry on with the layer below".
        # The wiring lives here, and only here, so tests and the evaluator can inject their own retriever untouched.
        retriever = _try("retriever", get_retriever, missing, store=store, embedder=embedder)
        # [Phase 3] Search by meaning AND by exact words (HYBRID_SEARCH in .env), then fetch more chunks and keep the
        # best few with a reranker (switched off by an empty RERANK_MODEL in .env).
        retriever = _try("hybrid search", with_hybrid, missing, retriever=retriever) or retriever
        retriever = _try("reranker", with_reranking, missing, retriever=retriever) or retriever
    # [LangGraph extra] Optional snapshots of each answer (CHECKPOINTING in .env, off by default). Built here, with the
    # same fail-soft rule as everything else: if it cannot start, the engine is simply built without it.
    settings = get_settings()
    checkpointer = _try("checkpointer", build_checkpointer, missing, settings=settings)
    # [Memory] Optional summary / facts about a long chat (MEMORY_SUMMARY, MEMORY_FACTS in .env, both off by default).
    memory_store = _try("memory", build_memory_store, missing, settings=settings)
    engine = _try(
        "engine",
        get_engine,
        missing,
        retriever=retriever,
        checkpointer=checkpointer,
        memory_store=memory_store,
        memory_summary=settings.memory_summary and memory_store is not None,
        memory_facts=settings.memory_facts and memory_store is not None,
        # [Routing] Sort each message first (GRAPH_ROUTER in .env, off by default). Only does anything with a retriever.
        router=settings.graph_router,
        # [Human in the loop] Tools that must be approved by a person first (TOOL_APPROVAL in .env, empty by default).
        tool_approval=settings.tool_approval,
        # [Time travel] CHECKPOINT_KEEP=all keeps finished answers' snapshots too (default: only failed ones).
        keep_snapshots=settings.checkpoint_keep == "all",
        # [Guardrails] Check document answers against the documents (GUARDRAIL in .env: off, warn or block).
        guardrail=settings.guardrail,
        # [Claim check] Ask the AI if each sentence of a report answer is supported by its excerpts (off by default).
        claim_check=settings.report_claim_check,
    )
    return Components(
        engine=engine or PlaceholderEngine(),
        chunker=chunker,
        embedder=embedder,
        store=store,
        retriever=retriever,
        checkpointer=checkpointer,
        memory_store=memory_store,
        missing=missing,
    )


def get_store(request: Request) -> SessionStore:
    store: SessionStore = request.app.state.session_store
    return store


def get_registry(request: Request) -> ReportRegistry:
    """The ResearchPilot report registry (RAGBOT_TASKS.md T2), created once in app/main.py."""
    registry: ReportRegistry = request.app.state.report_registry
    return registry


# A page load sends several requests at the same moment. Without a lock each of them would build its own copy of the
# components at the same time (and Chroma cannot be opened by several threads at once). One builds, the rest wait.
_build_lock = threading.Lock()


_SHARED: Components | None = None


def shared_components() -> Components:
    """The ONE set of components for the whole running process (combined project).

    The chat endpoints, the research agent's delivery of finished reports (app/chatbot/bridge.py) and the evaluation
    entry points (app/chatbot/kb/answer.py) must use the same embedding model, Chroma client and engine, otherwise a
    report could be saved by one copy and not seen by another. Built once, on first use, under the same lock."""
    global _SHARED
    if _SHARED is None:
        with _build_lock:
            if _SHARED is None:
                _SHARED = build_components()
                for name, reason in _SHARED.missing.items():
                    logger.info("Not available yet: %s (%s)", name, reason)
    return _SHARED


def get_components(request: Request) -> Components:
    state = request.app.state
    if getattr(state, "components", None) is None:
        if getattr(state, "share_components", False):  # set by app.chatbot.main.mount_chatbot (the real app)
            state.components = shared_components()
        else:  # a standalone app, e.g. in tests: its own components, so apps never share state
            with _build_lock:
                # Another request may have finished building while this one was waiting for the lock.
                if getattr(state, "components", None) is None:
                    state.components = build_components()
                    for name, reason in state.components.missing.items():
                        logger.info("Not available yet: %s (%s)", name, reason)
    components: Components = state.components
    return components
