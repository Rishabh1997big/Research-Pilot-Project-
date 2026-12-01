"""E1 (B0): where evaluation keeps its files, the default limits for real runs, and the two versions compared.

    from eval.config import RESULTS_DIR, version_config

    overrides = version_config("v2", cache_mode="readonly")   # pass to run_research_sync(topic, overrides)

Evaluation files stay apart from the app's: caches under eval/cache/ (git-ignored), results under eval/results/.
Nothing here writes into data/.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

EVAL_DIR = Path(__file__).resolve().parent
CACHE_DIR = EVAL_DIR / "cache"
JUDGE_CACHE_DIR = CACHE_DIR / "judge"  # judge answers, one file per input hash
RESEARCH_CACHE_DIR = CACHE_DIR / "research"  # the research agent's saved searches and pages for evaluation runs
RESULTS_DIR = EVAL_DIR / "results"

# Free AI limits are small and the app uses the same keys: a real run stops cleanly at the cap and can resume.
DEFAULT_MAX_LLM_CALLS = 200  # judge calls per run
DEFAULT_CALLS_PER_MINUTE = 10  # pacing between judge calls; 0 = no pacing (20 hit Gemini's free-tier limit with RAGAS)

# The two versions compared (run_research_sync config overrides).
VERSIONS: dict[str, dict[str, Any]] = {
    "v1": {"verify_enabled": False, "version_tag": "v1"},  # research agent without the verifier
    "v2": {"verify_enabled": True, "version_tag": "v2"},  # with the verifier
}
CACHE_MODES = ("readwrite", "readonly", "off")


def version_config(tag: str, cache_mode: str | None = None, cache_dir: Path | str | None = None) -> dict[str, Any]:
    """The research config overrides for a version, optionally with a cache. "readonly" makes a run read only the
    saved search results and pages, so both versions see exactly the same material."""
    if tag not in VERSIONS:
        raise ValueError(f"Unknown version {tag!r}; versions are {', '.join(VERSIONS)}")
    overrides = dict(VERSIONS[tag])
    if cache_mode is not None:
        if cache_mode not in CACHE_MODES:
            raise ValueError(f"Unknown cache mode {cache_mode!r}; modes are {', '.join(CACHE_MODES)}")
        overrides["cache_mode"] = cache_mode
        overrides["cache_dir"] = str(cache_dir or RESEARCH_CACHE_DIR)
    return overrides
