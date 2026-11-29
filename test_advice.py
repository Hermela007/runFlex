"""Tests for advice.py (the advice layer) and run_evals.py's plumbing.

No test talks to the network or needs a real key: the LLM is replaced by
FakeClient, and the one AnthropicClient request-shape test puts a fake
`anthropic` module in sys.modules. Reports are built through the real
engine (generate_plan, replan, detect_off_track) via test_coaching's
log_sequence, the same way cli.py logs sessions.
"""

import json
import subprocess
import sys
import types
from datetime import date

import pytest

import advice
import run_evals
from advice import (ADVICE_ERROR, AdviceError, AdviceResult, AnthropicClient,
                    MissingAPIKeyError, PlaceholderPromptError,
                    facts_for_prompt, fallback_message, get_advice,
                    load_prompt)
from validation import validate_reply
from coaching import SAFETY_MESSAGE, Tier
from plan_model import Status
from test_coaching import ics_description_on, log_sequence
from test_plan_model import make_plan

D, M = Status.DONE, Status.MISSED

TEST_PROMPT = "Test system prompt for the advice layer."


@pytest.fixture(autouse=True)
def test_prompts_dir(tmp_path, monkeypatch):
    """Point load_prompt at a temp prompts dir holding a real-looking v1,
    so these tests never depend on (or send) the repo's prompts/v1.txt,
    which may still be the TODO placeholder."""
    prompts = tmp_path / "prompts"
    prompts.mkdir()
    (prompts / "v1.txt").write_text(TEST_PROMPT, encoding="utf-8")
    monkeypatch.setattr(advice, "PROMPTS_DIR", prompts)
    return prompts


# Valid for the Mon/Wed/Fri plan's week-1 Monday reports (miss or done):
# next run Wednesday, finish 4 December, no week number, 2 sentences.
GOOD_REPLY = "See you on Wednesday at 07:00. You're on course to finish on 4 December."


class FakeClient:
    """Stands in for AnthropicClient and records every call. `replies` is
    played in order (a string is returned, an exception instance is
    raised); after it runs out, `reply` is returned every time."""

    def __init__(self, reply="  " + GOOD_REPLY + "\n", replies=()):
        self.reply = reply
        self.replies = list(replies)
        self.calls = []

    def complete(self, system, user):
        self.calls.append({"system": system, "user": user})
        item = self.replies.pop(0) if self.replies else self.reply
        if isinstance(item, Exception):
            raise item
        return item


def report_for(statuses):
    *_, reports = log_sequence(statuses)
    return reports[-1]


def final_session_miss_report():
    n = len(make_plan().sessions)
    return report_for([D] * (n - 1) + [M])


# ------------------------------------------------------- safety first ----

@pytest.mark.parametrize("note", ["the pain's really bad", "feeling ill",
                                  "Hurt my knee"])
def test_flagged_note_returns_safety_message_and_never_calls_client(note):
    client = FakeClient()

    result = get_advice(report_for([M]), note, client)

    assert result == AdviceResult(text=SAFETY_MESSAGE, used_llm=False,
                                  safety_flagged=True)
    assert client.calls == []


# ----------------------------------------------------- the LLM path ----

def test_clean_note_makes_exactly_one_call_without_the_note():
    note = "felt great, saw a heron by the canal"
    report = report_for([M])
    client = FakeClient()

    result = get_advice(report, note, client)

    assert len(client.calls) == 1
    call = client.calls[0]
    assert call["system"] == TEST_PROMPT
    assert call["user"] == json.dumps(facts_for_prompt(report), sort_keys=True)
    for sent in (call["system"], call["user"]):
        assert note not in sent
        assert "heron" not in sent
    assert result == AdviceResult(text=GOOD_REPLY, attempts=1,
                                  used_llm=True, safety_flagged=False)


def test_none_note_makes_exactly_one_call():
    client = FakeClient()

    result = get_advice(report_for([M]), None, client)

    assert len(client.calls) == 1
    assert result.used_llm is True
    assert result.safety_flagged is False


def test_advice_result_is_frozen():
    import dataclasses

    result = get_advice(report_for([M]), None, FakeClient())
    with pytest.raises(dataclasses.FrozenInstanceError):
        result.text = "changed"


def test_real_engine_feeds_get_advice():
    """Two misses, a done, then a miss of week 2's first session: the
    engine repeats two weeks, and that is what the LLM is told."""
    *_, after, _, reports = log_sequence([M, M, D, M])
    client = FakeClient()

    get_advice(reports[-1], None, client)

    sent = json.loads(client.calls[0]["user"])
    assert sent["tier"] == "repeat_two_weeks"
    assert sent["weeks_added"] == 2
    assert sent["next_session"]["day"] == "2026-10-14"
    assert sent["next_session"]["weekday"] == "Wednesday"
    assert sent["next_session"]["is_repeat"] is True
    assert sent["next_session"]["programme_week"] == 1
    assert sent["next_session"]["workout"] == ics_description_on(
        after, date(2026, 10, 14))


# ---------------------------------------------------- facts_for_prompt ----

def test_facts_are_plain_json_with_iso_dates():
    report = report_for([M])        # miss Mon 10/5: shifted, next is Wed 10/7
    *_, after, _, _ = log_sequence([M])

    facts = facts_for_prompt(report)

    assert json.loads(json.dumps(facts)) == facts      # plain JSON types only
    assert facts == {
        "tier": "shifted",
        "weeks_added": 0,
        "finish_date_before": "2026-12-04",
        "finish_date_after": "2026-12-04",
        "missed_this_week": 1,
        "programme_finished": False,
        "next_session": {
            "day": "2026-10-07",
            "weekday": "Wednesday",
            "run_time": "07:00:00",
            "programme_week": 1,
            "is_repeat": False,
            "workout": ics_description_on(after, date(2026, 10, 7)),
        },
    }


def test_final_session_miss_gives_no_next_session():
    report = final_session_miss_report()
    assert report.tier == Tier.SHIFTED

    facts = facts_for_prompt(report)

    assert facts["next_session"] is None
    assert '"next_session": null' in json.dumps(facts, sort_keys=True)


def test_user_message_is_deterministic():
    """Two reports built separately from the same history give the same
    user message, byte for byte."""
    first, second = FakeClient(), FakeClient()

    get_advice(report_for([M, M, D, M]), None, first)
    get_advice(report_for([M, M, D, M]), None, second)

    assert first.calls[0]["user"] == second.calls[0]["user"]


# ---------------------------------------------------------- load_prompt ----

def test_weekday_is_the_english_name_of_next_session_day():
    """Monday's session missed -> next is Wednesday; Wednesday's missed
    too -> next is Friday (both in week 1, Mon/Wed/Fri plan)."""
    assert facts_for_prompt(report_for([M]))["next_session"]["weekday"] == (
        "Wednesday")
    assert facts_for_prompt(report_for([M, M]))["next_session"]["weekday"] == (
        "Friday")


def test_load_prompt_reads_the_prompts_file(test_prompts_dir):
    (test_prompts_dir / "v2.txt").write_text("  Line one.\nLine two.\n",
                                             encoding="utf-8")
    assert load_prompt("v1") == TEST_PROMPT
    assert load_prompt("v2") == "  Line one.\nLine two.\n"   # unchanged


@pytest.mark.parametrize("content", ["", "   \n\t\n", "TODO: written by the user\n",
                                     "\n  TODO write this later"])
def test_load_prompt_rejects_empty_or_todo_prompt(test_prompts_dir, content):
    (test_prompts_dir / "draft.txt").write_text(content, encoding="utf-8")
    with pytest.raises(PlaceholderPromptError, match="TODO placeholder"):
        load_prompt("draft")


def test_placeholder_prompt_is_never_sent(test_prompts_dir):
    (test_prompts_dir / "v1.txt").write_text("TODO: written by the user\n",
                                             encoding="utf-8")
    client = FakeClient()

    with pytest.raises(PlaceholderPromptError):
        get_advice(report_for([M]), "felt fine", client)

    assert client.calls == []


def test_safety_message_still_works_with_a_placeholder_prompt(test_prompts_dir):
    """A flagged note never needs the prompt, so it isn't blocked by one."""
    (test_prompts_dir / "v1.txt").write_text("TODO", encoding="utf-8")
    client = FakeClient()

    result = get_advice(report_for([M]), "my knee hurts", client)

    assert result.text == SAFETY_MESSAGE
    assert client.calls == []


@pytest.mark.parametrize("version", ["../README", "v1/../v1", "", "v 1"])
def test_load_prompt_rejects_versions_that_are_not_plain_names(version):
    with pytest.raises(ValueError, match="prompt version"):
        load_prompt(version)


# ------------------------------------------------------ AnthropicClient ----

@pytest.mark.parametrize("value", [None, ""])
def test_anthropic_client_requires_the_env_var(monkeypatch, value):
    if value is None:
        monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    else:
        monkeypatch.setenv("ANTHROPIC_API_KEY", value)

    with pytest.raises(MissingAPIKeyError, match="ANTHROPIC_API_KEY"):
        AnthropicClient()


def _fake_anthropic_module(response):
    """A stand-in `anthropic` module recording what the client sends."""
    sent = {}

    class Messages:
        def create(self, **kwargs):
            sent["create"] = kwargs
            return response

    class Anthropic:
        def __init__(self, **kwargs):
            sent["init"] = kwargs
            self.messages = Messages()

    return types.SimpleNamespace(Anthropic=Anthropic), sent


def _response(stop_reason, *blocks):
    return types.SimpleNamespace(
        stop_reason=stop_reason,
        content=[types.SimpleNamespace(**b) for b in blocks])


def test_anthropic_client_request_shape(monkeypatch):
    response = _response("end_turn",
                         {"type": "thinking", "thinking": ""},
                         {"type": "text", "text": "Rest, then Wednesday."})
    fake, sent = _fake_anthropic_module(response)
    monkeypatch.setitem(sys.modules, "anthropic", fake)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key-not-real")

    text = AnthropicClient().complete("SYSTEM", "USER")

    assert text == "Rest, then Wednesday."
    assert sent["init"] == {"api_key": "test-key-not-real"}
    assert sent["create"] == {
        "model": "claude-haiku-5-5",
        "max_tokens": 1000,
        "output_config": {"effort": "low"},
        "system": "SYSTEM",
        "messages": [{"role": "user", "content": "USER"}],
    }
    assert "temperature" not in sent["create"]


@pytest.mark.parametrize("stop_reason", ["refusal", "max_tokens"])
def test_anthropic_client_raises_on_refusal_or_truncation(monkeypatch,
                                                         stop_reason):
    response = _response(stop_reason, {"type": "text", "text": "partial"})
    fake, _ = _fake_anthropic_module(response)
    monkeypatch.setitem(sys.modules, "anthropic", fake)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key-not-real")

    with pytest.raises(AdviceError, match=stop_reason):
        AnthropicClient().complete("SYSTEM", "USER")


def test_importing_advice_and_run_evals_does_not_import_anthropic():
    out = subprocess.run(
        [sys.executable, "-c",
         "import sys, advice, run_evals; print('anthropic' in sys.modules)"],
        capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "False"


# ------------------------------------------------------------ run_evals ----

def test_run_evals_needs_the_prompt_flag(tmp_path, monkeypatch, capsys):
    workdir = tmp_path / "work"
    workdir.mkdir()
    monkeypatch.chdir(workdir)
    with pytest.raises(SystemExit) as exc:
        run_evals.main([])
    assert exc.value.code != 0
    assert "--prompt" in capsys.readouterr().err
    assert list(workdir.iterdir()) == []


def test_run_evals_stops_on_placeholder_before_any_call(test_prompts_dir,
                                                        tmp_path):
    (test_prompts_dir / "v1.txt").write_text("TODO", encoding="utf-8")
    cases_path = tmp_path / "cases.json"
    cases_path.write_text(json.dumps([
        {"id": "fixture", "log": ["done"], "note": None,
         "plan_request": {"goal": "c25k", "start_date": "2026-10-05",
                          "available_days": {"0": "07:00:00",
                                             "2": "07:00:00",
                                             "4": "07:00:00"}}}]))
    results_path = tmp_path / "results_v1.json"
    client = FakeClient()

    with pytest.raises(PlaceholderPromptError):
        run_evals.run("v1", client, cases_path, results_path, {})

    assert client.calls == []
    assert not results_path.exists()


def test_run_evals_main_checks_prompt_before_needing_a_key(test_prompts_dir,
                                                         monkeypatch):
    (test_prompts_dir / "v1.txt").write_text("TODO", encoding="utf-8")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    with pytest.raises(PlaceholderPromptError):
        run_evals.main(["--prompt", "v1"])


def test_run_evals_plumbing_writes_results(tmp_path):
    """Loading, playing through the engine and writing results, with a
    FakeClient. The case here is a test fixture, not an eval case."""
    cases_path = tmp_path / "cases.json"
    cases_path.write_text(json.dumps([
        {"id": "fixture-miss-monday",
         "plan_request": {"goal": "c25k", "start_date": "2026-10-05",
                          "available_days": {"0": "07:00:00",
                                             "2": "07:00:00",
                                             "4": "07:00:00"}},
         "log": ["missed"],
         "note": "my knee hurts"},
        {"id": "fixture-done-monday",
         "plan_request": {"goal": "c25k", "start_date": "2026-10-05",
                          "available_days": {"0": "07:00:00",
                                             "2": "07:00:00",
                                             "4": "07:00:00"}},
         "log": ["done"],
         "note": None},
    ]))
    results_path = tmp_path / "results_v1.json"
    client = FakeClient()
    config = {"model": "fake-model", "effort": "low", "max_tokens": 1000}

    run_evals.run("v1", client, cases_path, results_path, config)

    written = json.loads(results_path.read_text())
    assert written["prompt_version"] == "v1"
    assert (written["model"], written["effort"], written["max_tokens"]) == (
        "fake-model", "low", 1000)
    first, second = written["results"]
    assert first["id"] == "fixture-miss-monday"
    assert first["safety_flagged"] is True
    assert first["used_llm"] is False
    assert first["facts"]["tier"] == "shifted"
    assert second["id"] == "fixture-done-monday"
    assert second["used_llm"] is True
    assert second["text"] == GOOD_REPLY
    assert second["facts"]["tier"] == "on_track"
    assert len(client.calls) == 1                   # only the unflagged case
    assert "my knee hurts" not in results_path.read_text()


# ------------------------------------------- validation, retry, fallback ----
# report_for([M]): next run Wednesday 7 Oct, week 1, finish 4 December.

NOTE = "felt great, saw a heron by the canal"
NO_DAY_NO_DATE = "Rest up and see you soon."          # fails weekday, finish_date
WRONG_WEEK = "Week 4 starts Wednesday; finish on 4 December."   # fails weeks


def test_good_first_reply_is_used_after_one_call():
    client = FakeClient(replies=[GOOD_REPLY])

    result = get_advice(report_for([M]), NOTE, client)

    assert len(client.calls) == 1
    assert result == AdviceResult(text=GOOD_REPLY, used_llm=True,
                                  safety_flagged=False, attempts=1,
                                  used_fallback=False, failed_checks=())


def test_bad_then_good_retries_once_naming_the_failed_checks():
    client = FakeClient(replies=[NO_DAY_NO_DATE, GOOD_REPLY])
    report = report_for([M])

    result = get_advice(report, NOTE, client)

    assert len(client.calls) == 2
    first, second = (c["user"] for c in client.calls)
    assert first == json.dumps(facts_for_prompt(report), sort_keys=True)
    assert second.startswith(first + "\n")
    retry_line = second[len(first) + 1:]
    assert "weekday" in retry_line and "finish_date" in retry_line
    assert "\n" not in retry_line                      # one short line
    assert client.calls[1]["system"] == client.calls[0]["system"]
    for sent in (second, client.calls[1]["system"]):
        assert NOTE not in sent and "heron" not in sent
    assert result == AdviceResult(text=GOOD_REPLY, used_llm=True,
                                  safety_flagged=False, attempts=2,
                                  used_fallback=False,
                                  failed_checks=("weekday", "finish_date"))


def test_bad_twice_gives_the_fallback_after_exactly_two_calls():
    report = report_for([M])
    client = FakeClient(replies=[NO_DAY_NO_DATE, WRONG_WEEK, GOOD_REPLY])

    result = get_advice(report, NOTE, client)

    assert len(client.calls) == 2
    assert "weekday" in client.calls[1]["user"]
    assert result == AdviceResult(
        text=fallback_message(facts_for_prompt(report)), used_llm=False,
        safety_flagged=False, attempts=2, used_fallback=True,
        failed_checks=("weeks",))


def test_advice_error_then_good_uses_the_retry():
    """An AdviceError counts as a failed attempt: the one retry runs, and
    its good reply is returned."""
    client = FakeClient(replies=[AdviceError("refused"), GOOD_REPLY])

    result = get_advice(report_for([M]), NOTE, client)

    assert len(client.calls) == 2
    assert client.calls[1] == client.calls[0]      # plain facts, no retry line
    assert "previous reply failed" not in client.calls[1]["user"]
    assert result == AdviceResult(text=GOOD_REPLY, used_llm=True,
                                  safety_flagged=False, attempts=2,
                                  used_fallback=False,
                                  failed_checks=(ADVICE_ERROR,))


def test_advice_error_twice_gives_the_fallback():
    report = report_for([M])
    client = FakeClient(replies=[AdviceError("refused"),
                                 AdviceError("refused"), GOOD_REPLY])

    result = get_advice(report, NOTE, client)

    assert len(client.calls) == 2
    assert result == AdviceResult(
        text=fallback_message(facts_for_prompt(report)), used_llm=False,
        safety_flagged=False, attempts=2, used_fallback=True,
        failed_checks=(ADVICE_ERROR,))


def test_advice_error_then_bad_reply_gives_the_fallback():
    client = FakeClient(replies=[AdviceError("refused"), WRONG_WEEK,
                                 GOOD_REPLY])

    result = get_advice(report_for([M]), NOTE, client)

    assert len(client.calls) == 2
    assert client.calls[1] == client.calls[0]      # plain facts after an error
    assert (result.used_fallback, result.attempts, result.failed_checks) == (
        True, 2, ("weeks",))                 # the last failure's checks


def test_bad_reply_then_advice_error_gives_the_fallback():
    client = FakeClient(replies=[NO_DAY_NO_DATE, AdviceError("truncated")])

    result = get_advice(report_for([M]), NOTE, client)

    assert len(client.calls) == 2
    assert "previous reply failed these checks: weekday, finish_date" in (
        client.calls[1]["user"])                   # a validation failure
    assert (result.used_fallback, result.attempts, result.failed_checks) == (
        True, 2, (ADVICE_ERROR,))


def test_flagged_note_makes_no_calls_and_zero_attempts():
    client = FakeClient(replies=[GOOD_REPLY])

    result = get_advice(report_for([M]), "my knee hurts", client)

    assert client.calls == []
    assert result == AdviceResult(text=SAFETY_MESSAGE, used_llm=False,
                                  safety_flagged=True, attempts=0,
                                  used_fallback=False, failed_checks=())


@pytest.mark.parametrize("replies", [
    [GOOD_REPLY],
    [NO_DAY_NO_DATE, GOOD_REPLY],
    [NO_DAY_NO_DATE, WRONG_WEEK],
    [AdviceError("x"), GOOD_REPLY],
    [WRONG_WEEK, AdviceError("x")],
    ["Next session is on Wednesday; finish 4 December.", WRONG_WEEK],
])
def test_returned_text_always_passes_validation(replies):
    report = report_for([M])
    result = get_advice(report, NOTE, FakeClient(replies=replies))
    assert validate_reply(result.text, facts_for_prompt(report)) == []


def test_run_evals_records_attempts_fallback_and_failed_checks(tmp_path):
    cases_path = tmp_path / "cases.json"
    request = {"goal": "c25k", "start_date": "2026-10-05",
               "available_days": {"0": "07:00:00", "2": "07:00:00",
                                  "4": "07:00:00"}}
    cases_path.write_text(json.dumps([
        {"id": "retried", "plan_request": request, "log": ["missed"],
         "note": None},
        {"id": "fell-back", "plan_request": request, "log": ["missed"],
         "note": None}]))
    results_path = tmp_path / "results_v1.json"
    client = FakeClient(replies=[NO_DAY_NO_DATE, GOOD_REPLY,
                                 WRONG_WEEK, WRONG_WEEK])

    run_evals.run("v1", client, cases_path, results_path, {})

    retried, fell_back = json.loads(results_path.read_text())["results"]
    assert (retried["attempts"], retried["used_fallback"],
            retried["failed_checks"]) == (2, False, ["weekday", "finish_date"])
    assert (fell_back["attempts"], fell_back["used_fallback"],
            fell_back["failed_checks"]) == (2, True, ["weeks"])
    assert fell_back["used_llm"] is False
