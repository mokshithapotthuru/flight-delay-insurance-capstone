"""Run the TripShield test questions and write tests/eval_results.md.

Run from the project root:  python tests/run_eval.py
Exit code is 1 if any question fails.
"""
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# Tests use the stored rate table so expected rupee amounts never change with the live rate.
os.environ.setdefault("TRIPSHIELD_LIVE_RATES", "0")
# These 38 tests check the rule-based mode's exact routes and wording; the AI mode is graded by run_exam.py.
os.environ.setdefault("TRIPSHIELD_LLM", "off")
sys.path.insert(0, str(ROOT))
from tripshield import TripShield  # noqa: E402


def check(case, res):
    problems = []
    if res["intent"] != case["intent"]:
        problems.append(f"intent {res['intent']} != {case['intent']}")
    if case.get("declined", False) != res["declined"]:
        problems.append("should decline" if case.get("declined") else "declined unexpectedly")
    want = case.get("expect_source")
    want = [want] if isinstance(want, str) else want
    if want and not any(f"section {w}" in s for w in want for s in res["sources"]):
        problems.append(f"source {case['expect_source']} missing ({res['sources']})")
    if case.get("expect_any") and not any(k.lower() in res["answer"].lower() for k in case["expect_any"]):
        problems.append(f"answer lacks any of {case['expect_any']}")
    return problems


def main():
    bot = TripShield()
    cases = json.loads((ROOT / "tests" / "test_questions.json").read_text(encoding="utf-8"))
    rows, failed = [], 0
    for c in cases:
        res = bot.ask(c["question"], c.get("history"))
        probs = check(c, res)
        failed += bool(probs)
        status = "PASS" if not probs else "FAIL"
        print(f"[{status}] {c['id']:>2} {c['question']}")
        for p in probs:
            print(f"        - {p}")
        short = res["answer"].replace("\n", " ").replace("|", "/")
        rows.append(f"| {c['id']} | {c['category']} | {c['question']} | {res['intent']} | "
                    f"{short[:220]}{'...' if len(short) > 220 else ''} | {'; '.join(res['sources']) or '-'} | {status} |")
    md = [f"# TripShield evaluation results\n", f"Mode: {bot.mode}  \nPassed: {len(cases) - failed}/{len(cases)}\n",
          "| # | Category | Question | Route | Answer (shortened) | Source | Result |",
          "|---|---|---|---|---|---|---|", *rows]
    (ROOT / "tests" / "eval_results.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    print(f"\n{len(cases) - failed}/{len(cases)} passed  (mode: {bot.mode})")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
