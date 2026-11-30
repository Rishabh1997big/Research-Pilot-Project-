"""D1 (A0): the analysis output format. The web app reads it; field meanings and an example are in docs/ANALYSIS.md.

Every statement points to the report it is about (rule R2): section ids like "s3" and numeric source ids from the
report's `sources`. The models check the limits below; later tasks check that the ids really exist in the report.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, model_validator

ANALYSIS_SCHEMA_VERSION = 1

MAX_JUSTIFICATION_CHARS = 240
MAX_RECOMMENDATION_CHARS = 300

Label = Literal["positive", "neutral", "negative", "mixed", "insufficient"]
RecommendationKind = Literal["takeaway", "opportunity", "risk", "next_step"]


class SectionSentiment(BaseModel):
    """The sentiment of one report section (or of the whole report, with section_id "overall")."""

    section_id: str
    label: Label
    confidence: float = Field(ge=0.0, le=1.0)  # from the judge; "insufficient" -> 0
    justification: str = Field(max_length=MAX_JUSTIFICATION_CHARS)  # plain English
    evidence_source_ids: list[int] = Field(default_factory=list)  # may be empty for neutral


class SourceSentiment(BaseModel):
    """How one source of the report is used: the tone of the sentences that cite it."""

    source_id: int
    label: Label
    justification: str = Field(max_length=MAX_JUSTIFICATION_CHARS)
    section_ids: list[str] = Field(default_factory=list)  # where this source is cited


class Recommendation(BaseModel):
    """A takeaway, opportunity, risk or next step, always linked to the report sections it comes from."""

    kind: RecommendationKind
    text: str = Field(max_length=MAX_RECOMMENDATION_CHARS)
    section_ids: list[str] = Field(min_length=1)  # never empty (R2: no link, no recommendation)
    source_ids: list[int] = Field(default_factory=list)  # may be empty only for next_step

    @model_validator(mode="after")
    def _sources_unless_next_step(self) -> Recommendation:
        if not self.source_ids and self.kind != "next_step":
            raise ValueError(f"a {self.kind} needs at least one source id (only a next_step may have none)")
        return self


class Analysis(BaseModel):
    """The full analysis of one report version."""

    report_id: str
    report_version: int | None
    report_hash: str  # sha256 of the report's sections' text, to detect a stale analysis
    overall: SectionSentiment  # section_id = "overall"
    sections: list[SectionSentiment]
    sources: list[SourceSentiment]
    recommendations: list[Recommendation]
    warnings: list[str]
    model: str  # judge/analysis model name
    created_at: str
