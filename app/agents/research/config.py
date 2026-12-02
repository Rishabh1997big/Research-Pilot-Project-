"""RA1: settings of the research agent (spec section 3.2).

    from app.agents.research.config import ResearchConfig

    config = ResearchConfig.from_env()                  # RA_<FIELD> environment variables and .env
    v1 = config.with_overrides(verify_enabled=False)    # a copy, e.g. for the v1/v2 evaluation

Every field can be set with an environment variable named RA_ plus the field name in capitals, e.g.
RA_MAX_SECTIONS=6 or RA_VERIFY_ENABLED=false. Invalid values raise ValueError with a clear message.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

from pydantic import Field, ValidationError, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.config import ROOT_DIR

# frozen: like readonly, and a page or search that is not in the cache is a miss, never fetched or searched live
# (the v1/v2 evaluation: both versions see exactly the same web; app/tools/cache.py)
CacheMode = Literal["readwrite", "readonly", "frozen", "off"]
KbMode = Literal["off", "inprocess", "http"]


class ResearchConfig(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="RA_", env_file=ROOT_DIR / ".env", env_file_encoding="utf-8", extra="ignore", frozen=True
    )

    # topic and outline
    min_topic_chars: int = 3
    max_topic_chars: int = 300
    min_sections: int = 3
    max_sections: int = 8
    target_sections: int = 5
    max_total_sections: int = 12

    # search and reading
    queries_per_section: int = 3
    results_per_query: int = 8
    max_urls_per_domain_section: int = 2
    max_domain_share_report: float = 0.4
    max_pages_per_section: int = 6
    target_sources_per_section: int = 3
    min_sources_per_section: int = 1
    # B3: a section with fewer sources than this after a round uses its next round (if any) before writing
    enough_sources_per_section: int = 2
    max_search_rounds: int = 2
    passages_per_page: int = 4
    passage_max_chars: int = 1200
    # Phase 2: a cross-encoder re-scores BM25's candidate passages against the section's title and goal ("" = off)
    passage_rerank_model: str = "cross-encoder/ms-marco-MiniLM-L-6-v2"
    passage_min_score: float = 0.01  # a passage scoring below this (0 to 1) does not answer the section's goal
    # B6: the cross-encoder was trained on search queries, so the section's goal ("This section examines ...") scored
    # nearly every paragraph under passage_min_score (29 of 36 pages gave nothing). A passage is also kept when it
    # scores at least this against the section's title, subtopics and queries (measured on real pages: junk is lower).
    passage_query_min_score: float = 0.35
    rank_by_source_quality: bool = True  # move trusted sites up and weak sites down (tools/source_quality.py)
    trusted_domains: str = ""  # extra comma-separated domains to trust
    low_quality_domains: str = ""  # extra comma-separated domains to rank last

    # writing
    section_words: int = 220
    expand_factor: float = 1.8
    max_section_words: int = 600

    # reader
    page_timeout_s: float = 10
    page_max_bytes: int = 2_000_000
    page_max_pdf_pages: int = 15
    domain_delay_s: float = 1.0
    respect_robots: bool = True
    cache_mode: CacheMode = "readwrite"
    cache_dir: Path = Path("data/research_cache")
    cache_ttl_hours: float = 24

    # parallelism and budgets
    section_concurrency: int = 3
    # Step 2: while the outline waits for approval, each section's first search round runs in the background
    # (prefetch.py); approved, unchanged sections start with their queries, hits and pages ready.
    prefetch_during_outline: bool = True
    fetch_concurrency: int = 4
    max_concurrent_runs: int = 2
    max_total_searches: int = 40
    max_total_fetches: int = 80
    max_llm_calls: int = 150
    max_run_seconds: float = 600
    llm_rpm: int = 0

    # verification, human in the loop, delivery, labels
    verify_enabled: bool = True
    verify_url_timeout_s: float = 8
    max_fix_rounds: int = 1
    confirm_changes: bool = True
    max_outline_revisions: int = 3
    max_change_requests: int = 10
    kb_mode: KbMode = "off"
    version_tag: str = "dev"
    languages: str = "en"

    # Named elsewhere in the spec (RA2, RA7, RA14, RA16), not in the 3.2 table
    checkpoint_db: Path = Path("data/research_checkpoints.sqlite")
    runs_db: Path = Path("data/research_runs.sqlite")
    kb_url: str = ""
    kb_api_key: str = Field("", repr=False)
    # Model per role, "provider/model" (e.g. "groq/openai/gpt-oss-20b"); empty means the default LLM of app.llm
    llm_default: str = ""
    llm_planner: str = ""
    llm_writer: str = ""
    llm_verifier: str = ""
    llm_cheap: str = ""

    @classmethod
    def from_env(cls) -> ResearchConfig:
        try:
            return cls()
        except ValidationError as exc:
            raise ValueError(_first_problem(exc)) from exc

    def with_overrides(self, **overrides: Any) -> ResearchConfig:
        """A validated copy with some fields changed. Unknown names raise ValueError (a typo must not be ignored)."""
        unknown = sorted(set(overrides) - set(type(self).model_fields))
        if unknown:
            raise ValueError(f"Unknown ResearchConfig field(s): {', '.join(unknown)}")
        try:
            return type(self).model_validate({**self.model_dump(), **overrides})
        except ValidationError as exc:
            raise ValueError(_first_problem(exc)) from exc

    @field_validator("cache_dir", "checkpoint_db", "runs_db")
    @classmethod
    def _relative_to_project_root(cls, value: Path) -> Path:
        return value if value.is_absolute() else ROOT_DIR / value

    @model_validator(mode="after")
    def _check(self) -> ResearchConfig:
        problems: list[str] = []
        if not 1 <= self.min_topic_chars < self.max_topic_chars:
            problems.append("need 1 <= min_topic_chars < max_topic_chars")
        if not 1 <= self.min_sections <= self.target_sections <= self.max_sections <= self.max_total_sections:
            problems.append("need 1 <= min_sections <= target_sections <= max_sections <= max_total_sections")
        positive = (
            "queries_per_section results_per_query max_urls_per_domain_section max_pages_per_section "
            "target_sources_per_section min_sources_per_section max_search_rounds passages_per_page "
            "passage_max_chars section_words max_section_words page_timeout_s page_max_bytes page_max_pdf_pages "
            "section_concurrency fetch_concurrency max_concurrent_runs max_total_searches max_total_fetches "
            "max_llm_calls max_run_seconds verify_url_timeout_s max_change_requests"
        ).split()
        problems += [f"{name} must be positive" for name in positive if getattr(self, name) <= 0]
        non_negative = "domain_delay_s cache_ttl_hours llm_rpm max_fix_rounds max_outline_revisions".split()
        problems += [f"{name} must not be negative" for name in non_negative if getattr(self, name) < 0]
        if not 0 <= self.passage_min_score < 1:
            problems.append("passage_min_score must be in [0, 1)")
        if not 0 <= self.passage_query_min_score <= 1:
            problems.append("passage_query_min_score must be in [0, 1]")
        if not 0 < self.max_domain_share_report <= 1:
            problems.append("max_domain_share_report must be in (0, 1]")
        if self.expand_factor < 1:
            problems.append("expand_factor must be at least 1")
        if self.kb_mode == "http" and not self.kb_url.strip():
            problems.append("kb_mode is http, so kb_url (RA_KB_URL) must be set")
        if problems:
            raise ValueError("Invalid research config: " + "; ".join(problems))
        return self


def _first_problem(exc: ValidationError) -> str:
    error = exc.errors()[0]
    where = ".".join(str(part) for part in error["loc"]) or "config"
    return f"Invalid research config ({where}): {error['msg']}"
