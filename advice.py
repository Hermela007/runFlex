"""The advice layer: turns an OffTrackReport into a short coaching reply.

get_advice(report, note, client) runs the safety check on the runner's
note FIRST. A flagged note gets the fixed SAFETY_MESSAGE and the client is
never called. Otherwise the client gets the system prompt from
prompts/<version>.txt and the report's facts as sorted JSON. The note is
never sent to the client and never stored.

Every reply is checked with validation.validate_reply. A failing reply
gets ONE retry with a line naming the failed checks; an AdviceError from
the client (recorded as "advice_error") gets the same one retry, but with
the plain facts message. If the second attempt also fails or errors, the
runner gets fallback_message(facts), a plain template built from the
facts. Text that failed validation is never returned.

The LLM sits behind the AdviceClient protocol so tests use a fake and no
test needs the `anthropic` SDK, a key or the network. AnthropicClient
imports the SDK only when it is constructed.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Optional, Protocol

from coaching import SAFETY_MESSAGE, OffTrackReport, safety_check
from validation import day_month, validate_reply

MODEL_ID = "claude-haiku-5-5"
EFFORT = "low"
MAX_TOKENS = 1000      # room for thinking; reply length is the prompt's job
API_KEY_ENV = "ANTHROPIC_API_KEY"

PROMPTS_DIR = Path(__file__).resolve().parent / "prompts"
_VERSION = re.compile(r"[A-Za-z0-9_-]+")

# Fixed English names, not strftime("%A"), which follows the system locale.
_WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday",
             "Saturday", "Sunday")


class AdviceError(RuntimeError):
    """The model gave no usable reply (refused, truncated or empty)."""


class MissingAPIKeyError(RuntimeError):
    """ANTHROPIC_API_KEY is not set."""


class PlaceholderPromptError(ValueError):
    """The prompt file is empty or still a TODO placeholder."""


class AdviceClient(Protocol):
    def complete(self, system: str, user: str) -> str: ...


class AnthropicClient:
    """AdviceClient backed by the Anthropic API. The key is read only from
    the ANTHROPIC_API_KEY environment variable."""

    def __init__(self) -> None:
        api_key = os.environ.get(API_KEY_ENV)
        if not api_key:
            raise MissingAPIKeyError(
                f"{API_KEY_ENV} is not set. Export it in your shell "
                f"(never commit it) and try again."
            )
        import anthropic  # lazy: only needed for real calls

        self._client = anthropic.Anthropic(api_key=api_key)

    def complete(self, system: str, user: str) -> str:
        response = self._client.messages.create(
            model=MODEL_ID,
            max_tokens=MAX_TOKENS,
            output_config={"effort": EFFORT},
            system=system,
            messages=[{"role": "user", "content": user}],
        )
        if response.stop_reason in ("refusal", "max_tokens"):
            raise AdviceError(
                f"model stopped with stop_reason={response.stop_reason!r}")
        text = "".join(b.text for b in response.content if b.type == "text")
        if not text.strip():
            raise AdviceError("model returned no text")
        return text


@dataclass(frozen=True)
class AdviceResult:
    text: str
    used_llm: bool                  # True only when `text` is the model's reply
    safety_flagged: bool
    attempts: int = 0               # client calls made: 0, 1 or 2
    used_fallback: bool = False
    failed_checks: tuple[str, ...] = ()   # from the last attempt that failed


# Recorded in failed_checks when the client raises AdviceError.
ADVICE_ERROR = "advice_error"


def facts_for_prompt(report: OffTrackReport) -> dict:
    """The report as plain JSON-safe facts: no prose, no rules."""
    nxt = report.next_session
    return {
        "tier": report.tier.value,
        "weeks_added": report.weeks_added,
        "finish_date_before": report.finish_date_before.isoformat(),
        "finish_date_after": report.finish_date_after.isoformat(),
        "missed_this_week": report.missed_this_week,
        "programme_finished": report.programme_finished,
        "next_session": None if nxt is None else {
            "day": nxt.day.isoformat(),
            "weekday": _WEEKDAYS[nxt.day.weekday()],
            "run_time": nxt.run_time.isoformat(),
            "programme_week": nxt.programme_week,
            "is_repeat": nxt.is_repeat,
            "workout": nxt.workout,
        },
    }


def load_prompt(version: str) -> str:
    """Read prompts/<version>.txt. `version` must be a plain name (letters,
    digits, '_' or '-') so it can't point outside prompts/. An empty file,
    or one starting with "TODO", raises PlaceholderPromptError so a
    placeholder prompt is never sent."""
    if not _VERSION.fullmatch(version):
        raise ValueError(f"invalid prompt version {version!r}")
    path = PROMPTS_DIR / f"{version}.txt"
    text = path.read_text(encoding="utf-8")
    stripped = text.strip()
    if not stripped or stripped.startswith("TODO"):
        raise PlaceholderPromptError(
            f"{path} is empty or still a TODO placeholder; write the "
            f"prompt before using version {version!r}")
    return text


def fallback_message(facts: dict) -> str:
    """Plain template text from the facts only; it passes validate_reply
    for any facts the engine produces."""
    nxt = facts.get("next_session")
    if facts.get("programme_finished"):
        return "You've completed the final run of the programme. Well done!"
    if nxt is None:
        return ("That run is logged as missed, and there are no more runs "
                "scheduled in your plan. You can still do your final run "
                "whenever you're ready.")
    return (f"Your next run is on {nxt['weekday']} at {nxt['run_time'][:5]}, "
            f"in week {nxt['programme_week']} of the programme. Your plan "
            f"finishes on {day_month(facts['finish_date_after'])}.")


def _retry_line(failed: list[str]) -> str:
    return (f"Your previous reply failed these checks: {', '.join(failed)}. "
            f"Write a new reply that passes them.")


def get_advice(report: OffTrackReport, note: Optional[str],
               client: AdviceClient, prompt_version: str = "v1") -> AdviceResult:
    """Safety check first; only an unflagged note leads to a client call,
    and the note itself is never sent. At most two calls; see the module
    docstring for the retry and fallback rules."""
    if safety_check(note).flagged:
        return AdviceResult(text=SAFETY_MESSAGE, used_llm=False,
                            safety_flagged=True)
    facts = facts_for_prompt(report)
    system = load_prompt(prompt_version)
    user = json.dumps(facts, sort_keys=True)

    failed: list[str] = []
    for attempt in (1, 2):
        # Only a validation failure gets the "previous reply failed" line;
        # after an AdviceError there was no reply to correct.
        if attempt == 1 or failed == [ADVICE_ERROR]:
            message = user
        else:
            message = f"{user}\n{_retry_line(failed)}"
        try:
            reply = client.complete(system=system, user=message).strip()
        except AdviceError:            # treated like a failed validation
            failed = [ADVICE_ERROR]
            continue
        problems = validate_reply(reply, facts)
        if not problems:
            return AdviceResult(text=reply, used_llm=True, safety_flagged=False,
                                attempts=attempt, failed_checks=tuple(failed))
        failed = problems

    text = fallback_message(facts)
    if validate_reply(text, facts):                 # a bug, never a reply
        raise ValueError(f"fallback text failed validation: {text!r}")
    return AdviceResult(text=text, used_llm=False, safety_flagged=False,
                        attempts=attempt, used_fallback=True,
                        failed_checks=tuple(failed))
