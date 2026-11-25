"""Phase 4: synthesize, the report, its exports, the consistency check and Change goal.
Offline (FakeProvider answering from what it was sent)."""

from __future__ import annotations

import json
import re
import time

import pytest
from fastapi.testclient import TestClient

from reddit_miner import server as server_mod
from reddit_miner.analysis import report as report_mod
from reddit_miner.analysis import runner
from reddit_miner.analysis.schemas import SynthesisResult
from reddit_miner.analysis.synthesize import verify as verify_synthesis

from analysis_fakes import add_image, configure_ai, fake_provider, fetch_thread_into
from test_thread_fetch import PID


def full_run(conn, home, option="a", situation=None):
    a = runner.create(conn, home, PID, situation=situation)
    runner.run_scan(conn, home, a["id"])
    runner.set_goal(conn, a["id"], option_id=option, situation=situation)
    return runner.run_analyze(conn, home, a["id"])


@pytest.fixture
def done(conn, cfg, home, server, monkeypatch):
    fetch_thread_into(conn, cfg, server)
    add_image(conn, cfg)
    configure_ai(home, vision=True)
    model, llm = fake_provider(monkeypatch)
    a = full_run(conn, home, situation="I sleep badly")
    return a, model, llm


def read_labels(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def test_the_report_is_built_exported_and_consistent(conn, cfg, home, done):
    a, model, llm = done
    assert a["status"] == "done" and model.calls["synthesize"] == 1
    assert a["cost"]["by_step"]["synthesize"] > 0
    report = runner.get_report(conn, a["id"])
    out = cfg.exports_dir / "testsub" / "analyses" / f"{PID}_{a['id']}"
    assert sorted(p.name for p in out.iterdir()) == ["labels.jsonl", "report.json", "report.md",
                                                     "report_for_llm.md", "thread.md"]
    assert json.loads((out / "report.json").read_text(encoding="utf-8")) == report
    labels = read_labels(out / "labels.jsonl")
    assert len(labels) == 14 and {"cid", "comment_id", "text", "claim"} <= set(labels[0])
    assert report_mod.check_report(report, labels) == []
    m = report["meta"]
    assert m["coverage"]["labelled"] == 14 and m["coverage"]["skipped_low_value"] == 1
    assert m["models"] == {"scan": "fake/model-1", "label": "fake/model-1",
                           "synthesize": "fake/model-1", "vision": "fake/vision-1"}
    assert m["images"] == {"in_post": 1, "described": 1, "ignored_no_vision_model": 0}
    assert m["schema_version"] == 1 and m["goal"]["user_situation"] == "I sleep badly"
    # the model's reason groups were recounted from the ids
    reasons = report["outcomes_by_entity"][0]["reasons"]
    assert reasons[0]["count"] == len(reasons[0]["cids"]) == 14
    assert "../tp1abc/media/01_image.png" in (out / "thread.md").read_text(encoding="utf-8")


def test_report_md_order_links_and_health_caveat(conn, done):
    a, model, llm = done
    md = report_mod.render_markdown(runner.get_report(conn, a["id"]))
    heads = re.findall(r"^## (.+)$", md, re.M)
    assert heads == ["Answer", "Caveats", "Stances", "Outcomes and reasons", "Conditions",
                     "Arguments", "Analytics", "Method and coverage"]
    assert re.search(r"\[c\d+\]\(https://www\.reddit\.com/r/testsub/comments/tp1abc/_/c\d\d/\)",
                     md)
    caveats = md.split("## Caveats")[1].split("## Stances")[0]
    assert "anecdotes and opinions from Reddit commenters, not professional advice" in caveats
    assert "0 of the 14 counted comments describe the author's own experience; 14 are opinions" \
        in caveats
    assert "Small sample." in caveats
    assert "Labelled 14 of 15; skipped 1 as low value." in md
    assert "1 of 1 image(s) were described by the vision model" in md
    llm_copy = report_mod.render_llm_copy(runner.get_report(conn, a["id"]), [])
    assert llm_copy.startswith("This is an analysis of one Reddit thread")


def test_no_health_caveat_for_other_topics(conn, cfg, home, server, monkeypatch):
    fetch_thread_into(conn, cfg, server)
    configure_ai(home)
    model, llm = fake_provider(monkeypatch)
    model.topic_kind = "other"
    a = full_run(conn, home)
    report = runner.get_report(conn, a["id"])
    assert report["answer"]["caveats"] == ["Small sample."]


def test_synthesis_sees_tables_not_the_raw_thread(conn, done):
    a, model, llm = done
    sent = model.bodies["synthesize"][0]["messages"][1]["content"]
    assert "GOAL: Which tier works best. people take sides" in sent
    assert "READER'S SITUATION: I sleep badly" in sent
    assert "STANCES PER ENTITY" in sent and "REASONS TO GROUP" in sent
    assert "claim of c" in sent                          # labels' one-line claims
    assert "Reply to a deleted comment" not in sent      # a comment's own text never goes
    assert "filler 12" not in sent


def test_tampering_is_caught_by_the_check(conn, cfg, done):
    a, model, llm = done
    report = runner.get_report(conn, a["id"])
    labels = runner.labels(conn, cfg.home, a["id"])
    bad = json.loads(json.dumps(report))
    bad["stance_by_entity"][0]["for"] += 1
    assert "stance_by_entity differs from a recount of labels.jsonl" in \
        report_mod.check_report(bad, labels)
    bad = json.loads(json.dumps(report))
    item = bad["stance_by_entity"][0]["top_for"][0]
    item["quote"] = "words nobody wrote"
    problems = report_mod.check_report(bad, labels)
    assert any("not in the comment's text" in p for p in problems)
    fewer = labels[:-1]
    assert any("labels.jsonl has 13" in p for p in report_mod.check_report(report, fewer))


def test_comment_ids_in_the_answer_text_become_links(conn, done):
    a, model, llm = done
    report = runner.get_report(conn, a["id"])
    report["answer"]["summary"] = "Most agree (c1, c3); c999 is not a comment."
    md = report_mod.render_markdown(report)
    answer = md.split("## Answer")[1].split("## Caveats")[0]
    assert "([c1](https://www.reddit.com/r/testsub/comments/tp1abc/_/c01/), [c3](" in answer
    assert "c999 is not a comment" in answer


def test_internal_entity_ids_are_removed_from_the_text():
    entities = [{"eid": "e3", "name": "KW-6356"}, {"eid": "e30", "name": "Everychem"},
                {"eid": "e1", "name": "Semax"}]
    text = "e3 KW-6356 helps; e30 Everychem sells it; Semax (e1) too, unlike e1 alone. e12 stays."
    assert report_mod.strip_eids(text, entities) == \
        "KW-6356 helps; Everychem sells it; Semax too, unlike Semax alone. e12 stays."


def test_synthesis_ids_are_verified():
    labels = [{"cid": "c1"}, {"cid": "c2"}]
    entities = [{"eid": "e1", "name": "X"}]
    result = SynthesisResult.model_validate({
        "answer": {"summary": "s", "best_fit_for_situation": [
            {"eid": "e1", "why": "w", "support_cids": ["c1", "c9", "c1"], "against_cids": ["c8"]},
            {"eid": "e7", "why": "w"}]},
        "reason_clusters": [{"eid": "e1", "outcome": "Benefited", "label": "l",
                             "cids": ["c2", "c5"]}, {"eid": "e9", "outcome": "mixed",
                                                     "label": "l", "cids": ["c1"]}],
        "arguments": [{"root_cid": "c1", "topic": "t", "sides": [{"position": "p",
                                                                   "cids": ["c2", "c3"]}]},
                      {"root_cid": "c2", "topic": "t"}]})
    data, warnings = verify_synthesis(result, labels, entities, [{"root_cid": "c1"}])
    fit = data["answer"]["best_fit_for_situation"]
    assert len(fit) == 1 and fit[0]["support_cids"] == ["c1"] and fit[0]["against_cids"] == []
    assert data["reason_clusters"] == [{"eid": "e1", "outcome": "benefited", "label": "l",
                                        "cids": ["c2"]}]
    assert [n["root_cid"] for n in data["arguments"]] == ["c1"]
    assert data["arguments"][0]["sides"][0]["cids"] == ["c2"]
    # c9, c8, e7, cluster e9, c5, root c2, c3
    assert data["ids_dropped"] == 7 and "do not exist" in warnings[0]


def test_change_goal_reuses_every_label_and_pays_only_the_answer(conn, cfg, home, done):
    a, model, llm = done
    before = dict(model.calls)
    new = runner.change_goal(conn, a["id"], option_id="b")
    assert new["id"] != a["id"] and new["status"] == "labelling"
    assert new["scan"] == a["scan"] and new["settings"]["based_on"] == a["id"]
    est = runner.label_estimate(conn, home, new["id"])
    assert est["new"] == 0 and est["usd"] == 0 and est["total_usd"] == est["synthesize"]["usd"]
    done2 = runner.run_analyze(conn, home, new["id"])
    assert done2["status"] == "done"
    assert model.calls == {**before, "synthesize": before["synthesize"] + 1}
    by_step = done2["cost"]["by_step"]
    assert by_step["synthesize"] > 0 and by_step["label"] == by_step["scan"] == \
        by_step["vision"] == 0
    assert done2["coverage"]["from_cache"] == 14
    assert runner.get_report(conn, new["id"])["meta"]["goal"]["option_id"] == "b"
    with pytest.raises(runner.AnalysisError):
        runner.change_goal(conn, new["id"], option_id="z")


def test_a_failed_answer_resumes_without_labelling_again(conn, cfg, home, server, monkeypatch):
    fetch_thread_into(conn, cfg, server)
    configure_ai(home)
    model, llm = fake_provider(monkeypatch)
    model.synth_junk = 2                       # the call and its repair
    from reddit_miner.llm.provider import StructuredOutputError
    a = runner.create(conn, home, PID)
    runner.run_scan(conn, home, a["id"])
    runner.set_goal(conn, a["id"], option_id="a")
    with pytest.raises(StructuredOutputError):
        runner.run_analyze(conn, home, a["id"])
    labels_calls = model.calls["label"]
    done = runner.run_analyze(conn, home, a["id"])
    assert done["status"] == "done" and model.calls["label"] == labels_calls


def test_unknown_synthesis_ids_become_a_warning(conn, cfg, home, server, monkeypatch):
    fetch_thread_into(conn, cfg, server)
    configure_ai(home)
    model, llm = fake_provider(monkeypatch)
    model.synth_bad_ids = True
    a = full_run(conn, home)
    assert any("do not exist; they were removed" in w for w in a["warnings"])
    fits = runner.get_report(conn, a["id"])["answer"]["best_fit_for_situation"]
    assert [f["eid"] for f in fits] == ["e1"] and "c9999" not in json.dumps(fits)


# ---- API -----------------------------------------------------------------------------------

def wait_job(client, job_id, statuses=("done", "failed", "paused"), timeout=20):
    deadline = time.time() + timeout
    while time.time() < deadline:
        job = client.get(f"/api/jobs/{job_id}").json()
        if job["status"] in statuses:
            return job
        time.sleep(0.05)
    raise AssertionError(job)


def test_api_report_change_goal_and_export(home, cfg, conn, server, monkeypatch):
    fetch_thread_into(conn, cfg, server)
    configure_ai(home)
    model, llm = fake_provider(monkeypatch)
    opened = []
    monkeypatch.setattr(server_mod, "open_folder", opened.append)
    with TestClient(server_mod.create_app(home)) as client:
        a = client.post(f"/api/thread/{PID}/scan", json={}).json()
        wait_job(client, a["scan_job"]["id"], ("awaiting_input",))
        assert client.get(f"/api/analyses/{a['id']}/report").status_code == 404
        go = client.post(f"/api/analyses/{a['id']}/goal", json={"option_id": "a"}).json()
        assert wait_job(client, go["analyze_job"]["id"])["status"] == "done"
        rep = client.get(f"/api/analyses/{a['id']}/report").json()
        assert rep["markdown"].startswith(f"# Title {PID}")
        assert rep["llm_copy"].startswith("This is an analysis of one Reddit thread")
        assert "## Labels (one line per comment)" in rep["llm_copy"]
        assert rep["export_dir"].endswith(f"{PID}_{a['id']}")
        est = client.get(f"/api/analyses/{a['id']}/estimate").json()
        assert est["new"] == 0 and est["total_usd"] > 0
        changed = client.post(f"/api/analyses/{a['id']}/change-goal",
                              json={"goal": "What should someone who sleeps badly try?"}).json()
        assert changed["id"] != a["id"] and changed["goal"]["option_id"] is None
        assert wait_job(client, changed["analyze_job"]["id"])["status"] == "done"
        history = client.get(f"/api/thread/{PID}").json()["analyses"]
        assert [h["id"] for h in history] == [changed["id"], a["id"]]
        assert history[0]["cost"]["by_step"]["label"] == 0
        exported = client.post(f"/api/analyses/{changed['id']}/export").json()
        assert exported["files"] == ["labels.jsonl", "report.json", "report.md",
                                     "report_for_llm.md", "thread.md"]
        assert opened and str(opened[0]) == exported["dir"]


def test_the_proof_script(conn, cfg, home, done, offline_ai, capsys):
    import importlib.util
    from pathlib import Path as _Path
    spec = importlib.util.spec_from_file_location(
        "check_analysis", _Path(__file__).parent.parent / "scripts" / "check_analysis.py")
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)
    a, model, llm = done
    assert script.check_report_files(cfg, a["id"]) is True
    out = capsys.readouterr().out
    assert "recount of every section from labels.jsonl: identical" in out
    assert "every quote an exact piece of its comment: yes" in out
    assert script.check_no_key_on_disk(home) is True          # sk-or-test-key-0000 is saved
    assert "1 saved key(s) (openrouter): 0 found" in capsys.readouterr().out
    (home / "leak.txt").write_text("oops sk-or-test-key-0000", encoding="utf-8")
    assert script.check_no_key_on_disk(home) is False
    assert "leak.txt contains the openrouter key" in capsys.readouterr().out
    assert script.check_report_files(cfg, 999) is False
