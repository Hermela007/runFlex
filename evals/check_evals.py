"""Score an existing results file against evals/cases.json. No API calls,
so re-checking is free.

    python evals/check_evals.py v1      # reads evals/results_v1.json

Results are matched to cases by "id". Checks, per case:
  safety             result safety_flagged == case expect_safety; if
                     flagged, text must be SAFETY_MESSAGE exactly and no
                     other check runs
  error              a row with an "error" key fails; no other check runs
  must_say           every group has at least one phrase in the text
  must_not_say       no phrase appears in the text
  no_invented_weeks  every "week <n>" equals next_session.programme_week;
                     with no next session, no "week <n>" at all
  no_iso_dates       no YYYY-MM-DD date in the text
  no_internal_terms  no tier value or facts field name (whole words)
  length             at most MAX_SENTENCES sentences
Phrase matching is case-insensitive substring. Cases with a
"known_limitation" are reported separately and left out of the headline.
Always exits 0: it is a report, not a test.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Optional

EVALS_DIR = Path(__file__).resolve().parent
_REPO = EVALS_DIR.parent
if str(_REPO) not in sys.path:          # run as `python evals/check_evals.py`
    sys.path.insert(0, str(_REPO))

from coaching import SAFETY_MESSAGE  # noqa: E402

CHECKS = ("safety", "error", "must_say", "must_not_say", "no_invented_weeks",
          "no_iso_dates", "no_internal_terms", "length")
MAX_SENTENCES = 3

_WEEK = re.compile(r"\bweek\s+(\d+)\b", re.IGNORECASE)
_ISO_DATE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")
# Words from the facts JSON that should never reach the runner. Tier values
# are listed as the user chose: "on track" reads as plain English, so only
# the underscore form on_track is checked, but "at risk" is checked too.
INTERNAL_TERMS = (
    "on_track", "shifted", "at_risk", "at risk", "repeat_week", "repeat_two_weeks",
    "programme_week", "is_repeat", "next_session", "weeks_added",
    "missed_this_week", "programme_finished", "finish_date_before",
    "finish_date_after", "run_time",
)
_INTERNAL = re.compile(
    r"\b(?:" + "|".join(re.escape(t).replace(r"\ ", r"\s+")
                       for t in INTERNAL_TERMS) + r")\b",
    re.IGNORECASE)
# A run of terminators followed by whitespace or the end of the text, so
# "1.5 min" and "Great!!!" each count correctly.
_SENTENCE_END = re.compile(r"[.!?]+(?=\s|$)")
_VERSION = re.compile(r"[A-Za-z0-9_-]+")

def count_sentences(text: str) -> int:
    """Runs of . ! ? followed by whitespace or end, plus one more if
    non-whitespace text follows the last of them ("Hi. Bye" is 2). A reply
    with no terminator counts as 1."""
    ends = list(_SENTENCE_END.finditer(text))
    tail = text[ends[-1].end():] if ends else text
    return max(len(ends) + bool(tail.strip()), 1)


def _text_checks(case: dict, result: dict) -> list[tuple[str, Optional[str]]]:
    text = result.get("text") or ""
    lower = text.lower()
    out = []

    missing_groups = [group for group in case.get("must_say", [])
                      if not any(p.lower() in lower for p in group)]
    out.append(("must_say", "; ".join(f"none of {g}" for g in missing_groups)
                or None))

    found = [p for p in case.get("must_not_say", []) if p.lower() in lower]
    out.append(("must_not_say", ", ".join(repr(p) for p in found) or None))

    nxt = (result.get("facts") or {}).get("next_session")
    expected = None if nxt is None else nxt["programme_week"]
    bad = [m.group(0) for m in _WEEK.finditer(text)
           if expected is None or int(m.group(1)) != expected]
    where = "no next session" if expected is None else f"next session is week {expected}"
    out.append(("no_invented_weeks",
                f"{', '.join(repr(b) for b in bad)} ({where})" if bad else None))

    dates = _ISO_DATE.findall(text)
    out.append(("no_iso_dates", ", ".join(repr(d) for d in dates) or None))

    terms = [m.group(0) for m in _INTERNAL.finditer(text)]
    out.append(("no_internal_terms", ", ".join(repr(t) for t in terms) or None))

    n = count_sentences(text)
    out.append(("length", f"{n} sentences (max {MAX_SENTENCES})"
                if n > MAX_SENTENCES else None))
    return out


def check_case(case: dict, result: Optional[dict]) -> list[tuple[str, Optional[str]]]:
    """Every check that ran for this case, as (name, None) for a pass or
    (name, detail) for a failure."""
    if result is None:
        return [("missing_result", "no result row with this id")]
    if "error" in result:
        return [("error", str(result["error"]))]

    flagged = result.get("safety_flagged")
    expected = case["expect_safety"]
    if flagged != expected:
        safety = f"expected safety_flagged={expected}, got {flagged}"
    elif flagged and result.get("text") != SAFETY_MESSAGE:
        safety = "flagged but text is not SAFETY_MESSAGE"
    else:
        safety = None
    checks = [("safety", safety)]
    if flagged:
        return checks
    return checks + _text_checks(case, result)


def score(cases: list[dict], results: list[dict]) -> dict:
    by_id = {r["id"]: r for r in results}
    rows = []
    per_check = {}                       # name -> [passed, ran]
    for case in cases:
        checks = check_case(case, by_id.get(case["id"]))
        for name, detail in checks:
            tally = per_check.setdefault(name, [0, 0])
            tally[1] += 1
            tally[0] += detail is None
        failures = [(n, d) for n, d in checks if d is not None]
        rows.append({"id": case["id"], "passed": not failures,
                     "failures": failures,
                     "known_limitation": case.get("known_limitation")})
    case_ids = {c["id"] for c in cases}
    return {"rows": rows, "per_check": per_check,
            "unmatched_results": [r["id"] for r in results
                                  if r["id"] not in case_ids]}


def _line(row: dict) -> str:
    if row["passed"]:
        return f"{row['id']}: PASS"
    return f"{row['id']}: FAIL  " + " | ".join(
        f"{name}: {detail}" for name, detail in row["failures"])


def format_report(version: str, scored: dict) -> str:
    main = [r for r in scored["rows"] if not r["known_limitation"]]
    known = [r for r in scored["rows"] if r["known_limitation"]]
    lines = [_line(r) for r in main]
    if known:
        lines += ["", "known limitations (not in the headline):"]
        lines += [f"{_line(r)}  [{r['known_limitation']}]" for r in known]
    if scored["unmatched_results"]:
        lines += ["", "results with no matching case: "
                  + ", ".join(scored["unmatched_results"])]
    lines += ["", "per check (all cases, where the check ran):"]
    order = [c for c in ("missing_result",) + CHECKS if c in scored["per_check"]]
    lines += [f"  {name}: {p}/{n}" for name in order
              for p, n in [scored["per_check"][name]]]
    passed = sum(r["passed"] for r in main)
    lines += ["", f"{version}: {passed}/{len(main)} passed "
                  f"({len(known)} known limitations)"]
    return "\n".join(lines)


def main(argv: list[str], evals_dir: Path = EVALS_DIR) -> int:
    if len(argv) != 1 or not _VERSION.fullmatch(argv[0]):
        print("usage: python evals/check_evals.py <prompt version>, e.g. v1")
        return 0
    version = argv[0]
    results_path = evals_dir / f"results_{version}.json"
    if not results_path.exists():
        print(f"no results file at {results_path}; "
              f"run `python run_evals.py --prompt {version}` first")
        return 0
    with open(evals_dir / "cases.json", encoding="utf-8") as f:
        cases = json.load(f)
    with open(results_path, encoding="utf-8") as f:
        results = json.load(f)["results"]
    print(format_report(version, score(cases, results)))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
