from datetime import datetime, timedelta, timezone

import pytest

from sidepulse.device_writer import validate_led_text
from sidepulse.led_status import attention_program
from sidepulse.models import AgentMode, AgentStatus

NOW = datetime(2026, 11, 29, tzinfo=timezone.utc)
BLUE, GREEN, WHITE = "#0050FF", "#00FF40", "#B0B0B0"


def status(agent_id, origin, mode, age=0, provider="claude", event="x", message=None):
    return AgentStatus(provider=provider, agent_id=agent_id, display_name=agent_id, mode=mode,
                       updated_at=NOW - timedelta(seconds=age), event_name=event, origin=origin,
                       message=message)


def assert_firmware_parses(program):
    validate_led_text(program)
    assert len(program.encode()) <= 512
    try:
        from sidepulse.led_wasm import LedWasmUnavailableError, SdLedWasmController
        controller = SdLedWasmController(8)
    except (ImportError, LedWasmUnavailableError):
        pytest.skip("firmware WASM parser needs macOS JavaScriptCore")
    result = controller.parse(program, 0)
    assert result.ok, (result.error_name, result.line, result.column, program)


def test_needs_you_and_done_left_in_source_colour_working_grey_right():
    program = attention_program([
        status("a", "relay-2f132e5471984c24", AgentMode.WAITING_FOR_INPUT),  # remote T3
        status("b", "Codex UI", AgentMode.COMPLETED, age=30, provider="codex"),
        status("c", "Claude", AgentMode.COMPLETED, age=10),  # terminal
        status("d", "Claude in T3 Code", AgentMode.WORKING),
        status("e", "Codex in T3 Code", AgentMode.TOOL_RUNNING, provider="codex"),
        status("f", "Claude in T3 Code", AgentMode.COMPLETED, age=600),  # aged out
    ], now=NOW)
    base, line1, line2, repeat = program.splitlines()
    # d (Claude in T3) and e (Codex in T3) both breathe blue.
    assert base.split() == ["#000C26", GREEN, WHITE, "#000000", "#000000", "#000000", "#00030A", "#00030A"]
    assert line1 == "0:#FF0000 500ms pulse; 6:#002066 1.6s pulse; 7:#002066 1.6s pulse"
    assert line2 == "0:#FF0000 500ms pulse" and repeat == "repeat"
    assert_firmware_parses(program)


def test_done_only_is_steady_and_parses():
    program = attention_program([status("a", "Claude in T3 Code", AgentMode.COMPLETED)], now=NOW)
    assert program == f"{BLUE} " + " ".join(["#000000"] * 7)
    assert_firmware_parses(program)


def test_nothing_to_show():
    assert attention_program([status("a", "x", AgentMode.IDLE_READY)], now=NOW) is None


def test_attention_never_dropped_for_working():
    many = [status(f"w{i}", "Claude in T3 Code", AgentMode.WORKING) for i in range(10)]
    many += [status("z-ask", "Codex UI", AgentMode.BLOCKED_ERROR, provider="codex"),
             status("z-done", "Claude in T3 Code", AgentMode.COMPLETED)]
    base = attention_program(many, now=NOW).splitlines()[0].split()
    assert base[:2] == ["#00260A", BLUE] and base[2:] == ["#00030A"] * 6


def test_working_breathes_in_source_colour():
    program = attention_program([
        status("a", "Codex UI", AgentMode.WORKING, provider="codex"),
        status("b", "Claude", AgentMode.WORKING),
    ], now=NOW)
    base, pulses, _repeat = program.splitlines()
    assert base.split()[6:] == ["#000A03", "#070707"]  # green, white (grouped by colour)
    assert pulses == "6:#00661A 1.6s pulse; 7:#464646 1.6s pulse"
    assert_firmware_parses(program)


def test_idle_reminder_and_drafted_questions_are_done_not_red():
    waiting = AgentMode.WAITING_FOR_INPUT
    program = attention_program([
        status("a", "Claude Code CLI", waiting, event="Notification",
               message="Claude is waiting for your input"),
        status("b", "Codex UI", waiting, provider="codex", event="Stop",
               message="Draft: Is this supported? Does the offer apply?  Thank you.  ---  "),
        status("c", "Codex UI", waiting, provider="codex", event="Stop",
               message="Drafted it. Want me to send it?"),
        status("d", "Claude Code CLI", waiting, event="Notification",
               message="Claude needs your permission to use Bash"),
    ], now=NOW)
    base = program.splitlines()[0].split()
    # c and d still flash red (dim green / dim white base); a and b are steady done.
    assert base[:4] == ["#00260A", "#1A1A1A", WHITE, GREEN]
    assert program.splitlines()[1] == "0:#FF0000 500ms pulse; 1:#FF0000 500ms pulse"
