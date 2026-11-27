"""The reader on real, stable pages. Skipped by default; run with:  uv run pytest -m live

Wikipedia is tested only when READER_CONTACT is set: it answers 403 to readers without a contact.
"""

import pytest

from app.config import settings
from app.tools.reader import HttpFetcher

pytestmark = pytest.mark.live


def test_reads_a_real_page(config):
    page = HttpFetcher(config).fetch("https://docs.python.org/3/tutorial/introduction.html")

    assert page.status == "ok", page.reason
    assert len(page.text) > 2000 and "python" in page.text.lower()


def test_reads_wikipedia_when_a_contact_is_set(config):
    if not settings.reader_contact.strip():
        pytest.skip("READER_CONTACT is empty in .env; Wikipedia blocks readers without a contact")

    page = HttpFetcher(config).fetch("https://en.wikipedia.org/wiki/Electric_vehicle")

    assert page.status == "ok", page.reason
    assert len(page.text) > 5000
