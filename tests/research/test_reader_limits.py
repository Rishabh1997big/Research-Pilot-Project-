"""Audit fixes in the page reader: a deadline that covers the whole body, and decompression with an output limit."""

import gzip

import httpx
import pytest

from app.tools.reader import BodyTimeout, BodyTooLarge, UnsupportedEncoding, read_limited
from tests.research.fakes import FakeClock


def streamed(chunks, headers=None, clock=None, per_chunk=0.0):
    def body():
        for chunk in chunks:
            if clock is not None:
                clock.advance(per_chunk)
            yield chunk

    def handler(request):
        return httpx.Response(200, headers=headers or {}, content=body())

    client = httpx.Client(transport=httpx.MockTransport(handler))
    return client.send(client.build_request("GET", "https://a.example.org/"), stream=True)


def test_a_server_that_drips_bytes_hits_the_page_deadline():
    clock = FakeClock()
    response = streamed([b"x" * 10] * 100, clock=clock, per_chunk=1.0)  # 10 bytes a second
    with pytest.raises(BodyTimeout):
        read_limited(response, 2_000_000, clock.monotonic() + 10, clock)


def test_a_gzip_bomb_stops_at_the_size_limit_without_inflating_it_all():
    bomb = gzip.compress(b"\0" * 50_000_000)  # 50 MB of zeros in about 50 KB
    response = streamed([bomb[i : i + 65536] for i in range(0, len(bomb), 65536)], {"content-encoding": "gzip"})
    with pytest.raises(BodyTooLarge):
        read_limited(response, 2_000_000, 1e12, FakeClock())


def test_normal_gzip_and_plain_bodies_are_read():
    text = b"<html><body><p>Hello</p></body></html>"
    assert read_limited(streamed([gzip.compress(text)], {"content-encoding": "gzip"}), 1000, 1e12, FakeClock()) == text
    assert read_limited(streamed([text[:10], text[10:]]), 1000, 1e12, FakeClock()) == text


def test_an_unknown_or_broken_encoding_is_refused():
    with pytest.raises(UnsupportedEncoding):
        read_limited(streamed([b"abc"], {"content-encoding": "br"}), 1000, 1e12, FakeClock())
    with pytest.raises(UnsupportedEncoding):
        read_limited(streamed([b"not gzip at all"], {"content-encoding": "gzip"}), 1000, 1e12, FakeClock())


def test_windows_1252_pages_keep_their_quotes():
    from app.tools.reader import _html_text

    body = ("<html><head><meta charset='windows-1252'><title>T</title></head><body><article><p>"
            + "The minister said “prices will fall” by 2026. " * 20
            + "</p></article></body></html>").encode("cp1252")  # fmt: skip
    _, text, _ = _html_text(body, "https://a.example.org/")
    assert "“prices will fall”" in text and "�" not in text


def test_a_response_from_a_private_peer_address_is_not_trusted():
    from app.tools.netsafe import connected_to_public_address

    class Stream:
        def __init__(self, addr):
            self.addr = addr

        def get_extra_info(self, name):
            return self.addr if name == "server_addr" else None

    class Response:
        def __init__(self, addr):
            self.extensions = {"network_stream": Stream(addr)}

    assert connected_to_public_address(Response(("93.184.216.34", 443)))
    assert not connected_to_public_address(Response(("127.0.0.1", 80)))  # DNS rebinding to localhost
    assert not connected_to_public_address(Response(("169.254.169.254", 80)))  # cloud metadata
    assert not connected_to_public_address(Response(("::ffff:10.0.0.1", 80)))
    assert connected_to_public_address(object())  # test transports have no network stream


def test_a_malformed_search_hit_is_skipped_not_fatal():
    from app.agents.research.config import ResearchConfig
    from app.agents.research.schemas import SearchHit
    from app.tools.search import filter_hits

    hits = [SearchHit(url="http://example.com:99999/", rank=1), SearchHit(url="http://[bad/", rank=2),
            SearchHit(url="https://ok.example.org/a", rank=3)]  # fmt: skip
    assert [h.url for h in filter_hits(hits, ResearchConfig())] == ["https://ok.example.org/a"]


def test_ipv6_hosts_keep_their_brackets_and_www_is_kept_for_display():
    from app.tools.search import canonical_url

    assert canonical_url("http://[2606:4700::1]:8080/x") == "http://[2606:4700::1]:8080/x"
    assert canonical_url("https://www.Example.org/a/?utm_source=t") == "https://example.org/a"
    assert canonical_url("https://www.Example.org/a/?utm_source=t", keep_www=True) == "https://www.example.org/a"
