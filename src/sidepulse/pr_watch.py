"""Yellow alerts for PRs that need a review: a new review request, or a PR you review that got
new commits and then went fully green. Polls GitHub through the `gh` CLI every minute.

    python -m sidepulse.pr_watch --owner YOUR-ORG --phone    # push to linked phones (Lenovo)
    python -m sidepulse.pr_watch --owner YOUR-ORG --pro      # flash the SidePulse Pro (Mac)
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

YELLOW = "#FFC800"
OFF = "#000000"
FLASH_REPEATS = 30  # 300 ms on + 200 ms off, about 15 s
GREEN = {"SUCCESS", "NEUTRAL", "SKIPPED"}
STATE_PATH = Path.home() / ".local/state/sidepulse/pr-watch.json"


def flash_program(led_count: int) -> str:
    on, off = " ".join([YELLOW] * led_count), " ".join([OFF] * led_count)
    return f"brightness 255\n{on} 300ms none\n{off} 200ms none\nrepeat {FLASH_REPEATS}"


def gh_json(*args: str):
    return json.loads(subprocess.run(["gh", *args], check=True, capture_output=True, text=True).stdout)


def search(owner: str, flag: str) -> list[dict]:
    return gh_json("search", "prs", flag, "--state=open", f"--owner={owner}", "--limit=50",
                   "--json", "url,number,title,repository,author,isDraft")


def checks_green(rollup: list[dict]) -> bool:
    # CheckRun entries carry conclusion; legacy StatusContext entries carry state.
    return all((c.get("conclusion") or c.get("state")) in GREEN for c in rollup)


def label(pr: dict) -> str:
    return f"{pr['repository']['name']}#{pr['number']}"


def tick(state: dict, owner: str, me: str, seeded: bool, view=None) -> list[str]:
    """Returns notification titles for anything new. Mutates state."""
    view = view or (lambda url: gh_json("pr", "view", url, "--json", "headRefOid,statusCheckRollup"))
    requested = {p["url"]: p for p in search(owner, "--review-requested=@me") if not p["isDraft"]}
    reviewed = {p["url"]: p for p in search(owner, "--reviewed-by=@me") if not p["isDraft"]}
    events = []

    # Review requests: alert once per request; a re-request after you review alerts again.
    for url, pr in requested.items():
        if url not in state["requested"] and seeded:
            events.append(f"{pr['author']['login']} requested review: {label(pr)}")
    state["requested"] = sorted(requested)

    # New commits that went green on PRs you are reviewing.
    heads = state["heads"]
    for url, pr in {**reviewed, **requested}.items():
        if pr["author"]["login"] == me:
            continue
        info = view(url)
        sha = info["headRefOid"]
        if url not in heads:
            heads[url] = sha  # first sight: baseline only
        elif heads[url] != sha and checks_green(info["statusCheckRollup"] or []):
            heads[url] = sha
            events.append(f"{pr['author']['login']}'s PR is green: {label(pr)}")
    state["heads"] = {u: s for u, s in heads.items() if u in reviewed or u in requested}
    return events


def notify(events: list[str], phone: bool, pro: bool) -> None:
    title = events[0] + (f" (+{len(events) - 1} more)" if len(events) > 1 else "")
    print(f"pr-watch: {title}", flush=True)
    if phone:
        from .links import load_ios_links, send_ios_program
        for link in load_ios_links():
            send_ios_program(link, flash_program(2), title=title, message="\n".join(events[1:]) or None,
                             sound="default")
    if pro:
        from .program_transport import write_daemon_program
        write_daemon_program(flash_program(8), device_path=Path("/Volumes/SidePulse/LEDS.LED"),
                             hold_seconds=16)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--owner", required=True, help="GitHub org or user to watch")
    parser.add_argument("--phone", action="store_true")
    parser.add_argument("--pro", action="store_true")
    parser.add_argument("--interval", type=float, default=60)
    args = parser.parse_args()
    from .settings import load_settings

    me = gh_json("api", "user")["login"]
    state = json.loads(STATE_PATH.read_text()) if STATE_PATH.exists() else None
    seeded = state is not None
    state = state or {"requested": [], "heads": {}}
    while True:
        try:
            # ponytail: skipping the poll in Dark Hours defers alerts to the morning; nothing is lost.
            if not load_settings().dark_hours.is_active():
                events = tick(state, args.owner, me, seeded)
                seeded = True
                STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
                STATE_PATH.write_text(json.dumps(state))
                if events:
                    notify(events, args.phone, args.pro)
        except Exception as exc:  # gh/network hiccups: log and retry next minute
            print(f"pr-watch: {exc}", file=sys.stderr, flush=True)
        time.sleep(args.interval)


if __name__ == "__main__":
    main()
