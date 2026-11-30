"""RA19: every report the research agent produces in these scenarios passes the contract checker, and the chatbot's
Report model accepts it and ingests it into a temporary store without error."""

import chromadb
import pytest
from chromadb.config import Settings as ChromaSettings

from app.agents.research.export import validate_report_json
from app.kb.ingest import ingest_report
from app.kb.schema import Report
from tests.research.scenarios import basic_report, broken_source_report, no_info_report
from tests.test_kb_ingest import FakeEmbedder


@pytest.mark.parametrize(
    "build",
    [basic_report, lambda: basic_report(change=True), no_info_report, broken_source_report],
    ids=["basic", "after-change", "no-info", "broken-source"],
)
def test_reports_pass_the_contract_and_ingest(build):
    report = build()

    assert validate_report_json(report) == []
    model = Report.model_validate(report)
    client = chromadb.EphemeralClient(settings=ChromaSettings(anonymized_telemetry=False, allow_reset=True))
    assert ingest_report(model, client=client, embedder=FakeEmbedder()) > 0


def test_the_broken_source_sample_lists_the_removed_page():
    report = broken_source_report()

    assert report["removed_sources"] == [{"url": "https://market-size-1.example.org/article", "reason": "broken_link"}]
    assert "market-size-1" not in str(report["sources"])
