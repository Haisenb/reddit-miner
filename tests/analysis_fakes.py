"""Helpers for the analysis tests: a downloaded thread, AI settings, and a fake model that
answers each pass from what it was actually sent. No network."""

from __future__ import annotations

import json
import re

from reddit_miner import db, fetch_thread
from reddit_miner.analysis import runner
from reddit_miner.api import ArcticShiftClient
from reddit_miner.llm import keys, service
from reddit_miner.llm.fake import FakeLLMServer, FakeProvider

from test_thread_fetch import PID, thread_rows

MODEL = "fake/model-1"
VISION = "fake/vision-1"
LINE = re.compile(r"^\s*\[(c\d+) [^\]]*\] (.*)$", re.M)


def fetch_thread_into(conn, cfg, server):
    post, comments = thread_rows()
    server.posts, server.comments = [post], comments
    client = ArcticShiftClient(cfg)
    try:
        fetch_thread.run(conn, cfg, client, PID)
    finally:
        client.close()


def add_image(conn, cfg, data: bytes = b"\x89PNG\r\n\x1a\nfake image bytes", position: int = 1):
    out = cfg.exports_dir / "testsub" / "analyses" / PID / "media"
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"{position:02d}_image.png"
    path.write_bytes(data)
    conn.execute("INSERT OR REPLACE INTO thread_media (post_id, position, kind, url, local_path, "
                 "width, height, caption, mime, bytes, status, updated_at) VALUES "
                 "(?,?,?,?,?,?,?,?,?,?,?,?)",
                 (PID, position, "image", f"https://i.redd.it/x{position}.png",
                  path.relative_to(cfg.home).as_posix(), 10, 10, "A tier list", "image/png",
                  len(data), "ok", db.now_ts()))
    conn.commit()


def configure_ai(home, *, vision: bool = False, context: int = 32000, budget: float = 0.5,
                 parallel: int = 2, price=(1.0, 2.0)):
    models = {MODEL: {"context_length": context, "input_per_m": price[0],
                      "output_per_m": price[1]}}
    if vision:
        models[VISION] = {"context_length": 32000, "input_per_m": 1.0, "output_per_m": 2.0,
                          "vision": True}
    service.update(home, provider="openrouter", slots={"scan": MODEL, "vision": VISION
                                                       if vision else ""},
                   models=models, budget_usd=budget, parallel_batches=parallel)
    keys.set_key("openrouter", "sk-or-test-key-0000")


class SmartModel:
    """Answers vision, scan and label requests. Switches make it misbehave on purpose."""

    def __init__(self):
        self.calls = {"vision": 0, "scan": 0, "label": 0, "synthesize": 0}
        self.bodies: dict[str, list[dict]] = {"vision": [], "scan": [], "label": [],
                                              "synthesize": []}
        self.topic_kind = "health"
        self.synth_junk = 0                   # answer the next N synthesize calls with junk
        self.synth_bad_ids = False
        self.omit_once: set[str] = set()      # leave these ids out the first time
        self.omit_always: set[str] = set()
        self.unknown_id = False               # add a label for an id that was not sent
        self.fake_quote: set[str] = set()     # give these ids a quote that is not in the text
        self.malformed_batches: set[int] = set()   # label call numbers answered with junk
        self.scan_bad_ids = False

    def __call__(self, body: dict):
        system = body["messages"][0]["content"]
        user = body["messages"][1]["content"]
        if "You describe the images" in system:
            return self.vision(body, user)
        if "You read one Reddit post" in system:
            return self.scan(body, user)
        if "You write the answer part of a report" in system:
            return self.synthesize(body, user)
        if "You label Reddit comments" in system or "could not be used" in json.dumps(
                body["messages"][-1]):
            return self.label(body, body["messages"][1]["content"])
        raise AssertionError("unexpected request")

    def vision(self, body, user):
        self.calls["vision"] += 1
        self.bodies["vision"].append(body)
        positions = [int(m) for m in re.findall(r"Image (\d+)", json.dumps(user))]
        return json.dumps({"images": [{
            "position": p, "shows": "A tier list of nootropics in rows S to D.",
            "text_transcribed": "S: 9-Me-BC, TAK-653\nD: Noopept, Semax",
            "items": [{"name": "9-Me-BC", "type": "product", "tier": "S"},
                      {"name": "Noopept", "type": "product", "tier": "D", "dose": "10 mg"}],
            "uncertain": None} for p in positions]})

    def scan(self, body, user):
        self.calls["scan"] += 1
        self.bodies["scan"].append(body)
        ids = [m.group(1) for m in LINE.finditer(user)]
        cite = ids[:2] + (["c999"] if self.scan_bad_ids else [])
        return json.dumps({
            "post_summary": "People discuss a stack.", "post_main_claim": "Is this stack good?",
            "entities": [{"eid": "e1", "name": "Tier 1 stack", "type": "stack",
                          "aliases": ["T1"]},
                         {"eid": "e2", "name": "Noopept", "type": "product", "aliases": []}],
            "found": {"stance_debate": {"present": True, "approx_comments": 5,
                                        "example_cids": cite},
                      "outcome_reports": {"present": True, "approx_comments": 3,
                                          "example_cids": []}},
            "options": [
                {"id": "a", "title": "Which tier works best", "why": "people take sides",
                 "evidence_cids": cite},
                {"id": "b", "title": "What helped people", "why": "outcome reports",
                 "evidence_cids": ids[2:3] or ids[:1]},
                {"id": "c", "title": "Nothing real", "why": "invented", "evidence_cids":
                 ["c998"]}],
            "clarifying_question": "What do you want to improve?", "default_option": "b"})

    def synthesize(self, body, user):
        self.calls["synthesize"] += 1
        self.bodies["synthesize"].append(body)
        if self.synth_junk:
            self.synth_junk -= 1
            return "no"
        reasons = re.findall(r"^  (c\d+) (e\d+) (\w+): ", user, re.M)
        groups: dict = {}
        for cid, eid, outcome in reasons:
            groups.setdefault((eid, outcome), []).append(cid)
        clusters = [{"eid": e, "outcome": o, "label": f"{o} as reported", "cids": c}
                    for (e, o), c in groups.items()]
        support = re.findall(r"^  for (c\d+) ", user, re.M)
        roots = re.findall(r"^THREAD root_cid (c\d+)", user, re.M)
        extra = ["c9999"] if self.synth_bad_ids else []
        return json.dumps({
            "topic_kind": self.topic_kind,
            "answer": {"summary": "Commenters who tried the stack mostly report a benefit.",
                       "best_fit_for_situation": [
                           {"eid": "e1", "why": "most reports are positive",
                            "support_cids": support[:2] + extra, "against_cids": [],
                            "confidence": "medium", "confidence_reason": "see the table"}]
                       + ([{"eid": "e404", "why": "x", "support_cids": [],
                            "against_cids": [], "confidence": "low",
                            "confidence_reason": ""}] if self.synth_bad_ids else []),
                       "what_would_change_this": "More reports from people with poor sleep.",
                       "caveats": ["Small sample."]},
            "reason_clusters": clusters,
            "arguments": [{"root_cid": r, "topic": "Is it worth it", "resolved": "unclear",
                           "sides": [{"position": "yes", "cids": [r]}]} for r in roots]})

    def label(self, body, user):
        self.calls["label"] += 1
        self.bodies["label"].append(body)
        if self.calls["label"] in self.malformed_batches:
            return "I am not going to answer in JSON {"
        wanted = re.search(r"LABEL THESE: (.*)$", user, re.M).group(1).split(", ")
        texts = {m.group(1): m.group(2) for m in LINE.finditer(user)}
        labels = []
        for cid in wanted:
            if cid in self.omit_always:
                continue
            if cid in self.omit_once:
                self.omit_once.discard(cid)
                continue
            words = texts[cid].split()
            quote = "a sentence nobody wrote here" if cid in self.fake_quote \
                else " ".join(words[:3])
            labels.append({
                "cid": cid, "relevance": "on_topic", "evidence_type": "opinion",
                "claim": f"claim of {cid}", "stances": [{"eid": "e1", "position": "for"},
                                                         {"eid": "e77", "position": "against"}],
                "outcome": {"type": "benefited", "eid": "Noopept", "reason": "felt sharper",
                            "duration": "2 weeks"},
                "conditions": [{"name": "poor sleep", "role": "background"}],
                "reply_relation": {"to": "c1", "type": "agrees"}, "sentiment": 1,
                "quote": quote, "new_entities": [{"name": "L-theanine", "type": "ingredient"}]})
        if self.unknown_id:
            labels.append({**labels[0], "cid": "c4242"})
        return json.dumps({"labels": labels})


def fake_provider(monkeypatch, model: SmartModel | None = None, *, vision: bool = False):
    """Make every analysis use a FakeProvider answered by `model`."""
    model = model or SmartModel()
    server = FakeLLMServer(default=model)

    def make(home, models):
        provider = FakeProvider(server, slots={"scan": models["scan"], "label": models["label"],
                                               "synthesize": models["synthesize"],
                                               "vision": models.get("vision")})
        for m in {v for v in provider.slots.values() if v}:     # the analysis's own prices
            provider.models[m] = runner.info_of(models, m)
        return provider

    monkeypatch.setattr(runner, "make_provider", make)
    return model, server
