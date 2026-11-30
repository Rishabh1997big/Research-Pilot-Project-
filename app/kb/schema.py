"""The report the knowledge base ingests: the research agent's exported report JSON (Report Contract Freeze, spec 3.6).

Unknown keys are ignored (never "forbid extras"): the research export may add optional fields such as version,
warnings, metrics, domain or accessed_at without breaking the chatbot.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

REPORT_ID_PATTERN = r"^[A-Za-z0-9_-]{1,64}$"


class ReportSection(BaseModel):
    model_config = ConfigDict(extra="ignore")

    section_id: str  # "s1", "s2"...
    index: int  # 1-based display order
    title: str
    text: str = Field(min_length=1)  # numeric citation markers: [1], [2][3]


class ReportSource(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: int = Field(ge=1)  # the n of [n]
    url: str
    title: str
    status: Literal["verified", "unverified", "broken"]


class Report(BaseModel):
    model_config = ConfigDict(extra="ignore")

    report_id: str = Field(pattern=REPORT_ID_PATTERN)
    title: str = Field(min_length=1)
    topic: str = ""
    sections: list[ReportSection] = Field(min_length=1)
    sources: list[ReportSource] = []
    updated_at: str = ""
