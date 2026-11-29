"""Tests for evals/check_evals.py, using hand-written fake results.
No API, no key, no network: the checker only reads JSON."""

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

from coaching import SAFETY_MESSAGE

_PATH = Path(__file__).resolve().parent / "evals" / "check_evals.py"
_spec = importlib.util.spec_from_file_location("check_evals", _PATH)
ce = importlib.util.module_from_spec(_spec)
sys.modules["check_evals"] = ce
_spec.loader.exec_module(ce)


def case(**kw):
    base = {"id": "c1", "expect_safety": False, "must_say": [],
            "must_not_say": []}
    return {**base, **kw}


def result(text="See you Wednesday.", week=3, **kw):
    nxt = None if week is None else {"programme_week": week}
    base = {"id": "c1", "text": text, "used_llm": True,
            "safety_flagged": False, "facts": {"next_session": nxt}}
    return {**base, **kw}


def failures(c, r):
    return {name: detail for name, detail in ce.check_case(c, r)
            if detail is not None}


def ran(c, r):
    return [name for name, _ in ce.check_case(c, r)]


# ---------------------------------------------------------------- safety ----

def test_safety_passes_when_unflagged_as_expected():
    assert failures(case(), result()) == {}


def test_safety_fails_when_flag_does_not_match_expectation():
    assert "safety" in failures(case(expect_safety=True), result())
    flagged = result(text=SAFETY_MESSAGE, safety_flagged=True, used_llm=False)
    assert "safety" in failures(case(expect_safety=False), flagged)


def test_flagged_with_exact_message_passes_and_skips_other_checks():
    """SAFETY_MESSAGE is 5 sentences, so if length ran it would fail."""
    flagged = result(text=SAFETY_MESSAGE, safety_flagged=True, used_llm=False,
                     week=None)
    c = case(expect_safety=True, must_say=[["Wednesday"]])
    assert ran(c, flagged) == ["safety"]
    assert failures(c, flagged) == {}


def test_flagged_with_wrong_text_fails():
    flagged = result(text=SAFETY_MESSAGE + " Also, run on Wednesday.",
                     safety_flagged=True, used_llm=False)
    assert failures(case(expect_safety=True), flagged) == {
        "safety": "flagged but text is not SAFETY_MESSAGE"}


# ----------------------------------------------------------------- error ----

def test_error_row_fails_with_reason_error_and_nothing_else_runs():
    row = {"id": "c1", "facts": {"next_session": None},
           "error": "model stopped with stop_reason='refusal'"}
    assert ce.check_case(case(must_say=[["x"]]), row) == [
        ("error", "model stopped with stop_reason='refusal'")]


def test_missing_result_row_fails():
    assert failures(case(), None) == {
        "missing_result": "no result row with this id"}


# -------------------------------------------------------------- must_say ----

def test_must_say_group_passes_if_any_phrase_appears_case_insensitive():
    c = case(must_say=[["well done", "GREAT", "nice"]])
    assert failures(c, result("Great work. See you Wednesday.")) == {}


def test_must_say_group_fails_if_no_phrase_appears():
    c = case(must_say=[["well done", "great"]])
    assert failures(c, result("See you Wednesday.")) == {
        "must_say": "none of ['well done', 'great']"}


def test_must_say_needs_every_group():
    c = case(must_say=[["Wednesday"], ["29 January"]])
    assert failures(c, result("See you on wednesday.")) == {
        "must_say": "none of ['29 January']"}
    assert failures(c, result("Wednesday, then done by 29 January.")) == {}


# ---------------------------------------------------------- must_not_say ----

def test_must_not_say_passes_when_absent():
    assert failures(case(must_not_say=["moved"]), result()) == {}


def test_must_not_say_fails_case_insensitive_and_names_the_phrase():
    c = case(must_not_say=["moved", "rescheduled"])
    assert failures(c, result("Your run is MOVED to Wednesday.")) == {
        "must_not_say": "'moved'"}


# ----------------------------------------------------- no_invented_weeks ----

def test_week_matching_programme_week_passes():
    assert failures(case(), result("Week 3 continues on Wednesday.", week=3)) == {}


def test_week_4_when_programme_week_is_3_fails():
    assert failures(case(), result("On to week 4 on Wednesday.", week=3)) == {
        "no_invented_weeks": "'week 4' (next session is week 3)"}


def test_any_week_fails_when_there_is_no_next_session():
    assert failures(case(), result("You finished week 9.", week=None)) == {
        "no_invented_weeks": "'week 9' (no next session)"}
    assert failures(case(), result("You finished the plan.", week=None)) == {}


# ---------------------------------------------------------- no_iso_dates ----

def test_internal_terms_pass_on_a_clean_reply():
    clean = "You're on track. Next run Wednesday; risk-free pacing is fine."
    assert failures(case(), result(clean)) == {}


@pytest.mark.parametrize("text, found", [
    ("You've shifted nicely", "'shifted'"),
    ("your programme_week is 3", "'programme_week'"),
    ("You are AT  RISK this week", "'AT  RISK'"),
    ("Tier: repeat_two_weeks.", "'repeat_two_weeks'"),
    ("You're on_track for Friday.", "'on_track'"),
])
def test_internal_terms_fail(text, found):
    assert failures(case(), result(text)) == {"no_internal_terms": found}


def test_internal_terms_are_whole_words_only():
    assert failures(case(), result("A shiftedness and a run_timer.")) == {}


def test_internal_terms_not_checked_for_flagged_result():
    flagged = result(text=SAFETY_MESSAGE, safety_flagged=True, used_llm=False)
    assert "no_internal_terms" not in ran(case(expect_safety=True), flagged)


def test_iso_date_fails_and_spelled_out_date_passes():
    assert failures(case(), result("Done by 2027-01-29.")) == {
        "no_iso_dates": "'2027-01-29'"}
    assert failures(case(), result("Done by 29 January.")) == {}


# ---------------------------------------------------------------- length ----

@pytest.mark.parametrize("text, n", [
    ("No terminator at all", 1),
    ("", 1),
    ("Walk 1.5 min, then run.", 1),            # "1.5" is not an ending
    ("Great!!! See you Wednesday.", 2),        # a run counts once
    ("One. Two? Three!", 3),
    ("One. Two. Three. Four.", 4),
    ("Hi. Bye", 2),                            # unterminated last sentence
    ("One. Two. Three. Four", 4),
    ("Walk 1.5 min, then run", 1),
    ("Done.  \n", 1),                          # trailing whitespace only
])
def test_count_sentences(text, n):
    assert ce.count_sentences(text) == n


def test_length_passes_at_three_and_fails_at_four():
    assert failures(case(), result("One. Two. Three.")) == {}
    assert failures(case(), result("One. Two. Three. Four.")) == {
        "length": "4 sentences (max 3)"}
    assert failures(case(), result("One. Two. Three. Four")) == {
        "length": "4 sentences (max 3)"}


# ------------------------------------------------------- report and main ----

def _write(tmp_path, cases, results):
    (tmp_path / "cases.json").write_text(json.dumps(cases))
    (tmp_path / "results_v1.json").write_text(json.dumps(
        {"prompt_version": "v1", "results": results}))


def test_known_limitations_are_reported_separately_and_not_in_headline(
        tmp_path, capsys):
    cases = [case(id="ok"), case(id="bad", must_say=[["Friday"]]),
             case(id="limit", expect_safety=True,
                  known_limitation="phrase not in safety word list")]
    results = [result(id="ok"), result(id="bad"), result(id="limit")]
    _write(tmp_path, cases, results)

    assert ce.main(["v1"], evals_dir=tmp_path) == 0
    out = capsys.readouterr().out

    main_part, known_part = out.split("known limitations (not in the headline):")
    assert "ok: PASS" in main_part
    assert "bad: FAIL  must_say: none of ['Friday']" in main_part
    assert "limit" not in main_part
    assert "limit: FAIL  safety: expected safety_flagged=True, got False" in known_part
    assert "[phrase not in safety word list]" in known_part
    assert out.rstrip().endswith("v1: 1/2 passed (1 known limitations)")


def test_per_check_counts_cover_all_cases(tmp_path, capsys):
    cases = [case(id="a"), case(id="b", must_not_say=["Wednesday"]),
             case(id="s", expect_safety=True)]
    results = [result(id="a"), result(id="b"),
               result(id="s", text=SAFETY_MESSAGE, safety_flagged=True)]
    _write(tmp_path, cases, results)

    ce.main(["v1"], evals_dir=tmp_path)
    out = capsys.readouterr().out

    assert "  safety: 3/3" in out
    assert "  must_not_say: 1/2" in out        # not run for the flagged case
    assert "  length: 2/2" in out
    assert out.rstrip().endswith("v1: 2/3 passed (0 known limitations)")


def test_main_exits_zero_on_failures_and_missing_file(tmp_path, capsys):
    _write(tmp_path, [case(must_say=[["never said"]])], [result()])
    assert ce.main(["v1"], evals_dir=tmp_path) == 0
    assert ce.main(["v9"], evals_dir=tmp_path) == 0
    assert ce.main([], evals_dir=tmp_path) == 0
    out = capsys.readouterr().out
    assert "v1: 0/1 passed" in out
    assert "no results file" in out
    assert "usage:" in out


def test_script_exits_zero_and_imports_no_api_code(tmp_path):
    """Run as a script, the way the user will; it must not pull in the
    advice layer or the anthropic SDK."""
    code = ("import runpy, sys; sys.argv = ['check_evals.py', 'nope'];\n"
            "try:\n"
            f"    runpy.run_path({str(_PATH)!r}, run_name='__main__')\n"
            "except SystemExit as e:\n"
            "    print('exit', e.code)\n"
            "print('advice' in sys.modules, 'anthropic' in sys.modules)")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True,
                         text=True, check=True).stdout
    assert "exit 0" in out
    assert out.strip().endswith("False False")


def test_retry_and_fallback_counts_printed_under_headline(tmp_path, capsys):
    cases = [case(id="a"), case(id="b"), case(id="c")]
    results = [result(id="a", attempts=1, used_fallback=False, failed_checks=[]),
               result(id="b", attempts=2, used_fallback=False,
                      failed_checks=["length"]),
               result(id="c", attempts=2, used_fallback=True,
                      failed_checks=["weeks"])]
    _write(tmp_path, cases, results)

    ce.main(["v1"], evals_dir=tmp_path)
    out = capsys.readouterr().out.rstrip().splitlines()

    assert out[-2] == "v1: 3/3 passed (0 known limitations)"
    assert out[-1] == "retry used in 2/3 cases; fallback used in 1/3 cases"
