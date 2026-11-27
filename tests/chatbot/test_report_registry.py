"""Task T2: ReportRegistry (app/kb/registry.py) and its wiring into the app."""

from __future__ import annotations

import json
import threading
from dataclasses import replace
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.chatbot.config import PROJECT_ROOT, Settings, load_settings
from app.chatbot.kb.registry import ReportNotFoundError, ReportRegistry
from app.chatbot.kb.schema import Report, ReportValidationError, parse_report

FIXTURE = PROJECT_ROOT / "eval" / "fixtures" / "reports" / "synthetic-ev-2w.json"


def _report(report_id: str = "r1", title: str = "Report", updated_at: str = "2026-11-27T10:00:00+00:00") -> Report:
    return parse_report(
        {
            "report_id": report_id,
            "title": title,
            "updated_at": updated_at,
            "sections": [{"section_id": "s1", "index": 1, "title": "One", "text": "Fact [1]."}],
            "sources": [{"id": 1, "url": "https://example.com/a"}],
        }
    )


@pytest.fixture()
def registry(tmp_path: Path) -> ReportRegistry:
    return ReportRegistry(tmp_path / "reports")


def test_save_and_get_round_trip(registry: ReportRegistry) -> None:
    report = parse_report(json.loads(FIXTURE.read_text()))
    record = registry.save(report)
    assert record.chunk_count == 0 and record.ingested_at is None
    assert registry.get(report.report_id) == report
    assert registry.exists(report.report_id)


def test_ingest_status_is_kept_on_resave_unless_given(registry: ReportRegistry) -> None:
    registry.save(_report())
    registry.mark_ingested("r1", chunk_count=7, ingested_at="2026-11-27T11:00:00+00:00")
    record = registry.save(_report(title="Edited"))
    assert (record.chunk_count, record.ingested_at) == (7, "2026-11-27T11:00:00+00:00")
    assert registry.get("r1").title == "Edited"
    record = registry.save(_report(), chunk_count=3, ingested_at="2026-11-28T09:00:00+00:00")
    assert (record.chunk_count, record.ingested_at) == (3, "2026-11-28T09:00:00+00:00")


def test_list_is_newest_first_with_summaries(registry: ReportRegistry) -> None:
    registry.save(_report("old", updated_at="2026-11-01T00:00:00+00:00"))
    registry.save(_report("new", updated_at="2026-11-20T00:00:00+00:00"))
    registry.mark_ingested("new", chunk_count=4, ingested_at="2026-11-20T01:00:00+00:00")
    summaries = registry.list()
    assert [s.report_id for s in summaries] == ["new", "old"]
    assert summaries[0].section_count == 1 and summaries[0].chunk_count == 4


def test_delete(registry: ReportRegistry) -> None:
    registry.save(_report())
    assert registry.delete("r1") is True
    assert registry.delete("r1") is False
    with pytest.raises(ReportNotFoundError):
        registry.get("r1")
    assert registry.list() == []


def test_unknown_report_raises_not_found(registry: ReportRegistry) -> None:
    with pytest.raises(ReportNotFoundError):
        registry.get("missing")
    with pytest.raises(ReportNotFoundError):
        registry.mark_ingested("missing", chunk_count=1, ingested_at="x")


@pytest.mark.parametrize("unsafe", ["../escape", "a/b", "", "x" * 65, "..", "r1.json"])
def test_unsafe_ids_never_touch_the_file_system(registry: ReportRegistry, unsafe: str) -> None:
    with pytest.raises(ReportNotFoundError):
        registry.get(unsafe)
    assert registry.exists(unsafe) is False
    with pytest.raises(ReportNotFoundError):
        registry.delete(unsafe)


def test_an_invalid_report_is_not_saved(registry: ReportRegistry) -> None:
    bad = _report()
    bad.sections[0].text = ""
    with pytest.raises(ReportValidationError):
        registry.save(bad)
    assert list(registry.directory.iterdir()) == []


def test_a_corrupt_file_is_skipped_by_list_and_reported_by_get(registry: ReportRegistry) -> None:
    registry.save(_report("good"))
    (registry.directory / "broken.json").write_text("{not json", encoding="utf-8")
    (registry.directory / "wrong.json").write_text(json.dumps({"report": {"report_id": "wrong"}}), encoding="utf-8")
    assert [s.report_id for s in registry.list()] == ["good"]
    with pytest.raises(ReportValidationError):
        registry.get("broken")


def test_concurrent_saves_leave_valid_files_and_no_temp_files(registry: ReportRegistry) -> None:
    errors: list[BaseException] = []

    def work(n: int) -> None:
        try:
            for i in range(5):
                registry.save(_report("shared", title=f"t{n}-{i}"))
                registry.save(_report(f"own{n}"))
        except BaseException as exc:  # pragma: no cover - reported below
            errors.append(exc)

    threads = [threading.Thread(target=work, args=(n,)) for n in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    assert registry.get("shared").title.startswith("t")
    assert len(registry.list()) == 9
    assert not list(registry.directory.glob("*.tmp"))


# --------------------------------------------------------------------------- settings and app wiring


def test_reports_path_defaults_to_the_data_dir(tmp_path: Path) -> None:
    settings = replace(load_settings(), data_dir=tmp_path, reports_dir=None)
    assert settings.reports_path == tmp_path / "reports"


def test_reports_dir_env_override(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("REPORTS_DIR", str(tmp_path / "elsewhere"))
    assert load_settings().reports_path == (tmp_path / "elsewhere").resolve()
    monkeypatch.delenv("REPORTS_DIR")
    assert load_settings().reports_dir is None


def test_the_app_creates_a_registry_inside_the_test_data_dir(client: TestClient, settings: Settings) -> None:
    registry = client.app.state.report_registry  # type: ignore[attr-defined]
    assert isinstance(registry, ReportRegistry)
    assert registry.directory == settings.data_dir / "reports"
    assert registry.directory.is_dir()
    assert client.get("/health").status_code == 200
