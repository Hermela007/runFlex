"""Off-track detection for the coaching layer.

detect_off_track(before, after, logged) compares a plan before and after
one replan() and sorts the result into a Tier, plus the facts a coach needs
to talk about it (weeks added, finish dates, misses this week, next run).

Contract
--------
- The caller has ALREADY set `logged.status` (DONE or MISSED) on `before`,
  exactly as cli.py does, and then called
  `after = replan(before, today=logged.day)`. Both plans therefore already
  show that status. `logged` is passed in so we know which session it was.
- If `logged.status` is still PLANNED, ValueError is raised before any other
  work: the caller must set it to DONE or MISSED first.
- Pure: no I/O, no clock, and neither plan nor `logged` is ever modified.

Tier rules, checked in this order (first match wins)
----------------------------------------------------
1. weeks_added >= 2           -> REPEAT_TWO_WEEKS
2. weeks_added == 1           -> REPEAT_WEEK
3. logged.status is DONE      -> ON_TRACK
4. missed_this_week >= 2      -> AT_RISK
5. otherwise                  -> SHIFTED  (a single miss; sessions may or
                                           may not actually have moved)

Definitions
-----------
- weeks_added: highest plan week in `after` minus highest in `before`.
- finish_date_before / _after: the last session date in each plan.
- missed_this_week: MISSED sessions in `after` in logged's plan week.
- next_session: the earliest PLANNED session in `after` on or after
  logged.day, or None when no planned session is left.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, time
from enum import Enum
from typing import Optional

from plan_model import Plan, Session, Status, format_segment


class Tier(str, Enum):
    """How far off track the runner is. str-valued so it JSON-encodes as
    its plain value, e.g. "at_risk"."""
    ON_TRACK = "on_track"
    SHIFTED = "shifted"
    AT_RISK = "at_risk"
    REPEAT_WEEK = "repeat_week"
    REPEAT_TWO_WEEKS = "repeat_two_weeks"


@dataclass(frozen=True)
class NextSession:
    day: date
    run_time: time
    programme_week: int
    is_repeat: bool
    workout: str        # same text as the calendar event's description


@dataclass(frozen=True)
class OffTrackReport:
    tier: Tier
    weeks_added: int
    finish_date_before: date
    finish_date_after: date
    missed_this_week: int
    next_session: Optional[NextSession]


def _workout_text(s: Session) -> str:
    """The session's segments as text, built the same way plan_to_ics
    builds an event description."""
    return ", ".join(format_segment(seg) for seg in s.segments)


def _next_session(after: Plan, from_day: date) -> Optional[NextSession]:
    upcoming = [s for s in after.sessions
                if s.status == Status.PLANNED and s.day >= from_day]
    if not upcoming:
        return None
    s = min(upcoming, key=lambda s: s.day)
    return NextSession(
        day=s.day,
        run_time=s.run_time,
        programme_week=s.programme_week,
        is_repeat=s.is_repeat,
        workout=_workout_text(s),
    )


def _tier(weeks_added: int, logged_status: Status, missed_this_week: int) -> Tier:
    if weeks_added >= 2:
        return Tier.REPEAT_TWO_WEEKS
    if weeks_added == 1:
        return Tier.REPEAT_WEEK
    if logged_status == Status.DONE:
        return Tier.ON_TRACK
    if missed_this_week >= 2:
        return Tier.AT_RISK
    return Tier.SHIFTED


def detect_off_track(before: Plan, after: Plan, logged: Session) -> OffTrackReport:
    """Classify the effect of logging `logged` (see the module docstring
    for the contract and the tier order). Reads its arguments only."""
    if logged.status == Status.PLANNED:
        raise ValueError(
            "logged session is still PLANNED: the caller must set "
            "logged.status to DONE or MISSED before calling detect_off_track"
        )
    weeks_added = (max(s.week for s in after.sessions)
                   - max(s.week for s in before.sessions))
    missed_this_week = sum(
        1 for s in after.sessions
        if s.week == logged.week and s.status == Status.MISSED
    )
    return OffTrackReport(
        tier=_tier(weeks_added, logged.status, missed_this_week),
        weeks_added=weeks_added,
        finish_date_before=max(s.day for s in before.sessions),
        finish_date_after=max(s.day for s in after.sessions),
        missed_this_week=missed_this_week,
        next_session=_next_session(after, logged.day),
    )
