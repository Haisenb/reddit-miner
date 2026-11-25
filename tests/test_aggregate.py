"""Phase 4: every formula on a hand-built labelled thread. All expected numbers below were worked
out by hand from the fixture (see the comments), not by running the code.

The thread (cid: parent, author, score):

    c1  (top)  u_a  50   for e1, benefited e1 "better focus", poor sleep (background)
      c2  c1   u_b  10   against e1, disputes
        c3  c2 u_a   4   for e1 + against e2, benefited e1 "Better focus", Poor sleep (worked), disputes
          c4 c3 u_c  2   for e2, corrects
      c5  c1   u_d   8   for e1, no_benefit e1 "no effect", ADHD (failed), agrees
      c6  c1   u_e   1   against e1, adverse e2 "headaches", "poor  sleep!" (background), disputes
      c7  c1   u_f   3   NOISE: against e1, adverse e1, disputes   -> left out of every count
    c8  (top)  u_g  30   neutral e3, not_tried e3 (not an outcome), question
      c9  c8   u_h   5   for e3, mixed e3 "helped a bit", ADHD (background), asks
    c10 (top)  deleted parent placeholder, not labelled
      c11 c10  u_i   7   mixed e2, benefited e2 "calmer"
    c12 (top)  skipped as low value, not labelled
"""

from __future__ import annotations

import math

import pytest

from reddit_miner.analysis import aggregate

ENTITIES = [{"eid": "e1", "name": "Tier 1 stack", "type": "stack"},
            {"eid": "e2", "name": "Noopept", "type": "product"},
            {"eid": "e3", "name": "Sleep hygiene", "type": "approach"}]

TREE = {"c1": None, "c2": "c1", "c3": "c2", "c4": "c3", "c5": "c1", "c6": "c1", "c7": "c1",
        "c8": None, "c9": "c8", "c10": None, "c11": "c10", "c12": None}


def L(cid, author, score, replies, evidence, stances, outcome=None, conditions=(), relation=None,
      sentiment=0, relevance="on_topic", claim=None, quote=None):
    return {"cid": cid, "author": author, "score": score, "reply_count": replies,
            "relevance": relevance, "evidence_type": evidence, "claim": claim or f"claim {cid}",
            "stances": [{"eid": e, "position": p} for e, p in stances],
            "outcome": {"type": outcome[0], "eid": outcome[1], "reason": outcome[2],
                        "duration": None} if outcome else {"type": "none", "eid": None,
                                                           "reason": None, "duration": None},
            "conditions": [{"name": n, "role": r} for n, r in conditions],
            "reply_relation": {"to": TREE.get(cid), "type": relation or "none"},
            "sentiment": sentiment, "quote": quote}


LABELS = [
    L("c1", "u_a", 50, 4, "personal_experience", [("e1", "for")],
      ("benefited", "e1", "better focus"), [("poor sleep", "background")], sentiment=2,
      quote="worked for me"),
    L("c2", "u_b", 10, 1, "opinion", [("e1", "against")], relation="disputes", sentiment=-1),
    L("c3", "u_a", 4, 1, "personal_experience", [("e1", "for"), ("e2", "against")],
      ("benefited", "e1", "Better focus"), [("Poor sleep", "reason_it_worked")],
      relation="disputes", sentiment=1),
    L("c4", "u_c", 2, 0, "cites_study", [("e2", "for")], relation="corrects", sentiment=0),
    L("c5", "u_d", 8, 0, "secondhand", [("e1", "for")], ("no_benefit", "e1", "no effect"),
      [("ADHD", "reason_it_failed")], relation="agrees", sentiment=1),
    L("c6", "u_e", 1, 0, "opinion", [("e1", "against")], ("adverse", "e2", "headaches"),
      [("poor  sleep!", "background")], relation="disputes", sentiment=-2, relevance="tangent"),
    L("c7", "u_f", 3, 0, "joke", [("e1", "against")], ("adverse", "e1", "lol"),
      relation="disputes", sentiment=-2, relevance="noise"),
    L("c8", "u_g", 30, 1, "question", [("e3", "neutral")], ("not_tried", "e3", None)),
    L("c9", "u_h", 5, 0, "personal_experience", [("e3", "for")], ("mixed", "e3", "helped a bit"),
      [("ADHD", "background")], relation="asks", sentiment=1),
    L("c11", "u_i", 7, 0, "opinion", [("e2", "mixed")], ("benefited", "e2", "calmer"),
      sentiment=1),
]


def cids(items):
    return [i["cid"] for i in items]


def test_noise_is_left_out():
    assert [l["cid"] for l in aggregate.usable(LABELS)] == \
        ["c1", "c2", "c3", "c4", "c5", "c6", "c8", "c9", "c11"]
    assert aggregate.build(LABELS, TREE, ENTITIES)["noise"] == 1


def test_stance_by_entity():
    rows = {r["eid"]: r for r in aggregate.stance_by_entity(LABELS, ENTITIES)}
    assert [r["eid"] for r in aggregate.stance_by_entity(LABELS, ENTITIES)] == ["e1", "e2", "e3"]
    e1 = rows["e1"]
    # for: c1 c3 c5; against: c2 c6 (c7 is noise); personal experience: c1 c3
    assert (e1["for"], e1["against"], e1["mixed"], e1["neutral"], e1["total"]) == (3, 2, 0, 0, 5)
    assert e1["personal_experience"] == 2
    assert cids(e1["top_for"]) == ["c1", "c5", "c3"]          # by score 50, 8, 4
    assert cids(e1["top_against"]) == ["c2", "c6"]            # 10, 1
    assert e1["top_for"][0] == {"cid": "c1", "score": 50, "claim": "claim c1",
                                "quote": "worked for me"}
    e2 = rows["e2"]
    assert (e2["for"], e2["against"], e2["mixed"], e2["neutral"], e2["total"]) == (1, 1, 1, 0, 3)
    assert e2["personal_experience"] == 1 and cids(e2["top_for"]) == ["c4"]
    e3 = rows["e3"]
    assert (e3["for"], e3["neutral"], e3["total"], e3["personal_experience"]) == (1, 1, 2, 1)
    assert e3["top_against"] == []


def test_top_lists_break_score_ties_by_reply_count():
    a = L("c20", "u_x", 5, 0, "opinion", [("e1", "for")])
    b = L("c21", "u_y", 5, 3, "opinion", [("e1", "for")])
    assert cids(aggregate.top([a, b])) == ["c21", "c20"]


def test_outcomes_by_entity_without_clusters():
    rows = {r["eid"]: r for r in aggregate.outcomes_by_entity(LABELS, ENTITIES)}
    e1 = rows["e1"]   # c1 c3 benefited, c5 no_benefit (c7 noise)
    assert (e1["benefited"], e1["no_benefit"], e1["mixed"], e1["adverse"], e1["total"]) == \
        (2, 1, 0, 0, 3)
    assert e1["reasons"] == [
        {"label": "better focus", "outcome": "benefited", "count": 2, "cids": ["c1", "c3"]},
        {"label": "no effect", "outcome": "no_benefit", "count": 1, "cids": ["c5"]}]
    assert (rows["e2"]["benefited"], rows["e2"]["adverse"], rows["e2"]["total"]) == (1, 1, 2)
    assert (rows["e3"]["mixed"], rows["e3"]["total"]) == (1, 1)    # not_tried is no outcome


def test_reason_clusters_are_recounted_by_python():
    clusters = [{"eid": "e1", "outcome": "benefited", "label": "sharper focus",
                 "cids": ["c1", "c3", "c5", "c99"]},          # c5 is no_benefit, c99 unknown
                {"eid": "e1", "outcome": "benefited", "label": "duplicate", "cids": ["c1"]}]
    e1 = next(r for r in aggregate.outcomes_by_entity(LABELS, ENTITIES, clusters)
              if r["eid"] == "e1")
    assert e1["reasons"] == [
        {"label": "sharper focus", "outcome": "benefited", "count": 2, "cids": ["c1", "c3"]},
        {"label": "other reasons", "outcome": "no_benefit", "count": 1, "cids": ["c5"]}]


def test_condition_matrix():
    rows = aggregate.condition_matrix(LABELS)
    assert [(r["condition"], r["eid"]) for r in rows] == [
        ("poor sleep", "e1"), ("ADHD", "e1"), ("ADHD", "e3"), ("poor sleep", "e2")]
    first = rows[0]   # c1 background + c3 reason_it_worked, both benefited e1
    assert (first["benefited"], first["no_benefit"], first["cids"]) == (2, 0, ["c1", "c3"])
    assert first["role_counts"] == {"reason_it_worked": 1, "reason_it_failed": 0,
                                    "background": 1}
    adhd_e1 = rows[1]
    assert (adhd_e1["no_benefit"], adhd_e1["role_counts"]["reason_it_failed"]) == (1, 1)
    assert (rows[2]["mixed"], rows[3]["adverse"], rows[3]["cids"]) == (1, 1, ["c6"])


def test_argument_threads():
    (thread,) = aggregate.argument_threads(LABELS, TREE)
    # subtree of c1: c2 c3 c4 c5 c6 (+ c7 noise). disputes/corrects: c2 c3 c4 c6 = 4 >= 3
    assert thread == {"root_cid": "c1", "topic": None, "participants": 5, "replies": 5,
                      "disputes": 4, "agrees": 1, "sides": [], "resolved": None}
    notes = [{"root_cid": "c1", "topic": "Does T1 work?", "resolved": "no", "sides": [
        {"position": "it works", "cids": ["c1", "c3", "c5", "c9"]},     # c9 is outside
        {"position": "it does not", "cids": ["c2", "c6", "c7"]}]}]     # c7 is noise
    (thread,) = aggregate.argument_threads(LABELS, TREE, notes)
    assert thread["topic"] == "Does T1 work?" and thread["resolved"] == "no"
    assert thread["sides"] == [
        {"position": "it works", "cids": ["c1", "c3", "c5"], "total_score": 62},   # 50+4+8
        {"position": "it does not", "cids": ["c2", "c6"], "total_score": 11}]      # 10+1


def test_argument_threshold_is_three():
    fewer = [l if l["cid"] != "c6" else {**l, "reply_relation": {"to": "c1", "type": "none"}}
             for l in LABELS]
    fewer = [l if l["cid"] != "c4" else {**l, "reply_relation": {"to": "c3", "type": "asks"}}
             for l in fewer]
    assert aggregate.argument_threads(fewer, TREE) == []      # only c2 and c3 remain


def test_contested_score_formula_and_list():
    assert aggregate.contested_score(0, 0, 5) == 0.0
    assert aggregate.contested_score(3, 1, 4) == pytest.approx(0.75 * math.log(5))
    # c1's direct replies: c2 c5 c6 (c7 is noise) -> 3 replies, disputes c2 c6, agrees c5
    assert aggregate.most_contested(LABELS, TREE) == [
        {"cid": "c1", "claim": "claim c1", "contested_score": round(2 / 3 * math.log(4), 3),
         "disputes": 2, "agrees": 1, "replies": 3, "score": 50}]
    assert round(2 / 3 * math.log(4), 3) == 0.924


def test_analytics():
    a = aggregate.analytics(LABELS, ENTITIES, TREE)
    # sentiments of c1 c2 c3 c4 c5 c6 c8 c9 c11: 2 -1 1 0 1 -2 0 1 1
    assert a["sentiment_distribution"] == {"-2": 1, "-1": 1, "0": 2, "1": 4, "2": 1}
    assert a["evidence_type_distribution"] == {"personal_experience": 3, "secondhand": 1,
                                               "cites_study": 1, "opinion": 3, "question": 1,
                                               "joke": 0}
    # e1: c1 c2 c3 c5 c6 -> (2-1+1+1-2)/5 = 0.2; e2: c3 c4 c6 c11 -> (1+0-2+1)/4 = 0;
    # e3: c8 c9 -> 0.5
    assert a["mentions"] == [
        {"eid": "e1", "name": "Tier 1 stack", "type": "stack", "comments": 5,
         "avg_sentiment": 0.2},
        {"eid": "e2", "name": "Noopept", "type": "product", "comments": 4, "avg_sentiment": 0.0},
        {"eid": "e3", "name": "Sleep hygiene", "type": "approach", "comments": 2,
         "avg_sentiment": 0.5}]
    claims = a["most_upvoted_claims"]
    assert cids(claims["for"]) == ["c1", "c5", "c9", "c3", "c4"]        # 50 8 5 4 2
    assert cids(claims["against"]) == ["c2", "c3", "c6"]                # 10 4 1
    assert cids(claims["benefited"]) == ["c1", "c11", "c3"]             # 50 7 4
    assert cids(claims["no_benefit"]) == ["c5"]
    assert cids(a["most_contested"]) == ["c1"]


def test_build_has_every_computed_section():
    out = aggregate.build(LABELS, TREE, ENTITIES)
    assert set(out) == {"stance_by_entity", "outcomes_by_entity", "condition_matrix",
                        "argument_threads", "analytics", "noise"}
