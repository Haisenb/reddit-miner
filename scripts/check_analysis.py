"""Proof checks for a thread-mode analysis (SPEC_THREAD_MODE.md, "Done means").

    python scripts/check_analysis.py <analysis_id> [--home <data folder>]

1. Recounts every section of report.json from labels.jsonl and checks every quote
   (reddit_miner.analysis.report.check_report).
2. Searches every file in the data folder for the saved API key(s). The key is read from the
   credential store and never printed; only file names and counts are shown.
Exit code 0 when both checks pass.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from reddit_miner import db
from reddit_miner.analysis import runner
from reddit_miner.analysis.report import check_report, export_dir
from reddit_miner.config import home_dir, load_config
from reddit_miner.llm import keys
from reddit_miner.llm.presets import PRESETS


def check_report_files(cfg, analysis_id: int) -> bool:
    conn = db.connect(cfg.db_path)
    try:
        report = runner.get_report(conn, analysis_id)
    finally:
        conn.close()
    if report is None:
        print(f"analysis {analysis_id} has no report")
        return False
    folder = export_dir(cfg, report)
    saved = json.loads((folder / "report.json").read_text(encoding="utf-8"))
    labels = [json.loads(line) for line in
              (folder / "labels.jsonl").read_text(encoding="utf-8").splitlines()]
    problems = check_report(saved, labels)
    if saved != report:
        problems.append("report.json differs from the report stored in the database")
    quotes = sum(1 for l in labels if l.get("quote"))
    c = saved["meta"]["coverage"]
    print(f"Report check, analysis {analysis_id} ({folder})")
    print(f"  labels.jsonl: {len(labels)} labels, {quotes} quotes; coverage: labelled "
          f"{c['labelled']} of {c['comments_total']}, skipped {c['skipped_low_value']} as low "
          f"value, {c['quotes_nulled']} quotes nulled, {c['labels_dropped_bad_id']} unknown ids")
    print("  recount of every section from labels.jsonl: "
          + ("identical" if not any("differs" in p for p in problems) else "DIFFERS"))
    print("  every quote an exact piece of its comment: "
          + ("yes" if not any("quote" in p for p in problems) else "NO"))
    for p in problems:
        print(f"  PROBLEM: {p}")
    return not problems


def check_no_key_on_disk(home: Path) -> bool:
    secrets = {pid: keys.get_key(pid) for pid in PRESETS}
    secrets = {pid: k for pid, k in secrets.items() if k}
    if not secrets:
        print("Key check: no API key is saved, nothing to search for")
        return True
    files = [p for p in Path(home).rglob("*") if p.is_file()]
    hits = []
    for path in files:
        try:
            data = path.read_bytes()
        except OSError:
            continue
        for pid, key in secrets.items():
            if key.encode("utf-8") in data:
                hits.append(f"{path} contains the {pid} key")
    print(f"Key check: searched {len(files)} files in {home} for {len(secrets)} saved key(s) "
          f"({', '.join(secrets)}): {len(hits)} found")
    for h in hits:
        print(f"  PROBLEM: {h}")
    return not hits


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("analysis_id", type=int)
    parser.add_argument("--home", type=Path, default=None)
    args = parser.parse_args()
    cfg = load_config(args.home or home_dir())
    ok = check_report_files(cfg, args.analysis_id)
    ok = check_no_key_on_disk(cfg.home) and ok
    print("All checks passed." if ok else "Some checks FAILED.")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
