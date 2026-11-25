"""Phase 5: `reddit-miner thread scan | analyze | report`. Offline (FakeProvider)."""

from __future__ import annotations

import json

from typer.testing import CliRunner

from reddit_miner.analysis import context as ctx_mod
from reddit_miner.analysis import runner
from reddit_miner.cli import app

from analysis_fakes import configure_ai, fake_provider
from test_thread_fetch import PID, thread_rows

URL = f"https://www.reddit.com/r/TestSub/comments/{PID}/a_title/"
cli = CliRunner()


def setup(server, home, monkeypatch, **ai):
    post, comments = thread_rows()
    server.posts, server.comments = [post], comments
    configure_ai(home, **ai)
    return fake_provider(monkeypatch)


def test_scan_fetches_first_and_prints_the_options(home, server, monkeypatch):
    model, llm = setup(server, home, monkeypatch)
    out = cli.invoke(app, ["thread", "scan", URL, "--yes"])
    assert out.exit_code == 0, out.output
    assert "This post is not downloaded yet; downloading it first." in out.output
    assert "Scan estimate: $" in out.output and "Analysis 1" in out.output
    assert "b) What helped people (default)" in out.output
    assert "Question: What do you want to improve?" in out.output
    assert f'Next: reddit-miner thread analyze "{URL}" --option b' in out.output


def test_scan_asks_before_spending(home, server, monkeypatch):
    model, llm = setup(server, home, monkeypatch)
    out = cli.invoke(app, ["thread", "scan", URL], input="n\n")
    assert out.exit_code == 0 and "Scan now?" in out.output and model.calls["scan"] == 0


def test_scan_with_another_model(home, server, monkeypatch):
    model, llm = setup(server, home, monkeypatch)
    from reddit_miner.llm import service
    service.update(home, models={"fake/model-1": {"context_length": 32000, "input_per_m": 1,
                                                  "output_per_m": 2},
                                 "other/model": {"context_length": 32000, "input_per_m": 0,
                                                 "output_per_m": 0}})
    out = cli.invoke(app, ["thread", "scan", URL, "--model", "other/model", "--yes"])
    assert out.exit_code == 0, out.output
    assert llm.requests[-1]["model"] == "other/model"


def test_analyze_end_to_end_then_a_new_goal_and_the_report(home, server, conn, monkeypatch):
    model, llm = setup(server, home, monkeypatch)
    out = cli.invoke(app, ["thread", "analyze", URL, "--option", "a", "--situation",
                           "I sleep badly", "--yes"])
    assert out.exit_code == 0, out.output
    assert "Scan estimate" in out.output and "Labels: 14 comments" in out.output
    assert "Analysis 1 done. Labelled 14 of 15; skipped 1 as low value." in out.output
    assert "Commenters who tried the stack mostly report a benefit." in out.output
    assert f"{PID}_1" in out.output and "report.md" in out.output
    labels = model.calls["label"]
    # a new goal: a new analysis, every label reused, only the answer paid for
    out = cli.invoke(app, ["thread", "analyze", URL, "--goal", "Is it safe?", "--yes"])
    assert out.exit_code == 0, out.output
    assert "New analysis 2 with the scan and labels of analysis 1." in out.output
    assert "(14 already labelled" in out.output and model.calls["label"] == labels
    a2 = runner.get(conn, 2)
    assert a2["cost"]["by_step"]["label"] == 0 and a2["cost"]["by_step"]["synthesize"] > 0
    md = cli.invoke(app, ["thread", "report", "2"])
    assert md.exit_code == 0 and md.output.startswith(f"# Title {PID}")
    assert "**Goal:** Is it safe?" in md.output
    js = cli.invoke(app, ["thread", "report", "2", "--format", "json"])
    assert json.loads(js.output)["meta"]["analysis_id"] == 2
    assert cli.invoke(app, ["thread", "report", "9"]).exit_code == 1


def test_analyze_pauses_at_the_cap_and_continues_with_a_higher_one(home, server, conn,
                                                                    monkeypatch):
    monkeypatch.setattr(ctx_mod, "MAX_LABELS_PER_BATCH", 3)
    model, llm = setup(server, home, monkeypatch, parallel=1, price=(2000.0, 4000.0))
    out = cli.invoke(app, ["thread", "scan", URL, "--budget", "20", "--yes"])
    assert out.exit_code == 0, out.output
    spent = runner.get(conn, 1)["cost"]["usd"]
    per = runner.label_estimate(conn, home, 1)["usd"] / 5
    out = cli.invoke(app, ["thread", "analyze", URL, "--option", "a",
                           "--budget", f"{spent + per * 1.5:.4f}", "--yes"])
    assert out.exit_code == 1 and "budget cap" in out.output
    assert "--budget <higher cap>" in out.output
    assert runner.get(conn, 1)["status"] == "paused_budget"
    out = cli.invoke(app, ["thread", "analyze", URL, "--budget", "99", "--yes"])
    assert out.exit_code == 0, out.output
    assert "Continuing analysis 1." in out.output and "Analysis 1 done." in out.output


def test_plain_errors(home, server, monkeypatch):
    out = cli.invoke(app, ["thread", "analyze", "not a link", "--yes"])
    assert out.exit_code == 1 and "does not look like the address of a Reddit post" in out.output
    post, comments = thread_rows()
    server.posts, server.comments = [post], comments
    out = cli.invoke(app, ["thread", "analyze", URL, "--yes"])
    assert out.exit_code == 1 and "No API key is saved for OpenRouter" in out.output
    out = cli.invoke(app, ["thread", "analyze", URL, "--option", "a", "--goal", "x"])
    assert out.exit_code == 1 and "not both" in out.output
