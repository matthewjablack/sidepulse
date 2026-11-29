from datetime import datetime, timedelta, timezone

import pytest

from sidepulse.models import AgentMode, AgentStatus
from sidepulse.phone_attention import OFF, PhoneAttention, done_program, needs_you_program

NOW = datetime(2026, 11, 29, tzinfo=timezone.utc)
BLUE, GREEN = "#0050FF", "#00FF40"


def status(agent_id, origin, mode, *, age=0, event="x", message=None):
    return AgentStatus(provider="claude", agent_id=agent_id, display_name=agent_id, mode=mode,
                       updated_at=NOW - timedelta(seconds=age), event_name=event, origin=origin,
                       message=message)


def test_pushes_only_needs_you_done_and_answered():
    sent = []
    phone = PhoneAttention(send=lambda link, program, title: sent.append((program, title)))
    working = [status("t3", "Claude in T3 Code", AgentMode.WORKING)]
    assert phone.sync(working, ["phone"], now=NOW) is None  # seed only

    phone.sync([status("t3", "Claude in T3 Code", AgentMode.WAITING_FOR_INPUT,
                       event="PermissionRequest")], ["phone"], now=NOW)
    assert sent[-1] == (needs_you_program(BLUE), "T3 needs you: t3")

    phone.sync(working, ["phone"], now=NOW)  # answered
    assert sent[-1] == (OFF, None)

    phone.sync([status("t3", "Claude in T3 Code", AgentMode.WORKING),
                status("cx", "Codex UI", AgentMode.WORKING)], ["phone"], now=NOW)
    phone.sync([status("t3", "Claude in T3 Code", AgentMode.WORKING),
                status("cx", "Codex UI", AgentMode.COMPLETED)], ["phone"], now=NOW)
    assert sent[-1] == (done_program(GREEN), "Codex done: cx")
    assert len(sent) == 3  # working changes never push


def test_skips_relayed_terminal_and_idle_reminders():
    sent = []
    phone = PhoneAttention(send=lambda *args: sent.append(args))
    phone.sync([], ["phone"], now=NOW)
    phone.sync([
        status("r", "relay-2f132e5471984c24", AgentMode.WAITING_FOR_INPUT, event="PermissionRequest"),
        status("cli", "Claude Code CLI", AgentMode.WAITING_FOR_INPUT, event="PermissionRequest"),
        status("idle", "Claude in T3 Code", AgentMode.WAITING_FOR_INPUT, event="Notification",
               message="Claude is waiting for your input"),
    ], ["phone"], now=NOW)
    # Relayed (remote pushes its own) and terminal sessions are skipped; Claude's idle
    # reminder counts as done, so it is one quick blue flash, never the red alarm.
    assert sent == [("phone", done_program(BLUE), "T3 done: idle")]


def test_done_never_hides_a_needs_you_alarm():
    sent = []
    phone = PhoneAttention(send=lambda link, program, title: sent.append((program, title)))
    ask = status("a", "Claude in T3 Code", AgentMode.WAITING_FOR_INPUT, event="PermissionRequest")
    phone.sync([status("a", "Claude in T3 Code", AgentMode.WORKING),
                status("b", "Codex UI", AgentMode.WORKING),
                status("c", "Codex UI", AgentMode.WORKING)], ["phone"], now=NOW)
    phone.sync([ask, status("b", "Codex UI", AgentMode.WORKING),
                status("c", "Codex UI", AgentMode.WORKING)], ["phone"], now=NOW)
    later = NOW + timedelta(seconds=10)
    phone.sync([ask, status("b", "Codex UI", AgentMode.COMPLETED, age=-10),
                status("c", "Codex UI", AgentMode.COMPLETED, age=-10)], ["phone"], now=later)
    # Notification (with vibration) only; the red flash keeps playing. Two finishes -> one push.
    assert sent[-1] == (None, "Codex done: b (+1 more)")
    after_alarm = NOW + timedelta(seconds=90)
    phone.sync([status("a", "Claude in T3 Code", AgentMode.WORKING)], ["phone"], now=after_alarm)
    assert sent[-1] == (OFF, None)  # answered


def test_programs_parse_on_two_led_dot():
    try:
        from sidepulse.led_wasm import LedWasmUnavailableError, SdLedWasmController
        dot = SdLedWasmController(2)
    except (ImportError, LedWasmUnavailableError):
        pytest.skip("firmware WASM parser needs macOS JavaScriptCore")
    for program in (needs_you_program(BLUE), done_program(GREEN), OFF):
        result = dot.parse(program, 0)
        assert result.ok, (result.error_name, result.line, program)
