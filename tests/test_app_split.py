import pytest
from datetime import datetime, timedelta, timezone

from sidepulse.device_writer import validate_led_text
from sidepulse.led_status import app_split_program
from sidepulse.models import AgentMode, AgentStatus

NOW = datetime(2026, 11, 28, tzinfo=timezone.utc)


def status(agent_id, provider, origin, mode, age=0):
    return AgentStatus(provider=provider, agent_id=agent_id, display_name=agent_id, mode=mode,
                       updated_at=NOW - timedelta(seconds=age), event_name="x", origin=origin)


def test_app_split_layout():
    program = app_split_program([
        status("a", "claude", "Claude in T3 Code", AgentMode.WORKING),
        status("b", "claude", "relay-2f132e5471984c24", AgentMode.WAITING_FOR_INPUT),
        status("c", "codex", "Codex in T3 Code", AgentMode.COMPLETED, age=30),
        status("d", "codex", "Codex UI", AgentMode.TOOL_RUNNING),
        status("e", "claude", "Claude in T3 Code", AgentMode.COMPLETED, age=600),  # aged out
    ], now=NOW)
    base, pulses, blinks, repeat = program.splitlines()
    # T3 zone: needs-you (remote) first, then working, then done; Codex app gets LED 6.
    assert base == "#000000 #000A1A #00C040 #000000 #000000 #000000 #1A0010 #000000"
    assert pulses == "1:#0060FF 1.2s pulse; 6:#FF00A0 1.2s pulse; 0:#FF1800 500ms pulse"
    assert blinks == "0:#FF1800 500ms pulse" and repeat == "repeat"
    validate_led_text(program)
    assert len(program.encode()) <= 512
    assert_firmware_parses(program)
    assert_firmware_parses(app_split_program([status("x", "codex", "Codex UI", AgentMode.COMPLETED)], now=NOW))


def assert_firmware_parses(program):
    try:
        from sidepulse.led_wasm import LedWasmUnavailableError, SdLedWasmController
        controller = SdLedWasmController(8)
    except (ImportError, LedWasmUnavailableError):
        pytest.skip("firmware WASM parser needs macOS JavaScriptCore")
    result = controller.parse(program, 0)
    assert result.ok, (result.error_name, result.line, result.column, program)


def test_app_split_nothing_to_show():
    assert app_split_program([status("a", "claude", "x", AgentMode.IDLE_READY)], now=NOW) is None


def test_app_split_ten_t3_sessions_cap_at_six():
    many = [status(f"s{i}", "claude", "Claude in T3 Code", AgentMode.WORKING) for i in range(10)]
    many.append(status("blocked", "claude", "Claude in T3 Code", AgentMode.BLOCKED_ERROR))
    base = app_split_program(many, now=NOW).splitlines()[0].split()
    assert base[:6] == ["#000000"] + ["#000A1A"] * 5 and base[6:] == ["#000000", "#000000"]
