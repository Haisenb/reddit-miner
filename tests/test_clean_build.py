"""Cleaning rules, tree rebuild, dedupe, author hashing and deleted-content handling."""

from __future__ import annotations

import json

from reddit_miner import build as build_mod
from reddit_miner import db
from reddit_miner.clean import PLACEHOLDER, assemble_tree, normalise_ws
from reddit_miner.config import hash_author, parse_subreddit

from conftest import make_comment, make_post


def node(cid, parent=None, body="text", **over):
    row = {"id": cid, "parent_id": f"t1_{parent}" if parent else "t3_post", "body": body,
           "is_deleted": 0, "is_bot": 0, "author_hash": f"u_{cid}", "score": 1, "created_utc": 100}
    row.update(over)
    if row["is_deleted"]:
        row["body"] = None
    return row


def shape(tree):
    return [(n["id"], n["depth"]) for n in tree]


def thread(conn, pid):
    row = conn.execute("SELECT * FROM threads WHERE id=?", (pid,)).fetchone()
    return None if row is None else {**dict(row), "comments": json.loads(row["comments"])}


def run_build(conn, cfg, sub="testsub", lang="en"):
    return build_mod.build(conn, cfg, sub, lang, lambda s: None)


# ---- author hashing --------------------------------------------------------------------------

def test_author_hash_is_stable_salted_and_anonymous():
    h = hash_author("Some_User", "salt-a")
    assert h == hash_author("Some_User", "salt-a") == hash_author("some_user", "salt-a")
    assert h.startswith("u_") and len(h) == 8 and all(c in "0123456789abcdef" for c in h[2:])
    assert h != hash_author("Some_User", "salt-b")          # the salt matters
    assert h != hash_author("Other_User", "salt-a")
    assert "some_user" not in h.lower()
    assert hash_author("[deleted]", "salt-a") is None and hash_author(None, "salt-a") is None


def test_salt_is_created_once_in_a_local_config_file(tmp_path):
    from reddit_miner.config import load_config
    first = load_config(tmp_path)
    assert len(first.salt) >= 16 and (tmp_path / "config.yaml").exists()
    assert load_config(tmp_path).salt == first.salt
    assert first.rate_limit_per_sec == 1.0 and first.chunk_tokens == 25000


def test_raw_author_names_are_never_stored(conn, cfg, seed):
    seed([make_post("p1", author="VeryRecognisableName")],
         [make_comment("c1", "p1", author="AnotherRealPerson")])
    run_build(conn, cfg)
    conn.close()
    raw = b"".join(p.read_bytes() for p in cfg.home.iterdir() if p.name.startswith("reddit_miner.db"))
    assert b"VeryRecognisableName" not in raw and b"AnotherRealPerson" not in raw
    assert hash_author("VeryRecognisableName", cfg.salt).encode() in raw


def test_parse_subreddit():
    assert parse_subreddit("r/Bookkeeping") == parse_subreddit("/r/bookkeeping/") == "bookkeeping"
    assert parse_subreddit("AskReddit") == "askreddit"


# ---- tree rebuild ----------------------------------------------------------------------------

def test_tree_is_rebuilt_from_parent_ids_with_depth():
    rows = [node("a"), node("b", "a"), node("c", "b"), node("d", "a"), node("e"),
            node("f", "e"), node("g", "c")]
    tree = assemble_tree(rows[::-1])                        # input order must not matter
    assert shape(tree) == [("a", 0), ("b", 1), ("c", 2), ("g", 3), ("d", 1), ("e", 0), ("f", 1)]
    assert all(n["text"] == "text" and not n["placeholder"] for n in tree)


def test_siblings_are_ordered_by_score_then_time():
    rows = [node("low", score=1, created_utc=1), node("high", score=50, created_utc=9),
            node("old", score=5, created_utc=1), node("new", score=5, created_utc=2)]
    assert [n["id"] for n in assemble_tree(rows)] == ["high", "old", "new", "low"]


def test_deleted_leaf_is_dropped():
    tree = assemble_tree([node("a"), node("gone", "a", is_deleted=1)])
    assert shape(tree) == [("a", 0)]


def test_deleted_parent_with_surviving_child_becomes_placeholder():
    tree = assemble_tree([node("gone", is_deleted=1), node("kid", "gone"),
                          node("gone2", "kid", is_deleted=1)])
    assert shape(tree) == [("gone", 0), ("kid", 1)]
    placeholder = tree[0]
    assert placeholder["text"] == PLACEHOLDER == "[deleted parent]"
    assert placeholder["author"] is None and placeholder["placeholder"] is True
    assert tree[1]["author"] == "u_kid" and tree[1]["text"] == "text"


def test_chain_of_deleted_parents_is_kept_only_down_to_the_survivor():
    rows = [node("d1", is_deleted=1), node("d2", "d1", is_deleted=1), node("live", "d2"),
            node("d3", "d1", is_deleted=1), node("d4", "d3", is_deleted=1)]
    tree = assemble_tree(rows)
    assert shape(tree) == [("d1", 0), ("d2", 1), ("live", 2)]   # the dead branch d3/d4 is gone
    assert [n["placeholder"] for n in tree] == [True, True, False]


def test_empty_comments_are_dropped():
    tree = assemble_tree([node("a"), node("blank", body="   \n  "), node("none", body=None)])
    assert shape(tree) == [("a", 0)]


def test_bots_are_dropped_with_the_replies_to_them():
    rows = [node("bot", is_bot=1, body="I am a bot"), node("reply", "bot"), node("human")]
    assert shape(assemble_tree(rows)) == [("human", 0)]


def test_comment_with_missing_parent_is_attached_at_top_level():
    tree = assemble_tree([node("orphan", "not_in_data"), node("a")])
    assert sorted(shape(tree)) == [("a", 0), ("orphan", 0)]


def test_duplicates_are_dropped_unless_a_reply_survives_below():
    rows = [node("orig"), node("dup_leaf"), node("dup_parent"), node("kid", "dup_parent")]
    tree = assemble_tree(rows, duplicate_ids={"dup_leaf", "dup_parent"})
    assert sorted(shape(tree)) == [("dup_parent", 0), ("kid", 1), ("orig", 0)]
    assert not any(n["placeholder"] for n in tree)


def test_whitespace_is_normalised_but_wording_is_untouched():
    text = "  Line   one\t\twith  gaps \r\n\r\n\r\n\r\nLine two!!  Don't   REWRITE me.  "
    assert normalise_ws(text) == "Line one with gaps\n\nLine two!! Don't REWRITE me."
    assert normalise_ws(None) == ""


# ---- build: dedupe, deleted content, op replies ----------------------------------------------

def test_known_bots_are_flagged_at_ingest_and_dropped_at_build(conn, cfg, seed):
    seed([make_post("p1"), make_post("botpost", author="AutoModerator", title="Weekly thread")],
         [make_comment("c1", "p1", author="AutoModerator", body="I am a bot"),
          make_comment("c2", "p1", author="automoderator"),
          make_comment("c3", "p1", body="a human comment")])
    assert conn.execute("SELECT COUNT(*) FROM comments WHERE is_bot=1").fetchone()[0] == 2
    run_build(conn, cfg)
    assert [c["text"] for c in thread(conn, "p1")["comments"]] == ["a human comment"]
    assert thread(conn, "botpost") is None


def test_exact_duplicate_comments_are_removed(conn, cfg, seed):
    seed([make_post("p1"), make_post("p2", title="Other")], [
        make_comment("c1", "p1", author="spammer", body="Buy  my thing", created_utc=10),
        make_comment("c2", "p1", author="spammer", body="Buy my thing", created_utc=20),
        make_comment("c3", "p2", author="spammer", body="Buy my thing", created_utc=30),
        make_comment("c4", "p1", author="someone_else", body="Buy my thing", created_utc=40),
        make_comment("c5", "p1", author="[deleted]", body="same anon text", created_utc=50),
        make_comment("c6", "p1", author="[deleted]", body="same anon text", created_utc=60),
        make_comment("c7", "p2", author="[deleted]", body="same anon text", created_utc=70),
    ])
    stats = run_build(conn, cfg)
    assert stats["duplicate_comments"] == 3                 # c2, c3 and c6
    assert {c["id"] for c in thread(conn, "p1")["comments"]} == {"c1", "c4", "c5"}
    assert {c["id"] for c in thread(conn, "p2")["comments"]} == {"c7"}


def test_duplicate_posts_keep_the_most_discussed_copy(conn, cfg, seed):
    seed([make_post("first", title="Same", selftext="same body", num_comments=1),
          make_post("repost", title="Same", selftext="same  body", num_comments=9),
          make_post("other_author", title="Same", selftext="same body", author="someone")], [])
    stats = run_build(conn, cfg)
    assert stats["duplicate_posts"] == 1
    assert thread(conn, "first") is None and thread(conn, "repost") and thread(conn, "other_author")


def test_upsert_by_id_never_duplicates_rows(conn, cfg):
    for score in (1, 5):
        db.upsert_posts(conn, [make_post("p1", score=score)], cfg)
        db.upsert_comments(conn, [make_comment("c1", "p1", score=score)], cfg)
    assert conn.execute("SELECT COUNT(*), MAX(score) FROM posts").fetchone()[:] == (1, 5)
    assert conn.execute("SELECT COUNT(*), MAX(score) FROM comments").fetchone()[:] == (1, 5)


def test_deleted_text_is_never_stored_indexed_or_shown(conn, cfg, seed):
    seed([make_post("gone_body", title="Title survives", selftext="[removed]"),
          make_post("mod_removed", title="Removed by a mod", selftext="SECRET original text",
                    removed_by_category="moderator"),
          make_post("all_gone", title="Nothing left", selftext="[deleted]"),
          make_post("reddit_removed", title="[ Removed by Reddit ]", selftext="[ Removed by Reddit ]")],
         [make_comment("c1", "gone_body", body="[deleted]", author="[deleted]"),
          make_comment("c2", "gone_body", parent="c1", body="reply under a vanished comment"),
          make_comment("c3", "gone_body", body="[ Removed by Reddit ]"),
          make_comment("c4", "mod_removed", body="still here"),
          make_comment("c5", "all_gone", body="[removed]")])
    assert conn.execute("SELECT body, is_deleted FROM comments WHERE id='c1'").fetchone()[:] == (None, 1)
    assert conn.execute("SELECT COUNT(*) FROM comments WHERE body LIKE '%emoved%' OR "
                        "body LIKE '%deleted%'").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM posts WHERE body IS NOT NULL").fetchone()[0] == 0
    run_build(conn, cfg)

    t = thread(conn, "gone_body")
    assert t["title"] == "Title survives" and t["body"] == "[deleted]"
    assert [(c["text"], c["depth"]) for c in t["comments"]] == [
        ("[deleted parent]", 0), ("reply under a vanished comment", 1)]
    assert t["comments"][0]["author"] is None and t["comments"][1]["author"].startswith("u_")
    assert thread(conn, "mod_removed")["body"] == "[deleted]"
    assert thread(conn, "all_gone") is None                 # nothing survives: thread dropped
    assert thread(conn, "reddit_removed") is None
    everything = json.dumps([dict(r) for r in conn.execute("SELECT * FROM threads")])
    everything += json.dumps([dict(r) for r in conn.execute("SELECT * FROM threads_fts")])
    assert "SECRET" not in everything and "[removed]" not in everything
    assert conn.execute("SELECT COUNT(*) FROM threads_fts WHERE threads_fts MATCH 'secret'").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM threads_fts WHERE threads_fts MATCH 'survives'").fetchone()[0] == 1


def test_op_reply_count_counts_comments_by_the_post_author(conn, cfg, seed):
    seed([make_post("p1", author="the_op"), make_post("p2", author="[deleted]", title="Anon")], [
        make_comment("c1", "p1", author="helper", body="try this"),
        make_comment("c2", "p1", parent="c1", author="the_op", body="tried it, did not work because X"),
        make_comment("c3", "p1", author="THE_OP", body="also tried that, no luck"),
        make_comment("c4", "p1", author="the_op", body="[deleted]"),
        make_comment("c5", "p2", author="[deleted]", body="anonymous reply"),
    ])
    run_build(conn, cfg)
    assert thread(conn, "p1")["op_reply_count"] == 2
    assert thread(conn, "p2")["op_reply_count"] == 0        # unknown authors never match


def test_only_posts_whose_comments_were_fetched_become_threads(conn, cfg):
    db.upsert_posts(conn, [make_post("fetched")], cfg, comments_fetched_at=1)
    db.upsert_posts(conn, [make_post("not_fetched", title="Other")], cfg)
    run_build(conn, cfg)
    assert thread(conn, "fetched") and thread(conn, "not_fetched") is None


def test_rebuild_replaces_previous_threads(conn, cfg, seed):
    seed([make_post("p1")], [make_comment("c1", "p1")])
    run_build(conn, cfg)
    run_build(conn, cfg)
    assert conn.execute("SELECT COUNT(*) FROM threads").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM threads_fts").fetchone()[0] == 1


# ---- typed user mentions ---------------------------------------------------------------------

def test_typed_user_mentions_are_scrubbed_at_build(conn, cfg, seed):
    from reddit_miner.clean import scrub_mentions
    seed([make_post("p1", title="Thanks u/HelpfulPerson!", selftext="As /u/Some_One-99 said, see "
                    "reddit.com/u/LinkName. Paths like menu/urls and cpu/gpu stay as they are.")],
         [make_comment("c1", "p1", body="Agree with u/HelpfulPerson and (u/Other_1)."),
          make_comment("c2", "p1", parent="c1", body="No mention here, value/unit is fine.")])
    run_build(conn, cfg)
    t = thread(conn, "p1")
    assert t["title"] == "Thanks u/[user]!"
    assert t["body"] == ("As u/[user] said, see reddit.com/u/[user]. Paths like menu/urls and "
                         "cpu/gpu stay as they are.")
    assert [c["text"] for c in t["comments"]] == [
        "Agree with u/[user] and (u/[user]).", "No mention here, value/unit is fine."]
    stored = json.dumps([dict(r) for r in conn.execute("SELECT * FROM threads")])
    stored += json.dumps([dict(r) for r in conn.execute("SELECT * FROM threads_fts")])
    for name in ("HelpfulPerson", "Some_One-99", "LinkName", "Other_1"):
        assert name not in stored
    assert scrub_mentions("u/a_b-c, /u/Xy9 and email@u/x") == "u/[user], u/[user] and email@u/[user]"


# ---- fetch --keep-mod-removed ----------------------------------------------------------------

def _removed_posts():
    return [make_post("mod_live", title="Removed by a mod", selftext="original mod-removed text",
                      removed_by_category="moderator", author="a1"),
            make_post("automod_live", title="Held by automod", selftext="original filtered text",
                      removed_by_category="automod_filtered", author="a2"),
            make_post("mod_dead", title="Removed, no replies", selftext="text nobody replied to",
                      removed_by_category="moderator", author="a3"),
            make_post("reddit_live", title="Removed by Reddit", selftext="reddit-removed text",
                      removed_by_category="reddit", author="a4"),
            make_post("author_live", title="Deleted by author", selftext="author-deleted text",
                      removed_by_category="deleted", author="a5"),
            make_post("mod_notext", title="Mod removed, text gone", selftext="[removed]",
                      removed_by_category="moderator", author="a6")]


def _removed_comments():
    return [make_comment(f"c_{p}", p, body=f"surviving reply on {p}")
            for p in ("mod_live", "automod_live", "reddit_live", "author_live", "mod_notext")]


def test_removed_post_text_is_not_kept_by_default(conn, cfg):
    db.upsert_posts(conn, _removed_posts(), cfg, comments_fetched_at=1)
    db.upsert_comments(conn, _removed_comments(), cfg)
    assert conn.execute("SELECT COUNT(*) FROM posts WHERE body IS NOT NULL").fetchone()[0] == 0
    assert {r[0] for r in conn.execute("SELECT DISTINCT removed_by FROM posts")} == {
        "moderator", "automod_filtered", "reddit", "deleted"}
    run_build(conn, cfg)
    assert thread(conn, "mod_live")["body"] == "[deleted]" and thread(conn, "mod_dead") is None


def test_keep_mod_removed_keeps_text_only_for_mod_removals_with_surviving_comments(conn, cfg):
    db.upsert_posts(conn, _removed_posts(), cfg, comments_fetched_at=1, keep_mod_removed=True)
    db.upsert_comments(conn, _removed_comments(), cfg)
    stored = {r["id"]: r["body"] for r in conn.execute("SELECT id, body FROM posts")}
    assert stored["reddit_live"] is None and stored["author_live"] is None   # never kept
    assert stored["mod_notext"] is None
    assert conn.execute("SELECT MIN(body_deleted) FROM posts").fetchone()[0] == 1   # still counted
    run_build(conn, cfg)
    assert thread(conn, "mod_live")["body"] == "original mod-removed text"
    assert thread(conn, "mod_live")["removed_by"] == "moderator"
    assert thread(conn, "automod_live")["body"] == "original filtered text"
    assert thread(conn, "mod_dead") is None                  # no surviving comments: dropped
    for other in ("reddit_live", "author_live", "mod_notext"):
        assert thread(conn, other)["body"] == "[deleted]" and thread(conn, other)["removed_by"] is None
    everything = json.dumps([dict(r) for r in conn.execute("SELECT * FROM threads")])
    everything += json.dumps([dict(r) for r in conn.execute("SELECT * FROM threads_fts")])
    assert "nobody replied" not in everything and "reddit-removed" not in everything
    from reddit_miner.export import load_threads, thread_markdown
    kept = next(t for t in load_threads(conn, "testsub", 0) if t["id"] == "mod_live")
    assert kept["removed_by"] == "moderator"
    assert "- Removed by: moderator" in thread_markdown(kept, "testsub")
