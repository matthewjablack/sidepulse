"""Push only the moments that need a human to linked phones (Dot): needs-you and done.

Each machine pushes its own local sessions straight to the phone, so a remote box keeps
alerting while the laptop is offline. Opt in with settings phone_attention=true, and turn
off the tray's "Forward sessions" for that phone to avoid duplicate patterns.
"""
from __future__ import annotations

import threading
from datetime import datetime, timedelta, timezone

from .led_status import (
    ATTENTION_CODEX_APP,
    ATTENTION_T3,
    LedDisplayState,
    attention_needs_you,
    attention_source_color,
    display_state_for_mode,
)

RED = "#FF0000"
DONE_FRESH_SECONDS = 30.0
OFF = "#000000 #000000"
# Blue LEDs read dim; the phone uses a lighter blue so done/needs-you are visible at a glance.
PHONE_BRIGHT = {ATTENTION_T3: "#3C8CFF"}


def phone_source_color(status) -> str | None:
    """T3 or Codex app only: a terminal can't be answered from the phone."""
    color = attention_source_color(status)
    return color if color in (ATTENTION_T3, ATTENTION_CODEX_APP) else None


def needs_you_program(color: str) -> str:
    # ~1 s per cycle, 60 cycles, then holds the final off line.
    color = PHONE_BRIGHT.get(color, color)
    return f"{OFF}\n{RED} {color} 250ms none\n{color} {RED} 250ms none\n{OFF} 500ms none\nrepeat 60"


def done_program(color: str) -> str:
    # Solid 300/200 ms flashes for ~5 s: a pulse peaks for an instant (too faint), a steady hold felt too long.
    color = PHONE_BRIGHT.get(color, color)
    return f"brightness 255\n{color} {color} 300ms none\n{OFF} 200ms none\nrepeat 10"


def attention_state(status, now) -> str | None:
    state = display_state_for_mode(status.mode)
    if state == LedDisplayState.ASK and attention_needs_you(status):
        return "ask"
    if state in (LedDisplayState.ASK, LedDisplayState.DONE):
        return "done"
    if state == LedDisplayState.WORKING:
        return "working"
    return None


NEEDS_YOU_SECONDS = 60.0


class PhoneAttention:
    def __init__(self, send=None):
        self.send = send or _send_async
        self.seen: dict[str, str | None] | None = None
        self.alarm_until: datetime | None = None  # a needs-you flash is playing until then

    def sync(self, statuses, links, *, now=None) -> tuple[str | None, str | None] | None:
        """Returns the (program, title) pushed this tick, if any. program None = notify only."""
        now = now or datetime.now(timezone.utc)
        current = {}
        for status in statuses:
            if (status.origin or "").startswith("relay-"):
                continue  # the remote machine pushes its own sessions
            current[status.agent_id] = (attention_state(status, now), status)
        previous, self.seen = self.seen, {key: value[0] for key, value in current.items()}
        if previous is None or not links:
            return None  # first pass only seeds state; never replay old sessions

        asks, dones, answered = [], [], False
        for key, (state, status) in sorted(current.items()):
            before = previous.get(key)
            if state == before:
                continue
            color = phone_source_color(status)
            if state == "ask" and color:
                asks.append((color, status))
            elif state == "done" and color and status.age_seconds(now) <= DONE_FRESH_SECONDS:
                dones.append((color, status))
            elif before == "ask":
                answered = True
        alarm = self.alarm_until is not None and now < self.alarm_until
        still_asking = any(value[0] == "ask" for value in current.values())

        if asks:
            color, status = asks[0]
            push = (needs_you_program(color), _title(asks, "needs you"))
            self.alarm_until = now + timedelta(seconds=NEEDS_YOU_SECONDS)
        elif dones:
            color, _status = dones[0]
            # Never let a finish hide a needs-you alarm: notify only while it is flashing.
            push = (None if alarm and still_asking else done_program(color), _title(dones, "done"))
        elif answered and not still_asking:
            push = (OFF, None)  # answered: stop the flashing early, silently
            self.alarm_until = None
        else:
            return None
        for link in links:
            self.send(link, *push)
        return push


def _title(events, verb: str) -> str:
    color, status = events[0]
    more = f" (+{len(events) - 1} more)" if len(events) > 1 else ""
    return f"{_app(color)} {verb}: {status.display_name}{more}"


def _app(color: str) -> str:
    return "Codex" if color == ATTENTION_CODEX_APP else "T3"


def _send_async(link, program: str | None, title: str | None) -> None:
    from .links import LinkError, send_ios_program

    def run():
        try:
            # Alert + default sound so the phone vibrates; a silent clear has neither.
            send_ios_program(link, program, title=title, sound="default" if title else None)
        except (LinkError, OSError) as exc:
            print(f"sidepulse service: phone attention push failed: {exc}")

    threading.Thread(target=run, daemon=True).start()
