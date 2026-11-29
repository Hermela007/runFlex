"""Tests for validation.py (runtime reply validation) and for the
fallback template in advice.py. No API, no key: facts are hand-written or
come from the real engine via run_evals.play_case."""

import importlib.util
import sys
from pathlib import Path

import pytest

import validation
from advice import facts_for_prompt, fallback_message
from run_evals import load_cases, play_case
from validation import day_month, validate_reply

REPO = Path(__file__).resolve().parent

FACTS = {   # a mid-plan next session, hand-written
    "tier": "shifted", "weeks_added": 0, "missed_this_week": 1,
    "finish_date_before": "2027-01-29", "finish_date_after": "2027-01-29",
    "programme_finished": False,
    "next_session": {"day": "2026-12-16", "weekday": "Wednesday",
                     "run_time": "07:00:00", "programme_week": 3,
                     "is_repeat": False, "workout": "Walk 5 min, ..."},
}
NO_NEXT = {**FACTS, "next_session": None}
GOOD = "Your next run is Wednesday in week 3. You'll finish on 29 January."

# The v3 run's leaked-reasoning reply to final_run_missed, verbatim.
V3_LEAK = (
    "Next session is null and programme isn't finished, so they missed the "
    "final run: tell them they're nearly there with one more run left. Tier "
    "is shifted, so don't praise a run. Finish date is same as before, but "
    "rule says no finish date when next_session is null? Rule: \"Otherwise, "
    "always say the finish date\" applies only when not the null case. The "
    "null case instruction only says nearly there and encourage. So don't "
    "mention date or day/time.\n\nYou're so close to the finish line, with "
    "just one more run left to complete the Couch to 5K programme! Get that "
    "final session in when you're ready, and you'll have every reason to be "
    "proud of how far you've come."
)


def test_good_reply_passes_every_check():
    assert validate_reply(GOOD, FACTS) == []


# ---------------------------------------------------------------- weekday ----

def test_weekday_passes_case_insensitive_and_fails_when_missing():
    assert "weekday" not in validate_reply("See you WEDNESDAY. Finish 29 January.", FACTS)
    assert "weekday" in validate_reply("See you soon. Finish 29 January.", FACTS)


def test_weekday_not_required_without_a_next_session():
    assert "weekday" not in validate_reply("One run left.", NO_NEXT)


# ------------------------------------------------------------------ weeks ----

def test_weeks_pass_on_the_right_week_and_fail_on_another():
    assert "weeks" not in validate_reply(GOOD, FACTS)
    assert "weeks" in validate_reply(
        "Wednesday starts week 4. Finish 29 January.", FACTS)


def test_any_week_fails_without_a_next_session():
    assert validate_reply("You finished week 9.", NO_NEXT) == ["weeks"]
    assert validate_reply("One run left.", NO_NEXT) == []


# ------------------------------------------------------------ finish_date ----

@pytest.mark.parametrize("text", [
    "Wednesday, finishing 29 January.",
    "Wednesday, finishing on 29 january 2027.",
    "Wednesday, finishing Friday 29  January.",
])
def test_finish_date_passes_written_out(text):
    assert "finish_date" not in validate_reply(text, FACTS)


@pytest.mark.parametrize("text", [
    "Wednesday, finishing January 29th.",
    "Wednesday, finishing 29th January.",
    "Wednesday, finishing 2027-01-29.",
    "Wednesday, finishing 9 January.",
    "Wednesday, finishing 129 January.",
])
def test_finish_date_fails_otherwise(text):
    assert "finish_date" in validate_reply(text, FACTS)


def test_finish_date_not_required_when_finished_or_no_next_session():
    finished = {**FACTS, "programme_finished": True}
    assert "finish_date" not in validate_reply("See you Wednesday.", finished)
    assert "finish_date" not in validate_reply("One run left.", NO_NEXT)


def test_day_month_has_no_leading_zero_or_year():
    assert day_month("2027-01-29") == "29 January"
    assert day_month("2027-02-05") == "5 February"


# ---------------------------------------- iso dates, internal terms, length --

def test_iso_dates_pass_and_fail():
    assert "no_iso_dates" not in validate_reply(GOOD, FACTS)
    assert "no_iso_dates" in validate_reply(
        "Wednesday 2026-12-16. Finish 29 January.", FACTS)


def test_internal_terms_pass_and_fail():
    assert "no_internal_terms" not in validate_reply(
        "You're on track for Wednesday. Finish 29 January.", FACTS)
    assert "no_internal_terms" in validate_reply(
        "You've shifted to Wednesday. Finish 29 January.", FACTS)


def test_v3_leaked_reasoning_fails_internal_terms():
    facts = {**NO_NEXT, "tier": "shifted"}
    failed = validate_reply(V3_LEAK, facts)
    assert "no_internal_terms" in failed
    assert "length" in failed


def test_length_passes_at_three_and_fails_at_four():
    assert "length" not in validate_reply(
        "Wednesday. Week 3. Finish 29 January.", FACTS)
    assert "length" in validate_reply(
        "Wednesday. Week 3. Finish 29 January. Go well.", FACTS)


def test_failures_are_listed_in_check_order():
    assert validate_reply("Week 4 on 2026-12-16 at_risk. Two. Three. Four.",
                          FACTS) == ["weekday", "weeks", "finish_date",
                                     "no_iso_dates", "no_internal_terms",
                                     "length"]


# ------------------------------------------- shared with the eval checker ----

def test_check_evals_uses_the_same_helpers():
    spec = importlib.util.spec_from_file_location(
        "check_evals_shared", REPO / "evals" / "check_evals.py")
    ce = importlib.util.module_from_spec(spec)
    sys.modules["check_evals_shared"] = ce
    spec.loader.exec_module(ce)
    assert ce.count_sentences is validation.count_sentences
    assert ce._WEEK is validation.WEEK_RE
    assert ce._ISO_DATE is validation.ISO_DATE_RE
    assert ce._INTERNAL is validation.INTERNAL_RE
    assert ce.INTERNAL_TERMS is validation.INTERNAL_TERMS
    assert ce.MAX_SENTENCES == validation.MAX_SENTENCES


# --------------------------------------------------------------- fallback ----

CASES = load_cases(REPO / "evals" / "cases.json")


@pytest.mark.parametrize("case", CASES, ids=[c["id"] for c in CASES])
def test_fallback_passes_validation_for_every_eval_case(case):
    facts = facts_for_prompt(play_case(case))
    assert validate_reply(fallback_message(facts), facts) == []


def test_eval_cases_cover_all_three_fallback_branches():
    texts = {fallback_message(facts_for_prompt(play_case(c))) for c in CASES}
    assert any("completed the final run" in t for t in texts)
    assert any("no more runs scheduled" in t for t in texts)
    assert any(t.startswith("Your next run is on") for t in texts)


def test_fallback_normal_text():
    assert fallback_message(FACTS) == (
        "Your next run is on Wednesday at 07:00, in week 3 of the programme. "
        "Your plan finishes on 29 January.")
