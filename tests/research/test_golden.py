"""RA19: golden tests. A complete fake run's exported JSON must equal the committed golden file.

Refresh the golden files after an intended change:  UPDATE_GOLDEN=1 uv run pytest tests/research/test_golden.py
"""

import json
import os
from pathlib import Path

import pytest

from tests.research.scenarios import basic_report

GOLDEN = Path(__file__).parent / "golden"


@pytest.mark.parametrize(("name", "change"), [("report_basic.json", False), ("report_change.json", True)])
def test_the_exported_report_matches_the_golden_file(name, change):
    report = basic_report(change=change)
    path = GOLDEN / name

    if os.environ.get("UPDATE_GOLDEN") == "1" or not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    assert report == json.loads(path.read_text(encoding="utf-8"))


def test_the_change_golden_differs_only_in_the_changed_section():
    before = json.loads((GOLDEN / "report_basic.json").read_text(encoding="utf-8"))
    after = json.loads((GOLDEN / "report_change.json").read_text(encoding="utf-8"))

    hashes = [
        (b["content_hash"] == a["content_hash"]) for b, a in zip(before["sections"], after["sections"], strict=True)
    ]
    assert hashes == [True, False, True]
    assert after["version"] == before["version"] + 1
