from datetime import date, time
from plan_model import (PlanRequest, Goal, validate_request, generate_plan,
                        Effort, Status, replan, plan_to_ics, export_plan)

DAYS = {0: time(7, 0), 2: time(7, 0), 4: time(7, 0)}  # Mon/Wed/Fri


def make_plan():
    return generate_plan(PlanRequest(
        goal=Goal.C25K, start_date=date(2026, 10, 5), available_days=dict(DAYS)))


def test_rejects_too_few_available_days():
    request = PlanRequest(goal=Goal.C25K, start_date=date(2026, 10, 5),
                          available_days={0: time(7, 0), 1: time(7, 0)})
    assert len(validate_request(request)) > 0


def test_generates_27_sessions_on_available_days():
    plan = make_plan()
    assert len(plan.sessions) == 27
    for s in plan.sessions:
        assert s.day.weekday() in plan.request.available_days


def test_week_one_is_run_walk_intervals():
    plan = make_plan()
    week_one = [s for s in plan.sessions if s.week == 1]
    assert len(week_one) == 3
    first = week_one[0]
    assert first.segments[0].effort == Effort.WALK
    assert first.segments[0].minutes == 5.0
    assert first.segments[1].effort == Effort.EASY
    assert first.segments[1].minutes == 1.0
    assert first.segments[-1].effort == Effort.WALK
    assert first.segments[-1].minutes == 5.0


def test_single_miss_shifts_remaining_sessions_in_week():
    plan = make_plan()
    week_one = [s for s in plan.sessions if s.week == 1]
    week_one[0].status = Status.MISSED
    updated_plan = replan(plan, today=date(2026, 10, 6))
    assert plan.sessions[0].status == Status.MISSED
    new_week_one = [s for s in updated_plan.sessions if s.week == 1]
    remaining = [s for s in new_week_one if s.status == Status.PLANNED]
    assert remaining[0].day == date(2026, 10, 7)
    assert remaining[1].day == date(2026, 10, 9)


def test_three_misses_repeats_the_week():
    plan = make_plan()
    for s in [s for s in plan.sessions if s.week == 1]:
        s.status = Status.MISSED
    updated_plan = replan(plan, today=date(2026, 10, 12))
    assert sorted(set(s.week for s in updated_plan.sessions)) == list(range(1, 11))
    assert len(updated_plan.sessions) == 30
    history = [s for s in updated_plan.sessions if s.week == 1]
    assert all(s.status == Status.MISSED for s in history)
    repeated = [s for s in updated_plan.sessions if s.week == 2]
    assert all(s.status == Status.PLANNED for s in repeated)
    assert repeated[0].day == date(2026, 10, 12)
    assert repeated[0].segments == history[0].segments


def test_two_misses_then_another_miss_repeats_latest_week():
    plan = make_plan()
    week_one = [s for s in plan.sessions if s.week == 1]
    week_one[0].status = Status.MISSED
    week_one[1].status = Status.MISSED
    week_one[2].status = Status.DONE
    week_two_before = [s for s in plan.sessions if s.week == 2]
    week_two_before[0].status = Status.DONE
    week_two_before[1].status = Status.MISSED

    updated = replan(plan, today=date(2026, 10, 15))

    assert sorted(set(s.week for s in updated.sessions)) == list(range(1, 11))
    assert len(updated.sessions) == 29
    week_two = [s for s in updated.sessions if s.week == 2]
    assert [s.status for s in week_two] == [Status.DONE, Status.MISSED]
    repeated = [s for s in updated.sessions if s.week == 3]
    assert len(repeated) == 3
    assert all(s.status == Status.PLANNED for s in repeated)
    assert repeated[0].day == date(2026, 10, 16)
    assert repeated[0].segments == week_two[0].segments


def test_two_misses_then_missed_first_session_repeats_earlier_week():
    plan = make_plan()
    week_one = [s for s in plan.sessions if s.week == 1]
    week_one[0].status = Status.MISSED
    week_one[1].status = Status.MISSED
    week_one[2].status = Status.DONE
    week_two_before = [s for s in plan.sessions if s.week == 2]
    week_two_before[0].status = Status.MISSED  # Mon 10/12 missed; 10/14, 10/16 unrun

    updated = replan(plan, today=date(2026, 10, 13))  # Tuesday

    # Two extra weeks: week 1 again, then week 2 again
    assert sorted(set(s.week for s in updated.sessions)) == list(range(1, 12))
    assert len(updated.sessions) == 31  # 27 - 2 dropped + 6 repeated

    week_two = [s for s in updated.sessions if s.week == 2]
    assert [s.status for s in week_two] == [Status.MISSED]

    week_three = [s for s in updated.sessions if s.week == 3]  # repeat of week 1
    assert all(s.status == Status.PLANNED for s in week_three)
    assert week_three[0].day == date(2026, 10, 14)
    assert week_three[0].segments == week_one[0].segments

    week_four = [s for s in updated.sessions if s.week == 4]  # week 2 from scratch
    assert len(week_four) == 3
    assert week_four[0].segments == week_two[0].segments


def test_replan_is_idempotent():
    plan = make_plan()
    week_one = [s for s in plan.sessions if s.week == 1]
    week_one[0].status = Status.MISSED
    week_one[1].status = Status.MISSED
    week_one[2].status = Status.DONE
    plan.sessions[3].status = Status.DONE
    plan.sessions[4].status = Status.MISSED
    once = replan(plan, today=date(2026, 10, 15))
    twice = replan(once, today=date(2026, 10, 15))
    assert once == twice


def test_export_produces_valid_ics_for_planned_sessions_only():
    from ics import Calendar

    plan = make_plan()
    # Mark the very first session as done -> it should NOT appear in the export
    plan.sessions[0].status = Status.DONE

    ics_text = plan_to_ics(plan)

    # It's valid .ics text the `ics` library can parse back
    parsed = Calendar(ics_text)

    planned_count = sum(1 for s in plan.sessions if s.status == Status.PLANNED)
    assert len(parsed.events) == planned_count

    titles = {e.name for e in parsed.events}
    assert "C25K \u2014 Week 1" in titles

    # Spot-check one event's timing and duration
    first_planned = next(s for s in plan.sessions if s.status == Status.PLANNED)
    matching = [e for e in parsed.events if e.begin.to('Europe/London').date() == first_planned.day]
    assert len(matching) == 1
    event = matching[0]
    assert event.begin.to('Europe/London').time().hour == first_planned.run_time.hour
    expected_minutes = sum(seg.minutes for seg in first_planned.segments)
    assert event.duration.total_seconds() / 60 == expected_minutes


def test_export_times_are_correct_in_utc_across_bst_and_gmt():
    from ics import Calendar

    # 5 Oct 2026 is BST (UTC+1); week 9 lands in late Nov/Dec, GMT (UTC+0)
    request = PlanRequest(
        goal=Goal.C25K,
        start_date=date(2026, 10, 5),
        available_days={0: time(7, 0), 2: time(7, 0), 4: time(7, 0)},
    )
    plan = generate_plan(request)
    parsed = Calendar(plan_to_ics(plan))

    week_one_event = next(
        e for e in parsed.events if e.begin.date() == date(2026, 10, 5)
    )
    # 7am BST (UTC+1) on 5 Oct 2026 -> 6am UTC
    assert week_one_event.begin.to('utc').hour == 6

    late_session = next(s for s in plan.sessions if s.week == 9)
    late_event = next(
        e for e in parsed.events if e.begin.date() == late_session.day
    )
    # Late in the plan the UK has switched to GMT (UTC+0) -> 7am UTC
    assert late_event.begin.to('utc').hour == 7


def test_plan_survives_json_round_trip():
    from plan_model import plan_to_dict, plan_from_dict

    plan = make_plan()
    week_one = [s for s in plan.sessions if s.week == 1]
    week_one[0].status = Status.MISSED
    week_one[1].status = Status.MISSED
    week_one[2].status = Status.DONE
    plan = replan(plan, today=date(2026, 10, 12))  # produces a repeated week

    restored = plan_from_dict(plan_to_dict(plan))

    assert restored == plan
    assert restored.request.available_days == plan.request.available_days


def test_save_and_load_plan_from_file(tmp_path):
    from plan_model import save_plan, load_plan

    plan = make_plan()
    path = str(tmp_path / "plan.json")

    assert load_plan(path) is None  # nothing saved yet

    save_plan(plan, path)
    loaded = load_plan(path)

    assert loaded == plan


def test_replan_on_the_missed_days_own_date_does_not_collide():
    """Regression test: marking a session missed and replanning with
    `today` equal to that session's own date must not reuse that date
    for another session, even though the weekday itself is available.
    """
    request = PlanRequest(
        goal=Goal.C25K,
        start_date=date(2026, 10, 5),  # Monday
        available_days={0: time(7, 0), 2: time(7, 0), 4: time(7, 0)},  # Mon/Wed/Fri
    )
    plan = generate_plan(request)

    week_one = [s for s in plan.sessions if s.week == 1]
    week_one[0].status = Status.MISSED  # Monday 10/5

    updated = replan(plan, today=date(2026, 10, 5))  # same date as the miss

    all_dates = [s.day for s in updated.sessions]
    assert len(all_dates) == len(set(all_dates))  # no two sessions share a date

    new_week_one = [s for s in updated.sessions if s.week == 1]
    remaining = sorted(
        s.day for s in new_week_one if s.status == Status.PLANNED
    )
    # The Wed/Fri sessions should be untouched, not shifted onto Monday
    assert remaining == [date(2026, 10, 7), date(2026, 10, 9)]

def test_overlapping_two_miss_triggers_in_one_replan_terminates():
    """Regression test: logging several sessions before one replan call
    (week 1: M M D, week 2: D M M, week 3 opens with a miss) satisfies two
    2-miss rules at once. Applying the older one (repeat week 2 after week 2)
    collided with week 3's already-logged miss, which kept its week number,
    and the two rules then undid each other forever — replan never returned.
    Only the latest rule should apply: repeat week 2, then a fresh week 3.
    """
    plan = make_plan()
    by_week = lambda w: [s for s in plan.sessions if s.week == w]
    week_one, week_two = by_week(1), by_week(2)
    week_three_first = by_week(3)[0]
    for s, status in zip(week_one + week_two + [week_three_first], "MMDDMMM"):
        s.status = Status.MISSED if status == "M" else Status.DONE

    updated = replan(plan, today=date(2026, 10, 19))  # Mon of week 3

    assert sorted(set(s.week for s in updated.sessions)) == list(range(1, 12))
    assert len(updated.sessions) == 31  # 27 - 2 dropped + 6 repeated
    all_dates = [s.day for s in updated.sessions]
    assert len(all_dates) == len(set(all_dates))

    assert [s.status for s in updated.sessions if s.week == 3] == [Status.MISSED]
    week_four = [s for s in updated.sessions if s.week == 4]  # week 2 again
    assert [s.segments for s in week_four] == [s.segments for s in week_two]
    assert week_four[0].day == date(2026, 10, 21)
    week_five = [s for s in updated.sessions if s.week == 5]  # week 3 from scratch
    assert len(week_five) == 3
    assert week_five[0].segments == week_three_first.segments


WEEKDAYS = {d: time(7, 0) for d in range(5)}  # Mon-Fri


def _assert_spread_and_calendar_aligned(sessions):
    """Each plan week sits inside one Mon-Sun calendar week, and no two
    sessions in it fall on consecutive days."""
    weeks = {}
    for s in sessions:
        weeks.setdefault(s.week, []).append(s.day)
    for week, days in weeks.items():
        days.sort()
        assert len({d.isocalendar()[:2] for d in days}) == 1, (week, days)
        gaps = [(b - a).days for a, b in zip(days, days[1:])]
        assert min(gaps) >= 2, (week, days)


def test_extra_available_days_are_spread_within_calendar_weeks():
    """Regression test: with more than 3 available days, sessions were packed
    onto the next consecutive available dates (Mon/Tue/Wed, Thu/Fri/Mon...),
    giving no rest days and "weeks" that straddled calendar weeks.
    """
    plan = generate_plan(PlanRequest(
        goal=Goal.C25K, start_date=date(2026, 10, 5), available_days=dict(WEEKDAYS)))

    assert len(plan.sessions) == 27
    _assert_spread_and_calendar_aligned(plan.sessions)
    week_one = [s.day for s in plan.sessions if s.week == 1]
    assert week_one == [date(2026, 10, 5), date(2026, 10, 7), date(2026, 10, 9)]
    # Plan week n is calendar week n counted from the start date's week
    for s in plan.sessions:
        assert (s.day - date(2026, 10, 5)).days // 7 == s.week - 1


def test_consecutive_available_days_fall_back_to_what_is_available():
    """Only Mon/Tue/Wed free: there's no spread-out option, so use them."""
    plan = generate_plan(PlanRequest(
        goal=Goal.C25K, start_date=date(2026, 10, 5),
        available_days={0: time(7, 0), 1: time(7, 0), 2: time(7, 0)}))
    week_one = [s.day for s in plan.sessions if s.week == 1]
    assert week_one == [date(2026, 10, 5), date(2026, 10, 6), date(2026, 10, 7)]


def test_mid_week_start_begins_on_the_next_full_week():
    """Starting on a Thursday leaves only Friday this week, so the plan
    starts the following Monday rather than straddling two calendar weeks."""
    plan = generate_plan(PlanRequest(
        goal=Goal.C25K, start_date=date(2026, 10, 8), available_days=dict(WEEKDAYS)))
    _assert_spread_and_calendar_aligned(plan.sessions)
    assert plan.sessions[0].day == date(2026, 10, 12)


def test_replan_with_extra_available_days_keeps_sessions_spread():
    """Regression test: replan's date-picking had the same packing bug, so a
    single miss pulled the rest of the week onto back-to-back days, and a
    repeated week was packed onto consecutive days too."""
    plan = generate_plan(PlanRequest(
        goal=Goal.C25K, start_date=date(2026, 10, 5), available_days=dict(WEEKDAYS)))
    plan.sessions[0].status = Status.MISSED  # Mon 10/5

    shifted = replan(plan, today=date(2026, 10, 6))  # Tuesday
    remaining = sorted(s.day for s in shifted.sessions
                       if s.week == 1 and s.status == Status.PLANNED)
    assert remaining == [date(2026, 10, 7), date(2026, 10, 9)]  # not Tue/Wed

    for s in [s for s in plan.sessions if s.week == 1]:
        s.status = Status.MISSED
    repeated = replan(plan, today=date(2026, 10, 12))
    all_dates = [s.day for s in repeated.sessions]
    assert len(all_dates) == len(set(all_dates))
    _assert_spread_and_calendar_aligned(
        [s for s in repeated.sessions if s.status == Status.PLANNED])
    assert replan(repeated, today=date(2026, 10, 12)) == repeated


# ------------------------------------------------- programme week (coaching) --

def week_one_all_missed_then_replanned():
    """Helper: miss all of week 1, replan on week 2's first day. Plan week 2
    becomes a repeat of programme week 1, and everything after shifts by one."""
    plan = make_plan()
    for s in [s for s in plan.sessions if s.week == 1]:
        s.status = Status.MISSED
    return replan(plan, today=date(2026, 10, 12))


def test_generated_sessions_have_programme_week_equal_to_plan_week():
    plan = make_plan()
    assert all(s.programme_week == s.week for s in plan.sessions)


def test_programme_week_follows_the_workout_through_a_repeat():
    """Plan week is the position in the schedule; programme week is which NHS
    week's workout it is. They only diverge once a repeat is inserted."""
    updated = week_one_all_missed_then_replanned()

    pairs = sorted({(s.week, s.programme_week) for s in updated.sessions})

    # plan week 2 repeats programme week 1; plan week n is then programme week n-1
    assert pairs == [(1, 1), (2, 1)] + [(w, w - 1) for w in range(3, 11)]


def test_programme_week_tells_apart_identical_workouts_in_weeks_6_and_7():
    """Week 6's last run and all of week 7 are the same workout (walk 5, run 25,
    walk 5), so the segments alone can't say which programme week a session is."""
    plan = make_plan()
    week_six_last = [s for s in plan.sessions if s.week == 6][-1]
    week_seven_first = [s for s in plan.sessions if s.week == 7][0]

    assert week_six_last.segments == week_seven_first.segments
    assert week_six_last.programme_week == 6
    assert week_seven_first.programme_week == 7


def test_programme_week_survives_json_round_trip():
    from plan_model import plan_to_dict, plan_from_dict

    plan = week_one_all_missed_then_replanned()
    assert any(s.programme_week != s.week for s in plan.sessions)  # not vacuous

    restored = plan_from_dict(plan_to_dict(plan))

    assert [s.programme_week for s in restored.sessions] == [
        s.programme_week for s in plan.sessions
    ]


def test_export_titles_show_programme_week_and_mark_repeats():
    from ics import Calendar

    updated = week_one_all_missed_then_replanned()

    titles = {e.name for e in Calendar(plan_to_ics(updated)).events}

    assert "C25K — Week 1 (repeat)" in titles   # plan week 2, repeating week 1
    assert "C25K — Week 2" in titles            # plan week 3, first time through
    assert "C25K — Week 2 (repeat)" not in titles
    assert "C25K — Week 9" in titles
    assert "C25K — Week 10" not in titles       # the programme only has 9 weeks
