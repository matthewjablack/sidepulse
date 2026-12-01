"""Orange/yellow alert when a Luxor (formerly Tenki) workspace runs low on credits.

Luxor sends no low-balance warning; Code Reviewer just stops. This polls the workspace balance
and alerts once when it drops below the threshold, then re-arms after a top-up.

    python -m sidepulse.credit_watch --workspace WORKSPACE-UUID --phone --below 10

The API key (Luxor dashboard > API Keys, no Secrets access needed) is read from $LUXOR_API_KEY or
~/.config/sidepulse/luxor-key.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.request
from pathlib import Path

from .pr_watch import notify

ORANGE = "#FF5A00"
YELLOW = "#FFC800"
SWAPS = 19  # 2 x 400 ms per repeat, about 15 s
KEY_PATH = Path.home() / ".config/sidepulse/luxor-key"
BALANCE_URL = "https://api.luxor.ai/tenki.cloud.billing.v1beta1.BillingService/GetBillingBalances"


def swap_program(led_count: int) -> str:
    """Neighbouring LEDs trade orange and yellow, so it reads differently from the PR flash."""
    a = " ".join(ORANGE if i % 2 == 0 else YELLOW for i in range(led_count))
    b = " ".join(YELLOW if i % 2 == 0 else ORANGE for i in range(led_count))
    return f"brightness 255\n{a} 400ms none\n{b} 400ms none\nrepeat {SWAPS}"


def balance_dollars(workspace: str, key: str) -> float:
    req = urllib.request.Request(BALANCE_URL, data=json.dumps({"workspace_id": workspace}).encode(),
                                 headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json",
                                          "User-Agent": "sidepulse-credit-watch"})  # default urllib UA gets 403
    with urllib.request.urlopen(req, timeout=30) as resp:
        return int(json.load(resp)["balances"]["availableBalanceCents"]) / 100


def check(balance: float, below: float, alerted: bool) -> tuple[bool, bool]:
    """Returns (alert_now, alerted)."""
    if balance >= below:
        return False, False
    return not alerted, True


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--workspace", required=True, help="Luxor workspace UUID (from the dashboard URL)")
    parser.add_argument("--below", type=float, default=10, help="alert under this many dollars")
    parser.add_argument("--phone", action="store_true")
    parser.add_argument("--pro", action="store_true")
    parser.add_argument("--interval", type=float, default=1200)
    args = parser.parse_args()
    from .settings import load_settings

    key = os.environ.get("LUXOR_API_KEY") or KEY_PATH.read_text().strip()
    # ponytail: in-memory, so a restart while still low alerts once more. Fine for a reminder.
    alerted = False
    while True:
        try:
            if not load_settings().dark_hours.is_active():
                balance = balance_dollars(args.workspace, key)
                print(f"credit-watch: balance ${balance:.2f}", flush=True)
                alert, alerted_next = check(balance, args.below, alerted)
                if alert:
                    notify([(f"Luxor credits low: ${balance:.2f}",
                             f"Under ${args.below:.0f}. Code Reviewer stops at $0. Top up at app.luxor.ai")],
                           args.phone, args.pro, program=swap_program, tag="credit-watch")
                alerted = alerted_next  # only after a successful send, so a failed one retries
        except Exception as exc:
            print(f"credit-watch: {exc}", file=sys.stderr, flush=True)
        time.sleep(args.interval)


if __name__ == "__main__":
    main()
