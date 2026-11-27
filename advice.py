"""The advice layer: turns an OffTrackReport into a short coaching reply.

get_advice(report, note, client) runs the safety check on the runner's
note FIRST. A flagged note gets the fixed SAFETY_MESSAGE and the client is
never called. Otherwise the client gets the system prompt from
prompts/<version>.txt and the report's facts as sorted JSON. The note is
never sent to the client and never stored.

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
    used_llm: bool
    safety_flagged: bool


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


def get_advice(report: OffTrackReport, note: Optional[str],
               client: AdviceClient, prompt_version: str = "v1") -> AdviceResult:
    """Safety check first; only an unflagged note leads to a client call,
    and the note itself is never sent."""
    if safety_check(note).flagged:
        return AdviceResult(text=SAFETY_MESSAGE, used_llm=False,
                            safety_flagged=True)
    reply = client.complete(
        system=load_prompt(prompt_version),
        user=json.dumps(facts_for_prompt(report), sort_keys=True),
    )
    return AdviceResult(text=reply.strip(), used_llm=True, safety_flagged=False)
