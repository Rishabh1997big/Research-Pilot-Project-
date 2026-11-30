"""Both vector store backends obey the same rules; the default is Chroma, wrapped so it is traced in LangSmith."""

from __future__ import annotations

import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
from langsmith import tracing_context

from app.chatbot.config import get_settings
from app.chatbot.models import Chunk
from app.chatbot.vectordb.store import STORES, ChromaVectorStore, JsonVectorStore, TracedVectorStore, get_vector_store
from tests.chatbot.fakes import make_chunk

BACKENDS = sorted(STORES)
# Three directions: x, y, and halfway between them.
X, Y, XY = [1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.7071, 0.7071, 0.0]


@pytest.fixture(params=BACKENDS)
def store(request: pytest.FixtureRequest, tmp_path: Path) -> Any:
    return STORES[request.param](tmp_path)


def _chunks() -> list[Chunk]:
    return [
        make_chunk("about x", source="a.md", position=0, doc_id="doc-a"),
        make_chunk("about y", source="b.md", position=0, doc_id="doc-b"),
        make_chunk("between", source="b.md", position=1, doc_id="doc-b"),
    ]


def _fill(store: Any) -> list[Chunk]:
    chunks = [c.model_copy(update={"id": f"c{i}"}) for i, c in enumerate(_chunks())]
    store.add(chunks, [X, Y, XY])
    return chunks


def test_higher_score_means_closer(store: Any) -> None:
    chunks = _fill(store)
    hits = store.search(X, k=3)
    assert [h.chunk.id for h in hits] == [chunks[0].id, chunks[2].id, chunks[1].id]
    assert hits[0].score == pytest.approx(1.0, abs=1e-3)  # a vector's own copy scores 1, not 0
    assert hits[0].score > hits[1].score > hits[2].score
    assert hits[2].score == pytest.approx(0.0, abs=1e-3)  # at right angles


def test_search_limits(store: Any) -> None:
    assert store.search(X, k=3) == []  # empty store
    _fill(store)
    assert len(store.search(X, k=2)) == 2
    assert len(store.search(X, k=10)) == 3  # asking for more than exists gives what exists
    assert store.search(X, k=0) == []


def test_add_replaces_the_same_id_and_keeps_every_field(store: Any) -> None:
    chunks = _fill(store)
    changed = chunks[0].model_copy(update={"text": "new text", "metadata": {"page": 3}})
    store.add([changed], [X])
    assert store.count() == 3
    top = store.search(X, k=1)[0].chunk
    assert top == changed  # text, source, position, doc_id and the free-form metadata all survive


def test_the_same_id_twice_in_one_call_keeps_the_last(store: Any) -> None:
    first, second = make_chunk("first", position=0), make_chunk("second", position=0)
    store.add([first, second], [X, Y])
    assert store.count() == 1 and store.search(Y, k=1)[0].chunk.text == "second"


def test_add_checks_lengths_and_accepts_nothing(store: Any) -> None:
    with pytest.raises(ValueError):
        store.add(_chunks(), [X])
    store.add([], [])
    assert store.count() == 0


def test_delete_document_and_persistence(store: Any, tmp_path: Path) -> None:
    _fill(store)
    assert store.delete_document("doc-b") == 2
    assert store.delete_document("doc-b") == 0
    assert store.count() == 1
    reopened = type(store)(tmp_path)
    assert reopened.count() == 1 and reopened.search(X, k=1)[0].chunk.doc_id == "doc-a"


def test_a_zero_vector_does_not_crash(store: Any) -> None:
    _fill(store)
    store.add([make_chunk("blank", position=9)], [[0.0, 0.0, 0.0]])
    assert len(store.search([0.0, 0.0, 0.0], k=2)) == 2


def test_old_json_file_is_copied_once_and_left_alone(tmp_path: Path) -> None:
    old = JsonVectorStore(tmp_path)
    old.add(_chunks(), [X, Y, XY])
    json_file = tmp_path / "vectors.json"
    original = json_file.read_bytes()
    chroma = ChromaVectorStore(tmp_path)
    assert chroma.count() == 3 and chroma.search(X, k=1)[0].chunk.text == "about x"
    assert json_file.read_bytes() == original  # the old file is not renamed, changed or deleted
    chroma.delete_document("doc-a")
    chroma.delete_document("doc-b")
    assert ChromaVectorStore(tmp_path).count() == 0  # emptied on purpose: the old file is not copied again


def test_a_json_file_that_appears_later_is_not_imported(tmp_path: Path) -> None:
    assert ChromaVectorStore(tmp_path).count() == 0  # first use: nothing to import, Chroma now owns the folder
    JsonVectorStore(tmp_path).add(_chunks(), [X, Y, XY])
    assert ChromaVectorStore(tmp_path).count() == 0


def test_opening_the_json_store_never_creates_chroma_files(tmp_path: Path) -> None:
    JsonVectorStore(tmp_path).add(_chunks(), [X, Y, XY])
    assert sorted(p.name for p in tmp_path.iterdir()) == ["vectors.json"]


@pytest.fixture
def setting_for_backend(monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    def use(name: str | None) -> None:
        if name is None:
            monkeypatch.delenv("VECTOR_STORE", raising=False)
        else:
            monkeypatch.setenv("VECTOR_STORE", name)
        get_settings.cache_clear()

    yield use
    get_settings.cache_clear()


def test_default_backend_is_chroma_and_json_can_be_chosen(tmp_path: Path, setting_for_backend: Any) -> None:
    setting_for_backend(None)
    default = get_vector_store(tmp_path / "a")
    assert isinstance(default, TracedVectorStore) and isinstance(default.inner, ChromaVectorStore)
    setting_for_backend("JSON")  # upper case is fine
    assert isinstance(get_vector_store(tmp_path / "b").inner, JsonVectorStore)  # type: ignore[attr-defined]


def test_unknown_backend_names_the_choices(tmp_path: Path, setting_for_backend: Any) -> None:
    setting_for_backend("faiss")
    with pytest.raises(ValueError, match="chroma, json"):
        get_vector_store(tmp_path)


def test_operations_are_traced_without_chunk_text(tmp_path: Path, setting_for_backend: Any) -> None:
    setting_for_backend("json")
    client = MagicMock()
    traced = get_vector_store(tmp_path)
    with tracing_context(enabled=True, client=client):
        traced.add(_chunks(), [X, Y, XY])
        traced.search(X, k=2)
        traced.delete_document("doc-b")
    runs = {call.kwargs["name"]: call.kwargs for call in client.create_run.call_args_list}
    assert set(runs) == {"vector_add", "vector_search", "vector_delete"}
    assert runs["vector_add"]["inputs"] == {"chunks": 3}
    assert runs["vector_search"]["inputs"] == {"k": 2, "dimension": 3}
    outputs = [call.kwargs.get("outputs") for call in client.update_run.call_args_list]
    search_out = next(o for o in outputs if o and "hits" in o)
    assert search_out["results"] == 2 and "about x" not in str(search_out)  # ids and scores only
    assert {"removed": 2} in outputs
    metadata: dict[str, Any] = {}
    for call in client.update_run.call_args_list:
        metadata.update(call.kwargs["extra"]["metadata"])
    assert metadata["store"] == "JsonVectorStore"


def test_several_threads_can_open_the_chroma_store_at_the_same_moment(tmp_path: Path) -> None:
    """A web page sends several requests at once; opening Chroma from many threads used to fail some of them with
    "'RustBindingsAPI' object has no attribute 'bindings'", which left the app without a vector store."""
    errors: list[str] = []
    for round_number in range(4):
        folder = tmp_path / f"round{round_number}"
        barrier = threading.Barrier(6)

        def open_store(folder: Path = folder, barrier: threading.Barrier = barrier) -> None:
            barrier.wait()  # all threads start together
            try:
                ChromaVectorStore(folder)
            except Exception as exc:
                errors.append(f"{type(exc).__name__}: {exc}")

        threads = [threading.Thread(target=open_store) for _ in range(6)]
        [t.start() for t in threads]
        [t.join() for t in threads]
    assert errors == []


def test_chroma_saves_a_big_batch_in_pieces_no_larger_than_the_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.chatbot.vectordb import store as store_module

    monkeypatch.setattr(store_module, "MAX_BATCH", 4)
    chroma = store_module.ChromaVectorStore(tmp_path)
    sizes: list[int] = []
    real_upsert = chroma._collection.upsert

    def spy(**kwargs: Any) -> Any:
        sizes.append(len(kwargs["ids"]))
        return real_upsert(**kwargs)

    monkeypatch.setattr(chroma._collection, "upsert", spy)
    chunks = [Chunk(id=f"p:{i}", doc_id="p", text=f"piece {i}", source="p.md", position=i) for i in range(10)]
    chroma.add(chunks, [[1.0, float(i), 0.5] for i in range(10)])
    assert sizes == [4, 4, 2] and chroma.count() == 10


def test_chroma_accepts_more_chunks_than_its_own_batch_limit(tmp_path: Path) -> None:
    import numpy as np

    from app.chatbot.vectordb import store as store_module

    count = 5461 + 1
    vectors = np.random.default_rng(3).standard_normal((count, 8)).tolist()
    chunks = [Chunk(id=f"big:{i}", doc_id="big", text=f"chunk {i}", source="big.md", position=i) for i in range(count)]
    chroma = store_module.ChromaVectorStore(tmp_path)
    chroma.add(chunks, vectors)
    assert chroma.count() == count
    chroma.add([Chunk(id="big:7", doc_id="big", text="replaced", source="big.md", position=7)], [vectors[7]])
    assert chroma.count() == count and [c.text for c in chroma.all_chunks() if c.id == "big:7"] == ["replaced"]
