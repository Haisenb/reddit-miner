"""Pain-signal matching, explainable scoring, and domain / money / brand extraction."""

from __future__ import annotations

import json

import pytest
import yaml

from reddit_miner import build as build_mod
from reddit_miner.extract import (clean_url, extract_brand_candidates, extract_domains,
                                  extract_money, money_label, parse_amount)
from reddit_miner.signals import CATEGORIES, Signals, score_thread

from conftest import make_comment, make_post


@pytest.fixture
def signals(home):
    return Signals.load(home)


# ---- signals ---------------------------------------------------------------------------------

def test_default_signal_files_have_the_seven_lists(home):
    for lang in ("en", "nl"):
        lists = Signals.load(home, lang).lists
        assert set(lists) == set(CATEGORIES) and len(CATEGORIES) == 7
        assert all(len(phrases) >= 10 for phrases in lists.values())
    assert (home / "signals.yaml").exists() and (home / "signals.nl.yaml").exists()


def test_matching_is_case_insensitive_whole_word_and_counts_hits(signals):
    hits = signals.match("So TIRED of this. It is frustrating, really   Frustrating. "
                         "I’d pay for a fix. Is there a tool?  Unfrustratingly fine.")
    assert hits["complaint"] == {"so tired of": 1, "frustrating": 2}
    assert hits["willingness_to_pay"] == {"i'd pay": 1}     # curly apostrophe still matches
    assert hits["wish"] == {"is there a tool": 1}
    assert signals.match("manual") == {}                     # not a whole-phrase match


def test_signals_file_is_user_editable(home):
    Signals.load(home)
    data = yaml.safe_load((home / "signals.yaml").read_text(encoding="utf-8"))
    data["complaint"] = ["flux capacitor"]
    (home / "signals.yaml").write_text(yaml.safe_dump(data), encoding="utf-8")
    assert Signals.load(home).match("my Flux  Capacitor broke") == {"complaint": {"flux capacitor": 1}}


def test_dutch_signals_with_lang_nl(home, conn, cfg, seed):
    seed([make_post("nl1", title="Ik baal van mijn boekhouder",
                    selftext="Is er een app? Ik doe alles handmatig. Abonnement opgezegd.")], [])
    build_mod.build(conn, cfg, "testsub", "nl", lambda s: None)
    matched = json.loads(conn.execute("SELECT matched_signals FROM threads").fetchone()[0])
    assert set(matched) >= {"complaint", "wish", "workaround", "switching_intent"}
    build_mod.build(conn, cfg, "testsub", "en", lambda s: None)      # English lists: no hits
    assert json.loads(conn.execute("SELECT matched_signals FROM threads").fetchone()[0]) == {}
    with pytest.raises(ValueError):
        Signals.load(home, "xx")


def test_score_breakdown_explains_the_total():
    post_hits = {"complaint": {"frustrating": 1}, "wish": {"is there a tool": 1}}
    comment_hits = {"complaint": {"nightmare": 3}, "willingness_to_pay": {"i'd pay": 1}}
    total, b, matched, promo = score_thread(post_hits, comment_hits, upvotes=99, num_comments=9,
                                            op_reply_count=0)
    assert b["signals"]["complaint"] == {"post_hits": 1, "comment_hits": 3, "points": 15.0}
    assert b["signals"]["wish"]["points"] == 8.0 and b["signals"]["willingness_to_pay"]["points"] == 6.0
    assert b["signal_points"] == 29.0 and b["upvote_points"] == 4.0 and b["comment_points"] == 3.0
    assert b["base"] == 36.0 and b["op_boost"] == 0 and b["promo_penalty"] == 0
    assert total == b["total"] == 36.0 and promo is False
    assert matched["complaint"] == {"nightmare": 3, "frustrating": 1}


def test_op_engagement_boost_is_capped_at_twenty_percent():
    def boost(replies):
        total, b, _, _ = score_thread({"complaint": {"x": 1}}, {}, 9, 9, replies)
        return b["op_boost"] / b["base"], total, b
    assert boost(0)[0] == 0 and boost(1)[0] == 0            # needs at least 2 OP replies
    assert boost(2)[0] == pytest.approx(0.10, abs=0.01)
    assert boost(3)[0] == pytest.approx(0.15, abs=0.01)
    for replies in (4, 10, 500):
        share, total, b = boost(replies)
        assert share == pytest.approx(0.20, abs=0.01)
        assert total <= round(b["base"] * 1.2, 2) + 0.01
    assert boost(5)[1] > boost(1)[1]


def test_hits_per_category_are_capped():
    few = score_thread({}, {"complaint": {"x": 8}}, 0, 0, 0)[0]
    many = score_thread({}, {"complaint": {"x": 5000}}, 0, 0, 0)[0]
    assert few == many == 24.0


def test_promo_suspect_is_penalised_but_not_deleted(conn, cfg, seed):
    seed([make_post("promo", title="Check out my new tool", author="a",
                    selftext="So frustrating to do this manually. I built a thing. Use my code X."),
          make_post("real", title="Real problem", author="b",
                    selftext="So frustrating to do this manually every week.")], [])
    build_mod.build(conn, cfg, "testsub", "en", lambda s: None)
    rows = {r["id"]: r for r in conn.execute("SELECT * FROM threads")}
    assert set(rows) == {"promo", "real"}                    # still there, still filterable
    assert rows["promo"]["promo_suspect"] == 1 and rows["real"]["promo_suspect"] == 0
    b = json.loads(rows["promo"]["score_breakdown"])
    assert b["promo_penalty"] > 0 and b["total"] == pytest.approx(b["base"] - b["promo_penalty"], abs=0.02)
    assert rows["promo"]["score"] < rows["real"]["score"]
    assert "noise_filter" in json.loads(rows["promo"]["matched_signals"])


# ---- domains ---------------------------------------------------------------------------------

def test_domains_strip_www_tracking_and_hosting_links():
    texts = [
        "See https://www.QuickBooks.com/pricing?utm_source=reddit&plan=pro and "
        "[this](http://blog.example.co.uk/post?fbclid=abc123), also https://example.co.uk/x.",
        "https://www.reddit.com/r/x/comments/1 https://redd.it/abc https://i.redd.it/a.png "
        "https://i.imgur.com/a.jpg https://imgur.com/gallery/z https://old.reddit.com/r/y "
        "https://preview.redd.it/q.png?width=1 https://giphy.com/gifs/1",
        "https://quickbooks.com/again",
    ]
    assert extract_domains(texts) == {"quickbooks.com": 2, "blog.example.co.uk": 1,
                                      "example.co.uk": 1}


def test_clean_url_removes_tracking_parameters_only():
    assert clean_url("https://shop.example.com/p?id=7&utm_campaign=x&gclid=1&ref=abc#top") == \
        "https://shop.example.com/p?id=7"


# ---- money -----------------------------------------------------------------------------------

@pytest.mark.parametrize("text, label, value, currency, period", [
    ("It costs $50 right now", "$50", 50.0, "USD", None),
    ("They wanted €100 for it", "€100", 100.0, "EUR", None),
    ("Invoice of €1.234,56 arrived", "€1234.56", 1234.56, "EUR", None),
    ("about 50 euro I think", "€50", 50.0, "EUR", None),
    ("I pay £20/month for it", "£20/month", 20.0, "GBP", "month"),
    ("charged $1,299.99 upfront", "$1299.99", 1299.99, "USD", None),
    ("a $2k retainer", "$2000", 2000.0, "USD", None),
    ("only 15 dollars per month", "$15/month", 15.0, "USD", "month"),
    ("costs 9,99€ here", "€9.99", 9.99, "EUR", None),
    ("$30 a month is fine", "$30/month", 30.0, "USD", "month"),
])
def test_money_mentions(text, label, value, currency, period):
    (mention,) = extract_money([text])
    assert (mention["value"], mention["currency"], mention["period"]) == (value, currency, period)
    assert money_label(mention) == label
    assert mention["context"] == text and mention["text"] in text


def test_money_context_is_a_short_window_and_plain_numbers_are_ignored():
    long = "word " * 40 + "then it was $75 total " + "word " * 40
    (mention,) = extract_money([long])
    assert "$75" in mention["context"] and len(mention["context"]) < 140
    assert extract_money(["I have 50 clients and 3 employees since 2024."]) == []
    assert parse_amount("1.234", "EUR") == 1234.0 and parse_amount("3.50", "USD") == 3.5


# ---- brand candidates ------------------------------------------------------------------------

def test_brand_candidates_are_capitalised_phrases_not_sentence_starts():
    found = extract_brand_candidates([
        "Honestly we moved to QuickBooks Online last year. Then I tried Xero and Wave. "
        "Everyone says Home Depot is fine. I KNOW it is NEVER simple. On Monday I called IKEA. "
        "So I’m sure I’d say I’ve tried, and I'm done with Xero’s app."])
    assert {"QuickBooks Online", "Xero", "Wave", "Home Depot", "IKEA"} <= found
    assert not found & {"Honestly", "Then", "Everyone", "I", "NEVER", "Monday", "On",
                        "I’m", "I’d", "I’ve", "I'm", "Xero’s", "Xero's"}   # seen in the live run


def test_brand_candidates_need_three_threads_and_are_labelled_low_confidence(conn, cfg, seed):
    from reddit_miner.stats import compute_stats
    posts = [make_post(f"p{i}", title=f"Question {i}", author=f"a{i}",
                       selftext="we use Xero daily" + (" and tried Zoho too" if i < 2 else ""))
             for i in range(3)]
    seed(posts, [])
    build_mod.build(conn, cfg, "testsub", "en", lambda s: None)
    stored = [json.loads(r[0]) for r in conn.execute("SELECT brand_candidates FROM threads")]
    assert stored == [["Xero"]] * 3                          # Zoho is in only 2 threads
    top = compute_stats(conn, "testsub")["top_brand_candidates"]
    assert top["items"] == [{"phrase": "Xero", "threads": 3}]
    assert "heuristic" in top["note"] and "low confidence" in top["note"]
