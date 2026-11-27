"""Ready-made LLM replies for the scripted FakeLLM."""

from __future__ import annotations

TOPICS = ("Market size", "Key players", "Charging network", "Policy and subsidies", "Outlook", "Battery costs")


def triage(verdict: str = "ok", clean_topic: str = "Electric scooters in Testland", **extra) -> dict:
    return {"verdict": verdict, "reason": "", "suggestions": [], "time_sensitive": False, "clean_topic": clean_topic,
            **extra}  # fmt: skip


def plan(n: int = 3, titles: list[str] | None = None, title: str = "Electric scooters in Testland") -> dict:
    titles = titles or [TOPICS[i % len(TOPICS)] + ("" if i < len(TOPICS) else f" {i}") for i in range(n)]
    return {
        "title": title,
        "sections": [
            {"title": t, "goal": f"What should a reader know about {t.lower()}?", "subtopics": ["first", "second"]}
            for t in titles
        ],
    }


def queries(*items: str) -> dict:
    return {"queries": list(items)}


def sentence(text: str, *source_ids: str, is_claim: bool = True) -> dict:
    return {"text": text, "source_ids": list(source_ids), "is_claim": is_claim}


def written(*paragraphs: list[dict]) -> dict:
    return {"paragraphs": [list(p) for p in paragraphs]}
