"""Thread mode: turn a pasted Reddit post address into (subreddit, post id).

Accepted: reddit.com with or without www., old., new., np. or m., with or without the scheme,
the title slug, a comment id, a query string or a fragment; /comments/<id> without a
subreddit; user-profile posts (/user/<name>/comments/<id>); and redd.it/<id>.
Share links (/r/<sub>/s/<code>) only Reddit itself can resolve: one HEAD request is tried and
its redirect is parsed; if that fails the user is asked for the full address.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx

from . import __version__

# Tests replace this with an httpx.MockTransport so the suite never touches the network.
TRANSPORT: httpx.BaseTransport | None = None

REDDIT_HOSTS = {"reddit.com", "www.reddit.com", "old.reddit.com", "new.reddit.com",
                "np.reddit.com", "m.reddit.com"}
SHORT_HOSTS = {"redd.it", "www.redd.it"}
POST_ID_RE = re.compile(r"^[a-z0-9]{2,16}$")
SUB_RE = re.compile(r"^[A-Za-z0-9_]{2,21}$")

NOT_A_POST = ("That does not look like the address of a Reddit post. Paste the link of one "
              "post, for example https://www.reddit.com/r/NooTopics/comments/1xyclzk/...")
SHARE_FAILED = ("Reddit share links (.../s/...) have to be opened by Reddit to find the post, "
                "and that did not work. Open the link in your browser and paste the full "
                "address from the address bar (it contains /comments/).")


class ThreadUrlError(ValueError):
    """The text is not a usable Reddit post address. The message is plain language."""


@dataclass(frozen=True)
class ThreadRef:
    post_id: str
    subreddit: str | None = None      # lower case; None for redd.it and /comments/<id> links
    comment_id: str | None = None     # set when the link pointed at one comment
    share_code: str | None = None     # set for an unresolved /s/ share link


def _split(text: str) -> tuple[str, list[str]]:
    text = (text or "").strip().strip("<>\"'")
    if not text:
        raise ThreadUrlError("Paste the address of a Reddit post first.")
    if "://" not in text:
        text = "https://" + text.lstrip("/")
    try:
        parts = urlsplit(text)
    except ValueError:
        raise ThreadUrlError(NOT_A_POST) from None
    host = (parts.hostname or "").lower()
    return host, [p for p in parts.path.split("/") if p]


def parse(text: str) -> ThreadRef:
    """Parse without any network access. Share links come back with share_code set."""
    host, segs = _split(text)
    if host in SHORT_HOSTS:
        if segs and POST_ID_RE.match(segs[0].lower()):
            return ThreadRef(post_id=segs[0].lower())
        raise ThreadUrlError(NOT_A_POST)
    if host not in REDDIT_HOSTS:
        raise ThreadUrlError(NOT_A_POST)

    lower = [s.lower() for s in segs]
    subreddit = None
    if len(lower) >= 2 and lower[0] == "r" and SUB_RE.match(segs[1]):
        subreddit = lower[1]
    if "comments" in lower:
        at = lower.index("comments")
        if at + 1 < len(lower) and POST_ID_RE.match(lower[at + 1]):
            post_id = lower[at + 1]
            # /comments/<id>/<slug>/<comment id>/ ; the slug can be "_" or missing
            comment_id = None
            rest = lower[at + 2:]
            if len(rest) >= 2 and POST_ID_RE.match(rest[1]):
                comment_id = rest[1]
            return ThreadRef(post_id=post_id, subreddit=subreddit, comment_id=comment_id)
        raise ThreadUrlError(NOT_A_POST)
    if subreddit and len(lower) >= 4 and lower[2] == "s" and re.match(r"^[A-Za-z0-9]+$", segs[3]):
        return ThreadRef(post_id="", subreddit=subreddit, share_code=segs[3])
    raise ThreadUrlError(NOT_A_POST)


def resolve(text: str, timeout: float = 15.0) -> ThreadRef:
    """parse(), plus one HEAD request to Reddit for a /s/ share link."""
    ref = parse(text)
    if not ref.share_code:
        return ref
    url = f"https://www.reddit.com/r/{ref.subreddit}/s/{ref.share_code}"
    try:
        with httpx.Client(timeout=timeout, transport=TRANSPORT, follow_redirects=False,
                          headers={"User-Agent": f"reddit-miner/{__version__}"}) as client:
            reply = client.head(url)
    except httpx.HTTPError:
        raise ThreadUrlError(SHARE_FAILED) from None
    location = reply.headers.get("location") or ""
    if not (300 <= reply.status_code < 400 and location):
        raise ThreadUrlError(SHARE_FAILED)
    if location.startswith("/"):
        location = "https://www.reddit.com" + location
    try:
        target = parse(location)
    except ThreadUrlError:
        raise ThreadUrlError(SHARE_FAILED) from None
    if target.share_code:
        raise ThreadUrlError(SHARE_FAILED)
    return target


def canonical_url(subreddit: str, post_id: str) -> str:
    return f"https://www.reddit.com/r/{subreddit}/comments/{post_id}/"
