"""DBChat analyst team evaluation: does the team find the planted causes?

    python -m evaluation.run_dbchat_analyst_evaluation [--set evaluation/dbchat_analyst_cases.json]
        [--model qwen2.5:7b-instruct] [--only id,id] [--no-model]

Runs each question through the analyst team as the DBChat page does (the
app's DBChat settings, the read-only MCP server, the analyst model) on the
demo shop database, whose events are known (scripts/create_dbchat_sample_db.py).

A case passes when every check it names passes:
    handoff   a plain lookup is passed to the SQL agent
    intent, metric, current   the planner's reading
    causes    one of the expected causes is among the three strongest
              driver findings AND is named in the written answer

Results go to evaluation/results/dbchat_analyst_<timestamp>.json.
"""

import argparse
import functools
import datetime as dt
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src import settings as app_settings  # noqa: E402

print = functools.partial(print, flush=True)  # noqa: A001 - progress shows in the log
from src.dbchat import service  # noqa: E402

DRIVER_KINDS = ("driver", "drill", "segment")


def score(case, events, answer):
    checks = {}
    handoff = any(e["type"] == "handoff" for e in events)
    if case.get("handoff"):
        checks["handoff"] = handoff
        return checks
    if answer is None:
        checks["answered"] = False
        return checks
    plan = answer["plan"]
    for key in ("intent", "metric"):
        if key in case:
            checks[key] = plan.get(key) == case[key]
    if "current" in case:
        cur = plan.get("current") or {}
        checks["current"] = [cur.get("start"), cur.get("end")] == case["current"]
    if case.get("causes"):
        drivers = sorted((f for f in answer["findings"] if f["kind"] in DRIVER_KINDS
                          and not f.get("spread")), key=lambda f: -f["strength"])[:3]
        found = {str(f.get("segment", "")).lower() for f in drivers}
        causes = [c.lower() for c in case["causes"]]
        text = answer["markdown"].lower().replace("_", " ")
        checks["cause_found"] = any(c in found for c in causes)
        checks["cause_in_answer"] = any(c.replace("_", " ") in text for c in causes)
    return checks


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--set", default=str(ROOT / "evaluation" / "dbchat_analyst_cases.json"))
    parser.add_argument("--model", help="analyst model (Ollama), else the app's setting")
    parser.add_argument("--only", help="comma-separated case ids")
    parser.add_argument("--no-model", action="store_true", help="rules and plain report only")
    args = parser.parse_args()

    data = json.loads(Path(args.set).read_text(encoding="utf-8"))
    today = dt.date.fromisoformat(data["today"])
    cases = data["cases"]
    if args.only:
        wanted = set(args.only.split(","))
        cases = [c for c in cases if c["id"] in wanted]
    settings = app_settings.load()
    config = {**app_settings.DEFAULTS["dbchat"], **settings["dbchat"]}
    if args.model:
        config["analyst"] = dict(config["analyst"], provider="ollama", model=args.model)
    config["analyst"] = dict(config["analyst"], max_output_tokens=config["analyst"].get(
        "max_output_tokens") or service.ANALYST_MAX_TOKENS)
    secrets = app_settings.load_secrets()
    api_key = secrets.get("dbchat_analyst_api_key", "")
    mcp = service.client(config, secrets.get("dbchat_db_password", ""))
    mcp.start()
    tables = mcp.call("list_tables").get("tables", [])
    catalog = {}

    from src import arabic, llm

    def translate(question):
        _generate, chat = llm.build_callables(config["analyst"], api_key)
        names = [v for values in catalog.values() for v in values][:60]
        return arabic.to_english(question, chat, config["analyst"]["model"], "documents",
                                 names=names)[0]

    results = []
    print(f"Analyst model: {'none' if args.no_model else config['analyst']['model']} · "
          f"{len(cases)} cases · today {today}")
    for case in cases:
        team = service.make_team(config, mcp, catalog, api_key, tables=tables,
                                 translate=translate, today=today)
        if args.no_model:
            team.chat = None
        started = time.monotonic()
        events, answer, error = [], None, ""
        try:
            for event in team.run(case["question"]):
                events.append(event)
                if event["type"] == "done":
                    answer = event["answer"]
                elif event["type"] == "error":
                    error = event["message"]
        except Exception as exc:  # recorded, the run goes on
            error = f"{type(exc).__name__}: {exc}"
        seconds = time.monotonic() - started
        checks = score(case, events, answer)
        passed = bool(checks) and all(checks.values()) and not error
        failed = [k for k, v in checks.items() if not v]
        print(f"{'PASS' if passed else 'FAIL'} {case['id']:<24} {seconds:6.1f}s "
              + (f"failed: {', '.join(failed)}" if failed else "")
              + (f" error: {error}" if error else ""))
        if answer and not passed:
            print("   plan:", json.dumps({k: answer["plan"].get(k) for k in
                                         ("intent", "metric", "current", "baseline", "filters")},
                                        ensure_ascii=False))
        results.append({"id": case["id"], "question": case["question"], "passed": passed,
                        "checks": checks, "error": error, "seconds": round(seconds, 1),
                        "review": answer and answer.get("review"),
                        "markdown": answer and answer.get("markdown"),
                        "plan": answer and answer.get("plan"),
                        "agents": [e for e in events if e["type"] == "agent"]})
    passed = sum(r["passed"] for r in results)
    print(f"\n{passed}/{len(results)} passed · "
          f"{sum(r['seconds'] for r in results) / max(len(results), 1):.0f} s per question")
    out = ROOT / "evaluation" / "results"
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"dbchat_analyst_{dt.datetime.now():%Y%m%d_%H%M%S}.json"
    path.write_text(json.dumps({"model": None if args.no_model else config["analyst"]["model"],
                                "results": results}, ensure_ascii=False, indent=1,
                               default=str), encoding="utf-8")
    print(f"Results: {path}")
    service.reset()


if __name__ == "__main__":
    main()
