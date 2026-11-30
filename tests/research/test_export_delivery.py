import httpx
import pytest
from langgraph.checkpoint.memory import MemorySaver
from langgraph.types import Command

from app.agents.research import events
from app.agents.research.errors import ResearchError
from app.agents.research.export import deliver_to_kb, sections_for_analysis
from app.agents.research.runner import ResearchRunner
from app.kb.schema import Report
from tests.research.world import World, start_run


@pytest.fixture(autouse=True)
def restore_sink():
    previous = events.get_sink()
    yield
    events.set_sink(previous)


def run_to_report(cfg, world, run_id, **deps_extra):
    graph = world.graph(cfg, MemorySaver(), **deps_extra)
    run = start_run(graph, cfg, run_id)
    return graph, run, graph.invoke(Command(resume={"action": "approve"}), run)


def test_inprocess_delivery_ingests_the_whole_report(config, recorded_events):
    delivered: list[Report] = []
    cfg = config.with_overrides(verify_enabled=False, kb_mode="inprocess")

    _, _, result = run_to_report(cfg, World(), "kb-inprocess", kb_ingest=delivered.append)

    assert len(delivered) == 1 and delivered[0].report_id == "kb-inprocess"
    assert [s.section_id for s in delivered[0].sections] == ["s1", "s2", "s3"]
    assert "kb_delivered" in recorded_events.types("kb-inprocess")
    assert result["status"] == "completed"


def test_http_delivery_retries_twice_then_warns_and_the_run_still_completes(config, recorded_events):
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(503)

    cfg = config.with_overrides(verify_enabled=False, kb_mode="http", kb_url="http://kb.test", kb_api_key="kb-key")
    client = httpx.Client(transport=httpx.MockTransport(handler))

    _, _, result = run_to_report(cfg, World(), "kb-http", kb_client=client)

    assert len(calls) == 3 and str(calls[0].url) == "http://kb.test/api/reports/kb-http"
    assert calls[0].method == "PUT" and calls[0].headers["X-API-Key"] == "kb-key"
    assert result["status"] == "completed" and "kb_delivery_failed" in result["warnings"]
    assert "kb_delivery_failed" in [e.data.get("code") for e in recorded_events.for_run("kb-http")]


def test_the_retry_endpoint_delivers_later(config, tmp_path):
    answers = [503] * 3 + [200]

    def handler(request):
        return httpx.Response(answers.pop(0))

    cfg = config.with_overrides(verify_enabled=False, kb_mode="http", kb_url="http://kb.test")
    client = httpx.Client(transport=httpx.MockTransport(handler))
    world = World()
    runner = ResearchRunner(cfg, graph=world.graph(cfg, MemorySaver(), kb_client=client), db_path=tmp_path / "r.db",
                            kb_client=client)  # fmt: skip
    run_id = runner.wait(runner.start("Electric scooters in Testland")["run_id"])["run_id"]
    runner.submit_outline(run_id, {"action": "approve"})
    runner.wait(run_id)

    assert runner.deliver(run_id)["delivered"] is True
    assert answers == []


def test_a_failed_retry_is_reported_as_e_kb_delivery(config, tmp_path):
    cfg = config.with_overrides(verify_enabled=False, kb_mode="http", kb_url="http://kb.test")
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(500)))
    world = World()
    runner = ResearchRunner(cfg, graph=world.graph(cfg, MemorySaver(), kb_client=client), db_path=tmp_path / "r.db",
                            kb_client=client)  # fmt: skip
    run_id = runner.wait(runner.start("Electric scooters in Testland")["run_id"])["run_id"]
    runner.submit_outline(run_id, {"action": "approve"})
    runner.wait(run_id)

    with pytest.raises(ResearchError) as caught:
        runner.deliver(run_id)
    assert caught.value.code == "E_KB_DELIVERY"


def test_the_whole_report_is_delivered_again_after_a_change(config):
    delivered: list[Report] = []
    cfg = config.with_overrides(verify_enabled=False, kb_mode="inprocess", confirm_changes=False)
    world = World()
    graph, run, _ = run_to_report(cfg, world, "kb-change", kb_ingest=delivered.append)
    world.change_actions = [{"type": "shorten_section", "section_id": "s2", "title": "", "instructions": "",
                             "position": None, "message": ""}]  # fmt: skip

    graph.invoke({"change_text": "Shorten section 2"}, run)

    assert len(delivered) == 2 and len(delivered[1].sections) == 3


def test_sections_for_analysis_has_plain_text_and_urls(config):
    _, _, result = run_to_report(config.with_overrides(verify_enabled=False), World(), "kb-analysis")

    sections = sections_for_analysis(result["report"])

    assert [s["section_id"] for s in sections] == ["s1", "s2", "s3"]
    assert all("[" not in s["text_plain"] for s in sections)
    first = sections[0]
    assert first["source_ids"] == [1, 2, 3] and all(u.startswith("https://") for u in first["urls"])


def test_delivery_off_does_nothing(config):
    assert deliver_to_kb({"report_id": "x"}, config) == (True, "off")


def test_a_report_the_chatbot_rejects_is_a_failed_delivery_not_an_exception(config):
    cfg = config.with_overrides(kb_mode="inprocess")

    assert deliver_to_kb({"report_id": "bad id!"}, cfg, ingest=lambda r: None) == (False, "kb_delivery_failed")
