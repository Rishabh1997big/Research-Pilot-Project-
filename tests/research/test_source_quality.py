import pytest

from app.agents.research.config import ResearchConfig
from app.agents.research.schemas import SearchHit
from app.tools.search import filter_hits
from app.tools.source_quality import HIGH, LOW, NEUTRAL, quality_tier


@pytest.mark.parametrize(
    ("url", "tier"),
    [
        ("https://www.who.int/news/item/1", HIGH),
        ("https://data.worldbank.org/indicator", HIGH),
        ("https://pib.gov.in/PressRelease", HIGH),
        ("https://meity.nic.in/content", HIGH),
        ("https://www.ox.ac.uk/research", HIGH),
        ("https://news.mit.edu/2025/x", HIGH),
        ("https://en.wikipedia.org/wiki/Battery", HIGH),
        ("https://www.reuters.com/business/x", HIGH),
        ("https://somebrand-ev.com/blog/post", NEUTRAL),
        ("https://diyguru.org/guide/x", NEUTRAL),
        ("https://xyz.blogspot.com/2024/post", LOW),
        ("https://www.quora.com/What-is-x", LOW),
        ("https://medium.com/@someone/x", LOW),
        ("https://www.academia.edu/123/x", LOW),  # an .edu host, but user uploads: the low list wins
        ("not a url", LOW),
    ],
)
def test_quality_tier(url, tier):
    assert quality_tier(url) == tier


def test_config_lists_override_the_built_in_ones():
    assert quality_tier("https://reuters.com/x", low="reuters.com") == LOW
    assert quality_tier("https://my-trusted-lab.org/x", trusted="my-trusted-lab.org") == HIGH
    assert quality_tier("https://sub.my-trusted-lab.org/x", trusted=" www.My-Trusted-Lab.org , other.org") == HIGH


def test_trusted_hits_move_up_and_weak_hits_move_down_but_none_is_removed():
    config = ResearchConfig()
    hits = [
        SearchHit(url="https://seo-blog.example/a", rank=1),
        SearchHit(url="https://x.blogspot.com/b", rank=2),
        SearchHit(url="https://another.example/c", rank=3),
        SearchHit(url="https://www.iea.org/reports/d", rank=4),
    ]
    urls = [h.url for h in filter_hits(hits, config)]
    assert urls[0] == "https://www.iea.org/reports/d"  # 4 - 3 = 1, ties broken by the original rank
    assert urls[-1] == "https://x.blogspot.com/b"  # 2 + 3 = 5
    assert len(urls) == 4


def test_ranking_by_quality_can_be_switched_off():
    config = ResearchConfig().with_overrides(rank_by_source_quality=False)
    hits = [SearchHit(url="https://seo-blog.example/a", rank=1), SearchHit(url="https://www.iea.org/d", rank=4)]
    assert [h.rank for h in filter_hits(hits, config)] == [1, 4]
