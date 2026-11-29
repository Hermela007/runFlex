from datetime import date

import cli
from coaching import SAFETY_MESSAGE
from plan_model import Status, replan
from test_plan_model import make_plan

# The fallback for missing the plan's first session (Mon 5 Oct): next run
# Wednesday 7 Oct at 07:00 in week 1, finish 4 December.
FALLBACK_AFTER_FIRST_MISS = (
    "Your next run is on Wednesday at 07:00, in week 1 of the programme. "
    "Your plan finishes on 4 December.")
VALID_REPLY = "See you on Wednesday at 07:00. You're on course to finish on 4 December."


class FakeClient:
    def __init__(self, reply=VALID_REPLY, error=None):
        self.reply, self.error, self.calls = reply, error, []

    def complete(self, system, user):
        self.calls.append({"system": system, "user": user})
        if self.error:
            raise self.error
        return self.reply


def run_mark_flow(monkeypatch, tmp_path, answers, client=None):
    """Drive mark_session_flow. With no `client`, ANTHROPIC_API_KEY is
    removed so nothing can reach the real API; with one, a dummy key is
    set and AnthropicClient is replaced by the fake."""
    monkeypatch.chdir(tmp_path)  # save/export write next to the cwd
    if client is None:
        monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    else:
        monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key-not-real")
        monkeypatch.setattr(cli, "AnthropicClient", lambda: client)
    replies = iter(answers)
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(replies))
    plan = make_plan()
    return plan, cli.mark_session_flow(plan)


def test_cli_refuses_to_log_sessions_out_of_order(monkeypatch, tmp_path):
    """Regression test: the CLI replans with `today` = the logged session's
    date. Logging session 2 before session 1 moved "today" backwards, which
    left session 1 stranded in the past and let later replans place repeat
    weeks around sessions that were already logged.
    """
    plan, result = run_mark_flow(monkeypatch, tmp_path, ["2", "m"])

    assert result is plan
    assert all(s.status == Status.PLANNED for s in plan.sessions)


def test_cli_rejects_session_number_zero(monkeypatch, tmp_path):
    """Regression test: entering "0" became index -1, which silently
    selected the *last* session in the plan instead of being rejected.
    """
    plan, result = run_mark_flow(monkeypatch, tmp_path, ["0", "m"])

    assert result is plan
    assert all(s.status == Status.PLANNED for s in plan.sessions)


def test_cli_logs_the_first_session(monkeypatch, tmp_path):
    plan, result = run_mark_flow(monkeypatch, tmp_path, ["1", "d", ""])

    first = min(result.sessions, key=lambda s: s.day)
    assert first.day == date(2026, 10, 5)
    assert first.status == Status.DONE
    assert (tmp_path / "plan.json").exists()


def test_session_list_shows_programme_week_and_marks_repeats(capsys):
    """The CLI list must label sessions the same way the calendar does: by
    programme week, with repeats marked, not by plan week."""
    plan = make_plan()
    for s in [s for s in plan.sessions if s.week == 1]:
        s.status = Status.MISSED
    updated = replan(plan, today=date(2026, 10, 12))

    cli.list_upcoming(updated)
    out = capsys.readouterr().out

    assert "Week 1 (repeat)" in out
    assert "Week 10" not in out  # plan week 10 is programme week 9


# ------------------------------------------------- coaching after logging ----

def test_missed_run_without_key_prints_the_fallback(monkeypatch, tmp_path,
                                                    capsys):
    run_mark_flow(monkeypatch, tmp_path, ["1", "m", ""])
    out = capsys.readouterr().out

    assert FALLBACK_AFTER_FIRST_MISS in out
    assert "Wednesday" in out
    assert out.index("Updated. Plan re-exported") < out.index(
        FALLBACK_AFTER_FIRST_MISS)


def test_flagged_note_without_key_prints_safety_message_and_stores_nothing(
        monkeypatch, tmp_path, capsys):
    note = "my knee hurts"
    run_mark_flow(monkeypatch, tmp_path, ["1", "m", note])
    out = capsys.readouterr().out

    assert SAFETY_MESSAGE in out
    assert note not in out
    for saved in ("plan.json", "c25k_plan.ics"):
        assert note not in (tmp_path / saved).read_text()
    assert "knee" not in (tmp_path / "plan.json").read_text()


def test_flagged_note_with_client_prints_safety_message_and_makes_no_call(
        monkeypatch, tmp_path, capsys):
    client = FakeClient()
    run_mark_flow(monkeypatch, tmp_path, ["1", "m", "my knee hurts"], client)
    out = capsys.readouterr().out

    assert SAFETY_MESSAGE in out
    assert "my knee hurts" not in out
    assert client.calls == []


def test_valid_reply_from_client_is_printed(monkeypatch, tmp_path, capsys):
    client = FakeClient()
    run_mark_flow(monkeypatch, tmp_path, ["1", "m", "busy at work"], client)
    out = capsys.readouterr().out

    assert VALID_REPLY in out
    assert len(client.calls) == 1
    assert "busy at work" not in client.calls[0]["user"]
    assert "busy at work" not in out


def test_client_error_prints_fallback_and_plan_is_still_saved(
        monkeypatch, tmp_path, capsys):
    client = FakeClient(error=ConnectionError("network down"))
    plan, result = run_mark_flow(monkeypatch, tmp_path, ["1", "m", ""], client)
    out = capsys.readouterr().out

    assert FALLBACK_AFTER_FIRST_MISS in out
    assert "network down" not in out
    saved = cli.load_plan(str(tmp_path / "plan.json"))
    first = min(saved.sessions, key=lambda s: s.day)
    assert first.status == Status.MISSED
    assert (tmp_path / "c25k_plan.ics").exists()


def test_client_that_fails_to_start_still_gets_the_safety_check(
        monkeypatch, tmp_path, capsys):
    """AnthropicClient() can fail (e.g. SDK not installed) before
    get_advice has run the safety check; a flagged note must still get
    the safety message, not the fallback."""
    def broken_client():
        raise ImportError("No module named 'anthropic'")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key-not-real")
    monkeypatch.setattr(cli, "AnthropicClient", broken_client)
    monkeypatch.chdir(tmp_path)
    replies = iter(["1", "m", "felt sick"])
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(replies))

    cli.mark_session_flow(make_plan())
    out = capsys.readouterr().out

    assert SAFETY_MESSAGE in out
    assert FALLBACK_AFTER_FIRST_MISS not in out
