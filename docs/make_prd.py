"""Regenerate C25K_Engine_PRD.pdf with ReportLab.

    pip install reportlab        # not in requirements.txt on purpose;
                                 # on Python 3.9 use reportlab==4.2.5
    python docs/make_prd.py      # writes C25K_Engine_PRD.pdf at the repo root

The original generator script was never committed, so this one was rebuilt
from the PDF's own measurements (A4, Helvetica, the spacing below) to
reproduce its layout. Edit CONTENT and re-run to change the document.
"""

from __future__ import annotations

import sys
from pathlib import Path
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import cm
from reportlab.platypus import KeepTogether, Paragraph, SimpleDocTemplate

OUT = Path(__file__).resolve().parent.parent / "C25K_Engine_PRD.pdf"

STYLES = {
    "title": ParagraphStyle("title", fontName="Helvetica-Bold", fontSize=18,
                            leading=22, spaceAfter=4),
    "subtitle": ParagraphStyle("subtitle", fontName="Helvetica", fontSize=11,
                               leading=14, spaceAfter=14,
                               textColor=colors.HexColor("#555555")),
    "h": ParagraphStyle("h", fontName="Helvetica-Bold", fontSize=13,
                        leading=16, spaceBefore=14, spaceAfter=12,
                        textColor=colors.HexColor("#1a1a1a")),
    "p": ParagraphStyle("p", fontName="Helvetica", fontSize=10, leading=14.5,
                        spaceAfter=8),
    "bullet": ParagraphStyle("bullet", fontName="Helvetica", fontSize=10,
                             leading=14.5, spaceAfter=4, leftIndent=14,
                             bulletIndent=0, bulletFontName="Helvetica",
                             bulletFontSize=10),
    "note": ParagraphStyle("note", fontName="Helvetica", fontSize=8.5,
                           leading=12, spaceBefore=10,
                           textColor=colors.HexColor("#666666")),
}

CONTENT = [
    ("title", "Adaptive Running Plan Generator"),
    ("subtitle", "Product Requirements Document — Version 1 (Couch-to-5K)"),

    ("h", "1. Problem & Purpose"),
    ("p", "This project builds a personal run-plan engine that generates a "
          "couch-to-5K schedule around the user's own available days, and "
          "adapts the plan when sessions are missed."),
    ("p", "Note: plan length is goal-specific. C25K runs 9 weeks; other "
          "distance goals (10K, 15K, half marathon, marathon), planned for "
          "later versions, will each have their own length — none of them "
          "are fixed to 9 weeks."),

    ("h", "2. Audience"),
    ("bullet", "Primary: the developer, as a personal training tool."),
    ("bullet", "Secondary: anyone starting a couch-to-5K programme who wants "
               "a schedule that fits their own week rather than a fixed "
               "calendar."),

    ("h", "3. Scope — Version 1"),
    ("p", "In scope:"),
    ("bullet", "One goal only: Couch-to-5K (C25K) — a fixed 9-week run/walk "
               "interval progression."),
    ("bullet", "A plan generator that places sessions onto the user's chosen "
               "available weekdays, starting from a chosen start date."),
    ("bullet", "A replan function that adjusts the remaining schedule when "
               "sessions are missed (see Section 6)."),
    ("bullet", "Automated tests (pytest) covering generation and replanning, "
               "including edge cases."),
    ("bullet", "Calendar export: a generated plan can be exported as an .ics "
               "file, importable into Google Calendar, Apple Calendar, or "
               "Outlook."),
    ("p", "Out of scope for v1 (deferred):"),
    ("bullet", "10K, 15K, half marathon and marathon plans, and the "
               "recovery/speed/long session structure they require."),
    ("bullet", "Pace targets or pace-based speed work (effort-based cues "
               "only, e.g. \"3 min hard\")."),
    ("bullet", "A front end / UI of any kind — v1 is a script or CLI "
               "producing an .ics file."),
    ("bullet", "Auto-detection of fitness level; the user simply selects "
               "C25K."),
    ("bullet", "Notes/journaling per session, and any calorie or step "
               "tracking."),

    ("h", "3b. Tech Stack"),
    ("bullet", "Language: Python (engine, tests, CLI). TypeScript may be used "
               "later if a web front end is built, but is out of scope for "
               "v1."),
    ("bullet", "Testing: pytest."),
    ("bullet", "Calendar export: the ics Python library (rather than "
               "hand-writing the .ics format), to keep focus on the "
               "scheduling logic."),
    ("bullet", "Version control: new GitHub repository, with a Python virtual "
               "environment (venv) for dependencies — consistent with "
               "previous projects."),
    ("bullet", "Interface (v1): command-line only — no front end. A UI (Figma "
               "design, then a web app) is deferred until after the engine "
               "and tests are complete; designing screens now would mean "
               "guessing at a UI for logic that doesn't exist yet."),

    ("h", "4. Inputs & Outputs"),
    ("p", "Inputs (PlanRequest):"),
    ("bullet", "Goal — fixed to C25K in v1."),
    ("bullet", "Start date — the date the plan begins."),
    ("bullet", "Available days — the weekdays the user can run (must supply "
               "at least 3, since C25K runs 3x/week)."),
    ("bullet", "Max session minutes — used to sanity-check that a session "
               "fits the user's available time (C25K sessions are ~20–35 "
               "minutes including warm-up/cool-down)."),
    ("p", "Output (Plan):"),
    ("bullet", "An ordered list of Sessions, one per scheduled run, each "
               "with: a date, a week number (1–9), a type (walk/run interval "
               "structure), a list of segments (e.g. \"run 1 min, walk 90 "
               "sec, x8\"), and a status (planned / done / missed)."),
    ("bullet", "An .ics file representing the current plan, regenerated "
               "after any replan."),

    ("h", "5. Core Rules (v1 — C25K)"),
    ("bullet", "The plan always follows the standard 9-week C25K run/walk "
               "progression (fixed week-by-week structure; not "
               "user-configurable in v1)."),
    ("bullet", "Exactly 3 sessions are scheduled per week, placed on the "
               "user's chosen available days."),
    ("bullet", "Sessions are spaced out across the week where possible, "
               "rather than clustered on consecutive days, to allow "
               "recovery."),
    ("bullet", "The plan is a pure function of its inputs: given the same "
               "request, it always produces the same schedule (no hidden "
               "state or randomness)."),

    ("h", "6. Missed-Session Handling (Replan)"),
    ("p", "runFlex's replanning rules are my own, openly inspired by Runna's "
          "Plan Realignment."),
    ("p", "Rules for v1 — three tiers:"),
    ("bullet", "1 miss in a week: mark it \"missed\", then shift the "
               "remaining \"planned\" sessions in that week onto the next "
               "available days from today. The week is not extended for a "
               "single miss."),
    ("bullet", "2 misses in a week (week A): shift the remainder the same way "
               "as a single miss, but flag the week as at risk. No week is "
               "repeated yet on its own."),
    ("bullet", "Escalation — a miss in the week right after an at-risk week "
               "(week B): look at week B's first session. If that first "
               "session was missed, the user never properly started week B, "
               "so week A is repeated, followed by a fresh restart of week B "
               "— the plan grows by two weeks. If week B's first session was "
               "completed and a later one was missed instead, week B is "
               "repeated in place — the plan grows by one week."),
    ("bullet", "3 or more misses in a single week (any week): that week is "
               "repeated immediately, regardless of the weeks before or "
               "after it — the plan grows by one week."),
    ("bullet", "In every repeat case, any sessions in the repeated week that "
               "had not yet happened are dropped; the repeat replaces them "
               "rather than running alongside them."),
    ("bullet", "The week-by-week C25K structure itself never changes; only "
               "which calendar dates each week's sessions fall on, and how "
               "many weeks the plan contains."),
    ("bullet", "Replanning only ever affects sessions that are still "
               "\"planned\" — completed or already-missed sessions are never "
               "altered, only repeated going forward."),
    ("bullet", "Replanning is idempotent: running it again on an "
               "already-replanned schedule with no new misses makes no "
               "further changes."),

    ("h", "7. Acceptance Criteria"),
    ("p", "Each of these is intended to become a pytest test case:"),
    ("bullet", "Given a start date and 3 available weekdays, generate_plan "
               "returns exactly 27 sessions (9 weeks x 3), each falling on "
               "one of the chosen weekdays."),
    ("bullet", "Given only 2 available weekdays, validate_request rejects the "
               "request (C25K needs 3 sessions/week)."),
    ("bullet", "Marking one session as \"missed\" and calling replan "
               "reschedules only the remaining sessions in that week, onto "
               "the user's available days, without changing sessions in "
               "later weeks."),
    ("bullet", "Marking all 3 sessions in a week as \"missed\" causes that "
               "week to repeat; all later weeks shift forward by one, and the "
               "plan's total length grows by one week."),
    ("bullet", "Marking 2 sessions missed in week A, then the first session "
               "of week B missed, causes week A to repeat followed by a fresh "
               "week B — the plan grows by two weeks."),
    ("bullet", "Marking 2 sessions missed in week A, then a later (non-first) "
               "session of week B missed, causes week B alone to repeat — the "
               "plan grows by one week."),
    ("bullet", "Calling replan a second time with no new misses since the "
               "first call produces an identical plan (idempotence)."),
    ("bullet", "A completed (\"done\") session is never modified by replan."),
    ("bullet", "The exported .ics file contains one calendar event per "
               "planned session, each with the correct date and a "
               "description of the run/walk structure."),

    ("h", "8. Build Order"),
    ("bullet", "1. Data model — PlanRequest, Session, Segment (done — see "
               "plan_model.py)."),
    ("bullet", "2. validate_request — reject invalid requests (e.g. too few "
               "available days)."),
    ("bullet", "3. generate_plan — build the fixed 9-week C25K schedule onto "
               "available days."),
    ("bullet", "4. Tests for 2 and 3, covering the acceptance criteria "
               "above."),
    ("bullet", "5. replan — single-miss shifting, then repeated-miss week "
               "restart, with tests."),
    ("bullet", "6. .ics export — convert a Plan into a calendar file."),
    ("bullet", "7. CLI entry point — collect inputs, run the engine, write "
               "the .ics file."),

    ("h", "9. Definition of Done — Version 1"),
    ("bullet", "generate_plan and replan are implemented and covered by "
               "passing pytest tests for all acceptance criteria in Section "
               "7."),
    ("bullet", "A plan can be exported to a valid .ics file that opens "
               "correctly in at least one calendar app."),
    ("bullet", "Code is committed to GitHub with a README explaining the "
               "project, the rules above."),
    ("note", "Note: progression numbers and scheduling rules above are "
             "simplified for a first build and are not medical or coaching "
             "advice."),
]


def _paragraph(kind, text):
    if kind == "bullet":
        return Paragraph(escape(text), STYLES["bullet"], bulletText="•")
    return Paragraph(escape(text), STYLES[kind])


def flowables(content):
    """Bullets are never split across pages, and a heading always moves
    with the item after it, so no heading is left at the foot of a page.
    (A heading and its first item share one KeepTogether, because
    ReportLab's keepWithNext won't join onto a KeepTogether.)"""
    out = []
    i = 0
    while i < len(content):
        kind, text = content[i]
        if kind == "h" and i + 1 < len(content):
            out.append(KeepTogether([_paragraph(kind, text),
                                     _paragraph(*content[i + 1])]))
            i += 2
            continue
        para = _paragraph(kind, text)
        out.append(KeepTogether(para) if kind == "bullet" else para)
        i += 1
    return out


def build(path: Path = OUT, content=CONTENT) -> None:
    doc = SimpleDocTemplate(str(path), pagesize=A4,
                            leftMargin=2.2 * cm, rightMargin=2.2 * cm,
                            topMargin=2 * cm, bottomMargin=2 * cm)
    doc.build(flowables(content))


if __name__ == "__main__":
    build(Path(sys.argv[1]) if len(sys.argv) > 1 else OUT)
