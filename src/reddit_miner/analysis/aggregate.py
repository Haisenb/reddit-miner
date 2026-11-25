"""Pure-Python analytics over verified labels. The model never counts: every number in a
report comes from here.

Input: `labels`, one dict per labelled comment (the label fields plus cid, score, reply_count,
author), and `tree`, {cid: parent cid or None} for every comment in the thread (placeholders
included), so subtrees can be walked.

Rules (also stated in report.md's method section):
- Labelled-only: labels with relevance "noise" are left out of every count except coverage.
- "Disputes" counts replies labelled disputes or corrects; "agrees" counts agrees.
- Top lists: sorted by Reddit score, ties broken by reply count (then by id).
- Contested score: disputes / (disputes + agrees) * ln(1 + replies), over a comment's direct
  replies only (non-noise labelled ones), for comments with at least 3 such replies.
- Argument thread: a top-level comment and its subtree, kept when at least 3 non-noise
  labelled comments in the subtree dispute or correct the comment they answer.
"""

from __future__ import annotations

import math
import re
from collections import Counter, defaultdict

POSITIONS = ("for", "against", "mixed", "neutral")
OUTCOME_TYPES = ("benefited", "no_benefit", "mixed", "adverse")
ROLES = ("reason_it_worked", "reason_it_failed", "background")
EVIDENCE = ("personal_experience", "secondhand", "cites_study", "opinion", "question", "joke")
SENTIMENTS = ("-2", "-1", "0", "1", "2")
DISPUTING = ("disputes", "corrects")
TOP_N = 5
CONTESTED_MIN_REPLIES = 3
ARGUMENT_MIN_DISPUTES = 3


def usable(labels: list[dict]) -> list[dict]:
    return [l for l in labels if l.get("relevance") != "noise"]


def rank_key(label: dict):
    return (-(label.get("score") or 0), -(label.get("reply_count") or 0), _cid_num(label["cid"]))


def _cid_num(cid: str) -> int:
    try:
        return int(cid[1:])
    except (TypeError, ValueError):
        return 0


def item(label: dict) -> dict:
    return {"cid": label["cid"], "score": label.get("score"), "claim": label.get("claim"),
            "quote": label.get("quote")}


def top(labels: list[dict], n: int = TOP_N) -> list[dict]:
    return [item(l) for l in sorted(labels, key=rank_key)[:n]]


def contested_score(disputes: int, agrees: int, replies: int) -> float:
    if disputes + agrees == 0:
        return 0.0
    return disputes / (disputes + agrees) * math.log(1 + replies)


def condition_key(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (name or "").lower()).strip()


# ---- sections ----------------------------------------------------------------------------------

def stance_by_entity(labels: list[dict], entities: list[dict]) -> list[dict]:
    names = {e["eid"]: e["name"] for e in entities}
    rows: dict[str, dict] = {}
    for l in usable(labels):
        for s in l.get("stances") or []:
            eid = s["eid"]
            if eid not in names:
                continue
            row = rows.setdefault(eid, {"eid": eid, "name": names[eid],
                                        **{p: 0 for p in POSITIONS},
                                        "personal_experience": 0, "_for": [], "_against": []})
            row[s["position"]] += 1
            if l.get("evidence_type") == "personal_experience":
                row["personal_experience"] += 1
            if s["position"] == "for":
                row["_for"].append(l)
            elif s["position"] == "against":
                row["_against"].append(l)
    out = []
    for row in rows.values():
        row["top_for"] = top(row.pop("_for"))
        row["top_against"] = top(row.pop("_against"))
        row["total"] = sum(row[p] for p in POSITIONS)
        out.append(row)
    return sorted(out, key=lambda r: (-r["total"], _cid_num(r["eid"])))


def outcome_reasons(labels: list[dict]) -> dict[str, list[dict]]:
    """Raw reasons per entity: [{cid, outcome, reason}] (input for the model's clustering)."""
    found: dict[str, list[dict]] = defaultdict(list)
    for l in usable(labels):
        o = l.get("outcome") or {}
        if o.get("type") in OUTCOME_TYPES and o.get("eid"):
            found[o["eid"]].append({"cid": l["cid"], "outcome": o["type"],
                                    "reason": o.get("reason") or ""})
    return dict(found)


def outcomes_by_entity(labels: list[dict], entities: list[dict],
                       clusters: list[dict] | None = None) -> list[dict]:
    """Outcome counts per entity and reasons. `clusters` (from the model) only group the reasons:
    each cluster keeps the cids that really have that entity and outcome, each cid is used once,
    and the count is recomputed here. Reasons no cluster took become "other" per outcome."""
    names = {e["eid"]: e["name"] for e in entities}
    raw = outcome_reasons(labels)
    out = []
    for eid, reasons in raw.items():
        if eid not in names:
            continue
        counts = Counter(r["outcome"] for r in reasons)
        by_key = {(r["cid"], r["outcome"]) for r in reasons}
        used: set[str] = set()
        grouped = []
        for c in clusters or []:
            if c.get("eid") != eid:
                continue
            cids = []
            for cid in c.get("cids") or []:
                if (cid, c.get("outcome")) in by_key and cid not in used:
                    used.add(cid)
                    cids.append(cid)
            if cids:
                grouped.append({"label": c["label"], "outcome": c["outcome"],
                                "count": len(cids), "cids": sorted(cids, key=_cid_num)})
        leftover: dict[str, list[str]] = defaultdict(list)
        for r in reasons:
            if r["cid"] not in used:
                leftover[r["outcome"]].append(r["cid"])
        if clusters is None:      # no clustering yet: one entry per distinct reason text
            texts: dict[tuple, list[str]] = defaultdict(list)
            for r in reasons:
                texts[(r["outcome"], r["reason"].strip().lower() or "(no reason given)")].append(
                    r["cid"])
            grouped = [{"label": text, "outcome": outcome, "count": len(cids),
                        "cids": sorted(cids, key=_cid_num)}
                       for (outcome, text), cids in texts.items()]
        else:
            grouped += [{"label": "other reasons", "outcome": outcome, "count": len(cids),
                         "cids": sorted(cids, key=_cid_num)}
                        for outcome, cids in leftover.items()]
        grouped.sort(key=lambda g: (-g["count"], OUTCOME_TYPES.index(g["outcome"]), g["label"]))
        out.append({"eid": eid, "name": names[eid], **{t: counts.get(t, 0) for t in OUTCOME_TYPES},
                    "total": len(reasons), "reasons": grouped})
    return sorted(out, key=lambda r: (-r["total"], _cid_num(r["eid"])))


def condition_matrix(labels: list[dict]) -> list[dict]:
    rows: dict[tuple, dict] = {}
    spelled: dict[str, Counter] = defaultdict(Counter)
    for l in usable(labels):
        o = l.get("outcome") or {}
        eid = o.get("eid") if o.get("type") in OUTCOME_TYPES else None
        for c in l.get("conditions") or []:
            key = condition_key(c.get("name"))
            if not key:
                continue
            spelled[key][c["name"].strip()] += 1
            row = rows.setdefault((key, eid), {"key": key, "eid": eid,
                                               **{t: 0 for t in OUTCOME_TYPES},
                                               "role_counts": {r: 0 for r in ROLES}, "cids": []})
            if o.get("type") in OUTCOME_TYPES and l["cid"] not in row["cids"]:
                row[o["type"]] += 1
            row["role_counts"][c.get("role", "background")] += 1
            if l["cid"] not in row["cids"]:
                row["cids"].append(l["cid"])
    out = []
    for row in rows.values():
        row["condition"] = spelled[row.pop("key")].most_common(1)[0][0]
        row["cids"] = sorted(row["cids"], key=_cid_num)
        out.append(row)
    return sorted(out, key=lambda r: (-len(r["cids"]), r["condition"].lower(), r["eid"] or ""))


def children_of(tree: dict[str, str | None]) -> dict[str, list[str]]:
    kids: dict[str, list[str]] = defaultdict(list)
    for cid, parent in tree.items():
        if parent:
            kids[parent].append(cid)
    for v in kids.values():
        v.sort(key=_cid_num)
    return kids


def subtree(root: str, kids: dict[str, list[str]]) -> list[str]:
    out, stack = [], list(reversed(kids.get(root, [])))
    while stack:
        cid = stack.pop()
        out.append(cid)
        stack.extend(reversed(kids.get(cid, [])))
    return out


def argument_threads(labels: list[dict], tree: dict[str, str | None],
                     notes: list[dict] | None = None) -> list[dict]:
    """The structure and counts; `notes` (from the model) add topic, sides and resolved.
    A side keeps only cids inside its thread; its total_score is computed here."""
    by_cid = {l["cid"]: l for l in usable(labels)}
    kids = children_of(tree)
    notes_by_root = {n.get("root_cid"): n for n in notes or []}
    out = []
    for root in sorted((c for c, p in tree.items() if not p), key=_cid_num):
        members = subtree(root, kids)
        labelled = [by_cid[c] for c in members if c in by_cid]
        disputes = sum(1 for l in labelled if (l.get("reply_relation") or {}).get("type")
                       in DISPUTING)
        if disputes < ARGUMENT_MIN_DISPUTES:
            continue
        agrees = sum(1 for l in labelled
                     if (l.get("reply_relation") or {}).get("type") == "agrees")
        people = {l.get("author") for l in labelled if l.get("author")}
        if root in by_cid and by_cid[root].get("author"):
            people.add(by_cid[root]["author"])
        thread = {"root_cid": root, "topic": None, "participants": len(people),
                  "replies": len(labelled), "disputes": disputes, "agrees": agrees,
                  "sides": [], "resolved": None}
        note = notes_by_root.get(root)
        if note:
            inside = set(members) | {root}
            thread["topic"] = note.get("topic")
            thread["resolved"] = note.get("resolved")
            for side in note.get("sides") or []:
                cids = sorted({c for c in side.get("cids") or [] if c in inside and c in by_cid},
                              key=_cid_num)
                if cids:
                    thread["sides"].append({
                        "position": side.get("position"), "cids": cids,
                        "total_score": sum(by_cid[c].get("score") or 0 for c in cids)})
        out.append(thread)
    return sorted(out, key=lambda t: (-t["disputes"], -t["replies"], _cid_num(t["root_cid"])))


def most_contested(labels: list[dict], tree: dict[str, str | None]) -> list[dict]:
    by_cid = {l["cid"]: l for l in usable(labels)}
    kids = children_of(tree)
    rows = []
    for cid, label in by_cid.items():
        direct = [by_cid[k] for k in kids.get(cid, []) if k in by_cid]
        if len(direct) < CONTESTED_MIN_REPLIES:
            continue
        d = sum(1 for l in direct if (l.get("reply_relation") or {}).get("type") in DISPUTING)
        a = sum(1 for l in direct if (l.get("reply_relation") or {}).get("type") == "agrees")
        score = contested_score(d, a, len(direct))
        if score > 0:
            rows.append({"cid": cid, "claim": label.get("claim"),
                         "contested_score": round(score, 3), "disputes": d, "agrees": a,
                         "replies": len(direct), "score": label.get("score")})
    rows.sort(key=lambda r: (-r["contested_score"], -(r["score"] or 0), _cid_num(r["cid"])))
    return rows[:TOP_N]


def analytics(labels: list[dict], entities: list[dict], tree: dict[str, str | None]) -> dict:
    use = usable(labels)
    sentiment = {k: 0 for k in SENTIMENTS}
    for l in use:
        sentiment[str(int(l.get("sentiment") or 0))] += 1
    evidence = {k: 0 for k in EVIDENCE}
    for l in use:
        evidence[l["evidence_type"]] += 1
    mentions = []
    for e in entities:
        hits = [l for l in use if e["eid"] in {s["eid"] for s in l.get("stances") or []}
                or (l.get("outcome") or {}).get("eid") == e["eid"]]
        if hits:
            mentions.append({"eid": e["eid"], "name": e["name"], "type": e.get("type", "other"),
                             "comments": len(hits),
                             "avg_sentiment": round(sum(l.get("sentiment") or 0 for l in hits)
                                                    / len(hits), 2)})
    mentions.sort(key=lambda m: (-m["comments"], _cid_num(m["eid"])))

    def with_stance(position):
        return [l for l in use if any(s["position"] == position for s in l.get("stances") or [])]

    def with_outcome(kind):
        return [l for l in use if (l.get("outcome") or {}).get("type") == kind]

    return {
        "sentiment_distribution": sentiment,
        "evidence_type_distribution": evidence,
        "mentions": mentions,
        "most_upvoted_claims": {"for": top(with_stance("for")),
                                "against": top(with_stance("against")),
                                "benefited": top(with_outcome("benefited")),
                                "no_benefit": top(with_outcome("no_benefit"))},
        "most_contested": most_contested(labels, tree),
    }


def build(labels: list[dict], tree: dict[str, str | None], entities: list[dict],
          clusters: list[dict] | None = None, notes: list[dict] | None = None) -> dict:
    """Every computed section of the report."""
    return {
        "stance_by_entity": stance_by_entity(labels, entities),
        "outcomes_by_entity": outcomes_by_entity(labels, entities, clusters),
        "condition_matrix": condition_matrix(labels),
        "argument_threads": argument_threads(labels, tree, notes),
        "analytics": analytics(labels, entities, tree),
        "noise": len(labels) - len(usable(labels)),
    }
