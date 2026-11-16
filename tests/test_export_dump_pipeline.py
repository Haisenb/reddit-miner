"""Exports (chunk limits, formats), .zst dump ingestion and the full CLI pipeline."""

from __future__ import annotations

import csv
import json
import types

import pytest
from typer.testing import CliRunner

from reddit_miner import build as build_mod
from reddit_miner import db, dump
from reddit_miner.cli import app
from reddit_miner.export import est_tokens, load_threads, pack_chunks, run_export, thread_markdown
from reddit_miner.stats import compute_stats, question_types

from conftest import FIXTURES, SINCE_ARG, UNTIL_ARG, load_fixture, make_comment, make_post

runner = CliRunner()
quiet = lambda s: None  # noqa: E731


def fake_thread(tid: str, n_comments: int, comment_chars: int = 200, body_chars: int = 300) -> dict:
    return {"id": tid, "url": f"https://www.reddit.com/r/t/comments/{tid}/x/", "title": f"Thread {tid}",
            "body": "b" * body_chars, "flair": None, "score": 10.0,
            "score_breakdown": {"upvotes": 5}, "num_comments": n_comments,
            "created": "2026-10-10T00:00:00Z", "matched_signals": {}, "promo_suspect": False,
            "op_reply_count": 0, "domains": {}, "money_mentions": [], "brand_candidates": [],
            "comments": [{"id": f"{tid}c{i}", "author": "u_aaaaaa", "depth": i % 4, "score": 1,
                          "text": f"{tid}-{i} " + "c" * comment_chars} for i in range(n_comments)]}


# ---- chunk size limits -----------------------------------------------------------------------

@pytest.mark.parametrize("limit", [600, 1000, 2500])
def test_chunks_never_exceed_the_token_limit(conn, cfg, seed, limit):
    posts, comments = [], []
    for i in range(12):
        posts.append(make_post(f"p{i:02d}", title=f"Thread number {i}", author=f"a{i}",
                               selftext=f"body {i} " + "lorem ipsum dolor " * (20 + 15 * i)))
        comments += [make_comment(f"c{i:02d}x{j}", f"p{i:02d}", body=f"reply {i}-{j} " + "word " * (10 * j))
                     for j in range(i)]
    posts.append(make_post("huge", title="A huge thread", author="big", selftext="start " + "x" * 9000))
    comments += [make_comment(f"hc{j}", "huge", body=f"huge reply {j} " + "y" * 700) for j in range(40)]
    comments.append(make_comment("giant", "huge", body="one giant comment " + "z" * 30000))
    seed(posts, comments)
    build_mod.build(conn, cfg, "testsub", "en", quiet)
    cfg.chunk_tokens = limit
    result = run_export(conn, cfg, "testsub", 0, 100, quiet)

    files = sorted((cfg.exports_dir / "testsub" / "chunks").glob("chunk_*.md"))
    assert [f.name for f in files] == [f"chunk_{i:03d}.md" for i in range(1, len(files) + 1)]
    assert len(files) > 3 and result["chunks"] == len(files)
    texts = [f.read_text(encoding="utf-8") for f in files]
    assert max(est_tokens(t) for t in texts) <= limit       # the hard limit
    for i, text in enumerate(texts, 1):
        assert text.startswith(f"<!-- reddit-miner chunk {i} of {len(files)} for r/testsub -->")
        assert f"research chunk {i} of {len(files)}" in text and "This file contains" in text
    combined = "\n".join(texts)
    for post in posts:                                       # nothing is lost by packing
        assert f"# {post['title']}" in combined
    assert combined.count("huge reply ") == 40 and "(continued)" in combined
    assert combined.count("z") >= 30000                      # the giant comment is split, not cut


def test_packing_fills_chunks_in_rank_order_and_respects_the_configured_size():
    threads = [fake_thread(f"t{i}", n_comments=5) for i in range(30)]
    small = pack_chunks(threads, "t", 1500)
    large = pack_chunks(threads, "t", 25000)
    assert len(large) == 1 and len(small) > 3
    assert [tid for chunk in small for tid in chunk["thread_ids"]] == [t["id"] for t in threads]
    assert all(est_tokens(chunk["body"]) <= 1500 - 300 for chunk in small)
    assert all(est_tokens(c["body"]) > 600 for c in small[:-1])     # chunks are actually filled


def test_default_chunk_size_is_about_25k_tokens(cfg):
    assert cfg.chunk_tokens == 25000
    threads = [fake_thread(f"t{i}", n_comments=40, comment_chars=600) for i in range(40)]
    chunks = pack_chunks(threads, "t", cfg.chunk_tokens)
    assert len(chunks) > 3
    sizes = [est_tokens(c["body"]) for c in chunks]
    assert max(sizes) <= 25000 and min(sizes[:-1]) > 15000


# ---- export formats --------------------------------------------------------------------------

@pytest.fixture
def exported(conn, cfg, seed):
    seed([
        make_post("pain1", title="So tired of chasing invoices", author="the_op", score=120,
                  link_flair_text="Rant", selftext="It is a nightmare. I use a spreadsheet and "
                  "copy paste everything.\n\nI'd pay $50/month for a fix. See https://www.xero.com/x"),
        make_post("meh", title="Hello everyone", author="b", selftext="Just saying hi.", score=2),
        make_post("promo", title="Check out my new app", author="c", selftext="giveaway inside"),
        make_post("gone", title="Body was removed", author="d", selftext="[removed]"),
    ], [
        make_comment("c1", "pain1", author="helper", body="Have you tried Xero?", score=9),
        make_comment("c2", "pain1", parent="c1", author="the_op", body="Yes, switched from it.\nToo slow."),
        make_comment("c3", "pain1", parent="c2", author="helper2", body="Same, frustrating."),
        make_comment("c4", "pain1", author="the_op", body="Thanks all, still struggling with this."),
        make_comment("d1", "gone", author="[deleted]", body="[removed]"),
        make_comment("d2", "gone", parent="d1", author="e", body="Reply that survives"),
    ])
    build_mod.build(conn, cfg, "testsub", "en", quiet)
    result = run_export(conn, cfg, "testsub", 0, 100, quiet)
    return types.SimpleNamespace(dir=result["dir"], result=result, conn=conn, cfg=cfg)


def test_threads_jsonl_has_one_complete_thread_per_line(exported):
    lines = (exported.dir / "threads.jsonl").read_text(encoding="utf-8").splitlines()
    threads = [json.loads(line) for line in lines]
    assert len(threads) == 4 and threads[0]["id"] == "pain1"          # sorted by score
    assert [t["score"] for t in threads] == sorted((t["score"] for t in threads), reverse=True)
    t = threads[0]
    assert set(t) == {"id", "url", "title", "body", "flair", "score", "score_breakdown",
                      "num_comments", "created", "matched_signals", "promo_suspect",
                      "op_reply_count", "domains", "money_mentions", "brand_candidates", "comments"}
    assert t["url"] == "https://www.reddit.com/r/TestSub/comments/pain1/title/"
    assert t["flair"] == "Rant" and t["op_reply_count"] == 2 and t["num_comments"] == 4
    assert t["domains"] == {"xero.com": 1} and t["money_mentions"][0]["value"] == 50.0
    assert t["score"] == t["score_breakdown"]["total"] and t["score_breakdown"]["op_boost"] > 0
    assert set(t["matched_signals"]) >= {"complaint", "workaround", "willingness_to_pay",
                                         "switching_intent"}
    assert [(c["depth"], c["text"][:8]) for c in t["comments"]] == [
        (0, "Have you"), (1, "Yes, swi"), (2, "Same, fr"), (0, "Thanks a")]
    assert all(set(c) == {"id", "author", "depth", "score", "text"} for c in t["comments"])
    assert all(c["author"].startswith("u_") and len(c["author"]) == 8 for c in t["comments"])
    gone = next(x for x in threads if x["id"] == "gone")
    assert gone["body"] == "[deleted]"
    assert gone["comments"][0] == {"id": "d1", "author": None, "depth": 0, "score": None,
                                   "text": "[deleted parent]"}
    assert next(x for x in threads if x["id"] == "promo")["promo_suspect"] is True


def test_thread_markdown_is_readable_and_indented_by_depth(exported):
    md = (exported.dir / "threads_md" / "pain1.md").read_text(encoding="utf-8")
    lines = md.splitlines()
    assert lines[0] == "# So tired of chasing invoices"
    assert "- Link: https://www.reddit.com/r/TestSub/comments/pain1/title/" in lines
    assert any(l.startswith("- Pain score: ") and "Upvotes: 120" in l and "OP replies: 2" in l for l in lines)
    assert any(l.startswith("- Matched signals: ") and "nightmare" in l for l in lines)
    assert md.index("## Post") < md.index("It is a nightmare.") < md.index("## Comments")
    assert any(l.startswith("- **u_") and "Have you tried Xero?" in l for l in lines)
    assert any(l.startswith("  - **u_") and l.endswith("Yes, switched from it.") for l in lines)
    assert "    Too slow." in lines                          # continuation line keeps the indent
    assert any(l.startswith("    - **u_") and "Same, frustrating." in l for l in lines)
    gone = (exported.dir / "threads_md" / "gone.md").read_text(encoding="utf-8")
    assert "- [deleted parent]\n  - **u_" in gone and "\n[deleted]\n" in gone
    assert sorted(p.name for p in (exported.dir / "threads_md").iterdir()) == [
        "gone.md", "meh.md", "pain1.md", "promo.md"]


def test_pain_candidates_csv(exported):
    with open(exported.dir / "pain_candidates.csv", encoding="utf-8-sig", newline="") as fh:
        rows = list(csv.reader(fh))
    assert rows[0] == ["id", "url", "title", "score", "matched_signals", "comment_count", "snippet"]
    assert [r[0] for r in rows[1:]] == ["pain1"]             # only threads with a pain signal
    row = dict(zip(rows[0], rows[1]))
    assert row["title"] == "So tired of chasing invoices" and row["comment_count"] == "4"
    assert "complaint: " in row["matched_signals"] and "willingness_to_pay: i'd pay" in row["matched_signals"]
    assert "So tired of chasing invoices" in row["snippet"] and "\n" not in row["snippet"]
    assert float(row["score"]) > 20


def test_prompts_file_has_five_lenses_with_citation_rules(exported):
    text = (exported.dir / "research_pack" / "PROMPTS.md").read_text(encoding="utf-8")
    assert text.count("## Lens ") == 5 and text.count("```") == 10
    for heading in ("Lens 1: Pain and recurring frustrations",
                    "Lens 2: Workarounds, habits and competitor failures",
                    "Lens 3: Psychological and emotional profile",
                    "Lens 4: Willingness to pay and pricing anchors",
                    "Lens 5: Opportunity matrix"):
        assert heading in text
    prompts = text.split("```")[1::2]
    assert len(prompts) == 5
    for prompt in prompts:
        assert "Cite the thread URL for every claim" in prompt and '"not enough evidence"' in prompt
    assert "at least 2 short quoted examples" in prompts[2] and "What people said" in prompts[2]
    assert "What I infer" in prompts[2] and "aggregate only" in prompts[2]
    assert "Never profile, single out" in prompts[2]
    assert "exact thread URL" in prompts[3]
    for part in ("Exactly one micro-SaaS or automation idea", "Exactly one information product",
                 "Exactly one service, agency or e-commerce idea", "main risk"):
        assert part in prompts[4]
    assert "start with lens 1" in text and "r/testsub" in text


def test_stats_json_and_stats_command_agree(exported, home):
    stats = json.loads((exported.dir / "stats.json").read_text(encoding="utf-8"))
    assert stats["counts"] == {"posts": 4, "posts_with_comments_fetched": 4, "comments": 6, "threads": 4}
    assert stats["removed_or_deleted_pct"] == {"posts": 25.0, "comments": 16.7}
    assert stats["promo_suspect"] == {"threads": 1, "share_pct": 25.0}
    assert stats["top_domains"] == [{"domain": "xero.com", "links": 1, "threads": 1}]
    assert stats["top_money_amounts"] == [{"amount": "$50/month", "mentions": 1}]
    assert "low confidence" in stats["top_brand_candidates"]["note"]
    assert {"category": "complaint", "phrase": "frustrating", "hits": 1, "threads": 1} in stats["top_signal_phrases"]
    assert stats["coverage"]["first_post_utc"] == 1_700_000_000 and len(stats["coverage"]["days"]) == 1
    exported.conn.commit()
    out = runner.invoke(app, ["stats", "r/TestSub"]).output
    for needle in ("posts: 4", "comments: 6", "threads built: 4", "date coverage: 2023-11-14",
                   "removed/deleted: 25.0% of posts, 16.7% of comments", "Top signal phrases",
                   'complaint: "nightmare"', "xero.com", "$50/month", "low confidence",
                   "Question types"):
        assert needle in out, needle


def test_export_options_and_stale_files(exported):
    (exported.dir / "threads_md" / "old_thread.md").write_text("stale")
    (exported.dir / "chunks" / "chunk_099.md").write_text("stale")
    result = run_export(exported.conn, exported.cfg, "testsub", 20, 1, quiet)
    assert result["threads"] == 1 and result["top"] == 1     # --min-score 20 keeps only pain1
    assert [p.name for p in (exported.dir / "threads_md").iterdir()] == ["pain1.md"]
    assert [p.name for p in (exported.dir / "chunks").iterdir()] == ["chunk_001.md"]
    result = run_export(exported.conn, exported.cfg, "testsub", 0, 2, quiet)
    assert result["threads"] == 4 and result["top"] == 2     # --top limits md files and chunks
    assert len(list((exported.dir / "threads_md").iterdir())) == 2
    assert len((exported.dir / "threads.jsonl").read_text(encoding="utf-8").splitlines()) == 4


def test_question_types_show_which_title_openers_dominate():
    titles = ["What is the best tool?", "What is your rate", "what’s something odd?",
              "What's something new", "Which bank?", "WHAT IS love"]
    assert question_types(titles)[:2] == [
        {"opener": "what is", "count": 3, "share_pct": 50.0},
        {"opener": "what's something", "count": 2, "share_pct": 33.3}]


# ---- .zst dump ingestion ---------------------------------------------------------------------

def test_ingest_dump_streams_and_filters_by_subreddit(home):
    result = runner.invoke(app, ["ingest-dump", str(FIXTURES / "sample_dump"), "--subreddit", "Bookkeeping"])
    assert result.exit_code == 0, result.output
    assert "Ingested 30 posts and 138 comments for r/bookkeeping" in result.output
    conn = db.connect(home / "reddit_miner.db")
    assert {r[0] for r in conn.execute("SELECT DISTINCT subreddit FROM posts")} == {"bookkeeping"}
    assert conn.execute("SELECT COUNT(*) FROM posts WHERE comments_fetched_at IS NULL").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM comments WHERE subreddit!='bookkeeping'").fetchone()[0] == 0
    raw = (home / "reddit_miner.db").read_bytes()
    assert b"fixture_user_" not in raw                       # dump authors are hashed too
    again = runner.invoke(app, ["ingest-dump", str(FIXTURES / "sample_dump" / "RS_sample.zst"),
                                "--subreddit", "r/bookkeeping"])
    assert again.exit_code == 0 and conn.execute("SELECT COUNT(*) FROM posts").fetchone()[0] == 30
    assert runner.invoke(app, ["build", "r/bookkeeping"]).exit_code == 0
    assert conn.execute("SELECT COUNT(*) FROM threads").fetchone()[0] > 0


def test_dump_lines_are_read_lazily():
    lines = dump.iter_lines(FIXTURES / "sample_dump" / "RC_sample.zst")
    assert isinstance(lines, types.GeneratorType)
    assert json.loads(next(lines))["link_id"].startswith("t3_")


def test_ingest_dump_errors_are_plain(home, tmp_path):
    assert runner.invoke(app, ["ingest-dump", str(tmp_path / "nope"), "--subreddit", "x1"]).exit_code == 1
    result = runner.invoke(app, ["ingest-dump", str(tmp_path), "--subreddit", "x1"])
    assert result.exit_code == 1 and "No .zst files" in result.output


# ---- the whole pipeline on recorded API data -------------------------------------------------

def test_full_pipeline_fetch_build_export_stats(home, server):
    for command in (["fetch", "r/Bookkeeping", "--since", SINCE_ARG, "--until", UNTIL_ARG],
                    ["build", "r/Bookkeeping"], ["export", "r/Bookkeeping"],
                    ["stats", "r/Bookkeeping"]):
        result = runner.invoke(app, command)
        assert result.exit_code == 0, result.output
    assert "Stats for r/bookkeeping" in result.output and "posts: 30" in result.output
    out = home / "exports" / "bookkeeping"
    for name in ("threads.jsonl", "pain_candidates.csv", "stats.json", "research_pack/PROMPTS.md",
                 "chunks/chunk_001.md"):
        assert (out / name).is_file(), name
    threads = [json.loads(l) for l in (out / "threads.jsonl").read_text(encoding="utf-8").splitlines()]
    assert 4 <= len(threads) < 30                            # removed posts with no replies dropped
    assert len(list((out / "threads_md").glob("*.md"))) == len(threads)

    # nothing that reaches disk contains a raw author name, a bot comment or deleted text
    authors = {r["author"] for r in load_fixture("arctic_posts.json") + load_fixture("arctic_comments.json")}
    authors -= {"[deleted]", "AutoModerator", None}
    assert len(authors) > 50
    blob = b"".join(p.read_bytes() for p in home.rglob("*") if p.is_file())
    assert not [a for a in authors if a.encode() in blob]
    exports = "".join(p.read_text(encoding="utf-8") for p in out.rglob("*") if p.is_file())
    assert "[removed]" not in exports and "I am a bot" not in exports
    stats = json.loads((out / "stats.json").read_text(encoding="utf-8"))
    assert stats["removed_or_deleted_pct"]["posts"] > 50     # this recording is mostly removed posts
    assert stats["counts"]["comments"] == 138 and stats["top_signal_phrases"]


def test_export_before_build_gives_a_plain_message(home):
    result = runner.invoke(app, ["export", "r/Bookkeeping"])
    assert result.exit_code == 1 and "reddit-miner build r/bookkeeping" in result.output
