# runFlex

A personalised Couch-to-5K training plan generator — built because I wanted
a running app that plans around *my* real weekly schedule, and I wanted to
build that scheduling logic myself.

The interesting part is the scheduling engine, not the UI. It's deliberately
built so the logic (plan generation, rescheduling after a missed run) is a
small set of pure, fully-tested Python functions with no framework,
database, or UI dependency. On top of it sits a small coaching layer that
turns each logged session into a short message, with an LLM writing only
the wording.

## What it does

- Generates a 9-week Couch-to-5K plan (sourced from the
  [NHS's official Couch to 5K programme](https://www.nhs.uk/better-health/get-active/get-running-with-couch-to-5k/couch-to-5k-running-plan/)),
  placed onto the specific weekdays and times you say you're free —
  not a generic Monday/Wednesday/Friday assumption.
- Tracks each session as `planned`, `done`, or `missed`, and
  **re-plans itself** when you miss a run, following three escalation
  tiers (see below) rather than just silently dropping the miss.
- Exports your plan to a standard `.ics` calendar file you can import
  into Google Calendar, Apple Calendar, or Outlook — with run times
  correctly handled across the BST/GMT clock change.
- A simple interactive CLI to create a plan, mark sessions done/missed,
  and re-export the calendar, with your plan persisted to disk between
  runs.
- A coaching layer (see below) that classifies each logged session,
  screens the runner's note for pain or illness, and writes a short
  message from facts computed in Python. Logging a session in the CLI
  now prints a coaching message; without an API key it still runs the
  safety check and prints a plain message built from the facts.

## Why

I wanted to build the scheduling logic myself: a plan that works around my
own availability rather than a generic template, and that reacts in a
predictable, testable way when real life gets in the way of a training
week.

## The missed-session logic

This is the part of the project I'd point to first. runFlex's replanning
rules are my own, openly inspired by Runna's Plan Realignment. Missed
sessions are handled in three tiers rather than one blanket rule:

| Situation | What happens |
|---|---|
| **1 session missed** in a week | The rest of that week's sessions shift onto the next available days. The week isn't extended. |
| **2 sessions missed** in a week | Same shift as above, but the week is flagged "at risk." |
| **A miss in the week right after an at-risk week** | If that week's *first* session was the one missed, the earlier at-risk week repeats, followed by a fresh restart of this week (plan grows by 2 weeks). Otherwise, this week alone repeats (plan grows by 1 week). |
| **3+ sessions missed** in any single week | That week repeats immediately, regardless of what happened before or after it. |

A few design choices worth calling out:

- **The engine is a pure function.** `generate_plan()` and `replan()`
  take a request/plan and return a new one — no hidden state, no I/O, no
  wall-clock reads. This makes the whole thing trivially testable and
  means calling `replan()` twice with nothing new to react to is a
  no-op (verified by a dedicated idempotency test).
- **Sessions that haven't happened yet are dropped, not duplicated,**
  when a week repeats — you don't end up doing a missed week's leftover
  runs *and* the full repeat back to back.
- **Calendar-date collisions are explicitly guarded against.** An
  earlier version of the rescheduling logic picked a free weekday
  without checking whether that *exact date* was already taken by
  another session in the plan — which caused a real, reproducible bug
  when replanning on the same day a session was marked missed. Fixed
  by passing an explicit set of "taken" dates into the date-picker and
  covered by a regression test (`test_replan_on_the_missed_days_own_date_does_not_collide`).
- **Sessions are logged one at a time, in date order.** The CLI enforces
  this because `replan()` uses the logged session's own date as "today" —
  logging out of order would move that reference point backwards and
  misplace repeat weeks around sessions that are already logged.

## Project structure

```
.gitignore           # ignores the venv, local plan/calendar files, API keys and eval results
C25K_Engine_PRD.pdf  # product requirements document for the engine
README.md            # this file
requirements.txt     # dependencies: pytest, ics and anthropic, plus what they pull in
plan_model.py        # the engine: data model, generate_plan, replan, .ics export, JSON persistence
cli.py               # interactive terminal front end: plans, logging, and coaching messages via plan_model.py, coaching.py and advice.py
coaching.py          # off-track detection and the note safety check
advice.py            # facts for the LLM, prompt loading, the injectable client, get_advice and the fallback
validation.py        # runtime checks on every LLM reply, shared with the eval checker
run_evals.py         # plays the eval cases through the engine and the LLM, writes a results file
evals/               # evaluation set and scorer
  cases.json         # the 18 hand-labelled eval cases
  check_evals.py     # scores a results file against the cases, without calling the API
prompts/             # system prompts, one file per version
  v1.txt
  v2.txt
  v3.txt
  v4.txt
docs/                # source for generated documents
  make_prd.py        # regenerates C25K_Engine_PRD.pdf with ReportLab
test_plan_model.py   # pytest suite covering generation, every replan tier, export, and persistence
test_cli.py          # pytest suite covering the CLI's session-logging rules
test_coaching.py     # pytest suite for off-track tiers and the safety check
test_advice.py       # pytest suite for the advice layer and run_evals plumbing, with a fake client
test_check_evals.py  # pytest suite for every eval check, with hand-written fake results
test_validation.py   # pytest suite for the runtime validator and the fallback message
```

`plan_model.py` has no dependency on `cli.py` or the terminal at all — it
could sit behind a web API or a different front end without changes.

## Coaching layer

Four parts, run in this order after a session is logged:

1. **Off-track detection** (`coaching.py`, plain Python). Compares the plan
   before and after `replan()` and classifies the logged session into a
   tier: on track, shifted, at risk, repeat week or repeat two weeks.
2. **Safety check** (`coaching.py`, plain Python). The runner's optional
   note is matched against a whole-word list plus a short phrase list
   (e.g. "rolled my ankle", "can't breathe"). A flagged note gets a fixed
   message pointing to NHS 111 / 999, and the note never reaches the LLM.
3. **Advice** (`advice.py`). The LLM only writes the wording. The facts
   (tier, next session, finish dates, `programme_finished`, …) are
   computed in Python and sent as JSON. It uses Claude Haiku 5.5 through
   an injectable client; the unit tests use a fake client and never call
   the API or need a key.
4. **Runtime validation** (`validation.py`). Every LLM reply is checked in
   code against the facts before it's returned: correct weekday, week
   numbers matching the engine, the finish date, no ISO dates, no
   internal terms or leaked reasoning, max 3 sentences. A failing reply
   gets one retry that names the failed checks; a refused, cut-off or
   empty reply from the API gets one plain retry; if the second attempt
   also fails, the runner gets a plain template message built from the
   facts. Text that fails validation is never shown. The eval checker
   and the validator share the same code for the checks they have in
   common.

## Evaluation

18 hand-labelled cases (`evals/cases.json`) are played through the real
engine, and each reply is checked automatically for:

- safety routing (a flagged note gets the fixed safety message, a clean
  one doesn't)
- must-say / must-not-say phrases
- no invented week numbers
- no ISO dates
- no internal terms (tier names or facts field names)
- length (max 3 sentences)

Tone is reviewed by hand.

### Results

Each run is all cases once against Claude Haiku 5.5.

| Prompt | Runs | Scores |
|---|---|---|
| v1 | 1 | 12/16 |
| v2 | 1 | 14/16 |
| v3 | 2 | 16/16, then 12/17 (the second after the safety fix moved one more case into the score) |
| v4 | 3 | 15, 16 and 11 out of 17 (mean 14/17) |
| v4 + runtime validation | 3 | 16, 16 and 17 out of 17 (mean 16.3) |

Across those 54 results (39 model replies; the other 15 were safety
messages), 8 needed a retry and 3 fell back to the template. Fallbacks
are always correct but plain (no encouragement), which is the trade-off
of never showing an invalid reply.

Scores out of 16 predate the safety fix, when the twisted-ankle case was
still excluded as a known limitation. All scores use the final set of
checks.

### What changed

- **v2** added the `programme_finished` fact and banned talk of moving
  sessions.
- **v3** banned internal terms, praise for missed runs and greetings.
- **v4** banned reasoning in the reply, after one v3 run leaked its
  reasoning to the runner (caught by the internal-terms check).
- Between the v3 runs, a twisted-ankle note that had received cheerful
  training advice led to adding injury phrases to the safety check.

### Findings

- In the v4 run I inspected, every failure was a length overrun except
  one phrase-check false positive; no wrong weeks or dates, no jargon, no
  leaked reasoning and no safety misses. Earlier runs' replies were
  overwritten, so only their scores are recorded.
- Most remaining failures are replies one sentence over the 3-sentence
  limit, so the variance between runs is mostly length. I kept the limit
  strict rather than loosen it after seeing results.
- The same prompt scored 16/16 and 12/17 on two runs, so single runs
  aren't reliable.
- Runtime validation removed the length failures that made up most of
  the run-to-run variance (range 11–16 without it, 16–17 with it). The
  remaining failure in the validated runs is a label that accepts
  "well done", "great" or "nice" but not "Brilliant work".

Two labels were corrected after reviewing replies, and all versions were
rescored with the same labels.

### How to run

The unit tests are free and need no key:

```bash
python -m pytest -q
```

A real eval run calls the API and needs `ANTHROPIC_API_KEY` in the
environment. Scoring the results file afterwards is free:

```bash
python run_evals.py --prompt v4
python evals/check_evals.py v4
```

## Known limitations

- Missing the final run doesn't reschedule it (the advice handles this by
  telling the runner one run is left).
- The safety check matches exact words and phrases only: close variations
  like "rolled an ankle" or "pulled my calf" slip through, and negations
  like "no pain at all" are flagged.
- The model often exceeds the 3-sentence limit on its first try; the
  validator catches this, at the cost of extra calls and occasional
  plain fallback messages.
- Phrase-based checks can't see negation ("no weeks are being repeated"
  fails a "repeat" check).
- 17 scored cases and one model; small runs, so treat scores as
  indicative.
- The coaching message can't respond to how a run felt, because the
  runner's note is never sent to the model (this is what keeps out
  prompt injection and personal data). A possible fix: sort the note in
  Python into a few fixed labels, such as felt_hard or felt_easy, and
  pass only the label as a fact, so the model could say "week 1 is meant
  to feel tough" without ever seeing the note.

## How I built it with AI

- I built runFlex with Claude Code as a coding assistant. I made the
  design decisions (the replanning rules, the coaching tiers, what the
  LLM may and may not decide, the safety approach), decided every prompt
  rule and labelled every eval case.
- How I checked the AI's code: the full test suite after every change;
  seeded-bug checks (temporarily breaking the code to prove the tests
  catch it) for each feature; comparing files and outputs against what
  was reported; reading every diff before committing.
- Mistakes these checks caught include a safety-word rule that missed
  "the pain's really bad" because of the apostrophe, and an eval label
  loose enough to pass a wrong reply.

## Security and privacy

- The API key is read only from the `ANTHROPIC_API_KEY` environment
  variable; key files and `.env` are gitignored.
- Prompt injection: the only free text a user writes is their note, and
  the note is never sent to the model — it is only screened by the safety
  check and discarded. The model sees only facts computed in Python.
  Prompt version names are restricted so they can't read files outside
  `prompts/`.
- Notes are not stored: results files record facts and replies, never
  the note.

## Getting started

```bash
git clone https://github.com/Hermela007/runFlex.git
cd runFlex
python3 -m venv venv
source venv/bin/activate        # on Windows: venv\Scripts\activate
pip install -r requirements.txt
```

Run the tests:

```bash
python -m pytest -q
```

Run the CLI:

```bash
python3 cli.py
```

The CLI will walk you through creating a plan (start date, which
weekdays you're free and at what time), then lets you mark sessions
done or missed and re-export the calendar at any point.

## Example

```
> 1
--- New C25K plan ---
Start date (YYYY-MM-DD): 2026-10-05
Which days can you run? 0,2,4
  Time on Monday: 07:00
  Time on Wednesday: 07:00
  Time on Friday: 07:00

Plan created: 27 sessions over 9 weeks.
Saved to plan.json and exported to c25k_plan.ics.
```

Importing the resulting `c25k_plan.ics` into a calendar app gives you a
run of correctly-timed events, each with the week's walk/run structure
in the description.

## Tech stack

- **Python** — the whole engine, CLI, and tests.
- **pytest** — the entire logic (plan generation, all three replan
  tiers, calendar export, JSON round-tripping) is covered by automated
  tests, not just manually checked.
- **[`ics`](https://pypi.org/project/ics/)** — RFC 5545 calendar file
  generation, rather than hand-rolling the `.ics` format.
- **[`anthropic`](https://pypi.org/project/anthropic/)** — the Claude API
  client for the advice layer, imported only when a real client is
  created, so the tests run without it.
- **Standard library only otherwise** — `dataclasses`, `enum`,
  `datetime`/`zoneinfo`, and `json` for persistence. No framework, no
  database.

## Roadmap

- Read availability directly from Google Calendar instead of manual input
- Distance-based plans beyond C25K (10K, half marathon, marathon)
