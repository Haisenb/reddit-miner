"""Heuristic extraction: outbound link domains, money mentions, brand candidates."""

from __future__ import annotations

import html
import re
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

# ---- domains -------------------------------------------------------------------------------

_URL_RE = re.compile(r"https?://[^\s<>\"'\)\]]+", re.IGNORECASE)
_TRACKING = re.compile(r"^(utm_\w+|fbclid|gclid|gbraid|wbraid|msclkid|mc_cid|mc_eid|igshid|"
                       r"ref|ref_src|ref_source|share_id|si|spm|context|rdt)$", re.IGNORECASE)
# reddit itself and image/GIF hosts are not "outbound" evidence
_SKIP_HOSTS = ("reddit.com", "redd.it", "redditmedia.com", "redditstatic.com", "reddituploads.com",
               "imgur.com", "gfycat.com", "redgifs.com", "giphy.com", "tenor.com", "ibb.co",
               "imgbb.com", "postimg.cc", "postimages.org", "tinypic.com", "photobucket.com")


def clean_url(url: str) -> str:
    """Drop tracking parameters and the fragment from a URL."""
    parts = urlsplit(html.unescape(url).rstrip(".,;:!?*"))
    query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
             if not _TRACKING.match(k)]
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), ""))


def url_domain(url: str) -> str | None:
    try:
        host = (urlsplit(clean_url(url)).hostname or "").lower()
    except ValueError:
        return None
    host = host[4:] if host.startswith("www.") else host
    if "." not in host or any(host == s or host.endswith("." + s) for s in _SKIP_HOSTS):
        return None
    return host


def extract_domains(texts: list[str]) -> dict[str, int]:
    """Outbound link domains with how many links point at each."""
    counts: dict[str, int] = {}
    for text in texts:
        for url in _URL_RE.findall(text or ""):
            domain = url_domain(url)
            if domain:
                counts[domain] = counts.get(domain, 0) + 1
    return dict(sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])))


# ---- money ---------------------------------------------------------------------------------

_NUM = r"\d+(?:[.,]\d{3})*(?:[.,]\d{1,2})?"
_SUFFIX = r"(?:\s?(?:k|m|bn|thousand|million|billion)\b)?"
_PERIOD = (r"(?:\s?(?:/|per\s|a\s|an\s|each\s|every\s)\s?"
           r"(?P<{name}>mo(?:nth)?|yr|year|week|wk|day|hour|hr|user|seat)\b)?")
_MONEY_RE = re.compile(
    r"(?<![\w.,])(?:"
    r"(?P<sym>[$€£])\s?(?P<num1>" + _NUM + r")(?P<suf1>" + _SUFFIX + r")"
    + _PERIOD.format(name="per1") +
    r"|(?P<num2>" + _NUM + r")(?P<suf2>" + _SUFFIX + r")\s?"
    r"(?P<cur>€|£|(?:euros?|eur|dollars?|usd|bucks|gbp|quid)\b)"
    + _PERIOD.format(name="per2") +
    r")", re.IGNORECASE)

_CURRENCY = {"$": "USD", "€": "EUR", "£": "GBP", "euro": "EUR", "euros": "EUR", "eur": "EUR",
             "dollar": "USD", "dollars": "USD", "usd": "USD", "bucks": "USD", "pound": "GBP",
             "pounds": "GBP", "gbp": "GBP", "quid": "GBP"}
_SYMBOL = {"USD": "$", "EUR": "€", "GBP": "£"}
_MULTIPLIER = {"k": 1e3, "thousand": 1e3, "m": 1e6, "million": 1e6, "bn": 1e9, "billion": 1e9}
_PERIOD_NAME = {"mo": "month", "yr": "year", "wk": "week", "hr": "hour"}
MAX_MONEY_PER_THREAD = 100


def parse_amount(number: str, currency: str) -> float:
    """'1.234,56' -> 1234.56, '1,000' -> 1000.0, '3.50' -> 3.5."""
    if "," in number and "." in number:
        decimal = "," if number.rfind(",") > number.rfind(".") else "."
        other = "." if decimal == "," else ","
        number = number.replace(other, "").replace(decimal, ".")
    elif "," in number:
        tail = number.split(",")[1:]
        number = number.replace(",", "") if all(len(p) == 3 for p in tail) \
            else number.replace(",", ".")
    elif "." in number:
        tail = number.split(".")[1:]
        if all(len(p) == 3 for p in tail) and (len(tail) > 1 or currency == "EUR"):
            number = number.replace(".", "")
    return float(number)


def extract_money(texts: list[str]) -> list[dict]:
    """Currency amounts with a little surrounding text, e.g. $50, €1.234,56, 50 euro, £20/month."""
    found: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for text in texts:
        for m in _MONEY_RE.finditer(text or ""):
            if len(found) >= MAX_MONEY_PER_THREAD:
                return found
            sym = m.group("sym") or m.group("cur")
            currency = _CURRENCY[sym.lower()]
            number = m.group("num1") or m.group("num2")
            suffix = (m.group("suf1") or m.group("suf2") or "").strip().lower()
            period = (m.group("per1") or m.group("per2") or "").lower() or None
            period = _PERIOD_NAME.get(period, period)
            try:
                value = parse_amount(number, currency) * _MULTIPLIER.get(suffix, 1)
            except ValueError:
                continue
            start, end = max(0, m.start() - 60), min(len(text), m.end() + 60)
            context = " ".join(text[start:end].split())
            key = (m.group(0), context)
            if key in seen:
                continue
            seen.add(key)
            found.append({"text": m.group(0).strip(), "currency": currency,
                          "value": round(value, 2), "period": period, "context": context})
    return found


def money_label(mention: dict) -> str:
    """Normalised label for aggregation: '$50', '€1234.56', '£20/month'."""
    label = f"{_SYMBOL[mention['currency']]}{mention['value']:g}"
    return f"{label}/{mention['period']}" if mention.get("period") else label


# ---- brand candidates (heuristic, low confidence) ------------------------------------------

_SENTENCE_SPLIT = re.compile(r"(?<=[.!?:;])\s+|\n+")
_TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9&+'’\-]*")
_NOT_BRANDS = frozenset("""
i i'm i've i'd i'll im ive op edit update tldr tl dr eta fyi imo imho lol lmao omg wtf btw aka
ok okay yes no not never always all any also and but or so if the a an this that these those my
your our their his her its we you they he she it is are was were be been do does did have has
had can could should would will just very really please thanks thank hello hi hey dear sorry
monday tuesday wednesday thursday friday saturday sunday january february march april may june
july august september october november december jan feb mar apr jun jul aug sep sept oct nov dec
us usa uk eu canada australia america american british european english german french dutch
india indian china chinese europe asia africa god covid reddit redditor redditors mod mods
automod faq diy ceo cfo cto hr pm am pdf url api usd eur gbp nsfw ama psa
""".split())
_SHOUTED = re.compile(r"^[A-Z'’\-]{6,}$")   # long ALL-CAPS words are emphasis, not brands


def _capitalised(token: str) -> bool:
    return token[0].isupper() and sum(ch.isalpha() for ch in token) >= 2


def _brand_shaped(token: str) -> bool:
    """CamelCase, digits or a short acronym: plausible as a name even at a sentence start."""
    return (any(ch.isupper() for ch in token[1:]) and not token.isupper()) \
        or any(ch.isdigit() for ch in token) or (token.isupper() and 2 <= len(token) <= 5)


def extract_brand_candidates(texts: list[str]) -> set[str]:
    """Capitalised multi-letter phrases (1 to 3 words) that might be brands or products.

    Heuristic and low confidence: ordinary sentence-opening words are skipped, a small stop
    list removes common false hits, and the caller keeps only phrases seen in 3+ threads.
    """
    found: set[str] = set()
    for text in texts:
        for sentence in _SENTENCE_SPLIT.split(text or ""):
            tokens = _TOKEN.findall(sentence)
            run: list[str] = []
            for index, raw in enumerate(tokens + [""]):
                token = re.sub(r"'s$", "", raw.replace("’", "'")).strip("'-")
                ok = (bool(token) and _capitalised(token) and token.lower() not in _NOT_BRANDS
                      and not _SHOUTED.match(token)
                      and (index > 0 or _brand_shaped(token)))
                if ok and len(run) < 3:
                    run.append(token)
                    continue
                if run:
                    found.add(" ".join(run))
                run = [token] if ok else []
    return found
