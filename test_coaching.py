"""Tests for coaching.detect_off_track and coaching.safety_check.

Every scenario is built through the real engine: generate_plan, set a
status, replan(before, today=logged.day), the same way cli.py logs a
session. Most scenarios log one session at a time, in date order, as the
CLI does. The three "rule order" tests log several sessions before a
single replan (as the engine tests do). That is the only way to reach some
combinations, e.g. a DONE log that still adds weeks.

Plan used throughout (make_plan): Mon/Wed/Fri from Mon 5 Oct 2026.
  week 1: 10/5, 10/7, 10/9   week 2: 10/12, 10/14, 10/16   week 3: 10/19, ...
"""

import copy
import re
import json
from datetime import date

import pytest
from ics import Calendar

from coaching import (SAFETY_MESSAGE, SAFETY_PHRASES, SAFETY_WORDS,
                      NextSession,
                      OffTrackReport, SafetyResult, Tier, detect_off_track,
                      safety_check)
from plan_model import Status, plan_to_ics, replan
from test_plan_model import make_plan

D, M = Status.DONE, Status.MISSED


def log_next(plan, status):
    """Log the earliest PLANNED session the way cli.py does.

    Returns (before, after, logged): `before` is `plan` with the status set,
    `after` is replan(before, today=logged.day).
    """
    logged = min((s for s in plan.sessions if s.status == Status.PLANNED),
                 key=lambda s: s.day)
    logged.status = status
    return plan, replan(plan, today=logged.day), logged


def log(plan, index, status):
    """log_next plus detect_off_track; returns (after, report). `index` is the
    position in the upcoming list (cli.py's session number minus one). cli.py
    only accepts the earliest session, so only 0 is allowed."""
    assert index == 0, "cli.py only logs the earliest planned session"
    before, after, logged = log_next(plan, status)
    return after, detect_off_track(before, after, logged)


def log_sequence(statuses, plan=None):
    """Log several sessions one at a time; return the last (before, after,
    logged) plus the report for every step."""
    plan = plan or make_plan()
    reports = []
    for status in statuses:
        before, after, logged = log_next(plan, status)
        reports.append(detect_off_track(before, after, logged))
        plan = after
    return before, after, logged, reports


def log_batch(statuses_by_week, logged_week, logged_index):
    """Set several statuses on a fresh plan, then replan once with today =
    the logged session's date. statuses_by_week maps plan week -> string of
    'D'/'M' for that week's sessions in date order."""
    plan = make_plan()
    for week, codes in statuses_by_week.items():
        sessions = sorted((s for s in plan.sessions if s.week == week),
                          key=lambda s: s.day)
        for s, code in zip(sessions, codes):
            s.status = D if code == "D" else M
    logged = sorted((s for s in plan.sessions if s.week == logged_week),
                    key=lambda s: s.day)[logged_index]
    return plan, replan(plan, today=logged.day), logged


def ics_description_on(plan, day):
    events = [e for e in Calendar(plan_to_ics(plan)).events
              if e.begin.to("Europe/London").date() == day]
    assert len(events) == 1
    return events[0].description


# ------------------------------------------------------------ the tiers ----

def test_done_session_is_on_track():
    before, after, logged = log_next(make_plan(), D)

    report = detect_off_track(before, after, logged)

    assert report.tier == Tier.ON_TRACK
    assert report.weeks_added == 0
    assert report.missed_this_week == 0
    assert report.finish_date_after == report.finish_date_before


def test_single_miss_with_sessions_left_in_week_is_shifted():
    before, after, logged = log_next(make_plan(), M)  # Mon 10/5

    report = detect_off_track(before, after, logged)

    assert report.tier == Tier.SHIFTED
    assert report.weeks_added == 0
    assert report.missed_this_week == 1
    assert report.next_session.day == date(2026, 10, 7)


def test_missing_last_session_of_week_is_shifted_not_on_track():
    """Nothing is left in the week to move, but a miss is still a miss."""
    *_, reports = log_sequence([D, D, M])  # miss Fri 10/9

    report = reports[-1]
    assert report.tier == Tier.SHIFTED
    assert report.weeks_added == 0
    assert report.missed_this_week == 1
    assert report.next_session.day == date(2026, 10, 12)  # week 2 as planned


def test_two_misses_in_a_week_is_at_risk():
    *_, reports = log_sequence([M, M])

    assert [r.tier for r in reports] == [Tier.SHIFTED, Tier.AT_RISK]
    assert reports[-1].missed_this_week == 2
    assert reports[-1].weeks_added == 0


def test_misses_in_an_earlier_week_do_not_count_towards_this_week():
    """Two misses in week 1, all of week 2 done, one miss in week 3: the
    count is per plan week, so this is a single miss, not at_risk."""
    *_, logged, reports = log_sequence([M, M, D, D, D, D, M])

    assert logged.day == date(2026, 10, 19)  # Mon of week 3
    report = reports[-1]
    assert report.tier == Tier.SHIFTED
    assert report.missed_this_week == 1
    assert report.weeks_added == 0


def test_misses_in_a_repeated_week_count_that_week_only():
    plan = make_plan()
    for _ in range(3):                      # miss all of week 1, one log at a time
        plan, report = log(plan, 0, Status.MISSED)
    assert report.tier == Tier.REPEAT_WEEK  # the 3rd miss inserts the repeat

    plan, report = log(plan, 0, Status.MISSED)   # 1st miss in the repeat
    assert (report.tier, report.missed_this_week) == (Tier.SHIFTED, 1)
    plan, report = log(plan, 0, Status.MISSED)   # 2nd miss in the repeat
    assert (report.tier, report.missed_this_week) == (Tier.AT_RISK, 2)


def test_three_misses_repeats_the_week_and_pushes_the_finish_back():
    *_, reports = log_sequence([M, M, M])

    report = reports[-1]
    assert report.tier == Tier.REPEAT_WEEK
    assert report.weeks_added == 1
    assert report.missed_this_week == 3   # also satisfies rule 4: order matters
    assert report.finish_date_after > report.finish_date_before
    assert report.finish_date_after - report.finish_date_before == (
        date(2026, 12, 11) - date(2026, 12, 4))  # one calendar week later


def test_two_misses_then_first_session_miss_repeats_two_weeks():
    """The engine's "2 misses, then miss the next week's first session"
    scenario, logged one session at a time."""
    *_, logged, reports = log_sequence([M, M, D, M])

    assert logged.day == date(2026, 10, 12)
    report = reports[-1]
    assert report.tier == Tier.REPEAT_TWO_WEEKS
    assert report.weeks_added == 2
    assert report.missed_this_week == 1   # would be "shifted" if rule 1 came last
    assert report.finish_date_after > report.finish_date_before


# ------------------------------------------------- tier rule ordering ----
# Each test sits where two rules' conditions overlap, so it fails if the
# rules are reordered. Rules 1 (>= 2) and 2 (== 1) cannot overlap, so no
# test can tell their relative order apart.

def test_order_repeat_two_weeks_beats_done():
    """Rule 1 before rule 3: week 1 M M D, week 2 M D D, logged = week 2's
    Friday (DONE). The replan still inserts weeks 1 and 2 again."""
    before, after, logged = log_batch({1: "MMD", 2: "MDD"}, 2, 2)

    report = detect_off_track(before, after, logged)

    assert logged.status == Status.DONE
    assert report.weeks_added == 2
    assert report.tier == Tier.REPEAT_TWO_WEEKS


def test_order_repeat_two_weeks_beats_at_risk():
    """Rule 1 before rule 4: week 1 M M D, week 2 M M, logged = week 2's
    Wednesday. Two misses this week and two weeks added."""
    before, after, logged = log_batch({1: "MMD", 2: "MM"}, 2, 1)

    report = detect_off_track(before, after, logged)

    assert report.missed_this_week == 2
    assert report.weeks_added == 2
    assert report.tier == Tier.REPEAT_TWO_WEEKS


def test_order_repeat_week_beats_done():
    """Rule 2 before rule 3: week 1 M M D, week 2 D M D, logged = week 2's
    Friday (DONE). The replan repeats week 2."""
    before, after, logged = log_batch({1: "MMD", 2: "DMD"}, 2, 2)

    report = detect_off_track(before, after, logged)

    assert logged.status == Status.DONE
    assert report.weeks_added == 1
    assert report.tier == Tier.REPEAT_WEEK


def test_order_done_beats_at_risk():
    """Rule 3 before rule 4: two misses this week, but the session just
    logged was done."""
    *_, reports = log_sequence([M, M, D])

    report = reports[-1]
    assert report.missed_this_week == 2
    assert report.weeks_added == 0
    assert report.tier == Tier.ON_TRACK


# ------------------------------------------------------- next_session ----

def test_next_session_is_the_repeat_after_a_week_is_repeated():
    *_, after, logged, reports = log_sequence([M, M, M])

    nxt = reports[-1].next_session
    assert isinstance(nxt, NextSession)
    assert nxt.day == date(2026, 10, 12)
    assert nxt.is_repeat is True
    assert nxt.programme_week == 1
    repeat = next(s for s in after.sessions if s.day == nxt.day)
    assert nxt.run_time == repeat.run_time
    assert nxt.workout == ics_description_on(after, nxt.day)
    assert nxt.workout.startswith("Walk 5 min, Run 1 min, Walk 1.5 min")


def test_next_session_after_two_week_repeat_is_the_repeat_of_week_one():
    *_, after, _, reports = log_sequence([M, M, D, M])

    nxt = reports[-1].next_session
    assert nxt.day == date(2026, 10, 14)
    assert nxt.is_repeat is True
    assert nxt.programme_week == 1
    assert nxt.workout == ics_description_on(after, nxt.day)


def test_next_session_is_none_when_last_session_is_done():
    plan = make_plan()
    *_, logged, reports = log_sequence([D] * len(plan.sessions), plan)

    assert logged.day == max(s.day for s in plan.sessions)
    assert reports[-1].tier == Tier.ON_TRACK
    assert reports[-1].next_session is None


# ---------------------------------------------------------- the report ----

def test_report_and_next_session_are_frozen():
    import dataclasses
    import pytest

    before, after, logged = log_next(make_plan(), M)
    report = detect_off_track(before, after, logged)

    assert isinstance(report, OffTrackReport)
    with pytest.raises(dataclasses.FrozenInstanceError):
        report.tier = Tier.ON_TRACK
    with pytest.raises(dataclasses.FrozenInstanceError):
        report.next_session.day = date(2030, 1, 1)


def test_tier_values_serialise_as_plain_strings():
    assert json.dumps([t for t in Tier]) == json.dumps(
        ["on_track", "shifted", "at_risk", "repeat_week", "repeat_two_weeks"])


def test_unlogged_session_raises_value_error_without_mutating():
    """The caller must set logged.status before calling; a PLANNED session
    means it forgot, so refuse rather than guess a tier."""
    import pytest

    plan = make_plan()
    logged = min(plan.sessions, key=lambda s: s.day)  # status left PLANNED
    after = replan(plan, today=logged.day)
    copies = copy.deepcopy((plan, after, logged))

    with pytest.raises(ValueError,
                       match=r"must set logged\.status to DONE or MISSED"):
        detect_off_track(plan, after, logged)

    assert (plan, after, logged) == copies


# -------------------------------------------------------------- purity ----

def test_detect_off_track_does_not_mutate_its_inputs():
    # The two-week-repeat scenario, so every field's code path runs.
    before, after, logged, _ = log_sequence([M, M, D, M])

    before_copy, after_copy, logged_copy = (
        copy.deepcopy(before), copy.deepcopy(after), copy.deepcopy(logged))

    report = detect_off_track(before, after, logged)

    assert report.tier == Tier.REPEAT_TWO_WEEKS  # a non-trivial path ran
    assert before == before_copy
    assert after == after_copy
    assert logged == logged_copy


# -------------------------------------------------------- safety_check ----
# Every note below is a literal string, not built from SAFETY_WORDS, so a
# change to the word list has to be matched by a deliberate test change.

# The full list, written out by hand (not imported or derived), so adding or
# removing a word in coaching.py fails test_safety_words_are_exactly_the_list.
EXPECTED_SAFETY_WORDS = (
    "pain", "pains", "painful",
    "hurt", "hurts", "hurting",
    "ache", "aches", "aching", "ached",
    "injury", "injured", "injuries",
    "sprain", "sprains", "sprained",
    "strain", "strains", "strained",
    "swollen", "swelling",
    "limp", "limping",
    "ill", "illness", "sick", "sickness", "unwell",
    "fever", "flu", "covid",
    "dizzy", "dizziness",
    "faint", "fainted", "fainting",
    "nauseous", "nauseated", "nausea",
    "vomit", "vomits", "vomited", "vomiting",
    "palpitations", "collapsed",
    "twist", "twisted",
)

# The phrase list, written out by hand for the same reason.
EXPECTED_SAFETY_PHRASES = (
    "rolled my ankle",
    "pulled a muscle",
    "pulled my hamstring",
    "threw up",
    "can t breathe",
    "cant breathe",
    "chest felt tight",
    "chest is tight",
    "short of breath",
)

# The runner-facing message, written out by hand (not imported or derived),
# so any change to the wording in coaching.py needs a deliberate test edit.
EXPECTED_SAFETY_MESSAGE = (
    "Thanks for letting me know. If you're in pain or feeling unwell, please "
    "stop running and rest. If it's severe, gets worse or doesn't settle, "
    "speak to a GP or call NHS 111, or 999 in an emergency. I'm not giving "
    "training advice this time. Your plan is saved, so come back when "
    "you're ready."
)

def test_listed_words_trigger_including_an_inflection():
    for note in ["my knee is painful",
                 "my calf hurts",
                 "I feel sick",
                 "felt dizzy near the end",
                 "think I sprained my ankle"]:
        result = safety_check(note)
        assert result.flagged is True, note
        assert result.message == SAFETY_MESSAGE, note
    assert safety_check("my knee is painful").matched_words == ("painful",)


def test_painfully_does_not_trigger():
    result = safety_check("painfully slow")
    assert result.flagged is False
    assert result.matched_words == ()


def test_substring_traps_do_not_trigger():
    for note in ["the hill was hard", "felt a chill"]:   # contain "ill"
        result = safety_check(note)
        assert result.flagged is False, note
        assert result.matched_words == (), note


def test_case_punctuation_and_hyphen_still_trigger():
    for note in ["PAIN", "Pain.", "knee-pain"]:
        result = safety_check(note)
        assert result.flagged is True, note
        assert result.matched_words == ("pain",), note


def test_contraction_ill_does_not_match_ill():
    """Apostrophes split words: "I'll" is "i" + "ll", neither is "ill".
    Curly and straight apostrophes behave the same."""
    for note in ["I'll go tomorrow", "I\u2019ll go tomorrow"]:
        result = safety_check(note)
        assert result.flagged is False, note
        assert result.matched_words == (), note


def test_sore_is_deliberately_not_a_safety_word():
    """'sore' (like 'tight' and 'stiff') was left out on purpose: ordinary
    muscle soreness after a run should not block coaching."""
    result = safety_check("my legs are sore")
    assert result.flagged is False
    assert result.message is None


def test_empty_notes_are_not_flagged():
    for note in [None, "", "   "]:
        assert safety_check(note) == SafetyResult(
            flagged=False, matched_words=(), message=None), repr(note)


def test_matched_words_are_sorted_and_deduplicated():
    result = safety_check("Sick and dizzy, still sick. Felt SICK and dizzy")
    assert result.flagged is True
    assert result.matched_words == ("dizzy", "sick")


def test_flagged_message_points_to_nhs_111_and_999():
    flagged = safety_check("bad knee pain")
    assert flagged.message == SAFETY_MESSAGE
    assert "NHS 111" in flagged.message
    assert "999" in flagged.message
    assert safety_check("felt fine").message is None


def test_ordinary_note_is_not_flagged():
    assert safety_check("felt great, easy run") == SafetyResult(
        flagged=False, matched_words=(), message=None)


def test_safety_result_is_frozen():
    import dataclasses
    import pytest

    result = safety_check("pain")
    with pytest.raises(dataclasses.FrozenInstanceError):
        result.flagged = False


def test_expected_safety_words_has_47_distinct_words():
    """Guards the test's own list against a typo or duplicate."""
    assert len(EXPECTED_SAFETY_WORDS) == 47
    assert len(set(EXPECTED_SAFETY_WORDS)) == 47


def test_safety_words_are_exactly_the_list():
    assert frozenset(EXPECTED_SAFETY_WORDS) == SAFETY_WORDS


@pytest.mark.parametrize("word", EXPECTED_SAFETY_WORDS)
def test_each_listed_word_is_flagged_on_its_own(word):
    result = safety_check(f"today: {word}")
    assert result.flagged is True
    assert result.matched_words == (word,)


def test_apostrophe_separates_words():
    for note in ["the pain's really bad", "the pain\u2019s really bad"]:
        result = safety_check(note)
        assert result.flagged is True, note
        assert result.matched_words == ("pain",), note


def test_matched_words_sorted_with_five_words_and_a_repeat():
    result = safety_check("vomit, then dizzy, sick, fever and a limp. Still dizzy")
    assert result.matched_words == ("dizzy", "fever", "limp", "sick", "vomit")


def test_digits_separate_words():
    result = safety_check("covid19")
    assert result.flagged is True
    assert result.matched_words == ("covid",)


def test_safety_message_is_exactly_the_agreed_text():
    assert SAFETY_MESSAGE == EXPECTED_SAFETY_MESSAGE


# -------------------------------------------------- programme_finished ----

def test_programme_finished_when_final_run_is_done():
    plan = make_plan()
    *_, reports = log_sequence([D] * len(plan.sessions), plan)

    assert reports[-1].programme_finished is True
    assert not any(r.programme_finished for r in reports[:-1])


def test_programme_not_finished_when_final_run_is_missed():
    """Nothing PLANNED is left, but the last run was missed, not done."""
    plan = make_plan()
    n = len(plan.sessions)
    *_, after, _, reports = log_sequence([D] * (n - 1) + [M], plan)

    assert not any(s.status == Status.PLANNED for s in after.sessions)
    assert reports[-1].next_session is None
    assert reports[-1].programme_finished is False


def test_programme_not_finished_after_a_mid_plan_done():
    *_, reports = log_sequence([D])

    assert reports[-1].next_session is not None
    assert reports[-1].programme_finished is False


# ---------------------------------------------------- safety phrases ----

def test_expected_safety_phrases_has_9_distinct_phrases():
    assert len(EXPECTED_SAFETY_PHRASES) == 9
    assert len(set(EXPECTED_SAFETY_PHRASES)) == 9


def test_safety_phrases_are_exactly_the_list():
    assert frozenset(EXPECTED_SAFETY_PHRASES) == SAFETY_PHRASES


@pytest.mark.parametrize("phrase", EXPECTED_SAFETY_PHRASES)
def test_each_listed_phrase_is_written_as_note_tokens(phrase):
    """A phrase that isn't lower-case letter runs joined by single spaces
    could never match the note's tokens."""
    assert " ".join(re.findall(r"[^\W\d_]+", phrase.lower())) == phrase


@pytest.mark.parametrize("phrase", EXPECTED_SAFETY_PHRASES)
def test_each_listed_phrase_is_flagged_on_its_own(phrase):
    result = safety_check(f"today: {phrase}")
    assert result.flagged is True
    assert result.matched_words == (phrase,)
    assert result.message == SAFETY_MESSAGE


@pytest.mark.parametrize("note, matched", [
    ("I can't breathe properly", ("can t breathe",)),
    ("I can\u2019t breathe properly", ("can t breathe",)),
    ("Rolled my ankle!", ("rolled my ankle",)),
    ("PULLED A MUSCLE in my calf", ("pulled a muscle",)),
    ("threw-up after the hill", ("threw up",)),
    ("twisted my ankle", ("twisted",)),
    ("threw up and felt dizzy", ("dizzy", "threw up")),
])
def test_phrases_in_real_notes(note, matched):
    result = safety_check(note)
    assert result.flagged is True
    assert result.matched_words == matched


def test_the_route_twisted_is_an_accepted_false_positive():
    result = safety_check("the route twisted")
    assert result.flagged is True
    assert result.matched_words == ("twisted",)


@pytest.mark.parametrize("note", [
    "I rolled out of bed",
    "my ankle rolled my way",        # words present but not in order
    "short of breathe-work time",    # 'breathe' is not 'breath'
    "threw it up the hill",          # not consecutive
])
def test_phrase_words_out_of_sequence_do_not_trigger(note):
    result = safety_check(note)
    assert result.flagged is False, note
    assert result.matched_words == ()
