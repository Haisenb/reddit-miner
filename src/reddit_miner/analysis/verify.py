"""Checks on everything a model returns.

- Every comment id must be one that was asked for; a label for any other id is dropped.
- Every quote must be an exact substring of that comment's stored text after whitespace and
  curly-quote normalisation (and at most 25 words); otherwise the quote becomes null and the
  rest of the label is kept.
- Entity ids must exist; names of new entities are merged by normalised name and alias.
Both counts are returned so the report can state them.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field

QUOTE_MAX_WORDS = 25
_QUOTES = str.maketrans({"‘": "'", "’": "'", "‚": "'", "‛": "'",
                         "′": "'", "“": '"', "”": '"', "„": '"',
                         "‟": '"', "″": '"', " ": " "})


def normalise(text: str | None) -> str:
    return re.sub(r"\s+", " ", (text or "").translate(_QUOTES)).strip()


def quote_ok(quote: str | None, text: str) -> bool:
    q = normalise(quote)
    return bool(q) and len(q.split()) <= QUOTE_MAX_WORDS and q in normalise(text)


def text_hash(text: str) -> str:
    return hashlib.sha256(normalise(text).encode("utf-8")).hexdigest()[:16]


def entity_key(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", (name or "").lower())


class Entities:
    """The analysis's entity list: scan entities plus new ones met while labelling."""

    def __init__(self, entities: list[dict] | None = None):
        self.items: list[dict] = []
        self._index: dict[str, str] = {}
        for e in entities or []:
            self.add(e.get("name", ""), e.get("type", "other"), e.get("aliases") or [],
                     eid=e.get("eid"))

    def lookup(self, name_or_eid: str | None) -> str | None:
        if not name_or_eid:
            return None
        if any(e["eid"] == name_or_eid for e in self.items):
            return name_or_eid
        return self._index.get(entity_key(name_or_eid))

    def add(self, name: str, type_: str = "other", aliases: list[str] | None = None,
            eid: str | None = None) -> str | None:
        name = (name or "").strip()
        if not entity_key(name):
            return None
        found = self.lookup(name) or next(
            (self._index[entity_key(a)] for a in aliases or [] if entity_key(a) in self._index),
            None)
        if found:
            for alias in [name, *(aliases or [])]:
                self._index.setdefault(entity_key(alias), found)
            return found
        taken = {e["eid"] for e in self.items}
        if not eid or eid in taken or not re.fullmatch(r"e\d+", eid):
            n = len(self.items) + 1
            while f"e{n}" in taken:
                n += 1
            eid = f"e{n}"
        self.items.append({"eid": eid, "name": name, "type": type_ or "other",
                           "aliases": [a for a in aliases or [] if entity_key(a)]})
        for alias in [name, *(aliases or [])]:
            self._index.setdefault(entity_key(alias), eid)
        return eid

    def name(self, eid: str) -> str | None:
        return next((e["name"] for e in self.items if e["eid"] == eid), None)


@dataclass
class Checked:
    labels: dict[str, dict] = field(default_factory=dict)   # cid -> verified label
    dropped_bad_id: int = 0
    quotes_nulled: int = 0
    duplicates: int = 0


def check_labels(raw: list[dict], wanted: set[str], texts: dict[str, str],
                 known_cids: set[str], entities: Entities) -> Checked:
    """Verify one batch's labels. `wanted`: the ids asked for; `texts`: cid -> comment text;
    `known_cids`: every id in the thread (for reply_relation.to)."""
    out = Checked()
    for label in raw:
        cid = label["cid"]
        if cid not in wanted:
            out.dropped_bad_id += 1
            continue
        if cid in out.labels:
            out.duplicates += 1
            continue
        label = dict(label)
        if label.get("quote") is not None and not quote_ok(label["quote"], texts[cid]):
            label["quote"] = None
            out.quotes_nulled += 1
        for new in label.get("new_entities") or []:
            entities.add(new["name"], new.get("type", "other"))
        stances, seen = [], set()
        for s in label.get("stances") or []:
            eid = entities.lookup(s["eid"])
            if eid and eid not in seen:
                seen.add(eid)
                stances.append({"eid": eid, "position": s["position"]})
        label["stances"] = stances
        outcome = dict(label.get("outcome") or {"type": "none"})
        outcome["eid"] = entities.lookup(outcome.get("eid"))
        label["outcome"] = outcome
        relation = dict(label.get("reply_relation") or {"type": "none"})
        if relation.get("to") not in known_cids:
            relation["to"] = None
        if relation["to"] is None and relation.get("type") not in (None, "none"):
            relation["type"] = "none"
        label["reply_relation"] = relation
        out.labels[cid] = label
    return out


# ---- the cache format ----------------------------------------------------------------------
# Cached labels must not depend on one analysis: comment ids become Reddit ids and entity ids
# become entity names. They are mapped back when another analysis reuses them.

def to_cache(label: dict, reddit_of: dict[str, str], entities: Entities, text: str) -> dict:
    out = {k: v for k, v in label.items() if k != "cid"}
    out["stances"] = [{"entity": entities.name(s["eid"]), "position": s["position"]}
                      for s in label["stances"]]
    outcome = dict(label["outcome"])
    outcome["entity"] = entities.name(outcome.pop("eid")) if outcome.get("eid") else None
    out["outcome"] = outcome
    relation = dict(label["reply_relation"])
    relation["to"] = reddit_of.get(relation["to"]) if relation.get("to") else None
    out["reply_relation"] = relation
    out["text_hash"] = text_hash(text)
    return out


def from_cache(cached: dict, cid: str, cid_of: dict[str, str], entities: Entities) -> dict:
    label = {k: v for k, v in cached.items() if k != "text_hash"}
    label["cid"] = cid
    label["stances"] = []
    for s in cached.get("stances") or []:
        eid = entities.add(s["entity"]) if s.get("entity") else None
        if eid:
            label["stances"].append({"eid": eid, "position": s["position"]})
    outcome = dict(cached.get("outcome") or {"type": "none"})
    name = outcome.pop("entity", None)
    outcome["eid"] = entities.add(name) if name else None
    label["outcome"] = outcome
    relation = dict(cached.get("reply_relation") or {"type": "none"})
    relation["to"] = cid_of.get(relation["to"]) if relation.get("to") else None
    label["reply_relation"] = relation
    for new in cached.get("new_entities") or []:
        entities.add(new["name"], new.get("type", "other"))
    return label
