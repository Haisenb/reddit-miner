"""Thread mode: every accepted form of a Reddit post address. No network."""

from __future__ import annotations

import httpx
import pytest

from reddit_miner import thread_url
from reddit_miner.thread_url import ThreadRef, ThreadUrlError, parse, resolve

EXAMPLE = "https://www.reddit.com/r/NooTopics/comments/1xyclzk/thoughts_on_top_tier_nootropic_stack_by_donovanrx/"

CASES = [
    (EXAMPLE, ThreadRef("1xyclzk", "nootopics")),
    ("https://www.reddit.com/r/NooTopics/comments/1xyclzk/", ThreadRef("1xyclzk", "nootopics")),
    ("https://www.reddit.com/r/NooTopics/comments/1xyclzk", ThreadRef("1xyclzk", "nootopics")),
    ("http://reddit.com/r/NooTopics/comments/1xyclzk/x/", ThreadRef("1xyclzk", "nootopics")),
    ("reddit.com/r/NooTopics/comments/1xyclzk/x/", ThreadRef("1xyclzk", "nootopics")),
    ("www.reddit.com/r/NooTopics/comments/1xyclzk", ThreadRef("1xyclzk", "nootopics")),
    ("https://old.reddit.com/r/NooTopics/comments/1xyclzk/x/", ThreadRef("1xyclzk", "nootopics")),
    ("https://new.reddit.com/r/NooTopics/comments/1xyclzk/x/", ThreadRef("1xyclzk", "nootopics")),
    ("https://np.reddit.com/r/NooTopics/comments/1xyclzk/x/", ThreadRef("1xyclzk", "nootopics")),
    ("https://m.reddit.com/r/NooTopics/comments/1xyclzk/x/", ThreadRef("1xyclzk", "nootopics")),
    ("https://WWW.REDDIT.COM/r/NooTopics/comments/1XYCLZK/X/", ThreadRef("1xyclzk", "nootopics")),
    (EXAMPLE + "?utm_source=share&utm_medium=web2x", ThreadRef("1xyclzk", "nootopics")),
    (EXAMPLE + "#comments", ThreadRef("1xyclzk", "nootopics")),
    ("  " + EXAMPLE + "  ", ThreadRef("1xyclzk", "nootopics")),
    ("<" + EXAMPLE + ">", ThreadRef("1xyclzk", "nootopics")),
    (EXAMPLE + "mx2k9pq/", ThreadRef("1xyclzk", "nootopics", comment_id="mx2k9pq")),
    (EXAMPLE + "19srbpisg6m79/", ThreadRef("1xyclzk", "nootopics", comment_id="19srbpisg6m79")),
    ("https://www.reddit.com/r/NooTopics/comments/1xyclzk/comment/mx2k9pq/",
     ThreadRef("1xyclzk", "nootopics", comment_id="mx2k9pq")),
    ("https://www.reddit.com/r/NooTopics/comments/1xyclzk/_/mx2k9pq/?context=3",
     ThreadRef("1xyclzk", "nootopics", comment_id="mx2k9pq")),
    ("https://www.reddit.com/comments/1xyclzk/", ThreadRef("1xyclzk")),
    ("https://www.reddit.com/user/someone/comments/1xyclzk/x/", ThreadRef("1xyclzk")),
    ("https://redd.it/1xyclzk", ThreadRef("1xyclzk")),
    ("redd.it/1xyclzk", ThreadRef("1xyclzk")),
    ("https://redd.it/1xyclzk/", ThreadRef("1xyclzk")),
    ("https://www.reddit.com/r/NooTopics/s/AbC123xyz",
     ThreadRef("", "nootopics", share_code="AbC123xyz")),
]


@pytest.mark.parametrize("text, expected", CASES)
def test_parse_accepts_every_post_address_form(text, expected):
    assert parse(text) == expected


BAD = [
    "",
    "   ",
    "hello world",
    "https://www.reddit.com/r/NooTopics/",
    "https://www.reddit.com/r/NooTopics/top/?t=week",
    "https://www.reddit.com/r/NooTopics/comments/",
    "https://www.reddit.com/user/someone/",
    "https://example.com/r/NooTopics/comments/1xyclzk/x/",
    "https://reddit.com.evil.example/r/NooTopics/comments/1xyclzk/",
    "https://redd.it/",
    "https://i.redd.it/abc123.jpg",
    "ftp://",
]


@pytest.mark.parametrize("text", BAD)
def test_parse_rejects_non_post_addresses_in_plain_words(text):
    with pytest.raises(ThreadUrlError) as info:
        parse(text)
    assert "Reddit post" in str(info.value) or "Paste" in str(info.value)


def _transport(monkeypatch, handler):
    seen = []

    def wrapped(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)

    monkeypatch.setattr(thread_url, "TRANSPORT", httpx.MockTransport(wrapped))
    return seen


def test_resolve_follows_one_share_link_redirect(monkeypatch):
    seen = _transport(monkeypatch, lambda r: httpx.Response(
        301, headers={"location": EXAMPLE + "?share_id=xyz"}))
    ref = resolve("https://www.reddit.com/r/NooTopics/s/AbC123xyz")
    assert ref == ThreadRef("1xyclzk", "nootopics")
    assert len(seen) == 1 and seen[0].method == "HEAD"


def test_resolve_accepts_a_relative_redirect(monkeypatch):
    _transport(monkeypatch, lambda r: httpx.Response(
        302, headers={"location": "/r/NooTopics/comments/1xyclzk/x/"}))
    assert resolve("reddit.com/r/NooTopics/s/AbC123xyz").post_id == "1xyclzk"


@pytest.mark.parametrize("reply", [
    httpx.Response(403),
    httpx.Response(200, text="<html>"),
    httpx.Response(301, headers={"location": "https://www.reddit.com/login/"}),
])
def test_resolve_share_link_failure_asks_for_the_full_address(monkeypatch, reply):
    _transport(monkeypatch, lambda r: reply)
    with pytest.raises(ThreadUrlError) as info:
        resolve("https://www.reddit.com/r/NooTopics/s/AbC123xyz")
    assert "full" in str(info.value) and "/comments/" in str(info.value)


def test_resolve_share_link_network_error(monkeypatch):
    def boom(request):
        raise httpx.ConnectError("offline", request=request)
    _transport(monkeypatch, boom)
    with pytest.raises(ThreadUrlError):
        resolve("https://www.reddit.com/r/NooTopics/s/AbC123xyz")


def test_resolve_makes_no_request_for_normal_links(monkeypatch):
    seen = _transport(monkeypatch, lambda r: httpx.Response(500))
    assert resolve(EXAMPLE).post_id == "1xyclzk"
    assert seen == []
