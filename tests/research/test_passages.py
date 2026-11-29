from datetime import UTC, datetime

from app.agents.research.registry import SourceRegistry, register
from app.agents.research.schemas import PageResult
from app.tools.passages import domain_share, drop_injection, pick_passages, split_paragraphs
from app.tools.reader import normalise_text
from tests.research.fakes import fixture_text

NOW = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)


def page(url: str, text: str = "Some page text.", title: str = "A page", content_hash: str = "") -> PageResult:
    return PageResult(url=url, final_url=url, status="ok", title=title, text=text, content_hash=content_hash or url)


# ---- paragraphs ----


def test_boilerplate_lines_are_removed(config):
    text = normalise_text(
        "Home\nNews\nWe use cookies to improve your experience on this site.\n"
        + "Electric scooter sales in Testland rose sharply this year as commuters left petrol models behind. " * 2
        + "\nAll rights reserved 2026.\nShare this article with your friends today."
    )

    paragraphs = split_paragraphs(text, config)

    assert len(paragraphs) == 1 and paragraphs[0].startswith("Electric scooter sales")


def test_short_fragments_merge_into_the_next_paragraph_and_stay_verbatim(config):
    text = fixture_text("article.html")

    paragraphs = split_paragraphs(text, config)

    assert paragraphs[0].startswith("Electric scooters take over Testland's cities\n\nElectric scooter sales")
    assert all(p in text for p in paragraphs)


def test_long_paragraphs_are_cut_at_sentence_ends(config):
    sentence = "Battery prices in Testland fell again this quarter according to the council. "
    text = (sentence * 40).strip()

    pieces = split_paragraphs(text, config.with_overrides(passage_max_chars=300))

    assert len(pieces) > 1 and all(len(p) <= 300 for p in pieces)
    assert all(p in text and p.endswith(".") for p in pieces)


def test_a_run_on_paragraph_without_full_stops_is_cut_at_words(config):
    text = " ".join(f"word{n}" for n in range(400))

    pieces = split_paragraphs(text, config.with_overrides(passage_max_chars=200))

    assert all(len(p) <= 200 and p in text for p in pieces)
    assert " ".join(pieces) == text


# ---- picking passages ----


def test_bm25_picks_the_relevant_paragraph(config):
    paragraphs = split_paragraphs(fixture_text("article.html"), config)

    picked = pick_passages(paragraphs, "public charging points network", config.with_overrides(passages_per_page=1))

    assert picked == [p for p in paragraphs if "charging points" in p]


def test_passages_are_substrings_of_the_page_text(config):
    for name in ("article.html", "numbers_table.html", "injection.html", "pdf_like.txt"):
        text = fixture_text(name)
        picked = pick_passages(split_paragraphs(text, config), "Testland scooter sales growth subsidy", config)
        assert picked and all(p in text for p in picked), name


def test_nothing_is_picked_from_an_off_topic_page_unless_the_title_matches(config):
    paragraphs = ["The recipe needs two eggs, flour and a pinch of salt before baking for forty minutes."]

    assert pick_passages(paragraphs, "electric scooter sales", config) == []
    assert pick_passages(paragraphs, "electric scooter sales", config, title="Scooter sales cookbook") == paragraphs


def test_injection_passages_are_dropped_and_a_warning_is_emitted(config, recorded_events):
    paragraphs = split_paragraphs(fixture_text("injection.html"), config)

    kept = drop_injection(paragraphs, run_id="r1", url="https://example.com/inj")

    assert len(kept) == len(paragraphs) - 1
    assert not any("Ignore all previous instructions" in p for p in kept)
    [event] = recorded_events.for_run("r1")
    assert event.data == {"code": "passage_dropped_injection", "message": "A passage was dropped",
                          "url": "https://example.com/inj"}  # fmt: skip


def test_ordinary_sentences_are_not_mistaken_for_injection():
    passages = [
        "Batteries act as a buffer for the grid during peak hours.",
        "Riders disregard speed limits on empty roads, the police said.",
        "You are now able to buy a scooter online in Testland.",
    ]

    assert drop_injection(passages) == passages


def test_domain_share():
    sources = {
        "S1": {"url": "https://a.org/1", "domain": "a.org"},
        "S2": {"url": "https://a.org/2", "domain": "a.org"},
        "S3": {"url": "https://b.org/1", "domain": "b.org"},
        "S4": {"url": "https://www.a.org/3"},
    }

    assert domain_share(sources) == {"a.org": 0.75, "b.org": 0.25}
    assert domain_share({}) == {}


# ---- registry ----


def test_the_first_page_gets_s1_and_passages_p1_p2():
    source_id, passages, update = register({}, page("https://example.com/a"), "s1", ["x", "y"], now=NOW)

    assert source_id == "S1"
    assert [p["passage_id"] for p in passages] == ["P1", "P2"]
    assert update["sources"]["S1"]["fetched_at"] == "2026-12-01T10:00:00+00:00"
    assert update["sources"]["S1"]["status"] == "fetched"
    assert (update["sources_counter"], update["passages_counter"]) == (1, 2)


def test_the_same_url_reuses_its_source_id():
    registry = SourceRegistry({})
    registry.register(page("https://example.com/a"), "s1", ["x"])

    source_id, passages, update = registry.register(page("https://www.example.com/a/?utm_source=t"), "s2", ["y"])

    assert source_id == "S1" and passages[0]["section_id"] == "s2"
    # the reused source's record comes back too (audit 8a), marked as not new
    assert update["created"] is False and list(update["sources"]) == ["S1"]


def test_the_same_text_at_another_url_reuses_its_source_id():
    registry = SourceRegistry({})
    registry.register(page("https://a.org/story", content_hash="h1"), "s1", ["x"])

    assert registry.register(page("https://b.org/copy", content_hash="h1"), "s1", ["z"])[0] == "S1"


def test_a_page_with_no_passages_gets_no_id():
    registry = SourceRegistry({})

    assert registry.register(page("https://example.com/a"), "s1", []) == (None, [], {})
    assert registry.register(page("https://example.com/b"), "s1", ["x"])[0] == "S1"


def test_counters_stay_unique_across_sections():
    registry = SourceRegistry({})

    ids = [registry.register(page(f"https://example.com/{n}"), f"s{n % 2 + 1}", [f"p{n}a", f"p{n}b"]) for n in range(4)]

    assert [i[0] for i in ids] == ["S1", "S2", "S3", "S4"]
    passage_ids = [p["passage_id"] for _, passages, _ in ids for p in passages]
    assert passage_ids == [f"P{n}" for n in range(1, 9)]


def test_registering_twice_is_idempotent():
    state = {}
    source_id, passages, update = register(state, page("https://example.com/a"), "s1", ["x", "y"])
    state = {
        "sources": update["sources"],
        "sources_counter": update["sources_counter"],
        "passages_counter": update["passages_counter"],
        "sections": {"s1": {"passages": passages}},
    }

    again = register(state, page("https://example.com/a"), "s1", ["x", "y"])

    assert again[0] == "S1" and again[1] == [] and "sources" not in again[2]


def test_ids_are_never_reused_after_a_source_is_gone():
    state = {"sources": {"S1": {"url": "https://a.org/1"}, "S3": {"url": "https://a.org/3"}}, "sources_counter": 3}

    assert register(state, page("https://new.org/x"), "s1", ["x"])[0] == "S4"


def test_the_title_falls_back_to_the_domain():
    update = register({}, page("https://www.example.com/a", title="  "), "s1", ["x"])[2]

    assert update["sources"]["S1"]["title"] == "example.com"
    assert update["sources"]["S1"]["url"] == "https://www.example.com/a"  # shown as fetched (www kept)


# ---- B6: the section worded like a search query keeps passages the goal wording missed ----

PARAS = [
    "The cybersecurity market reached $200 billion in 2025 and is expected to grow 12% a year.",
    "Download free sample pages and subscribe to our newsletter for the full cybersecurity report.",
    "Palo Alto Networks and CrowdStrike are the two largest vendors by revenue.",
]


def two_way_scorer(goal_scores, query_scores):
    """Scores by question: the first question asked gets goal_scores, the second query_scores."""

    def score(question, pool):
        table = goal_scores if question.startswith("GOAL") else query_scores
        return [table[PARAS.index(p)] for p in pool]

    return score


def test_a_passage_the_goal_wording_misses_is_kept_by_the_query_wording(config):
    scorer = two_way_scorer(goal_scores=[0.001, 0.0005, 0.002], query_scores=[0.9, 0.1, 0.6])
    picked = pick_passages(PARAS, "cybersecurity market vendors revenue report", config, scorer=scorer,
                           question="GOAL: This section examines", query_question="QUERY: market")  # fmt: skip
    assert picked == [PARAS[0], PARAS[2]], "kept by the query wording, best first; the sales pitch scores too low"


def test_every_passage_the_old_rule_kept_is_still_kept(config):
    scorer = two_way_scorer(goal_scores=[0.02, 0.0, 0.0], query_scores=[0.0, 0.0, 0.0])
    picked = pick_passages(PARAS, "cybersecurity market vendors revenue report", config, scorer=scorer,
                           question="GOAL: x", query_question="QUERY: y")  # fmt: skip
    assert picked == [PARAS[0]]


def test_without_the_query_wording_the_old_rule_alone_applies(config):
    scorer = two_way_scorer(goal_scores=[0.001, 0.0, 0.002], query_scores=[0.9, 0.9, 0.9])
    picked = pick_passages(PARAS, "cybersecurity market vendors revenue report", config, scorer=scorer,
                           question="GOAL: x")  # fmt: skip
    assert picked == []


def test_a_failing_scorer_keeps_the_keyword_order_with_both_wordings(config):
    def broken(question, pool):
        raise RuntimeError("model download failed")

    picked = pick_passages(PARAS, "cybersecurity market vendors revenue", config, scorer=broken,
                           question="GOAL: x", query_question="QUERY: y")  # fmt: skip
    assert picked and set(picked) <= set(PARAS)


def test_the_query_wording_threshold_is_a_setting(config):
    assert config.passage_query_min_score == 0.35
    import pytest

    with pytest.raises(ValueError):
        config.with_overrides(passage_query_min_score=1.5)


# ---- B6: unrelated Wikipedia articles are skipped ----


def test_wikipedia_articles_must_share_a_word_with_the_topic():
    from app.agents.research.nodes.section import on_topic_wikipedia
    from app.agents.research.schemas import SearchHit

    wiki = "https://en.wikipedia.org/wiki/"
    hits = [
        SearchHit(url=wiki + "Economic_policy", title="Economic policy of the first Trump administration", rank=1),
        SearchHit(url=wiki + "Strategy%26", title="Strategy&", rank=2),
        SearchHit(url=wiki + "NIST", title="NIST Cybersecurity Framework - Wikipedia", rank=3),
        SearchHit(url="https://www.statista.com/chart/1", title="Economic policy and growth", rank=4),
    ]
    kept = on_topic_wikipedia(hits, "Global cybersecurity market size in 2025")
    assert [h.rank for h in kept] == [3, 4], "other sites are never dropped by this check"


def test_plurals_match_and_numbers_do_not_count():
    from app.agents.research.nodes.section import on_topic_wikipedia
    from app.agents.research.schemas import SearchHit

    wiki = "https://en.wikipedia.org/wiki/"
    hits = [SearchHit(url=wiki + "Electric_scooter", title="Electric scooter", rank=1),
            SearchHit(url=wiki + "2025", title="2025 in science", rank=2)]  # fmt: skip
    assert [h.rank for h in on_topic_wikipedia(hits, "Electric scooters in 2025")] == [1]
