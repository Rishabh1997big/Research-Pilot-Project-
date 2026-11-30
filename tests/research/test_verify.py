import re

import httpx
import pytest
from langgraph.checkpoint.memory import MemorySaver
from langgraph.types import Command

from app.agents.research.export import validate_report_json
from app.agents.research.nodes.verify import verify_node
from app.agents.research.prompts import NO_INFO_TEXT
from app.agents.research.schemas import Passage, SectionState
from app.agents.research.state import text_hash
from app.tools.urlcheck import check_url
from tests.research.fakes import FakeLLM
from tests.research.world import NUMBERED, World, page_text, start_run

OLD = "2026-11-01T10:00:00+00:00"  # read a month before the (fake) clock's now: the URL is checked again
PUBLIC = lambda host: ["93.184.216.34"]  # noqa: E731


def url_client(statuses: dict[str, int]) -> httpx.Client:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(statuses.get(str(request.url), 200))

    return httpx.Client(transport=httpx.MockTransport(handler))


def verifier(rules: dict[str, str], seen: list | None = None) -> FakeLLM:
    """Answers verifier prompts: the verdict of the first rule whose text is in the sentence ("text|S2" rules only
    apply when the sentence cites S2), "yes" otherwise."""

    def respond(messages):
        text = "\n".join(m.text for m in messages)
        if seen is not None:
            seen.append(text)
        checks = []
        for i, sentence, sources in NUMBERED.findall(text):
            verdict = "yes"
            for key, value in rules.items():
                needle, _, source = key.partition("|")
                if needle in sentence and (not source or source in sources):
                    verdict = value
                    break
            checks.append({"i": int(i), "verdict": verdict, "reason": "r"})
        return {"checks": checks}

    return FakeLLM(responder=respond)


def make_state(raw_by_section: dict[str, str], passages: dict[str, list[tuple[str, str]]], run_id: str) -> dict:
    outline = [{"section_id": sid, "title": f"Title {sid}", "goal": "g", "subtopics": ["x"]} for sid in raw_by_section]
    sections = {}
    for sid, raw in raw_by_section.items():
        sections[sid] = SectionState(
            section_id=sid,
            status="written",
            raw_text=raw,
            content_hash=text_hash(raw),
            cited_source_ids=list(dict.fromkeys(re.findall(r"\[(S\d+)\]", raw))),
            passages=[
                Passage(passage_id=f"P{n}{sid}", source_id=src, section_id=sid, text=t)
                for n, (src, t) in enumerate(passages.get(sid, []))
            ],  # fmt: skip
        ).model_dump()
    sources = {
        f"S{n}": {
            "source_id": f"S{n}",
            "url": f"https://site{n}.org/a",
            "title": f"Site {n}",
            "domain": f"site{n}.org",
            "fetched_at": OLD,
            "content_hash": f"h{n}",
            "status": "fetched",
        }  # fmt: skip
        for n in range(1, 6)
    }
    return {"run_id": run_id, "topic": "t", "outline": outline, "sections": sections, "sources": sources,
            "status": "researching", "version": 0, "metrics": {}}  # fmt: skip


@pytest.fixture
def run_id(request) -> str:
    return f"verify-{request.node.name}"[:60]


PASSAGES = {
    "s1": [
        ("S1", "Sales reached 412,000 units in 2025."),
        ("S2", "Registry data show 412,000 units were sold in 2025, a record."),
        ("S3", "Charging points numbered 8,400."),
    ]
}


def deps_for(make_deps_for, llm, statuses=None, **cfg):
    deps = make_deps_for(llm, url_client=url_client(statuses or {}), resolver=PUBLIC)
    if cfg:
        deps.config = deps.config.with_overrides(**cfg)
    return deps


def test_all_yes_leaves_the_text_unchanged_and_verifies_the_sources(make_deps_for, run_id):
    raw = "Sales reached 412,000 units in 2025 [S1]. There were 8,400 charging points [S3]."
    state = make_state({"s1": raw}, PASSAGES, run_id)

    update = verify_node(state, deps_for(make_deps_for, verifier({})))

    assert update["sections"]["s1"]["raw_text"] == raw
    assert update["sections"]["s1"]["content_hash"] == text_hash(raw)
    assert update["sources"]["S1"]["status"] == update["sources"]["S3"]["status"] == "verified"
    assert update["verification"] == {
        "enabled": True, "claims_total": 2, "supported": 2, "partial": 0, "dropped": 0, "off_topic": 0
    }  # fmt: skip
    assert validate_report_json(update["report"]) == []


def test_a_no_with_an_alternative_passage_is_re_cited(make_deps_for, run_id):
    raw = "Sales reached 412,000 units in 2025 [S3]. There were 8,400 charging points [S3]."
    seen: list[str] = []
    llm = verifier({"Sales reached|S3": "no"}, seen)

    update = verify_node(make_state({"s1": raw}, PASSAGES, run_id), deps_for(make_deps_for, llm))

    assert update["sections"]["s1"]["raw_text"].startswith("Sales reached 412,000 units in 2025 [S1].")
    assert len(seen) == 2  # one check, one re-check of the new citation


def test_a_no_without_an_alternative_is_dropped(make_deps_for, run_id):
    raw = ("Sales reached 412,000 units in 2025 [S1]. Charging points numbered 8,400 [S3]. Sales were 412,000 "
           "units [S2]. Voltra makes blue scooters [S1].")  # fmt: skip

    update = verify_node(make_state({"s1": raw}, PASSAGES, run_id),
                         deps_for(make_deps_for, verifier({"blue scooters": "no"})))  # fmt: skip

    assert "blue scooters" not in update["sections"]["s1"]["raw_text"]
    assert update["verification"]["dropped"] == 1


def test_partial_support_adds_weak_support(make_deps_for, run_id):
    raw = "Sales reached 412,000 units in 2025 [S1]. There were 8,400 charging points [S3]."

    update = verify_node(make_state({"s1": raw}, PASSAGES, run_id),
                         deps_for(make_deps_for, verifier({"charging": "partial"})))  # fmt: skip

    section = update["sections"]["s1"]
    assert "weak_support" in section["warnings"] and "8,400 charging points [S3]" in section["raw_text"]
    assert update["sources"]["S3"]["status"] == "unverified"  # only partial support


def test_a_404_source_is_removed_everywhere_and_a_403_stays(make_deps_for, run_id):
    raws = {
        "s1": "Sales reached 412,000 units in 2025 [S1][S2]. There were 8,400 charging points [S3].",
        "s2": "Registry data show a record [S2]. Sales reached 412,000 units [S1].",
    }
    state = make_state(raws, {**PASSAGES, "s2": PASSAGES["s1"]}, run_id)
    statuses = {"https://site2.org/a": 404, "https://site3.org/a": 403}

    update = verify_node(state, deps_for(make_deps_for, verifier({}), statuses))

    assert update["sections"]["s1"]["raw_text"] == (
        "Sales reached 412,000 units in 2025 [S1]. There were 8,400 charging points [S3]."
    )
    assert update["sections"]["s2"]["raw_text"] == "Sales reached 412,000 units [S1]."
    assert update["removed_sources"] == [{"url": "https://site2.org/a", "reason": "broken_link"}]
    assert update["sources"]["S2"]["status"] == "broken"
    assert update["sources"]["S3"]["status"] == "verified"  # a 403 on a page we read this run is fine
    assert "https://site2.org/a" not in str(update["report"]["sources"])


def test_a_freshly_read_source_is_not_requested_again(config, clock):
    client_calls = []
    client = httpx.Client(transport=httpx.MockTransport(lambda r: client_calls.append(r) or httpx.Response(404)))

    status = check_url("https://a.org/x", config, client=client, fetched_at=clock.now().isoformat(), now=clock.now())

    assert status == "ok" and client_calls == []


@pytest.mark.parametrize(("code", "expected"), [(200, "ok"), (404, "broken"), (410, "broken"), (403, "blocked"),
                                                (429, "blocked"), (503, "timeout")])  # fmt: skip
def test_url_statuses(config, code, expected):
    assert (
        check_url("https://a.org/x", config, client=url_client({"https://a.org/x": code}), resolver=PUBLIC) == expected
    )


def test_a_refused_head_falls_back_to_a_one_byte_get(config):
    seen = []

    def handler(request):
        seen.append((request.method, request.headers.get("range")))
        return httpx.Response(405 if request.method == "HEAD" else 206)

    status = check_url("https://a.org/x", config, client=httpx.Client(transport=httpx.MockTransport(handler)),
                       resolver=PUBLIC)  # fmt: skip

    assert status == "ok" and seen == [("HEAD", None), ("GET", "bytes=0-0")]


def test_a_redirect_to_an_internal_address_is_broken(config):
    client = httpx.Client(transport=httpx.MockTransport(
        lambda r: httpx.Response(302, headers={"location": "http://169.254.169.254/"})))  # fmt: skip

    assert check_url("https://a.org/x", config, client=client, resolver=PUBLIC) == "broken"


def test_many_dropped_claims_trigger_exactly_one_re_research(config):
    world = World(titles=("Market size", "Key players", "Charging network"))
    world.verdicts = {"market size figure": "no"}  # every claim of s1 fails, also after re-research
    # the re-research round asks for "query 3" and "query 4": give them pages the first round did not see
    new_urls = world.urls("Market size", 3, start=4)
    for query in ("Market size query 3", "Market size query 4"):
        world.search.add(query, *new_urls)
    for n, url in enumerate(new_urls, start=4):
        world.fetcher.add(url, page_text("Market size", n))
    graph = world.graph(config, MemorySaver())
    cfg = start_run(graph, config, "verify-rerun")

    result = graph.invoke(Command(resume={"action": "approve"}), cfg)

    s1 = result["sections"]["s1"]
    assert s1["fix_rounds"] == 1 and "verification_failed" in s1["warnings"]
    assert s1["status"] == "no_info" and s1["raw_text"] == NO_INFO_TEXT
    assert world.prompts_by_kind["write"] == 4  # 3 sections + 1 re-write of s1
    assert "Focus on facts that the sources state explicitly." in s1["instructions"]
    assert result["status"] == "completed_with_warnings" and validate_report_json(result["report"]) == []


def test_a_failing_verifier_leaves_claims_unchecked_and_the_report_completes(make_deps_for, run_id):
    raw = "Sales reached 412,000 units in 2025 [S1]. There were 8,400 charging points [S3]."
    llm = FakeLLM(replies=[Exception, Exception])

    update = verify_node(make_state({"s1": raw}, PASSAGES, run_id), deps_for(make_deps_for, llm))

    section = update["sections"]["s1"]
    assert section["raw_text"] == raw and {c["verdict"] for c in section["claim_checks"]} == {"unchecked"}
    assert update["sources"]["S1"]["status"] == "unverified" and "verification_incomplete" in update["warnings"]
    assert validate_report_json(update["report"]) == []


def test_v1_skips_verification_and_v2_only_changes_sections_whose_text_changed(config):
    # One section at a time: with parallel sections the S# ids follow the order in which sections finish, which can
    # differ between two runs (the exported text cannot: display numbers follow the text).
    config = config.with_overrides(section_concurrency=1)
    v1_world, v2_world = World(), World()
    v2_world.verdicts = {"key players figure in report 1": "no"}
    results = {}
    for name, world, cfg in (("v1", v1_world, config.with_overrides(verify_enabled=False)), ("v2", v2_world, config)):
        graph = world.graph(cfg, MemorySaver())
        run = start_run(graph, cfg, f"verify-{name}")
        results[name] = graph.invoke(Command(resume={"action": "approve"}), run)

    assert "verify" not in v1_world.prompts_by_kind
    assert results["v1"]["report"]["verification"] == {"enabled": False}
    hashes = {name: {s: r["sections"][s]["content_hash"] for s in ("s1", "s2", "s3")} for name, r in results.items()}
    assert hashes["v1"]["s1"] == hashes["v2"]["s1"] and hashes["v1"]["s3"] == hashes["v2"]["s3"]
    assert hashes["v1"]["s2"] != hashes["v2"]["s2"]
    texts = {name: [s["text"] for s in r["report"]["sections"]] for name, r in results.items()}
    assert texts["v1"][0] == texts["v2"][0] and "key players figure in report 1 " not in texts["v2"][1]


def test_an_off_topic_claim_is_removed_without_re_citing_and_counted_apart(make_deps_for, run_id):
    raw = ("Sales reached 412,000 units in 2025 [S1]. Charging points numbered 8,400 [S3]. Sales were 412,000 "
           "units [S2].")  # fmt: skip
    seen: list[str] = []
    llm = verifier({"Charging points": "off_topic"}, seen)

    update = verify_node(make_state({"s1": raw}, PASSAGES, run_id), deps_for(make_deps_for, llm))

    assert "Charging points" not in update["sections"]["s1"]["raw_text"]
    assert update["verification"]["off_topic"] == 1 and update["verification"]["dropped"] == 0
    assert len(seen) == 1  # supported elsewhere is irrelevant: no re-citation call
    assert "Section goal: Title s1: g" in seen[0]
    assert validate_report_json(update["report"]) == []


# ---- Step 2: sections are checked at the same time ----


def _three_sections(run_id):
    raws = {
        "s1": "Sales reached 412,000 units in 2025 [S1]. There were 8,400 charging points [S3].",
        "s2": "Sales reached 412,000 units in 2025 [S2]. Prices fell sharply [S2].",
        "s3": "There were 8,400 charging points [S3]. Sales reached 412,000 units in 2025 [S1].",
    }
    passages = {sid: PASSAGES["s1"] for sid in raws}
    return make_state(raws, passages, run_id)


def test_checking_sections_at_the_same_time_gives_the_same_result_as_one_after_another(make_deps_for, run_id):
    rules = {"Prices fell": "no", "charging points": "partial"}
    one_by_one = verify_node(_three_sections(run_id), deps_for(make_deps_for, verifier(rules), section_concurrency=1))
    parallel = verify_node(_three_sections(run_id), deps_for(make_deps_for, verifier(rules), section_concurrency=3))
    for key in ("sections", "sources", "verification", "removed_sources", "warnings"):
        assert parallel[key] == one_by_one[key], key
    assert parallel["verification"]["partial"] >= 1  # the rules made a difference, so the comparison means something


def test_every_checking_call_is_counted_when_sections_run_at_the_same_time(make_deps_for, run_id):
    from app.llm.usage import track_usage

    llm = verifier({})
    with track_usage() as usage:  # what the graph wraps around every node
        verify_node(_three_sections(run_id), deps_for(make_deps_for, llm, section_concurrency=3))
    assert usage.as_metrics()["llm_calls"] == llm.calls == 3  # one per section, none lost in a worker thread


def _busy_then(llm: FakeLLM, times: int) -> list[int]:
    """`llm` refuses its first `times` calls like an AI service at its rate limit (the spare too), then answers."""
    calls = [0]
    respond = llm.responder

    def busy(messages):
        calls[0] += 1
        if calls[0] <= times:
            raise TimeoutError("rate limited, try again in 5 s")
        return respond(messages)

    llm.responder = busy
    return calls


def test_a_busy_verifier_is_asked_once_more_and_the_claims_get_checked(make_deps_for, run_id, clock):
    from app.agents.research.nodes.verify import VERIFY_RETRY_WAIT_S

    raw = "Sales reached 412,000 units in 2025 [S1]. There were 8,400 charging points [S3]."
    llm = verifier({})
    calls = _busy_then(llm, times=1)

    update = verify_node(make_state({"s1": raw}, PASSAGES, run_id), deps_for(make_deps_for, llm))

    assert calls[0] == 2 and 5.0 in clock.slept, "waits the 5 s the service asked for"
    assert VERIFY_RETRY_WAIT_S not in clock.slept
    assert {c["verdict"] for c in update["sections"]["s1"]["claim_checks"]} == {"yes"}
    assert update["verification"]["supported"] == 2
    assert validate_report_json(update["report"]) == []


def test_a_verifier_that_stays_busy_leaves_claims_unchecked_as_before(make_deps_for, run_id):
    raw = "Sales reached 412,000 units in 2025 [S1]. There were 8,400 charging points [S3]."
    llm = verifier({})
    calls = _busy_then(llm, times=99)

    update = verify_node(make_state({"s1": raw}, PASSAGES, run_id), deps_for(make_deps_for, llm))

    assert calls[0] == 2, "one more try only"
    assert {c["verdict"] for c in update["sections"]["s1"]["claim_checks"]} == {"unchecked"}
    assert "verification_incomplete" in update["warnings"]
    assert validate_report_json(update["report"]) == []


def test_no_second_check_when_the_run_is_out_of_time(make_deps_for, run_id, clock):
    raw = "Sales reached 412,000 units in 2025 [S1]. There were 8,400 charging points [S3]."
    llm = verifier({})
    calls = _busy_then(llm, times=99)
    deps = deps_for(make_deps_for, llm)
    busy = llm.responder

    def busy_and_out_of_time(messages):
        try:
            return busy(messages)
        except TimeoutError:
            clock.advance(deps.config.max_run_seconds + 1)  # the run's time runs out while the service is busy
            raise

    llm.responder = busy_and_out_of_time

    update = verify_node(make_state({"s1": raw}, PASSAGES, run_id), deps)

    assert calls[0] == 1, "no second try without time left"
    assert {c["verdict"] for c in update["sections"]["s1"]["claim_checks"]} == {"unchecked"}
