"""Pain-signal phrase matching and the explainable thread score."""

from __future__ import annotations

import math
import re
import shutil
from importlib import resources
from pathlib import Path

import yaml

CATEGORIES = ("complaint", "wish", "workaround", "willingness_to_pay", "emotional_trigger",
              "switching_intent", "noise_filter")

# Points per hit. A hit in the post counts double; hits per category are capped so that one
# giant thread cannot win on volume alone.
WEIGHTS = {"complaint": 3.0, "wish": 4.0, "workaround": 4.0, "willingness_to_pay": 6.0,
           "emotional_trigger": 3.0, "switching_intent": 4.0}
POST_HIT_MULTIPLIER = 2
HIT_CAP = 8
UPVOTE_WEIGHT = 2.0        # x log10(1 + upvotes)
COMMENT_WEIGHT = 3.0       # x log10(1 + comments)
OP_BOOST_PER_REPLY = 0.05  # of the base score, from 2 OP replies up
OP_BOOST_CAP = 0.20        # never more than +20% of the base score
PROMO_PENALTY = 0.40       # promo_suspect threads lose 40%; they are never deleted


def signals_path(home: Path, lang: str) -> Path:
    name = "signals.yaml" if lang == "en" else f"signals.{lang}.yaml"
    path = home / name
    if not path.exists():
        packaged = resources.files("reddit_miner") / "defaults" / name
        if not packaged.is_file():
            raise ValueError(f"No signals file for language '{lang}'. Create {path} with the "
                             f"seven lists ({', '.join(CATEGORIES)}).")
        with resources.as_file(packaged) as src:
            shutil.copyfile(src, path)   # user-editable copy in the data folder
    return path


def _phrase_pattern(phrase: str) -> str:
    words = [re.escape(w).replace("'", "['’]") for w in phrase.lower().replace("’", "'").split()]
    return r"(?<!\w)" + r"\s+".join(words) + r"(?!\w)"


class Signals:
    def __init__(self, lists: dict[str, list[str]]):
        self.lists = {c: [str(p).strip() for p in (lists.get(c) or []) if str(p).strip()]
                      for c in CATEGORIES}
        self._compiled: dict[str, tuple[re.Pattern, list[str]]] = {}
        for category, phrases in self.lists.items():
            if not phrases:
                continue
            ordered = sorted(set(phrases), key=lambda p: (-len(p), p))   # longest match first
            pattern = "|".join(f"(?P<p{i}>{_phrase_pattern(p)})" for i, p in enumerate(ordered))
            self._compiled[category] = (re.compile(pattern, re.IGNORECASE), ordered)

    @classmethod
    def load(cls, home: Path, lang: str = "en") -> "Signals":
        path = signals_path(home, lang)
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        if not isinstance(data, dict):
            raise ValueError(f"{path} must contain the lists: {', '.join(CATEGORIES)}")
        return cls(data)

    def match(self, text: str) -> dict[str, dict[str, int]]:
        """{category: {phrase: hits}} for one piece of text."""
        hits: dict[str, dict[str, int]] = {}
        for category, (regex, phrases) in self._compiled.items():
            for m in regex.finditer(text):
                phrase = phrases[int(m.lastgroup[1:])]
                bucket = hits.setdefault(category, {})
                bucket[phrase] = bucket.get(phrase, 0) + 1
        return hits


def score_thread(post_hits: dict, comment_hits: dict, upvotes: int, num_comments: int,
                 op_reply_count: int) -> tuple[float, dict, dict, bool]:
    """Return (score, breakdown, matched_signals, promo_suspect). Every number is explained."""
    breakdown_signals = {}
    matched: dict[str, dict[str, int]] = {}
    signal_points = 0.0
    for category in CATEGORIES:
        in_post, in_comments = post_hits.get(category, {}), comment_hits.get(category, {})
        if not in_post and not in_comments:
            continue
        phrases = dict(in_comments)
        for phrase, n in in_post.items():
            phrases[phrase] = phrases.get(phrase, 0) + n
        matched[category] = dict(sorted(phrases.items(), key=lambda kv: (-kv[1], kv[0])))
        if category == "noise_filter":
            continue
        n_post, n_comments = sum(in_post.values()), sum(in_comments.values())
        points = WEIGHTS[category] * min(POST_HIT_MULTIPLIER * n_post + n_comments, HIT_CAP)
        breakdown_signals[category] = {"post_hits": n_post, "comment_hits": n_comments,
                                       "points": round(points, 2)}
        signal_points += points

    upvote_points = UPVOTE_WEIGHT * math.log10(1 + max(upvotes, 0))
    comment_points = COMMENT_WEIGHT * math.log10(1 + max(num_comments, 0))
    base = signal_points + upvote_points + comment_points
    op_boost = base * min(OP_BOOST_CAP, OP_BOOST_PER_REPLY * op_reply_count) \
        if op_reply_count >= 2 else 0.0
    promo = "noise_filter" in matched
    penalty = PROMO_PENALTY * (base + op_boost) if promo else 0.0
    total = round(base + op_boost - penalty, 2)
    breakdown = {
        "signals": breakdown_signals,
        "signal_points": round(signal_points, 2),
        "upvotes": upvotes, "upvote_points": round(upvote_points, 2),
        "comments": num_comments, "comment_points": round(comment_points, 2),
        "base": round(base, 2),
        "op_reply_count": op_reply_count, "op_boost": round(op_boost, 2),
        "promo_penalty": round(penalty, 2),
        "total": total,
    }
    return total, breakdown, matched, promo
