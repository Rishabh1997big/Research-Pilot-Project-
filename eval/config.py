"""E1 (B0): where the evaluation keeps its files, its default caps, and the two versions it compares.

Evaluation only READS the app: it never writes into data/, and its caches stay under eval/cache/ (git-ignored).
"""

from __future__ import annotations

from pathlib import Path

EVAL_DIR = Path(__file__).resolve().parent
ROOT = EVAL_DIR.parent
CACHE_DIR = EVAL_DIR / "cache"  # judge answers, link checks, page texts, research pages (git-ignored)
JUDGE_CACHE = CACHE_DIR / "judge"
URL_CACHE = CACHE_DIR / "urls"
RESEARCH_CACHE = CACHE_DIR / "research"  # pages and searches read by the frozen and evaluated research runs
RUNS_DIR = EVAL_DIR / "results" / "runs"  # one JSON file per evaluation run (kept in git)
TOPIC_REPORTS = EVAL_DIR / "fixtures" / "topic_reports"  # E2: one frozen report per test topic

# Default caps for real runs (free tiers: about 1000 Groq and 500 Gemini calls a day, shared with the app).
MAX_JUDGE_CALLS = 300
JUDGE_RPM = 20

# The two versions the evaluation compares (RA17): v1 writes without the self-check, v2 with it. Both read the
# pages saved in RESEARCH_CACHE only (readonly), so they see the same web.
VERSIONS: dict[str, dict] = {
    "v1": {"verify_enabled": False, "version_tag": "v1"},
    "v2": {"verify_enabled": True, "version_tag": "v2"},
}
SHARED_RESEARCH_SETTINGS = {"kb_mode": "off", "cache_dir": str(RESEARCH_CACHE), "cache_mode": "readonly"}


def version_config(version: str) -> dict:
    """The research settings of one version, plus the settings both share."""
    if version not in VERSIONS:
        raise ValueError(f"unknown version {version!r}; choose one of {', '.join(VERSIONS)}")
    return {**VERSIONS[version], **SHARED_RESEARCH_SETTINGS}
