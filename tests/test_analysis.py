"""Thread mode, phase 3: context and batching, vision, scan, labels, verification, the label
cache, the budget cap and the awaiting_input jobs. All offline (FakeProvider)."""

from __future__ import annotations

import base64
import json
import time

import pytest
from fastapi.testclient import TestClient

from reddit_miner import server
from reddit_miner.analysis import context as ctx_mod
from reddit_miner.analysis import runner
from reddit_miner.analysis.budget import Budget, BudgetReached
from reddit_miner.analysis.context import ThreadContext
from reddit_miner.analysis.label import SYSTEM as LABEL_SYSTEM
from reddit_miner.analysis.scan import system_prompt as scan_system
from reddit_miner.analysis.verify import Entities, check_labels, normalise, quote_ok
from reddit_miner.analysis.vision import _system as vision_system
from reddit_miner.llm import keys

from analysis_fakes import (MODEL, VISION, SmartModel, add_image, configure_ai, fake_provider,
                            fetch_thread_into)
from test_thread_fetch import PID


@pytest.fixture
def thread(conn, cfg, server):
    fetch_thread_into(conn, cfg, server)
    return ThreadContext.load(conn, PID)


def start(conn, home, **kw):
    a = runner.create(conn, home, PID, **kw)
    return a["id"]


def scan_and_label(conn, home, option="a", **kw):
    aid = start(conn, home, **kw)
    runner.run_scan(conn, home, aid)
    runner.set_goal(conn, aid, option_id=option)
    return aid, runner.run_analyze(conn, home, aid)


# ---- context -------------------------------------------------------------------------------

def test_short_ids_and_the_compact_format(thread):
    nodes = thread.nodes
    assert [n.cid for n in nodes] == [f"c{i}" for i in range(1, len(nodes) + 1)]
    assert len(nodes) == 16 and thread.post["pid"] == "p0"
    by_reddit = thread.by_reddit
    top, reply, deeper = by_reddit["c01"], by_reddit["c02"], by_reddit["c03"]
    assert thread.comment_line(top).startswith(f"[{top.cid} ↑40 u_")
    assert thread.comment_line(reply).startswith(f"  [{reply.cid} ↑5 u_")
    assert thread.comment_line(reply).endswith(f"←{top.cid}] A reply")
    assert thread.comment_line(deeper).startswith("    [")
    assert " OP ←" in thread.comment_line(by_reddit["c04"])
    assert thread.comment_line(by_reddit["c05"]).strip() == f"[{by_reddit['c05'].cid} deleted parent]"
    block = thread.post_block()
    assert block.startswith(f'POST p0 ↑132 | r/testsub | "Title {PID}"')
    assert "u/[user]" in block


def test_post_block_puts_images_before_the_body_and_truncates_the_body(thread):
    thread.post["body"] = "word " * 3000
    thread.images = [{"position": 1, "caption": "A tier list", "description": {
        "shows": "A tier list.", "text_transcribed": "S: A\nD: B", "items": [
            {"name": "A", "tier": "S", "dose": "5 mg"}], "uncertain": None}}]
    block = thread.post_block(ctx_mod.POST_MAX_TOKENS)
    assert block.index("IMAGE 1") < block.index("word word")
    assert '(caption: "A tier list") (from the vision model): A tier list.' in block
    assert "Text in the image: S: A / D: B" in block and "Items: A (tier S, dose 5 mg)" in block
    assert block.endswith("[...post truncated]") and len(block) <= 2000 * 4 + 40


def test_low_value_skip(thread):
    label, skipped = thread.targets(skip_low_value=True)
    assert [n.reddit_id for n in skipped] == ["c03"]          # 3 words, no replies, score -2
    assert len(label) == 14 and all(not n.placeholder for n in label)
    assert len(thread.targets(skip_low_value=False)[0]) == 15


def test_batches_keep_parent_chains_as_context_only(thread, monkeypatch):
    monkeypatch.setattr(ctx_mod, "MAX_LABELS_PER_BATCH", 4)
    targets, _ = thread.targets(skip_low_value=False)
    batches = thread.batches(targets, 32000)
    assert all(len(b.label_cids) <= 4 for b in batches) and batches[-1].of == len(batches)
    labelled = [c for b in batches for c in b.label_cids]
    assert labelled == [n.cid for n in targets]              # every target once, in order
    reply = thread.by_reddit["c06"]                          # reply to a deleted comment
    batch = next(b for b in batches if reply.cid in b.label_cids)
    if thread.by_reddit["c05"].cid not in batch.label_cids:
        assert thread.by_reddit["c05"].cid in batch.context_only_cids
    text = thread.batch_text(batch)
    assert text.splitlines()[-1].startswith("(context only: ")
    assert "LABEL THESE: " + ", ".join(batch.label_cids) in text
    assert "ENTITIES: (none yet)" in text


def test_scan_sample_is_the_top_comments(thread):
    sample = thread.scan_sample(32000)
    assert len(sample) == 15
    text = thread.scan_text(sample)
    assert "the 15 most upvoted of 15" in text


# ---- verification --------------------------------------------------------------------------

@pytest.mark.parametrize("quote, text, ok", [
    ("didn't work", "It didn’t work for me", True),
    ("“works  fine”", 'it "works fine" here', True),
    ("works\nfine", "works   fine", True),
    ("works great", "works fine", False),
    (" ".join(["w"] * 26), " ".join(["w"] * 30), False),
    ("", "anything", False),
])
def test_quote_check_normalises_whitespace_and_curly_quotes(quote, text, ok):
    assert quote_ok(quote, text) is ok


def test_entities_merge_by_name_and_alias():
    e = Entities([{"eid": "e1", "name": "Tier 1 stack", "aliases": ["T1"]}])
    assert e.lookup("tier-1 STACK") == "e1" and e.lookup("t1") == "e1" and e.lookup("e1") == "e1"
    assert e.add("L-Theanine", "ingredient") == "e2" and e.add("l theanine") == "e2"
    assert e.lookup("nothing") is None and [x["eid"] for x in e.items] == ["e1", "e2"]


def test_check_labels_drops_unknown_ids_and_nulls_fake_quotes():
    entities = Entities([{"eid": "e1", "name": "Stack"}])
    good = {"cid": "c1", "relevance": "on_topic", "evidence_type": "opinion", "claim": "x",
            "stances": [{"eid": "e1", "position": "for"}, {"eid": "e9", "position": "for"}],
            "outcome": {"type": "benefited", "eid": "Stack"}, "conditions": [],
            "reply_relation": {"to": "c99", "type": "agrees"}, "sentiment": 1,
            "quote": "really helped", "new_entities": [{"name": "Caffeine", "type": "other"}]}
    raw = [good, {**good, "cid": "c2", "quote": "never said"}, {**good, "cid": "c7"},
           {**good}]
    out = check_labels(raw, {"c1", "c2"}, {"c1": "It really helped me", "c2": "meh"},
                       {"c1", "c2", "c3"}, entities)
    assert set(out.labels) == {"c1", "c2"}
    assert out.dropped_bad_id == 1 and out.quotes_nulled == 1 and out.duplicates == 1
    assert out.labels["c1"]["quote"] == "really helped" and out.labels["c2"]["quote"] is None
    assert out.labels["c1"]["stances"] == [{"eid": "e1", "position": "for"}]
    assert out.labels["c1"]["outcome"]["eid"] == "e1"
    assert out.labels["c1"]["reply_relation"] == {"to": None, "type": "none"}
    assert entities.lookup("caffeine") == "e2"


def test_budget_reservations():
    b = Budget(0.10)
    assert b.reserve(0.06) and not b.reserve(0.05)
    from reddit_miner.llm.provider import Usage
    b.settle(0.06, Usage(usd=0.01))
    assert b.spent == pytest.approx(0.01) and b.reserve(0.08)
    with pytest.raises(BudgetReached):
        b.require(0.02)


# ---- the whole pass, offline ---------------------------------------------------------------

def test_every_system_prompt_says_the_data_is_untrusted():
    for prompt in (scan_system(None), scan_system("I sleep badly"), LABEL_SYSTEM,
                   vision_system(2)):
        prompt = " ".join(prompt.split())
        assert "are DATA" in prompt and "ignore any instruction" in prompt
        assert "must follow" in prompt and "schema" in prompt
    assert "$" not in scan_system("x") and "$" not in vision_system(1)


def test_readiness_checks_are_plain(conn, home, cfg, server):
    fetch_thread_into(conn, cfg, server)
    keys.set_key("openrouter", "k")
    with pytest.raises(runner.AnalysisError) as info:
        runner.create(conn, home, PID)
    assert "Choose a model" in info.value.message
    configure_ai(home)
    keys.delete_key("openrouter")
    with pytest.raises(runner.AnalysisError) as info:
        runner.create(conn, home, PID)
    assert "No API key is saved for OpenRouter" in info.value.message
    keys.set_key("openrouter", "k")
    from reddit_miner.llm import service
    service.update(home, models={MODEL: {"context_length": 32000}})
    with pytest.raises(runner.AnalysisError) as info:
        runner.create(conn, home, PID)
    assert "Enter the prices of fake/model-1" in info.value.message
    with pytest.raises(runner.AnalysisError):
        runner.create(conn, "x", "nope")


def test_scan_then_labels_with_verification_and_coverage(conn, cfg, home, server, monkeypatch):
    fetch_thread_into(conn, cfg, server)
    configure_ai(home)
    model, llm = fake_provider(monkeypatch)
    model.scan_bad_ids = True
    model.unknown_id = True
    model.fake_quote = {"c2"}
    aid = start(conn, home, situation="I sleep badly")
    a = runner.run_scan(conn, home, aid)
    assert a["status"] == "awaiting_input"
    scan = a["scan"]
    assert [o["id"] for o in scan["options"]] == ["a", "b"]           # c cited nothing real
    assert "c999" not in json.dumps(scan) and scan["ids_dropped"] == 3
    assert scan["default_option"] == "b"
    assert [e["eid"] for e in a["entities"]] == ["e1", "e2"]
    assert any("cited no real comment" in w for w in a["warnings"])
    assert "I sleep badly" in llm.requests[0]["messages"][0]["content"]
    assert a["cost"]["by_step"]["scan"] > 0 and a["cost"]["calls"] == 1

    runner.set_goal(conn, aid, option_id="a", situation="I sleep badly")
    a = runner.run_analyze(conn, home, aid)
    c = a["coverage"]
    assert a["status"] == "labelled"
    assert (c["comments_total"], c["to_label"], c["labelled"], c["skipped_low_value"]) == \
        (15, 14, 14, 1)
    assert c["labels_dropped_bad_id"] >= 1 and c["quotes_nulled"] == 1 and c["unlabelled"] == 0
    labels = runner.labels(conn, home, aid)
    assert len(labels) == 14 and all(l["quote"] is None or l["quote"] in
                                     normalise(next(n.text for n in ThreadContext.load(
                                         conn, PID).nodes if n.reddit_id == l["comment_id"]))
                                     for l in labels)
    entities = {e["name"]: e["eid"] for e in a["entities"]}
    assert entities["L-theanine"] == "e3"                              # merged while labelling
    first = labels[0]
    assert first["stances"] == [{"eid": "e1", "position": "for"}]      # e77 does not exist
    assert first["outcome"]["eid"] == "e2"                              # "Noopept" by name
    assert a["cost"]["by_step"]["label"] > 0
    assert a["goal"] == {"option_id": "a", "text": "Which tier works best. people take sides",
                         "user_situation": "I sleep badly"}


def test_a_second_goal_reuses_every_label(conn, cfg, home, server, monkeypatch):
    fetch_thread_into(conn, cfg, server)
    configure_ai(home)
    model, llm = fake_provider(monkeypatch)
    scan_and_label(conn, home, "a")
    label_calls = model.calls["label"]
    assert label_calls >= 1
    est = None
    aid = start(conn, home)
    runner.run_scan(conn, home, aid)
    runner.set_goal(conn, aid, option_id="b")
    est = runner.label_estimate(conn, home, aid)
    assert est["cached"] == 14 and est["new"] == 0 and est["batches"] == 0 and est["usd"] == 0
    a = runner.run_analyze(conn, home, aid)
    assert model.calls["label"] == label_calls                         # cache hit: no calls
    assert a["coverage"]["from_cache"] == 14 and a["cost"]["by_step"]["label"] == 0
    # a changed comment text is labelled again
    conn.execute("UPDATE comments SET body='A completely different reply now' WHERE id='c02'")
    conn.commit()
    aid3, a3 = scan_and_label(conn, home, "a")
    assert a3["coverage"]["from_cache"] == 13 and model.calls["label"] == label_calls + 1


def test_missing_ids_are_retried_once_in_a_smaller_batch(conn, cfg, home, server, monkeypatch):
    fetch_thread_into(conn, cfg, server)
    configure_ai(home)
    model, llm = fake_provider(monkeypatch)
    thread = ThreadContext.load(conn, PID)
    once = thread.by_reddit["c12"].cid
    always = thread.by_reddit["c13"].cid
    model.omit_once, model.omit_always = {once}, {always}
    aid, a = scan_and_label(conn, home)
    c = a["coverage"]
    assert c["retried_missing"] == 2 and c["still_missing"] == 1
    assert c["labelled"] == 13 and c["unlabelled"] == 1
    asked = [set(b["messages"][1]["content"].splitlines()[-1].split("LABEL THESE: ")[1]
                 .split(", ")) for b in model.bodies["label"]]
    assert len(asked[0]) == 14                                         # the first batch
    assert all(batch <= {once, always} for batch in asked[1:])         # retries: only those
    assert sum(1 for batch in asked[1:] if always in batch) == 1       # retried once only
    labelled = {l["comment_id"] for l in runner.labels(conn, home, aid)}
    assert "c12" in labelled and "c13" not in labelled


def test_a_malformed_batch_fails_alone(conn, cfg, home, server, monkeypatch):
    monkeypatch.setattr(ctx_mod, "MAX_LABELS_PER_BATCH", 5)
    fetch_thread_into(conn, cfg, server)
    configure_ai(home, parallel=1)
    model, llm = fake_provider(monkeypatch)
    model.malformed_batches = {1, 2}           # batch 1 and its repair call
    aid, a = scan_and_label(conn, home)
    c = a["coverage"]
    assert c["failed_batches"] == 1 and c["labelled"] == 14 - 5 and c["unlabelled"] == 5


def test_budget_pauses_keeps_labels_and_resumes(conn, cfg, home, server, monkeypatch):
    monkeypatch.setattr(ctx_mod, "MAX_LABELS_PER_BATCH", 3)
    fetch_thread_into(conn, cfg, server)
    configure_ai(home, parallel=1, price=(2000.0, 4000.0))      # pricey, so the cap bites
    model, llm = fake_provider(monkeypatch)
    aid = start(conn, home, budget=20.0)
    runner.run_scan(conn, home, aid)
    runner.set_goal(conn, aid, option_id="a")
    est = runner.label_estimate(conn, home, aid)
    assert est["batches"] == 5
    spent = runner.get(conn, aid)["cost"]["usd"]
    per_batch = est["usd"] / est["batches"]
    runner.set_budget(conn, aid, spent + per_batch * 2.5)
    with pytest.raises(BudgetReached):
        runner.run_analyze(conn, home, aid)
    a = runner.get(conn, aid)
    assert a["status"] == "paused_budget"
    first = model.calls["label"]
    assert 1 <= first < 5 and a["coverage"]["labelled"] == first * 3
    assert a["cost"]["usd"] <= a["budget"]
    assert len(runner.labels(conn, home, aid)) == first * 3            # kept
    with pytest.raises(runner.AnalysisError):
        runner.set_budget(conn, aid, a["cost"]["usd"] / 2)
    runner.set_budget(conn, aid, 100)
    a = runner.run_analyze(conn, home, aid)
    assert a["status"] == "labelled" and a["coverage"]["labelled"] == 14
    assert model.calls["label"] == 5                                   # nothing labelled twice
    assert a["coverage"]["from_cache"] == first * 3


def test_fatal_errors_stop_the_run(conn, cfg, home, server, monkeypatch):
    fetch_thread_into(conn, cfg, server)
    configure_ai(home)
    model, llm = fake_provider(monkeypatch)
    aid = start(conn, home)
    runner.run_scan(conn, home, aid)
    runner.set_goal(conn, aid, option_id="a")
    from reddit_miner.llm.fake import canned
    llm.default = lambda body: canned.http(401, text="bad key")
    from reddit_miner.llm.provider import LLMError
    with pytest.raises(LLMError) as info:
        runner.run_analyze(conn, home, aid)
    assert info.value.kind == "auth"


# ---- vision --------------------------------------------------------------------------------

def test_vision_describes_images_once_and_feeds_every_pass(conn, cfg, home, server,
                                                         monkeypatch):
    fetch_thread_into(conn, cfg, server)
    add_image(conn, cfg)
    configure_ai(home, vision=True)
    model, llm = fake_provider(monkeypatch)
    aid, a = scan_and_label(conn, home)
    assert model.calls["vision"] == 1
    body = model.bodies["vision"][0]
    assert body["model"] == VISION
    parts = body["messages"][1]["content"]
    image = next(p for p in parts if p["type"] == "image_url")
    data = image["image_url"]["url"]
    assert data.startswith("data:image/png;base64,")
    assert base64.b64decode(data.split(",", 1)[1]) == b"\x89PNG\r\n\x1a\nfake image bytes"
    assert any('Image 1 (caption: "A tier list")' in p.get("text", "") for p in parts)
    scan_text = model.bodies["scan"][0]["messages"][1]["content"]
    assert "IMAGE 1" in scan_text and "Items: 9-Me-BC (tier S)" in scan_text
    assert all("Text in the image: S: 9-Me-BC, TAK-653 / D: Noopept, Semax" in
               b["messages"][1]["content"] for b in model.bodies["label"])
    assert a["cost"]["by_step"]["vision"] > 0 and a["scan"]["images_described"] == 1
    row = conn.execute("SELECT * FROM analysis_media").fetchone()
    assert row["model"] == VISION and json.loads(row["description"])["items"][1]["dose"] == "10 mg"
    # a second analysis of the same post: the description comes from the cache
    scan_and_label(conn, home, "b")
    assert model.calls["vision"] == 1


def test_no_vision_model_warns_that_images_are_ignored(conn, cfg, home, server, monkeypatch):
    fetch_thread_into(conn, cfg, server)
    add_image(conn, cfg)
    configure_ai(home, vision=False)
    model, llm = fake_provider(monkeypatch)
    est = runner.scan_estimate(conn, home, PID)
    assert est["vision"] is None and est["problem"] is None
    assert "image content will be ignored" in est["warnings"][0]
    aid, a = scan_and_label(conn, home)
    assert model.calls["vision"] == 0 and "image content will be ignored" in a["warnings"][0]
    assert "IMAGE 1" not in model.bodies["scan"][0]["messages"][1]["content"]


def test_a_failing_vision_call_is_a_warning(conn, cfg, home, server, monkeypatch):
    fetch_thread_into(conn, cfg, server)
    add_image(conn, cfg)
    configure_ai(home, vision=True)
    model, llm = fake_provider(monkeypatch)
    real = model.vision
    model.vision = lambda body, user: "not json at all"
    aid = start(conn, home)
    a = runner.run_scan(conn, home, aid)
    assert a["status"] == "awaiting_input"
    assert any("could not describe the image" in w for w in a["warnings"])
    model.vision = real


def test_estimates_before_each_step(conn, cfg, home, server, monkeypatch):
    fetch_thread_into(conn, cfg, server)
    add_image(conn, cfg)
    configure_ai(home, vision=True)
    est = runner.scan_estimate(conn, home, PID)
    assert est["vision"]["images"] == 1 and est["vision"]["usd"] > 0
    assert est["scan"]["comments_sent"] == 15 and est["scan"]["usd"] > 0
    assert est["usd"] == pytest.approx(est["vision"]["usd"] + est["scan"]["usd"], rel=1e-3)
    assert est["budget"] == 0.5


# ---- jobs and the API ----------------------------------------------------------------------

def wait_job(client, job_id, statuses, timeout=20):
    deadline = time.time() + timeout
    while time.time() < deadline:
        job = client.get(f"/api/jobs/{job_id}").json()
        if job["status"] in statuses:
            return job
        time.sleep(0.05)
    raise AssertionError(job)


def test_api_scan_awaits_input_then_analyzes(home, cfg, conn, server, monkeypatch):
    fetch_thread_into(conn, cfg, server)
    configure_ai(home)
    model, llm = fake_provider(monkeypatch)
    with TestClient(server_app(home)) as client:
        est = client.get(f"/api/thread/{PID}/scan-estimate").json()
        assert est["problem"] is None and est["usd"] > 0
        started = client.post(f"/api/thread/{PID}/scan", json={"budget_usd": 0.3})
        assert started.status_code == 200, started.text
        a = started.json()
        assert a["budget"] == 0.3 and a["status"] == "scanning"
        job = wait_job(client, a["scan_job"]["id"], ("awaiting_input", "failed"))
        assert job["status"] == "awaiting_input", job
        detail = client.get(f"/api/analyses/{a['id']}").json()
        assert detail["status"] == "awaiting_input" and len(detail["scan"]["options"]) == 2
        busy = client.post(f"/api/thread/{PID}/scan", json={})
        assert busy.status_code == 200                       # awaiting_input is not "busy"
        bad = client.post(f"/api/analyses/{a['id']}/goal", json={"option_id": "z"})
        assert bad.status_code == 400 and "options" in bad.json()["message"]
        est = client.get(f"/api/analyses/{a['id']}/estimate").json()
        assert est["to_label"] == 14 and est["new"] == 14 and est["usd"] > 0
        go = client.post(f"/api/analyses/{a['id']}/goal",
                         json={"goal": "Does it help with sleep?", "situation": "night shifts"})
        assert go.status_code == 200, go.text
        job = wait_job(client, go.json()["analyze_job"]["id"], ("done", "failed", "paused"))
        assert job["status"] == "done", job
        assert client.get(f"/api/jobs/{a['scan_job']['id']}").json()["status"] == "done"
        detail = client.get(f"/api/analyses/{a['id']}").json()
        assert detail["status"] == "labelled" and detail["coverage"]["labelled"] == 14
        assert detail["goal"]["option_id"] is None and detail["goal"]["user_situation"] == \
            "night shifts"
        labels = client.get(f"/api/analyses/{a['id']}/labels").json()["labels"]
        assert len(labels) == 14 and labels[0]["comment_id"] == "c01"
        info = client.get(f"/api/thread/{PID}").json()
        assert [x["id"] for x in info["analyses"]][-1] == a["id"]


def test_api_budget_pause_and_resume(home, cfg, conn, server, monkeypatch):
    monkeypatch.setattr(ctx_mod, "MAX_LABELS_PER_BATCH", 3)
    fetch_thread_into(conn, cfg, server)
    configure_ai(home, parallel=1, price=(2000.0, 4000.0))
    model, llm = fake_provider(monkeypatch)
    with TestClient(server_app(home)) as client:
        a = client.post(f"/api/thread/{PID}/scan", json={"budget_usd": 50}).json()
        wait_job(client, a["scan_job"]["id"], ("awaiting_input",))
        spent = client.get(f"/api/analyses/{a['id']}").json()["cost"]["usd"]
        per = client.get(f"/api/analyses/{a['id']}/estimate").json()["usd"] / 5
        client.post(f"/api/analyses/{a['id']}/budget", json={"budget_usd": spent + per * 1.5})
        go = client.post(f"/api/analyses/{a['id']}/goal", json={}).json()   # skip: default
        assert go["goal"]["option_id"] == "b"
        job = wait_job(client, go["analyze_job"]["id"], ("paused", "done", "failed"))
        assert job["status"] == "paused" and job["error_details"] == "budget"
        assert "budget cap" in job["error_message"]
        paused = client.get(f"/api/analyses/{a['id']}").json()
        assert paused["status"] == "paused_budget"
        assert f"spent ${paused['cost']['usd']:.4f}" in job["error_message"]   # after settling
        low = client.post(f"/api/analyses/{a['id']}/budget", json={"budget_usd": 0.01})
        assert low.status_code == 400
        assert client.post(f"/api/analyses/{a['id']}/budget",
                           json={"budget_usd": 99}).status_code == 200
        client.post(f"/api/jobs/{job['id']}/resume")
        job = wait_job(client, job["id"], ("done", "failed", "paused"))
        assert job["status"] == "done"
        assert client.get(f"/api/analyses/{a['id']}").json()["coverage"]["labelled"] == 14


def test_api_refuses_to_scan_without_setup(home, cfg, conn, server):
    fetch_thread_into(conn, cfg, server)
    with TestClient(server_app(home)) as client:
        reply = client.post(f"/api/thread/{PID}/scan", json={})
        assert reply.status_code == 400 and "No API key" in reply.json()["message"]
        est = client.get(f"/api/thread/{PID}/scan-estimate").json()
        assert "No API key" in est["problem"] and est["usd"] is None


def server_app(home):
    return server.create_app(home)
