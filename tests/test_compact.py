"""Compact export: top N comments per thread plus OP replies and signal matches."""

from __future__ import annotations

import json

from typer.testing import CliRunner

from reddit_miner import build as build_mod
from reddit_miner import export as export_mod
from reddit_miner.cli import app
from reddit_miner.export import (PARENT_OMITTED, compact_thread, est_tokens, preview_export,
                                 run_export, thread_markdown)

from conftest import make_comment, make_post

runner = CliRunner()
quiet = lambda s: None  # noqa: E731


def thread(comments, matched=None):
    return {"id": "t1", "url": "https://www.reddit.com/r/t/comments/t1/x/", "title": "Title",
            "body": "body", "flair": None, "score": 10.0, "score_breakdown": {"upvotes": 5},
            "num_comments": sum(1 for c in comments if c["author"] is not None),
            "created": "2026-10-10T00:00:00Z", "matched_signals": matched or {},
            "promo_suspect": False, "op_reply_count": 0, "domains": {}, "money_mentions": [],
            "brand_candidates": [], "comments": comments}


def c(cid, depth, score, text="plain words", author="u_aaaaaa"):
    return {"id": cid, "author": author, "depth": depth, "score": score, "text": text}


def shape(t):
    return [(x["id"], x["depth"], x["text"] if x["author"] is None else None) for x in t["comments"]]


def test_keeps_the_top_n_by_score_in_reading_order():
    t = thread([c("a", 0, 5), c("b", 0, 50), c("c", 0, 1), c("d", 0, 20), c("e", 0, 9)])
    out = compact_thread(t, 2, None)
    assert shape(out) == [("b", 0, None), ("d", 0, None)]
    assert (out["comments_shown"], out["comments_total"]) == (2, 5)
    assert len(t["comments"]) == 5                               # the original is untouched


def test_keeps_op_replies_and_signal_matches_beyond_the_top_n():
    t = thread([c("top", 0, 99), c("op", 0, 1, author="u_op0000"),
                c("sig", 0, 0, text="This is such a NIGHTMARE honestly"),
                c("promo", 0, 0, text="check out my shop"), c("low", 0, 2)],
               matched={"complaint": {"nightmare": 1}, "noise_filter": {"check out my": 1}})
    out = compact_thread(t, 1, "u_op0000")
    assert [x["id"] for x in out["comments"]] == ["top", "op", "sig"]   # noise matches do not count
    assert (out["comments_shown"], out["comments_total"]) == (3, 5)


def test_parent_omitted_marker_keeps_the_reply_structure():
    comments = [c("a", 0, 1), c("a1", 1, 80), c("a2", 1, 70), c("a2x", 2, 1),
                c("b", 0, 90), c("b1", 1, 2), c("b1x", 2, 60), c("b1y", 2, 55), c("z", 0, 0)]
    out = compact_thread(thread(comments), 5, None)
    assert shape(out) == [
        ("a", 0, PARENT_OMITTED),            # a was dropped, one marker for both of its replies
        ("a1", 1, None), ("a2", 1, None),
        ("b", 0, None),
        ("b1", 1, PARENT_OMITTED),           # b1 dropped, under the kept b
        ("b1x", 2, None), ("b1y", 2, None)]
    marker = out["comments"][0]
    assert marker == {"id": "a", "author": None, "depth": 0, "score": None, "text": "[parent omitted]"}
    assert (out["comments_shown"], out["comments_total"]) == (5, 9)   # markers are not counted


def test_deep_kept_comment_under_several_dropped_ancestors_gets_one_marker():
    comments = [c("a", 0, 1), c("b", 1, 1), c("c", 2, 1), c("d", 3, 99)]
    assert shape(compact_thread(thread(comments), 1, None)) == [
        ("c", 0, PARENT_OMITTED), ("d", 1, None)]


def test_deleted_parent_placeholders_stay_deleted_and_are_never_counted():
    gone = {"id": "gone", "author": None, "depth": 0, "score": None, "text": "[deleted parent]"}
    out = compact_thread(thread([gone, c("kid", 1, 9), c("other", 0, 1)]), 1, None)
    assert shape(out) == [("gone", 0, "[deleted parent]"), ("kid", 1, None)]
    assert (out["comments_shown"], out["comments_total"]) == (1, 2)


def test_markdown_says_how_many_comments_are_shown():
    comments = [c(f"k{i}", 0, 5000 - i) for i in range(4906)]
    md = thread_markdown(compact_thread(thread(comments), 40, None), "t")
    assert "- Showing 40 of 4,906 comments (compact export" in md
    assert md.count("- **u_aaaaaa**") == 40
    assert "Showing" not in thread_markdown(thread(comments[:3]), "t")   # full export: no line
    marked = thread_markdown(compact_thread(thread([c("a", 0, 1), c("a1", 1, 9)]), 1, None), "t")
    assert "- [parent omitted]\n  - **u_aaaaaa**" in marked


def seed_big(conn, cfg, seed, n_threads=6, n_comments=150):
    posts, comments = [], []
    for i in range(n_threads):
        posts.append(make_post(f"p{i}", title=f"What is the worst thing {i}", author=f"op{i}",
                               selftext="Tell me. " + "context " * 30, score=100 - i))
        for j in range(n_comments):
            author = f"op{i}" if j == 140 else f"user{i}_{j}"
            body = "it is a nightmare here" if j == 145 else f"reply {i}-{j} " + "word " * 40
            parent = f"c{i}_{j - 1}" if j % 10 == 5 else None
            comments.append(make_comment(f"c{i}_{j}", f"p{i}", parent=parent, author=author,
                                         body=body, score=1000 - j, created_utc=1_700_000_100 + j))
    seed(posts, comments)
    build_mod.build(conn, cfg, "testsub", "en", quiet)


def test_compact_export_applies_to_jsonl_markdown_and_chunks(conn, cfg, seed):
    seed_big(conn, cfg, seed)
    cfg.chunk_tokens = 6000
    full = run_export(conn, cfg, "testsub", 0, 100, quiet, compact=0)
    out = cfg.exports_dir / "testsub"
    full_tokens = sum(full["chunk_tokens"])
    assert full["compact"] == 0 and "comments_total" not in (out / "threads.jsonl").read_text("utf-8")

    result = run_export(conn, cfg, "testsub", 0, 100, quiet, compact=40)
    assert result["compact"] == 40 and result["chunks"] < full["chunks"]
    assert sum(result["chunk_tokens"]) < full_tokens / 3
    assert max(result["chunk_tokens"]) <= 6000
    threads = [json.loads(line) for line in (out / "threads.jsonl").read_text("utf-8").splitlines()]
    assert len(threads) == 6
    for t in threads:
        assert t["comments_total"] == 150 and t["comments_shown"] == 42 and t["num_comments"] == 150
        real = [x for x in t["comments"] if x["author"] is not None]
        assert len(real) == 42                                     # top 40 + OP reply + signal
        assert any("nightmare" in x["text"] for x in real)
        assert sum(x["text"] == PARENT_OMITTED for x in t["comments"]) >= 1
    md = (out / "threads_md" / "p0.md").read_text("utf-8")
    assert "- Showing 42 of 150 comments (compact export" in md
    chunks = sorted((out / "chunks").glob("chunk_*.md"))
    text = "".join(p.read_text("utf-8") for p in chunks)
    assert text.count("- Showing 42 of 150 comments") == 6
    assert len(chunks) == result["chunks"] and len(chunks) < 6     # several threads per chunk
    with open(out / "pain_candidates.csv", encoding="utf-8-sig") as fh:
        assert len(fh.readlines()) == 7                            # the CSV is not affected


def test_preview_matches_what_the_export_writes(conn, cfg, seed):
    seed_big(conn, cfg, seed)
    cfg.chunk_tokens = 6000
    for compact in (0, 40):
        preview = preview_export(conn, cfg, "testsub", 0, 100, compact)
        result = run_export(conn, cfg, "testsub", 0, 100, quiet, compact=compact)
        assert preview["chunks"] == result["chunks"] and preview["compact"] == compact
        assert abs(preview["chunk_tokens"] - sum(result["chunk_tokens"])) < 0.02 * preview["chunk_tokens"]
        assert preview["comments_total"] == 900
        assert preview["comments_shown"] == (252 if compact else 900)
    assert not list((cfg.exports_dir / "nothing").glob("*"))        # preview writes no files
    jsonl = (cfg.exports_dir / "testsub" / "threads.jsonl").read_text("utf-8")
    assert abs(preview["jsonl_tokens"] - est_tokens(jsonl)) < 0.02 * preview["jsonl_tokens"]


def test_compact_is_automatic_for_projects_with_more_than_20000_comments(conn, cfg, seed,
                                                                         monkeypatch):
    seed_big(conn, cfg, seed, n_threads=2, n_comments=60)
    assert export_mod.compact_default(conn, "testsub") == 0          # 120 comments: full export
    assert run_export(conn, cfg, "testsub", 0, 100, quiet)["compact"] == 0
    monkeypatch.setattr(export_mod, "COMPACT_AUTO_COMMENTS", 100)    # stand-in for 20,000
    assert export_mod.compact_default(conn, "testsub") == 40
    assert run_export(conn, cfg, "testsub", 0, 100, quiet)["compact"] == 40
    assert run_export(conn, cfg, "testsub", 0, 100, quiet, compact=0)["compact"] == 0   # explicit off
    assert export_mod.COMPACT_DEFAULT == 40


def test_cli_compact_flag(home, conn, cfg, seed):
    seed_big(conn, cfg, seed, n_threads=2, n_comments=60)
    conn.commit()
    result = runner.invoke(app, ["export", "r/TestSub", "--compact", "10"])
    assert result.exit_code == 0, result.output
    assert "compact: top 10 comments per thread" in result.output
    first = json.loads((home / "exports" / "testsub" / "threads.jsonl").read_text("utf-8").splitlines()[0])
    assert first["comments_shown"] == 10 and first["comments_total"] == 60
    plain = runner.invoke(app, ["export", "r/TestSub"])
    assert plain.exit_code == 0 and "compact:" not in plain.output
    assert runner.invoke(app, ["export", "r/TestSub", "--compact", "-1"]).exit_code == 1
    assert "--compact" in runner.invoke(app, ["export", "--help"]).output


def test_chunks_are_filled_with_later_threads_that_still_fit():
    from reddit_miner.export import _rank_ranges, pack_chunks

    def sized(tid, chars):
        return thread([c(f"{tid}x", 0, 1, text="w" * chars)]) | {"id": tid, "title": f"T {tid}"}

    limit = 2000                                  # tokens; 1,700 usable = 6,800 characters
    threads = [sized("big1", 4500), sized("big2", 4500), sized("big3", 4500),
               sized("s1", 1200), sized("s2", 1200), sized("s3", 1200)]
    chunks = pack_chunks(threads, "t", limit)
    assert [ch["thread_ids"] for ch in chunks] == [["big1", "s1"], ["big2", "s2"], ["big3", "s3"]]
    assert all(est_tokens(ch["body"]) <= limit - 300 for ch in chunks)
    placed = [tid for ch in chunks for tid in ch["thread_ids"]]
    assert sorted(placed) == sorted(t["id"] for t in threads)          # each thread exactly once
    assert _rank_ranges([1, 2, 3, 7, 9, 10]) == "1-3, 7, 9-10" and _rank_ranges([4]) == "4"
