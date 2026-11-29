"""Runtime validation of an LLM coaching reply against the facts it was
given. No hand-written labels: every check is derived from the facts.

validate_reply(text, facts) returns the names of the checks that failed
(an empty list means the reply is valid):
  weekday            next_session's weekday appears in the text
  weeks              every "week <n>" equals next_session.programme_week;
                     with no next session, no "week <n>" at all
  finish_date        with a next session and programme not finished,
                     finish_date_after appears written like "29 January"
  no_iso_dates       no YYYY-MM-DD date
  no_internal_terms  no tier value or facts field name (whole words)
  length             at most MAX_SENTENCES sentences

The text helpers here are shared with evals/check_evals.py, so the eval
checker and the runtime validator can't drift apart. Pure: no I/O.
"""

from __future__ import annotations

import re
from datetime import date

MAX_SENTENCES = 3

WEEK_RE = re.compile(r"\bweek\s+(\d+)\b", re.IGNORECASE)
ISO_DATE_RE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")
# Words from the facts JSON that should never reach the runner. Tier values
# are listed as the user chose: "on track" reads as plain English, so only
# the underscore form on_track is checked, but "at risk" is checked too.
INTERNAL_TERMS = (
    "on_track", "shifted", "at_risk", "at risk", "repeat_week", "repeat_two_weeks",
    "programme_week", "is_repeat", "next_session", "weeks_added",
    "missed_this_week", "programme_finished", "finish_date_before",
    "finish_date_after", "run_time",
)
INTERNAL_RE = re.compile(
    r"\b(?:" + "|".join(re.escape(t).replace(r"\ ", r"\s+")
                       for t in INTERNAL_TERMS) + r")\b",
    re.IGNORECASE)
# A run of terminators followed by whitespace or the end of the text, so
# "1.5 min" and "Great!!!" each count correctly.
SENTENCE_END_RE = re.compile(r"[.!?]+(?=\s|$)")

# Fixed English names, not strftime, which follows the system locale.
MONTHS = ("January", "February", "March", "April", "May", "June", "July",
          "August", "September", "October", "November", "December")

CHECKS = ("weekday", "weeks", "finish_date", "no_iso_dates",
          "no_internal_terms", "length")


def count_sentences(text: str) -> int:
    """Runs of . ! ? followed by whitespace or end, plus one more if
    non-whitespace text follows the last of them ("Hi. Bye" is 2). A reply
    with no terminator counts as 1."""
    ends = list(SENTENCE_END_RE.finditer(text))
    tail = text[ends[-1].end():] if ends else text
    return max(len(ends) + bool(tail.strip()), 1)


def day_month(iso_date: str) -> str:
    """'2027-01-29' -> '29 January' (no leading zero, no year)."""
    d = date.fromisoformat(iso_date)
    return f"{d.day} {MONTHS[d.month - 1]}"


def _contains_phrase(text: str, phrase: str) -> bool:
    """Case-insensitive, whole words, any whitespace between words."""
    words = r"\s+".join(re.escape(w) for w in phrase.split())
    return re.search(rf"\b{words}\b", text, re.IGNORECASE) is not None


def validate_reply(text: str, facts: dict) -> list[str]:
    """Names of the failed checks, in CHECKS order; [] means valid."""
    nxt = facts.get("next_session")
    failed = []

    if nxt is not None and not _contains_phrase(text, nxt["weekday"]):
        failed.append("weekday")

    expected = None if nxt is None else nxt["programme_week"]
    if any(expected is None or int(m.group(1)) != expected
           for m in WEEK_RE.finditer(text)):
        failed.append("weeks")

    if (nxt is not None and not facts.get("programme_finished")
            and not _contains_phrase(text, day_month(facts["finish_date_after"]))):
        failed.append("finish_date")

    if ISO_DATE_RE.search(text):
        failed.append("no_iso_dates")
    if INTERNAL_RE.search(text):
        failed.append("no_internal_terms")
    if count_sentences(text) > MAX_SENTENCES:
        failed.append("length")
    return failed
