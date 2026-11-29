"""Run the advice layer over the eval cases (plumbing only; the user
writes the cases and any checks).

    python run_evals.py --prompt v1

loads evals/cases.json, plays each case through the real engine, calls
get_advice with AnthropicClient and writes evals/results_<prompt>.json.
Nothing runs without --prompt. Real calls need ANTHROPIC_API_KEY.

Case format (a JSON list; every field is required):
    {"id": "...",
     "plan_request": {...},        # same shape as plan.json's "request"
     "log": ["done", "missed"],    # logged in date order, as cli.py does
     "note": "..." or null}
The report is for the LAST entry in "log". Notes are not copied into the
results file.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from advice import (EFFORT, MAX_TOKENS, MODEL_ID, AdviceClient, AdviceError,
                    AnthropicClient, facts_for_prompt, get_advice,
                    load_prompt)
from coaching import OffTrackReport, detect_off_track
from plan_model import Status, _request_from_dict, generate_plan, replan

EVALS_DIR = Path(__file__).resolve().parent / "evals"


def load_cases(path: Path) -> list[dict]:
    with open(path, encoding="utf-8") as f:
        cases = json.load(f)
    if not isinstance(cases, list):
        raise ValueError(f"{path}: expected a JSON list of cases")
    return cases


def play_case(case: dict) -> OffTrackReport:
    """Generate the plan, then log each status on the earliest PLANNED
    session and replan, the way cli.py does. Returns the last report."""
    if not case["log"]:
        raise ValueError(f"case {case['id']!r}: 'log' is empty")
    plan = generate_plan(_request_from_dict(case["plan_request"]))
    report = None
    for code in case["log"]:
        logged = min((s for s in plan.sessions if s.status == Status.PLANNED),
                     key=lambda s: s.day)
        logged.status = Status(code)
        before, plan = plan, replan(plan, today=logged.day)
        report = detect_off_track(before, plan, logged)
    return report


def run(prompt_version: str, client: AdviceClient, cases_path: Path,
        results_path: Path, config: dict) -> dict:
    load_prompt(prompt_version)   # fail before any case if it's a placeholder
    results = []
    for case in load_cases(cases_path):
        report = play_case(case)
        row = {"id": case["id"], "facts": facts_for_prompt(report)}
        try:
            result = get_advice(report, case["note"], client, prompt_version)
        except AdviceError as e:
            row["error"] = str(e)
        else:
            row.update(text=result.text, used_llm=result.used_llm,
                       safety_flagged=result.safety_flagged,
                       attempts=result.attempts,
                       used_fallback=result.used_fallback,
                       failed_checks=list(result.failed_checks))
        results.append(row)
    out = {"prompt_version": prompt_version, **config,
           "cases_file": str(cases_path), "results": results}
    results_path.parent.mkdir(parents=True, exist_ok=True)
    with open(results_path, "w", encoding="utf-8") as f:
        json.dump(out, f, indent=2, sort_keys=True)
        f.write("\n")
    return out


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--prompt", required=True,
                        help="prompt version, e.g. v1 (reads prompts/v1.txt)")
    args = parser.parse_args(argv)
    load_prompt(args.prompt)      # before the client: placeholder never sent
    client = AnthropicClient()
    config = {"model": MODEL_ID, "effort": EFFORT, "max_tokens": MAX_TOKENS}
    out = run(args.prompt, client, EVALS_DIR / "cases.json",
              EVALS_DIR / f"results_{args.prompt}.json", config)
    print(f"wrote {len(out['results'])} results to "
          f"evals/results_{args.prompt}.json")


if __name__ == "__main__":
    main(sys.argv[1:])
