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
from advice import (AdviceError, AdviceResult, AnthropicClient,
                    MissingAPIKeyError, PlaceholderPromptError,
                    facts_for_prompt, get_advice, load_prompt)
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


class FakeClient:
    """Stands in for AnthropicClient and records every call."""

    def __init__(self, reply="  Keep it easy on Wednesday.\n"):
        self.reply = reply
        self.calls = []

    def complete(self, system, user):
        self.calls.append({"system": system, "user": user})
        return self.reply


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
    assert result == AdviceResult(text="Keep it easy on Wednesday.",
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
    assert second["text"] == "Keep it easy on Wednesday."
    assert second["facts"]["tier"] == "on_track"
    assert len(client.calls) == 1                   # only the unflagged case
    assert "my knee hurts" not in results_path.read_text()
